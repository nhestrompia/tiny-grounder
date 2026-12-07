"""Offline prompt/response plumbing for optional LLM labelling of extracted row collections.

This module never calls a model API. `extract` uses the local scripted browser only; `prompts` writes
strict JSON labelling prompts; `fake` and `parse` support dry runs and later user-run labelling.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from tools.binder_dataset import (REPO, SPLIT_PATH, check_record_leakage, load_split, load_task_metadata,
                                  read_jsonl, reconstruct_rows, stable_id, validate_record, write_jsonl)
from tools.webarena import SITES, resolve

OUT_DIR = REPO / "runs" / "binder"
COLLECTIONS_PATH = OUT_DIR / "llm-collections.jsonl"
PROMPTS_PATH = OUT_DIR / "llm-prompts.jsonl"
RESPONSES_PATH = OUT_DIR / "llm-responses.jsonl"
RECORDS_PATH = OUT_DIR / "llm-records.jsonl"

RESPONSE_SCHEMA = {
    "type": "object",
    "required": ["row_labels"],
    "properties": {
        "row_labels": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["row_key", "include", "abstain", "reason_code"],
                "properties": {
                    "row_key": {"type": "string"},
                    "include": {"type": ["boolean", "null"]},
                    "abstain": {"type": "boolean"},
                    "reason_code": {"type": "string"},
                    "confidence": {"type": "number"},
                },
                "additionalProperties": False,
            },
        }
    },
    "additionalProperties": False,
}


def cell_values(row: dict[str, Any]) -> dict[str, Any]:
    return {key: (value or {}).get("value", (value or {}).get("text")) for key, value in (row.get("fields") or {}).items()}


def compact_collection_rows(data: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    rows = reconstruct_rows(data)
    return rows[:limit]


def extract_task_collections(task_id: str, task: dict[str, Any], *, row_limit: int, max_collections: int) -> list[dict[str, Any]]:
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.web import WebAdapter

    site = str((task.get("sites") or ["shopping"])[0])
    state = REPO / str(SITES[site]["state"])
    core = GrounderCore(WebAdapter(headless=True, storage_state=str(state), settle_ms=100))
    out = []
    try:
        start_url = resolve(str((task.get("start_urls") or [SITES[site]["url"]])[0]))
        core.open(start_url, detail="compact")
        snap = core.snapshot(budget=400)
        collections = ((snap.get("data") or {}).get("collections") or [])[:max_collections]
        for index, collection in enumerate(collections):
            name = str(collection.get("name") or collection.get("label") or collection.get("handle") or "")
            if not name:
                continue
            read = core.read_rows(name, scope="visible", limit=row_limit)
            data = read.get("data") or {}
            rows = compact_collection_rows(data, row_limit)
            if not rows:
                continue
            columns = (data.get("scope") or {}).get("columns") or data.get("headers") or []
            out.append({"id": stable_id(task_id, name, index), "task": task_id, "family": str(task["intent_template_id"]),
                        "site": site, "url": start_url,
                        "collection": {"label": str((data.get("scope") or {}).get("label") or name),
                                       "kind": str((data.get("scope") or {}).get("kind") or collection.get("kind") or "table"),
                                       "columns": list(columns)}, "coverage": dict(data.get("coverage") or {}), "rows": rows})
    finally:
        core.close()
    return out


def command_extract(args: argparse.Namespace) -> int:
    split = load_split(Path(args.split))
    metadata = load_task_metadata()
    requested = set(args.tasks or [])
    rows = []
    for task_id in sorted(split["train_eligible_tasks"], key=lambda item: int(item[3:])):
        if requested and task_id not in requested:
            continue
        if len({row["task"] for row in rows}) >= args.task_limit:
            break
        try:
            rows.extend(extract_task_collections(task_id, metadata[task_id], row_limit=args.row_limit,
                                                 max_collections=args.max_collections))
        except Exception as exc:
            print(json.dumps({"task": task_id, "extract_error": str(exc)[:200]}))
    write_jsonl(Path(args.out), rows)
    print(json.dumps({"out": args.out, "collections": len(rows), "tasks": len({row['task'] for row in rows})}, indent=2))
    return 0


def numeric_values(rows: list[dict[str, Any]], column: str) -> list[float]:
    values = []
    for item in rows:
        value = cell_values(item).get(column)
        if isinstance(value, dict):
            value = value.get("value", value.get("percent"))
        try:
            values.append(float(str(value).replace("$", "").replace(",", "")))
        except (TypeError, ValueError):
            pass
    return values


def token_goal(column: str, rows: list[dict[str, Any]]) -> str | None:
    for item in rows:
        words = re.findall(r"[A-Za-z][A-Za-z0-9-]{4,}", str(cell_values(item).get(column) or ""))
        if words:
            return f"Select rows whose {column} mentions '{words[0].lower()}'."
    return None


def generated_goals(collection: dict[str, Any], rows: list[dict[str, Any]]) -> list[str]:
    columns = [str(col.get("id") or col.get("label") or col) if isinstance(col, dict) else str(col) for col in collection.get("columns") or []]
    lower = {col.casefold(): col for col in columns}
    goals = []
    for needle, template in (("rating", "Select rows with a rating of at least {value:g} stars."),
                             ("price", "Select rows priced under ${value:g}."),
                             ("size_mb", "Select files smaller than {value:g} MB.")):
        column = next((lower[key] for key in lower if needle in key), None)
        values = numeric_values(rows, column) if column else []
        if values:
            goals.append(template.format(value=sorted(values)[len(values) // 2]))
    for column in columns:
        if any(key in column.casefold() for key in ("title", "name", "product", "content", "review")):
            goal = token_goal(column, rows)
            if goal:
                goals.append(goal)
            break
    return goals[:2] or ["Select rows relevant to the user's information need."]


def prompt_payload(group: dict[str, Any], goal: str, index: int) -> dict[str, Any]:
    rows = [{**item, "fields": {key: (value or {}).get("text") for key, value in (item.get("fields") or {}).items()}} for item in group["rows"]]
    prompt_id = stable_id("llm", group["id"], goal, index)
    instruction = ("Label each row for whether it must be included as evidence for the goal. Use abstain only when the row "
                   "or collection lacks evidence needed for a reliable include/exclude decision. Return only strict JSON "
                   "matching response_schema; no markdown or prose.")
    return {"prompt_id": prompt_id, "group_id": f"llm:{group['id']}:{index}", "task": group["task"], "family": group["family"],
            "goal": goal, "subgoal": "row selection and evidence sufficiency", "collection": group["collection"],
            "coverage": dict(group.get("coverage") or {}), "rows": group["rows"], "instruction": instruction, "response_schema": RESPONSE_SCHEMA, "prompt": json.dumps({
                "goal": goal, "collection": group["collection"], "rows": rows,
                "response_schema": RESPONSE_SCHEMA, "instruction": instruction}, ensure_ascii=False)}


def command_prompts(args: argparse.Namespace) -> int:
    groups = read_jsonl(Path(args.collections))
    prompts = []
    for group in groups:
        for index, goal in enumerate(generated_goals(group["collection"], group["rows"])):
            prompts.append(prompt_payload(group, goal, index))
    write_jsonl(Path(args.out), prompts)
    print(json.dumps({"out": args.out, "prompts": len(prompts), "groups": len(groups)}, indent=2))
    return 0


def parse_response_text(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"response is not strict JSON: {exc}") from exc
    if not isinstance(value, dict) or set(value) != {"row_labels"} or not isinstance(value.get("row_labels"), list):
        raise ValueError("response must be one object containing only row_labels")
    allowed = {"row_key", "include", "abstain", "reason_code", "confidence"}
    for item in value["row_labels"]:
        if not isinstance(item, dict) or not {"row_key", "include", "abstain", "reason_code"}.issubset(item):
            raise ValueError("row label missing required keys")
        include = item["include"]
        invalid_types = (not isinstance(item["abstain"], bool) or (include is not None and not isinstance(include, bool))
                         or not isinstance(item["row_key"], str) or not isinstance(item["reason_code"], str))
        if "confidence" in item and (isinstance(item["confidence"], bool) or not isinstance(item["confidence"], (int, float))):
            invalid_types = True
        if set(item) - allowed or invalid_types:
            raise ValueError("row label has invalid keys or values")
        if item["abstain"] and item["include"] is not None:
            raise ValueError("abstaining row labels must have include null")
        if not item["abstain"] and item["include"] is None:
            raise ValueError("non-abstaining row labels must have include true or false")
    return value


def labels_by_key(response: dict[str, Any], prompt: dict[str, Any]) -> dict[str, dict[str, Any]]:
    valid_keys = {str(row.get("key")) for row in prompt.get("rows") or []}
    labels = {}
    for item in response["row_labels"]:
        key = str(item["row_key"])
        if key not in valid_keys:
            raise ValueError(f"response mentions unknown row key {key}")
        if key in labels:
            raise ValueError(f"response repeats row key {key}")
        labels[key] = item
    missing = valid_keys - set(labels)
    if missing:
        raise ValueError(f"response omits row keys {sorted(missing)}")
    return labels


def record_from_label(prompt: dict[str, Any], row: dict[str, Any], label: dict[str, Any]) -> dict[str, Any]:
    rec = {"source": "llm", "family": prompt["family"], "task": prompt["task"], "goal": prompt["goal"],
           "subgoal": prompt.get("subgoal", ""), "output_schema": None, "collection": prompt["collection"],
           "coverage": dict(prompt.get("coverage") or {}), "row": row, "group_id": prompt["group_id"],
           "label": {"include": label["include"], "abstain": label["abstain"], "reason_code": str(label["reason_code"])}}
    rec["id"] = stable_id("llm", prompt["prompt_id"], row.get("key"))
    validate_record(rec)
    return rec


def parse_responses(prompts_path: Path, responses_path: Path) -> list[dict[str, Any]]:
    prompts = {row["prompt_id"]: row for row in read_jsonl(prompts_path)}
    records = []
    for line in read_jsonl(responses_path):
        prompt = prompts.get(str(line.get("prompt_id")))
        if prompt is None:
            raise ValueError(f"unknown prompt_id {line.get('prompt_id')}")
        payload = line.get("response")
        response = parse_response_text(payload if isinstance(payload, str) else json.dumps(payload))
        labels = labels_by_key(response, prompt)
        records.extend(record_from_label(prompt, row, labels[str(row.get("key"))]) for row in prompt["rows"])
    return records


def command_parse(args: argparse.Namespace) -> int:
    records = parse_responses(Path(args.prompts), Path(args.responses))
    split = load_split(Path(args.split))
    for record in records:
        check_record_leakage(record, split)
    write_jsonl(Path(args.out), records)
    print(json.dumps({"out": args.out, "records": len(records)}, indent=2))
    return 0


def fake_response(prompt: dict[str, Any]) -> dict[str, Any]:
    labels = []
    for row in prompt["rows"]:
        text = " ".join(str((value or {}).get("text", value)) for value in (row.get("fields") or {}).values()).casefold()
        include = bool(re.search(r"mentions '([^']+)'", prompt["goal"])) and re.search(r"mentions '([^']+)'", prompt["goal"]).group(1) in text
        labels.append({"row_key": str(row.get("key")), "include": include, "abstain": False, "reason_code": "fake_token_overlap"})
    return {"prompt_id": prompt["prompt_id"], "response": {"row_labels": labels}}


def command_fake(args: argparse.Namespace) -> int:
    rows = [fake_response(prompt) for prompt in read_jsonl(Path(args.prompts))]
    write_jsonl(Path(args.out), rows)
    print(json.dumps({"out": args.out, "responses": len(rows), "note": "fake dry-run responder; no API called"}, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    extract = sub.add_parser("extract")
    extract.add_argument("--tasks", nargs="*")
    extract.add_argument("--task-limit", type=int, default=12)
    extract.add_argument("--row-limit", type=int, default=32)
    extract.add_argument("--max-collections", type=int, default=2)
    extract.add_argument("--split", default=str(SPLIT_PATH))
    extract.add_argument("--out", default=str(COLLECTIONS_PATH))
    extract.set_defaults(func=command_extract)
    prompts = sub.add_parser("prompts")
    prompts.add_argument("--collections", default=str(COLLECTIONS_PATH))
    prompts.add_argument("--out", default=str(PROMPTS_PATH))
    prompts.set_defaults(func=command_prompts)
    fake = sub.add_parser("fake")
    fake.add_argument("--prompts", default=str(PROMPTS_PATH))
    fake.add_argument("--out", default=str(RESPONSES_PATH))
    fake.set_defaults(func=command_fake)
    parse = sub.add_parser("parse")
    parse.add_argument("--prompts", default=str(PROMPTS_PATH))
    parse.add_argument("--responses", default=str(RESPONSES_PATH))
    parse.add_argument("--split", default=str(SPLIT_PATH))
    parse.add_argument("--out", default=str(RECORDS_PATH))
    parse.set_defaults(func=command_parse)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
