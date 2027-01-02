"""Regression gates must account for every scheduled attempt, including unsuccessful ones."""

import json
from pathlib import Path

import pytest

from tools import readme_bench as bench


def attempts(suite):
    return [
        dict(agent=bench.AGENT, model="claude-haiku-5-5", valid=True, checker_ok=True, done_called=True,
             arm="grounder" if suite == "web" else "tiny-grounder", task_id=task, repeat=repeat,
             launch_id=f"{task}-{repeat}", mcp_ready=True, wall_seconds=10.0, cost_usd=0.004,
             input_tokens=100_000, tool_calls=8, success=True, timed_out=False)
        for task in bench.TASKS[suite].split() for repeat in range(bench.REPEATS[suite])
    ]


@pytest.mark.parametrize("suite,size", [("web", 33), ("mac", 78), ("world", 58), ("win", 42)])
def test_frozen_schedules(suite, size):
    rows = attempts(suite)
    assert len(rows) == size
    assert bench.measure(suite, rows).successes == size
    with pytest.raises(ValueError):
        bench.measure(suite, rows[:-1])
    with pytest.raises(ValueError):
        bench.measure(suite, rows[:-1] + [dict(rows[0], launch_id="new")])
    if suite != "web":
        filename = {"mac": "macapps/tasks", "world": "macapps/macosworld", "win": "winapps/devset"}[suite]
        tasks = json.loads(Path(f"demo/{filename}.json").read_text(encoding="utf-8"))["tasks"]
        available = {task["id"] for task in tasks if task.get("available", True)}
        assert set(bench.TASKS[suite].split()) <= available


@pytest.mark.parametrize("invalid", [
    {"valid": False}, {"agent": "unrelated"}, {"model": "wrong"}, {"arm": "wrong"},
    {"mcp_ready": False}, {"checker_ok": False}, {"done_called": False}, {"launch_id": ""},
    {"cost_usd": None}, {"input_tokens": -1}, {"wall_seconds": float("nan")}, {"tool_calls": True},
    {"input_tokens": 1.5}, {"tool_calls": 0.1}, {"launch_id": " "}, {"launch_id": True},
    {"foreign_tools": ["shell"]}, {"policy_violations": ["blocked"]}, {"timed_out": True},
    {"agent_error": "invalid response"}, {"usage_incomplete": True},
])
def test_bad_attempt_cannot_pass(invalid):
    rows = attempts("win")
    rows[0].update(invalid)
    with pytest.raises(ValueError):
        bench.measure("win", rows)


def test_desktop_results_preserve_non_ascii_checker_details(tmp_path):
    folder = tmp_path / "world"
    folder.mkdir()
    row = dict(attempts("world")[0], checker_message="UI text 日本語")
    (folder / "results.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    assert bench.load_suite(tmp_path, "world") == [row]


def test_failed_attempt_is_in_denominator_and_cost():
    rows = attempts("win")
    rows[0].update(success=False, checker_ok=False, timed_out=True, wall_seconds=300, tool_calls=50)
    assert bench.measure("win", rows) == bench.Metrics(41, 10, 0.004, 100_000, 9)


def test_gate_compares_each_metric_before_display_rounding():
    baseline = bench.BASELINES["mac"]
    assert not bench.missed_limits("mac", baseline)
    for field in baseline._fields:
        changed = baseline._replace(**{field: getattr(baseline, field) + (-1 if field == "successes" else 0.00001)})
        assert bench.missed_limits("mac", changed) == [field]


def test_web_requires_official_score_join_and_distinct_launches(tmp_path):
    for index in range(3):
        folder = tmp_path / f"web-{index + 1}"
        (folder / "logs").mkdir(parents=True)
        scores = []
        for record in attempts("web"):
            if record["repeat"] != index:
                continue
            record.update(repeat=0, grounder_binder="none", grounder_context="off", replay=False,
                          config="grounder-mcp", ranker="grounder", grounder_answer_format="off")
            task = record["task_id"]
            (folder / "logs" / f"{task}.json").write_text(json.dumps(record))
            scores.append(json.dumps(dict(task=task, run=task, launch_id=record["launch_id"], status="failure", score=0, har=True,
                                          agent=bench.AGENT, arm="grounder")))
        (folder / "scores.jsonl").write_text("\n".join(scores))
    rows = bench.load_suite(tmp_path, "web")
    assert bench.measure("web", rows).successes == 0
    rows[-1]["launch_id"] = rows[0]["launch_id"]
    with pytest.raises(ValueError, match="reused"):
        bench.measure("web", rows)
    log = folder / "logs" / f"{task}.json"
    original = json.loads(log.read_text())
    for changed in ({"config": "other"}, {"grounder_answer_format": "on"}, {"replay": True}):
        log.write_text(json.dumps({**original, **changed}))
        with pytest.raises(ValueError, match="incompatible run settings"):
            bench.load_suite(tmp_path, "web")
    log.write_text(json.dumps(original))
    invalid = dict(json.loads(scores[-1]), har="false")
    (folder / "scores.jsonl").write_text("\n".join([*scores[:-1], json.dumps(invalid)]))
    with pytest.raises(ValueError, match="missing HAR"):
        bench.load_suite(tmp_path, "web")
    stale = dict(json.loads(scores[-1]), launch_id="previous")
    (folder / "scores.jsonl").write_text("\n".join([*scores[:-1], json.dumps(stale)]))
    with pytest.raises(ValueError, match="different launch"):
        bench.load_suite(tmp_path, "web")
    (folder / "scores.jsonl").write_text("\n".join(scores[:-1]))
    with pytest.raises(ValueError, match="missing official"):
        bench.load_suite(tmp_path, "web")
