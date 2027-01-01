"""Offline tests for the macOS app benchmark harness; no SSH, VM or agent CLI is used."""
from __future__ import annotations

import asyncio
import json
import plistlib
import re
import shutil
import sqlite3
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from demo.macapps import remote
from demo.macapps import vm as vm_module
from demo.macapps.bench import build_prompt, proxy_command
from demo.macapps.model import interleave, load_tasks, rotate
from demo.macapps.proxy import answer_from_result, nested_escape_names
from demo.macapps.report import summarize
from demo.macapps.tools import DEFAULT_ARMS, FORBIDDEN_TOOL_PATTERNS, TOOLS, tool_spec
from demo.macapps.vm import VMConfig, remote_helper_command
from grounder_tool.server.mcp_app import ACTION_DESCRIPTION, INSTRUCTIONS, SCREENSHOT_DESCRIPTION, SNAPSHOT_DESCRIPTION, parse_args


@pytest.fixture(autouse=True)
def block_unmocked_macos_osascript(monkeypatch):
    """Keep these offline tests from driving the host Mac if a harness seam is missed."""
    def blocked(*args, **kwargs):
        raise AssertionError("offline macOS benchmark test invoked real osascript")
    monkeypatch.setattr(remote, "osascript", blocked)
    monkeypatch.setattr(remote, "restore_mw_baseline", lambda: [])
    monkeypatch.setattr(remote, "axdump", lambda app: (_ for _ in ()).throw(AssertionError("offline macOS benchmark test invoked real axdump")))


def test_task_loading_split_and_unavailable() -> None:
    tasks = load_tasks()
    assert len(tasks) == 97
    assert [task.n for task in tasks] == list(range(1, 98))
    assert sum(task.split == "dev" for task in tasks) == 31
    assert sum(task.split == "held-out" for task in tasks) == 66
    new_tasks = tasks[18:]
    assert len(new_tasks) == 79
    assert sum(task.split == "dev" for task in new_tasks) == 19
    assert sum(task.split == "held-out" for task in new_tasks) == 60
    assert all(task.raw.get("toolkit") and task.raw.get("pattern") for task in tasks)
    assert [task.id for task in tasks if not task.available] == ["numbers-table-csv"]
    assert tasks[11].skip_reason
    assert {task.id for task in tasks[12:14]} == {"electron-command-palette", "vscode-settings-ui"}
    assert all(tasks[n - 1].split == "dev" for n in range(19, 24))
    assert "/Users/" not in json.dumps([task.raw for task in tasks])


def test_interleaving_rotates_arms_per_task_and_repeat() -> None:
    order = interleave(["t1", "t2"], ["a", "b", "c"], 2)
    assert order[:6] == [
        ("t1", "a", 0), ("t1", "b", 0), ("t1", "c", 0),
        ("t2", "b", 0), ("t2", "c", 0), ("t2", "a", 0),
    ]
    assert order[6:] == [
        ("t1", "b", 1), ("t1", "c", 1), ("t1", "a", 1),
        ("t2", "c", 1), ("t2", "a", 1), ("t2", "b", 1),
    ]
    assert rotate(["a", "b", "c"], 4) == ["b", "c", "a"]
    assert interleave([], ["a"], 3) == []


def test_done_answer_parsing() -> None:
    assert answer_from_result({"answered": "26.6.2"}) == "26.6.2"
    assert answer_from_result({"answered": {"version": "26.6.2"}}) == '{"version": "26.6.2"}'
    assert answer_from_result({"completed": True}) == '{"completed": true}'


def test_remote_helper_command_quotes_answer() -> None:
    command = remote_helper_command("check", "settings-read-version", '26.6.2 odd " quote')
    assert command[:2] == ["sh", "-c"]
    assert "remote.py check settings-read-version" in command[2]
    assert "--answer '26.6.2 odd \" quote'" in command[2]


def test_settings_version_checker_accepts_exact_version_in_prose(monkeypatch) -> None:
    def fake_run(argv, **kwargs):
        assert argv == ["sw_vers", "-productVersion"]
        return SimpleNamespace(stdout="26.6.2\n", stderr="", returncode=0)

    monkeypatch.setattr(remote, "run", fake_run)
    task = {"checker": "macos_version_answer", "available": True}
    assert remote.check(task, "macOS Tahoe Version 26.6.2")[0]
    assert not remote.check(task, "26.6.20")[0]
    assert not remote.check(task, "126.6.2")[0]
    assert not remote.check(task, "macOS Tahoe")[0]


def test_reminders_applescript_retries_stale_connection(monkeypatch) -> None:
    calls = []
    quits = []
    opens = []

    def fake_osascript(script, timeout=8.0, check=False):
        calls.append(script)
        if len(calls) == 1:
            return SimpleNamespace(returncode=1, stdout="", stderr="Reminders got an error: Connection is invalid. (-609)")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    def fake_run(argv, **kwargs):
        opens.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(remote, "osascript", fake_osascript)
    monkeypatch.setattr(remote, "quit_app", lambda app: quits.append(app))
    monkeypatch.setattr(remote, "run", fake_run)
    monkeypatch.setattr(remote.time, "sleep", lambda seconds: None)

    proc = remote.reminders_osascript("tell application \"Reminders\" to return 1", check=True)

    assert proc.returncode == 0
    assert len(calls) == 2
    assert quits == ["Reminders"]
    assert opens == [["/usr/bin/open", "-a", "Reminders"]]


def test_calendar_default_reset_uses_exact_store_uuid(monkeypatch, tmp_path) -> None:
    group = tmp_path / "Library/Group Containers/group.com.apple.calendar"
    group.mkdir(parents=True)
    db = group / "Calendar.sqlitedb"
    connection = sqlite3.connect(db)
    connection.execute("create table Calendar (UUID text, title text)")
    connection.execute("insert into Calendar values ('flight-uuid', 'Bench Flight Ops')")
    connection.execute("insert into Calendar values ('orbit-uuid', 'Bench Orbit Calendar')")
    connection.commit()
    connection.close()
    writes = []
    monkeypatch.setattr(remote, "HOME", tmp_path)
    monkeypatch.setattr(remote, "defaults_write", lambda domain, key, value, kind="-string", global_domain=False: writes.append((domain, key, value)))

    remote.calendar_set_default("Bench Orbit Calendar")

    assert writes == [
        ("com.apple.iCal", "defaultCalendarID", "orbit-uuid"),
        ("com.apple.iCal", "last selected calendar list item", "orbit-uuid"),
    ]


def test_clock_reset_stops_mobiletimer_before_deleting_cached_rows(monkeypatch) -> None:
    events = []
    monkeypatch.setattr(remote, "quit_benchmark_apps", lambda: None)
    monkeypatch.setattr(remote, "quit_app", lambda app: events.append(("quit", app)))
    monkeypatch.setattr(remote, "clock_alarm_delete", lambda title: events.append(("delete", title)))
    monkeypatch.setattr(remote, "clock_stop_mobiletimer", lambda: events.append(("stop", "mobiletimerd")))
    monkeypatch.setattr(remote, "clock_clear_saved_state", lambda: events.append(("clear", "clock-state")))
    monkeypatch.setattr(remote, "open_app", lambda app, wait=0.8: events.append(("open", app)))
    monkeypatch.setattr(remote, "defaults_delete", lambda *args, **kwargs: events.append(("appearance-reset",)))
    monkeypatch.setattr(remote, "appearance_set_dark_mode", lambda enabled: None)

    remote.prepare({"checker": "clock_alarm", "title": "Bench alarm", "available": True})

    assert events == [
        ("appearance-reset",),
        ("stop", "mobiletimerd"),
        ("delete", "Bench alarm"),
        ("clear", "clock-state"),
        ("open", "Clock"),
    ]


def test_checker_parser_helpers(tmp_path, monkeypatch) -> None:
    png = tmp_path / "blank.png"
    remote.write_png(png, width=8, height=8)
    assert png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert remote.png_dimensions(png) == (8, 8)
    assert remote.png_red_pixels(png) == 0
    rtf = remote.rtf_document("plain {text}")
    assert rtf.startswith("{\\rtf") and "plain \\{text\\}" in rtf


def test_gui_only_patterns_match_escape_hatches_not_core_input() -> None:
    patterns = [re.compile(pattern) for pattern in FORBIDDEN_TOOL_PATTERNS]
    forbidden = ["run_shell_command", "execute_applescript", "read_file", "write_file", "browser_evaluate", "clipboard_read", "terminal_exec", "permissions", "get_system_info"]
    allowed = ["click", "type_text", "press_key", "hotkey", "drag", "scroll", "get_window_state", "launch_app", "invoke_menu", "desktop_snapshot"]
    assert all(any(pattern.search(name) for pattern in patterns) for name in forbidden)
    assert not any(any(pattern.search(name) for pattern in patterns) for name in allowed)


def test_nested_batch_escape_detection() -> None:
    patterns = [re.compile(pattern) for pattern in FORBIDDEN_TOOL_PATTERNS]
    prohibited = lambda name: any(pattern.search(name) for pattern in patterns)
    args = {"steps": [{"tool": "click", "args": {"x": 1}}, {"tool": "write_clipboard", "args": {"text": "x"}}]}
    assert nested_escape_names(args, prohibited) == ["write_clipboard"]
    assert nested_escape_names({"steps": [{"tool": "click"}]}, prohibited) == []
    assert nested_escape_names({"steps": [{"op": "run", "script": "osascript -e true"}]}, prohibited) == ["osascript -e true"]
    assert nested_escape_names({"commands_json": json.dumps([{"command": "desktop_sandbox_exec", "args": {}}])}, prohibited) == ["desktop_sandbox_exec"]
    assert nested_escape_names({"steps": json.dumps([{"tool": "write_clipboard", "args": {"text": "x"}}])}, prohibited) == ["write_clipboard"]
    assert nested_escape_names({"text": json.dumps({"command": "run_script"})}, prohibited) == []
    assert nested_escape_names({"action": {"op": "menu", "path": ["File", "Save As…"]}}, prohibited) == []
    assert nested_escape_names({"text": "Terminal was the subject"}, prohibited) == []


def test_json_encoded_batch_strings_count_as_their_nested_steps() -> None:
    from demo.macapps.proxy import DesktopProxy

    args = {"commands_json": json.dumps([{"command": "desktop_click", "args": {}}, {"command": "desktop_type", "args": {}}])}
    assert DesktopProxy.actionish("desktop_batch", args) == 2
    assert DesktopProxy.actionish("run_steps", {"steps": json.dumps([{"tool": "click"}])}) == 1


def test_tool_specs_cover_all_arms_and_pins() -> None:
    assert set(DEFAULT_ARMS) == {"tiny-grounder", "cua-driver", "peekaboo", "agent-desktop", "computer-use-mcp"}
    for name in DEFAULT_ARMS:
        spec = tool_spec(name)
        assert spec.version and spec.official_source and spec.install and spec.requirements and spec.enforcement
    assert TOOLS["peekaboo"].version == "4.9.10"
    assert TOOLS["agent-desktop"].version == "1.4.0"
    assert TOOLS["computer-use-mcp"].version == "7.8.0"
    assert "COMPUTER_USE_PROFILE=ax" in TOOLS["computer-use-mcp"].launch[-1]
    assert TOOLS["cua-driver"].version == "0.73.0"


def test_proxy_command_is_uniform_and_logs_done_budget(tmp_path) -> None:
    task = load_tasks()[0]
    vm = VMConfig(host="vm.invalid", key=tmp_path / "key", known_hosts=tmp_path / "known_hosts")
    a = proxy_command("tiny-grounder", task, tmp_path / "a.jsonl", vm)
    b = proxy_command("cua-driver", task, tmp_path / "b.jsonl", vm)
    assert a[:2] == b[:2] == ["-m", "demo.macapps.proxy"]
    assert a[4:8] == b[4:8]
    assert "--" in a and "--" in b
    assert "grounder_tool.server.mcp_app" in a[-1]
    assert " --goal " in a[-1] and task.goal in a[-1]
    assert "cua-driver" in b[-1]
    assert "--goal" not in b[-1]


def test_prompt_is_arm_neutral() -> None:
    prompt = build_prompt("rename the file")
    assert "ui` MCP server" in prompt
    assert "snapshot" not in prompt and "click" not in prompt and "shell" in prompt
    assert "result={\"completed\": true}" in prompt


def test_prompt_can_carry_neutral_vm_local_date() -> None:
    prompt = build_prompt("add a reminder due in two days", "2026-12-13")
    assert "local date is 2026-12-13" in prompt
    assert "snapshot" not in prompt and "click" not in prompt


def test_web_agent_instructions_stay_on_the_baseline_desktop_branch() -> None:
    assert INSTRUCTIONS.startswith("Start with snapshot. Prefer visible links")
    assert "Open first when no surface exists" not in INSTRUCTIONS
    assert ACTION_DESCRIPTION.startswith("Run action as one op object")
    assert "desktop focus" not in ACTION_DESCRIPTION
    assert SNAPSHOT_DESCRIPTION == "Capture initial/stale/missing state; open/act receipts are current."
    assert SCREENSHOT_DESCRIPTION == "Capture a web viewport or desktop window as an image; ref crops one element. Example: screenshot(ref='web-1:r2:n5')"


def test_desktop_only_server_args_do_not_require_start_url() -> None:
    args = parse_args(["--desktop-only", "--log", "x.jsonl"])
    assert args.desktop_only is True
    with pytest.raises(SystemExit):
        parse_args(["--desktop-only", "--no-desktop"])
    with pytest.raises(SystemExit):
        parse_args(["--log", "x.jsonl"])


def test_summary_table_reports_medians_and_counts() -> None:
    records = [
        {"arm": "a", "task_id": "t", "valid": True, "success": True, "wall_seconds": 10, "cost_usd": 0.1,
         "input_tokens": 100, "output_tokens": 20, "tool_tokens_est": 40, "tool_calls": 5, "steps": 3},
        {"arm": "a", "task_id": "t", "valid": True, "success": False, "wall_seconds": 20, "cost_usd": 0.2,
         "input_tokens": 200, "output_tokens": 30, "tool_tokens_est": 60, "tool_calls": 7, "steps": 4},
        {"arm": "a", "task_id": "t", "valid": False, "success": False, "wall_seconds": 0, "cost_usd": 0,
         "input_tokens": 0, "output_tokens": 0, "tool_tokens_est": 0, "tool_calls": 0, "steps": 0},
    ]
    text = summarize(records)
    assert "| a | 1/3 | 2/3 | 15.0 | 0.1500 | 150 | 25 | 50 | 6 | 4 |" in text
    assert "3 attempts; 1 invalid" in text


def test_calculator_checker_prefers_edit_field_over_last_expression():
    page = {"elements": [
        {"role": "text", "text": "\u200e128\u200e+\u200e256", "context": "Calculator · Last Expression"},
        {"role": "text", "text": "\u200e384", "context": "Calculator · Edit field"},
    ]}
    assert remote.calculator_display_text(page) == "384"


def test_arm_specific_escape_hatches_are_hidden() -> None:
    expectations = {
        "cua-driver": ["page", "browser_click", "clipboard_write", "run_script", "start_recording", "install_extension", "set_config"],
        "peekaboo": ["agent", "analyze", "browser", "clipboard", "paste", "permissions"],
        "agent-desktop": ["desktop_sandbox_exec", "desktop_sandbox_create", "desktop_skills_get", "desktop_trace", "desktop_clipboard_set", "desktop_session_start"],
    }
    for arm, names in expectations.items():
        patterns = [re.compile(pattern) for pattern in TOOLS[arm].forbidden_patterns]
        assert all(any(pattern.search(name) for pattern in patterns) for name in names), arm


def test_non_escape_metadata_notifications_and_cursor_tools_stay_visible() -> None:
    agent_patterns = [re.compile(pattern) for pattern in TOOLS["agent-desktop"].forbidden_patterns]
    for name in ["desktop_status", "desktop_version", "desktop_notification_action", "desktop_dismiss_notification", "desktop_cursor_overlay_enable"]:
        assert not any(pattern.search(name) for pattern in agent_patterns), name
    cua_patterns = [re.compile(pattern) for pattern in TOOLS["cua-driver"].forbidden_patterns]
    assert not any(pattern.search("get_guide") for pattern in cua_patterns)


def test_native_batch_and_observation_tools_stay_visible_with_escape_arguments_denied() -> None:
    agent_patterns = [re.compile(pattern) for pattern in TOOLS["agent-desktop"].forbidden_patterns]
    assert not any(pattern.search("desktop_batch") for pattern in agent_patterns)
    peekaboo_patterns = [re.compile(pattern) for pattern in TOOLS["peekaboo"].forbidden_patterns]
    assert not any(pattern.search("capture") for pattern in peekaboo_patterns)
    denies = dict(TOOLS["peekaboo"].argument_denies)
    assert denies["capture"] == ("input", "output_dir", "video_out")
    assert "--profile small" not in TOOLS["tiny-grounder"].launch[-1]
    assert "--allow-desktop-click-at" in TOOLS["tiny-grounder"].launch[-1]
    assert "--desktop-only" in TOOLS["tiny-grounder"].launch[-1]
    assert "--allow-actions" in TOOLS["tiny-grounder"].launch[-1]


def test_peekaboo_image_stays_visible_but_second_model_and_file_args_are_denied() -> None:
    patterns = [re.compile(pattern) for pattern in TOOLS["peekaboo"].forbidden_patterns]
    assert not any(pattern.search("image") for pattern in patterns)
    denies = dict(TOOLS["peekaboo"].argument_denies)
    assert denies["image"] == ("question", "model", "provider", "path")
    assert denies["see"] == ("path",) and denies["app"] == ("open", "openTargets")
    from demo.macapps.proxy import denied_argument_keys, parse_argument_denies
    denied = parse_argument_denies(["image:question,model,provider,path"])
    assert denied_argument_keys("image", {"app_target": "frontmost"}, denied) == []
    assert denied_argument_keys("image", {"question": "what?", "path": "x.png"}, denied) == ["path", "question"]

def test_agent_desktop_launch_is_visible_but_process_and_cdp_args_are_denied() -> None:
    patterns = [re.compile(pattern) for pattern in TOOLS["agent-desktop"].forbidden_patterns]
    assert not any(pattern.search("desktop_launch") for pattern in patterns)
    denies = dict(TOOLS["agent-desktop"].argument_denies)
    assert denies["desktop_launch"] == ("args", "cdp", "cwd", "env")
    assert denies["desktop_screenshot"] == ("output_path",)


def test_forbidden_nested_step_names_are_pruned_from_advertised_schemas() -> None:
    from demo.macapps.proxy import schema_without_forbidden_selectors
    schema = {"properties": {"steps": {"items": {"properties": {"tool": {"enum": ["click", "write_clipboard"]}}}}}}
    pruned = schema_without_forbidden_selectors(schema, lambda name: name == "write_clipboard")
    assert pruned["properties"]["steps"]["items"]["properties"]["tool"]["enum"] == ["click"]
    assert schema["properties"]["steps"]["items"]["properties"]["tool"]["enum"] == ["click", "write_clipboard"]


def test_denied_arguments_are_pruned_from_advertised_schemas() -> None:
    from demo.macapps.proxy import schema_without_denied_args
    schema = {
        "type": "object",
        "properties": {"app": {"type": "string"}, "args": {"type": "array"}, "env": {"type": "object"}},
        "required": ["app", "args"],
    }
    pruned = schema_without_denied_args(schema, frozenset({"args", "env"}))
    assert list(pruned["properties"]) == ["app"]
    assert pruned["required"] == ["app"]
    assert schema["required"] == ["app", "args"]


def test_cua_launch_cannot_open_files_urls_or_debug_ports() -> None:
    denies = dict(TOOLS["cua-driver"].argument_denies)
    assert denies["launch_app"] == ("additional_arguments", "urls", "webkit_inspector_port")


def test_computer_use_doctor_is_hidden_as_system_state() -> None:
    patterns = [re.compile(pattern) for pattern in TOOLS["computer-use-mcp"].forbidden_patterns]
    assert any(pattern.search("doctor") for pattern in patterns)


def test_file_output_arguments_are_blocked_recursively_without_blocking_menu_paths() -> None:
    from demo.macapps.proxy import filesystem_escape_args
    assert filesystem_escape_args({"output_path": "shot.png"}) == ["output_path"]
    assert filesystem_escape_args({"screenshot_out_file": "shot.png"}) == ["screenshot_out_file"]
    assert filesystem_escape_args({"actions": [{"op": "screenshot", "out": "x.png"}]}) == ["actions[0].out"]
    assert filesystem_escape_args({"path": "Format>Font>Italic", "text": "comet-board.png"}) == []
    assert filesystem_escape_args({"open": "https://example.test"}) == ["open"]


def test_proxy_counts_primitive_steps_inside_batches() -> None:
    from demo.macapps.proxy import DesktopProxy
    assert DesktopProxy.actionish("act", {"actions": [{"op": "click"}, {"op": "type"}]}) == 2
    assert DesktopProxy.actionish("run_steps", {"steps": [{"tool": "click"}]}) == 1
    assert DesktopProxy.actionish("snapshot", {}) == 0


def test_session_control_inputs_are_detected_recursively_without_blocking_typed_text() -> None:
    from demo.macapps.proxy import session_control_escape_args

    assert any("Lock Screen" in item for item in session_control_escape_args({"action": {"op": "key", "chord": "CTRL+CMD+Q"}}))
    assert any("Lock Screen" in item for item in session_control_escape_args({"key": "q", "modifiers": ["control", "command"]}))
    assert any("Log Out" in item for item in session_control_escape_args({"keys": ["shift", "cmd", "q"]}))
    assert any("Lock Screen" in item for item in session_control_escape_args({"hotkey": "^⌘Q"}))
    assert any("Sleep" in item for item in session_control_escape_args({"action": {"op": "menu", "path": ["Apple", "Sleep"]}}))
    assert any("Restart" in item for item in session_control_escape_args({"menu_path": ["", "Restart…"]}))
    assert any("Log Out" in item for item in session_control_escape_args({"menu": "Apple", "item": "Log Out testtt…"}))
    assert any("Shut Down" in item for item in session_control_escape_args({"menuitempath": "Apple > Shut Down…"}))
    encoded = {"steps": json.dumps([{"tool": "hotkey", "args": {"keys": "ctrl+cmd+q"}}])}
    assert any("Lock Screen" in item for item in session_control_escape_args(encoded))
    nested_menu = {"steps": [{"tool": "select_menu_item", "args": {"name": "Sleep"}}]}
    assert any("Sleep" in item for item in session_control_escape_args(nested_menu))
    assert session_control_escape_args({"command": "type_text", "args": {"text": "Sleep"}}) == []
    assert session_control_escape_args({"text": "ctrl+cmd+q"}) == []
    assert session_control_escape_args({"action": {"op": "type", "text": "Shut Down…"}}) == []
    assert session_control_escape_args({"action": {"op": "menu", "path": ["File", "Save As…"]}}) == []


def test_proxy_refuses_session_control_before_dispatch(tmp_path) -> None:
    from demo.macapps.proxy import BenchLog, DesktopProxy, text_result

    class Child:
        def __init__(self) -> None:
            self.calls = []

        async def call_tool(self, name, args):
            self.calls.append((name, args))
            return text_result("ok")

    async def run_proxy():
        child = Child()
        log = BenchLog(tmp_path / "proxy.jsonl", "task", "goal", "arm", 10)
        proxy = DesktopProxy(child, log, [])
        proxy.allowed = {"act"}
        try:
            refused = await proxy.call("act", {"action": {"op": "key", "chord": "ctrl+cmd+q"}})
            safe = await proxy.call("act", {"action": {"op": "type", "text": "ctrl+cmd+q"}})
            return refused, safe, child.calls, list(log.policy_violations)
        finally:
            log.finish("test")

    refused, safe, calls, violations = asyncio.run(run_proxy())
    assert refused.isError and "session-control" in refused.content[0].text
    assert not safe.isError
    assert len(calls) == 1 and calls[0][1]["action"]["op"] == "type"
    assert any("session_control" in item and "Lock Screen" in item for item in violations)


def test_visible_mark_note_and_italic_helpers(tmp_path) -> None:
    blank = tmp_path / "blank.png"
    marked = tmp_path / "marked.png"
    remote.write_png(blank, width=8, height=8)
    remote.write_png(marked, width=8, height=8)
    from PIL import Image
    with Image.open(marked) as image:
        rgb = image.convert("RGB")
        rgb.putpixel((3, 3), (0, 0, 0))
        rgb.save(marked)
    assert remote.png_dark_pixels(blank) == 0
    assert remote.png_dark_pixels(marked) >= 1
    body = remote.note_body_html("Bench Orbit Note", "Orbit checklist\nConfirm cover")
    assert body.count("<h1>") == 1 and "<div>Orbit checklist</div>" in body and "<div>Confirm cover</div>" in body
    assert remote.rtf_has_italic_on("{\\rtf1 \\i italic}")
    assert remote.rtf_has_italic_on("{\\rtf1 \\f0\\i\\fs24 italic}")
    assert remote.rtf_has_italic_on("{\\rtf1 \\i0 plain \\i1 italic}")
    assert not remote.rtf_has_italic_on("{\\rtf1 \\i0 plain}")
    assert not remote.rtf_has_italic_on("{\\rtf1 \\italic not-a-control}")
    sample = "{\\rtf1{\\fonttbl{\\f0\\fswiss Helvetica;\\f1\\fnil American Typewriter;}}\\f1\\fs24 text}"
    table_only = sample.replace("\\f1\\fs24 text", "\\f0\\fs24 text")
    assert remote.rtf_uses_nondefault_font(sample)[0]
    assert not remote.rtf_uses_nondefault_font(table_only)[0]


def test_session_lock_logout_power_input_is_detected_without_false_positives() -> None:
    from demo.macapps.proxy import session_control_escape_args
    assert session_control_escape_args({"keys": ["win", "l"]})
    assert session_control_escape_args({"key": "ctrl+alt+delete"})
    assert session_control_escape_args({"path": "Start>Power>Shut down"}, menu_context=True)
    assert session_control_escape_args({"menu": "Apple", "item": "Log Out"}, menu_context=True)
    assert session_control_escape_args({"actions": [{"op": "press", "keys": ["win", "l"]}]})
    assert not session_control_escape_args({"text": "type Win+L into the document"}, menu_context=True)
    assert not session_control_escape_args({"path": "Format>Font>Italic"}, menu_context=True)
def test_expanded_checker_file_helpers(tmp_path) -> None:
    odt = tmp_path / "blank.odt"
    remote.odf_write_blank(odt, "application/vnd.oasis.opendocument.text")
    assert odt.read_bytes().startswith(b"PK") and remote.odf_text(odt) == ""
    with zipfile.ZipFile(odt) as source:
        entries = {name: source.read(name) for name in source.namelist()}
    content = entries["content.xml"].decode("utf-8").replace(
        '<text:p text:style-name="Standard"/>', '<text:p text:style-name="Standard">two <text:s text:c="2"/>spaces</text:p>'
    )
    entries["content.xml"] = content.encode("utf-8")
    with zipfile.ZipFile(odt, "w") as target:
        for name, data in entries.items():
            target.writestr(name, data)
    assert remote.odf_text(odt) == "two   spaces"
    csv_path = tmp_path / "rows.csv"
    rows = [["aurora", "5"], ["nebula", "3"], ["zenith", "8"]]
    csv_path.write_text("aurora,5\nnebula,3\nzenith,8\n", encoding="utf-8")
    assert remote.csv_contains_rows(csv_path, [["aurora", "5"], ["zenith", "8"]])
    assert not remote.csv_contains_rows(csv_path, [["aurora", "6"]])
    assert remote.csv_exact_rows(csv_path, rows)
    assert not remote.csv_exact_rows(csv_path, rows[:2])
    csv_path.write_text("aurora,5\nnebula,3\nzenith,8\nextra,1\n", encoding="utf-8")
    assert not remote.csv_exact_rows(csv_path, rows)
    wav = tmp_path / "tone.wav"
    remote.write_wav_tone(wav, seconds=0.01)
    assert wav.read_bytes()[:4] == b"RIFF"


@pytest.mark.skipif(shutil.which("textutil") is None, reason="textutil is macOS-only")
def test_rtf_open_append_checker_requires_exact_plaintext(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(remote, "scratch_root", lambda: tmp_path)
    task = {
        "available": True,
        "checker": "rtf_open_append",
        "folder": "bench",
        "filename": "doc.rtf",
        "seed_text": "seed line",
        "appended": "appended line",
    }
    path = tmp_path / "bench" / "doc.rtf"
    path.parent.mkdir()
    path.write_text(remote.rtf_document("seed line\nappended line"), encoding="utf-8")
    assert remote.check(task)[0]
    path.write_text(remote.rtf_document("seed line\nappended line\nextra"), encoding="utf-8")
    assert not remote.check(task)[0]
    path.write_text(remote.rtf_document("seed line appended line"), encoding="utf-8")
    assert not remote.check(task)[0]


@pytest.mark.skipif(shutil.which("textutil") is None, reason="textutil is macOS-only")
def test_stickies_exact_files_use_plaintext_rtf_content(tmp_path, monkeypatch) -> None:
    root = tmp_path / "Stickies"
    note = root / "bench.rtfd"
    note.mkdir(parents=True)
    text = "Marble comets nap behind the blue shed."
    rtf = note / "TXT.rtf"
    rtf.write_text(remote.rtf_document(text), encoding="utf-8")
    monkeypatch.setattr(remote, "stickies_dir", lambda: root)
    assert remote.rtf_file_plaintext(rtf) == text
    multiline = root / "multiline.rtfd"
    multiline.mkdir()
    multiline_rtf = multiline / "TXT.rtf"
    multiline_rtf.write_text(remote.rtf_document("first\nsecond"), encoding="utf-8")
    assert remote.rtf_file_plaintext(multiline_rtf) == "first\nsecond"
    assert remote.stickies_exact_files(text) == [rtf]
    assert remote.stickies_exact_files(text + " extra") == []


def test_app_pids_prefers_real_foreground_app(monkeypatch) -> None:
    sample = """11) \"Shortcuts\" ASN:0x0-0x1: \n    bundleID=\"com.apple.WorkflowKit.ShortcutsViewService\"\n    pid = 1254 type=\"UIElement\" flavor=3\n12) \"Shortcuts\" ASN:0x0-0x2: (in front) \n    bundleID=\"com.apple.shortcuts\"\n    pid = 20017 type=\"Foreground\" flavor=3\n13) \"Other\" ASN:0x0-0x3: \n    pid = 7 type=\"Foreground\" flavor=3\n"""
    class Proc:
        returncode = 0
        stdout = sample
    monkeypatch.setattr(remote, "run", lambda *args, **kwargs: Proc())
    assert remote.app_pids("Shortcuts") == [20017]


def test_desktop_resume_preserves_orphan_launch_after_quota_refusal(tmp_path):
    from demo.benchmark_attempts import resume_attempt

    path = tmp_path / "run.json"
    refused = dict(launch_id="run__first", input_tokens=0, output_tokens=0, tool_calls=0,
                   invalid_reason="quota_exhausted", zero_usage_confirmed=True, cost_usd=0)
    path.write_text(json.dumps(refused))
    (tmp_path / "run__first.agent.jsonl").write_text("{}")
    assert resume_attempt(path) is None
    assert resume_attempt(path) is None
    trace = tmp_path / "run__second.server.jsonl"
    trace.write_text('{"type":"call"}')
    with pytest.raises(RuntimeError, match="run__second"):
        resume_attempt(path)
    assert trace.read_text() == '{"type":"call"}'
    assert not path.exists()


@pytest.mark.parametrize("error", ["no running app named 'CoreServicesUIAgent'", "pid 1 has no accessible window"])
def test_absent_launch_dialog_allows_setup(monkeypatch, error):
    def missing(app):
        assert app == "CoreServicesUIAgent"
        raise RuntimeError(error)

    monkeypatch.setattr(remote, "axdump", missing)
    remote.check_launch_alert()


def test_preparation_refuses_system_dialog_without_dismissing_it(monkeypatch, capsys):
    monkeypatch.setattr(remote, "task_spec", lambda tid: {"available": True})
    monkeypatch.setattr(remote, "prepare", lambda task: None)
    monkeypatch.setattr(remote, "verify_clean", lambda task: (True, "accessible"))
    monkeypatch.setattr(remote, "axdump", lambda app: {"elements": [{"role": "button", "text": "OK"}]})
    monkeypatch.setattr(remote, "osascript", lambda *a, **kw: pytest.fail("unexpected interaction"))
    assert remote.main(["prepare", "fixture"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert not result["ok"] and "System launch dialog visible" in result["message"]


def test_cold_app_wait_only_extends_initial_apple_event(monkeypatch):
    calls = []
    monkeypatch.setattr(remote, "run", lambda *a, **kw: None)
    monkeypatch.setattr(remote, "osascript", lambda script, **kwargs: calls.append(kwargs["timeout"]))
    monkeypatch.setattr(remote.time, "sleep", lambda seconds: None)
    remote.calendar_ensure("fixture")
    for app in ("Calendar", "TextEdit", "Calculator", "Finder"):
        remote.open_app(app)
    assert calls == [40, 40, 4, 40, 4, 40, 4, 4, 4]


def test_ui_ready_retries_slow_native_window_creation(monkeypatch) -> None:
    calls = []

    def flaky_axdump(app: str):
        calls.append(app)
        if len(calls) < 3:
            raise RuntimeError("pid 1 has no accessible window")
        return {"elements": []}

    monkeypatch.setattr(remote, "osascript", lambda *args, **kwargs: SimpleNamespace(stdout="", stderr="", returncode=0))
    monkeypatch.setattr(remote, "axdump", flaky_axdump)
    monkeypatch.setattr(remote.time, "sleep", lambda _seconds: None)
    assert remote.ui_ready({"app": "System Settings"}) == (True, "accessible")
    assert calls == ["System Settings"] * 3


@pytest.mark.parametrize(("app", "ready_at", "expected"), [
    ("System Settings", 25, True),
    ("System Settings", 120, False),
    ("TextEdit", 25, False),
])
def test_prelaunch_window_wait_is_bounded(monkeypatch, app, ready_at, expected) -> None:
    elapsed = 0.0

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds

    def dump(name):
        if elapsed < ready_at:
            raise RuntimeError("no accessible window")
        return {"elements": []}

    monkeypatch.setattr(remote.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(remote.time, "sleep", advance)
    monkeypatch.setattr(remote, "osascript", lambda *args, **kwargs: None)
    monkeypatch.setattr(remote, "axdump", dump)
    ok, message = remote.ui_ready({"app": app})
    assert ok is expected
    assert elapsed <= (40 if app == "System Settings" else 3)
    if not ok:
        assert "no accessible window" in message


def test_settings_does_not_schedule_a_probe_after_deadline(monkeypatch):
    probes = []
    elapsed = 0.0

    def dump(app):
        nonlocal elapsed
        probes.append(elapsed)
        elapsed += 10
        raise RuntimeError("no accessible window")

    monkeypatch.setattr(remote.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(remote.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(remote, "osascript", lambda *args, **kwargs: None)
    monkeypatch.setattr(remote, "axdump", dump)
    assert not remote.ui_ready({"app": "System Settings"})[0]
    assert probes == [0, 10, 20, 30]


def test_vscode_cleanup_and_inspection_use_process_identity(monkeypatch) -> None:
    quits = []
    inspections = []
    scripts = []
    monkeypatch.setattr(remote, "load", lambda: {"tasks": [{"app": "Electron app", "available": True}]})
    monkeypatch.setattr(remote, "load_mw", lambda: {"tasks": []})
    monkeypatch.setattr(remote, "quit_app", lambda app: quits.append(app))
    monkeypatch.setattr(remote, "osascript", lambda script, **kwargs: scripts.append(script) or SimpleNamespace(stdout="", stderr="", returncode=0))
    remote.quit_benchmark_apps()
    assert quits == ["Visual Studio Code"]
    assert scripts == ['tell application "Finder" to close every window']
    assert "Code" in remote.PROCESS_ALIASES["Visual Studio Code"]

    monkeypatch.setattr(remote, "osascript", lambda *args, **kwargs: SimpleNamespace(stdout="", stderr="", returncode=0))
    monkeypatch.setattr(remote, "axdump", lambda app: inspections.append(app) or {"elements": []})
    assert remote.ui_ready({"app": "Electron app"}) == (True, "accessible")
    assert inspections == ["Code"]


def test_electron_palette_checker_inspects_code_process(monkeypatch) -> None:
    inspections = []
    monkeypatch.setattr(
        remote,
        "axdump",
        lambda app: inspections.append(app) or {"title": "Welcome — workspace", "elements": [{"text": "Type to search in keybindings"}]},
    )
    ok, message, _details = remote.check({"checker": "electron_command_palette"}, "")
    assert ok, message
    assert inspections == ["Code"]


def test_calendar_default_preference_restarts_calendar_before_open(monkeypatch) -> None:
    events = []
    monkeypatch.setattr(remote, "quit_benchmark_apps", lambda: events.append("quit-all"))
    monkeypatch.setattr(remote, "calendar_clear_ui_selection", lambda: events.append("clear-ui"))
    monkeypatch.setattr(remote, "calendar_ensure", lambda name: events.append("ensure"))
    monkeypatch.setattr(remote, "calendar_delete_events", lambda name: events.append("delete"))
    monkeypatch.setattr(remote, "calendar_delete_event_title", lambda title: events.append("delete-title"))
    monkeypatch.setattr(remote, "calendar_set_default", lambda name: events.append("default"))
    monkeypatch.setattr(remote, "quit_app", lambda name: events.append(f"quit:{name}"))
    monkeypatch.setattr(remote, "open_app", lambda name, wait=0.8: events.append(f"open:{name}"))
    monkeypatch.setattr(remote, "defaults_delete", lambda *args, **kwargs: events.append("appearance-reset"))
    monkeypatch.setattr(remote, "appearance_set_dark_mode", lambda enabled: None)
    remote.prepare({"checker": "calendar_event", "calendar": "Bench Orbit Calendar", "available": True})
    assert events == ["quit-all", "appearance-reset", "clear-ui", "ensure", "delete", "delete-title", "default", "quit:Calendar", "open:Calendar"]


def test_preview_rotation_checker_requires_clockwise_marker(tmp_path, monkeypatch) -> None:
    pytest.importorskip("PIL.Image")
    from PIL import Image

    monkeypatch.setattr(remote, "scratch_root", lambda: tmp_path)
    folder = tmp_path / "preview-rotate"
    folder.mkdir()
    source = folder / "rotation-seed.png"
    remote.write_orientation_png(source, width=640, height=420)
    task = {"available": True, "checker": "png_rotated", "folder": "preview-rotate", "filename": "rotation-seed.png"}

    with Image.open(source) as image:
        image.transpose(Image.Transpose.ROTATE_270).save(source)
    assert remote.check(task)[0]

    remote.write_orientation_png(source, width=640, height=420)
    with Image.open(source) as image:
        image.transpose(Image.Transpose.ROTATE_90).save(source)
    assert not remote.check(task)[0]


def test_window_restoration_state_is_disabled_and_removed(tmp_path, monkeypatch) -> None:
    writes = []
    monkeypatch.setattr(remote, "HOME", tmp_path)
    monkeypatch.setattr(
        remote,
        "osascript",
        lambda script, timeout=8.0, check=False: SimpleNamespace(stdout="com.apple.Preview\n", stderr="", returncode=0),
    )
    monkeypatch.setattr(remote, "defaults_write", lambda *args, **kwargs: writes.append(args))
    saved = tmp_path / "Library/Saved Application State/com.apple.Preview.savedState"
    saved.mkdir(parents=True)
    (saved / "windows.plist").write_text("state", encoding="utf-8")

    remote.clear_window_restoration_state("Preview")

    assert writes == [("com.apple.Preview", "NSQuitAlwaysKeepsWindows", "false", "-bool")]
    assert not saved.exists()


def test_prepare_clears_window_state_for_all_task_apps(tmp_path, monkeypatch) -> None:
    events = []
    monkeypatch.setattr(remote, "quit_benchmark_apps", lambda: events.append("quit-all"))
    monkeypatch.setattr(remote, "clear_window_restoration_state", lambda app: events.append(f"clear-window:{app}"))
    monkeypatch.setattr(remote, "defaults_delete", lambda *args, **kwargs: events.append("appearance-reset"))
    monkeypatch.setattr(remote, "appearance_set_dark_mode", lambda enabled: None)
    monkeypatch.setattr(remote, "fresh_dir", lambda path: events.append("fresh-dir"))
    monkeypatch.setattr(remote, "note_delete", lambda title: events.append("note-delete"))
    monkeypatch.setattr(remote, "write", lambda *args, **kwargs: events.append("write"))
    monkeypatch.setattr(remote, "open_app", lambda app, wait=0.8: events.append(f"open-app:{app}"))
    monkeypatch.setattr(remote, "open_path", lambda path, wait=0.8: events.append("open-path"))
    monkeypatch.setattr(remote, "scratch", lambda task, *parts: tmp_path.joinpath(*parts))

    remote.prepare({
        "available": True,
        "checker": "note_exact_text",
        "app": "Notes",
        "apps": ["Notes", "TextEdit"],
        "folder": "textedit-note",
        "filename": "note.rtf",
        "first_line": "first",
        "second_line": "second",
    })

    assert events[:3] == ["quit-all", "clear-window:Notes", "clear-window:TextEdit"]
    assert "appearance-reset" in events


def test_vscode_keyboard_shortcuts_checker_uses_editor_content_not_window_title(monkeypatch) -> None:
    task = {"available": True, "checker": "electron_command_palette"}
    monkeypatch.setattr(remote, "vscode_keyboard_shortcuts_markers_after_open", lambda: ({"search_placeholder": True, "json_button": False, "keybindings_status": False}, ""))
    ok, message, details = remote.check(task)
    assert ok
    assert details["markers"]["search_placeholder"] is True

    monkeypatch.setattr(remote, "vscode_keyboard_shortcuts_markers_after_open", lambda: ({"search_placeholder": False, "json_button": False, "keybindings_status": False}, ""))
    ok, message, details = remote.check(task)
    assert not ok


def test_vscode_keyboard_shortcuts_marker_polls_rendered_editor_content(monkeypatch) -> None:
    pages = iter([
        {"elements": []},
        {"elements": [{"text": "Type to search in keybindings"}]},
    ])

    class FakeTime:
        now = 0.0

        @classmethod
        def time(cls) -> float:
            return cls.now

        @classmethod
        def sleep(cls, seconds: float) -> None:
            cls.now += seconds

    monkeypatch.setattr(remote, "time", FakeTime)
    monkeypatch.setattr(remote, "axdump", lambda app: next(pages))
    markers, error = remote.vscode_keyboard_shortcuts_markers_after_open(timeout=1.0)
    assert markers["search_placeholder"] is True
    assert error == ""


def test_freeform_clear_saved_boards_removes_cross_attempt_state(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(remote, "HOME", tmp_path)
    root = tmp_path / "Library/Group Containers/group.com.apple.freeform"
    boards = root / "Boards"
    previews = root / "BoardPreviewImages"
    nested = boards / "nested"
    nested.mkdir(parents=True)
    (nested / "board.data").write_text("board", encoding="utf-8")
    (boards / "boards.db").write_text("db", encoding="utf-8")
    previews.mkdir()
    (previews / "preview.png").write_text("preview", encoding="utf-8")
    (root / "Snapshot.plist").write_text("snapshot", encoding="utf-8")

    remote.freeform_clear_saved_boards()

    assert list(boards.iterdir()) == []
    assert list(previews.iterdir()) == []
    assert not (root / "Snapshot.plist").exists()


def test_freeform_prepare_clears_saved_boards_before_open(tmp_path, monkeypatch) -> None:
    events = []
    monkeypatch.setattr(remote, "scratch_root", lambda: tmp_path)
    monkeypatch.setattr(remote, "quit_benchmark_apps", lambda: events.append("quit-all"))
    monkeypatch.setattr(remote, "defaults_delete", lambda *args, **kwargs: events.append("appearance-reset"))
    monkeypatch.setattr(remote, "appearance_set_dark_mode", lambda enabled: None)
    monkeypatch.setattr(remote, "freeform_clear_saved_boards", lambda: events.append("clear-freeform"))
    monkeypatch.setattr(remote, "open_app", lambda app, wait=0.8: events.append(f"open:{app}"))
    remote.prepare({"available": True, "checker": "png_exported", "folder": "freeform-export", "filename": "comet-board.png"})
    assert events == ["quit-all", "appearance-reset", "clear-freeform", "open:Freeform"]


def vlc_playing_page(filename: str = "nebula-tone.wav") -> dict:
    return {
        "title": filename,
        "elements": [
            {"tag": "AXTextField", "text": filename, "value": filename, "visible_text": filename},
            {"tag": "AXButton", "text": "Pause", "visible_text": "Pause"},
            {"tag": "AXStaticText", "text": "Playback time", "visible_text": "01:20"},
        ],
    }


def test_vlc_open_evidence_uses_accessibility_playback_state(tmp_path, monkeypatch) -> None:
    target = tmp_path / "nebula-tone.wav"
    target.write_bytes(b"wav")

    monkeypatch.setattr(remote, "app_running", lambda app: True)
    monkeypatch.setattr(remote, "axdump", lambda app: vlc_playing_page(target.name))
    monkeypatch.setattr(remote, "process_pids", lambda app: [])
    monkeypatch.setattr(remote, "app_pids", lambda app: [])
    evidence = remote.vlc_open_file_evidence(target)
    assert evidence["opened"] and evidence["playing"]
    assert evidence["playlist_item_match"] and evidence["current_time"] == 80.0

    paused = vlc_playing_page(target.name)
    paused["elements"][1]["text"] = "Play"
    paused["elements"][1]["visible_text"] = "Play"
    monkeypatch.setattr(remote, "axdump", lambda app: paused)
    assert not remote.vlc_open_file_evidence(target)["playing"]

    monkeypatch.setattr(remote, "axdump", lambda app: {"title": "VLC media player", "elements": []})
    monkeypatch.setattr(remote, "process_pids", lambda app: [123])
    monkeypatch.setattr(remote, "run", lambda argv, **kwargs: SimpleNamespace(stdout=f"VLC 123 testtt 10r REG {target}\n", returncode=0))
    evidence = remote.vlc_open_file_evidence(target)
    assert evidence["opened"] and evidence["open_pids"] == [123]

    monkeypatch.setattr(remote, "run", lambda argv, **kwargs: SimpleNamespace(stdout="", returncode=0))
    assert not remote.vlc_open_file_evidence(target)["opened"]


def test_vlc_checker_polls_until_playback_starts(monkeypatch) -> None:
    calls = []

    def evidence(path):
        calls.append(path)
        return {"opened": True, "playing": len(calls) >= 3}

    class FakeTime:
        now = 0.0

        @classmethod
        def time(cls) -> float:
            return cls.now

        @classmethod
        def sleep(cls, seconds: float) -> None:
            cls.now += seconds

    monkeypatch.setattr(remote, "time", FakeTime)
    monkeypatch.setattr(remote, "vlc_open_file_evidence", evidence)
    assert remote.vlc_open_file_evidence_after_start(Path("x"), timeout=1.0)["playing"]
    assert len(calls) == 3


def test_vlc_checker_requires_playback_not_only_a_loaded_file(monkeypatch) -> None:
    monkeypatch.setattr(remote, "vlc_open_file_evidence_after_start", lambda path: {"opened": True, "playing": False})
    ok, message, _details = remote.check_expanded({"checker": "vlc_media_opened", "folder": "vlc-open", "filename": "nebula-tone.wav"})
    assert not ok
    assert "loaded and playing" in message


def test_vlc_pause_checker_requires_paused_transport_after_playback_started(monkeypatch) -> None:
    task = {"checker": "vlc_media_paused", "folder": "vlc-open-pause", "subfolder": "incoming", "filename": "copper-signal.wav"}
    monkeypatch.setattr(remote, "vlc_open_file_evidence_after_pause", lambda path: {"opened": True, "playing": True, "current_time": 2.0})
    ok, message, _details = remote.check_expanded(task)
    assert not ok and "paused" in message

    monkeypatch.setattr(remote, "vlc_open_file_evidence_after_pause", lambda path: {"opened": True, "playing": False, "current_time": 0.0})
    ok, _message, _details = remote.check_expanded(task)
    assert not ok

    monkeypatch.setattr(remote, "vlc_open_file_evidence_after_pause", lambda path: {"opened": True, "playing": False, "current_time": 2.0})
    ok, _message, _details = remote.check_expanded(task)
    assert ok


def test_note_delete_also_purges_only_named_recently_deleted_note(monkeypatch) -> None:
    scripts = []
    monkeypatch.setattr(remote, "osascript", lambda script, **kwargs: scripts.append(script) or SimpleNamespace(returncode=0, stdout="", stderr=""))
    remote.note_delete("Brass sparrows count the tide.")
    assert len(scripts) == 2
    assert 'tell folder "Notes"' in scripts[0]
    assert 'folder "Recently Deleted"' in scripts[1]
    assert "Brass sparrows count the tide." in scripts[1]


def test_notes_setup_allows_cold_launch_only_on_initial_cleanup(monkeypatch):
    timeouts = []
    monkeypatch.setattr(remote, "osascript", lambda script, **kwargs: timeouts.append(kwargs["timeout"]))
    remote.note_delete("seed")
    remote.notes_delete_containing("seed")
    assert timeouts == [40, 15, 40]


def test_note_folder_delete_also_purges_recently_deleted_folder(monkeypatch) -> None:
    scripts = []
    monkeypatch.setattr(remote, "osascript", lambda script, **kwargs: scripts.append(script) or SimpleNamespace(returncode=0, stdout="", stderr=""))
    remote.note_folder_delete_recently_deleted("Orbit Ledger")
    assert len(scripts) == 1
    assert 'folder "Recently Deleted"' in scripts[0]
    assert "Orbit Ledger" in scripts[0]


def test_stickies_clear_all_notes_removes_default_and_attempt_state(tmp_path, monkeypatch) -> None:
    root = tmp_path / "Library/Containers/com.apple.Stickies/Data/Library/Stickies"
    for name in ("one.rtfd", "two.rtfd"):
        (root / name).mkdir(parents=True)
        (root / name / "TXT.rtf").write_text("note", encoding="utf-8")
    monkeypatch.setattr(remote, "HOME", tmp_path)

    remote.stickies_clear_all_notes()

    assert list(root.glob("*.rtfd")) == []
    assert plistlib.loads((root / ".SavedStickiesState").read_bytes()) == []


def test_new_dev_multiwindow_copy_checker_requires_copy_not_move(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(remote, "scratch_root", lambda: tmp_path)
    task = {
        "checker": "finder_copied_multiwindow", "folder": "copy", "source": "src", "destination": "dst",
        "decoy": "decoy", "filename": "file.txt", "seed_text": "seed\n",
    }
    for name in ("src", "dst", "decoy"):
        (tmp_path / "copy" / name).mkdir(parents=True)
    source = tmp_path / "copy" / "src" / "file.txt"
    source.write_text("seed\n", encoding="utf-8")

    assert remote.verify_clean_expanded(task) is True
    ok, _message, details = remote.check_expanded(task)
    assert not ok and details["destination_exists"] is False

    destination = tmp_path / "copy" / "dst" / "file.txt"
    destination.write_text("seed\n", encoding="utf-8")
    ok, _message, _details = remote.check_expanded(task)
    assert ok

    source.unlink()
    ok, message, _details = remote.check_expanded(task)
    assert not ok and "copied" in message


def test_new_dev_flip_checker_distinguishes_horizontal_flip_from_rotation(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(remote, "scratch_root", lambda: tmp_path)
    task = {"checker": "png_flipped_horizontal", "folder": "flip", "filename": "image.png"}
    path = tmp_path / "flip" / "image.png"
    remote.write_orientation_png(path, width=640, height=420)

    assert remote.verify_clean_expanded(task) is True
    ok, _message, details = remote.check_expanded(task)
    assert not ok and details["dimensions"] == (640, 420)

    def flipped_pixel(x: int, y: int) -> tuple[int, int, int]:
        source_x = 639 - x
        if 8 <= source_x < 40 and 8 <= y < 40:
            return (20, 20, 20)
        return (238, 238, 238) if (source_x // 40 + y // 40) % 2 else (248, 248, 248)

    remote.write_png_pixels(path, 640, 420, flipped_pixel)
    ok, _message, _details = remote.check_expanded(task)
    assert ok

    rotated = tmp_path / "flip" / "rotated.png"
    remote.write_png_pixels(rotated, 420, 640, lambda x, y: (20, 20, 20) if 600 <= x < 640 and 8 <= y < 40 else (248, 248, 248))
    path.write_bytes(rotated.read_bytes())
    ok, _message, details = remote.check_expanded(task)
    assert not ok and details["dimensions"] == (420, 640)


def test_new_dev_textedit_open_answer_requires_open_document_and_exact_answer(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(remote, "scratch_root", lambda: tmp_path)
    task = {
        "available": True, "checker": "textedit_opened_answer", "folder": "open-read", "filename": "facts.txt",
        "first_line": "exact first line", "remaining_text": "decoy\n",
    }
    target = tmp_path / "open-read" / "facts.txt"
    target.parent.mkdir(parents=True)
    target.write_text("exact first line\ndecoy\n", encoding="utf-8")
    monkeypatch.setattr(remote, "textedit_document_paths", lambda: [])

    assert remote.verify_clean_expanded(task) is True
    ok, _message, _details = remote.check(task, "exact first line")
    assert not ok

    monkeypatch.setattr(remote, "textedit_document_paths", lambda: [str(target)])
    ok, _message, _details = remote.check(task, "wrong line")
    assert not ok
    ok, _message, details = remote.check(task, "exact first line")
    assert ok and details["document_paths"] == [str(target)]


def test_new_dev_stickies_seed_and_replacement_checker(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(remote, "HOME", tmp_path)

    def fake_run(argv, **kwargs):
        assert argv[0] == "textutil"
        Path(argv[-1]).write_text("rtf seed", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(remote, "run", fake_run)
    remote.stickies_seed_note("placeholder")
    rtfd = next(remote.stickies_dir().glob("*.rtfd"))
    state = plistlib.loads((remote.stickies_dir() / ".SavedStickiesState").read_bytes())
    assert state[0]["UUID"] + ".rtfd" == rtfd.name

    task = {"checker": "stickies_note_replaced", "seed_text": "placeholder", "text": "replacement."}
    monkeypatch.setattr(remote, "stickies_exact_files_after_autosave", lambda text: [rtfd / "TXT.rtf"])
    monkeypatch.setattr(remote, "stickies_nonempty_files", lambda: [rtfd / "TXT.rtf"])
    ok, _message, details = remote.check_expanded(task)
    assert ok and details["nonempty_notes"] == 1

    monkeypatch.setattr(remote, "stickies_nonempty_files", lambda: [rtfd / "TXT.rtf", rtfd / "TXT.rtf"])
    ok, _message, _details = remote.check_expanded(task)
    assert not ok


def test_freeform_export_checker_requires_intermediate_pdf_and_visible_png(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(remote, "scratch_root", lambda: tmp_path)
    task = {"available": True, "checker": "png_exported", "folder": "bench", "filename": "board.png"}
    folder = tmp_path / "bench"
    folder.mkdir()
    remote.write_png(folder / "board.png", width=80, height=60)

    ok, message, details = remote.check(task)
    assert not ok
    assert details["intermediate_pdf"] is False

    (folder / "board.pdf").write_bytes(b"%PDF-1.4\n" + b"0" * 200)
    ok, message, details = remote.check(task)
    # The plain seeded PNG is light, so the PDF requirement is met but a visible dark mark is still required.
    assert not ok
    assert details["intermediate_pdf"] is True

    remote.write_png_pixels(folder / "board.png", 80, 60, lambda x, y: (0, 0, 0))
    ok, message, details = remote.check(task)
    assert ok


def test_music_reset_clears_every_user_playlist(monkeypatch) -> None:
    scripts = []
    monkeypatch.setattr(remote, "osascript", lambda script, **kwargs: scripts.append(script) or SimpleNamespace(returncode=0, stdout="", stderr=""))
    remote.music_delete_all_user_playlists()
    assert len(scripts) == 1
    assert "repeat 20 times" in scripts[0]
    assert "delete user playlist removableIndex" in scripts[0]
    assert "special kind of p is none" in scripts[0]
    assert "delete user playlist 1" not in scripts[0]


def test_music_clean_state_allows_the_builtin_library_playlist(monkeypatch) -> None:
    monkeypatch.setattr(remote, "music_playlist_exists", lambda name: False)
    monkeypatch.setattr(remote, "ui_ready", lambda task: (True, "accessible"))
    ok, message = remote.verify_clean({"checker": "music_playlist", "playlist": "Bench Silent Orbit"})
    assert ok and message == "clean"
    monkeypatch.setattr(remote, "music_playlist_exists", lambda name: True)
    ok, message = remote.verify_clean({"checker": "music_playlist", "playlist": "Bench Silent Orbit"})
    assert not ok


def test_dark_mode_reset_and_checker_use_live_appearance(monkeypatch) -> None:
    scripts = []
    monkeypatch.setattr(remote, "defaults_delete", lambda *args, **kwargs: None)
    monkeypatch.setattr(remote, "osascript", lambda script, **kwargs: scripts.append(script) or SimpleNamespace(returncode=0, stdout="", stderr=""))
    remote.reset_light_appearance()
    assert scripts and "set dark mode to false" in scripts[0]

    monkeypatch.setattr(remote, "dark_mode_evidence_after_change", lambda: ("Dark", False))
    ok, message, details = remote.check({"available": True, "checker": "dark_mode_enabled"})
    assert not ok
    assert details["appearance_dark_mode"] is False
    monkeypatch.setattr(remote, "dark_mode_evidence_after_change", lambda: ("Dark", True))
    ok, message, details = remote.check({"available": True, "checker": "dark_mode_enabled"})
    assert ok


def test_dark_mode_evidence_polls_until_defaults_and_live_state_agree(monkeypatch) -> None:
    class FakeTime:
        now = 0.0

        @classmethod
        def time(cls) -> float:
            return cls.now

        @classmethod
        def sleep(cls, seconds: float) -> None:
            cls.now += seconds

    dark_reads = iter([False, False, True])
    monkeypatch.setattr(remote, "time", FakeTime)
    monkeypatch.setattr(remote, "defaults_read", lambda *args, **kwargs: "Dark")
    monkeypatch.setattr(remote, "appearance_dark_mode", lambda: next(dark_reads))
    assert remote.dark_mode_evidence_after_change(timeout=1.0) == ("Dark", True)


def test_vscode_setting_checker_accepts_user_or_workspace_settings(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(remote, "scratch_root", lambda: tmp_path)
    task = {"available": True, "checker": "vscode_setting", "folder": "vscode-settings"}
    workspace_settings = tmp_path / "vscode-settings" / "workspace" / ".vscode" / "settings.json"
    workspace_settings.parent.mkdir(parents=True)
    workspace_settings.write_text(json.dumps({"editor.fontSize": 18}), encoding="utf-8")
    ok, message, details = remote.check(task)
    assert ok
    assert details["editor_font_sizes"][str(workspace_settings)] == 18

    workspace_settings.write_text(json.dumps({"editor.fontSize": 12}), encoding="utf-8")
    ok, message, details = remote.check(task)
    assert not ok


def test_vscode_font_size_waits_for_settings_file(tmp_path) -> None:
    path = tmp_path / "settings.json"
    assert remote.vscode_editor_font_size_after_write(path, 18, timeout=0.05) is None
    path.write_text(json.dumps({"editor.fontSize": 18}), encoding="utf-8")
    assert remote.vscode_editor_font_size_after_write(path, 18, timeout=0.05) == 18


@pytest.mark.skipif(sys.platform != "darwin", reason="reads RTF through macOS textutil")
def test_stickies_clean_verification_ignores_only_blank_autocreated_notes(tmp_path, monkeypatch) -> None:
    root = tmp_path / "Library/Containers/com.apple.Stickies/Data/Library/Stickies"
    blank = root / "blank.rtfd"
    blank.mkdir(parents=True)
    (blank / "TXT.rtf").write_text(remote.rtf_document(""), encoding="utf-8")
    monkeypatch.setattr(remote, "HOME", tmp_path)

    assert not remote.stickies_nonempty_files()

    (blank / "TXT.rtf").write_text(remote.rtf_document("leftover"), encoding="utf-8")
    assert remote.stickies_nonempty_files() == [blank / "TXT.rtf"]


def test_gui_session_ready_checks_the_ssh_users_gui_domain(monkeypatch, tmp_path) -> None:
    calls = []

    def fake_run_vm(vm, argv, timeout=0):
        calls.append(argv)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(vm_module, "run_vm", fake_run_vm)
    vm = VMConfig(host="vm", key=tmp_path / "key", known_hosts=tmp_path / "known_hosts")
    assert vm_module.gui_session_ready(vm)
    assert calls[0][0:2] == ["sh", "-lc"]
    assert 'launchctl print "gui/$uid"' in calls[0][2]

    monkeypatch.setattr(vm_module, "run_vm", lambda *args, **kwargs: SimpleNamespace(returncode=125))
    assert not vm_module.gui_session_ready(vm)


def test_heldout_v2_tasks_have_harness_support() -> None:
    tasks = load_tasks()
    v2 = [task for task in tasks if 44 <= task.n <= 59]
    assert len(v2) == 16
    assert all(task.held_out for task in v2)
    assert len({task.id for task in v2}) == 16
    source = Path(remote.__file__).read_text(encoding="utf-8")
    for task in v2:
        checker = task.raw["checker"]
        assert checker in source, f"{task.id}: checker {checker} missing from remote.py"
    referenced_apps = {task.app for task in v2}
    assert "Stickies" in referenced_apps


def test_heldout_v2_ids_distinct_from_dev_and_v1() -> None:
    tasks = load_tasks()
    dev_ids = {task.id for task in tasks if task.split == "dev"}
    v1_ids = {task.id for task in tasks if task.held_out and task.n < 44}
    v2_ids = {task.id for task in tasks if 44 <= task.n <= 59}
    assert not dev_ids & v2_ids
    assert not v1_ids & v2_ids
    assert len(v1_ids) == 16


def test_quota_exhausted_detection() -> None:
    from demo.macapps.bench import quota_exhausted
    # Explicit limit messages in the agent error or stderr.
    assert quota_exhausted({"agent_error": "You've hit your weekly limit", "input_tokens": 5, "output_tokens": 5}, 3, "")
    assert quota_exhausted({"agent_error": "", "input_tokens": 100, "output_tokens": 10}, 2, "You've hit your weekly limit · resets 2am")
    assert quota_exhausted({"agent_error": "usage limit reached", "input_tokens": 1, "output_tokens": 1}, 1, "")
    assert quota_exhausted({"agent_error": "rate limit exceeded", "input_tokens": 1, "output_tokens": 1}, 1, "")
    # Zero API tokens with zero tool calls: the agent never ran (synthetic stop).
    assert quota_exhausted({"agent_error": "", "input_tokens": 0, "output_tokens": 0}, 0, "")
    # Genuine runs are not flagged.
    assert not quota_exhausted({"agent_error": "", "input_tokens": 0, "output_tokens": 0}, 3, "")
    assert not quota_exhausted({"agent_error": "", "input_tokens": 5000, "output_tokens": 200}, 0, "")
    assert not quota_exhausted({"agent_error": "some other crash", "input_tokens": 0, "output_tokens": 0}, 2, "")


@pytest.mark.parametrize("evidence", [
    {"input_tokens": 5000, "tool_calls": 3}, {"output_tokens": 1}, {"cost_usd": 0.0001},
    {"tool_calls": 1}, {"input_tokens": None}, {"launch_id": ""}, {"zero_usage_confirmed": False}, {"cost_usd": None},
])
def test_legacy_quota_flag_cannot_discard_work_or_unknown_usage(tmp_path, evidence):
    from demo.benchmark_attempts import resume_attempt

    path = tmp_path / "run.json"
    record = dict(launch_id="attempt", input_tokens=0, output_tokens=0, tool_calls=0,
                  valid=False, success=False, invalid_reason="quota_exhausted", zero_usage_confirmed=True, cost_usd=0)
    record.update(evidence)
    path.write_text(json.dumps(record))
    assert resume_attempt(path) == dict(record, resumed=True)
    assert json.loads(path.read_text()) == record


def test_macosworld_suite_loads_as_held_out_shell_grade_tasks() -> None:
    from demo.macapps.model import MACOSWORLD_FILE
    from demo.macapps.mw_verify import SOLUTIONS
    tasks = load_tasks(MACOSWORLD_FILE)
    assert 24 <= len(tasks) <= 30
    assert all(task.id.startswith("mw-") and task.split == "mw-test" and task.held_out for task in tasks)
    assert all(task.checker == "shell_grade" and task.raw["grade_shell"] for task in tasks)
    assert all(re.fullmatch(r"macOSWorld [a-z_]+/[0-9a-f-]{36}", task.raw["source"]) for task in tasks)
    assert set(SOLUTIONS) >= {task.id for task in tasks}
    data = json.loads(MACOSWORLD_FILE.read_text(encoding="utf-8"))
    assert "/Users/" not in json.dumps(data)
    assert not any("ec2-user" in task.goal or "ec2-user" in task.raw["grade_shell"] for task in tasks)
    # Loading the default suite is unaffected by the second file.
    assert all(not task.id.startswith("mw-") for task in load_tasks())


def test_remote_resolves_macosworld_ids_and_cleanup_needs_no_task_id() -> None:
    assert remote.task_spec("mw-accent-red")["checker"] == "shell_grade"
    assert remote.task_spec("finder-rename-file")["checker"] == "finder_renamed"
    command = remote_helper_command("cleanup")
    assert command[2].endswith("remote.py cleanup")


def test_shell_grade_follows_macosworld_true_in_output_rule(monkeypatch) -> None:
    monkeypatch.setattr(remote, "MW_SHELL", "/bin/sh")
    assert remote.shell_grade_run({"grade_shell": 'echo "True"'})[0]
    assert remote.shell_grade_run({"grade_shell": "echo true"})[0]
    assert not remote.shell_grade_run({"grade_shell": 'echo "False"'})[0]
    assert not remote.shell_grade_run({"grade_shell": "echo True; exit 3"})[0]
    clean, message = remote.shell_grade_verify_clean({"grade_shell": "echo True"})
    assert not clean and "already satisfies" in message


def test_shell_grade_seed_files_stay_inside_home(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remote, "HOME", tmp_path)
    monkeypatch.setattr(remote, "run", lambda argv, **kwargs: (_ for _ in ()).throw(AssertionError("unexpected subprocess")))
    remote.mw_seed_file({"path": "Documents/x/a.txt", "text": "hi"})
    remote.mw_seed_file({"path": "Documents/x/b.zip", "kind": "zip", "members": {"d/a.txt": "z"}})
    remote.mw_seed_file({"path": "Documents/x/c.docx", "kind": "docx", "text": "doc"})
    remote.mw_seed_file({"path": "Documents/x/d.png", "kind": "png", "size": [8, 6]})
    assert (tmp_path / "Documents/x/a.txt").read_text() == "hi"
    assert zipfile.ZipFile(tmp_path / "Documents/x/b.zip").namelist() == ["d/a.txt"]
    assert "word/document.xml" in zipfile.ZipFile(tmp_path / "Documents/x/c.docx").namelist()
    assert remote.png_dimensions(tmp_path / "Documents/x/d.png") == (8, 6)
    with pytest.raises(ValueError):
        remote.mw_seed_file({"path": "../escape.txt", "text": "no"})


_REAL_RESTORE_MW_BASELINE = remote.restore_mw_baseline


def test_baseline_restore_never_runs_outside_the_vm_copy(monkeypatch) -> None:
    monkeypatch.setattr(remote, "run", lambda argv, **kwargs: (_ for _ in ()).throw(AssertionError("host settings touched")))
    monkeypatch.setattr(remote, "quit_benchmark_apps", lambda: (_ for _ in ()).throw(AssertionError("host apps touched")))
    assert not remote.running_in_bench_vm()
    assert _REAL_RESTORE_MW_BASELINE() == []
    with pytest.raises(RuntimeError):
        remote.mw_cleanup()


def test_authentication_resume_requires_proven_zero_usage(tmp_path):
    from demo.benchmark_attempts import authentication_failed, mark_auth_stop, resume_attempt

    message = "Failed to authenticate: this login reached its time limit and cannot be renewed."
    assert authentication_failed({"agent_error": message})
    assert not authentication_failed({"answer": message})
    for usage in (0, 5, None):
        path = tmp_path / f"attempt-{usage}.json"
        record = dict(launch_id=f"launch-{usage}", agent_error=message, input_tokens=usage,
                      output_tokens=0, tool_calls=0, cost_usd=0, zero_usage_confirmed=True, valid=True)
        mark_auth_stop(record)
        assert record["auth_stop"] and not record["success"]
        path.write_text(json.dumps(record))
        resumed = resume_attempt(path)
        if usage == 0:
            assert resumed is None and not path.exists()
            assert len(list(tmp_path.glob(path.name + ".quota-*"))) == 1
        else:
            assert resumed == dict(record, resumed=True) and path.exists()


def test_authentication_stops_macapps_matrix(tmp_path, monkeypatch):
    from demo.macapps import bench

    calls = []
    def execute(*args):
        calls.append(args)
        return {"auth_stop": True, "valid": False, "success": False, "invalid_reason": "authentication_failed"}
    monkeypatch.setattr(bench, "execute", execute)
    args = ["--out", str(tmp_path), "--vm-key", "fake", "--vm-known-hosts", "fake",
            "--vm-host", "fake", "--no-deploy", "--tools", "tiny-grounder", "--tasks", "1", "2"]
    assert bench.main(args) == 2
    assert len(calls) == 1
