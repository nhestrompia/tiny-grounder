#!/usr/bin/env python3
"""VM-only acceptance probes for Calc multiline typing, VLC snapshot budget and Regedit menus."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys


GUEST_SOURCE = r'''import asyncio, json, re, subprocess, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

LAUNCH = json.loads(sys.argv[1])
MODE = sys.argv[2]

def parse_result(result):
    blocks = [str(getattr(block, "text", "")) for block in getattr(result, "content", []) if getattr(block, "type", None) == "text"]
    for index, block in enumerate(blocks):
        try:
            value = json.loads(block)
            if isinstance(value, dict): return value, "\n".join(blocks[index + 1:])
        except Exception: pass
    raise RuntimeError("tool result had no envelope")

def controls(block):
    rows = []
    for line in str(block or "").splitlines():
        match = re.match(r'^(\S+) (\w+) ("(?:\\.|[^"\\])*")(?: (\{.*\}))?$', line)
        if not match: continue
        try:
            row = {"ref": match.group(1), "role": match.group(2), "label": json.loads(match.group(3))}
            if match.group(4): row.update(json.loads(match.group(4)))
            rows.append(row)
        except Exception: pass
    return rows

def error(envelope):
    if envelope.get("kind") == "error": raise RuntimeError(str(envelope.get("error")))

async def main():
    async with stdio_client(StdioServerParameters(command=LAUNCH[0], args=LAUNCH[1:], env=__import__("os").environ.copy())) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            advertised = {tool.name for tool in (await session.list_tools()).tools}
            async def call(tool, args):
                if tool not in advertised: raise RuntimeError("tool not advertised: " + tool)
                envelope, block = parse_result(await session.call_tool(tool, args))
                error(envelope)
                return envelope, block

            if MODE == "calc":
                envelope, block = await call("snapshot", {"budget": 2400})
                is_name_box = lambda item: (
                    "name box" in str(item.get("label", "")).casefold()
                    or (str(item.get("role") or "").casefold() == "combobox" and "cell navigator" in str(item.get("hint") or "").casefold())
                )
                name_box = next((item for item in controls(block) if is_name_box(item)), None)
                if "welcome to libreoffice" in str(envelope.get("data", {}).get("surface", {}).get("title", "")).casefold():
                    close_button = next((item for item in controls(block) if str(item.get("label", "")).casefold() == "close"), None)
                    if close_button:
                        await call("act", {"action": {"op": "click", "ref": close_button["ref"]}})
                        envelope, block = await call("snapshot", {"budget": 2400})
                        name_box = next((item for item in controls(block) if is_name_box(item)), None)
                if not name_box:
                    found_box, found_block = await call("find", {"text": "Name Box"})
                    candidates = [*controls(found_block), *(found_box.get("data", {}).get("matches", []) if isinstance(found_box.get("data", {}).get("matches"), list) else [])]
                    name_box = next((item for item in candidates if is_name_box(item)), None)
                if not name_box: raise RuntimeError("Name Box ref not found; title=" + repr(envelope.get("data", {}).get("surface", {}).get("title")) + " controls=" + repr(controls(block)[:40]) + " block=" + repr(block[:2000]))
                receipt, _ = await call("act", {"actions": [
                    {"op": "click", "ref": name_box["ref"]},
                    {"op": "type", "ref": name_box["ref"], "text": "A1\n", "replace": True},
                    {"op": "type", "text": "1\n2\n3\n=SUM(A1:A3)\n"},
                ], "detail": "full"})
                data = receipt.get("data", {})
                steps = data.get("steps", [])
                print(json.dumps({"mode": "calc", "steps": steps, "receipt": data}, ensure_ascii=True))
                # Reacquire the Name Box because its UIA label changes with the active cell.
                fresh, fresh_block = await call("snapshot", {"budget": 2400})
                fresh_box = next((item for item in controls(fresh_block) if is_name_box(item)), None)
                if not fresh_box: raise RuntimeError("Name Box missing after entry: " + repr(controls(fresh_block)[:40]))
                # Address A4 through the Name Box and read the current formula-bar evidence.
                cell_receipt, cell_block = await call("act", {"actions": [
                    {"op": "click", "ref": fresh_box["ref"]},
                    {"op": "type", "ref": fresh_box["ref"], "text": "A4", "replace": True, "submit": True},
                ], "detail": "full"})
                print(json.dumps({"mode": "calc-cell-readback", "receipt": cell_receipt.get("data", {}), "text": cell_block}, ensure_ascii=True))
                try:
                    from pywinauto import Desktop
                    inspected = []
                    for window in Desktop(backend="uia").windows():
                        title = str(window.window_text() or "")
                        if "libreoffice" not in title.casefold() and "spreadsheet" not in title.casefold(): continue
                        for control in window.descendants():
                            info = control.element_info
                            label = str(control.window_text() or getattr(info, "name", "") or "")
                            role = str(getattr(info, "control_type", "") or "")
                            key = label.casefold()
                            if any(word in key for word in ("formula", "input line", "name box")) or role.casefold() in {"edit", "combobox"}:
                                try: value = str(control.iface_value.CurrentValue)
                                except Exception: value = None
                                inspected.append({"role": role, "label": label, "value": value})
                    focused_info = None
                    try:
                        from pywinauto.uia_defines import IUIA
                        from pywinauto.uia_element_info import UIAElementInfo
                        element = IUIA().iuia.GetFocusedElement()
                        focused_info = {"role": UIAElementInfo(element).control_type, "name": UIAElementInfo(element).name} if element is not None else None
                    except Exception as focus_exc:
                        focused_info = {"error": type(focus_exc).__name__ + ": " + str(focus_exc)}
                    print(json.dumps({"mode": "calc-uia-inspection", "focused": focused_info, "controls": inspected[:30]}, ensure_ascii=True))
                except Exception as exc:
                    print(json.dumps({"mode": "calc-uia-inspection", "error": type(exc).__name__ + ": " + str(exc)}, ensure_ascii=True))
                ocr_result, ocr_block = await call("ocr", {})
                ocr_lines = ocr_result.get("data", {}).get("lines", [])
                grid_lines = [
                    {"text": str(line.get("text") or ""), "center": line.get("center")}
                    for line in ocr_lines
                    if isinstance(line, dict)
                    and str(line.get("text") or "").strip() in {"1", "2", "3", "6", "=SUM(A1:A3)"}
                    and isinstance(line.get("center"), list)
                    and len(line["center"]) == 2
                    and int(line["center"][1]) > 120
                ]
                for raw_line in ocr_block.splitlines():
                    match = re.match(r'^"((?:\\.|[^"\\])*)" @(-?\d+),(-?\d+)$', raw_line)
                    if not match:
                        continue
                    text = json.loads('"' + match.group(1) + '"').strip()
                    y = int(match.group(3))
                    if text in {"1", "2", "3", "6", "=SUM(A1:A3)"} and y > 120:
                        grid_lines.append({"text": text, "center": [int(match.group(2)), y]})
                print(json.dumps({"mode": "calc-cell-ocr", "address": "A4", "candidate_grid_lines": grid_lines}, ensure_ascii=True))
                check, check_block = await call("snapshot", {"budget": 2400})
                check_controls = controls(check_block)
                grid = next((item for item in check_controls if item.get("role") in {"textbox", "document", "grid"} and "spreadsheets" in str(item.get("label") or "").casefold()), None)
                if grid:
                    cell_text, _ = await call("act", {"action": {"op": "read_text", "ref": grid["ref"]}})
                    cell_data = cell_text.get("data", {})
                    cell_value = cell_data.get("text", cell_data.get("value")) if isinstance(cell_data, dict) else None
                    print(json.dumps({"mode": "calc-cell-read-text", "address": "A4", "value": str(cell_value)[:120] if cell_value is not None else None,
                                      "status": cell_data.get("status") if isinstance(cell_data, dict) else None}, ensure_ascii=True))
                print(json.dumps({"mode": "calc-cell", "active_address": next((item.get("label") for item in check_controls if item.get("role") == "combobox" and "cell navigator" in str(item.get("hint") or "").casefold()), None)}, ensure_ascii=True))
                await call("act", {"action": {"op": "key", "chord": "ALT+F4"}})
                close, close_block = await call("snapshot", {"budget": 1200})
                dont_save = next((item for item in controls(close_block) if str(item.get("label", "")).casefold().startswith(("don't save", "don’t save", "discard"))), None)
                if not dont_save:
                    discarded, discarded_block = await call("find", {"text": "Discard"})
                    discard_matches = [*controls(discarded_block), *(discarded.get("data", {}).get("matches", []) if isinstance(discarded.get("data", {}).get("matches"), list) else [])]
                    dont_save = next((item for item in discard_matches if str(item.get("label", "")).casefold().startswith(("don't save", "don’t save", "discard"))), None)
                if dont_save: await call("act", {"action": {"op": "click", "ref": dont_save["ref"]}})
                print(json.dumps({"mode": "calc-close", "title": close.get("data", {}).get("surface", {}).get("title"), "discard_clicked": bool(dont_save), "controls": controls(close_block)}, ensure_ascii=True))
            elif MODE == "vlc":
                envelope, block = await call("snapshot", {})
                current_title = str(envelope.get("data", {}).get("surface", {}).get("title") or "")
                if "privacy and network access policy" in current_title.casefold():
                    continue_button = next((item for item in controls(block) if "continue" in str(item.get("label", "")).casefold()), None)
                    if not continue_button:
                        found, found_block = await call("find", {"text": "Continue"})
                        candidates = [*controls(found_block), *(found.get("data", {}).get("matches", []) if isinstance(found.get("data", {}).get("matches"), list) else [])]
                        continue_button = next((item for item in candidates if "continue" in str(item.get("label", "")).casefold()), None)
                    if not continue_button:
                        raise RuntimeError("VLC privacy dialog did not expose Continue")
                    await call("act", {"action": {"op": "click", "ref": continue_button["ref"]}})
                    envelope, block = await call("snapshot", {})
                await call("act", {"action": {"op": "key", "chord": "CTRL+P"}})
                envelope, block = await call("snapshot", {})
                items = controls(block)
                names = [str(item.get("label") or "") for item in items]
                try:
                    located, located_block = await call("find", {"text": "Continue playback"})
                    continuation = [*controls(located_block), *(located.get("data", {}).get("matches", []) if isinstance(located.get("data", {}).get("matches"), list) else [])]
                except Exception as exc:
                    continuation = [{"error": type(exc).__name__ + ": " + str(exc)}]
                print(json.dumps({"mode": "vlc", "title": envelope.get("data", {}).get("surface", {}).get("title"), "visible_controls": names,
                                  "continue_playback_visible": any("continue playback" in name.casefold() for name in names),
                                  "continue_playback_find": continuation, "budget": envelope.get("data", {}).get("budget"),
                                  "omitted": envelope.get("data", {}).get("omitted"), "text_block": block}, ensure_ascii=True))
                interface, interface_block = await call("find", {"text": "Interface"})
                interface_candidates = [*controls(interface_block), *(interface.get("data", {}).get("matches", []) if isinstance(interface.get("data", {}).get("matches"), list) else [])]
                interface_item = next((item for item in interface_candidates if str(item.get("label") or "").casefold() == "interface" and item.get("ref")), None)
                if interface_item:
                    await call("act", {"action": {"op": "click", "ref": interface_item["ref"]}})
                    interface_snapshot, interface_text = await call("snapshot", {})
                    interface_controls = controls(interface_text)
                    print(json.dumps({"mode": "vlc-interface", "title": interface_snapshot.get("data", {}).get("surface", {}).get("title"),
                                      "visible_controls": [str(item.get("label") or "") for item in interface_controls],
                                      "continue_playback_visible": any("continue playback" in str(item.get("label") or "").casefold() for item in interface_controls),
                                      "budget": interface_snapshot.get("data", {}).get("budget"),
                                      "omitted": interface_snapshot.get("data", {}).get("omitted")}, ensure_ascii=True))
                await call("act", {"action": {"op": "key", "chord": "ESC"}})
            else:
                # Create a unique disposable probe value, then exercise the UIA context menu on that row.
                subprocess.run(["reg.exe", "add", r"HKCU\Software\TgProbe", "/f"], check=True, capture_output=True)
                subprocess.run(["reg.exe", "add", r"HKCU\Software\TgProbe", "/v", "TgProbeValue", "/t", "REG_SZ", "/d", "probe", "/f"], check=True, capture_output=True)
                await call("snapshot", {"budget": 2400})
                await call("open", {"destination": "Computer > HKEY_CURRENT_USER > Software > TgProbe"})
                value, value_block = await call("find", {"text": "TgProbeValue"})
                value_matches = [*controls(value_block), *(value.get("data", {}).get("matches", []) if isinstance(value.get("data", {}).get("matches"), list) else [])]
                value_row = next((item for item in value_matches if str(item.get("label") or "").casefold() == "tgprobevalue"), None)
                if not value_row: raise RuntimeError("probe value ref not found")
                menu, menu_block = await call("act", {"action": {"op": "context_menu", "ref": value_row["ref"]}, "detail": "full"})
                menu_items = menu.get("data", {}).get("menu_items", [])
                menu_names = [str(item.get("name") or "") if isinstance(item, dict) else str(item) for item in menu_items]
                if not any("modify" in name.casefold() for name in menu_names) and "modify" not in menu_block.casefold():
                    raise RuntimeError("Modify menu item missing: " + repr(menu_items) + " block=" + repr(menu_block[:1000]))
                modified, _ = await call("act", {"action": {"op": "context_menu", "ref": value_row["ref"], "path": ["Modify"]}, "detail": "full"})
                dialog, dialog_block = await call("snapshot", {"budget": 1800})
                title = dialog.get("data", {}).get("surface", {}).get("title")
                await call("act", {"action": {"op": "key", "chord": "ESC"}})
                cleanup = subprocess.run(["reg.exe", "delete", r"HKCU\Software\TgProbe", "/f"], capture_output=True, text=True)
                print(json.dumps({"mode": "regedit", "menu_items": menu_items, "modify_receipt": modified.get("data", {}),
                                  "dialog_title": title, "cleanup_rc": cleanup.returncode}, ensure_ascii=True))
                if cleanup.returncode != 0: raise RuntimeError("registry probe cleanup failed")

asyncio.run(main())
'''


def _host_main() -> int:
    parser = argparse.ArgumentParser(description="Verify selected Windows UIA behaviors in the VM")
    parser.add_argument("--vm-key", default="", help="SSH private key for the Windows VM")
    parser.add_argument("--dry-run", action="store_true", help="compile embedded guest code without VM access")
    parser.add_argument("--mode", choices=("calc", "vlc", "regedit", "all"), default="all")
    args = parser.parse_args()
    compile(GUEST_SOURCE, "<probe_h_acceptance_guest>", "exec")
    if args.dry_run:
        print("embedded guest script compiles")
        return 0
    from demo.winapps.tools import tool_spec
    from demo.winapps.vm import PYTHON_CANDIDATES, REMOTE_BENCH, REMOTE_TG, VMConfig, deploy, put, run_helper, run_interactive

    main = Path("/Users/nhestrompia/Projects/tiny-grounder")
    busy = main / "runs/windows/VM_BUSY.txt"
    lines = busy.read_text(encoding="utf-8").splitlines() if busy.exists() else []
    if not lines or lines[-1].strip() != "idle":
        print("VM_BUSY.txt must end in idle before running this probe", file=sys.stderr)
        return 2
    with busy.open("a", encoding="utf-8") as handle:
        handle.write("busy: luna-H\n")
        handle.flush()
        os.fsync(handle.fileno())
    try:
        vm = VMConfig.from_env_or_args(key=args.vm_key)
        deploy(vm, sync_tiny_source=True)
        guest = Path(__file__).with_suffix(".guest.py")
        guest.write_text(GUEST_SOURCE, encoding="utf-8")
        try:
            remote_script = REMOTE_BENCH + r"\probe_h_acceptance_guest.py"
            put(vm, guest, remote_script.replace("\\", "/"), timeout=30)
            launch = json.dumps(tool_spec("tiny-grounder").launch, ensure_ascii=False)
            tasks = [("calc", "v2-libreoffice-calc-sum"), ("vlc", "v2-vlc-two-prefs"), ("regedit", "dev-regedit-create-dword")]
            if args.mode != "all":
                tasks = [item for item in tasks if item[0] == args.mode]
            for mode, task in tasks:
                if mode == "regedit":
                    run_interactive(vm, "probe-h-regedit-pre-cleanup", {
                        "command": ["reg.exe", "delete", r"HKCU\Software\TgProbe", "/f"],
                        "cwd": REMOTE_BENCH,
                        "env": tool_spec("tiny-grounder").env,
                    }, timeout=15)
                prepared = run_helper(vm, "prepare", task, timeout=90)
                if not prepared.get("ok"):
                    raise RuntimeError(f"prepare {task} failed: {prepared}")
                job = run_interactive(vm, f"probe-h-{mode}", {
                    "command": [PYTHON_CANDIDATES[0], remote_script, launch, mode],
                    "cwd": REMOTE_BENCH,
                    "env": {**tool_spec("tiny-grounder").env, "PYTHONPATH": REMOTE_BENCH + r";" + REMOTE_TG},
                }, timeout=240)
                if mode == "regedit":
                    run_interactive(vm, "probe-h-regedit-cleanup", {
                        "command": ["reg.exe", "delete", r"HKCU\Software\TgProbe", "/f"],
                        "cwd": REMOTE_BENCH,
                        "env": tool_spec("tiny-grounder").env,
                    }, timeout=15)
                print(str(job.get("stdout") or ""))
                if job.get("stderr"):
                    print(str(job["stderr"]), file=sys.stderr)
                if int(job.get("returncode") or 0) != 0:
                    raise RuntimeError(f"{mode} probe failed: {job.get('stderr') or job.get('stdout')}")
            return 0
        finally:
            guest.unlink(missing_ok=True)
    finally:
        with busy.open("a", encoding="utf-8") as handle:
            handle.write("idle\n")
            handle.flush()
            os.fsync(handle.fileno())


if __name__ == "__main__":
    raise SystemExit(_host_main())
