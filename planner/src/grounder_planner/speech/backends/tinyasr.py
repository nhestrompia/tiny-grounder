"""TinyASR (Telegram, 66 M params, int4, en-ru-uk pack) through a resident helper process.

Setup and the numbers behind the defaults: docs/asr-study.md (the study) and docs/voice-v0.md ("TinyASR in the agent").

* One model, loaded once, in ``planner/speech/tinyasr_helper`` (our Rust binary over the pinned ``tinyasr`` crate; built
  by ``fetch.sh``, which also fetches the weights by revision and sha256). It talks over stdin/stdout.
* The turn runs as a streaming ``Session`` biased with the on-screen names as context phrases (score 1.3, beam 4): the
  study's best one-pack setting. 300 ms of silence is appended before a turn is finished.
* An always-on interrupt listener is a second ``Session`` over the same loaded model, biased with the interrupt words
  (score 1.5). It reports ``InterruptEvent``s; the caller decides what a hit means (``base.is_stop_intent``).

Three ways in, all over the same helper:

* ``SpeechInput`` (``ptt_start`` / ``push_audio`` / ``ptt_end``, ``transcribe_file``), as the other backends.
* ``transcribe(samples, context=None) -> str``: one call per decoded span (the listening engine's ``TurnASR``).
* Streaming: ``start_turn(context, on_event)`` / ``feed(samples)`` / ``finish_turn() -> Utterance``, plus
  ``start_interrupts(on_interrupt)`` / ``stop_interrupts()``. ``feed`` goes to every open session, so one mic stream
  serves the turn and the listener.

Environment: ``TINYASR_HELPER`` (the binary), ``TINYASR_HOME`` (the model folder).
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from ..audio import feed_realtime, read_wav
from ..base import EventCallback, SpeechInput, TranscriptEvent, Utterance

PLANNER_DIR = Path(__file__).resolve().parents[4]
HELPER_DIR = PLANNER_DIR / "speech" / "tinyasr_helper"
HF_REV = "0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239"
PACK = "en-ru-uk"
CONTEXT_SCORE = 1.3
INTERRUPT_SCORE = 1.5
PAD_MS = 300
INTERRUPT_WORDS = ("stop", "cancel", "abort", "pause", "wait", "never mind", "hold on")
# A hit counts when the word is in two live updates in a row ("repeat") or in the final text: on the study's clips
# that catches 42/45 stops with 0 false fires on 441 commands; any single live update ("partial", "open") gave 6.
FIRE_STAGES = ("repeat", "final")
MAX_PHRASES = 64  # the crate reads at most 64 phrases (and keeps 32 paths)
FEED_SAMPLES = 10240  # 0.64 s pushes, as in the study's streaming runs
_SEP = "\x1f"


def helper_path() -> Path:
    return Path(os.environ.get("TINYASR_HELPER") or HELPER_DIR / "target" / "release" / "tinyasr-helper")


def model_dir() -> Path:
    return Path(os.environ.get("TINYASR_HOME") or Path.home() / ".cache" / "grounder-voice" / "tinyasr" / HF_REV)


def available(pack: str = PACK) -> str:
    """Empty when usable, else the reason it is not."""
    if not helper_path().exists():
        return f"{helper_path()} not built (run planner/speech/tinyasr_helper/fetch.sh)"
    for name in (f"{pack}.tzf", "silero_vad.onnx"):
        if not (model_dir() / name).exists():
            return f"{model_dir() / name} missing (run planner/speech/tinyasr_helper/fetch.sh)"
    return ""


def spoken_forms(name: str) -> list[str]:
    """A file name is also said without its extension ("lease renewal.pdf" -> "lease renewal")."""
    m = re.match(r"^(.+)\.([A-Za-z0-9]{1,5})$", name)
    return [name, m.group(1)] if m else [name]


def context_phrases(names: Iterable[str] | None, limit: int = MAX_PHRASES) -> list[str]:
    """The on-screen names as the helper's context phrases: spoken forms, deduplicated, in order, capped."""
    out: list[str] = []
    seen: set[str] = set()
    for name in names or ():
        for form in spoken_forms(" ".join(str(name).replace("\t", " ").replace(_SEP, " ").split())):
            if form and form.lower() not in seen:
                seen.add(form.lower())
                out.append(form)
    return out[:limit]


def to_pcm16(samples: Any) -> bytes:
    import numpy as np

    arr = np.asarray(samples)
    if arr.dtype == np.int16:
        return arr.tobytes()
    return (np.clip(np.asarray(arr, dtype=np.float32), -1.0, 32767 / 32768) * 32768.0).astype("<i2").tobytes()


def _wkey(w: str) -> str:
    return re.sub(r"[^\w%']+", "", w.casefold())


def word_confidence(text: str, nbest: list) -> list[tuple[str, float]]:
    """Each final word with the beam's agreement on it (0..1): the newest search whose best hypothesis has the word,
    and the posterior share (softmax of the total log-probabilities) of that search's hypotheses that have it too.
    A word no search wrote (a formatter's) is 1.0. ``nbest``: the helper's lists, oldest first, each
    [[words, logp], ...] best first."""
    lists = []
    for lst in nbest:
        hyps = [([_wkey(w) for w in h[0]], float(h[1])) for h in lst if isinstance(h, list) and len(h) == 2]
        if not hyps:
            continue
        top = max(lp for _, lp in hyps)
        ps = [math.exp(lp - top) for _, lp in hyps]
        z = sum(ps) or 1.0
        lists.append([(set(ws), ws, p / z) for (ws, _), p in zip(hyps, ps)])
    out = []
    for w in text.split():
        k = _wkey(w)
        conf = 1.0
        for hyps in reversed(lists):
            if k and k in hyps[0][0]:
                conf = sum(p for ws, _, p in hyps if k in ws)
                break
        out.append((w, round(min(1.0, conf), 3)))
    return out


@dataclass(frozen=True)
class InterruptEvent:
    """A hit of the interrupt listener. ``stage``: "partial" (in one live update), "repeat" (two in a row), "open" (in
    the committed or full-context text) or "final"; see the helper's main.rs."""

    word: str
    text: str
    stage: str
    audio_s: float  # listener audio at the hit (s since the listener session started)
    t: float  # perf_counter when the event arrived


class Helper:
    """The resident process: one loaded model, sessions by name, events by name."""

    def __init__(self, pack: str = PACK, *, beam: int = 4, threads: int = 4, extra_pack: str = "") -> None:
        why = available(pack)
        if why:
            raise RuntimeError(f"tinyasr unavailable: {why}")
        argv = [str(helper_path()), str(model_dir() / f"{pack}.tzf"), str(model_dir() / "silero_vad.onnx"),
                "--beam", str(beam), "--threads", str(threads)]
        if extra_pack:
            argv += ["--extra-pack", str(model_dir() / f"{extra_pack}.tzf")]
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._wlock = threading.Lock()
        self._cond = threading.Condition()
        self._finals: dict[str, dict] = {}
        self._rss: list[int] = []
        self._listeners: dict[str, Callable[[dict], None]] = {}
        ready = json.loads(self.proc.stdout.readline() or b"{}")  # type: ignore[union-attr]
        if ready.get("ev") != "ready":
            err = self.proc.stderr.read().decode(errors="replace")[-400:] if self.proc.poll() is not None else ""  # type: ignore[union-attr]
            raise RuntimeError(f"tinyasr helper failed to start: {ready} {err}")
        self.ready = ready
        self._reader = threading.Thread(target=self._read, name="tinyasr-events", daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            ev["_t"] = time.perf_counter()
            kind, sid = ev.get("ev"), ev.get("sid", "")
            if kind == "rss":
                with self._cond:
                    self._rss.append(int(ev["peak_rss"]))
                    self._cond.notify_all()
                continue
            fn = self._listeners.get(sid)
            if fn is not None:
                try:
                    fn(ev)
                except Exception:  # a broken callback must not stop the event thread
                    pass
            if kind in ("final", "error", "closed", "synced"):
                with self._cond:
                    self._finals[sid] = ev
                    self._cond.notify_all()
        with self._cond:
            self._finals["__exit__"] = {"ev": "exit"}
            self._cond.notify_all()

    def _send(self, line: str, payload: bytes = b"") -> None:
        if self.proc.poll() is not None:
            raise RuntimeError(f"tinyasr helper exited ({self.proc.returncode})")
        with self._wlock:
            assert self.proc.stdin is not None
            self.proc.stdin.write(line.encode("utf-8") + b"\n" + payload)
            self.proc.stdin.flush()

    def on(self, sid: str, fn: Callable[[dict], None] | None) -> None:
        if fn is None:
            self._listeners.pop(sid, None)
        else:
            self._listeners[sid] = fn

    def start(self, sid: str, phrases: list[str], score: float, *, keywords: bool = False) -> None:
        clean = [" ".join(p.replace("\t", " ").replace(_SEP, " ").split()) for p in phrases]
        with self._cond:
            self._finals.pop(sid, None)
        self._send(f"start\t{sid}\t{score}\t{1 if keywords else 0}\t{_SEP.join(p for p in clean if p)}")

    def audio(self, sid: str, samples: Any) -> None:
        data = to_pcm16(samples)
        if data:
            self._send(f"audio\t{sid}\t{len(data)}", data)

    def _wait(self, sid: str, timeout: float) -> dict:
        end = time.monotonic() + timeout
        with self._cond:
            while sid not in self._finals and "__exit__" not in self._finals:
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"tinyasr: no final for {sid} after {timeout:.0f}s")
                self._cond.wait(left)
            return self._finals.pop(sid, {"ev": "error", "msg": "helper exited"})

    def finish(self, sid: str, pad_ms: int = PAD_MS, timeout: float = 30.0) -> dict:
        self._send(f"finish\t{sid}\t{int(pad_ms)}")
        return self._wait(sid, timeout)

    def sync(self, sid: str, timeout: float = 30.0) -> None:
        """Wait until the helper has processed everything sent to ``sid`` so far."""
        with self._cond:
            self._finals.pop(sid, None)
        self._send(f"sync\t{sid}")
        self._wait(sid, timeout)

    def close_session(self, sid: str, timeout: float = 10.0) -> None:
        self._send(f"close\t{sid}")
        self._wait(sid, timeout)

    def peak_rss(self, timeout: float = 10.0) -> int:
        """The helper's peak RSS in bytes (after everything sent so far has been read by the helper)."""
        with self._cond:
            n = len(self._rss)
        self._send("rss")
        end = time.monotonic() + timeout
        with self._cond:
            while len(self._rss) <= n:
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError("tinyasr: no rss answer")
                self._cond.wait(left)
            return self._rss[-1]

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self._send("quit")
                self.proc.wait(timeout=5)
            except (RuntimeError, OSError, subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait()


class TinyASRSpeechInput(SpeechInput):
    """TinyASR as a ``SpeechInput``, a ``TurnASR`` (``transcribe``) and a streaming turn + interrupt listener."""

    name = "tinyasr-en-ru-uk"
    supports_context = True

    def __init__(self, pack: str = PACK, *, context_score: float = CONTEXT_SCORE, interrupt_score: float = INTERRUPT_SCORE,
                 pad_ms: int = PAD_MS, beam: int = 4, threads: int = 4, interrupt_words: Iterable[str] = INTERRUPT_WORDS,
                 extra_pack: str = "", fire_stages: Iterable[str] = FIRE_STAGES) -> None:
        self.fire_stages = tuple(fire_stages)
        self.pack, self.context_score, self.interrupt_score, self.pad_ms = pack, context_score, interrupt_score, pad_ms
        self.beam, self.threads, self.extra_pack = beam, threads, extra_pack
        self.interrupt_words = list(interrupt_words)
        self.name = f"tinyasr-{pack}"
        self.helper: Helper | None = None
        self.load_s: float | None = None
        self._lock = threading.Lock()  # one turn at a time
        self._utt: Utterance | None = None
        self._on_event: EventCallback | None = None
        self._t0 = 0.0
        self._n = 0
        self._sid = "main"
        self._turn_open = False
        self._kw_open = False
        self._on_interrupt: Callable[[InterruptEvent], None] | None = None
        self.interrupts: list[InterruptEvent] = []  # hits that fired (one per word, ``fire_stages``)
        self.hits: list[InterruptEvent] = []  # every stage the helper reported (diagnostics)
        self.listener_text = ""
        self.last_words: list[tuple[str, float]] = []  # the last turn's final words and their confidences

    # -- lifecycle ---------------------------------------------------------------------------
    def load(self) -> None:
        if self.helper is None:
            t = time.perf_counter()
            self.helper = Helper(self.pack, beam=self.beam, threads=self.threads, extra_pack=self.extra_pack)
            self.load_s = time.perf_counter() - t

    def close(self) -> None:
        if self.helper is not None:
            self.helper.close()
            self.helper = None
        self._turn_open = self._kw_open = False

    def peak_rss(self) -> int:
        self.load()
        assert self.helper is not None
        return self.helper.peak_rss()

    # -- streaming turn ------------------------------------------------------------------------
    def start_turn(self, context: list[str] | None = None, on_event: EventCallback | None = None, *, sid: str = "main") -> None:
        """Open the turn session, biased with ``context`` (the on-screen names)."""
        self.load()
        assert self.helper is not None
        self._utt, self._on_event, self._t0, self._n, self._sid = Utterance(), on_event, time.perf_counter(), 0, sid
        self.helper.on(sid, self._main_event)
        self.helper.start(sid, context_phrases(context), self.context_score)
        self._turn_open = sid == "main"

    def _main_event(self, ev: dict) -> None:
        utt = self._utt
        if utt is None or ev.get("ev") not in ("partial", "final"):
            return
        te = TranscriptEvent(ev["ev"], str(ev.get("text", "")).strip(), ev["_t"] - self._t0)
        utt.events.append(te)
        if self._on_event is not None:
            self._on_event(te)

    def feed(self, samples: Any) -> None:
        """16 kHz mono audio to every open session (the turn and the interrupt listener)."""
        if self.helper is None or not (self._turn_open or self._kw_open):
            return
        import numpy as np

        arr = np.asarray(samples)
        if self._turn_open:
            self._n += len(arr)
            self.helper.audio("main", arr)
        if self._kw_open:
            self.helper.audio("kw", arr)

    def drain(self) -> None:
        """Wait until the turn's audio sent so far is decoded (a live mic never queues; batch feeds do)."""
        if self.helper is not None:
            self.helper.sync(self._sid)

    def finish_turn(self, pad_ms: int | None = None) -> Utterance:
        """End of the turn's audio: ``pad_ms`` of silence (default 300), then the final text."""
        assert self.helper is not None and self._utt is not None
        utt = self._utt
        utt.end_audio_t = time.perf_counter() - self._t0
        utt.audio_s = self._n / self.sample_rate
        sid = self._sid
        ev = self.helper.finish(sid, self.pad_ms if pad_ms is None else pad_ms)
        if sid == "main":
            self._turn_open = False
        if ev.get("ev") != "final":
            utt.error = str(ev.get("msg") or ev)
            utt.events.append(TranscriptEvent("final", "", time.perf_counter() - self._t0))
        elif utt.final is None:  # the event thread appends it before waking us; this is only a guard
            utt.events.append(TranscriptEvent("final", str(ev.get("text", "")).strip(), ev["_t"] - self._t0))
        if ev.get("ev") == "final":
            utt.words = word_confidence(str(ev.get("text", "")), ev.get("nbest") or [])
        self.last_words = utt.words
        self.helper.on(sid, None)
        self._utt = None
        return utt

    # -- interrupt listener ----------------------------------------------------------------------
    def start_interrupts(self, on_interrupt: Callable[[InterruptEvent], None] | None = None,
                         words: Iterable[str] | None = None) -> None:
        """Open (or reopen) the always-on listener session; hits go to ``on_interrupt``."""
        self.load()
        assert self.helper is not None
        if words is not None:
            self.interrupt_words = list(words)
        self._on_interrupt = on_interrupt if on_interrupt is not None else self._on_interrupt
        self.interrupts, self.hits, self.listener_text = [], [], ""
        self.helper.on("kw", self._kw_event)
        self.helper.start("kw", self.interrupt_words, self.interrupt_score, keywords=True)
        self._kw_open = True

    def _kw_event(self, ev: dict) -> None:
        kind = ev.get("ev")
        if kind in ("partial", "final"):
            self.listener_text = str(ev.get("text", ""))
        if kind != "interrupt":
            return
        hit = InterruptEvent(str(ev["word"]), str(ev.get("text", "")), str(ev.get("stage", "")), float(ev.get("audio_s", 0)), ev["_t"])
        self.hits.append(hit)
        if hit.stage not in self.fire_stages or any(h.word == hit.word for h in self.interrupts):
            return
        self.interrupts.append(hit)
        if self._on_interrupt is not None:
            self._on_interrupt(hit)

    def restart_interrupts(self, pad_ms: int | None = None) -> list[InterruptEvent]:
        """Finish the listener's current span (e.g. at the end of speech), return its hits, and reopen it."""
        assert self.helper is not None
        self.helper.finish("kw", self.pad_ms if pad_ms is None else pad_ms)
        hits = list(self.interrupts)
        self.start_interrupts()
        return hits

    def stop_interrupts(self) -> list[InterruptEvent]:
        hits = list(self.interrupts)
        if self.helper is not None and self._kw_open:
            self.helper.finish("kw", self.pad_ms)
            hits = list(self.interrupts)
            self.helper.on("kw", None)
        self._kw_open = False
        return hits

    # -- TurnASR (one call per decoded span) ------------------------------------------------------
    def transcribe(self, samples: Any, context: list[str] | None = None) -> str:
        import numpy as np

        with self._lock:
            self.start_turn(context, sid="span")  # its own session: live mic audio never reaches it
            arr = np.asarray(samples)
            assert self.helper is not None
            for i in range(0, len(arr), FEED_SAMPLES):
                self._n += len(arr[i:i + FEED_SAMPLES])
                self.helper.audio("span", arr[i:i + FEED_SAMPLES])
            return self.finish_turn().text

    # -- SpeechInput ---------------------------------------------------------------------------------
    def ptt_start(self, on_event: EventCallback | None = None, *, context: list[str] | None = None) -> None:
        self._lock.acquire()
        try:
            self.start_turn(context, on_event)
        except BaseException:
            self._lock.release()
            raise

    def push_audio(self, samples: Iterable[float]) -> None:
        self.feed(samples)

    def ptt_end(self) -> Utterance:
        try:
            return self.finish_turn()
        finally:
            self._lock.release()

    def transcribe_file(self, path: Path, *, realtime: bool = True, on_event: EventCallback | None = None,
                        context: list[str] | None = None) -> Utterance:
        import numpy as np

        samples, rate = read_wav(Path(path))
        if rate != self.sample_rate:
            raise ValueError(f"{path}: expected {self.sample_rate} Hz audio, got {rate}")
        audio = np.asarray(samples, dtype=np.float32)
        self.ptt_start(on_event, context=context)
        try:
            feed_realtime(audio, rate, self.push_audio, realtime=realtime, start=self._t0)
        except BaseException:
            self.ptt_end()
            raise
        return self.ptt_end()


class TinyASRTurn:
    """``speech.asr.TurnASR`` for the listening engine: ``register("tinyasr", TinyASRTurn)``.

    ``context`` is the on-screen names for the next turn (``set_context``); ``speech`` is the shared
    ``TinyASRSpeechInput``, so the engine can also open the interrupt listener on the same loaded model.
    """

    name = "tinyasr-en-ru-uk"

    def __init__(self, speech: TinyASRSpeechInput | None = None) -> None:
        self.speech = speech or TinyASRSpeechInput()
        self.context: list[str] = []

    def load(self) -> None:
        self.speech.load()

    def set_context(self, names: Iterable[str]) -> None:
        self.context = list(names)

    def transcribe(self, samples: Any) -> str:
        return self.speech.transcribe(samples, context=self.context)
