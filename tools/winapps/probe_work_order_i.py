#!/usr/bin/env python3
"""Measure the Work Order I Windows UIA paths through the public MCP server."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


GUEST_SOURCE = r'''import asyncio, json, os, re, sys, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

LAUNCH = json.loads(sys.argv[1])
MODE = sys.argv[2]
LOG_PATH = sys.argv[3]

def parse_result(result):
    blocks = [str(getattr(block, "text", "")) for block in getattr(result, "content", []) if getattr(block, "type", None) == "text"]
    for index, block in enumerate(blocks):
        try:
            value = json.loads(block)
            if isinstance(value, dict): return value, "\n".join(blocks[index + 1:])
        except Exception: pass
    raise RuntimeError("tool result had no JSON envelope: " + repr(blocks[:1]))

def controls(block):
    output = []
    for line in str(block or "").splitlines():
        match = re.match(r'^(\S+) (\w+) ("(?:\\.|[^"\\])*")(?: (\{.*\}))?$', line)
        if not match: continue
        if not re.fullmatch(r"(?:u\d{2}:\w+|uia-\d+:r\d+:uia-[\w-]+)", match.group(1)): continue
        try:
            item = {"ref": match.group(1), "role": match.group(2), "label": json.loads(match.group(3))}
            if match.group(4): item.update(json.loads(match.group(4)))
            output.append(item)
        except Exception: pass
    return output

def match_ref(envelope, block, text):
    wanted = str(text).casefold()
    data = envelope.get("data", {}) if isinstance(envelope, dict) else {}
    for key in ("matches", "results"):
        values = data.get(key, []) if isinstance(data, dict) else []
        for item in values if isinstance(values, list) else []:
            if not isinstance(item, dict): continue
            label = str(item.get("label") or item.get("name") or item.get("text") or "")
            if wanted in label.casefold() and item.get("ref"):
                return item
    return next((item for item in controls(block) if wanted in str(item.get("label", "")).casefold()), None)

async def main():
    os.environ["PYTHONUTF8"] = "1"
    async with stdio_client(StdioServerParameters(command=LAUNCH[0], args=LAUNCH[1:], env=os.environ.copy())) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            advertised = {item.name for item in (await session.list_tools()).tools}
            async def call(name, args, label):
                if name not in advertised: raise RuntimeError("tool not advertised: " + name)
                started = time.monotonic()
                result = await session.call_tool(name, args)
                elapsed_ms = round((time.monotonic() - started) * 1000, 1)
                envelope, block = parse_result(result)
                print(json.dumps({"step": label, "client_ms": elapsed_ms, "receipt": envelope.get("data", {})}, ensure_ascii=False))
                if block: print(block)
                if envelope.get("kind") == "error": raise RuntimeError(label + ": " + str(envelope.get("error")))
                return envelope, block

            initial, _ = await call("snapshot", {}, "initial")
            registry_surface = None
            if MODE == "regedit":
                windows = initial.get("data", {}).get("windows", []) if isinstance(initial.get("data"), dict) else []
                registry_surface = next((item.get("surface") for item in windows if isinstance(item, dict) and "registry editor" in str(item.get("title") or "").casefold()), None)
                if registry_surface:
                    await call("snapshot", {"surface": registry_surface}, "registry-editor-controls")
            if MODE == "taskmgr":
                _snapshot, block = await call("snapshot", {}, "task-manager-controls")
                details = next((item for item in controls(block) if str(item.get("label", "")).casefold() == "details"), None)
                if details: await call("act", {"action": {"op": "click", "ref": details["ref"]}}, "open-details-view")
                await call("snapshot", {"budget": 2400}, "details-state")
                _found, block = await call("find", {"text": "bench-worker"}, "find-process")
                target = match_ref(_found, block, "bench-worker")
                if target is not None:
                    await call("act", {"action": {"op": "click", "ref": target["ref"]}}, "select-process-row")
                else:
                    print("FIND_REF_MISSING: bench-worker row was not exposed; continuing only with safe list-area timing")
                await call("screenshot", {"max_side": 600}, "screenshot")
                # This point is inside the process-list area, away from the top-right End task control.
                await call("act", {"action": {"op": "click_at", "x": 300, "y": 160}}, "click-at-process-list")
            elif MODE == "eventviewer":
                _found, block = await call("find", {"text": "Windows Logs"}, "find-windows-logs")
                logs_node = match_ref(_found, block, "Windows Logs")
                if logs_node:
                    await call("act", {"action": {"op": "expand", "ref": logs_node["ref"], "expanded": True}}, "expand-windows-logs")
                await call("snapshot", {}, "expanded-navigation")
                _found, block = await call("find", {"text": "Application"}, "find-application")
                target = match_ref(_found, block, "Application")
                if target is None: raise RuntimeError("Application node not found")
                app_role = target.get("role", "").casefold()
                if app_role in {"option", "treeitem", "row"}:
                    await call("act", {"action": {"op": "select", "ref": target["ref"]}}, "select-application")
                    if app_role == "row": await call("act", {"action": {"op": "click", "ref": target["ref"], "clicks": 2}}, "open-application-log")
                else:
                    await call("act", {"action": {"op": "click", "ref": target["ref"]}}, "select-application")
                snapshot, _ = await call("snapshot", {}, "application-state")
                await call("screenshot", {"max_side": 600}, "screenshot")
                await call("act", {"action": {"op": "click_at", "x": 420, "y": 220}}, "click-at-event-list")
                _found, block = await call("find", {"text": "BenchOrbit"}, "find-event-source")
                row = match_ref(_found, block, "BenchOrbit")
                if row: await call("act", {"action": {"op": "read_text", "ref": row["ref"]}}, "read-event-row")
                collections = snapshot.get("data", {}).get("collections", []) if isinstance(snapshot.get("data"), dict) else []
                event_collection = next((item.get("handle") for item in collections if isinstance(item, dict) and int(item.get("coverage", {}).get("seen", 0) or 0) > 5), None) or "C2"
                if event_collection: await call("read_rows", {"collection": event_collection, "limit": 3}, "event-read-rows")
            elif MODE == "explorer":
                await call("act", {"action": {"op": "new_folder", "name": "sortie-out"}}, "create-destination")
                await call("act", {"action": {"op": "move_files", "names": ["sortie-alpha.txt", "sortie-beta.txt", "sortie-gamma.txt"], "destination": "sortie-out"}}, "move-three-files")
            elif MODE == "regedit":
                for label in ("HKEY_CURRENT_USER", "Software"):
                    _found, block = await call("find", {"text": label, **({"surface": registry_surface} if registry_surface else {})}, f"find-{label.casefold().replace(' ', '-')}")
                    target = match_ref(_found, block, label)
                    if target is None: raise RuntimeError(label + " registry node has no ref")
                    await call("act", {"action": {"op": "expand", "ref": target["ref"], "expanded": True, **({"surface": registry_surface} if registry_surface else {})}}, f"expand-{label.casefold().replace(' ', '-')}")
                snapshot, _ = await call("snapshot", {**({"surface": registry_surface} if registry_surface else {})}, "software-state")
                collections = snapshot.get("data", {}).get("collections", []) if isinstance(snapshot.get("data"), dict) else []
                # The final collection is the right-hand value pane; the preceding tree can
                # contain dozens of registry keys and is not the slow small-value-list case.
                collection = next((item.get("handle") for item in reversed(collections) if isinstance(item, dict)), "C2")
                await call("read_rows", {"collection": collection, "limit": 60, **({"surface": registry_surface} if registry_surface else {})}, "registry-read-rows")
            else:
                raise RuntimeError("unknown probe mode")

    try:
        with open(LOG_PATH, "r", encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle if line.strip()]
        print("SERVER_LOG=" + json.dumps([row for row in rows if row.get("type") == "call"], ensure_ascii=False))
    except Exception as exc:
        print("SERVER_LOG_ERROR=" + repr(exc))

asyncio.run(main())
'''


def _host_main() -> int:
    parser = argparse.ArgumentParser(description="Measure bounded UIA calls on the Windows VM")
    parser.add_argument("--vm-key", default="", help="SSH private key for the Windows VM")
    parser.add_argument("--dry-run", action="store_true", help="compile embedded guest code without VM access")
    parser.add_argument("--mode", choices=("taskmgr", "eventviewer", "explorer", "regedit", "all"), default="all")
    args = parser.parse_args()
    compile(GUEST_SOURCE, "<probe_work_order_i_guest>", "exec")
    if args.dry_run:
        print("embedded guest script compiles")
        return 0

    from demo.winapps.tools import tool_spec
    from demo.winapps.vm import PYTHON_CANDIDATES, REMOTE_BENCH, VMConfig, deploy, put, run_helper, run_interactive

    main = Path("/Users/nhestrompia/Projects/tiny-grounder")
    busy = main / "runs/windows/VM_BUSY.txt"
    lines = busy.read_text(encoding="utf-8").splitlines() if busy.exists() else []
    if not lines or lines[-1].strip() != "idle":
        print("VM_BUSY.txt must end in idle before running this probe", file=sys.stderr)
        return 2
    with busy.open("a", encoding="utf-8") as handle:
        handle.write("busy: luna-I\n")
        handle.flush()
        os.fsync(handle.fileno())
    try:
        vm = VMConfig.from_env_or_args(key=args.vm_key)
        deploy(vm, sync_tiny_source=True)
        local_guest = Path(__file__).with_suffix(".guest.py")
        local_guest.write_text(GUEST_SOURCE, encoding="utf-8")
        try:
            remote_script = REMOTE_BENCH + r"\probe_work_order_i_guest.py"
            put(vm, local_guest, remote_script.replace("\\", "/"), timeout=30)
            cases = [
                ("taskmgr", "v2-taskmgr-end-worker"),
                ("eventviewer", "v2-eventviewer-event-id"),
                ("explorer", "v2-explorer-move-three"),
                ("regedit", "dev-regedit-create-dword"),
            ]
            if args.mode != "all": cases = [item for item in cases if item[0] == args.mode]
            for mode, task_id in cases:
                prepared = run_helper(vm, "prepare", task_id, timeout=90)
                if not prepared.get("ok"):
                    raise RuntimeError(f"prepare {task_id} failed: {prepared}")
                server_log = REMOTE_BENCH + rf"\probe-{mode}-{time.time_ns()}.server.jsonl"
                launch = [*tool_spec("tiny-grounder").launch, "--log", server_log, "--task-id", "probe-work-order-i", "--goal", "Measure UIA call latency", "--check", '{"url_regex":"."}', "--max-calls", "20"]
                job = run_interactive(vm, f"probe-work-order-i-{mode}", {
                    "command": [PYTHON_CANDIDATES[0], remote_script, json.dumps(launch, ensure_ascii=False), mode, server_log],
                    "cwd": REMOTE_BENCH,
                    "env": {**tool_spec("tiny-grounder").env, "PYTHONPATH": REMOTE_BENCH + r";" + r"C:\tg"},
                }, timeout=240)
                print(str(job.get("stdout") or ""))
                if job.get("stderr"):
                    print(str(job["stderr"]), file=sys.stderr)
                if int(job.get("returncode") or 0) != 0:
                    raise RuntimeError(f"{mode} probe failed: {job.get('stderr') or job.get('stdout')}")
                if mode == "explorer":
                    restored = run_helper(vm, "prepare", task_id, timeout=90)
                    if not restored.get("ok"):
                        raise RuntimeError(f"restore after Explorer move failed: {restored}")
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
