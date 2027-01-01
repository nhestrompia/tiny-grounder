"""First-run setup: permissions (reported, never prompted), RAM and the model choice, pinned model downloads.

Every check and download is reported through ``emit(item, status, progress, **detail)``, which the engine turns into
``setup`` events (docs/voice-engine-protocol.md). The daemon never shows an OS prompt: it asks the OS for the current
state only (AXIsProcessTrusted, CGPreflightScreenCaptureAccess, AVCaptureDevice authorizationStatus, the Windows
microphone consent registry values). The app shows the guidance and opens the settings pane.

Models are pinned by URL (with the upstream revision in it) and sha256, downloaded into the per-user data dir
(paths.models_dir()) with HTTP Range resume (a ``.part`` file next to the target), and checked before use. A file
that is already on disk in a known dev location (the Hugging Face cache, ~/.cache/grounder-voice) is used in place
when its sha256 matches. Hash results are cached by (path, size, mtime) in ``verified.json``.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import paths

Emit = Callable[..., None]

HF = "https://huggingface.co"
TINYASR_REV = "0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239"


@dataclass(frozen=True)
class ModelFile:
    key: str
    url: str
    rel: str  # path under models_dir()
    sha256: str
    size: int = 0
    gz_sha256: str = ""  # the URL serves a .gz: checked before gunzip, ``sha256`` after
    dev: tuple[str, ...] = field(default=())  # places a checkout may already have it (~ expanded)

    def dev_paths(self) -> list[Path]:
        return [Path(os.path.expanduser(p)) for p in self.dev]


def model_file(key: str, entry: dict[str, Any]) -> ModelFile:
    """A catalog entry (configs/engine/models.toml or the user's engine.toml) as a ModelFile. ``path`` entries are a
    GGUF already on disk: used in place, checked against ``sha256`` when one is given."""
    dev = [str(entry["path"])] if entry.get("path") else []
    dev += [str(d) for d in entry.get("dev") or []]
    rel = str(entry.get("file") or Path(str(entry.get("path"))).name)
    return ModelFile(key, str(entry.get("url", "")), rel, str(entry.get("sha256", "")).lower(),
                     int(entry.get("size", 0) or 0), str(entry.get("gz_sha256", "")), tuple(dev))


def _catalog() -> dict[str, dict[str, Any]]:
    from .engine_config import CATALOG, _read

    return dict(_read(paths.configs_dir() / CATALOG).get("models") or {})


_SHIPPED = _catalog()
E4B = model_file("e4b", _SHIPPED["e4b"])  # the shipped defaults (the catalog is the source of truth)
E2B = model_file("e2b", _SHIPPED["e2b"])
TINYASR_PACK = ModelFile(
    "tinyasr",
    f"{HF}/TelegramMessenger/TinyASR/resolve/{TINYASR_REV}/models/en-ru-uk.tzf.gz",
    f"tinyasr/{TINYASR_REV}/en-ru-uk.tzf",
    "78ab8bfdf294829dcc804ec9403283bb9ce4e69483ea59812c49ea5934b7ee69",
    gz_sha256="5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53",
    dev=(f"~/.cache/grounder-voice/tinyasr/{TINYASR_REV}/en-ru-uk.tzf",))
# the same Silero v6.3 file serves the listener's VAD and the TinyASR helper's own VAD argument
SILERO = ModelFile(
    "silero",
    "https://raw.githubusercontent.com/snakers4/silero-vad/63d4a2a7bfce8cd9bb39ed8fa0afcb5236d73e01/"
    "src/silero_vad/data/silero_vad.onnx",
    f"tinyasr/{TINYASR_REV}/silero_vad.onnx",
    "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31",
    dev=(f"~/.cache/grounder-voice/tinyasr/{TINYASR_REV}/silero_vad.onnx",
         "~/.cache/grounder-voice/models/silero-vad-v6.3/silero_vad.onnx"))
SMART_TURN = ModelFile(
    "smart-turn",
    f"{HF}/pipecat-ai/smart-turn-v3/resolve/f766f81d3cfdf7737ac64aad813d91bbfd56bf93/smart-turn-v3.2-cpu.onnx",
    "smart-turn-v3.2-cpu.onnx",
    "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f",
    dev=("~/.cache/huggingface/hub/models--pipecat-ai--smart-turn-v3/snapshots/"
         "f766f81d3cfdf7737ac64aad813d91bbfd56bf93/smart-turn-v3.2-cpu.onnx",))

SPEECH_MODELS = (TINYASR_PACK, SILERO, SMART_TURN)
LOW_RAM_GB = 16.0


# --------------------------------------------------------------------------- RAM and the model choice

@dataclass
class ModelChoice:
    key: str  # a catalog key: e4b | e2b | a user-defined one
    config: Path  # the planner config it runs with
    model: ModelFile
    ram_gb: float
    low_ram: bool
    overrides: dict[str, Any] = field(default_factory=dict)  # planner-config overrides from the catalog entry


def total_ram_gb() -> float:
    env = os.environ.get("GROUNDER_VOICE_RAM_GB")  # tests and dry runs
    if env:
        return float(env)
    import psutil

    return psutil.virtual_memory().total / 2**30


def _choice(cfg: Any, key: str, configs: Path, ram: float, low: bool) -> ModelChoice:
    entry = cfg.entry(key)
    conf = Path(os.path.expanduser(str(entry.get("config") or "voice-v6-tinyasr.toml")))
    conf = conf if conf.is_absolute() else configs / conf
    m = model_file(key, entry)
    overrides = {"model.file": m.rel} if m.rel else {}
    if m.sha256:
        overrides["model.sha256"] = m.sha256
    overrides.update({str(k): v for k, v in (entry.get("overrides") or {}).items()})
    return ModelChoice(key, conf, m, ram, low, overrides)


def choose_model(emit: Emit, configs: Path | None = None, force: str = "", engine_cfg: Any = None,
                 remote: str = "") -> ModelChoice:
    """The engine config's ``model`` (or ``force``) when set; else the RAM rule: the catalog ``default`` at
    ``low_ram_gb`` and up, below that a warning and ``low_ram_model`` when its planner config exists. With a
    ``remote`` LLM the model doesn't use this computer's memory: the default, no RAM rule."""
    from .engine_config import CATALOG, load_engine_config

    configs = configs or paths.configs_dir()
    cfg = engine_cfg or load_engine_config(catalog=configs / CATALOG
                                           if (configs / CATALOG).is_file() else None)
    ram = total_ram_gb()
    low = ram < cfg.low_ram_gb
    key = force or ("" if cfg.model in ("", "auto") else cfg.model)
    if key:
        ch = _choice(cfg, key, configs, ram, low)
        emit("ram", "warning" if low and key == cfg.default else "ok", None, ram_gb=round(ram, 1), model=key,
             **({"detail": f"{ram:.0f} GB of memory; {key} chosen in the engine config"} if low else {}))
        return ch
    main = _choice(cfg, cfg.default, configs, ram, low)
    if remote:
        emit("ram", "ok", None, ram_gb=round(ram, 1), model=main.key, detail=f"the model runs at {remote}")
        return main
    if low and cfg.low_ram_model:
        small = _choice(cfg, cfg.low_ram_model, configs, ram, low)
        label = cfg.entry(cfg.low_ram_model).get("label") or cfg.low_ram_model
        if small.config.is_file():
            emit("ram", "warning", None, ram_gb=round(ram, 1), model=small.key,
                 detail=f"{ram:.0f} GB of memory: using the smaller {label} model (less accurate)")
            return small
        emit("ram", "warning", None, ram_gb=round(ram, 1), model=main.key,
             detail=f"{ram:.0f} GB of memory is under the {cfg.low_ram_gb:.0f} GB {main.key} needs; "
                    f"no {small.config.name}, trying {main.key} anyway")
        return main
    emit("ram", "ok", None, ram_gb=round(ram, 1), model=main.key)
    return main


# --------------------------------------------------------------------------- permissions

def _objc():
    import ctypes
    import ctypes.util

    objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    return objc


def mac_microphone() -> str:
    """AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeAudio, read without a prompt."""
    import ctypes

    ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AVFoundation.framework/AVFoundation")
    objc = _objc()
    send = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p)(("objc_msgSend", objc))
    nsstring = send(objc.objc_getClass(b"NSString"), objc.sel_registerName(b"stringWithUTF8String:"), b"soun")
    status_of = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
    status = status_of(objc.objc_getClass(b"AVCaptureDevice"), objc.sel_registerName(b"authorizationStatusForMediaType:"),
                       nsstring)
    return {0: "not_determined", 1: "restricted", 2: "denied", 3: "granted"}.get(int(status), "unknown")


def mac_accessibility() -> str:
    import ctypes

    ax = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    ax.AXIsProcessTrusted.restype = ctypes.c_bool
    return "granted" if ax.AXIsProcessTrusted() else "denied"


def mac_screen_recording() -> str:
    import ctypes

    cg = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
    return "granted" if cg.CGPreflightScreenCaptureAccess() else "denied"


def windows_microphone(reg: Any = None) -> str:
    """Settings > Privacy > Microphone: the machine switch, the per-user switch and "let desktop apps access"."""
    if reg is None:
        import winreg as reg  # type: ignore[no-redef]
    key = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"

    def value(root: Any, sub: str) -> str:
        try:
            with reg.OpenKey(root, sub) as k:
                return str(reg.QueryValueEx(k, "Value")[0])
        except OSError:
            return ""

    machine = value(reg.HKEY_LOCAL_MACHINE, key)
    user = value(reg.HKEY_CURRENT_USER, key)
    desktop = value(reg.HKEY_CURRENT_USER, key + r"\NonPackaged")
    if "Deny" in (machine, user, desktop):
        return "denied"
    if not (machine or user or desktop):
        return "unknown"
    return "granted"


PERMISSION_GUIDE = {
    "permission.microphone": "System Settings > Privacy & Security > Microphone",
    "permission.accessibility": "System Settings > Privacy & Security > Accessibility",
    "permission.screen_recording": "System Settings > Privacy & Security > Screen & System Audio Recording",
    "permission.windows_microphone": "Settings > Privacy & security > Microphone (also: Let desktop apps access your microphone)",
}


def check_permissions(emit: Emit, platform: str | None = None, checks: dict[str, Callable[[], str]] | None = None) -> dict[str, str]:
    """Report each permission as a setup event; never prompts. Returns {item: status}."""
    platform = platform or sys.platform
    if checks is None:
        if platform == "darwin":
            checks = {"permission.microphone": mac_microphone, "permission.accessibility": mac_accessibility,
                      "permission.screen_recording": mac_screen_recording}
        elif platform == "win32":
            checks = {"permission.windows_microphone": windows_microphone}
        else:
            checks = {}
    out: dict[str, str] = {}
    for item, fn in checks.items():
        try:
            status = fn()
        except Exception as exc:  # a missing framework, a locked registry: unknown, never a crash
            status = "unknown"
            emit(item, status, None, detail=f"{type(exc).__name__}: {exc}"[:200], guide=PERMISSION_GUIDE.get(item, ""))
            out[item] = status
            continue
        out[item] = status
        emit(item, status, None, guide=PERMISSION_GUIDE.get(item, "") if status != "granted" else "")
    return out


# --------------------------------------------------------------------------- downloads

class Verified:
    """sha256 results cached by (path, size, mtime_ns): a 5 GB GGUF is hashed once, not at every start."""

    def __init__(self, file: Path) -> None:
        self.file = file
        try:
            self.data: dict[str, Any] = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    @staticmethod
    def _key(path: Path) -> str:
        st = path.stat()
        return f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}"

    def sha(self, path: Path, progress: Callable[[float], None] | None = None) -> str:
        key = self._key(path)
        if key in self.data:
            return self.data[key]
        digest = sha256_file(path, progress)
        self.data[key] = digest
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            self.file.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        except OSError:
            pass
        return digest


def sha256_file(path: Path, progress: Callable[[float], None] | None = None, chunk: int = 1 << 22) -> str:
    h = hashlib.sha256()
    total = max(1, path.stat().st_size)
    done = 0
    last = 0.0
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            h.update(block)
            done += len(block)
            if progress is not None and time.monotonic() - last > 0.5:
                last = time.monotonic()
                progress(done / total)
    return h.hexdigest()


class SetupError(RuntimeError):
    pass


def _fetch(url: str, part: Path, on_bytes: Callable[[int, int], None], client: Any = None) -> None:
    """Download ``url`` into ``part``, resuming from its current size (Range). ``on_bytes(done, total)``."""
    import httpx

    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    own = client is None
    client = client or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30.0, read=60.0))
    try:
        with client.stream("GET", url, headers=headers) as r:
            if r.status_code == 416:  # the part is already whole
                return
            if r.status_code == 200 and have:
                have = 0  # the server ignored the range: start over
                part.unlink(missing_ok=True)
            if r.status_code not in (200, 206):
                raise SetupError(f"download failed: HTTP {r.status_code} for {url}")
            length = int(r.headers.get("content-length") or 0)
            total = have + length if length else 0
            done = have
            with part.open("ab") as fh:
                for block in r.iter_bytes():  # as received: a dropped connection keeps what came in
                    fh.write(block)
                    done += len(block)
                    on_bytes(done, total)
    finally:
        if own:
            client.close()


def ensure_file(m: ModelFile, emit: Emit, root: Path | None = None, verified: Verified | None = None,
                client: Any = None, download: bool = True) -> Path:
    """The verified local path of ``m``: an existing good copy (data dir, then dev locations), else a download."""
    root = root or paths.models_dir()
    verified = verified or Verified(root / "verified.json")
    target = root / m.rel
    item = f"model.{m.key}"
    if not m.sha256:  # a local GGUF named in engine.toml without a pin: used as it is
        for cand in m.dev_paths():
            if cand.is_file():
                emit(item, "ok", 1.0, path=str(cand), pinned=False)
                return cand
        emit(item, "missing", None, detail="the engine config's path does not exist")
        raise SetupError(f"{m.key}: {', '.join(m.dev) or 'no path'} not found")
    for cand in [target, *m.dev_paths()]:
        if cand.is_file():
            emit(item, "verifying", 0.0, path=str(cand))
            got = verified.sha(cand, lambda p: emit(item, "verifying", round(p, 3)))
            if got == m.sha256:
                emit(item, "ok", 1.0, path=str(cand))
                return cand
            if cand == target:
                target.unlink()  # a bad copy in our own dir: fetch again
    if not download or not m.url:
        emit(item, "missing", None)
        raise SetupError(f"{m.key} is not downloaded")
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + (".gz" if m.gz_sha256 else "") + ".part")
    last = [0.0]

    def on_bytes(done: int, total: int) -> None:
        total = total or m.size
        if time.monotonic() - last[0] > 0.25:
            last[0] = time.monotonic()
            emit(item, "downloading", round(done / total, 4) if total else None, bytes=done, total=total or None)

    emit(item, "downloading", 0.0, total=m.size or None)
    for attempt in range(3):
        try:
            _fetch(m.url, part, on_bytes, client)
            break
        except SetupError:
            raise
        except Exception as exc:  # a dropped connection: resume from the part
            if attempt == 2:
                emit(item, "failed", None, detail=f"{type(exc).__name__}: {exc}"[:200])
                raise SetupError(f"{m.key}: download failed: {exc}") from exc
            time.sleep(1.0 + attempt)
    emit(item, "verifying", 0.0)
    if m.gz_sha256:
        if sha256_file(part) != m.gz_sha256:
            part.unlink(missing_ok=True)
            emit(item, "failed", None, detail="sha256 mismatch (download)")
            raise SetupError(f"{m.key}: sha256 mismatch")
        tmp = target.with_name(target.name + ".tmp")
        with gzip.open(part, "rb") as src, tmp.open("wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        part.unlink(missing_ok=True)
        part = tmp
    if sha256_file(part) != m.sha256:
        part.unlink(missing_ok=True)
        emit(item, "failed", None, detail="sha256 mismatch")
        raise SetupError(f"{m.key}: sha256 mismatch")
    os.replace(part, target)
    verified.sha(target)  # cache the hash for the next start
    emit(item, "ok", 1.0, path=str(target))
    return target


@dataclass
class Models:
    llm: Path | None  # None: the LLM runs elsewhere (engine config llm_url)
    tinyasr_dir: Path  # holds en-ru-uk.tzf and silero_vad.onnx (the helper's two arguments)
    silero: Path
    smart_turn: Path


def ensure_models(choice: ModelChoice, emit: Emit, root: Path | None = None, download: bool = True,
                  client: Any = None, llm: bool = True) -> Models:
    root = root or paths.models_dir()
    verified = Verified(root / "verified.json")
    pack = ensure_file(TINYASR_PACK, emit, root, verified, client, download)
    silero = ensure_file(SILERO, emit, root, verified, client, download)
    turn = ensure_file(SMART_TURN, emit, root, verified, client, download)
    gguf = ensure_file(choice.model, emit, root, verified, client, download) if llm else None
    asr_dir = pack.parent
    if not (asr_dir / "silero_vad.onnx").is_file():
        # the helper wants both files in one folder: the pack is in a dev cache and Silero is elsewhere
        asr_dir = root / "tinyasr" / TINYASR_REV
        asr_dir.mkdir(parents=True, exist_ok=True)
        for src in (pack, silero):
            dst = asr_dir / src.name
            if not dst.exists():
                shutil.copyfile(src, dst)
    return Models(gguf, asr_dir, silero, turn)
