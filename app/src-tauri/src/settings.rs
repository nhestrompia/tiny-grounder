//! App-side settings (hotkey, island, login item). Engine settings (mic, voice, target) live in the engine and
//! go over the protocol's `settings` command.

use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

#[cfg(target_os = "macos")]
pub const DEFAULT_HOTKEY: &str = "Alt+Space";
#[cfg(not(target_os = "macos"))]
pub const DEFAULT_HOTKEY: &str = "Control+Alt+Space";

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(default)]
pub struct AppSettings {
    pub hotkey: String,
    /// "toggle" (press to start and stop listening) or "hold" (hold to talk).
    pub hotkey_mode: String,
    pub launch_at_login: bool,
    pub first_run_done: bool,
    pub developer: bool,
    /// The user confirmed that the agent may drive this computer (developer builds start on a VM).
    pub local_confirmed: bool,
    /// Permissions the app has asked for once (a later "no" then means denied, not "not asked yet").
    pub permissions_requested: Vec<String>,
}

impl Default for AppSettings {
    fn default() -> Self {
        Self {
            hotkey: DEFAULT_HOTKEY.into(),
            hotkey_mode: "toggle".into(),
            launch_at_login: false,
            first_run_done: false,
            developer: std::env::var("GROUNDER_VOICE_DEV").map(|v| v == "1").unwrap_or(false),
            local_confirmed: false,
            permissions_requested: Vec::new(),
        }
    }
}

impl AppSettings {
    /// Clamp unknown values back to defaults so a hand-edited file cannot break the UI.
    pub fn sanitized(mut self) -> Self {
        let d = AppSettings::default();
        if !matches!(self.hotkey_mode.as_str(), "toggle" | "hold") {
            self.hotkey_mode = d.hotkey_mode;
        }
        if self.hotkey.trim().is_empty() {
            self.hotkey = d.hotkey;
        }
        self
    }

    pub fn load(path: &Path) -> Self {
        std::fs::read_to_string(path)
            .ok()
            .and_then(|s| serde_json::from_str::<AppSettings>(&s).ok())
            .unwrap_or_default()
            .sanitized()
    }

    pub fn save(&self, path: &Path) -> std::io::Result<()> {
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir)?;
        }
        let tmp = path.with_extension("json.tmp");
        std::fs::write(&tmp, serde_json::to_vec_pretty(self)?)?;
        std::fs::rename(tmp, path)
    }
}

pub fn settings_path(config_dir: PathBuf) -> PathBuf {
    config_dir.join("app-settings.json")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_and_defaults() {
        let dir = tempfile::tempdir().unwrap();
        let p = settings_path(dir.path().to_path_buf());
        assert_eq!(AppSettings::load(&p), AppSettings::default());
        let s = AppSettings { hotkey: "Control+Shift+K".into(), hotkey_mode: "hold".into(), ..Default::default() };
        s.save(&p).unwrap();
        assert_eq!(AppSettings::load(&p), s);
    }

    #[test]
    fn partial_and_bad_files() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("s.json");
        // Older files carried idle_mode and panel_position; they are ignored.
        std::fs::write(&p, r#"{"hotkey_mode":"sideways","idle_mode":"pill","panel_position":"top-left"}"#).unwrap();
        let s = AppSettings::load(&p);
        assert_eq!(s.hotkey_mode, "toggle");
        assert_eq!(s.hotkey, DEFAULT_HOTKEY);
        std::fs::write(&p, "{not json").unwrap();
        assert_eq!(AppSettings::load(&p), AppSettings::default());
    }
}
