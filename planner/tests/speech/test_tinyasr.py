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
    # Speaks the helper protocol: the "text" of a session is "heard <n> samples" plus its first context phrase;
    # a keyword session reports a hit on "stop" once it has seen a loud sample.
    import json, sys
    out = sys.stdout
    def emit(**k): out.write(json.dumps(k) + "\n"); out.flush()
    emit(ev="ready", load_s=0.01, peak_rss=1000, langs=["en"], beam=4, threads=4, extra_pack=False)
    sess = {}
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
            text = f"heard {s['n']} pad {f[2]}" + (f" {s['phrases'][0]}" if s["phrases"] and not s["kw"] else "")
            emit(ev="final", sid=f[1], text=text, audio_s=s["n"] / 16000, finish_s=0.001)
        elif f[0] == "sync":
            emit(ev="synced", sid=f[1])
        elif f[0] == "close":
            sess.pop(f[1], None); emit(ev="closed", sid=f[1])
        elif f[0] == "rss":
            emit(ev="rss", peak_rss=123456)
        elif f[0] == "quit":
            break
''')


@pytest.fixture
def fake(tmp_path, monkeypatch):
    helper = tmp_path / "fake-helper"
    helper.write_text(f"#!{sys.executable}\n" + FAKE)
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
    (heard, _, asr_ms, request, checked), = list(inputs(args, lambda: ["invoice.pdf"]))
    assert checked is not None and not checked.ask
    # streamed in 0.1 s blocks, the 300 ms pad at finish, the first screen name as context
    assert heard == "heard 4800 pad 300 invoice.pdf" and request == heard and asr_ms >= 0
