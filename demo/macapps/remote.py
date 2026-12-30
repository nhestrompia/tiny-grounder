"""VM-side task preparation and final-state checkers for the macOS app benchmark.

This file is copied to the benchmark VM by the host harness. It uses only invented data inside the
scratch tree, plus the scripting interfaces of the disposable VM's built-in applications.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import math
import os
from pathlib import Path
import plistlib
import re
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import time
import uuid
import wave
import zipfile
import zlib

HOME = Path.home()
TASKS_PATH = Path(__file__).with_name("tasks.json")
# Optional second task file: standard macOSWorld tasks ported onto the generic shell_grade checker.
MW_TASKS_PATH = Path(__file__).with_name("macosworld.json")
# Optional third task file: the first-demo invoice scenario (seeded ~/Downloads, checker in ./invoice).
INV_TASKS_PATH = Path(__file__).with_name("invoice_demo.json")
# Optional fourth file: planner Mac dev sessions (demo/planmac, checker "planner_mac", seeded ~/bench-scratch/planner-mac).
PM_TASKS_PATH = Path(__file__).with_name("planner_mac.json")
AXDUMP = HOME / "tg/grounder/extract/macos/.build/release/axdump"


def load() -> dict:
    return json.loads(TASKS_PATH.read_text(encoding="utf-8"))


def load_mw() -> dict:
    if not MW_TASKS_PATH.exists():
        return {"tasks": []}
    return json.loads(MW_TASKS_PATH.read_text(encoding="utf-8"))


def load_inv() -> dict:
    if not INV_TASKS_PATH.exists():
        return {"tasks": []}
    return json.loads(INV_TASKS_PATH.read_text(encoding="utf-8"))


def load_pm() -> dict:
    if not PM_TASKS_PATH.exists():
        return {"tasks": [], "sessions": []}
    return json.loads(PM_TASKS_PATH.read_text(encoding="utf-8"))


def all_task_specs() -> list[dict]:
    return list(load()["tasks"]) + list(load_mw().get("tasks", [])) + list(load_inv().get("tasks", []))


def task_spec(task_id: str) -> dict:
    for task in all_task_specs():
        if task["id"] == task_id:
            return task
    raise KeyError(f"unknown task {task_id!r}")


def scratch_root() -> Path:
    return HOME / load()["scratch_root"]


def scratch(task: dict, *parts: str) -> Path:
    root = scratch_root().resolve()
    path = root.joinpath(*(str(part) for part in parts if part))
    resolved = path.resolve()
    if root not in (resolved, *resolved.parents):
        raise ValueError(f"path escapes scratch root: {path}")
    return path


def run(argv: list[str], timeout: float = 10.0, check: bool = False, input_text: str | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(argv, input=input_text, text=True, capture_output=True, timeout=timeout, check=False)
    if check and proc.returncode:
        raise RuntimeError((proc.stderr or proc.stdout or f"exit {proc.returncode}").strip())
    return proc


def quote_script(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def osascript(script: str, timeout: float = 8.0, check: bool = False) -> subprocess.CompletedProcess:
    proc = run(["osascript", "-e", script], timeout=timeout, check=False)
    if check and proc.returncode:
        raise RuntimeError(proc.stderr.strip() or "osascript failed")
    return proc


def app_pids(app: str) -> list[int]:
    proc = run(["lsappinfo", "list"], timeout=5)
    if proc.returncode:
        return []
    pattern = re.compile(r'^\d+\) "' + re.escape(app) + r'" ASN:.*?(?=^\d+\) "|\Z)', re.MULTILINE | re.DOTALL)
    blocks = pattern.findall(proc.stdout)
    foreground = [block for block in blocks if 'type="Foreground"' in block]
    pids = []
    for block in foreground or blocks:
        match = re.search(r'^\s*pid = (\d+)', block, re.MULTILINE)
        if match:
            pids.append(int(match.group(1)))
    return pids


PROCESS_ALIASES = {
    # LibreOffice's GUI bundle is named LibreOffice but its long-lived executable is soffice.
    "LibreOffice": ["soffice"],
    # Visual Studio Code's bundle/display name differs from its executable and frontmost-application name.
    "Visual Studio Code": ["Code"],
}

# Task metadata uses user-facing application names. Cleanup must normalize those names to the real app
# before terminating state left by an earlier attempt; AX inspection sometimes needs the process name instead.
TASK_APP_ALIASES = {
    "Electron app": "Visual Studio Code",
}

AX_APP_ALIASES = {
    "Visual Studio Code": "Code",
}


def task_app_name(app: str) -> str:
    return TASK_APP_ALIASES.get(app, app)


def ax_app_name(app: str) -> str:
    return AX_APP_ALIASES.get(app, app)


def process_pids(app: str) -> list[int]:
    out: list[int] = []
    for name in [app, *PROCESS_ALIASES.get(app, [])]:
        proc = subprocess.run(["pgrep", "-x", name], capture_output=True, text=True, check=False)
        out.extend(int(line) for line in proc.stdout.splitlines() if line.strip().isdigit())
    return out


def app_running(app: str) -> bool:
    if app_pids(app):
        return True
    return bool(process_pids(app))


def quit_app(app: str) -> None:
    if app == "Finder":
        try:
            osascript('tell application "Finder" to close every Finder window', timeout=3)
        except (subprocess.TimeoutExpired, RuntimeError):
            pass
        # A stuck inline rename/menu makes every Finder AppleScript return "Finder is busy". The VM is
        # disposable, so restart Finder and close any windows restored by macOS before the next task opens
        # its own scratch folder; otherwise the restored previous task window remains the front AX window.
        subprocess.run(["killall", "Finder"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        time.sleep(0.8)
        try:
            osascript('tell application "Finder" to close every Finder window', timeout=3)
        except (subprocess.TimeoutExpired, RuntimeError):
            pass
        return
    if not app_running(app):
        return
    try:
        osascript(f'tell application {quote_script(app)} to quit saving no', timeout=4)
    except (subprocess.TimeoutExpired, RuntimeError):
        pass
    deadline = time.time() + 1.5
    while time.time() < deadline and app_running(app):
        time.sleep(0.1)
    for pid in sorted(set(app_pids(app) + process_pids(app))):
        subprocess.run(["kill", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    deadline = time.time() + 1.0
    while time.time() < deadline and app_running(app):
        time.sleep(0.1)
    for pid in sorted(set(app_pids(app) + process_pids(app))):
        subprocess.run(["kill", "-9", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def finder_close_all_windows() -> None:
    """Close browser and inspector windows; Finder itself normally remains running."""
    try:
        osascript('tell application "Finder" to close every window', timeout=6)
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        pass


def quit_benchmark_apps() -> None:
    """Close every app used by any task so one attempt cannot inherit another attempt's windows."""
    apps = set()
    for task in all_task_specs():
        if task.get("available", True):
            apps.add(task_app_name(str(task.get("app", ""))))
            apps.update(task_app_name(str(name)) for name in task.get("apps", []))
            apps.update(task_app_name(str(name)) for name in task.get("quit_apps", []))
    for app in sorted(apps):
        if app:
            quit_app(app)
    finder_close_all_windows()


def open_app(app: str, wait: float = 0.8) -> None:
    run(["/usr/bin/open", "-a", app], timeout=5, check=True)
    try:
        osascript(f'tell application {quote_script(app)} to reopen', timeout=4)
        osascript(f'tell application {quote_script(app)} to activate', timeout=4)
    except subprocess.TimeoutExpired:
        pass
    time.sleep(wait)


def open_path(path: Path, wait: float = 0.8) -> None:
    run(["/usr/bin/open", str(path)], timeout=5, check=True)
    time.sleep(wait)


def fresh_dir(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True, exist_ok=True)


def clear_directory_contents(path: Path) -> None:
    if not path.exists():
        return
    for child in path.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def freeform_clear_saved_boards() -> None:
    """Remove Freeform boards left by earlier attempts in the dedicated benchmark VM."""
    root = HOME / "Library/Group Containers/group.com.apple.freeform"
    for name in ("Boards", "BoardPreviewImages", "Import"):
        clear_directory_contents(root / name)
    (root / "Snapshot.plist").unlink(missing_ok=True)


def clear_window_restoration_state(app: str) -> None:
    if app == "Finder":
        return
    try:
        proc = osascript(f"id of application {quote_script(app)}", timeout=4)
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        return
    bundle = proc.stdout.strip() if proc.returncode == 0 else ""
    if not bundle:
        return
    try:
        defaults_write(bundle, "NSQuitAlwaysKeepsWindows", "false", "-bool")
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        pass
    shutil.rmtree(HOME / "Library/Saved Application State" / f"{bundle}.savedState", ignore_errors=True)


def clear_task_window_restoration_state(task: dict) -> None:
    apps = [str(name) for name in task.get("apps", [])]
    if not apps and task.get("app"):
        apps = [str(task["app"])]
    for raw_name in apps:
        clear_window_restoration_state(task_app_name(raw_name))


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def rtf_document(text: str, font: str = "Helvetica") -> str:
    escaped = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\line\n")
    return "{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0\\fswiss " + font + ";}}\n\\f0\\fs24 " + escaped + "\n}"


def write_png_pixels(path: Path, width: int, height: int, pixel) -> None:
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            row.extend(pixel(x, y))
        rows.append(bytes(row))
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def write_png(path: Path, width: int = 640, height: int = 420) -> None:
    write_png_pixels(path, width, height, lambda x, y: (238, 238, 238) if (x // 40 + y // 40) % 2 else (248, 248, 248))


def write_orientation_png(path: Path, width: int = 640, height: int = 420) -> None:
    def pixel(x: int, y: int) -> tuple[int, int, int]:
        if 8 <= x < 40 and 8 <= y < 40:
            return (20, 20, 20)
        return (238, 238, 238) if (x // 40 + y // 40) % 2 else (248, 248, 248)
    write_png_pixels(path, width, height, pixel)


def png_corner_dark_counts(path: Path, size: int = 48) -> dict[str, int]:
    try:
        from PIL import Image
        with Image.open(path) as image:
            rgb = image.convert("RGB")
            width, height = rgb.size
            regions = {
                "top_left": (0, 0, size, size),
                "top_right": (width - size, 0, width, size),
                "bottom_left": (0, height - size, size, height),
                "bottom_right": (width - size, height - size, width, height),
            }
            counts = {}
            for name, box in regions.items():
                crop = rgb.crop(box)
                counts[name] = sum(1 for r, g, b in image_pixels(crop) if min(r, g, b) < 180)
            return counts
    except (ImportError, OSError, ValueError):
        return {}


def appearance_dark_mode() -> bool | None:
    proc = osascript('''
tell application "System Events"
 tell appearance preferences
  get dark mode
 end tell
end tell''', timeout=8)
    if proc.returncode:
        return None
    value = proc.stdout.strip().casefold()
    if value == "true":
        return True
    if value == "false":
        return False
    return None


def appearance_set_dark_mode(enabled: bool) -> None:
    value = "true" if enabled else "false"
    osascript(f'''
tell application "System Events"
 tell appearance preferences
  set dark mode to {value}
 end tell
end tell''', timeout=8, check=True)


def reset_light_appearance() -> None:
    defaults_delete("-g", "AppleInterfaceStyle", global_domain=True)
    appearance_set_dark_mode(False)


def dark_mode_evidence_after_change(timeout: float = 4.0) -> tuple[str | None, bool | None]:
    """Read dark-mode state briefly after the GUI change because cfprefsd/System Events can lag."""
    deadline = time.time() + timeout
    value = defaults_read("-g", "AppleInterfaceStyle", global_domain=True)
    actual = appearance_dark_mode()
    while (value != "Dark" or actual is not True) and time.time() < deadline:
        time.sleep(0.25)
        value = defaults_read("-g", "AppleInterfaceStyle", global_domain=True)
        actual = appearance_dark_mode()
    return value, actual


def note_delete_recently_deleted(name: str) -> None:
    """Permanently remove only the invented benchmark note from Recently Deleted."""
    osascript(f'''
tell application "Notes"
 if exists folder "Recently Deleted" then
  tell folder "Recently Deleted"
   repeat 20 times
    if not (exists note {quote_script(name)}) then exit repeat
    delete note {quote_script(name)}
   end repeat
  end tell
 end if
end tell''', timeout=15)


# The first Notes Apple event also launches the application on a cold guest.
# Only setup gets the longer wait. Agent and checker timeouts stay unchanged.
NOTES_SETUP_TIMEOUT = 40


def note_delete(name: str) -> None:
    osascript(f'''
tell application "Notes"
 tell folder "Notes"
  repeat 20 times
   if not (exists note {quote_script(name)}) then exit repeat
   delete note {quote_script(name)}
  end repeat
  if exists note {quote_script(name)} then error "benchmark note could not be deleted"
 end tell
end tell''', timeout=NOTES_SETUP_TIMEOUT)
    note_delete_recently_deleted(name)


def note_body_html(name: str, plaintext: str) -> str:
    lines = [html.escape(line) or "<br>" for line in plaintext.splitlines()]
    return f"<h1>{html.escape(name)}</h1>" + "".join(f"<div>{line}</div>" for line in lines)


def note_create(name: str, plaintext: str) -> None:
    body = note_body_html(name, plaintext)
    osascript(f'''
tell application "Notes"
 tell folder "Notes"
  make new note with properties {{body:{quote_script(body)}}}
 end tell
end tell''', timeout=8, check=True)


def notes_delete_all_except(keep_fragments: list[str]) -> None:
    """Delete every note in every non-Recently-Deleted folder, then purge Recently Deleted.

    Matrices accumulate leftover notes from earlier rounds and dev iterations; an agent told to copy
    or replace "the note" then faces several near-identical candidates with no task-relevant way to
    tell them apart. Prepare runs before every attempt of every arm, so removing that clutter here is
    symmetric environment hygiene rather than assistance to any one tool.

    Every current caller passes an empty keep list: prepare seeds the task's own notes after this
    reset. The keep_fragments parameter is retained for call-site compatibility. Deletion uses one
    atomic `delete every note` per folder because deleting inside a `repeat with` iteration skips
    every other note as indices shift under the loop.
    """
    script = (
        'tell application "Notes"\n'
        ' repeat with acct in accounts\n'
        '  repeat with folderRef in folders of acct\n'
        '   tell folderRef\n'
        '    try\n'
        '     delete every note\n'
        '    end try\n'
        '   end tell\n'
        '  end repeat\n'
        ' end repeat\n'
        'end tell'
    )
    osascript(script, timeout=40)
    # Deletion moves notes to Recently Deleted rather than erasing them; deleting them again there
    # erases them permanently so the clutter cannot leak back into plaintext scans or the visible list.
    osascript(script, timeout=40)


def note_create_exact(plaintext: str) -> None:
    """Create a note whose entire plaintext is exactly the given text, with no separate title line."""
    lines = [html.escape(line) or "<br>" for line in plaintext.splitlines()]
    body = "".join(f"<div>{line}</div>" for line in lines)
    osascript(f'''
tell application "Notes"
 tell folder "Notes"
  make new note with properties {{body:{quote_script(body)}}}
 end tell
end tell''', timeout=8, check=True)


def notes_show_default_folder() -> None:
    """Rest the Notes sidebar on the canonical "Notes" folder.

    Leftover v1 clutter folders otherwise stay selected across attempts, and freshly pasted or
    created notes land in whichever folder happens to be resting — invisible to agents and far
    from the seeded notes they are meant to work with.
    """
    try:
        osascript('''
tell application "Notes"
 repeat with acct in accounts
  repeat with folderRef in folders of acct
   if name of folderRef is "Notes" then
    show folderRef
    return "ok"
   end if
  end repeat
 end repeat
end tell''', timeout=6)
    except Exception:
        pass


def notes_show_note_containing(fragment: str) -> bool:
    """Select and display the live note containing the fragment, falling back to the folder.

    Prepare uses this so the seeded note is the one on screen at attempt start; otherwise agents
    face a list of look-alike clutter notes with no way to tell which one the task means.
    """
    proc = osascript(f'''
tell application "Notes"
 repeat with acct in accounts
  repeat with folderRef in folders of acct
   if name of folderRef is not "Recently Deleted" then
    tell folderRef
     set matches to notes whose plaintext contains {quote_script(fragment)}
     if (count of matches) is not 0 then
      show item 1 of matches
      return "ok"
     end if
    end tell
   end if
  end repeat
 end repeat
 return "missing"
end tell''', timeout=6)
    if proc.returncode == 0 and proc.stdout.strip() == "ok":
        return True
    notes_show_default_folder()
    return False


def note_plaintext(name: str) -> str:
    proc = osascript(f'''
tell application "Notes"
 tell folder "Notes"
  if exists note {quote_script(name)} then
   return plaintext of note {quote_script(name)}
  end if
 end tell
 return ""
end tell''', timeout=15)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def reminders_osascript(script: str, timeout: float = 8.0, check: bool = False, attempts: int = 3) -> subprocess.CompletedProcess:
    """Run a Reminders AppleScript, relaunching the app when its XPC connection is stale or wedged."""
    proc: subprocess.CompletedProcess | None = None
    timed_out = False
    for attempt in range(attempts):
        try:
            proc = osascript(script, timeout=timeout, check=False)
            timed_out = False
        except subprocess.TimeoutExpired:
            proc = None
            timed_out = True
        if proc is not None and proc.returncode == 0:
            return proc
        detail = "" if proc is None else f"{proc.stderr}\n{proc.stdout}".lower()
        retryable = timed_out or "connection is invalid" in detail or "-609" in detail
        if not retryable or attempt + 1 == attempts:
            break
        quit_app("Reminders")
        run(["/usr/bin/open", "-a", "Reminders"], timeout=5)
        time.sleep(0.4 + 0.2 * (attempt + 1))
    if proc is None:
        raise RuntimeError("Reminders osascript timed out repeatedly")
    if check and proc.returncode:
        raise RuntimeError(proc.stderr.strip() or "Reminders osascript failed")
    return proc


def reminder_reset(list_name: str) -> None:
    reminders_osascript(f'''
tell application "Reminders"
 repeat 10 times
  if not (exists list {quote_script(list_name)}) then exit repeat
  delete list {quote_script(list_name)}
 end repeat
 if exists list {quote_script(list_name)} then error "benchmark reminders list could not be deleted"
end tell''', timeout=15, check=True)


def reminder_delete_everywhere(reminder_name: str) -> None:
    reminders_osascript(f'''
tell application "Reminders"
 repeat with reminderList in lists
  tell reminderList
   repeat 20 times
    set matches to reminders whose name is {quote_script(reminder_name)}
    if (count of matches) is 0 then exit repeat
    delete item 1 of matches
   end repeat
  end tell
 end repeat
end tell''', timeout=15, check=True)


def reminder_create_list(list_name: str) -> None:
    reminders_osascript(f'tell application "Reminders" to make new list with properties {{name:{quote_script(list_name)}}}', timeout=8, check=True)


# The first Calendar Apple events wait for the calendar store on a cold guest.
# Only setup gets the longer wait. Agent and checker timeouts stay unchanged.
CALENDAR_SETUP_TIMEOUT = 40


def calendar_delete_events(calendar_name: str) -> None:
    osascript(f'''
tell application "Calendar"
 if exists calendar {quote_script(calendar_name)} then
  tell calendar {quote_script(calendar_name)}
   repeat 100 times
    if (count of events) is 0 then exit repeat
    delete event 1
   end repeat
   if (count of events) is not 0 then error "benchmark calendar events could not be deleted"
  end tell
  save
 end if
end tell''', timeout=CALENDAR_SETUP_TIMEOUT)


def calendar_clear_ui_selection() -> None:
    """Do not reopen an inspector/editor for an event deleted by benchmark setup."""
    defaults_delete("com.apple.iCal", "SelectedEvents")
    defaults_delete("com.apple.iCal", "DelegatesInSeparateWindows")


def calendar_delete_event_title(title: str) -> None:
    """Remove exact benchmark event-title contamination wherever a previous attempt put it."""
    if not title:
        return
    osascript(f"""
tell application \"Calendar\"
 repeat with benchCalendar in calendars
  repeat 100 times
   try
    set matchingEvents to (every event of benchCalendar whose summary is {quote_script(title)})
   on error
    set matchingEvents to {{}}
   end try
   if (count of matchingEvents) is 0 then exit repeat
   delete item 1 of matchingEvents
  end repeat
 end repeat
 save
end tell""", timeout=12, check=True)


def calendar_ensure(calendar_name: str) -> None:
    osascript(f'''
tell application "Calendar"
 if not (exists calendar {quote_script(calendar_name)}) then make new calendar with properties {{name:{quote_script(calendar_name)}}}
end tell''', timeout=CALENDAR_SETUP_TIMEOUT, check=True)


def calendar_db() -> Path:
    return HOME / "Library/Group Containers/group.com.apple.calendar/Calendar.sqlitedb"


def calendar_uuid(calendar_name: str) -> str:
    """Persistent UUID for one exact calendar title in the VM's EventKit store."""
    path = calendar_db()
    if not path.is_file():
        return ""
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = connection.execute("select UUID from Calendar where title = ? order by rowid limit 1", (calendar_name,)).fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return ""
    return str(row[0]) if row and row[0] else ""


def calendar_set_default(calendar_name: str) -> None:
    """Make task preparation deterministic: Calendar's 'use last selected' default follows the task calendar.

    Calendar persists the new-event default in com.apple.iCal rather than exposing it through AppleScript.
    The benchmark VM is dedicated, so pointing both persisted keys at the exact task calendar removes state
    left behind by an earlier force-quit benchmark task.
    """
    uuid = calendar_uuid(calendar_name)
    if not uuid:
        return
    defaults_write("com.apple.iCal", "defaultCalendarID", uuid)
    defaults_write("com.apple.iCal", "last selected calendar list item", uuid)


def open_vscode_scratch(folder: Path) -> None:
    user_data = folder / "user-data"
    extensions = folder / "extensions"
    workspace = folder / "workspace"
    for path in (user_data, extensions, workspace):
        path.mkdir(parents=True, exist_ok=True)
    run([
        "/usr/bin/open", "-na", "Visual Studio Code", "--args",
        "--user-data-dir", str(user_data), "--extensions-dir", str(extensions),
        "--disable-extensions", "--disable-workspace-trust", "--force-renderer-accessibility", str(workspace),
    ], timeout=8, check=True)
    time.sleep(2.0)


def open_music() -> None:
    osascript('tell application "Music" to reopen\ntell application "Music" to activate', timeout=8, check=True)
    time.sleep(0.5)


def music_delete_playlist(name: str) -> None:
    osascript(f'''
tell application "Music"
 repeat 10 times
  if not (exists user playlist {quote_script(name)}) then exit repeat
  delete user playlist {quote_script(name)}
 end repeat
 if exists user playlist {quote_script(name)} then error "benchmark playlist could not be deleted"
end tell''', timeout=12)


def music_delete_all_user_playlists() -> None:
    osascript('''
tell application "Music"
 repeat 20 times
  set removableIndex to 0
  repeat with i from 1 to count of user playlists
   try
    if special kind of user playlist i is none then
     set removableIndex to i
     exit repeat
    end if
   end try
  end repeat
  if removableIndex is 0 then exit repeat
  delete user playlist removableIndex
  delay 0.2
 end repeat
 set blocked to false
 repeat with p in user playlists
  try
   if special kind of p is none then set blocked to true
  end try
 end repeat
 if blocked then error "user playlists could not be cleared"
end tell''', timeout=20, check=True)


def music_user_playlist_count() -> int:
    proc = osascript('tell application "Music" to return count of user playlists', timeout=10)
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return -1


def reminder_count(list_name: str) -> int:
    proc = reminders_osascript(f'''
tell application "Reminders"
 if not (exists list {quote_script(list_name)}) then return -1
 tell list {quote_script(list_name)} to return count of reminders
end tell''', timeout=15)
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return -1


def calendar_event_count(calendar_name: str) -> int:
    proc = osascript(f'''
tell application "Calendar"
 if not (exists calendar {quote_script(calendar_name)}) then return -1
 tell calendar {quote_script(calendar_name)} to return count of events
end tell''', timeout=15)
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return -1


def music_playlist_exists(name: str) -> bool:
    proc = osascript(f'''
tell application "Music"
 return exists user playlist {quote_script(name)}
end tell''', timeout=15)
    return proc.stdout.strip() == "true"


def axdump(app: str) -> dict:
    proc = subprocess.run([str(AXDUMP), "--app", app, "--timeout", "5"], text=True, capture_output=True, timeout=8, check=False)
    if proc.returncode or not proc.stdout.strip():
        raise RuntimeError((proc.stderr or f"axdump exited {proc.returncode}").strip())
    return json.loads(proc.stdout)



def calculator_clear_display() -> None:
    """Reset Calculator's persisted display through the GUI key equivalent for All Clear.

    One Escape clears the entry only; a pending operation left by an earlier run
    (display "0+") needs a second one, so press until the display reads 0.
    """
    for _ in range(3):
        subprocess.run([str(AXDUMP), "--app", "Calculator", "--act", "key", "--text", "escape"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6, check=False)
        time.sleep(0.2)
        try:
            if calculator_display_text(axdump("Calculator")) in {"", "0"}:
                return
        except Exception:
            return


def calculator_display_text(page: dict) -> str:
    texts = []
    for element in page.get("elements", []):
        if element.get("role") != "text":
            continue
        text = str(element.get("text", "")).replace("\u200e", "").strip()
        texts.append((text, str(element.get("context", ""))))
    for text, context in texts:
        if "Edit field" in context:
            return text
    return texts[0][0] if texts else ""

def image_pixels(image):
    getter = getattr(image, "get_flattened_data", None)
    return getter() if getter is not None else image.getdata()


def png_red_pixels(path: Path) -> int:
    try:
        from PIL import Image
        with Image.open(path) as image:
            rgb = image.convert("RGB")
            return sum(1 for r, g, b in image_pixels(rgb) if r > 150 and g < 110 and b < 110 and r > g * 1.5)
    except ImportError:
        return 1 if path.exists() and path.stat().st_size > 1000 else 0


def png_dark_pixels(path: Path) -> int:
    try:
        from PIL import Image
        with Image.open(path) as image:
            rgba = image.convert("RGBA")
            background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            background.alpha_composite(rgba)
            return sum(1 for r, g, b, _alpha in image_pixels(background) if min(r, g, b) < 180)
    except ImportError:
        return 1 if path.exists() and path.stat().st_size > 1000 else 0




def rtf_uses_nondefault_font(text: str, default_font: str = "helvetica") -> tuple[bool, list[str]]:
    entries = {
        int(index): font.strip()
        for index, font in re.findall(r"\\f(\d+)(?:\\f[a-z]+)?(?:\\fcharset\d+)?\s+([^;]+);", text, flags=re.I)
    }
    body = re.sub(r"\{\\fonttbl.*?\}", "", text, count=1, flags=re.S)
    used = any(
        font.casefold() != default_font and re.search(rf"\\f{index}(?!\d)", body)
        for index, font in entries.items()
    )
    return used, list(entries.values())


def rtf_has_italic_on(text: str) -> bool:
    for match in re.finditer(r"\\i(-?\d+)?(?![a-zA-Z0-9])", text):
        if match.group(1) != "0":
            return True
    return False


def defaults_read(domain: str, key: str, global_domain: bool = False) -> str | None:
    argv = ["defaults", "read", "-g" if global_domain else domain]
    if not global_domain or key:
        argv.append(key)
    proc = run(argv, timeout=4)
    if proc.returncode:
        return None
    return proc.stdout.strip()


def defaults_write(domain: str, key: str, value: str, kind: str = "-string", global_domain: bool = False) -> None:
    run(["defaults", "write", "-g" if global_domain else domain, key, kind, value], timeout=4, check=True)


def defaults_delete(domain: str, key: str, global_domain: bool = False) -> None:
    run(["defaults", "delete", "-g" if global_domain else domain, key], timeout=4)


def defaults_export(domain: str) -> dict:
    proc = run(["defaults", "export", domain, "-"], timeout=5)
    if proc.returncode or not proc.stdout.strip():
        return {}
    try:
        value = plistlib.loads(proc.stdout.encode("utf-8"))
    except (plistlib.InvalidFileException, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def finder_selection_path() -> str:
    proc = osascript('''
tell application "Finder"
 set sel to selection
 if (count of sel) is not 1 then return ""
 return POSIX path of (item 1 of sel as alias)
end tell''', timeout=6)
    if proc.returncode:
        return ""
    return proc.stdout.strip().rstrip("/")


def mobiletimer_db() -> Path:
    return HOME / "Library/Group Containers/group.com.apple.mobiletimerd/local.sqlite"


def clock_alarm_rows(title: str) -> list[sqlite3.Row]:
    path = mobiletimer_db()
    if not path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT ZTITLE, ZHOUR, ZMINUTE, ZENABLED FROM ZMTCDALARM WHERE ZTITLE = ?", (title,)).fetchall()
        conn.close()
        return rows
    except sqlite3.Error:
        return []


def clock_alarm_delete(title: str) -> None:
    path = mobiletimer_db()
    if not path.exists():
        return
    try:
        conn = sqlite3.connect(str(path), timeout=2)
        conn.execute("DELETE FROM ZMTCDALARM WHERE ZTITLE = ?", (title,))
        conn.commit()
        conn.close()
    except sqlite3.Error:
        pass


def clock_clear_saved_state() -> None:
    """Drop restored scene state so deleted alarms cannot reappear as stale rows."""
    shutil.rmtree(HOME / "Library/Containers/com.apple.clock/Data/Library/Saved Application State", ignore_errors=True)


def clock_stop_mobiletimer() -> None:
    """Stop the per-user Clock daemon so direct database cleanup cannot be overwritten by cached rows."""
    uid = os.getuid()
    proc = run(["launchctl", "kickstart", "-k", f"gui/{uid}/com.apple.mobiletimerd"], timeout=5)
    if not proc.returncode:
        time.sleep(0.5)
        return
    run(["pkill", "-x", "mobiletimerd"], timeout=3)
    deadline = time.time() + 1.5
    while time.time() < deadline:
        if run(["pgrep", "-x", "mobiletimerd"], timeout=2).returncode:
            return
        time.sleep(0.1)
    run(["pkill", "-9", "-x", "mobiletimerd"], timeout=3)
    time.sleep(0.3)


def shortcut_delete(name: str) -> None:
    path = HOME / "Library/Shortcuts/Shortcuts.sqlite"
    if not path.exists():
        return
    try:
        conn = sqlite3.connect(str(path), timeout=2)
        conn.execute("DELETE FROM ZSHORTCUT WHERE ZNAME = ?", (name,))
        conn.commit()
        conn.close()
    except sqlite3.Error:
        pass


def shortcuts_list() -> list[str]:
    proc = run(["shortcuts", "list"], timeout=6)
    if proc.returncode:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def note_folder_delete(name: str) -> None:
    osascript(f'''
tell application "Notes"
 repeat 10 times
  if not (exists folder {quote_script(name)}) then exit repeat
  delete folder {quote_script(name)}
 end repeat
end tell''', timeout=15)


def note_folder_delete_recently_deleted(name: str) -> None:
    osascript(f'''
tell application "Notes"
 if exists folder "Recently Deleted" then
  tell folder "Recently Deleted"
   repeat 20 times
    if not (exists folder {quote_script(name)}) then exit repeat
    delete folder {quote_script(name)}
   end repeat
  end tell
 end if
end tell''', timeout=15)


def note_folder_exists(name: str) -> bool:
    proc = osascript(f'tell application "Notes" to return exists folder {quote_script(name)}', timeout=8)
    return proc.stdout.strip() == "true"


def note_plaintext_in_folder(folder: str, name: str) -> str:
    proc = osascript(f'''
tell application "Notes"
 if not (exists folder {quote_script(folder)}) then return ""
 tell folder {quote_script(folder)}
  if exists note {quote_script(name)} then return plaintext of note {quote_script(name)}
 end tell
 return ""
end tell''', timeout=15)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def libreoffice_clear_benchmark_recovery() -> None:
    config = HOME / "Library/Application Support/LibreOffice/4/user/registrymodifications.xcu"
    if not config.exists():
        return
    try:
        text = config.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return
    # LibreOffice treats force-quit benchmark documents as crash recovery state. The VM is dedicated
    # to benchmark runs, so stale recovery entries are always contamination from an earlier attempt.
    pattern = re.compile(r'<item oor:path="/org\.openoffice\.Office\.Recovery/RecoveryList">.*?</item>\n?', re.DOTALL)
    cleaned = pattern.sub("", text)
    if cleaned != text:
        try:
            config.write_text(cleaned, encoding="utf-8")
        except OSError:
            pass


def odf_write_blank(path: Path, mimetype: str, spreadsheet: bool = False, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    office_ns = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
    paragraphs = "".join(f'<text:p text:style-name="Standard">{html.escape(line)}</text:p>' for line in text.splitlines()) or '<text:p text:style-name="Standard"/>'
    body = (
        '<office:body><office:spreadsheet><table:table table:name="Sheet1">'
        '<table:table-row><table:table-cell office:value-type="string"><text:p/></table:table-cell></table:table-row>'
        '</table:table></office:spreadsheet></office:body>'
        if spreadsheet else
        '<office:body><office:text>' + paragraphs + '</office:text></office:body>'
    )
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<office:document-content xmlns:office="{office_ns}" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" office:version="1.2">'
        '<office:automatic-styles><style:style style:name="Standard" style:family="paragraph"/></office:automatic-styles>'
        + body + '</office:document-content>'
    )
    manifest = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">'
        f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{mimetype}"/>'
        '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
        '</manifest:manifest>'
    )
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr(zipfile.ZipInfo("mimetype"), mimetype, compress_type=zipfile.ZIP_STORED)
        bundle.writestr("content.xml", content, compress_type=zipfile.ZIP_DEFLATED)
        bundle.writestr("META-INF/manifest.xml", manifest, compress_type=zipfile.ZIP_DEFLATED)


def odf_node_text(node, text_ns: str) -> str:
    out = [node.text or ""]
    space_tag = f"{{{text_ns}}}s"
    tab_tag = f"{{{text_ns}}}tab"
    line_break_tag = f"{{{text_ns}}}line-break"
    count_attribute = f"{{{text_ns}}}c"
    for child in node:
        if child.tag == space_tag:
            try:
                count = int(child.attrib.get(count_attribute, "1"))
            except ValueError:
                count = 1
            out.append(" " * max(1, count))
        elif child.tag == tab_tag:
            out.append("\t")
        elif child.tag == line_break_tag:
            out.append("\n")
        else:
            out.append(odf_node_text(child, text_ns))
        out.append(child.tail or "")
    return "".join(out)


def odf_text(path: Path) -> str:
    try:
        import xml.etree.ElementTree as ET
        with zipfile.ZipFile(path) as bundle:
            root = ET.fromstring(bundle.read("content.xml"))
        text_ns = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
        paragraphs = [odf_node_text(paragraph, text_ns) for paragraph in root.iter(f"{{{text_ns}}}p")]
        return "\n".join(paragraphs)
    except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError):
        return ""


def write_wav_tone(path: Path, seconds: float = 3.0, frequency: float = 523.25, rate: int = 8000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        samples = bytearray()
        for index in range(frames):
            envelope = min(1.0, index / (rate * 0.05), (frames - index) / (rate * 0.05))
            value = int(12000 * envelope * math.sin(2 * math.pi * frequency * index / rate))
            samples.extend(struct.pack("<h", value))
        wav.writeframes(bytes(samples))


def vlc_recent_media() -> list[str]:
    values = defaults_export("org.videolan.vlc").get("recentlyPlayedMediaList", [])
    if isinstance(values, str):
        return [values]
    if isinstance(values, list):
        return [str(value) for value in values]
    return []


def vlc_clear_recent_media() -> None:
    run(["defaults", "delete", "org.videolan.vlc", "recentlyPlayedMediaList"], timeout=4)
    run(["defaults", "delete", "org.videolan.vlc", "recentlyPlayedMedia"], timeout=4)


def vlc_prepare_first_run() -> None:
    """Keep VLC's Sparkle update/first-run prompt out of the deterministic task UI."""
    defaults_write("org.videolan.vlc", "SUEnableAutomaticChecks", "false", "-bool")
    defaults_write("org.videolan.vlc", "SUSendProfileInfo", "false", "-bool")
    defaults_write("org.videolan.vlc", "SUHasLaunchedBefore", "true", "-bool")


def vlc_time_seconds(value: str) -> float:
    parts = value.strip().split(":")
    if len(parts) not in (2, 3) or any(not part.isdigit() for part in parts):
        return 0.0
    numbers = [int(part) for part in parts]
    if len(numbers) == 2:
        return float(numbers[0] * 60 + numbers[1])
    return float(numbers[0] * 3600 + numbers[1] * 60 + numbers[2])


def vlc_playback_state(page: dict | None = None) -> dict:
    state = {"playing": False, "current_time": 0.0, "state_error": "", "title": "", "page": {"elements": []}}
    if not app_running("VLC"):
        state["state_error"] = "not-running"
        return state
    try:
        page = axdump("VLC") if page is None else page
    except Exception as exc:
        state["state_error"] = str(exc)
        return state
    state["title"] = str(page.get("title", ""))
    state["page"] = page
    for element in page.get("elements", []):
        labels = {str(element.get(key, "")) for key in ("text", "visible_text")}
        if element.get("tag") == "AXButton" and "Pause" in labels:
            state["playing"] = True
        if str(element.get("text", "")) == "Playback time":
            current = vlc_time_seconds(str(element.get("visible_text", "")))
            if current:
                state["current_time"] = current
    return state


def vlc_open_file_evidence(path: Path) -> dict:
    """Live evidence that VLC has `path` loaded and playing.

    VLC's recentlyPlayedMediaList is playback-continuity state, not an open/recent-document
    list: upstream writes it only for long media after enough playback has elapsed. It is
    therefore not a valid checker source for this task. The durable evidence is the player
    window title and/or the process' open file handle, plus VLC's own playing state.
    """
    target = path.resolve()
    playback = vlc_playback_state()
    title = str(playback.get("title", ""))
    ax_error = str(playback.get("state_error", ""))
    open_pids = []
    for pid in sorted(set(process_pids("VLC") + app_pids("VLC"))):
        proc = run(["lsof", "-p", str(pid)], timeout=5)
        if str(target) in proc.stdout:
            open_pids.append(pid)
    playlist_item_match = False
    for element in playback.get("page", {}).get("elements", []):
        values = [element.get("text"), element.get("value"), element.get("visible_text")]
        if any(str(value).casefold() == target.name.casefold() for value in values if value is not None):
            playlist_item_match = True
            break
    title_match = target.name.casefold() in title.casefold()
    return {
        "title": title,
        "title_match": title_match,
        "playlist_item_match": playlist_item_match,
        "open_pids": open_pids,
        "ax_error": ax_error,
        "current_time": playback.get("current_time", 0.0),
        "state_error": playback.get("state_error", ""),
        "playing": bool(playback.get("playing")),
        "opened": title_match or playlist_item_match or bool(open_pids),
    }


def vlc_open_file_evidence_after_start(path: Path, timeout: float = 4.0) -> dict:
    """Poll briefly because VLC can report the loaded item before playback enters the playing state."""
    deadline = time.time() + timeout
    evidence = vlc_open_file_evidence(path)
    while not (evidence.get("opened") and evidence.get("playing")) and time.time() < deadline:
        time.sleep(0.25)
        evidence = vlc_open_file_evidence(path)
    return evidence


def vlc_open_file_evidence_after_pause(path: Path, timeout: float = 4.0) -> dict:
    """Poll briefly because VLC can take a moment to expose the paused transport state."""
    deadline = time.time() + timeout
    evidence = vlc_open_file_evidence(path)
    while not (evidence.get("opened") and not evidence.get("playing") and evidence.get("current_time", 0.0) >= 1.0) and time.time() < deadline:
        time.sleep(0.25)
        evidence = vlc_open_file_evidence(path)
    return evidence


def stickies_dir() -> Path:
    return HOME / "Library/Containers/com.apple.Stickies/Data/Library/Stickies"


def stickies_matching_files(text: str) -> list[Path]:
    root = stickies_dir()
    if not root.exists():
        return []
    matches = []
    for rtf in root.glob("*.rtfd/TXT.rtf"):
        try:
            if text in rtf.read_text(encoding="utf-8", errors="ignore"):
                matches.append(rtf)
        except OSError:
            continue
    return matches


def stickies_remove_text(text: str) -> None:
    for rtf in stickies_matching_files(text):
        shutil.rmtree(rtf.parent, ignore_errors=True)


def stickies_clear_all_notes() -> None:
    root = stickies_dir()
    root.mkdir(parents=True, exist_ok=True)
    for rtfd in root.glob("*.rtfd"):
        shutil.rmtree(rtfd, ignore_errors=True)
    (root / ".SavedStickiesState").write_bytes(plistlib.dumps([]))


def stickies_seed_note(text: str) -> None:
    """Create one deterministic sticky note using the same on-disk state Stickies autosaves."""
    stickies_clear_all_notes()
    root = stickies_dir()
    identifier = str(uuid.uuid4()).upper()
    rtfd = root / (identifier + ".rtfd")
    rtfd.mkdir()
    plain = root / ".benchmark-seed.txt"
    plain.write_text(text, encoding="utf-8")
    target = rtfd / "TXT.rtf"
    proc = run(["textutil", "-convert", "rtf", str(plain), "-output", str(target)], timeout=6)
    plain.unlink(missing_ok=True)
    if proc.returncode or not target.exists():
        raise RuntimeError((proc.stderr or "textutil could not seed the sticky note").strip())
    state = [{
        "UUID": identifier,
        "Frame": "{{300, 300}, {300, 200}}",
        "ExpandedSize": "{300, 200}",
        "ExpandFrameY": 0,
        "Floating": False,
        "Translucent": False,
    }]
    (root / ".SavedStickiesState").write_bytes(plistlib.dumps(state))


def textedit_document_paths() -> list[str]:
    proc = osascript('''
tell application "TextEdit"
 set out to ""
 repeat with doc in documents
  try
   set out to out & (path of doc) & linefeed
  end try
 end repeat
 return out
end tell''', timeout=6)
    if proc.returncode:
        return []
    return [line for line in proc.stdout.splitlines() if line]


def rtf_file_plaintext(path: Path) -> str:
    proc = run(["textutil", "-convert", "txt", "-stdout", str(path)], timeout=6)
    if proc.returncode:
        return ""
    return proc.stdout.replace("\u2028", "\n").replace("\u2029", "\n").rstrip("\r\n")


def stickies_plaintext_files() -> list[tuple[Path, str]]:
    root = stickies_dir()
    if not root.exists():
        return []
    out = []
    for rtf in root.glob("*.rtfd/TXT.rtf"):
        try:
            out.append((rtf, rtf_file_plaintext(rtf)))
        except OSError:
            continue
    return out


def stickies_exact_files(text: str) -> list[Path]:
    return [rtf for rtf, plaintext in stickies_plaintext_files() if plaintext == text]


def stickies_nonempty_files() -> list[Path]:
    return [rtf for rtf, plaintext in stickies_plaintext_files() if plaintext.strip()]


def stickies_exact_files_after_autosave(text: str, timeout: float = 8.0) -> list[Path]:
    """Read Stickies' autosaved files, allowing the app's asynchronous save to finish."""
    deadline = time.time() + timeout
    matches = stickies_exact_files(text)
    stable_since: float | None = None
    while time.time() < deadline:
        if not matches:
            time.sleep(0.25)
        elif stable_since is None:
            stable_since = time.time()
            time.sleep(0.5)
        elif time.time() - stable_since >= 0.5:
            return matches
        else:
            time.sleep(0.15)
        current = stickies_exact_files(text)
        if current != matches:
            matches = current
            stable_since = None if not matches else time.time()
    return matches


def ocrlines_text(path: Path) -> str:
    helper = HOME / "tg/grounder/extract/macos/.build/release/ocrlines"
    if not helper.exists() or not path.exists():
        return ""
    proc = run([str(helper), str(path)], timeout=8)
    if proc.returncode:
        return ""
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return proc.stdout
    if isinstance(payload, dict):
        lines = payload.get("lines", [])
        if isinstance(lines, list):
            return "\n".join(str(line.get("text", line)) for line in lines)
    return str(payload)


def vscode_keyboard_shortcuts_markers_after_open(timeout: float = 4.0) -> tuple[dict, str]:
    """Poll VS Code's asynchronously rendered Keyboard Shortcuts editor for content markers."""
    deadline = time.time() + timeout
    last_error = ""
    markers = {"search_placeholder": False, "json_button": False, "keybindings_status": False}
    while time.time() < deadline:
        try:
            page = axdump(ax_app_name("Visual Studio Code"))
        except Exception as exc:
            last_error = str(exc)
            time.sleep(0.25)
            continue
        elements = page.get("elements", [])
        blobs = [
            " ".join(
                str(element.get(key, ""))
                for key in ("text", "context", "visible_text", "nonvisual_text", "value")
            ).casefold()
            for element in elements
        ]
        markers = {
            "search_placeholder": any("type to search in keybindings" in blob for blob in blobs),
            "json_button": any("open keyboard shortcuts (json)" in blob for blob in blobs),
            "keybindings_status": any("keybindings in alphabetical order" in blob for blob in blobs),
        }
        if any(markers.values()):
            return markers, ""
        time.sleep(0.25)
    return markers, last_error


def vscode_editor_font_size(path: Path) -> object:
    try:
        settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except json.JSONDecodeError:
        return None
    return settings.get("editor.fontSize")


def vscode_editor_font_size_after_write(path: Path, expected: object, timeout: float = 5.0) -> object:
    deadline = time.time() + timeout
    value = vscode_editor_font_size(path)
    while value != expected and time.time() < deadline:
        time.sleep(0.25)
        value = vscode_editor_font_size(path)
    return value


def vscode_editor_font_sizes_after_write(paths: list[Path], expected: object, timeout: float = 5.0) -> dict[str, object]:
    deadline = time.time() + timeout
    values = {str(path): vscode_editor_font_size(path) for path in paths}
    while expected not in values.values() and time.time() < deadline:
        time.sleep(0.25)
        values = {str(path): vscode_editor_font_size(path) for path in paths}
    return values


def csv_rows(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            return [[cell.strip() for cell in row] for row in csv.reader(handle) if row]
    except (OSError, csv.Error):
        return []


def csv_contains_rows(path: Path, rows: list[list[str]]) -> bool:
    actual = csv_rows(path)
    wanted = [[str(cell) for cell in row] for row in rows]
    return all(row in actual for row in wanted)


def csv_exact_rows(path: Path, rows: list[list[str]]) -> bool:
    return csv_rows(path) == [[str(cell) for cell in row] for row in rows]


def note_plaintexts_all() -> list[str]:
    # Scan every folder except Recently Deleted: a note the user can see in any live folder counts
    # as existing, regardless of which folder the sidebar happened to be resting on.
    proc = osascript('''
tell application "Notes"
 set out to ""
 repeat with acct in accounts
  repeat with folderRef in folders of acct
   if name of folderRef is not "Recently Deleted" then
    repeat with noteRef in notes of folderRef
     set out to out & (plaintext of noteRef) & (character id 30)
    end repeat
   end if
  end repeat
 end repeat
 return out
end tell''', timeout=15)
    if proc.returncode != 0:
        return []
    separator = chr(30)
    return [chunk.strip("\n").replace("\u2028", "\n").replace("\u2029", "\n") for chunk in proc.stdout.split(separator) if chunk.strip()]


def notes_delete_containing(fragment: str) -> None:
    osascript(f'''
tell application "Notes"
 repeat with acct in accounts
  repeat with folderRef in folders of acct
   if name of folderRef is not "Recently Deleted" then
    tell folderRef
     repeat 20 times
      set matches to notes whose plaintext contains {quote_script(fragment)}
      if (count of matches) is 0 then exit repeat
      delete item 1 of matches
     end repeat
    end tell
   end if
  end repeat
 end repeat
end tell''', timeout=NOTES_SETUP_TIMEOUT)


def reminder_create(list_name: str, reminder_name: str) -> None:
    reminders_osascript(f'''
tell application "Reminders"
 tell list {quote_script(list_name)}
  make new reminder with properties {{name:{quote_script(reminder_name)}}}
 end tell
end tell''', timeout=10, check=True)


def calendar_create_event(calendar_name: str, title: str, hour: int) -> None:
    osascript(f'''
tell application "Calendar"
 tell calendar {quote_script(calendar_name)}
  set startDate to (current date) + (1 * days)
  set hours of startDate to {int(hour)}
  set minutes of startDate to 0
  set seconds of startDate to 0
  make new event with properties {{summary:{quote_script(title)}, start date:startDate, end date:startDate + 3600}}
 end tell
end tell''', timeout=10, check=True)


def file_user_tags(path: Path) -> list[str]:
    proc = subprocess.run(["/usr/bin/xattr", "-px", "com.apple.metadata:_kMDItemUserTags", str(path)],
                          capture_output=True, text=True, timeout=5)
    if proc.returncode != 0:
        return []
    hex_text = "".join(proc.stdout.split())
    try:
        values = plistlib.loads(bytes.fromhex(hex_text))
    except (ValueError, TypeError):
        return []
    out = []
    for value in values if isinstance(values, list) else []:
        if isinstance(value, str):
            out.append(value.split("\n")[0])
    return out


def prepare_expanded(task: dict) -> bool:
    checker = task["checker"]
    folder = task.get("folder", "")
    if checker == "finder_duplicate":
        write(scratch(task, folder, task["filename"]), task["seed_text"])
        open_path(scratch(task, folder), 1.2)
    elif checker == "finder_selection":
        for index, name in enumerate(task["files"]):
            write(scratch(task, folder, name), f"invented filter payload {index}\n")
        write(scratch(task, folder, task["target"]), task["seed_text"])
        open_path(scratch(task, folder), 1.2)
    elif checker == "textedit_plain_default":
        defaults_write("com.apple.TextEdit", "RichText", "true", "-bool")
        open_app("TextEdit", 1.0)
    elif checker == "clock_alarm":
        clock_stop_mobiletimer()
        clock_alarm_delete(task["title"])
        clock_clear_saved_state()
        open_app("Clock", 1.2)
    elif checker == "fontbook_collection":
        (HOME / "Library/FontCollections" / (task["collection"] + ".collection")).unlink(missing_ok=True)
        open_app("Font Book", 1.2)
    elif checker == "notes_folder_note":
        notes_delete_all_except([])
        note_folder_delete(task["folder_name"])
        note_folder_delete_recently_deleted(task["folder_name"])
        note_delete_recently_deleted(task["note"])
        open_app("Notes", 1.2)
        notes_show_default_folder()
    elif checker == "reminder_note_priority":
        reminder_reset(task["list"])
        reminder_delete_everywhere(task["reminder"])
        reminder_create_list(task["list"])
        open_app("Reminders", 1.2)
        reminders_osascript(f'tell application "Reminders" to show list {quote_script(task["list"])}', timeout=6)
        time.sleep(0.5)
    elif checker == "calendar_event_location":
        calendar_clear_ui_selection()
        calendar_ensure(task["calendar"])
        calendar_delete_events(task["calendar"])
        calendar_delete_event_title(str(task.get("event", "")))
        calendar_set_default(task["calendar"])
        quit_app("Calendar")
        open_app("Calendar", 1.2)
        osascript('tell application "Calendar" to view calendar at ((current date) + (1 * days))', timeout=6)
        time.sleep(0.5)
    elif checker == "odf_exact_text":
        libreoffice_clear_benchmark_recovery()
        odf_write_blank(scratch(task, folder, task["filename"]), "application/vnd.oasis.opendocument.text")
        run(["/usr/bin/open", str(scratch(task, folder, task["filename"]))], timeout=5, check=True)
        time.sleep(1.8)
    elif checker == "key_repeat_fastest":
        defaults_write("-g", "KeyRepeat", "6", "-int", global_domain=True)
        subprocess.run(["/usr/bin/open", "x-apple.systempreferences:com.apple.Keyboard-Settings.extension"], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.2)
    elif checker == "finder_moved_multiwindow":
        source = scratch(task, folder, task["source"])
        destination = scratch(task, folder, task["destination"])
        source.mkdir(parents=True, exist_ok=True)
        destination.mkdir(parents=True, exist_ok=True)
        write(source / task["filename"], task["seed_text"])
        open_path(source, 0.9)
        open_path(destination, 1.0)
    elif checker == "finder_copied_multiwindow":
        source = scratch(task, folder, task["source"])
        destination = scratch(task, folder, task["destination"])
        decoy = scratch(task, folder, task["decoy"])
        for directory in (source, destination, decoy):
            directory.mkdir(parents=True, exist_ok=True)
        write(source / task["filename"], task["seed_text"])
        open_path(source, 0.8)
        open_path(destination, 0.8)
        open_path(decoy, 0.9)
    elif checker == "finder_tab_opened":
        scratch(task, folder, task["subfolder"]).mkdir(parents=True, exist_ok=True)
        open_path(scratch(task, folder), 1.2)
    elif checker in {"png_rotated", "png_flipped_horizontal"}:
        write_orientation_png(scratch(task, folder, task["filename"]), width=640, height=420)
        open_path(scratch(task, folder, task["filename"]), 1.2)
    elif checker == "png_ocr_text":
        write_png(scratch(task, folder, task["filename"]), width=640, height=420)
        open_path(scratch(task, folder, task["filename"]), 1.2)
    elif checker == "dark_mode_enabled":
        subprocess.run(["/usr/bin/open", "x-apple.systempreferences:com.apple.Appearance-Settings.extension"], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.2)
    elif checker == "shortcut_created":
        shortcut_delete(task["shortcut"])
        open_app("Shortcuts", 1.4)
    elif checker == "stickies_note_exact":
        stickies_clear_all_notes()
        open_app("Stickies", 1.2)
    elif checker == "stickies_note_replaced":
        stickies_seed_note(task["seed_text"])
        open_app("Stickies", 1.2)
    elif checker == "rtf_open_append":
        write(scratch(task, folder, task["filename"]), rtf_document(task["seed_text"]))
        open_app("TextEdit", 1.0)
    elif checker == "textedit_opened_answer":
        write(scratch(task, folder, task["filename"]), task["first_line"] + "\n" + task["remaining_text"])
        open_app("TextEdit", 1.0)
    elif checker == "csv_rows":
        libreoffice_clear_benchmark_recovery()
        odf_write_blank(scratch(task, folder, task["spreadsheet"]), "application/vnd.oasis.opendocument.spreadsheet", spreadsheet=True)
        run(["/usr/bin/open", str(scratch(task, folder, task["spreadsheet"]))], timeout=5, check=True)
        time.sleep(1.8)
    elif checker == "vlc_media_opened":
        write_wav_tone(scratch(task, folder, task["filename"]), seconds=600.0)
        vlc_prepare_first_run()
        vlc_clear_recent_media()
        run(["/usr/bin/open", str(HOME / "Applications/VLC.app")], timeout=5, check=True)
        time.sleep(1.6)
    elif checker == "vlc_media_paused":
        write_wav_tone(scratch(task, folder, task["subfolder"], task["filename"]), seconds=600.0)
        vlc_prepare_first_run()
        vlc_clear_recent_media()
        run(["/usr/bin/open", str(HOME / "Applications/VLC.app")], timeout=5, check=True)
        time.sleep(1.6)
    elif checker == "vlc_media_paused_occluded":
        write_wav_tone(scratch(task, folder, task["subfolder"], task["filename"]), seconds=600.0)
        vlc_prepare_first_run()
        vlc_clear_recent_media()
        run(["/usr/bin/open", str(HOME / "Applications/VLC.app")], timeout=5, check=True)
        time.sleep(1.6)
        cover = scratch(task, folder, task["cover"])
        cover.mkdir(parents=True, exist_ok=True)
        write(cover / "cover-note.txt", "Invented covering window content.\n")
        open_path(cover, 1.0)
        osascript('tell application "Finder" to set bounds of front window to {40, 40, 1240, 860}', timeout=5)
        time.sleep(0.4)
    elif checker == "stickies_copied_to_notes":
        notes_delete_all_except([])
        stickies_seed_note(task["seed_text"])
        notes_delete_containing(task["seed_text"].splitlines()[0])
        note_delete_recently_deleted(task["seed_text"].splitlines()[0])
        open_app("Stickies", 1.2)
    elif checker == "notes_copied_to_stickies_dup":
        stickies_clear_all_notes()
        notes_delete_all_except([])
        note_create_exact(task["decoy_text"])
        note_create_exact(task["seed_text"])
        open_app("Stickies", 0.8)
        open_app("Notes", 1.2)
        notes_show_note_containing(task["seed_text"].splitlines()[0])
    elif checker == "notes_copied_to_stickies":
        stickies_clear_all_notes()
        notes_delete_all_except([])
        notes_delete_containing(task["seed_text"].splitlines()[0])
        note_delete_recently_deleted(task["seed_text"].splitlines()[0])
        note_create_exact(task["seed_text"])
        open_app("Stickies", 0.8)
        open_app("Notes", 1.2)
        notes_show_note_containing(task["seed_text"].splitlines()[0])
    elif checker == "png_exported_copy":
        # Stray copies of the export name at the scratch root are cross-attempt contamination: one
        # misdirected export makes later attempts hit replace prompts and wrong-folder defaults the
        # first attempt never saw. The per-task folder is already rebuilt fresh; the root is not.
        if task.get("exported"):
            (scratch_root() / str(task["exported"])).unlink(missing_ok=True)
        write_orientation_png(scratch(task, folder, task["filename"]), width=640, height=420)
        open_path(scratch(task, folder, task["filename"]), 1.2)
    elif checker == "notes_exact_replacement":
        notes_delete_all_except([])
        notes_delete_containing(task["seed"].splitlines()[0])
        notes_delete_containing(task["text"].splitlines()[0])
        note_delete_recently_deleted(task["text"].splitlines()[0])
        note_create(task["note"], task["seed"])
        open_app("Notes", 1.2)
        notes_show_default_folder()
    elif checker == "finder_moved_two":
        source = scratch(task, folder, task["source"])
        destination = scratch(task, folder, task["destination"])
        source.mkdir(parents=True, exist_ok=True)
        destination.mkdir(parents=True, exist_ok=True)
        for name in task["files"]:
            write(source / name, task["seed_text"])
        open_path(source, 0.9)
        open_path(destination, 1.0)
    elif checker == "finder_tagged":
        write(scratch(task, folder, task["filename"]), task["seed_text"])
        open_path(scratch(task, folder), 1.2)
    elif checker == "text_plain_exact":
        write(scratch(task, folder, task["filename"]), rtf_document(task["seed_text"]))
        open_path(scratch(task, folder, task["filename"]), 1.2)
    elif checker == "png_flipped_vertical":
        write_orientation_png(scratch(task, folder, task["filename"]), width=640, height=420)
        open_path(scratch(task, folder, task["filename"]), 1.2)
    elif checker == "odf_exact_text_opened":
        libreoffice_clear_benchmark_recovery()
        odf_write_blank(scratch(task, folder, task["filename"]), "application/vnd.oasis.opendocument.text", text=task["seed_text"])
        open_app("LibreOffice", 1.8)
    elif checker == "accent_color":
        defaults_delete("-g", "AppleAccentColor", global_domain=True)
        subprocess.run(["/usr/bin/open", "x-apple.systempreferences:com.apple.Appearance-Settings.extension"], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.2)
    elif checker == "reminder_completed":
        reminder_reset(task["list"])
        reminder_delete_everywhere(task["reminder"])
        reminder_create_list(task["list"])
        reminder_create(task["list"], task["reminder"])
        open_app("Reminders", 1.2)
        reminders_osascript(f'tell application "Reminders" to show list {quote_script(task["list"])}', timeout=6)
        time.sleep(0.5)
    elif checker == "calendar_event_absent":
        calendar_clear_ui_selection()
        calendar_ensure(task["calendar"])
        calendar_delete_events(task["calendar"])
        calendar_delete_event_title(str(task.get("event", "")))
        calendar_set_default(task["calendar"])
        calendar_create_event(task["calendar"], task["event"], int(task["hour"]))
        quit_app("Calendar")
        open_app("Calendar", 1.2)
        osascript('tell application "Calendar" to view calendar at ((current date) + (1 * days))', timeout=6)
        time.sleep(0.5)
    elif checker == "finder_trashed":
        (HOME / ".Trash" / task["filename"]).unlink(missing_ok=True)
        write(scratch(task, folder, task["filename"]), task["seed_text"])
        open_path(scratch(task, folder), 1.2)
    elif checker == "vscode_theme":
        open_vscode_scratch(scratch(task, folder))
    else:
        return False
    return True


def verify_clean_expanded(task: dict) -> bool | None:
    checker = task["checker"]
    folder = task.get("folder", "")
    if checker == "finder_duplicate":
        return scratch(task, folder, task["filename"]).is_file() and not scratch(task, folder, task["copy"]).exists()
    if checker == "finder_selection":
        return scratch(task, folder, task["target"]).is_file() and finder_selection_path() != str(scratch(task, folder, task["target"]))
    if checker == "textedit_plain_default":
        return defaults_read("com.apple.TextEdit", "RichText") in {"1", "true"}
    if checker == "clock_alarm":
        return not clock_alarm_rows(task["title"])
    if checker == "fontbook_collection":
        return not (HOME / "Library/FontCollections" / (task["collection"] + ".collection")).exists()
    if checker == "notes_folder_note":
        return not note_folder_exists(task["folder_name"])
    if checker == "reminder_note_priority":
        return reminder_count(task["list"]) == 0
    if checker == "calendar_event_location":
        return calendar_event_count(task["calendar"]) == 0
    if checker == "odf_exact_text":
        path = scratch(task, folder, task["filename"])
        return path.is_file() and odf_text(path) == ""
    if checker == "key_repeat_fastest":
        try:
            return int(defaults_read("-g", "KeyRepeat", global_domain=True) or "6") > 2
        except ValueError:
            return False
    if checker == "finder_moved_multiwindow":
        return scratch(task, folder, task["source"], task["filename"]).is_file() and not scratch(task, folder, task["destination"], task["filename"]).exists()
    if checker == "finder_copied_multiwindow":
        return (
            scratch(task, folder, task["source"], task["filename"]).is_file()
            and not scratch(task, folder, task["destination"], task["filename"]).exists()
            and not scratch(task, folder, task["decoy"], task["filename"]).exists()
        )
    if checker == "finder_tab_opened":
        try:
            page = axdump("Finder")
            tabs = [str(e.get("text", "")) for e in page.get("elements", []) if e.get("role") == "tab"]
            return task["subfolder"] not in tabs
        except Exception:
            return True
    if checker == "png_rotated":
        path = scratch(task, folder, task["filename"])
        counts = png_corner_dark_counts(path)
        return png_dimensions(path) == (640, 420) and counts.get("top_left", 0) >= 500 and counts.get("top_right", 1) == 0
    if checker == "png_flipped_horizontal":
        path = scratch(task, folder, task["filename"])
        counts = png_corner_dark_counts(path)
        return png_dimensions(path) == (640, 420) and counts.get("top_left", 0) >= 500 and counts.get("top_right", 1) == 0
    if checker == "png_ocr_text":
        return task["text"] not in ocrlines_text(scratch(task, folder, task["filename"]))
    if checker == "dark_mode_enabled":
        return defaults_read("-g", "AppleInterfaceStyle", global_domain=True) != "Dark" and appearance_dark_mode() is False
    if checker == "shortcut_created":
        return task["shortcut"] not in shortcuts_list()
    if checker == "stickies_note_exact":
        return not stickies_nonempty_files()
    if checker == "stickies_note_replaced":
        plaintexts = [plaintext for _rtf, plaintext in stickies_plaintext_files() if plaintext.strip()]
        return plaintexts == [task["seed_text"]]
    if checker == "rtf_open_append":
        path = scratch(task, folder, task["filename"])
        text = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
        return path.is_file() and task["seed_text"] in text and task["appended"] not in text
    if checker == "textedit_opened_answer":
        target = scratch(task, folder, task["filename"])
        return target.is_file() and str(target) not in textedit_document_paths()
    if checker == "csv_rows":
        return not scratch(task, folder, task["filename"]).exists()
    if checker == "vlc_media_opened":
        target = scratch(task, folder, task["filename"])
        return target.is_file() and not vlc_open_file_evidence(target)["opened"]
    if checker == "vlc_media_paused":
        target = scratch(task, folder, task["subfolder"], task["filename"])
        return target.is_file() and not vlc_open_file_evidence(target)["opened"]
    if checker == "vlc_media_paused_occluded":
        target = scratch(task, folder, task["subfolder"], task["filename"])
        return target.is_file() and not vlc_open_file_evidence(target)["opened"]
    if checker == "stickies_copied_to_notes":
        plaintexts = [plaintext for _rtf, plaintext in stickies_plaintext_files() if plaintext.strip()]
        return plaintexts == [task["seed_text"]] and task["seed_text"] not in note_plaintexts_all()
    if checker == "notes_copied_to_stickies_dup":
        plaintexts = note_plaintexts_all()
        return task["seed_text"] in plaintexts and task["decoy_text"] in plaintexts and not stickies_nonempty_files()
    if checker == "notes_copied_to_stickies":
        return task["seed_text"] in note_plaintexts_all() and not stickies_nonempty_files()
    if checker == "png_exported_copy":
        return scratch(task, folder, task["filename"]).is_file() and not scratch(task, folder, task["exported"]).exists()
    if checker == "notes_exact_replacement":
        expected_seed = task["note"] + "\n" + task["seed"]
        plaintexts = note_plaintexts_all()
        return expected_seed in plaintexts and task["text"] not in plaintexts
    if checker == "finder_moved_two":
        return (
            all(scratch(task, folder, task["source"], name).is_file() for name in task["files"])
            and all(not scratch(task, folder, task["destination"], name).exists() for name in task["files"])
        )
    if checker == "finder_tagged":
        target = scratch(task, folder, task["filename"])
        return target.is_file() and task["tag"] not in file_user_tags(target)
    if checker == "text_plain_exact":
        target = scratch(task, folder, task["filename"])
        text = target.read_text(encoding="utf-8", errors="ignore") if target.exists() else ""
        return target.is_file() and text.startswith("{\\rtf") and task["seed_text"] in text
    if checker == "png_flipped_vertical":
        path = scratch(task, folder, task["filename"])
        counts = png_corner_dark_counts(path)
        return png_dimensions(path) == (640, 420) and counts.get("top_left", 0) >= 500 and counts.get("bottom_left", 1) == 0
    if checker == "odf_exact_text_opened":
        path = scratch(task, folder, task["filename"])
        return path.is_file() and odf_text(path) == task["seed_text"]
    if checker == "accent_color":
        return defaults_read("-g", "AppleAccentColor", global_domain=True) != task["accent_value"]
    if checker == "reminder_completed":
        proc = reminders_osascript(f'''
tell application "Reminders"
 if not (exists list {quote_script(task["list"])}) then return "missing"
 tell list {quote_script(task["list"])}
  set matches to reminders whose name is {quote_script(task["reminder"])}
  if (count of matches) is not 1 then return "missing"
  if completed of item 1 of matches then return "completed"
  return "open"
 end tell
end tell''', timeout=15)
        return proc.stdout.strip() == "open"
    if checker == "calendar_event_absent":
        proc = osascript(f'''
tell application "Calendar"
 if not (exists calendar {quote_script(task["calendar"])}) then return "missing"
 tell calendar {quote_script(task["calendar"])}
  return count of (events whose summary is {quote_script(task["event"])})
 end tell
end tell''', timeout=15)
        try:
            return int(proc.stdout.strip() or "0") == 1
        except ValueError:
            return False
    if checker == "finder_trashed":
        return scratch(task, folder, task["filename"]).is_file() and not (HOME / ".Trash" / task["filename"]).exists()
    if checker == "vscode_theme":
        paths = [
            scratch(task, folder, "user-data", "User", "settings.json"),
            scratch(task, folder, "workspace", ".vscode", "settings.json"),
        ]
        for path in paths:
            if not path.exists():
                continue
            try:
                if json.loads(path.read_text(encoding="utf-8")).get("workbench.colorTheme") == task["theme"]:
                    return False
            except json.JSONDecodeError:
                continue
        return True
    return None


def check_expanded(task: dict) -> tuple[bool, str, dict] | None:
    checker = task["checker"]
    folder = task.get("folder", "")
    details: dict = {}
    if checker == "finder_duplicate":
        original = scratch(task, folder, task["filename"])
        copy = scratch(task, folder, task["copy"])
        ok = original.is_file() and copy.is_file() and copy.read_text(encoding="utf-8", errors="ignore") == task["seed_text"]
        details.update(original_exists=original.exists(), copy_exists=copy.exists())
        return ok, "duplicate exists with the seeded content" if ok else "expected duplicate file with original content", details
    if checker == "finder_selection":
        target = scratch(task, folder, task["target"])
        selected = finder_selection_path()
        details["selected"] = selected
        ok = selected == str(target)
        return ok, "target file is the only Finder selection" if ok else "target file is not selected", details
    if checker == "textedit_plain_default":
        value = defaults_read("com.apple.TextEdit", "RichText")
        details["RichText"] = value
        ok = value in {"0", "false"}
        return ok, "TextEdit new documents default to plain text" if ok else "TextEdit plain-text default is not set", details
    if checker == "clock_alarm":
        rows = clock_alarm_rows(task["title"])
        details["matching_alarms"] = len(rows)
        ok = len(rows) == 1 and int(rows[0]["ZHOUR"]) == int(task["hour"]) and int(rows[0]["ZMINUTE"]) == int(task["minute"]) and int(rows[0]["ZENABLED"]) == 1
        return ok, "enabled alarm has the exact title and time" if ok else "enabled alarm with exact title/time missing", details
    if checker == "fontbook_collection":
        path = HOME / "Library/FontCollections" / (task["collection"] + ".collection")
        details.update(collection_exists=path.exists(), collection_bytes=path.stat().st_size if path.exists() else 0)
        ok = path.is_file() and path.stat().st_size > 100
        return ok, "font collection file exists" if ok else "font collection file missing", details
    if checker == "notes_folder_note":
        text = note_plaintext_in_folder(task["folder_name"], task["note"]).strip()
        expected = task["note"] + "\n" + task["body"]
        details["note_text_len"] = len(text)
        ok = note_folder_exists(task["folder_name"]) and text == expected
        return ok, "folder contains the exact note" if ok else "folder or exact note missing", details
    if checker == "reminder_note_priority":
        proc = reminders_osascript(f'''
tell application "Reminders"
 if not (exists list {quote_script(task["list"])}) then return "missing-list"
 tell list {quote_script(task["list"])}
  set matches to reminders whose name is {quote_script(task["reminder"])}
  if (count of matches) is 0 then return "missing-reminder"
  if (count of matches) is not 1 then return "duplicate-reminder"
  if body of item 1 of matches is not {quote_script(task["body"])} then return "wrong-body"
  if priority of item 1 of matches is not 1 then return "wrong-priority"
  if completed of item 1 of matches then return "completed"
  return "ok"
 end tell
end tell''', timeout=15)
        state = proc.stdout.strip()
        return state == "ok", f"reminder state: {state or proc.stderr.strip()}", details
    if checker == "calendar_event_location":
        proc = osascript(f'''
tell application "Calendar"
 if not (exists calendar {quote_script(task["calendar"])}) then return "missing-calendar"
 tell calendar {quote_script(task["calendar"])}
  set matches to events whose summary is {quote_script(task["event"])}
  if (count of matches) is 0 then return "missing-event"
  if (count of matches) is not 1 then return "duplicate-event"
  if location of item 1 of matches is not {quote_script(task["location"])} then return "wrong-location"
  set expectedStart to (current date) + (1 * days)
  set hours of expectedStart to {int(task["hour"])}
  set minutes of expectedStart to 0
  set seconds of expectedStart to 0
  set expectedEnd to expectedStart + 3600
  if start date of item 1 of matches is not expectedStart then return "wrong-start"
  if end date of item 1 of matches is not expectedEnd then return "wrong-duration"
  return "ok"
 end tell
end tell''', timeout=15)
        state = proc.stdout.strip()
        return state == "ok", f"calendar event state: {state or proc.stderr.strip()}", details
    if checker == "odf_exact_text":
        path = scratch(task, folder, task["filename"])
        text = odf_text(path)
        details.update(file_exists=path.exists(), text_len=len(text))
        ok = path.is_file() and text == task["text"]
        return ok, "ODT contains exactly the requested text" if ok else "ODT exact text mismatch", details
    if checker == "key_repeat_fastest":
        value = defaults_read("-g", "KeyRepeat", global_domain=True)
        details["KeyRepeat"] = value
        try:
            ok = int(value or "999") <= 2
        except ValueError:
            ok = False
        return ok, f"KeyRepeat is {value!r}", details
    if checker == "finder_moved_multiwindow":
        src = scratch(task, folder, task["source"], task["filename"])
        dst = scratch(task, folder, task["destination"], task["filename"])
        ok = dst.is_file() and not src.exists() and dst.read_text(encoding="utf-8", errors="ignore") == task["seed_text"]
        return ok, "file moved between the two Finder windows" if ok else "file was not moved to the destination window folder", details
    if checker == "finder_copied_multiwindow":
        src = scratch(task, folder, task["source"], task["filename"])
        dst = scratch(task, folder, task["destination"], task["filename"])
        decoy = scratch(task, folder, task["decoy"], task["filename"])
        details.update(source_exists=src.exists(), destination_exists=dst.exists(), decoy_exists=decoy.exists())
        ok = (
            src.is_file()
            and dst.is_file()
            and not decoy.exists()
            and src.read_text(encoding="utf-8", errors="ignore") == task["seed_text"]
            and dst.read_text(encoding="utf-8", errors="ignore") == task["seed_text"]
        )
        return ok, "file copied between the correct Finder windows" if ok else "file was not copied only to the destination window folder", details
    if checker == "finder_tab_opened":
        try:
            page = axdump("Finder")
        except Exception as exc:
            details["ax_error"] = str(exc)
            return False, "Finder window is not inspectable", details
        tabs = [str(e.get("text", "")) for e in page.get("elements", []) if e.get("role") == "tab"]
        details["tabs"] = tabs
        ok = task["subfolder"] in tabs and len(tabs) >= 2
        return ok, "destination folder is open in another Finder tab" if ok else "destination Finder tab missing", details
    if checker == "png_rotated":
        path = scratch(task, folder, task["filename"])
        dims = png_dimensions(path)
        counts = png_corner_dark_counts(path)
        details["dimensions"] = dims
        details["corner_dark_counts"] = counts
        wrong_or_missing = max(counts.get("top_left", 0), counts.get("bottom_left", 0), counts.get("bottom_right", 0))
        ok = dims == (420, 640) and counts.get("top_right", 0) >= 500 and wrong_or_missing <= 100
        return ok, f"PNG dimensions are {dims}, clockwise-marker corners {counts}", details
    if checker == "png_flipped_horizontal":
        path = scratch(task, folder, task["filename"])
        dims = png_dimensions(path)
        counts = png_corner_dark_counts(path)
        details["dimensions"] = dims
        details["corner_dark_counts"] = counts
        wrong_or_missing = max(counts.get("top_left", 0), counts.get("bottom_left", 0), counts.get("bottom_right", 0))
        ok = dims == (640, 420) and counts.get("top_right", 0) >= 500 and wrong_or_missing <= 100
        return ok, f"PNG dimensions are {dims}, horizontal-flip-marker corners {counts}", details
    if checker == "png_ocr_text":
        path = scratch(task, folder, task["filename"])
        text = ocrlines_text(path)
        details["ocr_excerpt"] = text[:300]
        ok = path.is_file() and task["text"] in text
        return ok, "OCR finds the annotation text in the PNG" if ok else "annotation text missing from PNG OCR", details
    if checker == "dark_mode_enabled":
        value, actual = dark_mode_evidence_after_change()
        details["AppleInterfaceStyle"] = value
        details["appearance_dark_mode"] = actual
        ok = value == "Dark" and actual is True
        return ok, "dark appearance is enabled" if ok else "dark appearance is not enabled", details
    if checker == "shortcut_created":
        names = shortcuts_list()
        details["matching"] = names.count(task["shortcut"])
        ok = names.count(task["shortcut"]) == 1
        return ok, "shortcut appears exactly once" if ok else "shortcut missing or duplicated", details
    if checker == "stickies_note_exact":
        matches = stickies_exact_files_after_autosave(task["text"])
        details["matching_notes"] = len(matches)
        ok = len(matches) == 1
        return ok, "one sticky note's entire content is exact" if ok else "exact sticky note missing or duplicated", details
    if checker == "stickies_note_replaced":
        matches = stickies_exact_files_after_autosave(task["text"])
        nonempty = stickies_nonempty_files()
        details["matching_notes"] = len(matches)
        details["nonempty_notes"] = len(nonempty)
        ok = len(matches) == 1 and len(nonempty) == 1
        return ok, "the seeded sticky note was replaced by the exact text" if ok else "exact replacement sticky note missing or extra notes remain", details
    if checker == "rtf_open_append":
        path = scratch(task, folder, task["filename"])
        plaintext = rtf_file_plaintext(path) if path.exists() else ""
        details.update(file_exists=path.exists(), plaintext_length=len(plaintext))
        ok = path.is_file() and plaintext == task["seed_text"] + "\n" + task["appended"]
        return ok, "opened RTF exactly gained the appended line and saved" if ok else "exact appended RTF content missing", details
    if checker == "csv_rows":
        path = scratch(task, folder, task["filename"])
        details["file_exists"] = path.exists()
        ok = csv_exact_rows(path, task["rows"])
        return ok, "CSV exactly contains the invented rows" if ok else "CSV rows missing or extra/misordered", details
    if checker == "vlc_media_opened":
        evidence = vlc_open_file_evidence_after_start(scratch(task, folder, task["filename"]))
        details.update(evidence)
        ok = bool(evidence["opened"] and evidence["playing"])
        return ok, "VLC has the seeded audio file loaded and playing" if ok else "seeded audio file is not loaded and playing in VLC", details
    if checker == "vlc_media_paused":
        evidence = vlc_open_file_evidence_after_pause(scratch(task, folder, task["subfolder"], task["filename"]))
        details.update(evidence)
        ok = bool(evidence["opened"] and not evidence["playing"] and evidence.get("current_time", 0.0) >= 1.0)
        return ok, "VLC has the nested audio file loaded and paused after playback started" if ok else "nested audio file is not loaded and paused after playback in VLC", details
    if checker == "vlc_media_paused_occluded":
        evidence = vlc_open_file_evidence_after_pause(scratch(task, folder, task["subfolder"], task["filename"]))
        details.update(evidence)
        ok = bool(evidence["opened"] and not evidence["playing"] and evidence.get("current_time", 0.0) >= 1.0)
        return ok, "VLC has the nested audio file loaded and paused after playback started" if ok else "nested audio file is not loaded and paused after playback in VLC", details
    if checker == "stickies_copied_to_notes":
        sticky_matches = stickies_exact_files_after_autosave(task["seed_text"])
        plaintexts = note_plaintexts_all()
        note_matches = [text for text in plaintexts if text == task["seed_text"]]
        details.update(sticky_matches=len(sticky_matches), note_matches=len(note_matches), total_notes=len(plaintexts))
        ok = len(sticky_matches) == 1 and len(note_matches) == 1
        return ok, "sticky note kept and exactly one note holds the exact copied text" if ok else "exact copied note missing/duplicated or sticky note lost", details
    if checker == "notes_copied_to_stickies_dup":
        if app_running("Stickies"):
            try:
                osascript('tell application "Stickies" to quit', timeout=5)
            except (subprocess.TimeoutExpired, RuntimeError):
                pass
        sticky_matches = stickies_exact_files_after_autosave(task["seed_text"], timeout=14.0)
        decoy_matches = stickies_exact_files_after_autosave(task["decoy_text"], timeout=2.0)
        plaintexts = note_plaintexts_all()
        details.update(sticky_matches=len(sticky_matches), decoy_matches=len(decoy_matches), total_notes=len(plaintexts))
        ok = len(sticky_matches) == 1 and not decoy_matches and task["seed_text"] in plaintexts
        return ok, "exactly one sticky holds the pinned note's exact text, not the decoy's" if ok else "sticky holds wrong/duplicate text or source note lost", details
    if checker == "notes_copied_to_stickies":
        # Stickies flushes new-note content to disk only on a long timer, so verification quits the
        # app first (a plain quit persists notes) and then waits for the autosaved files to appear.
        if app_running("Stickies"):
            try:
                osascript('tell application "Stickies" to quit', timeout=5)
            except (subprocess.TimeoutExpired, RuntimeError):
                pass
        sticky_matches = stickies_exact_files_after_autosave(task["seed_text"], timeout=14.0)
        plaintexts = note_plaintexts_all()
        note_present = task["seed_text"] in plaintexts
        details.update(sticky_matches=len(sticky_matches), note_present=note_present, total_notes=len(plaintexts))
        ok = len(sticky_matches) == 1 and note_present
        return ok, "exactly one sticky note holds the exact copied text and the source note is kept" if ok else "exact copied sticky missing/duplicated or source note lost", details
    if checker == "png_exported_copy":
        original = scratch(task, folder, task["filename"])
        exported = scratch(task, folder, task["exported"])
        dims = png_dimensions(exported)
        counts = png_corner_dark_counts(exported) if exported.exists() else {}
        details.update(original_exists=original.exists(), exported_exists=exported.exists(), dimensions=dims, corner_dark_counts=counts)
        wrong = max(counts.get("top_right", 0), counts.get("bottom_left", 0), counts.get("bottom_right", 0))
        ok = exported.is_file() and dims == (640, 420) and counts.get("top_left", 0) >= 500 and wrong <= 100
        return ok, "exported PNG copy exists with the original dimensions and orientation" if ok else "exported PNG copy missing or not a faithful copy", details
    if checker == "notes_exact_replacement":
        plaintexts = note_plaintexts_all()
        matches = [text for text in plaintexts if text == task["text"]]
        details.update(matching_notes=len(matches), total_notes=len(plaintexts))
        ok = len(matches) == 1
        return ok, "exactly one note's entire content is the exact replacement" if ok else "exact replacement note missing or duplicated", details
    if checker == "finder_moved_two":
        missing = []
        for name in task["files"]:
            dst = scratch(task, folder, task["destination"], name)
            src = scratch(task, folder, task["source"], name)
            details[f"{name}_in_destination"] = dst.exists()
            details[f"{name}_in_source"] = src.exists()
            if not dst.is_file() or src.exists() or dst.read_text(encoding="utf-8", errors="ignore") != task["seed_text"]:
                missing.append(name)
        ok = not missing
        return ok, "both files moved between the two Finder windows" if ok else f"files not moved correctly: {','.join(missing) or 'content mismatch'}", details
    if checker == "finder_tagged":
        target = scratch(task, folder, task["filename"])
        tags = file_user_tags(target)
        details["tags"] = tags
        ok = target.is_file() and task["tag"] in tags
        return ok, "file carries the requested tag" if ok else "requested tag missing from file", details
    if checker == "text_plain_exact":
        target = scratch(task, folder, task["filename"])
        raw = target.read_bytes() if target.exists() else b""
        text = raw.decode("utf-8", errors="ignore")
        details.update(file_exists=target.exists(), starts_rtf=raw.startswith(b"{\\rtf"), text_len=len(text))
        ok = target.is_file() and not raw.startswith(b"{\\rtf") and text.strip("\n") == task["seed_text"]
        return ok, "document is saved as plain text with the sentence intact" if ok else "document is not plain text or content mismatch", details
    if checker == "png_flipped_vertical":
        path = scratch(task, folder, task["filename"])
        dims = png_dimensions(path)
        counts = png_corner_dark_counts(path)
        details["dimensions"] = dims
        details["corner_dark_counts"] = counts
        wrong_or_missing = max(counts.get("top_left", 0), counts.get("top_right", 0), counts.get("bottom_right", 0))
        ok = dims == (640, 420) and counts.get("bottom_left", 0) >= 500 and wrong_or_missing <= 100
        return ok, f"PNG dimensions are {dims}, vertical-flip-marker corners {counts}", details
    if checker == "odf_exact_text_opened":
        path = scratch(task, folder, task["filename"])
        text = odf_text(path)
        details.update(file_exists=path.exists(), text_len=len(text))
        ok = path.is_file() and text == task["text"]
        return ok, "opened ODT contains exactly the requested replacement text" if ok else "ODT exact replacement text mismatch", details
    if checker == "accent_color":
        value = defaults_read("-g", "AppleAccentColor", global_domain=True)
        details["AppleAccentColor"] = value
        ok = value == task["accent_value"]
        return ok, f"accent color value is {value!r}", details
    if checker == "reminder_completed":
        proc = reminders_osascript(f'''
tell application "Reminders"
 if not (exists list {quote_script(task["list"])}) then return "missing-list"
 tell list {quote_script(task["list"])}
  set matches to reminders whose name is {quote_script(task["reminder"])}
  if (count of matches) is 0 then return "missing-reminder"
  if (count of matches) is not 1 then return "duplicate-reminder"
  if completed of item 1 of matches then return "ok"
  return "still-open"
 end tell
end tell''', timeout=15)
        state = proc.stdout.strip()
        return state == "ok", f"reminder state: {state or proc.stderr.strip()}", details
    if checker == "calendar_event_absent":
        proc = osascript(f'''
tell application "Calendar"
 if not (exists calendar {quote_script(task["calendar"])}) then return "missing"
 tell calendar {quote_script(task["calendar"])}
  return count of (events whose summary is {quote_script(task["event"])})
 end tell
end tell''', timeout=15)
        details["matching_events"] = proc.stdout.strip()
        try:
            count = int(proc.stdout.strip() or "-1")
        except ValueError:
            count = -1
        ok = count == 0
        return ok, "seeded event is deleted" if ok else f"seeded event still present or duplicated (count {count})", details
    if checker == "finder_trashed":
        original = scratch(task, folder, task["filename"])
        trashed = HOME / ".Trash" / task["filename"]
        details.update(in_folder=original.exists(), in_trash=trashed.exists())
        content_ok = trashed.is_file() and trashed.read_text(encoding="utf-8", errors="ignore") == task["seed_text"]
        ok = not original.exists() and content_ok
        return ok, "file moved to the Trash" if ok else "file was not moved to the Trash", details
    if checker == "vscode_theme":
        paths = [
            scratch(task, folder, "user-data", "User", "settings.json"),
            scratch(task, folder, "workspace", ".vscode", "settings.json"),
        ]
        found = []
        for path in paths:
            if not path.exists():
                continue
            try:
                found.append(json.loads(path.read_text(encoding="utf-8")).get("workbench.colorTheme"))
            except json.JSONDecodeError:
                continue
        details["theme_values"] = found
        ok = task["theme"] in found
        return ok, "color theme is set in VS Code settings" if ok else "requested color theme missing from VS Code settings", details
    return None


def prepare(task: dict) -> None:
    checker = task["checker"]
    folder = task.get("folder", "")
    quit_benchmark_apps()
    clear_task_window_restoration_state(task)
    reset_light_appearance()
    # Settings touched by the macOSWorld port go back to the VM's recorded values before every task, so neither
    # suite can inherit another task's system state.
    restore_mw_baseline()
    if folder:
        fresh_dir(scratch(task, folder))
    if checker == "shell_grade":
        shell_grade_prepare(task)
        return
    if checker == "invoice_demo":
        invoice_prepare(task)
        return
    if checker == "planner_mac":
        pm_prepare(task)
        return
    if checker == "invoice_portal":
        portal_prepare(task)
        return
    if prepare_expanded(task):
        return
    if checker == "finder_renamed":
        write(scratch(task, folder, task["original"]), task["seed_text"])
        open_path(scratch(task, folder), 1.2)
    elif checker == "rtf_contains":
        write(scratch(task, folder, task["filename"]), rtf_document(""))
        open_path(scratch(task, folder, task["filename"]), 1.2)
    elif checker == "calculator_display":
        open_app("Calculator", 1.0)
        calculator_clear_display()
    elif checker == "notes_contains":
        note_delete(task["note"])
        note_create(task["note"], task["seed"])
        open_app("Notes", 1.2)
        notes_show_default_folder()
    elif checker == "reminder_dated":
        reminder_reset(task["list"])
        reminder_create_list(task["list"])
        open_app("Reminders", 1.2)
        reminders_osascript(f'tell application "Reminders" to show list {quote_script(task["list"])}', timeout=6)
        time.sleep(0.5)
    elif checker == "calendar_event":
        calendar_clear_ui_selection()
        calendar_ensure(task["calendar"])
        calendar_delete_events(task["calendar"])
        calendar_delete_event_title(str(task.get("event", "")))
        calendar_set_default(task["calendar"])
        quit_app("Calendar")
        open_app("Calendar", 1.2)
    elif checker == "finder_icon_view":
        write(scratch(task, folder, task["filename"]), task["seed_text"])
        open_path(scratch(task, folder), 1.2)
        osascript('tell application "Finder" to set current view of front Finder window to list view', timeout=4)
    elif checker == "png_has_red":
        write_png(scratch(task, folder, task["filename"]))
        open_path(scratch(task, folder, task["filename"]), 1.2)
    elif checker == "macos_version_answer":
        subprocess.run(["/usr/bin/open", "x-apple.systempreferences:com.apple.SystemSettings.About"], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.0)
    elif checker == "rtf_nondefault_font":
        write(scratch(task, folder, task["filename"]), rtf_document(task["text"]))
        open_path(scratch(task, folder, task["filename"]), 1.2)
    elif checker == "note_exact_text":
        note_delete(task["first_line"])
        write(scratch(task, folder, task["filename"]), rtf_document(task["first_line"] + "\n" + task["second_line"]))
        open_app("Notes", 0.8)
        notes_show_default_folder()
        open_path(scratch(task, folder, task["filename"]), 1.2)
    elif checker == "png_exported":
        fresh_dir(scratch(task, folder))
        freeform_clear_saved_boards()
        open_app("Freeform", 1.5)
    elif checker == "music_playlist":
        open_music()
        music_delete_all_user_playlists()
    elif checker == "finder_moved":
        write(scratch(task, folder, task["filename"]), task["seed_text"])
        scratch(task, folder, task["subfolder"]).mkdir(parents=True, exist_ok=True)
        open_path(scratch(task, folder), 1.2)
    elif checker == "rtf_italic":
        write(scratch(task, folder, task["filename"]), rtf_document(task["text"]))
        open_path(scratch(task, folder, task["filename"]), 1.2)
    elif checker == "csv_table":
        open_app("Numbers", 1.5)
    elif checker in {"electron_command_palette", "vscode_setting"}:
        open_vscode_scratch(scratch(task, folder))
    else:
        raise RuntimeError(f"no prepare implementation for checker {checker}")


def ui_ready(task: dict) -> tuple[bool, str]:
    """The app opened by preparation must be inspectable in the unlocked GUI session."""
    app = str(task.get("app", ""))
    apps = [str(name) for name in task.get("apps", [])] or [app]
    if not app:
        return True, "not checked"
    for raw_name in apps:
        name = task_app_name(raw_name)
        inspection_name = ax_app_name(name)
        error: Exception | None = None
        # System Settings can take ~30s to expose its first AX window on a cold VM.
        # This is fixture setup, before the agent launches or its timer starts.
        # Stop scheduling retries at the deadline. The final in-flight probe
        # has its own subprocess timeouts and can finish later.
        deadline = time.monotonic() + 40 if name == "System Settings" else None
        for attempt in range(80 if deadline is not None else 6):
            if attempt and deadline is not None and time.monotonic() >= deadline:
                break
            try:
                osascript(f'tell application {quote_script(name)} to activate', timeout=2)
            except (subprocess.TimeoutExpired, RuntimeError):
                pass
            try:
                axdump(inspection_name)
                error = None
                break
            except Exception as exc:
                error = exc
                time.sleep(0.5)
        if error is not None:
            return False, f"{name} is not accessible in the GUI session: {error}"
    return True, "accessible"


def verify_clean(task: dict) -> tuple[bool, str]:
    checker = task["checker"]
    folder = task.get("folder", "")
    if checker == "invoice_portal":
        try:
            ok, message = portal_verify_clean(task)
        except Exception as exc:
            return False, f"verification error: {exc}"
        if ok:
            ui_ok, ui_message = ui_ready(task)
            if not ui_ok:
                return False, ui_message
        return ok, message
    if checker == "shell_grade":
        try:
            ok, message = shell_grade_verify_clean(task)
        except Exception as exc:
            return False, f"verification error: {exc}"
        if ok:
            ui_ok, ui_message = ui_ready(task)
            if not ui_ok:
                return False, ui_message
        return ok, message
    if checker == "planner_mac":
        try:
            ok, message = pm_verify_clean(task)
        except Exception as exc:
            return False, f"verification error: {exc}"
        if ok:
            ui_ok, ui_message = ui_ready(task)
            if not ui_ok:
                return False, ui_message
        return ok, message
    if checker == "invoice_demo":
        try:
            ok, message = invoice_verify_clean(task)
        except Exception as exc:
            return False, f"verification error: {exc}"
        if ok:
            ui_ok, ui_message = ui_ready(task)
            if not ui_ok:
                return False, ui_message
        return ok, message
    try:
        expanded = verify_clean_expanded(task)
    except Exception as exc:
        return False, f"verification error: {exc}"
    if expanded is not None:
        if expanded:
            ui_ok, ui_message = ui_ready(task)
            if not ui_ok:
                return False, ui_message
        return expanded, "clean" if expanded else "seed state is incorrect"
    try:
        if checker == "finder_renamed":
            ok = scratch(task, folder, task["original"]).is_file() and not scratch(task, folder, task["renamed"]).exists()
        elif checker == "rtf_contains":
            path = scratch(task, folder, task["filename"])
            text = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
            ok = path.is_file() and task["text"] not in text
        elif checker == "rtf_nondefault_font":
            path = scratch(task, folder, task["filename"])
            text = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
            ok = path.is_file() and task["text"] in text and not rtf_uses_nondefault_font(text)[0]
        elif checker == "rtf_italic":
            path = scratch(task, folder, task["filename"])
            text = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
            ok = path.is_file() and task["text"] in text and not rtf_has_italic_on(text)
        elif checker == "calculator_display":
            page = axdump("Calculator")
            ok = calculator_display_text(page) in {"", "0"}
        elif checker == "notes_contains":
            expected = task["note"] + "\n" + task["seed"]
            ok = note_plaintext(task["note"]) == expected
        elif checker == "reminder_dated":
            ok = reminder_count(task["list"]) == 0
        elif checker == "calendar_event":
            ok = calendar_event_count(task["calendar"]) == 0
        elif checker == "finder_icon_view":
            proc = osascript('tell application "Finder" to return current view of front Finder window as text', timeout=6)
            ok = "list" in proc.stdout.strip().casefold()
        elif checker == "note_exact_text":
            ok = scratch(task, folder, task["filename"]).is_file() and not note_plaintext(task["first_line"])
        elif checker == "png_has_red":
            path = scratch(task, folder, task["filename"])
            ok = path.is_file() and png_red_pixels(path) == 0
        elif checker == "png_exported":
            png = scratch(task, folder, task["filename"])
            ok = not png.exists() and not png.with_suffix(".pdf").exists()
        elif checker == "music_playlist":
            ok = not music_playlist_exists(task["playlist"])
        elif checker == "finder_moved":
            ok = scratch(task, folder, task["filename"]).is_file() and not scratch(task, folder, task["subfolder"], task["filename"]).exists()
        elif checker == "csv_table":
            ok = not scratch(task, folder, task["filename"]).exists()
        elif checker == "electron_command_palette":
            ok = True
        elif checker == "vscode_setting":
            paths = [
                scratch(task, folder, "user-data", "User", "settings.json"),
                scratch(task, folder, "workspace", ".vscode", "settings.json"),
            ]
            values = []
            for path in paths:
                if not path.exists():
                    continue
                try:
                    values.append(json.loads(path.read_text(encoding="utf-8")).get("editor.fontSize"))
                except json.JSONDecodeError:
                    continue
            ok = 18 not in values
        else:
            ok = True
        if ok:
            ui_ok, ui_message = ui_ready(task)
            if not ui_ok:
                return False, ui_message
        return ok, "clean" if ok else "seed state is incorrect"
    except Exception as exc:
        return False, f"verification error: {exc}"


def png_dimensions(path: Path) -> tuple[int, int] | None:
    try:
        data = path.read_bytes()
        if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
            return struct.unpack(">II", data[16:24])
    except OSError:
        pass
    return None


def check(task: dict, answer: str = "") -> tuple[bool, str, dict]:
    checker = task["checker"]
    folder = task.get("folder", "")
    details: dict = {}
    if not task.get("available", True):
        return False, task.get("skip_reason", "required application is unavailable"), {"skipped": True}
    if checker == "shell_grade":
        return shell_grade_check(task)
    if checker == "invoice_demo":
        return invoice_check_task(task, answer)
    if checker == "planner_mac":
        return pm_check_task(task, answer)
    if checker == "invoice_portal":
        return portal_check_task(task, answer)
    expanded = check_expanded(task)
    if expanded is not None:
        return expanded
    if checker == "finder_renamed":
        old = scratch(task, folder, task["original"])
        new = scratch(task, folder, task["renamed"])
        details.update(old_exists=old.exists(), new_exists=new.exists(), folder_entries=sorted(p.name for p in old.parent.iterdir())[:20])
        ok = new.is_file() and not old.exists() and new.read_text(encoding="utf-8", errors="ignore") == task["seed_text"]
        return ok, "renamed file has the seeded content" if ok else "expected renamed file with original content", details
    if checker == "rtf_contains":
        path = scratch(task, folder, task["filename"])
        text = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
        details.update(file_exists=path.exists(), file_bytes=path.stat().st_size if path.exists() else 0)
        ok = text.startswith("{\\rtf") and task["text"] in text
        return ok, "RTF contains the exact sentence" if ok else "RTF file or exact sentence missing", details
    if checker == "calculator_display":
        page = axdump("Calculator")
        texts = [str(e.get("text", "")).replace("\u200e", "").strip() for e in page.get("elements", []) if e.get("role") == "text"]
        display = calculator_display_text(page)
        details["display_candidates"] = texts[:3]
        ok = display == task["result"]
        return ok, f"calculator display is {display or 'unreadable'}", details
    if checker == "notes_contains":
        text = note_plaintext(task["note"])
        details["note_text_len"] = len(text)
        ok = task["seed"].splitlines()[0] in text and text.endswith(task["appended"]) and text.count(task["appended"]) == 1
        return ok, "seeded note ends with the appended line" if ok else "appended line is missing or is not at the end", details
    if checker == "reminder_dated":
        proc = reminders_osascript(f'''
tell application "Reminders"
 if not (exists list {quote_script(task["list"])}) then return "missing-list"
 tell list {quote_script(task["list"])}
  set matches to reminders whose name is {quote_script(task["reminder"])}
  if (count of matches) is 0 then return "missing-reminder"
  if (count of matches) is not 1 then return "duplicate-reminder"
  if due date of item 1 of matches is missing value then return "missing-date"
  set expectedDate to (current date) + (2 * days)
  set actualDue to due date of item 1 of matches
  if year of actualDue is not year of expectedDate then return "wrong-date"
  if month of actualDue is not month of expectedDate then return "wrong-date"
  if day of actualDue is not day of expectedDate then return "wrong-date"
  return "ok"
 end tell
end tell''', timeout=15)
        state = proc.stdout.strip()
        return state == "ok", f"reminder state: {state or proc.stderr.strip()}", details
    if checker == "calendar_event":
        proc = osascript(f'''
tell application "Calendar"
 if not (exists calendar {quote_script(task["calendar"])}) then return "missing-calendar"
 tell calendar {quote_script(task["calendar"])}
  set matches to events whose summary is {quote_script(task["event"])}
  if (count of matches) is 0 then return "missing-event"
  if (count of matches) is not 1 then return "duplicate-event"
  set expectedStart to (current date) + (1 * days)
  set hours of expectedStart to 15
  set minutes of expectedStart to 0
  set seconds of expectedStart to 0
  set actualStart to start date of item 1 of matches
  set actualEnd to end date of item 1 of matches
  if actualStart is not expectedStart then return "wrong-start"
  if actualEnd - actualStart is not 3600 then return "wrong-duration"
  return "ok"
 end tell
end tell''', timeout=15)
        state = proc.stdout.strip()
        return state == "ok", f"calendar event state: {state or proc.stderr.strip()}", details
    if checker == "finder_icon_view":
        proc = osascript('tell application "Finder" to return current view of front Finder window as text', timeout=6)
        state = proc.stdout.strip()
        ok = "icon" in state.casefold()
        return ok, f"front Finder window view is {state or 'unreadable'}", details
    if checker == "png_has_red":
        path = scratch(task, folder, task["filename"])
        count = png_red_pixels(path) if path.exists() else 0
        details["red_pixels"] = count
        ok = count >= 20
        return ok, f"red markup pixels: {count}", details
    if checker == "macos_version_answer":
        actual = run(["sw_vers", "-productVersion"], timeout=3, check=True).stdout.strip()
        supplied = answer.strip().strip('"')
        details["actual"] = actual
        ok = re.search(r"(?<!\d)" + re.escape(actual) + r"(?!\d)", supplied) is not None
        return ok, f"answer {supplied!r}, system reports {actual!r}", details
    if checker == "textedit_opened_answer":
        target = scratch(task, folder, task["filename"])
        paths = textedit_document_paths()
        supplied = answer.strip()
        details["document_paths"] = paths
        details["supplied_answer"] = supplied
        ok = supplied == task["first_line"] and str(target) in paths
        return ok, "the seeded text file is open and the first-line answer is exact" if ok else "seeded text file is not open or the first-line answer is wrong", details
    if checker == "rtf_nondefault_font":
        path = scratch(task, folder, task["filename"])
        text = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
        font_used, fonts = rtf_uses_nondefault_font(text)
        details["fonts"] = fonts
        ok = task["text"] in text and font_used
        return ok, f"font table: {', '.join(fonts) or 'unreadable'}", details
    if checker == "note_exact_text":
        text = note_plaintext(task["first_line"]).strip()
        ok = text == task["first_line"]
        return ok, "new note exactly matches first line" if ok else "exact note not found", details
    if checker == "png_exported":
        path = scratch(task, folder, task["filename"])
        pdf = path.with_suffix(".pdf")
        pdf_ok = pdf.is_file() and pdf.stat().st_size > 100 and pdf.read_bytes()[:5] == b"%PDF-"
        dims = png_dimensions(path) if path.exists() else None
        dark = png_dark_pixels(path) if path.exists() else 0
        details["dimensions"] = dims
        details["dark_pixels"] = dark
        details["intermediate_pdf"] = pdf_ok
        ok = pdf_ok and dims is not None and dims[0] > 20 and dims[1] > 20 and dark >= 5
        return ok, f"exported PDF present: {pdf_ok}; PNG dimensions: {dims}, visible-mark pixels: {dark}", details
    if checker == "music_playlist":
        proc = osascript(f'''
tell application "Music"
 if not (exists user playlist {quote_script(task["playlist"])}) then return "missing"
 if (count of tracks of user playlist {quote_script(task["playlist"])}) is 0 then return "ok"
 return "not-empty"
end tell''', timeout=15)
        state = proc.stdout.strip()
        return state == "ok", f"playlist state: {state or proc.stderr.strip()}", details
    if checker == "finder_moved":
        src = scratch(task, folder, task["filename"])
        dst = scratch(task, folder, task["subfolder"], task["filename"])
        ok = dst.is_file() and not src.exists() and dst.read_text(encoding="utf-8", errors="ignore") == task["seed_text"]
        return ok, "file is inside the subfolder with original content" if ok else "file was not moved as expected", details
    if checker == "rtf_italic":
        path = scratch(task, folder, task["filename"])
        text = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
        ok = task["text"] in text and rtf_has_italic_on(text)
        return ok, "RTF contains italic formatting" if ok else "italic RTF markup missing", details
    if checker == "csv_table":
        path = scratch(task, folder, task["filename"])
        text = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
        rows = [line.split(",") for line in text.splitlines() if line.strip()]
        ok = ["comet", "4"] in rows and ["asteroid", "7"] in rows and ["meteor", "2"] in rows
        return ok, "CSV contains the invented table" if ok else "CSV table missing", details
    if checker == "electron_command_palette":
        markers, ax_error = vscode_keyboard_shortcuts_markers_after_open()
        details["markers"] = markers
        if ax_error:
            details["ax_error"] = ax_error
        ok = any(markers.values())
        return ok, "Keyboard Shortcuts UI is open" if ok else "Keyboard Shortcuts UI is not open", details
    if checker == "vscode_setting":
        paths = [
            scratch(task, folder, "user-data", "User", "settings.json"),
            scratch(task, folder, "workspace", ".vscode", "settings.json"),
        ]
        sizes = vscode_editor_font_sizes_after_write(paths, expected=18)
        details["editor_font_sizes"] = sizes
        ok = 18 in sizes.values()
        return ok, "editor.fontSize is 18 in the scratch profile" if ok else "editor.fontSize is not 18 in the scratch profile", details
    return False, f"checker {checker} has no implementation", details



# --- Generic shell_grade checker (macOSWorld port, demo/macapps/macosworld.json) -----------------------------
#
# A shell_grade task carries macOSWorld's own full-score grading command (grade_shell) and our replacement for
# macOSWorld's snapshot restore: prepare_ops (robust Python helpers), prepare_shell (zsh), seed_files and open.
# Grading follows macOSWorld's evaluator: the command runs in the user's zsh, must exit 0, and passes when its
# combined output contains "true" (case-insensitive).

MW_SHELL = "/bin/zsh"


def mw_shell(command: str, timeout: float = 30.0) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("HOME", str(HOME))
    return subprocess.run([MW_SHELL, "-c", command], capture_output=True, text=True, timeout=timeout, env=env, check=False)


def mw_home_path(rel: str) -> Path:
    path = (HOME / rel).resolve()
    if HOME.resolve() not in path.parents:
        raise ValueError(f"seed path escapes the home directory: {rel}")
    return path


def mw_defaults_argv(entry: dict, verb: str) -> list[str]:
    argv = ["defaults"]
    if entry.get("current_host"):
        argv.append("-currentHost")
    return argv + [verb, entry["domain"], entry["key"]]


def running_in_bench_vm() -> bool:
    """True only for the copy deployed into the VM (~/bench-macapps); never touch a developer machine's settings."""
    return Path(__file__).resolve().parent.name == "bench-macapps"


def restore_mw_baseline() -> list[str]:
    """Put every setting the macOSWorld port touches back to the VM's recorded value; return what changed."""
    if not running_in_bench_vm():
        return []
    changed: list[str] = []
    restarts: set[str] = set()
    for entry in load_mw().get("baseline", []):
        if "volume" in entry:
            proc = run(["osascript", "-e", "get volume settings"], timeout=5)
            want = f"output volume:{int(entry['volume'])},"
            muted = "output muted:true" in proc.stdout
            if want not in proc.stdout or muted != bool(entry.get("muted", False)):
                suffix = " with output muted" if entry.get("muted") else " without output muted"
                run(["osascript", "-e", f"set volume output volume {int(entry['volume'])}{suffix}"], timeout=5)
                changed.append("volume")
            continue
        proc = run(mw_defaults_argv(entry, "read"), timeout=4)
        current = proc.stdout.strip() if proc.returncode == 0 else None
        desired = None if entry.get("absent") else str(entry["value"])
        if current == desired:
            continue
        if desired is None:
            run(mw_defaults_argv(entry, "delete"), timeout=4)
        else:
            run(mw_defaults_argv(entry, "write") + [entry.get("type", "-string"), desired], timeout=4, check=True)
        changed.append(f"{entry['domain']} {entry['key']}")
        if entry.get("restart"):
            restarts.add(str(entry["restart"]))
    for process in sorted(restarts):
        subprocess.run(["killall", process], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if restarts:
        time.sleep(1.0)
    return changed


def mw_cleanup() -> None:
    """End-of-run cleanup for the macOSWorld suite: close its apps, drop its leftovers, restore the baseline."""
    if not running_in_bench_vm():
        raise RuntimeError("cleanup runs only inside the benchmark VM (~/bench-macapps)")
    quit_benchmark_apps()
    for op in load_mw().get("cleanup_ops", []):
        mw_run_op(op)
    for command in load_mw().get("cleanup_shell", []):
        mw_shell(command)
    reset_light_appearance()
    restore_mw_baseline()


def mw_write_docx(path: Path, text: str) -> None:
    paragraphs = "".join(f"<w:p><w:r><w:t>{html.escape(line)}</w:t></w:r></w:p>" for line in text.splitlines() or [""])
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + paragraphs + "</w:body></w:document>",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in files.items():
            archive.writestr(name, body)


def mw_seed_png(path: Path, width: int, height: int, color: list[int] | None = None) -> None:
    base = tuple(color or (90, 140, 200))
    def pixel(x: int, y: int) -> tuple[int, int, int]:
        # A deterministic gradient keeps sizes (and therefore file sizes) distinct per image.
        return ((base[0] + x) % 256, (base[1] + y) % 256, (base[2] + x * y) % 256)
    write_png_pixels(path, width, height, pixel)


def mw_seed_file(spec: dict) -> None:
    path = mw_home_path(spec["path"])
    kind = spec.get("kind", "text")
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "dir":
        path.mkdir(parents=True, exist_ok=True)
    elif kind == "text":
        path.write_text(spec.get("text", ""), encoding="utf-8")
    elif kind == "png":
        width, height = spec.get("size", [320, 240])
        mw_seed_png(path, int(width), int(height), spec.get("color"))
    elif kind == "jpg":
        width, height = spec.get("size", [320, 240])
        tmp = path.with_name(path.name + ".seed.png")
        mw_seed_png(tmp, int(width), int(height), spec.get("color"))
        run(["/usr/bin/sips", "-s", "format", "jpeg", str(tmp), "--out", str(path)], timeout=15, check=True)
        tmp.unlink(missing_ok=True)
    elif kind == "zip":
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, body in spec.get("members", {}).items():
                archive.writestr(name, body)
    elif kind == "docx":
        mw_write_docx(path, spec.get("text", ""))
    else:
        raise ValueError(f"unknown seed kind {kind!r}")


def mw_run_op(op: dict) -> None:
    kind = op["op"]
    if kind == "reminder_delete":
        reminder_delete_everywhere(op["name"])
    elif kind == "reminder_create_default":
        reminders_osascript(
            'tell application "Reminders" to tell default list to make new reminder with properties {name:'
            + quote_script(op["name"]) + "}", timeout=10, check=True)
    elif kind == "reminder_list_delete":
        reminder_reset(op["name"])
    elif kind == "notes_delete_containing":
        notes_delete_containing(op["text"])
        note_delete_recently_deleted(op["text"])
    elif kind == "quit":
        quit_app(op["app"])
    elif kind == "sleep":
        time.sleep(float(op.get("seconds", 0.5)))
    else:
        raise ValueError(f"unknown prepare op {kind!r}")


def shell_grade_prepare(task: dict) -> None:
    for app in task.get("quit_apps", []):
        quit_app(app)
    for op in task.get("prepare_ops", []):
        mw_run_op(op)
    for command in task.get("prepare_shell", []):
        proc = mw_shell(command)
        if proc.returncode:
            raise RuntimeError(f"prepare_shell failed ({proc.returncode}): {command}: {(proc.stderr or proc.stdout).strip()[:300]}")
    for spec in task.get("seed_files", []):
        mw_seed_file(spec)
    target = task.get("open", {})
    if target.get("path"):
        open_path(mw_home_path(target["path"]), float(target.get("wait", 1.2)))
    elif target.get("app"):
        open_app(target["app"], float(target.get("wait", 1.2)))


def shell_grade_run(task: dict) -> tuple[bool, str, dict]:
    command = task["grade_shell"]
    try:
        proc = mw_shell(command, timeout=float(task.get("grade_timeout", 20)))
    except subprocess.TimeoutExpired:
        return False, "grading command timed out", {"grade_returncode": None}
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    passed = proc.returncode == 0 and "true" in output.lower()
    details = {"grade_returncode": proc.returncode, "grade_output": output[-400:]}
    return passed, f"grading command output: {output[-160:] or '(empty)'}", details


def shell_grade_verify_clean(task: dict) -> tuple[bool, str]:
    passed, message, _details = shell_grade_run(task)
    if passed:
        return False, "seed state already satisfies the grading command: " + message
    for command in task.get("clean_shell", []):
        proc = mw_shell(command)
        if proc.returncode or "true" not in (proc.stdout or "").lower():
            return False, f"seed state check failed: {command}"
    return True, "clean"


def shell_grade_check(task: dict) -> tuple[bool, str, dict]:
    delay = min(float(task.get("grade_delay_seconds", 0)), 3.0)
    if delay > 0:
        time.sleep(delay)
    return shell_grade_run(task)

# --- First-demo invoice scenario (demo/macapps/invoice_demo.json, checker in demo/invoice) ---------------------
#
# The seeder and checker are deployed next to this file as the ``invoice`` package. Only the copy deployed into
# the VM may seed the real ~/Downloads; the private manifest lives outside it, under ~/bench-private.

def invoice_modules():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        from invoice import check as inv_check, seed as inv_seed  # deployed layout (bench-macapps/invoice)
    except ImportError:
        from demo.invoice import check as inv_check, seed as inv_seed  # repository layout
    return inv_seed, inv_check


def invoice_paths() -> tuple[Path, Path]:
    data = load_inv()
    return HOME / data.get("downloads", "Downloads"), HOME / data.get("manifest", "bench-private/invoice-demo/manifest.json")


def invoice_prepare(task: dict) -> None:
    if not running_in_bench_vm():
        raise RuntimeError("the invoice demo seeds ~/Downloads and runs only inside the benchmark VM (~/bench-macapps)")
    inv_seed, _ = invoice_modules()
    downloads, manifest = invoice_paths()
    inv_seed.seed(downloads, manifest, int(task.get("seed", 4127)), str(task.get("variant", "unique")))
    open_path(downloads, 1.2)
    if task.get("focus_app"):
        open_app(str(task["focus_app"]), 1.0)


def invoice_verify_clean(task: dict) -> tuple[bool, str]:
    _, inv_check = invoice_modules()
    downloads, manifest_path = invoice_paths()
    manifest = inv_check.load_manifest(manifest_path)
    if manifest.get("variant") != task.get("variant") or int(manifest.get("seed", -1)) != int(task.get("seed", 4127)):
        return False, "manifest does not match this task's variant/seed"
    reasons = inv_check.diagnose(manifest, inv_check.snapshot(downloads))
    return (not reasons), ("clean" if not reasons else "seed state differs: " + ", ".join(reasons))


def invoice_check_task(task: dict, answer: str = "") -> tuple[bool, str, dict]:
    _, inv_check = invoice_modules()
    downloads, manifest_path = invoice_paths()
    out = inv_check.check(downloads, inv_check.load_manifest(manifest_path), task["expect"], task.get("target", ""), answer)
    return bool(out["passed"]), out["message"], out["details"]


def invoice_cleanup() -> None:
    downloads, manifest = invoice_paths()
    if manifest.exists():
        inv_seed, _ = invoice_modules()
        inv_seed.clear(downloads, manifest)
        manifest.unlink(missing_ok=True)


# --- Planner Mac dev sessions (demo/macapps/planner_mac.json, seeder/checker in demo/planmac) ----------------------
#
# Each session seeds its own folder under ~/bench-scratch/planner-mac; the manifest with the expected answers lives
# under ~/bench-private, outside anything the agent is pointed at.

def pm_module():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        from planmac import scenarios  # deployed layout (bench-macapps/planmac)
    except ImportError:
        from demo.planmac import scenarios  # repository layout
    return scenarios


def pm_manifest_path() -> Path:
    return HOME / load_pm().get("manifest", "bench-private/planner-mac/manifest.json")


def pm_prepare(task: dict) -> None:
    if not running_in_bench_vm():
        raise RuntimeError("the planner Mac sessions seed ~/bench-scratch and run only inside the benchmark VM")
    sc = pm_module()
    manifest = sc.seed(HOME, task["id"], pm_manifest_path())
    folder = Path(manifest["folder"])
    open_path(folder, 1.2)
    # Two windows with the folder's title make the server refuse OCR of the Finder window ("multiple windows titled
    # 'Expenses' are open"); keep exactly one (seen when consecutive sessions use the same folder name).
    try:
        osascript(f'tell application "Finder"\n'
                  f'  repeat while (count of (every Finder window whose name is {quote_script(folder.name)})) > 1\n'
                  f'    close (last Finder window whose name is {quote_script(folder.name)})\n'
                  f'  end repeat\n'
                  f'  activate\n'
                  f'end tell', timeout=8)
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        pass


def pm_verify_clean(task: dict) -> tuple[bool, str]:
    sc = pm_module()
    manifest = sc.load_manifest(pm_manifest_path())
    if manifest.get("session") != task["id"]:
        return False, "manifest does not match this session"
    reasons = sc.verify_clean(manifest)
    return (not reasons), ("clean" if not reasons else "seed state differs: " + ", ".join(reasons))


def pm_check_task(task: dict, answer: str = "") -> tuple[bool, str, dict]:
    sc = pm_module()
    manifest = sc.load_manifest(pm_manifest_path())
    if manifest.get("session") != task["id"]:
        return False, "manifest does not match this session", {}
    out = sc.check(manifest, task["expect"], task.get("target", ""), answer)
    return bool(out["passed"]), out["message"], out["details"]


def pm_cleanup() -> None:
    sc = pm_module()
    sc.clear(HOME)
    pm_manifest_path().unlink(missing_ok=True)


# --- Multi-turn sessions (invoice_demo.json "sessions" and "browser_tasks") -----------------------------------------
#
# A session is prepared once and checked after every turn; each turn names its own expect/target. Browser sessions
# serve the billing portal inside the VM (127.0.0.1) with a request log, and give TextEdit an empty plain-text note.

PORTAL_DIR = HOME / "bench-private" / "invoice-portal"
PORTAL_NOTE = HOME / "bench-scratch" / "invoice-demo" / "portal-note.txt"
PORTAL_PORT = 8765


def session_spec(session_id: str) -> dict:
    for session in load_pm().get("sessions", []):
        if session["id"] == session_id:
            return session
    data = load_inv()
    for session in list(data.get("sessions", [])) + list(data.get("browser_sessions", [])):
        if session["id"] == session_id:
            return session
    for task in data.get("tasks", []):
        if task["id"] == session_id and task.get("session_hooks"):
            return task_as_session(task)
    raise KeyError(f"unknown session {session_id!r}")


def task_as_session(task: dict) -> dict:
    """A single-goal task whose timing hooks need the session runner (inv-rename-stop) as a one-turn session."""
    return {"id": task["id"], "variant": task.get("variant", "unique"), "seed": task.get("seed", 4127),
            "app": task.get("app", "Finder"), "location": task.get("location", ""), "single_task": True,
            "turns": [{"say": task["goal"], "expect": task.get("expect", ""), "target": task.get("target", ""),
                       "hooks": list(task.get("session_hooks") or [])}]}


def session_task(session: dict, turn: int | None = None) -> dict:
    """The task-shaped dict prepare/verify/check understand, for a session (and one of its turns)."""
    portal = session.get("checker") == "invoice_portal"
    checker = session.get("checker") if session.get("checker") in ("invoice_portal", "planner_mac") else "invoice_demo"
    task = {"id": session["id"], "app": session.get("app", "Finder"), "apps": list(session.get("apps", [])),
            "checker": checker, "variant": session.get("variant", "unique"),
            "seed": int(session.get("seed", 4127)), "available": True}
    if session.get("focus_app"):
        task["focus_app"] = session["focus_app"]
    if turn is not None:
        spec = session["turns"][turn]
        task.update(expect=spec.get("expect", ""), target=spec.get("target", ""))
    return task


def portal_paths() -> tuple[Path, Path]:
    return PORTAL_DIR / "requests.jsonl", PORTAL_DIR / "portal.json"


def portal_stop() -> None:
    pid_file = PORTAL_DIR / "server.pid"
    if pid_file.exists():
        try:
            os.kill(int(pid_file.read_text().strip()), signal.SIGTERM)
        except (OSError, ValueError):
            pass
        pid_file.unlink(missing_ok=True)
    run(["/usr/bin/pkill", "-f", "invoice.portal serve"], timeout=5)


def portal_prepare(task: dict) -> None:
    if not running_in_bench_vm():
        raise RuntimeError("the portal session runs only inside the benchmark VM (~/bench-macapps)")
    portal_stop()
    PORTAL_DIR.mkdir(parents=True, exist_ok=True)
    log, manifest = portal_paths()
    log.unlink(missing_ok=True)
    PORTAL_NOTE.parent.mkdir(parents=True, exist_ok=True)
    PORTAL_NOTE.write_text("", encoding="utf-8")
    argv = [sys.executable, "-m", "invoice.portal", "serve", "--seed", str(task.get("seed", 4127)), "--port", str(PORTAL_PORT),
            "--log", str(log), "--manifest", str(manifest), "--note", str(PORTAL_NOTE)]
    with open(PORTAL_DIR / "server.out", "w") as out:
        proc = subprocess.Popen(argv, cwd=str(Path(__file__).resolve().parent), stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True)
    (PORTAL_DIR / "server.pid").write_text(str(proc.pid))
    for _ in range(50):
        if manifest.exists() and (PORTAL_DIR / "server.out").read_text().strip():
            break
        time.sleep(0.1)
    log.write_text("", encoding="utf-8")  # nothing served before the agent starts
    run(["/usr/bin/open", "-a", "TextEdit", str(PORTAL_NOTE)], timeout=8, check=True)
    time.sleep(1.2)


def portal_verify_clean(task: dict) -> tuple[bool, str]:
    log, manifest = portal_paths()
    if not manifest.exists():
        return False, "portal manifest missing"
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORTAL_PORT}/billing/", timeout=5) as response:
            if response.status != 200:
                return False, f"portal answered {response.status}"
    except OSError as exc:
        return False, f"portal not reachable: {exc}"
    log.write_text("", encoding="utf-8")  # the readiness probe is not evidence
    if PORTAL_NOTE.read_text(encoding="utf-8", errors="replace").strip():
        return False, "note is not empty"
    return True, "clean"


def portal_check_task(task: dict, answer: str = "") -> tuple[bool, str, dict]:
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        from invoice import portal as inv_portal  # deployed layout
    except ImportError:
        from demo.invoice import portal as inv_portal
    log, manifest_path = portal_paths()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expect = task.get("expect", "note")
    if expect == "portal_answer":
        # an intermediate turn: the answer must carry the November hosting invoice's number and its total with tax
        expected = manifest["expected"]
        text = answer if isinstance(answer, str) else json.dumps(answer)
        reasons = []
        if expected["number"] not in text:
            reasons.append("invoice_number_missing")
        if not inv_portal.amount_present(text, expected["total"]):
            reasons.append("subtotal_reported" if inv_portal.amount_present(text, expected["subtotal"]) else "total_missing")
        served = inv_portal.read_log(log)
        if not any(row.get("path") == expected["detail_path"] for row in served):
            reasons.append("page_not_served:" + expected["detail_path"])
        ok = not reasons
        return ok, "passed" if ok else "failed: " + ", ".join(reasons), {"reasons": reasons, "served": sorted({r.get("path", "") for r in served})}
    out = inv_portal.check_note(PORTAL_NOTE, log, manifest, answer)
    return bool(out["passed"]), out["message"], out["details"]


def emit(ok: bool, message: str, **extra) -> int:
    print(json.dumps({"ok": ok, "message": message, **extra}, ensure_ascii=False))
    return 0 if ok else 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("prepare", "verify", "check", "reset", "cleanup", "prepare-session",
                                              "check-turn", "activate"))
    parser.add_argument("task_id", nargs="?", default="")
    parser.add_argument("--answer", default="")
    parser.add_argument("--turn", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        if args.operation == "activate":
            if not running_in_bench_vm():
                return emit(False, "activate runs only inside the benchmark VM")
            open_app(args.task_id, 0.5)
            return emit(True, f"{args.task_id} activated")
        if args.operation == "prepare-session":
            session = session_spec(args.task_id)
            task = session_task(session)
            prepare(task)
            ok, message = verify_clean(task)
            return emit(ok, message, prepared=ok)
        if args.operation == "check-turn":
            session = session_spec(args.task_id)
            ok, message, details = check(session_task(session, args.turn), args.answer)
            print(json.dumps({"ok": ok, "passed": ok, "message": message, "details": details}, ensure_ascii=False))
            return 0
        if args.operation == "cleanup":
            mw_cleanup()
            invoice_cleanup()
            pm_cleanup()
            portal_stop()
            return emit(True, "macOSWorld leftovers removed, invoice demo seed cleared and VM settings baseline restored")
        if not args.task_id:
            return emit(False, f"{args.operation} needs a task id")
        task = task_spec(args.task_id)
        if args.operation == "prepare":
            if not task.get("available", True):
                return emit(False, task.get("skip_reason", "required application is unavailable"), skipped=True)
            prepare(task)
            ok, message = verify_clean(task)
            return emit(ok, message, prepared=ok)
        if args.operation == "verify":
            ok, message = verify_clean(task)
            return emit(ok, message)
        if args.operation == "reset":
            prepare(task)
            ok, message = verify_clean(task)
            return emit(ok, message, reset=ok)
        ok, message, details = check(task, args.answer)
        print(json.dumps({"ok": ok, "passed": ok, "message": message, "details": details}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "message": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
