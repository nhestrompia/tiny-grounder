"""Score a skills gate: valid, pass, false success, calls, wall and the INVALID runs with their reasons.

    python planner/skills_gate/score.py NAME=DIR[,DIR...][@IDSFILE] [...] [--list]

A run is INVALID (infrastructure, left out of the rates) when:
- the bench marks it invalid or harness_error, or its setup or reset failed;
- it made no tool call and left no planner trace;
- the planner session ended in ``model_error``: the local model server did not answer, so no decision was made;
- it failed and its results or its task log (``<task dir>.log``) show an ssh reset (``Connection reset by <host> port``);
- with an IDSFILE, a listed task left no result at all.

A false success is a run the planner finished as ``completed`` or ``answered`` while the checker failed.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
from dataclasses import dataclass, field


@dataclass
class Row:
    task: str
    ok: bool = False
    invalid: str = ""  # the reason, "" = valid
    false: bool = False
    calls: int = 0
    wall: float = 0.0
    cost: float = 0.0
    outcome: str = ""
    extra: dict = field(default_factory=dict)


def _trace_facts(path: str) -> dict:
    out = {"claimed": False, "model_down": False, "cost": 0.0, "outcome": ""}
    for line in open(path, encoding="utf-8"):
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = e.get("type")
        if t == "model_step":
            out["cost"] += e.get("cost_usd") or 0
        elif t == "done":
            res = e.get("result") or {}
            out["claimed"] = "completed" in res or "answered" in res
        elif t == "session_end":
            out["outcome"] = str(e.get("outcome") or "")
            out["model_down"] = out["outcome"] == "model_error"
    return out


SSH_RESET = re.compile(r"Connection reset by \S+ port")


def _ssh_reset(record_line: str, base: str, top: str) -> bool:
    if SSH_RESET.search(record_line):
        return True
    d = base
    while True:  # the task log sits beside the task dir: OUT/CFG/TASK.log
        log = d.rstrip(os.sep) + ".log"
        if os.path.isfile(log) and SSH_RESET.search(open(log, encoding="utf-8", errors="replace").read()):
            return True
        if os.path.abspath(d) == os.path.abspath(top) or os.path.dirname(d) == d:
            return False
        d = os.path.dirname(d)


def task_id(raw: str) -> str:
    return raw.strip().split("@")[0]


def rows_of(directory: str) -> list[Row]:
    rows = []
    for res in glob.glob(os.path.join(directory, "**", "results.jsonl"), recursive=True):
        base = os.path.dirname(res)
        if os.sep + "invalid" + os.sep in res:  # runs the watchdog set aside before rerunning
            continue
        for line in open(res, encoding="utf-8"):
            r = json.loads(line)
            tid = task_id(str(r.get("task_id") or r.get("task") or ""))
            traces = [p for p in glob.glob(os.path.join(base, "**", "*.planner.jsonl"), recursive=True) if tid in p]
            facts = _trace_facts(traces[0]) if traces else {"claimed": False, "model_down": False, "cost": 0.0, "outcome": ""}
            detail = str(r.get("checker_detail") or r.get("detail") or "")
            why = ""
            if str(r.get("outcome") or "") in ("invalid", "harness_error") or r.get("valid") is False:
                why = str(r.get("invalid_reason") or r.get("outcome") or "invalid")
            elif "reset/setup" in detail:
                why = "setup or reset failed"
            elif r.get("tool_calls") in (0, None) and not r.get("success") and not traces:
                why = "no tool call and no planner trace"
            elif facts["model_down"]:
                why = "model server did not answer (model_error)"
            elif not r.get("success") and _ssh_reset(line, base, directory):
                why = "ssh connection reset"
            rows.append(Row(task=tid, ok=bool(r.get("success")), invalid=why,
                            false=bool(facts["claimed"] and not r.get("success")),
                            calls=int(r.get("tool_calls") or 0), wall=float(r.get("wall_seconds") or 0),
                            cost=facts["cost"], outcome=facts["outcome"]))
    return rows


def select(rows: list[Row], ids_file: str | None) -> list[Row]:
    if not ids_file:
        return rows
    wanted = [task_id(t) for t in open(ids_file, encoding="utf-8") if t.strip()]
    by_task = {r.task: r for r in rows}
    return [by_task.get(t) or Row(task=t, invalid="no result") for t in wanted]


def line(name: str, rows: list[Row]) -> str:
    valid = [r for r in rows if not r.invalid]
    n = len(valid) or 1
    passed = sum(r.ok for r in valid)
    return (f"| {name} | {len(valid)}/{len(rows)} | {passed}/{len(valid)} ({100 * passed / n:.0f}%) | "
            f"{sum(r.false for r in valid)} | {sum(r.calls for r in valid) / n:.1f} | {sum(r.wall for r in valid) / n:.1f} | "
            f"${sum(r.cost for r in valid):.2f} | {len(rows) - len(valid)} |")


HEADER = ("| run | valid | pass | false success | calls/run | wall s/run | cost | invalid |\n"
          "|---|---|---|---|---|---|---|---|")


def main(argv: list[str]) -> int:
    listing = "--list" in argv
    print(HEADER)
    details = []
    for arg in (a for a in argv if not a.startswith("--")):
        name, _, spec = arg.partition("=")
        dirs, _, ids = spec.partition("@")
        rows = select([r for d in dirs.split(",") for r in rows_of(d)], ids or None)
        print(line(name, rows))
        details += [f"{name}\tFALSE\t{r.task}" for r in rows if r.false and not r.invalid]
        details += [f"{name}\tINVALID\t{r.task}\t{r.invalid}" for r in rows if r.invalid]
    if listing:
        print("\n".join(details))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
