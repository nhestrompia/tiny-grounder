"""Native next-call scoring: refs compare every ref-valued field, including short UIA refs (u00:00s)."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "offline_eval_native", Path(__file__).resolve().parents[1] / "finetune/offline_eval_native.py")
ev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev)


def act(ref):
    return ("act", {"action": {"op": "click", "ref": ref}})


def test_short_uia_refs_are_compared():
    s = ev.score(act("u00:005"), act("u04:04s"))
    assert s["tool"] and not s["refs"] and not s["exact"]
    assert ev.score(act("u04:04s"), act("u04:04s"))["refs"]


def test_surface_refs_and_batches():
    gold = ("act", {"actions": [{"op": "click", "ref": "ax-notes:r1:ax39"}, {"op": "type", "ref": "ax-notes:r2:ax40", "text": "x"}]})
    pred = ("act", {"actions": [{"op": "click", "ref": "ax-notes:r1:ax39"}, {"op": "type", "ref": "ax-notes:r2:ax41", "text": "x"}]})
    assert not ev.score(pred, gold)["refs"] and ev.score(gold, gold)["refs"]
    assert ev.refs_of({"text": "see web-1:r2:n5", "surface": "ax-notes"}) == ["web-1:r2:n5"]


def test_gemma_parse_and_rescore_shape():
    pred = ev.parse_text_call('<|tool_call>call:act{action:{op:<|"|>click<|"|>,ref:<|"|>u00:005<|"|>}}<tool_call|>')
    assert pred == act("u00:005")
    rows = [{"family": "f", "platform": "windows", "messages": [{"role": "assistant", "tool_calls": [
        {"function": {"name": "act", "arguments": '{"action": {"op": "click", "ref": "u04:04s"}}'}}]}]}]
    result, per = ev.aggregate(rows, [(pred, "raw")])
    assert result["tool"] == 1 and result["refs"] == 0 and result["by_tool"]["act"]["refs"] == 0


def test_act_scores_ops_and_type_text():
    def row(args):
        import json
        return {"messages": [{"role": "assistant", "tool_calls": [{"function": {"name": "act", "arguments": json.dumps(args)}}]}]}
    gold = {"actions": [{"op": "type", "ref": "u01:002", "text": "Hello  world"}, {"op": "key", "chord": "CTRL+S"}]}
    same = ("act", {"actions": [{"op": "type", "ref": "u01:009", "text": "Hello world"}, {"op": "key", "chord": "CTRL+S"}]})
    wrong = ("act", {"action": {"op": "click", "ref": "u01:002"}})
    s = ev.act_scores([row(gold), row(gold)], [(same, ""), (wrong, "")])
    assert s == {"n": 2, "op_sequence": 1, "type_steps": 2, "type_text": 1}
    full = ev.parse_text_call(ev.FORCE_ACT_PREFIX + 'action:{op:<|"|>click<|"|>,ref:<|"|>u00:005<|"|>}}<tool_call|>')
    assert full == act("u00:005")
