"""Summarize Windows app benchmark records as a markdown table.

    uv run python -m demo.winapps.report --out runs/macapps
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import Any

RESULTS_FILE = "results.jsonl"
SUMMARY_FILE = "summary.md"


def load_records(out: str | Path) -> list[dict[str, Any]]:
    path = Path(out) / RESULTS_FILE
    if path.exists():
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((Path(out) / "logs").glob("*.json"))]


def med(values: list[Any], digits: int = 1) -> str:
    vals = [float(v) for v in values if isinstance(v, (int, float))]
    return f"{median(vals):.{digits}f}" if vals else "-"


def summarize(records: list[dict[str, Any]]) -> str:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        groups[str(record.get("arm", "unknown"))].append(record)
    lines = [
        "| arm | success (n) | valid | median wall (s) | median cost ($) | median input tokens | median output tokens | median tool tokens est. | median tool calls | median steps |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for arm in sorted(groups):
        rows = groups[arm]
        valid = [row for row in rows if row.get("valid", True)]
        ok = sum(bool(row.get("success")) for row in rows)
        lines.append(
            f"| {arm} | {ok}/{len(rows)} | {len(valid)}/{len(rows)} | {med([r.get('wall_seconds') for r in valid])} "
            f"| {med([r.get('cost_usd') for r in valid], 4)} | {med([r.get('input_tokens') for r in valid], 0)} "
            f"| {med([r.get('output_tokens') for r in valid], 0)} | {med([r.get('tool_tokens_est') for r in valid], 0)} "
            f"| {med([r.get('tool_calls') for r in valid], 0)} | {med([r.get('steps') for r in valid], 0)} |"
        )
    tasks = sorted({str(r.get("task_id")) for r in records})
    arms = sorted(groups)
    if tasks and arms:
        lines += ["", "| task | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
        for task_id in tasks:
            cells = []
            for arm in arms:
                rows = [r for r in groups[arm] if r.get("task_id") == task_id]
                cells.append(f"{sum(bool(r.get('success')) for r in rows)}/{len(rows)}" if rows else "-")
            lines.append(f"| {task_id} | " + " | ".join(cells) + " |")
    invalid = [r for r in records if not r.get("valid", True)]
    violations = [r for r in records if r.get("policy_violations")]
    foreign = [r for r in records if r.get("foreign_tools")]
    lines += ["", f"{len(records)} attempts; {len(invalid)} invalid reset/setup attempt(s); "
              f"{len(violations)} attempt(s) with GUI-only policy violations; {len(foreign)} with foreign host tools."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    records = load_records(args.out)
    text = summarize(records)
    path = Path(args.out) / SUMMARY_FILE
    path.write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
