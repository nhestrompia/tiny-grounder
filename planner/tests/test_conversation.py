"""Conversation runner: carry-over, references, corrections, stop, confirmation and focus, on a fake desktop."""
from __future__ import annotations

import asyncio
import json
import re
import sys
import threading
import time
from pathlib import Path

import pytest

from grounder_planner.client import GrounderClient
from grounder_planner.conversation import Conversation, GoalWriter, consequential_effects
from grounder_planner.providers.base import ProviderError, ProviderTurn, StepUsage, ToolCall
from grounder_planner.session import Limits, Trace
from grounder_planner.utterance import Constraints, merge, parse

HERE = Path(__file__).resolve().parent
FAKE_DESKTOP = [sys.executable, str(HERE / "fake_desktop.py")]


# --- a policy "model" -----------------------------------------------------------------------------------------

def goal_of(messages):
    return next(m["content"] for m in messages if m["role"] == "user")


def last_receipt(messages):
    for m in reversed(messages):
        if m["role"] == "tool":
            text = m["content"]
            start = text.find("{")
            return json.loads(text[start:]) if start >= 0 else {}
    return None


def rows(receipt):
    data = (receipt or {}).get("data") or {}
    return data.get("other_controls") or data.get("matches") or []


class PolicyProvider:
    """Plays a small desktop policy against the receipts: observe, pick the file the goal describes, act."""

    def __init__(self, mode: str = "correct", delay: float = 0.0) -> None:
        self.mode = mode
        self.delay = delay
        self.goals: list[str] = []
        self.calls = 0

    def chat(self, messages, tools, *, thinking=False, cancel=None):
        self.calls += 1
        if self.delay:
            end = time.monotonic() + self.delay
            while time.monotonic() < end:
                if cancel is not None and cancel.is_set():
                    raise ProviderError("cancelled")
                time.sleep(0.005)
        goal = goal_of(messages)
        if goal not in self.goals:
            self.goals.append(goal)
        receipt = last_receipt(messages)
        if receipt is None:
            return turn("snapshot", {})
        listed = rows(receipt)
        pick = self.pick(goal, listed)
        rename = re.search(r"to (.+?), keeping its extension", goal)
        if rename and any(r["label"].startswith(rename.group(1)) for r in listed):
            return turn("done", {"result": {"completed": True}})
        if rename and pick and self.mode == "wrong_target":
            other = next((r for r in listed if r["label"] != pick["label"] and r["label"].endswith(".pdf")), None)
            if other:
                return turn("act", {"actions": [{"op": "rename", "ref": other["ref"], "name": rename.group(1)}]})
        if rename and pick:
            name = rename.group(1) if self.mode != "wrong_name" else "Something else"
            return turn("act", {"actions": [{"op": "rename", "ref": pick["ref"], "name": name}]})
        if rename and not listed:
            return turn("snapshot", {"surface": "ax-finder"})
        if self.mode == "rename_while_finding" and pick:
            return turn("act", {"actions": [{"op": "rename", "ref": pick["ref"], "name": "Oops"}]})
        if pick:
            return turn("done", {"result": {"answered": f"It is {pick['label']}."}})
        return turn("done", {"result": {"blocked": "not found"}})

    @staticmethod
    def pick(goal, listed):
        m = re.search(r"the file (\S+\.pdf)", goal)
        if m:
            return next((r for r in listed if r["label"] == m.group(1)), None)
        if "from November" in goal:
            return next((r for r in listed if r["label"] == "invoice_CRH-266950.pdf"), None)
        if "latest" in goal:
            return next((r for r in listed if r["label"] == "invoice_CRH-261159.pdf"), None)
        return None

    def describe(self):
        return {"provider": "policy"}


def turn(name, args):
    return ProviderTurn("", [ToolCall(name, args)], StepUsage(prompt_tokens=100, cached_tokens=90, prefill_tokens=10))


async def folder(client):
    return json.loads((await client.call("state", {})).text)


def make(client, provider, tmp_path, **kw):
    return Conversation(client, provider, platform="desktop", limits=Limits(max_turns=12, max_wall_seconds=30),
                        trace=Trace(tmp_path / "conv.jsonl"), default_location="Downloads", **kw)


# --- deterministic constraint merge ---------------------------------------------------------------------------

def test_constraint_carry_over():
    c = Constraints(location="Downloads")
    c = merge(c, parse("Find my latest hosting invoice."))
    assert (c.action, c.category, c.order) == ("find", ("hosting",), "latest")
    c = merge(c, parse("Actually, the one from November."))
    assert c.category == ("hosting",) and c.month == "November" and c.order == "" and c.action == "find"
    assert c.location == "Downloads"
    c2 = merge(c, parse("The one dated later in the month.", awaiting_answer=True))
    assert (c2.month, c2.order, c2.category) == ("November", "later", ("hosting",))
    # a new command keeps the selection and takes its own action and name; the name's words set no slot
    c3 = merge(c2, parse("Rename it November hosting expenses."), {"it": "invoice_CRH-266950.pdf"})
    assert (c3.action, c3.new_name, c3.target, c3.month, c3.category) == (
        "rename", "November hosting expenses", "invoice_CRH-266950.pdf", "November", ("hosting",))
    # a later sentence in one utterance corrects the earlier one
    p = parse("In Downloads, rename my November hosting invoice to November hosting costs. No wait, call it November hosting expenses instead.")
    assert p.slots.new_name == "November hosting expenses" and p.authorizes == {"rename"}
    # a command with its own selection starts the selection afresh
    c4 = merge(c3, parse("Find my latest utility bill."))
    assert c4.category == ("utility",) and c4.month == "" and c4.target == ""


def test_utterance_kinds():
    assert parse("Stop.").kind == "stop" and parse("No, stop it now").kind == "stop"
    assert parse("Find the cancelled invoice").kind == "command"
    assert parse("Actually, call it November hosting expenses.").kind == "correction"
    assert parse("yes, go ahead", awaiting_confirmation=True).kind == "yes"
    assert parse("no", awaiting_confirmation=True).kind == "no"
    assert parse("Find my latest hosting invoice.").authorizes == frozenset()
    assert parse("Delete the agenda").authorizes == {"delete"}


def test_consequential_effects_from_labels():
    labels = {"ax-finder:r3:f1": "invoice_A.pdf", "ax-finder:r3:b9": "Move to Trash", "ax-mail:r1:s": "Send"}
    effects = consequential_effects("act", {"actions": [{"op": "type", "ref": "ax-finder:r3:f1", "text": "X", "submit": True}]}, labels)
    assert [(e.kind, e.label, e.value) for e in effects] == [("rename", "invoice_A.pdf", "X")]
    assert [e.kind for e in consequential_effects("act", {"action": {"op": "click", "ref": "ax-finder:r3:b9"}}, labels)] == ["delete"]
    assert [e.kind for e in consequential_effects("act", {"actions": [{"op": "key", "chord": "cmd+backspace"}]}, labels)] == ["delete"]
    assert [e.kind for e in consequential_effects("act", {"actions": [{"op": "click", "ref": "ax-mail:r1:s"}]}, labels)] == ["send"]
    assert consequential_effects("act", {"actions": [{"op": "type", "ref": "ax-x:r1:t", "text": "hello"}]}, labels) == []


# --- conversations on the fake desktop ------------------------------------------------------------------------

async def test_references_and_carry_over_end_to_end(tmp_path):
    provider = PolicyProvider()
    async with GrounderClient(FAKE_DESKTOP) as client:
        conv = make(client, provider, tmp_path)
        r1 = await conv.say("Find my latest hosting invoice.")
        assert r1.outcome == "answered" and "invoice_CRH-261159.pdf" in r1.reply
        r2 = await conv.say("Actually, the one from November.")
        assert "hosting invoice from November" in r2.goals[0]["goal"] and r2.constraints["category"] == ["hosting"]
        assert "invoice_CRH-266950.pdf" in r2.reply and conv.refs["it"] == "invoice_CRH-266950.pdf"
        r3 = await conv.say("Rename it November hosting expenses.")
        assert "the file invoice_CRH-266950.pdf" in r3.goals[0]["goal"]
        assert r3.outcome == "done" and r3.answer == {"completed": True}
        files = (await folder(client))["files"]
        assert "November hosting expenses.pdf" in files and "invoice_CRH-266950.pdf" not in files
        assert conv.refs["it"] == "November hosting expenses.pdf"
        assert [d["description"] for d in r3.delivered] == ["renamed invoice_CRH-266950.pdf to November hosting expenses"]
        assert r1.delivered == [] and r2.delivered == []


async def test_correction_invalidates_pending_decision(tmp_path):
    provider = PolicyProvider()
    async with GrounderClient(FAKE_DESKTOP) as client:
        conv = make(client, provider, tmp_path)
        await conv.say("Find my November hosting invoice.")
        fired = []

        def hook():
            if conv.turn and conv.turn.dispatched >= 1 and not fired:
                fired.append(conv.interrupt("Actually, call it November hosting expenses."))
        conv.before_dispatch = hook
        report = await conv.say("Rename it November hosting costs.")
        assert fired == ["correction"] and report.corrections == ["Actually, call it November hosting expenses."]
        assert len(report.attempts) == 2 and report.attempts[0]["outcome"] == "stopped"
        assert "November hosting expenses" in report.goals[-1]["goal"] and "costs" not in report.goals[-1]["goal"]
        files = (await folder(client))["files"]
        assert "November hosting expenses.pdf" in files and not any("costs" in f for f in files)
        # the stale "costs" rename was never sent; the conversation re-observed before continuing
        assert all("costs" not in json.dumps(d["args"]) for d in report.delivered)
        events = [json.loads(line) for line in (tmp_path / "conv.jsonl").read_text().splitlines()]
        assert any(e["type"] == "reobserve" and e["reason"] == "correction" for e in events)
        # the second session starts from the fresh observation, not the old messages
        second_goal_prompt = provider.goals[-1]
        assert "earlier decisions are void" in second_goal_prompt


async def test_stop_before_dispatch_cancels_queued_work(tmp_path):
    async with GrounderClient(FAKE_DESKTOP) as client:
        conv = make(client, PolicyProvider(), tmp_path)
        await conv.say("Find my November hosting invoice.")
        conv.before_dispatch = lambda: conv.turn and conv.turn.dispatched >= 1 and conv.stop("speech", "Stop.")
        report = await conv.say("Rename it November hosting expenses.")
        assert report.outcome == "stopped" and report.delivered == []
        assert report.cancelled["calls"] and report.cancelled["calls"][0]["name"] == "act"
        assert "Nothing was changed" in report.reply
        assert "invoice_CRH-266950.pdf" in (await folder(client))["files"]


async def test_stop_during_generation_aborts_it(tmp_path):
    async with GrounderClient(FAKE_DESKTOP) as client:
        conv = make(client, PolicyProvider(delay=5.0), tmp_path)
        timer = threading.Timer(0.2, conv.stop, kwargs={"source": "key"})
        started = time.perf_counter()
        timer.start()
        report = await conv.say("Find my latest hosting invoice.")
        elapsed = time.perf_counter() - started
        assert report.outcome == "stopped" and report.cancelled["generation"] is True
        assert elapsed < 1.5 and report.delivered == []
        assert "Nothing was changed" in report.reply


async def test_stop_after_delivery_reobserves_and_reports_the_outcome(tmp_path):
    async with GrounderClient(FAKE_DESKTOP) as client:
        conv = make(client, PolicyProvider(), tmp_path)
        await conv.say("Find my November hosting invoice.")
        conv.before_dispatch = lambda: conv.turn and conv.turn.mutations >= 1 and conv.stop("speech", "Stop.")
        report = await conv.say("Rename it November hosting expenses.")
        assert report.outcome == "stopped" and len(report.delivered) == 1
        assert report.stop["reobserved"]["state"] == "renamed"
        assert "November hosting expenses.pdf" in report.reply and "went through" in report.reply
        assert report.stop["delivered_before_stop"] == 1


async def test_confirmation_gate_holds_unrequested_rename(tmp_path):
    async with GrounderClient(FAKE_DESKTOP) as client:
        conv = make(client, PolicyProvider(mode="rename_while_finding"), tmp_path)
        report = await conv.say("Find my November hosting invoice.")
        assert report.outcome == "needs_confirmation" and report.reply.endswith("Should I go ahead?")
        assert report.delivered == [] and report.blocked[0]["needs"] == ["rename"]
        assert "invoice_CRH-266950.pdf" in (await folder(client))["files"]
        declined = await conv.say("No.")
        assert declined.outcome == "declined" and conv.pending_confirmation is None
        # an explicit rename request is authorized without a confirmation turn
        conv2 = make(client, PolicyProvider(), tmp_path)
        await conv2.say("Find my November hosting invoice.")
        r = await conv2.say("Rename it November hosting expenses.")
        assert r.outcome == "done" and r.blocked == []


async def test_confirmation_yes_runs_the_held_action(tmp_path):
    async with GrounderClient(FAKE_DESKTOP) as client:
        conv = make(client, PolicyProvider(mode="rename_while_finding"), tmp_path)
        await conv.say("Find my November hosting invoice.")
        assert conv.pending_confirmation is not None
        r = await conv.say("Yes, go ahead.")
        assert r.kind == "yes" and r.delivered and r.delivered[0]["ok"]
        assert "Oops.pdf" in (await folder(client))["files"]


async def test_rename_to_another_name_than_requested_is_not_sent(tmp_path):
    async with GrounderClient(FAKE_DESKTOP) as client:
        conv = make(client, PolicyProvider(mode="wrong_name"), tmp_path)
        await conv.say("Find my November hosting invoice.")
        r = await conv.say("Rename it November hosting expenses.")
        assert r.delivered == [] and r.blocked and r.blocked[0]["reason"] == "name_mismatch"
        assert "invoice_CRH-266950.pdf" in (await folder(client))["files"]


async def test_focus_change_reobserves_instead_of_acting(tmp_path, monkeypatch):
    focus_file = tmp_path / "focus"
    monkeypatch.setenv("FAKE_FOCUS_FILE", str(focus_file))
    async with GrounderClient(FAKE_DESKTOP) as client:
        conv = make(client, FocusPolicy(), tmp_path)
        await conv.say("Find my November hosting invoice.")
        fired = []

        def hook():
            if conv.turn and conv.turn.dispatched >= 1 and not fired:
                focus_file.write_text("ax-textedit")
                fired.append(True)
        conv.before_dispatch = hook
        report = await conv.say("Rename it November hosting expenses.")
        assert fired and report.focus_reobserves == 1
        state = await folder(client)
        assert "November hosting expenses.pdf" in state["files"]
        # nothing was typed into TextEdit: every delivered act landed in Finder
        assert all(d["surface"] == "ax-finder" for d in report.delivered)


class FocusPolicy(PolicyProvider):
    """Reads the folder, then looks at the front window (TextEdit after the steal), then renames by the old ref."""

    def chat(self, messages, tools, *, thinking=False, cancel=None):
        goal = goal_of(messages)
        receipt = last_receipt(messages)
        if "rename" not in goal.casefold():
            return super().chat(messages, tools, thinking=thinking, cancel=cancel)
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        if not tool_msgs:
            return turn("snapshot", {"surface": "ax-finder"})
        if len(tool_msgs) == 1:
            self.finder_rows = rows(receipt)
            return turn("find", {"text": "Untitled"})  # a look at whatever is in front
        listed = rows(receipt) or self.finder_rows
        if any(r["label"].startswith("November hosting expenses") for r in listed):
            return turn("done", {"result": {"completed": True}})
        pick = next((r for r in listed if r["label"] == "invoice_CRH-266950.pdf"), None)
        if pick is None:
            pick = next(r for r in self.finder_rows if r["label"] == "invoice_CRH-266950.pdf")
        return turn("act", {"actions": [{"op": "rename", "ref": pick["ref"], "name": "November hosting expenses"}]})


async def test_goal_writer_rejects_a_rewrite_that_drops_a_constraint():
    class Writer:
        def __init__(self, text):
            self.text = text

        def chat(self, messages, tools, **kw):
            return ProviderTurn(self.text)

    c = merge(merge(Constraints(), parse("Find my latest hosting invoice.")), parse("Actually, the one from November."))
    p = parse("Actually, the one from November.")
    goal, source, _ = await GoalWriter(Writer("Find the invoice from November.")).write(c, p, "Find my latest hosting invoice.", "TEMPLATE")
    assert goal == "TEMPLATE" and source.startswith("template_rejected_rewrite:hosting")
    goal, source, _ = await GoalWriter(Writer("Find my November hosting invoice.")).write(c, p, "Find my latest hosting invoice.", "T. tail")
    assert source == "model" and goal.startswith("Find my November hosting invoice.") and goal.endswith("tail")


async def test_goal_writer_rejects_a_rewrite_that_restores_a_dropped_order():
    class Writer:
        def chat(self, messages, tools, **kw):
            return ProviderTurn("Find the latest hosting invoice from November.")

    c = merge(merge(Constraints(), parse("Find my latest hosting invoice.")), parse("Actually, the one from November."))
    goal, source, _ = await GoalWriter(Writer()).write(c, parse("Actually, the one from November."), "x", "TEMPLATE")
    assert goal == "TEMPLATE" and "-latest" in source


def test_finder_row_rename_is_a_rename_effect():
    labels = {"ax-finder:r2:ax72": "1 KB", "ax-finder:r2:ax73": "invoice_CRH-266950.pdf"}
    args = {"actions": [{"op": "key", "chord": "ESCAPE"},
                        {"op": "type", "ref": "ax-finder:r2:ax72", "text": "November hosting expenses.pdf", "replace": True,
                         "submit": True}]}
    effects = consequential_effects("act", args, labels)
    assert [(e.kind, e.label, e.value) for e in effects] == [("rename", "invoice_CRH-266950.pdf", "November hosting expenses.pdf")]


def test_index_labels_ignores_action_examples():
    from grounder_planner.client import parse_receipt
    from grounder_planner.conversation import index_labels

    text = json.dumps({"surface": "ax-finder", "revision": 1, "kind": "snapshot", "data": {"other_controls": [
        {"ref": "ax-finder:r1:ax73", "role": "textbox", "label": "invoice.pdf",
         "example": {"op": "type", "ref": "ax-finder:r1:ax73", "text": "text", "replace": True}}]}})
    labels = {}
    index_labels(parse_receipt("snapshot", text), labels)
    assert labels == {"ax-finder:r1:ax73": "invoice.pdf"}


# --- the compact arm through the conversation ---------------------------------------------------------------------

class CompactAskPolicy:
    """Compact decisions: asks which November invoice on the first turn, then answers with the one the user chose."""

    def __init__(self):
        self.users: list[str] = []

    def chat(self, messages, tools, *, thinking=False, response_format=None, cancel=None):
        user = messages[1]["content"]
        self.users.append(user)
        ids = dict((name, eid) for eid, name in re.findall(r'(e\d+) \w+ "([^"]+)"', user))
        if "later" in user.lower() and "invoice_CRH-266950.pdf" in ids:
            eid = ids["invoice_CRH-266950.pdf"]
            text = {"op": "finish", "answer": "invoice_CRH-266950.pdf", "evidence": [eid], "reason": "the later one"}
        else:
            text = {"op": "ask", "text": "Which one: invoice_CRH-266886.pdf or invoice_CRH-266950.pdf?", "reason": "two match"}
        return ProviderTurn(json.dumps(text), usage=StepUsage(prompt_tokens=50))

    def describe(self):
        return {"provider": "compact-policy"}


async def test_compact_ask_is_the_clarifying_turn_and_the_answer_resolves_it(tmp_path):
    async with GrounderClient(FAKE_DESKTOP) as client:
        provider = CompactAskPolicy()
        conv = make(client, provider, tmp_path, arm="compact")
        first = await conv.say("Find my November hosting invoice.")
        assert first.outcome == "asked" and first.reply.startswith("Which one")
        assert conv.last_was_question and set(conv.refs["candidates"]) == {"invoice_CRH-266886.pdf", "invoice_CRH-266950.pdf"}
        second = await conv.say("The one dated later in the month.")
        assert second.outcome == "answered" and "invoice_CRH-266950.pdf" in second.reply
        assert conv.refs["it"] == "invoice_CRH-266950.pdf"


async def test_stop_before_dispatch_in_the_compact_arm(tmp_path):
    class ClickFirst(CompactAskPolicy):
        def chat(self, messages, tools, *, thinking=False, response_format=None, cancel=None):
            return ProviderTurn(json.dumps({"op": "query", "query": {"find": "November"}, "reason": "look it up"}))

    async with GrounderClient(FAKE_DESKTOP) as client:
        conv = make(client, ClickFirst(), tmp_path, arm="compact")
        conv.before_dispatch = lambda: conv.turn and conv.turn.dispatched >= 1 and conv.stop("speech", "Stop.")
        report = await conv.say("Find my November hosting invoice.")
        assert report.outcome == "stopped" and report.delivered == []
        # the compact arm's own first observation went out; its first decided call was held at the gate
        assert report.cancelled["calls"] and report.cancelled["calls"][0]["name"] in ("find", "read_rows")
        assert "Nothing was changed" in report.reply


async def test_rename_of_a_different_file_than_the_one_found_is_not_sent(tmp_path):
    async with GrounderClient(FAKE_DESKTOP) as client:
        conv = make(client, PolicyProvider(mode="wrong_target"), tmp_path)
        await conv.say("Find my November hosting invoice.")
        before = (await folder(client))["files"]
        r = await conv.say("Rename it November hosting expenses.")
        assert r.delivered == [] and any(b.get("reason") == "target_mismatch" for b in r.blocked)
        assert (await folder(client))["files"] == before


# --- consequential-effect coverage for real file operations -------------------------------------------------------

def test_windows_delete_and_cut_paste_effects_need_file_context():
    from grounder_planner.conversation import _effects_with_state

    labels = {"ax-finder:r3:f1": "invoice_A.pdf"}
    click = {"op": "click", "ref": "ax-finder:r3:f1"}
    delete = {"op": "key", "chord": "DELETE"}
    effects = consequential_effects("act", {"actions": [click, delete]}, labels)
    assert [(e.kind, e.label) for e in effects] == [("delete", "invoice_A.pdf")]
    effects = consequential_effects("act", {"actions": [click, {"op": "key", "chord": "SHIFT+DELETE"}]}, labels)
    assert [e.kind for e in effects] == ["delete"]
    effects = consequential_effects("act", {"actions": [
        {"op": "select_files", "names": ["invoice_A.pdf"]}, delete]}, labels)
    assert [(e.kind, e.label) for e in effects] == [("delete", "invoice_A.pdf")]
    # Bare Delete, Ctrl+X and Ctrl+V in a text field are ordinary edits, not file operations.
    assert consequential_effects("act", {"actions": [delete]}, {}) == []
    assert consequential_effects("act", {"actions": [{"op": "key", "chord": "CTRL+X"}]}, {}) == []
    assert consequential_effects("act", {"actions": [{"op": "key", "chord": "CTRL+V"}]}, {}) == []

    state: dict = {}
    effects, state = _effects_with_state("act", {"actions": [click, {"op": "key", "chord": "CTRL+X"}]}, labels, state)
    assert [(e.kind, e.label, e.value) for e in effects] == [("move", "invoice_A.pdf", "cut")]
    effects, state = _effects_with_state("act", {"actions": [{"op": "key", "chord": "CTRL+V"}]}, labels, state)
    assert [(e.kind, e.label, e.value) for e in effects] == [("move", "invoice_A.pdf", "paste")]
    # A copy followed by paste keeps the original: it is not a move.
    state = {}
    effects, state = _effects_with_state("act", {"actions": [click, {"op": "key", "chord": "CTRL+C"}]}, labels, state)
    assert effects == []
    effects, state = _effects_with_state("act", {"actions": [{"op": "key", "chord": "CTRL+V"}]}, labels, state)
    assert effects == []


def test_mac_move_chords_are_move_effects_without_treating_cmd_x_as_cut():
    from grounder_planner.conversation import _effects_with_state

    labels = {"ax-finder:r3:f1": "invoice_A.pdf"}
    click = {"op": "click", "ref": "ax-finder:r3:f1"}
    assert consequential_effects("act", {"actions": [{"op": "key", "chord": "CMD+X"}]}, labels) == []
    state = {}
    effects, state = _effects_with_state("act", {"actions": [click, {"op": "key", "chord": "CMD+C"}]}, labels, state)
    assert effects == []
    for chord in ("CMD+OPTION+V", "command+alt+v", "cmd+opt+v"):
        effects = consequential_effects("act", {"actions": [{"op": "key", "chord": chord}]}, labels, state)
        assert [(e.kind, e.label) for e in effects] == [("move", "invoice_A.pdf")], chord
    # Plain CMD+V after a Finder copy is a copy, not a move.
    assert consequential_effects("act", {"actions": [{"op": "key", "chord": "CMD+V"}]}, labels, state) == []


def test_rename_menu_key_and_inline_equivalents():
    from grounder_planner.conversation import _effects_with_state

    labels = {"win:r1:f": "old name.txt", "ax-finder:r1:f": "old name.txt", "ax-finder:r1:m": "Rename",
              "ax-finder:r1:f2": "Delete old.txt"}
    # Windows context-menu path, then a ref-less name in the next call.
    state = {}
    effects, state = _effects_with_state("act", {"actions": [
        {"op": "context_menu", "ref": "win:r1:f", "path": ["Rename"]}]}, labels, state)
    assert [(e.kind, e.label, e.value) for e in effects] == [("rename", "old name.txt", "")]
    effects, state = _effects_with_state("act", {"actions": [
        {"op": "type", "text": "new name.txt", "replace": True, "submit": True}]}, labels, state)
    assert [(e.kind, e.label, e.value) for e in effects] == [("rename", "old name.txt", "new name.txt")]
    # Mac: context menu then clicking its Rename item, then typing.
    state = {}
    effects, state = _effects_with_state("act", {"actions": [
        {"op": "click", "ref": "ax-finder:r1:f"}]}, labels, state)
    assert effects == []
    effects, state = _effects_with_state("act", {"actions": [
        {"op": "click", "ref": "ax-finder:r1:m"}]}, labels, state)
    assert [(e.kind, e.label, e.value) for e in effects] == [("rename", "old name.txt", "")]
    effects, state = _effects_with_state("act", {"actions": [
        {"op": "type", "text": "new name.txt", "replace": True, "submit": True}]}, labels, state)
    assert [(e.kind, e.label, e.value) for e in effects] == [("rename", "old name.txt", "new name.txt")]
    # F2 in a batch after selecting the row.
    effects = consequential_effects("act", {"actions": [
        {"op": "click", "ref": "win:r1:f"}, {"op": "key", "chord": "F2"},
        {"op": "type", "text": "new name.txt", "replace": True}]}, labels)
    assert any(e.kind == "rename" and e.value == "new name.txt" for e in effects)
    # Menu labels that merely contain the word are not commands; clicking a file named like a command is a selection.
    assert consequential_effects("act", {"actions": [
        {"op": "context_menu", "ref": "win:r1:f", "path": ["Rename Symbol"]}]}, labels) == []
    assert consequential_effects("act", {"actions": [
        {"op": "click", "ref": "ax-finder:r1:f2"}]}, labels) == []
    assert consequential_effects("act", {"actions": [
        {"op": "context_menu", "ref": "win:r1:f", "path": ["Move to Back"]}]}, labels) == []


def test_move_utterance_authorizes_move_but_trash_authorizes_delete():
    assert parse("Move invoice.pdf to Documents.").authorizes == {"move"}
    assert parse("Move it to Trash.").authorizes == {"delete"}


async def test_conversation_gate_holds_real_windows_and_mac_file_operations(tmp_path):
    from grounder_planner.client import parse_receipt
    from grounder_planner.conversation import TurnState

    class Inner:
        def __init__(self):
            self.tools = {"act": object(), "snapshot": object()}
            self.calls = []

        def openai_tools(self):
            return []

        async def call(self, name, args):
            self.calls.append((name, args))
            return parse_receipt(name, json.dumps({"surface": "ax-finder", "revision": 1, "kind": name, "data": {}}))

    def gate(authorized):
        inner = Inner()
        conv = Conversation(inner, object(), limits=Limits(max_turns=2, max_wall_seconds=10), trace=Trace(None))
        conv.client.labels["ax-finder:r1:f"] = "invoice.pdf"
        conv.turn = TurnState(0, "do it", parse("Find my invoice."), Constraints(), set(authorized), 0.0)
        return conv, inner

    for chord in ("DELETE", "CTRL+X", "CMD+OPTION+V"):
        conv, inner = gate(set())
        receipt = await conv.client.call("act", {"actions": [
            {"op": "click", "ref": "ax-finder:r1:f"}, {"op": "key", "chord": chord}]})
        assert not receipt.ok and receipt.error_code == "needs_confirmation", chord
        assert inner.calls == [] and conv._confirm

    conv, inner = gate({"delete"})
    receipt = await conv.client.call("act", {"actions": [
        {"op": "click", "ref": "ax-finder:r1:f"}, {"op": "key", "chord": "DELETE"}]})
    assert receipt.ok and len(inner.calls) == 1

    conv, inner = gate({"move"})
    receipt = await conv.client.call("act", {"actions": [
        {"op": "click", "ref": "ax-finder:r1:f"}, {"op": "key", "chord": "CTRL+X"}]})
    assert receipt.ok and conv.client.effect_state["clipboard"] == "cut"
    receipt = await conv.client.call("act", {"actions": [{"op": "key", "chord": "CTRL+V"}]})
    assert receipt.ok and conv.delivered[-1].effects[0].kind == "move"

    conv, inner = gate({"rename"})
    conv.turn.constraints = Constraints(new_name="November hosting expenses")
    receipt = await conv.client.call("act", {"actions": [
        {"op": "context_menu", "ref": "ax-finder:r1:f", "path": ["Rename"]}]})
    assert receipt.ok
    receipt = await conv.client.call("act", {"actions": [
        {"op": "type", "text": "Something else", "replace": True, "submit": True}]})
    assert not receipt.ok and receipt.error_code == "name_mismatch"
