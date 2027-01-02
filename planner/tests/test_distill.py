"""Step 4 data builders: compact decision canonicalization, direct-trace replay, compact-trace reading, balancing."""
from __future__ import annotations

import collections
import json
from pathlib import Path

import pytest

from grounder_planner.decisions import decision_schema
from grounder_planner.distill.build import Item, Reject, balance, canonical, extract_profiles, state_key
from grounder_planner.distill.replay import RecCall, replay
from grounder_planner.distill.sources import read_claude, read_compact

WEB_OPS = ["click", "type", "select_option", "set_checked", "scroll", "key", "back", "hover", "focus", "select", "expand"]
TOOLS = ["snapshot", "find", "read_rows", "act", "open", "screenshot", "done"]


def snap(rev: int, controls: list[dict], title: str = "Form") -> str:
    return json.dumps({"surface": "web-1", "revision": rev, "kind": "snapshot",
                       "data": {"surface": {"id": "web-1", "title": title, "url": "http://x/form"}, "controls": controls}})


def act_receipt(rev: int, changed: list[str], readback: dict | None = None) -> str:
    data = {"status": "settled", "changed": changed}
    if readback is not None:
        data["readback"] = readback
    return json.dumps({"surface": "web-1", "revision": rev, "kind": "act", "data": data})


CONTROLS = [{"ref": "web-1:r1:n1", "role": "textbox", "label": "Name"},
            {"ref": "web-1:r1:n2", "role": "button", "label": "Save"}]


def recorded_form() -> list[RecCall]:
    return [
        RecCall("snapshot", {}, snap(1, CONTROLS)),
        RecCall("screenshot", {}, json.dumps({"surface": "web-1", "revision": 1, "kind": "screenshot", "data": {}})),
        RecCall("act", {"action": {"op": "type", "ref": "web-1:r1:n1", "text": "Ada"}}, act_receipt(2, ["value changed"], {"value": "Ada"}),
                reason="Type the name into the Name field."),
        RecCall("act", {"actions": [{"op": "click", "ref": "web-1:r1:n2"}]}, act_receipt(3, ["page content changed"])),
        RecCall("done", {"result": {"completed": True}}, json.dumps({"done": True})),
    ]


def test_replay_maps_each_recorded_call_to_a_compact_decision():
    s = replay(recorded_form(), "Enter Ada as the name and save the form.", "web", server_ops=WEB_OPS, tool_names=TOOLS,
               instructions="")
    ops = [json.loads(json.dumps(e.decision))["op"] for e in s.examples]
    assert ops == ["act", "act", "finish"]
    first = s.examples[0]
    assert first.decision["target"] == "e1" and first.decision["action"] == "replace" and first.decision["text"] == "Ada"
    # a recorded web type without replace overwrote the field: the compact arm says so with replace
    assert first.decision["reason"] == "Type the name into the Name field."
    assert "--- Current state (step 1) ---" in first.user and 'e1 textbox "Name"' in first.user
    assert s.examples[2].decision["evidence"]  # evidence ids come from the state, never invented
    assert s.stats.stopped_at == "" and s.stats.skipped_reads == 1 and s.stats.unconsumed == 0
    assert first.system.startswith("You control a web browser")


def test_replay_stops_at_a_world_changing_call_it_cannot_express():
    calls = recorded_form()
    calls[2] = RecCall("act", {"actions": [{"op": "type", "ref": "web-1:r1:n1", "text": "Ada"},
                                          {"op": "click", "ref": "web-1:r1:n2"}]}, act_receipt(3, ["page content changed"]))
    s = replay(calls, "Enter Ada as the name and save the form.", "web", server_ops=WEB_OPS, tool_names=TOOLS, instructions="")
    assert s.examples == []
    assert s.stats.stopped_at == "unmappable:act_batch"
    assert s.stats.unconsumed == 3  # the batch and everything after it


def test_replay_rejects_a_finish_whose_answer_the_state_does_not_show():
    calls = [RecCall("snapshot", {}, snap(1, CONTROLS)),
             RecCall("screenshot", {}, json.dumps({"surface": "web-1", "revision": 1, "kind": "screenshot", "data": {}})),
             RecCall("done", {"result": {"answered": "Order 4471"}}, json.dumps({"done": True}))]
    s = replay(calls, "What is the order number?", "web", server_ops=WEB_OPS, tool_names=TOOLS, instructions="")
    assert s.examples == [] and s.stats.stopped_at.startswith("rejected:")


def test_replay_never_invents_the_initial_observation():
    calls = [RecCall("open", {"destination": "http://x/form"}, snap(1, CONTROLS)),
             RecCall("done", {"result": {"blocked": "Which name should I enter?"}}, json.dumps({"done": True}))]
    s = replay(calls, "Fill in the form.", "web", server_ops=WEB_OPS, tool_names=TOOLS, instructions="")
    assert [e.op for e in s.examples] == ["inspect", "ask"]
    assert s.examples[0].auto_snapshot_missing
    assert "This view lists no controls" in s.examples[0].user


def test_replay_drops_a_decision_whose_call_failed_and_keeps_the_recovery():
    err = json.dumps({"surface": "web-1", "revision": 1, "error": {"code": "disabled", "detail": "Save is disabled"}})
    calls = [RecCall("snapshot", {}, snap(1, CONTROLS)),
             RecCall("act", {"action": {"op": "click", "ref": "web-1:r1:n2"}}, err),
             RecCall("act", {"action": {"op": "type", "ref": "web-1:r1:n1", "text": "Ada"}}, act_receipt(2, ["value changed"], {"value": "Ada"}))]
    s = replay(calls, "Enter Ada as the name and save.", "web", server_ops=WEB_OPS, tool_names=TOOLS, instructions="")
    assert [(e.op, e.after_error) for e in s.examples] == [("act", True)]
    assert s.stats.failed_dispatch == 1


def test_canonical_matches_the_grammar_branch_and_caps_the_reason():
    text = canonical({"text": None, "op": "act", "action": "click", "target": "e3", "reason": "word " * 30, "answer": None})
    obj = json.loads(text)
    assert list(obj) == ["op", "steps", "reason"] and obj["steps"] == [{"target": "e3", "action": "click", "text": None}]
    assert len(obj["reason"].split()) == 20 and len(obj["reason"]) <= 120
    assert ", " not in text  # compact separators
    finish = json.loads(canonical({"op": "finish", "answer": "42", "evidence": ["e1", "e2", "e3", "e4"]}))
    assert finish["evidence"] == ["e1", "e2", "e3"]
    query = json.loads(canonical({"op": "query", "query": {"limit": 99, "collection": "C1", "scope": "traverse"}}))
    assert list(query["query"]) == ["collection", "scope", "limit"] and query["query"]["limit"] == 50
    with pytest.raises(Reject):
        canonical({"op": "stop", "text": "x" * 301})
    with pytest.raises(Reject):
        canonical({"op": "ask", "text": ""})


def test_canonical_output_validates_against_the_inference_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema = decision_schema(["e1", "e2"], ["e1", "e2"], ["click", "type"])
    for d in ({"op": "act", "target": "e1", "action": "click", "text": None, "reason": "go"},
              {"op": "finish", "answer": None, "evidence": ["e2"], "reason": "done"},
              {"op": "query", "query": {"find": "total"}, "reason": "look"},
              {"op": "inspect", "target": None, "text": None, "reason": "look"}):
        jsonschema.validate(json.loads(canonical(d)), schema)


def test_read_compact_keeps_accepted_decisions_and_marks_failed_calls(tmp_path: Path):
    rows = [
        {"type": "session_start", "arm": "compact", "goal": "Save the form", "platform": "web", "desktop_os": "",
         "system_prompt": "SYS", "server_ops": ["click"], "server_instructions": "INS", "tools": ["act"], "time": 5},
        {"type": "call", "name": "snapshot", "ok": True, "auto": "initial observation"},
        {"type": "model_step", "turn": 1, "content": "{}", "state": "S1"},
        {"type": "rejected", "turn": 1, "code": "unknown_target"},
        {"type": "model_step", "turn": 2, "content": "{}", "state": "S2"},
        {"type": "decision", "turn": 2, "decision": {"op": "act", "target": "e2", "action": "click"}, "tool": "act"},
        {"type": "call", "name": "act", "ok": False, "error_code": "disabled"},
        {"type": "model_step", "turn": 3, "content": "{}", "state": "S3"},
        {"type": "decision", "turn": 3, "decision": {"op": "act", "target": "e1", "action": "type", "text": "Ada"}, "tool": "act"},
        {"type": "call", "name": "act", "ok": True},
        {"type": "model_step", "turn": 4, "content": "{}", "state": "S4"},
        {"type": "decision", "turn": 4, "decision": {"op": "ask", "text": "Which one?"}, "tool": "", "terminal": "ask"},
        {"type": "session_end", "outcome": "asked"},
        {"type": "turn_checked", "index": 0, "passed": True},
    ]
    path = tmp_path / "t.planner.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    [turn] = read_compact(path)
    assert turn.passed is True and turn.system == "SYS"
    assert [(s["op"], s["ok"], s["after_error"]) for s in turn.steps] == [("act", False, False), ("act", True, True), ("ask", True, False)]
    assert turn.steps[0]["user"] == "Save the form\n\n--- Current state (step 2) ---\nS2"
    assert extract_profiles([path]) == {"web": {"server_ops": ["click"], "tools": ["act"], "instructions": "INS", "source": str(path)}}


def test_read_claude_pairs_results_and_stops_at_the_second_user_turn(tmp_path: Path):
    rows = [
        {"type": "system", "subtype": "init", "tools": ["mcp__ui__snapshot", "mcp__ui__done", "Bash"]},
        {"type": "user", "message": {"content": "goal text"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Looking first."},
                                                      {"type": "tool_use", "id": "a", "name": "mcp__ui__snapshot", "input": {}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a", "content": [{"type": "text", "text": "R1"}]}]}},
        {"type": "user", "message": {"content": "and now the other one"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "b", "name": "mcp__ui__done", "input": {}}]}},
    ]
    path = tmp_path / "x.agent.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    tr = read_claude(path)
    assert tr.tools == ["snapshot", "done"]
    assert [(c.tool, c.text, c.reason) for c in tr.calls] == [("snapshot", "R1", "Looking first.")]
    assert tr.user_turns == 2 and tr.later_calls == 1


def _item(family: str, op: str, n: int, task: str = "t") -> Item:
    return Item([{"role": "system", "content": "S"}, {"role": "user", "content": f"G\n\n--- Current state (step {n}) ---\nr{n}"},
                 {"role": "assistant", "content": json.dumps({"op": op})}],
                {"family": family, "op": op, "task_id": task + family, "episode": f"compact:{family}{n % 3}"})


def test_state_key_ignores_revisions_and_step_numbers():
    a, b = _item("f", "act", 1), _item("f", "act", 2)
    assert state_key(a) == state_key(b)


def test_balance_caps_each_family_and_keeps_rare_endings():
    items = [_item("big", "act", i) for i in range(80)] + [_item("big", "finish", 99)]
    items += [_item(f"f{k}", "act", i) for k in range(9) for i in range(10)]
    stats: collections.Counter = collections.Counter()
    out = balance(items, 0.10, 100, 0, stats)
    counts = collections.Counter(it.meta["family"] for it in out)
    assert counts["big"] <= int(0.10 * len(out)) + 1
    assert any(it.meta["family"] == "big" and it.meta["op"] == "finish" for it in out)


def test_valid_families_per_platform() -> None:
    from grounder_planner.distill.build import valid_families
    counts = {f"web:s:{i}": 10 for i in range(20)} | {"mac:a:big": 80} | {f"mac:a:{i}": 5 for i in range(8)}
    counts |= {"windows:x:0": 3, "windows:x:1": 3}
    v = valid_families(counts, 0.10)
    for plat in ("web", "mac", "windows"):
        fams = [f for f in counts if f.startswith(plat + ":")]
        held = sum(counts[f] for f in v if f.startswith(plat + ":"))
        assert held >= 1
        assert held <= max(0.10 * sum(counts[f] for f in fams), min(counts[f] for f in fams if f in v))
    assert v == valid_families(dict(sorted(counts.items())), 0.10)
