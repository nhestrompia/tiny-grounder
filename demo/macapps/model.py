"""Task loading, validation and deterministic attempt ordering for the macOS app benchmark."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TASKS_FILE = Path(__file__).with_name("tasks.json")
MACOSWORLD_FILE = Path(__file__).with_name("macosworld.json")
INVOICE_FILE = Path(__file__).with_name("invoice_demo.json")


@dataclass(frozen=True)
class MacTask:
    n: int
    id: str
    app: str
    goal: str
    split: str
    held_out: bool
    checker: str
    timeout_seconds: int
    max_calls: int
    available: bool
    skip_reason: str
    toolkit: str
    pattern: str
    raw: dict[str, Any]


def _task(raw: dict[str, Any]) -> MacTask:
    return MacTask(
        n=int(raw["n"]), id=str(raw["id"]), app=str(raw["app"]), goal=str(raw["goal"]),
        split=str(raw["split"]), held_out=bool(raw["held_out"]), checker=str(raw["checker"]),
        timeout_seconds=int(raw.get("timeout_seconds", 300)), max_calls=int(raw.get("max_calls", 50)),
        available=bool(raw.get("available", True)), skip_reason=str(raw.get("skip_reason", "")),
        toolkit=str(raw.get("toolkit", "")), pattern=str(raw.get("pattern", "")), raw=dict(raw),
    )


def load_tasks(path: str | Path = TASKS_FILE) -> list[MacTask]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != 1 or not isinstance(data.get("tasks"), list):
        raise ValueError("tasks file must have schema 1 and a tasks list")
    tasks = [_task(raw) for raw in data["tasks"]]
    validate_tasks(tasks, data)
    return tasks


def validate_tasks(tasks: list[MacTask], data: dict[str, Any] | None = None) -> None:
    ids = [task.id for task in tasks]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate task ids")
    if sorted(task.n for task in tasks) != list(range(1, len(tasks) + 1)):
        raise ValueError("task numbers must be contiguous starting at 1")
    # A separate suite file (e.g. macosworld.json) declares one split for all of its tasks and an id prefix;
    # the original dev/held-out numbering rules apply only to tasks.json.
    suite_split = str((data or {}).get("split", ""))
    id_prefix = str((data or {}).get("id_prefix", ""))
    for task in tasks:
        if suite_split:
            if task.split != suite_split:
                raise ValueError(f"{task.id}: split must be {suite_split!r} in this task file")
            if id_prefix and not task.id.startswith(id_prefix):
                raise ValueError(f"{task.id}: ids in this task file must start with {id_prefix!r}")
            if not str(task.raw.get("source", "")).strip():
                raise ValueError(f"{task.id}: ported tasks need a source reference")
        else:
            if task.n <= 12 and task.held_out:
                raise ValueError(f"{task.id}: original dev tasks may not move to held-out")
            if 13 <= task.n <= 18 and not task.held_out:
                raise ValueError(f"{task.id}: original held-out tasks may not move to dev")
            expected_split = "held-out" if task.held_out else "dev"
            if task.split != expected_split:
                raise ValueError(f"{task.id}: split label does not match held_out")
        if task.timeout_seconds < 30 or task.max_calls < 5:
            raise ValueError(f"{task.id}: timeout/call budget is unreasonably small")
        if not str(task.raw.get("toolkit", "")).strip() or not str(task.raw.get("pattern", "")).strip():
            raise ValueError(f"{task.id}: toolkit and pattern metadata are required")
        if not task.available and not task.skip_reason:
            raise ValueError(f"{task.id}: unavailable tasks need a skip reason")
        if "/Users/" in json.dumps(task.raw) or (data and "/Users/" in json.dumps(data)):
            raise ValueError(f"{task.id}: task data must not contain machine-local /Users paths")


def selectable_tasks(tasks: list[MacTask], include_unavailable: bool = False) -> list[MacTask]:
    return [task for task in tasks if include_unavailable or task.available]


def interleave(task_ids: list[str], arms: list[str], repeats: int) -> list[tuple[str, str, int]]:
    """Attempts as (task, arm, repeat), arms adjacent per task and rotated by task and repeat."""
    if not task_ids or not arms or repeats < 1:
        return []
    out: list[tuple[str, str, int]] = []
    for repeat in range(repeats):
        for task_index, task_id in enumerate(task_ids):
            for position in range(len(arms)):
                arm = arms[(task_index + repeat + position) % len(arms)]
                out.append((task_id, arm, repeat))
    return out


def rotate(items: list[str], amount: int) -> list[str]:
    if not items:
        return []
    amount %= len(items)
    return items[amount:] + items[:amount]
