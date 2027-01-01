"""``grounder-voice echo-test``: does the agent hear itself on this machine's speakers, and does it hear you over it?

    grounder-voice echo-test [--aec auto|os|webrtc|none] [--tries 3] [--json]

Phase 1 (stay quiet): three short replies play through the speakers while the mic records; any speech onset the
listener would report during them (or just after) is a self-trigger. The target is 0.
Phase 2 (talk over it): a longer reply asks you to talk over it; say anything while it plays. The test reports
whether it caught you (the reply ducks, then pauses, as in a real session) and how long after your voice started.
"Your voice started" is estimated from the microphone (the echo gate's unexplained energy, or the cancelled level),
so the latency is approximate (it's within a frame, 32 ms, on the loopback rig).

It uses the same audio path as a session with spoken replies (speech/duplex.py ``make_duplex``), the same VAD
thresholds and the same echo gate. Nothing is recorded to disk or sent anywhere; the output is plain text (``--json``:
one JSON line at the end, for the app's settings button).
"""
from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .listener import FRAME, SAMPLE_RATE, ListenConfig

QUIET = [
    "This is the echo test. Please stay quiet while I talk.",
    "I'm checking that I don't hear my own voice through your speakers.",
    "One more. The weather in Lisbon is fourteen degrees and sunny.",
]
TALK_OVER = ("Now talk over me. Say anything you like while I'm still speaking, for example, stop, or what time is "
             "it, and I should stop to listen. I'll keep talking for a while so you have time to cut in, and then "
             "I'll tell you how it went. Go ahead whenever you're ready.")


@dataclass
class Try:
    reply_start_s: float
    caught_s: float | None = None  # stream time of the onset the listener would report
    voice_s: float | None = None  # estimated start of the user's voice
    ended: str = ""

    @property
    def latency_ms(self) -> float | None:
        if self.caught_s is None or self.voice_s is None:
            return None
        return round((self.caught_s - self.voice_s) * 1000)


def describe_path(mode: str, platform: str | None = None) -> str:
    """A make_duplex mode ("os (os)", "os (webrtc)", "webrtc (the OS helper failed)", ...) in words."""
    platform = platform or sys.platform
    if mode.startswith("os"):
        if "webrtc" not in mode and "none" not in mode:  # the helper's own canceller ran
            return ("macOS voice processing (Apple's echo canceller)" if platform == "darwin"
                    else "Windows communications capture (the system echo canceller)") + " + the level gate"
        return "the OS capture helper + WebRTC AEC3 + the double-talk gate"
    if mode.startswith("webrtc"):
        return "WebRTC AEC3 + the double-talk gate"
    return "no echo cancelling (use headphones)" if mode.startswith("none") else mode


@dataclass
class Report:
    mode: str = ""
    requested: str = "auto"  # the --aec asked for
    os_failed: str = ""  # why the OS helper (macOS voice processing / Windows capture) didn't start, when it didn't
    info: dict[str, Any] = field(default_factory=dict)
    quiet_replies: int = 0
    self_triggers: list[float] = field(default_factory=list)  # stream seconds of each
    tries: list[Try] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        caught = [t for t in self.tries if t.caught_s is not None]
        lat = [t.latency_ms for t in caught if t.latency_ms is not None]
        return {"mode": self.mode, "app_path": self.app_path(), **({"os_failed": self.os_failed} if self.os_failed else {}),
                **({"helper": self.info} if self.info else {}),
                "quiet_replies": self.quiet_replies, "self_triggers": len(self.self_triggers),
                "talk_over_tries": len(self.tries), "caught": len(caught),
                "latency_ms": lat, "within_300ms": sum(x <= 300 for x in lat)}


    def app_path(self) -> str:
        """The path a session with spoken replies uses (it asks for ``auto``): this test's path when it asked for auto
        too, else a pointer."""
        if self.requested in ("auto", ""):
            return describe_path(self.mode)
        return "run echo-test without --aec to test the app's path (auto: the OS canceller first)"


class EchoTest:
    """The test's schedule and its onset detector, fed the source's chunks (``push``); runs on its own thread."""

    def __init__(self, player: Any, quiet: list[Any], talk: list[Any], vad: Any, gate: Callable[[], Any],
                 out: Callable[[str], None] = print, cfg: ListenConfig | None = None, settle_s: float = 1.0,
                 gap_s: float = 0.6, tail_s: float = 0.6, countdown_s: float = 3.0, try_s: float | None = None,
                 sync: bool = False) -> None:
        import numpy as np

        self.np = np
        self.player, self.quiet, self.talk, self.vad, self.gate_of_source, self.out = player, quiet, talk, vad, gate, out
        self.cfg = cfg or ListenConfig()
        self.settle, self.gap, self.tail, self.countdown = settle_s, gap_s, tail_s, countdown_s
        self.try_s = try_s
        self.q: queue.Queue = queue.Queue()
        self.done = threading.Event()
        self.report = Report(quiet_replies=len(quiet))
        self.sample = 0
        self.buf = np.zeros(0, dtype=np.float32)
        self.gbuf = np.zeros(0, dtype=np.float32)
        self.run = 0
        self.in_speech = False
        self.probs: list[float] = []  # per frame: the listener's probability (after the gate)
        self.phase = "settle"
        self.next_at = settle_s
        self.k = 0
        self.guard_until = 0.0
        self.cur: Try | None = None
        self.stop_at: float | None = None
        self.sync = sync  # process in the source's thread (the loopback rig: the schedule stays in step with it)
        if not sync:
            threading.Thread(target=self._work, name="echo-test", daemon=True).start()

    def push(self, chunk: Any) -> None:
        if self.sync:
            if not self.done.is_set():
                self._process(chunk)
        else:
            self.q.put(chunk)

    def end(self) -> None:
        if self.sync:
            self.done.set()
        else:
            self.q.put(None)

    # ------------------------------------------------------------------ the worker
    def _work(self) -> None:
        try:
            while not self.done.is_set():
                chunk = self.q.get()
                if chunk is None:
                    break
                self._process(chunk)
        finally:
            self.done.set()

    def _process(self, chunk: Any) -> None:
        from .echogate import gate_of

        np = self.np
        g = gate_of(chunk, len(chunk))
        self.buf = np.concatenate([self.buf, np.asarray(chunk, dtype=np.float32)])
        self.gbuf = np.concatenate([self.gbuf, g])
        while len(self.buf) >= FRAME and not self.done.is_set():
            frame, self.buf = self.buf[:FRAME], self.buf[FRAME:]
            gf, self.gbuf = self.gbuf[:FRAME], self.gbuf[FRAME:]
            p = float(self.vad.prob(frame))
            known = gf[~np.isnan(gf)]
            if len(known):
                p = float(known.mean())
            self.probs.append(p)
            self.sample += FRAME
            self._onset(p)
            self._schedule()

    def _onset(self, p: float) -> None:
        t = self.sample / SAMPLE_RATE
        if self.in_speech:  # an utterance is "open" until the VAD falls: one onset per stretch of speech
            self.in_speech = p >= self.cfg.off_threshold
            return
        self.run = self.run + 1 if p >= self.cfg.on_threshold else 0
        if self.run < self.cfg.onset_frames:
            return
        self.run, self.in_speech = 0, True
        onset_t = t - self.cfg.onset_frames * FRAME / SAMPLE_RATE
        if self.phase == "quiet" and (self.player.active or t < self.guard_until):
            self.report.self_triggers.append(round(onset_t, 2))
            self.out(f"    heard something at {onset_t:.2f} s while only the reply played (a self-trigger)")
        elif self.phase == "talk" and self.cur is not None and self.cur.caught_s is None and self.player.active:
            self.cur.caught_s = t
            self.cur.voice_s = self._voice_start(len(self.probs) - 1)
            self.player.duck()  # what a session does on an onset; the player pauses 0.6 s later if you go on
            self.stop_at = t + 1.5
            lat = self.cur.latency_ms
            self.out(f"    caught you: the reply ducked {lat} ms after your voice started" if lat is not None
                     else "    caught you")

    def _voice_start(self, k: int) -> float:
        """Walk back from frame k while the mic shows the user's voice (the gate's unexplained energy, the cancelled
        level, or the VAD): the estimated start of the voice, stream seconds."""
        gate = self.gate_of_source()
        evidence: dict[int, bool] = {}
        log = list(getattr(gate, "log", []) or [])
        for row in log:
            if len(row) == 5 and isinstance(row[4], bool):  # EchoGate: (frame, active, unexplained dB, p_ne, near)
                # both: the near-end VAD alone is high on echo residual, so a late start would read as slow
                evidence[row[0]] = row[2] >= -55.0 and row[3] >= 0.5
            elif len(row) == 5:  # LevelGate: (frame, active, level dB, reference dB, p)
                evidence[row[0]] = row[4] >= 0.3
        j = k
        while j > 0 and evidence.get(j - 1, self.probs[j - 1] >= 0.3):
            j -= 1
        return j * FRAME / SAMPLE_RATE

    def _schedule(self) -> None:
        t = self.sample / SAMPLE_RATE
        p = self.player
        if self.phase == "settle" and t >= self.next_at:
            self.phase = "quiet"
            self.out(f"Phase 1: stay quiet. {len(self.quiet)} short replies play now.")
            self.next_at = t
        if self.phase == "quiet":
            if p.active or t < self.next_at:
                return
            if self.k < len(self.quiet):
                p.play(self.quiet[self.k])
                self.k += 1
                self.guard_until = t + len(self.quiet[self.k - 1]) / SAMPLE_RATE + self.tail
                self.next_at = self.guard_until + self.gap
                return
            if t < self.guard_until:
                return
            n = len(self.report.self_triggers)
            self.out(f"  self-triggers: {n} in {len(self.quiet)} replies" + ("  (ok)" if n == 0 else "  (target: 0)"))
            self.phase, self.k = "talk", 0
            if not self.talk:
                self.done.set()
                return
            self.out(f"Phase 2: talk over the next reply. It starts in {self.countdown:.0f} s; say anything while it"
                     " plays.")
            self.next_at = t + self.countdown
            return
        if self.phase == "talk":
            if self.stop_at is not None and t >= self.stop_at:
                p.stop()
                self.stop_at = None
            if self.cur is not None and self.try_s is not None and p.active and t >= self.cur.reply_start_s + self.try_s:
                p.stop()
            if p.active or t < self.next_at:
                return
            if self.cur is not None:
                if self.cur.caught_s is None:
                    self.out("    not caught: the reply played to the end" if p.state == "done" else "    not caught")
                self.cur = None
                self.next_at = t + self.gap * 2
                return
            if self.k >= len(self.talk):
                self.done.set()
                return
            self.out(f"  try {self.k + 1} of {len(self.talk)}: the reply is playing, talk over it")
            p.play(self.talk[self.k])
            self.cur = Try(round(t, 2))
            self.report.tries.append(self.cur)
            self.k += 1


def run_test(source: Any, player: Any, quiet: list[Any], talk: list[Any], vad: Any, out: Callable[[str], None] = print,
             timeout_s: float = 180.0, **kw: Any) -> Report:
    """Start ``source`` (an AudioSource whose pushes carry the echo gate), run the schedule, stop it, report."""
    test = EchoTest(player, quiet, talk, vad, lambda: getattr(source, "gate", None), out=out, **kw)
    source.start(test.push, test.end)
    try:
        test.done.wait(timeout_s)
    finally:
        player.stop()
        source.stop()
        test.done.set()
    return test.report


def print_report(r: Report, out: Callable[[str], None] = print) -> None:
    s = r.summary()
    out("")
    out("Echo test result")
    if r.os_failed:
        os_name = "macOS voice processing" if sys.platform == "darwin" else "the Windows communications capture"
        out(f"  OS path:        FAILED ({os_name} would not start)")
        out(f"                  {r.os_failed}")
    out(f"  tested path:    {describe_path(r.mode)}  [{s['mode']}]" + (f"  {json.dumps(r.info)}" if r.info else ""))
    out(f"  the app uses:   {s['app_path']}")
    out(f"  self-triggers:  {s['self_triggers']} in {s['quiet_replies']} replies (target 0)"
        + ("" if s["self_triggers"] == 0 else "  <- the agent heard itself"))
    if s["talk_over_tries"]:
        lat = ", ".join(f"{x} ms" for x in s["latency_ms"]) or "-"
        out(f"  talk-over:      caught {s['caught']} of {s['talk_over_tries']} tries; after your voice started: {lat}")
        out(f"                  {s['within_300ms']} of {s['talk_over_tries']} within 300 ms (target: 9 in 10)")
    out("  nothing was recorded or sent anywhere")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="grounder-voice echo-test", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--aec", default="auto", choices=["auto", "os", "webrtc", "none"],
                   help="the echo cancelling to test (auto: what a session with spoken replies uses)")
    p.add_argument("--tries", type=int, default=3, help="talk-over tries (0: phase 1 only)")
    p.add_argument("--device", default=None, help="sounddevice input/output device (webrtc and none only)")
    p.add_argument("--json", action="store_true", help="also print the result as one JSON line at the end")
    args = p.parse_args(argv)

    from . import tts, turn_models
    from .duplex import ReplyPlayer, make_duplex

    print("Echo test: this plays speech through your speakers and listens with your microphone.")
    print("Use your normal speakers at your usual volume (no headphones). Nothing is recorded or sent anywhere.")
    print("Rendering the test replies...", flush=True)
    try:
        quiet = [tts.render(t) for t in QUIET]
        talk = [tts.render(TALK_OVER)] * max(0, args.tries)
    except Exception as exc:
        print(f"no system text-to-speech: {exc}", file=sys.stderr)
        return 2
    player = ReplyPlayer()
    source, mode = make_duplex(player, args.aec, device=args.device, vad=turn_models.SileroVAD(),
                               say=lambda msg: print(f"  ({msg})", flush=True))
    vad = turn_models.SileroVAD()
    secs = 1.0 + sum(len(x) / SAMPLE_RATE + 1.2 for x in quiet) + len(talk) * (len(talk[0]) / SAMPLE_RATE + 5) if talk \
        else 1.0 + sum(len(x) / SAMPLE_RATE + 1.2 for x in quiet)
    t0 = time.time()
    try:
        report = run_test(source, player, quiet, talk, vad, out=lambda s: print(s, flush=True), timeout_s=secs + 30)
    except (RuntimeError, OSError) as exc:
        print(f"could not open the audio devices: {exc}", file=sys.stderr)
        return 2
    report.mode = getattr(source, "mode", mode)
    report.requested = args.aec
    report.os_failed = getattr(source, "failure", "")
    report.info = dict(getattr(getattr(source, "active", source), "ready", {}) or {})
    report.info.pop("ev", None)
    print_report(report)
    if args.json:
        print(json.dumps({**report.summary(), "wall_s": round(time.time() - t0, 1)}))
    s = report.summary()
    ok = s["self_triggers"] == 0 and (not s["talk_over_tries"] or s["caught"] == s["talk_over_tries"])
    return 0 if ok else 1
