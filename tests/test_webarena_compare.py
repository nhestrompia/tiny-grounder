from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "runs/webarena/compare/run.sh"

# Only the external commands are faked. The script's retry/resume flow, scoring validation and reporting run
# normally against temporary artifacts; no evaluator environment, browser, Docker or VM is used.
UV_STUB = r'''
import argparse
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.environ["TEST_REPO"])
args = sys.argv[1:]
if "-m" not in args:
    python = args.index("python")
    os.execv(sys.executable, [sys.executable, *args[python + 1:]])
module = args[args.index("-m") + 1]
args = args[args.index("-m") + 2:]
out = Path(os.environ["OUT"])
mode = os.environ.get("TEST_MODE", "success")
with (out / "events.jsonl").open("a") as f:
    f.write(json.dumps({"module": module, "args": args}) + "\n")
if module == "tools.webarena_smoke16":
    raise SystemExit(1 if mode == "reset-failure" else 0)
if module == "demo.cli_bench":
    task = args[args.index("--tasks") + 1]
    agent = args[args.index("--agents") + 1]
    arm = args[args.index("--arms") + 1].split("=")[0]
    rid = f"{agent.replace(':', '-')}__{arm}__{task}__0"
    record = dict(task_id=task, agent=agent, arm=arm, repeat=0, success=True, done_called=True,
                  wall_seconds=1, tool_calls=1, tool_errors=0, tool_chars=10, image_bytes=0,
                  mcp_ready=True, answer='{"answer":"test"}', agent_error="rate limit" if mode in ("retry", "interrupted") else "")
    if mode in ("auth", "auth-billed"):
        record.update(agent_error="Failed to authenticate: this login reached its time limit and cannot be renewed.",
                      launch_id=rid + "__auth", input_tokens=0, output_tokens=0, tool_calls=0,
                      zero_usage_confirmed=True, cost_usd=0)
        if mode == "auth-billed":
            record.update(input_tokens=12, cost_usd=0.01)
    if mode == "retry":
        record.update(launch_id=rid + "__refused", input_tokens=0, output_tokens=0, tool_calls=0,
                      zero_usage_confirmed=True, cost_usd=0)
    if mode == "interrupted":
        record.update(input_tokens=5000, output_tokens=100, tool_calls=3)
    if mode == "billed-startup":
        record.update(mcp_ready=False, input_tokens=5000, output_tokens=100, tool_calls=0, cost_usd=0.01)
    if mode == "truncated":
        event = dict(type="assistant", error="rate_limit", is_api_error_message=True, api_error_status=429)
        (out / "logs" / (rid + "__launch.agent.jsonl")).write_text(json.dumps(event))
        record.update(agent_error="no result event", mcp_ready=False, launch_id=rid + "__launch")
    (out / "logs" / (rid + ".json")).write_text(json.dumps(record))
    (out / "logs" / (rid + ".har")).write_text("{}")
    from demo.cli_report import write_results
    write_results(out)
elif module == "tools.webarena":
    if mode == "score-failure":
        raise SystemExit(3)
    from tools import webarena
    def evaluate(*a, **kwargs):
        jobs = json.loads(kwargs["input"])
        return SimpleNamespace(returncode=0, stderr="", stdout="\n".join(json.dumps({
            "run": job["run"], "score": int(job["task_id"] == 1), "status": "evaluated"
        }) for job in jobs))
    webarena.subprocess.run = evaluate
    webarena.main(args)
elif module == "demo.cli_report":
    if mode == "report-failure" and (out / "scores.jsonl").exists():
        raise SystemExit(4)
    from demo.cli_report import write_results
    write_results(out)
else:
    raise AssertionError(module)
'''


def run_compare(tmp_path: Path, mode="success", *, tasks="wa-1 wa-2", arms="grounder pw-mcp"):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    uv = bin_dir / "uv"
    uv.write_text(f"#!{sys.executable}\n" + UV_STUB)
    uv.chmod(0o755)
    sleep = bin_dir / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n")
    sleep.chmod(0o755)
    out = tmp_path / "output"
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", OUT=str(out), TASKS=tasks,
               ARMS_LIST=arms, AGENT="claude:test", TEST_REPO=str(REPO), TEST_MODE=mode)
    result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    return result, out


def test_compare_scores_then_regenerates_official_report(tmp_path):
    result, out = run_compare(tmp_path)
    assert result.returncode == 0, result.stderr
    report = (out / "results.md").read_text()
    assert "PROVISIONAL" not in report
    assert "50% (1/2)" in report
    assert "100% (2/2)" not in report
    assert "## Official scoreboard" in report
    log = (out / "compare.log").read_text()
    assert "COMPARE_ALL_DONE" in log
    events = list(map(json.loads, (out / "events.jsonl").read_text().splitlines()))
    assert [e["module"] for e in events[-2:]] == ["tools.webarena", "demo.cli_report"]
    score_args = events[-2]["args"]
    assert score_args[score_args.index("--tasks") + 1:score_args.index("--agents")] == ["wa-1", "wa-2"]
    assert score_args[score_args.index("--arms") + 1:] == ["grounder", "pw-mcp"]
    # Resume skips all attempts but still scores and republishes the final report.
    events_before = len(events)
    env = dict(os.environ, PATH=f"{tmp_path / 'bin'}:{os.environ['PATH']}", OUT=str(out), TASKS="wa-2",
               ARMS_LIST="pw-mcp", AGENT="claude:test", TEST_REPO=str(REPO), TEST_MODE="success")
    resumed = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert resumed.returncode == 0, resumed.stderr
    events = list(map(json.loads, (out / "events.jsonl").read_text().splitlines()))
    assert len(events) == events_before + 3
    assert "SKIP_EXISTING claude-test__pw-mcp__wa-2__0" in (out / "compare.log").read_text()


@pytest.mark.parametrize("mode,marker", [("score-failure", "SCORE_FAILED"), ("report-failure", "REPORT_FAILED")])
def test_compare_does_not_report_completion_after_failure(tmp_path, mode, marker):
    result, out = run_compare(tmp_path, mode, tasks="wa-1", arms="grounder")
    assert result.returncode != 0
    log = (out / "compare.log").read_text()
    assert marker in log
    assert "COMPARE_ALL_DONE" not in log
    if mode == "score-failure":
        assert "PROVISIONAL" in (out / "results.md").read_text()


def test_compare_exits_after_all_rate_limit_retries(tmp_path):
    result, out = run_compare(tmp_path, "retry", tasks="wa-1", arms="grounder")
    assert result.returncode != 0
    log = (out / "compare.log").read_text()
    assert log.count("LIMIT_HIT") == 12
    assert len(list((out / "limited").glob("attempt.*/*.json"))) == 12
    assert "RETRIES_EXHAUSTED" in log
    assert "COMPARE_ALL_DONE" not in log
    assert not (out / "scores.jsonl").exists()


@pytest.mark.parametrize("mode,first_exit,resume_exit", [
    ("interrupted", 2, 0), ("truncated", 2, 2), ("billed-startup", 1, 1),
])
def test_preserve_work_across_resume(tmp_path, mode, first_exit, resume_exit):
    result, out = run_compare(tmp_path, mode, tasks="wa-1", arms="grounder")
    assert result.returncode == first_exit, result.stderr
    log, = (out / "logs").glob("*.json")
    original = log.read_bytes()
    resumed, _ = run_compare(tmp_path, tasks="wa-1", arms="grounder")
    assert resumed.returncode == resume_exit, resumed.stderr
    if resume_exit:
        assert not (out / "scores.jsonl").exists()
    assert log.read_bytes() == original
    assert (out / "events.jsonl").read_text().count("demo.cli_bench") == 1


@pytest.mark.parametrize("failure", [{"mcp_ready": False}, {"agent_error": "rate limit"}])
def test_resume_replaces_infrastructure_failures(tmp_path, failure):
    result, out = run_compare(tmp_path, tasks="wa-1", arms="grounder")
    assert result.returncode == 0
    record = next((out / "logs").glob("*.json"))
    record.write_text(json.dumps({**json.loads(record.read_text()), **failure, "launch_id": "refused",
                                  "input_tokens": 0, "output_tokens": 0, "tool_calls": 0,
                                  "zero_usage_confirmed": True, "cost_usd": 0}))
    resumed, _ = run_compare(tmp_path, tasks="wa-1", arms="grounder")
    assert resumed.returncode == 0
    assert len(list((out / "limited").glob(f"attempt.*/{record.name}"))) == 1
    fresh = json.loads(record.read_text())
    assert fresh["mcp_ready"] and not fresh["agent_error"]


def test_resume_reset_failure_invalidates_prior_report(tmp_path):
    result, out = run_compare(tmp_path, tasks="wa-1", arms="grounder")
    assert result.returncode == 0
    resumed, _ = run_compare(tmp_path, "reset-failure", arms="grounder")
    assert resumed.returncode != 0
    assert not (out / "scores.jsonl").exists()
    assert not (out / "results.md").exists()
    assert not (out / "runs.jsonl").exists()
    assert "Official scoreboard" in (out / "previous/results.md").read_text()


def test_corrupt_resume_cannot_leave_official_results_visible(tmp_path):
    result, out = run_compare(tmp_path, tasks="wa-1", arms="grounder")
    assert result.returncode == 0
    record = next((out / "logs").glob("*.json"))
    record.write_text("{")
    resumed, _ = run_compare(tmp_path, "reset-failure", tasks="wa-1", arms="grounder")
    assert resumed.returncode != 0
    assert record.read_text() == "{"
    assert "UNVERIFIED_ATTEMPT" in (out / "compare.log").read_text()
    assert not any((out / name).exists() for name in ("results.md", "scores.jsonl", "runs.jsonl"))


def test_orphaned_launch_evidence_blocks_replacement(tmp_path):
    logs = tmp_path / "output" / "logs"
    logs.mkdir(parents=True)
    trace = logs / "claude-test__grounder__wa-1__0__launch.agent.jsonl"
    trace.write_text("{}")
    result, out = run_compare(tmp_path, tasks="wa-1", arms="grounder")
    assert result.returncode == 1
    assert trace.read_text() == "{}"
    assert not (out / "events.jsonl").exists()


@pytest.mark.parametrize("mode", ["auth", "auth-billed"])
def test_auth_failure_stops_and_resume_preserves_work(tmp_path, mode):
    result, out = run_compare(tmp_path, mode, tasks="wa-1", arms="grounder pw-mcp")
    assert result.returncode == 2
    log = (out / "compare.log").read_text()
    assert "AUTH_FAILED" in log and "LIMIT_HIT" not in log and "COMPARE_ALL_DONE" not in log
    record, = (out / "logs").glob("*.json")
    original = record.read_bytes()
    resumed, _ = run_compare(tmp_path, tasks="wa-1", arms="grounder")
    assert resumed.returncode == 0
    if mode == "auth":
        assert next((out / "limited").glob("attempt.*/*.json")).read_bytes() == original
        assert record.read_bytes() != original
    else:
        assert record.read_bytes() == original


def test_auth_words_in_task_data_do_not_stop(tmp_path):
    result, out = run_compare(tmp_path, tasks="wa-1", arms="grounder")
    assert result.returncode == 0
    record, = (out / "logs").glob("*.json")
    data = json.loads(record.read_text())
    data["answer"] = "Failed to authenticate"
    record.write_text(json.dumps(data))
    result, _ = run_compare(tmp_path, tasks="wa-1", arms="grounder")
    assert result.returncode == 0
    assert "AUTH_FAILED" not in (out / "compare.log").read_text()


def test_billed_auth_failure_without_mcp_readiness_cannot_be_scored_on_resume(tmp_path):
    result, out = run_compare(tmp_path, "auth-billed", tasks="wa-1", arms="grounder")
    assert result.returncode == 2
    record, = (out / "logs").glob("*.json")
    data = json.loads(record.read_text())
    data["mcp_ready"] = False
    record.write_text(json.dumps(data))
    original = record.read_bytes()
    resumed, _ = run_compare(tmp_path, tasks="wa-1", arms="grounder")
    assert resumed.returncode == 2
    assert record.read_bytes() == original
    assert not (out / "scores.jsonl").exists()
