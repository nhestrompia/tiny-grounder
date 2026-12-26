"""Run the Windows application-control benchmark in the disposable UTM VM.

Every attempt uses the same agent and prompt across arms, is preceded by verified VM-side reset/setup, runs one
GUI-only MCP arm through the uniform logging proxy, and is scored only by the independent VM-side checker.
Attempts are sequential because the VM has one interactive desktop session.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

from demo.cli_bench import Agent, FOREIGN_NOTE, claude_command, foreign, new_launch_id, parse_agent, parse_claude, read_server_log, run_agent, server_ready_at, slug
from demo.winapps.model import interleave, load_tasks, selectable_tasks
from demo.winapps.tools import DEFAULT_ARMS, install_table, tool_spec
from demo.winapps.vm import VMConfig, deploy, run_helper, start_mcp_server, stop_interactive, tcp_tunnel

REPO = Path(__file__).resolve().parents[2]
LOGS_DIR = "logs"
RESULTS_FILE = "results.jsonl"


def build_prompt(task_goal: str) -> str:
    return (
        f"Goal: {task_goal}\n\n"
        "A Windows application for this task is already open in a disposable virtual machine. You can act only through "
        "the graphical desktop tools provided by the `ui` MCP server; do not use any other tool, shell, file access, "
        "PowerShell, script, browser automation, direct clipboard tools, lock/sign-out/power controls, or account access, and do not answer from memory. The final "
        "state will be checked outside the agent, so your claim alone is not enough. Work efficiently. When the goal "
        "is reached, you MUST call done exactly once with result={\"completed\": true}. If the goal asks you to report "
        "a value, call done with result={\"answered\": \"<exact value>\"} instead. If the goal cannot be reached, call "
        "done with result={\"blocked\": \"<reason>\"}."
    )


def mcp_config(proxy_argv: list[str], vm: VMConfig) -> dict[str, Any]:
    env = {
        "PYTHONPATH": str(REPO),
        "WINVM_HOST": vm.host,
        "WINVM_KEY": str(vm.key),
        "WINVM_KNOWN_HOSTS": str(vm.known_hosts),
        "WINVM_USER": vm.user,
    }
    return {"mcpServers": {"ui": {"command": sys.executable, "args": proxy_argv, "env": env}}}


def proxy_command(arm: str, task: Any, server_log: Path, local_port: int) -> list[str]:
    spec = tool_spec(arm)
    tcp_bridge = REPO / "demo" / "winapps" / "tcp_stdio.py"
    child = [sys.executable, str(tcp_bridge), "--port", str(local_port)]
    argv = [
        "-m", "demo.winapps.proxy", "--log", str(server_log), "--task-id", task.id, "--goal", task.goal,
        "--arm", arm, "--max-calls", str(task.max_calls),
    ]
    for pattern in spec.forbidden_patterns:
        argv += ["--forbid", pattern]
    for tool_name, keys in spec.argument_denies:
        argv += ["--deny-args", tool_name + ":" + ",".join(keys)]
    return argv + ["--", *child]


def run_record_path(out: Path, rid: str) -> Path:
    return out / LOGS_DIR / f"{rid}.json"


def write_results_jsonl(out: Path) -> None:
    logs = out / LOGS_DIR
    records = []
    if logs.exists():
        for path in sorted(logs.glob("*.json")):
            try:
                records.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
    out.mkdir(parents=True, exist_ok=True)
    (out / RESULTS_FILE).write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8")


QUOTA_ERROR_PATTERN = re.compile(r"weekly limit|usage limit|rate.?limit|quota|out of (api )?(credit|tokens)|credit balance", re.I)


def quota_exhausted(record: dict[str, Any]) -> bool:
    """True when the attempt never really ran because the agent API refused service.

    Two independent signals. The first is always sufficient: the agent error text names a
    usage/weekly/rate limit. The second — zero API input tokens and zero tool calls — applies ONLY
    when the agent actually launched (a real attempt always burns tokens, even a confused one).
    Pre-agent setup failures (VM reset, MCP bridge start, deploy) never reach the agent, so their
    zero-token records must keep their true setup error rather than being misfiled as quota."""
    error = str(record.get("agent_error") or "")
    if QUOTA_ERROR_PATTERN.search(error):
        return True
    if not record.get("launch_id"):
        return False
    return not record.get("input_tokens") and not record.get("tool_calls")


def invalid_record(agent: Agent, arm: str, task: Any, repeat: int, reason: str, out: Path) -> dict[str, Any]:
    rid = f"{slug(agent.name)}__{slug(arm)}__{task.id}__{repeat}"
    record = {
        "run_id": rid, "launch_id": "", "agent": agent.name, "agent_kind": agent.kind, "model": agent.model,
        "arm": arm, "task_id": task.id, "repeat": repeat, "split": task.split, "held_out": task.held_out,
        "success": False, "valid": False, "invalid_reason": reason, "checker_ok": False, "done_called": False,
        "wall_seconds": 0.0, "tool_calls": 0, "steps": 0, "tool_chars": 0, "tool_tokens_est": 0,
        "input_tokens": 0, "output_tokens": 0, "cost_usd": None, "timed_out": False,
    }
    run_record_path(out, rid).parent.mkdir(parents=True, exist_ok=True)
    if quota_exhausted(record):
        record["invalid_reason"] = "quota_exhausted"
    run_record_path(out, rid).write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    write_results_jsonl(out)
    return record


def execute(agent: Agent, arm: str, task: Any, repeat: int, out: Path, vm: VMConfig, timeout: int) -> dict[str, Any]:
    rid = f"{slug(agent.name)}__{slug(arm)}__{task.id}__{repeat}"
    logs = out / LOGS_DIR
    logs.mkdir(parents=True, exist_ok=True)
    if run_record_path(out, rid).exists():
        return json.loads(run_record_path(out, rid).read_text(encoding="utf-8"))

    prepared = run_helper(vm, "prepare", task.id, timeout=90)
    if not prepared.get("ok"):
        return invalid_record(agent, arm, task, repeat, "reset/setup failed: " + str(prepared.get("message", "unknown")), out)

    spec = tool_spec(arm)
    server_job = f"{rid}-mcp"
    bridge = start_mcp_server(vm, server_job, spec.launch, env=spec.env, timeout=35)
    if not bridge.get("ready") or not bridge.get("port"):
        run_helper(vm, "cleanup", task.id, timeout=30)
        return invalid_record(agent, arm, task, repeat, "MCP server did not start: " + str(bridge.get("error") or bridge.get("stderr") or bridge), out)

    launch_id = new_launch_id(rid)
    server_log = (logs / f"{launch_id}.server.jsonl").resolve()
    prompt = build_prompt(task.goal)
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    started = time.perf_counter()
    stdout = stderr = ""
    code = None
    timed_out = False
    parsed: dict[str, Any] = {}
    try:
        with tcp_tunnel(vm, int(bridge["port"])) as local_port:
            argv = proxy_command(arm, task, server_log, local_port)
            with tempfile.TemporaryDirectory(prefix="winapps-bench-") as tmp:
                workdir = Path(tmp)
                cfg = workdir.parent / f"{workdir.name}.mcp.json"
                cfg.write_text(json.dumps(mcp_config(argv, vm)), encoding="utf-8")
                if agent.kind != "claude":
                    raise ValueError("the Windows app benchmark currently supports only claude:<model>")
                cmd = claude_command(agent, prompt, cfg)
                stdout, stderr, code, timed_out = run_agent(cmd, workdir, timeout, env, server_log)
                parsed = parse_claude(stdout)
                cfg.unlink(missing_ok=True)
    except Exception as exc:
        stderr = (stderr + "\n" if stderr else "") + f"harness exception: {type(exc).__name__}: {exc}"
        parsed["agent_error"] = parsed.get("agent_error") or stderr.strip()[-500:]
    wall = time.perf_counter() - started

    (logs / f"{launch_id}.agent.jsonl").write_text(stdout, encoding="utf-8")
    (logs / f"{launch_id}.agent.stderr").write_text(stderr, encoding="utf-8")
    summary, calls = read_server_log(server_log)
    ready_at = server_ready_at(server_log)
    if ready_at is not None:
        wall = max(0.0, time.time() - ready_at)
    if summary is None:
        summary = {"success": False, "done_called": False, "calls": len(calls), "steps": 0,
                   "tool_chars": sum(call.get("chars", 0) for call in calls), "image_bytes": 0, "images": 0,
                   "errors": 0, "answer": "", "policy_violations": []}
        parsed["agent_error"] = parsed.get("agent_error") or f"no proxy summary; stderr: {stderr.strip()[-300:]}"
    answer = str(summary.get("answer", ""))
    checked = run_helper(vm, "check", task.id, answer, timeout=60)
    cleanup = run_helper(vm, "cleanup", task.id, timeout=45)
    stop_interactive(vm, bridge)

    checker_ok = bool(checked.get("passed"))
    checker_message = str(checked.get("message", ""))
    tools_used = parsed.pop("agent_tools", [])
    foreign_tools = foreign(tools_used, parsed.get("rejected_tool_names", []))
    policy_violations = list(summary.get("policy_violations") or [])
    tool_chars = int(summary.get("tool_chars", 0) or 0)
    image_tokens = int(summary.get("image_tokens_est") or 0)
    tokens = {"tool_tokens_est": -(-tool_chars // 4) + image_tokens}
    if "model_visible_chars" in parsed:
        tokens["model_visible_tokens_est"] = -(-parsed["model_visible_chars"] // 4) + image_tokens
    success = bool(
        checker_ok and summary.get("done_called") and not timed_out and not foreign_tools and not policy_violations
        and not parsed.get("agent_error")
    )
    record = {
        "run_id": rid, "launch_id": launch_id, "agent": agent.name, "agent_kind": agent.kind, "model": agent.model,
        "arm": arm, "task_id": task.id, "repeat": repeat, "split": task.split, "held_out": task.held_out,
        "valid": True, "success": success, "checker_ok": checker_ok, "checker_message": checker_message,
        "checker_details": checked.get("details", {}), "done_called": bool(summary.get("done_called")),
        "answer": answer, "final_url": "", "wall_seconds": round(wall, 1),
        "tool_calls": summary.get("calls", len(calls)), "steps": summary.get("steps", 0),
        "tool_errors": summary.get("errors", 0), "tool_chars": tool_chars,
        **{key: summary.get(key, 0) for key in ("transport_errors", "structured_errors", "policy_blocks", "timeouts")},
        "image_bytes": summary.get("image_bytes", 0), "images": summary.get("images", 0),
        **tokens,
        "timed_out": timed_out, "returncode": code, "agent_tools": tools_used, FOREIGN_NOTE: foreign_tools,
        "policy_violations": policy_violations, "mcp_ready": ready_at is not None,
        "cold_start_failure": ready_at is None, "server_log": server_log.name, "agent_log": f"{launch_id}.agent.jsonl",
        "cleanup_ok": bool(cleanup.get("ok")), "bridge_jobdir": bridge.get("jobdir", ""),
        **parsed,
    }
    run_record_path(out, rid).write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    write_results_jsonl(out)
    return record


def select_tasks(all_tasks: list[Any], requested: list[str] | None, include_unavailable: bool) -> list[Any]:
    tasks = selectable_tasks(all_tasks, include_unavailable)
    if not requested:
        return tasks
    by_id = {task.id: task for task in all_tasks}
    by_n = {str(task.n): task for task in all_tasks}
    selected = []
    for item in requested:
        task = by_id.get(item) or by_n.get(item)
        if task is None:
            raise ValueError(f"unknown task {item!r}")
        if not task.available and not include_unavailable:
            raise ValueError(f"task {item!r} is unavailable: {task.skip_reason}")
        selected.append(task)
    return selected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True)
    parser.add_argument("--agent", default="claude:claude-haiku-5-5")
    parser.add_argument("--tools", nargs="+", choices=DEFAULT_ARMS, default=["tiny-grounder"])
    parser.add_argument("--tasks", nargs="+")
    parser.add_argument("--tasks-file", default="")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=None)
    parser.add_argument("--include-unavailable", action="store_true")
    parser.add_argument("--smoke", action="store_true", help="tiny-grounder only, tasks 1-3, one repeat")
    parser.add_argument("--no-deploy", action="store_true", help="do not copy helper/tasks and tiny-grounder source into the VM")
    parser.add_argument("--vm-host", default="")
    parser.add_argument("--vm-key", default="")
    parser.add_argument("--vm-known-hosts", default="")
    parser.add_argument("--vm-user", default="")
    parser.add_argument("--print-install-plan", action="store_true")
    args = parser.parse_args(argv)
    if args.print_install_plan:
        print(install_table())
        return 0

    all_tasks = load_tasks(args.tasks_file) if getattr(args, "tasks_file", "") else load_tasks()
    if args.smoke:
        args.tools = ["tiny-grounder"]
        args.repeats = 1
        requested = ["1", "2", "3"]
    else:
        requested = args.tasks
    tasks = select_tasks(all_tasks, requested, args.include_unavailable)
    if not tasks:
        raise ValueError("no tasks selected")
    agent = parse_agent(args.agent)
    vm = VMConfig.from_env_or_args(args.vm_host, args.vm_key, args.vm_known_hosts, args.vm_user)
    out = Path(args.out)
    (out / LOGS_DIR).mkdir(parents=True, exist_ok=True)
    if not args.no_deploy:
        deploy(vm, sync_tiny_source="tiny-grounder" in args.tools)

    schedule = interleave([task.id for task in tasks], list(args.tools), args.repeats)
    by_id = {task.id: task for task in tasks}
    print(f"Windows app benchmark: {len(schedule)} attempt(s), {len(tasks)} task(s), arms {', '.join(args.tools)}", flush=True)
    failures = 0
    for index, (task_id, arm, repeat) in enumerate(schedule, 1):
        task = by_id[task_id]
        timeout = args.timeout or task.timeout_seconds
        record = execute(agent, arm, task, repeat, out, vm, timeout)
        state = "PASS" if record.get("success") else ("INVALID" if not record.get("valid", True) else "FAIL")
        failures += state != "PASS"
        print(f"[{index}/{len(schedule)}] {state} {arm}/{task_id}#{repeat} "
              f"wall={record.get('wall_seconds', 0)}s calls={record.get('tool_calls', 0)} "
              f"checker={record.get('checker_message') or record.get('invalid_reason', '')}", flush=True)
        if record.get("invalid_reason") == "quota_exhausted":
            # Burning the remaining schedule against a dead API quota only manufactures invalid
            # cells to rerun later; stop immediately so the runner can wait for the reset instead.
            print("aborting matrix: agent API quota exhausted; rerun after the limit resets", flush=True)
            write_results_jsonl(out)
            return 2
        if not record.get("valid", True) and record.get("invalid_reason"):
            # Setup/deploy/MCP-start failures are environmental and symmetric: every later attempt
            # would fail the same way, and misfiled setup failures once cost a matrix to silent
            # quota misclassification. Stop loudly with the real reason instead of grinding on.
            print(f"aborting matrix: setup failure — {record['invalid_reason']}", flush=True)
            write_results_jsonl(out)
            return 3
    write_results_jsonl(out)
    print(f"wrote {out / RESULTS_FILE}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
