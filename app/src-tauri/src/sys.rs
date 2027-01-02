//! Small OS queries: total RAM and the privacy panes the first-run window opens.

use serde::Serialize;

#[derive(Debug, Serialize)]
pub struct SystemInfo {
    pub os: &'static str,
    pub arch: &'static str,
    pub total_ram_gb: f64,
    pub app_version: String,
    pub default_hotkey: &'static str,
}

pub fn os_name() -> &'static str {
    if cfg!(target_os = "macos") {
        "macos"
    } else if cfg!(windows) {
        "windows"
    } else {
        "linux"
    }
}

pub fn total_ram_bytes() -> u64 {
    #[cfg(target_os = "macos")]
    unsafe {
        let mut v: u64 = 0;
        let mut len = std::mem::size_of::<u64>();
        let name = b"hw.memsize\0";
        if libc::sysctlbyname(name.as_ptr() as *const _, &mut v as *mut u64 as *mut _, &mut len, std::ptr::null_mut(), 0)
            == 0
        {
            return v;
        }
        0
    }
    #[cfg(windows)]
    unsafe {
        use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
        let mut m: MEMORYSTATUSEX = std::mem::zeroed();
        m.dwLength = std::mem::size_of::<MEMORYSTATUSEX>() as u32;
        if GlobalMemoryStatusEx(&mut m) != 0 {
            return m.ullTotalPhys;
        }
        0
    }
    #[cfg(not(any(target_os = "macos", windows)))]
    {
        0
    }
}

/// Only these URLs can be opened; the webview passes a pane name, never a URL.
pub fn privacy_url(pane: &str) -> Option<&'static str> {
    if cfg!(target_os = "macos") {
        match pane {
            "microphone" => Some("x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"),
            "accessibility" => Some("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"),
            "screen_recording" => Some("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"),
            _ => None,
        }
    } else if cfg!(windows) {
        match pane {
            "microphone" => Some("ms-settings:privacy-microphone"),
            _ => None,
        }
    } else {
        None
    }
}

pub fn open_url(url: &str) -> std::io::Result<()> {
    #[cfg(target_os = "macos")]
    let mut cmd = std::process::Command::new("open");
    #[cfg(windows)]
    let mut cmd = std::process::Command::new("explorer.exe");
    #[cfg(not(any(target_os = "macos", windows)))]
    let mut cmd = std::process::Command::new("xdg-open");
    cmd.arg(url).spawn().map(|_| ())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ram_is_reported() {
        if cfg!(any(target_os = "macos", windows)) {
            assert!(total_ram_bytes() > 1 << 30);
        }
    }

    #[test]
    fn panes_are_allowlisted() {
        assert!(privacy_url("file:///etc/passwd").is_none());
        assert!(privacy_url("../../x").is_none());
        if cfg!(target_os = "macos") {
            assert!(privacy_url("screen_recording").unwrap().ends_with("Privacy_ScreenCapture"));
        }
    }
}
