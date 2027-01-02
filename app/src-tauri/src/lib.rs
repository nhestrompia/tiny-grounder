//! Grounder Voice app shell: tray, global hotkey, the island panel, Settings and First-run windows, and the
//! engine sidecar's lifecycle. The engine connection itself lives in the panel webview (src/lib/client.ts).

mod engine;
mod notch;
mod panel;
mod perms;
mod settings;
mod sys;

use engine::{Endpoint, Engine, EngineStatus};
use panel::{HitRect, HitRects};
use serde::Serialize;
use settings::AppSettings;
use std::path::PathBuf;
use std::str::FromStr;
use std::sync::Mutex;
use std::time::Duration;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Emitter, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_autostart::ManagerExt as _;
use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut, ShortcutState};

struct AppState {
    settings_path: PathBuf,
    settings: Mutex<AppSettings>,
    mock_engine: bool,
    hotkey: Mutex<Option<Shortcut>>,
    esc_registered: Mutex<bool>,
}

fn esc_shortcut() -> Shortcut {
    Shortcut::from_str("Escape").expect("Escape parses")
}

#[derive(Serialize)]
struct Boot {
    mock_engine: bool,
    engine: EngineStatus,
    /// A developer build (app-dev.json): the VM target is the default and this computer needs a confirmation.
    dev_target: Option<String>,
    local_confirmed: bool,
    log_dir: Option<String>,
}

#[tauri::command]
fn app_boot(state: tauri::State<AppState>, engine: tauri::State<Engine>) -> Boot {
    Boot {
        mock_engine: state.mock_engine,
        engine: engine.status.lock().unwrap().clone(),
        dev_target: engine.dev.as_ref().map(|d| d.default_target.clone().unwrap_or_else(|| "win-vm".into())),
        local_confirmed: state.settings.lock().unwrap().local_confirmed,
        log_dir: engine::log_dir().map(|p| p.display().to_string()),
    }
}

/// Settings → Control → "This computer", after the user confirmed the warning (or went back to a VM).
/// In a developer build the engine runs with `--no-local` until then, so it is restarted without it.
#[tauri::command]
fn confirm_local_target(app: AppHandle, state: tauri::State<AppState>, confirmed: bool) -> Result<(), String> {
    let next = {
        let mut s = state.settings.lock().unwrap();
        if s.local_confirmed == confirmed {
            return Ok(());
        }
        s.local_confirmed = confirmed;
        s.clone()
    };
    next.save(&state.settings_path).map_err(|e| format!("Could not save settings: {e}"))?;
    let engine = app.state::<Engine>();
    engine.set_local_confirmed(confirmed);
    if confirmed && engine.dev.is_some() && !state.mock_engine {
        let h = app.clone();
        std::thread::spawn(move || {
            let st = h.state::<Engine>().restart(std::time::Duration::from_millis(1500));
            eprintln!("engine restarted for the local target: {st:?}");
        });
    }
    Ok(())
}

/// Last permission read, to notice grants (the engine restarts to pick them up).
#[derive(Default)]
struct LastPerms(Mutex<Option<perms::Status>>);

#[tauri::command]
fn permission_status(app: AppHandle, state: tauri::State<AppState>, last: tauri::State<LastPerms>) -> perms::Status {
    let requested = state.settings.lock().unwrap().permissions_requested.clone();
    let next = perms::current(&requested);
    let mut prev = last.0.lock().unwrap();
    let granted = perms::newly_granted(prev.as_ref(), &next);
    *prev = Some(next.clone());
    if !granted.is_empty() && !state.mock_engine {
        // The engine has no setup-refresh command: restart it so its checks (and the island) see the grant.
        let h = app.clone();
        std::thread::spawn(move || {
            let st = h.state::<Engine>().restart(Duration::from_millis(1500));
            eprintln!("engine restarted after granting {granted:?}: {st:?}");
        });
    }
    next
}

/// Ask for a permission from the app process (the one macOS holds responsible; the engine inherits the grant).
#[tauri::command]
fn request_permission(state: tauri::State<AppState>, kind: String) -> Result<(), String> {
    if !matches!(kind.as_str(), "microphone" | "accessibility" | "screen_recording") {
        return Err(format!("unknown permission {kind}"));
    }
    let asked = {
        let mut s = state.settings.lock().unwrap();
        let asked = s.permissions_requested.iter().any(|k| k == &kind);
        if !asked {
            let prev = s.permissions_requested.clone();
            s.permissions_requested.push(kind.clone());
            if let Err(e) = s.save(&state.settings_path) {
                s.permissions_requested = prev;
                return Err(format!("Could not save settings: {e}"));
            }
        }
        asked
    };
    if let Some(pane) = perms::request(&kind, asked)? {
        let url = sys::privacy_url(pane).ok_or("unknown pane")?;
        sys::open_url(url).map_err(|e| e.to_string())?;
    }
    Ok(())
}

/// Run the reset command for one kind's TCC service. Kept separate so tests can verify the mapping and the
/// failure path with a fake runner, never by resetting real permissions on the machine running the tests.
fn run_reset(
    run: &mut dyn FnMut(&str, &str) -> Result<(), String>,
    kind: &str,
    bundle_id: &str,
) -> Result<(), String> {
    let service = perms::reset_service(kind).ok_or("only Accessibility and Screen Recording can be reset")?;
    run(service, bundle_id)
}

/// Drop only the permission whose switch was cleared, so the next request prompts again without changing the
/// other permission's asked/denied state.
fn forget_requested_permission(requested: &mut Vec<String>, kind: &str) {
    requested.retain(|k| k != kind);
}

#[cfg(target_os = "macos")]
fn tccutil_reset(service: &str, bundle_id: &str) -> Result<(), String> {
    let out = std::process::Command::new("/usr/bin/tccutil")
        .args(["reset", service, bundle_id])
        .output()
        .map_err(|e| format!("Could not run tccutil: {e}"))?;
    if out.status.success() {
        Ok(())
    } else {
        let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
        let detail = if stderr.is_empty() { format!("exit status {}", out.status) } else { stderr };
        Err(format!("tccutil reset {service}: {detail}"))
    }
}

#[cfg(not(target_os = "macos"))]
fn tccutil_reset(_service: &str, _bundle_id: &str) -> Result<(), String> {
    Err("resetting permissions is only supported on macOS".into())
}

/// Clear a switch that no longer matches this build, then ask again. Unsigned (ad-hoc) builds are keyed by code
/// hash, so after a rebuild System Settings can show Grounder Voice switched on while macOS still says "not trusted".
/// Only the requested permission is reset; a failed reset is reported and leaves settings untouched.
#[tauri::command]
fn reset_permission(app: AppHandle, state: tauri::State<AppState>, kind: String) -> Result<(), String> {
    let id = app.config().identifier.clone();
    run_reset(&mut tccutil_reset, &kind, &id)?;
    {
        let mut s = state.settings.lock().unwrap();
        let prev = s.permissions_requested.clone();
        forget_requested_permission(&mut s.permissions_requested, &kind);
        if let Err(e) = s.save(&state.settings_path) {
            s.permissions_requested = prev;
            return Err(format!("Could not save settings: {e}"));
        }
    }
    request_permission(state, kind)
}

/// Quit and start again, so a grant that only applies at launch (Screen Recording) takes effect for the app and
/// its engine.
#[tauri::command]
fn relaunch_app(app: AppHandle) {
    #[cfg(target_os = "macos")]
    if let Some(bundle) = std::env::current_exe().ok().and_then(|p| p.ancestors().nth(3).map(|b| b.to_path_buf())) {
        if bundle.extension().is_some_and(|e| e == "app") {
            // Wait for this process to exit (single instance), then open the bundle again.
            let script = format!("while kill -0 {} 2>/dev/null; do sleep 0.2; done; open \"$1\"", std::process::id());
            let _ = std::process::Command::new("/bin/sh").args(["-c", &script, "sh"]).arg(&bundle).spawn();
            quit(&app);
            return;
        }
    }
    let _ = app.emit_to(panel::LABEL, "before-quit", ());
    std::thread::sleep(Duration::from_millis(400));
    app.state::<Engine>().stop(Duration::from_millis(1500));
    app.restart();
}

#[tauri::command]
fn engine_health(engine: tauri::State<Engine>) -> engine::EngineHealth {
    engine.health()
}

/// First-run's Retry: start the engine again with a fresh crash budget.
#[tauri::command]
fn restart_engine(app: AppHandle, state: tauri::State<AppState>) {
    if state.mock_engine {
        return;
    }
    let h = app.clone();
    std::thread::spawn(move || {
        let st = h.state::<Engine>().restart(Duration::from_millis(1500));
        eprintln!("engine restarted by the user: {st:?}");
    });
}

/// Show engine.log in Finder / Explorer.
#[tauri::command]
fn reveal_engine_log() -> Result<(), String> {
    let p = engine::log_dir().ok_or("no log folder")?.join("engine.log");
    #[cfg(target_os = "macos")]
    let r = std::process::Command::new("open").arg("-R").arg(&p).spawn();
    #[cfg(windows)]
    let r = std::process::Command::new("explorer.exe").arg(format!("/select,{}", p.display())).spawn();
    #[cfg(not(any(target_os = "macos", windows)))]
    let r = std::process::Command::new("xdg-open").arg(p.parent().unwrap_or(&p)).spawn();
    r.map(|_| ()).map_err(|e| e.to_string())
}

#[tauri::command]
fn engine_endpoint(engine: tauri::State<Engine>) -> Option<Endpoint> {
    engine.endpoint()
}

#[tauri::command]
fn get_app_settings(state: tauri::State<AppState>) -> AppSettings {
    state.settings.lock().unwrap().clone()
}

#[tauri::command]
fn set_app_settings(app: AppHandle, state: tauri::State<AppState>, settings: AppSettings) -> Result<AppSettings, String> {
    let mut next = settings.sanitized();
    let prev = state.settings.lock().unwrap().clone();
    next.local_confirmed = prev.local_confirmed; // only confirm_local_target changes it
    next.permissions_requested = prev.permissions_requested.clone(); // only request_permission changes it
    if next.hotkey != prev.hotkey {
        register_hotkey(&app, &state, &next.hotkey).map_err(|e| format!("That shortcut is not available: {e}"))?;
    }
    if next.launch_at_login != prev.launch_at_login {
        let al = app.autolaunch();
        let r = if next.launch_at_login { al.enable() } else { al.disable() };
        r.map_err(|e| format!("Could not change the login item: {e}"))?;
    }
    next.save(&state.settings_path).map_err(|e| e.to_string())?;
    *state.settings.lock().unwrap() = next.clone();
    let _ = app.emit_to(panel::LABEL, "app-settings", &next);
    Ok(next)
}

/// Re-attach the island to the notch (or the top edge) and tell the webview when the geometry changed
/// (a display was plugged in, the resolution changed, the lid closed). Main thread only.
pub(crate) fn reposition_panel<R: tauri::Runtime>(app: &AppHandle<R>) {
    if let Some(w) = app.get_webview_window(panel::LABEL) {
        if let Some(g) = panel::position(&w) {
            let _ = app.emit_to(panel::LABEL, "island-geometry", g);
        }
    }
}

#[tauri::command]
fn island_geometry(geo: tauri::State<panel::CurrentGeometry>) -> Option<notch::Geometry> {
    *geo.0.lock().unwrap()
}

#[tauri::command]
fn set_hit_rects(rects: Vec<HitRect>, hit: tauri::State<HitRects>) {
    *hit.0.lock().unwrap() = rects;
}

/// Esc is grabbed globally only while a task runs, so it never eats Esc in other apps otherwise.
#[tauri::command]
fn set_panel_busy(app: AppHandle, state: tauri::State<AppState>, busy: bool) {
    let mut reg = state.esc_registered.lock().unwrap();
    if busy == *reg {
        return;
    }
    let gs = app.global_shortcut();
    let ok = if busy { gs.register(esc_shortcut()).is_ok() } else { gs.unregister(esc_shortcut()).is_ok() };
    if ok {
        *reg = busy;
    }
}

/// Settings records a new hotkey: release the current one so the keypress reaches the window.
#[tauri::command]
fn pause_hotkey(app: AppHandle, state: tauri::State<AppState>, paused: bool) {
    let cur = state.hotkey.lock().unwrap().clone();
    if let Some(s) = cur {
        let gs = app.global_shortcut();
        let _ = if paused { gs.unregister(s) } else { gs.register(s) };
    }
}

#[tauri::command]
fn system_info(app: AppHandle) -> sys::SystemInfo {
    sys::SystemInfo {
        os: sys::os_name(),
        arch: std::env::consts::ARCH,
        total_ram_gb: sys::total_ram_bytes() as f64 / (1u64 << 30) as f64,
        app_version: app.package_info().version.to_string(),
        default_hotkey: settings::DEFAULT_HOTKEY,
    }
}

#[tauri::command]
fn open_privacy_pane(pane: String) -> Result<(), String> {
    let url = sys::privacy_url(&pane).ok_or("unknown pane")?;
    sys::open_url(url).map_err(|e| e.to_string())
}

#[tauri::command]
fn open_window(app: AppHandle, label: String) -> Result<(), String> {
    show_window(&app, &label).map_err(|e| e.to_string())
}

#[tauri::command]
fn close_window(app: AppHandle, label: String) {
    if label == panel::LABEL {
        return;
    }
    if let Some(w) = app.get_webview_window(&label) {
        let _ = w.close();
    }
}

fn show_window(app: &AppHandle, label: &str) -> tauri::Result<()> {
    if let Some(w) = app.get_webview_window(label) {
        w.show()?;
        w.set_focus()?;
        return Ok(());
    }
    let (title, url, w, h) = match label {
        "settings" => ("Grounder Voice Settings", "settings.html", 420.0, 500.0),
        "setup" => ("Set up Grounder Voice", "setup.html", 440.0, 400.0),
        _ => return Ok(()),
    };
    let win = WebviewWindowBuilder::new(app, label, WebviewUrl::App(url.into()))
        .title(title)
        .inner_size(w, h)
        .min_inner_size(400.0, 340.0)
        .center()
        .focused(true)
        .build()?;
    win.set_focus()?;
    Ok(())
}

fn register_hotkey(app: &AppHandle, state: &AppState, accel: &str) -> Result<(), String> {
    let new = Shortcut::from_str(accel).map_err(|e| e.to_string())?;
    let gs = app.global_shortcut();
    let mut cur = state.hotkey.lock().unwrap();
    if let Some(old) = cur.take() {
        let _ = gs.unregister(old);
    }
    match gs.register(new) {
        Ok(()) => {
            *cur = Some(new);
            Ok(())
        }
        Err(e) => {
            // Put the old one back so the user is never left without a hotkey.
            let fallback = state.settings.lock().unwrap().hotkey.clone();
            if let Ok(old) = Shortcut::from_str(&fallback) {
                if gs.register(old).is_ok() {
                    *cur = Some(old);
                }
            }
            Err(e.to_string())
        }
    }
}

fn quit(app: &AppHandle) {
    // Ask the engine to shut down over the protocol, then make sure the sidecar is gone.
    let _ = app.emit_to(panel::LABEL, "before-quit", ());
    let app = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(400));
        app.state::<Engine>().stop(Duration::from_millis(1500));
        app.exit(0);
    });
}

fn build_tray(app: &AppHandle) -> tauri::Result<()> {
    let listen = MenuItem::with_id(app, "listen", "Listen", true, None::<&str>)?;
    let settings = MenuItem::with_id(app, "settings", "Settings…", true, None::<&str>)?;
    let quit_item = MenuItem::with_id(app, "quit", "Quit Grounder Voice", true, None::<&str>)?;
    let sep = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(app, &[&listen, &settings, &sep, &quit_item])?;
    let icon = tauri::image::Image::from_bytes(include_bytes!("../icons/tray.png"))?;
    TrayIconBuilder::with_id("main")
        .icon_templated(icon)
        .tooltip("Grounder Voice")
        .menu(&menu)
        .show_menu_on_left_click(true)
        .on_menu_event(|app, ev| match ev.id().as_ref() {
            "listen" => {
                let _ = app.emit_to(panel::LABEL, "tray", serde_json::json!({ "action": "listen" }));
            }
            "settings" => {
                let _ = show_window(app, "settings");
            }
            "quit" => quit(app),
            _ => {}
        })
        .build(app)?;
    Ok(())
}

/// `grounder-voice-app --print-engine-command`: print how the engine would be started (no windows, no engine) and
/// exit. For checking a developer build from a terminal.
fn print_engine_command() {
    let dev = engine::load_dev_config();
    let exe = std::env::current_exe().ok();
    // The bundle's resources: Contents/Resources on macOS, the install dir on Windows.
    let res = exe.as_ref().and_then(|e| e.parent()).map(|d| {
        if cfg!(target_os = "macos") {
            d.join("../Resources")
        } else {
            d.to_path_buf()
        }
    });
    let settings = dirs::config_dir()
        .map(|d| settings::settings_path(d.join("dev.tinygrounder.voice")))
        .map(|p| AppSettings::load(&p))
        .unwrap_or_default();
    let argv = engine::engine_command(res.as_deref(), dev.as_ref(), std::env::var_os("GROUNDER_VOICE_ENGINE"));
    let args = engine::serve_args(std::process::id(), dev.as_ref(), settings.local_confirmed, false);
    let out = serde_json::json!({
        "engine": argv,
        "serve_args": args,
        "developer_build": dev.is_some(),
        "default_target": dev.as_ref().and_then(|d| d.default_target.clone()),
        "env_keys": dev.as_ref().map(|d| d.env.keys().cloned().collect::<Vec<_>>()),
        "local_confirmed": settings.local_confirmed,
        "state_dir": engine::state_dir(),
        "engine_log": engine::log_dir().map(|d| d.join("engine.log")),
    });
    println!("{}", serde_json::to_string_pretty(&out).unwrap_or_default());
}

pub fn run() {
    if std::env::args().any(|a| a == "--print-engine-command") {
        print_engine_command();
        return;
    }
    let mock_engine =
        std::env::args().any(|a| a == "--mock-engine") || std::env::var("GROUNDER_VOICE_MOCK").as_deref() == Ok("1");

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            let _ = show_window(app, "settings");
        }))
        .plugin(tauri_plugin_autostart::init(tauri_plugin_autostart::MacosLauncher::LaunchAgent, None))
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, shortcut, event| {
                    let pressed = event.state() == ShortcutState::Pressed;
                    if *shortcut == esc_shortcut() {
                        if pressed {
                            let _ = app.emit_to(panel::LABEL, "esc", ());
                        }
                        return;
                    }
                    if pressed {
                        reposition_panel(app);
                    }
                    let state = if pressed { "pressed" } else { "released" };
                    let _ = app.emit_to(panel::LABEL, "hotkey", serde_json::json!({ "state": state }));
                })
                .build(),
        )
        .plugin(tauri_nspanel_plugin())
        .manage(Engine::new())
        .manage(HitRects::default())
        .manage(panel::CurrentGeometry::default())
        .manage(LastPerms::default())
        .invoke_handler(tauri::generate_handler![
            app_boot,
            island_geometry,
            permission_status,
            engine_health,
            restart_engine,
            reveal_engine_log,
            request_permission,
            reset_permission,
            relaunch_app,
            confirm_local_target,
            engine_endpoint,
            get_app_settings,
            set_app_settings,
            set_hit_rects,
            set_panel_busy,
            pause_hotkey,
            system_info,
            open_privacy_pane,
            open_window,
            close_window
        ])
        .setup(move |app| {
            #[cfg(target_os = "macos")]
            app.set_activation_policy(tauri::ActivationPolicy::Accessory);

            let settings_path = settings::settings_path(app.path().app_config_dir()?);
            let s = AppSettings::load(&settings_path);
            let state = AppState {
                settings_path,
                settings: Mutex::new(s.clone()),
                mock_engine,
                hotkey: Mutex::new(None),
                esc_registered: Mutex::new(false),
            };
            let handle = app.handle().clone();
            if let Err(e) = register_hotkey(&handle, &state, &s.hotkey) {
                eprintln!("hotkey {} not registered: {e}", s.hotkey);
            }
            app.manage(state);

            let engine = app.state::<Engine>();
            engine.configure(app.path().resource_dir().ok(), s.local_confirmed);
            if mock_engine {
                engine.set_mock();
            } else {
                let st = engine.ensure_started();
                eprintln!("engine: {st:?}");
            }

            build_tray(&handle)?;
            let win = panel::create(&handle)?;
            panel::position(&win);
            panel::show(&win);
            panel::start_hit_test(handle.clone());

            if !s.first_run_done {
                show_window(&handle, "setup")?;
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Grounder Voice");

    app.run(|app, event| {
        if let RunEvent::Exit = event {
            app.state::<Engine>().stop(Duration::from_millis(0));
        }
        // Closing Settings or First-run must not quit a tray app.
        if let RunEvent::ExitRequested { api, code, .. } = event {
            if code.is_none() {
                api.prevent_exit();
            }
        }
    });
}

#[cfg(target_os = "macos")]
fn tauri_nspanel_plugin() -> tauri::plugin::TauriPlugin<tauri::Wry> {
    tauri_nspanel::init()
}

#[cfg(not(target_os = "macos"))]
fn tauri_nspanel_plugin() -> tauri::plugin::TauriPlugin<tauri::Wry> {
    tauri::plugin::Builder::new("nspanel-noop").build()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reset_clears_only_the_requested_permission() {
        let mut requested = vec!["microphone".to_string(), "accessibility".to_string(), "screen_recording".to_string()];
        forget_requested_permission(&mut requested, "accessibility");
        assert_eq!(requested, ["microphone", "screen_recording"]);
        forget_requested_permission(&mut requested, "screen_recording");
        assert_eq!(requested, ["microphone"]);
    }

    #[test]
    fn reset_failure_is_reported_and_never_runs_for_other_services() {
        let calls = std::cell::RefCell::new(Vec::<String>::new());
        let mut fail = |service: &str, id: &str| {
            calls.borrow_mut().push(format!("{service}:{id}"));
            Err("tccutil reset failed".to_string())
        };
        let err = run_reset(&mut fail, "screen_recording", "dev.tinygrounder.voice").unwrap_err();
        assert_eq!(err, "tccutil reset failed");
        assert_eq!(calls.borrow().as_slice(), ["ScreenCapture:dev.tinygrounder.voice"], "only the requested service is touched");
        assert!(run_reset(&mut fail, "microphone", "dev.tinygrounder.voice").is_err());
        assert_eq!(calls.borrow().len(), 1, "microphone has no reset service");

        let mut ok = |service: &str, id: &str| {
            calls.borrow_mut().push(format!("{service}:{id}"));
            Ok(())
        };
        run_reset(&mut ok, "accessibility", "dev.tinygrounder.voice").unwrap();
        assert_eq!(calls.borrow().last().map(String::as_str), Some("Accessibility:dev.tinygrounder.voice"));
    }
}
