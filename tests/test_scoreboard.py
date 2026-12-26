from __future__ import annotations

import json
from pathlib import Path

import pytest

from demo.cli_report import write_results
from demo.scoreboard import ScoreboardError, atomic_write_text, join_official_scores, read_scores, validate_expected_attempts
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


def test_web_report_is_provisional_then_uses_official_nine_of_twelve(tmp_path: Path):
    logs = tmp_path / "logs"
    logs.mkdir()
    for i in range(12):
        (logs / f"run-{i}.json").write_text(json.dumps(attempt(f"run-{i}", harness=True)))
    provisional = write_results(tmp_path)
    assert "PROVISIONAL" in provisional
    assert "harness completion, not official task success" in provisional
    assert all(r["outcome_source"] == "provisional_harness"
               for r in map(json.loads, (tmp_path / "runs.jsonl").read_text().splitlines()))

    write_scores(tmp_path / "scores.jsonl", [
        {"run": f"run-{i}", "score": int(i < 9), "status": "success" if i < 9 else "failure"}
        for i in range(12)
    ])
    final = write_results(tmp_path)
    assert "PROVISIONAL" not in final
    assert "75% (9/12)" in final
    assert "100% (12/12)" not in final
    assert "harness pass / official fail: 3" in final
    public = list(map(json.loads, (tmp_path / "runs.jsonl").read_text().splitlines()))
    assert sum(r["success"] for r in public) == 9
    assert all(r["harness_success"] for r in public)


def test_non_webarena_report_keeps_harness_behavior(tmp_path: Path):
    (tmp_path / "logs").mkdir()
    record = dict(attempt("a", harness=True), task_id="shop-1")
    (tmp_path / "logs/a.json").write_text(json.dumps(record))
    assert "PROVISIONAL" not in write_results(tmp_path)
    public = json.loads((tmp_path / "runs.jsonl").read_text())
    assert public["success"] is True
    assert "outcome_source" not in public


def test_expected_coverage_detects_absent_tasks_arms_and_duplicates():
    record = attempt("a", harness=True, arm="grounder")
    with pytest.raises(ScoreboardError, match="missing=.*wa-2"):
        validate_expected_attempts([record], ["wa-1", "wa-2"], ["agent"], ["grounder", "pw-mcp"])
    with pytest.raises(ScoreboardError, match="duplicate=.*wa-1"):
        validate_expected_attempts([record, dict(record, _run_id="b")], ["wa-1"], ["agent"], ["grounder"])
    # Existing other selections are permitted during resume.
    validate_expected_attempts([record, dict(record, task_id="wa-2")], ["wa-1"], ["agent"], ["grounder"])


@pytest.mark.parametrize("score,status", [(None, "success"), (float("nan"), "success"),
                                         (float("inf"), "success"), (2, "success"),
                                         (True, "success"), (1, ""), (0, "eval_error: broken")])
def test_invalid_official_scores_fail_closed(tmp_path: Path, score, status):
    path = tmp_path / "scores.jsonl"
    write_scores(path, [{"run": "a", "score": score, "status": status}])
    with pytest.raises(ScoreboardError, match="invalid official"):
        read_scores(path)


def test_atomic_publish_preserves_previous_file_on_failure(tmp_path: Path, monkeypatch):
    import demo.scoreboard as scoreboard

    path = tmp_path / "results.md"
    path.write_text("previous")

    def fail_replace(*args):
        raise OSError("simulated publication failure")

    monkeypatch.setattr(scoreboard.os, "replace", fail_replace)
    with pytest.raises(OSError, match="publication failure"):
        atomic_write_text(path, "replacement")
    assert path.read_text() == "previous"
    assert list(tmp_path.iterdir()) == [path]
