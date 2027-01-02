"""The recognizer behind hands-free turns.

The listener needs ``transcribe(samples) -> text`` on 16 kHz mono float32, plus ``load()`` (``TurnASR``). A backend
that can also stream (``StreamingTurnASR.open_stream``) gets the audio as it arrives and only finishes at the end of
speech, so the final text costs a finish, not a decode of the whole span. Backends plug in by name (``register``,
``make_asr("parakeet")``, ``GROUNDER_VOICE_ASR``): Parakeet (spans only), TinyASR (streaming, t3/voice-tinyasr's
``backends/tinyasr.py``).
"""
from __future__ import annotations

import os
import threading
from typing import Any, Callable, Protocol


class TurnASR(Protocol):
    name: str

    def load(self) -> None: ...

    def transcribe(self, samples: Any) -> str: ...


class TurnStream(Protocol):
    """One utterance being decoded as it is spoken. ``feed`` never blocks on the decode; ``finish`` returns the final
    text (it may block until the decoder catches up); ``abort`` drops it. ``finish_ms``: wall time of the finish."""

    finish_ms: float | None

    def feed(self, samples: Any) -> None: ...

    def finish(self) -> str: ...

    def abort(self) -> None: ...


class StreamingTurnASR(TurnASR, Protocol):
    def open_stream(self, on_partial: Callable[[str], None] | None = None) -> TurnStream: ...


class ParakeetASR:
    """Parakeet TDT 0.6B v2 int8 (onnx-asr, CPU); see backends/parakeet.py."""

    name = "parakeet-tdt-0.6b-v2-int8"

    def __init__(self, num_threads: int = 4) -> None:
        from .backends.parakeet import ParakeetSpeechInput

        self.inner = ParakeetSpeechInput(num_threads=num_threads)
        self._lock = threading.Lock()  # one decode at a time: onnxruntime sessions are not re-entrant here

    def load(self) -> None:
        from .backends.parakeet import available

        why = available()
        if why:
            raise RuntimeError(f"speech unavailable: {why}")
        self.inner.load()

    def transcribe(self, samples: Any) -> str:
        with self._lock:
            return self.inner._decode(samples).strip()


class ScriptedASR:
    """Tests: returns the text registered for an audio length, or a fixed text (no model)."""

    name = "scripted"

    def __init__(self, text: str | Callable[[Any], str] = "") -> None:
        self.text = text

    def load(self) -> None: ...

    def transcribe(self, samples: Any) -> str:
        return self.text(samples) if callable(self.text) else self.text


_REGISTRY: dict[str, Callable[[], TurnASR]] = {"parakeet": ParakeetASR}


def register(name: str, factory: Callable[[], TurnASR]) -> None:
    """Add a backend (e.g. ``register("tinyasr", TinyASR)``)."""
    _REGISTRY[name] = factory


def close_quietly(stream: Any, timeout: float = 2.0) -> None:
    """``stream.close()`` on a daemon thread, waiting at most ``timeout``; never raises (a stalled helper may never
    answer the close, and the caller is already handling the real error)."""
    def close() -> None:
        try:
            stream.close()
        except BaseException:
            pass

    th = threading.Thread(target=close, name="asr-stream-close", daemon=True)
    th.start()
    th.join(timeout)


class _HelperStream:
    """One utterance on TinyASR's public stream API (``speech.open_stream``: its own session and worker thread,
    short-command fallback on the final). Audio goes out in 128 ms pushes; the helper decodes on its own worker
    thread, so ``feed`` costs a pipe write."""

    PUSH = 2048
    CLOSE_TIMEOUT = 2.0  # a close after a failed finish waits this long at most

    def __init__(self, owner: "TinyASRStreaming", on_partial: Callable[[str], None] | None) -> None:
        self.owner, self.on_partial = owner, on_partial
        self.buf: list[Any] = []
        self.n = 0
        self.finish_ms: float | None = None
        self.recheck_ms: float | None = None
        self.done = False
        self.short_fix = ""
        self.fed: list[Any] = []  # the utterance's audio, for the keyword recheck of a short turn
        self.stream = owner.speech.open_stream(owner.turn.context, self._event)

    def _event(self, ev: Any) -> None:
        if getattr(ev, "kind", "") == "partial" and self.on_partial is not None and not self.done:
            self.on_partial(str(ev.text).strip())

    def _flush(self) -> None:
        if self.buf:
            import numpy as np

            chunk = np.concatenate(self.buf)
            self.stream.feed(chunk)
            self.fed.append(chunk)
            self.buf, self.n = [], 0

    def feed(self, samples: Any) -> None:
        if self.done:
            return
        self.buf.append(samples)
        self.n += len(samples)
        if self.n >= self.PUSH:
            self._flush()

    def finish(self) -> str:
        import time

        if self.done:
            return ""
        t = time.perf_counter()
        try:
            self._flush()
            utt = self.stream.finish(self.owner.pad_ms)
        except BaseException:
            # a stalled or dead helper (TimeoutError, a broken pipe): the stream is over either way, so release it
            # here and close it, waiting at most CLOSE_TIMEOUT, then let the caller fall back (the span decode)
            self.buf = []
            close_quietly(self.stream, self.CLOSE_TIMEOUT)
            raise
        finally:
            self.done = True
            self.finish_ms = (time.perf_counter() - t) * 1000
        if utt.error:
            raise RuntimeError(f"tinyasr: {utt.error}")
        self.short_fix = getattr(utt, "short_fix", "")
        text = str(utt.text or "").strip()
        if self.owner.recheck_short and needs_recheck(text, self.owner.commands):
            t2 = time.perf_counter()
            try:
                word = self._keyword()
            except Exception:  # the recheck is a bonus: a failed keyword decode keeps the first pass
                word = ""
            self.recheck_ms = (time.perf_counter() - t2) * 1000
            self.finish_ms += self.recheck_ms
            if word and (not _norm(text) or sounds_like(text, word)):
                self.short_fix, text = f"keyword:{text or '(empty)'}", word
        return text

    def _keyword(self) -> str:
        """The utterance again, as a keyword session over the short commands: the word that held (the backend's
        fire stages, "repeat" or "final"), else ''."""
        import numpy as np

        if not self.fed:
            return ""
        k = self.owner.speech.open_stream(keywords=self.owner.commands)
        try:
            k.feed(np.concatenate(self.fed))
            k.finish(self.owner.pad_ms)
        finally:
            close_quietly(k, self.CLOSE_TIMEOUT)
        return k.interrupts[-1].word if k.interrupts else ""

    def abort(self) -> None:
        if self.done:
            return
        self.done = True
        self.buf = []
        self.stream.close()


SHORT_RECHECK = ("stop", "cancel", "mute", "unmute", "pause", "resume", "wait", "yes", "no", "okay", "mm-hmm",
                 "never mind", "hold on")


def _norm(text: str) -> str:
    import re

    return " ".join(re.sub(r"[^a-z ]", " ", text.lower().replace("-", " ")).split())


def needs_recheck(text: str, commands: Any = SHORT_RECHECK) -> bool:
    """A turn the keyword recheck looks at: no words, or at most three with no short command among them
    ("Cause..." for "Pause.", "Capsule..." for "Cancel."; not "No, no, stop."). Longer turns are left alone."""
    n = _norm(text)
    if not n:
        return True
    padded = f" {n} "
    return len(n.split()) <= 3 and not any(f" {_norm(c)} " in padded for c in commands)


def sounds_like(text: str, word: str) -> bool:
    """The first pass is a mishearing of ``word``, not other words: "Cause" / pause, "Cance that" / cancel, "Capsule" /
    cancel; not "Go now" / no, "Not now" / no, "Music" / mute. Spelling similarity (difflib) >= 0.6, or >= 0.45 with
    the same first letter."""
    from difflib import SequenceMatcher

    a, b = _norm(text), _norm(word)
    if not a or not b:
        return False
    r = SequenceMatcher(None, a, b).ratio()
    return r >= 0.6 or (r >= 0.45 and a[0] == b[0])


class TinyASRStreaming:
    """TinyASR for the listening engine, streaming: ``TinyASRTurn`` (span decodes, context) plus ``open_stream``
    on the backend's public stream API (t3/voice-tinyasr ``TinyASRSpeechInput.open_stream``).

    ``pad_ms``: silence appended at finish. The engine finishes after two silent frames (64 ms of real silence
    already fed), so 100 ms makes ~164 ms of trailing silence; the backend's 300 ms default cost ~45 ms more per
    finish with the same text on the clip sets (docs/voice-v0.md, voice-ux v2)."""

    PAD_MS = 100

    def __init__(self, turn: Any = None, pad_ms: int | None = None, recheck_short: bool = True,
                 commands: Any = SHORT_RECHECK) -> None:
        if turn is None:
            from .backends.tinyasr import TinyASRTurn  # type: ignore[import-not-found]

            turn = TinyASRTurn()
        self.turn = turn
        self.name = f"{turn.name}+stream"
        self._pad_ms = self.PAD_MS if pad_ms is None else pad_ms
        # a short or empty turn is decoded again as a keyword session over the short commands (voice-ux v3)
        self.recheck_short = recheck_short and os.environ.get("VOICE_UX_RECHECK", "1") == "1"
        self.commands = list(commands)

    @property
    def speech(self) -> Any:
        return self.turn.speech

    @property
    def pad_ms(self) -> int:
        return self._pad_ms

    def load(self) -> None:
        self.turn.load()

    def set_context(self, names: Any) -> None:
        self.turn.set_context(names)

    def transcribe(self, samples: Any) -> str:
        return self.turn.transcribe(samples)

    def open_stream(self, on_partial: Callable[[str], None] | None = None) -> _HelperStream:
        return _HelperStream(self, on_partial)


def _tinyasr() -> TurnASR:
    """TinyASR (t3/voice-tinyasr: backends/tinyasr.py), streaming; ``tinyasr-spans`` is the one-decode-per-span path."""
    return TinyASRStreaming()


def _tinyasr_spans() -> TurnASR:
    from .backends.tinyasr import TinyASRTurn  # type: ignore[import-not-found]

    return TinyASRTurn()


_REGISTRY.setdefault("tinyasr", _tinyasr)
_REGISTRY.setdefault("tinyasr-spans", _tinyasr_spans)


def listener_asr(speech: Any) -> TurnASR:
    """The listening engine's recognizer from the config's ``[speech]`` section (``config.SpeechConfig``), the way
    ``assistant.heard.make_asr`` builds the push-to-talk one: tinyasr (the default) streams with the configured pack,
    context and interrupt scores, beam and threads; ``pad_ms`` is the span-decode pad, while the stream's finish keeps
    ``TinyASRStreaming.PAD_MS`` (the engine has fed 64 ms of real silence by then; docs/voice-v0.md, voice-ux v2)."""
    if speech.asr == "tinyasr":
        from .backends.tinyasr import TinyASRSpeechInput, TinyASRTurn, available  # type: ignore[import-not-found]

        why = available(speech.tinyasr_pack)
        if why:
            raise SystemExit(f"speech unavailable: {why}")
        inner = TinyASRSpeechInput(speech.tinyasr_pack, context_score=speech.context_score,
                                   interrupt_score=speech.interrupt_score, pad_ms=speech.pad_ms, beam=speech.beam,
                                   threads=speech.threads)
        return TinyASRStreaming(TinyASRTurn(inner))
    if speech.asr in _REGISTRY:
        return _REGISTRY[speech.asr]()
    raise SystemExit(f"unknown speech.asr {speech.asr!r} (parakeet | tinyasr)")


def make_asr(name: str = "") -> TurnASR:
    name = name or os.environ.get("GROUNDER_VOICE_ASR", "tinyasr")
    if name not in _REGISTRY:
        raise ValueError(f"unknown ASR backend {name!r}; known: {', '.join(sorted(_REGISTRY))}")
    return _REGISTRY[name]()
