"""Build leakage-safe step-level SFT data by replaying teacher wins on the current grounder tool."""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable

from tools.local_agent_bench import (
    MAX_RESULT_CHARS,
    REPO,
    AgentOptions,
    BenchTask,
    add_terminal_tool,
    arm_session,
    execute_call,
    finalize_trace,
    load_webarena_dev_tasks,
    ollama_tools,
    score_webarena,
    specs_from_mcp,
    system_prompt,
    truncate_result,
)

EXPLORE = REPO / "runs/webarena/explore128"
RUN_SCRIPT = REPO / "runs/local-agent/run_webarena_dev.sh"
RULES_FILE = REPO / "runs/local-agent/prompts/m2-rules.txt"
REF_RE = re.compile(r"^[^\s:]+:r\d+:[^\s:]+$")


@dataclass(frozen=True)
class TeacherCall:
    n: int
    name: str
    args: dict[str, Any]
    teacher_error: bool
    teacher_result: str


@dataclass(frozen=True)
class PoolRun:
    run: str
    task: str
    family: str
    teacher: str
    site: str


@dataclass
class EffectiveStep:
    n: int
    name: str
    args: dict[str, Any]
    observation: str
    teacher_args: dict[str, Any]
    corrected: bool = False


@dataclass
class ReplayResult:
    run: str
    task: str
    teacher: str
    family: str
    answer: str
    terminal: bool
    error_calls: int
    dropped_calls: int
    steps: list[EffectiveStep]
    replay_seconds: float
    score: float = 0.0
    status: str = "unscored"
    drop_details: list[dict[str, Any]] = field(default_factory=list)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def eval_task_ids(run_script: Path = RUN_SCRIPT) -> list[str]:
    match = re.search(r'TASKS="\$\{TASKS:-([^}]+)\}"', run_script.read_text(encoding="utf-8"))
    if not match:
        raise ValueError(f"could not parse eval task list from {run_script}")
    return match.group(1).split()


def teacher_kind(agent: str) -> str:
    if agent.startswith("claude:"):
        return "haiku"
    if agent.startswith("codex:"):
        return "luna"
    return agent.split(":", 1)[0]


def verify_pool(scores_path: Path, tasks: Iterable[BenchTask], eval_ids: list[str]) -> list[PoolRun]:
    by_task = {task.id: task for task in tasks}
    eval_families = {by_task[task_id].family for task_id in eval_ids if task_id in by_task}
    winners: dict[str, dict[str, dict[str, Any]]] = {}
    for row in read_jsonl(scores_path):
        if row.get("arm") == "grounder" and float(row.get("score") or 0) >= 1.0:
            winners.setdefault(row["task"], {})[teacher_kind(row.get("agent", ""))] = row
    pool: list[PoolRun] = []
    for task_id, teachers in sorted(winners.items(), key=lambda item: int(item[0][3:])):
        task = by_task.get(task_id)
        if task is None or task.family in eval_families or len(teachers) < 2:
            continue
        for teacher in ("haiku", "luna"):
            row = teachers.get(teacher)
            if row:
                pool.append(PoolRun(row["run"], task_id, task.family, teacher, task.site))
    expected = {"wa-387", "wa-300", "wa-120", "wa-275", "wa-323", "wa-24", "wa-210", "wa-213", "wa-290", "wa-243"}
    found = {run.task for run in pool}
    if found != expected or len(pool) != 20:
        raise ValueError(f"leakage-safe pool mismatch: tasks={sorted(found)} runs={len(pool)}")
    return pool


def load_teacher_calls(path: Path) -> list[TeacherCall]:
    calls = []
    for event in read_jsonl(path):
        if event.get("type") != "call":
            continue
        calls.append(TeacherCall(
            int(event["n"]), str(event["name"]), dict(event.get("args") or {}),
            bool(event.get("is_error")), str(event.get("result") or ""),
        ))
    if not calls:
        raise ValueError(f"no teacher calls in {path}")
    return calls


def compact_args(args: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in args.items() if value is not None}


def canonical_action(action: dict[str, Any]) -> dict[str, Any]:
    out = dict(action)
    if out.get("op") in {"input", "fill"} and "fields" not in out:
        out["op"] = "type"
    if out.get("op") == "press":
        out["op"] = "key"
    if out.get("op") == "key" and "chord" not in out and "key" in out:
        out["chord"] = out.pop("key")
    if out.get("op") and "type" in out:
        out.pop("type", None)
    if str(out.get("chord", "")).casefold() in {"enter", "return"}:
        out["chord"] = "ENTER"
    return out


def translate_teacher_call(call: TeacherCall) -> dict[str, Any]:
    args = compact_args(call.args)
    if call.name == "act" and isinstance(args.get("action"), dict):
        args["action"] = canonical_action(args["action"])
    if call.name == "read_rows" and args.get("max_pages") == 20:
        args.pop("max_pages")
    if call.name == "done" and "answer" in args and "result" not in args:
        args["result"] = {"answered": args.pop("answer")}
    return args


def parse_payload(text: str) -> dict[str, Any]:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def walk_dicts(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_dicts(child)


def ref_entries(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in walk_dicts(payload) if isinstance(item.get("ref"), str)]


def teacher_ref_entries(calls: list[TeacherCall]) -> dict[str, dict[str, Any]]:
    entries = {}
    for call in calls:
        for item in ref_entries(parse_payload(call.teacher_result)):
            entries.setdefault(item["ref"], item)
    return entries


def canonical_label(value: Any) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).split())


def entry_label(entry: dict[str, Any]) -> str:
    for key in ("label", "text", "name", "title"):
        if entry.get(key):
            return str(entry[key])
    return ""


def ref_match_score(teacher: dict[str, Any], current: dict[str, Any]) -> float:
    old_label, new_label = canonical_label(entry_label(teacher)), canonical_label(entry_label(current))
    if not old_label or not new_label:
        return 0.0
    score = 0.0
    if old_label == new_label:
        score += 5.0
    elif old_label in new_label or new_label in old_label:
        score += 3.0
    else:
        return 0.0
    if teacher.get("role") and teacher.get("role") == current.get("role"):
        score += 2.0
    if teacher.get("parent") is not None and teacher.get("parent") == current.get("parent"):
        score += 1.0
    if teacher.get("href") and teacher.get("href") == current.get("href"):
        score += 2.0
    return score


def best_ref_match(teacher: dict[str, Any], payloads: list[dict[str, Any]]) -> str:
    best: list[tuple[float, str]] = []
    for payload in reversed(payloads):
        scored = []
        for item in ref_entries(payload):
            score = ref_match_score(teacher, item)
            if score >= 6.0:
                scored.append((score, item["ref"]))
        if scored:
            best = sorted(scored, reverse=True)
            break
    if not best or len(best) > 1 and best[0][0] - best[1][0] < 1.0:
        return ""
    winners = [ref for score, ref in best if score == best[0][0]]
    return winners[0] if len(winners) == 1 else ""


def rewrite_refs(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        return mapping.get(value, value) if REF_RE.fullmatch(value) else value
    if isinstance(value, list):
        return [rewrite_refs(item, mapping) for item in value]
    if isinstance(value, dict):
        return {key: rewrite_refs(child, mapping) for key, child in value.items()}
    return value


def refs_in_value(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value} if REF_RE.fullmatch(value) else set()
    if isinstance(value, list):
        return set().union(*(refs_in_value(item) for item in value)) if value else set()
    if isinstance(value, dict):
        return set().union(*(refs_in_value(item) for item in value.values())) if value else set()
    return set()


def rebind_action_refs(args: dict[str, Any], teacher_refs: dict[str, dict[str, Any]], payloads: list[dict[str, Any]]) -> dict[str, Any]:
    refs = refs_in_value(args.get("action", {}))
    mapping = {}
    for ref in refs:
        if ref in teacher_refs:
            fresh = best_ref_match(teacher_refs[ref], payloads)
            if fresh and fresh != ref:
                mapping[ref] = fresh
    return {**args, "action": rewrite_refs(args.get("action", {}), mapping)} if mapping else args


def corrected_call(text: str) -> dict[str, Any] | None:
    error = parse_payload(text).get("error")
    if not isinstance(error, dict):
        return None
    recovery = error.get("recovery") if isinstance(error.get("recovery"), dict) else {}
    for candidate in (error.get("corrected_call"), recovery.get("corrected_call")):
        if isinstance(candidate, dict) and isinstance(candidate.get("tool"), str) and isinstance(candidate.get("arguments"), dict):
            return candidate
    return None


def raw_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"function": {"name": name, "arguments": args}}


def redundant(name: str, args: dict[str, Any], steps: list[EffectiveStep]) -> bool:
    return bool(steps and steps[-1].name == name and steps[-1].args == args)


async def execute_translated(
    call: TeacherCall,
    args: dict[str, Any],
    session: Any,
    tools: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    outcome = await execute_call(raw_call(call.name, args), session, tools)
    if not outcome["is_error"]:
        return outcome, args, False
    correction = corrected_call(outcome["text"])
    if not correction or correction["tool"] != call.name:
        return outcome, args, False
    corrected_args = compact_args(dict(correction["arguments"]))
    corrected = await execute_call(raw_call(call.name, corrected_args), session, tools)
    if not corrected["is_error"]:
        return corrected, corrected_args, True
    return outcome, args, False


def ensure_state() -> None:
    subprocess.run(
        [sys.executable, "-m", "tools.webarena_smoke16", "ensure-state"],
        cwd=REPO, check=True, capture_output=True, text=True, timeout=1800,
    )


def replay_paths(out: Path, run: str) -> tuple[Path, Path]:
    return out / "replays" / f"{run}.json", out / "replays" / f"{run}.steps.json"


def write_replay_record(logs_dir: Path, result: ReplayResult) -> None:
    answer_value = result.answer
    record = {
        "run_id": result.run, "task": result.task, "arm": "grounder",
        "agent": f"teacher-replay:{result.teacher}", "answer": answer_value,
        "input_tokens": 0, "output_tokens": 0, "tool_errors": result.error_calls,
    }
    (logs_dir / f"{result.run}.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def replay_args(call: TeacherCall, teacher_refs: dict[str, dict[str, Any]], payloads: list[dict[str, Any]]) -> dict[str, Any]:
    args = translate_teacher_call(call)
    return rebind_action_refs(args, teacher_refs, payloads) if call.name == "act" else args


async def replay_pool_run(run: PoolRun, task: BenchTask, out: Path) -> ReplayResult:
    logs_dir = out / "replays" / "logs"
    calls = load_teacher_calls(EXPLORE / "logs" / f"{run.run}.server.jsonl")
    teacher_refs = teacher_ref_entries(calls)
    started = time.monotonic()
    steps: list[EffectiveStep] = []
    drop_details: list[dict[str, Any]] = []
    dropped = errors = 0
    answer = ""
    terminal = False
    async with arm_session("grounder", task, logs_dir, run.run, "small") as session:
        listed = await session.list_tools()
        specs, _synthetic = add_terminal_tool(specs_from_mcp(listed.tools))
        tools = {spec.name: spec for spec in specs}
        current_payloads: list[dict[str, Any]] = []
        for call in calls:
            args = replay_args(call, teacher_refs, current_payloads)
            if redundant(call.name, args, steps):
                dropped += 1
                drop_details.append({"n": call.n, "name": call.name, "reason": "redundant"})
                continue
            outcome, effective_args, corrected = await execute_translated(call, args, session, tools)
            if outcome["is_error"]:
                errors += 1
                dropped += 1
                drop_details.append({"n": call.n, "name": call.name, "reason": outcome["code"] or "error", "detail": outcome["text"][:500]})
                continue
            payload = parse_payload(outcome["text"])
            if payload:
                current_payloads.append(payload)
            steps.append(EffectiveStep(call.n, call.name, effective_args, outcome["text"], call.args, corrected))
            if outcome["terminal"]:
                answer = str(outcome.get("answer") or "")
                terminal = True
                break
    finalize_trace(logs_dir, run.run)
    result = ReplayResult(run.run, run.task, run.teacher, run.family, answer, terminal, errors, dropped,
                          steps, round(time.monotonic() - started, 3), drop_details=drop_details)
    write_replay_record(logs_dir, result)
    return result


def serialize_replay(result: ReplayResult) -> dict[str, Any]:
    row = asdict(result)
    row["step_count"] = len(result.steps)
    return row


def save_replay(out: Path, result: ReplayResult) -> None:
    path, steps_path = replay_paths(out, result.run)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(serialize_replay(result), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    write_jsonl(steps_path, [asdict(step) for step in result.steps])


def load_steps(path: Path) -> list[EffectiveStep]:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if not text.strip():
        return []
    if text.lstrip().startswith("["):
        return [EffectiveStep(**item) for item in json.loads(text)]
    return [EffectiveStep(**item) for item in read_jsonl(path)]


def load_cached_replays(out: Path) -> dict[str, ReplayResult]:
    results = {}
    for path in sorted((out / "replays").glob("*.json")):
        if path.name.endswith(".steps.json"):
            continue
        row = json.loads(path.read_text(encoding="utf-8"))
        steps = load_steps(out / "replays" / f"{row['run']}.steps.json")
        row["steps"] = steps
        row.pop("step_count", None)
        results[row["run"]] = ReplayResult(**row)
    return results


def apply_scores(out: Path, replays: dict[str, ReplayResult]) -> list[dict[str, Any]]:
    scores = score_webarena(out / "replays")
    by_run = {row["run"]: row for row in scores}
    for run, result in replays.items():
        score = by_run.get(run, {})
        result.score = float(score.get("score") or 0.0)
        result.status = str(score.get("status") or "unscored")
        save_replay(out, result)
    return scores


def user_message(task: BenchTask) -> str:
    return f"The browser is already open at the task start page: {task.start_url}\n\nTask: {task.goal}"


def call_id(index: int) -> str:
    return f"call_{index:03d}"


def assistant_call_message(name: str, args: dict[str, Any], index: int, reasoning: str = "") -> dict[str, Any]:
    message = {
        "role": "assistant", "content": "",
        "tool_calls": [{"id": call_id(index), "type": "function", "function": {"name": name, "arguments": args}}],
    }
    if reasoning:
        message["reasoning_content"] = reasoning
    return message


def tool_result_message(step: EffectiveStep, index: int) -> dict[str, Any]:
    return {
        "role": "tool", "tool_call_id": call_id(index), "name": step.name,
        "content": truncate_result(step.observation, MAX_RESULT_CHARS),
    }


def reasoning_for(step: EffectiveStep) -> str:
    reasons = {
        "snapshot": "I need to orient on the current page before choosing a destination, control, or query.",
        "open": "The next step is to open the observed destination that best matches the objective.",
        "find": "I will search the current page evidence for the target before acting.",
        "act": "I will perform one UI action with a fresh observed ref.",
        "read_rows": "The target collection is ready, so I will copy its schema exactly and read the needed rows.",
        "done": "The evidence is complete, so I will finish with the tagged answer.",
    }
    return reasons.get(step.name, "I will take the next evidence-grounded step.")


def normalized_step(step: EffectiveStep) -> EffectiveStep:
    data = parse_payload(step.observation).get("data")
    if not isinstance(data, dict):
        return step
    if step.name == "act" and isinstance(data.get("action"), dict):
        return replace(step, args={**step.args, "action": canonical_action(data["action"])})
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    if step.name == "done" and result.get("type"):
        kind = result["type"]
        if kind == "answered":
            tagged = {"answered": result.get("value")}
        elif kind == "completed":
            tagged = {"completed": True}
        else:
            tagged = {kind: result.get("reason", "")}
        args = {"result": tagged}
        if "schema" in step.args:
            args["schema"] = step.args["schema"]
        return replace(step, args=args)
    return step


def build_step_records(
    task: BenchTask,
    steps: list[EffectiveStep],
    tool_payload: list[dict[str, Any]],
    system: str,
) -> list[dict[str, Any]]:
    base = [{"role": "system", "content": system}, {"role": "user", "content": user_message(task)}]
    history: list[dict[str, Any]] = []
    records = []
    for index, raw_step in enumerate(steps):
        step = normalized_step(raw_step)
        target = assistant_call_message(step.name, step.args, index, reasoning_for(step))
        records.append({"tools": tool_payload, "messages": [*base, *history, target]})
        history.append(assistant_call_message(step.name, step.args, index))
        history.append(tool_result_message(step, index))
    return records


async def capture_tool_payload(task: BenchTask, out: Path) -> list[dict[str, Any]]:
    async with arm_session("grounder", task, out / "schema-logs", "schema-capture", "small") as session:
        listed = await session.list_tools()
        specs, _synthetic = add_terminal_tool(specs_from_mcp(listed.tools))
        return ollama_tools(specs)


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def split_task_ids(validation_tasks: list[str]) -> set[str]:
    if len(validation_tasks) != 2:
        raise ValueError("exactly two whole validation tasks are required")
    return set(validation_tasks)


def build_datasets(
    replays: dict[str, ReplayResult],
    tasks: dict[str, BenchTask],
    tool_payload: list[dict[str, Any]],
    system: str,
    validation_tasks: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    valid_ids = split_task_ids(validation_tasks)
    train: list[dict[str, Any]] = []
    valid: list[dict[str, Any]] = []
    manifest: dict[str, Any] = {"validation_tasks": sorted(valid_ids), "runs": {}}
    for run, result in sorted(replays.items()):
        if result.score < 1.0:
            manifest["runs"][run] = {"task": result.task, "kept": False, "score": result.score, "steps": 0}
            continue
        records = build_step_records(tasks[result.task], result.steps, tool_payload, system)
        target = valid if result.task in valid_ids else train
        target.extend(records)
        manifest["runs"][run] = {"task": result.task, "kept": True, "score": result.score, "steps": len(records)}
    manifest["train_records"] = len(train)
    manifest["valid_records"] = len(valid)
    return train, valid, manifest


def dataset_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    lengths = []
    for row in records:
        target = row["messages"][-1]["tool_calls"][0]["function"]["name"]
        counts[target] = counts.get(target, 0) + 1
        lengths.append(len(json.dumps(row, ensure_ascii=False)))
    return {"records": len(records), "per_tool": dict(sorted(counts.items())),
            "json_chars_min": min(lengths or [0]), "json_chars_mean": round(sum(lengths) / len(lengths), 1) if lengths else 0,
            "json_chars_max": max(lengths or [0])}


async def run_replays(pool: list[PoolRun], tasks: dict[str, BenchTask], out: Path, force: bool, limit: int) -> dict[str, ReplayResult]:
    replays = {} if force else load_cached_replays(out)
    selected = pool[:limit] if limit else pool
    for run in selected:
        if run.run in replays and replays[run.run].steps:
            print(f"cached replay {run.run}", flush=True)
            continue
        print(f"replaying {run.run}", flush=True)
        ensure_state()
        result = await replay_pool_run(run, tasks[run.task], out)
        save_replay(out, result)
        replays[run.run] = result
    return replays


def write_pool_manifest(out: Path, pool: list[PoolRun], eval_ids: list[str]) -> None:
    payload = {
        "eval_tasks": eval_ids,
        "pool_tasks": sorted({run.task for run in pool}, key=lambda item: int(item[3:])),
        "pool_families": sorted({run.family for run in pool}, key=int),
        "runs": [asdict(run) for run in pool],
    }
    (out / "pool.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def prepare_output(out: Path) -> None:
    (out / "replays" / "logs").mkdir(parents=True, exist_ok=True)


def load_rules(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def bench_system_prompt(rules: str) -> str:
    return system_prompt("grounder", AgentOptions(grounder_rules=rules))


async def build(args: argparse.Namespace) -> Path:
    out = Path(args.out)
    prepare_output(out)
    all_tasks = {task.id: task for task in load_webarena_dev_tasks()}
    eval_ids = eval_task_ids()
    pool = verify_pool(EXPLORE / "scores.jsonl", all_tasks.values(), eval_ids)
    write_pool_manifest(out, pool, eval_ids)
    replays = await run_replays(pool, all_tasks, out, args.force, args.limit_runs)
    scores = apply_scores(out, replays)
    write_jsonl(out / "replay-scores.jsonl", scores)
    schema_task = all_tasks[pool[0].task]
    tool_payload = await capture_tool_payload(schema_task, out)
    system = bench_system_prompt(load_rules(Path(args.rules)))
    train, valid, manifest = build_datasets(replays, all_tasks, tool_payload, system, args.validation_tasks)
    write_jsonl(out / "train.jsonl", train)
    write_jsonl(out / "valid.jsonl", valid)
    manifest["train_stats"] = dataset_stats(train)
    manifest["valid_stats"] = dataset_stats(valid)
    manifest["replayed"] = len(replays)
    manifest["kept_trajectories"] = sum(1 for row in manifest["runs"].values() if row["kept"])
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out), **{k: manifest[k] for k in ("replayed", "kept_trajectories", "train_records", "valid_records")}}, indent=2))
    return out


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(REPO / "runs/local-agent/sft"))
    parser.add_argument("--rules", default=str(RULES_FILE))
    parser.add_argument("--validation-tasks", nargs=2, default=["wa-120", "wa-300"])
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--limit-runs", type=int, default=0, help="replay only the first N pool runs for a smoke test")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    asyncio.run(build(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
