"""VM-side deterministic preparation, verification and cleanup for the Windows app benchmark."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import zipfile
from typing import Any, Iterable

TASKS_FILE = Path(__file__).with_name("tasks.json")
SCRATCH = Path(r"C:\tg-scratch\winapps-state")
FIXTURE = Path(r"C:\tg\grounder\extract\windows\Fixtures\GrounderFixture\bin\Release\net8.0-windows\GrounderFixture.exe")
NOTEPAD_EXE = r"C:\Windows\System32\notepad.exe"
EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
REGEDIT_EXE = r"C:\Windows\regedit.exe"
TASKMGR_EXE = r"C:\Windows\System32\Taskmgr.exe"
MMC_EXE = r"C:\Windows\System32\mmc.exe"
SERVICES_MSC = r"C:\Windows\System32\services.msc"
TERMINAL_EXE = r"C:\Users\claudee\AppData\Local\Microsoft\WindowsApps\wt.exe"
NPP_EXE = r"C:\bench-tools\npp\notepad++.exe"
SEVENZIP_EXE = r"C:\bench-tools\7zip\7zFM.exe"
VSCODE_EXE = r"C:\bench-tools\vscode\Code.exe"
VLC_EXE = r"C:\bench-tools\vlc\vlc.exe"
LIBREOFFICE_EXE = r"C:\bench-tools\libreoffice\program\soffice.exe"


def load_tasks() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for path in (TASKS_FILE, TASKS_FILE.with_name("heldout_v2.json"), TASKS_FILE.with_name("heldout_v3.json"), TASKS_FILE.with_name("heldout_v4.json"), TASKS_FILE.with_name("heldout_v5.json"), TASKS_FILE.with_name("heldout_v6.json"), TASKS_FILE.with_name("heldout_v7.json"), TASKS_FILE.with_name("devset.json"), TASKS_FILE.with_name("planner_families.json")):
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for task in data["tasks"]:
            out[str(task["id"])] = task
    return out


def emit(ok: bool, message: str, **details: Any) -> dict[str, Any]:
    return {"ok": ok, "message": message, "passed": ok, "details": details}


def task_folder(task: dict[str, Any]) -> Path:
    return SCRATCH / str(task.get("folder", task["id"]))


def reset_folder(task: dict[str, Any]) -> Path:
    folder = task_folder(task)
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def seed_fillers(folder: Path, task: dict[str, Any]) -> None:
    """Seed a deterministic mixed large folder so list virtualization is exercised end to end."""
    spec = task.get("fillers")
    if not isinstance(spec, dict):
        return
    import random

    rng = random.Random(int(spec.get("seed", 11)))
    count = int(spec.get("count", 0))
    prefix = str(spec.get("prefix", "entry"))
    extensions = [str(ext) for ext in spec.get("extensions", [".txt"])]
    spread = bool(spec.get("mtime_spread"))
    base_time = 1735689600  # 2025-01-01T00:00:00Z, deterministic epoch for mtime spreading
    written: list[tuple[Path, int]] = []
    for index in range(count):
        ext = extensions[rng.randrange(len(extensions))]
        size = rng.randrange(40, 4000)
        body = (f"{prefix} {index:04d} payload\n" * (1 + size // 24))[:size]
        path = folder / f"{prefix}-{index:04d}{ext}"
        write_text(path, body)
        written.append((path, index))
    for spot in spec.get("spot", []) if isinstance(spec.get("spot"), list) else []:
        size = int(spot.get("size", 1000))
        path = folder / str(spot["name"])
        write_text(path, (f"{path.stem} payload\n" * (1 + size // 24))[:size])
        written.append((path, int(spot.get("mtime_index", count + 1))))
    if spread:
        for path, order in written:
            moment = base_time + order * 60
            os.utime(path, (moment, moment))


def run_hidden(command: list[str], timeout: float = 5.0) -> None:
    try:
        subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, check=False)
    except Exception:
        pass


def stop_processes(names: Iterable[str]) -> None:
    for name in names:
        run_hidden(["taskkill.exe", "/im", name, "/f"], 3)


def close_windows(title_re: str) -> None:
    try:
        from pywinauto import Desktop
        pattern = re.compile(title_re, re.I)
        for window in Desktop(backend="uia").windows():
            try:
                if pattern.search(window.window_text() or ""):
                    window.close()
            except Exception:
                pass
    except Exception:
        pass


def wait_window(title_re: str, timeout: float = 15.0):
    from pywinauto import Desktop
    pattern = re.compile(title_re, re.I)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for window in Desktop(backend="uia").windows():
            try:
                title = window.window_text() or ""
                if pattern.search(title) and window.is_visible():
                    return window
            except Exception:
                pass
        time.sleep(0.25)
    return None


def windows_matching(title_re: str) -> list[Any]:
    from pywinauto import Desktop
    pattern = re.compile(title_re, re.I)
    out = []
    for window in Desktop(backend="uia").windows():
        try:
            if pattern.search(window.window_text() or "") and window.is_visible():
                out.append(window)
        except Exception:
            pass
    return out


def focus_window_title(title_re: str) -> bool:
    window = wait_window(title_re, 3)
    if window is None:
        return False
    try:
        import win32gui

        handle = int(window.element_info.handle)
        if win32gui.IsIconic(handle):
            win32gui.ShowWindow(handle, 9)  # SW_RESTORE
        else:
            win32gui.ShowWindow(handle, 5)  # SW_SHOW
        win32gui.BringWindowToTop(handle)
        win32gui.SetForegroundWindow(handle)
    except Exception:
        pass
    for method in ("set_focus", "restore"):
        try:
            getattr(window, method)()
        except Exception:
            pass
    time.sleep(0.2)
    return True


def launch_executable(path: str, args: list[str] | None = None, cwd: str | None = None) -> int:
    proc = subprocess.Popen([path, *(args or [])], cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return int(proc.pid)


def launch_appshell(appid: str) -> None:
    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{appid}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def launch_uri(uri: str) -> None:
    subprocess.Popen(["explorer.exe", uri], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")


def cleanup_task(task: dict[str, Any]) -> dict[str, Any]:
    stop_processes(["GrounderFixture.exe", "notepad.exe", "notepad++.exe", "7zFM.exe", "7zG.exe", "Code.exe", "vlc.exe", "soffice.exe", "soffice.bin", "msedge.exe", "Calculator.exe", "SystemSettings.exe", "Time.exe", "WindowsTerminal.exe", "mspaint.exe", "Taskmgr.exe", "regedit.exe", "SearchHost.exe", "SearchApp.exe", "bench-worker.exe", "mmc.exe", "eventvwr.exe", "OpenWith.exe", "CalculatorApp.exe", "copilotapp.exe"])
    close_windows(r"^GrounderFixture$|Fixture Modal Sheet")
    close_windows(r"orbit-note\.txt|npp-orbit\.txt|discard-orbit\.txt")
    close_windows(r"^Calculator$|^Settings$|^Control Panel$|^Programs$|^Task Manager$|^Registry Editor$|^Search$|^ms-settings:$|^Event Viewer$|^Pick an app$|^Copilot$")
    # Explorer remains the Windows shell process, but folder windows are cheap to close and any
    # stray folder window is a wrong-window trap for every later explorer task.
    close_all_explorer_folder_windows()
    reap_stale_job_processes()
    reap_finished_scheduled_tasks()
    return emit(True, "cleanup requested")


def reap_finished_scheduled_tasks() -> None:
    """Unregister completed tg-winbench-* scheduled tasks.

    Every interactive job registers a scheduled task and nothing ever removed them: 2300+
    accumulated over the benchmark's lifetime, and a scheduler database that size degrades
    task launching exactly the way the dev-r11/r17 session deaths presented. Running tasks
    are left alone; only Ready-state tasks whose last run finished are removed."""
    if os.name != "nt":
        return
    ps = (
        "Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object { $_.TaskName -like 'tg-winbench-*' -and $_.State -ne 'Running' }"
        " | ForEach-Object { Unregister-ScheduledTask -TaskName $_.TaskName -Confirm:$false -ErrorAction SilentlyContinue }"
    )
    run_hidden(["powershell", "-NoProfile", "-Command", ps], timeout=60)


def reap_stale_job_processes(max_age_seconds: float = 900.0) -> None:
    """Kill pythonw/python processes running job_entry.py older than max_age_seconds.

    Interactive jobs are timeout-bounded (helpers < 90 s, servers one attempt); any job process
    older than 15 minutes is a zombie whose window-less pythonw instance still consumes session
    desktop heap and GDI handles. Accumulation of these across a long matrix run correlates with
    the interactive session silently refusing new processes (observed in dev-r11)."""
    if os.name != "nt":
        return
    ps = (
        "$procs = Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" -ErrorAction SilentlyContinue; "
        "foreach ($p in $procs) { "
        "  if ($p.CommandLine -match 'job_entry\\.py' -and $p.ProcessId -ne $PID) { "
        "    try { $created = [Management.ManagementDateTimeConverter]::ToDateTime($p.CreationDate); "
        f"      if ($created -lt (Get-Date).AddSeconds(-{int(max_age_seconds)})) {{ Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }} "
        "    } catch {} "
        "  } "
        "}"
    )
    run_hidden(["powershell", "-NoProfile", "-Command", ps], timeout=15)


def close_windows_by_class(class_name: str) -> None:
    """Close every visible top-level window of one Win32 class with WM_CLOSE; no-op off Windows."""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        buf = ctypes.create_unicode_buffer(256)

        def callback(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            user32.GetClassNameW(hwnd, buf, 256)
            if buf.value == class_name:
                user32.PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0)  # WM_CLOSE
            return True

        user32.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(callback), 0)
    except Exception:
        pass


def close_all_explorer_folder_windows() -> None:
    """Close every File Explorer folder window.

    Two channels because each misses windows the other catches: the shell COM object model quits
    cleanly, and a raw CabinetWClass enumeration catches folder windows whose shell registration
    is stale (a state observed polluting later attempts with ambiguous-surface errors)."""
    script = (
        "(New-Object -ComObject Shell.Application).Windows() "
        "| Where-Object { $_.Name -match 'Explorer' } "
        "| ForEach-Object { try { $_.Quit() } catch {} }"
    )
    run_hidden(["powershell", "-NoProfile", "-Command", script], timeout=10)
    close_windows_by_class("CabinetWClass")
    close_windows_by_class("ExploreWClass")


def prepare_file_task(task: dict[str, Any]) -> dict[str, Any]:
    folder = reset_folder(task)
    checker = task["checker"]
    seed_fillers(folder, task)
    for name, text in (task.get("extra_files") or {}).items():
        write_text(folder / str(name), str(text))
    if task.get("precreate_path"):
        (folder / str(task["precreate_path"])).mkdir(parents=True, exist_ok=True)
    if checker == "file_rename":
        write_text(folder / str(task["original"]), str(task.get("seed_text", "")))
    elif checker in {"file_exact", "file_unchanged"}:
        write_text(folder / str(task.get("seed_in", task["filename"])), str(task.get("seed", "")))
    elif checker == "dir_exists":
        write_text(folder / "seed-readme.txt", "Bench scratch folder for orbital inventory.\n")
    elif checker == "answer_exact":
        if not isinstance(task.get("fillers"), dict):
            for index in range(1, int(task.get("seed_count", 0)) + 1):
                write_text(folder / f"inventory-{index}.txt", f"Inventory card {index}\n")
            write_text(folder / "ignore.md", "not a text file\n")
    elif checker in {"files_present"}:
        for name in task.get("seed_files", []):
            write_text(folder / str(name), f"Seeded contents for {name}\n")
        if task.get("precreate_dir"):
            (folder / str(task["dirname"])).mkdir(parents=True, exist_ok=True)
    elif checker in {"zip_contains", "zip_extracted"}:
        if checker == "zip_contains":
            for name in task.get("files", []):
                write_text(folder / str(name), f"Sealed manifest for {name}\n")
        else:
            archive = folder / str(task["archive"])
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
                for name in task.get("files", []):
                    zf.writestr(str(name), f"Payload for {name}\n")
    return emit(True, "files prepared", folder=str(folder))


def remove_tree_or_file(path: Path) -> None:
    try:
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()
    except OSError:
        pass


def reset_notepad_session() -> None:
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages" / "Microsoft.WindowsNotepad_8wekyb3d8bbwe" / "LocalState"
    remove_tree_or_file(base / "TabState")
    remove_tree_or_file(base / "WindowState")


def reset_json_key(path: Path, key: str) -> None:
    if not path.is_file():
        return
    try:
        data = read_jsonc(path)
    except Exception:
        return

    changed = False

    def strip(value: Any) -> None:
        nonlocal changed
        if isinstance(value, dict):
            if key in value:
                del value[key]
                changed = True
            for child in value.values():
                strip(child)
        elif isinstance(value, list):
            for child in value:
                strip(child)

    strip(data)
    if changed:
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def reset_application_state(task: dict[str, Any]) -> None:
    checker = str(task.get("checker", ""))
    if checker in {"file_exact", "file_unchanged"}:
        if str(task.get("launch_app", "")) == "notepadpp":
            remove_tree_or_file(Path(NPP_EXE).with_name("session.xml"))
            remove_tree_or_file(Path(NPP_EXE).with_name("session.xml.inCaseOfCorruption.bak"))
        else:
            reset_notepad_session()
    elif checker == "vscode_setting":
        remove_tree_or_file(SCRATCH / "vscode-profile")
    elif checker == "terminal_setting":
        path = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages" / "Microsoft.WindowsTerminal_8wekyb3d8bbwe" / "LocalState" / "settings.json"
        reset_json_key(path, str(task.get("setting", "")))
    elif checker == "vlc_config":
        remove_tree_or_file(Path(os.environ.get("APPDATA", "")) / "vlc" / "vlcrc")
    elif checker == "clock_alarm":
        # Windows 11 Clock stores alarms in the packaged settings hive, not LocalState (which stays
        # empty). Deleting the hive files or resetting the package leaves the app shell empty for
        # minutes, so the same-named alarm is deleted through the UI after launch instead.
        pass
    elif checker == "uia_window_text" and str(task.get("launch_app", "")) == "taskmgr":
        run_hidden(["reg.exe", "delete", r"HKCU\Software\Microsoft\Windows\CurrentVersion\TaskManager", "/f"])
    elif checker in {"ods_contains", "odt_contains"}:
        # soffice.bin is force-killed between attempts, which leaves crash-recovery data behind; the
        # next launch then opens a Document Recovery dialog instead of the spreadsheet, and no arm
        # can reach the document. The VM is disposable, so the whole user profile is reset. Writer
        # (odt_contains) dies the same death and needs the same wipe.
        remove_tree_or_file(Path(os.environ.get("APPDATA", "")) / "LibreOffice")


def edge_bookmark_paths() -> list[Path]:
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Edge" / "User Data"
    candidates = [base / "Default" / "Bookmarks"]
    try:
        candidates.extend(path / "Bookmarks" for path in base.iterdir() if path.is_dir() and (path.name.startswith("Profile ") or path.name == "Guest Profile"))
    except OSError:
        pass
    existing = [path for path in candidates if path.is_file()]
    return existing or candidates[:1]


def reset_edge_favorite(task: dict[str, Any]) -> None:
    wanted = str(task.get("favorite", ""))

    def prune(node: Any) -> bool:
        if not isinstance(node, dict):
            return False
        if node.get("type") == "url" and node.get("name") == wanted:
            return True
        children = node.get("children")
        if isinstance(children, list):
            node["children"] = [child for child in children if not prune(child)]
        return False

    for path in edge_bookmark_paths():
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        roots = data.get("roots", {}) if isinstance(data, dict) else {}
        changed = False
        for root in roots.values():
            before = json.dumps(root, sort_keys=True)
            prune(root)
            changed = changed or json.dumps(root, sort_keys=True) != before
        if changed:
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def dirty_notepadpp_document(window: Any, text: str) -> bool:
    try:
        from grounder_tool.server.uia import _send_key_sequence, _type_keys_literal

        candidates = [control for control in descendants(window) if control_type(control) in {"Edit", "Document"}]
        target = candidates[0] if candidates else window
        try:
            target.set_focus()
        except Exception:
            pass
        _send_key_sequence(target, "^{END}")
        _send_key_sequence(target, _type_keys_literal(text))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            fresh = wait_window(r"Notepad\+\+", 0.5)
            if fresh is not None and "*" in (fresh.window_text() or ""):
                return True
            time.sleep(0.2)
    except Exception:
        pass
    return False


def reset_clock_alarm_rows(window: Any, alarm_name: str) -> None:
    """Best-effort deletion of existing same-named Clock alarm rows through the app's own UI.

    File and package resets do not work for Windows 11 Clock alarms, so a previous attempt's
    leftover alarm is removed the way a user would: open the row and press Delete in edit view.
    """
    if not alarm_name:
        return

    def invoke_or_click(control: Any) -> bool:
        try:
            control.iface_invoke.Invoke()
            return True
        except Exception:
            try:
                control.click_input()
                return True
            except Exception:
                return False

    for _attempt in range(4):
        row = None
        for control in descendants(window):
            try:
                if alarm_name.casefold() in control_name(control).casefold() and str(control_type(control)) == "DataItem":
                    row = control
                    break
            except Exception:
                continue
        if row is None:
            return
        if not invoke_or_click(row):
            return
        time.sleep(1.5)
        delete = None
        for control in descendants(window):
            try:
                if control_name(control) == "Delete" and str(control_type(control)) == "Button":
                    delete = control
                    break
            except Exception:
                continue
        if delete is None or not invoke_or_click(delete):
            return
        time.sleep(1.5)


def families_module():
    try:
        from demo.winapps import families  # host-side import (tests)
    except ImportError:  # inside the VM remote.py runs as a script next to families.py
        import families  # type: ignore[no-redef]
    return families


def prepare_family_task(task: dict[str, Any]) -> dict[str, Any]:
    """Seed a planner family task (demo/winapps/families.py) and open its windows in order; the last one is front."""
    families = families_module()
    # Notepad restores its last session's tabs whenever it starts, also when the agent opens a file from
    # Explorer: clear it for every family task, not only for those that launch Notepad themselves.
    reset_notepad_session()
    folder = reset_folder(task)
    families.seed(task, folder)
    launched = []
    for item in task.get("launch", []):
        app = str(item.get("app", ""))
        target = folder / str(item.get("path", "")) if item.get("path") else folder
        if app == "explorer":
            subprocess.Popen(["explorer.exe", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            window = wait_window(re.escape(target.name), 10)
        elif app == "notepad":
            launch_executable(NOTEPAD_EXE, [str(target)])
            window = wait_window(re.escape(target.name), 12)
        elif app == "notepadpp":
            if not Path(NPP_EXE).exists():
                return emit(False, "Notepad++ is not installed")
            launch_executable(NPP_EXE, ["-multiInst", "-nosession", str(target)])
            window = wait_window(re.escape(target.name) + r".*Notepad\+\+", 12)
        elif app == "7zip":
            if not Path(SEVENZIP_EXE).exists():
                return emit(False, "7-Zip is not installed")
            launch_executable(SEVENZIP_EXE, [str(target)])
            window = wait_window(r"7-Zip|" + re.escape(str(target)), 12)
        else:
            return emit(False, f"unknown launch app {app}")
        if window is None:
            return emit(False, f"{app} window did not appear for {target.name}")
        launched.append(app)
        time.sleep(0.5)
    last = (task.get("launch") or [{}])[-1]
    if last.get("path"):
        focus_window_title(re.escape(Path(str(last["path"])).name))
    elif launched:
        focus_window_title(re.escape(folder.name))
    return emit(True, "prepared", folder=str(folder), launched=launched)


def check_family_task(task: dict[str, Any], answer: str, turn: int | None = None) -> dict[str, Any]:
    families = families_module()
    ok, message, details = families.check(task, task_folder(task), answer, turn)
    return emit(ok, message, **details)


def prepare_task(task: dict[str, Any]) -> dict[str, Any]:
    cleanup_task(task)
    if str(task.get("checker")) == "family":
        return prepare_family_task(task)
    reset_application_state(task)
    checker = str(task["checker"])
    folder = None
    if checker in {"file_rename", "file_exact", "file_unchanged", "dir_exists", "answer_exact", "zip_contains", "zip_extracted", "answer_value", "files_present"}:
        prepared = prepare_file_task(task)
        folder = Path(prepared["details"]["folder"])
    elif checker in {"image_file", "odt_contains", "image_dimensions", "ods_contains"}:
        folder = reset_folder(task)
    elif checker in {"edge_favorite"}:
        folder = reset_folder(task)
        write_text(folder / "beacon.html", "<!doctype html><html><head><title>Bench Beacon</title></head><body><h1>Bench Beacon</h1><p>Local fixture page.</p></body></html>\n")
        reset_edge_favorite(task)

    app = str(task.get("launch_app", ""))
    try:
        if checker in {"file_rename", "dir_exists", "answer_exact", "answer_value", "files_present"} and str(task.get("launch_app", "explorer")) == "explorer":
            subprocess.Popen(["explorer.exe", str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            wait_window(re.escape(str(folder.name)), 8)
        elif checker == "answer_value" and str(task.get("launch_app", "")) == "fixture":
            stop_processes(["GrounderFixture.exe"])
            if not FIXTURE.exists():
                return emit(False, f"fixture missing: {FIXTURE}")
            launch_executable(str(FIXTURE))
            if wait_window(r"^GrounderFixture$", 20) is None:
                return emit(False, "GrounderFixture window did not appear")
        elif checker == "file_exact" or checker == "file_unchanged":
            target = folder / str(task["filename"])
            if app == "notepadpp":
                if not Path(NPP_EXE).exists():
                    return emit(False, "Notepad++ is not installed")
                launch_executable(NPP_EXE, [str(target)])
                window = wait_window(r"Notepad\+\+", 12)
                if task.get("pre_dirty") and (window is None or not dirty_notepadpp_document(window, str(task.get("typed_extra", "")))):
                    return emit(False, "Notepad++ seeded document did not become dirty")
            else:
                open_target = folder / str(task.get("open_in_notepad", task.get("seed_in", task["filename"])))
                launch_executable(NOTEPAD_EXE, [str(open_target)])
                wait_window(r"Notepad", 12)
        elif checker == "calculator_result":
            launch_appshell("Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")
            if wait_window(r"Calculator", 15) is None:
                return emit(False, "Calculator window did not appear")
        elif checker == "fixture_state":
            stop_processes(["GrounderFixture.exe"])
            if not FIXTURE.exists():
                return emit(False, f"fixture missing: {FIXTURE}")
            launch_executable(str(FIXTURE))
            if wait_window(r"^GrounderFixture$", 20) is None:
                return emit(False, "GrounderFixture window did not appear")
        elif checker == "zip_contains" or checker == "zip_extracted":
            if not Path(SEVENZIP_EXE).exists():
                return emit(False, "7-Zip is not installed")
            launch_executable(SEVENZIP_EXE, [str(folder)])
            wait_window(r"7-Zip", 12)
        elif checker == "edge_favorite":
            if not Path(EDGE_EXE).exists():
                return emit(False, "Edge is not installed")
            uri = (folder / "beacon.html").as_uri()
            launch_executable(EDGE_EXE, ["--no-first-run", "--disable-session-crashed-bubble", uri])
            if wait_window(r"Bench Beacon|Edge", 20) is None:
                return emit(False, "Edge window did not appear")
        elif checker in {"image_file", "image_dimensions"}:
            launch_appshell("Microsoft.Paint_8wekyb3d8bbwe!App")
            if wait_window(r"Paint", 20) is None:
                return emit(False, "Paint window did not appear")
        elif checker == "process_absent":
            worker = SCRATCH / "bench-worker.exe"
            stop_processes(["bench-worker.exe"])
            try:
                shutil.copy2(r"C:\Windows\System32\ping.exe", worker)
            except OSError:
                pass
            subprocess.Popen([str(worker), "-t", "127.0.0.1"], creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0)
            time.sleep(1.5)
            launch_executable(TASKMGR_EXE)
            if wait_window(r"Task Manager", 15) is None:
                return emit(False, "Task Manager window did not appear")
        elif checker == "registry_key_value":
            import winreg
            if task.get("absent"):
                # Deletion task: the value must exist for the agent to remove it.
                try:
                    key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, str(task["reg_path"]))
                    kind = winreg.REG_DWORD if isinstance(task.get("seed_value"), int) else winreg.REG_SZ
                    winreg.SetValueEx(key, str(task["value_name"]), 0, kind, task.get("seed_value", "seeded"))
                    winreg.CloseKey(key)
                except OSError:
                    pass
            else:
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, str(task["reg_path"]))
                except OSError:
                    pass
                # Failed attempts leave the vendor root behind with partial or wrong subkeys, and
                # agents that navigated the tree incorrectly create same-named keys directly under
                # HKCU; both confuse later attempts (an apparently pre-existing target tree). Clean
                # the whole vendor root in both places — winreg.DeleteKey cannot recurse, reg.exe can.
                parts = [seg for seg in str(task.get("reg_path", "")).split("\\") if seg]
                if len(parts) > 1 and parts[0].casefold() == "software":
                    vendor = parts[1]
                    run_hidden(["reg.exe", "delete", f"HKCU\\Software\\{vendor}", "/f"], timeout=8)
                    run_hidden(["reg.exe", "delete", f"HKCU\\{vendor}", "/f"], timeout=8)
            launch_executable(REGEDIT_EXE)
            if wait_window(r"Registry Editor", 15) is None:
                return emit(False, "Registry Editor window did not appear")
        elif checker == "eventviewer_answer":
            run_hidden(["eventcreate", "/l", "APPLICATION", "/t", "INFORMATION", "/id", str(task.get("event_id", 921)), "/so", str(task.get("event_source", "BenchOrbit")), "/d", str(task.get("event_message", "bench event"))], timeout=8)
            launch_executable(r"C:\Windows\System32\eventvwr.exe")
            if wait_window(r"Event Viewer", 20) is None:
                return emit(False, "Event Viewer window did not appear")
        elif checker == "ods_contains":
            if not Path(LIBREOFFICE_EXE).exists():
                return emit(False, "LibreOffice is not installed")
            launch_executable(LIBREOFFICE_EXE, ["--calc"])
            wait_window(r"LibreOffice Calc", 25)
        elif checker == "terminal_setting":
            launch_executable(TERMINAL_EXE)
            if wait_window(r"Terminal|PowerShell|cmd", 20) is None:
                return emit(False, "Windows Terminal did not appear")
        elif checker == "vscode_setting":
            if not Path(VSCODE_EXE).exists():
                return emit(False, "VS Code is not installed")
            launch_executable(VSCODE_EXE, ["--force-renderer-accessibility", "--disable-extensions", "--user-data-dir", str(SCRATCH / "vscode-profile")])
            if wait_window(r"Visual Studio Code", 25) is None:
                return emit(False, "VS Code window did not appear")
        elif checker == "vlc_config":
            if not Path(VLC_EXE).exists():
                return emit(False, "VLC is not installed")
            launch_executable(VLC_EXE)
            wait_window(r"VLC", 15)
        elif checker == "odt_contains":
            if not Path(LIBREOFFICE_EXE).exists():
                return emit(False, "LibreOffice is not installed")
            launch_executable(LIBREOFFICE_EXE, ["--writer"])
            wait_window(r"LibreOffice Writer", 25)
        elif checker == "clock_alarm":
            launch_appshell("Microsoft.WindowsAlarms_8wekyb3d8bbwe!App")
            clock_window = wait_window(r"Clock|Alarms", 20)
            if clock_window is None:
                return emit(False, "Clock window did not appear")
            reset_clock_alarm_rows(clock_window, str(task.get("alarm", "")))
        elif app == "settings-bluetooth":
            # The ms-settings: URI handler raises a file-system-error dialog in this VM; the AppsFolder
            # shell path opens the same Settings home page without it.
            launch_appshell(r"windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel")
            settings_window = wait_window(r"^Settings$", 15)
            if settings_window is None:
                return emit(False, "Settings window did not appear")
            # Settings restores its last size, which can be small enough to collapse the navigation
            # pane into a hamburger. Maximise for a deterministic starting layout.
            try:
                settings_window.maximize()
            except Exception:
                pass
            time.sleep(1)
        elif app == "control-programs":
            launch_executable(r"C:\Windows\System32\control.exe")
            if wait_window(r"Control Panel", 15) is None:
                return emit(False, "Control Panel window did not appear")
        elif app == "taskmgr":
            launch_executable(TASKMGR_EXE)
            if wait_window(r"Task Manager", 15) is None:
                return emit(False, "Task Manager window did not appear")
        elif app == "services":
            launch_executable(MMC_EXE, [SERVICES_MSC])
            if wait_window(r"Services", 20) is None:
                return emit(False, "Services window did not appear")
        elif checker == "service_status":
            service = str(task.get("service", "w32time"))
            # Deterministic start line: the agent is asked to move the service AWAY from this state.
            initial = str(task.get("initial_state", "stopped")).lower()
            run_hidden(["sc.exe", "stop", service], timeout=8) if initial == "stopped" else run_hidden(["sc.exe", "start", service], timeout=8)
            time.sleep(1.5)
            launch_executable(MMC_EXE, [SERVICES_MSC])
            if wait_window(r"Services", 20) is None:
                return emit(False, "Services window did not appear")
        elif checker == "registry_answer":
            launch_executable(REGEDIT_EXE)
            if wait_window(r"Registry Editor", 15) is None:
                return emit(False, "Registry Editor window did not appear")
    except Exception as exc:
        return emit(False, f"prepare failed: {type(exc).__name__}: {exc}")
    for extra in task.get("extra_open", []) if isinstance(task.get("extra_open"), list) else []:
        try:
            if "explorer" in extra:
                target = str(extra["explorer"])
                subprocess.Popen(["explorer.exe", target if target != "self" else str(task_folder(task))], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(1.5)
            elif "notepad" in extra:
                launch_executable(NOTEPAD_EXE, [str(task_folder(task) / str(extra["notepad"]))])
                wait_window(r"Notepad", 10)
            elif "calculator" in extra:
                launch_appshell("Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")
                wait_window(r"Calculator", 12)
            elif "edge" in extra:
                target = task_folder(task) / str(extra["edge"])
                launch_executable(EDGE_EXE, ["--no-first-run", "--disable-session-crashed-bubble", target.as_uri()])
                wait_window(r"Edge", 15)
        except Exception:
            pass
    focus_patterns = {
        "fixture_state": r"^GrounderFixture$", "calculator_result": r"Calculator", "image_file": r"Paint",
        "clock_alarm": r"Clock|Alarms", "vscode_setting": r"Visual Studio Code", "vlc_config": r"VLC",
        "image_dimensions": r"Paint",
        "terminal_setting": r"Terminal|PowerShell|cmd", "edge_favorite": r"Bench Beacon|Edge",
    }
    pattern = focus_patterns.get(str(task.get("checker", "")))
    if pattern:
        focus_window_title(pattern)
    return emit(True, "prepared")


def control_name(control: Any) -> str:
    try:
        return str(control.element_info.name or control.window_text() or "")
    except Exception:
        return ""


def control_type(control: Any) -> str:
    try:
        return str(control.element_info.control_type or "")
    except Exception:
        return ""


def descendants(window: Any) -> list[Any]:
    try:
        return list(window.descendants())
    except Exception:
        return []


def find_controls(window: Any, name: str | None = None, ctype: str | None = None) -> list[Any]:
    out = []
    for control in descendants(window):
        try:
            if name is not None and control_name(control) != name:
                continue
            if ctype is not None and control_type(control) != ctype:
                continue
            out.append(control)
        except Exception:
            pass
    return out


def value_of(control: Any) -> Any:
    for getter in (
        lambda c: c.iface_value.CurrentValue,
        lambda c: c.window_text(),
        lambda c: c.element_info.name,
    ):
        try:
            value = getter(control)
            if value is not None:
                return value
        except Exception:
            pass
    return ""


def native_caption_of(control: Any) -> str:
    try:
        element = getattr(getattr(control, "element_info", None), "element", None)
        hwnd = int(getattr(element, "CurrentNativeWindowHandle", 0) or 0)
        if not hwnd:
            return ""
        import win32gui

        return str(win32gui.GetWindowText(hwnd) or "")
    except Exception:
        return ""


def toggle_of(control: Any) -> int | None:
    try:
        return int(control.iface_toggle.CurrentToggleState)
    except Exception:
        pass
    try:
        return int(bool(control.is_checked()))
    except Exception:
        return None


def selected_of(control: Any) -> int | None:
    try:
        return int(bool(control.iface_selection_item.IsSelected))
    except Exception:
        pass
    try:
        return int(bool(control.is_selected()))
    except Exception:
        return None


def ancestor_names(control: Any, limit: int = 8) -> list[str]:
    names = []
    try:
        current = control.element_info.parent
    except Exception:
        current = None
    for _ in range(limit):
        if current is None:
            break
        try:
            names.append(str(current.name or ""))
            current = current.parent
        except Exception:
            break
    return names


def all_text(window: Any) -> str:
    parts = []
    try:
        parts.append(window.window_text() or "")
    except Exception:
        pass
    for control in descendants(window):
        try:
            for value in (control_name(control), control.window_text(), value_of(control)):
                if value and isinstance(value, str):
                    parts.append(value)
        except Exception:
            pass
    return "\n".join(parts)


def check_fixture(task: dict[str, Any]) -> dict[str, Any]:
    window = wait_window(r"^GrounderFixture$", 4)
    if window is None:
        return emit(False, "GrounderFixture main window not found")
    expect = dict(task.get("expect", {}))
    failures: dict[str, Any] = {}
    observed: dict[str, Any] = {}
    if expect.get("modal_absent"):
        if windows_matching(r"^Fixture Modal Sheet$"):
            failures["modal_absent"] = "modal sheet is still open"
        observed["modal_absent"] = not bool(windows_matching(r"^Fixture Modal Sheet$"))
    for key, wanted in expect.items():
        if key == "modal_absent":
            continue
        if key == "status":
            kind, name = "status", ""
        else:
            kind, sep, name = key.partition(":")
            if not sep:
                continue
        if kind == "status":
            value = ""
            for control in descendants(window):
                name = control_name(control)
                if name.startswith("Status:"):
                    value = name
                    break
                if name == "Fixture status":
                    for candidate in (native_caption_of(control), str(value_of(control))):
                        if candidate.startswith("Status:"):
                            value = candidate
                            break
                    if value:
                        break
            observed[key] = value
            if value != str(wanted):
                failures[key] = {"wanted": wanted, "got": value}
            continue
        if kind == "dragtarget":
            matches = [control for control in descendants(window) if control_name(control) == name and control_type(control) in {"ListItem", "DataItem", "Text"}]
            value = 0
            for control in matches:
                if "Fixture drag target" in ancestor_names(control):
                    value = 1
                    break
            observed[key] = value
            if value != int(wanted):
                failures[key] = {"wanted": wanted, "got": value, "matches": len(matches)}
            continue
        candidates = find_controls(window, name=name)
        if not candidates and kind == "value":
            candidates = [control for control in descendants(window) if control_type(control) == "Edit"]
        if not candidates:
            failures[key] = "control not found"
            continue
        control = candidates[0]
        if kind in {"value", "combo", "date", "slider"}:
            value = value_of(control)
            try:
                numeric = float(value)
                value = int(numeric) if numeric.is_integer() else numeric
            except Exception:
                pass
            observed[key] = value
            if value != wanted and str(value) != str(wanted):
                failures[key] = {"wanted": wanted, "got": value}
        elif kind in {"toggle"}:
            value = toggle_of(control)
            observed[key] = value
            if value != int(wanted):
                failures[key] = {"wanted": wanted, "got": value}
        elif kind in {"radio", "listitem", "treeitem"}:
            value = selected_of(control)
            observed[key] = value
            if value != int(wanted):
                failures[key] = {"wanted": wanted, "got": value}
        else:
            failures[key] = f"unknown expectation kind {kind}"
    if failures:
        return emit(False, "fixture state mismatch", failures=failures, observed=observed)
    return emit(True, "fixture state matched", observed=observed)


def check_file_task(task: dict[str, Any], answer: str) -> dict[str, Any]:
    folder = task_folder(task)
    checker = task["checker"]
    if checker == "file_rename":
        original = folder / str(task["original"])
        renamed = folder / str(task["renamed"])
        if original.exists() or not renamed.is_file():
            return emit(False, "rename not completed", original_exists=original.exists(), renamed_exists=renamed.exists())
        if str(task.get("seed_text", "")) not in renamed.read_text(encoding="utf-8", errors="replace"):
            return emit(False, "renamed file content changed unexpectedly")
        return emit(True, "file renamed")
    if checker == "dir_exists":
        path = folder / str(task["dirname"])
        return emit(path.is_dir(), "folder exists" if path.is_dir() else "folder missing")
    if checker in {"file_exact", "file_unchanged"}:
        path = folder / str(task["filename"])
        if checker == "file_unchanged" and windows_matching(re.escape(str(task["filename"]))):
            return emit(False, "seeded document is still open")
        if not path.is_file():
            return emit(False, "target file missing")
        actual = path.read_text(encoding="utf-8", errors="replace")
        wanted = str(task.get("final" if checker == "file_exact" else "seed", ""))
        if actual == wanted or actual.replace("\r\n", "\n") == wanted.replace("\r\n", "\n"):
            return emit(True, "file content matched")
        return emit(False, "file content mismatch", actual=actual[-300:], wanted=wanted[-300:])
    if checker == "answer_exact":
        count = len(list(folder.glob("*.txt")))
        got = answer.strip()
        return emit(got == str(count), "answer matched" if got == str(count) else "answer mismatch", wanted=str(count), got=got)
    return emit(False, f"unsupported file checker {checker}")


def check_calculator(task: dict[str, Any]) -> dict[str, Any]:
    window = wait_window(r"Calculator", 3)
    if window is None:
        return emit(False, "Calculator window not found")
    text = all_text(window)
    wanted = str(task["result"])
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    matched = any(line == wanted or line.endswith(" " + wanted) or wanted in line for line in lines)
    return emit(bool(matched), "calculator display matched" if matched else "calculator display mismatch", wanted=wanted, tail=lines[-20:])


def strip_jsonc(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    lines = []
    for line in text.splitlines():
        in_string = False
        escaped = False
        cut = len(line)
        for index, char in enumerate(line):
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = not in_string
            elif char == "/" and not in_string and index + 1 < len(line) and line[index + 1] == "/":
                cut = index
                break
        lines.append(line[:cut])
    return "\n".join(lines)


def read_jsonc(path: Path) -> dict[str, Any]:
    return json.loads(strip_jsonc(path.read_text(encoding="utf-8", errors="replace")) or "{}")


def recursive_values(obj: Any, key: str) -> list[Any]:
    found = []
    if isinstance(obj, dict):
        for name, value in obj.items():
            if name == key:
                found.append(value)
            found.extend(recursive_values(value, key))
    elif isinstance(obj, list):
        for value in obj:
            found.extend(recursive_values(value, key))
    return found


def check_json_settings(task: dict[str, Any]) -> dict[str, Any]:
    checker = task["checker"]
    if checker == "vscode_setting":
        path = SCRATCH / "vscode-profile" / "User" / "settings.json"
    elif checker == "terminal_setting":
        path = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages" / "Microsoft.WindowsTerminal_8wekyb3d8bbwe" / "LocalState" / "settings.json"
    else:
        return emit(False, f"unsupported json checker {checker}")
    if not path.is_file():
        return emit(False, f"settings file missing: {path}")
    try:
        data = read_jsonc(path)
    except Exception as exc:
        return emit(False, f"settings file unreadable: {exc}")
    key = str(task["setting"])
    values = recursive_values(data, key)
    wanted = task["expected"]
    ok = any(value == wanted or str(value) == str(wanted) for value in values)
    return emit(ok, "setting matched" if ok else "setting mismatch", path=str(path), values=values, wanted=wanted)


def check_window_text(task: dict[str, Any]) -> dict[str, Any]:
    title = {
        "settings-bluetooth": r"^Settings$",
        "control-programs": r"Control Panel|Programs",
        "taskmgr": r"Task Manager",
    }.get(str(task.get("launch_app", "")), r"Settings")
    window = wait_window(title, 4)
    if window is None:
        return emit(False, "target window not found")
    text = all_text(window).lower()
    missing = [needle for needle in task.get("needles", []) if str(needle).lower() not in text]
    return emit(not missing, "window state matched" if not missing else "window text missing", missing=missing)


def check_registry_answer(task: dict[str, Any], answer: str) -> dict[str, Any]:
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", 0, winreg.KEY_READ) as key:
        wanted, _kind = winreg.QueryValueEx(key, str(task["value_name"]))
    got = answer.strip()
    return emit(got == str(wanted), "registry answer matched" if got == str(wanted) else "registry answer mismatch", wanted=str(wanted), got=got)


def check_zip(task: dict[str, Any]) -> dict[str, Any]:
    folder = task_folder(task)
    checker = task["checker"]
    if checker == "zip_contains":
        archive = folder / str(task["archive"])
        if not archive.is_file():
            return emit(False, "archive missing")
        try:
            with zipfile.ZipFile(archive) as zf:
                names = set(zf.namelist())
        except Exception as exc:
            return emit(False, f"archive unreadable: {exc}")
        wanted = {str(name) for name in task.get("files", [])}
        missing = sorted(wanted - names)
        return emit(not missing, "archive contents matched" if not missing else "archive entries missing", entries=sorted(names), missing=missing)
    if checker == "zip_extracted":
        target = folder / str(task["dirname"])
        missing = [name for name in task.get("files", []) if not (target / str(name)).is_file()]
        return emit(not missing, "extracted files matched" if not missing else "extracted files missing", missing=missing)
    return emit(False, f"unsupported zip checker {checker}")


def png_size(path: Path) -> tuple[int, int] | None:
    data = path.read_bytes()[:32]
    if len(data) >= 24 and data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return None


def check_image(task: dict[str, Any]) -> dict[str, Any]:
    path = task_folder(task) / str(task["filename"])
    if not path.is_file() or path.stat().st_size < 100:
        return emit(False, "image missing or empty")
    size = png_size(path)
    if size is None:
        return emit(False, "file is not a PNG")
    dark_pixels = None
    try:
        from PIL import Image
        with Image.open(path) as image:
            rgb = image.convert("RGB").resize((min(160, image.width), min(160, image.height)))
            dark_pixels = sum(1 for r, g, b in rgb.getdata() if r + g + b < 180)
    except Exception:
        pass
    ok = size[0] >= 100 and size[1] >= 100 and (dark_pixels is None or dark_pixels > 8)
    return emit(ok, "image matched" if ok else "image did not contain enough dark canvas content", size=size, dark_pixels=dark_pixels)


def check_edge_favorite(task: dict[str, Any]) -> dict[str, Any]:
    paths = [path for path in edge_bookmark_paths() if path.is_file()]
    if not paths:
        return emit(False, "Edge Bookmarks file missing")
    wanted = str(task["favorite"])

    def walk(node: Any) -> bool:
        if isinstance(node, dict):
            if node.get("type") == "url" and node.get("name") == wanted:
                return True
            return any(walk(child) for child in node.get("children", []) if isinstance(child, dict))
        return False

    errors = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            errors.append(f"{path}: {exc}")
            continue
        roots = data.get("roots", {}) if isinstance(data, dict) else {}
        if any(walk(node) for node in roots.values()):
            return emit(True, "favorite found", path=str(path))
    if errors and len(errors) == len(paths):
        return emit(False, "Edge Bookmarks unreadable: " + "; ".join(errors))
    return emit(False, "favorite missing", path=";".join(str(path) for path in paths))


def check_vlc(task: dict[str, Any]) -> dict[str, Any]:
    path = Path(os.environ.get("APPDATA", "")) / "vlc" / "vlcrc"
    if not path.is_file():
        return emit(False, "VLC config missing")
    pairs = task.get("settings") if isinstance(task.get("settings"), list) else [{"setting": task["setting"], "expected": task["expected"]}]
    lines = [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if not line.startswith("#")]
    failures = {}
    for pair in pairs:
        wanted_key = str(pair["setting"])
        wanted = str(pair["expected"])
        active = [line.split("=", 1)[1].strip() for line in lines if line.startswith(wanted_key + "=")]
        if wanted not in active:
            failures[wanted_key] = {"wanted": wanted, "got": active}
    ok = not failures
    return emit(ok, "VLC settings matched" if ok else "VLC setting mismatch", failures=failures)


def check_odt(task: dict[str, Any]) -> dict[str, Any]:
    path = task_folder(task) / str(task["filename"])
    if not path.is_file():
        return emit(False, "ODT file missing")
    try:
        with zipfile.ZipFile(path) as zf:
            content = zf.read("content.xml").decode("utf-8", errors="replace")
    except Exception as exc:
        return emit(False, f"ODT unreadable: {exc}")
    wanted = str(task["text"])
    return emit(wanted in content, "ODT text matched" if wanted in content else "ODT text missing")


def _clock_time_regex(value: str) -> re.Pattern[str]:
    """Match a 12-hour clock time inside UIA row text, tolerating control-direction marks and spacing."""
    match = re.match(r"^\s*(\d{1,2})\s*:\s*(\d{2})\s*([AaPp])[Mm]?\s*$", str(value))
    if not match:
        return re.compile(r"a^")
    hour, minute, meridiem = match.group(1), match.group(2), match.group(3).casefold()
    return re.compile(rf"\b{int(hour)}\s*:\s*{minute}\s*{meridiem}", re.I)


def check_clock(task: dict[str, Any]) -> dict[str, Any]:
    windows = windows_matching(r"Clock|Alarms")
    if not windows:
        return emit(False, "Clock window not found")
    wanted = str(task["alarm"]).casefold()
    time_pattern = _clock_time_regex(str(task.get("time", "")))
    rows: list[dict[str, Any]] = []
    toggles: list[Any] = []
    for window in windows:
        for control in descendants(window):
            try:
                name = control_name(control)
                ctype = str(control_type(control))
                if ctype == "DataItem" and name.startswith("Edit alarm"):
                    rows.append({"control": control, "name": name})
                elif ctype == "Button" and name == "Alarm On Off":
                    toggles.append(control)
            except Exception:
                continue

    def normalized(text: str) -> str:
        return re.sub(r"[\u200e\u200f\u202a-\u202e]", "", text)

    details: dict[str, Any] = {"rows": [normalized(row["name"]) for row in rows]}
    for row in rows:
        text = normalized(row["name"]).casefold()
        if wanted not in text:
            continue
        if not time_pattern.search(normalized(row["name"])):
            details["name_match"] = normalized(row["name"])
            continue
        # The enabled toggle is a sibling button in the same visual row; associate by vertical overlap.
        try:
            row_rect = row["control"].rectangle()
        except Exception:
            row_rect = None
        enabled = False
        for toggle in toggles:
            try:
                if row_rect is not None:
                    rect = toggle.rectangle()
                    overlap = min(row_rect.bottom, rect.bottom) - max(row_rect.top, rect.top)
                    if overlap <= 0:
                        continue
                enabled = enabled or int(toggle.iface_toggle.CurrentToggleState) == 1
            except Exception:
                continue
        if enabled:
            return emit(True, "alarm matched", **details)
        details["disabled_match"] = normalized(row["name"])
    return emit(False, "matching enabled alarm not visible", **details)


def normalize_answer(text: str) -> str:
    # Displayed values carry presentation case ("Manual (Trigger Start)") while task expectations are
    # authored in normalized lowercase; a value comparison that depends on echoing exact case is noise.
    return " ".join(str(text).strip().split()).rstrip(".").casefold()


def check_service_status(task: dict[str, Any]) -> dict[str, Any]:
    service = str(task.get("service", "w32time"))
    try:
        out = subprocess.run(["sc.exe", "query", service], capture_output=True, text=True, timeout=8)
    except Exception as exc:
        return emit(False, f"service query failed: {exc}")
    text = (out.stdout or "") + (out.stderr or "")
    running = "RUNNING" in text
    wanted = str(task.get("expected", "running")).lower()
    ok = running == (wanted == "running")
    return emit(ok, "service state matched" if ok else "service state mismatch", wanted=wanted, running=running)


def check_service_state_answer(task: dict[str, Any], answer: str) -> dict[str, Any]:
    """Answer check against the service state at check time rather than a frozen expectation.

    Trigger-started services (wuauserv above all) self-revive on a live VM, so a static
    `expected` goes stale between authoring and measurement and marks truthful answers wrong.
    """
    service = str(task.get("service", "wuauserv"))
    try:
        out = subprocess.run(["sc.exe", "query", service], capture_output=True, text=True, timeout=8)
    except Exception as exc:
        return emit(False, f"service query failed: {exc}")
    text = (out.stdout or "") + (out.stderr or "")
    mstate = re.search(r"STATE\s+:\s+(\d)", text)
    actual = "running" if mstate and mstate.group(1) == "4" else "stopped"
    got = normalize_answer(answer)
    return emit(got == actual, "answer matched" if got == actual else "answer mismatch", wanted=actual, got=got)


def check_answer_value(task: dict[str, Any], answer: str) -> dict[str, Any]:
    got = normalize_answer(answer)
    wanted = normalize_answer(str(task["expected"]))
    accepted = {wanted}
    # Windows genuinely shows different strings for the same startup type: the services list column
    # decorates trigger-started entries ("Manual (Trigger Start)") while the properties dialog — which
    # the goal wording names — shows plain "Manual". Both are truthful; the owner decision (round 10)
    # is to accept either form rather than punish agents for reading the view the goal named.
    if wanted == "manual (trigger start)":
        accepted.add("manual")
    elif wanted == "manual":
        accepted.add("manual (trigger start)")
    ok = got in accepted
    return emit(ok, "answer matched" if ok else "answer mismatch", wanted=wanted, got=got)


def check_files_present(task: dict[str, Any]) -> dict[str, Any]:
    folder = task_folder(task) / str(task.get("dirname", ""))
    missing = [name for name in task.get("files", []) if not (folder / str(name)).is_file()]
    # For move-style tasks the originals must be gone from the parent; copy-style tasks keep them.
    leftover = []
    if task.get("require_moved"):
        parent = task_folder(task)
        leftover = [name for name in task.get("files", []) if (parent / str(name)).is_file()]
    # Explicit absence requirements cover originals living outside the target's parent directory,
    # for example files the agent had to move out of a nested subfolder.
    for name in task.get("absent_files", []):
        if (task_folder(task) / str(name)).exists():
            leftover.append(str(name))
    ok = not missing and not leftover
    return emit(ok, "files present" if ok else "files missing or not moved", missing=missing, leftover=leftover)


def check_registry_key_value(task: dict[str, Any]) -> dict[str, Any]:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, str(task["reg_path"]), 0, winreg.KEY_READ) as key:
            value, _kind = winreg.QueryValueEx(key, str(task["value_name"]))
    except OSError as exc:
        if task.get("absent"):
            return emit(True, "registry value absent")
        return emit(False, f"registry value missing: {exc}")
    if task.get("absent"):
        return emit(False, "registry value still present", got=str(value))
    wanted = str(task["expected"])
    ok = str(value) == wanted
    return emit(ok, "registry value matched" if ok else "registry value mismatch", wanted=wanted, got=str(value))


def check_process_absent(task: dict[str, Any]) -> dict[str, Any]:
    name = str(task.get("process", "bench-worker.exe"))
    result = subprocess.run(["tasklist", "/fi", f"imagename eq {name}", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=10)
    running = name.lower() in result.stdout.lower()
    return emit(not running, "process ended" if not running else "process still running")


def check_image_dimensions(task: dict[str, Any]) -> dict[str, Any]:
    path = task_folder(task) / str(task["filename"])
    if not path.is_file():
        return emit(False, "image missing")
    size = png_size(path)
    if size is None:
        return emit(False, "file is not a PNG")
    wanted = (int(task["width"]), int(task["height"]))
    ok = size == wanted
    return emit(ok, "dimensions matched" if ok else "dimensions mismatch", wanted=wanted, got=size)


def check_ods(task: dict[str, Any]) -> dict[str, Any]:
    path = task_folder(task) / str(task["filename"])
    if not path.is_file():
        return emit(False, "ODS file missing")
    try:
        with zipfile.ZipFile(path) as zf:
            content = zf.read("content.xml").decode("utf-8", errors="replace")
    except Exception as exc:
        return emit(False, f"ODS unreadable: {exc}")
    needle = str(task["contains"])
    ok = needle in content
    return emit(ok, "ODS content matched" if ok else "ODS content missing", wanted=needle)


def check_task(task: dict[str, Any], answer: str) -> dict[str, Any]:
    checker = str(task["checker"])
    try:
        if checker == "family":
            return check_family_task(task, answer)
        if checker == "fixture_state":
            return check_fixture(task)
        if checker in {"file_rename", "file_exact", "file_unchanged", "dir_exists", "answer_exact"}:
            return check_file_task(task, answer)
        if checker == "calculator_result":
            return check_calculator(task)
        if checker in {"vscode_setting", "terminal_setting"}:
            return check_json_settings(task)
        if checker == "uia_window_text":
            return check_window_text(task)
        if checker == "registry_answer":
            return check_registry_answer(task, answer)
        if checker in {"zip_contains", "zip_extracted"}:
            return check_zip(task)
        if checker == "image_file":
            return check_image(task)
        if checker == "edge_favorite":
            return check_edge_favorite(task)
        if checker == "vlc_config":
            return check_vlc(task)
        if checker == "odt_contains":
            return check_odt(task)
        if checker == "clock_alarm":
            return check_clock(task)
        if checker in {"answer_value", "eventviewer_answer"}:
            return check_answer_value(task, answer)
        if checker == "service_state_answer":
            return check_service_state_answer(task, answer)
        if checker == "service_status":
            return check_service_status(task)
        if checker == "files_present":
            return check_files_present(task)
        if checker == "registry_key_value":
            return check_registry_key_value(task)
        if checker == "process_absent":
            return check_process_absent(task)
        if checker == "image_dimensions":
            return check_image_dimensions(task)
        if checker == "ods_contains":
            return check_ods(task)
        return emit(False, f"unsupported checker {checker}")
    except Exception as exc:
        return emit(False, f"checker exception: {type(exc).__name__}: {exc}")


def fix_associations() -> dict[str, Any]:
    """Repair the VM image's broken text-file associations so shell-opening a document opens
    Notepad instead of squatting the desktop with the Pick-an-app dialog. The stock image maps
    .txt to a txtfilelegacy progid with no open verb and pins a dangling per-user UserChoice for
    .txt/.log; csv/md/dat/json have no association at all. Agent double-clicks then spawn
    OpenWith.exe dialogs that capture foreground and poison every later windowless input.
    Idempotent; safe to run at every deploy."""
    import ctypes

    import winreg

    fixed: list[str] = []
    errors: list[str] = []
    exts = ["txt", "log", "md", "csv", "dat", "json"]
    command = 'C:\\Windows\\System32\\notepad.exe "%1"'

    def setval(root: int, keypath: str, name: str, value: str) -> None:
        with winreg.CreateKey(root, keypath) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

    for ext in exts:
        try:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.{ext}\UserChoice")
            except FileNotFoundError:
                pass
            except Exception:
                pass
            setval(winreg.HKEY_CURRENT_USER, rf"Software\Classes\.{ext}", "", "tgtextfile")
            setval(winreg.HKEY_CURRENT_USER, r"Software\Classes\tgtextfile", "", "Text Document")
            setval(winreg.HKEY_CURRENT_USER, r"Software\Classes\tgtextfile\shell\open\command", "", command)
            fixed.append(ext)
        except Exception as exc:
            errors.append(f"{ext}: {exc}")
    # The .txt system default progid itself carries no open verb; repair the HKCR baseline too
    # (the bench user is admin) so both resolution paths land in Notepad.
    try:
        setval(winreg.HKEY_CLASSES_ROOT, r"txtfilelegacy\shell\open\command", "", command)
    except Exception as exc:
        errors.append(f"hkcr txtfilelegacy: {exc}")
    # Foreground lock: the stock image enforces the default 200 s lockout, so the bench server —
    # a process that never receives raw input — can almost never SetForegroundWindow, and every
    # keystroke sent afterward lands in the wrong window. Zero the lockout so activation is
    # permission-based only. Explorer reads this at startup; restart the shell to apply.
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop") as key:
            winreg.SetValueEx(key, "ForegroundLockTimeout", 0, winreg.REG_DWORD, 0)
        fixed.append("foregroundlock")
    except Exception as exc:
        errors.append(f"foregroundlock: {exc}")
    try:
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED
    except Exception:
        pass
    return emit(not errors, "associations repaired" if not errors else "; ".join(errors), fixed=fixed, errors=errors)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("prepare", "check", "check-turn", "cleanup", "fix-associations"))
    parser.add_argument("task_id", nargs="?", default="")
    parser.add_argument("--answer", default="")
    parser.add_argument("--turn", type=int, default=None)
    args = parser.parse_args(argv)
    tasks = load_tasks()
    task = tasks.get(args.task_id)
    if args.operation == "fix-associations":
        result = fix_associations()
    elif task is None:
        result = emit(False, f"unknown task {args.task_id}")
    elif args.operation == "prepare":
        result = prepare_task(task)
    elif args.operation == "check":
        result = check_task(task, args.answer)
    elif args.operation == "check-turn":
        result = check_family_task(task, args.answer, args.turn) if task.get("checker") == "family" else emit(False, "not a session task")
    else:
        result = cleanup_task(task)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
