"""Summary tables for the Windows planner pilot: first attempts apart from repeats, failures by class.

A run passes only when the VM checker passed and the agent called done (bench ``success``). Timeouts, unsupported
operations, runs that never called done (unverified) and wrong outcomes are all failures; the class says which.

    uv run python -m demo.winapps.pilot_report runs/planner-windows/pilot/haiku runs/planner-windows/pilot/e2b ...
"""
from __future__ import annotations

import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


def records(folder: Path) -> list[dict[str, Any]]:
    path = folder / "results.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def param_of(task_id: str) -> int:
    tail = task_id.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def family_of(task_id: str) -> str:
    return task_id.rsplit("-", 1)[0] if task_id.rsplit("-", 1)[-1].isdigit() else task_id


def failure_class(r: dict[str, Any]) -> str:
    if r.get("success"):
        return "pass"
    if not r.get("valid", True):
        return "invalid"
    if r.get("timed_out"):
        return "timeout"
    if r.get("agent_error"):
        return "agent_error"
    if r.get("policy_violations"):
        return "policy"
    if not r.get("success") and (r.get("tool_calls") or 0) >= (r.get("max_calls") or 50):
        return "call budget"
    errors = r.get("planner_errors_by_code") or {}
    if not r.get("done_called"):
        if any("unsupported" in str(k) or "invalid_op" in str(k) for k in errors):
            return "unsupported_op"
        return "unverified (no done)"
    return "wrong outcome"


def median(values: list[float]) -> float | None:
    values = [v for v in values if isinstance(v, (int, float))]
    return round(statistics.median(values), 1) if values else None


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    first = [r for r in rows if param_of(r["task_id"]) == 1]
    repeats = [r for r in rows if param_of(r["task_id"]) > 1]
    cost = [r.get("cost_usd") for r in rows if isinstance(r.get("cost_usd"), (int, float))]
    return {
        "runs": len(rows), "passed": sum(bool(r.get("success")) for r in rows),
        "first": f"{sum(bool(r.get('success')) for r in first)}/{len(first)}",
        "repeats": f"{sum(bool(r.get('success')) for r in repeats)}/{len(repeats)}",
        "failures": dict(Counter(failure_class(r) for r in rows if not r.get("success"))),
        "median_calls": median([r.get("tool_calls") for r in rows]),
        "median_wall_s": median([r.get("wall_seconds") for r in rows]),
        "median_wall_s_passed": median([r.get("wall_seconds") for r in rows if r.get("success")]),
        "cost_usd": round(sum(cost), 4) if cost else None,
        "vm_tiny_grounder_peak_rss_mb": max((r.get("vm_tiny_grounder_peak_rss_mb") or 0 for r in rows), default=None),
        "planner_peak_rss_mb": max((r.get("planner_peak_rss_mb") or 0 for r in rows), default=None) or None,
    }


def main(argv: list[str] | None = None) -> int:
    folders = [Path(a) for a in (sys.argv[1:] if argv is None else argv)]
    per_family: dict[str, dict[str, list[bool]]] = defaultdict(dict)
    print("| agent | runs | passed | first attempts | repeats | failures | median calls | median wall s | cost $ | VM tiny-grounder peak MB | planner peak MB |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for folder in folders:
        rows = records(folder)
        if not rows:
            continue
        s = summarize(rows)
        agent = rows[0].get("agent", folder.name)
        print(f"| {agent} | {s['runs']} | {s['passed']} | {s['first']} | {s['repeats']} | "
              f"{', '.join(f'{k} {v}' for k, v in sorted(s['failures'].items())) or '-'} | {s['median_calls']} | "
              f"{s['median_wall_s']} | {s['cost_usd'] if s['cost_usd'] is not None else '-'} | "
              f"{s['vm_tiny_grounder_peak_rss_mb'] or '-'} | {s['planner_peak_rss_mb'] or '-'} |")
        for r in sorted(rows, key=lambda r: r["task_id"]):
            per_family[family_of(r["task_id"])].setdefault(agent, []).append(
                ("P" if r.get("success") else "f") + ("" if r.get("success") else f"({failure_class(r)})"))
    agents = sorted({a for fam in per_family.values() for a in fam})
    print("\n| family | " + " | ".join(agents) + " |")
    print("|---|" + "---|" * len(agents))
    for fam in sorted(per_family):
        print(f"| {fam} | " + " | ".join(" ".join(per_family[fam].get(a, [])) or "-" for a in agents) + " |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
