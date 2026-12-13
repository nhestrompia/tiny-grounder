"""Offline tests for the Windows app benchmark harness; no SSH, VM or agent CLI is used."""
from __future__ import annotations

import json
import re

from demo.winapps.bench import build_prompt, proxy_command
from demo.winapps.model import interleave, load_tasks
import demo.winapps.remote as winapps_remote
from demo.winapps.remote import read_jsonc, recursive_values, reset_application_state, reset_edge_favorite
from demo.winapps.tools import DEFAULT_ARMS, TOOLS, tool_spec
from demo.macapps.proxy import session_control_escape_args


def test_task_loading_balanced_schema_and_no_local_paths() -> None:
    tasks = load_tasks()
    assert len(tasks) == 30
    assert [task.n for task in tasks] == list(range(1, 31))
    assert sum(task.split == "dev" for task in tasks) == 15
    assert sum(task.split == "heldout" for task in tasks) == 15
    assert all(task.patterns for task in tasks)
    assert all(task.available for task in tasks)
    assert "/Users/" not in json.dumps([task.raw for task in tasks])


def test_fixture_status_expectation_is_enforced(monkeypatch) -> None:
    class Info:
        name = "Status: sheet closed"

    class Control:
        element_info = Info()

    monkeypatch.setattr(winapps_remote, "wait_window", lambda *args, **kwargs: object())
    monkeypatch.setattr(winapps_remote, "windows_matching", lambda *args, **kwargs: [])
    monkeypatch.setattr(winapps_remote, "descendants", lambda window: [Control()])
    result = winapps_remote.check_fixture({"expect": {"modal_absent": 1, "status": "Status: sheet closed"}})
    assert result["passed"]
    monkeypatch.setattr(winapps_remote, "descendants", lambda window: [])
    result = winapps_remote.check_fixture({"expect": {"modal_absent": 1, "status": "Status: sheet closed"}})
    assert not result["passed"]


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
    assert set(DEFAULT_ARMS) == {"tiny-grounder", "agent-desktop", "windows-mcp", "terminator"}
    for name in DEFAULT_ARMS:
        spec = tool_spec(name)
        assert spec.version and spec.official_source and spec.install and spec.requirements and spec.enforcement
    assert TOOLS["agent-desktop"].version == "1.4.0"
    assert TOOLS["windows-mcp"].version == "0.9.1"
    assert TOOLS["terminator"].version == "0.24.28"


def test_competitor_escape_hatches_are_hidden() -> None:
    expectations = {
        "agent-desktop": ["desktop_sandbox_exec", "desktop_sandbox_create", "desktop_skills_get", "desktop_trace", "desktop_clipboard_set", "desktop_session_start", "desktop_launch", "desktop_list_apps"],
        "windows-mcp": ["Powershell", "Registry", "Scrape", "Browser", "Launch", "Clipboard"],
        "terminator": ["copy_content", "glob_files", "grep_files", "open_application", "ask_user", "run_workflow"],
    }
    for arm, names in expectations.items():
        patterns = [re.compile(pattern) for pattern in TOOLS[arm].forbidden_patterns]
        assert all(any(pattern.search(name) for pattern in patterns) for name in names), arm


def test_terminator_native_batch_tool_is_visible() -> None:
    patterns = [re.compile(pattern) for pattern in TOOLS["terminator"].forbidden_patterns]
    assert not any(pattern.search("execute_sequence") for pattern in patterns)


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


def test_windows_session_control_input_is_detected() -> None:
    assert session_control_escape_args({"keys": ["win", "l"]})
    assert session_control_escape_args({"key": "ctrl+alt+delete"})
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


def test_clock_alarm_state_reset_removes_packaged_local_state(tmp_path, monkeypatch) -> None:
    state = tmp_path / "Packages" / "Microsoft.WindowsAlarms_8wekyb3d8bbwe" / "LocalState"
    state.mkdir(parents=True)
    (state / "alarms.dat").write_text("seed", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    reset_application_state({"checker": "clock_alarm"})
    assert not state.exists()


def test_taskmgr_state_reset_deletes_user_preferences(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr("demo.winapps.remote.run_hidden", lambda command, timeout=5.0: calls.append(command))
    reset_application_state({"checker": "uia_window_text", "launch_app": "taskmgr"})
    assert calls == [["reg.exe", "delete", r"HKCU\Software\Microsoft\Windows\CurrentVersion\TaskManager", "/f"]]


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
