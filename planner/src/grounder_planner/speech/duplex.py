"""Spoken replies you can talk over: the agent plays its own TTS, cancels its echo, and yields when the user speaks.

    reply text -> tts.render -> ReplyPlayer --(10 ms frames)--> speaker
                                    |  reference
    microphone -> EchoCanceller(mic, reference) -> Listener (VAD, Smart Turn, ASR)
    Listener events -> ReplyController: speech onset ducks the reply (-18 dB); still talking 0.6 s later pauses it;
                       a backchannel or talk not for us resumes it (0.25 s back); stop / a request / a correction
                       stops it

Echo cancellers (``make_aec``):

* ``os``: the platform cancels echo before we see the mic: macOS voice-processing I/O (``VPIOSource``, the Swift
  helper in planner/speech/vpio_helper, which also plays the reply so the OS has the reference). Windows
  communications-mode capture is not built (docs/voice-v0.md, voice-ux v2).
* ``webrtc``: WebRTC's AudioProcessingModule (AEC3, noise suppression, high-pass) on 10 ms frames, fed the exact
  frames the player sent to the speaker (the ``aec`` extra: LiveKit's FFI, local only).
* ``none``: pass-through (tests; shows what the listener hears without a canceller).

Audio I/O (``AudioSource`` subclasses for the Listener):

* ``LoopbackRig``: the test rig. No device is opened: every 10 ms it takes the player's frame, runs it through a
  simulated speaker-to-mic path (``EchoPath``: latency, a room impulse response, gain, speaker clipping), adds the
  user's speech track and room noise, cancels the echo, and pushes the result to the listener.
* ``DeviceDuplex``: the same loop on the default input and output device (sounddevice). Only the interactive CLI
  opens it.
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

    # -- control ---------------------------------------------------------------------------------
    def _mark(self, ev: str) -> None:
        self.log.append((self.clock(), ev, self.pos))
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


class LoopbackRig(AudioSource):
    """The listener's source for the echo tests: player -> EchoPath -> + user track + noise -> AEC -> listener, every
    10 ms in real time. ``user``: (start_s, samples) pairs of the user's speech at the mic. Nothing opens a device."""

    def __init__(self, player: ReplyPlayer, aec: Any, path: EchoPath, seconds: float,
                 user: list[tuple[float, Any]] | None = None, noise_db: float = -55.0, realtime: bool = True,
                 seed: int = 0, clock: Callable[[], float] = time.perf_counter) -> None:
        import numpy as np

        self.player, self.aec, self.path = player, aec, path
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
                push(clean)
            done()

        threading.Thread(target=run, name="loopback-rig", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()


class DeviceDuplex(AudioSource):
    """The default input and output device in one duplex stream (sounddevice): the player's frames go out, the mic
    comes back through the canceller. The interactive CLI only; tests use ``LoopbackRig``."""

    def __init__(self, player: ReplyPlayer, aec: Any, clock: Callable[[], float] = time.perf_counter) -> None:
        self.player, self.aec, self.clock = player, aec, clock
        self.stream = None

    def start(self, push: Callable[[Any], None], done: Callable[[], None]) -> None:
        import sounddevice as sd

        self._done = done
        self.t0 = self.clock()

        def cb(indata, outdata, frames, t, status) -> None:
            out = self.player.next(frames)
            outdata[:, 0] = out
            push(self.aec.process(indata[:, 0].copy(), out))

        self.stream = sd.Stream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=TICK, callback=cb,
                                latency="low")
        self.stream.start()

    def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None
            self._done()


class VPIOSource(AudioSource):
    """macOS voice-processing I/O through planner/speech/vpio_helper (``./build.sh``): the helper plays the player's
    frames and returns the echo-cancelled mic, so the listener needs no canceller of its own (``make_aec("os")``).
    The interactive CLI only (it opens the microphone); not exercised by the tests."""

    HELPER = __import__("pathlib").Path(__file__).resolve().parents[3] / "speech" / "vpio_helper" / "vpio-helper"

    def __init__(self, player: ReplyPlayer, helper: str | None = None, clock: Callable[[], float] = time.perf_counter) -> None:
        self.player, self.clock = player, clock
        self.helper = helper or str(self.HELPER)
        self.proc: Any = None
        self._stop = threading.Event()
        from collections import deque

        self.log: deque[str] = deque(maxlen=200)  # the helper's stderr after the ready line

    @classmethod
    def available(cls) -> bool:
        import sys

        return sys.platform == "darwin" and cls.HELPER.exists()

    def start(self, push: Callable[[Any], None], done: Callable[[], None]) -> None:
        import json
        import subprocess

        import numpy as np

        self.proc = subprocess.Popen([self.helper], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        line = self.proc.stderr.readline().decode(errors="replace")
        ready = json.loads(line) if line.startswith("{") else {"ev": "error", "msg": line}
        if ready.get("ev") != "ready":
            self.proc.kill()
            raise RuntimeError(f"vpio-helper: {ready.get('msg')}")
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
                try:
                    self.proc.stdin.write((np.clip(out, -1, 1) * 32767).astype(np.int16).tobytes())
                    self.proc.stdin.flush()
                except (BrokenPipeError, OSError):
                    break
                k += 1

        def capture() -> None:
            while not self._stop.is_set():
                data = self.proc.stdout.read(TICK * 2)
                if not data:
                    break
                push(np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32767.0)
            done()

        threading.Thread(target=drain, name="vpio-stderr", daemon=True).start()
        threading.Thread(target=play, name="vpio-play", daemon=True).start()
        threading.Thread(target=capture, name="vpio-capture", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.kill()
