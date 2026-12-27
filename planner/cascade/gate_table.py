"""Summarise a cascade VM gate: pass, false success, calls and wall time per platform and arm.

    python planner/cascade/gate_table.py runs/planner-cascade/vm

Reads every bench run record (``<root>/<platform>/<arm>/**/runs/*.json`` or ``results.jsonl``). A false success is a
run that called done while the VM-side checker failed. Calls are the proxy's tool calls (done included).
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path


def records(arm_dir: Path) -> list[dict]:
    out: dict[str, dict] = {}
    for p in arm_dir.rglob("results.jsonl"):
        for line in p.open(encoding="utf-8"):
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            out[r.get("run_id") or r.get("launch_id") or str(len(out))] = r
    return [r for r in out.values() if r.get("valid", True)]


def summary(rows: list[dict]) -> dict:
    n = len(rows)
    passed = sum(bool(r.get("success")) for r in rows)
    false_succ = sum(bool(r.get("done_called")) and not r.get("checker_ok") for r in rows)
    calls = [int(r.get("tool_calls") or 0) for r in rows]
    wall = [float(r.get("wall_seconds") or 0) for r in rows]
    return {"runs": n, "passed": passed, "done_called": sum(bool(r.get("done_called")) for r in rows),
            "false_success": false_succ, "median_calls": statistics.median(calls) if calls else None,
            "mean_calls": round(sum(calls) / n, 1) if n else None,
            "median_wall_s": round(statistics.median(wall), 1) if wall else None,
            "total_wall_s": round(sum(wall), 1)}


def main() -> int:
    root = Path(sys.argv[1])
    table = {}
    for plat in sorted(p for p in root.iterdir() if p.is_dir()):
        for arm in sorted(a for a in plat.iterdir() if a.is_dir()):
            rows = records(arm)
            if rows:
                table[f"{plat.name}/{arm.name}"] = {**summary(rows), "tasks": {r["task_id"]: bool(r.get("success")) for r in rows}}
    print("| platform/arm | runs | passed | done called | false success | median calls | mean calls | median wall s |")
    print("|---|---|---|---|---|---|---|---|")
    for k, s in table.items():
        print(f"| {k} | {s['runs']} | {s['passed']} | {s['done_called']} | {s['false_success']} | {s['median_calls']} | "
              f"{s['mean_calls']} | {s['median_wall_s']} |")
    (root / "gate.json").write_text(json.dumps(table, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
