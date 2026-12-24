"""Harness tests for tools.local_agent_bench: mocked Ollama plus mocked MCP servers."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from tools.local_agent_bench import (
    AgentOptions,
    AnswerCheck,
    BenchTask,
    OllamaChat,
    OllamaError,
    RunContext,
    ToolSpec,
    add_terminal_tool,
    answer_matches,
    content_text,
    error_code,
    execute_call,
    fixture_tasks,
    grounder_params,
    load_webarena_dev_tasks,
    parse_tool_call,
    playwright_params,
    run_agent,
    score_webarena,
    apply_official_scores,
    specs_from_mcp,
    summarize,
    summary_markdown,
    Transcript,
)


def call(name: str, arguments):
    return {"function": {"name": name, "arguments": arguments}}


def response(content: str = "", calls: list | None = None, prompt: int = 10, completion: int = 5):
    return {
        "message": {"role": "assistant", "content": content, "tool_calls": calls or []},
        "prompt_eval_count": prompt,
        "eval_count": completion,
    }


class FakeOllama:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def chat(self, model, messages, tools, timeout, temperature=0.0, think=False):
        self.requests.append({"model": model, "messages": [dict(m) for m in messages], "tools": tools,
                              "timeout": timeout, "temperature": temperature, "think": think})
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class FakeSession:
    def __init__(self, replies=None):
        self.replies = replies or {}
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "done":
            value = arguments.get("answer", "")
            text = json.dumps({"data": {"result": {"type": "answered", "value": value}}})
        else:
            text = self.replies.get(name, "page text")
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], isError=False,
                               structuredContent=None)


def tool_specs():
    return [
        ToolSpec("snapshot", "Read the page", {"type": "object", "properties": {}, "additionalProperties": False}),
        ToolSpec("browser_run_code_unsafe", "Run code", {"type": "object", "properties": {"code": {"type": "string"}}}),
        ToolSpec("done", "Finish", {"type": "object", "properties": {"answer": {}}, "additionalProperties": False}),
    ]


def run(coro):
    return asyncio.run(coro)


def agent_result(responses, task=None, session=None, specs=None, max_turns=5, tmp_path=Path("/tmp")):
    task = task or BenchTask("t", "http://fixture.test/", "find the answer", AnswerCheck("exact", "B. Kim"))
    ctx = RunContext("llama3.2:3b", "mock", 0, "run-1")
    return run(run_agent(
        task, session or FakeSession(), specs or tool_specs(), False,
        FakeOllama(responses), ctx, AgentOptions(max_turns=max_turns, max_wall_seconds=30),
        Transcript(tmp_path / "transcript.jsonl"),
    ))




def test_server_done_blocked_check_is_not_terminal():
    spec = ToolSpec("done", "Finish", {
        "type": "object",
        "properties": {"result": {"type": "object"}, "check": {"type": "boolean"}},
    })

    class DoneSession:
        def __init__(self, payload):
            self.payload = payload

        async def call_tool(self, name, arguments):
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text=json.dumps(self.payload))],
                isError=False, structuredContent=None,
            )

    raw = call("done", {"result": {"answered": "x"}, "check": True})
    blocked = {"data": {"acknowledged": False, "check": {"ok": False, "issues": []}}}
    blocked_outcome = run(execute_call(raw, DoneSession(blocked), {"done": spec}))
    assert blocked_outcome["terminal"] is False
    assert "answer" not in blocked_outcome

    finished = {"data": {"acknowledged": True, "result": {"type": "answered", "value": "x"}}}
    finished_outcome = run(execute_call(raw, DoneSession(finished), {"done": spec}))
    assert finished_outcome["terminal"] is True
    assert finished_outcome["answer"] == "x"


def test_successful_loop_records_metrics_answer_and_transcript(tmp_path):
    session = FakeSession({"snapshot": "B. Kim wrote the lowest-rated review"})
    result = agent_result([
        response(calls=[call("snapshot", {})], prompt=11, completion=7),
        response(calls=[call("done", {"answer": "B. Kim"})], prompt=13, completion=3),
    ], session=session, tmp_path=tmp_path)
    assert result["success"] is True and result["outcome"] == "correct"
    assert result["tool_calls"] == 2 and result["first_call_valid"] is True
    assert result["error_calls"] == 0 and result["turns"] == 2
    assert (result["prompt_tokens"], result["completion_tokens"], result["tokens_total"]) == (24, 10, 34)
    assert result["done_called"] is True and result["final_answer"] == "B. Kim"
    assert session.calls == [("snapshot", {}), ("done", {"answer": "B. Kim"})]
    events = [json.loads(line)["type"] for line in (tmp_path / "transcript.jsonl").read_text().splitlines()]
    assert events == ["start", "assistant", "tool", "assistant", "tool", "end"]


def test_mock_mcp_server_round_trip_through_official_client(tmp_path):
    server = FastMCP("mock")

    @server.tool(name="snapshot", description="Read the page")
    def snapshot() -> str:
        return "B. Kim wrote the lowest-rated review"

    async def exercise():
        async with create_connected_server_and_client_session(server) as session:
            listed = await session.list_tools()
            specs, synthetic = add_terminal_tool(specs_from_mcp(listed.tools))
            assert synthetic is True and specs[-1].name == "done"
            return await run_agent(
                BenchTask("t", "http://fixture.test/", "find the answer", AnswerCheck("exact", "B. Kim")),
                session, specs, synthetic,
                FakeOllama([response(calls=[call("snapshot", {})]), response(calls=[call("done", {"answer": "B. Kim"})])]),
                RunContext("m", "mock", 0, "r"), AgentOptions(max_wall_seconds=30), Transcript(tmp_path / "t.jsonl"),
            )

    result = run(exercise())
    assert result["success"] is True and result["server_tools"] == ["snapshot"]


def test_hallucinated_tool_and_invalid_json_are_counted_without_mcp_call(tmp_path):
    session = FakeSession()
    result = agent_result([
        response(calls=[call("browser_missing", {}), call("snapshot", "{not-json")]),
        response(calls=[call("done", {"answer": "wrong"})]),
    ], session=session, tmp_path=tmp_path)
    assert session.calls == [("done", {"answer": "wrong"})]
    assert result["hallucinated_tool_calls"] == 1 and result["invalid_json_calls"] == 1
    assert result["error_calls"] == 2 and result["first_call_valid"] is False
    assert result["errors_by_code"] == {"hallucinated_tool": 1, "invalid_json": 1}
    assert result["outcome"] == "wrong_answer" and result["success"] is False


def test_schema_invalid_first_call_is_not_valid_and_is_not_forwarded(tmp_path):
    specs = tool_specs()
    specs[0].schema["required"] = ["budget"]
    specs[0].schema["properties"]["budget"] = {"type": "integer"}
    session = FakeSession()
    result = agent_result([
        response(calls=[call("snapshot", {"budget": "lots"})]),
        response(calls=[call("done", {"answer": "B. Kim"})]),
    ], session=session, specs=specs, tmp_path=tmp_path)
    assert session.calls == [("done", {"answer": "B. Kim"})]
    assert result["schema_invalid_calls"] == 1 and result["first_call_valid"] is False
    assert result["success"] is True


def test_mcp_error_is_counted_by_envelope_code(tmp_path):
    bad = SimpleNamespace(content=[SimpleNamespace(type="text", text='{"error":{"code":"stale_ref","detail":"old"}}')],
                          isError=True, structuredContent=None)

    class ErrorSession(FakeSession):
        async def call_tool(self, name, arguments):
            return bad if name == "snapshot" else await super().call_tool(name, arguments)

    result = agent_result([
        response(calls=[call("snapshot", {})]),
        response(calls=[call("done", {"answer": "B. Kim"})]),
    ], session=ErrorSession(), tmp_path=tmp_path)
    assert result["first_call_valid"] is False and result["errors_by_code"] == {"stale_ref": 1}


def test_json_envelope_error_counts_even_when_mcp_result_is_not_flagged(tmp_path):
    bad = SimpleNamespace(content=[SimpleNamespace(type="text", text='{"error":{"code":"invalid_query","detail":"bad"}}')],
                          isError=False, structuredContent=None)

    class EnvelopeErrorSession(FakeSession):
        async def call_tool(self, name, arguments):
            return bad if name == "snapshot" else await super().call_tool(name, arguments)

    result = agent_result([
        response(calls=[call("snapshot", {})]),
        response(calls=[call("done", {"answer": "B. Kim"})]),
    ], session=EnvelopeErrorSession(), tmp_path=tmp_path)
    assert result["error_calls"] == 1 and result["errors_by_code"] == {"invalid_query": 1}
    assert result["first_call_valid"] is False


def test_turn_cap_is_failure(tmp_path):
    result = agent_result([response("thinking")], max_turns=1, tmp_path=tmp_path)
    assert result["outcome"] == "turn_cap" and result["success"] is False
    assert result["done_called"] is False and result["turns"] == 1


def test_second_consecutive_plain_text_reply_is_taken_as_the_final_answer(tmp_path):
    result = agent_result([response("thinking"), response('{"status": "SUCCESS"}')], max_turns=5, tmp_path=tmp_path)
    assert result["outcome"] == "textual_final" and result["done_called"] is False
    assert result["final_answer"] == '{"status": "SUCCESS"}' and result["turns"] == 2


def test_textual_pseudo_call_is_counted_but_not_executed(tmp_path):
    session = FakeSession()
    result = agent_result([
        response('done'),
        response('{"name":"browser_inspect","parameters":{"query":"x"}}'),
    ], session=session, max_turns=2, tmp_path=tmp_path)
    assert session.calls == [] and result["done_called"] is False
    assert result["textual_tool_calls"] == 2 and result["hallucinated_tool_calls"] == 1
    assert result["outcome"] == "turn_cap"


def test_model_error_is_failure(tmp_path):
    result = agent_result([RuntimeError("offline")], tmp_path=tmp_path)
    assert result["outcome"] == "model_error" and result["success"] is False


def test_tool_surface_preserves_playwright_code_tools_and_adds_done_once():
    raw = [SimpleNamespace(name="browser_evaluate", description="eval", inputSchema={"type": "object"}),
           SimpleNamespace(name="browser_run_code_unsafe", description="code", inputSchema={"type": "object"})]
    specs, synthetic = add_terminal_tool(specs_from_mcp(raw))
    assert [s.name for s in specs] == ["browser_evaluate", "browser_run_code_unsafe", "done"]
    assert synthetic is True and specs[-1].origin == "harness"
    again, synthetic_again = add_terminal_tool(specs)
    assert [s.name for s in again].count("done") == 1 and synthetic_again is False


def test_launch_parameters_match_the_intended_arms(tmp_path):
    task = BenchTask("wa-1", "http://localhost:7770/", "goal", AnswerCheck("external"),
                     allow_actions=True, storage_state="data/webarena/state-shopping.json", record_har=True)
    grounder = grounder_params(task, tmp_path, "run")
    assert grounder.args[:2] == ["-m", "grounder_tool.server.mcp_app"]
    assert "--no-desktop" in grounder.args and "--allow-actions" in grounder.args
    assert str(tmp_path / "run.net.jsonl") in grounder.args
    pw = playwright_params("http://127.0.0.1:1234", tmp_path)
    assert pw.command.endswith("playwright-mcp")
    assert "--cdp-endpoint" in pw.args and "--timeout-settle" in pw.args
    assert "--snapshot-mode" not in pw.args and "--browser" not in pw.args


def test_fixture_answer_checks_and_task_coverage():
    tasks = fixture_tasks("http://fixture.test")
    assert {tag for task in tasks for tag in task.tags} == {"form", "reviews", "multi-page-table", "multi-page-products"}
    assert answer_matches(tasks[0].check, " form-8842. ")
    assert answer_matches(tasks[2].check, "$1,008.00")
    assert not answer_matches(tasks[1].check, "A. Lee")


def test_parse_tool_call_stringified_arguments():
    assert parse_tool_call(call("x", '{"a":1}')) == ("x", {"a": 1}, False)
    assert parse_tool_call(call("x", "no"))[2] is True
    assert parse_tool_call(call("x", [1]))[2] is True


def test_content_text_omits_images_and_error_code_falls_back():
    result = SimpleNamespace(content=[SimpleNamespace(type="image", data="AAAA")], structuredContent={"x": 1})
    assert "image content omitted" in content_text(result)
    assert error_code("Error: locator strict mode violation") == "locator_strict_mode_violation"


def test_summarize_and_markdown_report_required_metrics(tmp_path):
    rows = [
        {"model": "m", "arm": "a", "success": True, "tool_calls": 2, "first_call_valid": True,
         "error_calls": 0, "tokens_total": 100, "wall_seconds": 4, "run_id": "r1", "task_id": "t",
         "outcome": "correct", "tools_offered": ["x"]},
        {"model": "m", "arm": "a", "success": False, "tool_calls": 4, "first_call_valid": False,
         "error_calls": 2, "tokens_total": 300, "wall_seconds": 8, "run_id": "r2", "task_id": "t",
         "outcome": "wrong_answer", "tools_offered": ["x"]},
    ]
    summary = summarize(rows)[0]
    assert summary["success_rate"] == 0.5 and summary["mean_calls"] == 3
    assert summary["first_call_validity"] == 0.5 and summary["tokens_per_success"] == 400
    text = summary_markdown(rows, tmp_path)
    assert "first-call validity" in text and "browser" not in text and "r1" in text


def test_webarena_dev_loader_uses_only_supplied_dev_yaml(tmp_path):
    source = tmp_path / "tasks.yaml"
    source.write_text(yaml.safe_dump([{
        "id": "wa-273", "start_url": "http://localhost:7770/", "goal": "goal", "max_steps": 40,
        "allow_actions": True, "storage_state": "data/webarena/state-shopping.json", "record_har": True,
        "answer_schema": {"type": "object"}, "site": "shopping", "family": "139", "tags": ["shopping"],
    }]))
    tasks = load_webarena_dev_tasks(source)
    assert len(tasks) == 1 and tasks[0].id == "wa-273" and tasks[0].check.kind == "external"
    assert tasks[0].answer_schema == {"type": "object"} and tasks[0].record_har is True


def test_ollama_failure_is_retried_once_then_model_error(tmp_path):
    err = OllamaError("boom")
    result = agent_result([err, response(calls=[call("done", {"answer": "B. Kim"})])], tmp_path=tmp_path)
    assert result["outcome"] == "correct" and result["turns"] == 1
    events = [json.loads(line)["type"] for line in (tmp_path / "transcript.jsonl").read_text().splitlines()]
    assert "model_retry" in events


def test_ollama_double_failure_is_model_error(tmp_path):
    err = OllamaError("boom")
    result = agent_result([err, err], tmp_path=tmp_path)
    assert result["outcome"] == "model_error" and result["success"] is False
    assert result["tool_calls"] == 0


def test_official_webarena_score_overrides_harness_answer_check():
    rows = [
        {"run_id": "a", "outcome": "wrong_answer", "success": False},
        {"run_id": "b", "outcome": "correct", "success": True},
        {"run_id": "c", "outcome": "turn_cap", "success": False},
    ]
    scores = [
        {"run": "a", "score": 1.0, "status": "success"},
        {"run": "b", "score": 0.0, "status": "fail"},
        {"run": "c", "score": 1.0, "status": "success"},
    ]
    out = {row["run_id"]: row for row in apply_official_scores(rows, scores)}
    assert (out["a"]["success"], out["a"]["outcome"]) == (True, "correct")
    assert (out["b"]["success"], out["b"]["outcome"]) == (False, "wrong_answer")
    assert (out["c"]["success"], out["c"]["outcome"]) == (True, "turn_cap")
    assert out["a"]["official_status"] == "success"


def test_score_webarena_ignores_cached_page_resources(tmp_path, monkeypatch):
    import tools.local_agent_bench as bench

    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "97d170e1550eee4afc0af065b78cda302a97674c.json").write_text("[1, 2]")
    (logs / "m__grounder__wa-7__0.json").write_text(json.dumps({"task": "wa-7", "arm": "grounder", "answer": ""}))
    monkeypatch.setattr(bench, "webarena_env_config", lambda: {})
    monkeypatch.setattr(bench.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    rows = bench.score_webarena(tmp_path)
    assert [row["run"] for row in rows] == ["m__grounder__wa-7__0"]


def test_behavior_rules_are_appended_only_for_the_grounder_arm():
    from tools.local_agent_bench import SYSTEM_PROMPT, AgentOptions, system_prompt

    options = AgentOptions(grounder_rules="1. Snapshot first.")
    assert system_prompt("grounder", options).endswith("1. Snapshot first.")
    assert system_prompt("pw-mcp", options) == SYSTEM_PROMPT
    assert system_prompt("grounder", AgentOptions()) == SYSTEM_PROMPT


def test_evidence_checks_reject_fabricated_and_partial_support():
    from tools.local_agent_bench import QuietFixtureHandler, evidence_issues, reset_fixture_log

    tasks = {task.id: task for task in fixture_tasks("http://fixture.test")}
    reset_fixture_log()
    form = tasks["fixture-form-confirmation"]
    assert evidence_issues(form, "FORM-8842", ["no code here"]) == [
        "required_submission_missing", "answer_not_in_receipts"]
    QuietFixtureHandler.submissions.append({"email": "ada@example.com", "name": "Ada Lovelace", "shipping": "express"})
    assert evidence_issues(form, "FORM-8842", ["Confirmation code: FORM-8842"]) == []

    table = tasks["fixture-table-grand-total"]
    QuietFixtureHandler.requests.append("/collection_noid_table_page2.html")
    assert evidence_issues(table, "$1,008.00", []) == ["page_not_served:/collection_noid_table_page3.html"]
    QuietFixtureHandler.requests.append("/collection_noid_table_page3.html")
    assert evidence_issues(table, "$1,008.00", []) == []
    reset_fixture_log()


def test_correct_answer_without_evidence_is_unsupported_not_correct(tmp_path):
    from tools.local_agent_bench import reset_fixture_log

    reset_fixture_log()
    task = next(t for t in fixture_tasks("http://fixture.test") if t.id == "fixture-reviews-lowest-author")
    session = FakeSession({"snapshot": '{"data": {"sample_row": {"Author": "A. Lee"}}}'})
    result = agent_result(
        [response(calls=[call("snapshot", {})]), response(calls=[call("done", {"answer": "B. Kim"})])],
        task=task, session=session, tmp_path=tmp_path,
    )
    assert result["outcome"] == "unsupported"
    assert result["success"] is False
    assert result["answer_correct"] is True
    assert result["evidence_issues"] == ["answer_not_in_receipts"]


def test_scripted_chat_plays_a_policy_against_receipts():
    from tools.scripted_agent import ScriptedChat

    goal = next(t.goal for t in fixture_tasks("http://fixture.test") if t.id == "fixture-reviews-lowest-author")
    chat = ScriptedChat(lambda _content: "fixture-reviews-lowest-author")
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": f"Task: {goal}"}]
    first = chat.chat("scripted:correct", messages, [], 1.0)["message"]["tool_calls"][0]["function"]
    assert first == {"name": "snapshot", "arguments": {}}
    snap = json.dumps({"data": {"collections": [{"name": "Customer Reviews"}]}})
    messages += [{"role": "assistant", "content": ""}, {"role": "tool", "name": "snapshot", "content": snap}]
    second = chat.chat("scripted:correct", messages, [], 1.0)["message"]["tool_calls"][0]["function"]
    assert second == {"name": "read_rows", "arguments": {"collection": "Customer Reviews"}}
    rows = json.dumps({"data": {"headers": ["rating", "author"], "rows": [
        [{"value": 4}, "A. Lee"], [{"value": 2}, "B. Kim"], [{"value": 5}, "C. Pat"]]}})
    messages += [{"role": "assistant", "content": ""}, {"role": "tool", "name": "read_rows", "content": rows}]
    final = chat.chat("scripted:correct", messages, [], 1.0)["message"]["tool_calls"][0]["function"]
    assert final == {"name": "done", "arguments": {"result": {"answered": "B. Kim"}}}


def test_scripted_models_refuse_to_mix_with_real_models(tmp_path):
    from tools.local_agent_bench import parse_args, run_benchmark

    args = parse_args(["--models", "scripted:correct", "qwen3:8b", "--out", str(tmp_path)])
    with pytest.raises(ValueError, match="scripted models run alone"):
        asyncio.run(run_benchmark(args))
