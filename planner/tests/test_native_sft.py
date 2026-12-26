"""Native-call SFT builder: one example per successful native call, windowed like the plain arm at inference."""
from __future__ import annotations

import collections
import json

from jsonschema import Draft202012Validator

from grounder_planner.distill import native
from grounder_planner.history import STUB_MARK

TOOLS = [{"type": "function", "function": {"name": n, "description": n, "parameters": p}} for n, p in (
    ("snapshot", {"type": "object", "properties": {}, "additionalProperties": False}),
    ("act", {"type": "object", "properties": {"actions": {"type": "array"}}, "required": ["actions"]}),
    ("screenshot", {"type": "object"}),
    ("done", {"type": "object", "properties": {"result": {"type": "object"}}, "required": ["result"]}))]
SCHEMAS = {"web": {"system_prompt": "SYS", "tools": TOOLS}}
VALIDATORS = {"web": {t["function"]["name"]: Draft202012Validator(t["function"]["parameters"]) for t in TOOLS}}


def transcript(tmp_path, calls):
    rows = [{"type": "system", "subtype": "init", "tools": [f"mcp__ui__{t['function']['name']}" for t in TOOLS]},
            {"type": "user", "message": {"content": "prompt"}}]
    for i, (name, args, result, err) in enumerate(calls):
        rows.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"u{i}", "name": f"mcp__ui__{name}", "input": args}]}})
        rows.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"u{i}", "is_error": err,
                                                              "content": [{"type": "text", "text": result}]}]}})
    path = tmp_path / "run__0__20261226T030011Z1234.agent.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(path)


def items_for(tmp_path, calls, goals=None, keep=3):
    path = transcript(tmp_path, calls)
    ep = {"platform": "web", "task_id": "t-1", "family": "web:s:t", "transcript": path}
    stats = collections.Counter()
    goals = goals or {"web:t-1": "The browser is already open at the task start page: @@BASE@@/x\n\nTask: do it"}
    got = native.episode_items(ep, goals, SCHEMAS, 12000, keep, 20, VALIDATORS, stats)
    return got, stats


def test_one_example_per_good_call_with_history(tmp_path):
    calls = [("snapshot", {}, '{"surface":"web-1","url":"http://127.0.0.1:5123/x"}' + "x" * 200, False),
             ("act", {"actions": [{"op": "click"}]}, '{"error":{"code":"stale_ref","detail":"d"}}', False),
             ("act", {"actions": [{"op": "click", "ref": "r2"}]}, '{"kind":"act"}', False),
             ("snapshot", {}, '{"kind":"snapshot"}', False),
             ("snapshot", {"bad": 1}, '{"kind":"snapshot"}', False),
             ("done", {"result": {"answered": "4"}}, '{"done":true}', False)]
    got, stats = items_for(tmp_path, calls, keep=2)
    assert [it.meta["tool"] for it in got] == ["snapshot", "act", "snapshot", "done"]
    assert stats["target_skipped:failed_call"] == 1 and stats["target_skipped:schema_mismatch"] == 1
    first = got[0].messages
    assert first[0] == {"role": "system", "content": "SYS"}
    assert first[1]["content"].startswith("The browser is already open at the task start page: http://127.0.0.1:5123/x")
    target = got[-1].messages[-1]
    assert target["role"] == "assistant" and target["tool_calls"][0]["function"]["name"] == "done"
    assert json.loads(target["tool_calls"][0]["function"]["arguments"]) == {"result": {"answered": "4"}}
    hist = [m for m in got[-1].messages if m["role"] == "tool"]
    assert len(hist) == 5 and all(m["content"].endswith(STUB_MARK) or len(m["content"]) <= 20 for m in hist[:3])
    assert hist[1]["content"].startswith('{"error":{"code":"st')
    recovery = got[1]  # the act after the failed one: its history shows the error in full
    assert recovery.meta["after_error"] and "stale_ref" in [m for m in recovery.messages if m["role"] == "tool"][-1]["content"]


def test_cut_at_first_screenshot_and_goal_rules(tmp_path):
    calls = [("snapshot", {}, '{"url":"http://127.0.0.1:9/x"}', False), ("screenshot", {}, "", False),
             ("done", {"result": {"answered": "4"}}, '{"done":true}', False)]
    got, stats = items_for(tmp_path, calls)
    assert [it.meta["tool"] for it in got] == ["snapshot"] and stats["episodes_cut_at_screenshot"] == 1
    mac = native.goal_text("Goal: g\n@@DATE_LINE@@\nrest", str(tmp_path / "x__0__20261226T030011Z1.agent.jsonl"), [])
    assert mac == "Goal: g\nThe virtual machine's local date is 2026-12-26; interpret relative dates using that date.\n\nrest"
    assert native.goal_text("@@BASE@@/x", "p", []) is None
    _, stats = items_for(tmp_path, calls, goals={"web:other": "x"})
    assert stats["drop_episode:no_goal_text"] == 1
