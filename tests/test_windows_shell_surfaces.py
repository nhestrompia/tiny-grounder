"""Windows shell reachability: Windows-key policy, visible-window filtering, the Taskbar surface,
shell-surface `open` targets and the compact open failure reason. Pure-Python fakes only."""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from grounder.records import Element, Page
from grounder_tool.server import uia
from grounder_tool.server.adapter import AdapterError, DesktopAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.receipts import compact_open_receipt


# ---- key policy ----------------------------------------------------------------------------------


@pytest.mark.parametrize("chord, canonical", [
    ("WIN", "WIN"),
    ("win+e", "WIN+E"),
    ("Windows+I", "WIN+I"),
    ("META+S", "WIN+S"),
    ("super+d", "WIN+D"),
    ("WIN+A", "WIN+A"),
    ("WIN+N", "WIN+N"),
    ("CTRL+ESC", "WIN"),
    ("control+escape", "WIN"),
    ("CONTROLORMETA+ESC", "WIN"),
])
def test_allowed_shell_chords_canonicalise_and_translate(chord, canonical):
    assert uia.uia_shell_chord(chord) == canonical
    sequence = uia.uia_key_sequence(chord)
    if canonical == "WIN":
        assert sequence == "{VK_LWIN}"
    else:
        assert sequence == "{VK_LWIN down}" + canonical[-1].lower() + "{VK_LWIN up}"


@pytest.mark.parametrize("chord, reason", [
    ("WIN+L", "locks the session"),
    ("WIN+X", "shut-down menu"),
    ("WIN+R", "Run dialog"),
    ("WIN+Q", "not an allowed"),
    ("WIN+SHIFT+S", "not an allowed"),
    ("WIN+TAB", "not an allowed"),
    ("WIN+1", "not an allowed"),
    ("CTRL+WIN+E", "not an allowed"),
    ("WIN+E+F", "not an allowed"),
    ("WIN+WIN", "not an allowed"),
])
def test_other_windows_key_chords_are_refused_naming_the_alternatives(chord, reason):
    assert uia.uia_shell_chord(chord) is None
    with pytest.raises(AdapterError) as caught:
        uia.uia_key_sequence(chord)
    assert caught.value.code == "invalid_argument"
    assert reason in caught.value.detail
    assert "WIN+E to open File Explorer" in caught.value.detail
    assert "WIN+I for Settings" in caught.value.detail
    assert "Taskbar" in caught.value.detail


@pytest.mark.parametrize("chord", ["ALT+TAB", "ALT+SHIFT+TAB", "ALT+ESC", "CTRL+SHIFT+ESC", "CTRL+ALT+DEL", "CTRL+ALT+DELETE"])
def test_global_focus_and_sign_out_chords_stay_refused(chord):
    with pytest.raises(AdapterError) as caught:
        uia.uia_key_sequence(chord)
    assert caught.value.code == "invalid_argument"
    if "TAB" in chord or chord == "ALT+ESC":
        assert "WIN+E" in caught.value.detail


def test_cmd_is_refused_with_the_ctrl_hint_and_plain_chords_are_unchanged():
    with pytest.raises(AdapterError) as caught:
        uia.uia_key_sequence("CMD+C")
    assert "use CTRL" in caught.value.detail
    assert uia.uia_key_sequence("ctrl+s") == "^s"
    assert uia.uia_key_sequence("escape") == "{ESC}"
    assert uia.uia_key_sequence("alt+f4") == "%{F4}"


def test_alt_f4_is_refused_only_on_the_desktop_and_taskbar():
    for class_name in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        with pytest.raises(AdapterError):
            uia.uia_refuse_shell_window_chord("%{F4}", class_name)
    uia.uia_refuse_shell_window_chord("%{F4}", "Notepad")
    uia.uia_refuse_shell_window_chord("^w", "Progman")


class _KeyWindow:
    def __init__(self, class_name="Windows.UI.Core.CoreWindow"):
        self._class_name = class_name

    def class_name(self):
        return self._class_name


def test_shell_chord_dispatches_without_requiring_the_acted_window_foreground(monkeypatch):
    sent = []
    monkeypatch.setattr(uia, "_window_handle", lambda _window: 7)
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 99)
    monkeypatch.setattr(uia, "activate_uia_window", lambda _window: False)
    monkeypatch.setattr(uia, "_send_key_sequence", lambda _target, sequence, **_kwargs: sent.append(sequence))
    control = SimpleNamespace(set_focus=lambda: (_ for _ in ()).throw(AssertionError("shell chords never move focus")))

    result = uia.perform_uia_action(_KeyWindow(), control, {"op": "key", "chord": "WIN+E"})

    assert sent == ["{VK_LWIN down}e{VK_LWIN up}"]
    assert result == {"method": "SendInput", "shell_chord": "WIN+E", "opens": "File Explorer"}


def test_ordinary_chords_still_require_foreground_and_alt_f4_is_refused_on_the_desktop(monkeypatch):
    sent = []
    monkeypatch.setattr(uia, "_window_handle", lambda _window: 7)
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 99)
    monkeypatch.setattr(uia, "activate_uia_window", lambda _window: False)
    monkeypatch.setattr(uia, "_send_key_sequence", lambda _target, sequence, **_kwargs: sent.append(sequence))

    with pytest.raises(AdapterError) as caught:
        uia.perform_uia_action(_KeyWindow("Notepad"), None, {"op": "key", "chord": "CTRL+S"})
    assert caught.value.code == "unavailable"
    with pytest.raises(AdapterError) as caught:
        uia.perform_uia_action(_KeyWindow("Progman"), None, {"op": "key", "chord": "ALT+F4"})
    assert "shut-down" in caught.value.detail
    assert sent == []


# ---- visible-window filtering and the taskbar --------------------------------------------------


def _record(handle, title, class_name, rect=(0, 0, 800, 600), **extra):
    return {"handle": handle, "title": title, "class_name": class_name, "rect": list(rect), "cloaked": 0, "ex_style": 0, "alpha": None, **extra}


def test_listable_windows_drop_cloaked_degenerate_and_transparent_windows_and_add_the_taskbar():
    records = [
        _record(1, "", "Shell_TrayWnd", (0, 728, 1024, 768)),
        _record(2, "Windows Input Experience", "Windows.UI.Core.CoreWindow", (0, 0, 1024, 768), cloaked=1),
        _record(3, "Windows Shell Experience Host", "Windows.UI.Core.CoreWindow", (500, 500, 501, 501)),
        _record(4, "Overlay", "ToolWindowClass", (0, 0, 300, 300), ex_style=uia.UIA_WS_EX_LAYERED | 0x80, alpha=0),
        _record(5, "Faded In", "ToolWindowClass", (0, 0, 300, 300), ex_style=uia.UIA_WS_EX_LAYERED, alpha=255),
        _record(6, "", "SomeUntitledHelper"),
        _record(7, "Other Desktop - Notepad", "Notepad", cloaked=2),
        _record(8, "Notes - Notepad", "Notepad"),
        _record(9, "Program Manager", "Progman", (0, 0, 1024, 768)),
        _record(10, "", "Shell_SecondaryTrayWnd", (1024, 766, 2048, 768)),
    ]

    kept = uia.uia_listable_windows(records)

    assert [item["handle"] for item in kept] == [1, 5, 8, 9, 10]
    assert kept[0]["title"] == "Taskbar"
    assert kept[-1]["title"] == "Taskbar (secondary display)"


def test_cloaked_hosted_content_window_paired_with_a_visible_frame_is_kept():
    records = [
        _record(20, "Settings", "ApplicationFrameWindow", (0, 0, 400, 300)),
        _record(21, "Settings", "Windows.UI.Core.CoreWindow", (8, 8, 392, 292), cloaked=1),
        _record(22, "Calculator", "Windows.UI.Core.CoreWindow", (8, 8, 392, 292), cloaked=1),
    ]
    assert [item["handle"] for item in uia.uia_listable_windows(records)] == [20, 21]
    # A cloaked frame (another virtual desktop) does not vouch for its content window.
    records[0]["cloaked"] = 2
    assert uia.uia_listable_windows(records) == []


def _fake_win32gui(windows):
    return SimpleNamespace(
        EnumWindows=lambda proc, extra: [proc(hwnd, extra) for hwnd in windows],
        IsWindowVisible=lambda hwnd: windows[hwnd].get("visible", True),
        GetWindowText=lambda hwnd: windows[hwnd]["title"],
        GetClassName=lambda hwnd: windows[hwnd]["class_name"],
        GetWindowRect=lambda hwnd: tuple(windows[hwnd]["rect"]),
        GetWindowLong=lambda hwnd, index: 0,
        GetWindow=lambda hwnd, cmd: 0,
        GetForegroundWindow=lambda: 0,
    )


def test_enumeration_lists_the_untitled_taskbar_and_skips_degenerate_windows(monkeypatch):
    windows = {
        101: {"title": "", "class_name": "Shell_TrayWnd", "rect": (0, 728, 1024, 768)},
        102: {"title": "Windows Shell Experience Host", "class_name": "Windows.UI.Core.CoreWindow", "rect": (5, 5, 6, 6)},
        103: {"title": "", "class_name": "Chrome_WidgetWin_0", "rect": (0, 0, 10, 10)},
        104: {"title": "Hidden", "class_name": "Notepad", "rect": (0, 0, 800, 600), "visible": False},
        105: {"title": "Program Manager", "class_name": "Progman", "rect": (0, 0, 1024, 768)},
    }
    monkeypatch.setitem(sys.modules, "win32gui", _fake_win32gui(windows))
    assert uia.uia_listable_window_handles() == [101, 105]


def test_taskbar_surface_info_is_titled_and_marked_auxiliary(monkeypatch):
    windows = {
        101: {"title": "", "class_name": "Shell_TrayWnd", "rect": (0, 728, 1024, 768)},
        105: {"title": "Program Manager", "class_name": "Progman", "rect": (0, 0, 1024, 768)},
    }
    monkeypatch.setitem(sys.modules, "win32gui", _fake_win32gui(windows))
    monkeypatch.setitem(sys.modules, "win32process", SimpleNamespace(GetWindowThreadProcessId=lambda hwnd: (0, 40)))
    adapter = object.__new__(uia.UIAutomationAdapter)
    adapter._process_metadata_cache = {40: {"exe": "", "exe_base": "explorer.exe", "aumid": ""}}

    taskbar = adapter._surface_info_for_handle(101)
    desktop = adapter._surface_info_for_handle(105)

    assert taskbar["title"] == "Taskbar" and taskbar["auxiliary"] == "taskbar"
    assert desktop["title"] == "Program Manager" and "auxiliary" not in desktop


# ---- default-surface choice with the taskbar listed ----------------------------------------------


class _ShellUIA(DesktopAdapter):
    name = "uia"
    capabilities = {"extract": True, "click": True, "key": True}
    capability_notes: dict = {}

    def __init__(self, taskbar_active=False):
        self.taskbar_active = taskbar_active
        self.shell_opened_surfaces: set[str] = set()
        self.extra: list[dict] = []
        self._surfaces: dict = {}

    def surfaces(self):
        listed = [
            {"id": "uia-101", "kind": "desktop.window", "title": "Taskbar", "active": self.taskbar_active, "auxiliary": "taskbar", "app": "40", "pid": 40},
            {"id": "uia-105", "kind": "desktop.window", "title": "Program Manager", "active": False, "app": "40", "pid": 40, "handle": 105},
            *self.extra,
        ]
        self._surfaces = {item["id"]: dict(item) for item in listed}
        return listed

    def snapshot(self, surface):
        return Page(surface, f"uia://{surface}", "fixture", surface, [800, 600], [800, 600], [Element(0, "button", "Start", node_id="start")])

    def act(self, surface, action, node_id=None):
        return {"ok": True}

    def open_target(self, kind, target, disposition="current"):
        return target

    def crop_bounds(self, surface, node_id):
        return None


def test_an_inactive_taskbar_never_becomes_the_default_surface():
    core = GrounderCore(_ShellUIA())
    try:
        assert core._resolve_surface(None).id == "uia-105"
        assert core._resolve_surface(None, read_only=True).id == "uia-105"
        assert core._resolve_surface("uia-101").id == "uia-101"
        assert any(item["title"] == "Taskbar" for item in core._sync_surfaces())
    finally:
        core.close()


def test_a_foreground_taskbar_is_the_default_surface():
    core = GrounderCore(_ShellUIA(taskbar_active=True))
    try:
        assert core._resolve_surface(None).id == "uia-101"
    finally:
        core.close()


def test_windows_opened_by_a_shell_chord_are_disclosed_across_processes():
    adapter = _ShellUIA()
    core = GrounderCore(adapter)
    try:
        core._resolve_surface("uia-105")
        before = {item["id"] for item in core._sync_surfaces()}
        adapter.extra = [{"id": "uia-300", "kind": "desktop.window", "title": "Settings", "active": True, "app": "77", "pid": 77}]
        assert core.windows_opened_since(before, parent_surface="uia-105") == []
        adapter.shell_opened_surfaces = {"uia-300"}
        assert core.windows_opened_since(before, parent_surface="uia-105") == [{"surface": "uia-300", "title": "Settings", "active": True}]
    finally:
        core.close()


# ---- open: shell surfaces and known folders -------------------------------------------------------


def test_shell_launch_map_resolves_os_surfaces_and_known_folders_only():
    resolver = {"{374DE290-123F-4565-9164-39C4925E467B}": r"C:\Users\me\Downloads"}.get

    assert uia.uia_shell_launch("app", "Settings") == {"startfile": "ms-settings:", "label": "Settings"}
    assert uia.uia_shell_launch("app", " file   explorer ") == {"argv": ["explorer.exe"], "label": "File Explorer"}
    assert uia.uia_shell_launch("app", "Explorer")["argv"] == ["explorer.exe"]
    assert uia.uia_shell_launch("app", "Downloads", known_folder_path=resolver)["argv"] == ["explorer.exe", r"C:\Users\me\Downloads"]
    assert uia.uia_shell_launch("document", "downloads", known_folder_path=resolver)["argv"] == ["explorer.exe", r"C:\Users\me\Downloads"]
    assert uia.uia_shell_launch("document", "Documents", known_folder_path=lambda _id: None)["argv"] == ["explorer.exe", "shell:Personal"]
    for name in ("Desktop", "Pictures", "Music", "Videos"):
        assert uia.uia_shell_launch("app", name, known_folder_path=lambda _id: None)["argv"][0] == "explorer.exe"
    # Not a launcher: app names, Start-menu display names and non-folder documents keep today's path.
    for kind, name in (("app", "Notepad"), ("app", "Calculator"), ("app", "Date & Time settings"), ("document", "Settings"),
                       ("document", r"C:\Users\me\notes.txt"), ("window", "Settings"), ("app", "")):
        assert uia.uia_shell_launch(kind, name) is None


def _open_adapter(monkeypatch):
    adapter = object.__new__(uia.UIAutomationAdapter)
    monkeypatch.setattr(adapter, "surfaces", lambda: [], raising=False)
    monkeypatch.setattr(adapter, "_wait_for_surface", lambda before: "uia-500", raising=False)
    monkeypatch.setattr(adapter, "_window_for", lambda surface: object(), raising=False)
    monkeypatch.setattr(adapter, "_activation_window_for", lambda window: window, raising=False)
    monkeypatch.setattr(adapter, "wait_for_content_ready", lambda surface: (surface, None), raising=False)
    monkeypatch.setattr(uia, "activate_uia_window", lambda window: True)
    return adapter


def test_open_target_launches_shell_surfaces_before_treating_names_as_programs(monkeypatch):
    adapter = _open_adapter(monkeypatch)
    launched: list = []
    monkeypatch.setattr(uia.subprocess, "Popen", lambda argv, shell=False: launched.append(("popen", list(argv))))
    monkeypatch.setattr(uia.os, "startfile", lambda target: launched.append(("startfile", target)), raising=False)
    monkeypatch.setattr(uia, "_known_folder_path", lambda _id: r"C:\Users\me\Documents")

    assert adapter.open_target("app", "Settings") == "uia-500"
    assert adapter.open_target("app", "File Explorer") == "uia-500"
    assert adapter.open_target("document", "Documents") == "uia-500"
    assert adapter.open_target("app", "notepad") == "uia-500"
    assert launched == [
        ("startfile", "ms-settings:"),
        ("popen", ["explorer.exe"]),
        ("popen", ["explorer.exe", r"C:\Users\me\Documents"]),
        ("popen", ["notepad"]),
    ]


def test_open_target_failure_names_the_os_error_and_what_open_accepts(monkeypatch):
    adapter = _open_adapter(monkeypatch)

    def missing(argv, shell=False):
        raise FileNotFoundError(2, "The system cannot find the file specified")

    monkeypatch.setattr(uia.subprocess, "Popen", missing)
    with pytest.raises(AdapterError) as caught:
        adapter.open_target("app", "Paint Studio")
    assert caught.value.code == "open_failed"
    assert "could not launch 'Paint Studio'" in caught.value.detail
    assert "cannot find the file" in caught.value.detail
    assert "Settings, File Explorer" in caught.value.detail


# ---- compact open receipt failure reason -----------------------------------------------------------


def test_compact_open_receipt_keeps_one_short_failure_reason():
    base = {"status": "unsupported", "identity": {"title": "Program Manager", "url": "uia://Program%20Manager"}, "post_state": {}}
    fallback = "desktop application fallback failed: open_failed: could not launch 'Paint Studio': [WinError 2] missing"
    out = compact_open_receipt({**base, "failures": ["no visible safe navigation edge reaches the destination", fallback, "later note"]})
    assert out["failure"] == fallback

    out = compact_open_receipt({**base, "failures": ["first", "x" * 900]})
    assert out["failure"].startswith("xxx") and out["failure"].endswith("…")
    assert len(out["failure"]) <= 320

    assert "failure" not in compact_open_receipt({**base, "failures": []})


def test_compact_open_receipt_is_byte_identical_for_arrived_opens():
    arrived = {
        "status": "arrived",
        "identity": {"title": "Orders", "url": "http://shop.test/orders"},
        "post_state": {"navigation": [{"ref": "web-1:r2:n4", "label": "Next"}]},
        "path_taken": [{"edge": {"label": "Orders"}}],
    }
    plain = json.dumps(compact_open_receipt(arrived), sort_keys=True)
    with_failures = json.dumps(compact_open_receipt({**arrived, "failures": ["sort: unsupported"]}), sort_keys=True)
    assert plain == with_failures
    assert "failure" not in plain


def test_shell_chord_receipt_names_the_surface_it_opened(monkeypatch):
    adapter = object.__new__(uia.UIAutomationAdapter)
    adapter._surfaces = {"uia-300": {"id": "uia-300", "title": "Home - File Explorer"}}
    waits = []

    def wait(before, timeout):
        waits.append(timeout)
        return "uia-300"

    monkeypatch.setattr(adapter, "wait_for_new_surface", wait, raising=False)
    result: dict = {}
    adapter._note_shell_chord_surface("WIN+E", {"uia-105"}, result)
    assert result["shell_surface"] == {"surface": "uia-300", "title": "Home - File Explorer"}
    assert adapter.shell_opened_surfaces == {"uia-300"}

    # The adapter falls back to the already-active surface on timeout: that is not an arrival.
    result = {}
    adapter._note_shell_chord_surface("WIN", {"uia-300"}, result)
    assert result == {} and adapter.shell_opened_surfaces == set()
    assert waits == [6.0, 2.0]
