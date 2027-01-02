"""The hands-free listening engine: audio in, turns out. Headless: the CLI hosts it today, a menu-bar app later.

    source (mic / WAV stream) -> 32 ms frames -> Silero VAD -> utterance with 500 ms pre-roll
        streaming ASR (TinyASR): the utterance's audio is fed as it arrives; partials come from the decoder
        at the second silent frame: finish the stream (or, span ASR: decode the utterance so far) while we wait
        at 200 ms of silence: Smart Turn on the turn's audio + a text guard on the transcript
            complete -> turn_committed
            incomplete -> wait up to 2 s more for speech; then turn_committed anyway
        speech again before that -> the same utterance goes on (a mid-sentence pause); a finished stream is
            reopened and refed the utterance's audio, so the final text always comes from one whole-span session
    turn_committed -> classifier (assistant/turns.py) -> request / answer / interrupt(kind) / ignored

Events (``ListenEvent.kind``), delivered on the asyncio loop to every ``subscribe()`` queue and callback:

* ``speech_started``: VAD onset (two speech frames in a row). ``data["engaged"]``: the host is acting or listening
  for a follow-up, so the "heard you" earcon played.
* ``partial``: the transcript so far, about once a second of speech (``partials=True``).
* ``turn_committed``: the end of a turn and its final transcript. ``data``: speech_end_audio_t (stream seconds),
  why (complete | timeout | max_length), turn probability, pauses survived.
* ``request`` / ``answer``: a directed turn while idle (the "got it" earcon plays).
* ``interrupt``: a directed turn while the host acts; ``data["kind"]`` in stop | correction | hold | addition |
  resume | other.
* ``ignored``: not for us (background speech, fillers, a turn shorter than 200 ms of speech).
* ``stopped``: the source ended or ``stop()`` was called.

All audio work runs in one engine thread; the ASR and Smart Turn calls run in one worker thread beside it so a decode
never delays the next frame. With a non-realtime source (``ArraySource(realtime=False)``) the worker calls run inline,
so a run is deterministic and as fast as the CPU allows (decisions land at the same audio positions as in real time
as long as each call is shorter than the 200 ms wait).
"""
from __future__ import annotations

import asyncio
import queue
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

SAMPLE_RATE = 16000
FRAME = 512  # Silero's 32 ms frame at 16 kHz


@dataclass
class ListenEvent:
    kind: str
    t: float  # engine clock (time.perf_counter) when the event was made
    text: str = ""
    audio_t: float = 0.0  # stream position (seconds) the event refers to
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class ListenConfig:
    on_threshold: float = 0.5
    off_threshold: float = 0.35
    onset_frames: int = 2  # speech frames in a row that start an utterance (64 ms)
    resume_frames: int = 2  # speech frames in a row that continue a paused utterance
    preroll_s: float = 0.6  # ring buffer of audio before the onset: fed to the stream when speech starts
    silence_s: float = 0.2  # trailing silence before Smart Turn runs
    extend_s: float = 2.0  # an incomplete turn waits this much longer for more speech
    strong_incomplete: float = 0.02  # below this Smart Turn probability the words can't end the turn early
    prosody_only_s: float = 1.3  # Smart Turn says done but the words don't make a request: commit at this much silence
    min_speech_s: float = 0.2  # shorter utterances are noise (span ASR only, unless decode_short is off)
    decode_short: bool = True  # streaming ASR: decode short utterances anyway ("Stop.", "No." run 0.1-0.2 s of VAD
    # speech); the stream is already open and mostly decoded, and noise comes back empty ("no words")
    max_turn_s: float = 20.0
    partial_every_s: float = 1.0
    partials: bool = True
    spec_frames: int = 2  # silent frames (64 ms) before the early decode starts
    follow_up_s: float = 8.0  # after a directed turn, onsets are "engaged" (the heard-you earcon) this long
    stream: bool = True  # use the ASR's open_stream when it has one


# A transcript that ends in one of these is not a finished sentence, whatever the prosody says.
DANGLING = {
    "and", "or", "but", "so", "because", "then", "the", "a", "an", "to", "of", "for", "with", "in", "on", "at", "from",
    "into", "onto", "my", "your", "our", "their", "his", "her", "its", "this", "that", "these", "those", "um", "uh",
    "erm", "er", "hmm", "like", "is", "are", "was", "were", "be", "about", "by", "if", "when", "which", "where", "also",
    "some", "any", "set", "open", "go", "make", "turn", "add", "find", "search", "called", "named", "says", "say",
    "than", "as", "and,", "plus", "um,", "uh,",
}


def dangling(text: str) -> bool:
    words = re.findall(r"[a-z0-9'%]+", (text or "").lower())
    if not words:
        return False
    # a trailing comma or dash is a cut-off clause; an ellipsis is not (TinyASR ends most transcripts with one)
    if (text or "").rstrip().rstrip(".…").rstrip() != (text or "").rstrip() and (text or "").rstrip().endswith(("...", "…")):
        text = (text or "").rstrip().rstrip(".…")
    if (text or "").rstrip().endswith((",", "-")):
        return True
    return words[-1] in DANGLING


class AudioSource:
    """Pushes float32 chunks into the engine from its own thread. ``t0``: clock time of sample 0 (real-time sources)."""

    realtime = True
    t0: float | None = None

    def start(self, push: Callable[[Any], None], done: Callable[[], None]) -> None:
        raise NotImplementedError

    def stop(self) -> None: ...


class ArraySource(AudioSource):
    """A WAV-like array as a stream: in real time (each chunk no earlier than it would have been spoken) or as fast as
    the engine takes it. Clip tests and the VM checks use this; nothing opens a microphone."""

    def __init__(self, samples: Any, realtime: bool = True, chunk: int = FRAME,
                 clock: Callable[[], float] = time.perf_counter) -> None:
        import numpy as np

        self.samples = np.asarray(samples, dtype=np.float32)
        self.realtime = realtime
        self.chunk = chunk
        self.clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.pushed = 0

    def start(self, push: Callable[[Any], None], done: Callable[[], None]) -> None:
        def run() -> None:
            self.t0 = self.clock()
            n = len(self.samples)
            for i in range(0, n, self.chunk):
                if self._stop.is_set():
                    break
                piece = self.samples[i:i + self.chunk]
                if self.realtime:
                    due = self.t0 + (i + len(piece)) / SAMPLE_RATE
                    wait = due - self.clock()
                    if wait > 0:
                        time.sleep(wait)
                push(piece)
                self.pushed = i + len(piece)
            done()

        self._thread = threading.Thread(target=run, name="listener-source", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


class StreamSource(AudioSource):
    """A real-time stream of silence into which clips are queued (``enqueue``): the CLI's ``--listen --audio`` mode
    and the VM checks play a request, then an interrupt while the agent acts, exactly as a speaker would."""

    def __init__(self, chunk: int = FRAME, clock: Callable[[], float] = time.perf_counter) -> None:
        self.chunk = chunk
        self.clock = clock
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._pending: list[Any] = []
        self.pushed = 0
        self.clip_starts: list[tuple[int, float]] = []  # (sample index where a queued clip began, clock time)

    def enqueue(self, samples: Any) -> None:
        import numpy as np

        with self._lock:
            self._pending.append(np.asarray(samples, dtype=np.float32))

    @property
    def idle(self) -> bool:
        with self._lock:
            return not self._pending

    def start(self, push: Callable[[Any], None], done: Callable[[], None]) -> None:
        import numpy as np

        def run() -> None:
            self.t0 = self.clock()
            cur, pos = None, 0
            silence = np.zeros(self.chunk, dtype=np.float32)
            while not self._stop.is_set():
                if cur is None:
                    with self._lock:
                        if self._pending:
                            cur, pos = self._pending.pop(0), 0
                            self.clip_starts.append((self.pushed, self.clock()))
                if cur is not None:
                    piece = cur[pos:pos + self.chunk]
                    pos += len(piece)
                    if pos >= len(cur):
                        cur = None
                    if len(piece) < self.chunk:
                        piece = np.concatenate([piece, silence[:self.chunk - len(piece)]])
                else:
                    piece = silence
                due = self.t0 + (self.pushed + len(piece)) / SAMPLE_RATE
                wait = due - self.clock()
                if wait > 0:
                    time.sleep(wait)
                push(piece)
                self.pushed += len(piece)
            done()

        threading.Thread(target=run, name="listener-stream", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()


class MicSource(AudioSource):
    """The default input device at 16 kHz mono (sounddevice). Only the interactive CLI uses it."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self.clock = clock
        self.stream = None

    def start(self, push: Callable[[Any], None], done: Callable[[], None]) -> None:
        import sounddevice as sd

        self.t0 = self.clock()
        self._done = done
        self.stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=FRAME,
                                     callback=lambda data, n, t, status: push(data[:, 0].copy()))
        self.stream.start()

    def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None
            self._done()


class _Utterance:
    def __init__(self, start_sample: int, audio: list[Any]) -> None:
        self.start_sample = start_sample
        self.chunks: list[Any] = list(audio)
        self.speech_frames = 0
        self.silent = 0  # silent frames since the last speech frame
        self.resume_run = 0
        self.pause_sample: int | None = None  # where the current silence began
        self.spec: Future | None = None  # ASR of the audio up to pause_sample
        self.spec_sample: int | None = None
        self.turn: Future | None = None
        self.waiting_until: int | None = None  # incomplete: commit at this sample unless speech resumes
        self.pauses = 0
        self.prob: float | None = None
        self.by_text = False
        self.last_partial = 0
        self.partial: Future | None = None
        self.stream: Any = None  # the open ASR stream (streaming backends)
        self.spec_streamed = False
        self.final_t: float | None = None  # clock time the final text of the spec arrived
        self.finish_ms: float | None = None

    def audio(self, upto: int | None = None):
        import numpy as np

        x = np.concatenate(self.chunks) if self.chunks else np.zeros(0, dtype=np.float32)
        if upto is not None:
            x = x[:max(0, upto - self.start_sample)]
        return x


class Listener:
    """The engine. ``asr``: a ``speech.asr.TurnASR``. ``vad``/``turn``: ``turn_models`` objects (loaded if None).
    ``classify(text, acting, ask_open, request) -> assistant.turns.Verdict``: the addressee filter and interrupt
    kinds (None: every turn is a request). ``player``: earcons (``earcons.NullPlayer`` by default)."""

    def __init__(self, asr: Any, *, vad: Any = None, turn: Any = None, classify: Callable[..., Any] | None = None,
                 player: Any = None, config: ListenConfig | None = None, clock: Callable[[], float] = time.perf_counter,
                 text_complete: Callable[[str, bool], bool] | None = None) -> None:
        from .earcons import NullPlayer

        self.asr = asr
        self.vad = vad
        self.turn = turn
        self.classify = classify
        # a second opinion from the words: a transcript that reads as a whole request ends the turn even when the
        # prosody model is unsure (synthetic and flat voices); a dangling last word always waits
        self.text_complete = text_complete
        self.cfg = config or ListenConfig()
        self.clock = clock
        self.player = player or NullPlayer(clock)
        self.acting = False  # the host is executing a request: directed turns are interrupts
        self.ask_open = False  # the host's last request ended with a question
        self.request = ""  # what the host is doing (classifier context)
        self.last_request = ""  # the host's last finished request (a follow-up correction merges into it)
        self.engaged_until = 0.0
        self.source: AudioSource | None = None
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._pool: ThreadPoolExecutor | None = None
        self._turn_pool: ThreadPoolExecutor | None = None
        self._classify_pool: ThreadPoolExecutor | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: list[asyncio.Queue] = []
        self._callbacks: list[Callable[[ListenEvent], None]] = []
        self.history: list[ListenEvent] = []
        self.sample = 0  # samples consumed
        self.utt: _Utterance | None = None
        self.pending_classify = 0  # turns committed but not classified yet; changed only through _pending()
        self._pending_lock = threading.Lock()
        self.stopped = threading.Event()
        self.cpu = {"vad_s": 0.0, "turn_s": 0.0, "asr_s": 0.0, "vad_frames": 0, "turn_calls": 0, "asr_calls": 0}
        self._sync = False
        self.streaming = False

    # ------------------------------------------------------------------ lifecycle
    def load(self) -> None:
        from . import turn_models

        if self.vad is None:
            self.vad = turn_models.SileroVAD()
        if self.turn is None:
            self.turn = turn_models.SmartTurn()
        self.asr.load()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subs.append(q)
        return q

    def on_event(self, fn: Callable[[ListenEvent], None]) -> None:
        self._callbacks.append(fn)

    async def start(self, source: AudioSource) -> None:
        self.load()
        self._loop = asyncio.get_running_loop()
        self.source = source
        self._sync = not source.realtime
        self.streaming = self.cfg.stream and hasattr(self.asr, "open_stream")
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="listener-asr")
        self._turn_pool = ThreadPoolExecutor(1, thread_name_prefix="listener-turn")
        self._classify_pool = ThreadPoolExecutor(1, thread_name_prefix="listener-classify")
        self.stopped.clear()
        self._thread = threading.Thread(target=self._run, name="listener-engine", daemon=True)
        self._thread.start()
        source.start(lambda x: self._q.put(("audio", x)), lambda: self._q.put(("end", None)))

    async def stop(self) -> None:
        if self.source is not None:
            self.source.stop()
        self._q.put(("end", None))
        await asyncio.to_thread(self.stopped.wait, 5.0)

    async def wait_stopped(self) -> None:
        await asyncio.to_thread(self.stopped.wait)

    @property
    def busy(self) -> bool:
        """The user is talking, or a turn is committed but not yet classified: a pause point should wait."""
        return self.utt is not None or self.pending_classify > 0

    def _pending(self, d: int) -> None:
        with self._pending_lock:
            self.pending_classify += d

    def _classified(self) -> None:
        """A turn is classified: drop it from ``pending_classify`` on the loop, after the events it emitted are in the
        subscribers' queues (call_soon_threadsafe runs in order), so a pause point that sees ``busy`` go False
        finds the interrupt already queued."""
        loop = self._loop
        if loop is not None and self._subs:
            try:
                loop.call_soon_threadsafe(self._pending, -1)
                return
            except RuntimeError:  # the loop is closed: nobody is waiting on it
                pass
        self._pending(-1)

    # ------------------------------------------------------------------ events
    def _emit(self, event_kind: str, text: str = "", audio_t: float = 0.0, /, **data: Any) -> ListenEvent:
        ev = ListenEvent(event_kind, self.clock(), text, audio_t, data)
        self.history.append(ev)
        for fn in list(self._callbacks):
            try:
                fn(ev)
            except Exception:
                pass
        if self._loop is not None and self._subs:
            for q in list(self._subs):
                self._loop.call_soon_threadsafe(q.put_nowait, ev)
        return ev

    # ------------------------------------------------------------------ worker calls
    def _submit(self, fn: Callable[[], Any], pool: ThreadPoolExecutor | None = None) -> Future:
        if self._sync:
            f: Future = Future()
            try:
                f.set_result(fn())
            except Exception as exc:
                f.set_exception(exc)
            return f
        pool = pool or self._pool
        assert pool is not None
        f = pool.submit(fn)
        f.add_done_callback(lambda _: self._q.put(("wake", None)))
        return f

    def _asr(self, audio: Any) -> str:
        t = time.process_time()
        w = time.perf_counter()
        try:
            return self.asr.transcribe(audio)
        finally:
            self.cpu["asr_s"] += time.process_time() - t
            self.cpu["asr_calls"] += 1
            self.cpu.setdefault("asr_wall_s", 0.0)
            self.cpu["asr_wall_s"] += time.perf_counter() - w

    def _turn(self, audio: Any) -> Any:
        t = time.thread_time()
        try:
            return self.turn.predict(audio)
        finally:
            self.cpu["turn_s"] += time.thread_time() - t
            self.cpu["turn_calls"] += 1

    # ------------------------------------------------------------------ the engine thread
    def _run(self) -> None:
        import numpy as np

        buf = np.zeros(0, dtype=np.float32)
        gbuf = np.zeros(0, dtype=np.float32)  # per-sample echo-gate probabilities riding on the audio (NaN: none)
        from collections import deque

        from .echogate import gate_of

        pre_n = max(1, int(self.cfg.preroll_s * SAMPLE_RATE / FRAME))
        preroll: deque[Any] = deque(maxlen=pre_n)
        onset = 0
        try:
            while True:
                kind, item = self._q.get()
                if kind == "end":
                    if self.utt is not None:
                        self._commit("end_of_stream")
                    break
                if kind == "wake":
                    self._check()
                    continue
                if kind == "partial":
                    u = self.utt
                    if u is not None and item[0] is u and item[1] and self.cfg.partials \
                            and self.sample - u.last_partial >= self.cfg.partial_every_s * SAMPLE_RATE / 2:
                        u.last_partial = self.sample
                        self._emit("partial", item[1], self.sample / SAMPLE_RATE)
                    continue
                item_g = gate_of(item, len(item))
                item = np.asarray(item, dtype=np.float32)
                buf = np.concatenate([buf, item]) if len(buf) else item
                gbuf = np.concatenate([gbuf, item_g]) if len(gbuf) else item_g
                while len(buf) >= FRAME:
                    frame, buf = buf[:FRAME], buf[FRAME:]
                    g, gbuf = gbuf[:FRAME], gbuf[FRAME:]
                    t = time.thread_time()
                    p = self.vad.prob(frame)
                    self.cpu["vad_s"] += time.thread_time() - t
                    self.cpu["vad_frames"] += 1
                    known = g[~np.isnan(g)]
                    if len(known):  # an echo gate decided this audio while a reply played (speech.echogate)
                        p = float(known.mean())
                        self.cpu["gated_frames"] = self.cpu.get("gated_frames", 0) + 1
                    start = self.sample
                    self.sample += FRAME
                    if self.utt is None:
                        preroll.append(frame)
                        onset = onset + 1 if p >= self.cfg.on_threshold else 0
                        if onset >= self.cfg.onset_frames:
                            first = self.sample - len(preroll) * FRAME
                            onset_t = (self.sample - onset * FRAME) / SAMPLE_RATE
                            pre = list(preroll)
                            self.utt = _Utterance(first, pre)
                            self.utt.speech_frames = onset
                            self.utt.last_partial = self.sample
                            if self.streaming:
                                self._open_stream(self.utt, pre)
                            preroll.clear()
                            onset = 0
                            engaged = self.acting or self.clock() < self.engaged_until
                            if engaged:
                                self.player.play("heard")
                            self._emit("speech_started", "", onset_t, engaged=engaged, fed_from=first / SAMPLE_RATE)
                        continue
                    self._frame(frame, p, start)
                    self._check()
        finally:
            self._emit("stopped", "", self.sample / SAMPLE_RATE)
            for pool in (self._pool, self._turn_pool):
                if pool is not None:
                    pool.shutdown(wait=False, cancel_futures=True)
            if self._classify_pool is not None:
                self._classify_pool.shutdown(wait=True)
            self.stopped.set()

    def _open_stream(self, u: _Utterance, audio: list[Any]) -> None:
        try:
            u.stream = self.asr.open_stream(on_partial=lambda text, u=u: self._q.put(("partial", (u, text))))
            for chunk in audio:
                u.stream.feed(chunk)
        except Exception:
            u.stream = None  # the span decode is the fallback

    def _finish(self, stream: Any, u: _Utterance) -> str:
        t = time.process_time()
        try:
            return stream.finish()
        finally:
            u.final_t = self.clock()
            u.finish_ms = stream.finish_ms
            self.cpu["asr_s"] += time.process_time() - t
            self.cpu["asr_calls"] += 1
            self.cpu.setdefault("finish_ms", []).append(stream.finish_ms)

    def _frame(self, frame: Any, p: float, start: int) -> None:
        u = self.utt
        assert u is not None
        u.chunks.append(frame)
        if u.stream is not None:
            u.stream.feed(frame)
        cfg = self.cfg
        if p >= cfg.on_threshold:
            u.resume_run += 1
        else:
            u.resume_run = 0
        if u.pause_sample is None:
            if p >= cfg.off_threshold:
                u.speech_frames += 1
                if cfg.partials and self.sample - u.last_partial >= cfg.partial_every_s * SAMPLE_RATE \
                        and (u.partial is None or u.partial.done()) and not self._sync and not self.streaming:
                    u.last_partial = self.sample
                    audio = u.audio()
                    u.partial = self._submit(lambda a=audio: self._asr(a))
                return
            u.pause_sample = start  # the first silent frame: speech ended (for now) here
            u.silent = 1
            return
        # in a pause
        if u.resume_run >= cfg.resume_frames:
            # speech again: the same utterance goes on (a mid-sentence pause), the early decode is stale
            u.pauses += 1 if u.turn is not None else 0
            for f in (u.spec, u.turn):
                if f is not None and not (f is u.spec and u.spec_streamed):
                    f.cancel()  # a stream's finish always runs: it hands its session back to the ASR
            u.pause_sample, u.spec, u.spec_sample, u.turn, u.waiting_until, u.silent = None, None, None, None, None, 0
            u.spec_streamed, u.final_t, u.finish_ms = False, None, None
            u.speech_frames += u.resume_run
            if self.streaming and u.stream is None:
                self._open_stream(u, [u.audio()])  # the early finish closed it: reopen with the whole utterance so far
            return
        u.silent += 1
        if u.spec is None and u.silent >= cfg.spec_frames:
            # a real pause, not a gap between words: decode the utterance up to where speech stopped while we wait
            u.spec_sample = u.pause_sample
            if u.stream is not None:
                stream, u.stream = u.stream, None
                u.spec = self._submit(lambda s=stream, u=u: self._finish(s, u))
                u.spec_streamed = True
            else:
                audio = u.audio(u.pause_sample)
                u.spec = self._submit(lambda a=audio: self._asr(a))

    def _check(self) -> None:
        """Decide whether the utterance's turn is over (called after every frame and when a worker call finishes)."""
        u = self.utt
        if u is None:
            return
        cfg = self.cfg
        if u.partial is not None and u.partial.done():
            try:
                text = u.partial.result()
                if text:
                    self._emit("partial", text, self.sample / SAMPLE_RATE)
            except Exception:
                pass
            u.partial = None
        if self.sample - u.start_sample >= cfg.max_turn_s * SAMPLE_RATE:
            self._commit("max_length")
            return
        if u.pause_sample is None:
            return
        silent_samples = self.sample - u.pause_sample
        if u.waiting_until is not None:
            if self.sample >= u.waiting_until:
                self._commit("prosody" if u.prob is not None and u.prob >= self.turn.THRESHOLD else "timeout")
            return
        if silent_samples < cfg.silence_s * SAMPLE_RATE:
            return
        if u.turn is None:
            audio = u.audio()
            u.turn = self._submit(lambda a=audio: self._turn(a), self._turn_pool)
        if not (u.turn.done() and u.spec is not None and u.spec.done()):
            return
        try:
            verdict = u.turn.result()
            u.prob = float(verdict.probability)
            complete = bool(verdict.complete)
        except Exception:
            complete, u.prob = True, None
        text = self._spec_text(u)
        if dangling(text):
            u.waiting_until = u.pause_sample + int((cfg.silence_s + cfg.extend_s) * SAMPLE_RATE)
            return
        if self.text_complete is None:
            words = complete
        else:
            try:
                words = bool(self.text_complete(text, self.acting))
            except Exception:
                words = False
        if words and not complete and u.prob is not None and u.prob < cfg.strong_incomplete:
            words = False  # the prosody model is sure it isn't over ("show me directions to um" heard as "... to earn")
        u.by_text = words and not complete
        if words:
            self._commit("complete")  # the words make a whole request (with or without the prosody model)
        elif complete:
            # the prosody model alone: a fragment the recognizer closed ("Open Safari and" heard as "Open Safarian.")
            # sounds final too, so wait through a thinking pause before taking it
            u.waiting_until = u.pause_sample + int(cfg.prosody_only_s * SAMPLE_RATE)
        else:
            u.waiting_until = u.pause_sample + int((cfg.silence_s + cfg.extend_s) * SAMPLE_RATE)

    @staticmethod
    def _abort(u: _Utterance) -> None:
        if u.stream is not None:
            stream, u.stream = u.stream, None
            try:
                stream.abort()
            except Exception:
                pass

    @staticmethod
    def _spec_text(u: _Utterance) -> str:
        try:
            return (u.spec.result() if u.spec is not None else "") or ""
        except Exception:
            return ""

    def _commit(self, why: str) -> None:
        u = self.utt
        assert u is not None
        self.utt = None
        end = u.pause_sample if u.pause_sample is not None else self.sample
        short = u.speech_frames * FRAME < self.cfg.min_speech_s * SAMPLE_RATE
        if short and not (self.cfg.decode_short and self.streaming):
            self._abort(u)
            self._emit("ignored", "", end / SAMPLE_RATE, reason="too short", speech_s=u.speech_frames * FRAME / SAMPLE_RATE)
            return
        if u.spec is not None and u.spec_sample == end:
            try:
                text = u.spec.result() or ""  # end of stream / max length while decoding: waits for it
            except Exception:
                # the early finish failed (helper error, a closed stream): decode the span, as the stream branch does
                text = self._asr(u.audio(end))
        elif u.stream is not None:
            stream, u.stream = u.stream, None
            try:
                text = self._finish(stream, u)
            except Exception:
                text = self._asr(u.audio(end))
        else:
            self._abort(u)
            text = self._asr(u.audio(end))
        ev = self._emit("turn_committed", text, end / SAMPLE_RATE, why=why, probability=u.prob, pauses=u.pauses, by_text=u.by_text,
                        speech_end_audio_t=end / SAMPLE_RATE, start_audio_t=u.start_sample / SAMPLE_RATE,
                        final_t=u.final_t, finish_ms=u.finish_ms, streamed=u.final_t is not None, short=short)
        if not text.strip():
            self._emit("ignored", "", end / SAMPLE_RATE, reason="no words", short=short)
            return
        self._pending(1)
        acting, ask_open = self.acting, self.ask_open
        # idle, within the follow-up window: the last request is the context ("actually Lisbon" right after it ends)
        request = self.request if acting else (self.last_request if self.clock() < self.engaged_until else "")

        def classify() -> None:
            try:
                self._route(ev, acting, ask_open, request)
            except Exception as exc:  # a classifier bug must never stop the listener; the turn is dropped, visibly
                self._emit("ignored", "", ev.audio_t, reason=f"classifier error: {type(exc).__name__}: {exc}"[:300],
                           heard=ev.text)
            finally:
                self._classified()

        if self._sync or self._classify_pool is None:
            classify()
        else:
            self._classify_pool.submit(classify)

    def _route(self, ev: ListenEvent, acting: bool, ask_open: bool, request: str) -> None:
        if self.classify is None:
            v = None
            kind, text, data = "request", ev.text, {}
        else:
            v = self.classify(ev.text, acting, ask_open, request)
            kind, text = v.kind, v.text
            data = {"source": v.source, "reason": v.reason, "classify_ms": v.ms, "steps": len(v.steps)}
        base = {"commit_t": ev.t, "speech_end_audio_t": ev.audio_t, "heard": ev.text, **data}
        if acting:
            self._emit("interrupt", text, ev.audio_t, kind=kind, verdict=v, **base)
            if kind != "other":
                self.engaged_until = self.clock() + self.cfg.follow_up_s
            return
        if kind in ("request", "answer"):
            self.player.play("got_it")
            self.engaged_until = self.clock() + self.cfg.follow_up_s
            self._emit(kind, text, ev.audio_t, verdict=v, **base)
        elif kind == "stop":
            self._emit("ignored", "", ev.audio_t, **{**base, "reason": "stop with nothing running"})
        else:
            self._emit("ignored", "", ev.audio_t, **{**base, "reason": data.get("reason", kind), "verdict": v})
