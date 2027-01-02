"""TinyASR backend: the helper protocol (against a scripted fake helper), context phrases, on-screen names, config.

A real-helper smoke test runs when the helper is built and the models are fetched (planner/speech/tinyasr_helper/fetch.sh).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from grounder_planner.assistant import heard as heard_mod  # noqa: E402
from grounder_planner.assistant.heard import ScreenNames, file_labels, parse_win_apps, resolve_request  # noqa: E402
from grounder_planner.config import load_config  # noqa: E402
from grounder_planner.speech.backends import tinyasr  # noqa: E402
from grounder_planner.speech.backends.tinyasr import InterruptEvent, TinyASRSpeechInput, context_phrases, to_pcm16  # noqa: E402

FAKE = textwrap.dedent(r'''
    #!/usr/bin/env python3
    # Speaks the helper protocol: the "text" of a session is "heard <n> samples" plus its first context phrase that is no short command;
    # a keyword session reports a hit on "stop" once it has seen a loud sample.
    import json, sys
    out = sys.stdout
    def emit(**k): out.write(json.dumps(k) + "\n"); out.flush()
    emit(ev="ready", load_s=0.01, peak_rss=1000, langs=["en"], beam=4, threads=4, extra_pack=False)
    sess = {}
    COMMANDS = set(COMMANDS_JSON)
    inp = sys.stdin.buffer
    while True:
        line = inp.readline()
        if not line: break
        f = line.decode().rstrip("\n").split("\t")
        if f[0] == "start":
            phrases = [p for p in f[4].split("\x1f") if p]
            sess[f[1]] = {"n": 0, "kw": f[3] == "1", "phrases": phrases, "hit": False, "pad": 0}
        elif f[0] == "audio":
            data = inp.read(int(f[2]))
            s = sess.get(f[1])
            if s is None: continue
            s["n"] += len(data) // 2
            emit(ev="partial", sid=f[1], text=f"heard {s['n']}", audio_s=s["n"] / 16000)
            if s["kw"] and not s["hit"] and max(data[1::2] or b"\0") >= 0x40:
                s["hit"] = True
                for st in ("partial", "repeat"):  # one live update, then the next: only the second fires
                    emit(ev="interrupt", sid=f[1], word="stop", text="Stop.", stage=st, audio_s=s["n"] / 16000)
        elif f[0] == "finish":
            s = sess.pop(f[1], None)
            if s is None:
                emit(ev="final", sid=f[1], text="", audio_s=0, finish_s=0, no_session=True); continue
            if "STALL" in s["phrases"]:
                sess[f[1]] = s; continue  # a stalled decode: no final, the session stays
            if "CHATTY" in s["phrases"]:
                for _ in range(4096): sys.stderr.write("onnxruntime: " + "x" * 120 + "\n")  # ~500 KB, past the pipe
                sys.stderr.flush()
            names = [x for x in s["phrases"] if x not in COMMANDS]  # the turn's context: short commands, then the names
            text = f"heard {s['n']} pad {f[2]}" + (f" {names[0]}" if names and not s["kw"] else "")
            emit(ev="final", sid=f[1], text=text, audio_s=s["n"] / 16000, finish_s=0.001)
        elif f[0] == "sync":
            emit(ev="synced", sid=f[1])
        elif f[0] == "close":
            s = sess.get(f[1])
            if s is not None and "STALL" in s["phrases"]: continue  # stalled: no answer to the close either
            sess.pop(f[1], None); emit(ev="closed", sid=f[1])
        elif f[0] == "rss":
            emit(ev="rss", peak_rss=123456)
        elif f[0] == "quit":
            break
''')


@pytest.fixture
def fake(tmp_path, monkeypatch):
    helper = tmp_path / "fake-helper"
    helper.write_text(f"#!{sys.executable}\n" + FAKE.replace("COMMANDS_JSON", repr(list(tinyasr.SHORT_COMMANDS))))
    helper.chmod(0o755)
    models = tmp_path / "models"
    models.mkdir()
    (models / "en-ru-uk.tzf").write_bytes(b"")
    (models / "silero_vad.onnx").write_bytes(b"")
    monkeypatch.setenv("TINYASR_HELPER", str(helper))
    monkeypatch.setenv("TINYASR_HOME", str(models))
    asr = TinyASRSpeechInput()
    yield asr
    asr.close()


def test_available_names_what_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("TINYASR_HELPER", str(tmp_path / "nope"))
    assert "fetch.sh" in tinyasr.available()
    helper = tmp_path / "h"
    helper.write_text("")
    monkeypatch.setenv("TINYASR_HELPER", str(helper))
    monkeypatch.setenv("TINYASR_HOME", str(tmp_path))
    assert "en-ru-uk.tzf" in tinyasr.available()


def test_context_phrases_spoken_forms_dedupe_and_cap():
    names = ["lease renewal.pdf", "Notes", "notes", "Activity Monitor", "a\tb", "x\x1fy"]
    assert context_phrases(names) == ["lease renewal.pdf", "lease renewal", "Notes", "Activity Monitor", "a b", "x y"]
    assert len(context_phrases([f"file {i}.txt" for i in range(100)])) == tinyasr.MAX_PHRASES
    assert context_phrases(None) == []


def test_pcm16_conversion_clips_and_passes_int16():
    out = np.frombuffer(to_pcm16(np.array([0.0, 0.5, -1.0, 2.0], dtype=np.float32)), dtype="<i2")
    assert out.tolist() == [0, 16384, -32768, 32767]
    raw = np.array([1, -2], dtype=np.int16)
    assert to_pcm16(raw) == raw.tobytes()


def test_streaming_turn_partials_final_and_pad(fake):
    events = []
    fake.start_turn(["hosting invoice.pdf"], on_event=events.append)
    for _ in range(3):
        fake.feed(np.zeros(1600, dtype=np.float32))
    fake.drain()
    utt = fake.finish_turn()
    assert utt.text == "heard 4800 pad 300 hosting invoice.pdf"
    assert [e.kind for e in utt.events] == ["partial", "partial", "partial", "final"]
    assert events[-1].kind == "final" and utt.audio_s == pytest.approx(0.3)
    assert utt.final_latency_s is not None and utt.final_latency_s >= 0


def test_transcribe_uses_its_own_session_and_chunks(fake):
    # 0.64 s pushes: 16000 samples arrive in two chunks; mic audio fed meanwhile would go to "main"/"kw", not "span"
    assert fake.transcribe(np.zeros(16000, dtype=np.float32), context=["Finder"]) == "heard 16000 pad 300 Finder"
    assert fake.transcribe(np.zeros(1600, dtype=np.float32)) == "heard 1600 pad 300"


def test_interrupt_listener_reports_hits_beside_the_turn(fake):
    hits: list[InterruptEvent] = []
    fake.start_interrupts(hits.append)
    fake.start_turn([])
    fake.feed(np.zeros(1600, dtype=np.float32))
    fake.feed(np.full(1600, 0.9, dtype=np.float32))  # loud: the fake listener "hears" stop
    fake.drain()
    assert fake.finish_turn().text == "heard 3200 pad 300"
    got = fake.restart_interrupts()
    assert [h.word for h in got] == ["stop"] and got[0].stage == "repeat" and hits == got
    assert fake.interrupts == []  # reopened: a fresh span
    fake.feed(np.zeros(1600, dtype=np.float32))  # only the listener is open now
    assert fake.stop_interrupts() == []
    assert fake.peak_rss() == 123456


def test_ptt_interface(fake, tmp_path):
    import wave

    clip = tmp_path / "c.wav"
    with wave.open(str(clip), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(np.zeros(8000, dtype="<i2").tobytes())
    utt = fake.transcribe_file(clip, realtime=False, context=["Notes"])
    assert utt.text == "heard 8000 pad 300 Notes"


def test_resolve_request_repairs_against_screen_names():
    names = ["hosting invoice November.pdf", "Finder"]
    assert resolve_request("um open hosting invoice november dot pdf", names) == "open hosting invoice November.pdf"
    assert resolve_request("", names) == ""


def test_screen_names_order_and_parsers():
    labels = {"r1": "Downloads", "r2": "old.txt", "r3": "report.docx", "r4": "OK"}
    assert file_labels(labels) == ["report.docx", "old.txt"]
    assert parse_win_apps("explorer|Downloads - File Explorer\nmsedge|Bing - Microsoft Edge\n") == [
        "explorer", "Downloads", "msedge", "Bing"]
    s = ScreenNames(extra=["band flyers"])
    s.apps = ["Finder", "Notes"]
    assert s.names(labels) == ["band flyers", "report.docx", "old.txt", "Finder", "Notes"]


def test_speech_config_defaults_to_tinyasr_and_parakeet_stays_an_option():
    root = Path(__file__).resolve().parents[2]
    assert load_config(None).speech.asr == "tinyasr"
    cfg = load_config(root / "configs" / "voice-v6-tinyasr.toml")
    assert (cfg.speech.asr, cfg.speech.context_score, cfg.speech.interrupt_score, cfg.speech.pad_ms) == ("tinyasr", 1.3, 1.5, 300)
    assert load_config(root / "configs" / "voice-v6-tinyasr.toml", {"speech.asr": "parakeet"}).speech.asr == "parakeet"
    with pytest.raises(SystemExit):
        heard_mod.make_asr(load_config(None, {"speech.asr": "whisper"}).speech)


@pytest.mark.skipif(bool(tinyasr.available()), reason="TinyASR helper or models not fetched")
def test_real_helper_silence_and_rss():
    asr = TinyASRSpeechInput()
    try:
        asr.start_interrupts()
        assert asr.transcribe(np.zeros(16000, dtype=np.float32), context=["Finder"]) == ""
        asr.start_turn(["Notes"])
        asr.feed(np.zeros(16000, dtype=np.float32))
        assert asr.finish_turn().text == ""
        assert asr.stop_interrupts() == []
        assert 20e6 < asr.peak_rss() < 1e9
    finally:
        asr.close()


@pytest.mark.skipif(bool(tinyasr.available()) or not shutil.which("say"), reason="needs the helper, models and macOS say")
def test_real_helper_reports_word_confidences(tmp_path):
    clip = tmp_path / "v.wav"
    subprocess.run(["say", "-v", "Samantha", "--data-format=LEI16@16000", "-o", str(clip),
                    "set the volume to twenty percent"], check=True)
    asr = TinyASRSpeechInput()
    try:
        utt = asr.transcribe_file(clip, realtime=False)
        assert "volume" in utt.text.casefold()
        assert [w for w, _ in utt.words] == utt.text.split() and asr.last_words == utt.words
        assert all(0.0 <= c <= 1.0 for _, c in utt.words) and max(c for _, c in utt.words) > 0.5
    finally:
        asr.close()


def test_grounder_voice_audio_clips_stream_through_tinyasr(fake, tmp_path):
    import argparse
    import wave

    from grounder_planner.assistant.cli import inputs

    clip = tmp_path / "c.wav"
    with wave.open(str(clip), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(np.zeros(4800, dtype="<i2").tobytes())
    args = argparse.Namespace(once="", typed=False, audio=[str(clip)], config="", asr="tinyasr")
    (heard, _, asr_ms, request, checked), = list(inputs(args, lambda wait=False: ["invoice.pdf"]))
    assert checked is not None and not checked.ask
    # streamed in 0.1 s blocks, the 300 ms pad at finish, the first screen name as context
    assert heard == "heard 4800 pad 300 invoice.pdf" and request == heard and asr_ms >= 0


# ------------------------------------------------------------------ short turns and the stream API

def test_short_turn_takes_a_command_the_beam_also_wrote():
    from grounder_planner.speech.backends.tinyasr import short_turn

    nb = [[[["Mutes."], -1.0], [["Mute."], -1.6], [["Mute."], -1.9]]]
    assert short_turn("Mutes.", nb) == ("Mute.", "nbest")
    empty = [[[[], -1.0], [["Pause."], -1.8], [["Cause"], -2.8]]]
    assert short_turn("", empty) == ("Pause.", "nbest")
    weak = [[[[], -1.0], [["Stop."], -5.0]]]
    assert short_turn("", weak) == ("", "")  # 2% of the beam: no command from nothing
    assert short_turn("Stopped.", []) == ("Stop.", "inflection")
    assert short_turn("MM.", []) == ("Mm-hmm.", "backchannel") and short_turn("Emm and hum.", [])[0] == "Mm-hmm."
    assert short_turn("Mute the sand.", []) == ("Mute the sound.", "snap")
    for keep in ("Stop the music.", "Hello!", "Note.", "Open the downloads folder now", "Yes."):
        assert short_turn(keep, nb if keep == "Yes." else []) == (keep, "")


def test_short_commands_go_to_the_fallback_not_the_turn_context(monkeypatch):
    from grounder_planner.speech.backends import tinyasr

    assert tinyasr.turn_phrases(["Notes"]) == tinyasr.context_phrases(["Notes"])
    got = tinyasr.turn_phrases(["Notes"], ["stop"])
    assert got[0] == "stop" and "Notes" in got
    seen = {}

    class P:
        def __init__(self, argv, **kw):
            seen["argv"] = argv
            raise OSError("not started")

    monkeypatch.setattr(tinyasr, "available", lambda pack: "")
    monkeypatch.setattr(tinyasr.subprocess, "Popen", P)
    with pytest.raises(OSError):
        tinyasr.Helper(fallback_phrases=["stop", "mute the sound"])
    argv = seen["argv"]
    assert argv[argv.index("--fallback-phrases") + 1] == "stop\x1fmute the sound"


def test_open_stream_sessions_have_their_own_ids_and_end(fake):
    events = []
    a = fake.open_stream(["Notes"], on_event=events.append)
    b = fake.open_stream(keywords=["stop"], on_interrupt=events.append)
    assert a.sid != b.sid and fake.open_streams() == sorted([a.sid, b.sid])
    a.feed(np.zeros(1600, dtype=np.float32))
    b.feed(np.full(1600, 0.5, dtype=np.float32))
    a.drain()
    utt = a.finish()
    assert utt.text == "heard 1600 pad 300 Notes" and any(getattr(e, "kind", "") == "partial" for e in events)
    b.drain()
    assert [h.stage for h in b.interrupts] == ["repeat"] and [h.stage for h in b.hits] == ["partial", "repeat"]
    b.close()
    assert fake.open_streams() == []
    with pytest.raises(RuntimeError):
        a.feed(np.zeros(10, dtype=np.float32))
    with fake.open_stream() as c:
        assert c.sid not in (a.sid, b.sid)
    assert fake.open_streams() == []


SHORT = [("Stop.", "stop"), ("Cancel.", "cancel"), ("Pause.", "pause"), ("Okay.", "okay"), ("Yes.", "yes"),
         ("No.", "no"), ("Mute the sound.", "mute the sound")]


@pytest.mark.skipif(bool(tinyasr.available()) or not shutil.which("say"), reason="needs the helper, models and macOS say")
def test_real_helper_hears_short_commands_and_ends_its_threads(tmp_path):
    import re

    from grounder_planner.speech.audio import read_wav

    asr = TinyASRSpeechInput()
    try:
        asr.load()
        good = 0
        for i, (said, want) in enumerate(SHORT):
            clip = tmp_path / f"c{i}.wav"
            subprocess.run(["say", "-v", ("Samantha", "Daniel")[i % 2], "--data-format=LEI16@16000", "-o", str(clip), said],
                           check=True)
            x, _ = read_wav(clip)
            with asr.open_stream([]) as st:  # the audio starts with the word, as a turn opened at speech onset
                st.feed(np.asarray(x, dtype=np.float32))
                st.drain()
                text = st.finish().text
            good += " ".join(re.sub(r"[^\w' -]", " ", text.casefold()).split()) == want
        assert good >= len(SHORT) - 1
        assert asr.open_streams() == []
        threads = len(subprocess.run(["ps", "-M", str(asr.helper.proc.pid)], capture_output=True, text=True).stdout.splitlines())
        assert threads <= 8  # main + reader + pool; no worker left per closed stream
    finally:
        asr.close()


def test_a_stalled_finish_still_releases_the_stream(fake, monkeypatch):
    monkeypatch.setattr(tinyasr, "RELEASE_TIMEOUT", 0.2)
    st = fake.open_stream(["STALL"], on_event=lambda e: None)
    st.feed(np.zeros(1600, dtype=np.float32))
    with pytest.raises(TimeoutError):
        st.finish(timeout=0.3)
    assert fake.open_streams() == [] and not st.open and st.sid not in fake.helper._listeners
    with pytest.raises(RuntimeError):
        st.feed(np.zeros(160, dtype=np.float32))
    ok = fake.open_stream(["Notes"])  # the helper still serves new streams
    ok.feed(np.zeros(1600, dtype=np.float32))
    assert ok.finish().text.endswith("Notes") and fake.open_streams() == []


def test_a_stalled_finish_turn_drops_its_callback(fake, monkeypatch):
    fake.start_turn(["STALL"])
    fake.feed(np.zeros(1600, dtype=np.float32))
    monkeypatch.setattr(fake.helper, "_wait", lambda sid, timeout=30.0: (_ for _ in ()).throw(TimeoutError("stalled")))
    with pytest.raises(TimeoutError):
        fake.finish_turn()
    assert fake._utt is None and "main" not in fake.helper._listeners


def test_a_chatty_helper_stderr_never_blocks_it(fake):
    st = fake.open_stream(["CHATTY", "Notes"])
    st.feed(np.zeros(1600, dtype=np.float32))
    assert st.finish(timeout=10).text  # without the drain the helper blocks on a full stderr pipe: no final
    tail = fake.helper.stderr_tail()
    assert 0 < len(tail) <= tinyasr.STDERR_LINES and tail[-1].startswith("onnxruntime:")
