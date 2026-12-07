"""Offline replay evaluation for compositional typed binding programs."""

from __future__ import annotations

import json
import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from grounder.records import Page
from tools.binding.data import BLANK_HAR, REFERENCE_HAR, REPO, load_captures, load_dev_tasks
from tools.binding.executor import execute_program, response_for
from tools.binding.gold import gold_program
from tools.binding.model import Program, TaskSpec, compare_components, norm_text
from tools.binding.rule import rule_program

Binder = Callable[[TaskSpec, dict[str, Page] | None], Program | None]


def official_score_batch(jobs: list[dict[str, Any]]) -> dict[int, float]:
    if not jobs:
        return {}
    script = r"""
import json, sys
from pathlib import Path
from webarena_verified.api import WebArenaVerified
from webarena_verified.types.config import WebArenaVerifiedConfig
cfg, har, jobs = json.loads(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.stdin.read())
wa = WebArenaVerified(config=WebArenaVerifiedConfig(environments=cfg))
for job in jobs:
    try:
        result = wa.evaluate_task(task_id=job['task_id'], agent_response=job['response'], network_trace=har)
        print(json.dumps({'task_id': job['task_id'], 'score': result.score, 'status': str(result.status)}))
    except Exception:
        print(json.dumps({'task_id': job['task_id'], 'score': 0.0, 'status': 'eval_error'}))
"""
    cfg = {
        "__SHOPPING__": {"urls": ["http://localhost:7770"], "active_url_idx": 0,
                         "credentials": {"username": "emma.lopez@gmail.com", "password": "Password.123"}},
        "__SHOPPING_ADMIN__": {"urls": ["http://localhost:7780"], "active_url_idx": 0,
                               "credentials": {"username": "admin", "password": "admin1234"}, "use_header_login": True},
    }
    reference = REFERENCE_HAR if REFERENCE_HAR.exists() else BLANK_HAR
    proc = subprocess.run(
        [str(REPO / "runs/webarena/.venv/bin/python"), "-I", "-c", script, json.dumps(cfg), str(reference)],
        input=json.dumps(jobs), capture_output=True, text=True, timeout=300,
    )
    scores: dict[int, float] = {}
    for line in proc.stdout.splitlines():
        if line.startswith("{"):
            row = json.loads(line)
            scores[int(row["task_id"])] = float(row["score"])
    return scores


def _normalize_value(value: Any) -> Any:
    if isinstance(value, str):
        return norm_text(value)
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, list):
        return [_normalize_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _normalize_value(val) for key, val in sorted(value.items())}
    return value


def local_exact_score(expected: Any, actual: Any) -> float:
    """Conservative fallback used only if the official evaluator produces no row."""
    return 1.0 if _normalize_value(expected) == _normalize_value(actual) else 0.0


def program_collections(program: Program) -> set[str]:
    needed = {step.plan.collection for step in program.steps}
    for step in program.steps:
        needed.update(join.collection for join in step.plan.joins if join.collection not in {s.name for s in program.steps})
    return needed


def collections_available(program: Program, pages: dict[str, Page]) -> bool:
    available = {collection.id for page in pages.values() for collection in page.collections}
    internal = {step.name for step in program.steps}
    return all(name in available or name in internal for name in program_collections(program))


def evaluate_binder(
    name: str,
    tasks: list[TaskSpec],
    pages: dict[str, Page],
    binder: Binder,
    golds: dict[int, Program | None],
    *,
    official: bool = True,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    jobs: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    for task in tasks:
        gold = golds.get(task.task_id)
        program = binder(task, pages)
        row: dict[str, Any] = {
            "system": name, "task_id": task.task_id, "wa": task.wa, "site": task.site,
            "template_id": task.template_id, "intent": task.intent,
        }
        if gold is None:
            row.update(status="unsupported", cause="no-gold", score=None)
        elif program is None:
            row.update(status="unsupported", cause="binder-no-plan", score=0.0,
                       components=asdict(compare_components(gold.steps[-1].plan, gold.steps[-1].plan)))
        elif not collections_available(program, pages):
            row.update(status="no-operands", cause="coverage", score=None)
        else:
            page = next(iter(pages.values()))
            outcome = execute_program(page, program, pages)
            response = response_for(outcome.data)
            row.update(
                status=outcome.status, cause=outcome.cause, detail=outcome.detail, data=outcome.data,
                coverage_complete=outcome.coverage_complete,
                components=asdict(compare_components(gold.steps[-1].plan, program.steps[-1].plan)),
                response=response,
            )
            if outcome.status == "ok" and outcome.coverage_complete:
                jobs.append({"task_id": task.task_id, "response": response})
                pending.append(row)
            elif outcome.status == "ok":
                row.update(status="no-operands", cause="partial-coverage", score=None)
            else:
                row["score"] = 0.0
        rows.append(row)
    scores = official_score_batch(jobs) if official else {}
    for row in pending:
        task = next(task for task in tasks if task.task_id == row["task_id"])
        row["score"] = scores.get(row["task_id"], local_exact_score(task.expected_data, row.get("data")))
        row["official"] = row["task_id"] in scores
    return rows


def evaluate_all(tasks: list[TaskSpec] | None = None, pages: dict[str, Page] | None = None,
                 *, official: bool = True) -> dict[str, list[dict[str, Any]]]:
    tasks = tasks or load_dev_tasks()
    pages = pages or load_captures()
    golds = {task.task_id: gold_program(task) for task in tasks}
    return {
        "gold": evaluate_binder("gold", tasks, pages, lambda task, _pages: golds.get(task.task_id), golds, official=official),
        "rules": evaluate_binder("rules", tasks, pages, rule_program, golds, official=official),
    }


def write_replay(path: Path, results: dict[str, list[dict[str, Any]]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> None:
    results = evaluate_all()
    out = REPO / "runs/binding/replay-v2.json"
    write_replay(out, results)
    for name, rows in results.items():
        scored = [row for row in rows if isinstance(row.get("score"), (int, float))]
        print(name, "scored", len(scored), "mean", round(sum(row["score"] for row in scored) / max(1, len(scored)), 4))


if __name__ == "__main__":
    main()
