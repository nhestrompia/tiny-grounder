from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
from http.server import ThreadingHTTPServer

import pytest

from demo.browser import Task
from demo.cli_bench import GROUNDER_MCP_CONFIG, build_prompt, parse_arm, server_argv, server_log_has_summary
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import DONE_ARGUMENT_CONFLICT
from grounder_tool.server.mcp_app import build_mcp, parse_args
from test_server_mcp import FixtureHandler, SyncMCP, call


@pytest.fixture(scope="module")
def fixture_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_server_log_summary_scanner_tolerates_a_partial_final_line(tmp_path: Path) -> None:
    log = tmp_path / "run.server.jsonl"
    log.write_text('{"type":"call"}\n{"type":"summary"}\n{"type":"summ', encoding="utf-8")
    assert server_log_has_summary(log) is True
    assert server_log_has_summary(tmp_path / "missing.server.jsonl") is False


def test_grounder_mcp_arm_is_neutral_and_uses_entry_point(tmp_path: Path) -> None:
    schema = {"type": "object", "required": ["task_type"], "properties": {"task_type": {"type": "string"}}}
    task = Task(
        "wa-x", "http://localhost:7770/", "goal", {"url_regex": "."}, 40,
        allow_actions=True, storage_state="data/webarena/state-shopping.json", record_har=True,
        answer_schema=schema,
    )
    assert parse_arm(GROUNDER_MCP_CONFIG).config == GROUNDER_MCP_CONFIG
    prompt = build_prompt(task, GROUNDER_MCP_CONFIG)
    assert 'result={"answered": <final JSON response>}' in prompt
    listed = prompt.split("MCP server (", 1)[1].split(")", 1)[0]
    assert listed == "snapshot, open, act, read_rows, find, run, screenshot, done"
    lowered = prompt.casefold()
    assert "use query" not in lowered and "traverse" not in lowered
    assert "recommended sequence" not in lowered and "best sequence" not in lowered
    assert "no particular sequence" not in lowered
    argv = server_argv(task, GROUNDER_MCP_CONFIG, "", tmp_path, tmp_path / "run.server.jsonl", 80, True)
    assert argv[0].endswith("tiny-grounder") and "--config" not in argv
    assert argv[argv.index("--answer-schema") + 1] == json.dumps(schema, separators=(",", ":"))
    assert argv[argv.index("--storage-state") + 1].endswith("data/webarena/state-shopping.json")
    assert argv[argv.index("--net-log") + 1].endswith("run.net.jsonl")
    parsed = parse_args(argv[1:])
    assert parsed.answer_schema == schema and parsed.max_calls == 80 and parsed.no_desktop


def test_benchmark_mode_logs_done_summary_and_network(fixture_server, tmp_path: Path) -> None:
    log = tmp_path / "run.server.jsonl"
    net = tmp_path / "run.net.jsonl"
    schema = {
        "type": "object",
        "required": ["task_type", "status", "retrieved_data", "error_details"],
        "properties": {
            "task_type": {"type": "string", "enum": ["RETRIEVE"]},
            "status": {"type": "string", "enum": ["SUCCESS"]},
            "retrieved_data": {"type": "array", "items": {"type": "string"}},
            "error_details": {},
        },
        "additionalProperties": False,
    }
    args = (
        "--start-url", f"{fixture_server}/collection_reviews.html",
        "--goal", "fixture", "--task-id", "fixture-1", "--check", '{"url_regex":"collection_reviews"}',
        "--log", str(log), "--net-log", str(net), "--answer-schema", json.dumps(schema),
        "--max-calls", "8", "--no-desktop", "--settle-ms", "20", "--compat-v1",
    )
    client = SyncMCP(extra_args=args).start()
    try:
        surfaces = call(client, "surfaces")
        assert surfaces["data"]["surfaces"], surfaces
        surface = surfaces["data"]["surfaces"][0]["id"]
        queried = call(client, "query", {"surface": surface, "collection": "cards-1", "columns": ["author"]})
        assert "error" not in queried, queried
        answer = {"task_type": "RETRIEVE", "status": "SUCCESS", "retrieved_data": ["A"], "error_details": None}
        done = call(client, "done", {"answer": json.dumps(answer)})
        assert "error" not in done, done
        assert done["data"]["schema_validated"] is True
    finally:
        client.close()
    events = [json.loads(line) for line in log.read_text().splitlines()]
    calls = [event for event in events if event["type"] == "call"]
    summary = next(event for event in events if event["type"] == "summary")
    assert [event["name"] for event in calls] == ["surfaces", "query", "done"]
    assert summary["done_called"] is True and json.loads(summary["answer"])["retrieved_data"] == ["A"]
    assert summary["check_ok"] is True and summary["success"] is True
    entries = [json.loads(line) for line in net.read_text().splitlines()]
    assert any("collection_reviews.html" in entry["request"]["url"] for entry in entries)


def test_benchmark_schema_rejection_is_logged_terminal(fixture_server, tmp_path: Path) -> None:
    log = tmp_path / "bad.server.jsonl"
    schema = {"type": "object", "required": ["task_type"], "properties": {"task_type": {"type": "string", "enum": ["RETRIEVE"]}}}
    args = (
        "--start-url", f"{fixture_server}/collection_reviews.html", "--check", '{"url_regex":"."}',
        "--log", str(log), "--answer-schema", json.dumps(schema), "--no-desktop", "--settle-ms", "20", "--compat-v1",
    )
    client = SyncMCP(extra_args=args).start()
    try:
        blocked = call(client, "done", {"answer": {"task_type": "NAVIGATE"}})
        assert blocked["data"]["acknowledged"] is False  # once: a blocked receipt keeps the episode open
        done = call(client, "done", {"answer": {"task_type": "NAVIGATE"}})
        assert done["error"]["code"] == "invalid_result"
        assert done["error"].get("field_errors") or done["error"]["recovery"].get("field_errors")
    finally:
        client.close()
    events = [json.loads(line) for line in log.read_text().splitlines()]
    summary = next(event for event in events if event["type"] == "summary")
    done_calls = [event for event in events if event["type"] == "call" and event["name"] == "done"]
    assert [event["is_error"] for event in done_calls] == [False, True]
    assert summary["reason"] == "done" and summary["done_called"] is True
    assert summary["answer_ok"] is False and summary["success"] is False
    assert json.loads(summary["answer"])["task_type"] == "NAVIGATE"


class EmptyAdapter:
    name = "web"
    capabilities = {}
    capability_notes = {}

    def list_surfaces(self):
        return []

    def close(self):
        return None


def direct_call(name: str, arguments: dict) -> dict:
    core = GrounderCore([EmptyAdapter()])
    mcp, pool = build_mcp(core, profile="full", compat_v1=True)
    try:
        result = asyncio.run(mcp.call_tool(name, arguments))
        blocks = result[0] if isinstance(result, tuple) else result
        texts = [part.text for part in blocks if getattr(part, "type", "") == "text"]
        assert len(texts) == 1
        return json.loads(texts[0])
    finally:
        pool.shutdown()
        core.close()


def test_noncompat_done_exposes_and_accepts_only_the_tagged_result() -> None:
    core = GrounderCore([EmptyAdapter()])
    mcp, pool = build_mcp(core, profile="full")
    try:
        tool = next(tool for tool in asyncio.run(mcp.list_tools()) if tool.name == "done")
        assert list(tool.inputSchema["properties"]) == ["result", "check"]
        assert tool.inputSchema["properties"]["check"]["type"] == "boolean"
        assert tool.inputSchema["required"] == ["result"]
        result = asyncio.run(mcp.call_tool("done", {"result": {"answered": "42"}}))
        blocks = result[0] if isinstance(result, tuple) else result
        payload = json.loads(blocks[0].text)
        assert "error" not in payload, payload
        assert payload["data"]["result"] == {"type": "answered", "value": "42"}
        assert "check" not in payload["data"]
        checked = asyncio.run(mcp.call_tool("done", {"result": {"completed": True}, "check": True}))
        checked_blocks = checked[0] if isinstance(checked, tuple) else checked
        checked_payload = json.loads(checked_blocks[0].text)
        assert checked_payload["data"]["check"] == {"ok": True}
    finally:
        pool.shutdown()
        core.close()


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"answer": False}, {"type": "answered", "value": False}),
        ({"result": {"completed": True}}, {"type": "completed"}),
        (
            {"answer": {"b": 2, "a": 1}, "result": {"type": "answered", "value": {"a": 1, "b": 2}}},
            {"type": "answered", "value": {"a": 1, "b": 2}},
        ),
        (
            {"answer": None, "result": {"answered": None}},
            {"type": "answered", "value": None},
        ),
        (
            {"answer": None, "result": {"answered": "real"}},
            {"type": "answered", "value": "real"},
        ),
    ],
)
def test_done_accepts_single_or_exactly_agreeing_payloads(arguments: dict, expected: dict) -> None:
    out = direct_call("done", arguments)
    assert "error" not in out, out
    assert out["data"]["result"] == expected


@pytest.mark.parametrize(
    ("answer", "result"),
    [
        (False, {"type": "answered", "value": 0}),
        (True, {"type": "answered", "value": 1}),
        ("correct", {"completed": True}),
    ],
)
def test_done_rejects_conflicting_answer_and_result(answer, result) -> None:
    out = direct_call("done", {"answer": answer, "result": result})
    assert out["error"]["code"] == DONE_ARGUMENT_CONFLICT
    assert out["error"]["recovery"]["retry"]["tool"] == "done"


def test_done_explicit_null_answer_alone_remains_invalid() -> None:
    out = direct_call("done", {"answer": None})
    assert out["error"]["code"] == "invalid_result"


def test_benchmark_done_argument_conflict_is_retryable_and_not_terminal(fixture_server, tmp_path: Path) -> None:
    log = tmp_path / "conflict.server.jsonl"
    args = (
        "--start-url", f"{fixture_server}/collection_reviews.html", "--check", '{"url_regex":"."}',
        "--log", str(log), "--no-desktop", "--settle-ms", "20", "--compat-v1",
    )
    client = SyncMCP(extra_args=args).start()
    try:
        conflict = call(client, "done", {"result": {"completed": True}, "answer": "correct"})
        assert conflict["error"]["code"] == DONE_ARGUMENT_CONFLICT
        retry = conflict["error"]["recovery"]["retry"]["arguments"]
        assert retry == {"answer": "correct"}
        ordinary = call(client, "surfaces")
        assert "error" not in ordinary, ordinary
        accepted = call(client, "done", retry)
        assert "error" not in accepted, accepted
        assert accepted["data"]["result"] == {"type": "answered", "value": "correct"}
    finally:
        client.close()
    events = [json.loads(line) for line in log.read_text().splitlines()]
    calls = [event for event in events if event["type"] == "call"]
    summaries = [event for event in events if event["type"] == "summary"]
    assert len(summaries) == 1
    summary = summaries[0]
    assert [event["name"] for event in calls] == ["done", "surfaces", "done"]
    assert calls[0]["is_error"] is True
    assert summary["reason"] == "done" and summary["done_called"] is True
    assert json.loads(summary["answer"]) == "correct"
