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
