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


class _HelperStream:
    """A TinyASR helper session (``start`` / ``audio`` / ``finish``) for one utterance. Audio goes out in 128 ms
    pushes; the helper decodes on its own worker thread, so ``feed`` costs a pipe write."""

    PUSH = 2048

    def __init__(self, owner: "TinyASRStreaming", sid: str, on_partial: Callable[[str], None] | None) -> None:
        self.owner, self.sid, self.on_partial = owner, sid, on_partial
        self.helper = owner.helper
        self.buf: list[Any] = []
        self.n = 0
        self.finish_ms: float | None = None
        self.done = False
        self.helper.on(sid, self._event)
        self.helper.start(sid, owner.phrases(), owner.score)

    def _event(self, ev: dict) -> None:
        if ev.get("ev") == "partial" and self.on_partial is not None and not self.done:
            self.on_partial(str(ev.get("text", "")).strip())

    def _flush(self) -> None:
        if self.buf:
            import numpy as np

            self.helper.audio(self.sid, np.concatenate(self.buf))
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
        self._flush()
        t = time.perf_counter()
        try:
            ev = self.helper.finish(self.sid, self.owner.pad_ms)
        finally:
            self.done = True
            self.finish_ms = (time.perf_counter() - t) * 1000
            self.helper.on(self.sid, None)
            self.owner.release(self.sid)
        if ev.get("ev") != "final":
            raise RuntimeError(f"tinyasr: {ev.get('msg') or ev}")
        return str(ev.get("text", "")).strip()

    def abort(self) -> None:
        if self.done:
            return
        self.done = True
        self.buf = []
        try:
            self.helper.close_session(self.sid)
        finally:
            self.helper.on(self.sid, None)
            self.owner.release(self.sid)


class TinyASRStreaming:
    """TinyASR for the listening engine, streaming: ``TinyASRTurn`` (span decodes, context) plus ``open_stream``.

    Uses only the backend's public pieces (``TinyASRTurn.speech.helper``'s ``on`` / ``start`` / ``audio`` /
    ``finish`` / ``close_session``, ``context_phrases``). The helper keeps a worker thread per session name, so
    names come from a small free list (``ux0``, ``ux1``, ...) and are reused once their final is in.

    ``pad_ms``: silence appended at finish. The engine finishes after two silent frames (64 ms of real silence
    already fed), so 100 ms makes ~164 ms of trailing silence; the backend's 300 ms default cost ~45 ms more per
    finish with the same text on the clip sets (docs/voice-v0.md, voice-ux v2)."""

    PAD_MS = 100

    def __init__(self, turn: Any = None, pad_ms: int | None = None) -> None:
        import threading

        if turn is None:
            from .backends.tinyasr import TinyASRTurn  # type: ignore[import-not-found]

            turn = TinyASRTurn()
        self.turn = turn
        self.name = f"{turn.name}+stream"
        self._pad_ms = self.PAD_MS if pad_ms is None else pad_ms
        self._free: list[str] = []
        self._made = 0
        self._lock = threading.Lock()

    @property
    def speech(self) -> Any:
        return self.turn.speech

    @property
    def helper(self) -> Any:
        self.speech.load()
        return self.speech.helper

    @property
    def score(self) -> float:
        return self.speech.context_score

    @property
    def pad_ms(self) -> int:
        return self._pad_ms

    def phrases(self) -> list[str]:
        from .backends.tinyasr import context_phrases  # type: ignore[import-not-found]

        return context_phrases(self.turn.context)

    def load(self) -> None:
        self.turn.load()

    def set_context(self, names: Any) -> None:
        self.turn.set_context(names)

    def transcribe(self, samples: Any) -> str:
        return self.turn.transcribe(samples)

    def release(self, sid: str) -> None:
        with self._lock:
            self._free.append(sid)

    def open_stream(self, on_partial: Callable[[str], None] | None = None) -> _HelperStream:
        with self._lock:
            if self._free:
                sid = self._free.pop()
            else:
                sid, self._made = f"ux{self._made}", self._made + 1
        return _HelperStream(self, sid, on_partial)


def _tinyasr() -> TurnASR:
    """TinyASR (t3/voice-tinyasr: backends/tinyasr.py), streaming; ``tinyasr-spans`` is the one-decode-per-span path."""
    return TinyASRStreaming()


def _tinyasr_spans() -> TurnASR:
    from .backends.tinyasr import TinyASRTurn  # type: ignore[import-not-found]

    return TinyASRTurn()


_REGISTRY.setdefault("tinyasr", _tinyasr)
_REGISTRY.setdefault("tinyasr-spans", _tinyasr_spans)


def make_asr(name: str = "") -> TurnASR:
    name = name or os.environ.get("GROUNDER_VOICE_ASR", "parakeet")
    if name not in _REGISTRY:
        raise ValueError(f"unknown ASR backend {name!r}; known: {', '.join(sorted(_REGISTRY))}")
    return _REGISTRY[name]()
