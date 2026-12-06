"""Scripted no-agent verification of the six WebArena compare arms.

This starts exactly the stdio server argv cli_bench gives the agent CLI, initializes MCP, lists tools, performs two or
three read/navigate probes, terminates through done(answer), and then asks the official WebArena evaluator to consume
HARs converted from the incremental network traces. It never invokes an agent CLI or a model API.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from demo.browser import load_tasks
from demo.cli_bench import GROUNDER_MCP_CONFIG, grounder_mcp_tools, server_argv
from demo.competitor_specs import COMPETITOR_HINTS, competitor_tools
from tools.webarena_smoke16 import ensure_state_clean

REPO = Path(__file__).resolve().parent.parent
COMPARE = REPO / "runs/webarena/compare"
TASKS_FILE = COMPARE / "tasks.yaml"
VERIFY_JSON = COMPARE / "verify.json"
WORK = COMPARE / "verify-work"
ARMS = ("grounder", "pw-mcp", "pw-mcp-compact", "agent-browser", "wdio-mcp", "cdt-mcp")
CONFIG = {"grounder": GROUNDER_MCP_CONFIG}
ANSWER = json.dumps({"task_type": "RETRIEVE", "status": "SUCCESS", "retrieved_data": [], "error_details": None},
                    separators=(",", ":"))
PROBE_URL = "http://localhost:7770/catalogsearch/result/?q=bag"


def text_of(result) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content if getattr(block, "type", "") == "text")


async def call(session: ClientSession, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await session.call_tool(name, args or {})
    return {"tool": name, "args": args or {}, "is_error": bool(result.isError), "text": text_of(result)}


def evidence_calls(arm: str, page_id: int | None = None) -> list[tuple[str, dict[str, Any]]]:
    if arm == "grounder":
        return [("open", {"destination": PROBE_URL}), ("snapshot", {}), ("find", {"text": "Search"})]
    if arm in {"pw-mcp", "pw-mcp-compact"}:
        snapshot_args = {"depth": 3} if arm == "pw-mcp-compact" else {}
        return [("browser_navigate", {"url": PROBE_URL}), ("browser_snapshot", snapshot_args),
                ("browser_find", {"text": "Search"})]
    if arm == "agent-browser":
        return [("agent_browser_open", {"url": PROBE_URL}), ("agent_browser_snapshot", {}), ("agent_browser_get_url", {})]
    if arm == "wdio-mcp":
        return [("navigate", {"url": PROBE_URL}), ("snapshot", {}), ("get_tabs", {})]
    if arm == "cdt-mcp":
        assert page_id is not None
        return [("navigate_page", {"pageId": page_id, "type": "url", "url": PROBE_URL}),
                ("take_snapshot", {"pageId": page_id}), ("list_network_requests", {"pageId": page_id, "pageSize": 3})]
    raise ValueError(arm)


def expected_tools(arm: str) -> set[str]:
    if arm == "grounder":
        return set(grounder_mcp_tools("small", "off"))
    return set(competitor_tools(arm))


async def verify_arm(arm: str, task) -> dict[str, Any]:
    ensure_state_clean()
    logs = WORK / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    server_log = (logs / f"{arm}.server.jsonl").resolve()
    config = CONFIG.get(arm, arm)
    argv = server_argv(task, config, "exact", (REPO / "dist/s-s0").resolve(), server_log, 20, True, None,
                       "stub", "rules", "small", "none", "off")
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    params = StdioServerParameters(command=argv[0], args=argv[1:], cwd=str(REPO), env=env)
    started = time.perf_counter()
    receipt: dict[str, Any] = {"arm": arm, "config": config, "task": task.id, "ok": False, "calls": []}
    try:
        async with asyncio.timeout(150):
            async with stdio_client(params) as streams:
                async with ClientSession(*streams) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    names = [tool.name for tool in listed.tools]
                    receipt["tool_count"] = len(names)
                    receipt["tools_exact"] = set(names) == expected_tools(arm)
                    receipt["missing_tools"] = sorted(expected_tools(arm) - set(names))
                    receipt["unexpected_tools"] = sorted(set(names) - expected_tools(arm))
                    receipt["tools"] = names
                    page_id = None
                    if arm == "cdt-mcp":
                        pages = await call(session, "list_pages", {})
                        receipt["calls"].append({**pages, "text": pages["text"][:500]})
                        match = re.search(r"(?m)^(\d+):", pages["text"])
                        if pages["is_error"] or not match:
                            raise RuntimeError(f"cdt list_pages failed: {pages['text'][:300]}")
                        page_id = int(match.group(1))
                    for name, args in evidence_calls(arm, page_id):
                        item = await call(session, name, args)
                        receipt["calls"].append({**item, "text": item["text"][:700]})
                        if item["is_error"]:
                            raise RuntimeError(f"{name} failed: {item['text'][:300]}")
                    done = await call(session, "done", {"answer": ANSWER})
                    receipt["done"] = {**done, "text": done["text"][:500]}
                    if done["is_error"]:
                        raise RuntimeError(f"done failed: {done['text'][:300]}")
            # Give the server's stdin-EOF shutdown a moment to flush summary/network state before the trace is scored.
            await asyncio.sleep(0.4)
    except Exception as exc:
        receipt["error"] = str(exc)
        return receipt
    receipt["seconds"] = round(time.perf_counter() - started, 2)
    net = logs / f"{arm}.net.jsonl"
    receipt["net_entries"] = sum(1 for line in net.read_text().splitlines() if line.strip()) if net.exists() else 0
    receipt["server_log"] = f"verify-work/logs/{arm}.server.jsonl"
    receipt["ready"] = any('"type": "ready"' in line or '"type":"ready"' in line
                         for line in server_log.read_text(errors="ignore").splitlines()) if server_log.exists() else False
    # A minimal cli_bench-shaped record is enough for tools.webarena score; the answer intentionally need not be right.
    record = {"run_id": arm, "launch_id": arm, "agent": "scripted-verify", "agent_kind": "script", "model": "none",
              "config": config, "arm": arm, "task_id": task.id, "task": task.id, "site": task.site, "repeat": 0,
              "success": False, "answer": ANSWER, "final_url": PROBE_URL, "wall_seconds": receipt["seconds"],
              "tool_calls": len(receipt["calls"]) + 1, "mcp_ready": receipt["ready"]}
    (logs / f"{arm}.json").write_text(json.dumps(record), encoding="utf-8")
    receipt["ok"] = bool(receipt["ready"] and receipt["tools_exact"] and receipt["net_entries"] > 0)
    return receipt


async def run_verification() -> dict[str, Any]:
    if WORK.exists():
        shutil.rmtree(WORK)
    (WORK / "logs").mkdir(parents=True)
    task = next(t for t in load_tasks(TASKS_FILE) if t.id == "wa-387" and t.site == "shopping")
    arms = []
    for arm in ARMS:
        arms.append(await verify_arm(arm, task))
    score = subprocess.run([sys.executable, "-m", "tools.webarena", "score", str(WORK)], cwd=REPO,
                           capture_output=True, text=True)
    scorer_rows = {}
    scores_path = WORK / "scores.jsonl"
    if scores_path.exists():
        scorer_rows = {row["run"]: row for row in (json.loads(line) for line in scores_path.read_text().splitlines())}
    for row in arms:
        scored = scorer_rows.get(row["arm"], {})
        row["har"] = bool(scored.get("har"))
        row["scorer_status"] = scored.get("status", "scorer_failed")
        row["scorer_accepted"] = bool(score.returncode == 0 and scored.get("har") and not str(scored.get("status", "")).startswith("eval_error"))
        row["ok"] = bool(row["ok"] and row["scorer_accepted"])
    return {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "task": task.id,
            "probe_url": PROBE_URL, "scorer_returncode": score.returncode,
            "scorer_stdout": score.stdout.strip()[-500:], "scorer_stderr": score.stderr.strip()[-500:],
            "arms": arms, "ok": bool(score.returncode == 0 and all(row["ok"] for row in arms))}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    result = asyncio.run(run_verification())
    VERIFY_JSON.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {VERIFY_JSON.relative_to(REPO)} ok={result['ok']}")
    for row in result["arms"]:
        print(f"{row['arm']}: ok={row['ok']} tools={row.get('tool_count')} exact={row.get('tools_exact')} "
              f"entries={row.get('net_entries')} scorer={row.get('scorer_status')}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
