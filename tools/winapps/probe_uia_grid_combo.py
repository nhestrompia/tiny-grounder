#!/usr/bin/env python3
"""Read-only UIA probe for Calc GridPattern cells and the VLC preference combo.

Run on the host after the Windows benchmark is idle. The UIA inspection runs in the VM's
interactive desktop via the existing winapps harness. It opens apps/preferences if needed,
but does not edit spreadsheet cells or preference values.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time


def _guest_probe() -> dict:
    from pywinauto import Desktop

    def app_window(pattern: str, launch_paths: list[str]):
        desktop = Desktop(backend="uia")
        for _ in range(40):
            for window in desktop.windows():
                try:
                    if __import__("re").search(pattern, window.window_text(), __import__("re").I):
                        return window
                except Exception:
                    continue
            for path in launch_paths:
                if os.path.exists(path):
                    subprocess.Popen([path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    launch_paths.remove(path)
                    break
            time.sleep(0.5)
        return None

    calc = app_window(
        r"LibreOffice Calc",
        [r"C:\Program Files\LibreOffice\program\scalc.exe"],
    )
    calc_result: dict = {"window_found": calc is not None}
    if calc is not None:
        calc_result["title"] = calc.window_text()
        controls = []
        try:
            candidates = [calc, *calc.descendants()]
        except Exception:
            candidates = [calc]
        for control in candidates[:500]:
            try:
                name = str(control.window_text() or getattr(control.element_info, "name", "") or "")
                ctype = str(control.element_info.control_type or "")
                class_name = str(getattr(control.element_info, "class_name", "") or "")
                info = {"name": name[:100], "control_type": ctype, "class_name": class_name}
                raw = control.element_info.element
                patterns = {}
                for label, pattern_id in (
                    ("Grid", 10006), ("Table", 10012), ("Value", 10002),
                ):
                    try:
                        patterns[label] = raw.GetCurrentPattern(pattern_id) is not None
                    except Exception:
                        patterns[label] = False
                info["patterns"] = patterns
                if patterns["Grid"]:
                    try:
                        cell = control.iface_grid.GetItem(0, 0)
                        cell_info = {
                            "type": type(cell).__name__,
                            "name": str(getattr(cell, "CurrentName", "") or ""),
                        }
                        try:
                            value = cell.GetCurrentPattern(10002)
                            cell_info["value"] = str(getattr(value, "CurrentValue", "") or "")
                        except Exception as exc:
                            cell_info["value_error"] = f"{type(exc).__name__}: {exc}"
                        info["get_item_0_0"] = cell_info
                    except Exception as exc:
                        info["get_item_error"] = f"{type(exc).__name__}: {exc}"
                if patterns["Grid"] or "sheet" in name.casefold() or "grid" in class_name.casefold():
                    controls.append(info)
            except Exception:
                continue
        calc_result["sheet_and_grid_controls"] = controls

    vlc = app_window(
        r"VLC media player",
        [r"C:\Program Files\VideoLAN\VLC\vlc.exe"],
    )
    vlc_result: dict = {"window_found": vlc is not None}
    if vlc is not None:
        vlc_result["title"] = vlc.window_text()
        try:
            vlc.set_focus()
            vlc.menu_select("Tools->Preferences")
        except Exception as exc:
            vlc_result["open_preferences_error"] = f"{type(exc).__name__}: {exc}"
        preferences = None
        for _ in range(20):
            for window in Desktop(backend="uia").windows():
                try:
                    title = str(window.window_text() or "")
                    if "preferences" in title.casefold():
                        preferences = window
                        break
                except Exception:
                    continue
            if preferences is not None:
                break
            time.sleep(0.25)
        vlc_result["preferences_found"] = preferences is not None
        if preferences is not None:
            combos = []
            try:
                candidates = preferences.descendants(control_type="ComboBox")
            except Exception:
                candidates = []
            for combo in candidates:
                try:
                    value = str(combo.iface_value.CurrentValue or "")
                except Exception:
                    value = ""
                try:
                    name = str(combo.window_text() or getattr(combo.element_info, "name", "") or "")
                except Exception:
                    name = ""
                if "continue" in name.casefold() or value.casefold() in {"ask", "always", "never"}:
                    options = []
                    try:
                        for item in combo.descendants(control_type="ListItem"):
                            options.append({
                                "name": str(item.window_text() or ""),
                                "selected": bool(item.iface_selection_item.CurrentIsSelected),
                            })
                    except Exception:
                        pass
                    combos.append({"name": name, "value_readback": value, "options": options})
            vlc_result["matching_combos"] = combos
    return {"calc": calc_result, "vlc": vlc_result}


def _host_main() -> int:
    from demo.winapps.vm import (
        PYTHON_CANDIDATES, REMOTE_BENCH, REMOTE_TG, VMConfig, put, run_interactive,
    )

    main = Path("/Users/nhestrompia/Projects/tiny-grounder")
    busy = main / "runs/windows/VM_BUSY.txt"
    if not busy.exists() or busy.read_text(encoding="utf-8").splitlines()[-1].strip() != "idle":
        print("VM_BUSY.txt must say idle before running this probe", file=sys.stderr)
        return 2
    vm = VMConfig.from_env_or_args()
    remote_script = REMOTE_BENCH + r"\probe_uia_grid_combo.py"
    put(vm, Path(__file__), remote_script.replace("\\", "/"), timeout=30)
    spec = {
        "command": [PYTHON_CANDIDATES[0], remote_script, "--guest"],
        "cwd": REMOTE_BENCH,
        "env": {"PYTHONPATH": REMOTE_TG},
    }
    job = run_interactive(vm, "probe-uia-grid-combo", spec, timeout=120)
    output = str(job.get("stdout") or "").strip()
    if job.get("returncode") not in (0, None):
        print(json.dumps({"job": job}, ensure_ascii=False, indent=2))
        return int(job["returncode"])
    print(output or json.dumps(job, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        print(json.dumps(_guest_probe(), ensure_ascii=False))
    else:
        raise SystemExit(_host_main())
