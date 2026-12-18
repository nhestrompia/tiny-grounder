"""Model x arm tables and tiny-grounder loss list for a multi-model pilot directory.

    uv run python -m tools.multimodel_report runs/multimodel/web-2026-12-18 --tiny-arm grounder

Reads OUT/logs/*.json run records (cli_bench or demo.macapps/winapps.bench schema). When OUT/scores.jsonl exists
(official WebArena scorer), its score decides pass/fail; otherwise the record's `success` does. Writes
OUT/summary.md with local evidence. --report also writes REPORT.md without raw answers or transcripts.
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from tools.devin_agent import NO_FINAL_ANSWER, rate_limited


def load(out: Path) -> list[dict[str, Any]]:
    scores = {}
    if (out / "scores.jsonl").exists():
        scores = {r["run"]: r for r in map(json.loads, (out / "scores.jsonl").read_text().splitlines())}
    records = []
    for path in sorted((out / "logs").glob("*.json")):
        rec = json.loads(path.read_text())
        if "task_id" not in rec or rec.get("valid") is False or rate_limited(rec):
            continue
        if (out / "scores.jsonl").exists():
            if path.stem not in scores:
                continue
            rec["pass"] = bool(scores[path.stem]["score"] >= 1.0 and not rec.get("foreign_tools")
                               and not rec.get("timed_out") and rec.get("agent_error") in (None, "", NO_FINAL_ANSWER))
        elif rec.get("agent_error") == NO_FINAL_ANSWER:  # attempts recorded before blocking_error existed
            rec["pass"] = bool(rec.get("checker_ok", rec.get("check_ok")) and rec.get("done_called")
                               and not rec.get("timed_out") and not rec.get("foreign_tools")
                               and not rec.get("policy_violations") and rec.get("answer_ok", True))
        else:
            rec["pass"] = bool(rec.get("success"))
        records.append(rec)
    return records


def median(values: list[float]) -> float | None:
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def fmt(value: float | None, spec: str) -> str:
    return "–" if value is None else format(value, spec)


def table(records: list[dict[str, Any]]) -> str:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        groups[(r.get("agent_model") or r["model"], r["arm"])].append(r)
    rows = ["| model | arm | pass | median wall s | median cost $ | median turns |", "|---|---|---:|---:|---:|---:|"]
    for (model, arm), rs in sorted(groups.items()):
        n, ok = len(rs), sum(r["pass"] for r in rs)
        rows.append(f"| {model} | {arm} | {ok}/{n} | {fmt(median([r.get('wall_seconds') for r in rs]), '.1f')} | "
                    f"{fmt(median([r.get('cost_usd') for r in rs]), '.4f')} | {fmt(median([r.get('turns') for r in rs]), 'g')} |")
    return "\n".join(rows)


def grid(records: list[dict[str, Any]]) -> str:
    arms = sorted({r["arm"] for r in records})
    cells: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
    for r in records:
        cells[(r.get("agent_model") or r["model"], r["task_id"])][r["arm"]] = "P" if r["pass"] else "."
    rows = ["| model | task | " + " | ".join(arms) + " |", "|---|---|" + "---|" * len(arms)]
    for (model, task), by_arm in sorted(cells.items()):
        rows.append(f"| {model} | {task} | " + " | ".join(by_arm.get(a, " ") for a in arms) + " |")
    return "\n".join(rows)


def losses(records: list[dict[str, Any]], tiny: str) -> str:
    by_cell: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for r in records:
        by_cell[(r.get("agent_model") or r["model"], r["task_id"])][r["arm"]] = r
    rows = ["| model | task | tiny result | winning arms | tiny evidence |", "|---|---|---|---|---|"]
    for (model, task), arms in sorted(by_cell.items()):
        t = arms.get(tiny)
        winners = sorted(a for a, r in arms.items() if a != tiny and r["pass"])
        if t is None or t["pass"] or not winners:
            continue
        evidence = (t.get("agent_error") or t.get("checker_message") or "") + " | answer: " + str(t.get("answer") or "")
        evidence = evidence.replace("|", "/").replace("\n", " ")[:220]
        result = "timeout" if t.get("timed_out") else ("no done" if not t.get("done_called") else "wrong")
        rows.append(f"| {model} | {task} | {result}, {t.get('tool_calls')} calls | {', '.join(winners)} | {evidence} |")
    return "\n".join(rows)


def write_report(out: Path, records: list[dict[str, Any]], tiny: str) -> None:
    notes = out / "findings.md"
    findings = notes.read_text().strip() if notes.is_file() else "Transcript review pending."
    scorer = "WebArena Verified" if (out / "scores.jsonl").exists() else "VM final-state checker"
    text = (f"# {out.name} pilot snapshot\n\n"
            f"{len(records)} scored attempts. Source: {scorer}. One repeat per cell. "
            "Missing cells are not failures. Compare only matching tasks across arms. "
            "Cost estimates use Devin model prices and include cached input.\n\n"
            f"## Model x arm\n\n{table(records)}\n\n"
            f"## Tiny-grounder shortcomings\n\n{findings}\n\n"
            f"## Tasks\n\n`{tiny}` is tiny-grounder. P = pass, . = fail, blank = not scored.\n\n{grid(records)}\n")
    (out / "REPORT.md").write_text(text)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("out")
    p.add_argument("--tiny-arm", default="tiny-grounder")
    p.add_argument("--report", action="store_true")
    a = p.parse_args()
    out = Path(a.out)
    records = load(out)
    if a.report:
        write_report(out, records, a.tiny_arm)
    text = (f"# Summary of {out.name} ({len(records)} valid attempts)\n\n## Model x arm\n\n{table(records)}\n\n"
            f"## Per task (P = pass)\n\n{grid(records)}\n\n## Tasks where {a.tiny_arm} lost to another arm\n\n"
            f"{losses(records, a.tiny_arm)}\n")
    (out / "summary.md").write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
