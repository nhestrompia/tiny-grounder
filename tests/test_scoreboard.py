from __future__ import annotations

import json
from pathlib import Path

import pytest

from demo.cli_report import write_results
from demo.scoreboard import ScoreboardError, join_official_scores, read_scores
from tools.webarena_smoke16 import EXPECTED_SMOKE16, smoke16_arm_totals


def attempt(run: str, *, harness: bool, arm: str = "grounder-mcp", input_tokens: int = 100) -> dict:
    return {
        "_run_id": run,
        "task_id": "wa-1",
        "agent": "agent",
        "arm": arm,
        "success": harness,
        "tool_calls": 3,
        "tool_errors": 1,
        "tool_chars": 50,
        "input_tokens": input_tokens,
        "cache_read_tokens": 60,
        "cache_creation_tokens": 10,
        "done_called": True,
        "wall_seconds": 1.0,
        "image_bytes": 0,
        "output_tokens": 10,
        "grounding_ms": 0.0,
    }


def write_scores(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_official_join_replaces_harness_success_and_reports_token_parts():
    records = [attempt("a", harness=True), attempt("b", harness=False, input_tokens=200)]
    scores = {
        "a": {"run": "a", "score": 0.0, "status": "failure"},
        "b": {"run": "b", "score": 1.0, "status": "success"},
    }
    joined = join_official_scores(records, scores)
    assert [row["success"] for row in joined] == [False, True]
    assert [row["harness_success"] for row in joined] == [True, False]
    assert joined[0]["official_status"] == "failure"


def test_official_join_fails_on_missing_duplicate_and_unjoined_scores(tmp_path: Path):
    score_path = tmp_path / "scores.jsonl"
    write_scores(score_path, [{"run": "a", "score": 1}, {"run": "a", "score": 1}])
    with pytest.raises(ScoreboardError, match="duplicate official"):
        read_scores(score_path)

    with pytest.raises(ScoreboardError, match="missing official score"):
        join_official_scores([attempt("a", harness=True)], {})
    with pytest.raises(ScoreboardError, match="do not match any attempt"):
        join_official_scores([attempt("a", harness=True)], {"a": {"run": "a", "score": 1}, "extra": {"run": "extra", "score": 1}})


def test_results_generation_requires_and_renders_official_scoreboard(tmp_path: Path):
    logs = tmp_path / "logs"
    logs.mkdir()
    record = attempt("run-a", harness=False)
    record.pop("_run_id")
    (logs / "run-a.json").write_text(json.dumps(record), encoding="utf-8")
    (tmp_path / "scores.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(ScoreboardError, match="missing official score"):
        write_results(tmp_path)

    write_scores(tmp_path / "scores.jsonl", [{"run": "run-a", "score": 1.0, "status": "success"}])
    write_results(tmp_path)
    text = (tmp_path / "results.md").read_text(encoding="utf-8")
    assert "## Official scoreboard" in text
    assert "| run-a | wa-1 | agent | grounder-mcp | 1 | 0 | success |" in text
    assert "uncached input" in text
    assert "harness pass / official fail: 0" in text
    assert "harness fail / official pass: 1: run-a" in text


def test_frozen_smoke16_official_totals_match_reviewed_truth():
    if not Path("runs/webarena/smoke16/scores.jsonl").exists():
        pytest.skip("requires ignored runs/webarena/smoke16 artifacts")
    assert smoke16_arm_totals(Path("runs/webarena/smoke16")) == EXPECTED_SMOKE16
