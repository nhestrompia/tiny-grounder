//! Where the island lives: the MacBook notch if the screen has one, else the top-centre of the menu bar; on
//! Windows the top edge of the primary monitor.
//!
//! The maths is pure (AppKit rects in, a top-left logical layout out) so it is unit-tested without a screen.

// The AppKit maths only runs on macOS; tests exercise it everywhere.
#![cfg_attr(not(target_os = "macos"), allow(dead_code))]

use serde::Serialize;

/// An AppKit rect: origin at the bottom-left of the primary screen, y up, points.
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Rect {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}

impl Rect {
    pub fn max_y(&self) -> f64 {
        self.y + self.h
    }
}

/// What the webview needs to draw the island. All values are logical px (points).
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct Geometry {
    /// "notch" (MacBook notch), "menubar" (Mac without a notch) or "edge" (Windows, other).
    pub kind: &'static str,
    /// Width and height of the camera housing; zero without a notch.
    pub notch_w: f64,
    pub notch_h: f64,
    /// Height of the menu bar (the island's resting height without a notch); zero on Windows.
    pub bar_h: f64,
    /// The island's centre, relative to the screen's left edge.
    pub center_x: f64,
    /// The screen's top-left corner in global top-left logical coordinates, and its size.
    pub screen_x: f64,
    pub screen_y: f64,
    pub screen_w: f64,
    pub screen_h: f64,
}

/// Notch geometry from NSScreen: `frame`, `visibleFrame`, `safeAreaInsets.top`, `auxiliaryTopLeftArea` and
/// `auxiliaryTopRightArea`. `primary_h` is the height of the first screen (the one with the menu bar), which
/// anchors AppKit's flipped global coordinates.
///
/// The notch is what the two auxiliary areas leave over: width = frame.w - left.w - right.w, starting at
/// left.w from the screen's left edge, as tall as the top safe-area inset. A screen without a notch reports a
/// zero inset and empty auxiliary areas.
pub fn mac_geometry(frame: Rect, visible: Rect, safe_top: f64, left: Rect, right: Rect, primary_h: f64) -> Geometry {
    let notch_w = frame.w - left.w - right.w;
    let has_notch = safe_top > 0.0 && left.w > 0.0 && right.w > 0.0 && notch_w > 0.0 && notch_w < frame.w / 2.0;
    // Menu bar height = the strip between the visible frame's top and the screen's top. A hidden menu bar (or
    // a screen without one) reports 0; fall back to the notch height, then to the standard 24 pt.
    let bar = (frame.max_y() - visible.max_y()).max(0.0);
    let bar_h = if bar >= 1.0 {
        bar
    } else if has_notch {
        safe_top
    } else {
        24.0
    };
    let screen_y = primary_h - frame.max_y();
    if has_notch {
        Geometry {
            kind: "notch",
            notch_w: notch_w.round(),
            notch_h: safe_top.round(),
            bar_h: bar_h.round(),
            center_x: left.w + notch_w / 2.0,
            screen_x: frame.x,
            screen_y,
            screen_w: frame.w,
            screen_h: frame.h,
        }
    } else {
        Geometry {
            kind: "menubar",
            notch_w: 0.0,
            notch_h: 0.0,
            bar_h: bar_h.round(),
            center_x: frame.w / 2.0,
            screen_x: frame.x,
            screen_y,
            screen_w: frame.w,
            screen_h: frame.h,
        }
    }
}

/// Windows (and anything else): a pill attached to the top edge of the monitor, centred.
pub fn edge_geometry(x: f64, y: f64, w: f64, h: f64) -> Geometry {
    Geometry {
        kind: "edge",
        notch_w: 0.0,
        notch_h: 0.0,
        bar_h: 0.0,
        center_x: w / 2.0,
        screen_x: x,
        screen_y: y,
        screen_w: w,
        screen_h: h,
    }
}

/// The island window's top-left corner (global logical) for a window `win_w` wide: centred on the island, flush
/// with the screen's top edge, kept on the screen.
pub fn window_origin(g: &Geometry, win_w: f64) -> (f64, f64) {
    let x = (g.center_x - win_w / 2.0).clamp(0.0, (g.screen_w - win_w).max(0.0));
    (g.screen_x + x, g.screen_y)
}

/// The screen the island uses on macOS: the one with a notch if any (the built-in display), else the first
/// screen (the one with the menu bar).
#[cfg(target_os = "macos")]
pub fn current_mac() -> Option<Geometry> {
    use tauri_nspanel::objc2_app_kit::NSScreen;
    use tauri_nspanel::objc2_foundation::MainThreadMarker;
    let mtm = MainThreadMarker::new()?;
    let screens = NSScreen::screens(mtm);
    let conv = |r: tauri_nspanel::NSRect| Rect { x: r.origin.x, y: r.origin.y, w: r.size.width, h: r.size.height };
    let primary_h = screens.firstObject().map(|s| s.frame().size.height)?;
    let all: Vec<Geometry> = screens
        .iter()
        .map(|s| {
            mac_geometry(
                conv(s.frame()),
                conv(s.visibleFrame()),
                s.safeAreaInsets().top,
                conv(s.auxiliaryTopLeftArea()),
                conv(s.auxiliaryTopRightArea()),
                primary_h,
            )
        })
        .collect();
    all.iter().find(|g| g.kind == "notch").or(all.first()).copied()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn r(x: f64, y: f64, w: f64, h: f64) -> Rect {
        Rect { x, y, w, h }
    }

    /// 14-inch MacBook Pro at its default 1512x982: the notch is 185 pt wide, 32 pt tall (menu bar 32 pt).
    #[test]
    fn macbook_pro_14_notch() {
        let frame = r(0.0, 0.0, 1512.0, 982.0);
        let visible = r(0.0, 0.0, 1512.0, 950.0);
        let left = r(0.0, 950.0, 663.5, 32.0);
        let right = r(848.5, 950.0, 663.5, 32.0);
        let g = mac_geometry(frame, visible, 32.0, left, right, 982.0);
        assert_eq!(g.kind, "notch");
        assert_eq!(g.notch_w, 185.0);
        assert_eq!(g.notch_h, 32.0);
        assert_eq!(g.bar_h, 32.0);
        assert_eq!(g.center_x, 756.0);
        assert_eq!(g.screen_y, 0.0);
        // A 480-wide window sits centred on the notch, flush with the top.
        assert_eq!(window_origin(&g, 480.0), (516.0, 0.0));
    }

    /// An asymmetric split still centres on the camera, not on the screen.
    #[test]
    fn asymmetric_auxiliary_areas() {
        let frame = r(0.0, 0.0, 1728.0, 1117.0);
        let left = r(0.0, 1080.0, 760.0, 37.0);
        let right = r(960.0, 1080.0, 768.0, 37.0);
        let g = mac_geometry(frame, r(0.0, 0.0, 1728.0, 1080.0), 37.0, left, right, 1117.0);
        assert_eq!(g.notch_w, 200.0);
        assert_eq!(g.center_x, 860.0);
        assert_eq!(g.notch_h, 37.0);
    }

    /// An external display (no notch) stacked above the primary: flipped y, centred on the screen.
    #[test]
    fn no_notch_screen_above_primary() {
        let frame = r(-200.0, 982.0, 1920.0, 1080.0);
        let visible = r(-200.0, 982.0, 1920.0, 1055.0);
        let g = mac_geometry(frame, visible, 0.0, Rect::default(), Rect::default(), 982.0);
        assert_eq!(g.kind, "menubar");
        assert_eq!(g.notch_w, 0.0);
        assert_eq!(g.bar_h, 25.0);
        assert_eq!(g.center_x, 960.0);
        assert_eq!(g.screen_y, 982.0 - 2062.0);
        assert_eq!(window_origin(&g, 480.0), (-200.0 + 720.0, -1080.0));
    }

    /// A screen without a menu bar (auto-hide or a secondary display) still gets a sensible resting height.
    #[test]
    fn hidden_menu_bar_falls_back() {
        let frame = r(0.0, 0.0, 1440.0, 900.0);
        let g = mac_geometry(frame, frame, 0.0, Rect::default(), Rect::default(), 900.0);
        assert_eq!(g.kind, "menubar");
        assert_eq!(g.bar_h, 24.0);
        let left = r(0.0, 868.0, 627.0, 32.0);
        let right = r(813.0, 868.0, 627.0, 32.0);
        let n = mac_geometry(frame, frame, 32.0, left, right, 900.0);
        assert_eq!(n.kind, "notch");
        assert_eq!(n.bar_h, 32.0);
    }

    /// Nonsense from the OS (a safe-area inset without auxiliary areas) is not taken for a notch.
    #[test]
    fn inset_without_areas_is_not_a_notch() {
        let frame = r(0.0, 0.0, 1512.0, 982.0);
        let g = mac_geometry(frame, r(0.0, 0.0, 1512.0, 950.0), 32.0, Rect::default(), Rect::default(), 982.0);
        assert_eq!(g.kind, "menubar");
    }

    #[test]
    fn windows_edge_keeps_the_window_on_screen() {
        let g = edge_geometry(1920.0, 0.0, 400.0, 800.0);
        assert_eq!(g.kind, "edge");
        assert_eq!(window_origin(&g, 480.0), (1920.0, 0.0));
        let g = edge_geometry(0.0, 0.0, 2560.0, 1440.0);
        assert_eq!(window_origin(&g, 480.0), (1040.0, 0.0));
    }
}
