"""Summarize the planner model screen (Workstream H) into markdown tables.

    uv run python -m tools.planner_model_screen [runs/planner-screen] [--models compact-e2b compact-qwen35-4b ...]

Each model directory holds the suites run under one llama-server session (see docs/planner-model-screen.md):
``web/`` (4 Step 0 fixtures x 2, tools/local_agent_bench.py), ``targeted/`` (6 Step 2 states x 2,
tools/planner_targeted.py), ``fx/`` (42 fixture-family tasks, tools/planner_web_tasks.py) and optionally ``mac/``
(demo/macapps/bench.py), plus ``llama-memory.json`` from ``grounder-planner serve``. Failure labels use the Step 1
rule (tools/planner_step1_report.failure_label); latency and throughput come from the planner traces.
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from tools.planner_step1_report import failure_label, fmt, load_jsonl, pct

SUITES = ("web", "targeted", "fx", "mac", "sessions")


def row_passed(suite: str, row: dict[str, Any]) -> bool:
    return bool(row.get("passed")) if suite == "targeted" else bool(row.get("success"))


def row_task(suite: str, row: dict[str, Any]) -> str:
    return str(row.get("scenario") if suite == "targeted" else row.get("task_id"))


def row_label(suite: str, row: dict[str, Any]) -> str:
    """Step 1 label (execution / translation / model); targeted rows carry their counts under unprefixed keys."""
    if row_passed(suite, row):
        return ""
    if suite == "targeted":
        if row.get("outcome") in ("no_result", "model_error", "server_error"):
            return "execution"
        row = {"planner_errors_by_code": row.get("errors_by_code") or {}, "planner_calls": row.get("calls") or 0,
               "planner_outcome": row.get("outcome")}
    return failure_label(row)


def session_turns(rows: list[dict[str, Any]]) -> tuple[int, int]:
    """(passed, total) user turns over Mac sessions; turns that never ran count as failed."""
    turns = [t for r in rows for t in r.get("turns") or [] if isinstance(t, dict)]
    return sum(bool(t.get("passed")) for t in turns), len(turns)


def row_reason(suite: str, row: dict[str, Any]) -> str:
    """A short why: the bench outcome, plus the first failing turn's issue for turn-scored tasks."""
    if suite == "targeted":
        return str(row.get("outcome") or "")
    if suite == "sessions":
        bad = next((t for t in row.get("turns") or [] if isinstance(t, dict) and not t.get("passed")), None)
        if not bad:
            return "invalid" if row.get("valid") is False else ""
        return f"turn {bad.get('index', 0) + 1}: " + ", ".join(bad.get("reasons") or [str(bad.get("outcome"))])
    if suite == "mac":
        return str(row.get("planner_outcome") or "") + ("" if row.get("valid", True) else " (invalid)")
    reason = str(row.get("outcome") or "")
    turns = row.get("turn_results") or []
    bad = next((t for t in turns if t.get("outcome") != "correct"), None)
    if bad:
        issues = bad.get("issues") or []
        reason = f"turn {bad.get('index', 0) + 1}: {bad.get('outcome')}" + (f" ({issues[0]})" if issues else "")
    return reason


def turn_issue(row: dict[str, Any]) -> str:
    """The first issue of the first failing turn (e.g. ``wrong_ending:answered``), or the bench outcome."""
    bad = next((t for t in row.get("turn_results") or [] if t.get("outcome") != "correct"), None)
    if not bad:
        return str(row.get("outcome") or "none")
    issues = bad.get("issues") or []
    return str(issues[0]) if issues else str(bad.get("outcome"))


def trace_stats(directory: Path) -> dict[str, Any]:
    """Per-step throughput and first dispatch from every planner trace under ``directory``."""
    gen = dec = pre = pre_ms = 0.0
    reasoning = 0
    max_prompt = 0
    per_step: list[float] = []
    first: list[float] = []
    for trace in sorted(directory.rglob("*.planner.jsonl")):
        events = load_jsonl(trace)
        steps = [e for e in events if e.get("type") == "model_step"]
        for e in steps:
            gen += float(e.get("generated_tokens") or 0)
            dec += float(e.get("decode_ms") or 0)
            pre += float(e.get("prefill_tokens") or 0)
            pre_ms += float(e.get("prefill_ms") or 0)
            reasoning += int(e.get("reasoning_chars") or 0)
            max_prompt = max(max_prompt, int(e.get("prompt_tokens") or 0))
            per_step.append(float(e.get("generated_tokens") or 0))
        ready = next((e for e in events if e.get("type") == "mcp_ready"), None)
        call = next((e for e in events if e.get("type") == "call" and not e.get("auto")), None)
        if ready and call and ready.get("time") is not None and call.get("time") is not None:
            first.append((float(call["time"]) - float(ready["time"])) * 1000)
    return {"decode_tok_s": gen / dec * 1000 if dec else None, "prefill_tok_s": pre / pre_ms * 1000 if pre_ms else None,
            "first_dispatch_from_traces_ms": first, "reasoning_chars": reasoning, "max_prompt_tokens": max_prompt,
            "median_generated_per_step": statistics.median(per_step) if per_step else None}


def first_dispatch(rows: list[dict[str, Any]]) -> list[float]:
    out = []
    for r in rows:
        v = r.get("planner_first_dispatch_ms", r.get("first_dispatch_ms"))
        if v is not None:
            out.append(float(v))
    return out


def model_summary(root: Path, model: str) -> dict[str, Any]:
    base = root / model
    mem_path = base / "llama-memory.json"
    memory = json.loads(mem_path.read_text()) if mem_path.exists() else {}
    suites: dict[str, list[dict[str, Any]]] = {}
    for suite in SUITES:
        rows = load_jsonl(base / suite / "results.jsonl")
        if suite == "sessions":  # the session bench also appends each session's spec; keep the result rows
            rows = [r for r in rows if "run_id" in r]
        if rows:
            suites[suite] = rows
    fd = [v for rows in suites.values() for v in first_dispatch(rows)]
    stats = trace_stats(base)
    if not fd:
        fd = stats["first_dispatch_from_traces_ms"]
    labels = Counter(row_label(s, r) for s, rows in suites.items() for r in rows if not row_passed(s, r))
    return {"model": model, "suites": suites, "memory": memory, "first_dispatch_median": statistics.median(fd) if fd else None,
            "first_dispatch_p95": pct(fd, 0.95), "decode_tok_s": stats["decode_tok_s"], "prefill_tok_s": stats["prefill_tok_s"],
            "reasoning_chars": stats["reasoning_chars"], "max_prompt_tokens": stats["max_prompt_tokens"], "median_generated_per_step": stats["median_generated_per_step"],
            "labels": dict(labels)}


def render(root: Path, models: list[str]) -> str:
    summaries = [model_summary(root, m) for m in models]
    lines = ["# Planner model screen (generated)", "", "## Completion", "",
             "| model | " + " | ".join(SUITES) + " |", "|---|" + "---:|" * len(SUITES)]
    for s in summaries:
        cells = []
        for suite in SUITES:
            rows = s["suites"].get(suite)
            cell = f"{sum(row_passed(suite, r) for r in rows)}/{len(rows)}" if rows else "–"
            if rows and suite == "sessions":
                cell += " (turns {}/{})".format(*session_turns(rows))
            cells.append(cell)
        lines.append(f"| {s['model']} | " + " | ".join(cells) + " |")
    lines += ["", "## Memory and latency", "",
              "| model | llama-server max RSS MB | peak footprint MB | first dispatch ms median / p95 | decode tok/s | prefill tok/s | tokens/decision | max prompt tokens | hidden reasoning chars | failure labels |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for s in summaries:
        mem = s["memory"]
        labels = ", ".join(f"{k} {v}" for k, v in sorted(s["labels"].items())) or "–"
        lines.append(f"| {s['model']} | {fmt(mem.get('max_rss_mb'))} | {fmt(mem.get('peak_footprint_mb'))} | "
                     f"{fmt(s['first_dispatch_median'])} / {fmt(s['first_dispatch_p95'])} | {fmt(s['decode_tok_s'], 1)} | "
                     f"{fmt(s['prefill_tok_s'], 0)} | {fmt(s['median_generated_per_step'])} | {s['max_prompt_tokens']} | {s['reasoning_chars']} | {labels} |")
    issue_rows = {s["model"]: Counter(turn_issue(r) for r in s["suites"].get("fx", []) if not r.get("success"))
                  for s in summaries}
    issues = sorted({k for c in issue_rows.values() for k in c})
    if issues:
        lines += ["", "## fx failures by first failing turn", "", "| issue | " + " | ".join(s["model"] for s in summaries) + " |",
                  "|---|" + "---:|" * len(summaries)]
        for issue in issues:
            lines.append(f"| {issue} | " + " | ".join(str(issue_rows[s['model']].get(issue, 0)) for s in summaries) + " |")
    for suite in SUITES:
        tasks = sorted({row_task(suite, r) for s in summaries for r in s["suites"].get(suite, [])})
        if not tasks:
            continue
        lines += ["", f"## {suite} per task", "", "| task | " + " | ".join(s["model"] for s in summaries) + " |",
                  "|---|" + "---|" * len(summaries)]
        for task in tasks:
            cells = []
            for s in summaries:
                rows = [r for r in s["suites"].get(suite, []) if row_task(suite, r) == task]
                if not rows:
                    cells.append("–")
                    continue
                passed = sum(row_passed(suite, r) for r in rows)
                fails = [f"{row_label(suite, r)}: {row_reason(suite, r)}" for r in rows if not row_passed(suite, r)]
                cells.append(f"{passed}/{len(rows)}" + (f" ({'; '.join(sorted(set(fails)))})" if fails else ""))
            lines.append(f"| {task} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", nargs="?", default="runs/planner-screen")
    ap.add_argument("--models", nargs="*", default=[])
    args = ap.parse_args(argv)
    root = Path(args.root)
    models = args.models or sorted(p.name for p in root.iterdir() if p.is_dir())
    print(render(root, models), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
