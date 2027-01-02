"""Audio into the listening engine, switched by the app: the microphone only while listening (or push-to-talk) is on.

``GatedSource`` is the listener's one AudioSource for the daemon's life. ``open(feed)`` attaches a feed (the mic, or WAV
clips for tests and VM checks) and ``close()`` detaches it, pushing a second of silence so an utterance in progress
ends cleanly. Every chunk passes the level meter (``level`` events, at most 15 a second).
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from ..speech.listener import FRAME, SAMPLE_RATE, AudioSource


class LevelMeter:
    def __init__(self, emit: Callable[[float], None], max_hz: float = 15.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.emit = emit
        self.period = 1.0 / max_hz
        self.clock = clock
        self.last = 0.0
        self.sq = 0.0
        self.n = 0

    def __call__(self, chunk: Any) -> None:
        import numpy as np

        x = np.asarray(chunk, dtype=np.float32)
        self.sq += float(np.dot(x, x))
        self.n += len(x)
        now = self.clock()
        if now - self.last >= self.period and self.n:
            rms = (self.sq / self.n) ** 0.5
            self.last, self.sq, self.n = now, 0.0, 0
            self.emit(round(min(1.0, rms), 4))


class Feed:
    """Pushes float32 chunks from its own thread (or callback) while started."""

    def start(self, push: Callable[[Any], None]) -> None:
        raise NotImplementedError

    def stop(self) -> None: ...


class MicFeed(Feed):
    """The input device at 16 kHz mono (sounddevice): ``device`` is a name or an index, None for the default."""

    def __init__(self, device: Any = None) -> None:
        self.device = device if device not in ("", "default") else None
        self.stream = None

    def start(self, push: Callable[[Any], None]) -> None:
        import sounddevice as sd

        self.stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=FRAME,
                                     device=self.device, callback=lambda data, n, t, status: push(data[:, 0].copy()))
        self.stream.start()

    def stop(self) -> None:
        s, self.stream = self.stream, None
        if s is not None:
            s.stop()
            s.close()


def list_input_devices() -> list[dict[str, Any]]:
    try:
        import sounddevice as sd

        return [{"index": i, "name": d["name"], "default": i == sd.default.device[0]}
                for i, d in enumerate(sd.query_devices()) if d.get("max_input_channels", 0) > 0]
    except Exception:
        return []


class ClipFeed(Feed):
    """WAV clips instead of a microphone (``serve --audio``): queued clips play in real time, silence between them,
    exactly as a speaker would. ``realtime=False`` pushes as fast as the engine takes it (unit tests)."""

    def __init__(self, realtime: bool = True, clock: Callable[[], float] = time.perf_counter) -> None:
        self.realtime = realtime
        self.clock = clock
        self._lock = threading.Lock()
        self._pending: list[Any] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.playing = False

    def enqueue(self, samples: Any) -> None:
        import numpy as np

        with self._lock:
            self._pending.append(np.asarray(samples, dtype=np.float32))

    @property
    def idle(self) -> bool:
        with self._lock:
            return not self._pending and not self.playing

    def start(self, push: Callable[[Any], None]) -> None:
        import numpy as np

        self._stop.clear()

        def run() -> None:
            t0, pushed = self.clock(), 0
            silence = np.zeros(FRAME, dtype=np.float32)
            cur, pos = None, 0
            while not self._stop.is_set():
                if cur is None:
                    with self._lock:
                        if self._pending:
                            cur, pos = self._pending.pop(0), 0
                            self.playing = True
                if cur is not None:
                    piece = cur[pos:pos + FRAME]
                    pos += len(piece)
                    if pos >= len(cur):
                        cur = None
                        self.playing = False
                    if len(piece) < FRAME:
                        piece = np.concatenate([piece, silence[:FRAME - len(piece)]])
                else:
                    piece = silence
                if self.realtime:
                    wait = t0 + (pushed + len(piece)) / SAMPLE_RATE - self.clock()
                    if wait > 0:
                        time.sleep(wait)
                else:
                    time.sleep(0)
                push(piece)
                pushed += len(piece)

        self._thread = threading.Thread(target=run, name="engine-clips", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t, self._thread = self._thread, None
        if t is not None:
            t.join(2.0)


class GatedSource(AudioSource):
    realtime = True

    def __init__(self, level: Callable[[Any], None] | None = None, clock: Callable[[], float] = time.perf_counter) -> None:
        self.level = level
        self.clock = clock
        self._push: Callable[[Any], None] | None = None
        self._done: Callable[[], None] | None = None
        self.feed: Feed | None = None
        self.taps: list[Callable[[Any], None]] = []  # push-to-talk streams read the same chunks
        self._lock = threading.Lock()
        self.to_listener = True  # False during push-to-talk: the chunks go to the PTT stream only

    def start(self, push: Callable[[Any], None], done: Callable[[], None]) -> None:
        self.t0 = self.clock()
        self._push, self._done = push, done

    def _on_chunk(self, chunk: Any) -> None:
        if self.level is not None:
            try:
                self.level(chunk)
            except Exception:
                pass
        for tap in list(self.taps):
            try:
                tap(chunk)
            except Exception:
                pass
        if self.to_listener and self._push is not None:
            self._push(chunk)

    def open(self, feed: Feed) -> None:
        with self._lock:
            if self.feed is not None:
                return
            self.feed = feed
        feed.start(self._on_chunk)

    @property
    def is_open(self) -> bool:
        return self.feed is not None

    def close(self, flush_s: float = 1.0) -> None:
        with self._lock:
            feed, self.feed = self.feed, None
        if feed is not None:
            feed.stop()
        if self._push is not None and flush_s > 0 and self.to_listener:
            import numpy as np

            z = np.zeros(FRAME, dtype=np.float32)
            for _ in range(int(flush_s * SAMPLE_RATE / FRAME)):
                self._push(z)

    def stop(self) -> None:
        self.close(0)
        if self._done is not None:
            done, self._done = self._done, None
            done()
