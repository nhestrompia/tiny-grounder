"""The recognizer behind hands-free turns: one call per decoded span of audio, no streaming state.

The listener only needs ``transcribe(samples) -> text`` on 16 kHz mono float32, plus ``load()``. Any backend that
gives that plugs in (``register``): Parakeet TDT 0.6B today, TinyASR when its study lands. A backend is picked by name
(``make_asr("parakeet")``, ``GROUNDER_VOICE_ASR``).
"""
from __future__ import annotations

import os
import threading
from typing import Any, Callable, Protocol


class TurnASR(Protocol):
    name: str

    def load(self) -> None: ...

    def transcribe(self, samples: Any) -> str: ...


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


def _tinyasr() -> TurnASR:
    """TinyASR (t3/voice-tinyasr: backends/tinyasr.py, ``TinyASRTurn``), once that backend is in the tree."""
    from .backends.tinyasr import TinyASRTurn  # type: ignore[import-not-found]

    return TinyASRTurn()


_REGISTRY.setdefault("tinyasr", _tinyasr)


def make_asr(name: str = "") -> TurnASR:
    name = name or os.environ.get("GROUNDER_VOICE_ASR", "parakeet")
    if name not in _REGISTRY:
        raise ValueError(f"unknown ASR backend {name!r}; known: {', '.join(sorted(_REGISTRY))}")
    return _REGISTRY[name]()
