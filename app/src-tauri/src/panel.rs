//! The island window: borderless, transparent, always on top, never focused, click-through except over the
//! island itself.
//!
//! macOS: converted to a non-activating NSPanel (tauri-nspanel), joins all Spaces and full-screen apps, hidden
//! from screen capture so the agent never sees its own island.
//! Windows: WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW (no Alt-Tab, no taskbar), shown without activation, excluded
//! from capture.
//! Placement: flush with the top of the screen, centred on the MacBook notch (see notch.rs).
//! Both: a 40 ms cursor poll flips "ignore cursor events" on when the pointer leaves the island's rect, which
//! the webview reports with `set_hit_rects`.

use serde::Deserialize;
use std::sync::Mutex;
use std::time::Duration;
use crate::notch;
use tauri::{AppHandle, LogicalPosition, LogicalSize, Manager, PhysicalPosition, Runtime, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

pub const LABEL: &str = "panel";
/// Fixed window size; the island animates inside it.
pub const WIDTH: f64 = 480.0;
pub const HEIGHT: f64 = 240.0;

#[derive(Debug, Clone, Copy, Deserialize, PartialEq)]
pub struct HitRect {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}

/// Island rects in logical px relative to the window.
#[derive(Default)]
pub struct HitRects(pub Mutex<Vec<HitRect>>);

#[cfg(target_os = "macos")]
tauri_nspanel::tauri_panel! {
    panel!(IslandPanel {
        config: {
            can_become_key_window: false,
            can_become_main_window: false,
            is_floating_panel: true
        }
    })
}

/// `GROUNDER_VOICE_ALLOW_CAPTURE=1` keeps the island visible to screenshots (VM UI tests only).
pub fn allow_capture() -> bool {
    std::env::var("GROUNDER_VOICE_ALLOW_CAPTURE").as_deref() == Ok("1")
}

pub fn create(app: &AppHandle<tauri::Wry>) -> tauri::Result<WebviewWindow<tauri::Wry>> {
    let win = WebviewWindowBuilder::new(app, LABEL, WebviewUrl::App("panel.html".into()))
        .title("Grounder island")
        .inner_size(WIDTH, HEIGHT)
        .resizable(false)
        .decorations(false)
        .transparent(true)
        .shadow(false)
        .always_on_top(true)
        .skip_taskbar(true)
        .focused(false)
        .visible(false)
        .accept_first_mouse(true)
        .visible_on_all_workspaces(true)
        .build()?;
    let _ = win.set_ignore_cursor_events(true);

    #[cfg(target_os = "macos")]
    macos::make_panel(&win)?;
    #[cfg(windows)]
    windows::no_activate(&win);

    Ok(win)
}

/// Show without taking focus.
pub fn show<R: Runtime>(win: &WebviewWindow<R>) {
    #[cfg(target_os = "macos")]
    {
        use tauri_nspanel::ManagerExt;
        if let Ok(p) = win.app_handle().get_webview_panel(LABEL) {
            p.show();
            return;
        }
    }
    #[cfg(windows)]
    {
        windows::show_no_activate(win);
        return;
    }
    #[allow(unreachable_code)]
    {
        let _ = win.show();
    }
}

/// Where the island sits now; the webview draws the shape from it (`island_geometry`, `island-geometry`).
#[derive(Default)]
pub struct CurrentGeometry(pub Mutex<Option<notch::Geometry>>);

/// Attach the window to the notch (macOS, else the top-centre of the menu bar) or to the top edge of the
/// primary monitor (Windows). Returns the geometry when it changed.
pub fn position<R: Runtime>(win: &WebviewWindow<R>) -> Option<notch::Geometry> {
    let app = win.app_handle();
    let _ = win.set_size(LogicalSize::new(WIDTH, HEIGHT));
    #[cfg(target_os = "macos")]
    let mac = notch::current_mac();
    #[cfg(not(target_os = "macos"))]
    let mac: Option<notch::Geometry> = None;
    let g = if let Some(g) = mac {
        let (x, y) = notch::window_origin(&g, WIDTH);
        // macOS logical coordinates are points, the same space NSScreen reports.
        let _ = win.set_position(LogicalPosition::new(x, y));
        g
    } else {
        let m = app.primary_monitor().ok().flatten()?;
        let scale = m.scale_factor();
        let (px, py) = (m.position().x as f64, m.position().y as f64);
        let (sw, sh) = (m.size().width as f64 / scale, m.size().height as f64 / scale);
        let g = notch::edge_geometry(px / scale, py / scale, sw, sh);
        let (x, _) = notch::window_origin(&g, WIDTH);
        let phys_x = px + (x - g.screen_x) * scale;
        let _ = win.set_position(PhysicalPosition::new(phys_x.round() as i32, py.round() as i32));
        g
    };
    let st = app.state::<CurrentGeometry>();
    let mut cur = st.0.lock().ok()?;
    if cur.as_ref() == Some(&g) {
        return None;
    }
    *cur = Some(g);
    Some(g)
}

/// Poll the cursor and make the window click-through outside the island. Runs for the app's lifetime.
pub fn start_hit_test<R: Runtime>(app: AppHandle<R>) {
    std::thread::spawn(move || {
        let mut ignoring = true;
        let mut tick: u32 = 0;
        loop {
            std::thread::sleep(Duration::from_millis(40));
            tick = tick.wrapping_add(1);
            // Every 2 s, follow display changes (NSScreen is main-thread only).
            if tick % 50 == 0 {
                let a = app.clone();
                let _ = app.run_on_main_thread(move || crate::reposition_panel(&a));
            }
            let Some(win) = app.get_webview_window(LABEL) else { continue };
            let inside = (|| {
                let cur = app.cursor_position().ok()?;
                let pos = win.outer_position().ok()?;
                let scale = win.scale_factor().ok()?;
                let lx = (cur.x - pos.x as f64) / scale;
                let ly = (cur.y - pos.y as f64) / scale;
                let rects = app.state::<HitRects>();
                let rects = rects.0.lock().ok()?;
                Some(rects.iter().any(|r| lx >= r.x && lx <= r.x + r.w && ly >= r.y && ly <= r.y + r.h))
            })()
            .unwrap_or(false);
            if inside == ignoring {
                ignoring = !inside;
                let w = win.clone();
                let _ = app.run_on_main_thread(move || {
                    let _ = w.set_ignore_cursor_events(!inside);
                });
            }
        }
    });
}

#[cfg(target_os = "macos")]
mod macos {
    use super::IslandPanel;
    use tauri::{WebviewWindow, Wry};
    use tauri_nspanel::{CollectionBehavior, PanelLevel, StyleMask, WebviewWindowExt};

    pub fn make_panel(win: &WebviewWindow<Wry>) -> tauri::Result<()> {
        let panel = win.to_panel::<IslandPanel>()?;
        if let Err(e) = panel.set_style_mask(StyleMask::empty().borderless().nonactivating_panel().into()) {
            eprintln!("island: could not make the panel non-activating: {e:?}");
        }
        // Above normal and floating windows, below the menu bar's own menus.
        panel.set_level(PanelLevel::Status.value());
        panel.set_collection_behavior(
            CollectionBehavior::new()
                .can_join_all_spaces()
                .stationary()
                .full_screen_auxiliary()
                .ignores_cycle()
                .into(),
        );
        panel.set_hides_on_deactivate(false);
        panel.set_has_shadow(false);
        panel.set_opaque(false);
        // Keep the island out of screenshots and screen recordings, including the agent's own screen reads.
        if !super::allow_capture() {
            panel.as_panel().setSharingType(tauri_nspanel::objc2_app_kit::NSWindowSharingType::None);
        }
        Ok(())
    }
}

#[cfg(windows)]
mod windows {
    use tauri::{Runtime, WebviewWindow};
    use windows_sys::Win32::Foundation::HWND;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetWindowLongPtrW, SetWindowDisplayAffinity, SetWindowLongPtrW, SetWindowPos, ShowWindow, GWL_EXSTYLE,
        HWND_TOPMOST, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SW_SHOWNOACTIVATE, WDA_EXCLUDEFROMCAPTURE, WS_EX_APPWINDOW,
        WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST,
    };

    fn hwnd<R: Runtime>(win: &WebviewWindow<R>) -> Option<HWND> {
        win.hwnd().ok().map(|h| h.0 as HWND)
    }

    pub fn no_activate<R: Runtime>(win: &WebviewWindow<R>) {
        let Some(h) = hwnd(win) else { return };
        unsafe {
            let ex = GetWindowLongPtrW(h, GWL_EXSTYLE) as u32;
            let ex = (ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST) & !WS_EX_APPWINDOW;
            SetWindowLongPtrW(h, GWL_EXSTYLE, ex as isize);
            if !super::allow_capture() {
                SetWindowDisplayAffinity(h, WDA_EXCLUDEFROMCAPTURE);
            }
        }
    }

    pub fn show_no_activate<R: Runtime>(win: &WebviewWindow<R>) {
        let Some(h) = hwnd(win) else { return };
        unsafe {
            ShowWindow(h, SW_SHOWNOACTIVATE);
            SetWindowPos(h, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
        }
    }
}
