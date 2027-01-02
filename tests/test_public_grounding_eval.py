"""tools.public_grounding_eval: Gemma 4 tool-call parsing and ref scoring (no model)."""
from __future__ import annotations

from tools.public_grounding_eval import parse_call, score, summarize

Q = '<|"|>'


def test_parses_gemma4_tool_calls():
    text = f"<|tool_call>call:act{{action:{{op:{Q}click{Q},ref:{Q}ax-clock:r1:ax22{Q}}}}}<tool_call|>"
    assert parse_call(text) == ("act", {"action": {"op": "click", "ref": "ax-clock:r1:ax22"}})
    batch = (f"<|tool_call>call:act{{actions:[{{op:{Q}type{Q},ref:{Q}u00:00b{Q},text:{Q}a, b{Q},replace:true}},"
             f"{{op:{Q}key{Q},chord:{Q}ENTER{Q}}}]}}<tool_call|>")
    assert parse_call(batch) == ("act", {"actions": [{"op": "type", "ref": "u00:00b", "text": "a, b", "replace": True},
                                                     {"op": "key", "chord": "ENTER"}]})
    assert parse_call("<|tool_call>call:snapshot{}<tool_call|>") == ("snapshot", {})
    assert parse_call(f"<|tool_call>call:snapshot{{budget:1200}}") == ("snapshot", {"budget": 1200})  # cut at max_tokens


def test_parses_json_and_qwen_fallbacks_and_prose():
    assert parse_call('{"name": "find", "arguments": {"text": "Save"}}') == ("find", {"text": "Save"})
    assert parse_call("<function=find><parameter=text>Save</parameter></function>") == ("find", {"text": "Save"})
    assert parse_call("I will click the button.") is None


def test_score_refs_only_on_ref_acts():
    gold = ("act", {"action": {"op": "click", "ref": "u00:00s"}})
    assert score(("act", {"action": {"op": "click", "ref": "u00:00s"}}), gold) | {} == {
        "call": True, "tool": True, "op": True, "exact": True, "ref_case": True, "refs": True}
    wrong = score(("act", {"action": {"op": "click", "ref": "u00:00t"}}), gold)
    assert wrong["tool"] and wrong["op"] and not wrong["refs"] and not wrong["exact"]
    assert not score(("snapshot", {}), gold)["refs"]
    assert score(None, gold)["call"] is False
    key = score(("act", {"action": {"op": "key", "chord": "CMD+S"}}), ("act", {"action": {"op": "key", "chord": "CMD+S"}}))
    assert key["ref_case"] is False and key["exact"]


def test_summarize_groups():
    per = [{"platform": "web", "source": "native", "gold": "act", "call": True, "tool": True, "op": True, "exact": False,
            "ref_case": True, "refs": True},
           {"platform": "mac", "source": "native", "gold": "act", "call": False, "tool": False, "op": False, "exact": False,
            "ref_case": True, "refs": False}]
    s = summarize(per)
    assert s["all"]["ref_n"] == 2 and s["all"]["ref_acc"] == 0.5 and s["all"]["no_call"] == 1
    assert s["platform:web"]["ref_acc"] == 1.0
