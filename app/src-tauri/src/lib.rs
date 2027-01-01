//! Grounder Voice app shell: tray, global hotkey, the island panel, Settings and First-run windows, and the
//! engine sidecar's lifecycle. The engine connection itself lives in the panel webview (src/lib/client.ts).

mod engine;
mod panel;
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
}

#[tauri::command]
fn app_boot(state: tauri::State<AppState>, engine: tauri::State<Engine>) -> Boot {
    Boot { mock_engine: state.mock_engine, engine: engine.status.lock().unwrap().clone() }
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
    let next = settings.sanitized();
    let prev = state.settings.lock().unwrap().clone();
    if next.hotkey != prev.hotkey {
        register_hotkey(&app, &state, &next.hotkey).map_err(|e| format!("That shortcut is not available: {e}"))?;
    }
    if next.launch_at_login != prev.launch_at_login {
        let al = app.autolaunch();
        let r = if next.launch_at_login { al.enable() } else { al.disable() };
        r.map_err(|e| format!("Could not change the login item: {e}"))?;
    }
    if next.panel_position != prev.panel_position {
        if let Some(w) = app.get_webview_window(panel::LABEL) {
            panel::position(&w, &next.panel_position);
        }
    }
    next.save(&state.settings_path).map_err(|e| e.to_string())?;
    *state.settings.lock().unwrap() = next.clone();
    let _ = app.emit_to(panel::LABEL, "app-settings", &next);
    Ok(next)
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
        "settings" => ("Grounder Voice Settings", "settings.html", 600.0, 720.0),
        "setup" => ("Set up Grounder Voice", "setup.html", 600.0, 660.0),
        _ => return Ok(()),
    };
    let win = WebviewWindowBuilder::new(app, label, WebviewUrl::App(url.into()))
        .title(title)
        .inner_size(w, h)
        .min_inner_size(480.0, 480.0)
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

pub fn run() {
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
                        if let (Some(w), Some(st)) = (app.get_webview_window(panel::LABEL), app.try_state::<AppState>()) {
                            let pos = st.settings.lock().unwrap().panel_position.clone();
                            panel::position(&w, &pos);
                        }
                    }
                    let state = if pressed { "pressed" } else { "released" };
                    let _ = app.emit_to(panel::LABEL, "hotkey", serde_json::json!({ "state": state }));
                })
                .build(),
        )
        .plugin(tauri_nspanel_plugin())
        .manage(Engine::new())
        .manage(HitRects::default())
        .invoke_handler(tauri::generate_handler![
            app_boot,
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
            if mock_engine {
                engine.set_mock();
            } else {
                let st = engine.ensure_started();
                eprintln!("engine: {st:?}");
            }

            build_tray(&handle)?;
            let win = panel::create(&handle)?;
            panel::position(&win, &s.panel_position);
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
