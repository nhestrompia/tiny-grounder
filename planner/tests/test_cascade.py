"""Cascade mode: label building, threshold choice, label log-probabilities and the step loop (no models, no MCP)."""
from __future__ import annotations

import json
from typing import Any

import pytest

from grounder_planner.cascade import (CascadeSession, CascadeSettings, app_from_goal, find_queries, receipt_next_call,
                                      wants_value, window)
from grounder_planner.cascade_eval import pick_threshold, pr_at, router_report
from grounder_planner.cascade_labels import (Call, compress_receipt, episode_examples, family_folds, goal_core,
                                             render_state)
from grounder_planner.cascade_models import label_probs
from grounder_planner.client import ToolInfo, parse_receipt
from grounder_planner.providers.base import ProviderTurn, StepUsage, ToolCall
from grounder_planner.session import Limits, Trace

MAC_GOAL = ("Goal: In Calculator, compute 128 + 256 using the graphical keypad and leave the result on the display.\n"
            "The virtual machine's local date is 2026-12-21.\n\nA macOS application for this task is already open ...")


def rec(kind: str, data: dict[str, Any], revision: int = 1, surface: str = "ax-calculator") -> str:
    return json.dumps({"surface": surface, "revision": revision, "kind": kind, "data": data})


def err(code: str) -> str:
    return json.dumps({"surface": "", "revision": 0, "error": {"code": code, "detail": code}})


SNAP = rec("snapshot", {"other_controls": [{"ref": "ax-calculator:r1:ax3", "role": "button", "label": "1"}]})
ACT_OK = rec("act", {"status": "settled", "changed": ["page content changed"], "readback": {"value": "384"}}, 2)
DONE = '{"done":true}'


# ---------------------------------------------------------------- labels


def test_goal_core_strips_boilerplate():
    assert goal_core(MAC_GOAL).startswith("In Calculator, compute 128 + 256")
    assert "virtual machine" not in goal_core(MAC_GOAL)
    web = "The browser is already open at the task start page: http://x/\n\nTask: Which attribute boosts links?"
    assert goal_core(web) == "Which attribute boosts links?"
    wa = "Task: You are an agent.\n- **Task Objective:** `Get the monthly count of orders.`\n"
    assert goal_core(wa) == "Get the monthly count of orders."


def test_render_state_keeps_most_recent_receipt_last_and_drops_refs():
    hist = [Call("snapshot", {}, SNAP), Call("act", {"action": {"op": "click", "ref": "ax-calculator:r1:ax3"}}, ACT_OK)]
    text = render_state(MAC_GOAL, hist, keep=3)
    assert text.startswith("GOAL: In Calculator")
    assert text.rindex("[2] act") > text.index("[1] snapshot")
    assert "ax-calculator:r1:ax3" not in text  # refs are dropped from receipts and arguments
    assert '"op":"click"' in text and '"value":"384"' in text


def test_render_state_clips_long_old_receipts_but_not_the_latest():
    big = rec("snapshot", {"text": "x" * 5000})
    hist = [Call("snapshot", {}, big), Call("act", {}, rec("act", {"status": "settled", "tail": "END"}))]
    text = render_state("Goal: In Notes, do it.", hist, keep=3, budget=2400)
    assert len(text) <= 2400 + 200
    assert text.endswith('"tail":"END"}}')


def test_compress_receipt_drops_targeting_fields():
    out = compress_receipt(rec("find", {"matches": [{"ref": "a:r1:n1", "text": "Save", "actions": [{"ref": "a"}]}]}))
    assert "a:r1:n1" not in out and '"text":"Save"' in out and "actions" not in out


def calls_passed() -> list[Call]:
    return [Call("snapshot", {}, SNAP), Call("act", {"action": {"op": "click"}}, ACT_OK),
            Call("done", {"result": {"completed": True}}, DONE)]


def test_verifier_labels_positive_before_passed_done_and_negatives_earlier():
    ver, rou, _ = episode_examples(MAC_GOAL, calls_passed(), True, {"task_id": "t", "family": "f"})
    assert [(e.meta["step"], e.label, e.meta["kind"]) for e in ver] == [(1, 0, "earlier"), (2, 1, "pre_done")]
    # router: before any call -> snapshot; after the snapshot -> act; the done target is not a router example
    assert [(e.meta["step"], e.label) for e in rou] == [(0, "snapshot"), (1, "act")]


def test_failed_run_states_are_negatives_and_the_pre_done_state_is_false_success():
    ver, rou, _ = episode_examples(MAC_GOAL, calls_passed(), False, {"task_id": "t", "family": "f"})
    assert [(e.label, e.meta["kind"]) for e in ver] == [(0, "failed_run"), (0, "false_success")]
    assert rou == []  # router labels come from passed runs only


def test_redundant_snapshot_after_act_collapses_into_the_act():
    calls = [Call("snapshot", {}, SNAP), Call("act", {}, ACT_OK), Call("snapshot", {}, SNAP), Call("done", {}, DONE)]
    ver, rou, stats = episode_examples(MAC_GOAL, calls, True, {"task_id": "t", "family": "f"})
    kinds = {e.meta["step"]: (e.label, e.meta["kind"]) for e in ver}
    assert kinds[2] == (1, "act_was_enough") and kinds[3] == (1, "pre_done")
    assert all(e.label != "snapshot" or e.meta["step"] == 0 for e in rou)  # the re-read is not taught
    assert stats["router_skipped_done"] == 2  # after the act (collapsed into done) and after the re-read


def test_failed_calls_and_blocked_dones_are_left_out_of_the_verifier():
    calls = [Call("snapshot", {}, err("unknown_surface")), Call("open", {"destination": "Calculator"}, SNAP),
             Call("done", {"result": {"blocked": "no"}}, DONE)]
    ver, _, stats = episode_examples(MAC_GOAL, calls, True, {"task_id": "t", "family": "f"})
    assert [e.meta["step"] for e in ver] == []
    assert stats["verifier_skipped_after_failed_call"] == 1 and stats["verifier_skipped_done_blocked"] == 1


def test_family_folds_are_deterministic_and_cover_each_platform():
    fams = [f"mac:a:{i}" for i in range(7)] + [f"web:b:{i}" for i in range(3)]
    a, b = family_folds(fams, 5), family_folds(list(reversed(fams)), 5)
    assert a == b and set(a) == set(fams)
    assert len({a[f] for f in fams if f.startswith("mac")}) == 5


# ---------------------------------------------------------------- thresholds and metrics


def test_pick_threshold_needs_the_floor_at_every_higher_threshold():
    scores = [0.99, 0.98, 0.97, 0.96, 0.95, 0.9, 0.8]
    labels = [1, 1, 0, 1, 1, 1, 0]
    # precision: 1.0, 1.0, 0.67, 0.75, 0.8, 0.83, 0.71 -> only the top two thresholds keep >= 0.98
    got = pick_threshold(scores, labels, 0.98)
    assert got["threshold"] == 0.98 and got["recall"] == 0.4 and got["fp"] == 0
    assert pick_threshold([0.9, 0.8], [0, 1], 0.98)["threshold"] is None
    assert pr_at(scores, labels, 0.9)[3] == 1


def test_router_report_macro_averages_over_families():
    oof = [{"label": 0, "scores": [0.9, 0.1, 0, 0, 0, 0, 0], "family": "a", "platform": "mac"},
           {"label": 0, "scores": [0.1, 0.9, 0, 0, 0, 0, 0], "family": "a", "platform": "mac"},
           {"label": 1, "scores": [0.1, 0.9, 0, 0, 0, 0, 0], "family": "b", "platform": "web"}]
    rep = router_report(oof, ("act", "find", "snapshot", "read_rows", "open", "ocr", "ask"))
    assert rep["micro"] == round(2 / 3, 4) and rep["macro_family"] == 0.75


def test_label_probs_from_top_logprobs():
    data = {"choices": [{"logprobs": {"content": [{"top_logprobs": [
        {"token": "Yes", "logprob": -0.1}, {"token": " no", "logprob": -2.5}, {"token": "y", "logprob": -0.05}]}]}}]}
    p = label_probs(data, ("no", "yes"))
    assert p["yes"] > 0.9 and abs(sum(p.values()) - 1) < 1e-9  # one-letter "y" is not a label match
    assert label_probs({"choices": [{}]}, ("no", "yes")) == {"no": 0.5, "yes": 0.5}
    r = label_probs({"choices": [{"logprobs": {"content": [{"top_logprobs": [{"token": "read", "logprob": -0.2},
                                                                          {"token": "act", "logprob": -1.0}]}]}}]},
                    ("act", "find", "read_rows"))
    assert max(r, key=r.get) == "read_rows"


# ---------------------------------------------------------------- goal helpers


def test_goal_helpers():
    assert app_from_goal(MAC_GOAL) == "Calculator"
    assert app_from_goal("Goal: In the open Notepad++ document npp-orbit.txt, append a line.") == "Notepad++"
    assert wants_value("Goal: In System Settings, open General > About and report the exact version.")
    assert not wants_value(MAC_GOAL)
    qs = find_queries('Goal: In Finder, rename "draft one.txt" to orbit-final.txt in Harbor Source.')
    assert qs[0] == "draft one.txt" and "orbit-final.txt" in qs and "Harbor Source" in qs and "Finder" not in qs
    nc = receipt_next_call(rec("find", {"next_call": {"tool": "act", "arguments": {"action": {"op": "click"}}}}))
    assert nc == {"tool": "act", "arguments": {"action": {"op": "click"}}}
    assert receipt_next_call("not json") is None


def test_window_stubs_older_tool_results():
    msgs = [{"role": "tool", "content": "a" * 500} for _ in range(5)]
    out = window(msgs, 3, 120)
    assert [len(m["content"]) > 400 for m in out] == [False, False, True, True, True]


# ---------------------------------------------------------------- the loop


class FakeClient:
    def __init__(self, script: dict[str, list[str]], tools: tuple[str, ...] = ("snapshot", "act", "find", "open", "read_rows", "done")):
        self.tools = {n: ToolInfo(n, n, {"type": "object", "properties": {}}) for n in tools}
        self.instructions = "macOS desktop. AX refs."
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, name: str, arguments: dict[str, Any] | None = None):
        self.calls.append((name, arguments or {}))
        queue = self.script.get(name) or []
        text = queue.pop(0) if queue else (DONE if name == "done" else SNAP)
        return parse_receipt(name, text)


class ToolProvider:
    """Answers each turn with the first offered tool (recording what was offered), or a JSON answer."""

    def __init__(self, args: dict[str, dict[str, Any]] | None = None, answer: str = "") -> None:
        self.args = args or {}
        self.answer = answer
        self.offered: list[list[str]] = []

    def chat(self, messages, tools, *, thinking=False, response_format=None, cancel=None):
        names = [t["function"]["name"] for t in tools]
        self.offered.append(names)
        u = StepUsage(prompt_tokens=10, generated_tokens=3)
        if response_format is not None:
            return ProviderTurn(json.dumps({"answered": self.answer}), usage=u)
        name = names[0]
        return ProviderTurn("", [ToolCall(name, self.args.get(name, {"action": {"op": "click", "ref": "ax-calculator:r1:ax3"}}))], u)

    def describe(self):
        return {"provider": "tool-fake"}


class Fixed:
    def __init__(self, labels, table):
        self.labels = labels
        self.table = table  # list of dicts returned in order (last repeats)
        self.seen: list[str] = []

    def scores(self, platform, text):
        self.seen.append(text)
        return self.table.pop(0) if len(self.table) > 1 else self.table[0]


def router_always(tool: str) -> Fixed:
    labels = ("act", "find", "snapshot", "read_rows", "open", "ocr", "ask")
    return Fixed(labels, [{lab: (0.9 if lab == tool else 0.01) for lab in labels}])


async def run(client, provider, goal=MAC_GOAL, verifier=None, router=None, **kw):
    s = CascadeSession(client, provider, goal, "desktop", Limits(max_turns=8, max_wall_seconds=30), Trace(None),
                       verifier=verifier, router=router, settings=CascadeSettings(**kw), desktop_os="macos")
    return s, await s.run()


async def test_cascade_observes_acts_then_planner_builds_done():
    client = FakeClient({"snapshot": [SNAP], "act": [ACT_OK]})
    provider = ToolProvider()
    verifier = Fixed(("no", "yes"), [{"no": 0.9, "yes": 0.1}, {"no": 0.01, "yes": 0.99}])
    s, res = await run(client, provider, verifier=verifier, router=router_always("act"), verifier_threshold=0.95)
    assert [c[0] for c in client.calls] == ["snapshot", "act", "done"]
    assert client.calls[-1][1] == {"result": {"completed": True}}
    assert res.outcome == "done" and res.done_called
    assert all("done" not in names for names in provider.offered)  # the model is never offered done
    assert provider.offered == [["act"]]  # router chose act; only act was offered
    assert "[2] act" in verifier.seen[-1]


async def test_verifier_yes_before_any_effect_is_not_acted_on_for_an_action_goal():
    client = FakeClient({"snapshot": [SNAP, SNAP], "act": [ACT_OK]})
    verifier = Fixed(("no", "yes"), [{"no": 0.0, "yes": 1.0}])
    _, res = await run(client, ToolProvider(), verifier=verifier, router=router_always("act"))
    assert [c[0] for c in client.calls] == ["snapshot", "act", "done"]


async def test_value_goal_answers_from_readback_without_the_model():
    goal = "Goal: In System Settings, open General > About and report the exact version in the done result."
    client = FakeClient({"snapshot": [SNAP], "act": [rec("act", {"status": "settled", "readback": {"value": "26.6"}}, 2)]})
    provider = ToolProvider(answer="WRONG")
    verifier = Fixed(("no", "yes"), [{"no": 0.9, "yes": 0.1}, {"no": 0.0, "yes": 1.0}])
    await run(client, provider, goal=goal, verifier=verifier, router=router_always("act"))
    assert client.calls[-1] == ("done", {"result": {"answered": "26.6"}})


async def test_value_goal_without_readback_asks_the_model_for_the_value_only():
    goal = "Goal: In System Settings, open General > About and report the exact version in the done result."
    client = FakeClient({"snapshot": [SNAP]})
    provider = ToolProvider(answer="26.6")
    verifier = Fixed(("no", "yes"), [{"no": 0.0, "yes": 1.0}])
    await run(client, provider, goal=goal, verifier=verifier, router=router_always("act"))
    assert client.calls == [("snapshot", {}), ("done", {"result": {"answered": "26.6"}})]
    assert provider.offered == [[]]  # the value turn offers no tools (a JSON answer under a schema)


async def test_unknown_surface_opens_the_app_the_goal_names():
    client = FakeClient({"snapshot": [err("unknown_surface"), SNAP], "act": [ACT_OK]})
    verifier = Fixed(("no", "yes"), [{"no": 1.0, "yes": 0.0}])
    await run(client, ToolProvider(), verifier=verifier, router=router_always("act"))
    assert client.calls[:2] == [("snapshot", {}), ("open", {"destination": "Calculator"})]


async def test_find_takes_its_query_from_the_goal_and_read_rows_follows_next_call():
    goal = 'Goal: In Finder, select "quartz-harbor-7.txt" in the open window.'
    nc = {"tool": "read_rows", "arguments": {"collection": "C2", "scope": "visible"}}
    client = FakeClient({"snapshot": [SNAP], "find": [rec("find", {"matches": [], "next_call": nc}, 2)]})
    router = Fixed(router_always("find").labels, [router_always("find").table[0], router_always("read_rows").table[0]])
    verifier = Fixed(("no", "yes"), [{"no": 1.0, "yes": 0.0}])
    s = CascadeSession(client, ToolProvider(), goal, "desktop", Limits(max_turns=3, max_wall_seconds=30), Trace(None),
                       verifier=verifier, router=router, desktop_os="macos")
    await s.run()
    assert client.calls[1] == ("find", {"text": "quartz-harbor-7.txt"})
    assert client.calls[2] == ("read_rows", {"collection": "C2", "scope": "visible"})


async def test_without_a_router_the_model_picks_any_tool_but_done():
    client = FakeClient({"snapshot": [SNAP]})
    provider = ToolProvider()
    _, res = await run(client, provider, verifier=None, router=None)
    assert all("done" not in o and "screenshot" not in o for o in provider.offered)
    assert res.outcome in ("turn_cap", "stalled")
    assert not res.done_called  # no verifier, no done


async def test_router_ask_hands_back():
    client = FakeClient({"snapshot": [SNAP]})
    _, res = await run(client, ToolProvider(), verifier=Fixed(("no", "yes"), [{"no": 1.0, "yes": 0.0}]),
                       router=router_always("ask"))
    assert res.outcome == "asked" and res.handback


@pytest.mark.parametrize("p_yes,expected", [(0.5, False), (0.95, True)])
async def test_threshold_is_applied(p_yes, expected):
    client = FakeClient({"snapshot": [SNAP], "act": [ACT_OK]})
    verifier = Fixed(("no", "yes"), [{"no": 1 - p_yes, "yes": p_yes}])
    _, res = await run(client, ToolProvider(), verifier=verifier, router=router_always("act"), verifier_threshold=0.9)
    assert res.done_called is expected


def test_folded_scorer_uses_the_fold_that_held_out_the_goal(tmp_path, monkeypatch):
    import grounder_planner.cascade_models as cm

    for name in ("final", "fold0", "fold1"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "model.onnx").write_text("x")
    (tmp_path / "fold1" / "heldout.json").write_text(json.dumps({"goals": [goal_core(MAC_GOAL)]}))
    (tmp_path / "fold0" / "heldout.json").write_text(json.dumps({"goals": ["something else"]}))

    class Stub:
        def __init__(self, path, threads=2):
            self.path, self.labels = path, ("no", "yes")

        def scores(self, platform, text):
            return {"no": 0.0, "yes": 1.0, "from": self.path}

    monkeypatch.setattr(cm, "OnnxClassifier", Stub)
    s = cm.onnx_scorer(str(tmp_path))
    assert isinstance(s, cm.FoldedOnnx)
    assert s.bind(MAC_GOAL.replace("2026-12-21", "2027-01-02")) == "fold1"  # the date line is not part of the goal core
    assert s.scores("mac", "GOAL")["from"].endswith("fold1")
    assert s.bind("Goal: In Notes, add a line.") == "final"


def test_pack_ids_keeps_head_and_the_start_of_the_latest_receipt():
    from grounder_planner.cascade_labels import pack_ids, split_state

    hist = [Call("snapshot", {}, rec("snapshot", {"text": "old " * 400})),
            Call("act", {"action": {"op": "key", "chord": "CMD+S"}}, rec("act", {"status": "settled", "pad": "z " * 400}))]
    text = render_state(MAC_GOAL, hist)
    head, older, latest = split_state(text)
    assert head.startswith("GOAL: In Calculator") and 'NOW: [2] act {"action":{"op":"key","chord":"CMD+S"}}' in head
    assert older.startswith("[1] snapshot") and latest.startswith("[2] act")
    words = lambda t: t.split()  # noqa: E731  (one "token" per word)
    vocab: dict[str, int] = {}
    enc = lambda t: [vocab.setdefault(w, len(vocab) + 10) for w in words(t)]  # noqa: E731
    ids = pack_ids(enc, text, 64, 1, 2, head_tokens=20)
    assert len(ids) == 64 and ids[0] == 1 and ids[-1] == 2
    inv = {v: k for k, v in vocab.items()}
    body = [inv.get(i, "") for i in ids[ids.index(2) + 1:-1]]
    assert body[0] == "[2]" and "CMD+S" in " ".join(body)  # the latest call survives; the old receipt is cut first
    assert "old" not in body


def test_action_goal_is_met_from_its_last_effect_on():
    find = rec("find", {"matches": [{"text": "384"}]}, 2)
    calls = [Call("snapshot", {}, SNAP), Call("act", {"action": {"op": "click"}}, rec("act", {"status": "settled"}, 2)),
             Call("find", {"text": "384"}, find), Call("done", {"result": {"completed": True}}, DONE)]
    ver, _, _ = episode_examples(MAC_GOAL, calls, True, {"task_id": "t", "family": "f", "platform": "mac"})
    assert [(e.meta["step"], e.label, e.meta["kind"]) for e in ver] == [
        (1, 0, "earlier"), (2, 1, "after_last_effect"), (3, 1, "pre_done")]
    assert "op_click" in ver[1].meta["features"] and ver[2].meta["features"]["last_find"] == 1.0


def test_tree_scorer_matches_a_hand_built_ensemble(tmp_path):
    from grounder_planner.cascade_features import TreeScorer

    model = {"names": ["a", "b"], "init": 0.0, "lr": 1.0, "labels": ["no", "yes"],
             "trees": [{"f": [0, -2, -2], "t": [0.5, -2, -2], "l": [1, -1, -1], "r": [2, -1, -1], "v": [0, -1.0, 2.0]}]}
    (tmp_path / "m.json").write_text(json.dumps(model))
    s = TreeScorer(tmp_path / "m.json")
    assert s.margin({"a": 1.0}) == 2.0 and s.margin({}) == -1.0
    assert 0.88 < s.prob({"a": 1.0}) < 0.89


async def test_value_goals_use_their_own_threshold():
    goal = "Goal: In System Settings, open General > About and report the exact version in the done result."
    client = FakeClient({"snapshot": [SNAP]})
    verifier = Fixed(("no", "yes"), [{"no": 0.2, "yes": 0.8}])
    s = CascadeSession(client, ToolProvider(answer="26.6"), goal, "desktop", Limits(max_turns=2, max_wall_seconds=30),
                       Trace(None), verifier=verifier, router=router_always("act"),
                       settings=CascadeSettings(verifier_threshold=0.5, value_threshold=0.95), desktop_os="macos")
    res = await s.run()
    assert not res.done_called  # 0.8 clears the action threshold but not the value one
