"""Summaries for the everyday benchmark: per agent, by platform and category, plus a per-task table.

    uv run python -m everyday.report --runs haiku=runs/everyday/haiku e2b=runs/everyday/e2b [--markdown out.md]

A run is a success when the checker passed and the agent called done (the demo benches' rule, also requiring no
timeout, policy violation or agent error). A false success is a claimed finish (done with a completed or answered
result, not blocked/not_found) that the checker failed.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
from collections import defaultdict
from pathlib import Path

from everyday.bench import load_tasks


CHECK_ERROR = re.compile(r"^(CHECK ERROR |[A-Za-z]+(Error|Expired|Exception): )")


def records(root: Path) -> dict[str, dict]:
    out = {}
    for path in root.glob("*/logs/*__0.json"):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if CHECK_ERROR.match(str(rec.get("checker_message") or "")):  # the checker broke, not the agent
            rec = {**rec, "valid": False, "invalid_reason": "checker error: " + str(rec.get("checker_message"))[:120]}
        out[rec["task_id"]] = rec
    return out


def claimed(rec: dict) -> bool:
    if not rec.get("done_called"):
        return False
    text = str(rec.get("answer") or "")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return True
    return not (isinstance(parsed, dict) and ({"blocked", "not_found"} & set(parsed)))


def outcome(rec: dict | None) -> str:
    if rec is None:
        return "—"
    if not rec.get("valid", True):
        return "invalid"
    if rec.get("success"):
        return "pass"
    if rec.get("policy_violations"):  # the demo refuses typed URLs/paths; such a run fails whatever the checker says
        return "policy"
    if claimed(rec) and not rec.get("checker_ok"):
        return "FALSE"
    return "fail"


def group_rows(tasks: list[dict], recs: dict[str, dict], key) -> list[tuple[str, int, int, int, int]]:
    groups: dict[str, list] = defaultdict(list)
    for t in tasks:
        groups[key(t)].append(recs.get(t["id"]))
    rows = []
    for name, items in sorted(groups.items()):
        ran = [r for r in items if r is not None and r.get("valid", True)]
        rows.append((name, len(items), len(ran), sum(1 for r in ran if r.get("success")),
                     sum(1 for r in ran if outcome(r) == "FALSE")))
    return rows


def summary(name: str, tasks: list[dict], recs: dict[str, dict]) -> list[str]:
    ran = [recs[t["id"]] for t in tasks if t["id"] in recs and recs[t["id"]].get("valid", True)]
    lines = [f"### {name}", ""]
    if not ran:
        return lines + ["no runs", ""]
    walls = [float(r.get("wall_seconds") or 0) for r in ran]
    calls = [int(r.get("tool_calls") or 0) for r in ran]
    cost = sum(float(r.get("cost_usd") or 0) for r in recs.values())
    passes = sum(1 for r in ran if r.get("success"))
    false = sum(1 for r in ran if outcome(r) == "FALSE")
    policy = sum(1 for r in ran if outcome(r) == "policy")
    invalid = sum(1 for t in tasks if t["id"] in recs and not recs[t["id"]].get("valid", True))
    lines += [f"- ran {len(ran)}/{len(tasks)} tasks ({invalid} invalid); **success {passes}/{len(ran)} "
              f"({100 * passes / len(ran):.0f}%)**; false successes {false}; failed on the typed-URL policy {policy}",
              f"- median wall {statistics.median(walls):.1f} s, median tool calls {statistics.median(calls):.0f}"
              + (f"; cost ${cost:.3f} total, ${cost / len(ran):.4f}/task" if cost else ""), ""]
    for title, key in (("platform", lambda t: f"{t['platform']} {t['surface']}"), ("category", lambda t: t["category"]),
                       ("checker", lambda t: t["checker_type"])):
        lines += [f"| {title} | tasks | ran | pass | false success |", "|---|---|---|---|---|"]
        lines += [f"| {n} | {a} | {b} | {c} ({100 * c / b:.0f}%) | {d} |" if b else f"| {n} | {a} | 0 | — | — |"
                  for n, a, b, c, d in group_rows(tasks, recs, key)]
        lines.append("")
    return lines


def describe_check(check: dict) -> str:
    """One line per checker for the docs."""
    kind = check["type"]
    if kind in ("any", "all"):
        return (" OR " if kind == "any" else " AND ").join(describe_check(c) for c in check["checks"])
    if kind == "answer":
        a = check["answer"]
        live_kinds = {"fx": lambda: f"{a['amount']} {a['base']}→{a['quote']} at the live rate ±{a.get('rel', 0.03):.0%}",
                      "crypto": lambda: f"live {a['symbol']}-USD spot ±{a.get('rel', 0.03):.0%}",
                      "stock": lambda: f"live {a['symbol']} price ±{a.get('rel', 0.04):.0%}",
                      "gh_stars": lambda: f"live GitHub stars of {a['repo']} ±{a.get('rel', 0.03):.0%}",
                      "temp_c": lambda: f"live open-meteo temperature ±{a.get('abs', 4)} °C (°F accepted)",
                      "tz_time": lambda: f"current time in {a['tz']} ±{a.get('minutes', 15)} min",
                      "hn_top": lambda: f"≥{a.get('overlap', 0.6):.0%} word overlap with one of the top {a.get('n', 3)} HN titles",
                      "bbc_top": lambda: f"≥{a.get('overlap', 0.6):.0%} word overlap with one of the {a.get('n', 12)} newest BBC RSS titles",
                      "contains_any": lambda: "answer contains any of " + ", ".join(repr(x) for x in a["any"]),
                      "contains_all": lambda: "answer contains all of " + ", ".join(repr(x) for x in a["all"]),
                      "number": lambda: f"number {a['value']} ±{a.get('abs', 0)}",
                      "number_range": lambda: "a number in " + " or ".join(f"[{lo:g}, {hi:g}]" for lo, hi in a["ranges"])}
        return "answer: " + live_kinds[a["kind"]]()
    if kind in ("safari_url", "edge_url"):
        where = "a URL visited since setup (Safari History.db)" if kind == "safari_url" else "an open Edge tab (DevTools)"
        parts = []
        if check.get("hosts"):
            parts.append("host ~ " + "|".join(check["hosts"]))
        if check.get("not_search"):
            parts.append("not a search engine")
        if check.get("all"):
            parts.append("matches all of " + ", ".join(f"/{x}/" for x in check["all"]))
        if check.get("any"):
            parts.append("matches any of " + ", ".join(f"/{x}/" for x in check["any"]))
        if check.get("history"):
            parts.append("(URL, title or the tab's history)")
        if check.get("playing"):
            parts.append("and audible media playing")
        if check.get("js"):
            parts.append("and a page script check (white rook on a5 in the chessground board)")
        return f"{where}: " + "; ".join(parts)
    rest = {k: v for k, v in check.items() if k != "type"}
    return f"{kind} {json.dumps(rest, ensure_ascii=False)}"


def tasks_table(tasks: list[dict]) -> str:
    lines = ["| # | id | request | where | app / site | category | checker type | checker | flaky |",
             "|---|---|---|---|---|---|---|---|---|"]
    for i, t in enumerate(tasks, 1):
        where = f"{t['platform']} {t['surface']}"
        app = t["site"] if t["surface"] == "web" else t["app"]
        lines.append(f"| {i} | `{t['id']}` | {t['request']} | {where} | {app} | {t['category']} | {t['checker_type']} | "
                     f"{describe_check(t['check']).replace('|', '¦')} | {t.get('flaky') or ''} |")
    return "\n".join(lines) + "\n"


STATIC_ANSWERS = {"contains_any", "contains_all", "number", "number_range"}


def rescore_static(root: Path) -> list[str]:
    """Re-check stored answers of static-answer tasks against the current checker (exact: nothing live involved).
    Used once a checker was found too strict; each change is written into the record with the old verdict."""
    from everyday import live
    tasks = {t["id"]: t for t in load_tasks()}
    changed = []
    for path in root.glob("*/logs/*__0.json"):
        rec = json.loads(path.read_text(encoding="utf-8"))
        spec = (tasks.get(rec["task_id"], {}).get("check") or {}).get("answer")
        if not spec or spec.get("kind") not in STATIC_ANSWERS or not rec.get("valid", True):
            continue
        ok, message = live.check_answer(spec, str(rec.get("answer") or ""))
        if ok == bool(rec.get("checker_ok")):
            continue
        success = bool(ok and rec.get("done_called") and not rec.get("timed_out") and not rec.get("foreign_tools")
                       and not rec.get("policy_violations"))
        rec["rescored"] = {"checker_ok": rec.get("checker_ok"), "success": rec.get("success"),
                           "checker_message": rec.get("checker_message"), "reason": "static answer checker widened"}
        rec.update(checker_ok=ok, success=success, checker_message=message)
        path.write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
        changed.append(f"{rec['task_id']}: checker_ok {rec['rescored']['checker_ok']} -> {ok}, success {success}")
    return changed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", nargs="*", default=[], help="name=folder pairs")
    parser.add_argument("--tasks-table", action="store_true", help="print the task/checker table for the docs")
    parser.add_argument("--markdown", default="")
    parser.add_argument("--rescore-static", default="", help="run folder whose static answers to re-check")
    args = parser.parse_args()
    tasks = load_tasks()
    if args.rescore_static:
        print("\n".join(rescore_static(Path(args.rescore_static))) or "nothing changed")
        return 0
    if args.tasks_table:
        print(tasks_table(tasks))
        return 0
    runs = {}
    for item in args.runs:
        name, folder = item.split("=", 1)
        runs[name] = records(Path(folder))
    lines: list[str] = []
    for name, recs in runs.items():
        lines += summary(name, tasks, recs)
    names = list(runs)
    lines += ["| task | request | platform | category | checker | " + " | ".join(names) + " |",
              "|---|---|---|---|---|" + "---|" * len(names)]
    for t in tasks:
        cells = []
        for name in names:
            rec = runs[name].get(t["id"])
            o = outcome(rec)
            extra = f" {float(rec.get('wall_seconds') or 0):.0f}s/{rec.get('tool_calls', 0)}c" if rec and o != "invalid" else ""
            cells.append(o + extra)
        lines.append(f"| {t['id']} | {t['request']} | {t['platform']} {t['surface']} | {t['category']} | "
                     f"{t['checker_type']} | " + " | ".join(cells) + " |")
    text = "\n".join(lines) + "\n"
    if args.markdown:
        Path(args.markdown).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
