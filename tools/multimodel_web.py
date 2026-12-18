"""Run the WebArena DEV matrix with at most two active agent sessions."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from demo import cli_bench as bench
from demo.browser import load_tasks
from tools.devin_agent import NO_FINAL_ANSWER, cli_error, parse_devin, rate_limited, retry_delay

MODELS = ("claude-haiku-5-5-low", "gpt-6-1-terra-low-priority", "gpt-6-luna-low-priority", "gemini-3-8-flash-low")
ARMS = ("grounder", "pw-mcp", "pw-mcp-compact", "agent-browser", "wdio-mcp", "cdt-mcp")


def archive(record: Path, launch: str, reason: str) -> None:
    """Keep attempts separate even when one cell hits the limit more than once."""
    logs = record.parent
    target = logs.parent / reason / launch
    target.mkdir(parents=True, exist_ok=True)
    for path in [*logs.glob(launch + ".*"), record.with_suffix(".har"), record]:
        if path.exists():
            path.rename(target / path.name)


def problem(row: dict, logs: Path) -> str:
    stderr = logs / (row["launch_id"] + ".agent.stderr")
    if not row.get("cli_error") and stderr.exists():
        row["cli_error"] = cli_error(stderr.read_text())
    if rate_limited(row):
        return "limited"
    if not row.get("mcp_ready"):
        return "cold-start"
    if row.get("foreign_tools") or row.get("agent_error") not in (None, "", NO_FINAL_ANSWER):
        raise RuntimeError(f"Check agent isolation or export for {row['launch_id']}")
    return ""


def resume_record(path: Path) -> dict:
    row = json.loads(path.read_text())
    # Early exports treated malformed gateway calls as executed even if the CLI rejected them.
    if row.get("foreign_tools") == ["mcp_call_tool"]:
        export = path.with_name(row["launch_id"] + ".agent.atif")
        audit = parse_devin(export.read_text(), "ui", row["model"])
        if (audit["agent_error"] is None and audit["agent_tools"] == row["agent_tools"]
                and not bench.foreign(audit["agent_tools"], audit["rejected_tool_names"])):
            summary, _ = bench.read_server_log(path.with_name(row["server_log"]))
            if summary:
                row.update(foreign_tools=[], rejected_tool_names=audit["rejected_tool_names"],
                           success=bool(summary["success"] and not row["timed_out"]))
                original = path.with_suffix(".json.before-audit")
                if not original.exists():
                    original.write_bytes(path.read_bytes())
                path.write_text(json.dumps(row, ensure_ascii=False, indent=1))
    return row


def run_cell(out, agent, task, arm):
    config = bench.GROUNDER_MCP_CONFIG if arm == "grounder" else arm
    rid = bench.run_id(agent, config, task.id, 0, arm)
    path = bench.run_path(out, rid)
    for attempt in range(6):
        if path.exists():
            row = resume_record(path)
        else:
            subprocess.run([sys.executable, "-m", "tools.webarena", "check-state", "--site", task.site],
                           timeout=120, check=True, stdout=subprocess.DEVNULL)
            row = bench.execute(agent, task, config, 0, out, "grounder", Path("dist/s-s0"),
                                900, 80, True, None, arm=arm, live=True)
        reason = problem(row, path.parent)
        if not reason:
            print("DONE", rid, row["success"], row["wall_seconds"], flush=True)
            return row
        archive(path, row["launch_id"], reason)
        if attempt == 5:
            raise RuntimeError(f"{rid}: {reason} after six attempts")
        delay = retry_delay(attempt, row.get("cli_error") or "")
        print("RETRY", rid, reason, delay, flush=True)
        time.sleep(delay)


def main():
    out = Path(os.environ["OUT"]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    tasks = {t.id: t for t in load_tasks(os.environ.get("TASKS_FILE", out / "tasks.yaml"))}
    selected = [tasks[name] for name in os.environ["TASKS"].split()]
    models = os.getenv("MODEL", "").split() or list(MODELS)
    agents = [bench.Agent(os.getenv("BACKEND", "devin"), model) for model in models]
    arms = os.getenv("ARMS_LIST", "").split() or list(ARMS)
    for agent in agents:
        if agent.kind == "devin":
            probe = json.loads((out.parent / "probe" / f"probe-{agent.model}.json").read_text())
            if not probe["safe"] or probe["model"] != agent.model:
                raise RuntimeError(f"Missing safety proof for {agent.model}")
    history = {agent: [] for agent in agents}
    with (out.parent / ".web.lock").open("a") as lock, ThreadPoolExecutor(max_workers=2) as pool:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for i, task in enumerate(selected):
            jobs = [(agent, arms[(i + j) % len(arms)]) for j in range(len(arms)) for agent in agents]
            futures = {pool.submit(run_cell, out, agent, task, arm): agent for agent, arm in jobs}
            try:
                for future in as_completed(futures):
                    history[futures[future]].append(future.result())
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
            if i == 1:
                for agent in agents.copy():
                    if not any(r["success"] or r["done_called"] for r in history[agent]):
                        print("EARLY_STOP", agent.name, flush=True)
                        agents.remove(agent)
        subprocess.run([sys.executable, "-m", "tools.webarena", "score", str(out)], check=True)


if __name__ == "__main__":
    main()
