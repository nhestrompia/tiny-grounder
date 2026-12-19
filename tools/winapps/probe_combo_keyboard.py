#!/usr/bin/env python3
"""Diagnose VLC's Qt preference combo through the interactive Windows harness.

The probe temporarily tries three keyboard/mouse sequences, restores the initial choice,
and closes Preferences without saving. Run only while the VM is idle.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


GUEST_HELPER_SOURCE = Path(__file__).with_name("probe_combo_guest_helpers.py").read_text(encoding="utf-8")

GUEST_SOURCE = r'''
import json, os, re, subprocess, time
from pywinauto import Desktop
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.uia import UIAutomationAdapter, _send_key_sequence

# __SNAPSHOT_HELPERS__

VLC_EXE = r"C:\bench-tools\vlc\vlc.exe"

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

def _expand_state(control):
    try:
        pattern = control.element_info.element.GetCurrentPattern(10005)
        return str(pattern.CurrentExpandCollapseState)
    except Exception as exc:
        return "unavailable:" + type(exc).__name__

def _is_expanded(control):
    try: return int(control.element_info.element.GetCurrentPattern(10005).CurrentExpandCollapseState) == 1
    except Exception: return False

def _focused():
    try:
        control = Desktop(backend="uia").get_focus()
        return {"hwnd": int(getattr(control.element_info, "handle", 0) or 0), "class": str(getattr(control.element_info, "class_name", "") or ""), "role": str(getattr(control.element_info, "control_type", "") or ""), "name": _text(control), "value": _value(control)}
    except Exception as exc:
        return {"error": type(exc).__name__ + ": " + str(exc)}

def _diag(tag, combo, pid):
    import win32gui
    fg = int(win32gui.GetForegroundWindow() or 0)
    try: fg_info = {"hwnd": fg, "class": win32gui.GetClassName(fg), "title": win32gui.GetWindowText(fg)}
    except Exception as exc: fg_info = {"hwnd": fg, "error": type(exc).__name__}
    windows = []
    for window in Desktop(backend="uia").windows():
        try:
            hwnd = int(window.element_info.handle)
            if int(window.process_id()) != pid: continue
            rect = window.rectangle()
            style = int(win32gui.GetWindowLong(hwnd, -16))
            exstyle = int(win32gui.GetWindowLong(hwnd, -20))
            try: count = len(window.descendants(control_type="ListItem"))
            except Exception: count = -1
            windows.append({"hwnd": hwnd, "class": str(window.element_info.class_name or ""), "title": _text(window), "rect": [rect.left, rect.top, rect.right, rect.bottom], "style": style, "exstyle": exstyle, "list_items": count})
        except Exception as exc:
            windows.append({"error": type(exc).__name__ + ": " + str(exc)})
    event = {"step": tag, "foreground": fg_info, "uia_focus": _focused(), "combo_expand_state": _expand_state(combo), "combo_value": _value(combo), "same_pid_windows": windows}
    print(json.dumps(event, ensure_ascii=False))
    return event

def _wait_preferences(desktop, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for w in desktop.windows():
            title = _text(w).casefold()
            if "preferences" in title and "vlc" in title:
                return w
        time.sleep(.2)
    return None

def _combo_from_tiny(core, adapter, prefs_sid):
    receipt = core.snapshot(surface=prefs_sid)
    payload = envelope_data(receipt)
    # Use tiny-grounder's extraction and receipt fields to identify the control.
    listed = [x for key in ("navigation", "other_controls", "find") for x in payload.get(key, []) if isinstance(x, dict)]
    choices = [(x, x.get("ref")) for x in listed if x.get("role") in {"combobox", "combo box"}]
    if not choices:
        try:
            found = core.find(surface=prefs_sid, subgoal="Always")
            choices = [(x, x.get("ref")) for x in found.get("data", {}).get("matches", []) if x.get("role") in {"combobox", "combo box"}]
        except Exception:
            pass
    state = core._state(prefs_sid)
    page = adapter._last_pages.get(state.id)
    if page is None:
        page = core._extract(state)
    candidates = []
    for element in page.elements:
        if str(element.role).casefold() not in {"combobox", "combo box"}:
            continue
        label = str(element.text or "")
        node_id = str(element.node_id or element.id)
        raw_pair = adapter._last_uia_elements.get(state.id, {}).get(node_id)
        if raw_pair is None:
            continue
        control, meta = raw_pair
        value = _value(control)
        if value.casefold() in {"ask", "always", "never"} or "continue" in label.casefold():
            candidates.append({"control": control, "node_id": node_id, "label": label, "value": value, "tiny_matches": [x for x, _ in choices]})
    return candidates

def _restore(combo, original):
    if not original: return {"restored": False, "reason": "initial value unreadable"}
    try:
        try:
            combo.iface_value.SetValue(original)
            time.sleep(.2)
            if _value(combo).strip().casefold() == original.strip().casefold():
                return {"restored": True, "via": "ValuePattern"}
        except Exception: pass
        combo.set_focus()
        _send_key_sequence(combo, "%{DOWN}", vk_packet=False)
        time.sleep(.2)
        for item in combo.descendants(control_type="ListItem"):
            if _text(item).strip().casefold() == original.strip().casefold():
                try: item.iface_selection_item.Select()
                except Exception: item.click_input()
                time.sleep(.25)
                if _value(combo).strip().casefold() == original.strip().casefold():
                    return {"restored": True, "via": "option selection"}
        # Last fallback: keyboard navigate the open list by matching its displayed option order.
        labels = [_text(item).strip() for item in combo.descendants(control_type="ListItem")]
        if original in labels:
            idx = labels.index(original)
            _send_key_sequence(combo, "{HOME}", vk_packet=False)
            for _ in range(idx): _send_key_sequence(combo, "{DOWN}", vk_packet=False)
            _send_key_sequence(combo, "{ENTER}", vk_packet=False)
            time.sleep(.25)
            return {"restored": _value(combo).strip().casefold() == original.strip().casefold(), "via": "keyboard"}
    except Exception as exc:
        return {"restored": False, "error": type(exc).__name__ + ": " + str(exc)}
    return {"restored": _value(combo).strip().casefold() == original.strip().casefold(), "value": _value(combo)}

def run_probe():
    if not os.path.exists(VLC_EXE): raise FileNotFoundError(VLC_EXE)
    proc = subprocess.Popen([VLC_EXE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    desktop = Desktop(backend="uia")
    adapter = UIAutomationAdapter()
    core = GrounderCore(adapter)
    prefs = None
    combo = None
    original = ""
    result = {"launch_exe": VLC_EXE, "pid": proc.pid, "attempts": []}
    try:
        deadline = time.monotonic() + 25
        main = None
        while time.monotonic() < deadline:
            main = next((w for w in desktop.windows() if "vlc" in _text(w).casefold() and "preferences" not in _text(w).casefold()), None)
            if main: break
            time.sleep(.25)
        if main is None: raise RuntimeError("benchmark VLC window did not appear")
        # Match the benchmark's first-run path: use tiny-grounder extraction to dismiss VLC's
        # optional Privacy and Network Access Policy window before opening Preferences.
        for surface in surface_rows(core.surfaces()):
            if "privacy and network access policy" not in str(surface.get("title", "")).casefold():
                continue
            receipt = core.snapshot(surface=str(surface["id"]))
            button_ref = privacy_continue_ref(receipt)
            if button_ref is not None:
                # Match benchmark transcripts: Continue with the displayed defaults, without
                # toggling either policy checkbox or saving any VLC preferences.
                core.act({"op": "click", "ref": button_ref})
                time.sleep(.4)
        current_surfaces = surface_rows(core.surfaces())
        main_sid = next((x["id"] for x in current_surfaces if int(x.get("handle") or 0) == int(main.element_info.handle)), None)
        if not main_sid: raise RuntimeError("tiny-grounder could not resolve VLC surface")
        core.snapshot(surface=main_sid)
        # The benchmark opens the same Preferences dialog with VLC's Ctrl+P shortcut.
        main.set_focus()
        _send_key_sequence(main, "^{P}", vk_packet=False)
        prefs = _wait_preferences(desktop)
        if prefs is None: raise RuntimeError("VLC Preferences dialog did not appear")
        prefs_sid = next((x["id"] for x in surface_rows(core.surfaces()) if int(x.get("handle") or 0) == int(prefs.element_info.handle)), None)
        if not prefs_sid: raise RuntimeError("tiny-grounder could not resolve Preferences surface")
        candidates = _combo_from_tiny(core, adapter, prefs_sid)
        if not candidates: raise RuntimeError("tiny-grounder extraction found no Ask/Always/Never combo")
        chosen = candidates[0]
        combo = chosen["control"]
        original = _value(combo)
        result.update({"preferences_title": _text(prefs), "combo_label": chosen["label"], "combo_node_id": chosen["node_id"], "combo_ref_candidates": chosen["tiny_matches"], "initial_value": original})
        _diag("initial", combo, int(prefs.process_id()))

        # 1. Set focus, then one Down; record after the keystroke.
        combo.set_focus(); _send_key_sequence(combo, "{DOWN}", vk_packet=False); time.sleep(.25)
        result["attempts"].append(_diag("set_focus+Down", combo, int(prefs.process_id())))
        result["attempts"].append({"step": "reset_after_set_focus+Down", **_restore(combo, original)})
        _send_key_sequence(combo, "{ESC}", vk_packet=False)

        # 2. Try the standard combo popup shortcut; do not press Enter unless the probe shows the
        # owned popup has opened. This attempt only observes, it does not commit.
        combo.set_focus(); _send_key_sequence(combo, "%{DOWN}", vk_packet=False); time.sleep(.25)
        result["attempts"].append(_diag("Alt+Down", combo, int(prefs.process_id())))
        _send_key_sequence(combo, "{ESC}", vk_packet=False)
        result["attempts"].append({"step": "reset_after_Alt+Down", **_restore(combo, original)})

        # 3. Mouse-open, Down and Enter; the receipt after each substep captures popup ownership.
        combo.click_input(); time.sleep(.2)
        opened = _diag("click-open", combo, int(prefs.process_id()))
        result["attempts"].append(opened)
        popup_owned = _is_expanded(combo) or any(
            w.get("list_items", 0) > 0
            and (not w.get("title") or (w["rect"][2]-w["rect"][0] < 600 and w["rect"][3]-w["rect"][1] < 800))
            for w in opened.get("same_pid_windows", [])
        )
        if popup_owned:
            _send_key_sequence(combo, "{DOWN}", vk_packet=False); time.sleep(.15)
            result["attempts"].append(_diag("click+Down", combo, int(prefs.process_id())))
            _send_key_sequence(combo, "{ENTER}", vk_packet=False); time.sleep(.25)
            result["attempts"].append(_diag("click+Down+Enter", combo, int(prefs.process_id())))
        else:
            result["attempts"].append({"step": "click+Down+Enter", "skipped": "no same-process popup evidence; Enter withheld"})
        result["final_before_restore"] = _value(combo)
        result["restore"] = _restore(combo, original)
        _diag("restored", combo, int(prefs.process_id()))
        return result
    finally:
        if combo is not None and original and _value(combo).strip().casefold() != original.strip().casefold():
            result["finally_restore"] = _restore(combo, original)
        if prefs is not None:
            try: _send_key_sequence(prefs, "{ESC}", vk_packet=False)
            except Exception: pass

print(json.dumps(run_probe(), ensure_ascii=False))
'''

GUEST_SOURCE = GUEST_SOURCE.replace("# __SNAPSHOT_HELPERS__", GUEST_HELPER_SOURCE)


def _host_main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose VLC preference combo input via the Windows VM harness")
    parser.add_argument("--vm-key", default="", help="SSH private key for the Windows VM")
    parser.add_argument("--dry-run", action="store_true", help="compile the embedded guest script without VM access")
    args = parser.parse_args()
    compile(GUEST_SOURCE, "<probe_combo_keyboard_guest>", "exec")
    if args.dry_run:
        print("embedded guest script compiles")
        return 0

    from demo.winapps.vm import PYTHON_CANDIDATES, REMOTE_BENCH, REMOTE_TG, VMConfig, put, run_interactive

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
        local_guest = Path(__file__).with_suffix(".guest.py")
        local_guest.write_text(GUEST_SOURCE, encoding="utf-8")
        try:
            remote_script = REMOTE_BENCH + r"\probe_combo_keyboard_guest.py"
            put(vm, local_guest, remote_script.replace("\\", "/"), timeout=30)
            spec = {
                "command": [PYTHON_CANDIDATES[0], remote_script],
                "cwd": REMOTE_BENCH,
                "env": {"PYTHONPATH": REMOTE_TG},
            }
            job = run_interactive(vm, "probe-combo-keyboard", spec, timeout=180)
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
    if sys.argv[1:] == ["--guest"]:
        exec(compile(GUEST_SOURCE, "<probe_combo_keyboard_guest>", "exec"), globals())
    else:
        raise SystemExit(_host_main())
