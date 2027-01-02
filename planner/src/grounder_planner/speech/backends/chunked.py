"""Streaming wrapper for offline recognizers: re-decode the growing buffer every ``step_s``.

Short push-to-talk commands (1-6 s) make re-decoding cheap, and the final decode sees the whole
utterance, so final accuracy equals the offline model's. Decoding runs in its own thread, so a
slow decode delays the next partial but never the audio feed.
"""
from __future__ import annotations

import threading
import time
from abc import abstractmethod
from pathlib import Path

from ..audio import feed_realtime, read_wav
from ..base import EventCallback, SpeechInput, TranscriptEvent, Utterance


class ChunkedSpeechInput(SpeechInput):
    step_s: float = 0.5
    min_partial_s: float = 0.3  # do not decode slivers of audio

    def __init__(self) -> None:
        self._loaded = False
        self._cond = threading.Condition()
        self._chunks: list = []
        self._n = 0
        self._ended = False
        self._thread: threading.Thread | None = None
        self._utt: Utterance | None = None
        self._on_event: EventCallback | None = None
        self._t0 = 0.0
        self.load_s: float | None = None

    # -- model hooks -------------------------------------------------------------------------
    @abstractmethod
    def _load(self) -> None: ...

    @abstractmethod
    def _decode(self, samples) -> str:
        """Transcribe mono float32 16 kHz samples (a numpy array)."""

    def load(self) -> None:
        if not self._loaded:
            t = time.perf_counter()
            self._load()
            self.load_s = time.perf_counter() - t
            self._loaded = True

    # -- live push-to-talk -------------------------------------------------------------------
    def ptt_start(self, on_event: EventCallback | None = None, *, context: list[str] | None = None) -> None:
        # ``context`` is accepted for interface parity and ignored: these offline models have no
        # biasing hook in the runtime used here (see the Parakeet module docstring).
        if self._thread is not None and self._thread.is_alive():
            raise RuntimeError(f"{self.name}: ptt_start called while the previous utterance is still decoding; "
                               "call ptt_end first")
        self.load()
        with self._cond:
            self._chunks, self._n, self._ended = [], 0, False
            self._utt = Utterance()
            self._on_event = on_event
            self._t0 = time.perf_counter()
        self._thread = threading.Thread(target=self._decode_loop, name=f"{self.name}-decode", daemon=True)
        self._thread.start()

    def push_audio(self, samples) -> None:
        import numpy as np

        arr = np.asarray(samples, dtype=np.float32)
        with self._cond:
            self._chunks.append(arr)
            self._n += len(arr)
            self._cond.notify()

    def ptt_end(self) -> Utterance:
        with self._cond:
            self._ended = True
            assert self._utt is not None
            self._utt.end_audio_t = time.perf_counter() - self._t0
            self._utt.audio_s = self._n / self.sample_rate
            self._cond.notify()
        assert self._thread is not None
        self._thread.join()
        return self._utt

    def _snapshot(self):
        import numpy as np

        with self._cond:
            if len(self._chunks) > 1:
                self._chunks = [np.concatenate(self._chunks)]
            return self._chunks[0] if self._chunks else np.zeros(0, dtype=np.float32)

    def _emit(self, kind: str, text: str) -> None:
        ev = TranscriptEvent(kind, text, time.perf_counter() - self._t0)  # type: ignore[arg-type]
        assert self._utt is not None
        self._utt.events.append(ev)
        if self._on_event is not None:
            self._on_event(ev)

    def _decode_loop(self) -> None:
        step = int(self.step_s * self.sample_rate)
        min_n = int(self.min_partial_s * self.sample_rate)
        decoded_n = 0
        last = ""
        try:
            while True:
                with self._cond:
                    while not self._ended and (self._n - decoded_n < step or self._n < min_n):
                        self._cond.wait()
                    if self._ended:
                        break
                audio = self._snapshot()
                decoded_n = len(audio)
                text = self._decode(audio).strip()
                if text and text != last:
                    last = text
                    self._emit("partial", text)
            self._emit("final", self._decode(self._snapshot()).strip())
        except Exception as exc:  # surface decode failures in the utterance instead of hanging
            assert self._utt is not None
            self._utt.error = f"{type(exc).__name__}: {exc}"
            self._emit("final", last)

    # -- files ---------------------------------------------------------------------------------
    def transcribe_file(self, path: Path, *, realtime: bool = True, on_event: EventCallback | None = None,
                        context: list[str] | None = None) -> Utterance:
        import numpy as np

        samples, rate = read_wav(Path(path))
        if rate != self.sample_rate:
            raise ValueError(f"{path}: expected {self.sample_rate} Hz audio, got {rate}")
        audio = np.asarray(samples, dtype=np.float32)
        self.ptt_start(on_event, context=context)
        feed_realtime(audio, rate, self.push_audio, realtime=realtime, start=self._t0)
        return self.ptt_end()
