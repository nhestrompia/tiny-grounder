"""Structured no-dead-end error recovery helpers.

The server never invents a different semantic target to construct these payloads. ``corrected_call`` is
included only when the correction follows mechanically from the caller's own input (an alias, an extraneous
key, or a high-confidence unique spelling match); otherwise valid options and candidates carry the recovery.
"""

from __future__ import annotations

import difflib
import re
from copy import deepcopy
from typing import Any

from grounder_tool.server.actions import ACTION_KEYS
from grounder_tool.server.semantic import canonical_label

QUERY_OPERATORS = [
    "eq", "ne", "contains", "not_contains", "contains_all", "mentions",
    "lt", "le", "gt", "ge", "in", "between", "date_in_period",
]
QUERY_MEASURES = ["count_rows", "count_distinct", "count_nonnull", "sum", "min", "max", "avg", "collect", "collect_distinct"]


def _first_line(detail: Any) -> str:
    return " ".join(str(detail or "").splitlines()[0].split()) if str(detail or "").strip() else "the call is invalid"


def _names_from_collections(items: Any) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        names = [item.get("handle"), item.get("title"), item.get("name"), item.get("label"), item.get("id")]
        for name in names:
            if name:
                out.append((str(name), item))
    return out


def _closest(value: str, choices: list[str]) -> str | None:
    if not value or not choices:
        return None
    wanted = canonical_label(value)
    exactish = []
    for choice in choices:
        canonical = canonical_label(choice)
        if wanted and (wanted in canonical or canonical in wanted):
            exactish.append(choice)
    if len(exactish) == 1:
        return exactish[0]
    ranked = sorted(
        ((difflib.SequenceMatcher(None, wanted, canonical_label(choice)).ratio(), choice) for choice in choices),
        reverse=True,
    )
    if ranked and ranked[0][0] >= 0.72 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.08):
        return ranked[0][1]
    return None


def _copy_with(arguments: dict[str, Any], **updates: Any) -> dict[str, Any]:
    out = deepcopy(arguments)
    out.update(updates)
    return {key: value for key, value in out.items() if value is not None}


def _correct_collection_reference(error: dict[str, Any], arguments: dict[str, Any], valid: dict[str, Any]) -> dict[str, Any] | None:
    available = error.get("recovery", {}).get("available_collections") or error.get("recovery", {}).get("candidates")
    payload_items = available if isinstance(available, list) else []
    choices = []
    for name, _item in _names_from_collections(payload_items):
        if name not in choices:
            choices.append(name)
    requested = str(arguments.get("collection") or "")
    match = _closest(requested, choices)
    if not match or match == requested:
        return None
    return _copy_with(arguments, collection=match)


def _column_correction_choices(raw_columns: list[Any]) -> list[str]:
    choices = []
    for item in raw_columns:
        text = str(item)
        choices.append(text)
        if " (" in text and text.endswith(")"):
            choices.append(text.split(" (", 1)[0])
            choices.append(text.rsplit(" (", 1)[1][:-1])
    return list(dict.fromkeys(choices))


def _replace_column_reference(arguments: dict[str, Any], wanted: str, replacement: str) -> dict[str, Any]:
    args = deepcopy(arguments)
    for key in ("columns", "group_by"):
        if isinstance(args.get(key), list):
            args[key] = [replacement if item == wanted else item for item in args[key]]
    for item in args.get("where") or []:
        if isinstance(item, dict) and item.get("column") == wanted:
            item["column"] = replacement
    for item in args.get("sort") or []:
        if isinstance(item, dict) and item.get("column") == wanted:
            item["column"] = replacement
    return args


def _correct_column_reference(error: dict[str, Any], arguments: dict[str, Any], valid: dict[str, Any]) -> dict[str, Any] | None:
    recovery = dict(error.get("recovery") or {})
    raw_columns = recovery.get("available_columns") or []
    detail = str(error.get("detail") or "")
    missing = re.search(r"unknown column ['\"]([^'\"]+)", detail)
    wanted = missing.group(1) if missing else ""
    match = _closest(wanted, _column_correction_choices(raw_columns))
    valid["columns"] = raw_columns[:16]
    # Structured recovery has already checked the complete plan. Never replace
    # a failed validation with a guess that fixes only the first reference.
    if recovery.get("unknown_columns"):
        return None
    return _replace_column_reference(arguments, wanted, match) if match else None


def _correct_unexpected_query_key(error: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any] | None:
    detail = str(error.get("detail") or "")
    unexpected = re.search(r"unexpected key (where|measures)\[(\d+)\]\.([A-Za-z_][\w]*)", detail)
    if not unexpected:
        return None
    collection_key, index_text, key = unexpected.groups()
    args = deepcopy(arguments)
    entries = args.get(collection_key)
    index = int(index_text)
    if isinstance(entries, list) and index < len(entries) and isinstance(entries[index], dict):
        entries[index].pop(key, None)
        return args
    return None


def _projection_alternatives(arguments: dict[str, Any]) -> list[dict[str, Any]]:
    aggregate = deepcopy(arguments)
    aggregate["columns"] = None
    rows = deepcopy(arguments)
    rows["measures"] = None
    rows["group_by"] = None
    return [
        {"meaning": "aggregate only", "corrected_call": aggregate},
        {"meaning": "rows only", "corrected_call": rows},
    ]


def _correct_read_rows(error: dict[str, Any], arguments: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    recovery = dict(error.get("recovery") or {})
    code = error.get("code")
    detail = str(error.get("detail") or "")
    valid: dict[str, Any] = {}
    corrected = None
    available_collections = recovery.get("available_collections") or recovery.get("candidates")
    if available_collections:
        valid["collections"] = available_collections[:8]
    if code in {"unknown_collection", "ambiguous_collection"}:
        corrected = _correct_collection_reference(error, arguments, valid)
    if code in {"unknown_column", "ambiguous_column"}:
        corrected = _correct_column_reference(error, arguments, valid)
    if code == "invalid_argument":
        corrected = _correct_unexpected_query_key(error, arguments)
    if code == "invalid_query":
        valid["operators"] = QUERY_OPERATORS
        valid["measures"] = QUERY_MEASURES
        if "row projection columns cannot be combined" in detail:
            valid["alternatives"] = _projection_alternatives(arguments)
    if corrected is not None:
        corrected = {"tool": "read_rows", "arguments": corrected}
    return corrected, valid


def _correct_act(error: dict[str, Any], arguments: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    action = deepcopy((arguments or {}).get("action") or {})
    detail = str(error.get("detail") or "")
    valid: dict[str, Any] = {"operations": sorted(ACTION_KEYS)}
    corrected = None
    unexpected = re.search(r"unexpected key action\.([A-Za-z_][\w]*)", detail)
    if unexpected and action:
        action.pop(unexpected.group(1), None)
        corrected = {"tool": "act", "arguments": {"action": action}}
    missing = re.search(r"missing required field action\.([A-Za-z_][\w]*)", detail)
    examples = {
        "ref": "<ref from snapshot>",
        "text": "<text>",
        "checked": True,
        "values": ["<option>"],
        "chord": "ENTER",
        "path": ["<menu>", "<item>"],
    }
    if corrected is None and missing and action:
        key = missing.group(1)
        if key in examples:
            action[key] = examples[key]
            corrected = {"tool": "act", "arguments": {"action": action}, "note": "replace bracketed placeholders from the current snapshot"}
    return corrected, valid


def _correct_open(error: dict[str, Any], arguments: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    detail = str(error.get("detail") or "")
    valid: dict[str, Any] = {}
    corrected = None
    unexpected = re.search(r"unexpected view key view\.([A-Za-z_][\w]*)", detail)
    if unexpected:
        args = deepcopy(arguments)
        view = dict(args.get("view") or {})
        view.pop(unexpected.group(1), None)
        args["view"] = view
        corrected = {"tool": "open", "arguments": args}
    if "operator is unsupported" in detail:
        valid["operators"] = QUERY_OPERATORS
    if "sort.direction" in detail:
        valid["directions"] = ["asc", "desc"]
    if "destination must" in detail:
        valid["destination_examples"] = ["Orders", "Beauty & Personal Care > Skin Care", {"place": {"path": ["Beauty & Personal Care", "Skin Care"], "kind": "category"}}]
    return corrected, valid


def _compact_collection_choice(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    handle = str(item.get("handle") or item.get("id") or "")
    title = str(item.get("title") or item.get("name") or item.get("label") or "")
    if not handle and not title:
        return None
    rows = item.get("rows", item.get("row_count"))
    out = {"handle": handle[:40], "title": title[:80]}
    if isinstance(rows, int) and not isinstance(rows, bool):
        out["rows"] = rows
    return out


def _dedupe_compact_collections(items: Any, limit: int = 8) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen = set()
    for raw in items or []:
        item = _compact_collection_choice(raw)
        if item is None:
            continue
        key = (item.get("handle"), item.get("title"), item.get("rows"))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def _compact_collection_error(out: dict[str, Any]) -> None:
    """Unknown/ambiguous collection recovery needs one copyable inventory, not repeated schema blocks."""
    if out.get("code") not in {"unknown_collection", "ambiguous_collection"}:
        return
    recovery = dict(out.get("recovery") or {})
    valid_options = dict(out.get("valid_options") or {})
    source = (
        recovery.get("available_collections") or recovery.get("candidates") or valid_options.get("collections")
        or out.get("available_collections") or out.get("candidates") or []
    )
    compact = _dedupe_compact_collections(source)
    recovery.pop("available_collections", None)
    recovery.pop("candidates", None)
    recovery.pop("valid_options", None)
    for key in ("candidates", "available_collections"):
        out.pop(key, None)
    if compact:
        valid_options["collections"] = compact
    else:
        valid_options.pop("collections", None)
    # Keep one executable next step. A high-confidence correction is that step; otherwise refreshing
    # the visible snapshot is the only target-neutral call the server can honestly suggest.
    corrected = out.get("corrected_call")
    recovery.pop("corrected_call", None)
    if corrected is not None:
        out["corrected_call"] = corrected
        recovery.setdefault("corrected_call", corrected)
    elif "next_call" not in out:
        out["next_call"] = {"tool": "snapshot", "arguments": {}}
    if valid_options:
        out["valid_options"] = valid_options
    else:
        out.pop("valid_options", None)
    if recovery:
        out["recovery"] = recovery
    else:
        out.pop("recovery", None)

    def chars() -> int:
        import json
        return len(json.dumps(out, ensure_ascii=False, separators=(",", ":")))

    while compact and chars() > 1200:
        compact = compact[:-1]
        valid_options["collections"] = compact
        out["valid_options"] = valid_options
    if chars() > 1200:
        valid_options.pop("collections", None)
        if not valid_options:
            out.pop("valid_options", None)
    if chars() > 1200 and ("corrected_call" in out or "corrected_call" in (out.get("recovery") or {})):
        out.pop("corrected_call", None)
        if isinstance(out.get("recovery"), dict):
            out["recovery"].pop("corrected_call", None)
            if not out["recovery"]:
                out.pop("recovery", None)
        out.setdefault("next_call", {"tool": "snapshot", "arguments": {}})
    if chars() > 1200:
        for key in ("detail", "reason"):
            text = str(out.get(key) or "")
            if len(text) > 240:
                out[key] = text[:237] + "..."


def enrich_error_payload(error: dict[str, Any], *, tool: str = "", arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a copy of one error object with reason/corrected-call/valid-options fields."""
    out = deepcopy(error)
    recovery = dict(out.get("recovery") or {})
    out["reason"] = recovery.get("reason") or _first_line(out.get("detail"))
    valid: dict[str, Any] = {}
    corrected = recovery.get("corrected_call")
    if isinstance(recovery.get("valid_options"), dict):
        valid.update(recovery["valid_options"])
    elif recovery.get("valid_options") is not None:
        valid["values"] = recovery["valid_options"]
    args = dict(arguments or {})
    if tool == "read_rows" or tool == "query":
        specific, options = _correct_read_rows(out, args)
        corrected = corrected or specific
        valid.update(options)
    elif tool == "act":
        specific, options = _correct_act(out, args)
        corrected = corrected or specific
        valid.update(options)
    elif tool == "open":
        specific, options = _correct_open(out, args)
        corrected = corrected or specific
        valid.update(options)
    if corrected is not None:
        out["corrected_call"] = corrected
        recovery.setdefault("corrected_call", corrected)
    if valid:
        out["valid_options"] = valid
    for key in ("candidates", "alternatives", "available_collections", "available_columns", "field_errors"):
        if key in recovery and key not in out:
            out[key] = recovery[key]
    # valid_options historically serialized twice — once at the top level and again inside recovery —
    # doubling the cost of exactly the turns that already went wrong. The top level is the contract every
    # consumer reads; recovery keeps the entry only when it carries something different. corrected_call
    # stays in both locations: round5e/round6 consumers read different spots.
    if recovery.get("valid_options") == out.get("valid_options"):
        recovery.pop("valid_options", None)
    # Exact duplicates inside one payload never add information for the reader but cost cache mass on every
    # subsequent turn: the big list keys live at the top level, and fallback_call only earns its place when
    # it differs from corrected_call.
    for key in ("candidates", "alternatives", "available_collections", "available_columns", "field_errors"):
        if key in recovery and recovery[key] == out.get(key):
            recovery.pop(key, None)
    if recovery.get("fallback_call") == recovery.get("corrected_call"):
        recovery.pop("fallback_call", None)
    # valid_options often restates available_columns column-for-column; one structured copy is enough.
    valid_cols = valid.get("columns")
    if isinstance(valid_cols, list) and valid_cols and valid_cols == out.get("available_columns"):
        valid.pop("columns", None)
        if valid:
            out["valid_options"] = valid
        else:
            out.pop("valid_options", None)
    if recovery:
        out["recovery"] = recovery
    else:
        out.pop("recovery", None)
    _compact_collection_error(out)
    return out
