from __future__ import annotations

import json
from pathlib import Path
import threading
from http.server import ThreadingHTTPServer

import pytest

from demo.browser import Task
from demo.cli_bench import GROUNDER_MCP_CONFIG, build_prompt, parse_arm, server_argv, server_log_has_summary
from grounder_tool.server.mcp_app import parse_args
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
    assert "final JSON response exactly as specified" in prompt
    listed = prompt.split("MCP server (", 1)[1].split(")", 1)[0]
    assert listed == "snapshot, open, act, read_rows, find, run, done"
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
        done = call(client, "done", {"answer": {"task_type": "NAVIGATE"}})
        assert done["error"]["code"] == "invalid_result"
        assert done["error"]["recovery"]["field_errors"]
    finally:
        client.close()
    events = [json.loads(line) for line in log.read_text().splitlines()]
    summary = next(event for event in events if event["type"] == "summary")
    done_call = next(event for event in events if event["type"] == "call" and event["name"] == "done")
    assert done_call["is_error"] is True
    assert summary["reason"] == "done" and summary["done_called"] is True
    assert summary["answer_ok"] is False and summary["success"] is False
    assert json.loads(summary["answer"])["task_type"] == "NAVIGATE"
