"""Plain-arm support in the Claude CLI reference provider: tool list in, one tool call out."""
from __future__ import annotations

import json

from grounder_planner.providers import claude_cli as cc

TOOLS = [{"type": "function", "function": {"name": "snapshot", "description": "Observe.", "parameters": {"type": "object"}}},
         {"type": "function", "function": {"name": "done", "description": "Finish.", "parameters": {"type": "object"}}}]


def test_transcript_labels_calls_and_results() -> None:
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "Goal: x"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
                                                                "function": {"name": "snapshot", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "snapshot", "content": "button r1"}]
    text = cc.tool_transcript(msgs)
    assert "sys" not in text and text.startswith("Goal: x")
    assert "[tool call c1] snapshot {}" in text and "[tool result c1 snapshot]\nbutton r1" in text
    system = cc.tool_system("sys", TOOLS)
    assert "### snapshot" in system and "### done" in system and cc.TOOL_REPLY in system


def test_schema_and_turn_parsing() -> None:
    schema = cc.tool_schema(TOOLS)
    assert schema["properties"]["tool"]["enum"] == ["snapshot", "done"]
    [call] = cc.tool_turn({"tool": "done", "arguments_json": json.dumps({"result": {"answered": "4"}})})
    assert call.name == "done" and call.arguments == {"result": {"answered": "4"}} and not call.invalid
    [bad] = cc.tool_turn({"tool": "done", "arguments_json": "{nope"})
    assert bad.invalid
    assert cc.tool_turn(None) == []
    assert cc.first_json_object('text {"tool": "snapshot", "arguments_json": "{}"} tail')["tool"] == "snapshot"


def test_plain_chat_returns_tool_call(monkeypatch) -> None:
    seen = {}

    def fake_run(self, cmd, cancel):
        seen["cmd"] = cmd
        return {"structured_output": {"tool": "snapshot", "arguments_json": "{}"}, "usage": {}, "total_cost_usd": 0.001}

    monkeypatch.setattr(cc.ClaudeCliProvider, "_run", fake_run)
    p = cc.ClaudeCliProvider()
    turn = p.chat([{"role": "system", "content": "sys"}, {"role": "user", "content": "Goal"}], TOOLS)
    assert [c.name for c in turn.tool_calls] == ["snapshot"] and turn.content == ""
    schema = json.loads(seen["cmd"][seen["cmd"].index("--json-schema") + 1])
    assert schema["required"] == ["tool", "arguments_json"]
