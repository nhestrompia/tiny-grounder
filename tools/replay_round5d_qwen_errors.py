"""Classify the 24 qwen3 Round-5d error calls against Round-5e offline surrogates.

The original live browser revisions are gone. This replay therefore separates two things explicitly:
legacy stale refs whose identities were never recorded can only be helpful errors, while every input-shape
class (SQL, row action, collection, column, done) is exercised against a controlled static page.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from grounder.records import Element
from grounder_tool.server.core import GrounderCore
from tests.test_server_round5e import StaticAdapter, orders_page, product_page

REPO = Path(__file__).resolve().parents[1]
LOGS = REPO / "runs" / "local-agent" / "webarena-dev-qwen3-5d" / "logs"
TASKS = REPO / "runs" / "webarena" / "explore128" / "tasks.yaml"
DEFAULT_OUT = REPO / "runs" / "tool-v2" / "round5d-qwen-error-replay-5e.json"


def extract_errors(logs: Path = LOGS) -> list[dict[str, Any]]:
    rows = []
    for path in sorted(logs.glob("*.transcript.jsonl")):
        task = path.name.split("__")[2]
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            call = event.get("call") or {}
            if event.get("type") == "tool" and call.get("is_error"):
                rows.append({"task": task, "turn": event.get("turn"), "tool": call.get("name"), "args": call.get("args"), "original_code": call.get("code")})
    return rows


def classification(out: dict[str, Any]) -> str:
    if "error" not in out:
        notes = (out.get("data") or {}).get("interpreted_as") or (out.get("normalized_plan") or {}).get("interpreted_as")
        return "interpreted" if notes else "success"
    error = out["error"]
    recovery = error.get("recovery") if isinstance(error.get("recovery"), dict) else {}
    keys = ("corrected_call", "candidates", "available_controls", "controls", "alternatives", "available_collections", "suggested_open_call")
    if any(error.get(key) or recovery.get(key) for key in keys):
        return "helpful-error"
    return "dead-end"


def task_schemas(path: Path = TASKS) -> dict[str, dict[str, Any]]:
    import yaml

    rows = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {str(row["id"]): row["answer_schema"] for row in rows if row.get("answer_schema")}


def static_core(page) -> tuple[GrounderCore, StaticAdapter]:
    adapter = StaticAdapter(page)
    core = GrounderCore(adapter)
    assert "error" not in core.snapshot()
    return core, adapter


def replay_one(index: int, row: dict[str, Any]) -> dict[str, Any]:
    args = row["args"] or {}
    tool = row["tool"]
    if tool == "read_rows" and row["task"] in {"wa-202", "wa-332"}:
        core, _adapter = static_core(orders_page())
    elif tool == "read_rows" and row["task"] in {"wa-284", "wa-43"}:
        label = "Storage & Organization / Products" if row["task"] == "wa-284" else "Products"
        page = product_page(label)
        wanted_collection = str(args.get("collection") or "")
        if wanted_collection.startswith("C") and wanted_collection[1:].isdigit():
            page.collections[0].id = wanted_collection
        if row["task"] == "wa-284":
            page.elements.append(Element(3, "checkbox", "12", context="Capacity", tag="input", node_id="capacity12"))
        core, _adapter = static_core(page)
    elif tool == "act" and args.get("action", {}).get("op") == "clear":
        page = product_page()
        page.elements.append(Element(4, "button", "Clear Shopping Cart", tag="button", node_id="clear"))
        core, _adapter = static_core(page)
    else:
        core, _adapter = static_core(product_page("Product Showcase"))
    try:
        if tool == "read_rows":
            out = core.read_rows(**args)
        elif tool == "act":
            if str(args.get("action", {}).get("ref", "")).startswith("web-1:r"):
                core.states["web-1"].revision = max(core.states["web-1"].revision, 110)
            out = core.act(args.get("action"))
        elif tool == "done":
            out = core.done(args, task_schemas().get(row["task"]))
        else:
            out = {"error": {"code": "unreplayed"}}
    finally:
        core.close()
    return {
        **row,
        "classification": classification(out),
        "new_code": (out.get("error") or {}).get("code", ""),
        "detail": (out.get("error") or {}).get("detail", "")[:240],
        "notes": (out.get("data") or {}).get("interpreted_as") or (out.get("normalized_plan") or {}).get("interpreted_as") or [],
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["classification"]] = counts.get(row["classification"], 0) + 1
    return {"total": len(rows), "classifications": counts, "dead_end_count": counts.get("dead-end", 0), "rows": rows}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    rows = [replay_one(index, row) for index, row in enumerate(extract_errors(), 1)]
    result = summarize(rows)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in result.items() if key != "rows"}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
