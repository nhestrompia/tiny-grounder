#!/usr/bin/env python3
"""Read-mostly VLC combo diagnostic through the benchmark's real MCP path."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


GUEST_SOURCE = r'''import asyncio, json, os, sys
from pywinauto import Desktop
from pywinauto.uia_defines import IUIA
from pywinauto.uia_element_info import UIAElementInfo
from pywinauto.controls.uiawrapper import UIAWrapper
import win32gui
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from probe_combo_guest_helpers import run_mcp_probe

SERVER_LAUNCH = json.loads(sys.argv[1])
for _stream in (sys.stdout, sys.stderr):
    try: _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception: pass

def _text(control):
    try: return str(control.window_text() or getattr(control.element_info, "name", "") or "")
    except Exception: return ""

def _value(control):
    try:
        value = str(control.iface_value.CurrentValue or "")
        if value: return value
    except Exception: pass
    try:
        selected = [x for x in control.descendants(control_type="ListItem") if x.iface_selection_item.CurrentIsSelected]
        if selected: return _text(selected[0])
    except Exception: pass
    return ""

def _focus_info():
    try:
        element = IUIA().iuia.GetFocusedElement()
        control = UIAWrapper(UIAElementInfo(element)) if element is not None else None
        if control is None:
            return {"error": "focused element unavailable"}
        return {"hwnd": int(getattr(control.element_info, "handle", 0) or 0), "class": str(getattr(control.element_info, "class_name", "") or ""), "role": str(getattr(control.element_info, "control_type", "") or ""), "name": _text(control), "value": _value(control)}
    except Exception as exc:
        return {"error": type(exc).__name__ + ": " + str(exc)}

def _combo_for_pid(pid):
    for window in Desktop(backend="uia").windows():
        try:
            if int(window.process_id()) != pid: continue
            for control in window.descendants(control_type="ComboBox"):
                name = _text(control).casefold()
                value = _value(control).strip().casefold()
                if "continue" in name or value in {"ask", "always", "never"}:
                    return control
        except Exception:
            continue
    return None

def diagnose(tag, target_ref):
    fg = int(win32gui.GetForegroundWindow() or 0)
    try: foreground = {"hwnd": fg, "class": win32gui.GetClassName(fg), "title": win32gui.GetWindowText(fg)}
    except Exception as exc: foreground = {"hwnd": fg, "error": type(exc).__name__}
    desktop = Desktop(backend="uia")
    roots = []
    for window in desktop.windows():
        try:
            title = _text(window).casefold()
            if "vlc" in title or "preferences" in title or "privacy and network access policy" in title:
                roots.append(window)
        except Exception:
            pass
    pids = sorted({int(w.process_id()) for w in roots})
    windows = []
    for pid in pids:
        for window in desktop.windows():
            try:
                if int(window.process_id()) != pid: continue
                hwnd = int(window.element_info.handle)
                rect = window.rectangle()
                style = int(win32gui.GetWindowLong(hwnd, -16))
                exstyle = int(win32gui.GetWindowLong(hwnd, -20))
                title = _text(window)
                try: items = window.descendants(control_type="ListItem")
                except Exception: items = []
                labels = [_text(item) for item in items]
                small = rect.right - rect.left < 600 and rect.bottom - rect.top < 800
                popup_style = bool(style & 0x80000000) or bool(exstyle & 0x00000080)
                popup_shape = (not title or small or popup_style) and (not title or popup_style or small)
                windows.append({"pid": pid, "hwnd": hwnd, "class": str(window.element_info.class_name or ""), "title": title, "rect": [rect.left, rect.top, rect.right, rect.bottom], "style": style, "exstyle": exstyle, "list_items": len(labels), "item_labels": labels[:30], "popup_shape": popup_shape})
            except Exception as exc:
                windows.append({"pid": pid, "error": type(exc).__name__ + ": " + str(exc)})
    combo = None
    for pid in pids:
        combo = _combo_for_pid(pid)
        if combo is not None:
            break
    expand_state = "unavailable"
    if combo is not None:
        try: expand_state = str(combo.element_info.element.GetCurrentPattern(10005).CurrentExpandCollapseState)
        except Exception as exc: expand_state = "unavailable:" + type(exc).__name__
    wanted = False
    for window in windows:
        if not window.get("popup_shape"): continue
        if any(str(label).strip().casefold() == "always" for label in window.get("item_labels", [])):
            wanted = True
            break
    return {"tag": tag, "target_ref": target_ref, "foreground": foreground, "uia_focus": _focus_info(), "combo_expand_state": expand_state, "combo_value": _value(combo) if combo is not None else "unavailable", "same_pid_windows": windows, "owned_popup_contains_wanted": wanted}

async def main():
    parameters = StdioServerParameters(command=SERVER_LAUNCH[0], args=SERVER_LAUNCH[1:], env=os.environ.copy())
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await run_mcp_probe(session, diagnose)
            print(json.dumps({k: v for k, v in result.items() if k != "observations"}, ensure_ascii=False))

asyncio.run(main())
'''


def _host_main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose VLC Preferences combo through benchmark setup and tiny-grounder stdio")
    parser.add_argument("--vm-key", default="", help="SSH private key for the Windows VM")
    parser.add_argument("--dry-run", action="store_true", help="compile embedded guest code without VM access")
    args = parser.parse_args()
    compile(GUEST_SOURCE, "<probe_combo_keyboard_guest>", "exec")
    if args.dry_run:
        print("embedded guest script compiles")
        return 0

    from demo.winapps.tools import tool_spec
    from demo.winapps.vm import PYTHON_CANDIDATES, REMOTE_BENCH, REMOTE_TG, VMConfig, put, run_helper, run_interactive

    main = Path("/Users/nhestrompia/Projects/tiny-grounder")
    busy = main / "runs/windows/VM_BUSY.txt"
    lines = busy.read_text(encoding="utf-8").splitlines() if busy.exists() else []
    if not lines or lines[-1].strip() != "idle":
        print("VM_BUSY.txt must end in idle before running this probe", file=sys.stderr)
        return 2
    with busy.open("a", encoding="utf-8") as handle:
        handle.write("busy: probe-combo\n")
        handle.flush()
        os.fsync(handle.fileno())
    try:
        vm = VMConfig.from_env_or_args(key=args.vm_key)
        prepared = run_helper(vm, "prepare", "v2-vlc-two-prefs", timeout=90)
        if not prepared.get("ok"):
            print(json.dumps({"prepare": prepared}, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
        local_guest = Path(__file__).with_suffix(".guest.py")
        local_helper = Path(__file__).with_name("probe_combo_guest_helpers.py")
        local_guest.write_text(GUEST_SOURCE, encoding="utf-8")
        try:
            remote_script = REMOTE_BENCH + r"\probe_combo_keyboard_guest.py"
            remote_helper = REMOTE_BENCH + r"\probe_combo_guest_helpers.py"
            put(vm, local_guest, remote_script.replace("\\", "/"), timeout=30)
            put(vm, local_helper, remote_helper.replace("\\", "/"), timeout=30)
            spec = tool_spec("tiny-grounder")
            launch_json = json.dumps(spec.launch, ensure_ascii=False)
            job = run_interactive(vm, "probe-combo-keyboard", {
                "command": [PYTHON_CANDIDATES[0], remote_script, launch_json],
                "cwd": REMOTE_BENCH,
                "env": {**spec.env, "PYTHONPATH": REMOTE_TG + r";" + REMOTE_BENCH},
            }, timeout=240)
            if job.get("returncode") not in (0, None):
                print(json.dumps({"job": job}, ensure_ascii=False, indent=2))
                return int(job["returncode"])
            print(str(job.get("stdout") or ""))
            if job.get("stderr"):
                print(str(job["stderr"]), file=sys.stderr)
            return 0
        finally:
            local_guest.unlink(missing_ok=True)
    finally:
        with busy.open("a", encoding="utf-8") as handle:
            handle.write("idle\n")
            handle.flush()
            os.fsync(handle.fileno())


if __name__ == "__main__":
    raise SystemExit(_host_main())
