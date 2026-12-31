"""Per-task-class time budget of voice runs, from the planner traces (step types, call names and times only; no task
text is read or printed).

    python3 tools/voice_budget.py RUN_DIR [RUN_DIR ...] [--markdown]

A RUN_DIR is an everyday bench out dir or a tools/voice_dev out dir (see tools/voice_latency.py). Times run from the
session start (the request text is in hand). For each class, per request (mean):

* done: the wall time (median, p90 and mean);
* E4B: the split, re-plans and other model calls (picks, reads);
* tiny-grounder: count x mean ms per tool, and the receipt's own server-side waits inside act calls (``wait``
  actions: page and window loads), which are a floor we can only shorten by waiting on a better signal;
* executor naps: the fixed sleeps the executor logged (``voice_nap``, v6 traces only); the rest of the idle time is
  Python and relay overhead between calls.
"""
from __future__ import annotations

import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from voice_latency import traces  # noqa: E402

FILE_OPS = {"zip", "move", "copy", "new_folder", "rename", "duplicate", "new_text_file", "screenshot", "trash"}
SETTINGS = {"set_value", "toggle", "setting"}
PERSONAL = {"timer", "alarm", "calendar_event", "add_reminder", "reminder_done", "add_note", "sticky"}
APP_ITEM = {"open_item", "open_folder", "quit", "new_tab", "close_tab", "bookmark", "show_folder"}
MEDIA_INTENTS = {"video", "music", "play"}


def task_class(steps: list[dict]) -> str:
    kinds = [s.get("type") for s in steps]
    args = [s.get("args") or {} for s in steps]
    if any(a.get("intent") in MEDIA_INTENTS for a in args) or "play" in kinds:
        return "media"
    if any(k in FILE_OPS for k in kinds):
        return "file op"
    if any(k in SETTINGS for k in kinds):
        return "settings"
    if any(k in PERSONAL for k in kinds):
        return "clock/calendar/notes"
    if "maps" in kinds:
        return "maps"
    if any(k == "open" and (a.get("url") or a.get("address")) for k, a in zip(kinds, args)) or "read" in kinds \
            or "search" in kinds:
        return "web search/read" if ("read" in kinds or "search" in kinds or "click" in kinds) else "web open"
    if any(k in APP_ITEM for k in kinds) or "open" in kinds:
        return "open app/item"
    return "other"


def act_waits(call: dict) -> float:
    """Server-side wait budget used inside an act call: the elapsed time of an act whose actions include a wait,
    minus a nominal 0.15 s for the other actions (the receipt doesn't split it further)."""
    acts = (call.get("args") or {}).get("actions") or []
    if not any(isinstance(a, dict) and a.get("op") == "wait" for a in acts):
        return 0.0
    return max(0.0, (call.get("elapsed_ms") or 0) / 1000 - 0.15)


def one(path: Path) -> dict | None:
    ev = [json.loads(l) for l in path.read_text(errors="replace").splitlines() if l.strip()]
    t0 = next((e["time"] for e in ev if e.get("type") == "session_start"), None)
    plan = next((e for e in ev if e.get("type") == "voice_plan"), None)
    if t0 is None or plan is None:
        return None
    end = next((e["time"] for e in ev if e.get("type") == "done"), None) or max(e.get("time", t0) for e in ev)
    calls = [e for e in ev if e.get("type") == "call"]
    models = [e for e in ev if e.get("type") == "voice_model"]
    mt = lambda m: ((m.get("prefill_ms") or 0) + (m.get("decode_ms") or 0)) / 1000
    split = sum(mt(m) for m in models if (m.get("system") or "").startswith("split") and "Failed:" not in (m.get("user") or ""))
    replan = sum(mt(m) for m in models if "Failed:" in (m.get("user") or ""))
    other = sum(mt(m) for m in models) - split - replan
    tools: dict[str, list[float]] = defaultdict(list)
    for c in calls:
        tools[c.get("name") or "?"].append((c.get("elapsed_ms") or 0) / 1000)
    waits = sum(act_waits(c) for c in calls if c.get("name") == "act")
    naps = sum(float(e.get("seconds") or 0) for e in ev if e.get("type") == "voice_nap")
    total = end - t0
    busy = sum(sum(v) for v in tools.values()) + split + replan + other
    return {"class": task_class(plan.get("steps") or []), "done": total, "split": split, "replan": replan,
            "model_other": other, "tools": tools, "act_waits": waits, "naps": naps,
            "idle": max(0.0, total - busy), "calls": len(calls),
            "plan": plan["time"] - t0}


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))] if xs else 0.0


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    mean = lambda k: sum(r[k] for r in rows) / n
    tools: dict[str, tuple[float, float]] = {}
    for t in sorted({t for r in rows for t in r["tools"]}):
        xs = [x for r in rows for x in r["tools"].get(t, [])]
        tools[t] = (len(xs) / n, (sum(xs) / len(xs)) if xs else 0.0)
    return {"n": n, "median": statistics.median(r["done"] for r in rows), "p90": pct([r["done"] for r in rows], 0.9),
            "mean": mean("done"), "plan": mean("plan"), "split": mean("split"), "replan": mean("replan"),
            "model_other": mean("model_other"), "act_waits": mean("act_waits"), "naps": mean("naps"),
            "idle": mean("idle"), "calls": mean("calls"), "tools": tools}


def main(argv: list[str]) -> None:
    md = "--markdown" in argv
    dirs = [a for a in argv if not a.startswith("--")]
    rows = [r for d in dirs for p in traces(d) if (r := one(p))]
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        groups[r["class"]].append(r)
    groups["all"] = rows
    order = sorted((k for k in groups if k != "all"), key=lambda k: -len(groups[k])) + ["all"]
    if md:
        print("| class | n | done median / p90 / mean | plan ready | E4B split / re-plan / other | MCP calls | tiny-grounder (count x mean) | act waits (load) | naps | other idle |")
        print("|---|---|---|---|---|---|---|---|---|---|")
    for k in order:
        s = summarize(groups[k])
        tl = ", ".join(f"{t} {c:.1f}x{1000 * m:.0f} ms" for t, (c, m) in sorted(s["tools"].items(), key=lambda x: -x[1][0] * x[1][1]) if c)
        idle = max(0.0, s["idle"] - s["naps"])
        if md:
            print(f"| {k} | {s['n']} | {s['median']:.2f} / {s['p90']:.2f} / {s['mean']:.2f} s | {s['plan']:.2f} s | "
                  f"{s['split']:.2f} / {s['replan']:.2f} / {s['model_other']:.2f} s | {s['calls']:.1f} | {tl} | "
                  f"{s['act_waits']:.2f} s | {s['naps']:.2f} s | {idle:.2f} s |")
        else:
            print(f"{k:22s} n={s['n']:3d} done med {s['median']:5.2f} p90 {s['p90']:5.2f} mean {s['mean']:5.2f} | plan {s['plan']:.2f} "
                  f"split {s['split']:.2f} replan {s['replan']:.2f} model {s['model_other']:.2f} | calls {s['calls']:.1f} "
                  f"act-waits {s['act_waits']:.2f} naps {s['naps']:.2f} idle {idle:.2f}\n{'':24s}{tl}")


if __name__ == "__main__":
    main(sys.argv[1:])
