"""The lossless compact arm: native-shaped batched acts, explicit typing, new ops, menus, finish tags, receipt
signals, the loop guard and the conventions carried in the prompt (docs/planner-arm-fixes-report.md)."""
import json
import sys

import pytest

from planner_fakes import HERE, REPO, FakeProvider
from grounder_planner.client import GrounderClient, parse_receipt
from grounder_planner.compact import CompactSession, act_outcome, compact_system_prompt
from grounder_planner.decisions import Decision, DecisionError, Step, parse_decision, parse_measure, translate, validate
from grounder_planner.session import Limits, Trace
from grounder_planner.state import CompactState, Effect

ARM_SERVER = [sys.executable, str(HERE / "fake_arm.py")]


def audit(events):
    """The bench's compact-trace audit (tools/planner_agent.py), loaded by path: the planner never imports the repo."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("planner_agent", REPO / "tools" / "planner_agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.audit_compact_trace(events)
SNAP = json.dumps({"surface": "ax-app", "revision": 1, "kind": "snapshot", "data": {"other_controls": [
    {"ref": "ax-app:r1:f1", "role": "textbox", "label": "Title"},
    {"ref": "ax-app:r1:b1", "role": "button", "label": "Save"},
    {"ref": "ax-app:r1:row1", "role": "row", "label": "draft.txt", "operations": ["select", "context_menu"]}]}})
MAC_OPS = ["click", "type", "key", "menu", "context_menu", "select", "select_option", "scroll", "click_at", "focus",
           "replace_text"]


def mac_state(goal="Task: set the title to Comet and save.", ops=MAC_OPS) -> CompactState:
    st = CompactState(goal, "desktop", server_ops=ops)
    st.desktop_os = "macos"
    st.read_tools = {"snapshot", "find", "ocr", "screenshot"}
    st.observe(parse_receipt("snapshot", SNAP), "snapshot")
    st.step = 1
    st.render()
    return st


def eid(st, name):
    return next(el.eid for el in st.visible if el.name == name)


def test_a_batched_act_is_one_call_and_may_end_in_a_read():
    st = mac_state()
    title, save = eid(st, "Title"), eid(st, "Save")
    d = Decision("act", steps=(Step(title, "replace", "Comet"), Step(save, "click"), Step(None, "find", "Saved")))
    validate(d, st)
    call = translate(d, st)
    assert call.tool == "act" and call.arguments == {"actions": [
        {"op": "type", "ref": "ax-app:r1:f1", "text": "Comet", "replace": True}, {"op": "click", "ref": "ax-app:r1:b1"}]}
    assert call.after == ("find", {"text": "Saved"})  # macOS takes no read steps in a batch: sent right after
    win = mac_state(ops=[*MAC_OPS, "snapshot"])
    win.desktop_os = "windows"
    call = translate(Decision("act", steps=(Step(eid(win, "Save"), "click"), Step(None, "snapshot", None))), win)
    assert call.arguments["actions"][-1] == {"op": "snapshot"} and call.after is None


def test_steps_are_validated_in_order_and_reads_only_end_a_batch():
    st = mac_state()
    save = eid(st, "Save")
    with pytest.raises(DecisionError) as err:
        validate(Decision("act", steps=(Step(save, "click"), Step("e99", "click"))), st)
    assert err.value.code == "unknown_target" and err.value.message.startswith("step 2:")
    with pytest.raises(DecisionError) as err:
        validate(Decision("act", steps=(Step(None, "snapshot", None), Step(save, "click"))), st)
    assert err.value.code == "read_not_last"
    with pytest.raises(DecisionError) as err:
        validate(Decision("act", steps=tuple(Step(save, "click") for _ in range(17))), st)
    assert err.value.code == "too_many_steps"


def test_parse_takes_steps_and_the_old_single_step_form():
    d = parse_decision('{"op":"act","steps":[{"target":"e1","action":"replace","text":"x"},'
                       '{"target":null,"action":"key","text":"BACKSPACE","amount":16}],"reason":"r"}')
    assert d.plan == (Step("e1", "replace", "x"), Step(None, "key", "BACKSPACE", 16))
    old = parse_decision('{"op":"act","target":"e2","action":"click","text":null,"reason":"r"}')
    assert old.plan == (Step("e2", "click", None),)
    assert parse_decision('{"op":"act","steps":[{"target":"e1","action":"type","text":""}],"reason":""}').plan[0].text == ""
    fin = parse_decision('{"op":"finish","tag":"not_found","answer":"no such key","evidence":[],"reason":"r"}')
    assert fin.tag == "not_found"


def test_typing_is_explicit_and_key_amount_menu_and_context_menu_paths_are_kept():
    st = mac_state()
    title, row = eid(st, "Title"), eid(st, "draft.txt")
    payload = lambda *steps: translate(Decision("act", steps=steps), st).arguments
    assert payload(Step(title, "type", "abc")) == {"action": {"op": "type", "ref": "ax-app:r1:f1", "text": "abc",
                                                              "replace": False}}
    assert payload(Step(title, "replace_submit", "abc"))["action"] == {"op": "type", "ref": "ax-app:r1:f1", "text": "abc",
                                                                       "replace": True, "submit": True}
    assert payload(Step(title, "replace_text", "new", find="old"))["action"] == {
        "op": "replace_text", "ref": "ax-app:r1:f1", "find": "old", "text": "new"}
    assert payload(Step(None, "key", "BACKSPACE", 16))["action"] == {"op": "key", "chord": "BACKSPACE", "amount": 16}
    assert payload(Step(row, "context_menu", "Open With > TextEdit"))["action"] == {
        "op": "context_menu", "ref": "ax-app:r1:row1", "path": ["Open With", "TextEdit"]}
    assert payload(Step(row, "context_menu", None))["action"] == {"op": "context_menu", "ref": "ax-app:r1:row1"}
    # rename on a macOS item types the name with Return (an inline rename needs submit)
    assert payload(Step(row, "rename", "final.txt"))["action"] == {"op": "type", "ref": "ax-app:r1:row1",
                                                                   "text": "final.txt", "replace": True, "submit": True}
    assert payload(Step(None, "type_submit", "~/Desktop/a.txt"))["action"] == {"op": "type", "text": "~/Desktop/a.txt",
                                                                                "submit": True}
    with pytest.raises(DecisionError) as err:
        validate(Decision("act", steps=(Step(title, "replace_text", "new"),)), st)
    assert err.value.code == "missing_text"


def test_click_at_needs_fresh_coordinates_and_ocr_lines_become_facts():
    st = mac_state()
    with pytest.raises(DecisionError) as err:
        validate(Decision("act", steps=(Step(None, "click_at", "40,12"),)), st)
    assert err.value.code == "no_coordinates"
    ocr = json.dumps({"surface": "ax-app", "revision": 1, "kind": "ocr", "data": {
        "coordinate_frame": {"scope": "window"}, "lines": ['"Export done" @40,12', '"Title" @10,30']}})
    st.observe(parse_receipt("ocr", ocr), "ocr")
    st.render()
    assert 'ocr "Export done" @40,12' in st.render()
    validate(Decision("act", steps=(Step(None, "click_at", "40,12"),)), st)
    assert translate(Decision("act", steps=(Step(None, "click_at", "40, 12"),)), st).arguments == {
        "action": {"op": "click_at", "x": 40.0, "y": 12.0}}
    # screenshots are offered only to a model that can see images
    assert "screenshot" not in st.read_actions()
    st.images = True
    assert "screenshot" in st.read_actions()


def test_finish_tags_and_completed_after_an_effect():
    st = mac_state(goal="Task: which key holds the port? Answer with it.")
    assert translate(Decision("finish", tag="not_found", answer="no port key"), st).arguments == {
        "result": {"not_found": "no port key"}}
    assert translate(Decision("finish", tag="blocked", answer="needs admin"), st).arguments == {
        "result": {"blocked": "needs admin"}}
    validate(Decision("finish", tag="not_found", answer="no port key"), st)  # an abstention claims no success
    with pytest.raises(DecisionError):  # nothing happened yet: completed needs evidence
        validate(Decision("finish", tag="completed"), st)
    st.acted_ok = True
    validate(Decision("finish", tag="completed"), st)  # an answer-shaped goal that was an action
    with pytest.raises(DecisionError) as err:  # no false success: an answer must be observed
        validate(Decision("finish", tag="answered", answer="7602"), st)
    assert err.value.code == "unsupported_answer"


def test_act_outcome_passes_receipt_signals_through():
    menu = parse_receipt("act", json.dumps({"surface": "ax-preview", "revision": 1, "kind": "act", "data": {
        "status": "settled", "action": "menu", "changed": ["same revision content; no record changes observed"],
        "document_edited": True}}))
    status, detail = act_outcome(menu, 1, ("menu",))
    assert status == "sent" and "unsaved edits" in detail
    click = parse_receipt("act", json.dumps({"surface": "ax-app", "revision": 3, "kind": "act", "data": {
        "status": "settled", "changed": ["page content changed"],
        "state_changes": [{"type": "element_added", "role": "menuitem", "label": "Icon Only"}]}}))
    status, detail = act_outcome(click, 2, ("click",))
    assert status == "changed" and 'added menuitem "Icon Only"' in detail and "page content changed" not in detail
    stuck = parse_receipt("act", json.dumps({"surface": "uia-1", "revision": 1, "kind": "act", "data": {
        "no_progress": {"count": 2, "warning": "this exact action ran 2 times and nothing changed"},
        "readback": {"selected": True}}}))
    status, detail = act_outcome(stuck, 1, ("click",))
    assert status == "no change" and "no_progress: this exact action ran 2 times" in detail


def test_facts_keep_document_order_with_their_section_headers():
    st = CompactState("Task: what is the server port? Answer with it.", "desktop")
    st.desktop_os = "windows"
    st.surface = "uia-1"
    st.add_text_facts("uia-1", "[client]\nport = 7602\nhost = a\n[server]\nport = 9900\nhost = b")
    text = st.render()
    lines = [ln for ln in text.splitlines() if ": line " in ln or "text: line" in ln]
    order = [ln.split("text: ", 1)[1] for ln in lines]
    assert order == ["line 1: [client]", "line 2: port = 7602", "line 3: host = a", "line 4: [server]",
                     "line 5: port = 9900", "line 6: host = b"]


def test_queries_take_where_measure_and_find_limits():
    st = mac_state()
    st.collections["C1"] = {"name": "Rows", "kind": "table"}
    call = translate(Decision("query", query={"collection": "C1", "where": "Status = Open", "measure": "count"}), st)
    assert call.arguments == {"collection": "C1", "where": "Status = Open", "measures": ["count_rows"]}
    assert parse_measure("sum Amount") == {"measure": "sum", "column": "Amount"}
    assert parse_measure("avg(Price)") == {"measure": "avg", "column": "Price"}
    assert translate(Decision("query", query={"find": "item", "limit": 30}), st).arguments == {"text": "item", "k": 30}
    with pytest.raises(DecisionError):
        validate(Decision("query", query={"collection": "C1", "measure": "frobnicate"}), st)


def test_prompts_carry_each_os_conventions():
    mac = compact_system_prompt("desktop", "", "macos", click_at=True)
    win = compact_system_prompt("desktop", "", "windows")
    web = compact_system_prompt("web", "")
    assert "macOS conventions" in mac and "CMD+SHIFT+G" in mac and "never retype copied content" in mac
    assert "click_at:" in mac and "click_at:" not in win
    assert "Windows conventions" in win and "CTRL+C / CTRL+V" in win and "CMD+" not in win
    assert "conventions" not in web and '"steps"' in web


class Recording(GrounderClient):
    async def call(self, name, arguments=None):
        self.dispatched.append((name, arguments))
        return await super().call(name, arguments)


async def run_arm(turns, tmp_path, goal="Task: export the document and set its title.", max_turns=10):
    provider = FakeProvider(turns)
    async with Recording(ARM_SERVER) as client:
        client.dispatched = []
        session = CompactSession(client, provider, goal, "desktop", Limits(max_turns=max_turns),
                                 Trace(tmp_path / "t.jsonl"), desktop_os="macos")
        result = await session.run()
        server = json.loads((await client.call("state", {})).text)
    events = [json.loads(line) for line in (tmp_path / "t.jsonl").read_text().splitlines()]
    return result, provider, client.dispatched, server, events


def act(*steps, reason="test"):
    return {"op": "act", "steps": [dict(zip(("target", "action", "text"), s)) for s in steps], "reason": reason}


async def test_session_retries_a_menu_label_with_its_ellipsis_and_finishes_after_the_effect(tmp_path):
    turns = [act((None, "menu", "File > Export")),
             {"op": "finish", "tag": "completed", "answer": None, "evidence": [], "reason": "exported"}]
    result, provider, dispatched, server, events = await run_arm(turns, tmp_path)
    menus = [a["action"]["path"] for n, a in dispatched if n == "act" and "action" in a]
    assert menus == [["File", "Export"], ["File", "Export…"]] and server["exported"]
    assert result.outcome == "done" and result.done_args == {"result": {"completed": True}}
    assert "-> sent" in provider.prompts[1][1]["content"]  # a settled menu with no visible change is not "no change"
    assert audit(events)["violations"] == []


async def test_session_batches_and_resends_stale_refs_once(tmp_path):
    # the second act's refs are r1 while the server moved to r3: stale once, resent with the fresh refs
    turns = [act(("e1", "replace", "Comet"), ("e2", "click", None)), act(("e1", "replace", "Comet 2"), ("e2", "click", None)), {"op": "finish", "tag": "completed", "answer": None, "evidence": [], "reason": "done"}]
    result, provider, dispatched, server, events = await run_arm(turns, tmp_path, goal="Task: set the title to Comet 2.")
    acts = [a for n, a in dispatched if n == "act"]
    assert acts[0] == {"actions": [{"op": "type", "ref": "ax-app:r1:f1", "text": "Comet", "replace": True},
                                   {"op": "click", "ref": "ax-app:r1:b1"}]}
    assert server["pressed"] == 2 and server["field"] == "Comet 2"
    assert any(e.get("auto") == "resend with fresh refs" and e.get("ok") for e in events if e["type"] == "call")
    assert result.outcome == "done"
    effects = provider.prompts[1][1]["content"]
    assert 'added statictext "Saved"' in effects


async def test_loop_guard_rejects_the_third_unproductive_repeat(tmp_path):
    same = act(("e3", "context_menu", None))
    turns = [same, same, same, {"op": "stop", "text": "cannot", "reason": "r"}]
    result, provider, dispatched, server, events = await run_arm(turns, tmp_path, goal="Task: duplicate draft.txt.")
    assert sum(1 for n, _ in dispatched if n == "act") == 2
    assert result.rejections_by_code.get("loop_guard") == 1


async def test_capped_find_says_more_may_exist(tmp_path):
    turns = [{"op": "query", "query": {"find": "item"}, "reason": "r"}, {"op": "stop", "text": "x", "reason": "r"}]
    result, provider, dispatched, server, events = await run_arm(turns, tmp_path, goal="Task: how many items are there?")
    assert "8 shown, more may exist" in provider.prompts[1][1]["content"]


def test_an_aggregate_read_reports_its_value_not_one_row():
    from types import SimpleNamespace
    from grounder_planner.decisions import Call
    receipt = parse_receipt("read_rows", json.dumps({"surface": "web-1", "revision": 3, "kind": "read_rows", "data": {
        "coverage": {"seen": 21, "complete": True, "matched": 5}, "headers": ["count_rows"], "row_count": 1,
        "rows": [[5]], "measure_meta": [{"op": "count_rows"}]}}))
    me = SimpleNamespace(cstate=CompactState("Task: count.", "web"))
    detail = CompactSession._read_detail(me, Call("read_rows", {"collection": "C1", "scope": "traverse"}), receipt)
    assert detail == "result count_rows=5 over 5 matching rows, seen 21 complete" and "1 rows" not in detail


@pytest.mark.parametrize("mode", [[], ["--empty"]])
async def test_a_nested_explorer_copy_goes_by_name_and_the_address_bar(tmp_path, mode):
    sent = []

    def copy(messages):  # one decision, aimed at the file item the state lists
        if sent:
            return None
        sent.append(1)
        eid = next(line.split()[0] for line in messages[-1]["content"].splitlines()
                   if '"onyx-summary.txt"' in line and " file " in line)
        return {"op": "act", "steps": [{"target": eid, "action": "copy_to", "text": "reports\\2024\\November"}],
                "reason": "copy"}

    turns = [{"op": "query", "query": {"collection": "C2"}, "reason": "list the files"}, copy,
             {"op": "finish", "tag": "completed", "answer": None, "evidence": [], "reason": "copied"}]
    provider = FakeProvider(turns)
    async with GrounderClient([sys.executable, str(HERE / "fake_explorer.py"), *mode]) as client:
        session = CompactSession(client, provider, "Task: copy onyx-summary.txt into reports, then 2024, then November.",
                                 "desktop", Limits(max_turns=6), Trace(tmp_path / "t.jsonl"), desktop_os="windows")
        result = await session.run()
        server = json.loads((await client.call("state", {})).text)
    assert server["tree"]["C:\\work\\reports\\2024\\November"] == ["onyx-summary.txt"]
    assert "onyx-summary.txt" in server["tree"]["C:\\work"]  # a copy: the original stays
    if mode:  # no server transfer: the clipboard route, with the command bar's Copy found by name
        assert {"op": "click", "ref": "u01:02c"} in server["calls"][1]
    else:  # the server's one-level transfer, chained: copy into reports, then move the copy down
        assert server["calls"][:3] == [
            [{"op": "copy_files", "names": ["onyx-summary.txt"], "destination": "reports"}],
            [{"op": "move_files", "names": ["onyx-summary.txt"], "destination": "2024"}],
            [{"op": "move_files", "names": ["onyx-summary.txt"], "destination": "November"}]]
        assert server["tree"]["C:\\work\\reports"] == ["2024"] and server["tree"]["C:\\work\\reports\\2024"] == ["November"]
    assert result.outcome == "done" and result.done_args == {"result": {"completed": True}}
    assert "copied onyx-summary.txt into reports\\2024\\November" in provider.prompts[2][1]["content"]


def test_a_web_query_checks_linked_pages_and_the_prompt_says_when():
    st = CompactState("Task: which order went with Parcelway?", "web")
    st.collections["C1"] = {"name": "All orders", "kind": "table"}
    call = translate(Decision("query", query={"collection": "C1", "scope": "traverse", "linked": "Parcelway"}), st)
    assert call.arguments == {"collection": "C1", "linked": "Parcelway", "scope": "traverse"}
    assert '"linked"' in compact_system_prompt("web") and '"linked"' not in compact_system_prompt("desktop", desktop_os="macos")
    desk = mac_state()
    desk.collections["C1"] = {"name": "Rows", "kind": "table"}
    assert "linked" not in translate(Decision("query", query={"collection": "C1", "linked": "x"}), desk).arguments


def test_a_web_search_typed_with_submit_is_not_a_rename():
    from grounder_planner.conversation import consequential_effects
    web = {"action": {"op": "type", "ref": "web-1:r2:n2", "text": "strconv.Atoi", "replace": True, "submit": True}}
    assert [e.kind for e in consequential_effects("act", web, {})] == []
    mac = {"action": {"op": "type", "ref": "ax-finder:r2:ax7", "text": "notes.txt", "replace": True, "submit": True}}
    assert [e.kind for e in consequential_effects("act", mac, {})] == ["rename"]


def test_linked_page_matches_reach_the_row_facts_and_the_effect():
    from types import SimpleNamespace
    from grounder_planner.decisions import Call
    receipt = parse_receipt("read_rows", json.dumps({"surface": "web-1", "revision": 1, "kind": "read_rows", "data": {
        "coverage": {"seen": 12, "complete": True, "matched": 3}, "headers": ["order", "customer"], "row_count": 3,
        "rows": [["#78509", "Grace"], ["#78529", "Grace"], ["#78541", "Grace"]],
        "linked": [{"matches": []}, {"matches": ["Order #78529 Carrier SwiftPost Status Cancelled"]}, {"matches": []}]}}))
    st = CompactState("Task: which order went with SwiftPost?", "web")
    st.observe(receipt, "read_rows")
    out = st.render()
    assert "order=#78529, customer=Grace | linked page: Order #78529 Carrier SwiftPost" in out
    assert "order=#78509, customer=Grace | linked page: no match" in out
    me = SimpleNamespace(cstate=st)
    detail = CompactSession._read_detail(me, Call("read_rows", {"collection": "C1", "linked": "SwiftPost"}), receipt)
    assert "linked pages: 1 of 3 mention 'SwiftPost'" in detail


def test_find_row_cells_are_kept_and_a_bare_where_becomes_a_filter():
    receipt = parse_receipt("find", json.dumps({"surface": "web-1", "revision": 4, "kind": "find", "data": {
        "status": "ok", "matches": [{"type": "row", "text": "SESSION_COOKIE_NAME", "collection": "C2",
                                     "cells": [{"column": "title", "text": "SESSION_COOKIE_NAME"},
                                               {"column": "docutils", "text": "'session'"}]}]}}))
    st = CompactState("Task: the default of SESSION_COOKIE_NAME?", "web")
    st.observe(receipt, "find")
    assert "SESSION_COOKIE_NAME | 'session'" in st.render()
    st.collections["C6"] = {"name": "Values", "kind": "list", "fields": ["Name", "Default"]}
    call = translate(Decision("query", query={"collection": "C6", "where": "SESSION_COOKIE_NAME"}), st)
    assert call.arguments["where"] == [{"column": "Name", "op": "contains", "value": "SESSION_COOKIE_NAME"}]
    assert translate(Decision("query", query={"collection": "C6", "where": "Status = Open"}), st).arguments["where"] \
        == "Status = Open"
    st.collections["C7"] = {"name": "No fields", "kind": "list"}
    bare = translate(Decision("query", query={"collection": "C7", "where": "SESSION_COOKIE_NAME"}), st)
    assert bare.tool == "find" and bare.arguments == {"text": "SESSION_COOKIE_NAME"}


def test_finishing_after_an_uncommitted_macos_field_is_rejected_once():
    st = mac_state()
    st.acted_ok, st.uncommitted = True, eid(st, "Title")
    done = Decision("finish", tag="completed", reason="done")
    with pytest.raises(DecisionError) as err:
        validate(done, st)
    assert err.value.code == "uncommitted"
    validate(done, st)  # said once; a field that commits itself may then finish


def test_the_open_document_file_is_named_and_a_false_edited_flag_claims_no_save():
    snap = json.dumps({"surface": "ax-textedit", "revision": 3, "kind": "snapshot", "data": {"surface": {
        "id": "ax-textedit", "title": "note.rtf", "document": "file:///Users/u/bench%20scratch/note.rtf"},
        "other_controls": [{"ref": "ax-textedit:r3:ax0", "role": "textbox", "label": "hello", "operations": ["type"]}]}})
    st = CompactState("Task: type hello and save it as note.rtf.", "desktop")
    st.desktop_os = "macos"
    st.observe(parse_receipt("snapshot", snap), "snapshot")
    assert "document file /Users/u/bench scratch/note.rtf" in st.render()
    typed = parse_receipt("act", json.dumps({"surface": "ax-textedit", "revision": 4, "kind": "act", "data": {
        "changed": ["page content changed"], "document_edited": False}}))
    assert "saved" not in act_outcome(typed, 3, ("type",))[1]


def test_a_hidden_navigation_match_opens_by_its_path():
    receipt = parse_receipt("find", json.dumps({"surface": "web-1", "revision": 2, "kind": "find", "data": {
        "status": "ok", "matches": [{"type": "navigation", "text": "Pods", "parent": "Kubernetes Documentation",
                                     "hidden": True, "call": {"tool": "open", "arguments": {
                                         "destination": "Kubernetes Documentation > Concepts > Pods"}}}]}}))
    st = CompactState("Task: find the page that explains what a Pod is.", "web")
    st.observe(receipt, "find")
    out = st.render()
    pods = next(e for e in st.elements.values() if e.name == "Pods")
    assert f'{pods.eid} navigation "Pods"' in out and st.legal(pods) == ["open"]
    d = Decision("act", steps=(Step(target=pods.eid, action="open"),))
    validate(d, st)
    call = translate(d, st)
    assert call.tool == "open" and call.arguments == {"destination": "Kubernetes Documentation > Concepts > Pods"}


def test_not_found_on_a_detail_page_first_sends_the_goal_page_once():
    st = CompactState("Find order #81947 on the task page at http://x.test/fx/2/ and report its status.", "web")
    st.url = "http://x.test/fx/2/order/81930.html"
    st.observe(parse_receipt("find", json.dumps({"surface": "web-1", "revision": 2, "kind": "find",
                                                 "data": {"status": "absent", "matches": []}})), "find")
    give_up = Decision("finish", tag="not_found", answer="not on this page", reason="absent")
    with pytest.raises(DecisionError) as err:
        validate(give_up, st)
    assert err.value.code == "not_searched" and "http://x.test/fx/2/" in str(err.value)
    validate(give_up, st)  # said once


def test_the_shown_page_url_is_a_supported_answer():
    st = CompactState("Task: find the documentation page that explains what a Pod is.", "web")
    st.url, st.title = "https://kubernetes.io/docs/concepts/workloads/pods/", "Pods | Kubernetes"
    st.acted_ok = True
    validate(Decision("finish", tag="answered", answer="https://kubernetes.io/docs/concepts/workloads/pods/",
                      reason="open"), st)


def test_a_blocked_finish_about_a_choice_becomes_the_ask_ending():
    st = mac_state()
    call = translate(Decision("finish", tag="blocked", answer="Two budget files are visible.", reason="r"), st)
    assert call.terminal == "ask" and call.message.endswith("Which one do you mean?")
    for reason in ("A sign-in is required.", "Two-factor sign-in required.", "Both fields are locked.",
                   "The two-step check failed."):
        kept = translate(Decision("finish", tag="blocked", answer=reason, reason="r"), st)
        assert kept.arguments == {"result": {"blocked": reason}}, reason
    for reason in ("Both budget files match.", "More than one matching item exists.", "Not sure which one is meant."):
        assert translate(Decision("finish", tag="blocked", answer=reason, reason="r"), st).terminal == "ask", reason


def test_a_batch_reading_tabs_reads_the_active_editor_and_keeps_each_tab():
    from types import SimpleNamespace
    snap = json.dumps({"surface": "uia-1", "revision": 1, "kind": "snapshot", "data": {"surface": {"title": "a - Notepad"},
        "other_controls": [{"ref": "u01:001", "role": "tab", "label": "garnet-station.txt. Unmodified."},
                           {"ref": "u01:002", "role": "tab", "label": "harbor-station.txt. Unmodified."},
                           {"ref": "u01:00z", "role": "textbox", "label": "Text editor"}]}})
    st = CompactState("Task: collect the owners.", "desktop", server_ops=["click", "type", "read_text", "key"])
    st.desktop_os = "windows"
    st.step = 1
    st.observe(parse_receipt("snapshot", snap), "snapshot")
    st.render()
    g, h, ed = (eid(st, n) for n in ("garnet-station.txt. Unmodified.", "harbor-station.txt. Unmodified.", "Text editor"))
    d = Decision("act", steps=(Step(g, "click"), Step(ed, "read_text"), Step(h, "click"), Step(ed, "read_text")))
    validate(d, st)
    call = translate(d, st)
    assert call.arguments["actions"][1] == {"op": "read_text"} and call.arguments["actions"][3] == {"op": "read_text"}
    receipt = parse_receipt("act", json.dumps({"surface": "uia-1", "revision": 2, "kind": "act", "data": {"steps": [
        {"op": "click"}, {"op": "read_text", "text": "Owner: Harper\r"}, {"op": "click"},
        {"op": "read_text", "text": "Owner: Rowan\r"}]}}))
    me = SimpleNamespace(cstate=st)
    pairs = CompactSession._read_texts(me, d, call, receipt)
    assert pairs == [("garnet-station.txt", "Owner: Harper\r"), ("harbor-station.txt", "Owner: Rowan\r")]
    for label, text in pairs:
        st.add_text_facts("uia-1", text, source=label)
    out = st.render()
    assert "garnet-station.txt line 1: Owner: Harper" in out and "harbor-station.txt line 1: Owner: Rowan" in out


async def test_a_closed_dialog_window_goes_back_to_the_window_it_came_from(tmp_path):
    # the 7-Zip trace: OK closes the Extract dialog, the next snapshot of its surface fails unknown_surface
    turns = [act(("e1", "click", None)), act(("e2", "click", None)), {"op": "inspect", "reason": "look"},
             {"op": "finish", "tag": "completed", "answer": None, "evidence": [], "reason": "extracted"}]
    provider = FakeProvider(turns)
    async with GrounderClient([sys.executable, str(HERE / "fake_dialog.py")]) as client:
        session = CompactSession(client, provider, "Task: extract archive.7z.", "desktop", Limits(max_turns=6),
                                 Trace(tmp_path / "t.jsonl"), desktop_os="windows")
        result = await session.run()
        server = json.loads((await client.call("state", {})).text)
    assert server["extracted"] and server["current"] == "uia-1"
    assert ["open", "uia-1"] in server["calls"]
    assert session.cstate.surface == "uia-1"


def test_an_ocr_line_the_goal_names_says_how_to_edit_it():
    st = CompactState("Task: Replace the line ACCESS CODE: ??? in gate.txt with ACCESS CODE: S8, then save.", "desktop")
    st.desktop_os, st.surface = "windows", "uia-7"
    st.add_ocr_facts("uia-7", {"lines": ['"gate.txt" @51,92.5', '"Gate log for Russet site" @165,113',
                                         '"ACCESS CODE :" @115.5,129',
                                         '"File" @20,40']})
    text = st.render()
    assert 'The goal\'s line "ACCESS CODE :" shows here at 115.5,129' in text
    assert 'click_at "115.5,129", key HOME, key SHIFT+END' in text
    st.surface = "uia-8"  # another window: no hint for lines read elsewhere
    assert "The goal's line" not in st.render()
    st.desktop_os, st.surface = "macos", "uia-7"
    assert "The goal's line" not in st.render()


def test_text_read_from_an_editor_names_its_file():
    st = CompactState("Task: copy the code.", "desktop")
    st.add_text_facts("uia-1", "Visitor pass\nAccess code: S8", "pass.txt")
    assert any(el.name == "pass.txt line 2: Access code: S8" for el in st.elements.values())


async def test_text_typed_twice_into_a_pane_loses_its_second_copy_and_is_saved_again():
    from types import SimpleNamespace
    from grounder_planner.decisions import Call
    sent = []

    async def auto(tool, args, result, started, reason):
        sent.append((tool, args, reason))
        return SimpleNamespace(ok=True)

    me = SimpleNamespace(_auto_call=auto)
    text = "ACCESS CODE: S8-AY-5677"
    acts = [{"op": "click_at", "x": 1, "y": 2}, {"op": "key", "chord": "HOME"}, {"op": "key", "chord": "SHIFT+END"},
            {"op": "type", "text": text}, {"op": "key", "chord": "CTRL+S"}]
    pane = lambda name: {"focus_readback": {"role": "pane", "name": name, "value_unavailable": True}}
    data = {"steps": [{"op": "click_at"}, pane("log\r\nACCESS CODE: ???"), pane("log\r\nACCESS CODE: ???"),
                      pane("log\r\n" + text + text), pane("log\r\n" + text + text)]}
    await CompactSession._undo_doubled_typing(me, Call("act", {"actions": acts}), data, None, 0.0)
    assert [len(args["actions"]) for _, args, _ in sent] == [16, 8]  # 23 BACKSPACEs and the save, 16 a batch
    steps = [a for _, args, _ in sent for a in args["actions"]]
    assert steps == [{"op": "key", "chord": "BACKSPACE"}] * len(text) + [{"op": "key", "chord": "CTRL+S"}]
    assert sent[-1][2] == f"the typed text went in twice: deleted the second {text!r} and saved again"
    sent.clear()  # once typed, or other input after the type: nothing to undo
    once = {"steps": data["steps"][:3] + [pane("log\r\n" + text), pane("log\r\n" + text)]}
    await CompactSession._undo_doubled_typing(me, Call("act", {"actions": acts}), once, None, 0.0)
    moved = acts[:4] + [{"op": "key", "chord": "ENTER"}]
    await CompactSession._undo_doubled_typing(me, Call("act", {"actions": moved}), data, None, 0.0)
    assert sent == []


async def test_a_repeated_ocr_does_not_take_act_away_from_the_next_turn(tmp_path):
    ocr = act((None, "ocr", None))
    turns = [ocr, ocr, {"op": "stop", "text": "x", "reason": "r"}]
    result, provider, dispatched, server, events = await run_arm(turns, tmp_path, goal="Task: set the title to Comet.")
    assert result.rejections_by_code.get("repeat_call") == 1
    ops = [b["properties"]["op"]["const"] for b in provider.formats[2]["json_schema"]["schema"]["anyOf"]]
    assert "act" in ops


async def test_a_macos_window_title_that_is_no_app_opens_as_a_window_of_the_app_in_front(tmp_path):
    turns = [{"op": "inspect", "text": "harbor-source", "reason": "the source window"},
             {"op": "stop", "text": "x", "reason": "r"}]
    provider = FakeProvider(turns)
    async with GrounderClient([sys.executable, str(HERE / "fake_macwin.py")]) as client:
        session = CompactSession(client, provider, "Task: copy file.txt from harbor-source.", "desktop",
                                 Limits(max_turns=4), Trace(tmp_path / "t.jsonl"), desktop_os="macos")
        await session.run()
        server = json.loads((await client.call("state", {})).text)
    assert server["calls"] == [{"app": "harbor-source"}, {"window": "Finder::harbor-source"}]
    assert session.cstate.surface == "ax-finder-harbor-source"
    assert "harbor-source file.txt" in provider.prompts[1][1]["content"]


def test_an_edit_into_a_document_pane_reads_the_file_back_and_ends_the_ocr_hint():
    from types import SimpleNamespace
    st = CompactState("Task: Replace the line ACCESS CODE: ??? in gate.txt with ACCESS CODE: S8, then save.", "desktop")
    st.desktop_os, st.surface = "windows", "uia-7"
    st.title = "C:\\tg\\gate.txt - Notepad++ [Administrator]"
    st.add_ocr_facts("uia-7", {"lines": ['"ACCESS :" @115.5,129', '"ss-AY-S6771" @213.5,129.5']})
    assert "The goal's line" in st.render()
    receipt = parse_receipt("act", json.dumps({"surface": "uia-7", "revision": 7, "kind": "act", "data": {"steps": [
        {"op": "key", "focus_readback": {"role": "pane", "name": "Gate log\r\nACCESS CODE: S8\r\n"}}]}}))
    CompactSession._pane_text_facts(SimpleNamespace(cstate=st), receipt)
    text = st.render()
    assert "gate.txt line 2: ACCESS CODE: S8" in text and "The goal's line" not in text


async def test_a_closed_sheets_button_leaves_the_state_after_its_stale_click(tmp_path):
    click = act(("e2", "click", None))
    turns = [click, click, {"op": "stop", "text": "x", "reason": "r"}]
    provider = FakeProvider(turns)
    async with GrounderClient([sys.executable, str(HERE / "fake_macwin.py")]) as client:
        session = CompactSession(client, provider, "Task: save the memo as rtf.", "desktop", Limits(max_turns=4),
                                 Trace(tmp_path / "t.jsonl"), desktop_os="macos")
        await session.run()
    assert '"Use .rtf"' in provider.prompts[0][1]["content"]
    after = provider.prompts[2][1]["content"].split("Recent effects", 1)[1]  # "Done so far" may name the first click
    assert '"Use .rtf"' not in after and '"Cancel"' not in after  # the closed sheet's buttons are all gone
    assert '"harbor-decoy file.txt"' in after  # the window's own controls stay


def test_a_whole_field_replace_on_a_read_document_is_refused():
    st = CompactState("Task: Replace every occurrence of the word cedar with juniper and save the file.", "desktop")
    st.desktop_os = "windows"
    st.observe(parse_receipt("snapshot", json.dumps({"surface": "uia-1", "revision": 1, "kind": "snapshot", "data": {
        "surface": {"id": "uia-1", "adapter": "uia", "title": "batches.txt - Notepad++"},
        "other_controls": [{"ref": "u01:01p", "role": "edit", "label": "batches.txt", "operations": ["type", "click"]},
                           {"ref": "u01:01k", "role": "edit", "label": "Find what", "operations": ["type", "click"]}]}})),
               "snapshot")
    st.note_document("u01:01p", "Line 1: the cedar batch\nLine 2: the cedar batch\nLine 3: the cedar batch\n")
    st.render()
    doc, field = (next(e.eid for e in st.visible if e.ref == r) for r in ("u01:01p", "u01:01k"))
    with pytest.raises(DecisionError) as exc:
        validate(Decision("act", steps=(Step(doc, "replace", "juniper"),)), st)
    assert exc.value.code == "overwrites_document" and "3 lines" in exc.value.message
    validate(Decision("act", steps=(Step(field, "replace", "cedar"),)), st)  # a dialog field is fine
    whole = CompactState("Task: replace the whole text of the note with juniper.", "desktop")
    whole.__dict__.update({k: v for k, v in st.__dict__.items() if k != "goal"})
    validate(Decision("act", steps=(Step(doc, "replace", "juniper"),)), whole)


def test_a_start_url_gives_no_constraints():
    from grounder_planner.state import goal_constraints
    goal = ("Task: Open http://127.0.0.1:60200/fx/catalog-ask/1/ and add the steel cutting board to the cart.\n\n"
            "Also at 127.0.0.1:60200 there are 2 boards.")
    values = [c.value for c in goal_constraints(goal)]
    assert not any("127" in v or "60200" in v for v in values), values


def test_apostrophes_are_not_quotes():
    from grounder_planner.state import goal_constraints
    values = [c.value for c in goal_constraints("Task: Don't book a room yet; it's for 'Cobalt' only.")]
    assert "Cobalt" in values and not any(v.startswith("t ") for v in values), values


def test_done_so_far_names_the_clicked_control():
    st = CompactState("Task: Add the steel kettle to my cart.", "web")
    from grounder_planner.state import Element
    el = Element(key=("web-1", "n4"), eid="e4", ref="web-1:r1:n4", role="button", name="Add Blue Steel Kettle to cart")
    st.by_eid["e4"] = el
    d = Decision(op="act", steps=(Step(target="e4", action="click"), Step(action="snapshot")))
    named = st.named_plan(d)
    assert named == 'click "Add Blue Steel Kettle to cart"'
    st.note_done(named)
    assert 'Done so far (acts that took effect): click "Add Blue Steel Kettle to cart"' in st.render()


def test_a_whole_macos_snapshot_drops_a_closed_sheets_controls():
    def snap(rev, controls, omitted=None):
        data = {"surface": {"id": "ax-textedit", "title": "cedar-memo.rtf"},
                "other_controls": [{"ref": f"ax-textedit:r{rev}:{r}", "role": role, "label": label} for r, role, label in controls]}
        if omitted:
            data["omitted"] = omitted
        return parse_receipt("snapshot", json.dumps({"surface": "ax-textedit", "revision": rev, "kind": "snapshot", "data": data}))
    st = CompactState("Task: save the memo as plain text.", "desktop")
    st.desktop_os = "macos"
    body = ("ax0", "textbox", "The cedar inventory counts nine resin boxes.")
    st.observe(snap(7, [body, ("ax151", "button", "Save"), ("ax154", "button", "Use .rtf")]), "snapshot")
    st.observe(snap(9, [body], omitted={"other_controls": 4}), "snapshot")
    assert '"Use .rtf"' in st.render()  # a snapshot that left controls out says nothing about them
    st.observe(snap(10, [body]), "snapshot")
    text = st.render()
    assert '"Use .rtf"' not in text and '"Save"' not in text and "cedar inventory" in text


def test_a_named_menu_is_no_constraint():
    from grounder_planner.state import goal_constraints
    values = [c.value for c in goal_constraints("Task: The document is rich text. Use the Format menu to convert it, "
                                                "keeping it named Comet and save.")]
    assert "Format" not in values and "Comet" in values, values


def test_a_write_into_another_open_document_is_refused():
    from grounder_planner.state import Element
    goal = ("Task: Notepad has each station note open in a tab, with roster.txt. Collect the Owner names and write them "
            "into roster.txt one per line. Save roster.txt.")
    st = CompactState(goal, "desktop")
    st.desktop_os = "windows"
    el = Element(key=("uia-1", "u01:014"), eid="e10", ref="u01:014", surface="uia-1", role="textbox", name="Text editor",
                 operations=("type", "read_text"))
    st.elements[el.key] = el
    st.by_eid["e10"] = el
    st.surface = "uia-1"
    d = Decision(op="act", steps=(Step(target="e10", action="replace", text="Casey\nHarper\nRowan"),))
    st.title = "harbor-station.txt - Notepad"
    st.render()
    with pytest.raises(DecisionError) as exc:
        validate(d, st)
    assert exc.value.code == "wrong_document" and "roster.txt" in exc.value.message
    st.title = "roster.txt - Notepad"
    try:
        validate(d, st)
    except DecisionError as e:
        assert e.code != "wrong_document"


def test_an_act_receipts_post_state_title_updates_the_state():
    st = CompactState("Task: x", "desktop")
    st.desktop_os = "windows"
    st.title = "roster.txt - Notepad"
    st.observe(parse_receipt("act", json.dumps({"surface": "uia-1", "revision": 6, "kind": "act", "data": {
        "steps": [{"op": "click"}], "post_state": {"title": "harbor-station.txt - Notepad"}}})), "act")
    assert st.title == "harbor-station.txt - Notepad"


async def test_an_unknown_collection_is_forgotten_and_the_window_listed_again(tmp_path):
    turns = [{"op": "query", "query": {"collection": "C7"}, "reason": "list"}, {"op": "stop", "text": "x", "reason": "r"}]
    provider = FakeProvider(turns)
    async with GrounderClient([sys.executable, str(HERE / "fake_explorer.py"), "--stale"]) as client:
        session = CompactSession(client, provider, "Task: list the files.", "desktop", Limits(max_turns=3),
                                 Trace(tmp_path / "t.jsonl"), desktop_os="windows")
        await session.run()
    calls = [json.loads(l) for l in open(tmp_path / "t.jsonl")]
    assert any(c.get("type") == "call" and c.get("name") == "snapshot" and "unknown_collection" in str(c.get("auto"))
               for c in calls), [(c.get("name"), c.get("auto")) for c in calls if c.get("type") == "call"]


async def test_a_folder_listing_names_its_files_in_the_effect(tmp_path):
    turns = [{"op": "query", "query": {"collection": "C2"}, "reason": "list"}, {"op": "stop", "text": "x", "reason": "r"}]
    provider = FakeProvider(turns)
    async with GrounderClient([sys.executable, str(HERE / "fake_explorer.py")]) as client:
        session = CompactSession(client, provider, "Task: list the files.", "desktop", Limits(max_turns=3),
                                 Trace(tmp_path / "t.jsonl"), desktop_os="windows")
        await session.run()
    assert "rows: onyx-summary.txt, reports" in provider.prompts[1][1]["content"].replace(", seen 2/2 complete", "") \
        or ": onyx-summary.txt, reports" in provider.prompts[1][1]["content"]


async def test_compact_images_off_keeps_the_arm_text_only(tmp_path):
    from grounder_planner.config import load_config
    from pathlib import Path as _P
    cfg = load_config(_P(__file__).parents[1] / "configs" / "compact-haiku-text.toml")
    assert cfg.planner.compact_images is False and cfg.planner.arm == "compact"
    provider = FakeProvider([{"op": "stop", "text": "x", "reason": "r"}])
    provider.accepts_images = True
    async with GrounderClient([sys.executable, str(HERE / "fake_explorer.py")]) as client:
        session = CompactSession(client, provider, "Task: x.", "desktop", Limits(max_turns=2), Trace(tmp_path / "t.jsonl"),
                                 desktop_os="windows", images=False)
        await session.run()
    assert session.cstate.images is False
