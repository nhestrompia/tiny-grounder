#!/usr/bin/env python3
"""Measure common-dialog filename entry and selected-format behavior on the Windows VM."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


GUEST_SOURCE = r'''import asyncio, json, re, subprocess, sys, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

LAUNCH = json.loads(sys.argv[1])
MODE = sys.argv[2]
TARGET = r"C:\tg-scratch\winapps-state\v2-paint-resize\canvas-export.png"

def result_envelope(result):
    blocks = [str(getattr(block, "text", "")) for block in getattr(result, "content", []) if getattr(block, "type", None) == "text"]
    for index, block in enumerate(blocks):
        try:
            value = json.loads(block)
            if isinstance(value, dict): return value, "\n".join(blocks[index + 1:])
        except Exception: pass
    raise RuntimeError("tool result had no JSON envelope: " + repr(blocks[:1]))

def control_lines(block):
    out = []
    for line in str(block or "").splitlines():
        m = re.match(r'^(\S+) (\w+) ("(?:\\.|[^"\\])*")(?: (\{.*\}))?$', line)
        if not m: continue
        try:
            item = {"ref": m.group(1), "role": m.group(2), "label": json.loads(m.group(3))}
            if m.group(4): item.update(json.loads(m.group(4)))
            out.append(item)
        except Exception: pass
    return out

async def main():
    async with stdio_client(StdioServerParameters(command=LAUNCH[0], args=LAUNCH[1:], env=__import__("os").environ.copy())) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {item.name for item in (await session.list_tools()).tools}
            async def call(name, args):
                if name not in tools: raise RuntimeError("tool not advertised: " + name)
                envelope, block = result_envelope(await session.call_tool(name, args))
                if envelope.get("kind") == "error": raise RuntimeError(str(envelope.get("error")))
                return envelope, block

            await call("snapshot", {})
            await call("act", {"action": {"op": "key", "chord": "CTRL+SHIFT+S"}})
            envelope, block = await call("snapshot", {"budget": 2400})
            controls = control_lines(block)
            def labeled(prefix, roles):
                return next((item for item in controls if item["role"].casefold() in roles and str(item["label"]).casefold().rstrip(":").startswith(prefix.casefold())), None)
            filename = labeled("File name", {"textbox", "edit", "combobox"})
            type_field = labeled("Save as type", {"combobox"})
            save = next((item for item in controls if item["role"].casefold() == "button" and str(item["label"]).strip().casefold() == "save"), None)
            if not filename or not type_field or (MODE == "replace-click" and not save):
                raise RuntimeError("Save As controls absent: " + repr(controls[:30]))
            before_type = str(type_field.get("value") or type_field.get("selected_option") or "")
            try:
                readback, _ = await call("act", {"action": {"op": "read_text", "ref": type_field["ref"]}})
                before_type = str(readback.get("data", {}).get("text") or before_type)
            except Exception: pass
            if MODE == "type-enter":
                actions = [{"op": "type", "ref": filename["ref"], "text": TARGET, "replace": True}, {"op": "key", "chord": "ENTER"}]
            elif MODE == "replace-click":
                actions = [{"op": "replace_text", "ref": filename["ref"], "text": TARGET, "replace": True}, {"op": "click", "ref": save["ref"]}]
            else:
                actions = [{"op": "replace_text", "ref": filename["ref"], "text": TARGET, "replace": True}, {"op": "key", "chord": "ENTER"}]
            receipt, _ = await call("act", {"actions": actions, "detail": "full"})
            time.sleep(1.0)
            ps = "$p='" + TARGET.replace("'", "''") + "'; if(Test-Path -LiteralPath $p){$b=[IO.File]::ReadAllBytes($p); if($b.Length -ge 8){[BitConverter]::ToString($b[0..7]).Replace('-','')}else{'short:'+([BitConverter]::ToString($b).Replace('-',''))}}else{'missing'}"
            read = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=15)
            print(json.dumps({"mode": MODE, "save_as_type_before": before_type, "receipt": receipt.get("data", {}), "header8": read.stdout.strip(), "header_error": read.stderr.strip()}, ensure_ascii=True))

asyncio.run(main())
'''


def _host_main() -> int:
    parser = argparse.ArgumentParser(description="Measure Windows Save As type behavior")
    parser.add_argument("--vm-key", default="", help="SSH private key for the Windows VM")
    parser.add_argument("--dry-run", action="store_true", help="compile embedded guest code without VM access")
    parser.add_argument("--repeats", type=int, default=5, help="trials per method (default: 5)")
    args = parser.parse_args()
    if args.repeats < 1 or args.repeats > 5:
        parser.error("--repeats must be between 1 and 5")
    compile(GUEST_SOURCE, "<probe_save_type_guest>", "exec")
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
        local_guest = Path(__file__).with_suffix(".guest.py")
        local_guest.write_text(GUEST_SOURCE, encoding="utf-8")
        try:
            remote_script = REMOTE_BENCH + r"\probe_save_type_guest.py"
            put(vm, local_guest, remote_script.replace("\\", "/"), timeout=30)
            launch = json.dumps(tool_spec("tiny-grounder").launch, ensure_ascii=False)
            records = []
            for mode in ("replace-enter", "type-enter", "replace-click"):
                for repeat in range(args.repeats):
                    prepared = run_helper(vm, "prepare", "v2-paint-resize-canvas", timeout=90)
                    if not prepared.get("ok"):
                        raise RuntimeError("prepare failed: " + str(prepared))
                    job = run_interactive(vm, f"probe-save-type-{mode}-{repeat}", {
                        "command": [PYTHON_CANDIDATES[0], remote_script, launch, mode],
                        "cwd": REMOTE_BENCH,
                        "env": {**tool_spec("tiny-grounder").env, "PYTHONPATH": REMOTE_BENCH + r";" + REMOTE_TG},
                    }, timeout=180)
                    stdout = str(job.get("stdout") or "")
                    row = next((line for line in reversed(stdout.splitlines()) if line.strip().startswith("{")), "")
                    try:
                        record = json.loads(row)
                    except json.JSONDecodeError:
                        raise RuntimeError(f"probe trial failed {mode} #{repeat}: {stdout[-2000:]} {job.get('stderr','')}")
                    records.append(record)
                    print(json.dumps(record, ensure_ascii=True))
            print("mode\ttrial\tsave_as_type\theader8")
            for index, row in enumerate(records):
                print(f"{row['mode']}\t{index % args.repeats + 1}\t{row['save_as_type_before']}\t{row['header8']}")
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
