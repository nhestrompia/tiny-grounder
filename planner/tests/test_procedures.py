"""Procedure cards (retrieval, size) and planner-run macros (expansion, session dispatch)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from planner_fakes import FakeProvider
from grounder_planner.client import GrounderClient, parse_receipt
from grounder_planner.procedures import cards
from grounder_planner.procedures.macros import (
    BY_NAME, MACROS, MacroContext, MacroStop, describe_result, ellipsis_variants, macros_for,
)
from grounder_planner.session import Limits, PlannerSession, Trace, system_prompt

HERE = Path(__file__).resolve().parent
FAKE_DESKTOP = [sys.executable, str(HERE / "fake_desktop.py")]

REQUIRED = {
    "mac": ["finder", "textedit", "preview", "notes", "stickies", "reminders", "calendar", "font-book", "shortcuts",
            "system-settings", "calculator"],
    "windows": ["explorer", "notepad", "notepad-plus-plus", "7-zip", "vlc", "libreoffice", "calculator"],
    "web": ["generic"],
}


# ---------------------------------------------------------------- cards


@pytest.mark.parametrize("platform,app", [(p, a) for p, apps in REQUIRED.items() for a in apps])
def test_required_cards_exist(platform, app):
    card = cards.load(platform, app)
    assert card is not None, f"missing card {platform}/{app}"
    assert card.text.startswith("# ")


def test_cards_are_short_and_name_only_known_tools():
    tool_words = {m.name for m in MACROS} | {"find", "open", "snapshot", "read_rows", "act", "done", "ocr", "screenshot"}
    for card in cards.all_cards():
        lines = card.text.splitlines()
        assert len(lines) <= cards.MAX_LINES, f"{card.platform}/{card.app} has {len(lines)} lines"
        assert all(len(line) <= 120 for line in lines), f"{card.platform}/{card.app} has a line over 120 characters"
        # every macro a card mentions as name(...) is a real macro
        for word in __import__("re").findall(r"\b([a-z_]+)\(", card.text):
            assert word in tool_words, f"{card.platform}/{card.app} names unknown macro {word}"


def test_every_card_says_how_to_check_the_result():
    for card in cards.all_cards():
        assert any(line.startswith("- Check:") for line in card.text.splitlines()), f"{card.platform}/{card.app}"


def test_every_alias_has_a_card():
    for platform, apps in cards.ALIASES.items():
        for app in apps:
            assert cards.load(platform, app) is not None, f"alias {platform}/{app} without a card"


def test_retrieval_by_goal():
    assert cards.apps_in("Notepad shows a.txt and Notepad++ shows b.txt.", "windows") == ["notepad", "notepad-plus-plus"]
    assert cards.apps_in("Notepad++ shows b.txt.", "windows") == ["notepad-plus-plus"]
    assert cards.apps_in("In File Explorer, copy the file.", "windows") == ["explorer"]
    # TextEdit's own Settings window is not System Settings
    assert cards.apps_in("In TextEdit, open its graphical Settings window.", "mac") == ["textedit"]
    assert cards.apps_in("Copy the note in Notes. In Stickies, create a sticky note.", "mac") == ["notes", "stickies"]
    assert [c.app for c in cards.cards_for_goal("anything", "web")] == ["generic"]
    assert cards.cards_for_goal("Open the terminal.", "desktop", "macos") == []


def test_retrieval_by_surface():
    assert cards.card_for_surface("ax-font-book", "desktop", "macos").app == "font-book"
    assert cards.card_for_surface("ax-textedit", "desktop", "macos").app == "textedit"
    assert cards.card_for_surface("ax-unknown-app", "desktop", "macos") is None
    assert cards.card_for_surface("uia-123", "desktop", "windows") is None


def test_cards_follow_conventions_in_system_prompt():
    card = cards.render(cards.cards_for_goal("In Finder, rename it.", "desktop", "macos"))
    text = system_prompt("desktop", "", "macos", conventions=True, cards=card, macros=True)
    assert text.index("tiny-grounder conventions:") < text.index("Planner macros") < text.index("# Finder card")
    assert "# Finder card" not in system_prompt("desktop", "", "macos", conventions=True)


# ---------------------------------------------------------------- macros, expanded against a scripted server


def env(kind: str, data: Any, surface: str = "ax-app", revision: int = 2) -> str:
    return json.dumps({"surface": surface, "revision": revision, "kind": kind, "data": data})


def err(code: str) -> str:
    return json.dumps({"surface": "ax-app", "revision": 2, "error": {"code": code, "detail": code}})


class Script:
    """Answers each call from a function of (tool, args); records the calls."""

    def __init__(self, answer):
        self.answer = answer
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, tool: str, args: dict[str, Any]):
        self.calls.append((tool, args))
        return parse_receipt(tool, self.answer(tool, args))


def ok(tool, args):
    return env(tool, {"status": "completed"})


async def run_macro(name: str, args: dict[str, Any], answer=ok, platform: str = "macos"):
    script = Script(answer)
    ctx = MacroContext(platform, script)
    error = ""
    try:
        await BY_NAME[name].run(ctx, args)
    except MacroStop as exc:
        error = str(exc)
    return script.calls, ctx, error


def steps(call):
    return call[1]["actions"]


async def test_save_uses_platform_modifier():
    calls, _, _ = await run_macro("save_file", {})
    assert calls == [("act", {"actions": [{"op": "key", "chord": "CMD+S"}]})]
    calls, _, _ = await run_macro("save_file", {}, platform="windows")
    assert steps(calls[0]) == [{"op": "key", "chord": "CTRL+S"}]


async def test_rename_is_inline_type_on_mac_and_rename_op_on_windows():
    calls, _, _ = await run_macro("rename_item", {"ref": "ax-finder:r1:f2", "name": "b.txt"})
    assert steps(calls[0]) == [{"op": "type", "ref": "ax-finder:r1:f2", "text": "b.txt", "replace": True, "submit": True}]
    calls, _, _ = await run_macro("rename_item", {"ref": "u01:004", "name": "b.txt"}, platform="windows")
    assert steps(calls[0]) == [{"op": "rename", "ref": "u01:004", "name": "b.txt"}]


async def test_menu_retries_with_ellipsis():
    def answer(tool, args):
        path = args["actions"][0]["path"]
        return env("act", {"status": "completed"}) if path[-1] == "Export…" else err("not_found")
    calls, ctx, error = await run_macro("menu_path", {"path": ["File", "Export"]}, answer)
    assert not error and [steps(c)[0]["path"] for c in calls] == [["File", "Export"], ["File", "Export…"]]
    assert "File > Export…" in ctx.notes[0]
    assert ellipsis_variants(["File", "Save As..."])[1] == ["File", "Save As…"]


async def test_menu_stops_on_other_errors():
    calls, _, error = await run_macro("menu_path", {"path": ["File", "Close"]}, lambda t, a: err("disabled"))
    assert error == "disabled" and len(calls) == 1


async def test_context_menu_pick_clicks_the_named_item():
    def answer(tool, args):
        op = args["actions"][0]["op"]
        if op == "context_menu":
            return env("act", {"status": "completed", "menu": [
                {"ref": "ax-app:r3:m1", "role": "menu item", "label": "Open"},
                {"ref": "ax-app:r3:m2", "role": "menu item", "label": "Duplicate"}]})
        return ok(tool, args)
    calls, _, error = await run_macro("context_menu_pick", {"ref": "ax-app:r2:f1", "item": "duplicate"}, answer)
    assert not error
    assert steps(calls[0]) == [{"op": "context_menu", "ref": "ax-app:r2:f1"}]
    assert steps(calls[1]) == [{"op": "click", "ref": "ax-app:r3:m2"}]


async def test_context_menu_pick_sets_a_row_property_with_select_option():
    def answer(tool, args):
        if args.get("actions", [{}])[0].get("op") == "context_menu":
            return env("act", {"menu": [{"ref": "ax-app:r3:m7", "role": "menu", "label": "Priority"}]})
        return ok(tool, args)
    calls, _, _ = await run_macro("context_menu_pick", {"ref": "ax-app:r2:x", "item": "Priority", "option": "High"}, answer)
    assert steps(calls[1]) == [{"op": "select_option", "ref": "ax-app:r3:m7", "values": ["High"]}]


async def test_context_menu_pick_reports_a_missing_item():
    def answer(tool, args):
        return env("snapshot" if tool == "snapshot" else "act", {"menu": [{"ref": "ax-app:r3:m1", "label": "Open"}]})
    calls, ctx, error = await run_macro("context_menu_pick", {"ref": "ax-app:r2:x", "item": "Archive"}, answer)
    assert error == "not_found" and "Archive" in ctx.notes[0]


async def test_click_labels_maps_labels_to_refs_in_one_batch():
    keypad = [{"ref": f"ax-calculator:r1:k{label}", "role": "button", "label": label}
              for label in ["All Clear", "1", "2", "Add", "Equals"]]

    def answer(tool, args):
        return env("snapshot", {"other_controls": keypad}) if tool == "snapshot" else ok(tool, args)
    calls, _, error = await run_macro("click_labels", {"labels": ["All Clear", "1", "Add", "2", "Equals"]}, answer)
    assert not error and calls[0][0] == "snapshot"
    assert [s["ref"].rsplit(":k", 1)[1] for s in steps(calls[1])] == ["All Clear", "1", "Add", "2", "Equals"]


async def test_copy_paste_across_apps_into_a_new_item():
    def answer(tool, args):
        if tool == "snapshot":
            return env("snapshot", {"other_controls": [{"ref": "ax-stickies:r4:t1", "role": "text area", "label": "note"}]},
                       surface="ax-stickies")
        return ok(tool, args)
    calls, _, error = await run_macro("copy_paste", {"source_ref": "ax-notes:r2:e1", "target_app": "Stickies",
                                                     "new_item": True}, answer)
    assert not error
    assert steps(calls[0]) == [{"op": "focus", "ref": "ax-notes:r2:e1"}, {"op": "key", "chord": "CMD+A"},
                               {"op": "key", "chord": "CMD+C"}]
    assert calls[1] == ("open", {"destination": {"app": "Stickies"}})
    assert steps(calls[2]) == [{"op": "key", "chord": "CMD+N"}]
    assert steps(calls[-1]) == [{"op": "focus", "ref": "ax-stickies:r4:t1"}, {"op": "key", "chord": "CMD+V"}]


async def test_copy_paste_a_file_into_a_window_target():
    calls, _, _ = await run_macro("copy_paste", {"source_ref": "ax-finder:r1:f3", "select_all": False,
                                                 "target_app": "Finder::dest"},
                                  lambda t, a: env("snapshot", {}) if t == "snapshot" else ok(t, a))
    assert steps(calls[0]) == [{"op": "click", "ref": "ax-finder:r1:f3"}, {"op": "key", "chord": "CMD+C"}]
    assert calls[1] == ("open", {"destination": "Finder::dest"})
    assert steps(calls[-1])[-1] == {"op": "key", "chord": "CMD+V"}


async def test_append_text_moves_to_the_end_and_never_replaces():
    calls, _, _ = await run_macro("append_text", {"ref": "ax-notes:r2:e1", "text": "Next line.", "new_line": True})
    assert steps(calls[0]) == [{"op": "focus", "ref": "ax-notes:r2:e1"}, {"op": "key", "chord": "CMD+DOWN"},
                               {"op": "type", "ref": "ax-notes:r2:e1", "text": "\nNext line.", "replace": False}]
    calls, _, _ = await run_macro("append_text", {"ref": "u01:006", "text": "x", "save": True}, platform="windows")
    assert steps(calls[0])[1] == {"op": "key", "chord": "CTRL+END"} and steps(calls[1]) == [{"op": "key", "chord": "CTRL+S"}]


async def test_save_as_on_mac_goes_to_the_folder_then_names_and_commits():
    panel = [{"ref": "ax-textedit:r5:n1", "role": "text field", "label": "Save As"},
             {"ref": "ax-textedit:r5:b1", "role": "button", "label": "Cancel"},
             {"ref": "ax-textedit:r5:b2", "role": "button", "label": "Save"}]

    def answer(tool, args):
        return env("snapshot", {"other_controls": panel}) if tool == "snapshot" else ok(tool, args)
    calls, _, error = await run_macro("save_as", {"path": "~/work/out/note.rtf"}, answer)
    assert not error
    assert steps(calls[0]) == [{"op": "menu", "path": ["File", "Save As…"]}]
    assert steps(calls[1]) == [{"op": "key", "chord": "CMD+SHIFT+G"},
                               {"op": "type", "text": "~/work/out/", "replace": True, "submit": True}]
    assert calls[2][0] == "snapshot"
    assert steps(calls[3]) == [{"op": "type", "ref": "ax-textedit:r5:n1", "text": "note.rtf", "replace": True},
                               {"op": "click", "ref": "ax-textedit:r5:b2"}]


async def test_save_as_on_windows_types_the_full_path():
    calls, _, _ = await run_macro("save_as", {"path": "C:\\out\\a.txt"}, platform="windows")
    assert steps(calls[0]) == [{"op": "key", "chord": "CTRL+SHIFT+S"}]
    assert steps(calls[1]) == [{"op": "type", "text": "C:\\out\\a.txt", "replace": True}, {"op": "key", "chord": "ENTER"}]


async def test_find_replace_all_fills_the_dialog():
    dialog = [{"ref": "u03:001", "role": "edit", "label": "Find what :"}, {"ref": "u03:003", "role": "edit", "label": "Replace with :"},
              {"ref": "u03:00h", "role": "button", "label": "Replace All"}]

    def answer(tool, args):
        return env("snapshot", {"other_controls": dialog}, surface="uia-1") if tool == "snapshot" else ok(tool, args)
    calls, _, error = await run_macro("find_replace_all", {"find": "old", "replace": "new"}, answer, platform="windows")
    assert not error
    assert steps(calls[2]) == [{"op": "type", "ref": "u03:001", "text": "old", "replace": True},
                               {"op": "type", "ref": "u03:003", "text": "new", "replace": True},
                               {"op": "click", "ref": "u03:00h"}]
    assert steps(calls[3]) == [{"op": "key", "chord": "ESCAPE"}, {"op": "key", "chord": "CTRL+S"}]


async def test_copy_into_folder_opens_each_level():
    def answer(tool, args):
        return env("snapshot", {"rows": [{"ref": "u01:010", "role": "listitem", "label": "a"},
                                         {"ref": "u01:011", "role": "listitem", "label": "b"}]}, surface="uia-1")
    calls, _, error = await run_macro("copy_into_folder", {"ref": "u01:005", "folders": ["a", "b"]}, answer,
                                      platform="windows")
    assert not error
    assert steps(calls[0]) == [{"op": "click", "ref": "u01:005"}, {"op": "key", "chord": "CTRL+C"}]
    assert steps(calls[1]) == [{"op": "click", "ref": "u01:010"}, {"op": "key", "chord": "ENTER"}]
    assert steps(calls[2]) == [{"op": "click", "ref": "u01:011"}, {"op": "key", "chord": "ENTER"}]
    assert steps(calls[3]) == [{"op": "key", "chord": "CTRL+V"}]


async def test_read_rows_answer_counts_and_reminds_to_finish():
    calls, ctx, _ = await run_macro("read_rows_answer", {"collection": "list-2", "count": True},
                                    lambda t, a: env("read_rows", {"rows": []}), platform="windows")
    assert calls == [("read_rows", {"collection": "list-2", "measures": "count"})]
    assert "no argument" in BY_NAME["read_rows_answer"].check({"collection": "c", "where": "x"})
    assert "done" in ctx.notes[0]


def test_macro_sets_per_platform_and_argument_checks():
    mac = {m.name for m in macros_for("desktop", "macos")}
    win = {m.name for m in macros_for("desktop", "windows")}
    web = {m.name for m in macros_for("web")}
    assert {"save_file", "save_as", "menu_path", "rename_item", "copy_paste", "append_text", "context_menu_pick"} <= mac
    assert {"find_replace_all", "replace_in_text", "copy_into_folder"} <= win - mac
    assert web == {"read_rows_answer"}
    assert BY_NAME["rename_item"].check({"ref": "x"}) == "rename_item needs name"
    assert "no argument" in BY_NAME["save_file"].check({"path": "x"})
    assert "list of strings" in BY_NAME["menu_path"].check({"path": "File > Save"})
    for m in MACROS:  # small schemas for a small model
        assert len(json.dumps(m.openai())) < 900, m.name


def test_describe_result_keeps_the_last_receipt_whole():
    long = parse_receipt("act", env("act", {"pad": "x" * 2000}))
    text = describe_result("save_as", [("act", {}, long), ("act", {}, long)], ["n1"], "")
    assert text.startswith("macro save_as: 2 call(s), all ok") and text.count("x" * 2000) == 1 and "note: n1" in text


# ---------------------------------------------------------------- session dispatch over MCP (fake desktop)


async def run_session(turns, tmp_path, procedures=True, goal="In Finder, rename offsite-agenda.txt to agenda-final.txt."):
    provider = FakeProvider(turns)
    async with GrounderClient(FAKE_DESKTOP) as client:
        trace = Trace(tmp_path / "trace.jsonl")
        session = PlannerSession(client, provider, goal, "desktop", Limits(procedures=procedures), trace, desktop_os="macos")
        result = await session.run()
        state = json.loads((await client.call("state", {})).text)
    events = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    return result, provider, events, state


async def test_session_runs_a_macro_as_real_calls(tmp_path):
    turns = [("snapshot", {}), ("rename_item", {"ref": "ax-finder:r1:f4", "name": "agenda-final.txt"}),
             ("done", {"result": {"completed": True}})]
    result, provider, events, state = await run_session(turns, tmp_path)
    # snapshot, the expanded act, the postcondition's find of the new name; then the refused done (the fake
    # renames only with the Windows rename op, so the Mac inline rename stays unverified)
    assert result.calls == 3 and result.invalid_calls == 0 and result.done_refused == 1
    assert state["revision"] == 2  # the expanded act reached the server
    start = events[0]
    assert start["procedures"] is True and start["cards"] == ["finder"]
    assert "rename_item" in start["tools"] and "# Finder card" in start["system_prompt"]
    expanded = [e for e in events if e["type"] == "call" and e.get("macro") == "rename_item"]
    assert [e["name"] for e in expanded] == ["act", "find"]
    assert expanded[0]["args"]["actions"][0] == {"op": "type", "ref": "ax-finder:r1:f4", "text": "agenda-final.txt",
                                                 "replace": True, "submit": True}
    reply = [m for m in provider.prompts[2] if m["role"] == "tool"][-1]["content"]
    assert reply.startswith("macro rename_item: 2 call(s), all ok") and '"kind": "act"' in reply
    assert "verified: false" in reply


async def test_session_rejects_bad_macro_args_and_repeats(tmp_path):
    turns = [("rename_item", {"ref": "ax-finder:r1:f4"}), ("save_file", {}), ("save_file", {}),
             ("done", {"result": {"completed": True}})]
    result, provider, events, _ = await run_session(turns, tmp_path)
    assert result.invalid_calls == 1 and result.repeats == 0  # the second save runs in a new state (revision bumped)
    assert result.calls == 4 and result.macro_calls == 2  # each save: the act plus the postcondition's snapshot


async def test_procedures_off_offers_no_macros_or_cards(tmp_path):
    turns = [("save_file", {}), ("done", {"result": {"completed": True}})]
    result, provider, events, _ = await run_session(turns, tmp_path, procedures=False)
    assert result.invalid_calls == 1 and "save_file" not in events[0]["tools"]
    assert "card" not in events[0]["system_prompt"]


async def test_save_as_never_types_into_the_document_area():
    """The document's own text area is a text field too: only the panel's focused name field may take the name."""
    doc = {"ref": "ax-textedit:r4:ax0", "role": "textbox", "label": "the document text", "value": "the document text"}
    name_field = {"ref": "ax-textedit:r4:ax127", "role": "textbox", "label": "old.rtf", "value": "old.rtf"}
    save = {"ref": "ax-textedit:r4:ax135", "role": "button", "label": "Save"}

    def answer(tool, args, fields=(doc, name_field)):
        if tool == "snapshot":
            return env("snapshot", {"other_controls": [*fields, save]})
        if args["actions"][0].get("chord") == "CMD+SHIFT+G":
            return env("act", {"status": "completed", "focus": {"ref": "ax-textedit:r3:ax127", "role": "textbox"}})
        return ok(tool, args)
    calls, _, error = await run_macro("save_as", {"path": "/u/x/new.rtf"}, answer)
    assert not error and steps(calls[-1]) == [{"op": "type", "ref": "ax-textedit:r4:ax127", "text": "new.rtf", "replace": True},
                                              {"op": "click", "ref": "ax-textedit:r4:ax135"}]
    # the name is already right: just commit
    calls, _, _ = await run_macro("save_as", {"path": "/u/x/old.rtf"}, answer)
    assert steps(calls[-1]) == [{"op": "click", "ref": "ax-textedit:r4:ax135"}]
    # no identifiable name field: stop with a note instead of typing into the document
    calls, ctx, error = await run_macro("save_as", {"path": "/u/x/new.rtf"},
                                        lambda t, a: answer(t, a, fields=(doc,)) if t == "snapshot" else ok(t, a))
    assert error == "not_found" and all(s.get("ref") != doc["ref"] for c in calls if c[0] == "act" for s in steps(c))


# ---------------------------------------------------------------- postconditions

from grounder_planner.procedures.postconditions import CHECKS, verify  # noqa: E402


async def check(name, args, answer, platform="macos", memo=None, last=None):
    script = Script(answer)
    ctx = MacroContext(platform, script)
    ctx.memo.update(memo or {})
    ctx.last = parse_receipt("act", last) if last else None
    return (await verify(name, ctx, args)), script.calls


def test_every_macro_declares_a_postcondition():
    assert set(CHECKS) == set(BY_NAME)


async def test_rename_needs_the_new_name_and_not_the_old():
    rows = {"new.txt": [{"ref": "ax-f:r3:f1", "label": "new.txt"}], "old.txt": []}
    (ok_, ev), calls = await check("rename_item", {"ref": "ax-f:r2:f1", "name": "new.txt"},
                                   lambda t, a: env("find", {"matches": rows[a["text"]]}), memo={"old": "old.txt"})
    assert ok_ is True and [c[1]["text"] for c in calls] == ["new.txt", "old.txt"]
    rows["old.txt"] = [{"ref": "ax-f:r3:f2", "label": "old.txt"}]
    (ok_, ev), _ = await check("rename_item", {"ref": "ax-f:r2:f1", "name": "new.txt"},
                               lambda t, a: env("find", {"matches": rows[a["text"]]}), memo={"old": "old.txt"})
    assert ok_ is False and "still listed" in ev
    (ok_, ev), _ = await check("rename_item", {"ref": "x", "name": "nope.txt"}, lambda t, a: env("find", {"matches": []}))
    assert ok_ is False


async def test_text_checks_use_the_typing_readback():
    typed = parse_receipt("act", json.dumps({"surface": "ax-n", "revision": 3, "kind": "act",
                                             "data": {"readback": {"value": "first line\nsecond line"}}}))
    script = Script(ok)
    ctx = MacroContext("macos", script)
    ctx.memo["typed"] = typed
    assert (await verify("append_text", ctx, {"ref": "r", "text": "second line"}))[0] is True
    assert (await verify("append_text", ctx, {"ref": "r", "text": "third"}))[0] is False
    assert (await verify("replace_all_text", ctx, {"ref": "r", "text": "first line second line"}))[0] is True
    assert not script.calls  # readback is authoritative on the Mac: no extra read


async def test_windows_text_checks_read_text():
    def answer(tool, args):
        return env("act", {"readback": {"value": "a juniper b juniper"}})
    (ok_, ev), calls = await check("find_replace_all", {"find": "cedar", "replace": "juniper"}, answer, platform="windows")
    assert ok_ is True and calls[0][1]["actions"][0]["op"] == "read_text"
    (ok_, _), _ = await check("find_replace_all", {"find": "juniper", "replace": "oak"}, answer, platform="windows")
    assert ok_ is False


async def test_menu_is_unverified_without_a_reported_change():
    (ok_, ev), _ = await check("menu_path", {"path": ["View", "x"]}, ok, last=env("act", {"status": "completed"}))
    assert ok_ is False and ev.startswith("unverified")
    (ok_, ev), _ = await check("menu_path", {"path": ["View", "x"]}, ok,
                               last=env("act", {"state_changes": [{"type": "view_changed"}]}))
    assert ok_ is True and "view_changed" in ev


async def test_save_checks_the_title_and_open_panels():
    def snap(title, controls=()):
        return lambda t, a: json.dumps({"surface": "ax-t", "revision": 5, "kind": "snapshot",
                                        "data": {"surface": {"title": title}, "other_controls": list(controls)}})
    assert (await check("save_file", {}, snap("note.rtf")))[0][0] is True
    assert (await check("save_file", {}, snap("note.rtf — Edited")))[0][0] is False
    assert (await check("save_file", {}, snap("*ledger.txt - Notepad"), platform="windows"))[0][0] is False
    panel = [{"ref": "ax-t:r5:b", "role": "button", "label": "Save"}, {"ref": "ax-t:r5:c", "role": "button", "label": "Cancel"}]
    assert (await check("save_file", {}, snap("Untitled", panel)))[0][0] is False
    # regression: a toolbar Save button alone is no prompt (it was read as one, and RETURN then typed a newline)
    toolbar = [{"ref": "ax-t:r5:b", "role": "button", "label": "Save"}]
    assert (await check("save_file", {}, snap("report.odt", toolbar)))[0][0] is True
    # regression: Preview's "could not be saved" alert fails the save even though the title looks clean
    alert = [{"ref": "ax-t:r5:d", "role": "text", "label": "The document \u201cflip-seed.png\u201d could not be saved."},
             {"ref": "ax-t:r5:e", "role": "button", "label": "OK"}]
    assert (await check("save_file", {}, snap("flip-seed.png", alert)))[0][0] is False
    assert (await check("save_as", {"path": "/a/b/out.rtf"}, snap("out.rtf")))[0][0] is True
    assert (await check("save_as", {"path": "/a/b/out.rtf"}, snap("Untitled")))[0][0] is False


async def test_copy_paste_checks_the_target_readback():
    paste = env("act", {"readback": {"value": "the copied text"}})
    assert (await check("copy_paste", {}, ok, memo={"source_text": "the copied text"}, last=paste))[0][0] is True
    assert (await check("copy_paste", {}, ok, memo={"source_text": "other"}, last=paste))[0][0] is False
    assert (await check("copy_paste", {}, ok, last=env("act", {})))[0][0] is False


async def test_unverified_macro_blocks_done_completed(tmp_path):
    # Mac rename types inline; the fake only renames with the rename op, so find(new name) fails: unverified
    turns = [("snapshot", {}), ("rename_item", {"ref": "ax-finder:r1:f4", "name": "agenda-final.txt"}),
             ("done", {"result": {"completed": True}}), ("done", {"result": {"completed": True}}),
             ("done", {"result": {"completed": True}})]
    result, provider, events, _ = await run_session(turns, tmp_path)
    assert result.macros_unverified == 1 and result.done_refused == 2 and result.done_unverified == 1
    assert result.outcome == "done"
    refusal = [m for m in provider.prompts[3] if m["role"] == "tool"][-1]["content"]
    assert refusal.startswith("done was not sent") and "agenda-final.txt" in refusal
    macro_reply = [m for m in provider.prompts[2] if m["role"] == "tool"][-1]["content"]
    assert "verified: false" in macro_reply


async def test_unverified_macro_still_allows_blocked(tmp_path):
    turns = [("snapshot", {}), ("rename_item", {"ref": "ax-finder:r1:f4", "name": "agenda-final.txt"}),
             ("done", {"result": {"blocked": "could not rename"}})]
    result, _, _, _ = await run_session(turns, tmp_path)
    assert result.done_refused == 0 and result.outcome == "done"


async def test_verified_macro_lets_done_through(tmp_path):
    provider = FakeProvider([("snapshot", {}), ("rename_item", {"ref": "ax-finder:r1:f4", "name": "agenda-final.txt"}),
                             ("done", {"result": {"completed": True}})])
    async with GrounderClient(FAKE_DESKTOP) as client:
        result = await PlannerSession(client, provider, "In File Explorer, rename it.", "desktop", Limits(procedures=True),
                                      Trace(tmp_path / "t.jsonl"), desktop_os="windows").run()
    assert result.macros_verified == 1 and result.done_refused == 0 and result.outcome == "done"


async def test_postconditions_off_runs_no_checks_and_no_gate(tmp_path):
    provider = FakeProvider([("snapshot", {}), ("rename_item", {"ref": "ax-finder:r1:f4", "name": "agenda-final.txt"}),
                             ("done", {"result": {"completed": True}})])
    async with GrounderClient(FAKE_DESKTOP) as client:
        result = await PlannerSession(client, provider, "In Finder, rename it.", "desktop",
                                      Limits(procedures=True, postconditions=False), Trace(tmp_path / "t.jsonl"),
                                      desktop_os="macos").run()
    assert result.calls == 3 and result.done_refused == 0 and result.macros_unverified == 0 and result.outcome == "done"


# ---------------------------------------------------------------- recorded false dones (native-v2 Haiku), as checks


def finder_rows(surface, *names):
    return env("find", {"matches": [{"ref": f"{surface}:r3:ax{i}", "role": "image", "label": n} for i, n in enumerate(names)]},
               surface=surface)


async def test_move_that_only_copied_is_caught():
    """Recorded: CMD+C then CMD+X (Finder cannot cut files), paste in the target: the file is in both windows."""
    rows = {"ax-finder-src": ["doc.txt"], "ax-finder-dst": ["doc.txt"]}
    answer = lambda t, a: finder_rows(a.get("surface", ""), *rows.get(a.get("surface", ""), []))  # noqa: E731
    (ok_, ev), _ = await check("move_item", {"ref": "x", "target_window": "Finder::dst"}, answer,
                               memo={"file": "doc.txt", "source_surface": "ax-finder-src", "target_surface": "ax-finder-dst"})
    assert ok_ is False and "still listed in the source window" in ev
    rows["ax-finder-src"] = []
    (ok_, _), _ = await check("move_item", {"ref": "x", "target_window": "Finder::dst"}, answer,
                              memo={"file": "doc.txt", "source_surface": "ax-finder-src", "target_surface": "ax-finder-dst"})
    assert ok_ is True


async def test_move_item_uses_copy_then_move_paste_on_the_mac():
    def answer(tool, args):
        if tool == "open":
            return env("open", {}, surface="ax-finder-dst")
        return env("act", {}, surface="ax-finder-src")
    script = Script(answer)
    ctx = MacroContext("macos", script)
    ctx.last = parse_receipt("snapshot", finder_rows("ax-finder-src", "doc.txt"))
    await BY_NAME["move_item"].run(ctx, {"ref": "ax-finder-src:r3:ax0", "target_window": "Finder::dst"})
    assert [s["chord"] for c in script.calls if c[0] == "act" for s in c[1]["actions"] if s["op"] == "key"] == ["CMD+C", "CMD+OPTION+V"]
    assert ctx.memo == {"file": "doc.txt", "source_surface": "ax-finder-src", "target_surface": "ax-finder-dst"}


async def test_trash_with_the_file_still_listed_is_caught():
    (ok_, ev), _ = await check("trash_item", {"ref": "x"}, lambda t, a: finder_rows("ax-finder", "old.txt"), memo={"file": "old.txt"})
    assert ok_ is False and "still listed" in ev
    (ok_, _), _ = await check("trash_item", {"ref": "x"}, lambda t, a: finder_rows("ax-finder"), memo={"file": "old.txt"})
    assert ok_ is True


async def test_tag_typed_into_the_tag_editor_is_not_proof():
    """Recorded: the tag editor read back only an object-replacement character; the row never showed the tag."""
    plain_row = lambda t, a: finder_rows("ax-finder", "report.txt")  # noqa: E731
    (ok_, ev), _ = await check("tag_item", {"ref": "x", "tag": "Orange"}, plain_row, memo={"file": "report.txt"})
    assert ok_ is False and ev.startswith("unverified")
    tagged = lambda t, a: env("find", {"matches": [{"ref": "ax-finder:r3:ax1", "label": "report.txt", "tags": ["Orange"]}]})  # noqa: E731
    assert (await check("tag_item", {"ref": "x", "tag": "Orange"}, tagged, memo={"file": "report.txt"}))[0][0] is True


async def test_save_as_with_the_wrong_name_or_type_is_caught():
    """Recorded (Paint): done after a save that left the canvas untitled / not a PNG."""
    def title(t):
        return lambda tool, a: json.dumps({"surface": "uia-1", "revision": 2, "kind": "snapshot",
                                           "data": {"surface": {"title": t}}})
    assert (await check("save_as", {"path": "C:\\out\\canvas.png"}, title("Untitled - Paint"), platform="windows"))[0][0] is False
    assert (await check("save_as", {"path": "C:\\out\\canvas.png"}, title("canvas.jpg - Paint"), platform="windows"))[0][0] is False
    assert (await check("save_as", {"path": "C:\\out\\canvas.png"}, title("canvas.png - Paint"), platform="windows"))[0][0] is True
    assert (await check("save_as", {"path": "C:\\out\\canvas.png"}, title("canvas - Paint"), platform="windows"))[0][0] is True


async def test_command_palette_needs_visible_evidence():
    """Recorded (VS Code): the palette textbox echoed the command, but the UI it opens never appeared."""
    echo = lambda t, a: env("find", {"matches": [{"ref": "ax-code:r9:ax1", "role": "textbox", "label": "Open Settings Panel"}]})  # noqa: E731
    (ok_, ev), _ = await check("command_palette", {"command": "Preferences: Open Settings Panel"}, echo)
    assert ok_ is False and ev.startswith("unverified")
    tab = lambda t, a: env("find", {"matches": [{"ref": "ax-code:r9:ax2", "role": "tab", "label": "Open Settings Panel"}]})  # noqa: E731
    assert (await check("command_palette", {"command": "Preferences: Open Settings Panel"}, tab))[0][0] is True


def test_new_cards_retrieved_by_app_name_and_surface():
    from grounder_planner.procedures import cards as pc
    assert [c.app for c in pc.cards_for_goal("In the installed Electron editor, open its palette", "desktop", "mac")] == ["vscode"]
    assert pc.card_for_surface("ax-code", "desktop", "mac").app == "vscode"
    assert [c.app for c in pc.cards_for_goal("In Paint, draw a box and save it", "desktop", "windows")] == ["paint"]
    finder = pc.load("mac", "finder").text
    assert "move_item" in finder and "trash_item" in finder and "tag_item" in finder


COVERED = json.dumps({"surface": "ax-finder", "revision": 1, "kind": "act", "data": {
    "status": "stopped", "stopped_at": 0, "record_diff": {"changed": False},
    "steps": [{"index": 0, "status": "failed", "error": {"code": "invalid_bounds",
               "detail": "the referenced element is covered by UserNotificationCenter; next: raise the target window"}}]}})


@pytest.mark.asyncio
async def test_click_covered_by_banner_waits_and_retries_once():
    # recorded: a notification banner covered the Finder row, every trash_item click failed with invalid_bounds
    seen = {"act": 0}

    def answer(tool, args):
        if tool == "act":
            seen["act"] += 1
            return COVERED if seen["act"] == 1 else env("act", {"status": "completed"}, "ax-finder", 2)
        return ok(tool, args)

    script = Script(answer)
    ctx = MacroContext("macos", script, cover_wait=0)
    await BY_NAME["trash_item"].run(ctx, {"ref": "ax-finder:r1:ax37"})
    assert seen["act"] == 2 and any("covered" in n for n in ctx.notes)


@pytest.mark.asyncio
async def test_covered_retry_only_once_and_not_for_other_errors():
    script = Script(lambda tool, args: COVERED if tool == "act" else ok(tool, args))
    ctx = MacroContext("macos", script, cover_wait=0)
    with pytest.raises(MacroStop):
        await BY_NAME["trash_item"].run(ctx, {"ref": "ax-finder:r1:ax37"})
    assert sum(1 for t, _ in script.calls if t == "act") == 2
    script = Script(lambda tool, args: err("invalid_bounds") if tool == "act" else ok(tool, args))
    ctx = MacroContext("macos", script, cover_wait=0)
    with pytest.raises(MacroStop):
        await BY_NAME["trash_item"].run(ctx, {"ref": "ax-finder:r1:ax37"})
    assert sum(1 for t, _ in script.calls if t == "act") == 1


async def test_session_macro_reads_labels_from_the_last_listing(tmp_path):
    # recorded: trash_item ran with no receipt in its context, so its check said "the file's name was not known"
    turns = [("snapshot", {}), ("trash_item", {"ref": "ax-finder:r1:f4"}), ("done", {"result": {"blocked": "x"}})]
    result, provider, events, state = await run_session(turns, tmp_path, goal="In Finder, move offsite-agenda.txt to the Trash.")
    checks = [e for e in events if e["type"] == "call" and e.get("macro") == "trash_item" and e["name"] == "find"]
    assert checks and checks[0]["args"]["text"] == "offsite-agenda.txt"
    macro = [e for e in events if e["type"] == "macro"][0]
    assert "not known" not in macro["evidence"]


# ---------------------------------------------------------------- real receipt shapes (Haiku runs, Dec 27)


def find_hits(*hits: tuple[str, str, str], surface: str = "ax-finder") -> str:
    """A real find receipt: matches carry text (not label), role and ref."""
    return env("find", {"status": "ok", "query": "q", "matches": [
        {"type": "control", "text": text, "role": role, "ref": ref, "score": 85.0} for text, role, ref in hits]}, surface)


async def test_find_checks_read_the_text_field_of_find_matches():
    still = find_hits(("ash-archive.txt", "image", "ax-finder:r2:ax37"))
    script = Script(lambda tool, args: still if tool == "find" else ok(tool, args))
    ctx = MacroContext("macos", script, memo={"file": "ash-archive.txt"})
    assert (await verify("trash_item", ctx, {"ref": "ax-finder:r1:ax37"}))[0] is False
    gone = env("find", {"status": "ok", "query": "q", "matches": []})
    script = Script(lambda tool, args: (find_hits(("agenda-final.txt", "image", "ax-finder:r2:ax9"))
                                        if args.get("text") == "agenda-final.txt" else gone) if tool == "find" else ok(tool, args))
    ctx = MacroContext("macos", script, memo={"old": "offsite-agenda.txt"})
    assert (await verify("rename_item", ctx, {"ref": "ax-finder:r1:ax9", "name": "agenda-final.txt"}))[0] is True


async def test_tag_item_sets_the_tag_radio_and_verifies_from_its_readback():
    menu = env("act", {"status": "completed", "handles": {"controls": [
        {"label": "Move to Trash", "ref": "ax-finder:r2:ax42", "role": "menuitem", "operations": ["click"]},
        {"label": "Add “Orange” label", "ref": "ax-finder:r2:ax63", "role": "radio", "operations": ["set_checked"]},
        {"label": "Add “Red” label", "ref": "ax-finder:r2:ax61", "role": "radio", "operations": ["set_checked"]}]}},
        "ax-finder", 2)
    checked = env("act", {"status": "completed", "readback": {"checked": True}}, "ax-finder", 3)
    listing = env("snapshot", {"rows": [{"label": "harvest-report.txt", "ref": "ax-finder:r1:ax37", "role": "image"}]}, "ax-finder", 1)

    def answer(tool, args):
        acts = args.get("actions") or []
        if tool == "act" and acts and acts[0]["op"] == "context_menu":
            return menu
        if tool == "act" and acts and acts[0]["op"] == "set_checked":
            return checked
        return find_hits(("harvest-report.txt", "image", "ax-finder:r3:ax37")) if tool == "find" else ok(tool, args)

    script = Script(answer)
    ctx = MacroContext("macos", script, last=parse_receipt("snapshot", listing))
    await BY_NAME["tag_item"].run(ctx, {"ref": "ax-finder:r1:ax37", "tag": "Orange"})
    assert script.calls[-1][1]["actions"] == [{"op": "set_checked", "ref": "ax-finder:r2:ax63", "checked": True}]
    verified, evidence = await verify("tag_item", ctx, {"ref": "ax-finder:r1:ax37", "tag": "Orange"})
    assert verified is True and "checked" in evidence


async def test_command_palette_types_on_the_focused_palette_field_then_returns():
    swallowed = env("act", {"status": "settled", "focus": {"ref": "ax-code:r1:ax12", "role": "button",
                                                           "label": "Continue with GitHub"}}, "ax-code", 1)
    opened = env("act", {"status": "settled", "focus": {"ref": "ax-code:r2:ax351", "role": "textbox",
                                                        "label": "Type the name of a command to run.", "value": ">"}},
                 "ax-code", 2)

    def typed(focus_label):
        return env("act", {"status": "completed", "focus": {"ref": "ax-code:r3:ax374", "role": "text", "label": focus_label},
                           "handles": {"controls": [
                               {"ref": "ax-code:r3:ax374", "role": "text", "label": focus_label},
                               {"ref": "ax-code:r3:ax380", "role": "text", "label": "Preferences: Open Keyboard Shortcuts"}]}},
                   "ax-code", 3)

    async def run(focus_label, command):
        keys = {"n": 0}

        def answer(tool, args):
            acts = args.get("actions") or []
            if tool == "act" and any(st.get("chord") == "CMD+SHIFT+P" for st in acts):
                keys["n"] += 1
                return swallowed if keys["n"] == 1 else opened
            if tool == "act" and acts and acts[0]["op"] == "type":
                return typed(focus_label)
            if tool == "find":  # the palette echo is a textbox; the opened editor tab is not
                return find_hits(("Keyboard Shortcuts", "textbox", "ax-code:r3:ax351"),
                                 ("Keyboard Shortcuts", "tab", "ax-code:r3:ax500"), surface="ax-code")
            return ok(tool, args)

        script = Script(answer)
        ctx = MacroContext("macos", script)
        error = ""
        try:
            await BY_NAME["command_palette"].run(ctx, {"command": command})
        except MacroStop as exc:
            error = str(exc)
        return script, ctx, error, keys["n"]

    # the highlighted entry is the command: RETURN
    script, ctx, error, presses = await run("Preferences: Open Keyboard Shortcutssimilar commands",
                                            "Preferences: Open Keyboard Shortcuts")
    assert error == "" and presses == 2
    acts = [a["actions"] for t, a in script.calls if t == "act"]
    assert {"op": "type", "ref": "ax-code:r2:ax351", "text": ">Preferences: Open Keyboard Shortcuts", "replace": True} in acts[-2]
    assert acts[-1] == [{"op": "key", "chord": "RETURN"}]
    verified, evidence = await verify("command_palette", ctx, {"command": "Preferences: Open Keyboard Shortcuts",
                                                                "expect": "Keyboard Shortcuts"})
    assert verified is True and "tab" in evidence
    # recorded: the highlighted entry was a near match (the JSON file); click the entry that names the command
    script, ctx, error, _ = await run("Preferences: Open Default Keyboard Shortcuts (JSON)",
                                      "Preferences: Open Keyboard Shortcuts")
    assert error == "" and script.calls[-1][1]["actions"] == [{"op": "click", "ref": "ax-code:r3:ax380"}]
    # no entry names the command: stop with the top entry, never RETURN on a near match
    script, ctx, error, _ = await run("Preferences: Open Default Keyboard Shortcuts (JSON)",
                                      "Preferences: Open Keyboard Shortcuts (UI)")
    assert error == "not_found" and "top entry" in ctx.notes[-1]
    assert all({"op": "key", "chord": "RETURN"} not in a.get("actions", []) for _, a in script.calls)


async def test_rename_in_a_name_field_verifies_from_its_readback():
    # recorded (Shortcuts): the editor's name field read back the new name; find lists no such item
    typed = env("act", {"status": "completed", "readback": {"value": "Ledger Two"}})
    near = env("find", {"status": "near_matches", "query": "q", "matches": [{"type": "navigation", "text": "Books",
                                                                             "ref": "ax-app:r4:ax26"}]})
    (verified, evidence), _ = await check("rename_item", {"ref": "r", "name": "Ledger Two"},
                                          lambda tool, args: near if tool == "find" else ok(tool, args), last=typed)
    assert verified is True and "reads back" in evidence


async def test_move_rechecks_a_lagging_source_window():
    # recorded: right after CMD+OPTION+V the unfocused source window still listed the file; it was gone a moment later
    seen = {"src": 0}

    def answer(tool, args):
        if tool == "find" and args.get("surface") == "ax-finder-a":
            seen["src"] += 1
            return find_hits(("f.txt", "row", "ax-finder-a:r3:ax37")) if seen["src"] == 1 else env("find", {"matches": []})
        if tool == "find":
            return find_hits(("f.txt", "row", "ax-finder-b:r2:ax37"), surface="ax-finder-b")
        return ok(tool, args)

    (verified, _), _ = await check("move_item", {"ref": "r", "target_window": "Finder::b"}, answer,
                                   memo={"file": "f.txt", "source_surface": "ax-finder-a", "target_surface": "ax-finder-b"})
    assert verified is True and seen["src"] == 2



def test_names_file_is_not_a_substring_match():
    from grounder_planner.procedures.postconditions import names_file
    assert not names_file("Untitled - Notepad", "", "C:\\x\\note.txt")  # regression: "note" matched "Notepad"
    assert names_file("note.txt - Notepad", "", "C:\\x\\note.txt")
    assert names_file("note", "", "/a/note.txt") and not names_file("note.jpg", "", "/a/note.png")


async def test_named_file_check_rejects_notepad_for_note():
    def snap(title):
        return lambda t, a: json.dumps({"surface": "uia-1", "revision": 2, "kind": "snapshot",
                                        "data": {"surface": {"title": title}}})
    assert (await check("save_as", {"path": "C:\\x\\note.txt"}, snap("Untitled - Notepad"), platform="windows"))[0][0] is False


def test_changed_ignores_a_bare_readback():
    from grounder_planner.procedures.postconditions import changed
    # regression: a RETURN whose receipt only echoed the focused button (no value) counted as a change
    bare = parse_receipt("act", json.dumps({"surface": "ax-t", "revision": 3, "kind": "act",
                                            "data": {"steps": [{"op": "key"}], "readback": {"enabled": True}}}))
    valued = parse_receipt("act", json.dumps({"surface": "ax-t", "revision": 3, "kind": "act",
                                              "data": {"steps": [{"op": "type"}], "readback": {"value": "x"}}}))
    assert bare.readback and changed(bare) == "" and changed(valued).startswith("readback")
