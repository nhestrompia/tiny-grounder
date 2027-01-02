"""Windows UIA support: the JSON-header-plus-lines receipts, short refs, OS detection and prompts."""
from __future__ import annotations

import json

from grounder_planner.client import parse_receipt
from grounder_planner.compact import act_changed, compact_system_prompt
from grounder_planner.decisions import Decision, translate, validate
from grounder_planner.lines import parse_line_receipt, parse_element
from grounder_planner.platforms import detect_desktop_os, normalize_chord, split_platform, surface_label
from grounder_planner.session import system_prompt
from grounder_planner.state import CompactState

SNAPSHOT = (
    '{"surface":"uia-7995998","revision":1,"kind":"snapshot","data":{"surface":{"id":"uia-7995998","adapter":"uia",'
    '"kind":"desktop.window","title":"orbit-note.txt - Notepad"},"navigation":"text_block","other_controls":"text_block",'
    '"collections":[{"name":"Items View","handle":"C2","kind":"list","coverage":{"seen":1,"total":1,"complete":true}}],'
    '"windows":[{"surface":"uia-7995998","title":"orbit-note.txt - Notepad","active":true}]}}\n'
    "navigation:\n"
    'u01:000 tab "orbit-note.txt. Unmodified." {"selected":true}\n'
    'u01:001 menuitem "File" {"kind":"menu","operations":["expand"]}\n'
    'u01:002 button "Headings"\n'
    "\n"
    "other_controls:\n"
    'u01:006 textbox "Text editor" {"example":{"op":"type","ref":"u01:006","text":"text","replace":true}}\n'
    'u01:00b button "Bold (Ctrl+B)" {"checked":false}\n'
    'u01:01w option "comet-draft.txt"\n'
)

ACT = (
    '{"surface":"uia-7995998","revision":5,"kind":"act","data":{"steps":[{"op":"type"}],"state_changes":"text_block",'
    '"readback":{"value":"Orbit checklist\\nPeriapsis review","enabled":true}}}\n'
    "result: verified — textbox \"Text editor\" value changed\n"
    "\n"
    "state_changes:\n"
    'u01:006 textbox "Text editor" {"changes":{"value":{"after":"Orbit checklist\\nPeriapsis review"}}}\n'
    '- page_title_changed "" {"type":"page_title_changed","before":"a","after":"*a"}\n'
    "\n"
    "then.other_controls:\n"
    'u01:006 textbox "Text editor"\n'
)

NO_CHANGE = (
    '{"surface":"uia-7995998","revision":5,"kind":"act","data":{"steps":[{"op":"key"}],"record_diff":{"changed":false},'
    '"post_state":{"unchanged":"same as previous"}}}\n'
    "result: no change\n"
)

FIND = (
    '{"surface":"uia-15204544","revision":1,"kind":"find","data":{"status":"ok","query":"txt","matches":"text_block"}}\n'
    "matches:\n"
    'u01:01w option "comet-draft.txt" {"type":"control","parent":"Items View","call":{"tool":"act","arguments":{"action":{"op":"select","ref":"u01:01w"}}}}\n'
    '- row "comet-draft.txt" {"type":"row","parent":"explorer-rename","collection":"C3","row_key":"row-0"}\n'
)


def test_line_receipt_folds_sections_into_data():
    payload = parse_line_receipt(SNAPSHOT)
    assert payload is not None
    data = payload["data"]
    assert [d["ref"] for d in data["navigation"]] == ["u01:000", "u01:001", "u01:002"]
    assert data["navigation"][1]["operations"] == ["expand"]
    assert data["other_controls"][0]["label"] == "Text editor"
    assert data["collections"][0]["handle"] == "C2"


def test_element_lines_with_quotes_dashes_and_no_json():
    assert parse_element('u01:00g button "What\'s new"') == {"ref": "u01:00g", "role": "button", "label": "What's new"}
    row = parse_element('- row "comet-draft.txt" {"type":"row","collection":"C3"}')
    assert "ref" not in row and row["label"] == "comet-draft.txt" and row["collection"] == "C3"
    assert parse_element("result: verified") is None


def test_parse_receipt_reads_line_receipts():
    r = parse_receipt("snapshot", SNAPSHOT)
    assert r.ok and r.surface == "uia-7995998" and r.revision == 1 and r.kind == "snapshot"
    assert "u01:006" in r.refs
    a = parse_receipt("act", ACT)
    assert a.ok and a.revision == 5 and a.readback and a.readback[0]["enabled"] is True
    assert a.data["result_line"].startswith("verified")
    assert a.data["then"]["data"]["other_controls"][0]["ref"] == "u01:006"


def test_plain_json_receipts_are_unchanged():
    text = json.dumps({"surface": "ax-finder", "revision": 3, "kind": "snapshot", "data": {"items": [{"ref": "ax-finder:r3:ax1"}]}})
    r = parse_receipt("snapshot", text)
    assert r.payload == json.loads(text) and r.refs == ("ax-finder:r3:ax1",)


def test_short_refs_become_elements_on_the_current_surface():
    st = CompactState("Task: In Notepad, type hello and save.", "desktop")
    st.step = 1
    st.observe(parse_receipt("snapshot", SNAPSHOT), "snapshot")
    text = st.render()
    assert 'textbox "Text editor"' in text and 'menuitem "File"' in text
    el = next(e for e in st.elements.values() if e.name == "Text editor")
    assert el.surface == "uia-7995998" and el.ref == "u01:006" and el.revision == 1
    assert "type" in st.actions_for(el)
    st.step = 2
    st.observe(parse_receipt("act", ACT), "act")
    assert el.ref == "u01:006" and el.revision == 5 and el.value.startswith("Orbit checklist")


def test_find_rows_without_refs_are_kept_as_controls_or_skipped():
    st = CompactState("Task: Rename comet-draft.txt to comet-final.txt.", "desktop")
    st.step = 1
    st.observe(parse_receipt("find", FIND), "find")
    names = [e.name for e in st.elements.values()]
    assert "comet-draft.txt" in names


def test_act_changed_reads_uia_state_changes_and_record_diff():
    changed, detail = act_changed(parse_receipt("act", ACT), 1)
    assert changed and "Text editor" in detail
    unchanged, _ = act_changed(parse_receipt("act", NO_CHANGE), 5)
    assert unchanged is False


def test_act_decision_on_a_short_ref_translates_to_that_ref():
    st = CompactState("Task: In Notepad, type hello.", "desktop")
    st.step = 1
    st.observe(parse_receipt("snapshot", SNAPSHOT), "snapshot")
    st.render()
    el = next(e for e in st.elements.values() if e.name == "Text editor")
    d = Decision(op="act", target=el.eid, action="type", text="hello")
    validate(d, st)
    call = translate(d, st)
    assert call.tool == "act" and call.arguments["action"]["ref"] == "u01:006"


def test_platform_split_and_detection():
    assert split_platform("windows") == ("desktop", "windows")
    assert split_platform("desktop") == ("desktop", "")
    assert split_platform("web") == ("web", "")
    assert detect_desktop_os("", refs=["uia-15204544"]) == "windows"
    assert detect_desktop_os("Windows UIA refs look uia-h<handle>:r<revision>:<node>; shortcuts use CTRL/ALT") == "windows"
    assert detect_desktop_os("macOS AX refs look ax-<app>:r<revision>:<node>; shortcuts use CMD.") == "macos"
    assert detect_desktop_os("") == "macos"


def test_prompts_name_the_os_and_its_modifier():
    assert "Windows desktop" in system_prompt("desktop", "", "windows")
    assert "macOS desktop" in system_prompt("desktop", "")  # the measured macOS prompt is unchanged
    win = compact_system_prompt("desktop", "", "windows")
    assert "Windows desktop" in win and "CTRL+S" in win and "CMD+" not in win
    mac = compact_system_prompt("desktop", "")
    assert "macOS desktop" in mac and "CMD+S" in mac
    assert surface_label("web") == "web browser"


def test_chords_are_normalized_for_windows_only():
    assert normalize_chord("CMD+S", "windows") == "CTRL+S"
    assert normalize_chord("cmd + shift + s", "windows") == "CTRL+shift+s"
    assert normalize_chord("OPTION+F4", "windows") == "ALT+F4"
    assert normalize_chord("CMD+S", "macos") == "CMD+S"
    assert normalize_chord("CTRL+A", "windows") == "CTRL+A"


def test_other_windows_are_listed_and_inspect_switches_by_surface():
    st = CompactState("Task: copy the code into form.txt.", "desktop")
    st.step = 1
    receipt = SNAPSHOT.replace('"windows":[{"surface":"uia-7995998","title":"orbit-note.txt - Notepad","active":true}]',
                               '"windows":[{"surface":"uia-7995998","title":"orbit-note.txt - Notepad","active":true},'
                               '{"surface":"uia-222","title":"form.txt - Notepad++"},{"surface":"uia-65754","title":"Taskbar"}]')
    st.observe(parse_receipt("snapshot", receipt), "snapshot")
    text = st.render()
    assert '"form.txt - Notepad++"' in text and "Taskbar" not in text
    call = translate(Decision(op="inspect", text="form.txt - Notepad++"), st)
    assert call.tool == "open" and call.arguments == {"destination": "uia-222"}


def _win_state(goal: str) -> CompactState:
    st = CompactState(goal, "desktop", server_ops=["click", "type", "select", "rename", "read_text", "new_folder", "key",
                                                   "menu", "context_menu", "expand", "scroll"])
    st.desktop_os = "windows"
    st.step = 1
    return st


REALIASED = SNAPSHOT.replace('"revision":1', '"revision":2').replace("u01:006", "u01:00k").replace(
    'u01:01w option "comet-draft.txt"\n', "")


def test_realiased_nodes_keep_their_element_id_and_vanished_ones_drop():
    st = _win_state("Task: In Notepad, type hello.")
    st.observe(parse_receipt("snapshot", SNAPSHOT), "snapshot")
    editor = next(e for e in st.elements.values() if e.name == "Text editor")
    eid = editor.eid
    st.step = 2
    st.observe(parse_receipt("snapshot", REALIASED), "snapshot")
    again = next(e for e in st.elements.values() if e.name == "Text editor")
    assert again.eid == eid and again.ref == "u01:00k"
    assert not any(e.name == "comet-draft.txt" for e in st.elements.values())  # no longer listed: dropped


def test_windows_items_rename_and_editors_read_text():
    st = _win_state("Task: Rename comet-draft.txt to comet-final.txt.")
    st.observe(parse_receipt("snapshot", SNAPSHOT), "snapshot")
    st.render()
    item = next(e for e in st.elements.values() if e.name == "comet-draft.txt")
    assert "rename" in st.legal(item) and "type" not in st.legal(item)
    call = translate(Decision(op="act", target=item.eid, action="rename", text="comet-final.txt"), st)
    assert call.arguments["action"] == {"op": "rename", "ref": "u01:01w", "name": "comet-final.txt"}
    editor = next(e for e in st.elements.values() if e.name == "Text editor")
    assert "read_text" in st.legal(editor)
    assert "new_folder" in st.global_actions()
    folder = translate(Decision(op="act", action="new_folder", text="Archive"), st)
    assert folder.arguments["action"] == {"op": "new_folder", "name": "Archive"}
    mac = CompactState("Task: Rename it.", "desktop", server_ops=["click", "type", "select", "rename", "new_folder"])
    mac.step = 1
    mac.observe(parse_receipt("snapshot", SNAPSHOT), "snapshot")
    mac_item = next(e for e in mac.elements.values() if e.name == "comet-draft.txt")
    assert "rename" not in mac.legal(mac_item) and "new_folder" not in mac.global_actions()  # macOS unchanged


def test_retyping_text_a_field_already_holds_is_rejected():
    import pytest
    from grounder_planner.decisions import DecisionError
    from grounder_planner.state import Effect

    st = _win_state("Task: type hello.")
    st.observe(parse_receipt("snapshot", SNAPSHOT), "snapshot")
    st.render()
    editor = next(e for e in st.elements.values() if e.name == "Text editor")
    editor.value = "hello"
    st.add_effect(Effect(1, "act type", "changed", "", st.surface, 1, editor.key, "type"))
    with pytest.raises(DecisionError) as exc:
        validate(Decision(op="act", target=editor.eid, action="type", text="hello"), st)
    assert exc.value.code == "already_typed"
    validate(Decision(op="act", target=editor.eid, action="type", text="hello world"), st)


def test_read_text_lines_become_citable_facts():
    st = _win_state("Task: report the total.")
    n = st.add_text_facts("uia-1", "Paper 12.50\r\nInk 3.25\n\nTape 1.00")
    assert n == 3
    facts = sorted(e.name for e in st.elements.values() if e.is_fact)
    assert facts == ["line 1: Paper 12.50", "line 2: Ink 3.25", "line 4: Tape 1.00"]
    assert st.value_in_receipts("Ink 3.25")


def test_windows_prompt_describes_its_composite_ops_only_on_windows():
    win, mac = compact_system_prompt("desktop", "", "windows"), compact_system_prompt("desktop", "")
    assert "Windows conventions" in win and "new_folder" in win and "copy_to" in win
    assert "new_folder" not in mac and "macOS conventions" in mac and "CMD+SHIFT+G" in mac


def test_rename_to_the_current_name_is_rejected_and_app_names_in_titles_resolve():
    import pytest
    from grounder_planner.decisions import DecisionError

    st = _win_state("Task: In File Explorer, rename comet-draft.txt to comet-final.txt.")
    st.observe(parse_receipt("snapshot", SNAPSHOT.replace("comet-draft.txt", "comet-final.txt")
                             .replace("orbit-note.txt - Notepad", "explorer-rename - File Explorer")), "snapshot")
    st.render()
    unresolved = [c.value for c in st.unresolved()]
    assert "File Explorer" not in unresolved and "comet-final.txt" not in unresolved  # the window; the new name shown
    item = next(e for e in st.elements.values() if e.name == "comet-final.txt")
    with pytest.raises(DecisionError) as exc:
        validate(Decision(op="act", target=item.eid, action="rename", text="comet-final.txt"), st)
    assert exc.value.code == "already_named"


def test_handback_done_ends_a_single_run_ask_or_stop():
    import asyncio
    from types import SimpleNamespace

    from grounder_planner.cli import handback_result, report_handback

    assert handback_result("asked", "Which budget file, north or south") == {"blocked": "Which budget file, north or south?"}
    assert handback_result("stopped", "plan.txt is not in the folder") == {"blocked": "plan.txt is not in the folder"}
    assert handback_result("done", "x") is None

    calls = []

    class Client:
        tools = {"done": object()}

        async def call(self, name, args):
            calls.append((name, args))
            return SimpleNamespace(error=None)

    class T:
        def __init__(self):
            self.rows = []

        def write(self, kind, **kw):
            self.rows.append(kind)

    result = SimpleNamespace(outcome="asked", handback="Which one?", done_args={})
    assert asyncio.run(report_handback(Client(), result, T()))
    assert calls == [("done", {"result": {"blocked": "Which one?"}})]
    result = SimpleNamespace(outcome="done", handback="", done_args={})
    assert not asyncio.run(report_handback(Client(), result, T()))
    no_done = Client()
    no_done.tools = {}
    assert not asyncio.run(report_handback(no_done, SimpleNamespace(outcome="stopped", handback="x", done_args={}), T()))


def _copy_state():
    st = CompactState("Task: copy comet-draft.txt into reports.", "desktop",
                      server_ops=["click", "type", "select", "rename", "read_text", "copy_files", "move_files", "key"])
    st.desktop_os = "windows"
    st.step = 1
    st.observe(parse_receipt("snapshot", SNAPSHOT), "snapshot")
    st.render()
    return st


def test_copy_and_move_go_through_the_composite_transfer_ops():
    st = _copy_state()
    item = next(e for e in st.elements.values() if e.name == "comet-draft.txt")
    assert {"copy_to", "move_to"} <= set(st.legal(item))
    call = translate(Decision(op="act", target=item.eid, action="copy_to", text="reports\\"), st)
    assert call.arguments["action"] == {"op": "copy_files", "names": ["comet-draft.txt"], "destination": "reports"}
    move = translate(Decision(op="act", target=item.eid, action="move_to", text="archive"), st)
    assert move.arguments["action"]["op"] == "move_files"


def test_spilled_json_is_cut_from_find_text():
    from grounder_planner.decisions import clean_query

    assert clean_query("onyx-summary.txt}}```json {") == "onyx-summary.txt"
    assert clean_query("[metrics] port number}}") == "[metrics] port number"
    assert clean_query("plain words") == "plain words"
    st = _copy_state()
    call = translate(Decision(op="query", query={"find": "comet}}```json {"}), st)
    assert call.arguments == {"text": "comet"}


def test_a_count_over_cited_items_is_a_supported_answer():
    import pytest
    from grounder_planner.decisions import DecisionError

    st = _copy_state()
    st.answer_expected = True
    ids = [e.eid for e in st.elements.values()][:3]
    validate(Decision(op="finish", answer="3", evidence=ids), st)  # counted over three cited items
    with pytest.raises(DecisionError) as exc:
        validate(Decision(op="finish", answer="blue", evidence=ids), st)
    assert exc.value.code == "unsupported_answer"


def test_an_action_that_failed_twice_is_counted():
    from grounder_planner.state import Effect

    st = _copy_state()
    st.add_effect(Effect(1, "act e3 rename 'x'", "failed", "action_failed"))
    st.add_effect(Effect(2, "act e3 rename 'x'", "failed", "action_failed"))
    st.add_effect(Effect(3, "act e3 rename 'y'", "changed", ""))
    assert st.failed_times("act e3 rename 'x'") == 2 and st.failed_times("act e3 rename 'y'") == 0


def test_read_text_of_reads_the_step_text():
    from grounder_planner.compact import read_text_of

    receipt = parse_receipt("act", '{"surface":"uia-1","revision":4,"kind":"act","data":{"steps":[{"op":"read_text",'
                                   '"text":"Station: Harbor\\rOwner: Finley\\r"}],"record_diff":{"changed":false}}}\n')
    assert read_text_of(receipt) == "Station: Harbor\rOwner: Finley\r"


def test_the_open_editor_is_read_once_before_the_first_decision():
    import asyncio

    from grounder_planner.compact import CompactSession
    from grounder_planner.session import Limits, Trace

    READ = ('{"surface":"uia-7995998","revision":1,"kind":"act","data":{"steps":[{"op":"read_text",'
            '"text":"[server]\\nport = 4821\\n"}],"record_diff":{"changed":false}}}\n')
    calls = []

    class Tool:
        description, schema = "", {}

    class Client:
        tools = {name: Tool() for name in ("snapshot", "act", "find", "done")}
        instructions = ""
        server_info = {}

        async def call(self, name, args=None):
            calls.append((name, args))
            return parse_receipt(name, SNAPSHOT if name == "snapshot" else READ if name == "act" else
                                 '{"done":true}')

    class Provider:
        def chat(self, messages, tools, **kw):
            from grounder_planner.providers.base import ProviderTurn
            assert "line 2: port = 4821" in messages[-1]["content"]
            return ProviderTurn(content='{"op": "finish", "answer": "4821", "evidence": [], "reason": "read"}')

        def describe(self):
            return {}

    session = CompactSession(Client(), Provider(), "Task: report the port in [server].", "desktop",
                             Limits(max_turns=3, max_wall_seconds=30), Trace(None), desktop_os="windows")
    asyncio.run(session.run())
    reads = [c for c in calls if c[0] == "act"]
    assert reads == [("act", {"action": {"op": "read_text", "ref": "u01:006"}})]


def test_only_document_editors_are_read_automatically():
    from types import SimpleNamespace

    from grounder_planner.compact import is_document_editor

    assert is_document_editor(SimpleNamespace(name="Text editor", role="textbox"), "notes.txt - Notepad")
    assert is_document_editor(SimpleNamespace(name="", role="document"), "gate.txt - Notepad++")
    assert not is_document_editor(SimpleNamespace(name="Search Box", role="textbox"), "crew - File Explorer")
    assert not is_document_editor(SimpleNamespace(name="Address band", role="textbox"), "crew - File Explorer")
    assert not is_document_editor(SimpleNamespace(name="", role="textbox"), "crew - File Explorer")


EXPLORER_SNAP = json.dumps({"surface": "uia-5", "revision": 1, "kind": "snapshot", "data": {
    "surface": {"id": "uia-5", "title": "work - File Explorer"}, "current_folder": "C:\\work",
    "collections": [{"name": "Items View", "handle": "C2", "kind": "list", "fields": ["Name", "Size"]}],
    "other_controls": [{"ref": "u01:02q", "role": "button", "label": "Paste"}]}})
EXPLORER_ROWS = json.dumps({"surface": "uia-5", "revision": 1, "kind": "read_rows", "data": {
    "collection": "list-2", "headers": ["name", "size"], "row_count": 2,
    "rows": [["onyx-summary.txt", 48], ["reports", None]]}})


def test_explorer_rows_without_refs_are_file_items_that_copy_by_name():
    st = CompactState("Task: copy onyx-summary.txt into reports, then 2024.", "desktop",
                      server_ops=["click", "type", "select", "key", "copy_files", "move_files", "select_files"])
    st.desktop_os = "windows"
    st.step = 1
    st.observe(parse_receipt("snapshot", EXPLORER_SNAP), "snapshot")
    st.observe(parse_receipt("read_rows", EXPLORER_ROWS), "read_rows")
    st.observe(parse_receipt("snapshot", EXPLORER_SNAP), "snapshot")  # a later full listing keeps the file rows
    out = st.render()
    item = next(e for e in st.elements.values() if e.name == "onyx-summary.txt")
    assert f'{item.eid} file "onyx-summary.txt"' in out and st.legal(item) == ["copy_to", "move_to"]
    one = translate(Decision(op="act", target=item.eid, action="copy_to", text="reports"), st)
    assert one.arguments["action"] == {"op": "copy_files", "names": ["onyx-summary.txt"], "destination": "reports"}
    nested = translate(Decision(op="act", target=item.eid, action="copy_to", text="reports\\2024"), st)
    assert nested.macro == "nested_copy" and nested.arguments["actions"] == [
        {"op": "select_files", "names": ["onyx-summary.txt"]}, {"op": "key", "chord": "CTRL+C"}]
    # another folder's listing drops this folder's files
    st.observe(parse_receipt("snapshot", EXPLORER_SNAP.replace("C:\\\\work", "C:\\\\work\\\\reports")), "snapshot")
    assert st.current_folder == "C:\\work\\reports"
    assert not any(e.role == "file" for e in st.elements.values())
