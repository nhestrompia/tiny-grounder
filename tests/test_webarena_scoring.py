from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from demo.scoreboard import ScoreboardError
from tools import webarena


def write_attempt(out: Path, run: str = "run-a", *, answer: str = '{"answer": "test"}', har: bool = True):
    logs = out / "logs"
    logs.mkdir(exist_ok=True)
    (logs / f"{run}.json").write_text(json.dumps({
        "task_id": "wa-1", "agent": "agent", "arm": "grounder", "repeat": 0, "answer": answer,
    }))
    if har:
        (logs / f"{run}.har").write_text("{}")


def evaluator_output(monkeypatch, stdout: str, returncode: int = 0):
    monkeypatch.setattr(webarena.subprocess, "run", lambda *a, **k: SimpleNamespace(
        stdout=stdout, stderr="evaluator error", returncode=returncode,
    ))


@pytest.mark.parametrize("output,code,message", [
    ("", 0, "missing official"),
    ('{"run":"run-a","score":1,"status":"success"}\n' * 2, 0, "duplicate official"),
    ('{"run":"unknown","score":1,"status":"success"}\n', 0, "unexpected official"),
    ('{"run":"run-a","score":0,"status":"eval_error: broken"}\n', 0, "invalid official status"),
    ('{"run":"run-a","status":"success"}\n', 0, "invalid official score"),
    ('{"run":"run-a","score":1,"status":"success"}\n', 1, "failed with exit"),
])
def test_scorer_rejects_incomplete_or_invalid_results_without_publishing(tmp_path, monkeypatch, output, code, message):
    write_attempt(tmp_path)
    previous = tmp_path / "scores.jsonl"
    previous.write_text("previous scores\n")
    evaluator_output(monkeypatch, output, code)
    with pytest.raises((SystemExit, ScoreboardError), match=message):
        webarena.cmd_score(argparse.Namespace(out=str(tmp_path)))
    assert previous.read_text() == "previous scores\n"


def test_scorer_preserves_intentional_unparseable_and_no_har_outcomes(tmp_path, monkeypatch):
    write_attempt(tmp_path, "unparseable", answer="I could not finish")
    write_attempt(tmp_path, "missing-har", har=False)
    write_attempt(tmp_path, "evaluated")
    evaluator_output(monkeypatch, 'evaluator progress\n{"run":"evaluated","score":0,"status":"failure"}\n')
    webarena.cmd_score(argparse.Namespace(out=str(tmp_path)))
    rows = {r["run"]: r for r in map(json.loads, (tmp_path / "scores.jsonl").read_text().splitlines())}
    assert rows["unparseable"]["status"] == "no_parseable_answer"
    assert rows["missing-har"]["status"] == "no_har"
    assert rows["evaluated"]["status"] == "failure"
    assert all(r["score"] == 0 for r in rows.values())


def test_scorer_requires_selected_cells_even_when_absent_from_both_logs_and_scores(tmp_path, monkeypatch):
    write_attempt(tmp_path)

    def unexpected_evaluation(*args, **kwargs):
        pytest.fail("coverage must fail before invoking the evaluator")

    monkeypatch.setattr(webarena.subprocess, "run", unexpected_evaluation)
    with pytest.raises(ScoreboardError, match="missing=.*wa-2"):
        webarena.cmd_score(argparse.Namespace(out=str(tmp_path), tasks=["wa-1", "wa-2"],
                                            agents=["agent"], arms=["grounder", "pw-mcp"]))
    assert not (tmp_path / "scores.jsonl").exists()


def test_scorer_rejects_no_attempts(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="no WebArena attempt logs"):
        webarena.cmd_score(argparse.Namespace(out=str(tmp_path)))


def test_scorer_binds_new_launch_and_replaces_prior_har(tmp_path, monkeypatch):
    write_attempt(tmp_path)
    path = tmp_path / "logs/run-a.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "launch_id": "current"}))
    (tmp_path / "logs/current.net.jsonl").write_text('{"url": "fresh"}\n')
    evaluator_output(monkeypatch, '{"run":"run-a","score":1,"status":"success"}\n')
    webarena.cmd_score(argparse.Namespace(out=str(tmp_path)))
    score = json.loads((tmp_path / "scores.jsonl").read_text())
    assert score["launch_id"] == "current"
    assert json.loads(path.with_suffix(".har").read_text())["log"]["entries"] == [{"url": "fresh"}]


@pytest.mark.parametrize("trace", [None, ""])
def test_stale_har_does_not_count_for_a_new_launch_without_traffic(tmp_path, monkeypatch, trace):
    write_attempt(tmp_path)
    path = tmp_path / "logs/run-a.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "launch_id": "current"}))
    if trace is not None:
        (tmp_path / "logs/current.net.jsonl").write_text(trace)

    def evaluate(*args, **kwargs):
        assert json.loads(kwargs["input"]) == []
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    monkeypatch.setattr(webarena.subprocess, "run", evaluate)
    webarena.cmd_score(argparse.Namespace(out=str(tmp_path)))
    score = json.loads((tmp_path / "scores.jsonl").read_text())
    assert score["har"] is False
    assert score["status"] == "no_har"
    assert score["score"] == 0
