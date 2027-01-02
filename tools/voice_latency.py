"""Per-request latency breakdown of voice runs, from the planner traces (counts and times only, no task text).

    python3 tools/voice_latency.py RUN_DIR [RUN_DIR ...]

A RUN_DIR is an everyday bench out dir (``<plat>/logs/*.planner.jsonl``) or a tools/voice_dev out dir (``*.jsonl``).
Times are from the session start (the request text is in hand: typed, or the ASR transcript):

* plan ready: the plan is compiled (initial snapshot + rules or the E4B split);
* first action: the first dispatch that acts (open / act / run), its start (v6: it can come before the plan);
* done: the finish.

Where the time goes, summed per request: tiny-grounder calls by tool, E4B time (split, re-plans, picks/reads), and
the rest (waits/sleeps in the executor and Python overhead).
"""
from __future__ import annotations

import glob
import json
import statistics
import sys
from pathlib import Path

ACTS = ("open", "act", "run")


def traces(d: str) -> list[Path]:
    got = sorted(Path(d).glob("*/logs/*.planner.jsonl")) or sorted(Path(d).glob("*/logs/*.planner*.jsonl"))
    if not got:
        got = [p for p in sorted(Path(d).glob("*.jsonl")) if not p.name.endswith(".reset.jsonl")]
    return got


def one(path: Path) -> dict | None:
    ev = [json.loads(l) for l in path.read_text(errors="replace").splitlines() if l.strip()]
    t0 = next((e["time"] for e in ev if e.get("type") == "session_start"), None)
    if t0 is None:
        return None
    plan = next((e["time"] for e in ev if e.get("type") == "voice_plan"), None)
    end = next((e["time"] for e in ev if e.get("type") == "done"), None) or max(e.get("time", t0) for e in ev)
    calls = [e for e in ev if e.get("type") == "call"]
    first = None
    for c in calls:
        if c.get("name") in ACTS:  # v6: an open that runs ahead of the split acts before the plan is final
            first = c["time"] - (c.get("elapsed_ms") or 0) / 1000
            break
    by_tool: dict[str, float] = {}
    for c in calls:
        by_tool[c.get("name", "?")] = by_tool.get(c.get("name", "?"), 0.0) + (c.get("elapsed_ms") or 0) / 1000
    models = [e for e in ev if e.get("type") == "voice_model"]
    mtime = lambda m: ((m.get("prefill_ms") or 0) + (m.get("decode_ms") or 0)) / 1000
    split = sum(mtime(m) for m in models if (m.get("system") or "").startswith("split") and "Failed:" not in (m.get("user") or ""))
    replan = sum(mtime(m) for m in models if "Failed:" in (m.get("user") or ""))
    other_model = sum(mtime(m) for m in models) - split - replan
    initial_snap = next(((c.get("elapsed_ms") or 0) / 1000 for c in calls if c.get("name") == "snapshot"), 0.0)
    last_step = max((e["time"] for e in ev if e.get("type") == "voice_step"), default=end)
    total = end - t0
    return {"plan": (plan - t0) if plan else None, "first": (first - t0) if first else None, "done": total,
            "split": split, "replan": replan, "model_other": other_model, "initial_snapshot": initial_snap,
            "tools": by_tool, "finish": end - last_step,
            "rest": total - sum(by_tool.values()) - split - replan - other_model}


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))] if xs else 0.0


def main(argv: list[str]) -> None:
    rows = [r for d in argv for p in traces(d) if (r := one(p))]
    print(f"requests: {len(rows)}")
    for key in ("plan", "first", "done", "split", "replan", "model_other", "initial_snapshot", "finish", "rest"):
        xs = [r[key] for r in rows if r[key] is not None]
        print(f"{key:17s} median {statistics.median(xs):6.2f} s  p90 {pct(xs, 0.9):6.2f} s  mean {statistics.mean(xs):6.2f} s  (n={len(xs)})")
    tools = sorted({t for r in rows for t in r["tools"]})
    total = sum(r["done"] for r in rows)
    print(f"share of all wall time ({total:.0f} s):")
    for t in tools:
        s = sum(r["tools"].get(t, 0.0) for r in rows)
        print(f"  tiny-grounder {t:10s} {s:7.1f} s  {100 * s / total:5.1f}%")
    for key in ("split", "replan", "model_other", "rest"):
        s = sum(r[key] for r in rows)
        print(f"  {key:24s} {s:7.1f} s  {100 * s / total:5.1f}%")


if __name__ == "__main__":
    main(sys.argv[1:])
