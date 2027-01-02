"""Double talk while the agent speaks: which microphone frames hold the user's voice, not the agent's echo.

An echo canceller's suppressor (WebRTC AEC3's, in our measurements) also takes the user's onset down when both talk
at once, and its residual in a reverberant room is quiet, speech-like sound that Silero calls speech. So while a reply
plays, the listener does not trust its VAD on the cancelled signal alone: a gate decides each VAD frame.

``EchoGate`` (the raw microphone, the reference and the canceller's output are all known: the WebRTC path):

* ``NearEndDetector`` predicts the echo's power spectrum from the reference: per FFT bin (512-sample window, 256
  hop), the reference over the output-latency window, smeared by a reverberation tail (110 dB/s), times a per-bin
  coupling learned only while the canceller says the mic is echo alone (its output more than 20 dB below the mic).
  The coupling starts at 0 dB (the echo as loud as what was played) and moves up fast and down slowly, so it
  over-predicts rather than under.
* The output latency is given (the loopback rig) or estimated (a device: ``adapt``): until the mic's and the
  reference's per-bin log power correlate at a clear lag, the window covers 0-160 ms; then three hops around the
  peak. Moving the window keeps the prediction continuous (the coupling is scaled up where the new window's
  reference is lower), or the first frames after the switch under-predict the echo.
* The unexplained energy (mic power above 13 dB over the predicted echo) says something besides the echo is there.
  A Wiener-style gain (6 dB over the predicted echo, floor -30 dB) gives a near-end signal: the mic with the echo
  taken out where it dominates and the user kept where they dominate. It's a power-domain model, so speaker clipping
  and phase errors, which limit a waveform canceller, don't break it.
* Clicks and taps are not the user: a hop whose cancelled signal has a 2 ms block 12 dB above what follows it in
  the window (at least 8 ms) carries no unexplained energy. The same click seen a hop earlier, at the window's end,
  is dropped too (the gate decides a frame only once the next hop is in).
* While the reply plays, a listener frame (512 samples, its two hops) is the user only when both hold: unexplained
  energy >= -42 dBFS and Silero (its own instance) >= 0.5 on the near-end signal. Typing and clicks have unexplained
  energy but aren't speech; the echo residual is speech but is explained. (A quieter second tier, >= -55 dBFS with
  Silero >= ``p_low``, helps very quiet users but fired on residual Silero scores up to 0.99 in a stress room: off.)
* The decision for a frame needs 16 ms of audio after it (the near-end signal's overlap-add), so the gate releases the
  clean audio a frame at a time, once decided (16 to 48 ms after the frame's last sample).

Measured in docs/voice-v0.md (voice-aec).

``LevelGate`` (the OS cancelled for us, the raw microphone isn't available: macOS voice processing, Windows
communications capture): while the reply's energy is high, a frame counts only if Silero >= 0.7 and its level is
above -50 dBFS and within 25 dB of the reference's tail. Not measured on a real device: the VMs have no audio, and
agents don't open this Mac's microphone (the user's ``grounder-voice echo-test`` is the check).

Both return the audio to push as a ``gated`` chunk: a float32 ndarray carrying, per sample, the speech probability the
listener uses instead of its own VAD's (NaN outside a reply: the listener's VAD decides). The decision travels with
the audio, so it stays aligned through anything that forwards chunks (the engine daemon's GatedSource, taps, silence
it inserts between feeds).
"""
from __future__ import annotations

import threading
from collections import deque
from typing import Any

SAMPLE_RATE = 16000
FRAME = 512  # the listener's VAD frame
N, HOP = 512, 256  # the detector's FFT window and hop


class NearEndDetector:
    """Per 256-sample hop of (mic, reference, canceller output): the near-end signal (one hop late), the unexplained
    energy (dBFS) and whether echo is active."""

    MAX_LAG = 15  # hops: 240 ms of output latency at most
    WIDE = (0, 10)  # the search window (hops) while the latency is unknown: 0-160 ms

    def __init__(self, latency_s: float | None = 0.04, decay_db_per_s: float = 110.0, up: float = 0.3,
                 down: float = 0.02, margin_db: float = 13.0, suppress_margin_db: float = 6.0,
                 floor_db: float = -30.0, g0_db: float = 0.0, adapt: bool = False,
                 click_db: float | None = 12.0) -> None:
        import numpy as np

        self.np = np
        self.win = np.sqrt(np.hanning(N + 1)[:N])
        self.bm, self.br, self.bc, self.ola = np.zeros(N), np.zeros(N), np.zeros(N), np.zeros(N)
        self.click = None if click_db is None else 10 ** (click_db / 10)
        self.clicks = 0
        bins = N // 2 + 1
        self.hist: deque = deque([np.zeros(bins)] * (self.MAX_LAG + 3), maxlen=self.MAX_LAG + 3)
        # the output latency: given (a loopback rig, a measured device) or estimated from the audio (``adapt``)
        self.adapt = adapt
        self.lat_est: int | None = None
        self.set_latency(latency_s)
        # for the estimate: per-hop log power in 125 Hz-4 kHz, mic and reference, while the reference plays
        self.trace: deque = deque(maxlen=300)
        self.since = 0
        self.decay = 10 ** (-decay_db_per_s * HOP / SAMPLE_RATE / 10)
        self.sm = np.zeros(bins)
        self.g = np.full(bins, 10 ** (g0_db / 10))
        self.up, self.down = up, down
        self.margin, self.sup = 10 ** (margin_db / 10), 10 ** (suppress_margin_db / 10)
        self.floor = 10 ** (floor_db / 20)
        self.noise = np.full(bins, 1e-10)
        self.norm = float((self.win ** 2).sum()) * N / 2
        self.echo_db = -120.0

    def set_latency(self, latency_s: float | None) -> None:
        """The speaker-to-mic delay: seconds (searched one hop either side), or None: unknown (0-160 ms searched)."""
        if latency_s is None:
            self.lo, self.hi = self.WIDE
        else:
            lat = min(self.MAX_LAG, max(0, int(round(latency_s * SAMPLE_RATE / HOP))))
            self.lo, self.hi = max(0, lat - 1), min(self.MAX_LAG, lat + 1)

    def _estimate(self) -> None:
        """Cross-correlate the mic's and the reference's log power per bin over lags 0-240 ms; lock onto a clear
        peak (correlation >= 0.35 and 0.05 above the best lag two or more hops away)."""
        np = self.np
        if len(self.trace) < 60:
            return
        m = np.array([t[0] for t in self.trace])
        r = np.array([t[1] for t in self.trace])
        m = m - m.mean(axis=0)
        r = r - r.mean(axis=0)
        n = len(m)
        cs = []
        for lag in range(self.MAX_LAG + 1):
            a, b = m[lag:], r[:n - lag]
            den = np.sqrt((a * a).sum(axis=0) * (b * b).sum(axis=0)) + 1e-9
            cs.append(float(np.mean((a * b).sum(axis=0) / den)))
        best = int(np.argmax(cs))
        far = max([c for k, c in enumerate(cs) if abs(k - best) >= 2] or [-1.0])
        if cs[best] >= 0.35 and cs[best] - far >= 0.05:
            if self.lat_est is not None and abs(best - self.lat_est) < 2:
                return  # a neighbouring hop: the window already covers it (no flip-flopping between neighbours)
            # the room's reverb skews the peak late (by 1 to 1.5 hops on the loopback rig), and it wobbles by a hop
            # from one estimate to the next: search best-2 .. best+1
            self.lat_est = best
            self._window(max(0, best - 2), min(self.MAX_LAG, best + 1))

    def _window(self, lo: int, hi: int) -> None:
        """Move the search window and keep the echo prediction continuous: the coupling was learned against the old
        window's maximum, so scale it up by old/new where the new one is lower (it relaxes at the slow rate)."""
        np = self.np
        if (lo, hi) == (self.lo, self.hi):
            return
        hist = list(self.hist)
        last = len(hist) - 1
        old = np.max(hist[last - self.hi:last - self.lo + 1], axis=0)
        new = np.max(hist[last - hi:last - lo + 1], axis=0)
        self.g = self.g * np.clip((old + 1e-10) / (new + 1e-10), 1.0, 10.0)  # at most 10 dB
        self.lo, self.hi = lo, hi

    def step(self, mic: Any, ref: Any, clean: Any) -> tuple[Any, float, bool]:
        np = self.np
        self.bm = np.concatenate([self.bm[HOP:], mic])
        self.br = np.concatenate([self.br[HOP:], ref])
        self.bc = np.concatenate([self.bc[HOP:], clean])
        X = np.fft.rfft(self.bm * self.win)
        M = np.abs(X) ** 2 + 1e-12
        R = np.abs(np.fft.rfft(self.br * self.win)) ** 2
        self.hist.append(R)
        hist = list(self.hist)
        last = len(hist) - 1
        rd = np.max(hist[last - self.hi:last - self.lo + 1], axis=0)
        self.sm = np.maximum(rd, self.sm * self.decay)
        echo = self.g * self.sm
        unexplained = np.maximum(0.0, M - self.margin * echo - 3 * self.noise)
        active = float(self.sm.sum()) / self.norm > 1e-7
        gain = np.clip(1.0 - self.sup * echo / M, self.floor, 1.0) if active else 1.0
        y = np.fft.irfft(X * gain, N) * self.win
        self.ola = np.concatenate([self.ola[HOP:], np.zeros(HOP)]) + y
        out = self.ola[:HOP].copy()
        # learn the coupling only while the canceller says the mic is echo alone
        if active and float(np.mean(np.square(clean))) < 0.01 * float(np.mean(np.square(mic)) + 1e-12):
            lr = np.log(np.maximum(M / (self.sm + 1e-12), 1e-6))
            lg = np.log(self.g)
            self.g = np.exp(np.where(lr > lg, lg + self.up * (lr - lg), lg + self.down * (lr - lg)))
        if not active:
            self.noise = 0.95 * self.noise + 0.05 * M
        if self.adapt and float(R.sum()) / self.norm > 1e-6:  # the reference is playing: learn the delay
            self.trace.append((np.log(M[4:129]), np.log(R[4:129] + 1e-12)))
            self.since += 1
            if self.since >= 16:
                self.since = 0
                self._estimate()
        self.echo_db = float(10 * np.log10(float(echo.sum()) / self.norm + 1e-12))
        u = float(10 * np.log10(float(unexplained.sum()) / self.norm + 1e-12))
        self.peak, self.is_click = -1, False
        if self.click is not None and active:
            # a click or a tap: a 2 ms block of the cancelled signal far above what follows it in the window (at
            # least 8 ms of it). A voice onset rises and stays; a plosive's burst is followed by its voicing. A
            # click near the window's end is judged a hop later (``EchoGate`` looks one hop ahead)
            sub = (self.bc.reshape(16, 32) ** 2).mean(axis=1)
            self.peak = int(np.argmax(sub))
            j = self.peak
            if j <= 11 and sub[j] > 1e-7 and sub[j] > self.click * (float(np.median(sub[j + 1:])) + 1e-12):
                self.clicks += 1
                self.is_click = True
        return out, u, active


def gated(audio: Any, p: Any) -> Any:
    import numpy as np

    out = np.asarray(audio, dtype=np.float32).view(_GatedArray)
    out.gate = np.asarray(p, dtype=np.float32)
    return out


def _gated_array_type() -> Any:
    import numpy as np

    class _G(np.ndarray):
        gate: Any = None

        def __array_finalize__(self, obj: Any) -> None:  # slices and copies don't keep a stale gate
            self.gate = None

    _G.__name__ = _G.__qualname__ = "GatedArray"
    return _G


_GatedArray = _gated_array_type()


def gate_of(chunk: Any, n: int) -> Any:
    """The per-sample gate values a pushed chunk carries (NaN when it carries none)."""
    import numpy as np

    g = getattr(chunk, "gate", None)
    if g is None or len(g) != n:
        return np.full(n, np.nan, dtype=np.float32)
    return g


class EchoGate:
    """The WebRTC path's gate. ``feed(mic, ref, clean)`` (any chunk length, in stream order) returns the clean audio
    it has decided, as one ``gated`` chunk (possibly empty) to push to the listener: a 512-sample frame is released
    once 16 ms of audio after it is in (between 16 and 48 ms after its last sample). ``flush()`` releases the rest
    undecided."""

    def __init__(self, latency_s: float | None = 0.04, on_db: float = -42.0, low_db: float = -55.0,
                 p_on: float = 0.5, p_low: float | None = None, vad: Any = None, adapt: bool = False,
                 **detector: Any) -> None:
        import numpy as np

        self.np = np
        self.det = NearEndDetector(latency_s, adapt=adapt, **detector)
        self.on_db, self.low_db, self.p_on, self.p_low = on_db, low_db, p_on, p_low
        if vad is None:
            from .turn_models import SileroVAD

            vad = SileroVAD()
        self.vad = vad
        self.pending = [np.zeros(0)] * 3  # mic, ref, clean not yet a full hop
        self.clean = np.zeros(0, dtype=np.float32)  # clean audio not yet released (starts at frame * FRAME)
        self.hop = 0  # hops processed
        self.ne = np.zeros(0)  # near-end samples not yet in a frame
        self.ne_start = -HOP  # stream index of self.ne[0] (the detector's output runs one hop late)
        self.u: dict[int, tuple[float, bool, int, bool]] = {}  # hop -> (unexplained dB, active, peak block, click)
        self.frame = 0  # next frame to decide
        self.active = False  # the last decided frame had echo
        self.log: deque = deque(maxlen=4000)  # (frame, active, unexplained dB, p_ne, near-end)

    def feed(self, mic: Any, ref: Any, clean: Any) -> Any:
        np = self.np
        self.clean = np.concatenate([self.clean, np.asarray(clean, dtype=np.float32)])
        parts = [np.concatenate([p, np.asarray(x, dtype=np.float64)]) for p, x in zip(self.pending, (mic, ref, clean))]
        out, gates = [], []
        while len(parts[0]) >= HOP:
            m, r, c = (p[:HOP] for p in parts)
            parts = [p[HOP:] for p in parts]
            o, u, active = self.det.step(m, r, c)
            self.u[self.hop] = (u, active, self.det.peak, self.det.is_click)
            self.hop += 1
            self.ne = np.concatenate([self.ne, o])
            self._decide(out, gates)
        self.pending = parts
        if not out:
            return gated(np.zeros(0, dtype=np.float32), np.zeros(0))
        return gated(np.concatenate(out), np.concatenate(gates))

    def flush(self) -> Any:
        np = self.np
        rest, self.clean = self.clean, np.zeros(0, dtype=np.float32)
        return gated(rest, np.full(len(rest), np.nan))

    def _hop_u(self, h: int) -> tuple[float, bool]:
        """A hop's unexplained energy, or none when it is a click: flagged in the hop, or the same peak block flagged
        in the next hop (it moved 8 blocks earlier), which the gate has by the time it decides."""
        u, active, peak, click = self.u.get(h, (-120.0, False, -1, False))
        nxt = self.u.get(h + 1)
        if not click and nxt is not None and nxt[3] and peak >= 8 and abs((peak - 8) - nxt[2]) <= 1:
            click = True
        return (-120.0 if click else u), active

    def _decide(self, out: list, gates: list) -> None:
        np = self.np
        while True:
            a = self.frame * FRAME  # the frame's first stream sample
            i = a - self.ne_start
            if i < 0:  # the first frame: skip the detector's one-hop lag
                self.ne, self.ne_start = self.ne[-i:], a
                i = 0
            if len(self.ne) - i < FRAME or len(self.clean) < FRAME:
                return
            x = self.ne[i:i + FRAME].astype(np.float32)
            self.ne, self.ne_start = self.ne[i + FRAME:], a + FRAME
            hops = (2 * self.frame, 2 * self.frame + 1)  # the frame's two hops (as tuned: docs/voice-v0.md, voice-aec)
            us = [self._hop_u(h) for h in hops]
            for h in hops:
                self.u.pop(h, None)
            u = max(v[0] for v in us)
            active = any(v[1] for v in us)
            p_ne = float(self.vad.prob(x))
            near = active and ((u >= self.on_db and p_ne >= self.p_on)
                               or (self.p_low is not None and u >= self.low_db and p_ne >= self.p_low))
            self.active = active
            out.append(self.clean[:FRAME])
            self.clean = self.clean[FRAME:]
            gates.append(np.full(FRAME, (1.0 if near else 0.0) if active else np.nan, dtype=np.float32))
            self.log.append((self.frame, active, round(u, 1), round(p_ne, 3), near))
            self.frame += 1


class LevelGate:
    """The OS-cancelled path's gate (no raw mic). ``feed(clean, ref)`` returns the released ``gated`` chunk: while the
    reference's tail is loud, a frame's probability is its own Silero's if that is >= ``p_on`` and the frame is above
    ``floor_db`` and within ``rel_db`` of the reference tail, else 0; outside a reply, NaN (the listener's VAD)."""

    def __init__(self, p_on: float = 0.7, floor_db: float = -50.0, rel_db: float = -25.0, active_db: float = -60.0,
                 latency_s: float = 0.04, decay_db_per_frame: float = 3.2, vad: Any = None) -> None:
        import numpy as np

        self.np = np
        self.p_on, self.floor_db, self.rel_db, self.active_db = p_on, floor_db, rel_db, active_db
        self.lat = max(0, int(round(latency_s * SAMPLE_RATE / FRAME)))
        self.decay = 10 ** (-decay_db_per_frame / 10)
        self.bc, self.br = np.zeros(0, dtype=np.float32), np.zeros(0)
        self.refs: deque = deque([0.0] * (self.lat + 1), maxlen=self.lat + 1)
        self.tail = 0.0
        self.frame = 0
        self.active = False
        if vad is None:
            from .turn_models import SileroVAD

            vad = SileroVAD()
        self.vad = vad
        self.log: deque = deque(maxlen=4000)

    def feed(self, clean: Any, ref: Any) -> Any:
        np = self.np
        self.bc = np.concatenate([self.bc, np.asarray(clean, dtype=np.float32)])
        self.br = np.concatenate([self.br, np.asarray(ref, dtype=np.float64)])
        out, gates = [], []
        while len(self.bc) >= FRAME:
            c = self.bc[:FRAME]
            r = self.br[:FRAME] if len(self.br) >= FRAME else np.concatenate([self.br, np.zeros(FRAME - len(self.br))])
            self.bc, self.br = self.bc[FRAME:], self.br[FRAME:]
            self.refs.append(float(np.mean(r * r)))
            self.tail = max(self.refs[0], self.tail * self.decay)
            e_db = float(10 * np.log10(float(np.mean(c.astype(np.float64) ** 2)) + 1e-12))
            r_db = float(10 * np.log10(self.tail + 1e-12))
            p = float(self.vad.prob(c))
            self.active = r_db > self.active_db
            if self.active:
                v = p if (p >= self.p_on and e_db >= self.floor_db and e_db - r_db >= self.rel_db) else 0.0
            else:
                v = np.nan
            out.append(c)
            gates.append(np.full(FRAME, v, dtype=np.float32))
            self.log.append((self.frame, self.active, round(e_db, 1), round(r_db, 1), round(p, 3)))
            self.frame += 1
        if not out:
            return gated(np.zeros(0, dtype=np.float32), np.zeros(0))
        return gated(np.concatenate(out), np.concatenate(gates))

    def flush(self) -> Any:
        np = self.np
        rest, self.bc, self.br = self.bc, np.zeros(0, dtype=np.float32), np.zeros(0)
        return gated(rest, np.full(len(rest), np.nan))
