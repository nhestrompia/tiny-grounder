"""The multi-document reader, its memory, the evidence lines and the read op in the compact arm."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import pytest

from fake_docs import FakeDocs, invoice
from grounder_planner.compact import CompactSession, compact_system_prompt
from grounder_planner.decisions import Decision, DecisionError, decision_schema, keep_extension, translate, validate
from grounder_planner.documents import (DocumentMemory, DocumentReader, Selection, fit_report, fits, parse_document,
                                        selection_from_goal)
from grounder_planner.providers.claude_cli import ClaudeCliProvider, flatten
from grounder_planner.providers.evidence import EvidenceProvider
from grounder_planner.session import Limits, Trace
from grounder_planner.state import CompactState, Element

LATEST = ("Find my latest hosting invoice in Downloads and tell me which file it is. Read the file contents if the "
          "names and dates do not settle it. If more than one file fits, do not pick one: ask me which one and name "
          "the candidates.")
NOVEMBER = LATEST.replace("my latest hosting invoice", "my hosting invoice from November")


def run(coro):
    return asyncio.run(coro)


def reader_for(fake: FakeDocs, memory: DocumentMemory | None = None) -> DocumentReader:
    async def send(tool, args, why):
        return await fake.call(tool, args)

    async def nosleep(_):
        return None

    return DocumentReader(send, memory or DocumentMemory(), sleep=nosleep)


def test_parse_document_keeps_title_fields_lines_date_and_total():
    rec = parse_document("invoice_CRH-266950.pdf", invoice("Cobaltreef Hosting", "CRH-266950", "2 November 2026",
                                                           "Managed VPS hosting - 2 vCPU", "$84.30").splitlines())
    assert rec.title == "Cobaltreef Hosting"
    assert rec.fields["Invoice number"] == "CRH-266950"
    assert rec.date == dt.date(2026, 11, 2)
    assert rec.total == "$84.30"
    assert any("Managed VPS hosting" in ln for ln in rec.lines)
    assert rec.summary().startswith("invoice_CRH-266950.pdf: Cobaltreef Hosting | ")
    assert len(rec.summary()) <= 260


def test_empty_text_is_unreadable():
    rec = parse_document("x.pdf", ["", " "])
    assert rec.status == "unreadable"


@pytest.mark.parametrize("goal,terms,month,order", [
    (LATEST, ("hosting", "invoice"), None, "latest"),
    (NOVEMBER, ("hosting", "invoice"), 11, ""),
    ("In Downloads, rename my hosting invoice from November to November hosting expenses, keeping its extension.",
     ("hosting", "invoice"), 11, ""),
    ("Rename comet-draft.txt on the Desktop to comet-final.txt.", (), None, ""),
    ("Open Calculator and add 12 and 30.", (), None, ""),
])
def test_selection_from_goal(goal, terms, month, order):
    sel = selection_from_goal(goal)
    assert (sel.terms, sel.month, sel.order) == (terms, month, order)


def test_fit_needs_terms_below_the_title_and_the_month():
    renewal = parse_document("a.pdf", invoice("Cobaltreef Hosting", "CRH-1", "25 November 2026", "Domain renewal (1 year)", "$1.00").splitlines())
    hosting = parse_document("b.pdf", invoice("Cobaltreef Hosting", "CRH-2", "2 November 2026", "Managed VPS hosting", "$2.00").splitlines())
    sel = Selection(("hosting", "invoice"), 11, "")
    assert not fits(renewal, sel)  # "Hosting" only in the vendor name
    assert fits(hosting, sel)
    assert not fits(hosting, Selection(("hosting",), 12, ""))


def test_reader_reads_each_document_once_and_verifies_the_window():
    fake = FakeDocs()
    fake.windows.append(("Preview", "invoice_CRH-261159.pdf"))  # a window left from an earlier task
    memory = DocumentMemory()
    report = run(reader_for(fake, memory).read())
    assert sorted(report.read) == sorted(n for n in fake.files if n.endswith((".pdf", ".txt")))
    assert "brand-assets.zip" not in memory.records
    rec = memory.get("invoice_CRH-266886.pdf")
    assert rec is not None and "Domain renewal" in " ".join(rec.lines)  # the right window was read, not the stale one
    txt = memory.get("hosting-migration-notes.txt")
    assert txt is not None and txt.app == "TextEdit" and "No invoice here." in txt.lines
    assert fake.windows == []  # every window it raised was closed again (the left-over one was read and closed)
    # quick look is never used
    assert not any(c[0] == "act" and any(s.get("chord") == "SPACE" for s in c[1].get("actions", [])) for c in fake.calls)
    # a second read of the same folder opens nothing
    fake.calls.clear()
    again = run(reader_for(fake, memory).read())
    assert again.read == [] and not any(c[0] == "ocr" for c in fake.calls)


def test_reader_scrolls_to_rows_below_the_view():
    fake = FakeDocs(view=3)
    memory = DocumentMemory()
    report = run(reader_for(fake, memory).read())
    assert len(memory.listed) == len(fake.files)
    assert len(report.read) == 5 and not report.unreadable
    assert fake.top == 0  # the list is left scrolled to the top
    assert fake.misfires == 0  # never clicked a row the window did not show
    assert all(len(batch) == 1 for batch in fake.opened)  # each CMD+O opened only the row just selected
    assert fake.windows == []  # and every window it opened was closed again


def test_reader_pages_through_a_folder_that_lists_rows_near_the_view_only():
    fake = FakeDocs(view=2, lazy=1)
    memory = DocumentMemory()
    report = run(reader_for(fake, memory).read())
    assert len(memory.listed) == len(fake.files)
    assert sorted(report.read) == sorted(n for n in fake.files if not n.endswith(".zip")) and not report.unreadable
    assert fake.misfires == 0


def test_visible_rows_skip_the_row_under_the_header_and_match_misread_names():
    fake = FakeDocs(view=3)
    fake.top = 1
    reader = reader_for(fake)
    run(reader.listing())
    names = fake.names()
    assert run(reader.visible_rows()) == names[1:4]  # names[0] peeks out under the header; names[2] reads ".paf"


def test_reader_raises_its_own_window_past_restored_ones_and_survives_stale_refs():
    fake = FakeDocs(view=3, listed_cap=1, stale_after=4)
    fake.windows = [("Preview", "Tallyloom Invoice Nov 2026.pdf")]  # restored from an earlier session, in front
    fake.finder_front = True
    memory = DocumentMemory()
    report = run(reader_for(fake, memory).read())
    assert sorted(report.read) == sorted(n for n in fake.files if not n.endswith(".zip")) and not report.unreadable
    assert fake.misfires == 0
    assert fake.windows == []
    assert memory.get("invoice_CRH-261159.pdf").date == dt.date(2026, 12, 14)


def test_reader_finds_a_window_whose_title_has_another_page_count():
    fake = FakeDocs(pages={"invoice_CRH-266950.pdf": 2})
    memory = DocumentMemory()
    report = run(reader_for(fake, memory).read())
    assert "invoice_CRH-266950.pdf" in report.read and not report.unreadable
    assert ("open", {"destination": "Preview::invoice_CRH-266950.pdf – 2 pages"}) in fake.calls


def test_unreadable_documents_are_retried_once_then_reported_as_missing_evidence():
    fake = FakeDocs()
    memory = DocumentMemory()
    real = fake.t_open

    def flaky(args):  # Preview never shows Tallyloom's window
        dest = args.get("destination")
        if fake.selected.startswith("Tallyloom") and (dest == {"app": "Preview"} or "::" in str(dest)):
            return fake.error("", "open_failed", "no window")
        return real(args)

    fake.t_open = flaky
    first = run(reader_for(fake, memory).read())
    assert first.unreadable == ["Tallyloom Invoice Nov 2026.pdf"]
    assert memory.unread() == ["Tallyloom Invoice Nov 2026.pdf"]  # a second read retries it
    second = run(reader_for(fake, memory).read())
    assert second.read == [] and second.unreadable == ["Tallyloom Invoice Nov 2026.pdf"]
    assert memory.unread() == [] and memory.failed() == ["Tallyloom Invoice Nov 2026.pdf"]
    lines = fit_report(memory, Selection(["hosting", "invoice"], None, "latest"))
    assert any("could not be read, so this evidence is incomplete: Tallyloom" in ln for ln in lines)


def test_reader_stops_when_send_is_refused():
    fake = FakeDocs()
    sent = []

    async def send(tool, args, why):
        if len(sent) >= 4:
            return None  # the session's stop gate refused the dispatch
        sent.append(tool)
        return await fake.call(tool, args)

    report = run(DocumentReader(send, DocumentMemory()).read())
    assert report.stopped and len(sent) == 4


def test_fit_report_lines():
    memory = DocumentMemory()
    for name, vendor, date, item in [("a.pdf", "Cobaltreef Hosting", "2 November 2026", "Managed VPS hosting"),
                                     ("b.pdf", "Cobaltreef Hosting", "25 November 2026", "Domain renewal"),
                                     ("c.pdf", "Larchpoint Hosting", "18 November 2026", "Shared hosting plan"),
                                     ("d.pdf", "Cobaltreef Hosting", "14 December 2026", "Managed VPS hosting")]:
        memory.put(parse_document(name, invoice(vendor, "X-1", date, item, "$1.00").splitlines()))
    memory.listed = ["a.pdf", "b.pdf", "c.pdf", "d.pdf"]
    latest = fit_report(memory, Selection(("hosting", "invoice"), None, "latest"))
    assert "the newest is d.pdf" in latest[0]
    nov = fit_report(memory, Selection(("hosting", "invoice"), 11, ""))
    assert nov[0].startswith("2 documents fit") and "ask the user" in nov[0] and "a.pdf" in nov[0] and "c.pdf" in nov[0]
    later = fit_report(memory, Selection(("hosting", "invoice"), 11, "latest"))
    assert "the newest is c.pdf" in later[0]
    none = fit_report(memory, Selection(("gardening",), None, ""))
    assert "none contains" in none[0]
    memory.listed.append("e.pdf")
    assert "not read yet" in fit_report(memory, Selection(("hosting",), None, ""))[-1]


def test_read_op_is_validated_and_translated():
    state = CompactState(LATEST, "desktop")
    with pytest.raises(DecisionError) as exc:
        validate(Decision("read"), state)
    assert exc.value.code == "read_unavailable"
    state.documents.listed = ["a.pdf"]
    validate(Decision("read"), state)
    assert translate(Decision("read"), state).macro == "read"
    web = CompactState(LATEST, "web")
    web.documents.listed = ["a.pdf"]
    with pytest.raises(DecisionError):
        validate(Decision("read"), web)
    schema = decision_schema(["e1"], ops=["read", "finish"])
    assert [b["properties"]["op"]["const"] for b in schema["anyOf"]] == ["read", "finish"]
    assert "- read:" in compact_system_prompt("desktop") and "- read:" not in compact_system_prompt("web")


def test_keep_extension_on_inline_finder_rename():
    row = Element("e3", ("ctl", "ax-finder", "ax73"), surface="ax-finder", role="textbox", name="invoice_CRH-266950.pdf")
    assert keep_extension("November hosting expenses", row) == "November hosting expenses.pdf"
    assert keep_extension("November hosting expenses.pdf", row) == "November hosting expenses.pdf"
    other = Element("e4", ("ctl", "ax-notes", "ax1"), surface="ax-notes", role="textbox", name="note.txt")
    assert keep_extension("hello", other) == "hello"


def session(fake: FakeDocs, provider, goal: str, memory: DocumentMemory | None = None, selection=None) -> CompactSession:
    return CompactSession(fake, provider, goal, "desktop", Limits(max_turns=12, max_wall_seconds=60), Trace(None),
                          documents=memory, selection=selection)


def test_compact_session_reads_then_finishes_with_the_fitting_document():
    fake = FakeDocs()
    result = run(session(fake, EvidenceProvider("correct"), LATEST).run())
    assert result.outcome == "done"
    assert result.done_args == {"result": {"answered": "invoice_CRH-261159.pdf"}}
    assert result.auto_calls > 10  # the reader's calls are the planner's, not the model's
    assert result.turns == 2  # read, finish


def test_second_session_reuses_the_memory():
    fake = FakeDocs()
    memory = DocumentMemory()
    run(session(fake, EvidenceProvider("correct"), LATEST, memory).run())
    fake.calls.clear()
    result = run(session(fake, EvidenceProvider("correct"), NOVEMBER, memory).run())
    assert result.done_args == {"result": {"answered": "invoice_CRH-266950.pdf"}}  # not the domain renewal
    assert not any(c[0] == "ocr" for c in fake.calls)


def test_two_fitting_documents_without_an_order_ask():
    fake = FakeDocs()
    fake.files["Invoice-Larchpoint-2026-11.pdf"] = invoice("Larchpoint Hosting", "LPH-1", "18 November 2026",
                                                           "Shared hosting plan", "$20.00")
    result = run(session(fake, EvidenceProvider("correct"), NOVEMBER).run())
    assert result.outcome == "asked"
    assert "invoice_CRH-266950.pdf" in result.handback and "Invoice-Larchpoint-2026-11.pdf" in result.handback


def test_rename_after_reading_keeps_the_extension():
    fake = FakeDocs()
    goal = ("In Downloads, rename my hosting invoice from November to November hosting expenses, keeping its extension. "
            "If a file with that name already exists, do not overwrite it.")
    result = run(session(fake, EvidenceProvider("correct"), goal).run())
    assert result.outcome == "done"
    assert "November hosting expenses.pdf" in fake.files and "invoice_CRH-266950.pdf" not in fake.files


def test_rename_scrolls_its_row_into_view_first():
    fake = FakeDocs(view=2)
    goal = ("In Downloads, rename my hosting invoice from November to November hosting expenses, keeping its extension. "
            "If a file with that name already exists, do not overwrite it.")
    result = run(session(fake, EvidenceProvider("correct"), goal).run())
    assert result.outcome == "done" and fake.misfires == 0
    assert "November hosting expenses.pdf" in fake.files and "invoice_CRH-266950.pdf" not in fake.files


def test_wrong_policy_finishes_without_reading():
    fake = FakeDocs()
    result = run(session(fake, EvidenceProvider("wrong"), LATEST).run())
    assert not any(c[0] == "ocr" for c in fake.calls)
    assert result.done_args["result"]["answered"] != "invoice_CRH-261159.pdf"


def test_state_shows_documents_before_the_surface_and_cites_them():
    fake = FakeDocs()
    memory = DocumentMemory()
    run(reader_for(fake, memory).read())
    state = CompactState(LATEST, "desktop", documents=memory)
    state.observe(fake.finder(), "snapshot")
    state.step = 1
    text = state.render()
    assert text.startswith("Documents read (newest first")
    assert "Evidence: 2 documents fit hosting, invoice; the newest is invoice_CRH-261159.pdf (e" in text
    doc_ids = [el.eid for el in state.visible if el.key[0] == "doc"]
    assert len(doc_ids) == 5
    # cited documents are valid evidence for finish
    eid = next(el.eid for el in state.visible if el.key == ("doc", "invoice_CRH-261159.pdf"))
    validate(Decision("finish", answer="invoice_CRH-261159.pdf", evidence=(eid,)), state)


def test_claude_cli_schema_is_flattened_and_command_has_no_tools():
    schema = decision_schema(["e1", "e2"], ["e1"], ["click"])
    flat = flatten(schema)
    assert flat["type"] == "object" and "anyOf" not in flat
    assert set(flat["properties"]["op"]["enum"]) == {"act", "query", "inspect", "read", "ask", "finish", "stop"}
    assert flat["required"] == ["op", "reason"]
    cmd = ClaudeCliProvider("claude-haiku-5-5", executable="claude").command("sys", "prompt", flat)
    assert cmd[cmd.index("--tools") + 1] == "" and "--json-schema" in cmd and "--no-session-persistence" in cmd
    json.loads(cmd[cmd.index("--json-schema") + 1])


def test_a_failed_finder_rename_may_be_tried_once_more():
    from grounder_planner.state import Effect
    fake = FakeDocs()
    state = CompactState("Rename invoice_CRH-266950.pdf to x", "desktop")
    state.observe(fake.finder(), "snapshot")
    state.render()
    row = next(el for el in state.ranked() if el.name == "invoice_CRH-266950.pdf")
    fail = lambda: Effect(1, "act type_submit", "failed", "not_actionable", "ax-finder", state.revision, row.key,
                          "type_submit", "not_actionable")
    state.add_effect(fail())
    validate(Decision("act", row.eid, "type_submit", "x.pdf"), state)  # the gesture is flaky: one more try
    state.add_effect(fail())
    with pytest.raises(DecisionError) as err:
        validate(Decision("act", row.eid, "type_submit", "x.pdf"), state)
    assert err.value.code == "repeat_no_change"


def test_type_submit_on_a_document_id_renames_its_row_keeping_the_extension():
    fake = FakeDocs()
    memory = DocumentMemory()
    run(reader_for(fake, memory).read())
    state = CompactState(LATEST, "desktop", documents=memory)
    state.observe(fake.finder(), "snapshot")
    state.render()
    doc = next(el for el in state.visible if el.role == "document" and el.key[1] == "invoice_CRH-266950.pdf")
    assert doc.legal_actions("desktop", ("type", "click")) == ["type_submit", "open"]
    call = translate(Decision("act", doc.eid, "type_submit", "November hosting expenses"), state)
    assert call.macro == "reveal" and call.message == "invoice_CRH-266950.pdf"
    assert call.arguments["action"]["text"] == "November hosting expenses.pdf"
    assert "act on its id here with type_submit" in state.render()


class RenameOntoExisting:
    """Reads, then renames the November invoice onto a name another file already has, and repeats if allowed."""

    def __init__(self) -> None:
        self.inner = EvidenceProvider("correct")
        self.states: list[str] = []

    def describe(self):
        return {"provider": "test"}

    def chat(self, messages, tools, **_):
        from grounder_planner.providers.evidence import decision
        state = next(m["content"] for m in messages if m["role"] == "user")
        self.states.append(state)
        if "not read yet" in state:
            return decision("read", text=None)
        eid = next(line.split()[0] for line in state.splitlines() if " invoice_CRH-266950.pdf: " in line)
        return decision("act", target=eid, action="type_submit", text="November hosting expenses")


def test_the_planner_never_sends_a_rename_onto_an_existing_name():
    fake = FakeDocs(view=2)
    fake.files["November hosting expenses.pdf"] = invoice("Expense summary", "EXP-1", "30 November 2025", "Summary", "$1.00")
    provider = RenameOntoExisting()
    goal = "In Downloads, rename my hosting invoice from November to November hosting expenses, keeping its extension."
    result = run(session(fake, provider, goal).run())
    assert "invoice_CRH-266950.pdf" in fake.files  # nothing renamed, no Finder alert
    assert not any(c[0] == "act" and "November hosting expenses" in json.dumps(c[1]) for c in fake.calls)
    assert "name_taken: a file named November hosting expenses.pdf already exists" in provider.states[-1]
    assert result.rejected_decisions >= 1  # each repeat after a name_taken failure is refused, not sent
    assert sum(c[0] == "act" and "type" in json.dumps(c[1]) and "replace" in json.dumps(c[1]) for c in fake.calls) == 0


def test_the_evidence_policy_reports_a_collision_with_a_file_out_of_view():
    fake = FakeDocs(view=2)
    fake.files["November hosting expenses.pdf"] = invoice("Expense summary", "EXP-1", "30 November 2025", "Summary", "$1.00")
    goal = "In Downloads, rename my hosting invoice from November to November hosting expenses, keeping its extension."
    result = run(session(fake, EvidenceProvider("correct"), goal).run())
    assert result.outcome == "stopped" and "already exists" in result.handback
    assert "invoice_CRH-266950.pdf" in fake.files


def test_the_evidence_policy_returns_to_finder_when_another_app_is_in_front():
    fake = FakeDocs()
    fake.files["scratch.txt"] = "Untitled"
    fake.windows.append(("TextEdit", "scratch.txt"))
    fake.finder_front = False
    fake.open_lists_rows = False
    result = run(session(fake, EvidenceProvider("correct"), LATEST).run())
    assert result.done_args == {"result": {"answered": "invoice_CRH-261159.pdf"}}


def test_a_folder_in_icon_view_is_switched_to_list_view_before_reading():
    fake = FakeDocs(icons=True)
    memory = DocumentMemory()
    run(reader_for(fake, memory).read())
    assert not fake.icons
    assert any(c[0] == "act" and "CMD+2" in json.dumps(c[1]) for c in fake.calls)
    assert not memory.failed() and not memory.unread()


def test_a_named_vendor_may_match_the_title_but_a_category_word_may_not():
    from grounder_planner.documents import fits
    coffee = parse_document("receipt-1430.pdf", ["Copperleaf Coffee", "Receipt number: RCP-1", "Date: 4 March 2026",
                                                  "RECEIPT", "Table bouquet $47.08"])
    assert fits(coffee, Selection(("copperleaf", "coffee", "receipt")))
    domain = parse_document("x.pdf", ["Larchpoint Hosting", "Invoice number: 1", "Invoice date: 2 November 2026",
                                      "INVOICE", "Domain renewal $12.00"])
    assert not fits(domain, Selection(("hosting", "invoice")))


def test_a_rename_is_confirmed_from_the_listing_and_moves_the_memory():
    fake = FakeDocs()
    memory = DocumentMemory()
    goal = ("In Downloads, rename my hosting invoice from November to November hosting expenses, keeping its extension. "
            "If a file with that name already exists, do not overwrite it.")
    sess = session(fake, EvidenceProvider("correct"), goal, memory)
    result = run(sess.run())
    assert result.outcome == "done"
    assert memory.get("November hosting expenses.pdf") is not None and memory.get("invoice_CRH-266950.pdf") is None
    assert "invoice_CRH-266950.pdf" not in memory.listed and not memory.unread()
    assert any("renamed invoice_CRH-266950.pdf to November hosting expenses.pdf" in e.detail for e in sess.cstate.effects)


def test_act_open_on_a_document_leaves_its_window_in_front_for_editing():
    fake = FakeDocs(view=2)
    fake.files["summary.txt"] = "Project summary"
    memory = DocumentMemory()
    run(reader_for(fake, memory).read())
    state = CompactState("Add the total to summary.txt and save it.", "desktop", documents=memory)
    state.observe(fake.finder(), "snapshot")
    state.render()
    doc = next(el for el in state.visible if el.role == "document" and el.key[1] == "summary.txt")
    call = translate(Decision("act", doc.eid, "open"), state)
    assert call.macro == "open_doc" and call.message == "summary.txt"
    sess = session(fake, EvidenceProvider("correct"), "x", memory)
    sess.cstate = state
    run(sess._open_document(call, sess_result(), 0.0))
    assert fake.front() == ("TextEdit", "summary.txt")
    assert state.surface == "ax-textedit" and any("summary.txt is open in front" in e.detail for e in state.effects)


def sess_result():
    from grounder_planner.session import SessionResult
    return SessionResult("running")


def test_read_is_offered_only_for_requests_about_documents():
    assert "- read:" not in compact_system_prompt("desktop", documents=False)
    other = CompactState("In System Settings, open General > About and report the macOS version.", "desktop")
    assert not other.reads_documents() and "read" in other.read_unavailable()
    assert CompactState(LATEST, "desktop").reads_documents()
    assert CompactState("How much did I spend at Fernhill Stationery? Check every receipt.", "desktop").reads_documents()


def test_a_large_folder_is_read_within_one_turns_share_of_the_session_budget():
    # the VM trace: a 19-document read took 140 calls, the whole two-turn session budget (70 per turn), and the
    # rename turn after an interrupt got "call budget of 140 used up". Select and open now go out as one call.
    files = {f"invoice_CRH-2600{i:02d}.pdf": invoice("Cobaltreef Hosting", f"CRH-2600{i:02d}", f"{i + 1} October 2026",
                                                    "Managed VPS hosting - 2 vCPU", "$84.30") for i in range(17)}
    files["notes-a.txt"] = "Plan the move.\nNo invoice here."
    files["notes-b.txt"] = "Second note.\nNo invoice here either."
    fake = FakeDocs(files=files, view=8, late_readback=True)  # the VM read rows back unselected after CMD+O
    memory = DocumentMemory()
    report = run(reader_for(fake, memory).read())
    assert len(report.read) == 19
    assert len(fake.calls) <= 110, len(fake.calls)
    assert all(len(o) == 1 for o in fake.opened)  # every CMD+O opened exactly the one row just clicked
    assert sorted(o[0] for o in fake.opened) == sorted(files)


def test_when_the_one_call_open_does_not_select_the_row_it_falls_back_to_select_then_open():
    fake = FakeDocs(inactive_clicks=1)  # the first click only activates the window: nothing selected, nothing opened
    memory = DocumentMemory()
    report = run(reader_for(fake, memory).read())
    assert sorted(report.read) == sorted(n for n in fake.files if n.endswith((".pdf", ".txt")))
    assert all(len(o) == 1 for o in fake.opened)
    batches = [[s.get("chord") or s.get("op") for s in c[1].get("actions", [])] for c in fake.calls if c[0] == "act"]
    assert batches.index(["CMD+OPTION+A", "click", "CMD+O"]) < batches.index(["CMD+OPTION+A", "click"]) \
        < batches.index(["CMD+O"])  # the batch did not select, so the old select-then-open path ran once
