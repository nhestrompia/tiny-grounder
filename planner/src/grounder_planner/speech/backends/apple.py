"""Apple on-device recognition through the ``speechcli`` Swift helper (planner/speech/apple).

The helper uses SpeechAnalyzer with SpeechTranscriber when the machine supports it, else
DictationTranscriber (both on device, macOS 26), and SFSpeechRecognizer with
requiresOnDeviceRecognition as a last resort. Recognition runs in Apple's speech service, so the
helper's own memory is small; the service's memory is reported separately by the benchmark.

``command`` is the argv prefix that runs the helper, e.g. ``[".build/release/speechcli"]`` locally or
an ssh wrapper for the test VM. ``path_map`` turns a local audio path into the path the helper sees.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Callable

from ..base import EventCallback, SpeechInput, TranscriptEvent, Utterance


def parse_events(lines: list[str]) -> tuple[dict[str, Utterance], dict]:
    """Group speechcli JSON lines by file. Returns (utterances by helper path, summary)."""
    utts: dict[str, Utterance] = {}
    summary: dict = {}
    extra: dict[str, dict] = {}
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = ev.get("event")
        if kind == "summary":
            summary = ev
            continue
        f = ev.get("file")
        if not f:
            continue
        u = utts.setdefault(f, Utterance())
        if kind == "start":
            u.audio_s = float(ev.get("audio_s", 0.0))
            extra.setdefault(f, {})["module"] = ev.get("module")
        elif kind == "partial":
            u.events.append(TranscriptEvent("partial", ev.get("text", ""), float(ev["t"]), bool(ev.get("stable"))))
        elif kind == "end_audio":
            u.end_audio_t = float(ev["t"])
        elif kind == "final":
            u.events.append(TranscriptEvent("final", ev.get("text", ""), float(ev["t"]), True))
        elif kind == "error":
            u.error = ev.get("message", "error")
        elif kind == "asset_install":
            extra.setdefault(f, {})["asset_install_s"] = ev.get("seconds")
    summary["per_file"] = extra
    return utts, summary


class AppleSpeechInput(SpeechInput):
    name = "apple-on-device"

    def __init__(self, command: list[str], *, module: str = "auto", path_map: Callable[[Path], str] = str,
                 timeout: float = 1800.0) -> None:
        self.command = command
        self.module = module
        self.path_map = path_map
        self.timeout = timeout
        self.last_summary: dict = {}

    def _run(self, paths: list[Path], realtime: bool) -> list[Utterance]:
        argv = [*self.command, "transcribe", "--module", self.module, *(["--realtime"] if realtime else [])]
        argv += [self.path_map(p) for p in paths]
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout, check=False)
        utts, summary = parse_events(proc.stdout.splitlines())
        summary["returncode"] = proc.returncode
        if proc.returncode != 0:
            summary["stderr"] = proc.stderr[-2000:]
        self.last_summary = summary
        out = []
        for p in paths:
            u = utts.get(self.path_map(p))
            if u is None:
                u = Utterance(error=f"no output (rc={proc.returncode}) {proc.stderr[-300:]}")
            out.append(u)
        return out

    def transcribe_file(self, path: Path, *, realtime: bool = True, on_event: EventCallback | None = None) -> Utterance:
        u = self._run([Path(path)], realtime)[0]
        if on_event:
            for ev in u.events:
                on_event(ev)
        return u

    def transcribe_files(self, paths: list[Path], *, realtime: bool = True) -> list[Utterance]:
        return self._run([Path(p) for p in paths], realtime)
