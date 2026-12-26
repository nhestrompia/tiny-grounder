"""WebArena shopping_admin task files for planner training breadth (dev split only).

Only read-only (retrieve) templates are used: the local container has no per-run reset, so mutating
templates would leave state behind for later runs. The locked test member is never decoded.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import yaml

from tools.webarena import DATASET, SITES, render_prompt, resolve
from tools.webarena_explore128 import (
    REPO,
    canonical_task,
    iter_allowed_tasks,
    load_dev_split,
    official_response_schema,
    response_evaluator,
)

TEMPLATES = ("270", "279")
OUT = REPO / "runs/planner-web/wa-admin/tasks.yaml"


def admin_task_yaml(row: dict[str, Any]) -> dict[str, Any]:
    raw, site = row["raw"], row["site"]
    starts = [resolve(url) for url in raw["start_urls"]]
    evaluator = response_evaluator(raw)
    return {
        "id": f"wa-{row['task_id']}",
        "start_url": starts[0],
        "goal": render_prompt(site, raw["intent"], starts),
        "check": {"url_regex": "."},
        "max_steps": 40,
        "allow_actions": True,
        "site": site,
        "storage_state": SITES[site]["state"],
        "record_har": True,
        "tags": [site, row["task_type"]],
        "answer_schema": official_response_schema(evaluator["results_schema"], row["task_type"]),
        "family": row["family"],
        "task_type": row["task_type"],
    }


def admin_rows(dataset: Any, dev: set[int], templates: tuple[str, ...] = TEMPLATES) -> list[dict[str, Any]]:
    rows = []
    for task in dataset:
        if int(task.get("task_id", -1)) not in dev:
            continue
        row = canonical_task(task)
        if row and row["site"] == "shopping_admin" and row["task_type"] == "retrieve" and row["family"] in templates:
            rows.append(row)
    return sorted(rows, key=lambda r: r["task_id"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--templates", nargs="+", default=list(TEMPLATES))
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    dev, _ = load_dev_split()
    rows = admin_rows(iter_allowed_tasks(DATASET, dev), dev, tuple(args.templates))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(yaml.safe_dump([admin_task_yaml(r) for r in rows], sort_keys=False))
    print(f"{len(rows)} tasks -> {args.out}: {', '.join(f'wa-{r['task_id']}' for r in rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
