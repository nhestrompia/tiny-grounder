"""voice-ux v2: spoken replies you can talk over (player, controller, echo path, loopback rig). No device, no model."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")

from grounder_planner.assistant import turns  # noqa: E402
from grounder_planner.speech import duplex as D  # noqa: E402
from grounder_planner.speech import listener as L  # noqa: E402

SR = 16000


def test_player_plays_ducks_pauses_resumes_and_ends():
    p = D.ReplyPlayer(duck_db=-20.0, pause_after_s=0.05, rewind_s=0.01, ramp_s=0.001)
    x = np.ones(SR, dtype=np.float32) * 0.5
    p.play(x)
    assert p.active and np.allclose(p.next(160), 0.5)
    p.duck()
    y = p.next(160)
    assert p.state == "ducked" and y[-1] == pytest.approx(0.05, rel=1e-3)
    for _ in range(5):
        p.next(160)
    assert p.state == "paused" and not p.next(160).any()
    pos = p.pos
    p.resume()
    assert p.state == "playing" and p.pos == pos - 160
    while p.active:
        p.next(1600)
    assert p.state == "done" and p.done.is_set()
    assert [e for _, e, _ in p.log] == ["play", "duck", "pause", "resume", "end"]


def test_player_stop_and_idle_silence():
    p = D.ReplyPlayer()
    assert not p.next(160).any() and not p.active
    p.play(np.ones(SR, dtype=np.float32))
    p.stop()
    assert p.state == "stopped" and not p.next(160).any() and p.done.is_set()


class Lis:
    def __init__(self):
        self.fns = []

    def on_event(self, fn):
        self.fns.append(fn)

    def emit(self, ev_kind, /, **data):
        for f in self.fns:
            f(SimpleNamespace(kind=ev_kind, data=data))


@pytest.mark.parametrize("kind,data,want", [
    ("request", {}, "stopped"),
    ("interrupt", {"kind": "stop"}, "stopped"),
    ("interrupt", {"kind": "correction"}, "stopped"),
    ("interrupt", {"kind": "hold"}, "paused"),
    ("interrupt", {"kind": "other"}, "playing"),
    ("ignored", {"reason": "stop with nothing running"}, "stopped"),
    ("ignored", {"reason": "hold words"}, "paused"),
    ("ignored", {"reason": "backchannel"}, "playing"),
    ("ignored", {"reason": "too short"}, "playing"),
])
def test_controller(kind, data, want):
    p, lis = D.ReplyPlayer(), Lis()
    D.ReplyController(p, lis)
    p.play(np.ones(SR, dtype=np.float32))
    lis.emit("speech_started")
    assert p.state == "ducked"
    lis.emit(kind, **data)
    assert p.state == want


def test_backchannels_and_resume_words_during_a_reply():
    c = turns.TurnClassifier(None)
    c.replying = lambda: True
    for t in ("Uh-huh.", "Mm-hmm.", "OK.", "Yeah, right.", "Got it.", "I see."):
        assert c.classify(t, False).reason == "backchannel", t
    assert c.classify("Go on.", False).reason == "resume words"
    assert c.classify("Wait.", False).reason.startswith("hold")
    assert c.classify("Stop.", False).kind == "stop"
    assert c.classify("Open Notes.", False).kind == "request"
    c.replying = lambda: False
    assert c.classify("Go on.", False).reason != "resume words"


def test_stacked_correction_markers_merge_cleanly():
    c = turns.TurnClassifier(None)
    assert c.classify("No, I meant Porto.", True).text == "Porto"
    assert c.classify("No, I meant Porto.", False, request="what's the weather in Lisbon").text == "what's the weather in Porto"


def test_echo_path_delays_and_scales():
    path = D.EchoPath(latency_s=0.02, gain_db=-6.0, rt60_s=0.05, drive=0.0, seed=1)
    x = np.zeros(SR // 10, dtype=np.float32)
    x[0] = 1.0
    y = np.concatenate([path.process(x[i:i + 160]) for i in range(0, len(x), 160)])
    first = int(np.flatnonzero(np.abs(y) > 1e-3)[0])
    assert first == int(0.02 * SR) + int(0.003 * SR)  # output latency + the direct path
    assert 0.1 < float(np.sqrt((y ** 2).sum())) < 1.0  # about -6 dB of the impulse's energy


class LoudVAD:
    def reset(self): ...

    def prob(self, frame):
        return 0.9 if float(np.abs(frame).mean()) > 0.02 else 0.02


class Turn:
    THRESHOLD = 0.5

    def predict(self, audio):
        from grounder_planner.speech.turn_models import TurnVerdict

        return TurnVerdict(True, 0.9)


class ASR:
    name = "x"

    def load(self): ...

    def transcribe(self, audio):
        return "Stop."


class CancelAll:
    """An ideal canceller: removes exactly what the echo path added (the rig's mic minus the user and noise)."""

    name = "ideal"

    def __init__(self, rig_ref):
        self.rig = rig_ref

    def process(self, mic, ref):
        return mic - self.rig.last_echo


def run_rig(aec_kind: str, user=None, seconds=3.0):
    async def go():
        p = D.ReplyPlayer(pause_after_s=0.3)
        path = D.EchoPath(latency_s=0.02, gain_db=-6.0, rt60_s=0.1, drive=0.0)
        orig = path.process

        holder = SimpleNamespace(last_echo=np.zeros(160, dtype=np.float32))

        def proc(x):
            holder.last_echo = orig(x)
            return holder.last_echo

        path.process = proc
        aec = D.NoAEC() if aec_kind == "none" else CancelAll(holder)
        c = turns.TurnClassifier(None)
        c.replying = lambda: p.active
        lis = L.Listener(ASR(), vad=LoudVAD(), turn=Turn(), classify=c.classify, config=L.ListenConfig(partials=False))
        D.ReplyController(p, lis)
        rig = D.LoopbackRig(p, aec, path, seconds, user=user, noise_db=-80.0, realtime=False)
        rig.at(0.2, lambda: p.play((np.sign(np.sin(np.arange(int(1.5 * SR)))) * 0.3).astype(np.float32)))
        await lis.start(rig)
        await lis.wait_stopped()
        return lis, p

    return asyncio.run(go())


def test_rig_without_a_canceller_hears_the_reply_and_with_one_does_not():
    lis, p = run_rig("none")
    assert any(e.kind == "speech_started" for e in lis.history)  # the reply's own echo
    lis, p = run_rig("ideal")
    assert not any(e.kind == "speech_started" for e in lis.history) and [e for _, e, _ in p.log][-1] == "end"


def test_rig_barge_in_stops_the_reply():
    user = [(0.8, (np.sign(np.sin(np.arange(int(0.5 * SR)) * 0.7)) * 0.2).astype(np.float32))]
    lis, p = run_rig("ideal", user=user)
    onset = next(e for e in lis.history if e.kind == "speech_started")
    assert onset.audio_t == pytest.approx(0.8, abs=0.07)  # the onset event carries its stream time
    assert [e for _, e, _ in p.log][:2] == ["play", "duck"] and p.state == "stopped"


def test_make_aec():
    assert D.make_aec("none").name == "none" and D.make_aec("os").name == "none"
    with pytest.raises(ValueError):
        D.make_aec("magic")


def test_webrtc_aec_cancels_a_simulated_echo():
    pytest.importorskip("livekit.rtc")
    rng = np.random.default_rng(0)
    ref = (np.sin(2 * np.pi * 300 * np.arange(SR * 2) / SR) * 0.3 * (rng.random(SR * 2) > 0.2)).astype(np.float32)
    path = D.EchoPath(latency_s=0.03, gain_db=-12.0, rt60_s=0.2, seed=2)
    aec = D.make_aec("webrtc", delay_ms=30)
    mic = np.concatenate([path.process(ref[i:i + 160]) for i in range(0, len(ref), 160)])
    out = np.concatenate([aec.process(mic[i:i + 160], ref[i:i + 160]) for i in range(0, len(ref), 160)])
    tail = slice(SR // 2, None)  # after the first half second
    erle = 10 * np.log10((mic[tail] ** 2).mean() / max(1e-12, (out[tail] ** 2).mean()))
    assert erle > 15.0, erle


def test_recognizer_vocabulary_per_platform():
    from grounder_planner.assistant.listen import vocabulary

    mac, win = vocabulary("macos"), vocabulary("windows")
    assert {"Notes", "Calendar", "Safari", "YouTube", "Documents"} <= set(mac) and "Notepad" not in mac
    assert {"Notepad", "Microsoft Edge", "File Explorer"} <= set(win) and "Safari" not in win
    assert len(mac) <= 64 and len(set(mac)) == len(mac)


def test_words_never_end_a_turn_on_an_unknown_app():
    for t in ("Open boatsand.", "Open the camera durant...", "Open Safari Ann..."):
        assert not turns.complete_request(t), t
    for t in ("Open Safari.", "Open Notes.", "Open the calculator.", "Open YouTube.", "Open my Downloads folder."):
        assert turns.complete_request(t), t


def test_model_requests_must_name_an_action():
    ok = ["Bookmark this page.", "Set an alarm for 7 in the morning.", "Could you open the Music app?",
          "Can you play some jazz please", "I want to listen to music", "What time is it in Tokyo?",
          "Hey, can you check the weather in Paris", "Remind me to call mom", "Let's check the news"]
    no = ["Can you hear about the new restaurant that opened by the river?", "Did you hear about the new restaurant?",
          "Can you believe this weather?", "Could you imagine living there?", "Can you hear me?",
          "You should open a window when it gets hot."]
    assert [t for t in ok if not turns.names_an_action(t)] == []
    assert [t for t in no if turns.names_an_action(t)] == []


def test_model_request_about_hearing_is_not_work():
    class Model:
        def chat(self, msgs, tools, **kw):
            return SimpleNamespace(content='{"kind": "request", "words": ""}')

    c = turns.TurnClassifier(Model(), "macos")
    v = c.classify("Can you hear about the new restaurant that opened by the river?", acting=False)
    assert v.kind == "other" and "names nothing" in v.reason
    assert c.classify("Bookmark this page.", acting=False).kind == "request"


def test_hold_takes_one_and_the():
    c = turns.TurnClassifier(None, "macos")
    for t in ("Hang on one second.", "Hang on the second.", "Wait one minute.", "Hold on one sec."):
        assert c.classify(t, acting=True).kind == "hold", t


def test_yes_to_a_spoken_question_is_an_answer_not_a_backchannel():
    c = turns.TurnClassifier(None, "macos")
    c.replying = lambda: True
    v = c.classify("Yes.", acting=False, ask_open=True)
    assert v.kind == "answer", v
    assert c.classify("Yes.", acting=False, ask_open=False).reason == "backchannel"


def test_vpio_source_drains_the_helpers_stderr(tmp_path):
    import sys
    import threading

    helper = tmp_path / "fake-vpio"
    helper.write_text(f"""#!{sys.executable}
import sys
sys.stderr.write('{{"ev": "ready"}}\\n'); sys.stderr.flush()
for i in range(4000):  # ~200 KB: more than a pipe holds
    sys.stderr.write("notice %05d " % i + "x" * 40 + "\\n")
sys.stderr.flush()
sys.stdout.buffer.write(b"\\x00\\x01" * 512); sys.stdout.flush()
""")
    helper.chmod(0o755)
    got, done = [], threading.Event()
    src = D.VPIOSource(SimpleNamespace(next=lambda n: np.zeros(n, dtype=np.float32)), helper=str(helper))
    src.start(got.append, done.set)
    assert done.wait(10), "the helper blocked on a full stderr pipe"
    src.stop()
    assert sum(len(x) for x in got) == 512 and src.log and src.log[-1].startswith("notice 03999")
