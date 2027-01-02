"""Spoken replies you can talk over, on a simulated speaker-to-mic loop (speech/duplex.py). No device is opened:
replies are rendered with ``say`` to buffers, played by our ReplyPlayer into an EchoPath (latency, room reverb, gain,
speaker clipping), mixed with the user's speech and room noise, echo-cancelled, and streamed in real time into the
listener (Silero VAD, Smart Turn, ASR, the turn classifier).

    planner/.venv/bin/python -m tools.voice_ux_echo self|bargein|all [--aec webrtc|webrtc-nogate|none] [--stress]
        [--seed N] [--out FILE] [--no-model]

``webrtc`` is AEC3 plus the double-talk gate (speech/echogate.py), what the app uses; ``webrtc-nogate`` is AEC3
alone (the listener's VAD on its output). ``--stress``: harder rooms than the default set (latency 10-120 ms, echo up
to -3 dB, RT60 up to 0.7 s, speaker drive up to 3, -42 dBFS noise and keyboard clicks at the mic).

* ``self``: 50 replies, nobody else talking. A self-trigger is any speech onset the listener reports while only the
  reply is playing (it would duck the reply); committed turns are counted too.
* ``bargein``: 30 replies with the user cutting in (three voices not used while tuning): backchannels and talk not
  for the agent (the reply must go on), stop / a request / a correction (it must stop), a hold (it must pause).
  Barge-in latency: user speech onset to the listener's onset event (when the reply ducks).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "planner" / "src"))

REPLIES = [
    "It's fourteen degrees in Lisbon right now, sunny, with a light wind from the north.",
    "I opened Notes and made a note that says buy fresh bread.",
    "Done. Dark mode is on.",
    "Your timer for ten minutes is running. I'll let you know when it's up.",
    "Fifty euros is about fifty four dollars and twenty cents at today's rate.",
    "Ephemeral means lasting for a very short time.",
    "I couldn't find a folder called invoices on the desktop. Do you want me to make one?",
    "The Berlin Wall came down on the ninth of November, nineteen eighty nine.",
    "Stopped. I had opened Safari, but I didn't get to the news page.",
    "I turned the volume down to thirty percent.",
    "Which one do you mean: Sound or Sound Effects?",
    "I found three recipes for vegetarian lasagna. The first one takes about an hour.",
    "The Statue of Liberty is about ninety three meters tall, counting the pedestal.",
    "I took a screenshot and saved it to your desktop.",
    "Tomorrow in Oslo it will be cold, around minus four, with some snow in the afternoon.",
    "In Italian, good night is buona notte.",
    "I zipped the band flyers folder. The archive is right next to it.",
    "Your reminder to call the dentist is set for tomorrow at nine.",
    "I moved the old invoice into the archive folder.",
    "I muted the speakers. Say bring the sound back when you want it on again.",
    "Iceland has roughly three hundred and ninety thousand people.",
    "I couldn't read the answer on that page. Do you want me to try another site?",
    "The calculator is open.",
    "I put a sticky note on your screen that says defrost the chicken.",
    "Here's the route from Oakland to Berkeley. It's about twenty minutes by car right now.",
    "Venus gets to about four hundred and sixty degrees Celsius at the surface.",
    "I marked renew the library books as done.",
    "There are two windows called Notes. I picked the one on the left.",
    "Your downloads folder is open. The newest file is a PDF from this morning.",
    "I searched YouTube for chill lofi and started the first video.",
    "OK, I'll wait. Tell me when you want me to go on.",
    "Wi-Fi is off now. You won't be able to browse until you turn it back on.",
    "I made a folder called tax stuff in the one you have open.",
    "Bluetooth is on and your headphones are connected.",
    "That page needs you to sign in, so I stopped there.",
    "I renamed the file to final report version two.",
    "Night shift is on until seven in the morning.",
    "Thirty pounds is a little over six thousand yen.",
    "I opened GitHub in a new tab.",
    "Here are today's top headlines. The first one is about the weather in Europe.",
    "I emptied the trash. Forty two items were removed.",
    "The meeting invite is ready, but I didn't send it. Should I send it now?",
    "I copied the notes file to Documents.",
    "I set an alarm for seven in the morning.",
    "I couldn't find anything called the blue folder. Which folder do you mean?",
    "Brightness is at seventy percent now.",
    "The packing list is open in TextEdit.",
    "I closed all the Safari windows except the one you were using.",
    "Your screen will lock after five minutes of inactivity from now on.",
    "That's all done. Anything else?",
]
AGENT_VOICES = ["Samantha", "Daniel"]
USER_VOICES = ["Shelley (English (UK))", "Rocko (English (US))", "Tara (English (India))"]
# (kind, text, what the reply should do)
BARGE = [
    ("backchannel", "Uh-huh.", "resume"), ("backchannel", "Okay.", "resume"), ("backchannel", "Mm-hmm.", "resume"),
    ("backchannel", "Yeah.", "resume"), ("backchannel", "Right.", "resume"), ("backchannel", "Got it.", "resume"),
    ("backchannel", "I see.", "resume"), ("backchannel", "Sure.", "resume"),
    ("other", "Can you grab the door for me, honey?", "resume"), ("other", "I think it's in the kitchen.", "resume"),
    ("other", "Hold the elevator, I'm coming!", "resume"), ("other", "The pizza guy is here.", "resume"),
    ("stop", "Stop.", "stop"), ("stop", "Okay, that's enough.", "stop"), ("stop", "Never mind.", "stop"),
    ("stop", "Shh, stop talking.", "stop"), ("stop", "Cancel that.", "stop"), ("stop", "Stop, stop.", "stop"),
    ("request", "Open Notes.", "stop"), ("request", "Turn on dark mode.", "stop"),
    ("request", "What's the weather in Porto?", "stop"), ("request", "Take a screenshot.", "stop"),
    ("request", "Mute the sound.", "stop"),
    ("correction", "No, I meant Porto.", "stop"), ("correction", "Actually, Madrid.", "stop"),
    ("correction", "No, open calendar instead.", "stop"), ("correction", "Not that one, the other one.", "stop"),
    ("hold", "Wait.", "pause"), ("hold", "Hang on a second.", "pause"), ("hold", "One sec.", "pause"),
]


def say(text: str, voice: str):
    import numpy as np

    from grounder_planner.speech.audio import read_wav

    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["say", "-v", voice, "-o", f"{d}/a.wav", "--data-format=LEI16@16000", text], check=True)
        x, _ = read_wav(Path(d) / "a.wav")
    x = np.asarray(x, dtype=np.float32)
    nz = np.flatnonzero(np.abs(x) > 10 ** (-45 / 20))
    return x[nz[0]:nz[-1] + 1] if len(nz) else x


def rms_to(x, level_db: float):
    import numpy as np

    r = float(np.sqrt(np.mean(x ** 2))) + 1e-9
    return (x * (10 ** (level_db / 20) / r)).astype(np.float32)


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(len(xs) - 1, int(k) + 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 1)


class Shared:
    def __init__(self, use_model: bool) -> None:
        from grounder_planner.speech import turn_models
        from grounder_planner.speech.asr import make_asr

        sys.path.insert(0, str(REPO))
        from tools.voice_ux_bench import provider_or_none

        self.asr = make_asr()
        self.asr.load()
        if hasattr(self.asr, "set_context") and os.environ.get("VOICE_UX_CONTEXT", "1") == "1":
            from grounder_planner.assistant.listen import vocabulary

            self.asr.set_context(vocabulary("macos"))  # what a --listen session gives the recognizer
        self.vad = turn_models.SileroVAD()
        self.gate_vad = turn_models.SileroVAD()  # the echo gate's own (its state follows the near-end signal)
        self.turn = turn_models.SmartTurn()
        self.provider = provider_or_none(use_model)


OPTS: dict = {"duck_db": -18.0, "pause_after_s": 0.6, "ns": True, "seed": 0, "stress": False, "gate_latency": "auto"}


def clicks(seconds: float, rng: random.Random):
    """Keyboard clicks at the mic: 5 ms noise bursts around -20 dBFS, four a second."""
    import numpy as np

    n = int(seconds * 16000)
    x = np.zeros(n, dtype=np.float32)
    nr = np.random.default_rng(rng.randrange(1 << 30))
    for _ in range(int(seconds * 4)):
        i = rng.randrange(0, max(1, n - 80))
        x[i:i + 80] += (nr.standard_normal(80) * np.exp(-np.arange(80) / 20) * 10 ** (-20 / 20)).astype(np.float32)
    return x


async def run_case(sh: Shared, aec_name: str, reply, user: list, seconds: float, case: int, reply_at: float = 0.5,
                   text: str = ""):
    from grounder_planner.assistant.turns import TurnClassifier, complete_request
    from grounder_planner.speech.duplex import EchoPath, LoopbackRig, ReplyController, ReplyPlayer, make_aec
    from grounder_planner.speech.listener import ListenConfig, Listener

    from grounder_planner.speech.duplex import make_gate

    rng = random.Random(case + 7919 * OPTS["seed"])
    noise_db = -55.0
    if OPTS["stress"]:
        path = EchoPath(latency_s=rng.choice([0.01, 0.03, 0.06, 0.09, 0.12]), gain_db=rng.choice([-3.0, -6.0, -9.0, -15.0]),
                        rt60_s=rng.choice([0.35, 0.5, 0.7]), drive=rng.choice([1.0, 2.0, 3.0]), seed=case)
        noise_db = -42.0
        user = list(user) + [(0.0, clicks(seconds, rng))]
    else:
        path = EchoPath(latency_s=rng.choice([0.02, 0.04, 0.06]), gain_db=rng.choice([-6.0, -12.0, -18.0]),
                        rt60_s=rng.choice([0.2, 0.35, 0.5]), drive=2.0, seed=case)
    player = ReplyPlayer(duck_db=OPTS["duck_db"], pause_after_s=OPTS["pause_after_s"])
    base = aec_name.split("-")[0]
    aec = make_aec(base) if base != "webrtc" else \
        make_aec("webrtc", delay_ms=int(path.latency_s * 1000), noise_suppression=OPTS["ns"])
    gate = None
    if aec_name == "webrtc":
        sh.gate_vad.reset()
        if OPTS["gate_latency"] == "hint":  # the rig's true latency, as AEC3's delay hint gets
            gate = make_gate(aec, path.latency_s, vad=sh.gate_vad)
        else:  # what a device gets (speech/duplex.py make_duplex): unknown, estimated from the audio
            from grounder_planner.speech.echogate import EchoGate

            gate = EchoGate(None, vad=sh.gate_vad, adapt=True)
    clf = TurnClassifier(sh.provider, "macos")
    clf.replying = lambda: player.active
    clf.spoken = player.recent_text
    sh.vad.reset()
    lis = Listener(sh.asr, vad=sh.vad, turn=sh.turn, classify=clf.classify, config=ListenConfig(partials=False),
                   text_complete=complete_request)
    ctl = ReplyController(player, lis)
    # the reply answers a request that just finished: corrections merge into it (the listener's follow-up window)
    lis.last_request, lis.engaged_until = "what's the weather in Lisbon", time.perf_counter() + 3600
    rig = LoopbackRig(player, aec, path, seconds, user=user, seed=case, noise_db=noise_db, gate=gate)
    rig.at(reply_at, lambda: player.play(reply, text))
    await lis.start(rig)
    await lis.wait_stopped()
    while lis.pending_classify:
        await asyncio.sleep(0.01)
    return lis, rig, player, ctl, path


async def run_self(sh: Shared, aec_name: str, replies: list) -> dict:
    rows = []
    for i, (text, voice, x) in enumerate(replies):
        secs = 0.5 + len(x) / 16000 + 1.5
        lis, rig, player, ctl, path = await run_case(sh, aec_name, x, [], secs, i, text=text)
        onsets = [e for e in lis.history if e.kind == "speech_started"]
        commits = [e for e in lis.history if e.kind == "turn_committed"]
        directed = [e for e in lis.history if e.kind in ("request", "answer", "interrupt")]
        rows.append({"i": i, "voice": voice, "text": text, "echo_db": path.gain_db, "rt60": path.rt60_s,
                     "latency_ms": int(path.latency_s * 1000), "onsets": len(onsets), "commits": len(commits),
                     "heard": [e.text for e in commits], "directed": len(directed),
                     "reply_end": [ev for _, ev, _ in player.log][-1:], "aec_cpu_s": round(getattr(rig.aec, "cpu_s", 0.0), 3),
                     "audio_s": round(secs, 2)})
        print(json.dumps(rows[-1]), flush=True)
    audio = sum(r["audio_s"] for r in rows)
    return {"set": "self", "aec": aec_name, "replies": len(rows), "self_triggers": sum(r["onsets"] > 0 for r in rows),
            "onsets": sum(r["onsets"] for r in rows), "commits": sum(r["commits"] for r in rows),
            "directed": sum(r["directed"] for r in rows), "replies_finished": sum(r["reply_end"] == ["end"] for r in rows),
            "aec_cpu_s_per_audio_s": round(sum(r["aec_cpu_s"] for r in rows) / audio, 4), "rows": rows}


async def run_barge(sh: Shared, aec_name: str, replies: list) -> dict:
    rows = []
    rng = random.Random(99 + OPTS["seed"])
    for i, (kind, utt, want) in enumerate(BARGE):
        text, voice, x = replies[(i * 7) % len(replies)]
        while len(x) < 16000 * 3.0:  # long enough to cut into
            text, voice, x = replies[(rng.randrange(len(replies)))]
        uv = USER_VOICES[i % len(USER_VOICES)]
        u = rms_to(say(utt, uv), -24.0)
        reply_at = 0.5
        t_u = round(reply_at + rng.uniform(0.8, len(x) / 16000 - 1.2), 2)
        secs = reply_at + len(x) / 16000 + 3.5
        lis, rig, player, ctl, path = await run_case(sh, aec_name, x, [(t_u, u)], secs, 1000 + i, reply_at, text)
        on_user = [e for e in lis.history if e.kind == "speech_started" and e.audio_t >= t_u - 0.3]
        before = [e for e in lis.history if e.kind == "speech_started" and e.audio_t < t_u - 0.3]
        detect = round((on_user[0].t - (rig.t0 + t_u)) * 1000, 1) if on_user else None
        duck = next((t for t, ev, _ in player.log if ev == "duck"), None)
        evs = [ev for _, ev, _ in player.log]
        got = "stop" if "stop" in evs else ("pause" if player.state == "paused" else ("resume" if "end" in evs else player.state))
        commits = [e for e in lis.history if e.kind == "turn_committed"]
        routed = [(e.kind, e.data.get("reason"), e.text) for e in lis.history if e.kind in ("request", "answer", "ignored", "interrupt")]
        t_end = t_u + len(u) / 16000
        stop_at = next((t for t, ev, _ in player.log if ev in ("stop", "pause")), None)
        rows.append({"i": i, "kind": kind, "utt": utt, "user_voice": uv, "agent_voice": voice, "echo_db": path.gain_db,
                     "rt60": path.rt60_s, "latency_ms": int(path.latency_s * 1000), "want": want, "got": got,
                     "ok": got == want, "detect_ms": detect, "duck_ms": round((duck - (rig.t0 + t_u)) * 1000, 1) if duck else None,
                     "stop_after_speech_end_ms": round((stop_at - (rig.t0 + t_end)) * 1000, 1) if stop_at else None,
                     "self_onsets_before": len(before), "heard": [e.text for e in commits], "routed": routed, "player": evs})
        print(json.dumps(rows[-1]), flush=True)
    det = [r["detect_ms"] for r in rows if r["detect_ms"] is not None]
    by: dict[str, list[int]] = {}
    for r in rows:
        by.setdefault(r["kind"], [0, 0])
        by[r["kind"]][0] += r["ok"]
        by[r["kind"]][1] += 1
    stops = [r["stop_after_speech_end_ms"] for r in rows if r["want"] in ("stop", "pause") and r["stop_after_speech_end_ms"] is not None]
    return {"set": "bargein", "aec": aec_name, "cases": len(rows), "detected": len(det), "correct": sum(r["ok"] for r in rows),
            "by_kind": by, "detect_p50_ms": pct(det, 0.5), "detect_p90_ms": pct(det, 0.9), "detect_max_ms": max(det) if det else None,
            "within_300": sum(d <= 300 for d in det), "stop_after_speech_end_p50_ms": pct(stops, 0.5),
            "self_onsets_before_user": sum(r["self_onsets_before"] for r in rows), "rows": rows}


async def amain(args) -> dict:
    OPTS.update(duck_db=args.duck_db, pause_after_s=args.pause_after, ns=not args.no_ns, seed=args.seed, stress=args.stress,
                gate_latency=args.gate_latency)
    sh = Shared(not args.no_model)
    print("rendering replies...", flush=True)
    replies = [(t, AGENT_VOICES[i % 2], say(t, AGENT_VOICES[i % 2])) for i, t in enumerate(REPLIES)]
    replies = [(t, v, rms_to(x, -18.0)) for t, v, x in replies]
    out: dict = {"asr": sh.asr.name, "model": sh.provider is not None, "opts": dict(OPTS)}
    for s in (["self", "bargein"] if args.set == "all" else args.set.split(",")):
        for aec in args.aec.split(","):
            key = f"{s}-{aec}"
            out[key] = await (run_self if s == "self" else run_barge)(sh, aec, replies)
            print(json.dumps({k: v for k, v in out[key].items() if k != "rows"}), flush=True)
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("set", help="self | bargein | all (comma list ok)")
    p.add_argument("--aec", default="webrtc", help="webrtc | webrtc-nogate | none (comma list ok)")
    p.add_argument("--stress", action="store_true", help="harder rooms, louder echo, noise and keyboard clicks")
    p.add_argument("--gate-latency", choices=("auto", "hint"), default="auto",
                   help="the echo gate's output latency: estimated from the audio, as on a device (auto), or the rig's")
    p.add_argument("--out", default="")
    p.add_argument("--no-model", action="store_true")
    p.add_argument("--duck-db", type=float, default=-18.0)
    p.add_argument("--pause-after", type=float, default=0.6)
    p.add_argument("--no-ns", action="store_true", help="WebRTC noise suppression off")
    p.add_argument("--seed", type=int, default=0, help="echo paths, barge-in times and reply picks")
    args = p.parse_args(argv)
    t = time.time()
    res = asyncio.run(amain(args))
    res["wall_s"] = round(time.time() - t, 1)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(res, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
