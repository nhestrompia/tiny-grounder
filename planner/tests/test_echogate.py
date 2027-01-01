"""The double-talk gate (speech/echogate.py), the audio layer around it (speech/duplex.py) and the echo test
(speech/echotest.py), on synthetic audio: modulated noise stands in for speech, an energy VAD for Silero."""
from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")

from grounder_planner.assistant import turns  # noqa: E402
from grounder_planner.speech import duplex as D  # noqa: E402
from grounder_planner.speech import echogate as G  # noqa: E402
from grounder_planner.speech import listener as L  # noqa: E402

SR = 16000


class EnergyVAD:
    """prob = 1 above ``db`` dBFS (the frame's RMS), else 0."""

    def __init__(self, db: float = -50.0) -> None:
        self.th = 10 ** (db / 20)

    def reset(self) -> None: ...

    def prob(self, frame) -> float:
        return 1.0 if float(np.sqrt(np.mean(np.square(frame)))) > self.th else 0.0


def speechlike(seconds: float, level_db: float, seed: int = 0, rate_hz: float = 4.0):
    """Noise with a syllable-rate envelope (never fully silent inside), at ``level_db`` dBFS RMS."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    env = 0.6 + 0.4 * np.sin(2 * np.pi * rate_hz * t + seed)
    x = rng.standard_normal(n) * env
    return (x / np.sqrt(np.mean(x ** 2)) * 10 ** (level_db / 20)).astype(np.float32)


def run_gate(mic, ref, clean=None, gate=None, tick=160):
    gate = gate or G.EchoGate(0.03, vad=EnergyVAD())
    clean = mic if clean is None else clean
    chunks = [gate.feed(mic[i:i + tick], ref[i:i + tick], clean[i:i + tick]) for i in range(0, len(mic), tick)]
    chunks.append(gate.flush())
    audio = np.concatenate([np.asarray(c) for c in chunks])
    g = np.concatenate([c.gate for c in chunks])
    return gate, audio, g


def echo_of(ref, **kw):
    path = D.EchoPath(**{"latency_s": 0.03, "gain_db": -12.0, "rt60_s": 0.3, "drive": 2.0, "seed": 1, **kw})
    return np.concatenate([path.process(ref[i:i + 160]) for i in range(0, len(ref), 160)])


def frames_near(g):
    """Per 512-sample frame: None (no reply), True (the user), False (echo)."""
    out = []
    for k in range(len(g) // 512):
        v = g[k * 512]
        out.append(None if np.isnan(v) else bool(v >= 0.5))
    return out


# ------------------------------------------------------------------------------------------ gated chunks

def test_gated_chunks_carry_per_sample_probabilities_and_slices_drop_them():
    x = G.gated(np.zeros(4), [1, 0, np.nan, 1])
    assert isinstance(x, np.ndarray) and x.gate.tolist()[:2] == [1.0, 0.0] and np.isnan(x.gate[2])
    assert x[:2].gate is None and np.asarray(x).sum() == 0
    assert np.isnan(G.gate_of(np.zeros(3), 3)).all() and G.gate_of(x, 4) is x.gate
    assert np.isnan(G.gate_of(x, 5)).all()  # a length mismatch never misaligns: no gate


def test_the_gate_releases_every_sample_in_order_and_whole_frames_while_deciding():
    rng = np.random.default_rng(3)
    mic = rng.standard_normal(SR).astype(np.float32) * 0.01
    gate, audio, g = run_gate(mic, np.zeros(SR, dtype=np.float32), tick=97)
    assert np.array_equal(audio, mic) and len(g) == len(mic)
    assert np.isnan(g).all()  # no reference: the listener's VAD decides everything


def test_echo_alone_is_never_the_user_and_the_user_over_it_is():
    ref = speechlike(3.0, -18.0, seed=1)
    echo = echo_of(ref)
    user = np.zeros_like(ref)
    user[int(1.5 * SR):int(2.3 * SR)] = speechlike(0.8, -26.0, seed=7)
    residual = echo * 0.003  # an ideal canceller's output: what the coupling is learned against
    _, _, g = run_gate(echo, ref, clean=residual)
    near = frames_near(g)
    assert None not in near[5:80] and not any(near)  # the reply is on throughout and never counted as the user
    _, _, g2 = run_gate(echo + user, ref, clean=residual + user)
    near2 = frames_near(g2)
    onset = next(k for k in range(1, len(near2)) if near2[k] and near2[k - 1])
    assert 1.5 <= onset * 512 / SR <= 1.5 + 0.1  # caught within two frames of the voice starting


def test_the_echo_tail_after_the_reply_stays_gated():
    ref = np.concatenate([speechlike(1.5, -18.0, seed=2), np.zeros(SR, dtype=np.float32)])
    _, _, g = run_gate(echo_of(ref, rt60_s=0.6), ref)
    near = frames_near(g)
    tail = near[int(1.5 * SR / 512):int(1.9 * SR / 512)]
    assert tail and all(v is False for v in tail)  # the reverb tail: still the reply's, not the user
    assert near[-1] is None  # well after it: back to the listener's VAD


def test_clicks_over_the_echo_are_not_the_user():
    ref = speechlike(3.0, -18.0, seed=4)
    echo = echo_of(ref)
    clicks = np.zeros_like(ref)
    rng = np.random.default_rng(5)
    for i in range(int(0.6 * SR), int(2.8 * SR), int(0.12 * SR)):  # fast typing: a click every 120 ms
        clicks[i:i + 80] = rng.standard_normal(80) * np.exp(-np.arange(80) / 20) * 0.1
    quiet = echo * 0.003  # a canceller's output: the echo mostly gone, the clicks not
    gate, _, g = run_gate(echo + clicks, ref, clean=quiet + clicks)
    near = frames_near(g)
    assert not any(near[k] and near[k - 1] for k in range(1, len(near))) and gate.det.clicks > 0


def test_the_latency_estimate_finds_the_speaker_delay():
    ref = speechlike(4.0, -18.0, seed=6)
    echo = echo_of(ref, latency_s=0.09, rt60_s=0.25)
    gate = G.EchoGate(None, vad=EnergyVAD(), adapt=True)
    run_gate(echo, ref, gate=gate)
    est = gate.det.lat_est
    assert est is not None and abs(est - 0.093 * SR / 256) <= 2
    assert gate.det.hi - gate.det.lo == 3


def test_moving_the_latency_window_keeps_the_echo_prediction_continuous():
    ref = speechlike(1.0, -18.0, seed=15)
    det = G.NearEndDetector(None, adapt=True)
    for i in range(0, len(ref) - 255, 256):
        det.step(np.zeros(256), ref[i:i + 256].astype(float), np.zeros(256))
    hist = list(det.hist)
    last = len(hist) - 1

    def pred(lo, hi):
        return det.g * np.max(hist[last - hi:last - lo + 1], axis=0)

    before = pred(det.lo, det.hi)
    unscaled = pred(5, 7)
    det._window(5, 7)
    after = pred(det.lo, det.hi)
    # no sudden under-prediction (up to the 10 dB cap), and never lower than without the scaling
    assert (det.lo, det.hi) == (5, 7) and np.all(after >= np.minimum(before, unscaled * 10) * 0.999)
    assert np.all(after >= unscaled * 0.999) and np.any(after > unscaled * 1.01)


def test_level_gate_vetoes_quiet_residual_and_passes_the_user_while_the_reply_plays():
    lg = G.LevelGate(vad=EnergyVAD(-60.0))
    ref = speechlike(1.0, -18.0, seed=8)
    residual = speechlike(1.0, -58.0, seed=9)  # what an OS canceller leaves: quiet, speech-like
    out = lg.feed(residual, ref)
    assert (out.gate[512 * 3:] == 0).all()
    user = speechlike(1.0, -30.0, seed=10)
    out = lg.feed(user, ref)
    assert (out.gate[512 * 3:] == 1).all()
    out = lg.feed(user, np.zeros_like(ref))
    assert np.isnan(out.gate[-512:]).all()  # the reply (and its tail) is over


# ------------------------------------------------------------------------------------------ the listener

class ChunkSource(L.AudioSource):
    realtime = False

    def __init__(self, chunks):
        self.chunks = chunks

    def start(self, push, done):
        for c in self.chunks:
            push(c)
        done()

    def stop(self): ...


class ASR:
    name = "fake"

    def load(self): ...

    def transcribe(self, audio):
        return ""


class Turn:
    def predict(self, audio):
        return SimpleNamespace(complete=True, prob=0.9)


def listen(chunks):
    lis = L.Listener(ASR(), vad=EnergyVAD(-40.0), turn=Turn(), config=L.ListenConfig(partials=False, stream=False))

    async def go():
        await lis.start(ChunkSource(chunks))
        await lis.wait_stopped()

    asyncio.run(go())
    return [e for e in lis.history if e.kind == "speech_started"]


def test_the_listener_takes_the_gates_decision_over_its_vad():
    loud = np.full(512 * 20, 0.1, dtype=np.float32)
    assert listen([loud])  # its own VAD: speech
    assert not listen([G.gated(loud, np.zeros(len(loud)))])  # the gate says echo: nothing
    quiet = np.zeros(512 * 20, dtype=np.float32)
    g = np.zeros(len(quiet))
    g[512 * 6:512 * 12] = 1.0
    ons = listen([G.gated(quiet[:1000], g[:1000]), G.gated(quiet[1000:], g[1000:])])  # split across chunks
    assert len(ons) == 1 and ons[0].audio_t == pytest.approx(6 * 512 / SR, abs=1e-6)


def test_the_listener_mixes_gated_and_plain_chunks():
    g = G.gated(np.zeros(512 * 4, dtype=np.float32), np.ones(512 * 4))
    assert listen([g, np.zeros(512 * 8, dtype=np.float32)])  # the daemon's plain silence after a gated feed


# ------------------------------------------------------------------------------------------ own-voice transcripts

def test_is_echo_catches_our_own_reply_and_not_the_user():
    spoken = "It's fourteen degrees in Lisbon right now, sunny, with a light wind from the north."
    assert turns.is_echo("sunny with the light wind from the north", spoken)
    assert turns.is_echo("fourteen degrees in Lisbon right now", spoken)
    assert not turns.is_echo("stop", spoken) and not turns.is_echo("what's the weather in Porto", spoken)
    assert not turns.is_echo("open notes", "I opened Notes and made a note") and not turns.is_echo("a b c", "")


def test_the_classifier_ignores_our_own_words_while_and_just_after_we_speak():
    c = turns.TurnClassifier(None)
    p = D.ReplyPlayer(clock=lambda: clock[0])
    clock = [0.0]
    c.spoken = p.recent_text
    p.play(np.zeros(SR, dtype=np.float32), "I turned the volume down to thirty percent.")
    v = c.classify("turned the volume down to thirty percent", acting=False)
    assert v.kind == "other" and v.reason == "echo of our reply"
    p.stop()
    clock[0] = 1.0
    assert c.classify("the volume down to thirty percent", acting=False).reason == "echo of our reply"
    clock[0] = 5.0
    assert c.classify("turn the volume down to thirty percent", acting=False).reason != "echo of our reply"


# ------------------------------------------------------------------------------------------ the audio layer

def fake_helper(tmp_path, ready: str, name="fake-helper", diag: tuple[str, ...] = ()):
    h = tmp_path / name
    lines = "".join(x + "\n" for x in (*diag, ready))
    h.write_text(f"""#!{sys.executable}
import sys
sys.stderr.write({lines!r}); sys.stderr.flush()
sys.stdout.buffer.write(b"\\x00\\x00" * 1600); sys.stdout.flush()
""")
    h.chmod(0o755)
    return h


def test_make_duplex_prefers_the_os_helper_and_falls_back_when_it_fails(tmp_path, monkeypatch):
    bad = fake_helper(tmp_path, '{"ev": "error", "msg": "no microphone permission"}')
    helper = D.VPIOSource if sys.platform == "darwin" else D.WasapiSource
    monkeypatch.setattr(helper, "HELPER", bad)
    monkeypatch.setattr(helper, "available", classmethod(lambda cls: True))
    monkeypatch.setattr(sys, "platform", "darwin" if helper is D.VPIOSource else "win32")
    notes = []
    src, mode = D.make_duplex(D.ReplyPlayer(), "auto", vad=EnergyVAD(), say=notes.append)
    assert mode == "os" and isinstance(src, D.OSFirst)
    started = []
    monkeypatch.setattr(D.DeviceDuplex, "start", lambda self, push, done: started.append(self))
    src.start(lambda x: None, lambda: None)
    assert started and src.active is started[0] and "no microphone permission" in notes[-1]
    assert src.mode.startswith("webrtc")


# what vpio-helper printed on a Mac whose default output is a USB interface (the real -10875 case)
VPIO_DEVICES = ('{"ev":"diag","step":"devices","same_device":false,'
                '"input_device":{"id":92,"name":"MacBook Pro Microphone","rate":48000,"channels":1,"transport":"bltn"},'
                '"output_device":{"id":97,"name":"Steinberg UR12","rate":48000,"channels":2,"transport":"usb "}}')
VPIO_GRAPHS = tuple('{"ev":"diag","step":"graph","graph":"%s","ok":false,"failed_step":"start","code":-10875,'
                    '"domain":"com.apple.coreaudio.avfaudio","msg":"The operation couldn\'t be completed."}' % g
                    for g in ("mono", "implicit"))


def test_a_helper_failure_carries_its_diagnosis_into_the_fallback_note(tmp_path, monkeypatch):
    bad = fake_helper(tmp_path, '{"ev":"error","msg":"engine start: every voice-processing graph failed"}',
                      diag=(VPIO_DEVICES, *VPIO_GRAPHS))
    monkeypatch.setattr(D.VPIOSource, "HELPER", bad)
    monkeypatch.setattr(D.VPIOSource, "available", classmethod(lambda cls: True))
    monkeypatch.setattr(sys, "platform", "darwin")
    notes = []
    src, _ = D.make_duplex(D.ReplyPlayer(), "auto", vad=EnergyVAD(), say=notes.append)
    monkeypatch.setattr(D.DeviceDuplex, "start", lambda self, push, done: None)
    src.start(lambda x: None, lambda: None)
    assert len(src.primary.diag) == 3
    f = src.failure
    assert "graph mono: failed at start -10875" in f and "graph implicit: failed at start -10875" in f
    assert "MacBook Pro Microphone (48000 Hz, 1 ch)" in f and "Steinberg UR12 (48000 Hz, 2 ch)" in f
    assert "different devices" in f and f in notes[-1]
    assert src.mode in ("webrtc (the OS helper failed)", "none (the OS helper failed)")


def test_a_helper_that_dies_mid_graph_is_explained_from_its_formats_line():
    fmts = ('{"ev":"diag","step":"graph-formats","graph":"mono","tap":{"rate":48000,"ch":1},'
            '"input_client":{"rate":48000,"ch":3}}')
    import json

    text = D.explain_helper_failure("vpio helper: exited", [json.loads(VPIO_DEVICES), json.loads(fmts)])
    assert "graph mono: the helper exited while starting it" in text and "'ch': 3" in text


def test_diag_lines_before_ready_are_kept_and_the_helper_runs(tmp_path):
    import threading

    ok = VPIO_GRAPHS[0].replace('"ok":false', '"ok":true')
    h = fake_helper(tmp_path, '{"ev":"ready","aec":"system","graph":"mono"}', diag=(VPIO_DEVICES, VPIO_GRAPHS[0], ok))
    got, done = [], threading.Event()
    src = D.VPIOSource(D.ReplyPlayer(), helper=str(h), vad=EnergyVAD())
    src.start(got.append, done.set)
    assert done.wait(10)
    src.stop()
    assert src.ready["graph"] == "mono" and len(src.diag) == 3 and sum(len(x) for x in got) == 1600


def test_the_echo_test_report_says_the_os_path_failed_and_what_the_app_uses(monkeypatch):
    from grounder_planner.speech import echotest as T

    monkeypatch.setattr(sys, "platform", "darwin")
    r = T.Report(mode="webrtc (the OS helper failed)", requested="auto", quiet_replies=3,
                 os_failed="vpio helper: engine start; graph mono: failed at start -10875")
    lines = []
    T.print_report(r, out=lines.append)
    text = "\n".join(lines)
    assert "OS path:        FAILED (macOS voice processing would not start)" in text and "-10875" in text
    assert "the app uses:   WebRTC AEC3 + the double-talk gate" in text
    s = r.summary()
    assert s["os_failed"].endswith("-10875") and s["app_path"] == "WebRTC AEC3 + the double-talk gate"
    ok = T.Report(mode="os (os)", requested="auto")
    assert ok.app_path().startswith("macOS voice processing") and "os_failed" not in ok.summary()
    assert "WebRTC AEC3" in T.Report(mode="os (webrtc)").app_path()
    assert "without --aec" in T.Report(mode="webrtc", requested="webrtc").app_path()


def test_a_late_start_over_echo_residual_is_not_counted_as_slow():
    from grounder_planner.speech import echotest as T

    # frames 0-39: the reply's residual (the near-end VAD is high on it, the unexplained energy isn't);
    # frames 40-49: the user, who started late
    log = [(k, True, -62.0, 0.9, False) for k in range(40)] + [(k, True, -30.0, 0.95, True) for k in range(40, 50)]
    test = T.EchoTest(D.ReplyPlayer(), [], [], EnergyVAD(), lambda: SimpleNamespace(log=log), out=lambda s: None,
                      sync=True)
    test.probs = [0.9] * 50
    assert test._voice_start(49) == pytest.approx(40 * 512 / SR)


def test_make_duplex_without_a_helper_uses_webrtc_with_the_gate_or_none():
    src, mode = D.make_duplex(D.ReplyPlayer(), "webrtc", vad=EnergyVAD())
    try:
        import livekit.rtc  # noqa: F401

        assert mode == "webrtc" and isinstance(src.gate, G.EchoGate) and src.gate.det.adapt
    except ImportError:
        assert mode == "none" and src.gate is None
    src, mode = D.make_duplex(D.ReplyPlayer(), "none")
    assert mode == "none" and src.gate is None


def test_a_helper_with_the_system_canceller_gets_the_level_gate(tmp_path):
    import threading

    h = fake_helper(tmp_path, '{"ev": "ready", "aec": "system", "ducking": "min"}')
    got, done = [], threading.Event()
    src = D.VPIOSource(D.ReplyPlayer(), helper=str(h), vad=EnergyVAD())
    src.start(got.append, done.set)
    assert done.wait(10)
    src.stop()
    assert isinstance(src.gate, G.LevelGate) and src.ready["ducking"] == "min"
    assert sum(len(x) for x in got) == 1600  # everything released, the partial frame at the end too


def test_a_helper_without_a_system_canceller_runs_webrtc_and_the_echo_gate_here(tmp_path):
    pytest.importorskip("livekit.rtc")
    import threading

    h = fake_helper(tmp_path, '{"ev": "ready", "aec": "none"}')
    got, done = [], threading.Event()
    src = D.WasapiSource(D.ReplyPlayer(), helper=str(h), vad=EnergyVAD())
    src.start(got.append, done.set)
    assert done.wait(10)
    src.stop()
    assert src.mode == "webrtc" and isinstance(src.gate, G.EchoGate) and sum(len(x) for x in got) == 1600


def test_duplex_feed_is_a_daemon_feed_that_speaks(monkeypatch):
    pushed = []

    class Src:
        mode = "webrtc"
        gate = None

        def start(self, push, done):
            push(np.zeros(160, dtype=np.float32))

        def stop(self):
            pushed.append("stopped")

    monkeypatch.setattr(D, "make_duplex", lambda *a, **k: (Src(), "webrtc"))
    f = D.DuplexFeed()
    f.start(pushed.append)
    f.say(np.zeros(SR, dtype=np.float32), "hello there")
    assert f.speaking and f.player.recent_text() == "hello there" and f.mode == "webrtc"
    f.stop_speaking()
    assert not f.speaking
    f.stop()
    assert pushed[-1] == "stopped" and len(pushed[0]) == 160


# ------------------------------------------------------------------------------------------ the echo test

def test_echo_test_on_the_loopback_rig_reports_no_self_triggers_and_a_fast_catch():
    from grounder_planner.speech import echotest as T

    quiet = [speechlike(1.2, -18.0, seed=s) for s in (11, 12)]
    talk = [speechlike(4.0, -18.0, seed=13)]
    player = D.ReplyPlayer()
    seconds = 14.0
    user = np.zeros(int(seconds * SR), dtype=np.float32)

    path = D.EchoPath(latency_s=0.03, gain_db=-12.0, rt60_s=0.3, seed=3)
    last = {"echo": np.zeros(160, dtype=np.float32)}
    orig = path.process

    def process(x):
        last["echo"] = orig(x)
        return last["echo"]

    path.process = process
    aec = SimpleNamespace(name="ideal", process=lambda mic, ref: mic - 0.997 * last["echo"])  # 50 dB of ERLE
    rig = D.LoopbackRig(player, aec, path, seconds, noise_db=-70.0, realtime=False,
                        gate=G.EchoGate(0.03, vad=EnergyVAD()))
    placed = []

    def on_change(ev):  # the user talks 1 s into the talk-over reply
        if ev == "play" and player.buf is talk[0] and not placed:
            at = test.sample + 1024 + SR
            rig.user[at:at + int(0.8 * SR)] += speechlike(0.8, -24.0, seed=14)
            placed.append(at / SR)

    player.on_change = on_change
    lines = []
    test = T.EchoTest(player, quiet, talk, EnergyVAD(-45.0), lambda: rig.gate, out=lines.append, countdown_s=0.5,
                      sync=True)
    rig.start(test.push, test.end)
    assert test.done.wait(30)
    rig.stop()
    s = test.report.summary()
    assert s["self_triggers"] == 0 and s["caught"] == 1, lines
    t = test.report.tries[0]
    assert placed and t.voice_s == pytest.approx(placed[0], abs=0.07)
    assert 0 <= t.latency_ms <= 300
    T.print_report(test.report, out=lines.append)
    assert any("self-triggers:  0 in 2 replies" in x for x in lines)
