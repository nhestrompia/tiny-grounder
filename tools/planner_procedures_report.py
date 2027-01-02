"""Summary table for the planner-procedures gate: pass, false success, calls and wall time per config.

    uv run python -m tools.planner_procedures_report OUTROOT [OUTROOT ...]

Each OUTROOT holds ``<config>/<task>/results.jsonl`` (runs/planner-procedures/one.sh). A false success is a run that
called done with a completed or answered result while the checker failed. Invalid runs (setup faults) are counted
apart and left out of the rates. Only tasks every config ran validly are compared in the paired columns.
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any


def load(root: Path) -> dict[str, dict[str, dict[str, Any]]]:
    out: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for path in sorted(root.glob("*/*/results.jsonl")):
        cfg, task = path.parent.parent.name, path.parent.name
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if rows:
            out[cfg][task] = rows[-1]
    return out


def claimed(row: dict[str, Any]) -> bool:
    if not row.get("done_called"):
        return False
    answer = row.get("answer")
    try:
        answer = json.loads(answer) if isinstance(answer, str) else answer
    except (TypeError, json.JSONDecodeError):
        pass
    if isinstance(answer, dict):
        return not ({"blocked", "not_found"} & set(answer))
    return True


def summarize(runs: dict[str, dict[str, Any]], tasks: list[str]) -> dict[str, Any]:
    rows = [runs[t] for t in tasks if t in runs]
    valid = [r for r in rows if r.get("valid", True)]
    passed = [r for r in valid if r.get("success")]
    false_success = [r for r in valid if not r.get("success") and claimed(r)]
    calls = [r.get("tool_calls", 0) or 0 for r in valid]
    wall = [r.get("wall_seconds", 0) or 0 for r in valid]
    return {"runs": len(rows), "valid": len(valid), "passed": len(passed), "false_success": len(false_success),
            "calls_mean": round(statistics.mean(calls), 1) if calls else 0,
            "wall_mean_s": round(statistics.mean(wall), 1) if wall else 0,
            "passed_tasks": sorted(r["task_id"] for r in passed)}


def report(root: Path) -> str:
    data = load(root)
    cfgs = sorted(data)
    all_tasks = sorted({t for c in cfgs for t in data[c]})
    paired = [t for t in all_tasks if all(t in data[c] and data[c][t].get("valid", True) for c in cfgs)]
    lines = [f"## {root}", "", f"paired tasks: {len(paired)} of {len(all_tasks)}", "",
             "| config | runs | valid | passed | false success | calls/run | wall s/run |", "|---|---|---|---|---|---|---|"]
    for c in cfgs:
        s = summarize(data[c], all_tasks)
        lines.append(f"| {c} | {s['runs']} | {s['valid']} | {s['passed']} | {s['false_success']} | {s['calls_mean']} | {s['wall_mean_s']} |")
    lines += ["", "Paired (valid in every config):", "", "| config | passed | false success | calls/run | wall s/run |", "|---|---|---|---|---|"]
    for c in cfgs:
        s = summarize(data[c], paired)
        lines.append(f"| {c} | {s['passed']}/{len(paired)} | {s['false_success']} | {s['calls_mean']} | {s['wall_mean_s']} |")
    lines += ["", "| task | " + " | ".join(cfgs) + " |", "|---|" + "---|" * len(cfgs)]
    for t in all_tasks:
        cells = []
        for c in cfgs:
            r = data[c].get(t)
            if r is None:
                cells.append("—")
            elif not r.get("valid", True):
                cells.append("invalid")
            else:
                mark = "PASS" if r.get("success") else ("false success" if claimed(r) else "fail")
                cells.append(f"{mark} ({r.get('tool_calls', 0)} calls, {round(r.get('wall_seconds', 0) or 0)} s)")
        lines.append(f"| {t} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("roots", nargs="+")
    args = parser.parse_args(argv)
    print("\n\n".join(report(Path(r)) for r in args.roots))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
