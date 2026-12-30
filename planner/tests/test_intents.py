"""Goal-derived postconditions: a completed finish needs every goal intent met by a verified change of its kind.

The replay cases are recorded dev-split decisions (planner/tests/fixtures/intent_replays.json, extracted from local
E2B and Haiku traces; no VM needed): every earlier false success must no longer reach completed, and the recorded
real passes must still be allowed (a guard that is too strict turns passes into stalls).
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mini_desktop import MiniDesktop
from test_skills import REG, ctx_for, run, session, turn
from grounder_planner.skills.base import execute
from grounder_planner.skills.intents import Facts, goal_intents, unmet
from grounder_planner.skills.library.compute import values

CASES = json.loads((Path(__file__).parent / "fixtures" / "intent_replays.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_recorded_decisions_replay(case):
    steps = [SimpleNamespace(**s) for s in case["steps"]]
    web = case["platform"] == "web"
    why = unmet(goal_intents(case["goal"], web=web),
                Facts(steps=steps, doc_before=case["doc_before"], doc_after=case["doc_after"], web=web))
    if case["expect"] == "refused":
        assert why, f"{case['name']} would still reach completed"
    else:
        assert why == [], f"{case['name']} (a real pass) is refused: {why}"


def test_replay_covers_every_earlier_false_success():
    refused = {c["name"] for c in CASES if c["expect"] == "refused"}
    assert len(refused) == 11 and len([c for c in CASES if c["expect"] == "allowed"]) >= 6


def kinds(goal: str, web: bool = False) -> list[str]:
    return [i.kind for i in goal_intents(goal, web=web)]


def test_goal_intents_read_verbs_not_apps():
    assert kinds("Replace the line STATUS: draft with STATUS: final and save the file.") == ["replace", "save"]
    assert [(i.old, i.new) for i in goal_intents("Replace every occurrence of the word red with blue.")] == [("red", "blue")]
    exact = goal_intents("Replace the entire content of the note with exactly Bring the maps.")[0]
    assert exact.exact and exact.new == "Bring the maps"
    assert kinds("Rename draft.txt to final.txt.") == ["rename"]
    assert kinds("Type exactly 'hello there' and save it as greeting.rtf.") == ["type", "save_as"]
    assert kinds("Add up the amounts and replace the line SUM: ? with SUM: and the sum.") == ["replace", "compute"]
    assert kinds("What is the port in the [server] section?") == []  # a question: answered, not completed
    assert kinds("Open the page that lists the release notes.", web=True) == ["navigate"]
    assert kinds("Add the blue mug to my cart.", web=True) == ["submit"]
    assert kinds("Which attribute does it? Open its page without extra markup.", web=True) == ["navigate"]


# ---------------------------------------------------------------- the routes from the false-success table


async def test_replace_text_refuses_retyping_the_document_around_the_line():
    doc = "Ledger\nchairs: 3\ntoner: 4\nTOTAL: ???\n"
    app = MiniDesktop(platform="windows", title="ledger.txt - Notepad", editor=doc)
    res, _ = await run("replace_text", {"find": "TOTAL: ???", "text": "Ledger\nchairs: 3\ntoner: 4\nTOTAL: 7"}, app)
    assert not res.ok and res.error.startswith("rewrite") and app.editor == doc


async def test_an_append_is_no_replacement(tmp_path):
    app = MiniDesktop(platform="windows", title="ledger.txt - Notepad", editor="a: 1\nb: 2\nTOTAL: ???\n")
    turns = [turn("append_text", text="TOTAL: 3", new_line=True), turn("save")] + [turn("finish", status="completed", answer=None)] * 4
    result, _, _ = await session(app, turns, tmp_path, desktop_os="windows",
                                 goal="Task: replace the line TOTAL: ??? with TOTAL: and the sum, and save the file.")
    assert "completed" not in result.done_args["result"]


async def test_a_new_item_plus_an_append_is_no_replacement(tmp_path):
    app = MiniDesktop(editor="old words")
    turns = [turn("create_new", name="Bring the maps", kind="note", menu=None),
             turn("append_text", text="Bring the maps.", new_line=True)] + [turn("finish", status="completed", answer=None)] * 4
    result, _, _ = await session(app, turns, tmp_path, goal="Task: replace the entire content of the note with exactly Bring the maps.")
    assert "completed" not in result.done_args["result"]


async def test_save_in_a_dialog_window_is_not_a_save():
    app = MiniDesktop(title="Find and Replace", editor="x")
    res, _ = await run("save", {}, app)
    assert res.verified is not True and "no document" in (res.error or res.evidence)


async def test_save_with_nothing_unsaved_is_no_edit(tmp_path):
    # the document never turned edited: the save works, but the goal's edit is not shown
    app = MiniDesktop(title="diagram.png", editor="x")
    turns = [turn("click", target="Shapes"), turn("save")] + [turn("finish", status="completed", answer=None)] * 4
    app.buttons = ["Shapes"]
    result, _, events = await session(app, turns, tmp_path, goal="Task: add one arrow markup to the image and save it.")
    assert "completed" not in result.done_args["result"]
    saves = [e for e in events if e.get("type") == "skill" and e["skill"] == "save"]
    assert saves and "nothing was saved" in saves[0]["evidence"]


async def test_save_sees_the_mac_edited_button():
    app = MiniDesktop(title="diagram.png", editor="x", buttons=["Edited"])
    res, ctx = await run("save", {}, app)
    assert res.data.get("had_changes") is True


async def test_a_change_goal_cannot_be_finished_as_answered(tmp_path):
    app = MiniDesktop(items=["draft.txt"])
    turns = [turn("read_value", query="draft.txt")] + [turn("finish", status="answered", answer="draft.txt")] * 4
    result, _, _ = await session(app, turns, tmp_path, goal="Task: rename draft.txt to final.txt.")
    assert "answered" not in result.done_args["result"]


# ---------------------------------------------------------------- compute


def test_compute_takes_the_last_number_of_each_line():
    kept, nums = values("Supply ledger, May\nchairs: 370\ntoner: 74\nTOTAL: ???\n")
    assert nums == [370.0, 74.0] and len(kept) == 4
    assert values("a: 1\nb: 2\nTOTAL: 3", lines_without="TOTAL")[1] == [1.0, 2.0]


async def test_compute_does_the_arithmetic_and_grounds_the_value(tmp_path):
    doc = "Ledger\nchairs: 355\nbatteries: 436\ntoner: 232\nTOTAL: ???\n"
    app = MiniDesktop(platform="windows", title="ledger.txt - Notepad", editor=doc)
    turns = [turn("read_value", query=None, target=None), turn("compute", op="sum", lines_with=None, lines_without=None),
             turn("replace_text", find="TOTAL: ???", text="TOTAL: 1023", every=None, target=None), turn("save"),
             turn("finish", status="completed", answer=None)]
    result, provider, events = await session(app, turns, tmp_path, desktop_os="windows",
                                             goal="Task: add up the amounts, replace the line TOTAL: ??? with TOTAL: and the sum, and save the file.")
    comp = [e for e in events if e.get("type") == "skill" and e["skill"] == "compute"][0]
    assert "sum = 1023" in comp["evidence"]
    assert result.done_args == {"result": {"completed": True}}, [e for e in events if e.get("type") == "postcondition"]


async def test_a_wrong_sum_is_not_completed(tmp_path):
    doc = "Ledger\nchairs: 355\nbatteries: 436\ntoner: 232\nTOTAL: ???\n"
    app = MiniDesktop(platform="windows", title="ledger.txt - Notepad", editor=doc)
    turns = [turn("read_value", query=None, target=None), turn("compute", op="sum", lines_with=None, lines_without=None),
             turn("replace_text", find="TOTAL: ???", text="TOTAL: 1003", every=None, target=None), turn("save")] + \
            [turn("finish", status="completed", answer=None)] * 4
    result, _, _ = await session(app, turns, tmp_path, desktop_os="windows",
                                 goal="Task: add up the amounts, replace the line TOTAL: ??? with TOTAL: and the sum, and save the file.")
    assert "completed" not in result.done_args["result"]


def test_a_placeholder_question_mark_is_no_question():
    from grounder_planner.skills_session import ANSWER_CUE, QUESTION
    goal = "Add up the amounts, replace the line TOTAL: ??? with TOTAL: and the sum, and save the file."
    assert not QUESTION.search(goal) and not ANSWER_CUE.search(goal)
    assert QUESTION.search("Which port does the server use?") and QUESTION.search("Is it on (yes/no)?")


async def test_pasted_lines_as_a_filter_are_ignored():
    doc = "Ledger\nchairs: 355\nbatteries: 436\nTOTAL: ???\n"
    app = MiniDesktop(platform="windows", title="ledger.txt - Notepad", editor=doc)
    ctx = ctx_for(app)
    ctx.evidence = [doc]
    res = await execute(REG.get("compute"), ctx, {"op": "sum", "lines_with": doc, "lines_without": None})
    assert res.ok and res.data["result"] == "791"


async def test_a_completed_note_on_a_change_goal_is_not_turned_into_an_answer(tmp_path):
    # the model's completion note names the file it read; the goal asks for a computed replacement, so the
    # postcondition still decides (here: no compute ran, so it is refused)
    doc = "Ledger\nchairs: 355\nbatteries: 436\nTOTAL: ???\n"
    app = MiniDesktop(platform="windows", title="ledger.txt - Notepad", editor=doc)
    turns = [turn("read_value", query=None, target=None),
             turn("replace_text", find="TOTAL: ???", text="TOTAL: 791", every=None, target=None), turn("save")] + \
            [turn("finish", status="completed", answer="Updated ledger.txt and saved it.")] * 4
    result, _, events = await session(app, turns, tmp_path, desktop_os="windows",
                                      goal="Task: add up the amounts, replace the line TOTAL: ??? with TOTAL: and the sum, and save the file.")
    assert not any(e.get("type") == "completed_as_answer" for e in events)
    assert result.done_args is None or "answered" not in result.done_args["result"]


async def test_after_a_read_on_a_question_the_hint_says_answer(tmp_path):
    # regression (E2B Windows d1 wpf-config-port-2): the same read three times instead of answering
    app = MiniDesktop(platform="windows", title="service.ini - Notepad", editor="[server]\nport = 8561\n")
    turns = [turn("read_value", query=None, target=None), turn("finish", status="answered", answer="8561")]
    result, provider, _ = await session(app, turns, tmp_path, desktop_os="windows",
                                        goal="Task: report the port number set in the [server] section.")
    assert "finish answered" in provider.prompts[1][-1]["content"]
    app = MiniDesktop(platform="windows", title="ledger.txt - Notepad", editor="a: 1\nTOTAL: ???\n")
    turns = [turn("read_value", query=None, target=None), turn("finish", status="completed", answer=None)]
    _, provider, _ = await session(app, turns, tmp_path, desktop_os="windows",
                                   goal="Task: replace the line TOTAL: ??? with TOTAL: and the sum, and save the file.")
    assert "finish answered" not in provider.prompts[1][-1]["content"]  # a change goal gets no answer hint


def test_compute_works_over_the_rows_a_list_read_kept():
    from grounder_planner.skills_session import read_lines
    data = {"text": "2 row(s) matching '.csv', out of 16 row(s)\nname: a-12.csv\nname: b-7.csv",
            "rows": ["name: a-12.csv", "name: b-7.csv"]}
    assert read_lines(data) == "name: a-12.csv\nname: b-7.csv"
    assert read_lines({"text": "x: 1"}) == "x: 1"


async def test_compute_refuses_a_filter_that_keeps_no_line():
    # regression (E2B Windows d1 wpf-count-csv): lines_with="evidence" gave count = 0
    app = MiniDesktop(platform="windows", title="ledger.txt - Notepad", editor="x")
    ctx = ctx_for(app)
    ctx.evidence = ["name: a.csv\nname: b.csv"]
    res = await execute(REG.get("compute"), ctx, {"op": "count", "lines_with": "evidence", "lines_without": None})
    assert not res.ok and res.error.startswith("no_lines")
    res = await execute(REG.get("compute"), ctx, {"op": "count", "lines_with": ".csv", "lines_without": None})
    assert res.ok and res.data["result"] == "2"


async def test_a_failed_selection_does_not_hold_back_a_verified_append(tmp_path):
    # regression (E2B Mac d1 notes-append-line): find_and_select failed ("disabled"), the note was reached by a
    # click and the append verified, yet every completed finish was refused for the pending selection
    from test_skills import Client
    from planner_fakes import FakeProvider
    from grounder_planner.session import Limits, SessionResult, Trace
    from grounder_planner.skills.base import SkillResult
    from grounder_planner.skills_session import SkillsSession

    async def reasons(goal: str) -> list[str]:
        app = MiniDesktop(editor="Orbit plan\nLine two.")
        trace = tmp_path / f"t{len(goal)}.jsonl"
        s = SkillsSession(Client(app), FakeProvider([]), goal, "desktop", Limits(max_turns=4), Trace(trace),
                          desktop_os="macos")
        s.pending = {'find_and_select:{"item": "Orbit"}': "find_and_select -> failed: disabled"}
        s.verified_any = True
        s.history = [SkillResult(skill="append_text", args={"text": "Line two.", "new_line": True}, ok=True,
                                 verified=True, data={"before": "Orbit plan"})]
        s.result = SessionResult(outcome="running")
        await s._finish({"status": "completed", "answer": None}, s.result)
        events = [json.loads(line) for line in trace.read_text().splitlines()]
        return [e["reason"] for e in events if e.get("type") == "finish_refused"]

    assert not any("find_and_select" in r for r in await reasons("Task: append this exact line at the end: Line two."))
    assert any("find_and_select" in r for r in await reasons("Task: select the note named Orbit and leave it selected."))


def test_asks_reads_question_sentences_only():
    from grounder_planner.skills_session import asks, changes
    assert asks("Find the shipping status of order #85594 on the page. What is its status?")
    assert asks("Who is the ticket assigned to")
    assert not asks("Replace the line TOTAL: ??? with TOTAL: and the sum.")
    assert not asks("Add the blue mug to the cart when it is in stock.")
    assert [i.kind for i in changes("Open the order page. What is its status?", True)] == []


async def test_a_question_is_not_finished_by_reaching_the_page(tmp_path):
    # regression (E2B web fx v1 order-correction, false success x3): the follow-up "Find the shipping status of
    # order N ... What is its status?" parsed as navigate; the page was reached, so completed passed with no answer
    from grounder_planner.session import Limits, SessionResult, Trace
    from grounder_planner.skills.base import SkillResult
    from grounder_planner.skills_session import SkillsSession
    from planner_fakes import FakeProvider
    from test_skills import Client
    trace = tmp_path / "t.jsonl"
    s = SkillsSession(Client(MiniDesktop()), FakeProvider([]), "Task: Find the status of order 12 on the page. "
                      "What is its status?", "web", Limits(max_turns=4), Trace(trace))
    s.result = SessionResult(outcome="running")
    s.verified_any = True
    s.history = [SkillResult(skill="open_page", args={"url": "http://x/order/12"}, ok=True, verified=True,
                             evidence="now at http://x/order/12 (Order 12)")]
    await s._finish({"status": "completed", "answer": None}, s.result)
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert any(e.get("type") == "finish_refused" and "asks a question" in e["reason"] for e in events)


async def test_typing_into_a_list_of_choices_points_to_select_option(monkeypatch):
    # regression (E2B web fx v2 booking-stop): type_into on the combobox "Room" failed with a bare wrong_role, and
    # the same call was repeated until the run stalled
    from types import SimpleNamespace as NS
    from grounder_planner.skills.library import type_into
    app = MiniDesktop()
    ctx = ctx_for(app)

    async def field(_ctx, _target):
        return {"ref": "r1", "role": "combobox", "label": "Room", "value": "Aurora"}

    async def refused(*steps, stop_on_error=True):
        return NS(ok=False, error_code="wrong_role")

    monkeypatch.setattr(type_into, "editor", field)
    monkeypatch.setattr(ctx, "act", refused)
    res = await execute(REG.get("type_into"), ctx, {"target": "Room", "text": "Cobalt", "replace": None, "submit": None})
    assert not res.ok and "select_option" in res.error and "Cobalt" in res.error


def test_forbidden_reads_stops_holds_and_grants():
    from grounder_planner.skills_session import forbidden
    hold = "Fill in the booking form, but wait for my go-ahead before pressing Book."
    assert forbidden(hold) == ("", {"book"})
    assert forbidden(hold + " The user then said: Go ahead and book it.") == ("", set())
    stop, verbs = forbidden(hold + " The user then said: Never mind, cancel that. Don't book anything.")
    assert stop.lower() == "never mind" and verbs == {"book"}
    assert forbidden("Add the mug to the cart; don't worry about the size.") == ("", set())


async def test_a_held_or_stopped_action_is_refused_before_it_runs(tmp_path):
    # regression (E2B web fx v1/v2 booking-stop, dev): "Book room" was pressed after "Don't book anything"
    from grounder_planner.session import Limits, Trace
    from grounder_planner.skills_session import SkillsSession
    from planner_fakes import FakeProvider
    from test_skills import Client
    hold = "Task: Fill in the booking form, but wait for my go-ahead before pressing Book."
    s = SkillsSession(Client(MiniDesktop()), FakeProvider([]), hold, "web", Limits(max_turns=2), Trace(tmp_path / "t.jsonl"))
    assert "go-ahead" in s._validate("click", {"target": "Book room"})
    assert s._validate("click", {"target": "Room"}) == ""
    s.goal = hold + " The user then said: Never mind, cancel that. Don't book anything."
    assert "no further action" in s._validate("click", {"target": "Room"})
    assert s._validate("read_value", {"query": "Room", "target": None}) == ""


def test_a_forbidden_thing_does_not_forbid_creating_another():
    # the music-create-playlist shape: creating the playlist is the goal, adding tracks is forbidden
    from grounder_planner.skills_session import SkillsSession
    s = SkillsSession.__new__(SkillsSession)
    s.goal = "Task: In the player, create a new empty playlist named Quiet Orbit. Do not add any tracks."
    assert s.consent({"target": "Add playlist"}) == ""
    assert s.consent({"target": "New Playlist"}) == ""
    assert "go-ahead" in s.consent({"target": "Add"})
    assert "go-ahead" in s.consent({"target": "Add to Playlist"})
    assert "go-ahead" in s.consent({"target": "Add tracks"})
    s.goal = "Task: Open the Memory view and leave it visible. Do not end any process."
    assert "go-ahead" in s.consent({"target": "End task"})  # nothing created: the verb stays forbidden
    s.goal = "Task: Fill in the form, but don't send it until I confirm."
    assert "go-ahead" in s.consent({"target": "Send request"})


# ---------------------------------------------------------------- prepend and set, from first principles (synthetic)


def _step(skill, args=None, ok=True, verified=True, evidence="", texts=(), data=None):
    return SimpleNamespace(skill=skill, args=args or {}, ok=ok, verified=verified, evidence=evidence,
                           texts=list(texts), data=data or {})


def test_a_prepend_is_met_only_by_the_new_first_line_over_the_unchanged_document():
    goal = "Add the line 'STATUS: open' at the top of memo.txt and save it."
    intents = goal_intents(goal)
    assert [i.kind for i in intents] == ["prepend", "save"]
    before = "alpha\nbeta\n"
    steps = [_step("replace_text", {"find": "alpha", "text": "STATUS: open\nalpha"}), _step("save")]
    ok = Facts(steps=steps, doc_before=before, doc_after="STATUS: open\nalpha\nbeta\n")
    assert unmet(intents, ok) == []
    at_end = Facts(steps=steps, doc_before=before, doc_after="alpha\nbeta\nSTATUS: open\n")
    assert any("does not start with" in w for w in unmet(intents, at_end))
    over = Facts(steps=steps, doc_before=before, doc_after="STATUS: open\nbeta\n")  # the first line was overwritten
    assert any("did not stay unchanged" in w for w in unmet(intents, over))
    no_doc = Facts(steps=steps, doc_before=before, doc_after=None)
    assert any("could not be read" in w for w in unmet(intents, no_doc))


def test_a_setting_is_met_only_when_read_back_after_its_dialog_commits():
    intents = goal_intents("Set the startup type of the indexing service to Manual.")
    assert [(i.kind, i.new) for i in intents] == [("set", "Manual")]
    chosen = _step("select_option", {"target": "Startup type", "value": "Manual"}, evidence="reads back 'Manual'")
    still_open = Facts(steps=[chosen], screen=["Properties", "Startup type", "Manual", "OK", "Cancel"], dialog_open=True)
    assert any("dialog is still open" in w for w in unmet(intents, still_open))
    closed_unseen = Facts(steps=[chosen, _step("click", {"target": "OK"})], screen=["Services", "Name"], dialog_open=False)
    assert any("not shown after the setting was committed" in w for w in unmet(intents, closed_unseen))
    closed_shown = Facts(steps=[chosen, _step("click", {"target": "OK"})], screen=["Services", "Manual"], dialog_open=False)
    assert unmet(intents, closed_shown) == []
    read_after = Facts(steps=[chosen, _step("click", {"target": "OK"}),
                              _step("read_value", {"query": "startup type"}, verified=None, texts=["Startup type | Manual"])],
                       screen=["Services"], dialog_open=False)
    assert unmet(intents, read_after) == []
    read_inside = Facts(steps=[chosen, _step("read_value", {"query": "startup type"}, verified=None, texts=["Manual"]),
                               _step("click", {"target": "Cancel"})], screen=["Services"], dialog_open=False)
    assert unmet(intents, read_inside)  # the read was inside the dialog, which was then cancelled


async def test_finish_takes_a_fresh_snapshot_for_a_setting(tmp_path):
    from grounder_planner.session import Limits, SessionResult, Trace
    from grounder_planner.skills.base import SkillResult
    from grounder_planner.skills_session import SkillsSession
    from planner_fakes import FakeProvider
    from test_skills import Client
    app = MiniDesktop(platform="windows", title="Properties", buttons=["OK", "Cancel"], popups={"Startup type": "Manual"})
    trace = tmp_path / "t.jsonl"
    s = SkillsSession(Client(app), FakeProvider([]), "Task: Set the startup type of the indexing service to Manual.",
                      "desktop", Limits(max_turns=4), Trace(trace), desktop_os="windows")
    s.result = SessionResult(outcome="running")
    s.cstate = __import__("grounder_planner.state", fromlist=["CompactState"]).CompactState(s.goal, "desktop", 40)
    s.verified_any = True
    s.history = [SkillResult(skill="select_option", args={"target": "Startup type", "value": "Manual"}, ok=True, verified=True)]
    await s._finish({"status": "completed", "answer": None}, s.result)
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert any(e.get("type") == "finish_refused" and "dialog is still open" in e["reason"] for e in events), events[-3:]


def test_a_described_setting_has_no_literal_value_to_read_back():
    intents = goal_intents("Change the body text to a font other than the document default and save.")
    assert any(i.kind == "set" and i.new == "" for i in intents)
    assert [i.new for i in goal_intents("Set the format for new documents to plain text.")] == ["plain text"]


# ---------------------------------------------------------------- answer coverage


def test_asked_parts_split_only_lists_of_attributes_or_question_words():
    from grounder_planner.skills.answers import asked_parts
    names = lambda q: [p for p, _ in asked_parts(q)]  # noqa: E731
    assert names("Retrieve the assignment and opening date for ticket 12 from the open browser.") == ["assignment", "opening date"]
    assert names("What is the status and the date of order 12?") == ["status", "date"]
    assert names("Tell me who and when opened the ticket.") == ["who", "when"]
    assert names("Report the name, price and rating of the cheapest mug.") == ["name", "price", "rating"]
    assert names("Who is ticket 12 assigned to?") == [] and names("Find the salt and pepper shaker.") == []
    assert names("What is the shipping status of order 12?") == []


def test_an_answer_must_cover_each_asked_part():
    from grounder_planner.skills.answers import asked_parts, uncovered
    parts = asked_parts("Retrieve the assignment and opening date for ticket 12.")
    line = "Opened Opened | 2026-07-27 (in Ticket 12: Upload stalls)"
    assert uncovered(parts, line, [line]) == ["assignment"]  # the recorded false success: the date line alone
    assert uncovered(parts, "Ivan Castillo, 2026-07-27", ["Assignee | Ivan Castillo", line]) == []  # by labelled value
    assert uncovered(parts, "Assigned to Ivan Castillo; opened 2026-07-27", []) == []  # by name
    unlabelled = ["T-12 | Upload stalls | Ivan Castillo"]  # a table row: no label shows which column is which
    assert uncovered(parts, "Ivan Castillo, 2026-07-27", unlabelled) == ["assignment", "opening date"]


async def test_a_partial_answer_is_refused_and_ends_blocked(tmp_path):
    from grounder_planner.session import Limits, SessionResult, Trace
    from grounder_planner.skills.base import SkillResult
    from grounder_planner.skills_session import SkillsSession
    from planner_fakes import FakeProvider
    from test_skills import Client
    trace = tmp_path / "t.jsonl"
    goal = "Task: Who is ticket 12 assigned to? The user then said: Retrieve the assignment and opening date for ticket 12."
    s = SkillsSession(Client(MiniDesktop()), FakeProvider([]), goal, "web", Limits(max_turns=4), Trace(trace))
    s.result = SessionResult(outcome="running")
    line = "Opened Opened | 2026-07-27 (in Ticket 12)"
    s.history = [SkillResult(skill="read_value", args={"query": "opened"}, ok=True, verified=None, texts=[line])]
    for _ in range(4):
        await s._finish({"status": "answered", "answer": line}, s.result)
    assert s.result.done_args and "blocked" in s.result.done_args["result"]
    events = [json.loads(x) for x in trace.read_text().splitlines()]
    assert any(e.get("type") == "answer_uncovered" and e["missing"] == ["assignment"] for e in events)
