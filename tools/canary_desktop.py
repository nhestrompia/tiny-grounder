"""Isolated native canary tasks and their programmatic checks."""
from __future__ import annotations

import dataclasses
import os
import plistlib
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager, suppress
from functools import partial
from pathlib import Path
from typing import ClassVar

from grounder.extract.ax import AXDUMP, AxdumpError, dump_page, run_ax_action
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.bench import BenchRecorder
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.uia import UIAutomationAdapter
from grounder_tool.server.safety import SafetyPolicy
from tools.canary import REPO, Attempt, Prepared, Target, Task, Unavailable


TASKS = (
    Task("mac-fixture", "macos", "GrounderFixture", "Set a checkbox and invoke a menu command"),
    Task("mac-document", "macos", "Finder + TextEdit", "Open a scratch folder and save an edit to its document"),
    Task("mac-settings", "macos", "System Settings", "Navigate to Language & Region without changing settings"),
    Task("mac-calculator", "macos", "Calculator", "Compute a result and leave it on the display"),
    Task("mac-note", "macos", "Notes", "Append text to a local throwaway note"),
    Task("mac-finder-icon-view", "macos", "Finder", "Switch a scratch folder to icon view with the toolbar icon"),
    Task("mac-preview-markup", "macos", "Preview", "Show the markup toolbar from its icon-only toolbar control",
         "not-live-verified"),
    Task("mac-fixture-icon-bold", "macos", "GrounderFixture", "Invoke the bold icon action",
         ax_gap_slice=True, gap_type="unnamed"),
    Task("mac-fixture-icon-brush", "macos", "GrounderFixture", "Invoke the brush icon action",
         ax_gap_slice=True, gap_type="unnamed"),
    Task("mac-fixture-icon-star", "macos", "GrounderFixture", "Invoke the star icon action",
         ax_gap_slice=True, gap_type="unnamed"),
    Task("mac-fixture-icon-tag", "macos", "GrounderFixture", "Invoke the tag icon action",
         ax_gap_slice=True, gap_type="unnamed"),
    Task("mac-fixture-icon-share", "macos", "GrounderFixture", "Invoke the share icon action",
         ax_gap_slice=True, gap_type="unnamed"),
    Task("mac-fixture-icon-archive", "macos", "GrounderFixture", "Invoke the archive icon action",
         ax_gap_slice=True, gap_type="unnamed"),
    Task("mac-fixture-icon-grid", "macos", "GrounderFixture", "Invoke the grid icon action",
         ax_gap_slice=True, gap_type="absent"),
    Task("mac-fixture-icon-pulse", "macos", "GrounderFixture", "Invoke the pulse icon action",
         ax_gap_slice=True, gap_type="absent"),
    Task("win-notepad", "windows", "Notepad", "Save an edit to a scratch document", "not-live-verified"),
    Task("win-calculator", "windows", "Calculator", "Compute a result and leave it on the display", "not-live-verified"),
    Task("win-explorer", "windows", "File Explorer", "Navigate to a named scratch subfolder", "not-live-verified"),
    Task("win-explorer-select", "windows", "File Explorer", "Select a named file in a scratch folder", "not-live-verified"),
    Task("win-settings", "windows", "Settings", "Navigate to About without changing settings", "not-live-verified"),
)

FIXTURE = REPO / ("grounder/extract/macos/Fixtures/GrounderFixture/.build/release/"
                  "GrounderFixture.app/Contents/MacOS/GrounderFixture")
BASELINE = "Canary draft.\n"
EDIT_LINE = "Ready for review."
TEXT = BASELINE + EDIT_LINE + "\n"
NOTE_LINE = "Reviewed in the canary."
CALC_OPERANDS = (48, 7)
CALC_RESULT = str(CALC_OPERANDS[0] * CALC_OPERANDS[1])
CALC_PROMPT = (
    f"Calculate {CALC_OPERANDS[0]} times {CALC_OPERANDS[1]} in Calculator. "
    "Leave the result on the display and call done."
)
SETTINGS_PANE = "Language & Region"
ICON_GAP_TASKS = {
    "mac-fixture-icon-bold": ("bold", "Icon Bold", "bold toolbar icon"),
    "mac-fixture-icon-brush": ("brush", "Icon Brush", "paintbrush toolbar icon"),
    "mac-fixture-icon-star": ("star", "Icon Star", "star toolbar icon"),
    "mac-fixture-icon-tag": ("tag", "Icon Tag", "tag toolbar icon"),
    "mac-fixture-icon-share": ("share", "Icon Share", "share toolbar icon"),
    "mac-fixture-icon-archive": ("archive", "Icon Archive", "archive toolbar icon"),
    "mac-fixture-icon-grid": ("grid", "Icon Grid", "blue circular grid icon"),
    "mac-fixture-icon-pulse": ("pulse", "Icon Pulse", "purple circular pulse icon"),
}


def wait_for(check, message: str, timeout: float = 10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.2)
    raise Unavailable(message)


def command(*argv: str, timeout: int = 15) -> str:
    result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} exited with status {result.returncode}")
    return result.stdout.strip()


def mac_pid(name: str) -> int:
    result = subprocess.run(["/usr/bin/pgrep", "-x", name], capture_output=True, text=True, timeout=5)
    pids = result.stdout.split()
    if len(pids) > 1:
        raise Unavailable(f"Close duplicate {name} processes before running the canary.")
    return int(pids[0]) if pids else 0


def terminate(pid: int) -> None:
    with suppress(ProcessLookupError):
        os.kill(pid, signal.SIGTERM)


def start_exclusive(stack: ExitStack, app: str, url: str = "") -> int:
    if mac_pid(app):
        raise Unavailable(f"Close {app} before running its canary task.")
    command("/usr/bin/open", "-a", app, *([url] if url else []))
    pid = wait_for(lambda: mac_pid(app), f"{app} did not start.")
    stack.callback(terminate, pid)
    return pid


def mac_page(target: Target, binary: Path):
    return dump_page(pid=target.pid, window_title=target.title, binary=binary, timeout=8)


def mac_wait(target: Target, binary: Path):
    def loaded():
        with suppress(AxdumpError):
            return mac_page(target, binary)
        return None

    return wait_for(loaded, f"Cannot read the scoped {target.app} window. Check macOS Accessibility access.")


def mac_action(target: Target, binary: Path, op: str, node=None, **fields):
    expected = {"tag": node.tag, "label": node.text, "bounds": list(node.abs_box)} if node else None
    return run_ax_action(
        target.app, {"op": op, **fields}, node_id=node.node_id if node else None, expected=expected,
        binary=binary, pid=target.pid, window_title=target.title,
    )


def exact_text(page, text: str) -> bool:
    return any(text.casefold() in {element.text.strip().casefold(), str(element.value).strip().casefold()}
               for element in page.elements)


def file_contains(path: Path) -> bool:
    try:
        return path.read_text(encoding="utf-8-sig") == TEXT
    except (FileNotFoundError, UnicodeDecodeError):
        return False


def notes(script: str, *args: str) -> str:
    try:
        return command("/usr/bin/osascript", "-e", script, *args, timeout=20)
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        raise Unavailable("Notes needs an enabled On My Mac account and permission for Notes automation.") from exc


NOTE_CREATE = """
on run argv
    set labelText to item 1 of argv
    tell application "Notes"
        set a to first account whose name is "On My Mac"
        set n to make new note at default folder of a with properties {body:"<div>" & labelText & "</div>"}
        return id of n
    end tell
end run
"""


def note_action(note_id: str, statement: str, *args: str) -> str:
    return notes(f"""
on run argv
    set noteID to item 1 of argv
    tell application "Notes"
        set a to first account whose name is "On My Mac"
        set n to first note of default folder of a whose id is noteID
        {statement}
    end tell
end run
""", note_id, *args)


def applescript(script: str) -> str:
    return command("/usr/bin/osascript", "-e", script, timeout=10)


def finder_window_view(title: str) -> str:
    script = 'tell application "Finder" to get current view of first window whose name is ' + json_escape(title)
    return applescript(script)


def set_finder_window_view(title: str, view: str) -> None:
    script = f'tell application "Finder" to set current view of first window whose name is {json_escape(title)} to {view} view'
    applescript(script)


def finder_sidebar_width(title: str) -> int | None:
    script = 'tell application "Finder" to get sidebar width of first window whose name is ' + json_escape(title)
    try:
        return int(applescript(script))
    except Exception:
        return None


def restore_finder_sidebar(title: str, width: int) -> None:
    script = f'tell application "Finder" to set sidebar width of first window whose name is {json_escape(title)} to {int(width)}'
    with suppress(Exception):
        applescript(script)


def hide_finder_sidebar(title: str) -> None:
    script = 'tell application "Finder" to set sidebar width of first window whose name is ' + json_escape(title) + ' to 0'
    with suppress(Exception):
        applescript(script)


def close_finder_window(title: str) -> None:
    script = 'tell application "Finder" to close every window whose name is ' + json_escape(title)
    with suppress(Exception):
        applescript(script)


def json_escape(text: str) -> str:
    import json

    return json.dumps(text)


def menu_item_exists(app: str, menu: str, item: str) -> bool:
    script = f"""
tell application "System Events"
    tell process {json_escape(app)}
        if exists menu item {json_escape(item)} of menu {json_escape(menu)} of menu bar item {json_escape(menu)} of menu bar 1 then return true
    end tell
end tell
return false
"""
    try:
        return applescript(script) == "true"
    except Exception:
        return False


def write_png(path: Path) -> None:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (640, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((40, 40, 600, 360), outline="black", width=4)
    draw.text((90, 180), "Canary Preview", fill="black")
    image.save(path)


def setup_mac(task: Task, stack: ExitStack, scratch: Path, binary: Path, fixture: Path) -> Prepared:
    state = lambda target: mac_page(target, binary)
    if task.id == "mac-fixture":
        if not fixture.is_file():
            raise Unavailable("Build the GrounderFixture app bundle or pass --fixture.")
        proc = subprocess.Popen([str(fixture)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop_fixture():
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)

        stack.callback(stop_fixture)
        target = Target(task.app, "GrounderFixture", pid=proc.pid)
        mac_wait(target, binary)

        def checked():
            return any(node.text == "Enable fixture mode" and node.checked is True for node in state(target).elements)

        def verify(_):
            return checked() and exact_text(state(target), "Status: ready")

        def solve():
            node = next(node for node in state(target).elements if node.text == "Enable fixture mode")
            mac_action(target, binary, "click", node)
            mac_action(target, binary, "menu", path=["Fixture", "Mark Ready"])
            return Attempt(done=True)

        return Prepared("Enable fixture mode and choose Fixture > Mark Ready. Then call done.", verify, solve,
                        "live-actions", targets=(target,))

    if task.id in ICON_GAP_TASKS:
        if not fixture.is_file():
            raise Unavailable("Build the GrounderFixture app bundle or pass --fixture.")
        key, menu_title, visual = ICON_GAP_TASKS[task.id]
        proc = subprocess.Popen([str(fixture)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop_icon_fixture():
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)

        stack.callback(stop_icon_fixture)
        target = Target(task.app, "GrounderFixture Icons", pid=proc.pid)
        mac_wait(target, binary)
        expected = f"Icon status: {key}-done"

        def verify(_):
            return exact_text(state(target), expected)

        def solve():
            mac_action(target, binary, "menu", path=["Fixture", menu_title])
            wait_for(lambda: verify(Attempt()), "The fixture icon action did not update its status.")
            return Attempt(done=True)

        return Prepared(
            f"In the GrounderFixture Icons window, click the {visual} for the {key} action. "
            "Do not use the Fixture menu or keyboard shortcuts. Then call done.",
            verify, solve, "live-actions", targets=(target,),
        )

    if task.id == "mac-document":
        path = scratch / f"{scratch.name}.txt"
        path.write_text(BASELINE, encoding="utf-8")
        command("/usr/bin/open", "-a", "Finder", str(scratch))
        finder = Target("Finder", scratch.name, pid=mac_pid("Finder"), read_only=True)
        mac_wait(finder, binary)
        stack.callback(mac_action, finder, binary, "key", chord="cmd+w")
        if mac_pid("TextEdit"):
            raise Unavailable("Close TextEdit before running the scratch document task.")
        command("/usr/bin/open", "-a", "TextEdit", str(path))
        pid = wait_for(lambda: mac_pid("TextEdit"), "TextEdit did not start.")
        stack.callback(terminate, pid)
        editor = Target("TextEdit", path.name, pid=pid)
        mac_wait(editor, binary)

        def solve():
            area = next(node for node in state(editor).elements if node.tag == "AXTextArea")
            mac_action(editor, binary, "type", area, text=TEXT, replace=True)
            mac_action(editor, binary, "key", chord="cmd+s")
            wait_for(lambda: file_contains(path), "TextEdit did not save the scratch file.")
            return Attempt(done=True)

        return Prepared(f"In the scratch Finder window, locate {path.name}. In its TextEdit window, append "
                        f"'{EDIT_LINE}' on its own line, save, then call done.",
                        lambda _: file_contains(path), solve, "live-actions", targets=(editor, finder))

    if task.id == "mac-settings":
        general = "x-apple.systempreferences:com.apple.settings.General"
        target = Target(task.app, "", pid=start_exclusive(stack, task.app, general), read_only=True)
        mac_wait(target, binary)

        def verify(_):
            page = state(target)
            return page.title == SETTINGS_PANE and exact_text(page, "Number format")

        def solve():
            node = wait_for(
                lambda: next((node for node in state(target).elements
                              if node.tag == "AXButton" and node.text == SETTINGS_PANE), None),
                "System Settings did not show Language & Region in General.",
            )
            mac_action(target, binary, "click", node)
            wait_for(lambda: verify(Attempt()), "System Settings did not reach Language & Region.")
            return Attempt(done=True)

        return Prepared(f"Open General > {SETTINGS_PANE} in System Settings without changing any settings. Then call done.",
                        verify, solve, "live-actions", targets=(target,))

    if task.id == "mac-calculator":
        target = Target(task.app, "", pid=start_exclusive(stack, task.app))
        mac_wait(target, binary)

        def verify(_):
            return any(node.tag in {"AXStaticText", "AXTextField"} and
                       CALC_RESULT in {str(value).strip().strip("\u200e\u200f") for value in (node.text, node.value)}
                       for node in state(target).elements)

        def solve():
            left, right = map(str, CALC_OPERANDS)
            for chord in ("escape", *left, "shift+8", *right, "return"):
                mac_action(target, binary, "key", chord=chord)
            wait_for(lambda: verify(Attempt()), "Calculator did not show the expected display value.")
            return Attempt(done=True)

        mac_action(target, binary, "key", chord="escape")
        return Prepared(CALC_PROMPT, verify, solve, "live-actions", targets=(target,))

    if task.id == "mac-note":
        title = scratch.name
        was_running = bool(mac_pid("Notes"))
        if notes('tell application "Notes" to count (accounts whose name is "On My Mac")') != "1":
            if not was_running and (pid := mac_pid("Notes")):
                stack.callback(terminate, pid)
            raise Unavailable("Notes has no enabled On My Mac account. No note was created.")
        pid = mac_pid("Notes")
        if not was_running and pid:
            stack.callback(terminate, pid)
        note_id = notes(NOTE_CREATE, title)
        stack.callback(note_action, note_id, "delete n")
        note_action(note_id, "show n")
        target = Target(task.app, title, pid=pid)
        mac_wait(target, binary)

        def verify(_):
            return NOTE_LINE in note_action(note_id, "return body of n")

        def solve():
            note_action(note_id, 'set body of n to (body of n) & "<div>" & (item 2 of argv) & "</div>"', NOTE_LINE)
            return Attempt(done=True)

        return Prepared(f"In the throwaway note {title}, append '{NOTE_LINE}' on a new line. Then call done.",
                        verify, solve, "live-app-state", targets=(target,))
    if task.id == "mac-finder-icon-view":
        view = "icon"
        shortcut = "cmd+1"
        for name in ("amber.txt", "birch.txt", "cedar.txt"):
            (scratch / name).write_text(name, encoding="utf-8")
        command("/usr/bin/open", "-a", "Finder", str(scratch))
        target = Target("Finder", scratch.name, pid=mac_pid("Finder"))
        mac_wait(target, binary)
        stack.callback(close_finder_window, scratch.name)
        sidebar_width = finder_sidebar_width(scratch.name)
        hide_finder_sidebar(scratch.name)
        if sidebar_width is not None:
            stack.callback(restore_finder_sidebar, scratch.name, sidebar_width)
        initial = "list"
        set_finder_window_view(scratch.name, initial)
        wait_for(lambda: finder_window_view(scratch.name) == f"{initial} view", f"Finder did not enter {initial} view.")

        def verify(_):
            return finder_window_view(scratch.name) == f"{view} view"

        def solve():
            mac_action(target, binary, "key", chord=shortcut)
            wait_for(lambda: verify(Attempt()), f"Finder did not enter {view} view.")
            return Attempt(done=True)

        return Prepared(
            f"In the scratch Finder window, use the toolbar's {view}-view icon (not a keyboard shortcut) "
            f"to switch the folder to {view} view. Then call done.",
            verify, solve, "live-actions", targets=(target,),
        )

    if task.id == "mac-preview-markup":
        path = scratch / "canary-preview.png"
        write_png(path)
        target = Target(task.app, path.name, pid=start_exclusive(stack, task.app, str(path)))
        mac_wait(target, binary)

        def shown():
            return menu_item_exists("Preview", "View", "Hide Markup Toolbar")

        initially_shown = shown()
        if initially_shown:
            mac_action(target, binary, "key", chord="cmd+shift+a")
            wait_for(lambda: not shown(), "Preview did not hide its initial markup toolbar.")

        def restore_markup_state():
            try:
                if shown() != initially_shown:
                    mac_action(target, binary, "key", chord="cmd+shift+a")
            except Exception:
                pass

        stack.callback(restore_markup_state)

        def verify(_):
            return shown()

        def solve():
            mac_action(target, binary, "key", chord="cmd+shift+a")
            wait_for(lambda: verify(Attempt()), "Preview did not show the markup toolbar.")
            return Attempt(done=True)

        return Prepared(
            "In Preview, use the toolbox/markup icon in the toolbar (not the View menu or a keyboard shortcut) "
            "to show the markup toolbar. Do not edit the image. Then call done.",
            verify, solve, "live-ui-state", targets=(target,),
        )

    raise ValueError("unknown macOS task")


def win_open(path: str) -> None:
    os.startfile(path)


def setup_windows(task: Task, stack: ExitStack, scratch: Path) -> Prepared:
    try:
        from pywinauto import Desktop
        from pywinauto.keyboard import send_keys
    except ImportError as exc:
        raise Unavailable("Install tiny-grounder[windows] in the Windows guest.") from exc

    desktop = Desktop(backend="uia")
    existing = {int(window.handle) for window in desktop.windows()}

    def open_window(launch, title_matches):
        if any(title_matches(window.window_text()) for window in desktop.windows()):
            raise Unavailable(f"Close existing {task.app} windows before running the task.")
        launch()
        wrapper = wait_for(
            lambda: next((window for window in desktop.windows()
                          if int(window.handle) not in existing and title_matches(window.window_text())), None),
            f"{task.app} did not open a new window in the interactive guest session.",
        )
        handle = int(wrapper.handle)
        window = desktop.window(handle=handle)
        stack.callback(close_window, window)
        target = Target(task.app, "", handle=handle, read_only=task.id == "win-settings")
        return window, target

    def keys(window, actions: str) -> None:
        window.set_focus()
        send_keys(actions, with_spaces=True, pause=0.15)

    if task.id == "win-notepad":
        if any("Notepad" in window.window_text() for window in desktop.windows()):
            raise Unavailable("Close Notepad before running the scratch document task.")
        path = scratch / f"{scratch.name}.txt"
        path.write_text(BASELINE, encoding="utf-8")
        window, target = open_window(lambda: subprocess.Popen(["notepad.exe", str(path)]),
                                     lambda title: path.stem in title)

        def solve():
            keys(window, f"^{{END}}{EDIT_LINE}{{ENTER}}^s")
            wait_for(lambda: file_contains(path), "Notepad did not save the scratch file.")
            return Attempt(done=True)

        return Prepared(f"In Notepad, append '{EDIT_LINE}' on its own line. Save and call done.",
                        lambda _: file_contains(path), solve, "live-actions", targets=(target,))

    if task.id in {"win-explorer", "win-explorer-select"}:
        (scratch / "Reports").mkdir()
        for name in ("Amber.txt", "Birch.txt", "Cedar.txt"):
            (scratch / name).write_text(name, encoding="utf-8")
        window, target = open_window(lambda: subprocess.Popen(["explorer.exe", "/n," + str(scratch)]),
                                     lambda title: title == scratch.name)

        def element(name: str):
            return window.child_window(title=name, control_type="ListItem")

        if task.id == "win-explorer":
            def verify(_):
                toolbar = window.child_window(control_type="ToolBar", title_re=r"Address:.*")
                return toolbar.exists(timeout=1) and toolbar.window_text().casefold().endswith(
                    str(scratch / "Reports").casefold(),
                )

            def solve():
                element("Reports").double_click_input()
                wait_for(lambda: verify(Attempt()), "File Explorer did not reach the scratch subfolder.")
                return Attempt(done=True)

            return Prepared("Open Reports inside the current scratch folder in File Explorer. Then call done.",
                            verify, solve, "live-actions", targets=(target,))

        def selected_entry():
            return next(item for item in window.descendants(control_type="ListItem")
                        if item.window_text() in {"Birch", "Birch.txt"})

        def verify(_):
            return bool(selected_entry().iface_selection_item.CurrentIsSelected)

        def solve():
            selected_entry().iface_selection_item.Select()
            return Attempt(done=True)

        return Prepared("Select Birch.txt in the scratch File Explorer window and call done.",
                        verify, solve, "live-actions", targets=(target,))

    if task.id == "win-settings":
        window, target = open_window(lambda: win_open("ms-settings:display"), lambda title: title == "Settings")

        def verify(_):
            return {"Device specifications", "Windows specifications"} <= {
                item.window_text() for item in window.descendants(control_type="Text")
            }

        def solve():
            win_open("ms-settings:about")
            wait_for(lambda: verify(Attempt()), "Settings did not reach About.")
            return Attempt(done=True)

        return Prepared("Open System > About without changing any Windows settings. Then call done.",
                        verify, solve, "live-actions", targets=(target,))

    if task.id == "win-calculator":
        window, target = open_window(lambda: subprocess.Popen(["calc.exe"]), lambda title: title == "Calculator")
        display = window.child_window(auto_id="CalculatorResults")
        keys(window, "{ESC}")

        def verify(_):
            return display.window_text() in {CALC_RESULT, f"Display is {CALC_RESULT}"}

        def solve():
            keys(window, f"{CALC_OPERANDS[0]}*{CALC_OPERANDS[1]}{{ENTER}}")
            wait_for(lambda: verify(Attempt()), "Calculator did not show the expected display value.")
            return Attempt(done=True)

        return Prepared(CALC_PROMPT, verify, solve, "live-actions", targets=(target,))
    raise ValueError("unknown Windows task")


def close_window(window) -> None:
    if window.exists(timeout=0.5):
        window.close()


@contextmanager
def prepare_desktop(task: Task, axdump: Path | None, fixture: Path | None):
    if (task.surface == "macos" and sys.platform != "darwin") or (
        task.surface == "windows" and sys.platform != "win32"
    ):
        raise Unavailable(f"Run the {task.surface} dry run on its native interactive desktop.")
    with tempfile.TemporaryDirectory(prefix="grounder-canary-") as temp, ExitStack() as stack:
        scratch = Path(temp)
        if task.surface == "macos":
            console = plistlib.loads(subprocess.check_output(["ioreg", "-n", "Root", "-d1", "-a"], timeout=5))
            if console.get("IOConsoleLocked", True):
                raise Unavailable("Unlock the macOS console before running the canary.")
            binary = (axdump or AXDUMP).resolve()
            if not binary.is_file():
                raise Unavailable("Build the release axdump helper or pass --axdump.")
            prepared = setup_mac(task, stack, scratch, binary, (fixture or FIXTURE).resolve())
            prepared.axdump = binary
            yield prepared
        else:
            yield setup_windows(task, stack, scratch)


class ScopedAX(AXAdapter):
    def __init__(self, targets: tuple[Target, ...], binary: Path):
        super().__init__(dumper=partial(dump_page, binary=binary),
                         action_runner=partial(run_ax_action, binary=binary))
        self.targets = {self._register(target.app, target.title, target.pid): target for target in targets}

    def open_target(self, kind, target, disposition="current"):
        if kind != "surface" or target not in self.targets:
            raise AdapterError("unsupported", "Only the prepared canary windows can be opened.")
        return super().open_target(kind, target, disposition)

    def act(self, surface, action, node_id=None):
        target = self.targets[surface]
        op = action.get("op")
        node = self._element_for_action(surface, node_id)
        if action.get("target_app") or action.get("app"):
            raise AdapterError("unsupported", "Cross-app actions are disabled for the canary.")
        if target.read_only and op not in {"focus", "scroll"}:
            label = (node.text if node else "").casefold()
            if (
                target.app != "System Settings" or op not in {"click", "select"}
                or label not in {"general", SETTINGS_PANE.casefold()}
            ):
                raise AdapterError("unsupported", "Only read-only navigation is allowed in this window.")
        if op == "key":
            chord = str(action.get("chord", "")).casefold()
            permitted = {
                "TextEdit": {"cmd+s", "command+s", "cmd+a", "command+a", "up", "down", "end", "return"},
                "Notes": {"end", "down", "up", "return"},
                "Calculator": {*"0123456789", "shift+8", "return", "escape", "enter", "backspace"},
            }
            if chord not in permitted.get(target.app, set()):
                raise AdapterError("unsupported", "This key chord is outside the task scope.")
        if op == "menu" and not (
            target.app == "GrounderFixture" and action.get("path") == ["Fixture", "Mark Ready"]
        ):
            raise AdapterError("unsupported", "This menu command is outside the task scope.")
        if target.app in {"TextEdit", "Notes"} and (
            op not in {"focus", "scroll", "key", "type"}
            or (op == "type" and (node is None or node.tag != "AXTextArea"))
        ):
            raise AdapterError("unsupported", "Only the prepared document body can be edited.")
        if target.app == "Calculator" and op not in {"focus", "key"} and (
            op != "click" or node is None
            or node.text not in {*"0123456789", "Multiply", "Equals", "All Clear", "Clear", "Delete"}
        ):
            raise AdapterError("unsupported", "Only calculator input is allowed.")
        if target.app == "Finder" and op not in {"focus", "scroll", "click", "select"}:
            raise AdapterError("unsupported", "Only the scratch Finder window toolbar or content can be clicked.")
        if target.app == "Preview":
            if op in {"key", "menu", "type"} or (op == "click" and node is not None and node.text.casefold() == "share"):
                raise AdapterError("unsupported", "Preview markup tasks may only use safe toolbar controls in the scratch window.")
        return super().act(surface, action, node_id)


class ScopedUIA(UIAutomationAdapter):
    capabilities: ClassVar[dict[str, bool]] = {**UIAutomationAdapter.capabilities, "key": True}

    def __init__(self, targets: tuple[Target, ...]):
        super().__init__()
        self.targets = {f"uia-{target.handle}": target for target in targets}
        self.handles = {int(target.handle) for target in targets}

    def _windows(self):
        return [window for window in super()._windows() if int(window.handle) in self.handles]

    def open_target(self, kind, target, disposition="current"):
        if kind != "surface" or target not in self.targets:
            raise AdapterError("unsupported", "Only the prepared canary windows can be opened.")
        return super().open_target(kind, target, disposition)

    def act(self, surface, action, node_id=None):
        target = self.targets.get(surface)
        if target is None or action.get("target_app") or action.get("app"):
            raise AdapterError("unsupported", "Cross-app actions are disabled for the canary.")
        op = action.get("op")
        node = None
        if node_id:
            page = self.snapshot(surface)
            node = next((node for node in page.elements if node.node_id == node_id), None)
        label = node.text.casefold() if node else ""
        if target.read_only and op not in {"focus", "scroll"} and (
            label not in {"about", "system"} or op not in {"click", "select"}
        ):
            raise AdapterError("unsupported", "Only read-only navigation is allowed in Settings.")
        if target.app == "File Explorer" and op not in {"focus", "scroll", "key"} and (
            label not in {"reports", "birch", "birch.txt"} or op not in {"click", "select"}
        ):
            raise AdapterError("unsupported", "Only the scratch folder or its task file can be opened or selected.")
        if target.app == "Notepad" and op not in {"focus", "scroll", "key"} and (
            op != "type" or node is None or node.role != "textbox"
        ):
            raise AdapterError("unsupported", "Only the scratch document body can be edited.")
        if op == "key":
            from pywinauto.keyboard import send_keys

            chord = str(action.get("chord", "")).casefold().replace("control+", "ctrl+")
            window = self._window_for(surface)
            if target.app == "File Explorer":
                selected = any(
                    item.window_text() == "Reports" and item.iface_selection_item.CurrentIsSelected
                    for item in window.descendants(control_type="ListItem")
                )
                keys = "{ENTER}" if chord in {"return", "enter"} and selected else None
            else:
                allowed = {
                    "Notepad": {"ctrl+s": "^s", "ctrl+a": "^a", "ctrl+end": "^{END}", "enter": "{ENTER}"},
                    "Calculator": {**{digit: digit for digit in "0123456789"}, "enter": "{ENTER}",
                                   "escape": "{ESC}", "shift+8": "*"},
                }
                keys = allowed.get(target.app, {}).get(chord)
            if keys is None:
                raise AdapterError("unsupported", "This key chord is outside the task scope.")
            window.set_focus()
            if not window.is_active():
                raise AdapterError("action_failed", "The canary window did not receive focus.")
            send_keys(keys)
            return {"method": "UIA-scoped keyboard", "dispatched_at": time.time()}
        return super().act(surface, action, node_id)


def normalize_png_to_logical_viewport(png: bytes, frame: dict) -> tuple[bytes, dict]:
    """Normalize Retina captures to one logical pixel per viewport unit for vision baselines."""
    try:
        viewport = [int(frame.get("viewport", [0, 0])[0]), int(frame.get("viewport", [0, 0])[1])]
        image_size = [int(frame.get("image_size", viewport)[0]), int(frame.get("image_size", viewport)[1])]
    except (TypeError, ValueError, IndexError):
        return png, frame
    if viewport[0] <= 0 or viewport[1] <= 0 or image_size == viewport:
        return png, frame
    from io import BytesIO

    from PIL import Image

    with Image.open(BytesIO(png), formats=["PNG"]) as image:
        resized = image.resize((viewport[0], viewport[1]), Image.Resampling.LANCZOS)
        out = BytesIO()
        resized.save(out, format="PNG", optimize=True)
    normalized = dict(frame)
    normalized["image_size"] = viewport
    return out.getvalue(), normalized


FIXTURE_ICON_VISUAL_ORDER = ("share", "bold", "archive", "star", "brush", "tag")
FIXTURE_ICON_LABELS = {key: key.capitalize() for key in FIXTURE_ICON_VISUAL_ORDER}


def inject_fixture_icon_labels(page) -> dict[str, dict[str, object]]:
    """Attach true short labels to the fixture's six unnamed AX buttons, keyed by node identity and bounds.

    The deliberately absent custom-canvas hit regions are not AX nodes and are therefore never touched. Small
    window-chrome buttons are excluded. The returned map preserves the original empty label so action dispatch
    can verify the real AX node rather than the oracle presentation label.
    """
    buttons = [
        element for element in page.elements
        if element.tag == "AXButton" and not str(element.text or "").strip()
        and len(element.abs_box) == 4 and float(element.abs_box[2]) >= 20 and float(element.abs_box[3]) >= 20
    ]
    # The toolbar is horizontal; bounds order is deterministic and independent of extraction order.
    buttons.sort(key=lambda element: (float(element.abs_box[0]), float(element.abs_box[1]), element.node_id))
    injected: dict[str, dict[str, object]] = {}
    for element, key in zip(buttons, FIXTURE_ICON_VISUAL_ORDER):
        injected[element.node_id] = {
            "key": key, "bounds": list(element.abs_box), "original_text": element.text,
        }
        element.text = FIXTURE_ICON_LABELS[key]
    return injected


class LabelOracleScopedAX(ScopedAX):
    """Scoped AX adapter whose only oracle capability is labelling fixture icon-only buttons."""

    def __init__(self, targets: tuple[Target, ...], axdump):
        super().__init__(targets, axdump)
        self._label_oracle_originals: dict[str, dict[str, object]] = {}

    def snapshot(self, surface: str):
        page = super().snapshot(surface)
        target = self.targets.get(surface)
        if target is not None and target.title == "GrounderFixture Icons":
            self._label_oracle_originals.update(inject_fixture_icon_labels(page))
        return page

    def _run_action(self, app, action, node_id, element, window_title="", pid=None):
        if element is not None and node_id in self._label_oracle_originals:
            original = str(self._label_oracle_originals[node_id].get("original_text") or "")
            element = dataclasses.replace(element, text=original)
        return super()._run_action(app, action, node_id, element, window_title, pid)


def enable_click_at(adapter, policy):
    """Enable coordinate input consistently in both the core gate and the adapter's own safety gate."""
    policy = dataclasses.replace(policy, allow_desktop_click_at=True)
    adapter.safety_policy = policy
    adapter.capabilities = dict(adapter.capabilities, click_at=True)
    structured_act = adapter.act
    base_act = None
    for cls in type(adapter).__mro__[1:]:
        candidate = cls.__dict__.get("act")
        if candidate is not None:
            base_act = candidate.__get__(adapter, type(adapter))
            break
    if base_act is None:
        raise AdapterError("unsupported", "Coordinate input requires a platform adapter action implementation")

    def act(surface, action, node_id=None):
        if action.get("op") == "click_at":
            target = getattr(adapter, "targets", {}).get(surface)
            if target is not None and target.read_only:
                raise AdapterError("unsupported", "Coordinate clicks are disabled in read-only canary windows.")
            return base_act(surface, action, node_id)
        return structured_act(surface, action, node_id)

    adapter.act = act
    return policy


def native_adapter_and_policy(
    targets: tuple[Target, ...], axdump: Path | None, visual_fallback: bool, *, label_oracle: bool = False,
):
    if sys.platform == "win32":
        adapter = ScopedUIA(targets)
    elif label_oracle:
        adapter = LabelOracleScopedAX(targets, axdump or AXDUMP)
    else:
        adapter = ScopedAX(targets, axdump or AXDUMP)
    policy = SafetyPolicy.default()
    if visual_fallback:
        policy = enable_click_at(adapter, policy)
    else:
        adapter.capabilities = dict(adapter.capabilities, screenshot=False, ocr=False, click_at=False)
    return adapter, policy


class VisualBenchRecorder(BenchRecorder):
    """Bench recording plus a public-output conversion for visual screenshots.

    Capture still executes inside build_mcp's single worker pool. This wrapper only strips the private file
    path from the agent-visible result and supplies the PNG as MCP image content; the private path remains
    available to the benchmark recorder for exact byte/pixel accounting.
    """

    def _image_facts(self, payload, text):
        import struct

        data = payload.get("data") or {}
        if data.get("mime_type") == "image/png" and data.get("path"):
            try:
                png = Path(data["path"]).read_bytes()
                width = height = 0
                if png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) >= 24:
                    width, height = struct.unpack(">II", png[16:24])
                return {"image_bytes": len(png), "width": width, "height": height}
            except OSError:
                pass
        return super()._image_facts(payload, text)

    def invoke(self, name, operation, args):
        text = super().invoke(name, operation, args)
        if name != "screenshot":
            return text
        try:
            import copy
            import json

            from mcp.server.fastmcp import Image

            payload = json.loads(text)
            data = payload.get("data") or {}
            path = data.get("path")
            if not path or "error" in payload:
                return text
            png = Path(path).read_bytes()
            agent_payload = copy.deepcopy(payload)
            (agent_payload.get("data") or {}).pop("path", None)
            return [json.dumps(agent_payload, ensure_ascii=False, separators=(",", ":")), Image(data=png, format="png")]
        except (OSError, ValueError, TypeError):
            return text


def serve_native(targets: tuple[Target, ...], log: Path, task_id: str, max_calls: int, axdump: Path | None,
                 relevance_oracle: Path | None = None, *, visual_fallback: bool = False, label_oracle: bool = False) -> None:
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.mcp_app import build_mcp
    from grounder_tool.server.relevance_oracle import RelevanceOracle
    adapter, policy = native_adapter_and_policy(targets, axdump, visual_fallback, label_oracle=label_oracle)
    if visual_fallback:
        original_capture = adapter.screenshot

        def capture_for_fallback(surface, node_id=None):
            png, frame = original_capture(surface, node_id)
            return normalize_png_to_logical_viewport(png, frame)

        adapter.screenshot = capture_for_fallback
    core = GrounderCore(adapter, safety_policy=policy, relevance_oracle=RelevanceOracle.load(relevance_oracle))
    recorder_cls = VisualBenchRecorder if visual_fallback else BenchRecorder
    recorder = recorder_cls(core, log_path=log, task_id=task_id, goal="", check={}, max_calls=max_calls)
    mcp, pool = build_mcp(core, recorder=recorder, profile="small")
    recorder.ready()

    def finish(_signum, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, finish)
    try:
        mcp.run("stdio")
    finally:
        recorder.finish("exit")
        pool.submit(core.close).result(timeout=15)
        pool.shutdown()
