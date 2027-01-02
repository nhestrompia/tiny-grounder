//! Engine lifecycle: find or start the engine daemon, read its engine.json, stop it on quit.
//!
//! Follows docs/voice-engine-protocol.md (t3/voice-engine):
//! - engine.json lives in the engine's state dir: `$GROUNDER_VOICE_STATE_DIR`, else macOS
//!   `~/Library/Application Support/GrounderVoice/`, Windows `%APPDATA%\GrounderVoice\`.
//! - The packaged engine is a PyInstaller onedir in the app resources: `<resources>/engine/grounder-engine[.exe]`,
//!   started as `grounder-engine serve --parent-pid <app pid>`. llama-server and tinyasr-helper are externalBin
//!   next to the app binary; the engine finds them itself.
//! - Development: `GROUNDER_VOICE_ENGINE` (an executable such as a venv's `grounder-voice`), or `app-dev.json`
//!   in the state dir (see `DevConfig`).

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Deserialize, PartialEq)]
pub struct EngineFile {
    pub port: u16,
    #[serde(default)]
    pub token: Option<String>,
    #[serde(default)]
    pub pid: Option<u32>,
    #[serde(default)]
    pub protocol: Option<u32>,
    /// Full WebSocket URL if the engine wants a path other than `/`.
    #[serde(default)]
    pub url: Option<String>,
}

/// What the webview needs to connect. The token never goes to logs.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Endpoint {
    pub url: String,
    pub token: Option<String>,
}

impl EngineFile {
    pub fn endpoint(&self) -> Endpoint {
        let url = match &self.url {
            Some(u) if u.starts_with("ws://127.0.0.1:") || u.starts_with("ws://localhost:") => u.clone(),
            _ => format!("ws://127.0.0.1:{}/", self.port),
        };
        Endpoint { url, token: self.token.clone() }
    }

    /// Cheap liveness check: something accepts TCP on the port.
    pub fn is_listening(&self) -> bool {
        let addr = SocketAddr::from(([127, 0, 0, 1], self.port));
        TcpStream::connect_timeout(&addr, Duration::from_millis(150)).is_ok()
    }
}

/// The engine's per-user state dir (engine.json, preferences.json, logs/).
pub fn state_dir() -> Option<PathBuf> {
    if let Some(h) = std::env::var_os("GROUNDER_VOICE_STATE_DIR") {
        return Some(PathBuf::from(h));
    }
    // macOS: ~/Library/Application Support; Windows: %APPDATA% (roaming), as the engine's paths.py.
    dirs::data_dir().map(|d| d.join("GrounderVoice"))
}

pub fn engine_json_path() -> Option<PathBuf> {
    state_dir().map(|h| h.join("engine.json"))
}

pub fn log_dir() -> Option<PathBuf> {
    state_dir().map(|h| h.join("logs"))
}

pub fn read_engine_file(path: &Path) -> Option<EngineFile> {
    let text = std::fs::read_to_string(path).ok()?;
    let f: EngineFile = serde_json::from_str(&text).ok()?;
    if f.port == 0 {
        return None;
    }
    Some(f)
}

/// `app-dev.json` in the state dir turns a build into a developer build: the engine drives a VM by default and
/// refuses this computer (`--no-local`) until the user picks "This computer" in Settings and confirms.
/// It never holds secrets: paths and host names only (the VM ssh key stays where it is).
#[derive(Debug, Clone, Default, Deserialize, PartialEq)]
#[serde(default)]
pub struct DevConfig {
    /// `win-vm` or `mac-vm`.
    pub default_target: Option<String>,
    /// Extra environment for the engine (GROUNDER_VOICE_REPO, WINVM_HOST, WINVM_KEY, ...).
    pub env: BTreeMap<String, String>,
    /// Extra engine arguments (e.g. `--reuse-llama`, `--model`).
    pub args: Vec<String>,
    /// An engine argv to run instead of the bundled one (e.g. a venv's `grounder-voice`).
    pub engine: Vec<String>,
}

pub fn dev_config_path() -> Option<PathBuf> {
    state_dir().map(|h| h.join("app-dev.json"))
}

/// A developer build made with `GROUNDER_VOICE_DEV_TARGET=win-vm scripts/build-macos-dev.sh` is a dev build even
/// without app-dev.json: it never drives this computer until the user confirms, whatever files are around.
const BAKED_DEV_TARGET: Option<&str> = option_env!("GROUNDER_VOICE_DEV_TARGET");

pub fn load_dev_config() -> Option<DevConfig> {
    let file = dev_config_path().and_then(|p| std::fs::read_to_string(p).ok());
    merge_dev_config(file.as_deref(), BAKED_DEV_TARGET)
}

fn merge_dev_config(file: Option<&str>, baked: Option<&str>) -> Option<DevConfig> {
    let baked = baked.filter(|t| matches!(*t, "win-vm" | "mac-vm"));
    let from_file = file.and_then(|text| match serde_json::from_str::<DevConfig>(text) {
        Ok(c) => Some(c),
        Err(e) => {
            eprintln!("grounder-voice: ignoring app-dev.json: {e}");
            None
        }
    });
    match (from_file, baked) {
        (Some(mut c), b) => {
            if c.default_target.is_none() {
                c.default_target = b.map(str::to_string);
            }
            Some(c)
        }
        (None, Some(b)) => Some(DevConfig { default_target: Some(b.to_string()), ..Default::default() }),
        (None, None) => None,
    }
}

/// The engine argv before `serve`: `GROUNDER_VOICE_ENGINE` (passed in as `env_override`), the dev config's
/// `engine`, else the bundled onedir.
pub fn engine_command(
    resource_dir: Option<&Path>,
    dev: Option<&DevConfig>,
    env_override: Option<std::ffi::OsString>,
) -> Option<Vec<String>> {
    if let Some(p) = env_override {
        return Some(vec![p.to_string_lossy().into_owned()]);
    }
    if let Some(d) = dev {
        if !d.engine.is_empty() {
            return Some(d.engine.clone());
        }
    }
    let name = if cfg!(windows) { "grounder-engine.exe" } else { "grounder-engine" };
    let p = resource_dir?.join("engine").join(name);
    p.exists().then(|| vec![p.to_string_lossy().into_owned()])
}

/// `serve` arguments. A developer build keeps the engine off this computer until the user confirmed it.
/// `just_confirmed`: the user has just picked "This computer", so this run starts on it (`--target local`).
pub fn serve_args(parent_pid: u32, dev: Option<&DevConfig>, local_confirmed: bool, just_confirmed: bool) -> Vec<String> {
    let mut a = vec!["serve".to_string(), "--parent-pid".to_string(), parent_pid.to_string()];
    if let Some(d) = dev {
        if local_confirmed && just_confirmed {
            a.extend(["--target".into(), "local".into()]);
        } else if !local_confirmed {
            let t = d.default_target.clone().unwrap_or_else(|| "win-vm".into());
            a.extend(["--target".into(), t, "--no-local".into()]);
        }
        a.extend(d.args.iter().cloned());
    }
    a
}

#[derive(Debug, Clone, Serialize, PartialEq)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum EngineStatus {
    /// An engine was already running (started by hand or by an earlier app run); we connect but do not own it.
    External,
    /// We started the engine.
    Spawned { pid: u32 },
    /// No engine in the bundle and none running.
    Missing,
    /// `--mock-engine`: the panel replays a recorded session in-page.
    Mock,
    Failed { message: String },
}

/// What First-run shows when the engine is not coming up.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct EngineHealth {
    /// "running" (our child is alive), "external", "mock", "missing" (nothing to start), "failed" (gave up
    /// restarting, or could not start).
    pub state: &'static str,
    /// How often our engine exited and was started again since the last (re)start by the user.
    pub exits: u32,
    /// The most telling line at the end of engine.log.
    pub last_error: Option<String>,
    pub log_path: Option<String>,
}

/// The line that best explains a crash, from the end of engine.log: the last error-looking line (exception,
/// "error", "failed"), else the last line. The app's own "--- app started" headers are skipped.
pub fn last_error_line(log_tail: &str) -> Option<String> {
    let lines: Vec<&str> = log_tail
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty() && !l.starts_with("--- app started"))
        .collect();
    let looks_bad = |l: &str| {
        let low = l.to_ascii_lowercase();
        low.contains("error") || low.contains("exception") || low.contains("failed") || low.contains("traceback") || low.contains("fatal")
    };
    let pick = lines.iter().rev().find(|l| looks_bad(l) && !l.eq_ignore_ascii_case("traceback (most recent call last):")).or(lines.last())?;
    let mut s: String = pick.chars().take(220).collect();
    if pick.chars().count() > 220 {
        s.push('…');
    }
    Some(s)
}

fn read_log_tail() -> Option<String> {
    use std::io::{Read, Seek, SeekFrom};
    let path = log_dir()?.join("engine.log");
    let mut f = std::fs::File::open(path).ok()?;
    let len = f.metadata().ok()?.len();
    f.seek(SeekFrom::Start(len.saturating_sub(8192))).ok()?;
    let mut buf = Vec::new();
    f.read_to_end(&mut buf).ok()?;
    let text = String::from_utf8_lossy(&buf).into_owned();
    // Only what the current run wrote: from the last "--- app started" header on.
    Some(match text.rfind("--- app started") {
        Some(i) => text[i..].to_string(),
        None => text,
    })
}

/// A crashing engine is restarted at most this many times per app run.
const MAX_RESTARTS: u32 = 3;

pub struct Engine {
    child: Mutex<Option<Child>>,
    pub status: Mutex<EngineStatus>,
    restarts: Mutex<u32>,
    resource_dir: Mutex<Option<PathBuf>>,
    pub dev: Option<DevConfig>,
    local_confirmed: Mutex<bool>,
    just_confirmed: Mutex<bool>,
}

impl Engine {
    pub fn new() -> Self {
        Self {
            child: Mutex::new(None),
            status: Mutex::new(EngineStatus::Missing),
            restarts: Mutex::new(0),
            resource_dir: Mutex::new(None),
            dev: load_dev_config(),
            local_confirmed: Mutex::new(false),
            just_confirmed: Mutex::new(false),
        }
    }

    pub fn configure(&self, resource_dir: Option<PathBuf>, local_confirmed: bool) {
        *self.resource_dir.lock().unwrap() = resource_dir;
        *self.local_confirmed.lock().unwrap() = local_confirmed;
    }

    pub fn set_local_confirmed(&self, v: bool) {
        *self.local_confirmed.lock().unwrap() = v;
        *self.just_confirmed.lock().unwrap() = v;
    }

    pub fn set_mock(&self) {
        *self.status.lock().unwrap() = EngineStatus::Mock;
    }

    /// Reuse a live engine, else start ours. Never blocks on the engine being ready; the webview client
    /// polls `endpoint()` with backoff.
    pub fn ensure_started(&self) -> EngineStatus {
        let json = engine_json_path();
        if let Some(f) = json.as_deref().and_then(read_engine_file) {
            if f.is_listening() {
                let st = EngineStatus::External;
                *self.status.lock().unwrap() = st.clone();
                return st;
            }
            // Stale file from a crashed engine: remove it so we don't connect to a recycled port.
            if let Some(p) = &json {
                let _ = std::fs::remove_file(p);
            }
        }
        let rd = self.resource_dir.lock().unwrap().clone();
        let st = match engine_command(rd.as_deref(), self.dev.as_ref(), std::env::var_os("GROUNDER_VOICE_ENGINE")) {
            None => EngineStatus::Missing,
            Some(argv) => {
                let just = std::mem::take(&mut *self.just_confirmed.lock().unwrap());
                let args = serve_args(std::process::id(), self.dev.as_ref(), *self.local_confirmed.lock().unwrap(), just);
                let env = self.dev.as_ref().map(|d| d.env.clone()).unwrap_or_default();
                match spawn(&argv, &args, &env) {
                    Ok(child) => {
                        let pid = child.id();
                        *self.child.lock().unwrap() = Some(child);
                        EngineStatus::Spawned { pid }
                    }
                    Err(e) => EngineStatus::Failed { message: format!("could not start {}: {e}", argv[0]) },
                }
            }
        };
        *self.status.lock().unwrap() = st.clone();
        st
    }

    pub fn health(&self) -> EngineHealth {
        self.restart_if_dead();
        let alive = self.child.lock().unwrap().as_mut().is_some_and(|c| matches!(c.try_wait(), Ok(None)));
        let state = match &*self.status.lock().unwrap() {
            EngineStatus::Mock => "mock",
            EngineStatus::External => "external",
            EngineStatus::Missing => "missing",
            EngineStatus::Failed { .. } => "failed",
            EngineStatus::Spawned { .. } if alive => "running",
            EngineStatus::Spawned { .. } => "failed",
        };
        let exits = *self.restarts.lock().unwrap();
        let last_error = if state == "mock" {
            None
        } else if let EngineStatus::Failed { message } = &*self.status.lock().unwrap() {
            read_log_tail().as_deref().and_then(last_error_line).or(Some(message.clone()))
        } else {
            read_log_tail().as_deref().and_then(last_error_line)
        };
        EngineHealth { state, exits, last_error, log_path: log_dir().map(|d| d.join("engine.log").display().to_string()) }
    }

    /// Stop the engine we own and start it again (after a target confirmation). Resets the crash budget.
    pub fn restart(&self, grace: Duration) -> EngineStatus {
        self.stop(grace);
        *self.restarts.lock().unwrap() = 0;
        self.ensure_started()
    }

    /// The endpoint from engine.json, if the engine is up. Restarts the engine if it died.
    pub fn endpoint(&self) -> Option<Endpoint> {
        self.restart_if_dead();
        let f = read_engine_file(&engine_json_path()?)?;
        Some(f.endpoint())
    }

    fn restart_if_dead(&self) {
        let mut guard = self.child.lock().unwrap();
        let dead = match guard.as_mut() {
            Some(c) => matches!(c.try_wait(), Ok(Some(_))),
            None => false,
        };
        if dead {
            *guard = None;
            drop(guard);
            if let Some(p) = engine_json_path() {
                let _ = std::fs::remove_file(p);
            }
            let mut n = self.restarts.lock().unwrap();
            if *n >= MAX_RESTARTS {
                let log = log_dir().map(|d| d.join("engine.log").display().to_string()).unwrap_or_default();
                *self.status.lock().unwrap() = EngineStatus::Failed {
                    message: format!("the engine exited {} times; not restarting (log: {log})", *n + 1),
                };
                return;
            }
            *n += 1;
            drop(n);
            self.ensure_started();
        }
    }

    /// Stop the engine we own. The panel sends `shutdown{}` first; this waits for the exit, then kills.
    pub fn stop(&self, grace: Duration) {
        let Some(mut child) = self.child.lock().unwrap().take() else { return };
        let t0 = Instant::now();
        while t0.elapsed() < grace {
            if let Ok(Some(_)) = child.try_wait() {
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        let _ = child.kill();
        let _ = child.wait();
        if let Some(p) = engine_json_path() {
            let _ = std::fs::remove_file(p);
        }
    }
}

/// The engine's stdout/stderr go to `<state>/logs/engine.log` (appended; the token is never printed by the engine).
fn log_file() -> Option<std::fs::File> {
    let dir = log_dir()?;
    std::fs::create_dir_all(&dir).ok()?;
    std::fs::OpenOptions::new().create(true).append(true).open(dir.join("engine.log")).ok()
}

/// Apps opened from the Finder or the Dock get a bare PATH (/usr/bin:/bin:...). The engine looks up `uvx` /
/// `tiny-grounder` (the local target) on PATH, so add the usual per-user and Homebrew folders.
fn engine_path() -> Option<std::ffi::OsString> {
    if !cfg!(target_os = "macos") {
        return None;
    }
    let cur = std::env::var_os("PATH").unwrap_or_default();
    let mut dirs: Vec<PathBuf> = std::env::split_paths(&cur).collect();
    let home = dirs::home_dir();
    let extra = [
        home.as_ref().map(|h| h.join(".local/bin")),
        home.as_ref().map(|h| h.join(".cargo/bin")),
        Some(PathBuf::from("/opt/homebrew/bin")),
        Some(PathBuf::from("/usr/local/bin")),
    ];
    for d in extra.into_iter().flatten() {
        if d.is_dir() && !dirs.contains(&d) {
            dirs.push(d);
        }
    }
    std::env::join_paths(dirs).ok()
}

fn spawn(argv: &[String], args: &[String], env: &BTreeMap<String, String>) -> std::io::Result<Child> {
    let mut cmd = Command::new(&argv[0]);
    cmd.args(&argv[1..]).args(args).stdin(Stdio::null());
    if let Some(p) = engine_path() {
        cmd.env("PATH", p);
    }
    cmd.envs(env);
    match log_file() {
        Some(f) => {
            use std::io::Write;
            let mut f2 = f.try_clone()?;
            let _ = writeln!(f2, "--- app started the engine: {} {}", argv.join(" "), args.join(" "));
            cmd.stdout(f.try_clone()?).stderr(f);
        }
        None => {
            cmd.stdout(Stdio::null()).stderr(Stdio::null());
        }
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd.spawn()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn parses_engine_json() {
        let f: EngineFile = serde_json::from_str(r#"{"port": 41234, "token": "abc", "pid": 9, "protocol": 1}"#).unwrap();
        assert_eq!(f.endpoint(), Endpoint { url: "ws://127.0.0.1:41234/".into(), token: Some("abc".into()) });
        let minimal: EngineFile = serde_json::from_str(r#"{"port": 5}"#).unwrap();
        assert_eq!(minimal.endpoint().token, None);
    }

    #[test]
    fn only_loopback_urls_are_honoured() {
        let mut f: EngineFile = serde_json::from_str(r#"{"port": 7, "url": "ws://127.0.0.1:7/v1"}"#).unwrap();
        assert_eq!(f.endpoint().url, "ws://127.0.0.1:7/v1");
        f.url = Some("ws://evil.example:80/".into());
        assert_eq!(f.endpoint().url, "ws://127.0.0.1:7/");
    }

    #[test]
    fn rejects_bad_files() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("engine.json");
        assert!(read_engine_file(&p).is_none());
        std::fs::write(&p, "{").unwrap();
        assert!(read_engine_file(&p).is_none());
        std::fs::write(&p, r#"{"port": 0}"#).unwrap();
        assert!(read_engine_file(&p).is_none());
    }

    #[test]
    fn dev_builds_keep_the_engine_off_this_computer_until_confirmed() {
        let dev: DevConfig = serde_json::from_str(r#"{"default_target": "win-vm", "args": ["--model", "e4b"]}"#).unwrap();
        assert_eq!(serve_args(7, None, false, false), ["serve", "--parent-pid", "7"]);
        assert_eq!(
            serve_args(7, Some(&dev), false, false),
            ["serve", "--parent-pid", "7", "--target", "win-vm", "--no-local", "--model", "e4b"]
        );
        assert_eq!(
            serve_args(7, Some(&dev), true, true),
            ["serve", "--parent-pid", "7", "--target", "local", "--model", "e4b"]
        );
        assert_eq!(serve_args(7, Some(&dev), true, false), ["serve", "--parent-pid", "7", "--model", "e4b"]);
    }

    #[test]
    fn baked_dev_target_without_a_file() {
        assert_eq!(merge_dev_config(None, None), None);
        assert_eq!(merge_dev_config(None, Some("win-vm")).unwrap().default_target.as_deref(), Some("win-vm"));
        assert_eq!(merge_dev_config(None, Some("local")), None, "only VM targets can be baked");
        let c = merge_dev_config(Some(r#"{"env": {"GROUNDER_VOICE_REPO": "/r"}}"#), Some("win-vm")).unwrap();
        assert_eq!(c.default_target.as_deref(), Some("win-vm"));
        assert_eq!(c.env["GROUNDER_VOICE_REPO"], "/r");
        let bad = merge_dev_config(Some("{"), Some("win-vm")).unwrap();
        assert_eq!(bad.default_target.as_deref(), Some("win-vm"), "a broken file still keeps the baked target");
    }

    #[test]
    fn last_error_line_picks_the_cause() {
        let log = "--- app started the engine: /x/grounder-engine serve --parent-pid 1\n\
                   INFO loading\nTraceback (most recent call last):\n  File \"x.py\", line 3\n\
                   ModuleNotFoundError: No module named 'sounddevice'\n\n";
        assert_eq!(last_error_line(log).as_deref(), Some("ModuleNotFoundError: No module named 'sounddevice'"));
        assert_eq!(last_error_line("starting\nlistening on 127.0.0.1:5000\n").as_deref(), Some("listening on 127.0.0.1:5000"));
        assert_eq!(last_error_line("--- app started the engine: x\n"), None);
        assert_eq!(last_error_line("").as_deref(), None);
        let long = "error: ".to_string() + &"x".repeat(400);
        assert!(last_error_line(&long).unwrap().ends_with('…'));
    }

    #[test]
    fn bundled_engine_path() {
        let dir = tempfile::tempdir().unwrap();
        assert_eq!(engine_command(Some(dir.path()), None, None), None);
        let name = if cfg!(windows) { "grounder-engine.exe" } else { "grounder-engine" };
        std::fs::create_dir_all(dir.path().join("engine")).unwrap();
        std::fs::write(dir.path().join("engine").join(name), "").unwrap();
        let got = engine_command(Some(dir.path()), None, None).unwrap();
        assert!(got[0].ends_with(name));
        let dev: DevConfig = serde_json::from_str(r#"{"engine": ["/venv/bin/grounder-voice"]}"#).unwrap();
        assert_eq!(engine_command(Some(dir.path()), Some(&dev), None).unwrap(), ["/venv/bin/grounder-voice"]);
        assert_eq!(engine_command(Some(dir.path()), Some(&dev), Some("/x/engine".into())).unwrap(), ["/x/engine"]);
    }

    #[test]
    fn liveness_check() {
        let l = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = l.local_addr().unwrap().port();
        let f = EngineFile { port, token: None, pid: None, protocol: None, url: None };
        assert!(f.is_listening());
        drop(l);
        assert!(!f.is_listening());
    }

    #[test]
    fn spawns_sidecar_and_stops_it() {
        // A fake engine: a shell script that writes engine.json and sleeps, like `grounder-voice serve` would.
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let dir = tempfile::tempdir().unwrap();
            let bin = dir.path().join("grounder-engine");
            std::fs::write(
                &bin,
                "#!/bin/sh\n[ \"$1\" = serve ] && [ \"$2\" = --parent-pid ] || exit 2\necho '{\"port\": 1, \"token\": \"t\"}' > \"$GROUNDER_VOICE_STATE_DIR/engine.json\"\nexec sleep 30\n",
            )
            .unwrap();
            std::fs::set_permissions(&bin, std::fs::Permissions::from_mode(0o755)).unwrap();
            std::env::set_var("GROUNDER_VOICE_STATE_DIR", dir.path());
            std::env::set_var("GROUNDER_VOICE_ENGINE", &bin);
            let e = Engine::new();
            let st = e.ensure_started();
            assert!(matches!(st, EngineStatus::Spawned { .. }), "{st:?}");
            let json = dir.path().join("engine.json");
            let t0 = Instant::now();
            while !json.exists() && t0.elapsed() < Duration::from_secs(5) {
                std::thread::sleep(Duration::from_millis(20));
            }
            assert_eq!(read_engine_file(&json).unwrap().token.as_deref(), Some("t"));
            e.stop(Duration::from_millis(100));
            assert!(!json.exists(), "engine.json removed after stop");
            assert!(e.child.lock().unwrap().is_none());
            assert!(dir.path().join("logs").join("engine.log").exists(), "engine output goes to logs/engine.log");
            std::env::remove_var("GROUNDER_VOICE_ENGINE");
            std::env::remove_var("GROUNDER_VOICE_STATE_DIR");
        }
    }
}
