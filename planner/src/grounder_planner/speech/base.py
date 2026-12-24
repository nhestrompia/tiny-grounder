"""Platform-neutral speech interfaces: transcript streams, spoken output and the stop path.

Nothing here imports a platform framework, so Windows backends can implement the same classes later.
Times are seconds on a monotonic clock (``time.perf_counter`` by default).
"""
from __future__ import annotations

import re
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Literal

Clock = Callable[[], float]


@dataclass(frozen=True)
class TranscriptEvent:
    """One recognizer update. ``t`` is seconds since the utterance's first audio was fed."""

    kind: Literal["partial", "final"]
    text: str
    t: float
    stable: bool = False  # True when the recognizer says this prefix will not change


@dataclass(frozen=True)
class PushToTalkEvent:
    kind: Literal["start", "end"]
    t: float


@dataclass
class Utterance:
    """Everything a backend produced for one push-to-talk span or one audio file."""

    events: list[TranscriptEvent] = field(default_factory=list)
    audio_s: float = 0.0  # duration of the audio that was fed
    end_audio_t: float = 0.0  # when the last audio went in (push-to-talk end), same clock as events
    error: str = ""

    @property
    def final(self) -> TranscriptEvent | None:
        for ev in reversed(self.events):
            if ev.kind == "final":
                return ev
        return None

    @property
    def partials(self) -> list[TranscriptEvent]:
        return [ev for ev in self.events if ev.kind == "partial"]

    @property
    def text(self) -> str:
        fin = self.final
        return fin.text if fin else ""

    @property
    def final_latency_s(self) -> float | None:
        """End of audio to final transcript."""
        fin = self.final
        return None if fin is None else fin.t - self.end_audio_t

    @property
    def first_partial_t(self) -> float | None:
        for ev in self.events:
            if ev.kind == "partial" and ev.text.strip():
                return ev.t
        return None


EventCallback = Callable[[TranscriptEvent], None]


class SpeechInput(ABC):
    """A local recognizer that streams partial and final transcripts.

    Live use: ``ptt_start()``, ``push_audio()`` repeatedly, ``ptt_end()``; events go to ``on_event``.
    Tests and benchmarks: ``transcribe_file()`` feeds a WAV file, optionally at real-time speed, so
    latencies match what a speaker would see.
    """

    name: str = "speech"
    sample_rate: int = 16000

    def load(self) -> None:
        """Load models or start helpers. Idempotent; the first call is the cold start."""

    def close(self) -> None:
        """Release models and helper processes."""

    def ptt_start(self, on_event: EventCallback | None = None) -> None:
        raise NotImplementedError(f"{self.name} does not support live push-to-talk")

    def push_audio(self, samples: Iterable[float]) -> None:
        raise NotImplementedError(f"{self.name} does not support live push-to-talk")

    def ptt_end(self) -> Utterance:
        raise NotImplementedError(f"{self.name} does not support live push-to-talk")

    @abstractmethod
    def transcribe_file(self, path: Path, *, realtime: bool = True, on_event: EventCallback | None = None) -> Utterance:
        ...

    def transcribe_files(self, paths: list[Path], *, realtime: bool = True) -> list[Utterance]:
        return [self.transcribe_file(p, realtime=realtime) for p in paths]


class SpeakHandle(ABC):
    @abstractmethod
    def cancel(self) -> None: ...

    @abstractmethod
    def wait(self, timeout: float | None = None) -> bool:
        """Return True when speech finished (or was cancelled) within the timeout."""

    @property
    @abstractmethod
    def done(self) -> bool: ...


class SpeechOutput(ABC):
    """Speaks short replies. Every utterance can be cancelled, and ``cancel_all`` is the stop hook."""

    @abstractmethod
    def speak(self, text: str) -> SpeakHandle: ...

    @abstractmethod
    def cancel_all(self) -> None: ...


# ---------------------------------------------------------------------------------------------
# Stop path

# Words that may surround a stop request without changing it ("wait, stop it now please").
_STOP_FILLER = {
    "wait", "no", "hold", "on", "please", "it", "that", "now", "ok", "okay", "hey", "just", "oh", "uh",
    "um", "everything", "right", "all", "the", "this", "actually", "sorry", "go", "dont", "don't",
}
_STOP_HEADS = {"stop", "cancel", "halt", "abort"}
# Short phrases that mean stop even inside a longer partial ("open mail, no wait, stop").
_STOP_PHRASES = [
    ("wait", "stop"), ("stop", "stop"), ("stop", "that"), ("stop", "it"), ("stop", "now"),
    ("cancel", "that"), ("cancel", "it"), ("cancel", "this"), ("no", "stop"), ("please", "stop"),
    ("stop", "please"), ("cancel", "cancel"), ("hold", "on", "stop"),
]


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z']+", text.lower().replace("’", "'"))


def is_stop_intent(text: str) -> bool:
    """True when a (partial) transcript is a request to stop.

    Conservative on purpose: "find the cancelled invoice" or "the bus stop photo" are not stops.
    A stop is either an utterance made only of stop words and filler, or one of a few stop phrases.
    """
    toks = _tokens(text)
    if not toks:
        return False
    if any(t in _STOP_HEADS for t in toks) and all(t in _STOP_HEADS or t in _STOP_FILLER for t in toks):
        return True
    for phrase in _STOP_PHRASES:
        n = len(phrase)
        for i in range(len(toks) - n + 1):
            if tuple(toks[i:i + n]) == phrase:
                # "stop it from syncing" / "cancel that meeting" are commands, not stops.
                tail = toks[i + n:]
                if not tail or all(t in _STOP_HEADS or t in _STOP_FILLER for t in tail):
                    return True
    return False


@dataclass
class StopEvent:
    """One stop. Listeners receive it before the acknowledgement runs, so ``ack_*`` are filled in later."""

    source: Literal["key", "speech"]
    trigger_t: float  # when the key event arrived or the stop intent was recognised
    text: str = ""  # the partial transcript that carried the stop (speech only)
    spoken_t: float | None = None  # when the stop was spoken, if the caller knows (e.g. end of speech)
    cancel_done_t: float | None = None  # when every cancel listener had returned
    ack_t: float | None = None  # when the acknowledgement callback started
    ack_done_t: float | None = None  # when it returned

    @property
    def ack_latency_s(self) -> float | None:
        return None if self.ack_t is None else self.ack_t - self.trigger_t

    @property
    def cancel_latency_s(self) -> float | None:
        return None if self.cancel_done_t is None else self.cancel_done_t - self.trigger_t

    @property
    def recognition_delay_s(self) -> float | None:
        return None if self.spoken_t is None else self.trigger_t - self.spoken_t


@dataclass(frozen=True)
class ListenerError:
    callback: str
    error: BaseException


class StopController:
    """Stop path that never waits on planner generation.

    ``key_event()`` is called from the key handler and ``observe_partial()`` from the speech thread.
    Either one, in the calling thread:

    1. sets ``stopped``, which the dispatcher checks before every action;
    2. runs the cancel listeners (cancel generation, cancel spoken output);
    3. runs the acknowledgement callback (an earcon or "Stopping.").

    Cancellation comes before the acknowledgement, so a slow earcon or TTS call can never delay it.
    ``ack_latency_s`` is still measured from the trigger to the start of the acknowledgement. A
    listener or acknowledgement that raises does not stop the rest; its error is kept in
    ``listener_errors``. The controller fires once until ``reset()``.

    In CPython the calling thread still needs the GIL. Native inference (llama.cpp, onnxruntime)
    releases it, but busy pure-Python threads can delay the ack by several 5 ms switch intervals;
    ``bench.py stop-ack`` measured a 131 ms worst case with three of them, and 36 ms after
    ``configure_realtime()`` (``sys.setswitchinterval(0.001)``), which the interactive entry point
    should call.
    """

    def __init__(self, on_ack: Callable[[str], None] | None = None, *, clock: Clock = time.perf_counter):
        self._clock = clock
        self._on_ack = on_ack
        self._listeners: list[Callable[[StopEvent], None]] = []
        self._lock = threading.Lock()
        self.stopped = threading.Event()
        self.event: StopEvent | None = None
        self.listener_errors: list[ListenerError] = []

    def add_listener(self, fn: Callable[[StopEvent], None]) -> None:
        self._listeners.append(fn)

    def key_event(self, t: float | None = None) -> bool:
        return self._fire("key", self._clock() if t is None else t)

    def observe_partial(self, text: str, *, t: float | None = None, spoken_t: float | None = None) -> bool:
        if self.stopped.is_set() or not is_stop_intent(text):
            return False
        return self._fire("speech", self._clock() if t is None else t, text=text, spoken_t=spoken_t)

    def _fire(self, source: Literal["key", "speech"], trigger_t: float, *, text: str = "", spoken_t: float | None = None) -> bool:
        with self._lock:
            if self.stopped.is_set():
                return False
            self.stopped.set()  # first: no further dispatch, whatever the planner is doing
            ev = StopEvent(source, trigger_t, text=text, spoken_t=spoken_t)
            self.event = ev
        for fn in list(self._listeners):
            try:
                fn(ev)
            except Exception as exc:  # a broken listener must not block the others
                self.listener_errors.append(ListenerError(getattr(fn, "__qualname__", repr(fn)), exc))
        ev.cancel_done_t = self._clock()
        ev.ack_t = self._clock()
        if self._on_ack is not None:
            try:
                self._on_ack(source)
            except Exception as exc:
                self.listener_errors.append(ListenerError("on_ack", exc))
        ev.ack_done_t = self._clock()
        return True

    def reset(self) -> None:
        with self._lock:
            self.stopped.clear()
            self.event = None
            self.listener_errors = []
