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
                if "continue playback" in name:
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
    combo = None
    combo_pid = None
    for pid in pids:
        combo = _combo_for_pid(pid)
        if combo is not None:
            combo_pid = pid
            break
    combo_rect = None
    combo_hwnd = 0
    if combo is not None:
        try:
            r = combo.rectangle()
            combo_rect = [int(r.left), int(r.top), int(r.right), int(r.bottom)]
            combo_hwnd = int(getattr(combo.element_info, "handle", 0) or 0)
        except Exception:
            pass
    for pid in pids:
        for window in desktop.windows():
            try:
                if int(window.process_id()) != pid: continue
                visible = bool(window.is_visible())
                hwnd = int(window.element_info.handle)
                rect = window.rectangle()
                style = int(win32gui.GetWindowLong(hwnd, -16))
                exstyle = int(win32gui.GetWindowLong(hwnd, -20))
                title = _text(window)
                try: items = window.descendants(control_type="ListItem")
                except Exception: items = []
                item_rows = []
                for item in items:
                    try:
                        ir = item.rectangle()
                        item_rows.append({"label": _text(item), "rect": [int(ir.left), int(ir.top), int(ir.right), int(ir.bottom)]})
                    except Exception:
                        item_rows.append({"label": _text(item)})
                labels = [row["label"] for row in item_rows]
                small = rect.right - rect.left < 600 and rect.bottom - rect.top < 800
                popup_style = bool(style & 0x80000000) or bool(exstyle & 0x00000080)
                popup_shape = (not title or small or popup_style) and (not title or popup_style or small)
                windows.append({"pid": pid, "hwnd": hwnd, "visible": visible, "class": str(window.element_info.class_name or ""), "title": title, "rect": [rect.left, rect.top, rect.right, rect.bottom], "style": style, "exstyle": exstyle, "list_items": len(labels), "item_labels": labels[:30], "items": item_rows[:60], "popup_shape": popup_shape})
            except Exception as exc:
                windows.append({"pid": pid, "error": type(exc).__name__ + ": " + str(exc)})
    expand_state = "unavailable"
    if combo is not None:
        try: expand_state = str(combo.element_info.element.GetCurrentPattern(10005).CurrentExpandCollapseState)
        except Exception as exc: expand_state = "unavailable:" + type(exc).__name__
    wanted = False
    screen_rect = None
    try:
        import ctypes
        user32 = ctypes.windll.user32
        left, top = int(user32.GetSystemMetrics(76)), int(user32.GetSystemMetrics(77))
        width, height = int(user32.GetSystemMetrics(78)), int(user32.GetSystemMetrics(79))
        if width <= 0 or height <= 0:
            left = top = 0
            width, height = int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
        screen_rect = (left, top, left + width, top + height)
    except Exception:
        pass
    for window in windows:
        if not window.get("visible") or not window.get("popup_shape"): continue
        for item in window.get("items", []):
            rect = item.get("rect")
            if not isinstance(rect, list) or len(rect) != 4:
                continue
            left, top, right, bottom = map(int, rect)
            if right <= left or bottom <= top or (left == 0 and top == 0):
                continue
            if screen_rect is not None and (right <= screen_rect[0] or bottom <= screen_rect[1] or left >= screen_rect[2] or top >= screen_rect[3]):
                continue
            if str(item.get("label", "")).strip().casefold() == "always":
                wanted = True
                break
        if wanted:
            break
    dpi = {}
    if fg:
        try:
            import ctypes
            user32 = ctypes.windll.user32
            dpi_window = int(user32.GetDpiForWindow(fg))
            dpi_system = int(user32.GetDpiForSystem())
            dpi["foreground_window_dpi"] = dpi_window
            dpi["foreground_scale"] = dpi_window / 96.0
            dpi["system_dpi"] = dpi_system
            try: dpi["process_awareness"] = int(user32.GetAwarenessFromDpiAwarenessContext(user32.GetThreadDpiAwarenessContext()))
            except Exception as exc: dpi["awareness_error"] = type(exc).__name__
        except Exception as exc:
            dpi["error"] = type(exc).__name__ + ": " + str(exc)
    return {"tag": tag, "target_ref": target_ref, "foreground": foreground, "uia_focus": _focus_info(), "combo_hwnd": combo_hwnd, "combo_pid": combo_pid, "combo_rect": combo_rect, "combo_expand_state": expand_state, "combo_value": _value(combo) if combo is not None else "unavailable", "same_pid_windows": windows, "owned_popup_contains_wanted": wanted, "dpi": dpi}

async def main():
    parameters = StdioServerParameters(command=SERVER_LAUNCH[0], args=SERVER_LAUNCH[1:], env=os.environ.copy())
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await run_mcp_probe(session, diagnose)
            click_log = os.environ.get("TG_PROBE_INPUT_LOG", "")
            if click_log and os.path.isfile(click_log):
                try:
                    with open(click_log, encoding="utf-8", errors="replace") as handle:
                        result["physical_clicks"] = [json.loads(line) for line in handle if line.strip()]
                except Exception as exc:
                    result["physical_click_log_error"] = type(exc).__name__ + ": " + str(exc)
            print(json.dumps({k: v for k, v in result.items() if k != "observations"}, ensure_ascii=False))

asyncio.run(main())
'''

SITE_CUSTOMIZE = r'''"""Probe-only hook: record actual pywinauto physical click arguments."""
import json, os
try:
    from pywinauto import mouse as _mouse
    _path = os.environ.get("TG_PROBE_INPUT_LOG")
    def _wrap(_name, _original):
        def _record(*args, **kwargs):
            foreground_before = 0
            foreground_pid = 0
            try:
                import win32gui
                foreground_before = int(win32gui.GetForegroundWindow() or 0)
                foreground_pid = int(win32gui.GetWindowThreadProcessId(foreground_before)[1]) if foreground_before else 0
            except Exception:
                pass
            if _path:
                try:
                    row = {"pid": os.getpid(), "call": _name, "coords": kwargs.get("coords"), "coords_space": "pywinauto screen coordinates", "button": kwargs.get("button"), "foreground_before": foreground_before, "foreground_pid": foreground_pid}
                    try:
                        from pywinauto import Desktop
                        roots = []
                        for window in Desktop(backend="uia").windows():
                            try:
                                if foreground_pid and int(window.process_id()) != foreground_pid:
                                    continue
                                rect = window.rectangle()
                                items = []
                                for item in window.descendants(control_type="ListItem"):
                                    ir = item.rectangle()
                                    items.append({"label": str(item.window_text() or getattr(item.element_info, "name", "") or ""), "rect": [int(ir.left), int(ir.top), int(ir.right), int(ir.bottom)]})
                                roots.append({"hwnd": int(window.element_info.handle), "pid": int(window.process_id()), "class": str(window.element_info.class_name or ""), "title": str(window.window_text() or ""), "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)], "items": items[:80]})
                            except Exception:
                                pass
                        row["windows_at_click"] = roots
                        point = kwargs.get("coords")
                        if isinstance(point, (tuple, list)) and len(point) == 2:
                            x, y = int(point[0]), int(point[1])
                            row["hit_items"] = [item for root in roots for item in root["items"] if item["rect"][0] <= x < item["rect"][2] and item["rect"][1] <= y < item["rect"][3]]
                    except Exception as _inspect_error:
                        row["window_inspection_error"] = type(_inspect_error).__name__ + ": " + str(_inspect_error)
                    with open(_path, "a", encoding="utf-8") as _handle:
                        _handle.write(json.dumps(row) + "\n")
                except Exception:
                    pass
            result = _original(*args, **kwargs)
            if _path:
                try:
                    import win32gui
                    foreground_after = int(win32gui.GetForegroundWindow() or 0)
                    with open(_path, "a", encoding="utf-8") as _handle:
                        _handle.write(json.dumps({"pid": os.getpid(), "call": _name, "phase": "after", "foreground_after": foreground_after}) + "\n")
                except Exception:
                    pass
            return result
        return _record
    for _name in ("click", "right_click", "double_click"):
        if hasattr(_mouse, _name):
            setattr(_mouse, _name, _wrap(_name, getattr(_mouse, _name)))
except Exception:
    pass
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
        local_site = Path(__file__).with_suffix(".sitecustomize.py")
        local_guest.write_text(GUEST_SOURCE, encoding="utf-8")
        local_site.write_text(SITE_CUSTOMIZE, encoding="utf-8")
        try:
            remote_script = REMOTE_BENCH + r"\probe_combo_keyboard_guest.py"
            remote_helper = REMOTE_BENCH + r"\probe_combo_guest_helpers.py"
            remote_site = REMOTE_BENCH + r"\sitecustomize.py"
            remote_click_log = REMOTE_BENCH + r"\probe_combo_physical_clicks.jsonl"
            put(vm, local_guest, remote_script.replace("\\", "/"), timeout=30)
            put(vm, local_helper, remote_helper.replace("\\", "/"), timeout=30)
            put(vm, local_site, remote_site.replace("\\", "/"), timeout=30)
            spec = tool_spec("tiny-grounder")
            launch_json = json.dumps(spec.launch, ensure_ascii=False)
            job = run_interactive(vm, "probe-combo-keyboard", {
                "command": [PYTHON_CANDIDATES[0], remote_script, launch_json],
                "cwd": REMOTE_BENCH,
                "env": {**spec.env, "PYTHONPATH": REMOTE_BENCH + r";" + REMOTE_TG, "TG_PROBE_INPUT_LOG": remote_click_log},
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
            local_site.unlink(missing_ok=True)
    finally:
        with busy.open("a", encoding="utf-8") as handle:
            handle.write("idle\n")
            handle.flush()
            os.fsync(handle.fileno())


if __name__ == "__main__":
    raise SystemExit(_host_main())
