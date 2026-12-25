"""Apple on-device recognition through the ``speechcli`` Swift helper (planner/speech/apple).

The helper uses SpeechAnalyzer with SpeechTranscriber when the machine supports it, else
DictationTranscriber (both on device, macOS 26), and SFSpeechRecognizer with
requiresOnDeviceRecognition as a last resort. Recognition runs in Apple's speech service, so the
helper's own memory is small; the service's memory is reported separately by the benchmark.

``command`` is the argv prefix that runs the helper, e.g. ``[".build/release/speechcli"]`` locally or
an ssh wrapper for the test VM. ``path_map`` turns a local audio path into the path the helper sees.

Live use (``ptt_start``/``push_audio``/``ptt_end``) keeps one ``speechcli stream`` process running
across utterances. Audio goes to its stdin as framed 16 kHz mono int16 PCM (see Stream.swift). A
reader thread parses each JSON line as it arrives and calls ``on_event`` immediately, so a spoken
"stop" reaches the StopController while the user is still holding push-to-talk. Event times are
on this process's clock, measured from ``ptt_start``, so they include the pipe (and, for the VM,
the ssh) transport. ``transcribe_file(realtime=True)`` uses this path; ``realtime=False`` uses the
batch ``transcribe`` command.

``context`` (file and app names) goes to SpeechAnalyzer as contextual strings: a ``C`` frame before
``B`` in the live path, ``--context`` arguments in the batch path.

``prepare`` and ``retention`` select how the helper prepares recognizers (see Stream.swift):
``after-final`` (default) prepares the next one right after each final; ``at-begin`` prepares it when
push-to-talk starts. ``retention`` maps to ``SpeechAnalyzer.Options.modelRetention``.
"""
from __future__ import annotations

import array
import json
import struct
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from ..audio import feed_realtime, read_wav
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


def frame(kind: bytes, payload: bytes = b"") -> bytes:
    """One stdin message for ``speechcli stream``: type byte, little-endian u32 length, payload."""
    return kind + struct.pack("<I", len(payload)) + payload


def pcm16(samples) -> bytes:
    """Float samples in [-1, 1] (or already-int16 arrays) to little-endian int16 bytes."""
    if isinstance(samples, (bytes, bytearray)):
        return bytes(samples)
    if isinstance(samples, array.array) and samples.typecode == "h":
        out = array.array("h", samples)
    else:
        out = array.array("h", (max(-32768, min(32767, int(round(x * 32767.0)))) for x in samples))
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


class HelperError(RuntimeError):
    pass


def context_payload(context: list[str] | None) -> bytes:
    """``C`` frame payload: one string per line (newlines inside a name become spaces)."""
    return "\n".join(" ".join(c.split()) for c in (context or []) if c.strip()).encode()


class AppleSpeechInput(SpeechInput):
    name = "apple-on-device"
    supports_context = True

    def __init__(self, command: list[str], *, module: str = "auto", path_map: Callable[[Path], str] = str,
                 timeout: float = 1800.0, ready_timeout: float = 60.0, final_timeout: float = 30.0,
                 prepare: str = "after-final", retention: str = "default") -> None:
        if prepare not in ("after-final", "at-begin"):
            raise ValueError(f"prepare must be after-final or at-begin, not {prepare!r}")
        self.command = command
        self.module = module
        self.prepare = prepare
        self.retention = retention
        self.path_map = path_map
        self.timeout = timeout
        self.ready_timeout = ready_timeout
        self.final_timeout = final_timeout
        self.last_summary: dict = {}
        # live helper state
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._done = threading.Event()
        self._cur_id = ""
        self._utt: Utterance | None = None
        self._on_event: EventCallback | None = None
        self._t0 = 0.0
        self._clock = time.perf_counter
        self.helper_start_s: float | None = None  # spawn -> first "ready" (includes ssh for the VM)
        self.prepare_s: list[float] = []  # helper-side recognizer preparation per "ready"
        self.helper_events: list[dict] = []  # raw "final"/"context"/"ready" lines, for timing analysis
        self.stderr_tail = ""
        self._samples = 0
        self._open = False

    # -- live helper -----------------------------------------------------------------------------
    def load(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        t = self._clock()
        self._ready.clear()
        argv = [*self.command, "stream", "--module", self.module]
        if self.prepare != "after-final":
            argv += ["--prepare", self.prepare]
        if self.retention != "default":
            argv += ["--retention", self.retention]
        self._proc = subprocess.Popen(argv, stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        self._reader = threading.Thread(target=self._read_loop, name="speechcli-reader", daemon=True)
        self._reader.start()
        threading.Thread(target=self._drain_stderr, daemon=True).start()
        if not self._ready.wait(self.ready_timeout):
            self.close()
            raise HelperError(f"speechcli stream not ready after {self.ready_timeout} s: {self.stderr_tail[-300:]}")
        self.helper_start_s = self._clock() - t

    def _drain_stderr(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stderr is not None
        for line in proc.stderr:
            self.stderr_tail = (self.stderr_tail + line.decode(errors="replace"))[-4000:]

    def _read_loop(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        for raw in proc.stdout:
            now = self._clock()
            try:
                ev = json.loads(raw)
            except json.JSONDecodeError:
                continue
            kind = ev.get("event")
            if kind == "ready":
                if ev.get("prepare_s"):
                    self.prepare_s.append(float(ev.get("prepare_s", 0.0)))
                self.helper_events.append(ev)
                self._ready.set()
                continue
            if kind in ("final", "context"):
                self.helper_events.append(ev)
            if kind == "summary":
                self.last_summary = ev
                continue
            with self._lock:
                if ev.get("file") not in (self._cur_id, "") or self._utt is None:
                    continue
                utt, cb, t = self._utt, self._on_event, now - self._t0
            if kind in ("partial", "final"):
                te = TranscriptEvent(kind, ev.get("text", ""), t, bool(ev.get("stable", kind == "final")))
                utt.events.append(te)
                if cb is not None:
                    try:
                        cb(te)  # straight from the reader thread: no waiting for the utterance to end
                    except Exception as exc:  # a failing callback must not kill the reader and hang ptt_end
                        utt.error = utt.error or f"on_event failed: {type(exc).__name__}: {exc}"
                if kind == "final":
                    self._done.set()
            elif kind == "error":
                utt.error = ev.get("message", "error")
                if ev.get("file"):
                    self._done.set()
        self._ready.set()  # unblock waiters if the helper died
        self._done.set()

    def _send(self, data: bytes) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            raise HelperError(f"speechcli stream is not running: {self.stderr_tail[-300:]}")
        proc.stdin.write(data)
        proc.stdin.flush()

    def ptt_start(self, on_event: EventCallback | None = None, *, context: list[str] | None = None) -> None:
        if self._open:
            raise RuntimeError("ptt_start called while the previous utterance is still open; call ptt_end first")
        self.load()
        if not self._ready.wait(self.ready_timeout):  # the helper prewarms the next recognizer after each final
            raise HelperError(f"speechcli stream not ready for a new utterance after {self.ready_timeout} s")
        uid = uuid.uuid4().hex[:12]
        with self._lock:
            self._cur_id = uid
            self._utt = Utterance()
            self._on_event = on_event
            self._done.clear()
            self._ready.clear()
            self._t0 = self._clock()
            self._samples = 0
            self._open = True
        if context:
            self._send(frame(b"C", context_payload(context)))
        self._send(frame(b"B", uid.encode()))

    def push_audio(self, samples) -> None:
        data = pcm16(samples)
        self._samples += len(data) // 2
        self._send(frame(b"A", data))

    def ptt_end(self) -> Utterance:
        if not self._open or self._utt is None:
            raise RuntimeError("ptt_end without ptt_start")
        self._open = False
        utt = self._utt
        utt.end_audio_t = self._clock() - self._t0
        utt.audio_s = self._samples / self.sample_rate
        self._send(frame(b"E"))
        if not self._done.wait(self.final_timeout):
            utt.error = utt.error or f"no final transcript within {self.final_timeout} s"
        if self._proc is not None and self._proc.poll() is not None and not utt.error and utt.final is None:
            utt.error = f"speechcli exited ({self._proc.returncode}): {self.stderr_tail[-300:]}"
        with self._lock:
            self._on_event = None
        return utt

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        if self._reader is not None:
            self._reader.join(timeout=5)

    # -- batch helper --------------------------------------------------------------------------

    def _run(self, paths: list[Path], realtime: bool, context: list[str] | None = None) -> list[Utterance]:
        argv = [*self.command, "transcribe", "--module", self.module, *(["--realtime"] if realtime else [])]
        for c in context or []:
            argv += ["--context", " ".join(c.split())]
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

    def transcribe_file(self, path: Path, *, realtime: bool = True, on_event: EventCallback | None = None,
                        context: list[str] | None = None) -> Utterance:
        if not realtime:  # batch: the helper reads the file itself; events are replayed afterwards
            u = self._run([Path(path)], False, context)[0]
            if on_event:
                for ev in u.events:
                    on_event(ev)
            return u
        samples, rate = read_wav(Path(path))
        if rate != self.sample_rate:
            raise ValueError(f"{path}: expected {self.sample_rate} Hz audio, got {rate}")
        self.ptt_start(on_event, context=context)
        feed_realtime(samples, rate, self.push_audio, realtime=True, start=self._t0)
        return self.ptt_end()

    def transcribe_files(self, paths: list[Path], *, realtime: bool = True) -> list[Utterance]:
        if not realtime:
            return self._run([Path(p) for p in paths], False)
        return [self.transcribe_file(p, realtime=True) for p in paths]
