"""From speech to the request grounder-voice acts on: recognizer, then the same repair path for every backend.

    transcript = asr.transcribe(samples, context=names)        # TinyASR biases toward ``names``; Parakeet ignores them
    request    = clean(resolve_entities(repair_extensions(transcript), names, protect_new_names=True).text)
    checked    = check_heard(request, names, asr.last_words)   # known-site match, confirm questions (heard_check.py)

``names`` are the on-screen names for this turn (``ScreenNames``): file names the session's receipts showed, the
target's running apps, and any the caller adds (a dev task's scratch folder). The resolver and TinyASR's context
phrases get the same list.

    python -m grounder_planner.assistant.heard --asr tinyasr [--config CFG] [--names-json NAMES] CLIP.wav ...

prints one JSON line per clip (heard, request, asr_ms, load_s); the dev runner (tools/voice_dev.py) uses it so the
recognizer runs in the planner's environment.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Iterable

from ..speech.context import dedupe, parse_lsappinfo
from .cleanup import clean
from .heard_check import Checked, check_heard


class ParakeetTurn:
    """Parakeet TDT 0.6B v2 int8 as ``transcribe(samples, context)``; the context is not used by the recognizer."""

    name = "parakeet-tdt-0.6b-v2-int8"

    def __init__(self, threads: int = 4) -> None:
        self.threads = threads
        self.inner: Any = None
        self.load_s = 0.0

    def load(self) -> None:
        if self.inner is None:
            from ..speech.backends.parakeet import ParakeetSpeechInput, available

            why = available()
            if why:
                raise SystemExit(f"speech unavailable: {why}")
            t = time.perf_counter()
            self.inner = ParakeetSpeechInput(num_threads=self.threads)
            self.inner.load()
            self.load_s = time.perf_counter() - t

    def transcribe(self, samples: Any, context: list[str] | None = None) -> str:
        self.load()
        return str(self.inner._decode(samples)).strip()

    def close(self) -> None:
        self.inner = None


def make_asr(speech: Any) -> Any:
    """The configured recognizer (``config.SpeechConfig``); loaded, so the first turn isn't the cold start."""
    if speech.asr == "parakeet":
        asr: Any = ParakeetTurn(threads=speech.threads)
    elif speech.asr == "tinyasr":
        from ..speech.backends.tinyasr import TinyASRSpeechInput, available

        why = available(speech.tinyasr_pack)
        if why:
            raise SystemExit(f"speech unavailable: {why}")
        asr = TinyASRSpeechInput(speech.tinyasr_pack, context_score=speech.context_score,
                                 interrupt_score=speech.interrupt_score, pad_ms=speech.pad_ms, beam=speech.beam,
                                 threads=speech.threads)
    else:
        raise SystemExit(f"unknown speech.asr {speech.asr!r} (parakeet | tinyasr)")
    asr.load()
    return asr


def resolve_request(transcript: str, names: Iterable[str]) -> str:
    """repair_extensions -> resolve_entities (new names left alone) -> cleanup: the path the study's e2e numbers use."""
    from ..speech.resolve import repair_extensions, resolve_entities

    text = repair_extensions(transcript)
    text = resolve_entities(text, list(names), protect_new_names=True).text
    return clean(text)


def hear(asr: Any, samples: Any, names: Iterable[str] = ()) -> dict[str, Any]:
    names = list(names)
    started = time.monotonic()
    transcript = asr.transcribe(samples, context=names)
    asr_ms = (time.monotonic() - started) * 1000
    request = resolve_request(transcript, names) if transcript else ""
    checked = check_heard(request, names, getattr(asr, "last_words", None)) if request else Checked("")
    return {"heard": transcript, "request": checked.request, "ask": checked.ask, "offer": checked.offer, "fixes": checked.fixes,
            "unsure": checked.unsure, "asr_ms": round(asr_ms, 1), "names": len(names)}


# ------------------------------------------------------------------ on-screen names

_FILE = re.compile(r"\.[A-Za-z0-9]{1,5}$")
MAC_APPS = "lsappinfo list"
# windows with a title: the apps a user sees (tasklist would list every service)
WIN_APPS = ("Get-Process | Where-Object { $_.MainWindowTitle } | ForEach-Object { $_.ProcessName + '|' + $_.MainWindowTitle }")


def parse_win_apps(text: str) -> list[str]:
    names = []
    for line in text.splitlines():
        proc, _, title = line.strip().partition("|")
        if proc:
            names.append(proc)
        # "Downloads - File Explorer", "report.docx - Word": the part before " - " is what is on screen
        head = title.split(" - ")[0].strip()
        if head and head != proc:
            names.append(head)
    return names


def file_labels(labels: dict[str, str] | Iterable[str]) -> list[str]:
    """File-like names among receipt labels (what the resolver already uses: voice.known_names), newest first."""
    values = list(labels.values()) if isinstance(labels, dict) else list(labels)
    return list(dict.fromkeys(v for v in reversed(values) if isinstance(v, str) and _FILE.search(v.strip()) and len(v) < 120))


class ScreenNames:
    """The names the next turn is likely to say. ``refresh()`` asks the target for its running apps (one shell call);
    ``names(labels)`` adds the session's file names from receipts and ``extra``. Capped at ``limit``."""

    def __init__(self, shell: Any = None, extra: Iterable[str] = (), limit: int = 64) -> None:
        self.shell = shell
        self.extra = list(extra)
        self.limit = limit
        self.apps: list[str] = []

    async def refresh(self) -> list[str]:
        if self.shell is None:
            return self.apps
        try:
            if self.shell.os_key == "windows":
                code, out = await self.shell.run(WIN_APPS, timeout=20)
                self.apps = parse_win_apps(out) if code == 0 else self.apps
            else:
                code, out = await self.shell.run(MAC_APPS, timeout=20)
                self.apps = parse_lsappinfo(out) if code == 0 else self.apps
        except Exception:  # context is a help, never a reason to fail a turn
            pass
        return self.apps

    def names(self, labels: dict[str, str] | Iterable[str] = ()) -> list[str]:
        return dedupe([*self.extra, *file_labels(labels), *self.apps])[: self.limit]


def names_arg(value: str) -> list[str]:
    """``--names-json``: inline JSON first (tools/voice_dev passes lists longer than a file name may be: a path test
    on that raises ENAMETOOLONG), then a path to a JSON file."""
    if not value:
        return []
    try:
        got = json.loads(value)
    except ValueError:
        got = json.loads(Path(value).read_text())
    return [str(x) for x in got]


def main(argv: list[str] | None = None) -> int:
    from ..config import load_config
    from ..speech.audio import read_wav

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--asr", default="", help="parakeet | tinyasr (default: the config's speech.asr)")
    ap.add_argument("--config", default="")
    ap.add_argument("--names-json", default="", help="a JSON list of on-screen names, or a path to one")
    ap.add_argument("clips", nargs="+")
    a = ap.parse_args(argv)
    import numpy as np

    overrides = {"speech.asr": a.asr} if a.asr else {}
    cfg = load_config(a.config or None, overrides)
    names = names_arg(a.names_json)
    asr = make_asr(cfg.speech)
    load_s = getattr(asr, "load_s", 0.0) or 0.0
    for clip in a.clips:
        samples, rate = read_wav(Path(clip))
        if rate != 16000:
            raise SystemExit(f"{clip}: want 16000 Hz, got {rate}")
        row = hear(asr, np.asarray(samples, dtype="float32"), names)
        print(json.dumps({"clip": clip, "asr": cfg.speech.asr, "load_s": round(load_s, 3), **row}, ensure_ascii=False), flush=True)
    close = getattr(asr, "close", None)
    if close:
        close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
