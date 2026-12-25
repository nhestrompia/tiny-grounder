"""Summarize Step 2 runs (runs/planner-step2 by default): matched plain vs compact A/B per family, scripted traces,
targeted states and the compact trace audit.

    uv run python -m tools.planner_step2_report [runs/planner-step2]

Layout read: ab/<config>/{web,mac}/results.jsonl (+ logs/*.planner.jsonl), ab/<config>/llama-memory.json,
scripted/{web,mac}-<variant>-<arm>/results.jsonl, targeted*/results.jsonl.
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path
from typing import Any

from tools import planner_agent
from tools.planner_step1_report import load_jsonl


def fmt(v: Any, d: int = 0) -> str:
    if v is None:
        return "–"
    if isinstance(v, float):
        return f"{v:.{d}f}"
    return str(v)


def med(values: list[float]) -> float | None:
    vals = [v for v in values if v is not None]
    return statistics.median(vals) if vals else None


def p95(values: list[float]) -> float | None:
    vals = sorted(v for v in values if v is not None)
    return vals[min(len(vals) - 1, round(0.95 * (len(vals) - 1)))] if vals else None


def mac_family(task_id: str) -> str:
    return task_id.split("-")[0]


def web_family(task_id: str) -> str:
    return task_id.removeprefix("fixture-")


def success(row: dict[str, Any]) -> bool:
    return bool(row.get("success"))


def step_prefill(logs: Path) -> list[int]:
    """New (non-cached) prompt tokens per model step, from every trace in a logs folder."""
    out = []
    for path in logs.glob("*.planner.jsonl"):
        for e in planner_agent.read_trace(path):
            if e.get("type") == "model_step":
                out.append(int(e.get("prefill_tokens") or 0))
    return out


def audits(logs: Path) -> dict[str, Any]:
    total = {"traces": 0, "decisions": 0, "rejected": 0, "dispatched_acts": 0, "violations": 0}
    for path in logs.glob("*.planner.jsonl"):
        a = planner_agent.audit_compact_trace(planner_agent.read_trace(path))
        if a:
            total["traces"] += 1
            for k in ("decisions", "rejected", "dispatched_acts"):
                total[k] += a[k]
            total["violations"] += len(a["violations"])
    return total


def arm_summary(rows: list[dict[str, Any]], logs: Path) -> dict[str, Any]:
    prefill = step_prefill(logs)
    return {
        "n": len(rows), "pass": sum(success(r) for r in rows),
        "rejected": sum(int(r.get("planner_rejected_decisions") or 0) for r in rows),
        "calls": med([float(r.get("tool_calls") or 0) for r in rows]),
        "wall": med([float(r.get("wall_seconds") or 0) for r in rows]),
        "first": med([r.get("planner_first_dispatch_ms") for r in rows]),
        "first95": p95([r.get("planner_first_dispatch_ms") for r in rows]),
        "prefill": med([float(x) for x in prefill]), "prefill95": p95([float(x) for x in prefill]),
        "rss": max([float(r.get("planner_peak_rss_mb") or 0) for r in rows] or [0]),
        "vm_rss": max([float(r.get("vm_tiny_grounder_peak_rss_mb") or 0) for r in rows] or [0]),
    }


def web_success(row: dict[str, Any]) -> bool:
    return row.get("outcome") == "correct"


def load_arm(root: Path, config: str, surface: str) -> tuple[list[dict[str, Any]], Path]:
    d = root / "ab" / config / surface
    rows = [r for r in load_jsonl(d / "results.jsonl") if r.get("valid", True)]
    if surface == "web":
        rows = [{**r, "success": web_success(r)} for r in rows]
    return rows, d / "logs"


def family_table(root: Path, pairs: list[tuple[str, str]], surface: str) -> list[str]:
    famfn = web_family if surface == "web" else mac_family
    lines = []
    for plain, compact in pairs:
        p_rows, p_logs = load_arm(root, plain, surface)
        c_rows, c_logs = load_arm(root, compact, surface)
        if not (p_rows or c_rows):
            continue
        lines.append(f"\n**{plain} vs {compact}, {surface}**\n")
        lines.append("| Family | Plain | Compact | Compact rejected | Calls p/c (median) | Wall s p/c (median) |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        fams = sorted({famfn(r["task_id"]) for r in p_rows + c_rows})
        for fam in fams:
            pr = [r for r in p_rows if famfn(r["task_id"]) == fam]
            cr = [r for r in c_rows if famfn(r["task_id"]) == fam]
            ps, cs = arm_summary(pr, Path("/nonexistent")), arm_summary(cr, Path("/nonexistent"))
            lines.append(f"| {fam} | {ps['pass']}/{ps['n']} | {cs['pass']}/{cs['n']} | {cs['rejected']} | "
                         f"{fmt(ps['calls'])}/{fmt(cs['calls'])} | {fmt(ps['wall'], 1)}/{fmt(cs['wall'], 1)} |")
        ps, cs = arm_summary(p_rows, p_logs), arm_summary(c_rows, c_logs)
        lines.append(f"| **Total** | **{ps['pass']}/{ps['n']}** | **{cs['pass']}/{cs['n']}** | {cs['rejected']} | "
                     f"{fmt(ps['calls'])}/{fmt(cs['calls'])} | {fmt(ps['wall'], 1)}/{fmt(cs['wall'], 1)} |")
    return lines


def headline(root: Path, configs: list[str]) -> list[str]:
    lines = ["| Config | Surface | Pass | Rejected | Median calls | Median wall s | First dispatch median / p95 ms | "
             "New tokens per step median / p95 | Planner peak RSS MB | llama-server max RSS MB |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for cfg in configs:
        mem = {}
        # One llama-server process serves both arms of a model; its memory file sits in runs/planner-step2/stock-<model>.
        for mp in (root / cfg / "llama-memory.json", root / cfg.replace("compact-", "stock-") / "llama-memory.json"):
            if mp.exists():
                mem = json.loads(mp.read_text())
                break
        for surface in ("web", "mac"):
            rows, logs = load_arm(root, cfg, surface)
            if not rows:
                continue
            s = arm_summary(rows, logs)
            lines.append(f"| {cfg} | {surface} | {s['pass']}/{s['n']} | {s['rejected']} | {fmt(s['calls'])} | "
                         f"{fmt(s['wall'], 1)} | {fmt(s['first'])} / {fmt(s['first95'])} | {fmt(s['prefill'])} / "
                         f"{fmt(s['prefill95'])} | {fmt(s['rss'])} | {fmt(mem.get('max_rss_mb') or mem.get('peak_rss_mb_sampled'))} |")
    return lines


def scripted_table(root: Path) -> list[str]:
    lines = ["| Surface | Variant | Plain | Compact | Compact rejections |", "|---|---|---:|---:|---:|"]
    for surface in ("web", "mac"):
        for variant in ("correct", "wrong"):
            cells = []
            rej = 0
            for arm in ("plain", "compact"):
                rows = load_jsonl(root / "scripted" / f"{surface}-{variant}-{arm}" / "results.jsonl")
                if surface == "web":
                    rows = [{**r, "success": web_success(r)} for r in rows]
                cells.append(f"{sum(success(r) for r in rows)}/{len(rows)}" if rows else "–")
                if arm == "compact":
                    rej = sum(int(r.get("planner_rejected_decisions") or 0) for r in rows)
            lines.append(f"| {surface} | {variant} | {cells[0]} | {cells[1]} | {rej} |")
    return lines


def targeted_table(root: Path, directory: str = "targeted") -> list[str]:
    rows = load_jsonl(root / directory / "results.jsonl")
    if not rows:
        return []
    models = sorted({r["model"] for r in rows})
    fams = list(dict.fromkeys(r["family"] for r in rows))
    lines = ["| State | " + " | ".join(m.removeprefix("planner:") for m in models) + " |",
             "|---|" + "---:|" * len(models)]
    for fam in fams:
        cells = []
        for m in models:
            rs = [r for r in rows if r["model"] == m and r["family"] == fam]
            cells.append(f"{sum(r['passed'] for r in rs)}/{len(rs)}" if rs else "–")
        lines.append(f"| {fam} | " + " | ".join(cells) + " |")
    tot = [f"**{sum(r['passed'] for r in rows if r['model'] == m)}/{sum(1 for r in rows if r['model'] == m)}**" for m in models]
    lines.append("| **Total** | " + " | ".join(tot) + " |")
    return lines


def audit_table(root: Path) -> list[str]:
    lines = ["| Run set | Compact traces | Decisions | Rejected | Dispatched acts | Violations |", "|---|---:|---:|---:|---:|---:|"]
    for logs in sorted(root.glob("**/logs")):
        if not logs.parts[len(root.parts)].startswith(("ab", "scripted", "targeted")):
            continue  # development runs predate the audited trace fields
        a = audits(logs)
        if a["traces"]:
            lines.append(f"| {logs.parent.relative_to(root)} | {a['traces']} | {a['decisions']} | {a['rejected']} | "
                         f"{a['dispatched_acts']} | {a['violations']} |")
    return lines


def main(argv: list[str] | None = None) -> int:
    root = Path((argv or sys.argv[1:] or ["runs/planner-step2"])[0])
    configs = [d.name for d in sorted((root / "ab").iterdir()) if d.is_dir()] if (root / "ab").exists() else []
    pairs = [(c.replace("compact-", "stock-") if "e2b" in c or "e4b" in c else c.replace("compact-", ""), c)
             for c in configs if c.startswith("compact-")]
    out = ["## Headline", *headline(root, configs), "", "## Per family", *family_table(root, pairs, "web"),
           *family_table(root, pairs, "mac"), "", "## Scripted traces", *scripted_table(root), "",
           "## Targeted states", *targeted_table(root), "", "## Targeted states, E4B", *targeted_table(root, "targeted-e4b"), "", "## Compact trace audit", *audit_table(root)]
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
