"""Summarize a Step 1 planner run directory (runs/planner-step1 by default) into markdown tables.

    uv run python -m tools.planner_step1_report [runs/planner-step1]

Reads each model's web fixture results, Mac VM results and llama-server memory record, plus the Haiku Mac
reference, and prints a per-task scorecard with a first-pass failure label. Labels are heuristic and must be
reviewed against the traces before they are reported.
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path
from typing import Any

# Calls the server refused for their arguments before dispatch: bad ops, invented surfaces, malformed refs.
TRANSLATION_CODES = {"invalid_argument", "invalid_arguments", "schema_validation", "invalid_json", "hallucinated_tool",
                     "unknown_surface", "invalid_ref", "unsupported", "unknown_root"}
EXECUTION_CODES = {"timeout", "client_timeout", "transport", "mcp_exception"}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def failure_label(row: dict[str, Any]) -> str:
    if row.get("success"):
        return ""
    if row.get("harness_error") or row.get("planner_outcome") in ("no_result", "model_error", "server_error") \
            or row.get("timed_out") or row.get("agent_error"):
        return "execution"
    codes = row.get("planner_errors_by_code") or row.get("errors_by_code") or {}
    calls = int(row.get("planner_calls") or row.get("tool_calls") or 0)
    invalid = int(row.get("planner_invalid_calls") or 0)
    translation = invalid + sum(v for k, v in codes.items() if k in TRANSLATION_CODES)
    execution = sum(v for k, v in codes.items() if k in EXECUTION_CODES)
    if execution and execution * 2 >= max(calls, 1):
        return "execution"
    if translation and translation * 2 >= max(calls + invalid, 1):
        return "translation"
    return "model"


def pct(values: list[float], q: float) -> float | None:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    idx = min(len(vals) - 1, max(0, round(q * (len(vals) - 1))))
    return vals[idx]


def fmt(value: Any, digits: int = 0) -> str:
    if value is None:
        return "–"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def mac_rows(directory: Path) -> dict[str, dict[str, Any]]:
    return {row["task_id"]: row for row in load_jsonl(directory / "results.jsonl")}


def summary_line(name: str, rows: list[dict[str, Any]], memory: dict[str, Any] | None = None) -> dict[str, Any]:
    walls = [float(r.get("wall_seconds") or 0) for r in rows]
    first = [r.get("planner_first_dispatch_ms") for r in rows if r.get("planner_first_dispatch_ms") is not None]
    prefill = [r.get("planner_mean_prefill_tokens_per_step") for r in rows if r.get("planner_mean_prefill_tokens_per_step") is not None]
    prompt = sum(int(r.get("planner_prompt_tokens") or 0) for r in rows)
    cached = sum(int(r.get("planner_cached_tokens") or 0) for r in rows)
    host = [r.get("planner_peak_rss_mb") for r in rows if r.get("planner_peak_rss_mb")]
    vm = [r.get("vm_tiny_grounder_peak_rss_mb") for r in rows if r.get("vm_tiny_grounder_peak_rss_mb")]
    calls = [int(r.get("tool_calls") or 0) for r in rows]
    return {
        "name": name, "runs": len(rows), "successes": sum(bool(r.get("success")) for r in rows),
        "median_wall": statistics.median(walls) if walls else None, "p95_wall": pct(walls, 0.95),
        "median_calls": statistics.median(calls) if calls else None,
        "median_first_dispatch_ms": statistics.median(first) if first else None, "p95_first_dispatch_ms": pct(first, 0.95),
        "median_prefill_per_step": statistics.median(prefill) if prefill else None,
        "cache_hit_rate": cached / prompt if prompt else None,
        "peak_planner_host_rss_mb": max(host) if host else None, "peak_vm_tiny_grounder_rss_mb": max(vm) if vm else None,
        "llama_server_max_rss_mb": (memory or {}).get("max_rss_mb"), "llama_server_peak_footprint_mb": (memory or {}).get("peak_footprint_mb"),
        "cost_usd": sum(float(r.get("cost_usd") or 0) for r in rows),
    }


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    root = Path(args[0] if args else "runs/planner-step1")
    models = sorted(p.name for p in root.iterdir() if p.is_dir() and p.name != "haiku")
    haiku = mac_rows(root / "haiku" / "mac")
    lines = ["# Step 1 scorecard (generated)", ""]
    summaries = []
    for model in models:
        mem_path = root / model / "llama-memory.json"
        memory = json.loads(mem_path.read_text()) if mem_path.exists() else None
        web = load_jsonl(root / model / "web" / "results.jsonl")
        mac = list(mac_rows(root / model / "mac").values())
        stopped = (root / model / "mac" / "STOPPED").exists()
        summaries.append({**summary_line(f"{model} web", web, memory), "stopped": False})
        summaries.append({**summary_line(f"{model} mac", mac, memory), "stopped": stopped})
    if haiku:
        summaries.append({**summary_line("haiku mac", list(haiku.values())), "stopped": False})
    lines += ["| run | success | median wall s | p95 wall s | median calls | first dispatch ms (median/p95) | prefill tok/step | cache hit | planner host RSS MB | VM tiny-grounder RSS MB | llama-server RSS / footprint MB | cost $ |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for s in summaries:
        lines.append(
            f"| {s['name']}{' (stopped)' if s['stopped'] else ''} | {s['successes']}/{s['runs']} | {fmt(s['median_wall'], 1)} | "
            f"{fmt(s['p95_wall'], 1)} | {fmt(s['median_calls'])} | {fmt(s['median_first_dispatch_ms'])}/{fmt(s['p95_first_dispatch_ms'])} | "
            f"{fmt(s['median_prefill_per_step'])} | {fmt(s['cache_hit_rate'] * 100 if s['cache_hit_rate'] is not None else None)}% | "
            f"{fmt(s['peak_planner_host_rss_mb'])} | {fmt(s['peak_vm_tiny_grounder_rss_mb'])} | "
            f"{fmt(s['llama_server_max_rss_mb'])} / {fmt(s['llama_server_peak_footprint_mb'])} | {s['cost_usd']:.3f} |")
    task_ids = list(dict.fromkeys([*haiku, *(t for m in models for t in mac_rows(root / m / "mac"))]))
    lines += ["", "## Mac dev tasks", "", "| task | " + " | ".join(models) + " | haiku |", "|---|" + "---|" * (len(models) + 1)]
    for task in task_ids:
        cells = []
        for model in [*models, "haiku"]:
            row = (haiku if model == "haiku" else mac_rows(root / model / "mac")).get(task)
            if row is None:
                cells.append("–")
            elif row.get("success"):
                cells.append(f"pass {row.get('tool_calls')}c {row.get('wall_seconds')}s")
            else:
                cells.append(f"FAIL[{failure_label(row)}] {row.get('tool_calls')}c")
        lines.append(f"| {task} | " + " | ".join(cells) + " |")
    lines += ["", "## Mac failures", "", "| model | task | label | planner outcome | checker | errors |", "|---|---|---|---|---|---|"]
    for model in [*models, "haiku"]:
        rows = haiku if model == "haiku" else mac_rows(root / model / "mac")
        for task, row in rows.items():
            if row.get("success"):
                continue
            codes = row.get("planner_errors_by_code") or {}
            lines.append(f"| {model} | {task} | {failure_label(row)} | {row.get('planner_outcome', '')} | "
                         f"{str(row.get('checker_message', ''))[:90]} | {json.dumps(codes)} |")
    lines += ["", "## Web fixtures", "", "| model | task | repeat | outcome | label | calls | errors | evidence issues |",
              "|---|---|---:|---|---|---:|---|---|"]
    for model in models:
        for row in load_jsonl(root / model / "web" / "results.jsonl"):
            lines.append(f"| {model} | {row['task_id']} | {row['repeat']} | {row['outcome']} | {failure_label(row)} | "
                         f"{row['tool_calls']} | {json.dumps(row.get('errors_by_code') or {})} | {', '.join(row.get('evidence_issues') or [])} |")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
