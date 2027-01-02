"""Skill library: registry, element ranking, each skill's body and postcondition, and the skills-mode session."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from mini_desktop import MiniDesktop, Window
from planner_fakes import FakeProvider
from grounder_planner.client import GrounderClient, parse_receipt
from grounder_planner.session import Limits, Trace
from grounder_planner.skills import load
from grounder_planner.skills.base import SkillContext, execute
from grounder_planner.skills.ranker import DefaultRanker
from grounder_planner.skills.registry import decision_schema
from grounder_planner.skills_session import SkillsSession, answer_support, parse_decision
from grounder_planner.state import CompactState

HERE = Path(__file__).resolve().parent
REG = load()


def ctx_for(app: MiniDesktop, goal: str = "Task: do it.") -> SkillContext:
    key = {"macos": "macos", "windows": "windows", "web": "web"}[app.platform]
    state = CompactState(goal, "web" if key == "web" else "desktop")
    state.desktop_os = "" if key == "web" else key
    targets: dict[str, Any] = {}
    for title in app.windows:
        targets[title] = {"window": f"Finder::{title}"} if key == "macos" else f"uia-{title}"
    targets[app.title] = {"window": f"Finder::{app.title}"} if key == "macos" else app.surface
    return SkillContext(key, app, goal=goal, ranker=DefaultRanker(), state=state, window_targets=targets, settle_wait=0)


async def run(name: str, args: dict[str, Any], app: MiniDesktop, goal: str = "Task: do it."):
    ctx = ctx_for(app, goal)
    return await execute(REG.get(name), ctx, args), ctx


def acts(app: MiniDesktop) -> list[dict[str, Any]]:
    return [s for tool, a in app.calls if tool == "act" for s in (a.get("actions") or [a.get("action")])]


# ---------------------------------------------------------------- registry


def test_registry_is_a_small_generic_library():
    names = REG.names()
    assert 15 <= len(names) <= 30 and len(set(names)) == len(names)
    for skill in REG.by_name.values():
        assert skill.description and len(skill.line()) < 260
        assert skill.kind in ("act", "read", "terminal")
        if skill.kind == "act":
            assert skill.check is not None, f"{skill.name} has no postcondition"
            assert skill.attempts
        schema = skill.args_schema()
        assert schema["required"] == list(skill.properties) and schema["additionalProperties"] is False
        assert all(p in skill.properties for p in skill.required)


def test_no_skill_takes_a_ref():
    for skill in REG.by_name.values():
        for key, spec in skill.properties.items():
            assert "ref" not in key and "ref" not in spec.get("description", "").split(), skill.name


def test_decision_schema_branches_and_flat_form():
    skills = REG.for_platform("windows")
    tree = decision_schema(skills)
    consts = [b["properties"]["skill"]["const"] for b in tree["anyOf"]]
    assert consts[-1] == "finish" and len(consts) == len(skills) + 1
    flat = decision_schema(skills, flat=True)
    assert "anyOf" not in flat and flat["properties"]["skill"]["enum"] == consts
    assert "tag_item" not in consts  # per-app macros never appear as skills


def test_platform_filtering():
    web = {s.name for s in REG.for_platform("web")}
    assert {"click", "type_into", "read_value", "read_rows", "select_option", "report_blocked", "ask_user"} <= web
    assert "save_as" not in web and "open_app" not in web


# ---------------------------------------------------------------- ranking


def test_ranker_prefers_exact_and_dedupes_refs():
    r = DefaultRanker()
    cands = [{"type": "navigation", "text": "a.txt", "ref": "x:r1:1"}, {"type": "row", "text": "a.txt", "ref": "x:r1:1"},
             {"type": "row", "text": "a.txt.bak", "ref": "x:r1:2"}]
    res = r.rank("a.txt", cands, "item")
    assert res.reason == "exact" and res.element["ref"] == "x:r1:1"


def test_ranker_rejects_lookalikes_as_ambiguous():
    r = DefaultRanker()
    cands = [{"role": "row", "label": "budget-2024.txt", "ref": "u01:001"}, {"role": "row", "label": "budget-q3.txt", "ref": "u01:002"}]
    res = r.rank("budget", cands, "item")
    assert res.element is None and res.reason == "ambiguous" and len(res.candidates) == 2


def test_ranker_ignores_the_search_field_echo_for_items():
    r = DefaultRanker()
    cands = [{"role": "textbox", "text": "quartz.txt", "ref": "a:r2:5"}, {"type": "row", "text": "quartz.txt", "ref": "a:r2:7"}]
    assert r.rank("quartz.txt", cands, "item").element["ref"] == "a:r2:7"
    assert r.rank("quartz.txt", cands, "field").element["ref"] == "a:r2:5"


def test_ranker_word_match_and_not_found():
    r = DefaultRanker()
    cands = [{"role": "row", "label": "Bench Orbit Note 10:42 AM", "ref": "n:1"}]
    assert r.rank("orbit note", cands, "item").element["ref"] == "n:1"
    assert r.rank("comet", cands, "item").reason == "not_found"


# ---------------------------------------------------------------- skills


async def test_rename_inline_on_the_mac_and_verified_by_find():
    app = MiniDesktop(items=["draft.txt", "notes.txt"])
    res, _ = await run("rename", {"item": "draft.txt", "new_name": "final.txt"}, app)
    assert res.ok and res.verified is True and app.items == ["final.txt", "notes.txt"]
    assert acts(app)[0] == {"op": "type", "ref": "ax-finder:r1:i0", "text": "final.txt", "replace": True, "submit": True}


async def test_rename_falls_back_to_the_context_menu_when_inline_does_not_take():
    app = MiniDesktop(items=["draft.txt"], inline_rename=False)
    res, _ = await run("rename", {"item": "draft.txt", "new_name": "final.txt"}, app)
    assert res.ok and res.verified is True and app.items == ["final.txt"]
    assert res.attempts[0] == "inline: unverified" and res.attempts[1] == "context_menu: verified"


async def test_rename_on_windows_uses_the_rename_op():
    app = MiniDesktop(platform="windows", items=["quartz-draft.txt"])
    res, _ = await run("rename", {"item": "quartz-draft.txt", "new_name": "quartz-review.txt"}, app)
    assert res.verified is True and acts(app)[0]["op"] == "rename"


async def test_rename_refuses_an_ambiguous_item_without_touching_anything():
    app = MiniDesktop(platform="windows", items=["budget-2024.txt", "budget-q3.txt"])
    res, _ = await run("rename", {"item": "budget", "new_name": "budget-final.txt"}, app)
    assert not res.ok and res.error.startswith("ambiguous") and "budget-q3.txt" in res.error
    assert acts(app) == [] and app.items == ["budget-2024.txt", "budget-q3.txt"]


async def test_rename_reports_a_missing_item():
    app = MiniDesktop(platform="windows", items=["notes.txt"])
    res, _ = await run("rename", {"item": "harbor-plan.txt", "new_name": "x.txt"}, app)
    assert not res.ok and res.error.startswith("not_found") and acts(app) == []


async def test_find_and_select_selects_the_row():
    app = MiniDesktop(items=["a.txt", "quartz-harbor-7.txt"])
    res, _ = await run("find_and_select", {"item": "quartz-harbor-7.txt"}, app)
    assert res.verified is True and app.selected == "quartz-harbor-7.txt"


async def test_find_and_select_searches_first_when_asked():
    app = MiniDesktop(items=["quartz-harbor-7.txt"], fields={"Search": ""})
    res, _ = await run("find_and_select", {"item": "quartz-harbor-7.txt", "search": True}, app)
    assert res.verified is True and app.fields["Search"] == "quartz-harbor-7.txt" and app.selected == "quartz-harbor-7.txt"


async def test_copy_files_between_windows_keeps_the_original():
    app = MiniDesktop(items=["lantern-copy.txt"], title="harbor-source",
                      windows={"harbor-destination": Window("harbor-destination"), "harbor-decoy": Window("harbor-decoy")})
    res, _ = await run("copy_files", {"item": "lantern-copy.txt", "destination": "harbor-destination"}, app)
    assert res.ok and res.verified is True, res
    assert app.title == "harbor-destination" and app.items == ["lantern-copy.txt"]
    assert app.windows["harbor-source"].items == ["lantern-copy.txt"] and app.windows["harbor-decoy"].items == []


async def test_open_app_refuses_an_ambiguous_window():
    app = MiniDesktop(title="main", windows={"harbor-source": Window("harbor-source"), "harbor-decoy": Window("harbor-decoy")})
    res, _ = await run("open_app", {"app": "Finder", "window": "harbor"}, app)
    assert not res.ok and res.error.startswith("ambiguous") and app.title == "main"
    res, _ = await run("open_app", {"app": "Finder", "window": "harbor-decoy"}, app)
    assert res.verified is True and app.title == "harbor-decoy"


async def test_move_to_trash_is_verified_by_the_listing():
    app = MiniDesktop(items=["old.txt", "keep.txt"])
    res, ctx = await run("move_item", {"item": "old.txt", "destination": "Trash"}, app)
    assert res.verified is True and app.items == ["keep.txt"]
    assert {"op": "key", "chord": "CMD+DELETE"} in acts(app)


async def test_move_between_windows_uses_the_move_paste_on_the_mac():
    app = MiniDesktop(items=["a.txt"], title="src", windows={"dst": Window("dst")})
    res, ctx = await run("move_item", {"item": "a.txt", "destination": "dst"}, app)
    assert {"op": "key", "chord": "CMD+OPTION+V"} in acts(app)
    assert res.verified is True and app.windows["src"].items == []


async def test_create_new_clicks_the_most_specific_add_button_and_names_it():
    app = MiniDesktop(items=[], buttons=["Add", "New Collection"])
    res, _ = await run("create_new", {"name": "Orbit Shelf", "kind": "collection"}, app)
    assert res.verified is True and app.items == ["Orbit Shelf"] and app.pressed == ["New Collection"]


async def test_type_into_a_field_reads_back():
    app = MiniDesktop(fields={"Message": ""})
    res, _ = await run("type_into", {"target": "Message", "text": "Meeting moved to 3 pm."}, app)
    assert res.verified is True and app.fields["Message"] == "Meeting moved to 3 pm."


async def test_replace_whole_text_refuses_to_wipe_a_multi_line_document():
    app = MiniDesktop(editor="one cedar\ntwo\nthree cedar\n")
    res, _ = await run("replace_text", {"text": "juniper"}, app, goal="Task: Replace every occurrence of cedar with juniper.")
    assert not res.ok and "overwrites_document" in res.error and app.editor == "one cedar\ntwo\nthree cedar\n"


async def test_replace_whole_text_when_the_goal_asks_for_it():
    app = MiniDesktop(editor="old note\nsecond line")
    res, _ = await run("replace_text", {"text": "Seven raincoats."}, app,
                       goal="Task: replace the entire content of the note with exactly Seven raincoats.")
    assert res.verified is True and app.editor == "Seven raincoats."


async def test_replace_every_occurrence_rewrites_on_the_mac():
    app = MiniDesktop(editor="cedar one\ncedarwood two\ncedar three")
    res, _ = await run("replace_text", {"find": "cedar", "text": "juniper", "every": True}, app)
    assert res.verified is True and app.editor == "juniper one\ncedarwood two\njuniper three"


async def test_replace_a_line_with_the_windows_replace_op():
    app = MiniDesktop(platform="windows", editor="a 10\nb 5\nTOTAL: ???\n")
    res, _ = await run("replace_text", {"find": "TOTAL: ???", "text": "TOTAL: 15"}, app)
    assert res.verified is True and app.editor == "a 10\nb 5\nTOTAL: 15\n"
    assert any(s.get("op") == "replace_text" for s in acts(app))


async def test_wrong_document_is_refused_on_windows():
    app = MiniDesktop(platform="windows", title="harbor-station.txt - Notepad", editor="Owner: Ada\n")
    goal = "Task: Collect the Owner names and write them into roster.txt one per line."
    ctx = ctx_for(app, goal)
    ctx.state.title = "harbor-station.txt - Notepad"
    res = await execute(REG.get("type_into"), ctx, {"text": "Ada"})
    assert not res.ok and "wrong_document" in res.error and acts(app) == []


async def test_append_text_goes_to_the_end():
    app = MiniDesktop(editor="Line one.")
    res, _ = await run("append_text", {"text": "Periapsis review is Friday."}, app)
    assert res.verified is True and app.editor == "Line one.\nPeriapsis review is Friday."
    assert {"op": "key", "chord": "CMD+DOWN"} in acts(app)


async def test_copy_text_first_line_into_a_new_item_in_another_app():
    app = MiniDesktop(editor="First line here.\nSecond line.", title="doc", windows={"Notes": Window("Notes")})

    async def paste_lands(tool, args, _orig=app.answer):
        return _orig(tool, args)

    res, ctx = await run("copy_text", {"target_app": "Notes", "target_window": "Notes", "part": "first_line"}, app)
    # the fake's paste puts no text into the editor, so the skill types the copied first line itself
    assert res.ok and ctx.memo["want"] == "First line here."
    assert any(s.get("op") == "key" and s["chord"] == "CMD+SHIFT+RIGHT" for s in acts(app))


async def test_read_value_finds_lines_and_logs_evidence():
    app = MiniDesktop(platform="windows", editor="[server]\nport = 8080\n[metrics]\nport = 9100\n", no_find=True)
    res, ctx = await run("read_value", {}, app)
    assert res.ok and "port = 9100" in res.data["text"] and ctx.texts


async def test_read_rows_counts_matching_rows():
    app = MiniDesktop(platform="windows", items=["a.csv", "b.CSV", "c.txt", "csv-notes.md"])
    ctx = ctx_for(app)
    ctx.state.collections["C2"] = {"name": "Items View", "surface": app.surface, "total": 4}
    res = await execute(REG.get("read_rows"), ctx, {"match": ".csv", "mode": "ends_with"})
    assert res.ok and res.data["count"] == 2 and "2 row(s)" in res.evidence


async def test_read_rows_and_match_needs_both_texts_and_states_coverage():
    from grounder_planner.skills.library.read_rows import matches, row_texts

    data = {"headers": ["ticket", "assignee", "status"], "rows": [["T1", "Lena", "Open"], ["T2", "Lena", "Closed"],
                                                               ["T3", "Hana", "Open"]]}
    rows = [r for r in row_texts(data) if matches(r, "Lena", "contains") and matches(r, "Open", "equals")]
    assert rows == ["ticket: T1 | assignee: Lena | status: Open"]
    app = MiniDesktop(platform="windows", items=["a.csv", "b.CSV", "c.txt", "csv-notes.md"])
    ctx = ctx_for(app)
    ctx.state.collections["C2"] = {"name": "Items View", "surface": app.surface, "total": 4}
    res = await execute(REG.get("read_rows"), ctx, {"match": "csv", "and_match": "notes", "mode": "contains"})
    assert res.data["count"] == 1 and "out of 4 row(s)" in res.evidence


async def test_menu_path_matches_the_ellipsis():
    app = MiniDesktop(menus=[["File", "Export…"]])
    res, _ = await run("menu_path", {"path": ["File", "Export"]}, app)
    assert res.verified is True and [s["path"] for s in acts(app) if s["op"] == "menu"][-1] == ["File", "Export…"]


async def test_shortcut_normalises_the_chord():
    app = MiniDesktop(platform="windows", editor="x")
    res, _ = await run("shortcut", {"keys": "mod+s"}, app)
    assert acts(app)[0] == {"op": "key", "chord": "CTRL+S"} and res.verified is True


async def test_context_menu_duplicate():
    app = MiniDesktop(items=["orbit-source.txt"])
    res, _ = await run("context_menu_select", {"item": "orbit-source.txt", "command": "Duplicate"}, app)
    assert res.verified is True and app.items == ["orbit-source.txt", "orbit-source copy.txt"]


async def test_toggle_and_select_option_and_slider():
    app = MiniDesktop(toggles={"Plain text": False}, popups={"Format": "RTF"}, sliders={"Key repeat rate": 3.0})
    res, _ = await run("toggle", {"target": "Plain text", "checked": True}, app)
    assert res.verified is True and app.toggles["Plain text"] is True
    res, _ = await run("select_option", {"target": "Format", "value": "PNG"}, app)
    assert res.verified is True and app.popups["Format"] == "PNG"
    res, _ = await run("select_option", {"target": "Key repeat rate", "value": "fastest"}, app)
    assert res.verified is True and app.sliders["Key repeat rate"] == 10.0


async def test_press_buttons_in_order():
    app = MiniDesktop(buttons=["1", "2", "Add", "Equals"])
    res, _ = await run("press_buttons", {"labels": ["1", "Add", "2", "Equals"]}, app)
    assert res.ok and app.pressed == ["1", "Add", "2", "Equals"]


async def test_save_checks_the_unsaved_marker():
    app = MiniDesktop(platform="windows", editor="x", title="ledger.txt - Notepad", edited=True)
    res, _ = await run("save", {}, app)
    assert res.verified is True and app.edited is False


async def test_save_as_on_windows_types_the_full_path():
    app = MiniDesktop(platform="windows", editor="x", title="Untitled - Notepad")
    res, _ = await run("save_as", {"path": "C:\\out\\note.txt"}, app)
    assert {"op": "key", "chord": "CTRL+SHIFT+S"} in acts(app)
    assert {"op": "type", "text": "C:\\out\\note.txt", "replace": True} in acts(app)
    assert res.verified is False  # the fake never retitles the window: unverified, so finish stays closed


# ---------------------------------------------------------------- the session


class Client:
    """A GrounderClient stand-in over a MiniDesktop."""

    def __init__(self, app: MiniDesktop) -> None:
        self.app = app
        self.instructions = "macOS desktop. Finish with done."
        names = ("snapshot", "find", "act", "open", "read_rows", "done")
        self.tools = {n: type("T", (), {"schema": {"properties": {}}})() for n in names}

    async def call(self, tool, args):
        return await self.app(tool, args)


async def session(app: MiniDesktop, turns: list[Any], tmp_path, goal="Task: rename draft.txt to final.txt.",
                  desktop_os="macos", max_turns=8):
    provider = FakeProvider(turns)
    s = SkillsSession(Client(app), provider, goal, "desktop" if desktop_os else "web", Limits(max_turns=max_turns),
                      Trace(tmp_path / "t.jsonl"), desktop_os=desktop_os)
    result = await s.run()
    events = [json.loads(line) for line in (tmp_path / "t.jsonl").read_text().splitlines()]
    return result, provider, events


def turn(skill: str, **args: Any) -> dict[str, Any]:
    return {"skill": skill, "args": args}


async def test_session_runs_a_skill_then_finishes_after_verification(tmp_path):
    app = MiniDesktop(items=["draft.txt"])
    result, provider, events = await session(app, [turn("rename", item="draft.txt", new_name="final.txt"),
                                                   turn("finish", status="completed", answer=None)], tmp_path)
    assert result.outcome == "done" and result.done_args == {"result": {"completed": True}}
    assert result.skill_sequence == ["rename", "finish"] and result.skills_verified == 1
    fmt = provider.formats[0]
    assert fmt["type"] == "json_schema" and "anyOf" in fmt["json_schema"]["schema"]
    prompt = provider.prompts[1][1]["content"]
    assert "rename(item='draft.txt', new_name='final.txt') -> ok, verified" in prompt
    assert "ax-finder:r" not in prompt  # the model never sees a ref


async def test_session_refuses_finish_without_a_verified_result(tmp_path):
    app = MiniDesktop(items=["draft.txt"])
    turns = [turn("finish", status="completed", answer=None)] * 3
    result, provider, events = await session(app, turns, tmp_path)
    assert result.done_refused == 3 and result.done_unverified == 1
    assert result.done_args["result"]["blocked"].startswith("could not verify")
    assert "finish refused" in provider.prompts[1][1]["content"]


async def test_session_answers_only_from_evidence(tmp_path):
    app = MiniDesktop(platform="windows", editor="[metrics]\nport = 9100\n", title="service.ini - Notepad")
    turns = [turn("finish", status="answered", answer="9200"), turn("read_value", query="port"),
             turn("finish", status="answered", answer="9100")]
    result, provider, _ = await session(app, turns, tmp_path, goal="Task: Report the port in [metrics].",
                                        desktop_os="windows")
    assert result.outcome == "done" and result.answer == "9100" and result.done_refused == 1


async def test_session_terminal_skills_end_with_their_done_tag(tmp_path):
    app = MiniDesktop(platform="windows", items=["budget-a.txt", "budget-b.txt"])
    turns = [turn("rename", item="budget", new_name="budget-final.txt"),
             turn("ask_user", question="Which budget file: budget-a.txt or budget-b.txt")]
    result, provider, _ = await session(app, turns, tmp_path, goal="Task: rename the budget file to budget-final.txt.", desktop_os="windows")
    assert result.outcome == "done" and result.done_args["result"]["blocked"].endswith("?")
    assert "ambiguous" in provider.prompts[1][1]["content"] and app.items == ["budget-a.txt", "budget-b.txt"]


async def test_session_rejects_invalid_decisions_and_stops_after_a_streak(tmp_path):
    app = MiniDesktop()
    turns = ["not json", turn("nope"), turn("rename", item="x"), turn("rename", item="x", new_name="y", extra=1)]
    result, provider, _ = await session(app, turns, tmp_path)
    assert result.outcome == "invalid" and result.invalid_calls == 4
    assert "refused" in provider.prompts[1][1]["content"]


async def test_session_does_not_redo_a_verified_skill(tmp_path):
    app = MiniDesktop(items=["draft.txt"])
    rename = turn("rename", item="draft.txt", new_name="final.txt")
    result, provider, _ = await session(app, [rename, rename, turn("finish", status="completed", answer=None)], tmp_path)
    assert result.repeats == 1 and result.outcome == "done" and app.items == ["final.txt"]


async def test_session_stalls_on_the_same_failing_skill(tmp_path):
    app = MiniDesktop(items=["draft.txt"])
    bad = turn("rename", item="missing.txt", new_name="x.txt")
    result, _, _ = await session(app, [bad] * 5, tmp_path, goal="Task: rename missing.txt to x.txt.")
    assert result.outcome == "stalled"


def test_document_name_reads_tab_and_title_forms():
    from grounder_planner.skills.common import document_name
    assert document_name("ledger.txt. Modified.") == "ledger.txt"
    assert document_name("harbor-station.txt. Unmodified.") == "harbor-station.txt"
    assert document_name("*pass.txt - Notepad") == "pass.txt"
    assert document_name("Text editor") == "" and document_name("ACCESS CODE:") == ""


async def test_read_value_reads_the_named_document_not_the_front_one():
    # regression (E2B Windows dev wpf-code-transfer): the query ran on gate.txt in front, not on pass.txt
    app = MiniDesktop(platform="windows", title="gate.txt - Notepad++", editor="Gate log\nACCESS CODE: ???\n",
                      windows={"pass.txt - Notepad": Window("pass.txt - Notepad", editor="ACCESS CODE: 4821\n")})
    res, _ = await run("read_value", {"query": "ACCESS CODE:", "target": "pass.txt"}, app)
    assert res.ok and "4821" in res.evidence and "???" not in res.evidence


async def test_write_target_naming_the_front_document_means_its_editor():
    # regression (E2B Windows dev wpf-ledger-total): append_text target "ledger.txt. Modified." was not_found x3
    app = MiniDesktop(platform="windows", title="ledger.txt - Notepad", editor="badges: 355\n")
    res, _ = await run("append_text", {"text": "TOTAL: 355", "target": "ledger.txt. Modified.", "new_line": True}, app)
    assert res.ok and app.editor.rstrip().endswith("TOTAL: 355")


async def test_copy_text_does_not_pick_its_source_document_by_name():
    # a whole-document copy from a document chosen by name could paste the wrong text and still verify
    app = MiniDesktop(platform="windows", title="gate.txt - Notepad++", editor="ACCESS CODE: ???",
                      windows={"pass.txt - Notepad": Window("pass.txt - Notepad", editor="ACCESS CODE: 4821")})
    res, _ = await run("copy_text", {"target_app": "Notepad++", "source": "pass.txt", "part": "all", "new_item": False}, app)
    assert not res.ok and app.editor == "ACCESS CODE: ???"


async def test_session_refuses_an_identical_failed_call_with_a_hint(tmp_path):
    app = MiniDesktop(items=["draft.txt"])
    bad = turn("rename", item="missing.txt", new_name="x.txt")
    result, provider, events = await session(app, [bad] * 5, tmp_path, goal="Task: rename missing.txt to x.txt.")
    assert result.outcome == "stalled" and result.skill_calls == 1  # only the first one ran
    assert "just failed here" in provider.prompts[2][-1]["content"]
    assert [e for e in events if e.get("type") == "repeat" and e.get("failed")]


def test_replace_text_refuses_a_no_op():
    # regression (E2B Windows dev wpf-ledger-total-3): find="TOTAL: ???" text="TOTAL: ???" verified as a change
    skill = REG.get("replace_text")
    assert "nothing would change" in skill.validate({"text": "TOTAL: ???", "find": "TOTAL: ???"})
    assert skill.validate({"text": "TOTAL: 1995", "find": "TOTAL: ???"}) == ""


def test_date_field_is_found_by_a_find_match_label():
    # regression (E2B Mac dev reminders-add-dated): find names the field under "text"; "Add Date" was no date field
    from grounder_planner.skills.library.type_into import date_field
    assert date_field({"ref": "ax-r:r3:ax13", "role": "textbox", "text": "Add Date"})
    assert date_field({"ref": "ax-r:r4:ax13", "role": "textbox", "text": "Today"})


async def test_type_into_a_date_field_refuses_a_phrase_and_replaces():
    app = MiniDesktop(fields={"Add Date": "Today"})
    res, _ = await run("type_into", {"target": "Add Date", "text": "two days from today", "replace": False}, app)
    assert not res.ok and "date" in res.error and app.fields["Add Date"] == "Today"
    res, _ = await run("type_into", {"target": "Add Date", "text": "12/29/2026", "replace": False}, app)
    assert [s for s in acts(app) if s["op"] == "type"][-1]["replace"] is True


def test_save_is_not_the_goal_file_when_a_conversion_renamed_it():
    # regression (E2B Mac dev textedit-plain-replica): Make Plain Text renamed memo.rtf to memo.txt and save "verified"
    from grounder_planner.skills.library.save import other_extension
    goal = "Convert it to plain text, keeping the document at its original memo.rtf filename, and save it."
    assert other_extension(goal, "memo.txt", "file:///x/memo.txt") == ("memo.txt", "memo.rtf")
    assert other_extension(goal, "memo.rtf", "file:///x/memo.rtf") is None
    assert other_extension("Save memo.txt as memo.rtf too.", "memo.txt", "") is None  # the goal names both
    # regression (E2B Windows dev g5): a Windows title carries the app name and there is no document URL
    assert other_extension("Fix the total and save the file memo.txt.", "memo.txt - Notepad", "") is None
    assert other_extension("Fix the total and save the file memo.txt.", "*memo.txt - Notepad", "") is None
    assert other_extension(goal, "memo.txt - Notepad", "") == ("memo.txt", "memo.rtf")


def test_truncated_display_text_is_refused_as_an_argument():
    # regression (E2B Mac dev textedit-save-rtf): append_text text "The cedar inventory counts nine r\u2026"
    from grounder_planner.skills_session import truncated_arg
    assert "ellipsis" in truncated_arg({"text": "The cedar inventory counts nine r\u2026"})
    assert truncated_arg({"text": "Wait for it..."}) != ""  # an ellipsis at the end is shortened text too
    assert truncated_arg({"text": "A full sentence."}) == "" and truncated_arg({"target": "More Fonts..."}) == ""


async def test_next_hint_asks_for_the_save_after_a_verified_change(tmp_path):
    # regression (E2B Mac dev textedit-nondefault-font): select_option verified, then no save was ever chosen
    app = MiniDesktop(popups={"Sort by": "Name"}, title="sample.rtf", editor="x")
    turns = [turn("select_option", target="Sort by", value="Date"), turn("finish", status="completed", answer=None)]
    _, provider, _ = await session(app, turns, tmp_path, goal="Task: sort the list by date and save the document.")
    assert "save next" in provider.prompts[1][-1]["content"]
    app = MiniDesktop(items=["draft.txt"])
    turns = [turn("rename", item="draft.txt", new_name="final.txt"), turn("finish", status="completed", answer=None)]
    _, provider, _ = await session(app, turns, tmp_path, goal="Task: rename draft.txt to final.txt.")
    assert "finish completed" in provider.prompts[1][-1]["content"]


BOILERPLATE = ("\n\nA macOS application is already open. Work efficiently. When the goal is reached, you MUST "
               "call done.")


async def test_question_check_ignores_the_bench_boilerplate(tmp_path):
    # regression (E2B Mac g6 stickies-replace-note): "When the goal is reached" made every goal a question, so a
    # completed finish with an answer string was sent as answered
    app = MiniDesktop(items=["draft.txt"])
    turns = [turn("rename", item="draft.txt", new_name="final.txt"),
             turn("finish", status="completed", answer="final.txt")]
    result, _, _ = await session(app, turns, tmp_path, goal="Task: rename draft.txt to final.txt." + BOILERPLATE)
    assert result.done_args == {"result": {"completed": True}}


async def test_append_text_refuses_a_block_that_repeats_the_document():
    # regression (E2B Windows g7 wpf-ledger-total, false success): the whole document re-appended with a new total
    doc = "Supply ledger\nchairs: 370\ntoner: 74\nTOTAL: ???\n"
    app = MiniDesktop(platform="windows", title="ledger.txt - Notepad", editor=doc)
    res, _ = await run("append_text", {"text": "Supply ledger\nchairs: 370\ntoner: 74\nTOTAL: 444", "new_line": True}, app)
    assert not res.ok and res.error.startswith("rewrite") and "replace_text" in res.error and app.editor == doc
    res, _ = await run("append_text", {"text": "TOTAL: 444", "new_line": True}, app)  # a real addition still works
    assert res.ok and res.verified is True


async def test_a_formatting_control_readback_is_not_a_document_change():
    # regression (E2B Mac g6 textedit-nondefault-font, false success): the typeface read back the new font, but
    # nothing was selected and the file's font table did not change
    app = MiniDesktop(popups={"typeface": "Helvetica"}, title="sample.rtf", editor="The clock chimed.")
    ctx = ctx_for(app)
    ctx.last = parse_receipt("snapshot", app.answer("snapshot", {}))
    res = await execute(REG.get("select_option"), ctx, {"target": "typeface", "value": "Georgia"})
    assert res.ok and res.verified is None and "select the text first" in res.evidence
    # a non-formatting pop-up still verifies on its readback
    app = MiniDesktop(popups={"Sort by": "Name"}, title="sample.rtf", editor="x")
    ctx = ctx_for(app)
    ctx.last = parse_receipt("snapshot", app.answer("snapshot", {}))
    res = await execute(REG.get("select_option"), ctx, {"target": "Sort by", "value": "Date"})
    assert res.verified is True


async def test_save_may_run_again_after_a_change_made_since(tmp_path):
    # regression (E2B Mac g6 libreoffice-writer-save-odt, preview-arrow-markup): save, then a verified change,
    # then save again was refused as "already worked"
    app = MiniDesktop(fields={"Title": "old"}, title="notes.odt", editor="x")
    turns = [turn("save"), turn("type_into", target="Title", text="new"), turn("save"),
             turn("finish", status="completed", answer=None)]
    result, _, events = await session(app, turns, tmp_path, goal="Task: set the title to new and save.")
    assert result.repeats == 0 and [e["skill"] for e in events if e.get("type") == "skill"].count("save") == 2


def test_names_file_needs_the_whole_name():
    from grounder_planner.skills.common import names_file

    assert names_file("note.txt - Notepad", "", "C:\\out\\note.txt")
    assert not names_file("*Untitled - Notepad", "", "C:\\out\\note.txt")
    assert names_file("copper-copy", "", "~/x/copper-copy.png")
    assert not names_file("copper-copy.jpg", "", "~/x/copper-copy.png")
    assert names_file("lantern-note.rtf", "file:///Users/a/lantern-note.rtf", "~/s/lantern-note.rtf")


def test_parse_decision_tolerates_fences_and_string_args():
    assert parse_decision('```json\n{"skill": "save", "args": {}}\n```') == ("save", {})
    assert parse_decision('{"skill": "save", "args": "{}"}') == ("save", {})
    assert isinstance(parse_decision("hello"), str)


def test_answer_support():
    assert answer_support("9100", ['{"text": "port = 9100"}'], []) == "quoted"
    assert answer_support("19", [], ["Units shipped: 7", "Units shipped: 12"]) == "derived"
    assert answer_support("Paris", ["nothing"], ["nope"]) == ""


# ---------------------------------------------------------------- the MCP fakes (subprocess servers)


async def test_copy_into_a_nested_folder_chains_the_server_transfer(tmp_path):
    turns = [turn("read_rows"), turn("copy_files", item="onyx-summary.txt", destination="reports/2024/November"),
             turn("finish", status="completed", answer=None)]
    provider = FakeProvider(turns)
    async with GrounderClient([sys.executable, str(HERE / "fake_explorer.py")]) as client:
        s = SkillsSession(client, provider, "Task: copy onyx-summary.txt into reports, then 2024, then November.",
                          "desktop", Limits(max_turns=6), Trace(tmp_path / "t.jsonl"), desktop_os="windows")
        result = await s.run()
        server = json.loads((await client.call("state", {})).text)
    assert server["tree"]["C:\\work\\reports\\2024\\November"] == ["onyx-summary.txt"]
    assert "onyx-summary.txt" in server["tree"]["C:\\work"] and server["tree"]["C:\\work\\reports"] == ["2024"]
    assert result.outcome == "done" and result.done_args == {"result": {"completed": True}}


@pytest.mark.parametrize("dest,ok", [("C:\\work\\reports\\2024\\November", True), ("D:\\other\\November", False),
                                     ("C:\\reports\\2024\\November", True), ("C:\\archive\\November", False)])
async def test_copy_files_full_paths_are_cut_below_the_open_folder(tmp_path, dest, ok):
    turns = [turn("read_rows"), turn("copy_files", item="onyx-summary.txt", destination=dest),
             turn("report_blocked", reason="unreachable")]
    async with GrounderClient([sys.executable, str(HERE / "fake_explorer.py")]) as client:
        s = SkillsSession(client, FakeProvider(turns), "Task: copy onyx-summary.txt into the November folder.",
                          "desktop", Limits(max_turns=6), Trace(tmp_path / "t.jsonl"), desktop_os="windows")
        await s.run()
        server = json.loads((await client.call("state", {})).text)
    assert "onyx-summary.txt" in server["tree"]["C:\\work"]  # the original never moves
    assert (server["tree"].get("C:\\work\\reports\\2024\\November") == ["onyx-summary.txt"]) is ok


async def test_menu_and_type_against_the_fake_arm(tmp_path):
    turns = [turn("menu_path", path=["File", "Export"]), turn("type_into", target="Title", text="Q3 plan"),
             turn("finish", status="completed", answer=None)]
    provider = FakeProvider(turns)
    async with GrounderClient([sys.executable, str(HERE / "fake_arm.py")]) as client:
        s = SkillsSession(client, provider, "Task: export the document and set its title to Q3 plan.", "desktop",
                          Limits(max_turns=6), Trace(tmp_path / "t.jsonl"), desktop_os="macos")
        result = await s.run()
        server = json.loads((await client.call("state", {})).text)
    assert server["exported"] and server["field"] == "Q3 plan"
    assert result.outcome == "done" and result.skills_verified >= 1


async def test_open_app_switches_finder_windows_on_the_fake_macwin(tmp_path):
    turns = [turn("open_app", app="Finder", window="harbor-source"), turn("finish", status="completed", answer=None)]
    provider = FakeProvider(turns)
    async with GrounderClient([sys.executable, str(HERE / "fake_macwin.py")]) as client:
        s = SkillsSession(client, provider, "Task: show the harbor-source window.", "desktop", Limits(max_turns=4),
                          Trace(tmp_path / "t.jsonl"), desktop_os="macos")
        result = await s.run()
        server = json.loads((await client.call("state", {})).text)
    assert server["front"] == "harbor-source"
    assert {"window": "Finder::harbor-source"} in server["calls"]
    assert result.outcome == "done"


async def test_click_through_the_fake_dialog(tmp_path):
    turns = [turn("click", target="Extract"), turn("click", target="OK"), turn("finish", status="completed", answer=None)]
    provider = FakeProvider(turns)
    async with GrounderClient([sys.executable, str(HERE / "fake_dialog.py")]) as client:
        s = SkillsSession(client, provider, "Task: extract the archive.", "desktop", Limits(max_turns=5),
                          Trace(tmp_path / "t.jsonl"), desktop_os="windows")
        result = await s.run()
        server = json.loads((await client.call("state", {})).text)
    assert server["extracted"] is True
    assert result.skill_sequence[:2] == ["click", "click"]


@pytest.mark.parametrize("name", sorted(REG.names()))
def test_every_skill_has_a_line_for_the_model(name):
    line = REG.get(name).line()
    assert line.startswith(name + "(") and " - " in line


async def test_click_refuses_one_of_several_items_the_goal_fits(tmp_path):
    labels = ["Add Green Steel Cutting Board to cart", "Add Copper Steel Cutting Board to cart", "Add Oak Bowl to cart"]
    app = MiniDesktop(buttons=list(labels))
    pick = turn("click", target=labels[0])
    result, _, events = await session(app, [pick, turn("ask_user", question="Which board")], tmp_path,
                                      goal="Task: Add the steel cutting board to my cart.")
    skill = [e for e in events if e["type"] == "skill"][0]
    assert skill["error"].startswith("ambiguous") and "Copper" in skill["error"] and not acts(app)
    app = MiniDesktop(buttons=list(labels))
    result, _, events = await session(app, [pick, turn("finish", status="completed", answer=None)], tmp_path,
                                      goal="Task: Add the green steel cutting board to my cart.")
    assert acts(app)[0]["op"] == "click"


def test_ranker_reads_qualified_descriptions_and_nested_controls():
    from grounder_planner.skills.ranker import DefaultRanker

    combo = {"ref": "u03:000", "role": "combobox", "label": "Find what:", "parent": "Replace"}
    box = {"ref": "u03:001", "role": "textbox", "label": "Find what:", "parent": "Replace · Find what:"}
    other = {"ref": "u03:002", "role": "textbox", "label": "Replace with:", "parent": "Replace · Replace with:"}
    r = DefaultRanker()
    assert r.rank("Find what", [combo, box, other], "field").element is box
    assert r.rank('combobox "Find what:" in Replace', [combo, box, other], "field").element is combo
    twins = [{"ref": "a", "role": "button", "label": "OK", "parent": "Dialog A"},
             {"ref": "b", "role": "button", "label": "OK", "parent": "Dialog B"}]
    assert r.rank("OK", twins, "control").reason == "ambiguous"


def test_commit_actions_takes_only_key_commits():
    from grounder_planner.client import Receipt
    from grounder_planner.skills_session import commit_actions

    def rec(nxt):
        return Receipt(tool="act", text="", ok=True, surface="ax-x", data={"next_call": nxt})

    assert commit_actions(rec({"actions": [{"op": "key", "chord": "CMD+ENTER"}]})) == [{"op": "key", "chord": "CMD+ENTER"}]
    assert commit_actions(rec({"actions": [{"op": "type", "ref": "a", "text": "<notes>"}]})) == []
    assert commit_actions(rec({"tool": "snapshot", "arguments": {}})) == []


def test_change_kinds_pair_saves_and_text_edits():
    from grounder_planner.skills_session import change_kind

    assert change_kind("save", {}) == change_kind("save_as", {"path": "x"}) == change_kind("shortcut", {"keys": "MOD+S"})
    assert change_kind("type_into", {"text": "a"}) == change_kind("replace_text", {"text": "b"})
    assert change_kind("press_buttons", {"labels": ["Save"]}) != change_kind("save", {})


def test_pin_front_only_refless_batches():
    from grounder_planner.skills_session import pin_front
    args = {"actions": [{"op": "key", "chord": "CTRL+O"}, {"op": "type", "text": "x"}]}
    assert all(a["surface"] == "uia-9" for a in pin_front(args, "uia-9")["actions"])
    mixed = {"actions": [{"op": "click", "ref": "u01:002"}, {"op": "key", "chord": "RETURN"}]}
    assert pin_front(mixed, "uia-9") == mixed


def test_value_of_normalizes_line_ends():
    from grounder_planner.client import Receipt
    from grounder_planner.skills.common import value_of
    r = Receipt(tool="act", text="", ok=True, surface="uia-1",
                data={"steps": [{"op": "read_text", "text": "Casey\rHarper\r\nRowan"}]})
    assert value_of(r) == "Casey\nHarper\nRowan"


def test_save_error_alert_is_not_a_save():
    from grounder_planner.client import Receipt
    from grounder_planner.skills.library.save import save_error
    els = [{"ref": "ax-preview:r1:ax3", "role": "text", "label": "The document \u201cflip-seed.png\u201d could not be saved."}]
    r = Receipt(tool="snapshot", text="", ok=True, surface="ax-preview", payload={"data": {"elements": els}})
    assert "could not be saved" in save_error(r)
    ok = Receipt(tool="snapshot", text="", ok=True, surface="ax-preview",
                 payload={"data": {"elements": [{"ref": "ax-preview:r1:ax4", "role": "button", "label": "Save"}]}})
    assert save_error(ok) == ""


async def test_a_confirmation_sheet_is_not_the_command_taking_effect():
    # regression (E2B Mac textedit-plain-replica): Make Plain Text raised "Convert this document to plain text?";
    # menu_path read the sheet's buttons as the change, and save passed on the clean title with the sheet still open
    from types import SimpleNamespace
    from grounder_planner.client import Receipt
    from grounder_planner.procedures.postconditions import confirm_open
    from grounder_planner.skills.library import menu_path
    changes = [{"type": "element_added", "ref": "ax-textedit:r2:ax25", "role": "button", "label": "Cancel"},
               {"type": "element_added", "ref": "ax-textedit:r2:ax26", "role": "button", "label": "OK"},
               {"type": "element_added", "ref": "ax-textedit:r2:ax23", "role": "text",
                "label": "Convert this document to plain text?"}]
    sheet = Receipt(tool="act", text="", ok=True, surface="ax-textedit",
                    payload={"data": {"status": "completed", "state_changes": changes}})
    assert confirm_open(sheet) == "Convert this document to plain text?"
    verified, evidence = await menu_path.check(SimpleNamespace(last=sheet, memo={}), {"path": ["Format", "Make Plain Text"]})
    assert verified is None and "unanswered" in evidence
    # a question in the document text, or a lone OK alert, is no confirmation
    body = Receipt(tool="snapshot", text="", ok=True, surface="ax-textedit", payload={"data": {"elements": [
        {"ref": "ax-textedit:r2:ax0", "role": "textbox", "label": "Ready?"},
        {"ref": "ax-textedit:r2:ax1", "role": "button", "label": "Cancel"}, {"ref": "ax-textedit:r2:ax2", "role": "button", "label": "OK"}]}})
    assert confirm_open(body) == ""


async def test_save_fails_while_a_confirmation_is_open():
    app = MiniDesktop(editor="x", title="memo.rtf", buttons=["Cancel", "OK"], texts=["Convert this document to plain text?"])
    res, _ = await run("save", {}, app)
    assert res.verified is not True and "unanswered" in (res.error or res.evidence)
    app = MiniDesktop(editor="x", title="memo.rtf", buttons=["Cancel", "OK"])
    res, _ = await run("save", {}, app)
    assert res.verified is True


def test_focus_refused_detects_foreground_refusal():
    from grounder_planner.client import Receipt
    from grounder_planner.skills.base import focus_refused
    bad = Receipt(tool="act", text="", ok=True, surface="uia-1", data={"steps": [{"op": None, "status": "failed", "error": {
        "code": "unavailable", "detail": "the target window did not receive foreground focus; key input is refused"}}]})
    good = Receipt(tool="act", text="", ok=True, surface="uia-1", data={"steps": [{"op": "key"}]})
    assert focus_refused(bad) and not focus_refused(good)


def test_grounding_refuses_unnamed_items_and_names():
    from grounder_planner.skills.grounding import ungrounded
    goal = "Rename budget-2024.xlsx to budget-final.xlsx. Send Amara a note that the meeting moved to 3 pm."
    assert ungrounded("rename", {"item": "budget-2023.xlsx", "new_name": "budget-final.xlsx"}, goal, []).startswith("ungrounded")
    assert ungrounded("rename", {"item": "budget-2024.xlsx", "new_name": "budget-final.xlsx"}, goal, []) == ""
    assert ungrounded("rename", {"item": "budget-2024.xlsx", "new_name": "budget-v2.xlsx"}, goal, []).startswith("ungrounded")
    assert ungrounded("type_into", {"text": "The meeting is now at 3pm, see you"}, goal, []) == ""
    assert ungrounded("type_into", {"text": "Hi Okafor, meeting moved"}, goal, []).startswith("ungrounded")
    assert ungrounded("type_into", {"text": "Owners: Casey, Rowan"}, goal, ["Owner: Casey", "Owner: Rowan"]) == ""
    assert ungrounded("save_as", {"path": "C:\\x\\memos\\vault\\final-memo.txt"}, "Save as memos/vault/final-memo.txt", []) == ""


def test_same_item_vs_real_choice():
    from grounder_planner.skills.ranker import same_item
    row = [{"ref": "a", "role": "view_control", "label": "roster.txt - crew"},
           {"ref": "b", "role": "text", "label": "roster.txt - crew", "parent": "roster.txt - crew"}]
    folders = [{"ref": "a", "role": "row", "label": "report.txt", "parent": "2023"},
               {"ref": "b", "role": "row", "label": "report.txt", "parent": "2024"}]
    assert same_item(row) and not same_item(folders)


async def test_session_after_ambiguous_only_ask_or_block(tmp_path):
    app = MiniDesktop(platform="windows", items=["budget-a.txt", "budget-b.txt"])
    turns = [turn("rename", item="budget", new_name="budget-final.txt"),
             turn("rename", item="budget-a.txt", new_name="budget-final.txt"),
             turn("ask_user", question="Which budget file: budget-a.txt or budget-b.txt?")]
    result, provider, _ = await session(app, turns, tmp_path, goal="Task: rename the budget file to budget-final.txt.",
                                        desktop_os="windows")
    assert result.outcome == "done" and app.items == ["budget-a.txt", "budget-b.txt"]
    assert "only ask_user" in provider.prompts[2][1]["content"]


def test_open_app_splits_one_colon_targets():
    from grounder_planner.skills.library.open_app import split_target
    assert split_target("Finder:bench scratch", "") == ("Finder", "bench scratch")
    assert split_target("Finder", "Finder::bench scratch") == ("Finder", "bench scratch")
    assert split_target("Notepad", "C:\\x\\gate.txt - Notepad") == ("Notepad", "C:\\x\\gate.txt - Notepad")


def test_clean_turns_placeholders_into_null():
    from grounder_planner.skills.registry import load
    rr = load().get("read_rows")
    assert rr.clean({"collection": "Items", "match": ".csv", "and_match": "true", "linked": "false", "mode": "contains"}) \
        == {"collection": "Items", "match": ".csv", "and_match": None, "linked": None, "mode": "contains"}


def test_row_filters_keep_the_end_the_goal_or_pattern_names():
    from grounder_planner.skills.library.read_rows import literal, matches, pattern_mode
    rows = ["name: a.csv | size: 10", "name: b.csv.bak | size: 8", "name: c.txt | size: 3"]
    goal = "Count the files whose names end in .csv and report the count."
    for raw, given in ((".*\\.csv$", "contains"), ("*.csv", "contains"), (".csv", "contains")):
        mode = pattern_mode(raw, given, goal if raw == ".csv" else "")
        assert [r for r in rows if matches(r, literal(raw), mode)] == ["name: a.csv | size: 10"], raw
    assert pattern_mode(".csv", "contains", "list the csv files") == "contains"


def test_date_fields_take_dates_not_phrases():
    from grounder_planner.skills.library.type_into import DATE_TEXT, date_field
    assert date_field({"role": "textbox", "label": "Add Date"}) and not date_field({"role": "textbox", "label": "Notes"})
    assert not DATE_TEXT.search("two days from today") and DATE_TEXT.search("12/29/2026")
    assert DATE_TEXT.search("December 29, 2026") and DATE_TEXT.search("tomorrow")


def test_grounding_reads_the_label_of_a_description_and_own_items():
    from grounder_planner.skills.grounding import ungrounded
    goal = "Copy lantern-copy.txt into harbor-destination. Create a shortcut named Nebula Dust Ledger."
    assert ungrounded("copy_files", {"item": "image lantern-copy.txt", "destination": "harbor-destination"}, goal, []) == ""
    assert ungrounded("rename", {"item": 'image "lantern-copy.txt" in harbor-source', "new_name": "lantern-copy.txt"}, goal, []) == ""
    rename = {"item": "New Shortcut 15", "new_name": "Nebula Dust Ledger"}
    assert ungrounded("rename", rename, goal, ["New Shortcut 15"]).startswith("ungrounded")
    assert ungrounded("rename", rename, goal, ["New Shortcut 15"], own_items=True) == ""


def test_answer_shape_follows_the_latest_question():
    from grounder_planner.skills_session import answer_shape_problem
    goal = "Task: Who is ticket T-4834 assigned to? The user then said: And when was it opened?"
    assert answer_shape_problem(goal, "Nora Novak") and not answer_shape_problem(goal, "2026-11-03")
    assert not answer_shape_problem("Task: Who is ticket T-4834 assigned to?", "Nora Novak")
    assert answer_shape_problem("How many tickets are open?", "several") and not answer_shape_problem("How many?", "7")
