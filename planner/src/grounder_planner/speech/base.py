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
    # the final words with the recognizer's confidence in each (0..1), when the backend reports one (TinyASR)
    words: list[tuple[str, float]] = field(default_factory=list)
    short_fix: str = ""  # TinyASR: how a short turn's text was fixed ("nbest", "backchannel", "fallback"; "" = as decoded)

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

    ``context`` is an optional list of names the user is likely to say in this utterance (visible file
    names, running app names; see ``context.ContextProvider``). Backends that can bias recognition use
    it (``supports_context``); the others ignore it.
    """

    name: str = "speech"
    sample_rate: int = 16000
    # Whether the recognizer itself is biased by ``context``. When False the strings are accepted and
    # ignored; post-recognition matching (``resolve.resolve_entities``) still applies.
    supports_context: bool = False

    def load(self) -> None:
        """Load models or start helpers. Idempotent; the first call is the cold start."""

    def close(self) -> None:
        """Release models and helper processes."""

    def ptt_start(self, on_event: EventCallback | None = None, *, context: list[str] | None = None) -> None:
        raise NotImplementedError(f"{self.name} does not support live push-to-talk")

    def push_audio(self, samples: Iterable[float]) -> None:
        raise NotImplementedError(f"{self.name} does not support live push-to-talk")

    def ptt_end(self) -> Utterance:
        raise NotImplementedError(f"{self.name} does not support live push-to-talk")

    @abstractmethod
    def transcribe_file(self, path: Path, *, realtime: bool = True, on_event: EventCallback | None = None,
                        context: list[str] | None = None) -> Utterance:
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
# Words that cannot end a stop request: a partial ending in one is still growing into something else.
_DANGLING = {"the"}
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
    A partial that ends in "the" is unfinished ("Stop the" -> "Stop the timer") and is not a stop.
    """
    toks = _tokens(text)
    if not toks:
        return False
    if toks[-1] in _DANGLING:
        return False  # "Stop the" is the start of "Stop the timer at 10 minutes", not a stop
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
    held_s: float = 0.0  # how long a spoken stop was held back waiting for the next partial (0 = immediate)
    fired_by: str = ""  # speech stops: "partial", "repeat", "final", "release" or "timeout"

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


class StopHold:
    """Decides when a spoken stop fires, given the hold time. Pure logic, no threads or clocks.

    With ``hold_s == 0`` a stop fires on the first partial that reads as a stop (the default).
    With ``hold_s > 0`` the first stop partial is held for up to ``hold_s``. It then fires:

    * at once if the next partial still reads as a stop ("Stop." -> "Stop, stop"), or on a final;
    * at once when push-to-talk is released (or speech ends) while it is held;
    * when the hold runs out with no new partial.

    A next partial that no longer reads as a stop ("Stop." -> "Stop the timer") drops it. This is what
    catches "Stop the timer at 10 minutes", whose first partial is just "Stop.".
    Times are the caller's; ``first_t`` is when the stop intent was first recognised.
    """

    def __init__(self, hold_s: float = 0.0, *, bare_only: bool = False) -> None:
        self.hold_s = hold_s
        self.bare_only = bare_only  # hold only a lone "Stop."/"Cancel"; "wait, stop" fires at once
        self.first_t: float | None = None
        self.text = ""

    @property
    def pending(self) -> bool:
        return self.first_t is not None

    @property
    def deadline(self) -> float | None:
        return None if self.first_t is None else self.first_t + self.hold_s

    def reset(self) -> None:
        self.first_t, self.text = None, ""

    def on_text(self, text: str, t: float, *, final: bool = False) -> str:
        """Returns "" (nothing to do), "fire" or "hold". "fire" leaves ``first_t`` set for the event."""
        stop = is_stop_intent(text)
        if not stop:
            self.reset()  # it grew into a command
            return ""
        if self.first_t is None:
            self.first_t, self.text = t, text
            if self.hold_s <= 0 or final or (self.bare_only and len(_tokens(text)) > 1):
                return "fire"
            return "hold"
        self.text = text
        return "fire"  # a second stop partial, or a final that still says stop

    def on_release(self) -> str:
        return "fire" if self.first_t is not None else ""


def simulate_spoken_stop(events: Iterable[TranscriptEvent], release_t: float | None, hold_s: float, *,
                         bare_only: bool = False) -> tuple[float, float, str] | None:
    """Replay recorded events through ``StopHold``. Returns (fire time, first stop-intent time, reason) or None.

    ``release_t`` is the push-to-talk release on the same clock as the events (None: never released).
    """
    hold = StopHold(hold_s, bare_only=bare_only)
    timeline = sorted(events, key=lambda e: e.t)
    released = False
    for ev in timeline:
        if hold.pending and hold.deadline is not None and hold.deadline <= ev.t and (release_t is None or hold.deadline <= release_t):
            return hold.deadline, hold.first_t, "timeout"
        if not released and release_t is not None and release_t <= ev.t:
            released = True
            if hold.on_release() == "fire":
                return release_t, hold.first_t, "release"
        prev = hold.first_t
        act = hold.on_text(ev.text, ev.t, final=ev.kind == "final")
        if act == "fire":
            reason = "partial" if hold_s <= 0 or prev is None else "repeat"
            if hold_s > 0 and prev is None and ev.kind == "final":
                reason = "final"
            return ev.t, hold.first_t, reason
    if hold.pending:
        dl = hold.deadline
        if release_t is not None and not released and release_t < dl:
            return release_t, hold.first_t, "release"
        return dl, hold.first_t, "timeout"
    return None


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

    def __init__(self, on_ack: Callable[[str], None] | None = None, *, clock: Clock = time.perf_counter,
                 speech_hold_s: float = 0.0, hold_bare_only: bool = False):
        self._clock = clock
        self.speech_hold_s = speech_hold_s
        self._hold = StopHold(speech_hold_s, bare_only=hold_bare_only)
        self._timer: threading.Timer | None = None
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

    def observe_partial(self, text: str, *, t: float | None = None, spoken_t: float | None = None,
                        final: bool = False) -> bool:
        """Feed a partial (or, with ``final=True``, the final) transcript. Returns True if it fired the stop.

        With ``speech_hold_s > 0`` a first stop partial is held (see ``StopHold``); the stop then fires
        from a later partial, from ``ptt_released()`` or from a timer thread when the hold runs out.
        ``trigger_t`` is always the time the stop intent was first recognised, so ``ack_latency_s``
        includes the hold.
        """
        if self.stopped.is_set():
            return False
        now = self._clock() if t is None else t
        with self._lock:
            act = self._hold.on_text(text, now, final=final)
            if act != "hold":
                self._cancel_timer()
            if act == "hold":
                self._timer = threading.Timer(self.speech_hold_s, self._hold_expired)
                self._timer.daemon = True
                self._timer.start()
                return False
            if act != "fire":
                return False
            first = self._hold.first_t
            reason = "partial" if self.speech_hold_s <= 0 or first == now else "repeat"
            if self.speech_hold_s > 0 and final and first == now:
                reason = "final"
        return self._fire("speech", first, text=text, spoken_t=spoken_t, held_s=now - first, fired_by=reason)

    def ptt_released(self, t: float | None = None) -> bool:
        """Push-to-talk released (or end of speech): a held spoken stop fires now."""
        with self._lock:
            if self.stopped.is_set() or self._hold.on_release() != "fire":
                return False
            self._cancel_timer()
            first, text = self._hold.first_t, self._hold.text
        now = self._clock() if t is None else t
        return self._fire("speech", first, text=text, held_s=max(0.0, now - first), fired_by="release")

    def _hold_expired(self) -> None:
        with self._lock:
            if self.stopped.is_set() or not self._hold.pending:
                return
            first, text = self._hold.first_t, self._hold.text
        self._fire("speech", first, text=text, held_s=self._clock() - first, fired_by="timeout")

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _fire(self, source: Literal["key", "speech"], trigger_t: float, *, text: str = "", spoken_t: float | None = None,
              held_s: float = 0.0, fired_by: str = "") -> bool:
        with self._lock:
            if self.stopped.is_set():
                return False
            self.stopped.set()  # first: no further dispatch, whatever the planner is doing
            self._cancel_timer()
            ev = StopEvent(source, trigger_t, text=text, spoken_t=spoken_t, held_s=held_s, fired_by=fired_by)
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
            self._cancel_timer()
            self._hold.reset()
            self.stopped.clear()
            self.event = None
            self.listener_errors = []
