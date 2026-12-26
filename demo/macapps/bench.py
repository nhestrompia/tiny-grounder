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
import subprocess
from typing import Any

from demo.cli_bench import Agent, FOREIGN_NOTE, claude_command, foreign, new_launch_id, parse_agent, parse_claude, read_server_log, run_agent, server_ready_at, slug
from demo.macapps.model import TASKS_FILE, interleave, load_tasks, selectable_tasks
from demo.macapps.tools import DEFAULT_ARMS, install_table, tool_spec
from demo.macapps.vm import VMConfig, deploy, gui_session_ready, keep_awake, remote_helper_command, remote_json, run_vm, VMSSH
from demo.macapps.model import INVOICE_FILE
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
    if spec.startswith("scripted:"):
        if not spec.split(":", 1)[1]:
            raise ValueError("scripted agents look like scripted:<policy>")
        return Agent("scripted", spec.split(":", 1)[1])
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


# --- multi-turn sessions -------------------------------------------------------------------------------------

SESSION_TURN_CALLS = 70
# The scripted reader opens every PDF of a 20-25 file folder and pages through the list: far more calls than a model.
SCRIPTED_TURN_CALLS = 400


def session_turn_calls(agent: Agent) -> int:
    """The proxy's per-turn call budget. The planner's compact arm runs the same multi-document reader (about five
    calls a document, chosen by the planner, not the model), so it gets the scripted reader's budget; a 19-document
    read used the whole 2 x 70 of a two-turn session (the rename turn got "call budget of 140 used up"). The model's
    own decisions stay capped by converse --max-turns. Plain planner arms keep 70."""
    if agent.kind == "scripted":
        return SCRIPTED_TURN_CALLS
    if agent.kind == "planner":
        try:
            import tomllib
            config = tomllib.loads(planner_agent.config_path(PREFIX_PLANNER + agent.model).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return SESSION_TURN_CALLS
        if (config.get("planner") or {}).get("arm") == "compact":
            return SCRIPTED_TURN_CALLS
    return SESSION_TURN_CALLS
PORTAL_URL_PREFIX = "http://127.0.0.1:8765/"


def load_sessions(task_file: Path) -> list[dict[str, Any]]:
    """Sessions in a task file: ``sessions``, ``browser_sessions`` and single tasks that carry ``session_hooks``."""
    data = json.loads(task_file.read_text(encoding="utf-8"))
    out = [dict(s) for s in data.get("sessions", [])] + [dict(s) for s in data.get("browser_sessions", [])]
    for task in data.get("tasks", []):
        if task.get("session_hooks"):
            out.append({"id": task["id"], "variant": task.get("variant", "unique"), "seed": task.get("seed", 4127),
                        "app": task.get("app", "Finder"), "location": task.get("location", ""), "single_task": True,
                        "turns": [{"say": task["goal"], "expect": task.get("expect", ""), "target": task.get("target", ""),
                                   "hooks": list(task["session_hooks"])}]})
    ids = [s["id"] for s in out]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate session ids")
    for session in out:
        if not session.get("turns"):
            raise ValueError(f"{session['id']}: a session needs turns")
        for turn in session["turns"]:
            for hook in turn.get("hooks", []):
                if hook.get("when") not in ("after_tool_calls", "after_act", "during_generation"):
                    raise ValueError(f"{session['id']}: unknown hook time {hook.get('when')!r}")
                if hook.get("action") not in ("say", "stop", "activate_app"):
                    raise ValueError(f"{session['id']}: unknown hook action {hook.get('action')!r}")
    return out


def foreign_bench_processes(own: set[int] | None = None) -> list[str]:
    """Other benchmark processes on this host that may drive the shared VM (``demo.macapps.bench``, replays)."""
    try:
        listing = subprocess.run(["ps", "-ax", "-o", "pid=,ppid=,command="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    parents: dict[int, int] = {}
    rows = []
    for line in listing.splitlines():
        head = line.strip().split(None, 2)
        if len(head) == 3 and head[0].isdigit() and head[1].isdigit():
            parents[int(head[0])] = int(head[1])
            rows.append(f"{head[0]} {head[2]}")
    if own is None:  # this process and its ancestors (the uv/shell wrappers that launched it)
        own, pid = set(), os.getpid()
        while pid > 1 and pid not in own:
            own.add(pid)
            pid = parents.get(pid, 1)
    listing = "\n".join(rows)
    found = []
    for line in listing.splitlines():
        head = line.strip().split(None, 1)
        if len(head) != 2 or not head[0].isdigit() or int(head[0]) in own:
            continue
        if re.search(r"-m demo\.macapps\.bench\b|demo\.invoice\.replay --vm|speech/bench\.py\b.*apple|gate_mac\.sh", head[1]) \
                and "grep" not in head[1]:
            found.append(line.strip()[:160])
    return found


class OverlapWatch:
    """Samples for other bench processes during a run; a run that overlapped one is discarded."""

    def __init__(self, interval: float = 5.0) -> None:
        self.seen: list[str] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.interval = interval

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            for line in foreign_bench_processes():
                if line not in self.seen:
                    self.seen.append(line)

    def __enter__(self) -> "OverlapWatch":
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._stop.set()
        self._thread.join(timeout=10)


def session_proxy_command(session: dict[str, Any], server_log: Path, vm: VMConfig,
                          turn_calls: int = SESSION_TURN_CALLS) -> list[str]:
    web = bool(session.get("web"))
    launch = list(tool_spec("tiny-grounder").launch)
    if web:
        launch[2] = launch[2].replace(" --desktop-only", "")
    max_calls = turn_calls * len(session["turns"])
    argv = ["-m", "demo.macapps.proxy", "--log", str(server_log), "--task-id", session["id"],
            "--goal", " / ".join(t["say"] for t in session["turns"]), "--arm", "tiny-grounder",
            "--max-calls", str(max_calls), "--multi-turn"]
    if web:
        argv += ["--allow-url", PORTAL_URL_PREFIX]
    spec = tool_spec("tiny-grounder")
    for pattern in spec.forbidden_patterns:
        argv += ["--forbid", pattern]
    return argv + ["--", str(VMSSH), "exec", *launch]


def session_spec_for_runner(session: dict[str, Any]) -> dict[str, Any]:
    """What the planner may see: utterances and hooks, never expectations or targets."""
    return {"id": session["id"], "location": session.get("location", ""), "platform": session.get("platform", "desktop"),
            "turns": [{"say": t["say"], "hooks": t.get("hooks", [])} for t in session["turns"]]}


def converse_command(agent: Agent, spec_path: Path, server_argv: list[str], trace: Path, result_json: Path,
                     turn_timeout: int) -> list[str]:
    hooks = [sys.executable, "-m", "demo.macapps.session_hooks"]
    cmd = [*planner_agent.planner_executable(), "converse", "--session", str(spec_path),
           "--server-command", shlex.join(server_argv), "--turn-check-command", shlex.join([*hooks, "check"]),
           "--hook-command", shlex.join(hooks), "--trace", str(trace), "--result-json", str(result_json),
           "--max-turns", "40", "--max-wall-seconds", str(max(30, turn_timeout - 15))]
    if agent.kind == "scripted":  # the scripted reader opens every PDF (about five calls each)
        cmd[cmd.index("--max-turns") + 1] = str(SCRIPTED_TURN_CALLS)
        # a full Finder listing is about 13k characters; the policy needs every row of it
        return cmd + ["--agent", f"scripted:{agent.model}", "--result-chars", "40000"]
    if agent.kind == "planner":
        extra = ["--base-url", os.environ["PLANNER_BASE_URL"]] if os.environ.get("PLANNER_BASE_URL") else []
        return cmd + ["--config", str(planner_agent.config_path(PREFIX_PLANNER + agent.model)), *extra]
    raise ValueError("sessions need a planner:<config> or scripted:<policy> agent")


PREFIX_PLANNER = "planner:"


def execute_session(agent: Agent, session: dict[str, Any], repeat: int, out: Path, vm: VMConfig,
                    turn_timeout: int = 300) -> dict[str, Any]:
    rid = f"{slug(agent.name)}__session__{session['id']}__{repeat}"
    logs = out / LOGS_DIR
    logs.mkdir(parents=True, exist_ok=True)
    if run_record_path(out, rid).exists():
        existing = json.loads(run_record_path(out, rid).read_text(encoding="utf-8"))
        if existing.get("valid", True):
            return existing
        run_record_path(out, rid).unlink()
    base = {"run_id": rid, "agent": agent.name, "agent_kind": agent.kind, "model": agent.model, "arm": "tiny-grounder",
            "task_id": session["id"], "session": True, "repeat": repeat, "split": "demo", "held_out": False}
    busy = foreign_bench_processes()
    if busy:
        record = {**base, "valid": False, "success": False, "invalid_reason": "another bench is using the VM: " + busy[0]}
        run_record_path(out, rid).write_text(json.dumps(record, indent=1), encoding="utf-8")
        return record
    if not gui_session_ready(vm):
        raise RuntimeError("the benchmark VM user has no active GUI session")
    total_timeout = turn_timeout * len(session["turns"]) + 60
    keep_awake(vm, total_timeout + 90)
    prepared = remote_json(vm, ["sh", "-c", 'cd "$HOME/bench-macapps" && "$HOME/tg/.venv/bin/python" remote.py '
                                f"prepare-session {shlex.quote(session['id'])}"], timeout=120)
    if not prepared.get("ok"):
        record = {**base, "valid": False, "success": False, "invalid_reason": "reset/setup failed: " + str(prepared.get("message"))}
        run_record_path(out, rid).write_text(json.dumps(record, indent=1), encoding="utf-8")
        return record
    launch_id = new_launch_id(rid)
    server_log = (logs / f"{launch_id}.server.jsonl").resolve()
    spec_path = (logs / f"{launch_id}.session.json").resolve()
    spec_path.write_text(json.dumps(session_spec_for_runner(session), indent=1), encoding="utf-8")
    trace = (logs / f"{launch_id}.planner.jsonl").resolve()
    result_json = (logs / f"{launch_id}.planner-result.jsonl").resolve()
    argv = session_proxy_command(session, server_log, vm, session_turn_calls(agent))
    server_env = mcp_config(argv, vm)["mcpServers"]["ui"]["env"]
    cmd = converse_command(agent, spec_path, [sys.executable, *argv], trace, result_json, turn_timeout)
    env = {**os.environ, "PYTHONPATH": str(REPO), **server_env}
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="macapps-session-") as tmp, OverlapWatch() as watch:
        stdout, stderr, code, timed_out = run_agent(cmd, Path(tmp), total_timeout, env, server_log)
    wall = round(time.perf_counter() - started, 1)
    (logs / f"{launch_id}.agent.stderr").write_text(stderr, encoding="utf-8")
    result = planner_agent.read_result(result_json) or {}
    summary, calls = read_server_log(server_log)
    turns = []
    for index, spec_turn in enumerate(session["turns"]):
        got = (result.get("turns") or [])[index] if index < len(result.get("turns") or []) else None
        report = (got or {}).get("report") or {}
        check = (got or {}).get("check") or {}
        turns.append({"index": index, "say": spec_turn["say"], "expect": spec_turn.get("expect"),
                      "target": spec_turn.get("target"), "ran": got is not None, "passed": bool(check.get("passed")),
                      "checker_message": check.get("message", "not run"), "reasons": (check.get("details") or {}).get("reasons", []),
                      "outcome": report.get("outcome"), "reply": report.get("reply"), "answer": report.get("answer"),
                      "calls": sum(a.get("calls", 0) for a in report.get("attempts", [])),
                      "attempts": len(report.get("attempts", [])), "corrections": report.get("corrections", []),
                      "delivered": len(report.get("delivered", [])), "cancelled": report.get("cancelled", {}),
                      "stop": report.get("stop", {}), "stop_ack": (got or {}).get("stop_ack", {}),
                      "focus_reobserves": report.get("focus_reobserves", 0), "blocked": len(report.get("blocked", [])),
                      "hooks": (got or {}).get("hooks", []), "timing": report.get("timing", {})})
    success = bool(turns) and all(t["passed"] for t in turns) and not timed_out
    record = {**base, "launch_id": launch_id, "valid": not watch.seen, "success": success and not watch.seen,
              "turns": turns, "turns_passed": sum(t["passed"] for t in turns), "turn_count": len(turns),
              "wall_seconds": wall, "timed_out": timed_out, "returncode": code,
              "tool_calls": (summary or {}).get("calls", len(calls)), "tool_errors": (summary or {}).get("errors", 0),
              "policy_violations": list((summary or {}).get("policy_violations") or []),
              "server_log": server_log.name, "trace": trace.name,
              "planner_peak_rss_mb": result.get("peak_rss_mb"), "mcp_ready_ms": result.get("mcp_ready_ms"),
              "agent_error": "" if result else f"no result; stderr: {stderr.strip()[-300:]}"}
    if watch.seen:
        record["invalid_reason"] = "overlapped another bench run: " + watch.seen[0]
    run_record_path(out, rid).write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    write_results_jsonl(out)
    return record


def run_sessions(args: argparse.Namespace, task_file: Path) -> int:
    agent = resolve_agent(args.agent)
    if agent.kind not in ("planner", "scripted"):
        raise ValueError("--sessions runs the planner's session runner: use --agent planner:<config> or scripted:<policy>")
    sessions = load_sessions(task_file)
    if args.sessions:
        by_id = {s["id"]: s for s in sessions}
        missing = [sid for sid in args.sessions if sid not in by_id]
        if missing:
            raise ValueError(f"unknown session(s): {', '.join(missing)}")
        sessions = [by_id[sid] for sid in args.sessions]
    vm = VMConfig.from_env_or_args(args.vm_host, args.vm_key, args.vm_known_hosts, args.vm_user)
    out = Path(args.out)
    (out / LOGS_DIR).mkdir(parents=True, exist_ok=True)
    busy = foreign_bench_processes()
    if busy:
        print("another bench is using the VM; not starting:\n  " + "\n  ".join(busy))
        return 3
    if not args.no_deploy:
        deploy(vm, sync_tiny_source=True)
    failures = 0
    for repeat in range(args.repeats):
        for index, session in enumerate(sessions, 1):
            record = execute_session(agent, session, repeat, out, vm, args.timeout or 300)
            state = "PASS" if record.get("success") else ("INVALID" if not record.get("valid", True) else "FAIL")
            failures += state != "PASS"
            print(f"[{index}/{len(sessions)}] {state} session/{session['id']}#{repeat} "
                  f"turns={record.get('turns_passed', 0)}/{record.get('turn_count', len(session['turns']))} "
                  f"wall={record.get('wall_seconds', 0)}s calls={record.get('tool_calls', 0)} "
                  + " | ".join(f"t{t['index']}:{'ok' if t['passed'] else t['checker_message']}" for t in record.get("turns", []))
                  + (f" {record.get('invalid_reason')}" if record.get("invalid_reason") else ""))
    write_results_jsonl(out)
    cleaned = remote_json(vm, remote_helper_command("cleanup"), timeout=120)
    print(f"VM cleanup: {cleaned.get('message', 'no response')}")
    return 1 if failures else 0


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
    parser.add_argument("--agent", default="claude:claude-haiku-5-5",
                        help="claude:<model>, planner:<config> (planner/configs/<config>.toml), or scripted:<policy> (sessions only)")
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
    parser.add_argument("--sessions", nargs="*", default=None,
                        help="run multi-turn sessions (all, or these ids) from the task file (default invoice_demo.json) "
                             "through the planner's session runner; needs --agent planner:<config> or scripted:<policy>")
    args = parser.parse_args(argv)
    if args.print_install_plan:
        print(install_table())
        return 0
    if args.sessions is not None:
        return run_sessions(args, Path(args.task_file).resolve() if args.task_file else INVOICE_FILE)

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
