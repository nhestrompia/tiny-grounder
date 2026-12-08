"""Run one named arm of the cross-surface development canary."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal


REPO = Path(__file__).resolve().parents[1]
Failure = Literal[
    "missing structure (absent from AX)", "unnamed control",
    "bad budget compression", "paraphrase or icon miss", "action or planning error",
    "harness or isolation",
]
FAILURE_CLASSES = (
    "missing structure (absent from AX)", "unnamed control",
    "bad budget compression", "paraphrase or icon miss", "action or planning error",
    "harness or isolation",
)
ORACLE_ARM = "tiny-grounder-oracle"
VISUAL_ARM = "tiny-grounder-visual"
SCREENSHOT_ARM = "screenshot-only"
GROUNDER_ARMS = {"tiny-grounder", "grounder", ORACLE_ARM, VISUAL_ARM}
NATIVE_ARMS = GROUNDER_ARMS | {SCREENSHOT_ARM}


@dataclass(frozen=True)
class Task:
    id: str
    surface: str
    app: str
    check: str
    status: str = "ready"
    ax_gap_slice: bool = False
    gap_type: str | None = None


@dataclass(frozen=True)
class Attempt:
    answer: Any = None
    final_url: str = ""
    done: bool = False
    input_tokens: int | None = None
    tool_calls: int | None = None
    valid: bool = True
    trace: str | None = None
    failure_class: Failure | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    tool_response_bytes: int | None = None
    agent_tool_calls: int | None = None
    final_answer: str | None = None
    agent_error: str | None = None
    foreign_tools: tuple[str, ...] = ()
    screenshot_calls: int | None = None
    screenshot_image_bytes: int | None = None
    screenshot_tokens_est: int | None = None


@dataclass(frozen=True)
class Target:
    app: str
    title: str
    pid: int = 0
    handle: int = 0
    read_only: bool = False


@dataclass
class Prepared:
    prompt: str
    verify: Callable[[Attempt], bool]
    oracle: Callable[[], Attempt]
    oracle_kind: str
    start_url: str = ""
    storage_state: Path | None = None
    targets: tuple[Target, ...] = ()
    axdump: Path | None = None
    start_attempt: Attempt = Attempt()
    relevance_oracle: Path | None = None
    prompt_answer: str | None = None
    allowed_origins: tuple[str, ...] | None = None


class Unavailable(RuntimeError):
    """The task cannot run in this environment."""


Setup = Callable[[Task], AbstractContextManager[Prepared]]
RunArm = Callable[[Task, Prepared], Attempt]


def save_native_ax_snapshot(ready: Prepared, run_dir: Path | None, name: str) -> str | None:
    """Save an unbudgeted raw scoped axdump diagnostic; this is never exposed to the agent."""
    if run_dir is None or sys.platform != "darwin" or ready.axdump is None:
        return None
    from grounder.extract.ax import dump_page
    from grounder_tool.server.serialization import jsonable

    snapshots = {}
    for index, target in enumerate(ready.targets):
        surface = f"s{index}"
        try:
            snapshots[surface] = jsonable(dump_page(pid=target.pid, window_title=target.title, binary=ready.axdump, timeout=8))
        except Exception as exc:
            snapshots[surface] = {"error": type(exc).__name__, "target": jsonable(target)}
    path = run_dir / f"axdiag-{name}.json"
    path.write_text(json.dumps(snapshots, ensure_ascii=False, indent=2), encoding="utf-8")
    return path.name


def _ax_elements(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for page in snapshot.values():
        if isinstance(page, dict):
            out.extend(element for element in page.get("elements", []) if isinstance(element, dict))
    return out


def pre_tag_ax_failure(task: Task, snapshot: dict[str, Any]) -> str | None:
    """Deterministically pre-tag fixture AX-gap failures from raw AX evidence."""
    if not task.ax_gap_slice or not task.gap_type:
        return None
    elements = _ax_elements(snapshot)
    if task.gap_type == "unnamed":
        buttons = [element for element in elements if element.get("tag") == "AXButton"]
        generic = {"", "button", "axbutton", "image"}
        unnamed = [element for element in buttons if str(element.get("text") or "").strip().casefold() in generic]
        return "unnamed control" if len(unnamed) >= 4 else None
    if task.gap_type == "absent":
        key = task.id.rsplit("-", 1)[-1]
        labelled = [element for element in elements if key in str(element.get("text") or "").casefold()]
        buttons = [element for element in elements if element.get("tag") == "AXButton" and key in str(element.get("text") or "").casefold()]
        return "missing structure (absent from AX)" if not labelled and not buttons else None
    return None


def run_task(task: Task, setup: Setup, run_arm: RunArm | None, arm: str, run_dir: Path | None = None, repeat_index: int = 0) -> dict[str, Any]:
    start = time.perf_counter()
    row: dict[str, Any] = {
        "type": "task", "task_id": task.id, "surface": task.surface, "app": task.app, "arm": arm,
        "mode": "dry-run" if run_arm is None else "agent",
        "status": "error", "verified_success": None, "input_tokens": None, "ax_gap_slice": task.ax_gap_slice,
        "input_tokens_per_success": None, "wall_seconds": None, "tool_calls": None, "failure_class": None,
    }
    if task.status == "pending":
        return {**row, "status": "pending"}
    try:
        with setup(task) as ready:
            setup_snapshot = save_native_ax_snapshot(ready, run_dir, f"{task.id}-{arm}-r{repeat_index}-setup")
            if setup_snapshot:
                row["ax_snapshot_setup"] = setup_snapshot
            if run_arm is None:
                row["oracle_kind"] = ready.oracle_kind
                row["untouched_rejected"] = not ready.verify(ready.start_attempt)
                row["oracle_accepted"] = ready.verify(ready.oracle())
                row["status"] = "passed" if row["untouched_rejected"] and row["oracle_accepted"] else "failed"
            else:
                arm_start = time.perf_counter()
                attempt = run_arm(task, ready)
                row["wall_seconds"] = round(time.perf_counter() - arm_start, 3)
                verified = attempt.valid and attempt.done and ready.verify(attempt)
                failure_class = attempt.failure_class
                failure_source = "reviewed" if attempt.failure_class else "provisional"
                if attempt.valid and not verified and task.ax_gap_slice and ready.axdump is not None:
                    failure_snapshot = save_native_ax_snapshot(ready, run_dir, f"{task.id}-{arm}-r{repeat_index}-failure")
                    if failure_snapshot:
                        row["ax_snapshot_failure"] = failure_snapshot
                        try:
                            raw = json.loads((run_dir / failure_snapshot).read_text(encoding="utf-8")) if run_dir else {}
                            tagged = pre_tag_ax_failure(task, raw)
                            if tagged:
                                failure_class = tagged
                                failure_source = "deterministic-pre-tag"
                        except Exception:
                            pass
                if not attempt.valid:
                    failure_class = "harness or isolation"
                    failure_source = "deterministic"
                row.update(
                    status="invalid" if not attempt.valid and attempt.failure_class == "harness or isolation"
                    else "passed" if verified else "failed", verified_success=verified,
                    input_tokens=attempt.input_tokens, tool_calls=attempt.tool_calls,
                    input_tokens_per_success=attempt.input_tokens if verified else None,
                    failure_class=None if verified else (failure_class or "action or planning error"),
                    failure_class_source=None if verified else failure_source,
                    trace=attempt.trace, cached_input_tokens=attempt.cached_input_tokens,
                    output_tokens=attempt.output_tokens, tool_response_bytes=attempt.tool_response_bytes,
                    agent_tool_calls=attempt.agent_tool_calls, final_answer=attempt.final_answer,
                    agent_error=attempt.agent_error, foreign_tools=attempt.foreign_tools,
                    screenshot_calls=attempt.screenshot_calls, screenshot_image_bytes=attempt.screenshot_image_bytes,
                    screenshot_tokens_est=attempt.screenshot_tokens_est,
                )
    except Exception as exc:
        row.update(
            status="unavailable" if isinstance(exc, Unavailable) else "error",
            verified_success=None, input_tokens_per_success=None, failure_class=None,
            error=str(exc) if isinstance(exc, Unavailable) else type(exc).__name__,
        )
    row["elapsed_seconds"] = round(time.perf_counter() - start, 3)
    return row


def summarize(rows: list[dict[str, Any]], arm: str) -> dict[str, Any]:
    attempts = [row for row in rows if row["verified_success"] is not None]
    successes = sum(row["verified_success"] for row in attempts)
    counts = [row["input_tokens"] for row in attempts]
    times = [row["wall_seconds"] for row in attempts]

    def strata(key: str) -> dict[str, dict[str, int]]:
        grouped: dict[str, dict[str, int]] = {}
        for row in attempts:
            label = str(row.get(key))
            grouped.setdefault(label, {"attempts": 0, "verified_successes": 0, "valid_failures": 0})
            grouped[label]["attempts"] += 1
            grouped[label]["verified_successes"] += int(bool(row["verified_success"]))
            grouped[label]["valid_failures"] += int(row["verified_success"] is False)
        return grouped

    return {
        "type": "summary", "arm": arm, "attempts": len(attempts), "verified_successes": successes,
        "by_surface": strata("surface"), "by_ax_gap_slice": strata("ax_gap_slice"),
        "input_tokens_per_success": sum(counts) / successes
        if successes and all(count is not None for count in counts) else None,
        "wall_seconds_per_success": round(sum(times) / successes, 3)
        if successes and all(seconds is not None for seconds in times) else None,
        "screenshot_calls": sum(row.get("screenshot_calls") or 0 for row in attempts),
        "screenshot_image_bytes": sum(row.get("screenshot_image_bytes") or 0 for row in attempts),
        "screenshot_tokens_est": sum(row.get("screenshot_tokens_est") or 0 for row in attempts),
        "failure_classes": {name: sum(row["failure_class"] == name for row in attempts) for name in FAILURE_CLASSES},
    }


def task_set() -> tuple[Task, ...]:
    from tools.canary_desktop import TASKS as desktop
    from tools.canary_web import TASKS as web

    return web + desktop


def run_windows_agent(command: list[str], cwd: Path, timeout: int, env: dict[str, str]):
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                          errors="replace", creationflags=subprocess.CREATE_NEW_PROCESS_GROUP) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            return stdout, stderr, proc.returncode, False
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/pid", str(proc.pid), "/t", "/f"],
                           capture_output=True, check=False, timeout=10)
            proc.kill()
            stdout, stderr = proc.communicate(timeout=10)
            return stdout, stderr, proc.returncode, True


def run_arm(task: Task, ready: Prepared, *, arm: str, agent: Any, out: Path,
            timeout: int, max_calls: int) -> Attempt:
    from demo import cli_bench as bench
    from demo.browser import Task as BrowserTask
    from demo.mcp_server import CONFIG_HINTS

    config = bench.GROUNDER_MCP_CONFIG if arm in GROUNDER_ARMS else "vision" if arm == SCREENSHOT_ARM else arm
    rid = bench.new_launch_id(bench.run_id(agent, config, task.id, 1, arm))
    log = out / f"{rid}.server.jsonl"
    with tempfile.TemporaryDirectory(prefix="canary-agent-") as temp:
        workdir = Path(temp)
        if task.surface == "web":
            if config == bench.GROUNDER_MCP_CONFIG:
                argv = [
                    sys.executable, "-m", "grounder_tool.server.mcp_app", "--start-url", ready.start_url,
                    "--task-id", task.id, "--log", str(log), "--max-calls", str(max_calls),
                    "--no-desktop", "--allow-origins",
                    ",".join(ready.allowed_origins or ("http://localhost:7770", "http://localhost:7780")),
                    "--profile", "small", "--goal-context", "off", "--answer-format", "off",
                ]
                if ready.storage_state:
                    argv += ["--storage-state", str(ready.storage_state)]
            else:
                browser_task = BrowserTask(
                    id=task.id, start_url=ready.start_url, goal=ready.prompt_answer or ready.prompt, check={"url_regex": "."}, max_steps=max_calls,
                    storage_state=str(ready.storage_state) if ready.storage_state else "",
                )
                argv = bench.server_argv(browser_task, config, "", REPO / "dist", log, max_calls, True)
            environment = f"The browser starts at {ready.start_url}. Use it only to read or navigate."
        else:
            from dataclasses import asdict

            targets = json.dumps([asdict(target) for target in ready.targets])
            if arm == SCREENSHOT_ARM:
                argv = [
                    sys.executable, "-m", "tools.canary_vision_mcp", targets,
                    str(log), task.id, str(max_calls), str(ready.axdump or ""),
                ]
            else:
                argv = [
                    sys.executable, "-m", "tools.canary", "--serve-native", targets,
                    str(log), task.id, str(max_calls), str(ready.axdump or ""),
                ]
                if arm == VISUAL_ARM:
                    argv.append("--visual-fallback")
            environment = "Use only the provided task windows. Do not open other documents or change preferences."
            environment += ' Use done(result={"completed": true}) after changing the task state.'
            if arm == VISUAL_ARM:
                environment += ' If structure is missing or a control is unnamed, use screenshot(), ocr(), then act(action={"op":"click_at","x":X,"y":Y,"surface":S,"revision":R}) as a visual fallback.'
            elif arm == SCREENSHOT_ARM:
                environment += " Use only screenshot(surface=None), focus(surface), click_at(x, y, surface, revision), type_text(text, surface, revision, press_enter=False), and done(result); no accessibility tree or structured refs are available."
        hint = CONFIG_HINTS.get(config, "")
        if task.surface != "web" and arm == SCREENSHOT_ARM:
            hint = ""
        if arm == ORACLE_ARM:
            if ready.relevance_oracle is None:
                raise Unavailable("No relevance annotations for this task.")
            argv += ["--relevance-oracle", str(ready.relevance_oracle)]
        prompt_text = ready.prompt if config == bench.GROUNDER_MCP_CONFIG else (ready.prompt_answer or ready.prompt)
        prompt = (
            f"{prompt_text}\n\n{environment}\n"
            f"Use only the tools from the {bench.SERVER_NAME} MCP server. Do not use other tools. {hint}"
        )
        if agent.kind == "devin":
            stdout, _, code, timed_out, parsed = bench.run_devin(agent, prompt, argv, workdir, timeout, log)
        elif agent.kind == "claude":
            config_path = workdir / "mcp.json"
            config_path.write_text(json.dumps(bench.claude_mcp_config(argv)), encoding="utf-8")
            command = bench.claude_command(agent, prompt, config_path)
        else:
            command = bench.codex_command(agent, prompt, argv, workdir)
        if agent.kind != "devin":
            env = {**os.environ, "PYTHONPATH": str(REPO)}
            if sys.platform == "win32":
                stdout, _, code, timed_out = run_windows_agent(command, workdir, timeout, env)
            else:
                stdout, _, code, timed_out = bench.run_agent(command, workdir, timeout, env, log)
            parsed = bench.parse_claude(stdout) if agent.kind == "claude" else bench.parse_codex(stdout)
    (out / f"{rid}.agent.jsonl").write_text(stdout, encoding="utf-8")
    summary, calls = bench.read_server_log(log)
    agent_error = parsed.get("agent_error")
    if agent.kind == "devin":
        agent_error = (
            "Devin CLI timed out" if timed_out else f"Devin CLI exited with status {code}" if code != 0
            else agent_error or ("missing MCP server summary" if summary is None else None)
        )
    summary = summary or {}
    foreign = set(bench.foreign(parsed["agent_tools"])) - {
        "mcp:codex.list_mcp_resources", "mcp:codex.list_mcp_resource_templates",
    }
    valid = code == 0 and not timed_out and not foreign and not agent_error
    return Attempt(
        answer=summary.get("answer"), final_url=summary.get("final_url") or "",
        done=bool(summary.get("done_called") and summary.get("answer_ok", True)),
        input_tokens=parsed.get("input_tokens") if parsed.get("turns") else None,
        tool_calls=summary.get("calls", len(calls)), trace=log.name,
        valid=valid, failure_class="harness or isolation" if not valid else None,
        cached_input_tokens=parsed.get("cached_input_tokens"), output_tokens=parsed.get("output_tokens"),
        tool_response_bytes=parsed.get("tool_response_bytes"), agent_tool_calls=parsed.get("agent_tool_calls"),
        final_answer=parsed.get("final_answer"), agent_error=agent_error, foreign_tools=tuple(sorted(foreign)),
        screenshot_calls=summary.get("images"), screenshot_image_bytes=summary.get("image_bytes"),
        screenshot_tokens_est=summary.get("image_tokens_est"),
    )


def append(path: Path, rows: Iterator[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row) + "\n")
            stream.flush()
            if row["type"] == "task":
                detail = row.get("error") or row.get("oracle_kind")
                print(f"{row['task_id']}: {row['status']}" + (f" ({detail})" if detail else ""), flush=True)
                result.append(row)
    return result


def balanced_arm_order(seed: int, agent: str, slice_key: str, arms: tuple[str, ...], repeat_index: int = 0) -> list[str]:
    """Counterbalanced order per (agent, slice), Latin-rotation style and flipped on odd repeats."""
    order = list(arms)
    if len(order) < 2:
        return order
    key = int.from_bytes(hashlib.sha256(f"{seed}:{agent}:{slice_key}".encode()).digest()[:8], "big")
    offset = (key + repeat_index) % len(order)
    order = order[offset:] + order[:offset]
    if repeat_index % 2:
        order.reverse()
    return order


def shuffled_arm_order(seed: int, agent: str, task_id: str, arms: tuple[str, ...]) -> list[str]:
    return balanced_arm_order(seed, agent, task_id, arms, 0)


def main(argv: list[str] | None = None) -> int:
    from demo.competitor_specs import COMPETITOR_CONFIGS

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--serve-native"]:
        from tools.canary_desktop import serve_native

        encoded, log, task_id, max_calls, axdump = argv[1:6]
        native = argparse.ArgumentParser()
        native.add_argument("--relevance-oracle", type=Path)
        native.add_argument("--visual-fallback", action="store_true")
        native_args = native.parse_args(argv[6:])
        serve_native(tuple(Target(**target) for target in json.loads(encoded)), Path(log), task_id, int(max_calls),
                     Path(axdump) if axdump else None, native_args.relevance_oracle,
                     visual_fallback=native_args.visual_fallback)
        return 0

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--surface", choices=("web", "macos", "windows"), action="append")
    parser.add_argument("--task", action="append", help="task ID, repeatable")
    parser.add_argument(
        "--arm", choices=("tiny-grounder", "grounder", ORACLE_ARM, VISUAL_ARM, SCREENSHOT_ARM, *COMPETITOR_CONFIGS),
        action="append", help="arm to run; repeat for a paired randomized-order run",
    )
    parser.add_argument("--arm-seed", type=int, default=20261207, help="recorded seed for per-task arm order")
    parser.add_argument("--agent", help="claude:<model>, codex:<model>, or devin:<model>. Required outside dry runs.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--list", action="store_true", help="list tasks without setup or agent access")
    parser.add_argument("--webarena-root", type=Path, default=REPO / "runs/webarena")
    parser.add_argument("--axdump", type=Path, help="release axdump binary")
    parser.add_argument("--fixture", type=Path, help="GrounderFixture executable inside its app bundle")
    parser.add_argument("--timeout", type=int, default=360)
    parser.add_argument("--max-calls", type=int, default=60)
    parser.add_argument("--repeats", type=int, default=1, help="balanced repeat count per applicable arm")
    args = parser.parse_args(argv)
    arms = tuple(dict.fromkeys(args.arm or ("tiny-grounder",)))
    oracle_enabled = ORACLE_ARM in arms
    if oracle_enabled:
        from tools.canary_oracle import ANNOTATED_TASKS, prepare_native_oracle, write_web_annotations

    tasks = [task for task in task_set()
             if (not args.surface or task.surface in args.surface) and (not args.task or task.id in args.task)
             and (not oracle_enabled or task.id in ANNOTATED_TASKS)]
    if not tasks or (args.task and set(args.task) != {task.id for task in tasks}):
        parser.error("task selection contains an unknown or excluded ID")
    if args.list:
        for task in tasks:
            print(f"{task.id}\t{task.surface}\t{task.app}\t{task.status}\t{task.check}")
        return 0
    if args.timeout <= 0 or args.max_calls <= 0 or args.repeats <= 0:
        parser.error("--timeout, --max-calls, and --repeats must be positive")
    if args.dry_run and args.agent:
        parser.error("--dry-run does not accept an agent")
    if args.dry_run and len(arms) != 1:
        parser.error("--dry-run accepts exactly one arm; arm order is an agent-run concern")

    agent = None
    if not args.dry_run:
        from demo.cli_bench import parse_agent

        if not args.agent:
            parser.error("--agent is required for an agent run")
        try:
            agent = parse_agent(args.agent)
        except ValueError as exc:
            parser.error(str(exc))
        for arm_name in arms:
            if arm_name not in NATIVE_ARMS and any(task.surface != "web" for task in tasks):
                parser.error("existing comparator arms support only web tasks; select --surface web")
        if VISUAL_ARM in arms and any(task.surface == "web" for task in tasks):
            parser.error("tiny-grounder-visual is a native visual-fallback arm; select --surface macos or windows")

    from tools.canary_desktop import prepare_desktop
    from tools.canary_web import prepare_web

    def setup_for(task: Task, arm_name: str) -> AbstractContextManager[Prepared]:
        use_oracle = arm_name == ORACLE_ARM and not args.dry_run
        if task.surface == "web":
            if use_oracle:
                return prepare_web(task, args.webarena_root.resolve(), oracle_setup=write_web_annotations)
            return prepare_web(task, args.webarena_root.resolve())
        prepared = prepare_desktop(task, args.axdump, args.fixture)
        return prepare_native_oracle(task, prepared) if use_oracle else prepared

    parent = REPO / "runs" / "canary"
    parent.mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="run-", dir=parent))
    path = out / "results.jsonl"

    runners: dict[str, RunArm] = {}
    if agent is not None:
        def make_runner(arm_name: str) -> RunArm:
            def run(task: Task, ready: Prepared) -> Attempt:
                return run_arm(task, ready, arm=arm_name, agent=agent, out=out,
                               timeout=args.timeout, max_calls=args.max_calls)
            return run

        runners = {arm_name: make_runner(arm_name) for arm_name in arms}

    def records() -> Iterator[dict[str, Any]]:
        rows = []
        for task in tasks:
            slice_key = f"{task.surface}:{'ax-gap' if task.ax_gap_slice else 'general'}"
            for repeat_index in range(args.repeats):
                order = list(arms) if agent is None else balanced_arm_order(
                    args.arm_seed, args.agent or "", slice_key, arms, repeat_index,
                )
                for index, arm_name in enumerate(order):
                    row = run_task(
                        task, lambda selected, arm_name=arm_name: setup_for(selected, arm_name),
                        runners.get(arm_name), arm_name, run_dir=out, repeat_index=repeat_index,
                    )
                    if args.agent:
                        row["agent"] = args.agent
                        row["arm_order"] = order
                        row["arm_order_seed"] = args.arm_seed
                        row["arm_order_index"] = index
                        row["repeat_index"] = repeat_index
                    rows.append(row)
                    yield row
        for arm_name in arms:
            yield summarize([row for row in rows if row["arm"] == arm_name], arm_name)

    rows = append(path, records())
    print(path)
    return int(any(row["status"] not in {"passed", "pending"} for row in rows))


if __name__ == "__main__":
    from tools.canary import main as entry

    sys.exit(entry())
