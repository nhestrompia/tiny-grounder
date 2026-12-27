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


def test_to_prompt_v2_inserts_conventions_before_server_instructions():
    from grounder_planner.conventions import conventions_for
    from grounder_planner.session import system_prompt
    for plat, platform, os_ in (("web", "web", ""), ("mac", "desktop", "macos"), ("windows", "desktop", "windows")):
        for instr in ("", "server text"):
            v1 = system_prompt(platform, instr, os_, conventions=False)
            assert native.to_prompt_v2(v1, plat) == system_prompt(platform, instr, os_, conventions=True)
            assert native.to_prompt_v2(native.to_prompt_v2(v1, plat), plat) == native.to_prompt_v2(v1, plat)
            assert conventions_for(platform, os_) in native.to_prompt_v2(v1, plat)


def recording(tmp_path, *, success=True, prompt_version="v2", nudge=False, task="t-1"):
    run = tmp_path / task / "a0"
    (run / "logs").mkdir(parents=True)
    msgs = [{"role": "system", "content": "SYS-V2"}, {"role": "user", "content": "Goal: do it"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call_1_0", "type": "function", "function": {"name": "snapshot", "arguments": "{}"}},
                {"id": "call_1_1", "type": "function", "function": {"name": "act", "arguments": '{"actions": [1]}'}}]},
            {"role": "tool", "tool_call_id": "call_1_0", "name": "snapshot", "content": '{"ok": true, "data": {}}'},
            {"role": "tool", "tool_call_id": "call_1_1", "name": "act", "content": '{"ok": true}'}]
    if nudge:
        msgs.append({"role": "user", "content": "nudge"})
    msgs.append({"role": "assistant", "content": "", "tool_calls": [
        {"id": "call_2_0", "type": "function", "function": {"name": "done", "arguments": '{"result": {"completed": true}}'}}]})
    msgs.append({"role": "tool", "tool_call_id": "call_2_0", "name": "done", "content": '{"ok": true}'})
    trace = [{"type": "session_start", "platform": "web", "desktop_os": "", "prompt_version": prompt_version,
              "system_prompt": "SYS-V2", "tool_schemas": TOOLS}, {"type": "transcript", "messages": msgs}]
    (run / "logs" / "L1.planner.jsonl").write_text("".join(json.dumps(r) + "\n" for r in trace))
    rec = {"task_id": task, "launch_id": "L1", "success": success, "valid": True, "done_called": True,
           "planner_nudges": int(nudge)}
    (run / "results.jsonl").write_text(json.dumps(rec) + "\n")
    return tmp_path


def test_run_episodes_keep_successful_prompt_v2_dev_runs_only(tmp_path):
    fam = {("web", "t-1"): "web:s:t"}
    for kw, stat in (({"success": False}, "runs_not_success"), ({"prompt_version": "v1"}, "runs_not_prompt_v2"),
                     ({"nudge": True}, "runs_nudged"), ({"task": "t-2"}, "runs_not_clear_dev")):
        stats = collections.Counter()
        assert native.run_episodes([recording(tmp_path / stat, **kw)], fam, stats) == []
        assert stats[stat] == 1
    stats = collections.Counter()
    eps = native.run_episodes([recording(tmp_path / "ok")], fam, stats)
    assert len(eps) == 1 and eps[0]["family"] == "web:s:t" and eps[0]["goal"] == "Goal: do it"
    assert [c.tool for c in eps[0]["calls"]] == ["snapshot", "act", "done"]   # parallel calls split in order
    items = native.episode_items(eps[0], {}, SCHEMAS, 12000, 3, 20, VALIDATORS, stats)
    assert [it.meta["tool"] for it in items] == ["snapshot", "act", "done"]
    last = items[-1].messages
    assert last[0]["content"] == "SYS" and last[1]["content"] == "Goal: do it"   # set's prompt, run's own goal
    assert [m["role"] for m in last[2:]] == ["assistant", "tool", "assistant", "tool", "assistant"]


def test_run_families_need_an_all_dev_ledger_and_clear_rights(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("".join(json.dumps(r) + "\n" for r in (
        {"platform": "mac", "task_id": "a", "family_id": "mac:x:a", "split": "dev"},
        {"platform": "mac", "task_id": "b", "family_id": "mac:x:b", "split": "dev"},
        {"platform": "mac", "task_id": "b", "family_id": "mac:x:b", "split": "held_out"},
        {"platform": "web", "task_id": "w", "family_id": "web:s:w", "split": "dev"},
        {"platform": "web", "task_id": "v", "family_id": "web:s:v", "split": "dev"})))
    pool = tmp_path / "pool.jsonl"
    pool.write_text(json.dumps({"platform": "web", "task_id": "w", "split": "dev", "rights": "train_ok"}) + "\n"
                    + json.dumps({"platform": "web", "task_id": "v", "split": "dev", "rights": "eval_only"}) + "\n")
    assert native.run_families(ledger, pool) == {("mac", "a"): "mac:x:a", ("web", "w"): "web:s:w"}
