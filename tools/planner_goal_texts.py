"""The exact user message each bench hands the planner, per task, for the native-call SFT builder.

    uv run --extra demo python -m tools.planner_goal_texts --out runs/planner-ft/native/goals.json

Keys are ``<platform>:<task_id>`` (platform mac, windows or web). Values are templates:

* mac: ``demo.macapps.bench.build_prompt`` with ``@@DATE_LINE@@`` where the VM date line goes (the bench asks the VM
  for its date at launch; the builder fills it from the run's launch time);
* windows: ``demo.winapps.bench.build_prompt`` verbatim;
* web: ``tools.local_agent_bench.task_user_message`` with ``@@BASE@@`` for a local fixture server's base URL (an
  ephemeral port; the builder takes it from the run's own receipts).

Native Haiku runs got the same prompts (the desktop benches give the planner the prompt the Claude agent gets), so a
native call sequence plus this text is the plain-arm turn the planner would have built.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

BASE = "http://127.0.0.1:1"  # placeholder base URL, swapped for @@BASE@@ below
DATE = "2000-01-01"


def mac_goals() -> dict[str, str]:
    from demo.macapps import bench
    from demo.macapps.model import load_tasks

    out = {}
    here = Path(bench.__file__).parent
    for name in ("tasks.json", "macosworld.json"):
        path = here / name
        if not path.exists():
            continue
        for task in load_tasks(path):
            dated = bench.build_prompt(task.goal, DATE)
            line = dated.split("\n")[1] + "\n"
            out[f"mac:{task.id}"] = dated.replace(line, "@@DATE_LINE@@", 1)
    return out


def windows_goals() -> dict[str, str]:
    from demo.winapps import bench
    from demo.winapps.model import load_tasks

    out = {}
    here = Path(bench.__file__).parent
    for path in sorted(here.glob("*.json")):
        try:
            tasks = load_tasks(path)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            continue
        for task in tasks:
            out.setdefault(f"windows:{task.id}", bench.build_prompt(task.goal))
    return out


def web_goals(webarena_tasks: str = "") -> dict[str, str]:
    from tools import local_agent_bench as lab

    tasks = lab.task_set(lab.TASK_SETS, BASE)
    wa = Path(webarena_tasks) if webarena_tasks else lab.WA_TASKS
    if wa.exists():
        import hashlib

        if hashlib.sha256(wa.read_bytes()).hexdigest() != lab.EXPLORE128_SHA256:
            raise SystemExit(f"{wa}: not the frozen explore128 dev task file")
        tasks += lab.load_webarena_dev_tasks(wa)
    return {f"web:{t.id}": lab.task_user_message(t).replace(BASE, "@@BASE@@") for t in tasks}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--webarena-tasks", default="", help="the frozen explore128 tasks.yaml (default: the repo's runs/ copy)")
    args = ap.parse_args(argv)
    goals = {**mac_goals(), **windows_goals(), **web_goals(args.webarena_tasks)}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(goals, indent=1, ensure_ascii=False))
    counts: dict[str, int] = {}
    for key in goals:
        counts[key.split(":", 1)[0]] = counts.get(key.split(":", 1)[0], 0) + 1
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
