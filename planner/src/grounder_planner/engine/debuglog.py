"""The engine's per-session debug log and the "Report a problem" zip. Local only: nothing here is ever uploaded.

One JSON line per record in ``<data>/logs/sessions/session-<start>-<pid>.jsonl``:

* the listener: speech start and end (stream seconds), the turn model's verdict (probability, why the turn ended),
  partials, the final ASR text, the turn classifier's verdict, and every utterance that did not become a request,
  with its reason (``too short``, ``no words``, ``not a request``, ``background``, ``not listening``, ``busy``, ...);
* requests: start, every plan/step event with its time, the current step every 2 s while acting, the outcome;
* commands from the app (no tokens) and engine state changes.

A session file rotates at ``max_bytes`` (``.1.jsonl``, ``.2.jsonl``, ... up to ``max_parts``); session files older
than ``keep_days`` are deleted when an engine starts. ``make_report()`` zips the last sessions' logs, engine.log, the
tail of llama-server.log, preferences.json and engine.toml (never engine.json: it holds the token) into
``<data>/reports/`` for the user to send themselves.
"""
from __future__ import annotations

import json
import os
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from . import paths

KEEP_DAYS = 7


def sessions_dir() -> Path:
    return paths.data_dir() / "logs" / "sessions"


def prune(root: Path | None = None, keep_days: float = KEEP_DAYS, now: float | None = None) -> list[Path]:
    root = root or sessions_dir()
    cutoff = (now or time.time()) - keep_days * 86400
    gone = []
    for f in root.glob("session-*.jsonl"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
                gone.append(f)
        except OSError:
            pass
    return gone


def _jsonable(v: Any) -> Any:
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    kind = getattr(v, "kind", None)
    if kind is not None:  # a Verdict
        return {k: _jsonable(getattr(v, k)) for k in ("kind", "source", "reason", "ms", "text") if hasattr(v, k)}
    return str(v)


class DebugLog:
    def __init__(self, root: Path | None = None, max_bytes: int = 5 << 20, max_parts: int = 5,
                 keep_days: float = KEEP_DAYS) -> None:
        self.root = root or sessions_dir()
        self.root.mkdir(parents=True, exist_ok=True)
        prune(self.root, keep_days)
        self.name = f"session-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}"
        self.path = self.root / f"{self.name}.jsonl"
        self.max_bytes, self.max_parts = max_bytes, max_parts
        self.part = 0
        self.lock = threading.Lock()
        self.t0 = time.monotonic()

    def write(self, kind: str, **fields: Any) -> None:
        rec = {"t": round(time.time(), 3), "s": round(time.monotonic() - self.t0, 3), "kind": kind,
               **{k: _jsonable(v) for k, v in fields.items() if v is not None}}
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        with self.lock:
            try:
                if self.path.exists() and self.path.stat().st_size + len(line) > self.max_bytes:
                    self._rotate()
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
            except OSError:
                pass  # a full disk never stops the engine

    def _rotate(self) -> None:
        # session.jsonl -> session.1.jsonl -> ... ; the oldest part beyond max_parts is dropped
        last = self.root / f"{self.name}.{self.max_parts}.jsonl"
        last.unlink(missing_ok=True)
        for i in range(self.max_parts - 1, 0, -1):
            src = self.root / f"{self.name}.{i}.jsonl"
            if src.exists():
                os.replace(src, self.root / f"{self.name}.{i + 1}.jsonl")
        os.replace(self.path, self.root / f"{self.name}.1.jsonl")


def make_report(sessions: int = 2, out_dir: Path | None = None) -> Path:
    """Zip the last ``sessions`` sessions' logs and the engine's other logs for the user to send (never uploaded)."""
    data, state = paths.data_dir(), paths.state_dir()
    out_dir = out_dir or data / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"grounder-voice-report-{datetime.now():%Y%m%d-%H%M%S}.zip"
    root = sessions_dir()
    names = sorted({f.name.split(".")[0] for f in root.glob("session-*.jsonl")},
                   key=lambda n: max(f.stat().st_mtime for f in root.glob(f"{n}*.jsonl")))[-sessions:] if root.is_dir() else []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n in names:
            for f in sorted(root.glob(f"{n}*.jsonl")):
                z.write(f, f"sessions/{f.name}")
        for f, arc in ((data / "logs" / "engine.log", "engine.log"), (state / "logs" / "engine.log", "engine.app.log"),
                       (state / "session" / "engine.jsonl", "requests.jsonl"),
                       (state / "preferences.json", "preferences.json"), (state / "engine.toml", "engine.toml")):
            if f.is_file():
                z.write(f, arc)
        llama = data / "logs" / "llama-server.log"
        if llama.is_file():
            with llama.open("rb") as fh:
                fh.seek(max(0, llama.stat().st_size - (2 << 20)))
                z.writestr("llama-server.tail.log", fh.read())
        z.writestr("about.json", json.dumps({"made": datetime.now().isoformat(timespec="seconds"),
                                             "sessions": names}, indent=1))
    return out
