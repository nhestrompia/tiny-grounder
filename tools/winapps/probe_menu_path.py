#!/usr/bin/env python3
"""Probe one-call Windows Registry Editor context and menu paths through the public MCP server."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


GUEST_SOURCE = r'''import asyncio, atexit, json, subprocess, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

LAUNCH = json.loads(sys.argv[1])
cleanup_done = False
cleanup_returncode = None

def cleanup():
    global cleanup_done, cleanup_returncode
    if cleanup_done: return
    cleanup_done = True
    result = subprocess.run(["reg.exe", "delete", r"HKCU\Software\TgProbeKey", "/f"], capture_output=True, text=True)
    cleanup_returncode = result.returncode
    print(json.dumps({"step": "cleanup", "returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}, ensure_ascii=False))

atexit.register(cleanup)

def text_blocks(result):
    out = []
    for block in getattr(result, "content", []):
        if getattr(block, "type", None) == "text": out.append(str(getattr(block, "text", "")))
    return out

def parse_result(result):
    blocks = text_blocks(result)
    for index, block in enumerate(blocks):
        try:
            value = json.loads(block)
            if isinstance(value, dict): return value, "\n".join(blocks[index + 1:])
        except Exception: pass
    return {}, "\n".join(blocks)

import re
def block_items(block):
    out = []
    for line in str(block or "").splitlines():
        m = re.match(r'^(u\d\d:\w+) (\w+) (".*?")', line)
        if m:
            try: label = json.loads(m.group(3))
            except Exception: continue
            out.append({"ref": m.group(1), "role": m.group(2), "label": label})
    return out

def rows(envelope, section):
    value = envelope.get("data", {}).get(section, [])
    return value if isinstance(value, list) else []

async def main():
    async with stdio_client(StdioServerParameters(command=LAUNCH[0], args=LAUNCH[1:], env=__import__("os").environ.copy())) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            advertised = {tool.name for tool in (await session.list_tools()).tools}
            async def call(tool, args, label):
                if tool not in advertised: raise RuntimeError("tool not advertised: " + tool)
                result = await session.call_tool(tool, args)
                envelope, block = parse_result(result)
                print(json.dumps({"step": label, "receipt": envelope}, ensure_ascii=False))
                if block: print(block)
                if envelope.get("error"): raise RuntimeError(label + ": " + str(envelope["error"]))
                return envelope, block

            await call("snapshot", {}, "initial")
            hkcu, hkcu_block = await call("find", {"text": "HKEY_CURRENT_USER"}, "find-hkcu")
            hkcu_item = next((item for item in block_items(hkcu_block) if str(item.get("label", "")) == "HKEY_CURRENT_USER"), None)
            if hkcu_item and hkcu_item.get("ref"):
                await call("act", {"action": {"op": "expand", "ref": hkcu_item["ref"]}}, "expand-hkcu")
            found, found_block = await call("find", {"text": "Software"}, "find-software")
            matches = block_items(found_block)
            software = next((item for item in matches if str(item.get("label", "")).casefold() == "software" and "tree" in str(item.get("role", "")).casefold()), None)
            if software is None:
                software = next((item for item in matches if str(item.get("label", "")).casefold() == "software"), None)
            if software is None or not software.get("ref"):
                raise RuntimeError("HKCU Software tree item not found")
            software_ref = software["ref"]
            await call("act", {"action": {"op": "select", "ref": software_ref}}, "select-hkcu-software")
            await call("act", {"actions": [
                {"op": "context_menu", "ref": software_ref, "path": ["New", "Key"]},
                {"op": "type", "text": "TgProbeKey", "submit": True},
            ]}, "create-key")
            query = subprocess.run(["reg.exe", "query", r"HKCU\Software\TgProbeKey"], capture_output=True, text=True)
            print(json.dumps({"step": "verify-key", "returncode": query.returncode, "stdout": query.stdout, "stderr": query.stderr}, ensure_ascii=False))
            if query.returncode != 0: raise RuntimeError("reg query did not find TgProbeKey")
            await call("act", {"actions": [
                {"op": "menu", "path": ["Edit", "New", "String Value"]},
                {"op": "type", "text": "TgProbeVal", "submit": True},
            ]}, "create-string-value")
            value_query = subprocess.run(["reg.exe", "query", r"HKCU\Software\TgProbeKey"], capture_output=True, text=True)
            print(json.dumps({"step": "verify-value", "returncode": value_query.returncode, "stdout": value_query.stdout, "stderr": value_query.stderr}, ensure_ascii=False))
            if value_query.returncode != 0 or "TgProbeVal" not in value_query.stdout:
                raise RuntimeError("reg query did not find TgProbeVal")
            refreshed, refreshed_block = await call("snapshot", {}, "find-value-surface")
            controls = block_items(refreshed_block)
            value_match = next((item for item in controls if str(item.get("label", "")).casefold() == "tgprobeval"), None)
            if value_match is None:
                value_find, value_block = await call("find", {"text": "TgProbeVal"}, "find-value")
                value_match = next((item for item in block_items(value_block) if str(item.get("label", "")).casefold() == "tgprobeval"), None)
            if value_match is None or not value_match.get("ref"): raise RuntimeError("probe value row not found")
            menu, block = await call("act", {"action": {"op": "context_menu", "ref": value_match["ref"]}}, "inspect-value-context-menu")
            print(json.dumps({"step": "menu-items", "menu_items": menu.get("data", {}).get("menu_items"), "block": block}, ensure_ascii=False))
            cleanup()
            if cleanup_returncode != 0: raise RuntimeError("registry probe cleanup failed")

asyncio.run(main())
'''


def _host_main() -> int:
    parser = argparse.ArgumentParser(description="Probe Windows one-call menu paths through tiny-grounder")
    parser.add_argument("--vm-key", default="", help="SSH private key for the Windows VM")
    parser.add_argument("--dry-run", action="store_true", help="compile embedded guest code without VM access")
    args = parser.parse_args()
    compile(GUEST_SOURCE, "<probe_menu_path_guest>", "exec")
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
        handle.write("busy: probe-menu-path\n")
        handle.flush()
        os.fsync(handle.fileno())
    try:
        vm = VMConfig.from_env_or_args(key=args.vm_key)
        prepared = run_helper(vm, "prepare", "dev-regedit-create-dword", timeout=90)
        if not prepared.get("ok"):
            print(json.dumps({"prepare": prepared}, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
        local_guest = Path(__file__).with_suffix(".guest.py")
        local_guest.write_text(GUEST_SOURCE, encoding="utf-8")
        try:
            remote_script = REMOTE_BENCH + r"\probe_menu_path_guest.py"
            put(vm, local_guest, remote_script.replace("\\", "/"), timeout=30)
            launch = json.dumps(tool_spec("tiny-grounder").launch, ensure_ascii=False)
            job = run_interactive(vm, "probe-menu-path", {
                "command": [PYTHON_CANDIDATES[0], remote_script, launch],
                "cwd": REMOTE_BENCH,
                "env": {**tool_spec("tiny-grounder").env, "PYTHONPATH": REMOTE_BENCH + r";" + REMOTE_TG},
            }, timeout=240)
            print(str(job.get("stdout") or ""))
            if job.get("stderr"):
                print(str(job["stderr"]), file=sys.stderr)
            return int(job.get("returncode") or 0)
        finally:
            local_guest.unlink(missing_ok=True)
    finally:
        with busy.open("a", encoding="utf-8") as handle:
            handle.write("idle\n")
            handle.flush()
            os.fsync(handle.fileno())


if __name__ == "__main__":
    raise SystemExit(_host_main())
