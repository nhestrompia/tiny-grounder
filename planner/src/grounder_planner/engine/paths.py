"""Per-user locations: the engine file (port + token), settings, models, and the bundled binaries.

    macOS    state + data  ~/Library/Application Support/GrounderVoice/
    Windows  state         %APPDATA%\\GrounderVoice\\          (engine.json, preferences.json)
             data          %LOCALAPPDATA%\\GrounderVoice\\     (models: not roamed)
    Linux    state + data  $XDG_DATA_HOME/GrounderVoice (default ~/.local/share/GrounderVoice)

``GROUNDER_VOICE_STATE_DIR`` / ``GROUNDER_VOICE_DATA_DIR`` override both (tests, portable runs).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

APP = "GrounderVoice"
PLANNER_DIR = Path(__file__).resolve().parents[3]  # planner/ in a checkout


def _home() -> Path:
    return Path.home()


def state_dir() -> Path:
    env = os.environ.get("GROUNDER_VOICE_STATE_DIR")
    if env:
        return Path(env)
    if sys.platform == "darwin":
        return _home() / "Library" / "Application Support" / APP
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or _home() / "AppData" / "Roaming") / APP
    return Path(os.environ.get("XDG_DATA_HOME") or _home() / ".local" / "share") / APP


def data_dir() -> Path:
    env = os.environ.get("GROUNDER_VOICE_DATA_DIR")
    if env:
        return Path(env)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or _home() / "AppData" / "Local") / APP
    return state_dir()


def models_dir() -> Path:
    return data_dir() / "models"


def engine_file() -> Path:
    return state_dir() / "engine.json"


def write_private_json(path: Path, data: dict[str, Any]) -> None:
    """Write ``data`` so only this user can read it: created 0600 (then renamed over the old file). On Windows the
    per-user profile's ACL is what protects it (os.chmod only toggles read-only there)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    """Where the configs live: the PyInstaller bundle's _internal dir, or planner/ in a checkout."""
    if frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return PLANNER_DIR


def configs_dir() -> Path:
    return resource_dir() / "configs"


def exe_name(name: str) -> str:
    return name + (".exe" if sys.platform == "win32" else "")


def bin_candidates() -> list[Path]:
    """Folders searched for llama-server and tinyasr-helper, in order (docs/voice-engine-protocol.md, "Sidecar layout"):
    $GROUNDER_VOICE_BIN_DIR; next to the engine executable; the Tauri app's executable folder
    (Contents/MacOS when the engine sits in Contents/Resources/engine/grounder-engine/); a dist/tauri/binaries dir."""
    out: list[Path] = []
    env = os.environ.get("GROUNDER_VOICE_BIN_DIR")
    if env:
        out.append(Path(env))
    exe_dir = Path(sys.executable).resolve().parent
    out.append(exe_dir)
    if frozen():
        # <app>/Contents/Resources/engine/grounder-engine/grounder-engine -> <app>/Contents/MacOS
        for up in exe_dir.parents[:4]:
            out += [up / "MacOS", up]
        out.append(exe_dir.parent / "bin")
    return out


def find_binary(name: str, explicit: str = "", dev: list[Path] | None = None) -> str:
    """The first existing ``name`` (with .exe on Windows), also with Tauri's target-triple suffix; then PATH."""
    if explicit:
        return explicit
    exe = exe_name(name)
    triple = target_triple()
    dirs = [*bin_candidates(), *(dev or [])]
    for d in dirs:
        for cand in (d / exe, d / exe_name(f"{name}-{triple}")):
            if cand.is_file():
                return str(cand)
    os_part = target_triple().split("-", 1)[1]
    for d in bin_candidates():  # the bundle ships one build per OS: take its triple whatever the arch says
        found = sorted(d.glob(exe_name(f"{name}-*-{os_part}"))) if d.is_dir() else []
        if found:
            return str(found[0])
    return shutil.which(name) or ""


def target_triple() -> str:
    import platform
    import sysconfig

    mach = platform.machine().lower()
    if sys.platform == "win32":  # this build's arch: an x64 build emulated on ARM64 still runs x64 binaries
        mach = sysconfig.get_platform().split("-")[-1].lower()  # win-amd64 | win-arm64
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64", "amd64": "x86_64"}.get(mach, mach)
    if sys.platform == "darwin":
        return f"{arch}-apple-darwin"
    if sys.platform == "win32":
        return f"{arch}-pc-windows-msvc"
    return f"{arch}-unknown-linux-gnu"
