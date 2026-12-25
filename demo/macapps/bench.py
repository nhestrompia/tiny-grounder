"""Run the macOS application-control benchmark against one GUI VM.

Example smoke run (VM connection values come from the environment or explicit options):

    uv run python -m demo.macapps.bench --smoke --out runs/macapps-smoke

Every attempt uses the same agent and prompt across arms, is preceded by a verified VM reset/setup, runs one
GUI-only MCP arm through the uniform logging proxy, and is scored only by the VM-side final-state checker.
Attempts are sequential because the VM has one GUI session.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import shlex
from typing import Any

from demo.cli_bench import Agent, FOREIGN_NOTE, claude_command, foreign, new_launch_id, parse_agent, parse_claude, read_server_log, run_agent, server_ready_at, slug
from demo.macapps.model import TASKS_FILE, interleave, load_tasks, selectable_tasks
from demo.macapps.tools import DEFAULT_ARMS, install_table, tool_spec
from demo.macapps.vm import VMConfig, deploy, gui_session_ready, keep_awake, remote_helper_command, remote_json, run_vm, VMSSH
from tools import planner_agent

REPO = Path(__file__).resolve().parents[2]
LOGS_DIR = "logs"
RESULTS_FILE = "results.jsonl"


def build_prompt(task_goal: str, vm_date: str = "") -> str:
    date_line = f"The virtual machine's local date is {vm_date}; interpret relative dates using that date.\n" if vm_date else ""
    return (
        f"Goal: {task_goal}\n{date_line}\n"
        "A macOS application for this task is already open in a disposable virtual machine. You can act only through "
        "the graphical desktop tools provided by the `ui` MCP server; do not use any other tool, shell, file access, "
        "AppleScript, browser automation, direct clipboard/pasteboard tools, or account access, and do not answer from memory. The final "
        "state will be checked outside the agent, so your claim alone is not enough. Work efficiently. When the goal "
        "is reached, you MUST call done exactly once with result={\"completed\": true}. If the goal asks you to report "
        "a value, call done with result={\"answered\": \"<exact value>\"} instead. If the goal cannot be reached, call "
        "done with result={\"blocked\": \"<reason>\"}."
    )


def mcp_config(proxy_argv: list[str], vm: VMConfig) -> dict[str, Any]:
    env = {
        "PYTHONPATH": str(REPO),
        "MACVM_HOST": vm.host,
        "MACVM_KEY": str(vm.key),
        "MACVM_KNOWN_HOSTS": str(vm.known_hosts),
        "MACVM_USER": vm.user,
    }
    return {"mcpServers": {"ui": {"command": sys.executable, "args": proxy_argv, "env": env}}}


def proxy_command(arm: str, task: Any, server_log: Path, vm: VMConfig) -> list[str]:
    spec = tool_spec(arm)
    launch = list(spec.launch)
    if arm == "tiny-grounder" and len(launch) >= 3 and launch[:2] == ["sh", "-c"]:
        launch[2] = launch[2] + " --goal " + shlex.quote(task.goal)
    child = [str(VMSSH), "exec", *launch]
    argv = [
        "-m", "demo.macapps.proxy", "--log", str(server_log), "--task-id", task.id, "--goal", task.goal,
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


QUOTA_ERROR = re.compile(r"weekly limit|usage limit|rate.?limit|hit your|out of extra usage|quota", re.IGNORECASE)


def quota_exhausted(parsed: dict[str, Any], tool_call_count: int, stderr: str) -> bool:
    """True when the agent never really ran because the account/rate quota was exhausted.

    Bookkeeping-only detection, uniform across arms: an explicit usage/weekly/rate-limit message in the agent
    error or stderr, or a run that consumed zero API tokens and made zero tool calls."""
    if QUOTA_ERROR.search(str(parsed.get("agent_error") or "")):
        return True
    if QUOTA_ERROR.search(stderr or ""):
        return True
    tokens = int(parsed.get("input_tokens") or 0) + int(parsed.get("output_tokens") or 0)
    return tokens == 0 and tool_call_count == 0


def invalid_record(agent: Agent, arm: str, task: Any, repeat: int, reason: str, out: Path) -> dict[str, Any]:
    rid = f"{slug(agent.name)}__{slug(arm)}__{task.id}__{repeat}"
    record = {
        "run_id": rid, "launch_id": "", "agent": agent.name, "agent_kind": agent.kind, "model": agent.model,
        "arm": arm, "task_id": task.id, "repeat": repeat, "split": task.split, "held_out": task.held_out,
        "success": False, "valid": False, "invalid_reason": reason, "checker_ok": False, "done_called": False,
        "wall_seconds": 0.0, "tool_calls": 0, "steps": 0, "tool_chars": 0, "tool_tokens_est": 0,
        "input_tokens": 0, "output_tokens": 0, "cost_usd": None, "timed_out": False,
    }
    run_record_path(out, rid).write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    write_results_jsonl(out)
    return record


def resolve_agent(spec: str) -> Agent:
    if planner_agent.is_planner(spec):
        if not planner_agent.config_path(spec).exists():
            raise ValueError(f"planner config not found: {planner_agent.config_path(spec)}")
        return Agent("planner", spec[len(planner_agent.PREFIX):])
    return parse_agent(spec)


def parse_planner(result_json: Path, trace: Path) -> dict[str, Any]:
    """Bench fields from the planner's result line and trace (the counterpart of parse_claude)."""
    record = planner_agent.read_result(result_json)
    events = planner_agent.read_trace(trace)
    out: dict[str, Any] = {"agent_tools": [], "planner_tools_called": planner_agent.trace_tools_called(events),
                           "cost_usd": 0.0, **planner_agent.planner_fields(record)}
    audit = planner_agent.audit_compact_trace(events)
    if audit:
        out["planner_audit"] = audit
    if not record:
        out["agent_error"] = "planner produced no result"
        return out
    out.update(input_tokens=int(record.get("prompt_tokens") or 0), output_tokens=int(record.get("generated_tokens") or 0),
               cache_read_tokens=int(record.get("cached_tokens") or 0), uncached_input_tokens=int(record.get("prefill_tokens") or 0),
               turns=record.get("turns"), agent_error=str(record.get("error") or "") if record.get("outcome") == "model_error" else "")
    return out


class VmRssSampler:
    """Peak RSS of the tiny-grounder server process inside the VM, sampled over SSH with ps (not estimated)."""

    PATTERN = "[g]rounder_tool.server.mcp_app"

    def __init__(self, vm: VMConfig, interval: float = 2.0) -> None:
        self.vm = vm
        self.interval = interval
        self.peak_kb = 0
        self.samples = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def sample(self) -> None:
        try:
            proc = run_vm(self.vm, ["sh", "-c", f"ps -axo rss=,command= | grep '{self.PATTERN}' || true"], timeout=8)
        except Exception:
            return
        total = 0
        for line in proc.stdout.decode(errors="replace").splitlines():
            head = line.strip().split(None, 1)
            if head and head[0].isdigit():
                total += int(head[0])
        if total:
            self.samples += 1
            self.peak_kb = max(self.peak_kb, total)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self.sample()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def record(self) -> dict[str, Any]:
        return {"vm_tiny_grounder_peak_rss_mb": round(self.peak_kb / 1024, 1), "vm_rss_samples": self.samples}


def execute(agent: Agent, arm: str, task: Any, repeat: int, out: Path, vm: VMConfig, timeout: int,
            args_sample_vm_rss: bool = False) -> dict[str, Any]:
    rid = f"{slug(agent.name)}__{slug(arm)}__{task.id}__{repeat}"
    logs = out / LOGS_DIR
    logs.mkdir(parents=True, exist_ok=True)
    if run_record_path(out, rid).exists():
        existing = json.loads(run_record_path(out, rid).read_text(encoding="utf-8"))
        if existing.get("invalid_reason") != "quota_exhausted":
            return existing
        # Quota-invalid attempts never ran; re-execute them, preserving the original record for provenance.
        original = run_record_path(out, rid).with_suffix(".json.quota-original")
        if not original.exists():
            run_record_path(out, rid).rename(original)
        else:
            run_record_path(out, rid).unlink()

    if not gui_session_ready(vm):
        raise RuntimeError("the benchmark VM user has no active GUI session; log the VM user in before running or resuming the benchmark")
    keep_awake(vm, timeout + 90)
    prepared = remote_json(vm, remote_helper_command("prepare", task.id), timeout=90)
    if not prepared.get("ok"):
        return invalid_record(agent, arm, task, repeat, "reset/setup failed: " + str(prepared.get("message", "unknown")), out)

    launch_id = new_launch_id(rid)
    server_log = (logs / f"{launch_id}.server.jsonl").resolve()
    argv = proxy_command(arm, task, server_log, vm)
    date_proc = run_vm(vm, ["date", "+%Y-%m-%d"], timeout=8)
    vm_date = date_proc.stdout.decode(errors="replace").strip() if date_proc.returncode == 0 else ""
    prompt = build_prompt(task.goal, vm_date)
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    started = time.perf_counter()
    sampler = VmRssSampler(vm) if args_sample_vm_rss else None
    with tempfile.TemporaryDirectory(prefix="macapps-bench-") as tmp:
        workdir = Path(tmp)
        cfg = workdir.parent / f"{workdir.name}.mcp.json"
        cfg.write_text(json.dumps(mcp_config(argv, vm)), encoding="utf-8")
        if sampler:
            sampler.start()
        if agent.kind == "planner":
            # Same proxy command, prompt, budget and timeout as the claude agent; the planner runs on the host.
            trace = (logs / f"{launch_id}.planner.jsonl").resolve()
            result_json = (logs / f"{launch_id}.planner-result.jsonl").resolve()
            server_env = mcp_config(argv, vm)["mcpServers"]["ui"]["env"]
            cmd = planner_agent.planner_command(agent.name, prompt, "desktop", [sys.executable, *argv], trace, result_json,
                                                task.max_calls, max(30, timeout - 15))
            stdout, stderr, code, timed_out = run_agent(cmd, workdir, timeout, {**env, **server_env}, server_log)
            parsed = parse_planner(result_json, trace)
        elif agent.kind == "claude":
            cmd = claude_command(agent, prompt, cfg)
            stdout, stderr, code, timed_out = run_agent(cmd, workdir, timeout, env, server_log)
            parsed = parse_claude(stdout)
        else:
            raise ValueError("the macOS app benchmark supports claude:<model> and planner:<config>")
        if sampler:
            sampler.stop()
            parsed.update(sampler.record())
        cfg.unlink(missing_ok=True)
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
    checked = remote_json(vm, remote_helper_command("check", task.id, answer), timeout=30)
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
        "image_bytes": summary.get("image_bytes", 0), "images": summary.get("images", 0),
        **tokens,
        "timed_out": timed_out, "returncode": code, "agent_tools": tools_used, FOREIGN_NOTE: foreign_tools,
        "policy_violations": policy_violations, "mcp_ready": ready_at is not None,
        "cold_start_failure": ready_at is None, "server_log": server_log.name, "agent_log": f"{launch_id}.agent.jsonl",
        **parsed,
    }
    if quota_exhausted(parsed, int(record.get("tool_calls") or 0), stderr):
        record["valid"] = False
        record["invalid_reason"] = "quota_exhausted"
        record["success"] = False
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
    parser.add_argument("--agent", default="claude:claude-haiku-5-5", help="claude:<model> or planner:<config> (planner/configs/<config>.toml)")
    parser.add_argument("--sample-vm-rss", action="store_true", help="sample the VM-side tiny-grounder RSS over SSH during each attempt")
    parser.add_argument("--tools", nargs="+", choices=DEFAULT_ARMS, default=["tiny-grounder"])
    parser.add_argument("--tasks", nargs="+")
    parser.add_argument("--split", choices=["all", "dev", "held-out"], default="all", help="restrict tasks selected implicitly or by --tasks to one benchmark split")
    parser.add_argument("--task-file", default="", help="load tasks from this JSON file instead of tasks.json (e.g. demo/macapps/macosworld.json); "
                        "a run from another file ends with the VM-side cleanup that restores the settings baseline")
    parser.add_argument("--repeats", type=int, default=3)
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

    task_file = Path(args.task_file).resolve() if args.task_file else TASKS_FILE
    all_tasks = load_tasks(task_file)
    if args.smoke:
        args.tools = ["tiny-grounder"]
        args.repeats = 1
        requested = ["1", "2", "3"]
    else:
        requested = args.tasks
    tasks = select_tasks(all_tasks, requested, args.include_unavailable)
    if args.split != "all":
        want_held = args.split == "held-out"
        tasks = [task for task in tasks if task.held_out == want_held]
    if not tasks:
        raise ValueError("no tasks selected")
    agent = resolve_agent(args.agent)
    vm = VMConfig.from_env_or_args(args.vm_host, args.vm_key, args.vm_known_hosts, args.vm_user)
    out = Path(args.out)
    (out / LOGS_DIR).mkdir(parents=True, exist_ok=True)
    if not args.no_deploy:
        deploy(vm, sync_tiny_source="tiny-grounder" in args.tools)

    schedule = interleave([task.id for task in tasks], list(args.tools), args.repeats)
    by_id = {task.id: task for task in tasks}
    print(f"macOS app benchmark: {len(schedule)} attempt(s), {len(tasks)} task(s), arms {', '.join(args.tools)}")
    failures = 0
    for index, (task_id, arm, repeat) in enumerate(schedule, 1):
        task = by_id[task_id]
        timeout = args.timeout or task.timeout_seconds
        record = execute(agent, arm, task, repeat, out, vm, timeout, args.sample_vm_rss)
        state = "PASS" if record.get("success") else ("INVALID" if not record.get("valid", True) else "FAIL")
        failures += state != "PASS"
        print(f"[{index}/{len(schedule)}] {state} {arm}/{task_id}#{repeat} "
              f"wall={record.get('wall_seconds', 0)}s calls={record.get('tool_calls', 0)} "
              f"checker={record.get('checker_message') or record.get('invalid_reason', '')}")
        if record.get("invalid_reason") == "quota_exhausted":
            print(f"aborting matrix after attempt {index}/{len(schedule)}: quota_exhausted; "
                  "rerun later to resume the remaining cells")
            write_results_jsonl(out)
            return 2
    write_results_jsonl(out)
    if task_file != TASKS_FILE:
        cleaned = remote_json(vm, remote_helper_command("cleanup"), timeout=120)
        print(f"VM cleanup: {cleaned.get('message', 'no response')}")
    print(f"wrote {out / RESULTS_FILE}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
