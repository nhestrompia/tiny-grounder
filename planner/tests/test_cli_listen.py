"""grounder-voice's parser and --listen's recognizer (PR #60 review items 1 and 2)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from grounder_planner.assistant import cli


@pytest.mark.parametrize("argv", [[], ["--typed"], ["--listen"], ["--listen", "--asr", "parakeet"]])
def test_parser_builds_and_parses(argv):
    args = cli.build_parser().parse_args(argv)
    assert args.asr in ("", "parakeet")
    assert args.typed == ("--typed" in argv) and args.listen == ("--listen" in argv)


def test_listen_recognizer_comes_from_the_speech_config(monkeypatch, tmp_path):
    from grounder_planner.assistant import listen
    from grounder_planner.speech import asr as A
    from grounder_planner.speech.backends import tinyasr as T

    made = {}

    class FakeInput:
        def __init__(self, pack, **kw):
            made.update(pack=pack, **kw)

    monkeypatch.setattr(T, "TinyASRSpeechInput", FakeInput)
    monkeypatch.setattr(T, "available", lambda pack: "")
    cfg = tmp_path / "c.toml"
    cfg.write_text('[speech]\nasr = "tinyasr"\ncontext_score = 1.7\npad_ms = 250\nbeam = 6\nthreads = 2\n')
    r = listen.make_listener_asr(SimpleNamespace(config=str(cfg), asr=""))
    assert isinstance(r, A.TinyASRStreaming) and r.pad_ms == A.TinyASRStreaming.PAD_MS
    assert made == {"pack": "en-ru-uk", "context_score": 1.7, "interrupt_score": 1.5, "pad_ms": 250, "beam": 6, "threads": 2}
    # no [speech] section: TinyASR, the default
    plain = tmp_path / "p.toml"
    plain.write_text("")
    assert isinstance(listen.make_listener_asr(SimpleNamespace(config=str(plain), asr="")), A.TinyASRStreaming)
    # --asr overrides the config
    monkeypatch.setitem(A._REGISTRY, "parakeet", lambda: SimpleNamespace(name="parakeet"))
    assert listen.make_listener_asr(SimpleNamespace(config=str(cfg), asr="parakeet")).name == "parakeet"


def test_make_asr_defaults_to_tinyasr(monkeypatch):
    from grounder_planner.speech import asr as A

    monkeypatch.delenv("GROUNDER_VOICE_ASR", raising=False)
    monkeypatch.setitem(A._REGISTRY, "tinyasr", lambda: "tiny")
    assert A.make_asr() == "tiny"
