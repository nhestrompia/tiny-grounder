"""Backend tests. Integration tests skip when their runtime, model or helper is absent."""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from grounder_planner.speech.audio import read_wav, speech_bounds
from grounder_planner.speech.backends.apple import parse_events
from grounder_planner.speech.scoring import critical_hits

REPO = Path(__file__).resolve().parents[3]
TEXT = "Rename it November hosting expenses dot PDF"
CRITICAL = ["rename", "november hosting expenses.pdf"]


@pytest.fixture(scope="module")
def command_wav(tmp_path_factory):
    if shutil.which("say") is None:
        pytest.skip("macOS say not available")
    path = tmp_path_factory.mktemp("audio") / "cmd.wav"
    subprocess.run(["say", "-v", "Samantha", "-o", str(path), "--data-format=LEI16@16000", "--", TEXT], check=True)
    return path


def test_parse_speechcli_events():
    lines = [
        '{"event":"start","file":"clips/a.wav","module":"dictation","audio_s":2.0}',
        '{"event":"partial","file":"clips/a.wav","t":0.5,"text":"Ren","stable":false}',
        'noise that is not json',
        '{"event":"partial","file":"clips/a.wav","t":0.9,"text":"Rename it","stable":false}',
        '{"event":"end_audio","file":"clips/a.wav","t":2.0}',
        '{"event":"final","file":"clips/a.wav","t":2.1,"text":"Rename it."}',
        '{"event":"error","file":"clips/b.wav","message":"boom"}',
        '{"event":"summary","module":"dictation","peak_rss_bytes":123,"failures":1}',
    ]
    utts, summary = parse_events(lines)
    a = utts["clips/a.wav"]
    assert a.text == "Rename it." and len(a.partials) == 2 and a.first_partial_t == 0.5
    assert a.final_latency_s == pytest.approx(0.1) and a.audio_s == 2.0
    assert utts["clips/b.wav"].error == "boom"
    assert summary["peak_rss_bytes"] == 123 and summary["per_file"]["clips/a.wav"]["module"] == "dictation"


def test_speech_bounds():
    rate = 1000
    samples = [0.0] * 500 + [0.5, -0.5] * 250 + [0.0] * 300
    start, end = speech_bounds(samples, rate, frame_ms=20)
    assert start == pytest.approx(0.5, abs=0.02) and end == pytest.approx(1.0, abs=0.02)


def test_chunked_streaming_with_fake_decoder(tmp_path):
    np = pytest.importorskip("numpy")
    from grounder_planner.speech.backends.chunked import ChunkedSpeechInput

    class Fake(ChunkedSpeechInput):
        name = "fake"
        step_s = 0.2
        min_partial_s = 0.1

        def _load(self):
            pass

        def _decode(self, samples):
            time.sleep(0.01)
            return f"{len(samples) // 1600} tenths"

    import wave

    path = tmp_path / "x.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes((np.sin(np.arange(16000) / 5) * 8000).astype("<i2").tobytes())
    seen = []
    u = Fake().transcribe_file(path, realtime=True, on_event=seen.append)
    assert u.final is not None and u.text == "10 tenths"
    assert 0.9 < u.end_audio_t < 1.3 and 0 <= u.final_latency_s < 0.2
    assert len(u.partials) >= 3 and seen == u.events
    assert all(a.t <= b.t for a, b in zip(u.events, u.events[1:]))


def test_chunked_ptt_start_refuses_overlap():
    np = pytest.importorskip("numpy")
    import threading

    from grounder_planner.speech.backends.chunked import ChunkedSpeechInput

    gate = threading.Event()

    class Slow(ChunkedSpeechInput):
        name = "slow"
        step_s = 0.05
        min_partial_s = 0.01

        def _load(self):
            pass

        def _decode(self, samples):
            gate.wait(5)
            return "x"

    b = Slow()
    b.ptt_start()
    b.push_audio(np.zeros(1600, dtype=np.float32))
    time.sleep(0.05)  # the decode thread is now blocked in _decode
    with pytest.raises(RuntimeError, match="still decoding"):
        b.ptt_start()
    gate.set()
    assert b.ptt_end().text == "x"
    b.ptt_start()  # fine once the previous utterance has finished
    gate.set()
    b.ptt_end()


FAKE_HELPER = r"""
import json, struct, sys, time
def emit(**kw):
    sys.stdout.write(json.dumps(kw) + chr(10)); sys.stdout.flush()
inp = sys.stdin.buffer
emit(event="ready", prepare_s=0.01)
cur, t0, n = None, 0.0, 0
while True:
    hdr = inp.read(5)
    if len(hdr) < 5:
        break
    kind, length = hdr[:1], struct.unpack("<I", hdr[1:])[0]
    payload = inp.read(length) if length else b""
    if kind == b"B":
        cur, t0, n = payload.decode(), time.monotonic(), 0
        emit(event="start", file=cur, module="fake")
    elif kind == b"A":
        n += len(payload) // 2
        if n >= 3200 and n - len(payload) // 2 < 3200:
            emit(event="partial", file=cur, t=time.monotonic() - t0, text="wait stop", stable=False)
    elif kind == b"E":
        emit(event="end_audio", file=cur, t=time.monotonic() - t0)
        time.sleep(0.3)
        emit(event="final", file=cur, t=time.monotonic() - t0, text="wait, stop. %d" % n)
        emit(event="ready", prepare_s=0.01)
emit(event="summary", module="fake", peak_rss_bytes=1, utterances=1)
"""


def test_apple_live_stream_delivers_partials_before_ptt_end(tmp_path):
    import sys
    import threading

    from grounder_planner.speech.backends.apple import AppleSpeechInput
    from grounder_planner.speech.base import StopController

    helper = tmp_path / "fake_speechcli.py"
    helper.write_text(FAKE_HELPER)
    # the fake ignores "stream --module auto" arguments
    b = AppleSpeechInput([sys.executable, str(helper)])
    ctl = StopController()
    seen = []

    def on_event(ev):
        seen.append((ev.kind, time.perf_counter()))
        ctl.observe_partial(ev.text, t=ev.t)

    try:
        b.ptt_start(on_event)
        for _ in range(4):
            b.push_audio([0.0] * 1600)  # 0.4 s of audio in 100 ms chunks
            time.sleep(0.05)
        deadline = time.time() + 2
        while not ctl.stopped.is_set() and time.time() < deadline:
            time.sleep(0.01)
        assert ctl.stopped.is_set(), "the spoken stop must arrive while push-to-talk is still held"
        t_end_call = time.perf_counter()
        u = b.ptt_end()
        t_end_return = time.perf_counter()
        assert seen[0][0] == "partial" and seen[0][1] < t_end_call
        assert t_end_return - t_end_call >= 0.25  # ptt_end waited for the delayed final
        assert u.text == "wait, stop. 6400" and u.final_latency_s >= 0.25 and u.audio_s == pytest.approx(0.4)
        assert ctl.event.source == "speech" and ctl.event.trigger_t < u.end_audio_t
        # the helper is persistent: a second utterance reuses the same process
        pid = b._proc.pid
        b.ptt_start()
        with pytest.raises(RuntimeError, match="still open"):
            b.ptt_start()
        b.push_audio([0.1] * 800)
        u2 = b.ptt_end()
        assert b._proc.pid == pid and u2.text == "wait, stop. 800" and b.helper_start_s is not None
    finally:
        b.close()
    assert b.last_summary.get("event") == "summary"


def test_parakeet_integration(command_wav):
    from grounder_planner.speech.backends import parakeet

    why = parakeet.available()
    if why:
        pytest.skip(why)
    b = parakeet.ParakeetSpeechInput()
    u = b.transcribe_file(command_wav, realtime=True)  # real-time feed so partials appear
    assert not u.error and all(critical_hits(CRITICAL, u.text)), u.text
    assert u.partials and u.final_latency_s < 2.0


def test_whisper_integration(command_wav):
    from grounder_planner.speech.backends import whisper

    why = whisper.available()
    if why:
        pytest.skip(why)
    u = whisper.WhisperSpeechInput().transcribe_file(command_wav, realtime=False)
    assert not u.error and critical_hits(CRITICAL, u.text)[0], u.text


def test_apple_integration_in_vm(command_wav):
    """Runs only against the macOS test VM, never the host (Speech permissions stay off the host)."""
    if os.environ.get("SPEECH_APPLE_VM") != "1" or not all(os.environ.get(k) for k in ("MACVM_HOST", "MACVM_KEY", "MACVM_KNOWN_HOSTS")):
        pytest.skip("set SPEECH_APPLE_VM=1 and MACVM_HOST/MACVM_KEY/MACVM_KNOWN_HOSTS, after bench.py --apple-vm built speechcli")
    vmssh = str(REPO / "demo/macapps/vmssh.sh")
    subprocess.run([vmssh, "put", str(command_wav), "/tmp/tg-speech-test.wav"], check=True, timeout=60)
    from grounder_planner.speech.backends.apple import AppleSpeechInput

    b = AppleSpeechInput([vmssh, "exec", "speech-bench/apple/.build/release/speechcli"], path_map=lambda p: "/tmp/tg-speech-test.wav")
    batch = b.transcribe_file(command_wav, realtime=False)  # helper reads the uploaded file
    assert not batch.error and all(critical_hits(CRITICAL, batch.text)), batch.text
    seen_before_end = []
    try:
        b.ptt_start(lambda ev: seen_before_end.append(ev))
        samples, rate = read_wav(command_wav)
        from grounder_planner.speech.audio import feed_realtime

        feed_realtime(samples, rate, b.push_audio, start=b._t0)
        n_partials_at_release = sum(1 for ev in seen_before_end if ev.kind == "partial")
        u = b.ptt_end()
    finally:
        b.close()
    assert not u.error, u.error
    assert all(critical_hits(CRITICAL, u.text)), u.text
    assert n_partials_at_release > 0, "partials must stream while audio is still being pushed"
    assert u.final_latency_s is not None and u.final_latency_s < 2.0


def test_say_output_is_cancellable(tmp_path):
    if shutil.which("say") is None:
        pytest.skip("macOS say not available")
    from grounder_planner.speech.output import SayOutput

    out = SayOutput(output_file=tmp_path / "reply.wav")  # file output: nothing plays on the speakers
    h = out.speak("This is a long reply. " * 200)
    out.cancel_all()
    assert h.wait(2.0) and h.done
    h2 = out.speak("Renamed.")
    assert h2.wait(10.0)
    samples, rate = read_wav(tmp_path / "reply.wav")
    assert rate == 16000 and len(samples) > 1600


def test_apple_live_stream_survives_a_failing_event_callback(tmp_path):
    import sys

    from grounder_planner.speech.backends.apple import AppleSpeechInput

    helper = tmp_path / "fake_speechcli.py"
    helper.write_text(FAKE_HELPER)
    b = AppleSpeechInput([sys.executable, str(helper)], final_timeout=5)

    def broken(_ev):
        raise ValueError("boom")

    try:
        b.ptt_start(broken)
        b.push_audio([0.0] * 1600)
        started = time.perf_counter()
        u = b.ptt_end()
        assert time.perf_counter() - started < 4, "a failing callback must not hang ptt_end until the timeout"
        assert u.final is not None and "on_event failed: ValueError: boom" in u.error
        b.ptt_start()  # the reader thread is still alive for the next utterance
        b.push_audio([0.1] * 800)
        assert b.ptt_end().text == "wait, stop. 800"
    finally:
        b.close()


CONTEXT_HELPER = r"""
import json, struct, sys
def emit(**kw):
    sys.stdout.write(json.dumps(kw) + chr(10)); sys.stdout.flush()
inp = sys.stdin.buffer
emit(event="ready", prepare_s=0.01, argv=sys.argv[1:])
ctx, cur = [], None
while True:
    hdr = inp.read(5)
    if len(hdr) < 5:
        break
    kind, length = hdr[:1], struct.unpack("<I", hdr[1:])[0]
    payload = inp.read(length) if length else b""
    if kind == b"C":
        ctx = payload.decode().split(chr(10)) if payload else []
    elif kind == b"B":
        cur = payload.decode()
        emit(event="context", file=cur, n=len(ctx), seconds=0.0)
    elif kind == b"E":
        emit(event="final", file=cur, t=0.01, text="|".join(ctx) + " " + " ".join(sys.argv[1:]), finalize_s=0.01, rss_bytes=5)
        ctx = []
        emit(event="ready", prepare_s=0.01)
"""


def test_apple_live_stream_sends_context_and_options(tmp_path):
    import sys

    from grounder_planner.speech.backends.apple import AppleSpeechInput, context_payload

    assert context_payload(["quarterly report\nfinal.docx", " ", "TextEdit"]) == b"quarterly report final.docx\nTextEdit"
    helper = tmp_path / "ctx_speechcli.py"
    helper.write_text(CONTEXT_HELPER)
    b = AppleSpeechInput([sys.executable, str(helper)], prepare="at-begin", retention="processLifetime")
    assert b.supports_context
    try:
        b.ptt_start(context=["TextEdit", "quarterly report final.docx"])
        b.push_audio([0.0] * 160)
        u = b.ptt_end()
        assert u.text.startswith("TextEdit|quarterly report final.docx ")
        assert "--prepare at-begin" in u.text and "--retention processLifetime" in u.text
        b.ptt_start()  # context applies to one utterance only
        b.push_audio([0.0] * 160)
        assert b.ptt_end().text.startswith(" stream")
        finals = [e for e in b.helper_events if e.get("event") == "final"]
        assert len(finals) == 2 and finals[0]["finalize_s"] == 0.01
    finally:
        b.close()
    with pytest.raises(ValueError):
        AppleSpeechInput(["x"], prepare="sometimes")
