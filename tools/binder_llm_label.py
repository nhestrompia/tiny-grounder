"""Offline prompt/response plumbing for optional LLM labelling of extracted row collections.

This module never calls a model API. `extract` uses the local scripted browser only; `prompts` writes
strict multi-goal JSON labelling prompts; `fake` and `parse` support dry runs and later user-run labelling.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from tools.binder_crawl import dedupe_collections, run_extraction, write_outputs
from tools.binder_static_catalog import extract_static_catalog
from tools.binder_dataset import (REPO, SPLIT_PATH, check_record_leakage, load_split, read_jsonl, stable_id,
                                  validate_record, write_jsonl)
from tools.binder_synth import row as synth_row
from tools.binder_url_fence import FENCE_PATH

OUT_DIR = REPO / "runs" / "binder"
COLLECTIONS_PATH = OUT_DIR / "llm-collections.jsonl"
PROMPTS_PATH = OUT_DIR / "llm-prompts.jsonl"
RESPONSES_PATH = OUT_DIR / "llm-responses.jsonl"
RECORDS_PATH = OUT_DIR / "llm-records.jsonl"
EXTRACT_STATS_PATH = OUT_DIR / "extract-stats.json"
SCHEMA_PATH = OUT_DIR / "llm-response-schema.json"

REASON_CODES = [
    "constraint_satisfied", "constraint_not_met", "product_type_mismatch", "brand_mismatch",
    "compatible_not_genuine", "accessory_not_product", "bundle_not_single", "numeric_threshold_failed",
    "date_threshold_failed", "status_mismatch", "aspect_affirmed", "aspect_negated",
    "aspect_not_relevant", "duplicate_row", "insufficient_evidence", "ambiguous_row", "unrelated_row",
]
ROW_LABEL_SCHEMA = {
    "type": "object",
    "required": ["row_key", "include", "abstain", "reason_code"],
    "properties": {
        "row_key": {"type": "string"}, "include": {"type": ["boolean", "null"]},
        "abstain": {"type": "boolean"}, "reason_code": {"type": "string", "enum": REASON_CODES},
        "confidence": {"type": "number"},
    },
    "additionalProperties": False,
}
RESPONSE_SCHEMA = {
    "type": "object",
    "required": ["goals"],
    "properties": {
        "goals": {
            "type": "array", "minItems": 2, "maxItems": 3,
            "items": {
                "type": "object", "required": ["goal_id", "goal", "row_labels"],
                "properties": {
                    "goal_id": {"type": "string"}, "goal": {"type": "string"},
                    "row_labels": {"type": "array", "items": ROW_LABEL_SCHEMA},
                },
                "additionalProperties": False,
            },
        }
    },
    "additionalProperties": False,
}
GOAL_REQUIREMENTS = [
    "Propose 2 or 3 realistic constrained user goals of different kinds answerable from this collection.",
    "Use product-type or brand boundaries including compatible-with traps when products are present.",
    "Use aspect-bearing review selection with paraphrase or negation when reviews are present.",
    "Use numeric/date thresholds stated in words, status filters, or bundle-vs-single constraints when supported.",
    "Phrase each goal like a real user request; do not mention row keys or these instructions.",
    "Label every row for every goal with include/exclude/abstain and one fixed reason_code.",
    "Use goal_id values g1, g2 and g3 in response order.",
]
CATALOG_V2_GOAL_REQUIREMENTS = [
    "Propose 2 or 3 realistic catalog-selection goals of different shapes using only evidence visible in the rows.",
    "Use these shapes: all products that are a type excluding accessories/parts/refills/cases; genuine brand plus type excluding compatible-with or for-use-with listings; single-unit products excluding bundles and multipacks; or type under a price with a visible attribute.",
    "Choose product types, brands, attributes, and prices that occur in this collection, but phrase goals like real user requests without row keys or instructions.",
    "Ensure every goal has some positive rows when the collection visibly contains them; use abstain only for genuinely insufficient evidence.",
    "Treat accessories, replacement parts, refills, cases, compatible-with listings, multipacks, sponsored near-name products, and unrelated products as hard negatives unless the goal explicitly asks for them.",
    "Label every row for every goal with include/exclude/abstain and one fixed reason_code.",
    "Use goal_id values g1, g2 and g3 in response order.",
]


def cell_text(value: Any, limit: int = 600) -> str:
    if isinstance(value, dict):
        text = value.get("text", value.get("value"))
    else:
        text = value
    if isinstance(text, dict):
        text = text.get("raw", text.get("text", text.get("value", json.dumps(text, sort_keys=True, default=str))))
    return str(text or "")[:limit]


def prompt_row(row: dict[str, Any]) -> dict[str, Any]:
    fields = (row.get("fields") or {}).items()
    return {"key": str(row.get("key")), "fields": {key: cell_text(value) for key, value in list(fields)[:24]}}


def synth_example(seed_text: str, collection: dict[str, Any], rows: list[dict[str, Any]],
                  goals: list[dict[str, Any]]) -> dict[str, Any]:
    return {"example_id": stable_id("fewshot", seed_text), "collection": collection,
            "rows": [prompt_row(item) for item in rows], "output": {"goals": goals}}


def catalog_few_shot() -> dict[str, Any]:
    rows = [
        synth_row("s1", {"title": "Genuine Acme insulated water bottle", "price": 44, "rating": 4.8}),
        synth_row("s2", {"title": "Compatible with Acme insulated water bottle", "price": 39, "rating": 4.9}),
        synth_row("s3", {"title": "Acme insulated water bottle bundle of 2", "price": 42, "rating": 4.7}),
        synth_row("s4", {"title": "Acme water bottle carrying case", "price": 18, "rating": 4.6}),
    ]
    labels1 = [("s1", True, "constraint_satisfied"), ("s2", False, "compatible_not_genuine"),
               ("s3", False, "bundle_not_single"), ("s4", False, "accessory_not_product")]
    labels2 = [("s1", True, "constraint_satisfied"), ("s2", False, "brand_mismatch"),
               ("s3", True, "constraint_satisfied"), ("s4", False, "product_type_mismatch")]
    goals = [
        {"goal_id": "g1", "goal": "Find a single genuine Acme insulated water bottle under fifty dollars with at least four stars.",
         "row_labels": [{"row_key": key, "include": include, "abstain": False, "reason_code": reason} for key, include, reason in labels1]},
        {"goal_id": "g2", "goal": "Which Acme water bottle rows have a rating of four stars or higher, even if they are bundles?",
         "row_labels": [{"row_key": key, "include": include, "abstain": False, "reason_code": reason} for key, include, reason in labels2]},
    ]
    return synth_example("catalog", {"label": "Search results", "kind": "cards", "columns": ["title", "price", "rating"]}, rows, goals)


def review_few_shot() -> dict[str, Any]:
    rows = [
        synth_row("r1", {"author": "Rin", "content": "The battery drains before lunch every day.", "rating": 2}),
        synth_row("r2", {"author": "Marta", "content": "Battery life is not a problem for me.", "rating": 5}),
        synth_row("r3", {"author": "Theo", "content": "The case feels cheap but the screen is bright.", "rating": 3}),
    ]
    labels1 = [("r1", True, "aspect_affirmed"), ("r2", False, "aspect_negated"), ("r3", False, "aspect_not_relevant")]
    labels2 = [("r1", False, "numeric_threshold_failed"), ("r2", True, "constraint_satisfied"), ("r3", False, "numeric_threshold_failed")]
    goals = [
        {"goal_id": "g1", "goal": "Which reviewers complain about poor battery life?",
         "row_labels": [{"row_key": key, "include": include, "abstain": False, "reason_code": reason} for key, include, reason in labels1]},
        {"goal_id": "g2", "goal": "Select reviews with a rating of at least four stars.",
         "row_labels": [{"row_key": key, "include": include, "abstain": False, "reason_code": reason} for key, include, reason in labels2]},
    ]
    return synth_example("review", {"label": "Customer Reviews", "kind": "reviews", "columns": ["author", "content", "rating"]}, rows, goals)


def few_shot_examples() -> list[dict[str, Any]]:
    return [catalog_few_shot(), review_few_shot()]


def labelling_instruction() -> str:
    return ("You are labelling rows for training a row-evidence binder. Return only strict JSON matching "
            "response_schema. Never use markdown, prose, or extra keys. Use abstain only when the row or "
            "collection lacks evidence needed for a reliable include/exclude decision; abstaining rows must "
            "have include null. Cover every input row exactly once for every proposed goal.")


def prompt_payload(group: dict[str, Any], *, catalog_v2: bool = False) -> dict[str, Any]:
    prompt_id = stable_id("llm-multi", group["id"])
    collection = dict(group["collection"])
    compact_rows = [prompt_row(item) for item in group["rows"]]
    instruction = labelling_instruction()
    body = {
        "instruction": instruction, "goal_requirements": CATALOG_V2_GOAL_REQUIREMENTS if catalog_v2 else GOAL_REQUIREMENTS,
        "reason_codes": REASON_CODES,
        "few_shot_examples": few_shot_examples(), "collection": collection, "coverage": dict(group.get("coverage") or {}),
        "rows": compact_rows, "response_schema": RESPONSE_SCHEMA,
    }
    return {"prompt_id": prompt_id, "group_id": f"llm:{group['id']}", "task": group["task"], "family": group["family"],
            "site": group.get("site"), "area": group.get("area"), "url": group.get("url"), "goal": None,
            "subgoal": "multi-goal row selection and evidence sufficiency", "collection": collection,
            "coverage": dict(group.get("coverage") or {}), "rows": group["rows"], "instruction": instruction,
            "response_schema": RESPONSE_SCHEMA, "prompt": json.dumps(body, ensure_ascii=False)}



def successful_target_keys(log_path: Path) -> set[str]:
    keys = set()
    if not log_path.exists():
        return keys
    for line in log_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("event") == "target_done" and int(event.get("collections") or 0) > 0:
            keys.add(str(event.get("key")))
    return keys

def command_extract(args: argparse.Namespace) -> int:
    areas = {item for item in str(args.areas or "").split(",") if item} or None
    if getattr(args, "static_catalog", False):
        result = extract_static_catalog(Path(args.fence), target_limit=args.target_limit,
                                        row_cap=args.row_cap, workers=args.workers, timeout=float(getattr(args, "static_timeout", 5.0)),
                                        target_offset=int(getattr(args, "target_offset", 0)))
    else:
        skip_keys = successful_target_keys(Path(args.skip_log)) if getattr(args, "skip_log", "") else set()
        result = run_extraction(Path(args.out), Path(args.fence), workers=args.workers, row_cap=args.row_cap,
                                budget=args.population_time_budget, target_limit=args.target_limit, areas=areas,
                                catalog_v2=bool(args.catalog_v2), skip_keys=skip_keys)
    rows, stats = result["rows"], dict(result["stats"])
    if args.append and Path(args.out).exists():
        existing = read_jsonl(Path(args.out))
        rows, dropped = dedupe_collections([*existing, *rows])
        stats["append_input_collections"] = len(existing)
        stats["append_new_collections"] = len(result["rows"])
        stats["append_dedupe_dropped"] = dropped
        stats["output_collections"] = len(rows)
    write_outputs(rows, stats, result["errors"], Path(args.out), Path(args.stats))
    print(json.dumps({"out": args.out, "stats": stats}, indent=2, sort_keys=True))
    return 0


def prompt_groups_for_args(groups: list[dict[str, Any]], args: argparse.Namespace) -> list[dict[str, Any]]:
    areas = {item for item in str(getattr(args, "areas", "") or "").split(",") if item}
    rows = [group for group in groups if not areas or str(group.get("area")) in areas]
    rows = [group for group in rows if int(getattr(args, "min_rows", 0)) <= len(group.get("rows") or []) <= int(getattr(args, "max_rows", 10**9))]
    return rows[: int(getattr(args, "limit", 0) or len(rows))]



def catalog_prompt_is_valid(payload: dict[str, Any]) -> bool:
    required = {"prompt_id", "group_id", "collection", "rows", "prompt", "response_schema"}
    if not required.issubset(payload) or payload.get("response_schema") != RESPONSE_SCHEMA:
        return False
    collection = payload.get("collection") or {}
    rows = payload.get("rows") or []
    if collection.get("kind") != "cards" or not 20 <= len(rows) <= 200:
        return False
    if not {"title", "price", "rating"}.issubset(collection.get("columns") or []):
        return False
    if len({str(row.get("key")) for row in rows}) != len(rows):
        return False
    try:
        body = json.loads(str(payload.get("prompt") or ""))
    except json.JSONDecodeError:
        return False
    prompt_keys = [str(row.get("key")) for row in body.get("rows") or []]
    expected_keys = [str(row.get("key")) for row in rows]
    return (body.get("goal_requirements") == CATALOG_V2_GOAL_REQUIREMENTS
            and body.get("response_schema") == RESPONSE_SCHEMA and prompt_keys == expected_keys)


def validate_catalog_prompts(prompts: list[dict[str, Any]]) -> dict[str, int]:
    invalid = [str(item.get("prompt_id")) for item in prompts if not catalog_prompt_is_valid(item)]
    if invalid:
        raise ValueError(f"invalid catalog prompts: {', '.join(invalid[:8])}")
    row_counts = [len(item.get("rows") or []) for item in prompts]
    return {"collections": len(prompts), "rows": sum(row_counts), "max_rows": max(row_counts, default=0)}

def command_prompts(args: argparse.Namespace) -> int:
    groups = prompt_groups_for_args(read_jsonl(Path(args.collections)), args)
    prompts = [prompt_payload(group, catalog_v2=bool(args.catalog_v2)) for group in groups]
    if args.catalog_v2:
        validation = validate_catalog_prompts(prompts)
        print(json.dumps({"catalog_validation": validation}, indent=2))
    write_jsonl(Path(args.out), prompts)
    Path(args.schema).parent.mkdir(parents=True, exist_ok=True)
    Path(args.schema).write_text(json.dumps(RESPONSE_SCHEMA, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"out": args.out, "schema": args.schema, "prompts": len(prompts), "groups": len(groups)}, indent=2))
    return 0


def validate_label(item: dict[str, Any]) -> None:
    allowed = {"row_key", "include", "abstain", "reason_code", "confidence"}
    include = item.get("include")
    valid_types = (isinstance(item.get("abstain"), bool) and (include is None or isinstance(include, bool))
                   and isinstance(item.get("row_key"), str) and isinstance(item.get("reason_code"), str))
    confidence = item.get("confidence")
    if "confidence" in item and (isinstance(confidence, bool) or not isinstance(confidence, (int, float))):
        valid_types = False
    if set(item) - allowed or not {"row_key", "include", "abstain", "reason_code"}.issubset(item) or not valid_types:
        raise ValueError("row label has invalid keys or values")
    if item["reason_code"] not in REASON_CODES:
        raise ValueError(f"reason_code must be one of the fixed ontology: {item['reason_code']}")
    if item["abstain"] and item["include"] is not None:
        raise ValueError("abstaining row labels must have include null")
    if not item["abstain"] and item["include"] is None:
        raise ValueError("non-abstaining row labels must have include true or false")


def validate_goal(item: dict[str, Any], index: int) -> None:
    if not isinstance(item, dict) or set(item) != {"goal_id", "goal", "row_labels"}:
        raise ValueError("each goal must contain only goal_id, goal and row_labels")
    if not isinstance(item["goal_id"], str) or not item["goal_id"].strip():
        raise ValueError("goal_id must be a non-empty string")
    if not isinstance(item["goal"], str) or len(item["goal"].strip()) < 12:
        raise ValueError("goal must be a realistic non-empty request")
    if not isinstance(item["row_labels"], list):
        raise ValueError("goal row_labels must be an array")
    if item["goal_id"] != f"g{index}":
        raise ValueError("goal_id values must be stable g1, g2, ... in response order")
    for label in item["row_labels"]:
        if not isinstance(label, dict):
            raise ValueError("row label must be an object")
        validate_label(label)


def parse_response_text(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"response is not strict JSON: {exc}") from exc
    if not isinstance(value, dict) or set(value) != {"goals"} or not isinstance(value.get("goals"), list):
        raise ValueError("response must be one object containing only goals")
    if not 2 <= len(value["goals"]) <= 3:
        raise ValueError("response must propose 2 or 3 goals")
    for index, item in enumerate(value["goals"], 1):
        validate_goal(item, index)
    return value


def labels_by_key(goal_response: dict[str, Any], prompt: dict[str, Any]) -> dict[str, dict[str, Any]]:
    valid_keys = {str(row.get("key")) for row in prompt.get("rows") or []}
    labels = {}
    for item in goal_response["row_labels"]:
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


def record_from_label(prompt: dict[str, Any], row: dict[str, Any], label: dict[str, Any],
                      goal: dict[str, Any], goal_index: int) -> dict[str, Any]:
    rec = {"source": "llm", "family": prompt["family"], "task": prompt["task"], "goal": goal["goal"],
           "subgoal": prompt.get("subgoal", ""), "output_schema": None, "collection": prompt["collection"],
           "coverage": dict(prompt.get("coverage") or {}), "row": row, "group_id": f"{prompt['group_id']}:{goal_index}",
           "site": prompt.get("site"), "area": prompt.get("area"), "url": prompt.get("url"),
           "label": {"include": label["include"], "abstain": label["abstain"], "reason_code": str(label["reason_code"])}}
    rec["id"] = stable_id("llm", prompt["prompt_id"], goal_index, row.get("key"))
    validate_record(rec)
    return rec


def records_from_response(prompt: dict[str, Any], response: dict[str, Any]) -> list[dict[str, Any]]:
    records = []
    for goal_index, goal in enumerate(response["goals"], 1):
        labels = labels_by_key(goal, prompt)
        for row in prompt["rows"]:
            records.append(record_from_label(prompt, row, labels[str(row.get("key"))], goal, goal_index))
    return records


def parse_responses(prompts_path: Path, responses_path: Path) -> list[dict[str, Any]]:
    prompts = {row["prompt_id"]: row for row in read_jsonl(prompts_path)}
    records = []
    for line in read_jsonl(responses_path):
        prompt = prompts.get(str(line.get("prompt_id")))
        if prompt is None:
            raise ValueError(f"unknown prompt_id {line.get('prompt_id')}")
        payload = line.get("response")
        response = parse_response_text(payload if isinstance(payload, str) else json.dumps(payload))
        records.extend(records_from_response(prompt, response))
    return records


def command_parse(args: argparse.Namespace) -> int:
    records = parse_responses(Path(args.prompts), Path(args.responses))
    split = load_split(Path(args.split))
    for record in records:
        check_record_leakage(record, split)
    write_jsonl(Path(args.out), records)
    print(json.dumps({"out": args.out, "records": len(records)}, indent=2))
    return 0


def token_overlap_include(row: dict[str, Any], needle: str) -> bool:
    text = " ".join(cell_text(value) for value in (row.get("fields") or {}).values()).casefold()
    return needle.casefold() in text


def fake_goal(prompt: dict[str, Any], goal_id: str, goal: str, needle: str, invert: bool = False) -> dict[str, Any]:
    labels = []
    for row in prompt["rows"]:
        include = token_overlap_include(row, needle)
        include = not include if invert else include
        labels.append({"row_key": str(row.get("key")), "include": include, "abstain": False,
                       "reason_code": "constraint_satisfied" if include else "constraint_not_met"})
    return {"goal_id": goal_id, "goal": goal, "row_labels": labels}


def fake_response(prompt: dict[str, Any]) -> dict[str, Any]:
    first = prompt["rows"][0] if prompt.get("rows") else {"fields": {}}
    column = next(iter(first.get("fields") or {"field": {}}), "field")
    needle = cell_text((first.get("fields") or {}).get(column, "")).split(" ", 1)[0] or "the"
    goals = [
        fake_goal(prompt, "g1", f"Select rows whose {column} mentions {needle}.", needle),
        fake_goal(prompt, "g2", f"Select rows that do not mention {needle} in {column}.", needle, invert=True),
    ]
    return {"prompt_id": prompt["prompt_id"], "response": {"goals": goals}}


def command_fake(args: argparse.Namespace) -> int:
    rows = [fake_response(prompt) for prompt in read_jsonl(Path(args.prompts))]
    write_jsonl(Path(args.out), rows)
    print(json.dumps({"out": args.out, "responses": len(rows), "note": "fake dry-run responder; no API called"}, indent=2))
    return 0


def command_validate_response(_args: argparse.Namespace) -> int:
    try:
        response = parse_response_text(sys.stdin.read())
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(response, sort_keys=True, ensure_ascii=False))
    return 0


def approximate_tokens(text: str) -> int:
    return max(1, len(re.findall(r"\w+|[^\w\s]", text)))


def command_estimate(args: argparse.Namespace) -> int:
    prompts = read_jsonl(Path(args.prompts))
    input_tokens = sum(approximate_tokens(str(row.get("prompt") or "")) for row in prompts)
    row_count = sum(len(row.get("rows") or []) for row in prompts)
    output_two = row_count * 2 * 23 + len(prompts) * 240
    output_three = row_count * 3 * 23 + len(prompts) * 240
    print(json.dumps({"prompts": len(prompts), "approx_input_tokens": input_tokens,
                      "approx_output_tokens": output_two, "approx_output_tokens_max": output_three,
                      "approx_total_tokens": input_tokens + output_two,
                      "approx_total_tokens_max": input_tokens + output_three}, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    extract = sub.add_parser("extract")
    extract.add_argument("--fence", default=str(FENCE_PATH))
    extract.add_argument("--workers", type=int, default=6)
    extract.add_argument("--target-limit", type=int, default=1000)
    extract.add_argument("--target-offset", type=int, default=0)
    extract.add_argument("--row-cap", type=int, default=60)
    extract.add_argument("--static-timeout", type=float, default=5.0)
    extract.add_argument("--population-time-budget", type=float, default=1.0)
    extract.add_argument("--areas", default="")
    extract.add_argument("--catalog-v2", action="store_true")
    extract.add_argument("--static-catalog", action="store_true")
    extract.add_argument("--append", action="store_true")
    extract.add_argument("--skip-log", default="")
    extract.add_argument("--out", default=str(COLLECTIONS_PATH))
    extract.add_argument("--stats", default=str(EXTRACT_STATS_PATH))
    extract.set_defaults(func=command_extract)
    prompts = sub.add_parser("prompts")
    prompts.add_argument("--collections", default=str(COLLECTIONS_PATH))
    prompts.add_argument("--out", default=str(PROMPTS_PATH))
    prompts.add_argument("--schema", default=str(SCHEMA_PATH))
    prompts.add_argument("--catalog-v2", action="store_true")
    prompts.add_argument("--areas", default="")
    prompts.add_argument("--min-rows", type=int, default=0)
    prompts.add_argument("--max-rows", type=int, default=10**9)
    prompts.add_argument("--limit", type=int, default=0)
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
    validate = sub.add_parser("validate-response")
    validate.set_defaults(func=command_validate_response)
    estimate = sub.add_parser("estimate")
    estimate.add_argument("--prompts", default=str(PROMPTS_PATH))
    estimate.set_defaults(func=command_estimate)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
