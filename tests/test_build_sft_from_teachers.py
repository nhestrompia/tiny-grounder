import json
from pathlib import Path

from tools.build_sft_from_teachers import (
    EffectiveStep,
    PoolRun,
    ReplayResult,
    TeacherCall,
    assistant_call_message,
    best_ref_match,
    build_datasets,
    build_step_records,
    canonical_action,
    corrected_call,
    eval_task_ids,
    load_teacher_calls,
    normalized_step,
    parse_payload,
    rebind_action_refs,
    redundant,
    ref_entries,
    split_task_ids,
    teacher_ref_entries,
    translate_teacher_call,
    verify_pool,
)
from tools.local_agent_bench import AnswerCheck, BenchTask, MAX_RESULT_CHARS


def task(task_id: str, family: str) -> BenchTask:
    return BenchTask(
        task_id, "http://localhost:7770", "goal", AnswerCheck("external"),
        family=family, site="shopping",
    )


def teacher_call(name="snapshot", args=None, n=1, error=False, result="{}") -> TeacherCall:
    return TeacherCall(n, name, args or {}, error, result)


def test_eval_task_ids_parse_driver_default(tmp_path: Path) -> None:
    script = tmp_path / "run.sh"
    script.write_text('TASKS="${TASKS:-wa-793 wa-238 wa-6}"\n', encoding="utf-8")
    assert eval_task_ids(script) == ["wa-793", "wa-238", "wa-6"]


def test_verify_pool_reconstructs_two_teacher_leakage_safe_pool(tmp_path: Path) -> None:
    eval_ids = [f"wa-{n}" for n in (793, 238, 6, 332, 335, 273, 284, 43, 202, 203, 345, 109)]
    pool_ids = ["wa-387", "wa-300", "wa-120", "wa-275", "wa-323", "wa-24", "wa-210", "wa-213", "wa-290", "wa-243"]
    tasks = [task(tid, str(1000 + index)) for index, tid in enumerate(eval_ids)]
    tasks += [task(tid, str(2000 + index)) for index, tid in enumerate(pool_ids)]
    rows = []
    for tid in pool_ids:
        for agent, kind in (("claude:x", "claude-claude-haiku-5-5"), ("codex:y", "codex-gpt-5.6-luna")):
            rows.append({"run": f"{kind}__grounder__{tid}__0", "task": tid, "arm": "grounder", "agent": agent, "score": 1.0})
    scores = tmp_path / "scores.jsonl"
    scores.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    pool = verify_pool(scores, tasks, eval_ids)
    assert len(pool) == 20
    assert {run.task for run in pool} == set(pool_ids)
    assert {run.teacher for run in pool} == {"haiku", "luna"}


def test_load_teacher_calls_reads_only_call_events(tmp_path: Path) -> None:
    path = tmp_path / "teacher.server.jsonl"
    rows = [
        {"type": "ready"},
        {"type": "call", "n": 1, "name": "snapshot", "args": {"budget": 500}, "is_error": False, "result": "{}"},
        {"type": "call", "n": 2, "name": "done", "args": {"answer": "A"}, "is_error": True, "result": "err"},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    calls = load_teacher_calls(path)
    assert [call.name for call in calls] == ["snapshot", "done"]
    assert calls[1].teacher_error is True and calls[1].args == {"answer": "A"}


def test_translate_teacher_call_removes_nulls_and_canonicalizes_action() -> None:
    call = teacher_call("act", {"action": {"op": "press", "key": "Enter", "ref": "web-1:r1:n1"}, "detail": None})
    assert translate_teacher_call(call) == {"action": {"op": "key", "chord": "ENTER", "ref": "web-1:r1:n1"}}
    read = teacher_call("read_rows", {"collection": "C1", "where": None, "max_pages": 20, "limit": 5})
    assert translate_teacher_call(read) == {"collection": "C1", "limit": 5}
    assert canonical_action({"op": "input", "ref": "r", "text": "x"})["op"] == "type"
    assert canonical_action({"op": "key", "type": "key", "chord": "Enter"}) == {"op": "key", "chord": "ENTER"}


def test_translate_teacher_call_canonicalizes_legacy_done() -> None:
    call = teacher_call("done", {"answer": {"status": "SUCCESS"}, "schema": None})
    assert translate_teacher_call(call) == {"result": {"answered": {"status": "SUCCESS"}}}


def test_corrected_call_accepts_error_or_recovery_location() -> None:
    payload = {"error": {"recovery": {"corrected_call": {"tool": "read_rows", "arguments": {"collection": "C1"}}}}}
    assert corrected_call(json.dumps(payload)) == {"tool": "read_rows", "arguments": {"collection": "C1"}}
    assert corrected_call("not json") is None


def test_teacher_ref_entries_and_best_match_prefer_exact_unique_identity() -> None:
    result = json.dumps({"data": {"other_controls": [
        {"ref": "web-1:r1:n7", "role": "combobox", "label": "Search", "parent": "Advanced"}
    ]}})
    entries = teacher_ref_entries([teacher_call(result=result)])
    current = parse_payload(json.dumps({"data": {"other_controls": [
        {"ref": "web-1:r2:n8", "role": "combobox", "label": "Search", "parent": "Advanced"},
        {"ref": "web-1:r2:n9", "role": "button", "label": "Search", "parent": "Advanced"},
    ]}}))
    assert entries["web-1:r1:n7"]["label"] == "Search"
    assert best_ref_match(entries["web-1:r1:n7"], [current]) == "web-1:r2:n8"
    assert len(ref_entries(current)) == 2


def test_rebind_action_refs_rewrites_nested_refs_only_with_confident_match() -> None:
    args = {"action": {"op": "type", "ref": "web-1:r1:n7", "text": "shoe"}}
    teacher = {"web-1:r1:n7": {"ref": "web-1:r1:n7", "role": "combobox", "label": "Search", "parent": "Advanced"}}
    current = parse_payload(json.dumps({"data": {"other_controls": [
        {"ref": "web-1:r2:n8", "role": "combobox", "label": "Search", "parent": "Advanced"}
    ]}}))
    rebound = rebind_action_refs(args, teacher, [current])
    assert rebound["action"]["ref"] == "web-1:r2:n8"
    nested = {"action": {"op": "select", "optionRefs": ["web-1:r1:n7"]}}
    assert rebind_action_refs(nested, teacher, [current])["action"]["optionRefs"] == ["web-1:r2:n8"]
    assert rebind_action_refs(args, {}, [current]) == args


def test_redundant_only_drops_consecutive_identical_calls() -> None:
    step = EffectiveStep(1, "snapshot", {"budget": 500}, "obs", {"budget": 500})
    assert redundant("snapshot", {"budget": 500}, [step]) is True
    assert redundant("snapshot", {"budget": 800}, [step]) is False
    assert redundant("open", {"destination": "x"}, []) is False


def sft_step(index: int, name: str, args: dict, observation: str = "observation") -> EffectiveStep:
    return EffectiveStep(index, name, args, observation, dict(args))


def test_build_step_records_matches_chat_tool_format_and_accumulates_truncated_history() -> None:
    bench_task = task("wa-1", "999")
    steps = [
        sft_step(1, "snapshot", {"budget": 500}, "x" * (MAX_RESULT_CHARS + 5)),
        sft_step(2, "read_rows", {"collection": "C1", "limit": 2}, "rows"),
    ]
    tools = [{"type": "function", "function": {"name": "snapshot", "description": "", "parameters": {"type": "object"}}}]
    records = build_step_records(bench_task, steps, tools, "system prompt")
    assert len(records) == 2
    first = records[0]
    assert first["tools"] == tools
    assert first["messages"][:2] == [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "The browser is already open at the task start page: http://localhost:7770\n\nTask: goal"},
    ]
    target = first["messages"][-1]
    assert target["tool_calls"][0]["function"] == {"name": "snapshot", "arguments": {"budget": 500}}
    assert target["reasoning_content"]
    second = records[1]["messages"]
    assert second[2]["tool_calls"][0]["id"] == "call_000"
    assert second[3]["role"] == "tool" and second[3]["tool_call_id"] == "call_000"
    assert second[3]["content"].endswith("characters omitted]")
    assert second[-1]["tool_calls"][0]["function"]["name"] == "read_rows"


def test_build_datasets_keeps_only_wins_and_holds_out_whole_tasks() -> None:
    ids = ["wa-120", "wa-300"]
    tasks = {tid: task(tid, str(index)) for index, tid in enumerate(ids)}
    steps = [sft_step(1, "snapshot", {})]
    runs = {
        "train-run": ReplayResult("train-run", "wa-120", "haiku", "1", "A", True, 0, 0, steps, 1.0, 1.0),
        "valid-run": ReplayResult("valid-run", "wa-300", "haiku", "2", "A", True, 0, 0, steps, 1.0, 1.0),
        "lost-run": ReplayResult("lost-run", "wa-120", "luna", "1", "A", True, 0, 0, steps, 1.0, 0.0),
    }
    train, valid, manifest = build_datasets(runs, tasks, [], "system", ["wa-300", "wa-120"])
    assert len(valid) == 2 and len(train) == 0
    assert manifest["runs"]["lost-run"]["kept"] is False
    assert manifest["validation_tasks"] == ids
    assert split_task_ids(["wa-300", "wa-120"]) == set(ids)


def test_assistant_call_message_uses_structured_tool_call() -> None:
    message = assistant_call_message("open", {"destination": "A > B"}, 3, "why")
    assert message["content"] == ""
    assert message["reasoning_content"] == "why"
    assert message["tool_calls"] == [{"id": "call_003", "type": "function", "function": {"name": "open", "arguments": {"destination": "A > B"}}}]


def test_normalized_step_uses_re_resolved_action_and_corrected_done_value() -> None:
    act_obs = json.dumps({"data": {"action": {"op": "click", "ref": "web-1:r2:n9"}}})
    act = sft_step(1, "act", {"action": {"op": "click", "ref": "web-1:r1:n9"}}, act_obs)
    assert normalized_step(act).args["action"]["ref"] == "web-1:r2:n9"
    done_obs = json.dumps({"data": {"result": {"type": "answered", "value": {"status": "SUCCESS"}}}})
    done = sft_step(2, "done", {"answer": {"status": "SUCCESS", "retrieved_data": []}}, done_obs)
    assert normalized_step(done).args == {"result": {"answered": {"status": "SUCCESS"}}}
