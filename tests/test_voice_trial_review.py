"""Offline tests for the local voice trial review CLI (tools/voice_trial_review.py).

Every session fixture here is synthetic; the real logs are never read by these tests.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import voice_trial_review as vtr  # noqa: E402


def write_jsonl(path: Path, records: list[object], *extra_lines: str) -> Path:
    lines = [json.dumps(record) for record in records]
    lines.extend(extra_lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def trial_records() -> list[dict]:
    return [
        {"t": 1.0, "s": 0.1, "kind": "engine_start", "pid": 1, "platform": "macos", "target": "mac-vm"},
        # ignored speech: reasons and details; words are in "heard" and must stay hidden by default
        {"t": 2.0, "s": 1.0, "kind": "listen", "ev": "ignored", "reason": "not a request",
         "detail": "no command verb or request frame", "source": "rules", "heard": "SECRET ignored one"},
        {"t": 3.0, "s": 2.0, "kind": "listen", "ev": "ignored", "reason": "not a request",
         "detail": "no command verb or request frame", "source": "rules", "heard": "SECRET ignored two"},
        {"t": 4.0, "s": 3.0, "kind": "listen", "ev": "ignored", "reason": "not a request",
         "detail": "hold words", "source": "rules", "heard": "SECRET hold"},
        {"t": 5.0, "s": 4.0, "kind": "listen", "ev": "ignored", "reason": "no words", "short": True},
        {"t": 6.0, "s": 5.0, "kind": "listen", "ev": "dropped", "reason": "busy",
         "text": "SECRET dropped while busy"},
        # speech while acting: corrections/additions/stops are counted from recorded interrupt events
        {"t": 7.0, "s": 6.0, "kind": "listen", "ev": "interrupt",
         "verdict": {"kind": "correction", "source": "rules", "reason": "correction marker"},
         "heard": "SECRET correction"},
        {"t": 8.0, "s": 7.0, "kind": "listen", "ev": "interrupt",
         "verdict": {"kind": "addition", "source": "rules", "reason": "addition"},
         "heard": "SECRET addition"},
        {"t": 9.0, "s": 8.0, "kind": "listen", "ev": "interrupt", "turn_kind": "stop",
         "heard": "SECRET stop"},
        # a request classified as a follow-up correction
        {"t": 10.0, "s": 9.0, "kind": "listen", "ev": "request",
         "verdict": {"kind": "request", "source": "rules", "reason": "follow-up correction of the last request"},
         "heard": "SECRET request 1"},
        # outcomes: completed verified/unverified, blocked/error, stopped, asked, missing outcome
        {"t": 11.0, "s": 10.0, "kind": "request", "rid": 1, "source": "voice",
         "text": "SECRET request 1", "heard": "SECRET request 1"},
        {"t": 11.5, "s": 10.5, "kind": "outcome", "rid": 1, "status": "done-verified", "ms": 1000.0,
         "summary": "SECRET summary one", "evidence": "e", "steps": [
             {"type": "open", "ok": True, "verified": True, "path": "x"},
             {"type": "read", "ok": True, "verified": True, "path": "y"},
         ]},
        {"t": 12.0, "s": 11.0, "kind": "request", "rid": 2, "source": "voice",
         "text": "SECRET request 2", "heard": "SECRET request 2"},
        {"t": 12.5, "s": 12.0, "kind": "outcome", "rid": 2, "status": "done-verified", "ms": 3000.0,
         "summary": "SECRET summary two", "evidence": "e2", "steps": []},
        {"t": 13.0, "s": 13.0, "kind": "request", "rid": 3, "source": "voice",
         "text": "SECRET request 3", "heard": "SECRET request 3"},
        {"t": 13.5, "s": 14.0, "kind": "outcome", "rid": 3, "status": "done-unverified", "ms": 2000.0,
         "summary": "SECRET summary three", "evidence": "e3", "steps": []},
        {"t": 14.0, "s": 15.0, "kind": "request", "rid": 4, "source": "voice",
         "text": "SECRET request 4", "heard": "SECRET request 4"},
        {"t": 14.5, "s": 15.5, "kind": "outcome", "rid": 4, "status": "blocked", "ms": 500.0,
         "summary": "SECRET blocked summary", "evidence": "e4", "steps": [
             {"type": "open", "ok": False, "verified": False, "error": "timeout"},
             {"type": "stop", "ok": False, "verified": False},
         ]},
        {"t": 15.0, "s": 16.0, "kind": "timeout", "rid": 4, "step": "planning", "idle_s": 30.0},
        {"t": 15.5, "s": 16.5, "kind": "request", "rid": 5, "source": "voice",
         "text": "SECRET request 5", "heard": "SECRET request 5"},
        {"t": 16.0, "s": 17.0, "kind": "outcome", "rid": 5, "status": "stopped", "ms": 100.0,
         "summary": "SECRET stopped", "evidence": "e5", "steps": []},
        {"t": 16.5, "s": 17.5, "kind": "request", "rid": 6, "source": "voice",
         "text": "SECRET request 6", "heard": "SECRET request 6"},
        {"t": 17.0, "s": 18.0, "kind": "event", "type": "ask", "rid": 6, "id": "a1",
         "question": "SECRET question", "options": ["SECRET option"]},
        {"t": 17.5, "s": 18.5, "kind": "request", "rid": 7, "source": "voice",
         "text": "SECRET request 7", "heard": "SECRET request 7"},
        {"t": 18.0, "s": 19.0, "kind": "request", "rid": 8, "source": "voice",
         "text": "SECRET request 8", "heard": "SECRET request 8"},
        {"t": 18.5, "s": 19.5, "kind": "outcome", "rid": 8, "status": "error", "ms": 250.0,
         "summary": "SECRET error", "evidence": "e8", "steps": []},
        # partial log: the done event exists but the outcome record was lost
        {"t": 19.0, "s": 20.0, "kind": "request", "rid": 9, "source": "voice",
         "text": "SECRET request 9", "heard": "SECRET request 9"},
        {"t": 19.5, "s": 20.5, "kind": "event", "type": "done", "rid": 9, "outcome": "done-verified",
         "ms": 700.0, "summary": "SECRET done summary"},
        # engine errors
        {"t": 20.0, "s": 21.0, "kind": "event", "type": "error", "code": "listener", "message": "x"},
        {"t": 20.1, "s": 21.1, "kind": "event", "type": "error", "code": "listener", "message": "x"},
        {"t": 20.2, "s": 21.2, "kind": "event", "type": "error", "code": "request_failed", "message": "x"},
        # records the tool does not summarize
        {"t": 21.0, "s": 22.0, "kind": "acting", "rid": 1, "phase": "acting", "elapsed_s": 1.0},
        {"t": 22.0, "s": 23.0, "kind": "command", "type": "listen", "on": True},
    ]


def make_fixture(tmp_path: Path) -> Path:
    path = tmp_path / "session-20270101-120000-123.jsonl"
    write_jsonl(path, trial_records(), '{"kind": "listen", "ev": "ignored"', "not json", "[]", "")
    return path


def test_report_counts_reasons_and_latency_without_transcripts(tmp_path, capsys):
    path = make_fixture(tmp_path)
    assert vtr.main([str(path)]) == 0
    out = capsys.readouterr().out

    assert "Counts are recorded counts only" in out
    assert "WARNING: 2 listener error(s) recorded" in out
    assert "Ignored speech (recorded): 4" in out
    assert "  not a request: 3" in out
    assert "  no words: 1" in out
    assert "no command verb" not in out and "hold words" not in out
    assert "Dropped speech (recorded, not acted on): 1" in out
    assert "  busy: 1" in out
    assert "Interrupts while acting (recorded): 3" in out
    assert "  correction: 1" in out
    assert "  addition: 1" in out
    assert "  stop: 1" in out
    assert "Actions corrected while acting (recorded, correction events only): 1" in out
    assert "Follow-up correction requests (recorded): 1" in out

    assert "Actions (recorded outcomes): 9 request(s)" in out
    assert "  completed verified: 3" in out
    assert "  completed unverified: 1" in out
    assert "  completed verification unknown: 0" in out
    assert "  failed: 2" in out
    assert "    blocked: 1" in out
    assert "    error: 1" in out
    assert "  stopped: 1" in out
    assert "  asked: 1" in out
    assert "  no outcome recorded: 1" in out

    assert "Failed steps (recorded): 2" in out
    assert "  open: 1" in out
    assert "  stop: 1" in out
    assert "open: timeout" not in out and "stop: failed" not in out
    assert "Timeout stops (recorded): 1" in out
    assert "at planning" not in out
    assert "Engine errors (recorded): 3" in out
    assert "  listener: 2" in out
    assert "  request_failed: 1" in out

    # done-verified latencies: 1000, 3000, 700 -> median 1000, mean 1567, max 3000
    assert "  done-verified: n=3 median=1000 ms mean=1567 ms max=3000 ms" in out
    assert "  done-unverified: n=1 median=2000 ms mean=2000 ms max=2000 ms" in out
    assert "  blocked: n=1 median=500 ms mean=500 ms max=500 ms" in out
    assert "  error: n=1 median=250 ms mean=250 ms max=250 ms" in out
    assert "  stopped: n=1 median=100 ms mean=100 ms max=100 ms" in out

    assert "Log lines:" in out and "3 malformed skipped" in out and "1 blank" in out
    assert "Details and transcripts: hidden by default" in out
    assert "SECRET" not in out
    assert f"Session: {path.name}" in out
    assert str(tmp_path) not in out
    assert str(path.parent) not in out


def test_default_report_hides_parent_directories_for_single_session(tmp_path, capsys):
    nested = tmp_path / "Users" / "example-user" / "logs" / "sessions"
    nested.mkdir(parents=True)
    path = write_jsonl(nested / "session-20270101-120000-123.jsonl", [
        {"kind": "request", "rid": 1},
        {"kind": "outcome", "rid": 1, "status": "done-verified", "ms": 10.0, "steps": []},
    ])
    assert vtr.main([str(path)]) == 0
    out = capsys.readouterr().out
    assert "Session: session-20270101-120000-123.jsonl" in out
    assert "example-user" not in out
    assert str(tmp_path) not in out
    assert str(nested) not in out


def test_analyze_hides_transcripts_unless_opted_in(tmp_path):
    path = make_fixture(tmp_path)
    hidden = vtr.analyze([path])
    assert hidden.transcripts == []
    assert "SECRET" not in vtr.render(hidden)

    shown = vtr.analyze([path], keep_transcripts=True)
    assert any("SECRET ignored one" in text for _, text in shown.transcripts)
    rendered = vtr.render(shown, show_transcripts=True)
    assert "Local details and transcripts (opt-in):" in rendered
    assert "SECRET ignored one" in rendered
    assert "SECRET dropped while busy" in rendered
    assert "SECRET correction" in rendered
    assert "SECRET request 1" in rendered
    assert "SECRET blocked summary" in rendered
    assert "SECRET question" in rendered
    assert "no command verb or request frame" in rendered
    assert "open: timeout" in rendered
    assert "timeout step: planning" in rendered


def test_show_transcripts_flag_only_affects_stdout(tmp_path, capsys):
    path = make_fixture(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert vtr.main([str(path), "--show-transcripts"]) == 0
    out = capsys.readouterr().out
    assert "SECRET ignored one" in out
    assert "SECRET summary one" in out
    after = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert after == before


def test_latest_default_and_rotation_order(tmp_path, monkeypatch):
    data = tmp_path / "data"
    sessions = data / "logs" / "sessions"
    sessions.mkdir(parents=True)
    old = write_jsonl(sessions / "session-20261231-100000-1.jsonl", [])
    part2 = write_jsonl(sessions / "session-20270101-120000-2.2.jsonl", [])
    part1 = write_jsonl(sessions / "session-20270101-120000-2.1.jsonl", [])
    current = write_jsonl(sessions / "session-20270101-120000-2.jsonl", [])
    for i, path in enumerate((old, current, part1, part2)):
        os.utime(path, (1000 + i, 1000 + i))
    monkeypatch.setenv("GROUNDER_VOICE_DATA_DIR", str(data))
    assert vtr.sessions_dir() == sessions
    assert [p.name for p in vtr.resolve_session()] == [part2.name, part1.name, current.name]
    assert [p.name for p in vtr.resolve_session(str(sessions))] == [part2.name, part1.name, current.name]
    assert [p.name for p in vtr.resolve_session(str(old))] == [old.name]


def test_default_latest_without_rotations(tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    sessions = data / "logs" / "sessions"
    sessions.mkdir(parents=True)
    old = write_jsonl(sessions / "session-old.jsonl", [
        {"kind": "listen", "ev": "ignored", "reason": "no words"}])
    new = write_jsonl(sessions / "session-new.jsonl", [
        {"kind": "listen", "ev": "ignored", "reason": "not a request"}])
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))
    monkeypatch.setenv("GROUNDER_VOICE_DATA_DIR", str(data))
    assert vtr.main([]) == 0
    out = capsys.readouterr().out
    assert "session-new.jsonl" in out
    assert "not a request: 1" in out
    assert "no words" not in out


def test_missing_and_empty_paths_exit_cleanly(tmp_path, capsys, monkeypatch):
    assert vtr.main([str(tmp_path / "nope.jsonl")]) == 2
    err = capsys.readouterr().err
    assert "does not exist" in err
    assert "Traceback" not in err

    empty = tmp_path / "empty"
    empty.mkdir()
    assert vtr.main([str(empty)]) == 2
    err = capsys.readouterr().err
    assert "no session-*.jsonl logs found" in err

    monkeypatch.setenv("GROUNDER_VOICE_DATA_DIR", str(tmp_path / "no-data"))
    assert vtr.main([]) == 2
    assert "no session-*.jsonl logs found" in capsys.readouterr().err


def test_partial_and_malformed_records_do_not_crash(tmp_path, capsys):
    path = write_jsonl(
        tmp_path / "session-partial.jsonl",
        [
            {"kind": "listen"},
            {"kind": "listen", "ev": "ignored"},
            {"kind": "listen", "ev": "interrupt"},
            {"kind": "request", "rid": "abc"},
            {"kind": "outcome", "rid": "abc", "status": None, "ms": "bad", "steps": "not-a-list"},
            {"kind": "outcome", "status": "done-verified", "ms": True, "steps": [None, 3]},
            {"kind": "event", "type": "ask"},
            {"kind": "event", "type": "done", "rid": "abc", "outcome": "done-verified", "ms": 12.5},
            {"kind": "timeout"},
            {"kind": "event", "type": "error"},
        ],
        "{truncated line",
        "42",
        "",
    )
    review = vtr.analyze([path])
    assert review.malformed == 2
    assert review.blank == 1
    assert review.ignored["unknown"] == 1
    assert review.interrupts["unknown"] == 1
    assert review.engine_errors["unknown"] == 1
    assert review.timeouts == 1
    assert len(review.requests) == 2
    assert vtr.main([str(path)]) == 0
    out = capsys.readouterr().out
    assert "2 malformed skipped" in out
    assert "Actions (recorded outcomes): 2 request(s)" in out
    assert "done-verified" in out


def assert_clean_terminal_output(text: str) -> None:
    for ch in text:
        code = ord(ch)
        assert ch == "\n" or (code >= 0x20 and code != 0x7F and not 0x80 <= code <= 0x9F
                              and code not in {0x2028, 0x2029, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
                                               0x2066, 0x2067, 0x2068, 0x2069}), repr(text)


def test_adversarial_freeform_fields_never_reach_default_output(tmp_path, capsys):
    esc = "\x1b"
    path = write_jsonl(
        tmp_path / "session-adversarial.jsonl",
        [
            {"kind": "listen", "ev": "ignored", "reason": f"SECRET_REASON{esc}[31m",
             "detail": "SECRET_DETAIL\n\t\x07", "heard": "SECRET_HEARD\r\n\x1b[2J"},
            {"kind": "listen", "ev": "dropped", "reason": "SECRET_DROP", "text": "SECRET_DROP_TEXT"},
            {"kind": "listen", "ev": "interrupt", "verdict": {"kind": "SECRET_KIND"},
             "heard": "SECRET_INTERRUPT\x1b[0m"},
            {"kind": "listen", "ev": "SECRET_EV", "text": "SECRET_EV_TEXT"},
            {"kind": "request", "rid": 1, "text": "SECRET_REQUEST", "heard": "SECRET_HEARD_REQ"},
            {"kind": "outcome", "rid": 1, "status": "SECRET_STATUS", "ms": 100.0,
             "summary": "SECRET_SUMMARY", "evidence": "SECRET_EVIDENCE", "steps": [
                 {"type": "SECRET_TYPE", "ok": False, "error": "SECRET_ERROR\x1b]0;title\x07"},
                 {"type": "open", "ok": False, "error": "SECRET_UI_LABEL\u202e\x9b31m"},
             ]},
            {"kind": "timeout", "rid": 1, "step": "SECRET_TIMEOUT_STEP\u202e", "idle_s": 3},
            {"kind": "event", "type": "error", "code": "SECRET_CODE", "message": "SECRET_MESSAGE"},
            {"kind": "request", "rid": 2, "text": "SECRET_REQUEST2"},
            {"kind": "event", "type": "done", "rid": 2, "outcome": "done SECRET_STATUS", "ms": 50.0},
        ],
        '{"kind": "listen", "SECRET_MALFORMED',
    )
    assert vtr.main([str(path)]) == 0
    default_out = capsys.readouterr().out
    assert "SECRET" not in default_out
    assert esc not in default_out and "\x07" not in default_out and "\r" not in default_out
    assert_clean_terminal_output(default_out)
    # Unknown freeform values collapse into safe categories; arbitrary "done ..." is unknown verification only.
    assert "Actions (recorded outcomes): 2 request(s)" in default_out
    assert "  other: 1" in default_out
    assert "  completed verification unknown: 1" in default_out
    assert "  completed verified: 0" in default_out
    assert "Failed steps (recorded): 2" in default_out
    assert "  open: 1" in default_out
    assert "Engine errors (recorded): 1" in default_out
    assert "WARNING" not in default_out

    assert vtr.main([str(path), "--show-transcripts"]) == 0
    opt_in = capsys.readouterr().out
    assert "SECRET_DETAIL" in opt_in and "SECRET_ERROR" in opt_in
    assert "SECRET_SUMMARY" in opt_in and "SECRET_HEARD" in opt_in
    assert esc not in opt_in and "\x07" not in opt_in and "\r" not in opt_in
    assert "\u202e" not in opt_in and "\x9b" not in opt_in
    assert_clean_terminal_output(opt_in)


def test_zero_recorded_corrections_and_listener_warning(tmp_path, capsys):
    clean = write_jsonl(tmp_path / "session-clean.jsonl", [
        {"kind": "request", "rid": 1, "text": "SECRET"},
        {"kind": "outcome", "rid": 1, "status": "done-verified", "ms": 10.0, "steps": []},
    ])
    assert vtr.main([str(clean)]) == 0
    out = capsys.readouterr().out
    assert "Actions corrected while acting (recorded, correction events only): 0" in out
    assert "WARNING" not in out

    lossy = write_jsonl(tmp_path / "session-lossy.jsonl", [
        {"kind": "event", "type": "error", "code": "listener", "message": "boom"},
    ])
    assert vtr.main([str(lossy)]) == 0
    out = capsys.readouterr().out
    assert "Actions corrected while acting (recorded, correction events only): 0" in out
    assert "WARNING: 1 listener error(s) recorded" in out
    assert "may be incomplete" in out


def test_mixed_interrupts_and_completion_statuses_are_counted_separately(tmp_path, capsys):
    path = write_jsonl(tmp_path / "session-mixed.jsonl", [
        {"kind": "listen", "ev": "interrupt", "verdict": {"kind": "correction"}},
        {"kind": "listen", "ev": "interrupt", "verdict": {"kind": "correction"}},
        {"kind": "listen", "ev": "interrupt", "verdict": {"kind": "stop"}},
        {"kind": "listen", "ev": "interrupt", "verdict": {"kind": "hold"}},
        {"kind": "listen", "ev": "interrupt", "verdict": {"kind": "resume"}},
        {"kind": "listen", "ev": "interrupt", "verdict": {"kind": "addition"}},
        {"kind": "request", "rid": 1},
        {"kind": "outcome", "rid": 1, "status": "done-verified", "ms": 100.0, "steps": []},
        {"kind": "request", "rid": 2},
        {"kind": "outcome", "rid": 2, "status": "done-unverified", "ms": 200.0, "steps": []},
        {"kind": "request", "rid": 3},
        {"kind": "outcome", "rid": 3, "status": "done-unverified", "ms": 300.0, "steps": []},
        {"kind": "request", "rid": 4},
        {"kind": "outcome", "rid": 4, "status": "done", "ms": 400.0, "steps": []},
        {"kind": "request", "rid": 5},
        {"kind": "outcome", "rid": 5, "status": "done-weird-extra", "ms": 500.0, "steps": []},
        {"kind": "request", "rid": 6},
        {"kind": "event", "type": "done", "rid": 6, "ms": 600.0},
        {"kind": "request", "rid": 7},
        {"kind": "outcome", "rid": 7, "status": "blocked", "ms": 700.0, "steps": []},
    ])
    review = vtr.analyze([path])
    assert review.interrupts == {"correction": 2, "stop": 1, "hold": 1, "resume": 1, "addition": 1}
    assert vtr.main([str(path)]) == 0
    out = capsys.readouterr().out
    assert "Interrupts while acting (recorded): 6" in out
    assert "  correction: 2" in out
    assert "  stop: 1" in out
    assert "  hold: 1" in out
    assert "  resume: 1" in out
    assert "  addition: 1" in out
    assert "Actions corrected while acting (recorded, correction events only): 2" in out
    assert "Actions (recorded outcomes): 7 request(s)" in out
    assert "  completed verified: 1" in out
    assert "  completed unverified: 2" in out
    assert "  completed verification unknown: 3" in out
    assert "  failed: 1" in out
    assert "  done-weird-extra" not in out


def test_cli_script_runs_offline_with_stdlib_only(tmp_path):
    path = make_fixture(tmp_path)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "voice_trial_review.py"), str(path)],
        capture_output=True, text=True, timeout=30,
        env={**os.environ, "GROUNDER_VOICE_DATA_DIR": str(tmp_path / "unused")},
    )
    assert proc.returncode == 0, proc.stderr
    assert "Ignored speech (recorded): 4" in proc.stdout
    assert "SECRET" not in proc.stdout
