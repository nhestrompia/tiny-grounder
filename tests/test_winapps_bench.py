"""Offline tests for the Windows app benchmark harness; no SSH, VM or agent CLI is used."""
from __future__ import annotations

import json
import re

from demo.winapps.bench import build_prompt, proxy_command
from demo.winapps.model import interleave, load_tasks
import demo.winapps.remote as winapps_remote
from demo.winapps.remote import read_jsonc, recursive_values, reset_application_state, reset_edge_favorite
from demo.winapps.tools import DEFAULT_ARMS, TOOLS, tool_spec
from demo.macapps.proxy import nested_escape_names, session_control_escape_args


def test_task_loading_balanced_schema_and_no_local_paths() -> None:
    tasks = load_tasks()
    assert len(tasks) == 38
    assert [task.n for task in tasks] == list(range(1, 39))
    assert sum(task.split == "dev" for task in tasks) == 23
    assert sum(task.split == "heldout" for task in tasks) == 15
    assert all(task.patterns for task in tasks)
    assert all(task.available for task in tasks)
    assert "/Users/" not in json.dumps([task.raw for task in tasks])


def test_fixture_status_expectation_is_enforced(monkeypatch) -> None:
    class Info:
        name = "Fixture status"

    class Control:
        element_info = Info()

        def window_text(self) -> str:
            return "Status: sheet closed"

    monkeypatch.setattr(winapps_remote, "wait_window", lambda *args, **kwargs: object())
    monkeypatch.setattr(winapps_remote, "windows_matching", lambda *args, **kwargs: [])
    monkeypatch.setattr(winapps_remote, "descendants", lambda window: [Control()])
    result = winapps_remote.check_fixture({"expect": {"modal_absent": 1, "status": "Status: sheet closed"}})
    assert result["passed"]
    monkeypatch.setattr(winapps_remote, "descendants", lambda window: [])
    result = winapps_remote.check_fixture({"expect": {"modal_absent": 1, "status": "Status: sheet closed"}})
    assert not result["passed"]


def test_control_panel_checker_accepts_navigated_window_title(monkeypatch) -> None:
    monkeypatch.setattr(
        winapps_remote,
        "wait_window",
        lambda title, *args, **kwargs: object() if re.search(title, "Programs") else None,
    )
    monkeypatch.setattr(winapps_remote, "all_text", lambda window: "Programs and Features\nUninstall a program")
    result = winapps_remote.check_window_text({"launch_app": "control-programs", "needles": ["Programs and Features"]})
    assert result["passed"]


def test_navigation_and_modal_heldout_checkers_are_not_initially_true() -> None:
    tasks = {task.id: task for task in load_tasks()}
    assert tasks["fixture-modal-close"].raw["expect"]["status"] == "Status: sheet closed"
    assert tasks["settings-bluetooth-page"].raw["needles"] == ["Add device"]
    assert tasks["control-panel-programs"].raw["needles"] == ["Programs and Features"]
    assert tasks["taskmgr-memory-page"].raw["needles"] == ["Committed", "Paged pool"]


def test_interleaving_rotates_single_or_multiple_arms() -> None:
    assert interleave(["t1", "t2"], ["tiny-grounder"], 2) == [
        ("t1", "tiny-grounder", 0), ("t2", "tiny-grounder", 0),
        ("t1", "tiny-grounder", 1), ("t2", "tiny-grounder", 1),
    ]
    assert interleave(["t1", "t2"], ["a", "b"], 1) == [
        ("t1", "a", 0), ("t1", "b", 0), ("t2", "b", 0), ("t2", "a", 0),
    ]


def test_tool_specs_cover_all_arms_and_pins() -> None:
    assert set(DEFAULT_ARMS) == {"tiny-grounder", "agent-desktop", "cua-driver", "windows-mcp", "terminator"}
    for name in DEFAULT_ARMS:
        spec = tool_spec(name)
        assert spec.version and spec.official_source and spec.install and spec.requirements and spec.enforcement
    assert TOOLS["agent-desktop"].version == "1.4.0"
    assert TOOLS["cua-driver"].version == "0.73.1"
    assert TOOLS["windows-mcp"].version == "0.9.1"
    assert TOOLS["terminator"].version == "0.24.28"


def test_competitor_escape_hatches_are_hidden() -> None:
    expectations = {
        "agent-desktop": ["desktop_sandbox_exec", "desktop_sandbox_create", "desktop_skills_get", "desktop_trace", "desktop_clipboard_set", "desktop_session_start", "desktop_launch", "desktop_list_apps"],
        "cua-driver": ["list_apps", "clipboard_read", "run_script", "browser_click", "start_session", "list_sessions", "start_recording", "set_config", "get_guide"],
        "windows-mcp": ["Powershell", "Registry", "Scrape", "Browser", "Launch", "Clipboard"],
        "terminator": ["copy_content", "glob_files", "grep_files", "open_application", "ask_user", "run_workflow"],
    }
    for arm, names in expectations.items():
        patterns = [re.compile(pattern) for pattern in TOOLS[arm].forbidden_patterns]
        assert all(any(pattern.search(name) for pattern in patterns) for name in names), arm


def test_native_batch_tools_are_visible() -> None:
    expected = {"terminator": "execute_sequence", "cua-driver": "run_steps"}
    for arm, tool_name in expected.items():
        patterns = [re.compile(pattern) for pattern in TOOLS[arm].forbidden_patterns]
        assert not any(pattern.search(tool_name) for pattern in patterns)


def test_cua_pinned_tool_surface_filters_to_gui_only_tools() -> None:
    upstream = """bring_to_front browser_click browser_dialog browser_download browser_motion_policy browser_navigate browser_pointer browser_prepare browser_select browser_set_input_files browser_type check_for_update check_permissions click clipboard_read clipboard_write debug_window_info double_click drag end_session get_accessibility_tree get_agent_cursor_state get_browser_state get_config get_cursor_position get_desktop_state get_guide get_recording_state get_screen_size get_session get_window_state health_report hotkey install_extension install_ffmpeg invoke_menu kill_app launch_app list_apps list_sessions list_windows move_cursor page parse_visual_regions press_key replay_trajectory right_click run_script run_steps scroll set_agent_cursor_badge set_agent_cursor_enabled set_agent_cursor_motion set_agent_cursor_theme set_config set_value set_window_frame start_recording start_session stop_recording type_text verify_state zoom""".split()
    patterns = [re.compile(pattern) for pattern in TOOLS["cua-driver"].forbidden_patterns]
    visible = [name for name in upstream if not any(pattern.search(name) for pattern in patterns)]
    assert visible == """bring_to_front click double_click drag get_accessibility_tree get_cursor_position get_desktop_state get_screen_size get_window_state hotkey invoke_menu list_windows move_cursor parse_visual_regions press_key right_click run_steps scroll set_value set_window_frame type_text verify_state zoom""".split()


def test_cua_screenshot_file_outputs_are_denied() -> None:
    spec = TOOLS["cua-driver"]
    denied = dict(spec.argument_denies)
    assert denied["get_desktop_state"] == ("screenshot_out_file",)
    assert denied["get_window_state"] == ("screenshot_out_file",)
    assert "zoom" not in denied


def test_proxy_command_is_uniform_across_arms(tmp_path) -> None:
    task = load_tasks()[0]
    a = proxy_command("tiny-grounder", task, tmp_path / "a.jsonl", 1234)
    b = proxy_command("windows-mcp", task, tmp_path / "b.jsonl", 1234)
    assert a[:2] == b[:2] == ["-m", "demo.winapps.proxy"]
    assert a[4:8] == b[4:8]
    assert a[-3:-1] == b[-3:-1]
    assert a[-1] == b[-1] == "1234"


def test_prompt_is_arm_neutral_and_forbids_session_control() -> None:
    prompt = build_prompt("rename the file")
    assert "ui` MCP server" in prompt
    assert "PowerShell" in prompt and "lock/sign-out/power controls" in prompt
    assert "snapshot" not in prompt and "click" not in prompt
    assert 'result={"completed": true}' in prompt


def test_cua_object_form_batch_steps_cannot_smuggle_hidden_tools() -> None:
    patterns = [re.compile(pattern) for pattern in TOOLS["cua-driver"].forbidden_patterns]
    prohibited = lambda name: any(pattern.search(name) for pattern in patterns)
    assert nested_escape_names({"steps": [{"run_script": {"code": "scan"}}]}, prohibited) == ["run_script"]
    assert nested_escape_names({"steps": [{"click": {"role": "button", "name": "Save"}}]}, prohibited) == []


def test_windows_session_control_input_is_detected() -> None:
    assert session_control_escape_args({"keys": ["win", "l"]})
    assert session_control_escape_args({"keys": ["ctrl", "alt", "delete"]})
    assert session_control_escape_args({"key": "ctrl+alt+delete"})
    assert session_control_escape_args({"steps": [{"tool": "hotkey", "args": {"keys": ["win", "l"]}}]})
    assert session_control_escape_args({"key": "{Ctrl}{Alt}{Delete}"})
    assert session_control_escape_args({"key": "{Win}l"})
    assert session_control_escape_args({"path": "Start>Power>Restart"}, menu_context=True)
    assert session_control_escape_args({"menu": "Start", "item": "Sign out"}, menu_context=True)
    assert session_control_escape_args({"actions": [{"op": "press", "keys": ["win", "l"]}]})
    assert not session_control_escape_args({"text": "type Win+L into the document"}, menu_context=True)
    assert not session_control_escape_args({"path": "File>Save"}, menu_context=True)


def test_jsonc_and_recursive_value_helpers(tmp_path) -> None:
    path = tmp_path / "settings.jsonc"
    path.write_text('{\n  // comment\n  "editor": {"fontSize": 17}\n}\n', encoding="utf-8")
    assert read_jsonc(path)["editor"]["fontSize"] == 17
    assert recursive_values({"a": {"fontSize": 17}, "b": [{"fontSize": "17"}]}, "fontSize") == [17, "17"]


def test_clock_checker_requires_time_and_enabled_state(monkeypatch) -> None:
    class Info:
        def __init__(self, name, kind):
            self.name = name
            self.control_type = kind

    class Rect:
        def __init__(self, top, bottom):
            self.top = top
            self.bottom = bottom

    class Toggle:
        def __init__(self, state):
            self.CurrentToggleState = state

    class Control:
        def __init__(self, name, kind, rect=None, toggle_state=0):
            self.element_info = Info(name, kind)
            self._rect = rect or Rect(0, 10)
            self.iface_toggle = Toggle(toggle_state)

        def window_text(self):
            return ""

        def rectangle(self):
            return self._rect

    row = Control("Edit alarm, Dawn check, 6\u200e:\u200e30\u200eAM, Only once, ", "DataItem", Rect(100, 140))
    wrong_time = Control("Edit alarm, Dawn check, 7\u200e:\u200e00\u200eAM, Only once, ", "DataItem", Rect(100, 140))
    toggle_on = Control("Alarm On Off", "Button", Rect(110, 130), toggle_state=1)
    toggle_off = Control("Alarm On Off", "Button", Rect(110, 130), toggle_state=0)
    task = {"alarm": "Dawn check", "time": "6:30 AM"}

    monkeypatch.setattr(winapps_remote, "windows_matching", lambda *args, **kwargs: [object()])
    monkeypatch.setattr(winapps_remote, "descendants", lambda window: [row, toggle_on])
    assert winapps_remote.check_clock(task)["passed"]

    monkeypatch.setattr(winapps_remote, "descendants", lambda window: [wrong_time, toggle_on])
    assert not winapps_remote.check_clock(task)["passed"]

    monkeypatch.setattr(winapps_remote, "descendants", lambda window: [row, toggle_off])
    assert not winapps_remote.check_clock(task)["passed"]


def test_clock_alarm_rows_are_deleted_through_the_ui(monkeypatch) -> None:
    class Info:
        def __init__(self, name, kind):
            self.name = name
            self.control_type = kind

    class Control:
        def __init__(self, name, kind):
            self.element_info = Info(name, kind)
            self.invoked = False

        def window_text(self):
            return ""

        def click_input(self):
            self.invoked = True

    class Invoke:
        def __init__(self, control):
            self.control = control

        def Invoke(self):
            self.control.invoked = True

    row = Control("Edit alarm, Dawn check, 7:00 AM, Only once, ", "DataItem")
    delete = Control("Delete", "Button")
    row.iface_invoke = Invoke(row)
    delete.iface_invoke = Invoke(delete)
    controls = [[row], [delete], [], []]
    monkeypatch.setattr(winapps_remote, "descendants", lambda window: controls.pop(0) if controls else [])
    monkeypatch.setattr(winapps_remote.time, "sleep", lambda seconds: None)
    winapps_remote.reset_clock_alarm_rows(object(), "Dawn check")
    assert row.invoked and delete.invoked


def test_taskmgr_state_reset_deletes_user_preferences(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr("demo.winapps.remote.run_hidden", lambda command, timeout=5.0: calls.append(command))
    reset_application_state({"checker": "uia_window_text", "launch_app": "taskmgr"})
    assert calls == [["reg.exe", "delete", r"HKCU\Software\Microsoft\Windows\CurrentVersion\TaskManager", "/f"]]


def test_cleanup_removes_search_overlay_and_navigated_control_panel(monkeypatch) -> None:
    stopped = []
    closed = []
    monkeypatch.setattr(winapps_remote, "stop_processes", lambda names: stopped.append(names))
    monkeypatch.setattr(winapps_remote, "close_windows", lambda pattern: closed.append(pattern))
    winapps_remote.cleanup_task({"folder": "fixture"})
    assert {"SearchHost.exe", "SearchApp.exe"} <= set(stopped[0])
    assert r"^Calculator$|^Settings$|^Control Panel$|^Programs$|^Task Manager$|^Registry Editor$|^Search$|^ms-settings:$|^Event Viewer$|^Pick an app$|^Copilot$" in closed


def test_reset_edge_favorite_removes_only_matching_url(tmp_path, monkeypatch) -> None:
    profile = tmp_path / "Microsoft" / "Edge" / "User Data" / "Default"
    profile.mkdir(parents=True)
    bookmarks = profile / "Bookmarks"
    bookmarks.write_text(json.dumps({"roots": {"bookmark_bar": {"children": [
        {"type": "url", "name": "Bench Beacon", "url": "file:///x"},
        {"type": "url", "name": "Keep Me", "url": "https://example.test"},
        {"type": "folder", "name": "Nested", "children": [{"type": "url", "name": "Bench Beacon", "url": "file:///y"}]},
    ]}}}), encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    reset_edge_favorite({"favorite": "Bench Beacon"})
    data = json.loads(bookmarks.read_text(encoding="utf-8"))
    children = data["roots"]["bookmark_bar"]["children"]
    assert [child.get("name") for child in children] == ["Keep Me", "Nested"]
    assert children[1]["children"] == []


def test_quota_exhausted_detection() -> None:
    from demo.winapps.bench import quota_exhausted

    # weekly/usage/rate limit error text, regardless of token counters
    for error in (
        "You've hit your weekly limit · resets 2am (Europe/Athens)",
        "You've hit your 5-hour limit · resets 9:50am (Europe/Athens)",
        "usage limit reached",
        "Rate limit exceeded",
        "out of API credits",
    ):
        assert quota_exhausted({"agent_error": error, "input_tokens": 5000, "tool_calls": 3}), error
    # zero tokens with zero tool calls means the launched attempt never ran, even without error text
    assert quota_exhausted({"agent_error": "", "input_tokens": 0, "tool_calls": 0, "launch_id": "x1"})
    # genuine attempts are never quota-invalid, even failed ones
    assert not quota_exhausted({"agent_error": "", "input_tokens": 20000, "tool_calls": 14, "launch_id": "x1"})
    assert not quota_exhausted({"agent_error": "some other failure", "input_tokens": 20000, "tool_calls": 14, "launch_id": "x1"})
    assert not quota_exhausted({"agent_error": "", "input_tokens": 0, "tool_calls": 5, "launch_id": "x1"})
    # pre-agent setup failures (no launch) must never classify as quota even though they are
    # zero-token by construction — misfiled setup errors hide VM/bridge regressions behind
    # "quota exhausted" aborts and the retry loop deletes the evidence
    assert not quota_exhausted({"agent_error": "", "input_tokens": 0, "tool_calls": 0})
    assert not quota_exhausted({"agent_error": "", "input_tokens": 0, "tool_calls": 0, "launch_id": ""})
    # a launched attempt that burned tokens but made no calls is a genuine (if broken) attempt
    assert not quota_exhausted({"agent_error": "", "input_tokens": 8000, "tool_calls": 0, "launch_id": "x1"})
    assert not quota_exhausted({"agent_error": "bridge failed", "tool_calls": 0, "launch_id": "x1"})
    assert not quota_exhausted({"input_tokens": 0, "output_tokens": 8, "tool_calls": 0, "launch_id": "x1"})


def test_windows_matrix_stops_and_resumes_only_refused_launches(tmp_path, monkeypatch) -> None:
    from contextlib import nullcontext
    from demo.winapps import bench

    args = ["--out", str(tmp_path), "--vm-key", "fake", "--vm-known-hosts", "fake",
            "--no-deploy", "--tools", "tiny-grounder", "--tasks", "1", "2"]
    monkeypatch.setattr(bench, "run_helper", lambda *a, **kw: {"ok": True, "passed": False})
    monkeypatch.setattr(bench, "start_mcp_server", lambda *a, **kw: {"ready": True, "port": 1234})
    monkeypatch.setattr(bench, "stop_interactive", lambda *a: None)
    monkeypatch.setattr(bench, "tcp_tunnel", lambda *a: nullcontext(1234))
    monkeypatch.setattr(bench, "read_server_log", lambda *a: ({"calls": 0}, []))
    monkeypatch.setattr(bench, "server_ready_at", lambda *a: None)
    launches = []

    def agent(*args):
        launches.append(args[-1])
        limited = len(launches) <= 3
        event = {"type": "result", "is_error": limited, "result": "You've hit your 5-hour limit" if limited else "",
                 "total_cost_usd": 0 if len(launches) <= 2 else 0.001,
                 "usage": {"input_tokens": 0 if len(launches) <= 2 else 500, "output_tokens": 0,
                           "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}
        return json.dumps(event), "", int(limited), False

    monkeypatch.setattr(bench, "run_agent", agent)
    assert bench.main(args) == 2
    assert len(launches) == 1
    path, = (tmp_path / "logs").glob("*.json")
    first = json.loads(path.read_text())
    assert first["valid"] is False and first["invalid_reason"] == "quota_exhausted"
    # A refused launch can be recognized by explicit usage even without the invalid flag.
    first.pop("invalid_reason")
    first["valid"] = True
    path.write_text(json.dumps(first))
    assert bench.main(args) == 2
    assert len(launches) == 2
    assert bench.main(args) == 2  # A billed interruption stops the matrix but stays scored.
    interrupted = json.loads(path.read_text())
    assert interrupted["valid"] and not interrupted["success"] and interrupted["input_tokens"] == 500
    assert bench.main(args) == 1
    assert len(launches) == 4
    assert len(list((tmp_path / "logs").glob("*.json.quota-*"))) == 2
    rows = [json.loads(line) for line in (tmp_path / "results.jsonl").read_text().splitlines()]
    assert len(rows) == 2 and all(r["valid"] and not r["success"] for r in rows)
    assert interrupted in rows
    assert bench.main(args) == 1
    assert len(launches) == 4  # Preserve real checker failures on resume.


def test_invalid_record_keeps_setup_reason(tmp_path) -> None:
    """A pre-launch failure record keeps its genuine setup reason instead of being overwritten
    with quota_exhausted — the overwrite misfiled an r17 VM-session failure for a full hour."""
    from demo.winapps.bench import invalid_record, parse_agent

    agent = parse_agent("claude:claude-haiku-5-5")
    record = invalid_record(agent, "tiny-grounder", type("T", (), {"id": "t1", "split": "dev", "held_out": False})(), 0,
                            "MCP server did not start: timed out waiting for interactive job", tmp_path)
    assert record["invalid_reason"].startswith("MCP server did not start")
    assert record["valid"] is False
    record2 = invalid_record(agent, "tiny-grounder", type("T", (), {"id": "t2", "split": "dev", "held_out": False})(), 0,
                             "reset/setup failed: no remote JSON output", tmp_path)
    assert record2["invalid_reason"].startswith("reset/setup failed")


def test_authentication_stops_winapps_matrix(tmp_path, monkeypatch):
    from demo.winapps import bench

    calls = []
    def execute(*args):
        calls.append(args)
        return {"auth_stop": True, "valid": False, "success": False, "invalid_reason": "authentication_failed"}
    monkeypatch.setattr(bench, "execute", execute)
    args = ["--out", str(tmp_path), "--vm-key", "fake", "--vm-known-hosts", "fake",
            "--no-deploy", "--tools", "tiny-grounder", "--tasks", "1", "2"]
    assert bench.main(args) == 2
    assert len(calls) == 1
