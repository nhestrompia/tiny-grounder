import json
from contextlib import contextmanager

import pytest

from tools import canary
from tools.canary import Attempt, Prepared, Task, run_task, summarize
from tools.canary_web import ACTIVE_IDS, load_configs, response_matches, route_matches


def test_task_registry_has_five_active_tasks_per_surface():
    specs = canary.task_set()
    assert len({task.id for task in specs}) == len(specs) == 20
    for surface in ("web", "macos", "windows"):
        assert sum(task.surface == surface and task.status != "pending" for task in specs) == 5
    assert sum(task.status == "pending" for task in specs) == 5
    assert all(task.status == "not-live-verified" for task in specs if task.surface == "windows")
    assert len(ACTIVE_IDS) == 5


def test_cli_dry_run_uses_no_agent_and_runs_both_verifier_controls(tmp_path, monkeypatch):
    from tools import canary_desktop

    events = []

    @contextmanager
    def setup(task, *_):
        events.append(("setup", task.id))
        try:
            def verify(attempt):
                events.append(("verify", attempt.answer))
                return attempt.answer == "solved"

            yield Prepared("prompt", verify, lambda: Attempt(answer="solved"), "fake")
        finally:
            events.append(("cleanup", task.id))

    def forbidden(*_, **__):
        pytest.fail("a dry run started an agent")

    (tmp_path / "runs").mkdir()
    monkeypatch.setattr(canary, "REPO", tmp_path)
    monkeypatch.setattr(canary_desktop, "prepare_desktop", setup)
    monkeypatch.setattr(canary, "run_arm", forbidden)
    assert canary.main(["--dry-run", "--task", "mac-fixture"]) == 0
    result, summary = [json.loads(line) for line in next(tmp_path.rglob("results.jsonl")).read_text().splitlines()]
    assert events == [("setup", "mac-fixture"), ("verify", None), ("verify", "solved"), ("cleanup", "mac-fixture")]
    assert result["untouched_rejected"] and result["oracle_accepted"]
    assert result["verified_success"] is None
    assert summary["attempts"] == 0


def test_dry_run_fails_when_the_start_already_passes():
    @contextmanager
    def setup(_):
        yield Prepared("prompt", lambda _: True, lambda: Attempt(done=True), "fake")

    row = run_task(Task("task", "macos", "fake", "fake"), setup, None, "tiny-grounder")
    assert row["status"] == "failed"
    assert row["untouched_rejected"] is False


def test_runner_verifies_attempts_and_counts_failed_tokens_without_counting_pending():
    task = Task("task", "web", "fake", "fake")

    @contextmanager
    def setup(_):
        yield Prepared("prompt", lambda attempt: attempt.answer == "oracle", lambda: Attempt(), "fake")

    arm = "pw-mcp"
    good = run_task(task, setup, lambda *_: Attempt("oracle", done=True, input_tokens=20, tool_calls=2), arm)
    bad = run_task(task, setup, lambda *_: Attempt("oracle", input_tokens=30, tool_calls=3,
                                                 failure_class="bad budget compression"), arm)
    pending = run_task(Task("pending", "web", "fake", "fake", "pending"), setup, None, arm)
    assert (good["verified_success"], good["input_tokens_per_success"], good["tool_calls"]) == (True, 20, 2)
    assert (bad["verified_success"], bad["failure_class"], bad["failure_class_source"]) == (
        False, "bad budget compression", "reviewed",
    )
    assert pending["status"] == "pending"
    totals = summarize([good, bad, pending], arm)
    assert (totals["verified_successes"], totals["input_tokens_per_success"]) == (1, 50)
    assert totals["failure_classes"]["bad budget compression"] == 1
    assert summarize([good, {**bad, "input_tokens": None}], arm)["input_tokens_per_success"] is None


def test_arm_error_cleans_up_and_does_not_leak_exception_message():
    cleaned = []

    @contextmanager
    def setup(_):
        try:
            yield Prepared("prompt", lambda _: True, lambda: Attempt(), "fake")
        finally:
            cleaned.append(True)

    def crash(*_):
        raise RuntimeError("private benchmark payload")

    row = run_task(Task("task", "web", "fake", "fake"), setup, crash, "tiny-grounder")
    assert cleaned == [True]
    assert row["status"] == "error"
    assert row["error"] == "RuntimeError"
    assert row["verified_success"] is None


@pytest.mark.parametrize("arm,module", [
    ("tiny-grounder", "grounder_tool.server.mcp_app"), ("pw-mcp", "demo.mcp_server"),
    ("tiny-grounder-oracle", "grounder_tool.server.mcp_app"),
])
def test_web_arm_reads_cli_usage_and_server_receipt_without_launching_a_cli(tmp_path, monkeypatch, arm, module):
    from demo import cli_bench

    oracle_path = tmp_path / "relevance-oracle.json"

    def fake_agent(command, _cwd, _timeout, _env, log):
        assert command[0] == "codex"
        assert any(module in arg for arg in command)
        assert any("--relevance-oracle" in arg and str(oracle_path) in arg for arg in command) == (arm == canary.ORACLE_ARM)
        log.write_text(json.dumps({
            "type": "summary", "done_called": True, "answer_ok": True, "calls": 3,
            "final_url": "http://localhost:7770/example", "answer": "fake result",
        }), encoding="utf-8")
        events = [
            {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": cli_bench.SERVER_NAME, "tool": "done"}},
            {"type": "turn.completed", "usage": {"input_tokens": 120, "cached_input_tokens": 20}},
        ]
        return "\n".join(map(json.dumps, events)), "", 0, False

    monkeypatch.setattr(cli_bench, "run_agent", fake_agent)
    task = Task("fake", "web", "fake", "fake")
    prepared = Prepared("prompt", lambda _: False, lambda: Attempt(), "fake",
                        start_url="http://localhost:7770/", relevance_oracle=oracle_path)
    attempt = canary.run_arm(task, prepared, arm=arm, agent=cli_bench.parse_agent("codex:fake"), out=tmp_path,
                             timeout=1, max_calls=5)
    assert (attempt.valid, attempt.done, attempt.answer) == (True, True, "fake result")
    assert (attempt.input_tokens, attempt.tool_calls, attempt.final_url) == (120, 3, "http://localhost:7770/example")


def test_loader_never_decodes_unselected_records_or_locked_split(tmp_path):
    split = tmp_path / "split"
    dataset = tmp_path / "webarena-verified/assets/dataset"
    split.mkdir()
    dataset.mkdir(parents=True)
    (split / "split.json").write_bytes(b'{"dev":[3,5],"test":[NOT JSON],"pilot_exposed":[5]}')
    (dataset / "webarena-verified.json").write_bytes(
        b'[\n'
        b'  {\n    "sites": ["shopping"],\n    "task_id": 2,\n    \xff not JSON\n  },\n'
        b'  {\n    "sites": ["shopping"],\n    "task_id": 3,\n    "intent": "selected"\n  }\n]\n',
    )
    assert load_configs(tmp_path, {3})[3]["intent"] == "selected"
    for task_id in (2, 5):
        with pytest.raises(ValueError, match="outside the development split"):
            load_configs(tmp_path, {task_id})


def test_retrieval_rejects_missing_extra_and_wrongly_ordered_rows():
    expected = {"task_type": "RETRIEVE", "status": "SUCCESS", "retrieved_data": ["River", "Pond"]}

    def check(data, **config):
        return response_matches(Attempt(answer={**expected, "retrieved_data": data}, done=True),
                                {"expected": expected, **config})

    assert check([" pond ", "RIVER"])
    assert not check(["Pond", "River"], ordered=True)
    assert not check(["River"])
    assert not check(["River", "Pond", "Pond"])
    assert not response_matches(Attempt(answer=expected), {"expected": expected})


def test_route_requires_origin_path_and_filter_not_just_success_response():
    expected = "http://localhost:7770/category?price=0-20"
    assert route_matches("http://127.0.0.1:7770/category/?sort=asc&price=0-20", expected, ["^sort$"])
    assert not route_matches("http://localhost:7770/category", expected, [])
    assert not route_matches("http://localhost:7780/category?price=0-20", expected, [])
