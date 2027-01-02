//! Privacy permissions, read and requested by the app process itself.
//!
//! The app is the process macOS holds responsible for its engine children, so the grant belongs to the app: the
//! engine inherits it. The engine's own `setup` report is a preflight from a child process and can lag; Settings
//! and First-run show what the app reads here.
//!
//! macOS only lists an app under Screen & System Audio Recording after the app calls
//! `CGRequestScreenCaptureAccess` (or tries a capture), and under Accessibility after
//! `AXIsProcessTrustedWithOptions(prompt)`. Preflight calls alone never add it, which is why users had to add the
//! app with "+".
//!
//! Statuses: "granted", "denied", "not_determined", and "restart" (granted in System Settings, but this process
//! only sees it after a relaunch; Screen Recording works this way).

// Each OS uses only part of the mapping; the tests cover all of it.
#![allow(dead_code)]

use serde::Serialize;

pub const GRANTED: &str = "granted";
pub const DENIED: &str = "denied";
pub const NOT_DETERMINED: &str = "not_determined";
pub const RESTART: &str = "restart";
/// The single TCC service for a permission kind. `reset_permission` resets only this one: ad-hoc builds are
/// keyed by code hash, so a rebuild can make one switch stale without touching the other permission.
pub fn reset_service(kind: &str) -> Option<&'static str> {
    match kind {
        "accessibility" => Some("Accessibility"),
        "screen_recording" => Some("ScreenCapture"),
        _ => None,
    }
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Status {
    /// "macos", "windows" or "other". Rows that don't apply on this OS are absent (None).
    pub os: &'static str,
    pub microphone: Option<&'static str>,
    pub accessibility: Option<&'static str>,
    pub screen_recording: Option<&'static str>,
}

/// AVAuthorizationStatus: 0 not determined, 1 restricted, 2 denied, 3 authorized.
pub fn av_status(raw: i64) -> &'static str {
    match raw {
        3 => GRANTED,
        1 | 2 => DENIED,
        _ => NOT_DETERMINED,
    }
}

/// Screen Recording. `preflight` is CGPreflightScreenCaptureAccess (what this process may do now), `live` whether
/// other apps' window titles are readable (they are as soon as the switch is on, before a relaunch), and
/// `requested` whether we already asked once (a second request shows no prompt, so a "no" then means denied).
pub fn screen_status(preflight: bool, live: bool, requested: bool) -> &'static str {
    if preflight {
        GRANTED
    } else if live {
        RESTART
    } else if requested {
        DENIED
    } else {
        NOT_DETERMINED
    }
}

/// Accessibility: AXIsProcessTrusted is live; before the first prompt a "no" is not yet a refusal.
pub fn ax_status(trusted: bool, requested: bool) -> &'static str {
    if trusted {
        GRANTED
    } else if requested {
        DENIED
    } else {
        NOT_DETERMINED
    }
}

/// Windows microphone privacy: the ConsentStore "Value" for microphone access overall and for desktop
/// ("NonPackaged") apps. Missing values mean the Windows default, which is allowed.
pub fn windows_mic(global: Option<&str>, desktop_apps: Option<&str>) -> &'static str {
    let deny = |v: Option<&str>| v.is_some_and(|v| v.eq_ignore_ascii_case("Deny"));
    if deny(global) || deny(desktop_apps) {
        DENIED
    } else {
        GRANTED
    }
}

/// Which grants became usable since the last read: the engine must restart to pick them up.
pub fn newly_granted(prev: Option<&Status>, next: &Status) -> Vec<&'static str> {
    let Some(prev) = prev else { return vec![] };
    let mut out = vec![];
    let pairs = [
        ("microphone", prev.microphone, next.microphone),
        ("accessibility", prev.accessibility, next.accessibility),
        ("screen_recording", prev.screen_recording, next.screen_recording),
    ];
    for (name, a, b) in pairs {
        if b == Some(GRANTED) && a != Some(GRANTED) {
            out.push(name);
        }
    }
    out
}

pub fn current(requested: &[String]) -> Status {
    let asked = |k: &str| requested.iter().any(|r| r == k);
    #[cfg(target_os = "macos")]
    {
        Status {
            os: "macos",
            microphone: Some(av_status(mac::mic_raw())),
            accessibility: Some(ax_status(mac::ax_trusted(false), asked("accessibility"))),
            screen_recording: Some(screen_status(mac::screen_preflight(), mac::screen_live(), asked("screen_recording"))),
        }
    }
    #[cfg(windows)]
    {
        let _ = asked;
        let (g, d) = win::mic_values();
        Status { os: "windows", microphone: Some(windows_mic(g.as_deref(), d.as_deref())), accessibility: None, screen_recording: None }
    }
    #[cfg(not(any(target_os = "macos", windows)))]
    {
        let _ = asked;
        Status { os: "other", microphone: None, accessibility: None, screen_recording: None }
    }
}

/// Ask for a permission from this process: the system prompt where there is one, and the matching pane.
/// Returns the pane to open afterwards (None: the prompt is enough).
pub fn request(kind: &str, already_asked: bool) -> Result<Option<&'static str>, String> {
    #[cfg(target_os = "macos")]
    {
        match kind {
            "screen_recording" => {
                // Adds Grounder Voice to the Screen & System Audio Recording list (and prompts the first time).
                mac::screen_request();
                Ok(Some("screen_recording"))
            }
            "accessibility" => {
                mac::ax_trusted(true);
                Ok(Some("accessibility"))
            }
            "microphone" => {
                let raw = mac::mic_raw();
                if raw == 0 && !already_asked {
                    mac::mic_request();
                    Ok(None)
                } else if raw == 3 {
                    Ok(None)
                } else {
                    Ok(Some("microphone"))
                }
            }
            _ => Err(format!("unknown permission {kind}")),
        }
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = already_asked;
        match kind {
            "microphone" => Ok(Some("microphone")),
            _ => Err(format!("{kind} does not apply on this OS")),
        }
    }
}

#[cfg(target_os = "macos")]
mod mac {
    use std::ffi::c_void;
    use tauri_nspanel::objc2::rc::Retained;
    use tauri_nspanel::objc2::runtime::{AnyClass, AnyObject, Bool};
    use tauri_nspanel::objc2::msg_send;
    use tauri_nspanel::objc2_foundation::{NSArray, NSDictionary, NSNumber, NSString};

    #[link(name = "CoreGraphics", kind = "framework")]
    extern "C" {
        fn CGPreflightScreenCaptureAccess() -> bool;
        fn CGRequestScreenCaptureAccess() -> bool;
        fn CGWindowListCopyWindowInfo(option: u32, relative_to: u32) -> *const c_void;
    }

    #[link(name = "ApplicationServices", kind = "framework")]
    extern "C" {
        fn AXIsProcessTrusted() -> bool;
        fn AXIsProcessTrustedWithOptions(options: *const c_void) -> bool;
        static kAXTrustedCheckOptionPrompt: *const c_void;
    }

    #[link(name = "AVFoundation", kind = "framework")]
    extern "C" {
        static AVMediaTypeAudio: *const AnyObject;
    }

    #[link(name = "CoreFoundation", kind = "framework")]
    extern "C" {
        fn CFRelease(cf: *const c_void);
    }

    pub fn screen_preflight() -> bool {
        unsafe { CGPreflightScreenCaptureAccess() }
    }

    pub fn screen_request() -> bool {
        unsafe { CGRequestScreenCaptureAccess() }
    }

    /// Other apps' window titles become readable as soon as Screen Recording is switched on, even before this
    /// process is relaunched. Window Server and Dock windows carry names regardless, so they don't count.
    pub fn screen_live() -> bool {
        const ON_SCREEN_ONLY: u32 = 1;
        const EXCLUDE_DESKTOP: u32 = 1 << 4;
        let me = std::process::id() as i64;
        unsafe {
            let arr = CGWindowListCopyWindowInfo(ON_SCREEN_ONLY | EXCLUDE_DESKTOP, 0);
            if arr.is_null() {
                return false;
            }
            let list = &*(arr as *const NSArray<NSDictionary<NSString, AnyObject>>);
            let (k_pid, k_name, k_owner) =
                (NSString::from_str("kCGWindowOwnerPID"), NSString::from_str("kCGWindowName"), NSString::from_str("kCGWindowOwnerName"));
            let mut live = false;
            for w in list.iter() {
                let pid: Option<Retained<AnyObject>> = w.objectForKey(&k_pid);
                let pid = pid.map(|p| {
                    let n = &*(Retained::as_ptr(&p) as *const NSNumber);
                    n.longLongValue()
                });
                if pid == Some(me) {
                    continue;
                }
                let owner: Option<Retained<AnyObject>> = w.objectForKey(&k_owner);
                let owner = owner.map(|o| (*(Retained::as_ptr(&o) as *const NSString)).to_string()).unwrap_or_default();
                if owner == "Window Server" || owner == "Dock" {
                    continue;
                }
                if w.objectForKey(&k_name).is_some() {
                    live = true;
                    break;
                }
            }
            CFRelease(arr);
            live
        }
    }

    pub fn ax_trusted(prompt: bool) -> bool {
        unsafe {
            if !prompt {
                return AXIsProcessTrusted();
            }
            let key = &*(kAXTrustedCheckOptionPrompt as *const NSString);
            let yes = NSNumber::new_bool(true);
            let dict = NSDictionary::<NSString, AnyObject>::from_slices(&[key], &[&*Retained::into_super(Retained::into_super(yes))]);
            AXIsProcessTrustedWithOptions(Retained::as_ptr(&dict) as *const c_void)
        }
    }

    fn device_class() -> Option<&'static AnyClass> {
        // Touch the framework symbol so AVFoundation is linked and its classes are registered.
        let _ = unsafe { AVMediaTypeAudio };
        AnyClass::get(c"AVCaptureDevice")
    }

    pub fn mic_raw() -> i64 {
        let Some(cls) = device_class() else { return 0 };
        unsafe {
            let status: isize = msg_send![cls, authorizationStatusForMediaType: AVMediaTypeAudio];
            status as i64
        }
    }

    pub fn mic_request() {
        let Some(cls) = device_class() else { return };
        let handler = block2::RcBlock::new(|_granted: Bool| {});
        unsafe {
            let _: () = msg_send![cls, requestAccessForMediaType: AVMediaTypeAudio, completionHandler: &*handler];
        }
    }
}

#[cfg(windows)]
mod win {
    /// HKCU ConsentStore values for microphone access, overall and for desktop apps.
    pub fn mic_values() -> (Option<String>, Option<String>) {
        const BASE: &str = r"HKCU\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone";
        (reg_value(BASE), reg_value(&format!(r"{BASE}\NonPackaged")))
    }

    fn reg_value(key: &str) -> Option<String> {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let out = std::process::Command::new("reg")
            .args(["query", key, "/v", "Value"])
            .creation_flags(CREATE_NO_WINDOW)
            .output()
            .ok()?;
        let text = String::from_utf8_lossy(&out.stdout);
        text.lines().find_map(|l| {
            let mut parts = l.split_whitespace();
            (parts.next()? == "Value").then(|| parts.nth(1).map(str::to_string)).flatten()
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn microphone_status_mapping() {
        assert_eq!(av_status(0), NOT_DETERMINED);
        assert_eq!(av_status(1), DENIED, "restricted by policy counts as denied");
        assert_eq!(av_status(2), DENIED);
        assert_eq!(av_status(3), GRANTED);
        assert_eq!(av_status(99), NOT_DETERMINED);
    }

    #[test]
    fn screen_recording_mapping() {
        assert_eq!(screen_status(true, true, true), GRANTED);
        assert_eq!(screen_status(true, false, false), GRANTED);
        assert_eq!(screen_status(false, true, true), RESTART, "switched on, this process needs a relaunch");
        assert_eq!(screen_status(false, false, true), DENIED);
        assert_eq!(screen_status(false, false, false), NOT_DETERMINED);
    }

    #[test]
    fn accessibility_mapping() {
        assert_eq!(ax_status(true, false), GRANTED);
        assert_eq!(ax_status(false, true), DENIED);
        assert_eq!(ax_status(false, false), NOT_DETERMINED);
    }

    #[test]
    fn windows_microphone_mapping() {
        assert_eq!(windows_mic(None, None), GRANTED, "Windows default is allowed");
        assert_eq!(windows_mic(Some("Allow"), Some("Allow")), GRANTED);
        assert_eq!(windows_mic(Some("Deny"), None), DENIED);
        assert_eq!(windows_mic(Some("Allow"), Some("Deny")), DENIED, "desktop apps switched off");
    }

    #[test]
    fn reset_targets_only_the_requested_service() {
        assert_eq!(reset_service("accessibility"), Some("Accessibility"));
        assert_eq!(reset_service("screen_recording"), Some("ScreenCapture"));
        assert_eq!(reset_service("microphone"), None, "microphone cannot be reset");
        assert_eq!(reset_service("Accessibility"), None);
    }

    #[test]
    fn grants_that_need_an_engine_restart() {
        let s = |m, a, r| Status { os: "macos", microphone: Some(m), accessibility: Some(a), screen_recording: Some(r) };
        let before = s(NOT_DETERMINED, DENIED, NOT_DETERMINED);
        assert!(newly_granted(None, &before).is_empty(), "the first read is not a change");
        assert_eq!(newly_granted(Some(&before), &s(GRANTED, GRANTED, RESTART)), vec!["microphone", "accessibility"]);
        assert!(newly_granted(Some(&s(GRANTED, GRANTED, GRANTED)), &s(GRANTED, GRANTED, GRANTED)).is_empty());
    }
}
