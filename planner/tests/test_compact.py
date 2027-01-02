import json

import pytest

from planner_fakes import FakeProvider
from grounder_planner.client import GrounderClient, parse_receipt
from grounder_planner.compact import CompactSession, compact_system_prompt
from grounder_planner.decisions import (Decision, DecisionError, decision_schema, parse_decision, translate, validate)
from grounder_planner.session import Limits, Trace
from grounder_planner.state import CompactState, Effect, goal_constraints, legal_actions

FORM = json.dumps({"surface": "web-1", "revision": 1, "kind": "snapshot", "data": {"other_controls": [
    {"ref": "web-1:r1:n1", "role": "textbox", "label": "Email address"},
    {"ref": "web-1:r1:n3", "role": "radio", "label": "Express"},
    {"ref": "web-1:r1:n5", "role": "button", "label": "Create account"}],
    "collections": [{"name": "Orders", "handle": "C1", "kind": "table", "coverage": {"seen": 3, "total": 9, "complete": False}}]}})


def form_state(goal="Task: Sign up with email ada@example.com and Express shipping.") -> CompactState:
    state = CompactState(goal, "web", server_ops=["click", "type", "select_option", "set_checked", "key", "back", "scroll"])
    state.observe(parse_receipt("snapshot", FORM), "snapshot")
    state.step = 1
    state.render()
    return state


def ids(state):
    return {el.name: el.eid for el in state.visible}


def test_legal_actions_follow_role_and_server_operations():
    assert legal_actions("button", (), "web") == ["click"]
    assert set(legal_actions("textbox", (), "web")) >= {"type", "replace", "append", "replace_submit"}
    assert legal_actions("radio", (), "web", ["click", "set_checked"]) == ["set_checked", "click"]
    assert "select_option" in legal_actions("popupbutton", (), "desktop")
    assert legal_actions("image", ("type", "click", "context_menu"), "desktop") == ["type", "replace", "append",
                                                                                      "replace_submit", "click",
                                                                                      "context_menu"]
    assert legal_actions("text", (), "web", fact=True) == []


def test_state_render_has_short_ids_legal_actions_and_constraints():
    state = form_state()
    text = state.render()
    assert 'e1 textbox "Email address" [type,replace,append,replace_submit,click]' in text
    assert '"ada@example.com"' in text and "Unresolved constraints" in text
    assert "C1" in text and "traverse" in text and "Legal ops:" in text
    assert all(el.ref.startswith("web-1:r1:") for el in state.visible)  # refs stay outside the prompt
    assert "web-1:r1" not in text


def test_goal_constraints_skip_examples_and_boilerplate():
    values = [c.value for c in goal_constraints("Task: Add the totals and answer with the total, for example $123.00.")]
    assert "$123.00" not in values
    values = [c.value for c in goal_constraints("Goal: In Finder rename comet-draft.txt to comet-final.txt.\n\n"
                                                "A macOS application ... call done with result={\"completed\": true}.")]
    assert values[:2] == ["comet-draft.txt", "comet-final.txt"]


@pytest.mark.parametrize("decision,code", [
    (Decision("act", "e99", "click"), "unknown_target"),
    (Decision("act", "e3", "type", "x"), "illegal_action"),
    (Decision("act", "e1", "type"), "missing_text"),
    (Decision("act", None, "click"), "no_target"),
    (Decision("query"), "bad_query"),
    (Decision("finish", answer=None), "no_evidence"),
    (Decision("finish", answer="FORM-0000"), "unsupported_answer"),
    (Decision("finish", evidence=("e77",)), "bad_evidence"),
])
def test_validation_rejects_before_dispatch(decision, code):
    state = form_state()
    with pytest.raises(DecisionError) as err:
        validate(decision, state)
    assert err.value.code == code and err.value.message


def test_repeat_of_no_change_is_rejected_and_removed_from_legal_actions():
    state = form_state()
    button = state.element_for(ids(state)["Create account"])
    state.add_effect(Effect(1, "act click", "no change", surface="web-1", revision=1, target_key=button.key, action="click"))
    with pytest.raises(DecisionError) as err:
        validate(Decision("act", button.eid, "click"), state)
    assert err.value.code == "repeat_no_change"
    assert state.actions_for(button) == [] and "no effect from click" in state.render()
    state.revision = 2  # a new revision is a new state: the same action is legal again
    validate(Decision("act", button.eid, "click"), state)


@pytest.mark.parametrize("code,blocked", [("disabled", True), ("unsupported", True), ("stale_revision", False)])
def test_repeat_of_a_deterministic_failure_is_rejected(code, blocked):
    state = form_state()
    button = state.element_for(ids(state)["Create account"])
    state.add_effect(Effect(1, "act click", "failed", code, "web-1", 1, button.key, "click", code))
    if blocked:
        with pytest.raises(DecisionError) as err:
            validate(Decision("act", button.eid, "click"), state)
        assert err.value.code == "repeat_no_change" and "no effect from click" in state.render()
    else:  # a stale ref is recovered by a re-snapshot, so the same action stays legal
        validate(Decision("act", button.eid, "click"), state)


def test_translate_one_mcp_call_per_op():
    state = form_state()
    e = ids(state)
    # never an implicit overwrite: type inserts, replace overwrites, an empty type clears
    assert translate(Decision("act", e["Email address"], "type", "a@b.c"), state).arguments == {
        "action": {"op": "type", "ref": "web-1:r1:n1", "text": "a@b.c", "replace": False}}
    assert translate(Decision("act", e["Email address"], "replace", "a@b.c"), state).arguments == {
        "action": {"op": "type", "ref": "web-1:r1:n1", "text": "a@b.c", "replace": True}}
    assert translate(Decision("act", e["Email address"], "type", ""), state).arguments == {
        "action": {"op": "type", "ref": "web-1:r1:n1", "text": "", "replace": True}}
    assert translate(Decision("act", e["Express"], "set_checked", "true"), state).arguments["action"]["checked"] is True
    assert translate(Decision("act", None, "key", "CMD+S"), state).arguments == {"action": {"op": "key", "chord": "CMD+S"}}
    assert translate(Decision("query", query={"collection": "C1", "scope": "traverse"}), state).tool == "read_rows"
    assert translate(Decision("query", query={"find": "code"}), state).arguments == {"text": "code"}
    assert translate(Decision("inspect"), state).tool == "snapshot"
    assert translate(Decision("finish", answer="X"), state).arguments == {"result": {"answered": "X"}}
    assert translate(Decision("finish", evidence=("e1",)), state).arguments == {"result": {"completed": True}}
    assert translate(Decision("ask", text="Which one?"), state).terminal == "ask"
    assert translate(Decision("stop", reason="blocked"), state).terminal == "stop"


def test_inspect_with_app_name_opens_it_on_desktop():
    state = CompactState("Goal: open Notes", "desktop")
    state.apps = ["Finder", "Notes"]
    assert translate(Decision("inspect", text="notes"), state).arguments == {"destination": {"app": "Notes"}}


def test_parse_decision_and_schema():
    d = parse_decision('{"op":"act","target":"e2","action":"click","text":null,"query":null,"answer":null,'
                       '"evidence":null,"reason":"' + "word " * 30 + '"}')
    assert d.op == "act" and d.target == "e2" and len(d.reason.split()) == 20
    with pytest.raises(DecisionError):
        parse_decision("click the button")
    schema = decision_schema(["e1", "e2"], ["e1", "e2", "e3"], ["click"], ["act", "finish"])
    act, finish = schema["anyOf"]
    assert act["properties"]["op"] == {"const": "act"} and finish["properties"]["op"] == {"const": "finish"}
    assert set(act["required"]) == set(act["properties"]) == {"op", "steps", "reason"}
    step = act["properties"]["steps"]["items"]
    assert step["properties"]["target"]["anyOf"][0] == {"enum": ["e1", "e2"]} and act["properties"]["steps"]["maxItems"] == 16
    assert set(step["required"]) == {"target", "action", "text"}
    assert finish["properties"]["tag"] == {"enum": ["answered", "completed", "not_found", "blocked"]}
    assert finish["properties"]["evidence"]["items"] == {"enum": ["e1", "e2", "e3"]}
    assert decision_schema([])["anyOf"][0]["properties"]["steps"]["items"]["properties"]["target"] == {"type": "null"}


class RecordingClient(GrounderClient):
    """Records every call that actually reaches the MCP server."""

    dispatched: list

    async def call(self, name, arguments=None):
        self.dispatched.append((name, arguments))
        return await super().call(name, arguments)


async def run_compact(cmd, turns, tmp_path, goal="Task: press Next.", **kw):
    provider = FakeProvider(turns)
    async with RecordingClient(cmd) as client:
        client.dispatched = []
        trace = Trace(tmp_path / "trace.jsonl")
        session = CompactSession(client, provider, goal, "web", Limits(max_turns=kw.pop("max_turns", 10)), trace, **kw)
        result = await session.run()
    events = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    return result, provider, client.dispatched, events


def decision(op, target=None, action=None, **kw):
    return {"op": op, "target": target, "action": action, "text": kw.get("text"), "query": kw.get("query"),
            "answer": kw.get("answer"), "evidence": kw.get("evidence"), "reason": "test"}


async def test_invalid_targets_never_reach_dispatch(fake_server_cmd, tmp_path):
    turns = [decision("act", "e99", "click"),  # unknown id
             decision("act", "e1", "type", text="x"),  # illegal action for a button
             "not json at all",
             decision("act", "e1", "click"),  # valid: the Next button
             decision("finish", answer=None, evidence=["e1"])]
    result, provider, dispatched, events = await run_compact(fake_server_cmd, turns, tmp_path)
    acts = [args for name, args in dispatched if name == "act"]
    assert acts == [{"action": {"op": "click", "ref": "web-1:r1:n1"}}]
    assert result.rejected_decisions == 3
    assert result.rejections_by_code == {"unknown_target": 1, "illegal_action": 1, "not_json": 1}
    assert result.outcome == "done" and result.done_called
    # Trace audit: every dispatched act targets a ref that was in the visible map when it was decided.
    for ev in events:
        if ev["type"] == "decision" and ev["tool"] == "act":
            assert ev["decision"]["target"] in ev["visible"] and ev["target_ref"] == ev["arguments"]["action"]["ref"]
    assert [e["type"] for e in events].count("rejected") == 3
    assert "Rejected your last decision" in provider.prompts[1][1]["content"]


async def test_initial_observation_prefix_and_schema(fake_server_cmd, tmp_path):
    turns = [decision("query", query={"collection": "Rows"}), decision("finish", answer="b", evidence=None)]
    result, provider, dispatched, events = await run_compact(fake_server_cmd, turns, tmp_path,
                                                             goal="Task: which row is second? Answer with it.")
    assert dispatched[0] == ("snapshot", {}) and result.auto_calls == 1
    assert result.outcome == "done" and result.answer == "b" and result.first_dispatch_ms is not None
    # The stable prefix (system prompt, goal) is identical on every step; only the state after it changes.
    sys0, user0 = provider.prompts[0]
    for prompt in provider.prompts[1:]:
        assert prompt[0] == sys0 and prompt[1]["content"].startswith("Task: which row is second? Answer with it.")
    fmt = provider.formats[0]["json_schema"]["schema"]
    assert fmt["anyOf"][0]["properties"]["steps"]["items"]["properties"]["target"]["anyOf"][0]["enum"] == ["e1"]
    assert all(s["state_chars"] > 0 for s in result.steps)


async def test_ask_and_stop_end_the_turn_without_dispatch(fake_server_cmd, tmp_path):
    result, _, dispatched, _ = await run_compact(fake_server_cmd, [decision("ask", text="Which invoice?")], tmp_path)
    assert result.outcome == "asked" and result.handback == "Which invoice?" and dispatched == [("snapshot", {})]
    result, _, dispatched, _ = await run_compact(fake_server_cmd, [decision("stop", text="cannot")], tmp_path)
    assert result.outcome == "stopped" and not result.done_called


async def test_repeated_request_is_rejected_then_op_is_banned(fake_server_cmd, tmp_path):
    q = decision("query", query={"collection": "Rows"})
    turns = [q, q, decision("finish", answer="b")]
    result, provider, dispatched, _ = await run_compact(fake_server_cmd, turns, tmp_path, goal="Task: answer with the second row.")
    assert [n for n, _ in dispatched].count("read_rows") == 1 and result.rejections_by_code == {"repeat_call": 1}
    assert "query" not in [b["properties"]["op"]["const"] for b in provider.formats[2]["json_schema"]["schema"]["anyOf"]]
    assert result.outcome == "done"


async def test_consecutive_rejections_stall(fake_server_cmd, tmp_path):
    result, _, dispatched, _ = await run_compact(fake_server_cmd, [decision("act", "e42", "click")] * 6, tmp_path)
    assert result.outcome == "stalled" and result.rejected_decisions == 4 and dispatched == [("snapshot", {})]


async def test_correction_reobserves_and_updates_constraints(fake_server_cmd, tmp_path):
    turns = [decision("act", "e1", "click"), decision("finish", answer=None, evidence=["e1"])]
    result, provider, dispatched, events = await run_compact(fake_server_cmd, turns, tmp_path,
                                                             corrections=[(2, "Actually use the code 'ZX-9'.")])
    assert any(e["type"] == "correction" for e in events)
    assert [n for n, _ in dispatched].count("snapshot") >= 2
    assert "User corrections" in provider.prompts[-1][1]["content"] and '"ZX-9"' in provider.prompts[-1][1]["content"]


def test_compact_prompt_mentions_every_op():
    text = compact_system_prompt("desktop", "Finish with done.")
    for op in ("act", "query", "inspect", "ask", "finish", "stop"):
        assert f"- {op}:" in text
    assert "Finish with done." in text


class StopGate:
    """A conversation's gate: should_stop() turns true after ``after`` checks."""

    def __init__(self, after):
        self.after, self.checks = after, 0

    def should_stop(self):
        self.checks += 1
        return self.checks > self.after


async def test_gate_stops_the_compact_arm_before_dispatch(fake_server_cmd, tmp_path):
    # checks: initial snapshot dispatch (1), first model turn (2), then the act's dispatch (3) is refused
    turns = [decision("act", "e1", "click"), decision("finish", answer=None, evidence=["e1"])]
    result, provider, dispatched, events = await run_compact(fake_server_cmd, turns, tmp_path, gate=StopGate(2))
    assert result.outcome == "stopped" and not result.done_called
    assert dispatched == [("snapshot", {})]  # the act was never sent
    assert [e for e in events if e["type"] == "not_dispatched"][0]["name"] == "act"
    assert len(provider.prompts) == 1  # and no further model turn


async def test_gate_stops_the_compact_arm_before_the_next_model_turn(fake_server_cmd, tmp_path):
    result, provider, dispatched, _ = await run_compact(fake_server_cmd, [decision("act", "e1", "click")], tmp_path,
                                                         gate=StopGate(1))
    assert result.outcome == "stopped" and provider.prompts == [] and dispatched == [("snapshot", {})]


async def test_cancel_aborts_the_compact_generation(fake_server_cmd, tmp_path):
    import threading
    import time as _time

    from grounder_planner.providers.base import ProviderError

    class Slow(FakeProvider):
        def chat(self, messages, tools, *, thinking=False, response_format=None, cancel=None):
            while not cancel.is_set():
                _time.sleep(0.005)
            raise ProviderError("cancelled")

    cancel = threading.Event()
    async with RecordingClient(fake_server_cmd) as client:
        client.dispatched = []
        session = CompactSession(client, Slow([]), "Task: press Next.", "web", Limits(max_turns=5),
                                 Trace(tmp_path / "t.jsonl"), cancel=cancel)
        threading.Timer(0.1, cancel.set).start()
        started = _time.perf_counter()
        result = await session.run()
    assert result.outcome == "stopped" and _time.perf_counter() - started < 2
    assert client.dispatched == [("snapshot", {})]


def test_a_desktop_append_puts_the_caret_at_the_end_first():
    from grounder_planner.decisions import Decision, translate
    from grounder_planner.state import CompactState, Element
    state = CompactState("Add the total to summary.txt", "desktop")
    el = Element("e1", ("ctl", "ax-textedit", "ax0"), surface="ax-textedit", role="textbox", name="", ref="ax-textedit:r1:ax0")
    state.elements[el.key] = el
    state.by_eid["e1"] = el
    call = translate(Decision("act", "e1", "append", "Total: $5.00"), state)
    assert call.arguments["actions"] == [{"op": "click", "ref": "ax-textedit:r1:ax0"}, {"op": "key", "chord": "CMD+DOWN"},
                                         {"op": "type", "text": "Total: $5.00", "replace": False}]
