import json
import wave
from pathlib import Path

import pytest

from grounder_planner.speech.manifest import ManifestError, load_commands, load_manifest
from grounder_planner.speech.scoring import normalize
from grounder_planner.speech.base import is_stop_intent

COMMANDS = Path(__file__).resolve().parents[2] / "speech/commands.jsonl"


def _wav(path: Path, n=1600):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\0\0" * n)


def _write(path: Path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_command_set_is_consistent():
    cmds = load_commands(COMMANDS)
    assert len(cmds) == 50
    cats = {c.category for c in cmds.values()}
    assert {"number", "date", "filename", "app", "correction", "stop"} <= cats
    for c in cmds.values():
        assert c.critical, c.id
        norm = " ".join(normalize(c.text))
        for w in c.critical:  # every critical word is present in the reference itself
            assert " ".join(normalize(w)) in norm, (c.id, w)
        assert normalize(c.spoken) == normalize(c.text), c.id  # the TTS form says the same thing
        assert is_stop_intent(c.text) == c.stop, c.id


def test_manifest_with_command_lookup(tmp_path):
    cmds = load_commands(COMMANDS)
    _wav(tmp_path / "a.wav")
    _write(tmp_path / "manifest.jsonl", [{"clip": "a.wav", "id": "c03", "voice": "Samantha", "rate": 185, "noise_snr_db": None, "source": "say"}])
    clips = load_manifest(tmp_path / "manifest.jsonl", cmds)
    assert len(clips) == 1 and clips[0].command.id == "c03" and clips[0].rate == 185 and clips[0].source == "say"
    assert clips[0].path == (tmp_path / "a.wav").resolve()


def test_recording_manifest_overrides_text(tmp_path):
    """A user's own recordings: same format, optional per-clip text, default source 'recording'."""
    cmds = load_commands(COMMANDS)
    (tmp_path / "rec").mkdir()
    _wav(tmp_path / "rec/take1.wav")
    _wav(tmp_path / "rec/take2.wav")
    _write(tmp_path / "rec/manifest.jsonl", [
        {"clip": "take1.wav", "id": "c01"},
        {"clip": "take2.wav", "id": "x1", "text": "Open Calendar", "critical": ["calendar"]},
    ])
    clips = load_manifest(tmp_path / "rec/manifest.jsonl", cmds)
    assert clips[0].command.text == cmds["c01"].text and clips[0].source == "recording"
    assert clips[1].command.text == "Open Calendar" and clips[1].command.critical == ("calendar",)


def test_text_override_keeps_command_critical(tmp_path):
    cmds = load_commands(COMMANDS)
    _wav(tmp_path / "t.wav")
    _write(tmp_path / "m.jsonl", [{"clip": "t.wav", "id": "c02", "text": "Actually, the one from November please"}])
    clip = load_manifest(tmp_path / "m.jsonl", cmds)[0]
    assert clip.command.critical == cmds["c02"].critical


@pytest.mark.parametrize("rows,msg", [
    ([{"id": "c01"}], "missing clip"),
    ([{"clip": "nope.wav", "id": "c01"}], "not found"),
    ([{"clip": "a.wav", "id": "zz"}], "unknown command"),
    ([{"clip": "a.wav", "id": "c01"}, {"clip": "a.wav", "id": "c02"}], "duplicate"),
    ([{"clip": "a.wav", "id": "x", "text": "hi", "critical": "hi"}], "critical"),
])
def test_manifest_errors(tmp_path, rows, msg):
    _wav(tmp_path / "a.wav")
    _write(tmp_path / "m.jsonl", rows)
    with pytest.raises(ManifestError, match=msg):
        load_manifest(tmp_path / "m.jsonl", load_commands(COMMANDS))


def test_bad_json_line(tmp_path):
    (tmp_path / "c.jsonl").write_text('{"id": "a", "text": "x"}\n{oops\n')
    with pytest.raises(ManifestError, match="invalid JSON"):
        load_commands(tmp_path / "c.jsonl")
