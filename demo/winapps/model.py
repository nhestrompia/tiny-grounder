"""Task loading, validation and deterministic attempt ordering for the Windows app benchmark."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TASKS_FILE = Path(__file__).with_name("tasks.json")


@dataclass(frozen=True)
class WinTask:
    n: int
    id: str
    app: str
    toolkit: str
    patterns: tuple[str, ...]
    goal: str
    split: str
    held_out: bool
    checker: str
    timeout_seconds: int
    max_calls: int
    available: bool
    skip_reason: str
    raw: dict[str, Any]


def _task(raw: dict[str, Any]) -> WinTask:
    return WinTask(
        n=int(raw["n"]), id=str(raw["id"]), app=str(raw["app"]), toolkit=str(raw["toolkit"]),
        patterns=tuple(str(item) for item in raw.get("patterns", ())),
        goal=str(raw["goal"]), split=str(raw["split"]), held_out=bool(raw["held_out"]), checker=str(raw["checker"]),
        timeout_seconds=int(raw.get("timeout_seconds", 300)), max_calls=int(raw.get("max_calls", 50)),
        available=bool(raw.get("available", True)), skip_reason=str(raw.get("skip_reason", "")), raw=dict(raw),
    )


def load_tasks(path: str | Path = TASKS_FILE) -> list[WinTask]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != 1 or not isinstance(data.get("tasks"), list):
        raise ValueError("tasks file must have schema 1 and a tasks list")
    tasks = [_task(raw) for raw in data["tasks"]]
    validate_tasks(tasks, data)
    return tasks


def validate_tasks(tasks: list[WinTask], data: dict[str, Any] | None = None) -> None:
    ids = [task.id for task in tasks]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate task ids")
    if sorted(task.n for task in tasks) != list(range(1, len(tasks) + 1)):
        raise ValueError("task numbers must be contiguous starting at 1")
    dev = sum(task.split == "dev" for task in tasks)
    held = sum(task.split == "heldout" for task in tasks)
    # The v1 heldout set is frozen and iteration-used; v2 lives in its own file. Dev tasks keep
    # growing for capability work, so only the heldout side stays bounded here. A pure-heldout
    # file such as heldout_v2.json is fine on its own.
    if dev and held > dev + 1:
        raise ValueError(f"heldout must not outnumber dev, got {dev}/{held}")
    for task in tasks:
        if task.held_out != (task.split == "heldout"):
            raise ValueError(f"{task.id}: held_out does not match split")
        if task.split not in {"dev", "heldout"}:
            raise ValueError(f"{task.id}: split must be dev or heldout")
        if not task.patterns:
            raise ValueError(f"{task.id}: at least one pattern is required")
        if task.timeout_seconds < 30 or task.max_calls < 5:
            raise ValueError(f"{task.id}: timeout/call budget is unreasonably small")
        if not task.available and not task.skip_reason:
            raise ValueError(f"{task.id}: unavailable tasks need a skip reason")
        serialized = json.dumps(task.raw) + (json.dumps(data) if data else "")
        if "/Users/" in serialized or "C:\\Users\\" in serialized:
            raise ValueError(f"{task.id}: task data must not contain machine-local user paths")


def selectable_tasks(tasks: list[WinTask], include_unavailable: bool = False) -> list[WinTask]:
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
