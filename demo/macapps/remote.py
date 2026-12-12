"""VM-side task preparation and final-state checkers for the macOS app benchmark.

This file is copied to the benchmark VM by the host harness. It uses only invented data inside the
scratch tree, plus the scripting interfaces of the disposable VM's built-in applications.
"""
from __future__ import annotations

import argparse
import html
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import time
import zlib

HOME = Path.home()
TASKS_PATH = Path(__file__).with_name("tasks.json")
AXDUMP = HOME / "tg/grounder/extract/macos/.build/release/axdump"


def load() -> dict:
    return json.loads(TASKS_PATH.read_text(encoding="utf-8"))


def task_spec(task_id: str) -> dict:
    for task in load()["tasks"]:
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


def app_running(app: str) -> bool:
    return subprocess.run(["pgrep", "-x", app], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode == 0


def quit_app(app: str) -> None:
    if app == "Finder":
        try:
            osascript('tell application "Finder" to close every window', timeout=3)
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
    if app_running(app):
        subprocess.run(["pkill", "-x", app], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def quit_benchmark_apps() -> None:
    """Close every app used by any task so one attempt cannot inherit another attempt's windows."""
    apps = set()
    for task in load()["tasks"]:
        if task.get("available", True):
            apps.add(str(task.get("app", "")))
            apps.update(str(name) for name in task.get("apps", []))
    for app in sorted(apps):
        if app:
            quit_app(app)


def open_app(app: str, wait: float = 0.8) -> None:
    run(["/usr/bin/open", "-a", app], timeout=5, check=True)
    try:
        osascript(f'tell application {quote_script(app)} to reopen', timeout=4)
    except subprocess.TimeoutExpired:
        pass
    time.sleep(wait)


def open_path(path: Path, wait: float = 0.8) -> None:
    run(["/usr/bin/open", str(path)], timeout=5, check=True)
    time.sleep(wait)


def fresh_dir(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True, exist_ok=True)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def rtf_document(text: str, font: str = "Helvetica") -> str:
    escaped = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\line\n")
    return "{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0\\fswiss " + font + ";}}\n\\f0\\fs24 " + escaped + "\n}"


def write_png(path: Path, width: int = 640, height: int = 420) -> None:
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            shade = 238 if (x // 40 + y // 40) % 2 else 248
            row.extend((shade, shade, shade))
        rows.append(bytes(row))
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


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
end tell''', timeout=8)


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


def note_plaintext(name: str) -> str:
    proc = osascript(f'''
tell application "Notes"
 tell folder "Notes"
  if exists note {quote_script(name)} then
   return plaintext of note {quote_script(name)}
  end if
 end tell
 return ""
end tell''', timeout=8)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def reminder_reset(list_name: str) -> None:
    osascript(f'''
tell application "Reminders"
 repeat 10 times
  if not (exists list {quote_script(list_name)}) then exit repeat
  delete list {quote_script(list_name)}
 end repeat
 if exists list {quote_script(list_name)} then error "benchmark reminders list could not be deleted"
end tell''', timeout=8)


def reminder_create_list(list_name: str) -> None:
    osascript(f'tell application "Reminders" to make new list with properties {{name:{quote_script(list_name)}}}', timeout=8, check=True)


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
end tell''', timeout=10)


def calendar_ensure(calendar_name: str) -> None:
    osascript(f'''
tell application "Calendar"
 if not (exists calendar {quote_script(calendar_name)}) then make new calendar with properties {{name:{quote_script(calendar_name)}}}
end tell''', timeout=8, check=True)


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


def reminder_count(list_name: str) -> int:
    proc = osascript(f'''
tell application "Reminders"
 if not (exists list {quote_script(list_name)}) then return -1
 tell list {quote_script(list_name)} to return count of reminders
end tell''', timeout=8)
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return -1


def calendar_event_count(calendar_name: str) -> int:
    proc = osascript(f'''
tell application "Calendar"
 if not (exists calendar {quote_script(calendar_name)}) then return -1
 tell calendar {quote_script(calendar_name)} to return count of events
end tell''', timeout=8)
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return -1


def music_playlist_exists(name: str) -> bool:
    proc = osascript(f'''
tell application "Music"
 return exists user playlist {quote_script(name)}
end tell''', timeout=8)
    return proc.stdout.strip() == "true"


def axdump(app: str) -> dict:
    proc = subprocess.run([str(AXDUMP), "--app", app, "--timeout", "5"], text=True, capture_output=True, timeout=8, check=False)
    if proc.returncode or not proc.stdout.strip():
        raise RuntimeError((proc.stderr or f"axdump exited {proc.returncode}").strip())
    return json.loads(proc.stdout)



def calculator_clear_display() -> None:
    """Reset Calculator's persisted display through the GUI key equivalent for All Clear."""
    subprocess.run([str(AXDUMP), "--app", "Calculator", "--act", "key", "--text", "escape"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6, check=False)
    time.sleep(0.2)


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
    return re.search(r"\\i(?:\s|[1-9])", text) is not None


def prepare(task: dict) -> None:
    checker = task["checker"]
    folder = task.get("folder", "")
    quit_benchmark_apps()
    if folder:
        fresh_dir(scratch(task, folder))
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
    elif checker == "reminder_dated":
        reminder_reset(task["list"])
        reminder_create_list(task["list"])
        open_app("Reminders", 1.2)
    elif checker == "calendar_event":
        calendar_ensure(task["calendar"])
        calendar_delete_events(task["calendar"])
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
        open_path(scratch(task, folder, task["filename"]), 1.2)
    elif checker == "png_exported":
        fresh_dir(scratch(task, folder))
        open_app("Freeform", 1.5)
    elif checker == "music_playlist":
        music_delete_playlist(task["playlist"])
        open_music()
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
    if not app or app in {"Electron app", "Visual Studio Code"}:
        return True, "not checked"
    for name in apps:
        try:
            axdump(name)
        except Exception as exc:
            return False, f"{name} is not accessible in the GUI session: {exc}"
    return True, "accessible"


def verify_clean(task: dict) -> tuple[bool, str]:
    checker = task["checker"]
    folder = task.get("folder", "")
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
            ok = not scratch(task, folder, task["filename"]).exists()
        elif checker == "music_playlist":
            ok = not music_playlist_exists(task["playlist"])
        elif checker == "finder_moved":
            ok = scratch(task, folder, task["filename"]).is_file() and not scratch(task, folder, task["subfolder"], task["filename"]).exists()
        elif checker == "csv_table":
            ok = not scratch(task, folder, task["filename"]).exists()
        elif checker == "electron_command_palette":
            ok = True
        elif checker == "vscode_setting":
            path = scratch(task, folder, "user-data", "User", "settings.json")
            if not path.exists():
                ok = True
            else:
                try:
                    ok = json.loads(path.read_text(encoding="utf-8")).get("editor.fontSize") != 18
                except json.JSONDecodeError:
                    ok = True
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
        proc = osascript(f'''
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
end tell''', timeout=8)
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
end tell''', timeout=8)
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
        ok = supplied == actual
        return ok, f"answer {supplied!r}, system reports {actual!r}", details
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
        dims = png_dimensions(path) if path.exists() else None
        dark = png_dark_pixels(path) if path.exists() else 0
        details["dimensions"] = dims
        details["dark_pixels"] = dark
        ok = dims is not None and dims[0] > 20 and dims[1] > 20 and dark >= 5
        return ok, f"exported PNG dimensions: {dims}, visible-mark pixels: {dark}", details
    if checker == "music_playlist":
        proc = osascript(f'''
tell application "Music"
 if not (exists user playlist {quote_script(task["playlist"])}) then return "missing"
 if (count of tracks of user playlist {quote_script(task["playlist"])}) is 0 then return "ok"
 return "not-empty"
end tell''', timeout=8)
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
        try:
            page = axdump("Visual Studio Code")
        except Exception as exc:
            details["ax_error"] = str(exc)
            return False, "Visual Studio Code window is not inspectable", details
        title = str(page.get("title", ""))
        tab_labels = [
            str(element.get("text", ""))
            for element in page.get("elements", [])
            if "tab" in str(element.get("role", "")).casefold() or "tab" in str(element.get("context", "")).casefold()
        ]
        details["window_title"] = title
        details["tab_labels"] = tab_labels[:8]
        ok = "keyboard shortcuts" in title.casefold() or any("keyboard shortcuts" in label.casefold() for label in tab_labels)
        return ok, "Keyboard Shortcuts UI is the active editor" if ok else "Keyboard Shortcuts UI is not active", details
    if checker == "vscode_setting":
        path = scratch(task, folder, "user-data", "User", "settings.json")
        try:
            settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except json.JSONDecodeError:
            settings = {}
        size = settings.get("editor.fontSize")
        details["settings_exists"] = path.exists()
        details["editor_font_size"] = size
        ok = size == 18
        return ok, f"editor.fontSize is {size!r}" if ok else "editor.fontSize is not 18 in the scratch profile", details
    return False, f"checker {checker} has no implementation", details


def emit(ok: bool, message: str, **extra) -> int:
    print(json.dumps({"ok": ok, "message": message, **extra}, ensure_ascii=False))
    return 0 if ok else 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("prepare", "verify", "check", "reset"))
    parser.add_argument("task_id")
    parser.add_argument("--answer", default="")
    args = parser.parse_args(argv)
    try:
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
