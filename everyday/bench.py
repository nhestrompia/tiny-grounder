"""Runner for the everyday benchmark (spoken-style requests on the Mac and Windows VMs).

Agents run exactly as in the demo app benches: the same proxy, prompt, call budget, tiny-grounder arm and agent
launch (`demo.macapps.bench.execute` / `demo.winapps.bench.execute`). Only the task setup and the checker differ:
they come from everyday/tasks.json and run through everyday/vm_mac.py, everyday/vm_win.py (VM state) and
everyday/live.py (answers against live public values). demo/ is imported, never modified.

Every VM attempt holds the shared per-VM lock (/tmp/tg-macvm.lock, /tmp/tg-winvm.lock) for one task, with an owner
file, released in `finally`, then waits 30 s. Runs are resumable: a task with a record in the output folder is
skipped. A deadline stops the loop before the 2 h background-job limit.

    uv run --extra demo python -m everyday.bench run --agent claude:claude-haiku-5-5 --platform mac --out runs/everyday/haiku
    uv run --extra demo python -m everyday.bench validate --platform win
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import shlex
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from everyday import live

REPO = Path(__file__).resolve().parents[1]
TASKS = Path(__file__).with_name("tasks.json")
LOCKS = {"mac": Path("/tmp/tg-macvm.lock"), "win": Path("/tmp/tg-winvm.lock")}
OWNER = os.environ.get("EVERYDAY_LOCK_OWNER", "t3/everyday-bench")  # lock owner prefix (another branch running the bench sets its own)
GAP_SECONDS = 30
STALE_SECONDS = 1800
WIN_DIR = r"C:\tg-scratch\everyday"
WIN_PY = r"C:\Program Files\Python312-arm64\python.exe"
HAIKU_BUDGET = 5.0


def load_tasks() -> list[dict]:
    return json.loads(TASKS.read_text(encoding="utf-8"))["tasks"]


def plat(task: dict) -> str:
    return "mac" if task["platform"] == "mac" else "win"


# ------------------------------------------------------------------ locks

class VMLock:
    """mkdir lock with an owner file; stale-lock rule from the shared run scripts."""

    def __init__(self, kind: str, label: str, log: Path) -> None:
        self.path = LOCKS[kind]
        self.label = label
        self.log = log

    def stale(self) -> bool:
        owner = self.path / "owner"
        try:
            text = owner.read_text(encoding="utf-8")
            age = time.time() - owner.stat().st_mtime
        except OSError:
            return False
        if text.startswith(OWNER) or age < STALE_SECONDS:
            return False
        alive = subprocess.run(["pgrep", "-fl", "winapps.bench|macapps.bench"], capture_output=True, text=True,
                               env={**os.environ, "LC_ALL": "C"}).stdout.strip()
        return not alive

    def __enter__(self) -> "VMLock":
        while True:
            try:
                self.path.mkdir()
                break
            except FileExistsError:
                if self.stale():
                    dest = self.log.parent / f"stale-owner-{self.path.name}-{int(time.time())}.txt"
                    try:
                        (self.path / "owner").rename(dest)
                        self.path.rmdir()
                        print(f"STALE LOCK released: {self.path} (owner moved to {dest})", flush=True)
                    except OSError:
                        pass
                    continue
                time.sleep(20)
        (self.path / "owner").write_text(f"{OWNER} {self.label} {datetime.now():%Y-%m-%d %H:%M:%S}\n", encoding="utf-8")
        return self

    def __exit__(self, *exc: Any) -> None:
        try:
            (self.path / "owner").unlink(missing_ok=True)
            self.path.rmdir()
        except OSError:
            pass


# ------------------------------------------------------------------ VM helper transport

def with_retries(label: str, fn, tries: int = 5):
    """The Windows VM's sshd drops connections for minutes at a time; copies and helper ops are idempotent."""
    for attempt in range(tries):
        try:
            return fn()
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            if attempt == tries - 1:
                raise
            print(f"[vm] {label}: transport error ({str(exc)[:80]}), retrying", flush=True)
            time.sleep(20 * (attempt + 1))


class Mac:
    def __init__(self) -> None:
        from demo.macapps.vm import VMConfig
        self.vm = VMConfig.from_env_or_args()
        self.deployed = False

    def deploy(self) -> None:
        with_retries("deploy", self._deploy)

    def _deploy(self) -> None:
        from demo.macapps.vm import deploy, put, run_vm
        if not self.deployed:
            deploy(self.vm, sync_tiny_source=True)  # bench-macapps/remote.py and the tiny-grounder source
            self.deployed = True
        run_vm(self.vm, ["mkdir", "-p", "bench-everyday"], timeout=10)
        put(self.vm, Path(__file__).with_name("vm_mac.py"), "bench-everyday/vm_mac.py")
        put(self.vm, TASKS, "bench-everyday/tasks.json")

    def op(self, operation: str, task_id: str, answer: str = "", timeout: float = 120) -> dict:
        from demo.macapps.vm import remote_json
        cmd = ('cd "$HOME/bench-everyday" && "$HOME/tg/.venv/bin/python" vm_mac.py ' + operation + " "
               + shlex.quote(task_id) + (" --answer " + shlex.quote(answer) if answer else ""))
        return remote_json(self.vm, ["sh", "-c", cmd], timeout=timeout)


class Win:
    def __init__(self) -> None:
        from demo.winapps.vm import VMConfig
        self.vm = VMConfig.from_env_or_args()
        self.deployed = False

    def deploy(self) -> None:
        with_retries("deploy", self._deploy)

    def _deploy(self) -> None:
        from demo.winapps.vm import deploy, put, remote_ps
        if not self.deployed:
            deploy(self.vm, sync_tiny_source=True)
            self.deployed = True
        remote_ps(self.vm, f"New-Item -ItemType Directory -Force -Path '{WIN_DIR}' | Out-Null", 20)
        put(self.vm, Path(__file__).with_name("vm_win.py"), WIN_DIR.replace("\\", "/") + "/vm_win.py")
        put(self.vm, TASKS, WIN_DIR.replace("\\", "/") + "/tasks.json")

    def op(self, operation: str, task_id: str, answer: str = "", timeout: float = 150) -> dict:
        out = self._op(operation, task_id, answer, timeout)
        if not out.get("ok") and str(out.get("message", "")).startswith("no helper JSON") and operation != "goal":
            # the first scheduled-task launch after a quiet spell can come back empty; the helper ops are idempotent
            print(f"[win] {operation} {task_id}: empty helper output, running it again", flush=True)
            time.sleep(10)
            out = self._op(operation, task_id, answer, timeout)
        return out

    def _op(self, operation: str, task_id: str, answer: str = "", timeout: float = 150) -> dict:
        from demo.winapps.vm import collect_job, run_interactive
        args = [WIN_PY, WIN_DIR + r"\vm_win.py", operation, task_id] + (["--answer", answer] if answer else [])
        result = with_retries(f"{operation} {task_id}", lambda: run_interactive(
            self.vm, f"everyday-{operation}-{task_id}", {"command": args, "cwd": WIN_DIR}, timeout=timeout))
        for _ in range(8):
            lines = [line for line in str(result.get("stdout") or "").splitlines() if line.strip()]
            if lines:
                try:
                    return json.loads(lines[-1])
                except json.JSONDecodeError:
                    pass
            time.sleep(0.4)
            if result.get("jobdir"):
                result = {**result, **collect_job(self.vm, str(result["jobdir"]))}
        return {"ok": False, "message": "no helper JSON: " + str(result.get("stderr", ""))[-300:]}


def check_task(host: Any, task: dict, answer: str) -> dict:
    """Score one finished attempt: answers on the host against live values, state in the VM."""
    if task["check"]["type"] == "answer":
        try:
            passed, message = live.check_answer(task["check"]["answer"], answer)
        except Exception as exc:
            return {"ok": False, "passed": False, "message": f"live source error: {exc}"}
        return {"ok": True, "passed": passed, "message": message}
    result: dict = {}
    for attempt in range(3):  # an app query (Notes, Calendar) can hang once; the state it reads does not change
        result = host.op("check", task["id"], answer)
        if result.get("ok", True):
            return result
        time.sleep(8)
    return {**result, "message": "CHECK ERROR " + str(result.get("message"))}


# ------------------------------------------------------------------ agent attempts (demo execute, patched helpers)

def bench_task(task: dict) -> SimpleNamespace:
    return SimpleNamespace(id=task["id"], goal=task["request"], split="held_out", held_out=True,
                           max_calls=int(task["max_calls"]), timeout_seconds=int(task["timeout_seconds"]))


def run_attempt(agent_spec: str, task: dict, host: Any, out: Path) -> dict:
    if plat(task) == "mac":
        import demo.macapps.bench as B

        def helper_command(operation: str, task_id: str = "", answer: str = "") -> list[str]:
            return ["__everyday__", operation, task_id, answer]

        original = B.remote_json

        def remote_json(vm: Any, args: list[str], timeout: float = 30.0) -> dict:
            if not args or args[0] != "__everyday__":
                return original(vm, args, timeout)
            _, operation, task_id, answer = args
            if operation == "prepare":
                return host.op("prepare", task_id, timeout=180)
            if operation == "check":
                result = check_task(host, task, answer)
                host.op("cleanup", task_id)  # the Mac bench has no cleanup call of its own
                return result
            return host.op(operation, task_id, answer)
        B.remote_helper_command, B.remote_json = helper_command, remote_json
        agent = B.resolve_agent(agent_spec)
        return B.execute(agent, "tiny-grounder", bench_task(task), 0, out, host.vm, int(task["timeout_seconds"]))
    import demo.winapps.bench as B

    def run_helper(vm: Any, operation: str, task_id: str, answer: str = "", timeout: float = 90.0, turn: Any = None) -> dict:
        if operation == "check":
            return check_task(host, task, answer)
        return host.op(operation, task_id, answer, timeout=max(timeout, 150))
    B.run_helper = run_helper
    agent = B.resolve_agent(agent_spec)
    return B.execute(agent, "tiny-grounder", bench_task(task), 0, out, host.vm, int(task["timeout_seconds"]))


def record_path(out: Path, agent_spec: str, task_id: str) -> Path:
    """The demo names a record after the whole agent spec ("claude:claude-haiku-5-5" -> claude-claude-haiku-5-5)."""
    from demo.cli_bench import slug
    return out / "logs" / f"{slug(agent_spec)}__tiny-grounder__{task_id}__0.json"


def spent(roots: list[Path]) -> float:
    total = 0.0
    for root in roots:
        for path in root.glob("*/logs/*.json"):
            try:
                total += float(json.loads(path.read_text(encoding="utf-8")).get("cost_usd") or 0)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
    return total


# ------------------------------------------------------------------ infrastructure failures

RERUN_REASONS = ("reset/setup failed", "infra:")
# ssh/scp transport failures seen from the Windows VM's sshd; a record that shows one is not an agent result
INFRA_PATTERNS = re.compile(r"scp: Connection closed|Connection closed by \S+ port|Connection reset by peer|"
                            r"kex_exchange_identification|ssh: connect to host|Connection timed out during banner|"
                            r"client_loop: send disconnect|Broken pipe|no helper JSON")
TASK_TRIES = 4
TASK_BACKOFF = 60  # seconds, doubled per attempt, waited with the VM lock released


def infra_error(record: dict, out: Path) -> str:
    """The first transport failure in a record or its server log ("" if none)."""
    texts = [json.dumps(record, ensure_ascii=False)]
    server_log = Path(str(record.get("server_log") or ""))
    if server_log.name and not server_log.is_absolute():
        server_log = out / "logs" / server_log.name
    if server_log.name and server_log.is_file():
        texts.append(server_log.read_text(encoding="utf-8", errors="replace"))
    for text in texts:
        found = INFRA_PATTERNS.search(text)
        if found:
            return found.group(0)
    return ""


def mark_invalid(path: Path, record: dict, reason: str) -> dict:
    record = {**record, "valid": False, "success": False, "invalid_reason": reason}
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return record


def attempt_with_backoff(agent_spec: str, task: dict, host: Any, out: Path, log: Path,
                         tries: int = TASK_TRIES, backoff: float = TASK_BACKOFF, sleep=time.sleep) -> dict | None:
    """One scored attempt per task. A transport failure before the agent starts (deploy, setup) is retried with
    backoff; after the last try, or when the failure hit a finished attempt, the record is INVALID with an
    "infra:" reason, never an agent FAIL, and a rerun of the runner tries the task again."""
    path = record_path(out, agent_spec, task["id"])
    reason = ""
    for attempt in range(tries):
        record = None
        try:
            with VMLock(plat(task), task["id"], log):
                host.deploy()
                record = run_attempt(agent_spec, task, host, out)
        except Exception as exc:  # deploy or harness error before a record exists
            reason = f"infra: {type(exc).__name__}: {str(exc)[:160]}"
            print(f"   transport/harness error (try {attempt + 1}/{tries}): {reason}", flush=True)
        if record is not None:
            found = infra_error(record, out) if not record.get("success") else ""
            if found:
                # the agent ran against a broken transport: not an agent result
                return mark_invalid(path, record, f"infra: {found}")
            if str(record.get("invalid_reason", "")).startswith("reset/setup failed") and attempt < tries - 1:
                reason = str(record["invalid_reason"])
                aside = out.parent / "superseded"
                aside.mkdir(parents=True, exist_ok=True)
                for f in path.parent.glob(path.name.replace("__0.json", "__0*")):
                    f.replace(aside / f.name)
            else:
                return record
        if attempt < tries - 1:
            wait = backoff * 2 ** attempt
            print(f"   retrying in {wait:.0f}s", flush=True)
            sleep(wait)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        stub = {"task_id": task["id"], "agent": agent_spec, "config": "tiny-grounder", "goal": task["request"],
                "success": False, "check_ok": False, "done_called": False, "tool_calls": 0, "wall_seconds": 0,
                "cost_usd": 0.0}
        return mark_invalid(path, stub, reason or "infra: no record")
    return json.loads(path.read_text(encoding="utf-8"))


def vm_reachable(host: Any, timeout: float = 5.0) -> bool:
    """A plain TCP connect to the VM's ssh port: tells a VM that is down from a flaky sshd."""
    import socket
    try:
        with socket.create_connection((host.vm.host, int(getattr(host.vm, "port", 22) or 22)), timeout=timeout):
            return True
    except OSError:
        return False


def wait_reachable(host: Any, minutes: float, sleep=time.sleep, check=vm_reachable) -> bool:
    end = time.time() + minutes * 60
    while not check(host):
        if time.time() >= end:
            return False
        sleep(30)
    return True


def load_agent_map(path: str) -> dict[str, str]:
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) and v for k, v in data.items()):
        raise SystemExit(f"--agent-map {path}: want a JSON object of task id / platform:surface / * -> agent spec")
    return data


def agent_for(task: dict, default: str, agent_map: dict[str, str]) -> str:
    """Most specific first: the task id, then "<platform>:<surface>" (mac:web, windows:desktop), then "*", then
    --agent. Records are named after the agent spec, so agents never overwrite each other's records."""
    for key in (task["id"], f"{task['platform']}:{task['surface']}", "*"):
        if key in agent_map:
            return agent_map[key]
    if not default:
        raise SystemExit(f"no agent for {task['id']}: pass --agent or add it (or *) to --agent-map")
    return default


def cmd_run(args: argparse.Namespace) -> int:
    tasks = [t for t in load_tasks() if plat(t) == args.platform and (not args.tasks or t["id"] in args.tasks)
             and (not args.surface or t["surface"] == args.surface)]
    agent_map = load_agent_map(args.agent_map)
    for task in tasks:
        agent_for(task, args.agent, agent_map)  # fail before any VM work when a task has no agent
    out_root = Path(args.out)
    out = out_root / args.platform
    out.mkdir(parents=True, exist_ok=True)
    host = Mac() if args.platform == "mac" else Win()
    deadline = time.time() + args.max_minutes * 60
    log = out_root / f"{args.platform}.log"
    for i, task in enumerate(tasks, 1):
        agent_spec = agent_for(task, args.agent, agent_map)
        existing = record_path(out, agent_spec, task["id"])
        if existing.exists():
            rec = json.loads(existing.read_text(encoding="utf-8"))
            if rec.get("valid", True) or not str(rec.get("invalid_reason", "")).startswith(RERUN_REASONS):
                continue
            # the VM transport failed (before or during the attempt): not a scored run, so set it aside and run again
            aside = out_root / "superseded"
            aside.mkdir(parents=True, exist_ok=True)
            for f in existing.parent.glob(existing.name.replace("__0.json", "__0*")):
                f.replace(aside / f.name)
        if time.time() > deadline:
            print(f"== deadline reached; rerun to resume ({datetime.now():%H:%M})", flush=True)
            return 0
        if args.budget:
            used = spent([out_root])
            if used + args.reserve > args.budget:
                print(f"== budget stop: ${used:.3f} spent, ${args.budget} budget (reserve ${args.reserve})", flush=True)
                return 0
        if not wait_reachable(host, args.unreachable_minutes):
            # the VM is down, not flaky: stop (releasing the caller's locks) instead of writing INVALID records
            print(f"== VM unreachable for {args.unreachable_minutes} min; stopping ({datetime.now():%H:%M})", flush=True)
            return 3
        print(f"== {datetime.now():%H:%M:%S} [{i}/{len(tasks)}] {task['id']}: {task['request']}", flush=True)
        record = attempt_with_backoff(agent_spec, task, host, out, log)
        if record is not None:
            state = "PASS" if record.get("success") else ("INVALID" if not record.get("valid", True) else "FAIL")
            print(f"   {state} wall={record.get('wall_seconds')}s calls={record.get('tool_calls')} "
                  f"cost={record.get('cost_usd')} done={record.get('done_called')} answer={str(record.get('answer'))[:60]!r} "
                  f"checker={str(record.get('checker_message') or record.get('invalid_reason'))[:140]}", flush=True)
        time.sleep(GAP_SECONDS)
    print(f"== {args.platform} done ({datetime.now():%H:%M})", flush=True)
    return 0


# ------------------------------------------------------------------ checker validation

def cmd_validate(args: argparse.Namespace) -> int:
    """For each task: setup, then the checker must FAIL on the untouched state; then the scripted goal (not the GUI)
    must make it PASS where one exists. Answer tasks are checked with a wrong and a correct (live) answer."""
    tasks = [t for t in load_tasks() if plat(t) == args.platform and (not args.tasks or t["id"] in args.tasks)]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results_path = out / f"validate-{args.platform}.jsonl"
    done = {}
    if results_path.exists():
        for line in results_path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            done[row["id"]] = row
    host = Mac() if args.platform == "mac" else Win()
    for task in tasks:
        if task["id"] in done and not args.redo:
            continue
        row: dict[str, Any] = {"id": task["id"], "checker_type": task["checker_type"]}
        with VMLock(args.platform, "validate " + task["id"], out / "validate.log"):
            host.deploy()
            prep = host.op("prepare", task["id"], timeout=180)
            row["prepare"] = prep.get("message")
            if not prep.get("ok"):
                row.update(untouched="setup_failed", goal="skipped")
            else:
                if task["check"]["type"] == "answer":
                    wrong = check_task(host, task, live.WRONG_ANSWER)
                    row["untouched"] = "fail" if not wrong.get("passed") else "PASSED_WRONGLY"
                    try:
                        good_answer = live.expected_answer(task["check"]["answer"])
                        good = check_task(host, task, good_answer)
                        row["goal"] = "pass" if good.get("passed") else "FAILED"
                        row["goal_message"] = f"{good_answer!r}: {good.get('message')}"
                    except Exception as exc:
                        row.update(goal="FAILED", goal_message=f"live source error: {exc}")
                elif task["check"]["type"] == "answer_winver":
                    wrong = host.op("check", task["id"], live.WRONG_ANSWER)
                    row["untouched"] = "fail" if not wrong.get("passed") else "PASSED_WRONGLY"
                    row["goal"] = "not_scripted"
                else:
                    untouched = host.op("check", task["id"])
                    row["untouched"] = ("fail" if untouched.get("ok") and not untouched.get("passed") else
                                        "PASSED_WRONGLY" if untouched.get("passed") else "error")
                    row["untouched_message"] = untouched.get("message")
                    if task.get("goal"):
                        g = host.op("goal", task["id"], timeout=180)
                        passed = host.op("check", task["id"]) if g.get("ok") else g
                        row["goal"] = "pass" if passed.get("passed") else "FAILED"
                        row["goal_message"] = passed.get("message")
                    else:
                        row["goal"] = "not_scripted"
            host.op("cleanup", task["id"])
        print(json.dumps(row, ensure_ascii=False)[:400], flush=True)
        done[task["id"]] = row
        results_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in done.values()), encoding="utf-8")
        time.sleep(args.gap)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--agent", default="", help="claude:<model>, codex:<model>, devin:<model>, planner:<config name> "
                     "or planner:<path/to/config.toml> (anything the demo benches' resolve_agent accepts)")
    run.add_argument("--agent-map", default="", help="JSON file mapping task id (or platform:surface, or *) to an "
                     "agent spec, for a different agent per task; --agent is the fallback")
    run.add_argument("--platform", choices=["mac", "win"], required=True)
    run.add_argument("--out", required=True)
    run.add_argument("--tasks", nargs="*")
    run.add_argument("--surface", choices=["desktop", "web"], help="only desktop or only web tasks")
    run.add_argument("--max-minutes", type=float, default=105)
    run.add_argument("--unreachable-minutes", type=float, default=10,
                     help="stop when the VM ssh port has not answered for this long")
    run.add_argument("--budget", type=float, default=0.0, help="stop before the summed cost_usd under --out would pass this")
    run.add_argument("--reserve", type=float, default=0.15, help="assumed worst cost of the next task")
    val = sub.add_parser("validate")
    val.add_argument("--platform", choices=["mac", "win"], required=True)
    val.add_argument("--out", default="runs/everyday/validate")
    val.add_argument("--tasks", nargs="*")
    val.add_argument("--redo", action="store_true")
    val.add_argument("--gap", type=float, default=GAP_SECONDS)
    args = parser.parse_args(argv)
    return cmd_run(args) if args.cmd == "run" else cmd_validate(args)


if __name__ == "__main__":
    raise SystemExit(main())
