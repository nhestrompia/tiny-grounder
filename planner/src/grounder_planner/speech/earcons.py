"""Earcons: short generated tones for "heard you" (speech onset) and "got it" (turn taken).

The WAVs in ``earcons/`` are made by ``tools/make_earcons.py`` (sine tones, 16 kHz, 16-bit, a few KB each):
``heard.wav`` 60 ms, ``got_it.wav`` 200 ms. ``SoundPlayer`` plays them on the default output without blocking;
``NullPlayer`` (tests, clip runs, VM runs) only records what would have played and when.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

FOLDER = Path(__file__).with_name("earcons")
NAMES = ("heard", "got_it")


def tone(freqs: list[tuple[float, float]], rate: int = 16000, gain: float = 0.25, fade_ms: float = 8.0):
    """Concatenated sine notes [(Hz, seconds)], each with a short raised-cosine fade in and out."""
    import numpy as np

    out = []
    fade = int(rate * fade_ms / 1000)
    for hz, secs in freqs:
        n = int(rate * secs)
        t = np.arange(n) / rate
        x = np.sin(2 * np.pi * hz * t) * gain
        ramp = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, fade))
        x[:fade] *= ramp
        x[-fade:] *= ramp[::-1]
        out.append(x)
    return np.concatenate(out).astype(np.float32)


SPECS = {"heard": [(880.0, 0.060)], "got_it": [(660.0, 0.090), (990.0, 0.110)]}


def load(name: str):
    import numpy as np

    from .audio import read_wav

    samples, _ = read_wav(FOLDER / f"{name}.wav")
    return np.asarray(samples, dtype=np.float32)


class NullPlayer:
    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self.clock = clock
        self.played: list[tuple[str, float]] = []

    def play(self, name: str) -> None:
        self.played.append((name, self.clock()))


class SoundPlayer(NullPlayer):
    """The default output device (sounddevice); never the microphone."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        super().__init__(clock)
        self.sounds: dict[str, Any] = {n: load(n) for n in NAMES}

    def play(self, name: str) -> None:
        import sounddevice as sd

        super().play(name)
        try:
            sd.play(self.sounds[name], 16000, blocking=False)
        except Exception:  # no output device: the earcon is a nicety, never an error
            pass
