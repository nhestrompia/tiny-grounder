//! Engine lifecycle: find or start `grounder-voice serve`, read its engine.json, stop it on quit.
//!
//! Layout assumptions (to be checked against docs/voice-engine-protocol.md once the engine lands):
//! - The sidecar is bundled as `grounder-voice[.exe]` next to the app binary (Tauri externalBin strips the
//!   target-triple suffix). `GROUNDER_VOICE_ENGINE` overrides the path for development.
//! - It is started as `grounder-voice serve` and writes a per-user engine.json with `port` and `token`
//!   (plus optional `pid`, `protocol`, `url`) once it listens on 127.0.0.1.
//! - engine.json lives in `$GROUNDER_VOICE_HOME`, else the OS data dir: macOS
//!   `~/Library/Application Support/grounder-voice/`, Windows `%LOCALAPPDATA%\grounder-voice\`.

use serde::{Deserialize, Serialize};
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

pub fn engine_home() -> Option<PathBuf> {
    if let Some(h) = std::env::var_os("GROUNDER_VOICE_HOME") {
        return Some(PathBuf::from(h));
    }
    dirs::data_local_dir().map(|d| d.join("grounder-voice"))
}

pub fn engine_json_path() -> Option<PathBuf> {
    engine_home().map(|h| h.join("engine.json"))
}

pub fn read_engine_file(path: &Path) -> Option<EngineFile> {
    let text = std::fs::read_to_string(path).ok()?;
    let f: EngineFile = serde_json::from_str(&text).ok()?;
    if f.port == 0 {
        return None;
    }
    Some(f)
}

/// The sidecar next to the app binary, or the dev override.
pub fn sidecar_path() -> Option<PathBuf> {
    if let Some(p) = std::env::var_os("GROUNDER_VOICE_ENGINE") {
        return Some(PathBuf::from(p));
    }
    let exe = std::env::current_exe().ok()?;
    let name = if cfg!(windows) { "grounder-voice.exe" } else { "grounder-voice" };
    let p = exe.parent()?.join(name);
    p.exists().then_some(p)
}

#[derive(Debug, Clone, Serialize, PartialEq)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum EngineStatus {
    /// An engine was already running (started by hand or by an earlier app run); we connect but do not own it.
    External,
    /// We started the sidecar.
    Spawned { pid: u32 },
    /// No sidecar in the bundle and none running.
    Missing,
    /// `--mock-engine`: the panel replays a recorded session in-page.
    Mock,
    Failed { message: String },
}

/// A crashing engine is restarted at most this many times per app run.
const MAX_RESTARTS: u32 = 3;

pub struct Engine {
    child: Mutex<Option<Child>>,
    pub status: Mutex<EngineStatus>,
    restarts: Mutex<u32>,
}

impl Engine {
    pub fn new() -> Self {
        Self { child: Mutex::new(None), status: Mutex::new(EngineStatus::Missing), restarts: Mutex::new(0) }
    }

    pub fn set_mock(&self) {
        *self.status.lock().unwrap() = EngineStatus::Mock;
    }

    /// Reuse a live engine, else start the sidecar. Never blocks on the engine being ready; the webview client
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
        let st = match sidecar_path() {
            None => EngineStatus::Missing,
            Some(bin) => match spawn(&bin) {
                Ok(child) => {
                    let pid = child.id();
                    *self.child.lock().unwrap() = Some(child);
                    EngineStatus::Spawned { pid }
                }
                Err(e) => EngineStatus::Failed { message: format!("could not start {}: {e}", bin.display()) },
            },
        };
        *self.status.lock().unwrap() = st.clone();
        st
    }

    /// The endpoint from engine.json, if the engine is up. Restarts the sidecar if it died.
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
                *self.status.lock().unwrap() =
                    EngineStatus::Failed { message: format!("the engine exited {} times; not restarting", *n + 1) };
                return;
            }
            *n += 1;
            drop(n);
            self.ensure_started();
        }
    }

    /// Stop the sidecar we own. The panel sends `shutdown{}` first; this waits for the exit, then kills.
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

fn spawn(bin: &Path) -> std::io::Result<Child> {
    let mut cmd = Command::new(bin);
    cmd.arg("serve").stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    if let Some(h) = std::env::var_os("GROUNDER_VOICE_HOME") {
        cmd.env("GROUNDER_VOICE_HOME", h);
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
            let bin = dir.path().join("grounder-voice");
            std::fs::write(
                &bin,
                "#!/bin/sh\n[ \"$1\" = serve ] || exit 2\necho '{\"port\": 1, \"token\": \"t\"}' > \"$GROUNDER_VOICE_HOME/engine.json\"\nexec sleep 30\n",
            )
            .unwrap();
            std::fs::set_permissions(&bin, std::fs::Permissions::from_mode(0o755)).unwrap();
            std::env::set_var("GROUNDER_VOICE_HOME", dir.path());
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
            std::env::remove_var("GROUNDER_VOICE_ENGINE");
            std::env::remove_var("GROUNDER_VOICE_HOME");
        }
    }
}
