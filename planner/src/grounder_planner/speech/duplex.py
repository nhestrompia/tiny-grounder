"""Spoken replies you can talk over: the agent plays its own TTS, cancels its echo, and yields when the user speaks.

    reply text -> tts.render -> ReplyPlayer --(10 ms frames)--> speaker
                                    |  reference
    microphone -> EchoCanceller(mic, reference) -> Listener (VAD, Smart Turn, ASR)
    Listener events -> ReplyController: speech onset ducks the reply (-18 dB); still talking 0.6 s later pauses it;
                       a backchannel or talk not for us resumes it (0.25 s back); stop / a request / a correction
                       stops it

Echo cancelling, best first (``make_duplex``, what sessions with spoken replies, the echo test and the engine
daemon's ``DuplexFeed`` use):

* ``os``: the platform cancels echo before we see the mic, against the reply its own helper plays:
  - macOS voice-processing I/O (``VPIOSource``, planner/speech/vpio_helper: AEC and noise suppression, other apps'
    audio ducked as little as macOS allows);
  - Windows communications capture (``WasapiSource``, planner/speech/wasapi_helper: AudioCategory_Communications
    streams, the system AEC pointed at our render endpoint). When Windows reports no AEC effect on the endpoint, the
    helper's raw capture gets WebRTC AEC3 and the echo gate here instead.
  The OS path's gate is ``echogate.LevelGate``. A helper that won't start falls back to ``webrtc`` (``OSFirst``).
* ``webrtc``: WebRTC's AudioProcessingModule (AEC3, noise suppression, high-pass) on 10 ms frames, fed the exact
  frames the player sent to the speaker (the ``aec`` extra: LiveKit's FFI, local only), plus the double-talk gate
  ``echogate.EchoGate`` (the raw mic, the reference and AEC3's output; the output latency estimated from the audio).
* ``none``: pass-through (tests; headphones).

Every pushed chunk that went through a gate carries its per-sample decision (``echogate.gated``); the listener uses
it in place of its VAD while a reply plays.

Audio I/O (``AudioSource`` subclasses for the Listener):

* ``LoopbackRig``: the test rig. No device is opened: every 10 ms it takes the player's frame, runs it through a
  simulated speaker-to-mic path (``EchoPath``: latency, a room impulse response, gain, speaker clipping), adds the
  user's speech track and room noise, cancels the echo, and pushes the result to the listener.
* ``DeviceDuplex``: the same loop on the default input and output device (sounddevice).
* ``HelperDuplex`` (``VPIOSource``, ``WasapiSource``): a platform helper on pipes.
Only interactive sessions, the echo test and the daemon open devices; the tests use the rig and fake helpers.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .listener import SAMPLE_RATE, AudioSource

TICK = 160  # 10 ms at 16 kHz: the APM frame


def _db(x: float) -> float:
    return 10 ** (x / 20)


class ReplyPlayer:
    """One reply at a time. ``next(n)`` is what the speaker plays now (zeros when idle or paused); it is called from
    the audio thread, the other methods from anywhere."""

    def __init__(self, duck_db: float = -18.0, pause_after_s: float = 0.6, rewind_s: float = 0.25,
                 ramp_s: float = 0.02, clock: Callable[[], float] = time.perf_counter) -> None:
        import numpy as np

        self.np = np
        self.duck_gain = _db(duck_db)
        self.pause_after = int(pause_after_s * SAMPLE_RATE)
        self.rewind = int(rewind_s * SAMPLE_RATE)
        self.ramp = max(1, int(ramp_s * SAMPLE_RATE))
        self.clock = clock
        self._lock = threading.Lock()
        self.buf = np.zeros(0, dtype=np.float32)
        self.pos = 0
        self.state = "idle"  # idle | playing | ducked | paused | done | stopped
        self.gain = 1.0
        self.target = 1.0
        self.ducked_for = 0
        self.text = ""
        self.log: list[tuple[float, str, int]] = []  # (clock, event, position)
        self.done = threading.Event()
        self.done.set()
        self.on_change: Callable[[str], None] | None = None
        self.ended_at: float | None = None  # clock of the last reply's end or stop

    def recent_text(self, window_s: float = 2.0) -> str:
        """The reply's text while it plays and for ``window_s`` after (its echo tail, a transcript still finishing)."""
        if self.active:
            return self.text
        if self.ended_at is not None and self.clock() - self.ended_at <= window_s:
            return self.text
        return ""

    # -- control ---------------------------------------------------------------------------------
    def _mark(self, ev: str) -> None:
        self.log.append((self.clock(), ev, self.pos))
        if ev in ("end", "stop"):
            self.ended_at = self.clock()
        if self.on_change is not None:
            try:
                self.on_change(ev)
            except Exception:
                pass

    def play(self, samples: Any, text: str = "") -> None:
        with self._lock:
            self.buf = self.np.asarray(samples, dtype=self.np.float32)
            self.pos, self.state, self.gain, self.target, self.ducked_for, self.text = 0, "playing", 1.0, 1.0, 0, text
            self.done.clear()
            self._mark("play")

    @property
    def active(self) -> bool:
        """A reply is under way (playing, ducked or paused)."""
        return self.state in ("playing", "ducked", "paused")

    def duck(self) -> None:
        with self._lock:
            if self.state == "playing":
                self.state, self.target, self.ducked_for = "ducked", self.duck_gain, 0
                self._mark("duck")

    def resume(self) -> None:
        """Back to full volume; a paused reply goes on from a little before where it stopped."""
        with self._lock:
            if self.state == "paused":
                self.pos = max(0, self.pos - self.rewind)
            if self.state in ("ducked", "paused"):
                self.state, self.target = "playing", 1.0
                self._mark("resume")

    def pause(self) -> None:
        with self._lock:
            if self.state in ("playing", "ducked"):
                self.state = "paused"
                self._mark("pause")

    def stop(self) -> None:
        with self._lock:
            if self.active:
                self.state = "stopped"
                self._mark("stop")
                self.done.set()

    # -- the audio thread -------------------------------------------------------------------------
    def next(self, n: int) -> Any:
        np = self.np
        with self._lock:
            if self.state not in ("playing", "ducked"):
                return np.zeros(n, dtype=np.float32)
            if self.state == "ducked":
                self.ducked_for += n
                if self.ducked_for >= self.pause_after:
                    self.state = "paused"
                    self._mark("pause")
                    return np.zeros(n, dtype=np.float32)
            piece = self.buf[self.pos:self.pos + n]
            self.pos += len(piece)
            steps = np.arange(1, len(piece) + 1, dtype=np.float32)
            step = (self.target - self.gain) / self.ramp
            g = np.clip(self.gain + step * steps, min(self.gain, self.target), max(self.gain, self.target)) \
                if self.target != self.gain else np.full(len(piece), self.gain, dtype=np.float32)
            if len(g):
                self.gain = float(g[-1])
            out = np.zeros(n, dtype=np.float32)
            out[:len(piece)] = piece * g
            if self.pos >= len(self.buf):
                self.state = "done"
                self._mark("end")
                self.done.set()
            return out


class ReplyController:
    """What the user's speech does to a reply (listener events; runs on the engine or classify thread)."""

    STOPPING = ("stop", "correction", "addition")

    def __init__(self, player: ReplyPlayer, listener: Any) -> None:
        self.player = player
        self.events: list[tuple[float, str, str]] = []
        listener.on_event(self._on)

    def _note(self, what: str, why: str) -> None:
        self.events.append((self.player.clock(), what, why))

    def _on(self, ev: Any) -> None:
        p = self.player
        if not p.active:
            return
        if ev.kind == "speech_started":
            p.duck()
            self._note("duck", "speech")
        elif ev.kind in ("request", "answer"):
            p.stop()
            self._note("stop", ev.kind)
        elif ev.kind == "interrupt":
            kind = ev.data.get("kind", "other")
            if kind in self.STOPPING:
                p.stop()
                self._note("stop", kind)
            elif kind == "hold":
                p.pause()
                self._note("pause", "hold")
            else:
                p.resume()
                self._note("resume", kind)
        elif ev.kind == "ignored":
            reason = str(ev.data.get("reason", ""))
            if reason.startswith("stop"):  # "stop with nothing running": the reply is what's running
                p.stop()
                self._note("stop", "stop words")
            elif reason.startswith("choice: ambiguous"):  # "the other one": the session asks which one
                p.stop()
                self._note("stop", "choice")
            elif reason.startswith("hold"):  # "wait", "hang on": stay paused until the user says more
                p.pause()
                self._note("pause", "hold words")
            else:  # a backchannel ("uh-huh", "ok"), a cough, talk not for us
                p.resume()
                self._note("resume", reason or "ignored")


# ------------------------------------------------------------------------------------------ echo cancellers

class NoAEC:
    name = "none"

    def process(self, mic: Any, ref: Any) -> Any:
        return mic


class WebRTCAEC:
    """WebRTC AEC3 (+ noise suppression, high-pass) through LiveKit's AudioProcessingModule, 10 ms int16 frames."""

    name = "webrtc-aec3"

    def __init__(self, delay_ms: int = 30, noise_suppression: bool = True) -> None:
        import numpy as np
        from livekit import rtc  # the ``aec`` extra

        self.np, self.rtc = np, rtc
        self.apm = rtc.AudioProcessingModule(echo_cancellation=True, noise_suppression=noise_suppression,
                                             high_pass_filter=True, auto_gain_control=False)
        self.apm.set_stream_delay_ms(int(delay_ms))
        self.cpu_s = 0.0

    def _frame(self, x: Any) -> Any:
        np = self.np
        return self.rtc.AudioFrame((np.clip(x, -1.0, 1.0) * 32767).astype(np.int16).tobytes(), SAMPLE_RATE, 1, len(x))

    def process(self, mic: Any, ref: Any) -> Any:
        t = time.thread_time()
        r = self._frame(ref)
        self.apm.process_reverse_stream(r)
        m = self._frame(mic)
        self.apm.process_stream(m)
        out = self.np.frombuffer(m.data, dtype=self.np.int16).astype(self.np.float32) / 32767.0
        self.cpu_s += time.thread_time() - t
        return out


def make_aec(name: str = "webrtc", **kw: Any) -> Any:
    if name in ("none", "os"):
        return NoAEC()
    if name == "webrtc":
        return WebRTCAEC(**kw)
    raise ValueError(f"unknown echo canceller {name!r} (webrtc | os | none)")


# ------------------------------------------------------------------------------------------ the test rig

@dataclass
class EchoPath:
    """Speaker to microphone: output latency, a room impulse response (direct path + exponential reverb), the level
    of the echo against what was played, and speaker clipping (small laptop speakers are not linear)."""

    latency_s: float = 0.03
    gain_db: float = -12.0
    rt60_s: float = 0.3
    drive: float = 2.0  # tanh drive of the speaker model (0: linear)
    seed: int = 0
    h: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        import numpy as np

        rng = np.random.default_rng(self.seed)
        n = int(max(0.05, self.rt60_s) * SAMPLE_RATE)
        t = np.arange(n) / SAMPLE_RATE
        h = rng.standard_normal(n) * np.exp(-6.9 * t / max(0.05, self.rt60_s)) * 0.15
        d = int(0.003 * SAMPLE_RATE)  # 3 ms direct path
        h[:d] = 0
        h[d] = 1.0
        self.h = (h / np.sqrt((h ** 2).sum())).astype(np.float32)
        self.lat = int(self.latency_s * SAMPLE_RATE)
        self.hist = np.zeros(len(self.h) + self.lat + TICK, dtype=np.float32)
        self.g = _db(self.gain_db)

    def process(self, played: Any) -> Any:
        import numpy as np

        n = len(played)
        self.hist = np.concatenate([self.hist[n:], played.astype(np.float32)])
        drive = (np.tanh(self.hist * self.drive) / self.drive) if self.drive else self.hist
        seg = drive[-(len(self.h) + self.lat + n - 1):len(drive) - self.lat] if self.lat else drive[-(len(self.h) + n - 1):]
        y = np.convolve(seg, self.h, mode="valid")[-n:]
        return (y * self.g).astype(np.float32)


def _push_gated(push: Callable[[Any], None], gate: Any, mic: Any, ref: Any, clean: Any) -> None:
    """Push the cancelled audio, through the echo gate when there is one (it releases decided frames only)."""
    if gate is None:
        push(clean)
        return
    chunk = gate.feed(mic, ref, clean)
    if len(chunk):
        push(chunk)


def make_gate(aec: Any, latency_s: float | None = 0.04, vad: Any = None) -> Any:
    """The double-talk gate that goes with a canceller: ``EchoGate`` when we have the raw mic beside the canceller's
    output (WebRTC AEC3), ``LevelGate`` when the OS cancelled for us, None for no canceller (tests)."""
    from .echogate import EchoGate, LevelGate

    name = getattr(aec, "name", str(aec))
    if name.startswith("webrtc"):
        return EchoGate(latency_s, vad=vad)
    if name in ("os", "vpio", "wasapi-comms"):
        return LevelGate(vad=vad)
    return None


class LoopbackRig(AudioSource):
    """The listener's source for the echo tests: player -> EchoPath -> + user track + noise -> AEC -> listener, every
    10 ms in real time. ``user``: (start_s, samples) pairs of the user's speech at the mic. Nothing opens a device."""

    def __init__(self, player: ReplyPlayer, aec: Any, path: EchoPath, seconds: float,
                 user: list[tuple[float, Any]] | None = None, noise_db: float = -55.0, realtime: bool = True,
                 seed: int = 0, clock: Callable[[], float] = time.perf_counter, gate: Any = None) -> None:
        import numpy as np

        self.player, self.aec, self.path, self.gate = player, aec, path, gate
        self.n = int(seconds * SAMPLE_RATE)
        self.user = np.zeros(self.n, dtype=np.float32)
        for start, x in user or []:
            i = int(start * SAMPLE_RATE)
            x = np.asarray(x, dtype=np.float32)[: max(0, self.n - i)]
            self.user[i:i + len(x)] += x
        rng = np.random.default_rng(seed)
        self.noise = (rng.standard_normal(self.n) * _db(noise_db)).astype(np.float32)
        self.realtime = realtime
        self.clock = clock
        self._stop = threading.Event()
        self.played = np.zeros(self.n, dtype=np.float32)  # what the speaker played (for the report)
        self.mic = np.zeros(self.n, dtype=np.float32)
        self.cleaned = np.zeros(self.n, dtype=np.float32)
        self.hooks: list[tuple[float, Callable[[], None]]] = []  # (stream second, fn): e.g. start a reply at 0.5 s

    def at(self, seconds: float, fn: Callable[[], None]) -> None:
        self.hooks.append((seconds, fn))
        self.hooks.sort(key=lambda h: h[0])

    def start(self, push: Callable[[Any], None], done: Callable[[], None]) -> None:
        def run() -> None:
            self.t0 = self.clock()
            hooks = list(self.hooks)
            for i in range(0, self.n - TICK + 1, TICK):
                if self._stop.is_set():
                    break
                while hooks and hooks[0][0] * SAMPLE_RATE <= i:
                    hooks.pop(0)[1]()
                if self.realtime:
                    wait = self.t0 + (i + TICK) / SAMPLE_RATE - self.clock()
                    if wait > 0:
                        time.sleep(wait)
                out = self.player.next(TICK)
                mic = self.path.process(out) + self.user[i:i + TICK] + self.noise[i:i + TICK]
                clean = self.aec.process(mic, out)
                self.played[i:i + TICK], self.mic[i:i + TICK], self.cleaned[i:i + TICK] = out, mic, clean
                _push_gated(push, self.gate, mic, out, clean)
            if self.gate is not None:
                push(self.gate.flush())
            done()

        threading.Thread(target=run, name="loopback-rig", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()


class DeviceDuplex(AudioSource):
    """The default input and output device in one duplex stream (sounddevice): the player's frames go out, the mic
    comes back through the canceller. The interactive CLI only; tests use ``LoopbackRig``."""

    def __init__(self, player: ReplyPlayer, aec: Any, clock: Callable[[], float] = time.perf_counter,
                 gate: Any = None, device: Any = None) -> None:
        self.player, self.aec, self.clock, self.gate, self.device = player, aec, clock, gate, device
        self.stream = None

    @property
    def mode(self) -> str:
        return "webrtc" if self.gate is not None else "none"

    def start(self, push: Callable[[Any], None], done: Callable[[], None]) -> None:
        import sounddevice as sd

        self._done = done
        self.t0 = self.clock()

        def cb(indata, outdata, frames, t, status) -> None:
            out = self.player.next(frames)
            outdata[:, 0] = out
            mic = indata[:, 0].copy()
            _push_gated(push, self.gate, mic, out, self.aec.process(mic, out))

        self.stream = sd.Stream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=TICK, callback=cb,
                                latency="low", device=self.device)
        self.stream.start()

    def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None
            self._done()


class HelperFailed(RuntimeError):
    """The OS helper would not start; ``diag`` holds its diagnosis lines (devices, each graph tried)."""

    def __init__(self, msg: str, diag: list[dict[str, Any]] | None = None) -> None:
        super().__init__(msg)
        self.diag = list(diag or [])

    def explain(self) -> str:
        return explain_helper_failure(str(self), self.diag)


def _dev(d: dict[str, Any]) -> str:
    bits = [f"{d['rate']:g} Hz" if isinstance(d.get("rate"), (int, float)) else "",
            f"{d['channels']} ch" if d.get("channels") else ""]
    return f"{d.get('name') or 'unknown device'} ({', '.join(b for b in bits if b)})"


def explain_helper_failure(msg: str, diag: list[dict[str, Any]]) -> str:
    """One readable paragraph from a helper's failure and its diag lines: the step and error of each graph tried,
    and the default devices (macOS voice processing refuses some mic/speaker pairs on different devices)."""
    parts = [msg]
    finished = {d.get("graph") for d in diag if d.get("step") == "graph"}
    for d in diag:
        if d.get("step") == "graph" and not d.get("ok"):
            code = f" {d['code']}" if "code" in d else ""
            parts.append(f"graph {d.get('graph')}: failed at {d.get('failed_step')}{code}"
                         + (f" ({d['msg']})" if d.get("msg") else ""))
        elif d.get("step") == "graph-formats" and d.get("graph") not in finished:  # it died in connect/tap/start
            parts.append(f"graph {d.get('graph')}: the helper exited while starting it (tap {d.get('tap')}, "
                         f"voice-processed input {d.get('input_client')})")
    devs = [d for d in diag if d.get("step") == "devices"]
    if devs:
        d = devs[-1]
        parts.append(f"mic: {_dev(d.get('input_device') or {})}; speaker: {_dev(d.get('output_device') or {})}")
        if d.get("same_device") is False:
            parts.append("the mic and the speaker are different devices: macOS voice processing often won't start "
                         "on such a pair (choose the Mac's own speakers as the output to use it)")
    return "; ".join(parts)


class HelperDuplex(AudioSource):
    """A platform audio helper on pipes: stdin = the reply audio to play (16 kHz mono s16le), stdout = the microphone
    (same format, 10 ms frames), stderr = one JSON ready line, then notices. The helper plays our frames itself, so
    an OS echo canceller has the reference. ``ready["aec"]``: "system" (the OS cancelled: ``LevelGate``) or "none"
    (the raw mic: WebRTC AEC3 and ``EchoGate`` here, when the aec extra is installed). The interactive CLI, the echo
    test and the engine daemon open it; the tests use fake helpers."""

    name = "helper"
    HELPER: Any = None
    ARGS: list[str] = []
    MAX_BACKLOG = 8  # reference ticks queued ahead of the capture (80 ms): older ones are dropped

    def __init__(self, player: ReplyPlayer, helper: str | None = None, clock: Callable[[], float] = time.perf_counter,
                 gate: Any = None, vad: Any = None) -> None:
        self.player, self.clock, self.gate, self.vad = player, clock, gate, vad
        self.helper = helper or str(self.HELPER)
        self.proc: Any = None
        self.aec: Any = None
        self._stop = threading.Event()
        from collections import deque

        self.log: deque[str] = deque(maxlen=200)  # the helper's stderr after the ready line
        self.ready: dict[str, Any] = {}
        self.diag: list[dict[str, Any]] = []  # the helper's {"ev":"diag"} lines before ready/error
        self.refs: deque[Any] = deque()  # what we sent to play, one tick each, for the gate (and AEC3)
        self._refs_lock = threading.Lock()
        self.mode = "os"

    @classmethod
    def available(cls) -> bool:
        return cls.HELPER is not None and __import__("pathlib").Path(cls.HELPER).exists()

    def _setup(self, ready: dict[str, Any]) -> None:
        """Pick the canceller and gate the helper's capture needs."""
        if self.gate is not None:
            return
        if ready.get("aec", "system") == "none":
            try:
                self.aec = make_aec("webrtc", delay_ms=int(ready.get("latency_ms", 40)))
                from .echogate import EchoGate

                self.gate = EchoGate(None, vad=self.vad, adapt=True)
                self.mode = "webrtc"
            except ImportError:
                self.mode = "none"
        else:
            from .echogate import LevelGate

            self.gate = LevelGate(vad=self.vad)
            self.mode = "os"

    def start(self, push: Callable[[Any], None], done: Callable[[], None]) -> None:
        import json
        import subprocess

        import numpy as np

        self.proc = subprocess.Popen([self.helper, *self.ARGS], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE)
        self.diag = []
        while True:  # {"ev":"diag"} lines (devices, each graph tried), then the ready or error line
            line = self.proc.stderr.readline().decode(errors="replace")
            try:
                ready = json.loads(line) if line.startswith("{") else {"ev": "error", "msg": line.strip()}
            except ValueError:
                ready = {"ev": "error", "msg": line.strip()}
            if ready.get("ev") != "diag" or len(self.diag) >= 50:
                break
            self.diag.append(ready)
        if ready.get("ev") != "ready":
            self.proc.kill()
            raise HelperFailed(f"{self.name} helper: {ready.get('msg') or 'exited'}", self.diag)
        self.ready = ready
        self._setup(ready)
        self.t0 = self.clock()

        def drain() -> None:  # the helper's later stderr (notices, errors): keep the tail, never let the pipe fill
            for raw in iter(self.proc.stderr.readline, b""):
                self.log.append(raw.decode(errors="replace").rstrip())

        def play() -> None:
            k = 0
            while not self._stop.is_set():
                wait = self.t0 + (k + 1) * TICK / SAMPLE_RATE - self.clock()
                if wait > 0:
                    time.sleep(wait)
                out = self.player.next(TICK)
                with self._refs_lock:
                    self.refs.append(out)
                    while len(self.refs) > self.MAX_BACKLOG:
                        self.refs.popleft()
                try:
                    self.proc.stdin.write((np.clip(out, -1, 1) * 32767).astype(np.int16).tobytes())
                    self.proc.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    break
                k += 1

        def capture() -> None:
            while not self._stop.is_set():
                data = self.proc.stdout.read(TICK * 2)
                if len(data) < 2:
                    break
                mic = np.frombuffer(data[: len(data) // 2 * 2], dtype=np.int16).astype(np.float32) / 32767.0
                with self._refs_lock:
                    ref = self.refs.popleft() if self.refs else np.zeros(TICK, dtype=np.float32)
                ref = ref[:len(mic)]
                if self.gate is None:
                    push(mic)
                elif self.aec is not None:
                    clean = self.aec.process(mic, ref) if len(mic) == TICK else mic  # a short last read: as is
                    _push_gated(push, self.gate, mic, ref, clean)
                else:
                    chunk = self.gate.feed(mic, ref)
                    if len(chunk):
                        push(chunk)
            if self.gate is not None:
                rest = self.gate.flush()
                if len(rest):
                    push(rest)
            done()

        threading.Thread(target=drain, name=f"{self.name}-stderr", daemon=True).start()
        threading.Thread(target=play, name=f"{self.name}-play", daemon=True).start()
        threading.Thread(target=capture, name=f"{self.name}-capture", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.kill()


_SPEECH_DIR = __import__("pathlib").Path(__file__).resolve().parents[3] / "speech"


class VPIOSource(HelperDuplex):
    """macOS voice-processing I/O through planner/speech/vpio_helper (``./build.sh``): Apple's echo cancelling and
    noise suppression on the mic, against the reply the same AVAudioEngine plays; other apps' audio ducked as little
    as macOS allows."""

    name = "vpio"
    HELPER = _SPEECH_DIR / "vpio_helper" / "vpio-helper"

    @classmethod
    def available(cls) -> bool:
        import sys

        return sys.platform == "darwin" and cls.HELPER.exists()


class WasapiSource(HelperDuplex):
    """Windows communications-mode capture through planner/speech/wasapi_helper (``build.ps1``, the system's .NET
    Framework csc): the capture stream is AudioCategory_Communications, so Windows' echo canceller (an AEC APO: the
    driver's, or Voice Clarity on Windows 11) runs on it; IAcousticEchoCancellationControl points it at the render
    endpoint our reply plays on, where the OS offers it. ``ready["aec"]`` says whether an AEC effect is active; when it
    is "none", WebRTC AEC3 and the echo gate run here on the raw capture."""

    name = "wasapi"
    HELPER = _SPEECH_DIR / "wasapi_helper" / "wasapi-helper.exe"

    @classmethod
    def available(cls) -> bool:
        import sys

        return sys.platform == "win32" and cls.HELPER.exists()


def make_duplex(player: ReplyPlayer, mode: str = "auto", device: Any = None, vad: Any = None,
                say: Callable[[str], None] = lambda msg: None) -> tuple[Any, str]:
    """The mic and speaker for spoken replies you can talk over, best first: ``os`` (macOS voice processing, Windows
    communications capture with the system AEC), ``webrtc`` (AEC3 + the double-talk gate on the default devices),
    ``none`` (no cancelling: headphones). Returns (source, the mode used); ``say`` gets notes on fallbacks."""
    import sys

    if mode in ("auto", "os"):
        helper = VPIOSource if sys.platform == "darwin" else WasapiSource if sys.platform == "win32" else None
        if helper is not None and helper.available():
            return OSFirst(helper(player, vad=vad), lambda: make_duplex(player, "webrtc", device, vad, say)[0], say), "os"
        if mode == "os":
            say(f"no OS echo-cancelling helper built ({helper.HELPER if helper else sys.platform}): using WebRTC AEC3")
        mode = "webrtc"
    if mode == "webrtc":
        try:
            aec = make_aec("webrtc")
        except ImportError:
            say("no WebRTC AEC (install the planner's aec extra): replies may be heard as speech, use headphones")
            return DeviceDuplex(player, make_aec("none"), device=device), "none"
        from .echogate import EchoGate

        return DeviceDuplex(player, aec, device=device, gate=EchoGate(None, vad=vad, adapt=True)), "webrtc"
    return DeviceDuplex(player, make_aec("none"), device=device), "none"


class OSFirst(AudioSource):
    """The OS helper, or the WebRTC path when the helper won't start (no microphone permission, no device, an OS
    without voice processing): ``mode`` says which one runs."""

    def __init__(self, primary: Any, fallback: Callable[[], Any], say: Callable[[str], None] = lambda msg: None) -> None:
        self.primary, self.fallback, self.say = primary, fallback, say
        self.active: Any = primary
        self.failure = ""  # why the OS helper didn't start (with its diagnosis), when it didn't

    @property
    def t0(self) -> float | None:
        return getattr(self.active, "t0", None)

    @property
    def mode(self) -> str:
        if self.active is self.primary:
            return f"os ({getattr(self.active, 'mode', '')})"
        return f"{getattr(self.active, 'mode', None) or 'webrtc'} (the OS helper failed)"

    @property
    def gate(self) -> Any:
        return getattr(self.active, "gate", None)

    def start(self, push: Callable[[Any], None], done: Callable[[], None]) -> None:
        try:
            self.primary.start(push, done)
        except (RuntimeError, OSError) as exc:
            self.failure = exc.explain() if isinstance(exc, HelperFailed) else str(exc)
            self.say(f"{self.failure}: using WebRTC AEC3")
            self.active = self.fallback()
            self.active.start(push, done)

    def stop(self) -> None:
        self.active.stop()


class DuplexFeed:
    """The engine daemon's feed (engine/audio.py ``Feed``: ``start(push)`` / ``stop()``) when spoken replies are on:
    the mic through ``make_duplex``, and replies played by us (``say``) so the canceller has them. Chunks it pushes
    carry the echo gate's decisions (speech/echogate.py); GatedSource forwards them unchanged."""

    def __init__(self, mode: str = "auto", device: Any = None, player: ReplyPlayer | None = None, vad: Any = None,
                 notes: Callable[[str], None] = lambda msg: None) -> None:
        self.mode_wanted, self.device, self.vad, self.notes = mode, device, vad, notes
        self.player = player or ReplyPlayer()
        self.source: Any = None
        self.mode = ""

    def start(self, push: Callable[[Any], None]) -> None:
        self.source, self.mode = make_duplex(self.player, self.mode_wanted, self.device, self.vad, self.notes)
        self.source.start(push, lambda: None)
        self.mode = getattr(self.source, "mode", self.mode) if self.mode == "os" else self.mode

    def stop(self) -> None:
        self.player.stop()
        s, self.source = self.source, None
        if s is not None:
            s.stop()

    def say(self, samples: Any, text: str = "") -> None:
        """Play a rendered reply (speech/tts.py ``render``); the user can talk over it."""
        self.player.play(samples, text)

    def stop_speaking(self) -> None:
        self.player.stop()

    @property
    def speaking(self) -> bool:
        return self.player.active
