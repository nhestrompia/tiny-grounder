"""WAV reading and real-time feeding, stdlib only."""
from __future__ import annotations

import array
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Callable


def read_wav(path: Path) -> tuple[array.array, int]:
    """Mono float samples in [-1, 1] and the sample rate. Accepts 16-bit PCM, any channel count."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{path}: expected 16-bit PCM, got {8 * w.getsampwidth()}-bit")
        ch, rate, n = w.getnchannels(), w.getframerate(), w.getnframes()
        raw = array.array("h")
        raw.frombytes(w.readframes(n))
    if sys.byteorder == "big":
        raw.byteswap()
    if ch > 1:
        raw = array.array("h", (sum(raw[i:i + ch]) // ch for i in range(0, len(raw), ch)))
    return array.array("f", (s / 32768.0 for s in raw)), rate


def speech_bounds(samples, rate: int, *, frame_ms: int = 20, threshold_db: float = -40.0) -> tuple[float, float]:
    """First and last time (s) where frame energy is within ``threshold_db`` of the loudest frame."""
    step = max(1, int(rate * frame_ms / 1000))
    energies = []
    for i in range(0, len(samples), step):
        fr = samples[i:i + step]
        energies.append(sum(x * x for x in fr) / max(1, len(fr)))
    if not energies or max(energies) <= 0:
        return 0.0, 0.0
    peak = max(energies)
    floor = peak * (10 ** (threshold_db / 10))
    loud = [i for i, e in enumerate(energies) if e >= floor]
    return loud[0] * step / rate, min(len(samples), (loud[-1] + 1) * step) / rate


def feed_realtime(samples, rate: int, push: Callable[[object], None], *, chunk_ms: int = 100, realtime: bool = True,
                  clock: Callable[[], float] = time.perf_counter, start: float | None = None,
                  stop: threading.Event | None = None) -> float:
    """Push ``samples`` in chunks, each no earlier than the moment it would have been spoken.

    Returns the clock time at which the last chunk was pushed.
    """
    t0 = clock() if start is None else start
    step = max(1, int(rate * chunk_ms / 1000))
    for i in range(0, len(samples), step):
        if stop is not None and stop.is_set():
            break
        chunk = samples[i:i + step]
        if realtime:
            due = t0 + (i + len(chunk)) / rate
            wait = due - clock()
            if wait > 0:
                time.sleep(wait)
        push(chunk)
    return clock()
