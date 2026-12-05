"""Command-line entry point and compatibility exports for the binding oracle experiment.

The implementation lives in `tools/binding/`: typed plan model, generic query execution, gold oracle plans,
template-agnostic rule binder, capture repair, evaluation, and statistics. This module intentionally contains no
binding logic or named pipelines.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from tools.binding.analysis import clustered_bootstrap, paired_rows, surface_report
from tools.binding.capture_repair import main as repair_captures
from tools.binding.data import REPO, load_captures, load_dev_tasks
from tools.binding.evaluate import evaluate_all, write_replay
from tools.binding.executor import execute_program, response_for, shape_simple
from tools.binding.gold import gold_program
from tools.binding.model import (
    Filter,
    Measure,
    PlanStep,
    Program,
    SortKey,
    TaskSpec,
    TypedPlan,
    compare_components,
    parse_period,
)
from tools.binding.oracle_families import oracle_family_program
from tools.binding.rule import rule_program

__all__ = [
    "Filter", "Measure", "PlanStep", "Program", "SortKey", "TaskSpec", "TypedPlan", "compare_components",
    "execute_program", "gold_program", "load_captures", "load_dev_tasks", "parse_period", "response_for",
    "oracle_family_program", "rule_program", "shape_simple",
]


def cmd_replay(args: argparse.Namespace) -> None:
    results = evaluate_all(official=not args.local)
    out = Path(args.out or REPO / "runs/binding/replay-v2.json")
    write_replay(out, results)
    for name, rows in results.items():
        scored = [row for row in rows if isinstance(row.get("score"), (int, float))]
        mean = sum(row["score"] for row in scored) / max(1, len(scored))
        print(f"{name}: {sum(row['score'] for row in scored):g}/{len(scored)} exact ({mean:.2%})")


def cmd_stats(args: argparse.Namespace) -> None:
    import json

    replay_path = Path(args.replay or REPO / "runs/binding/replay-v2.json")
    replay = json.loads(replay_path.read_text(encoding="utf-8"))
    rows = paired_rows(replay["gold"], replay["rules"])
    stats = clustered_bootstrap(rows)
    tasks = load_dev_tasks()
    pages = load_captures()
    golds = {task.task_id: gold_program(task) for task in tasks}
    surface = surface_report(tasks, golds, pages)
    out = {
        "paired": stats,
        "surface": surface,
        "surface_summary": {
            "tasks": len(surface),
            "literal": sum(row["literal"] for row in surface),
            "nonliteral": sum(not row["literal"] for row in surface),
        },
    }
    output = Path(args.out or REPO / "runs/binding/analysis-v2.json")
    output.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"wrote {output}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    replay = sub.add_parser("replay")
    replay.add_argument("--local", action="store_true", help="skip the official evaluator subprocess")
    replay.add_argument("--out")
    replay.set_defaults(func=cmd_replay)
    capture = sub.add_parser("capture")
    capture.set_defaults(func=lambda _args: repair_captures())
    stats = sub.add_parser("stats")
    stats.add_argument("--replay")
    stats.add_argument("--out")
    stats.set_defaults(func=cmd_stats)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
