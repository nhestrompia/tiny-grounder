"""Canonical bounded text renderer shared by binder training data and model inference."""

from __future__ import annotations

import json
import re
from typing import Any

MAX_FIELD_CHARS = 256
MAX_FIELDS = 24
MAX_RENDER_CHARS = 2048
MAX_COVERAGE_CHARS = 160
MAX_GOAL_CHARS = 384
MAX_SUBGOAL_CHARS = 192
MAX_SCHEMA_CHARS = 192
MAX_COLLECTION_CHARS = 256


def display_value(value: Any) -> str:
    if isinstance(value, dict):
        for key in ("raw", "text", "value", "percent"):
            if value.get(key) not in (None, ""):
                return str(value[key])
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    return "" if value is None else str(value)


def number_value(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip().replace(",", "")
    match = re.fullmatch(r"[$€£]?(-?\d+(?:\.\d+)?)", text)
    return float(match.group(1)) if match else None


def typed_value_text(value: Any) -> tuple[str, list[str]]:
    if not isinstance(value, dict):
        return display_value(value), []
    scalar = next((value.get(key) for key in ("value", "percent", "raw", "text") if value.get(key) not in (None, "")), None)
    if scalar is None:
        return json.dumps(value, sort_keys=True, ensure_ascii=False), []
    extras = []
    currency = value.get("currency") or value.get("currency_symbol")
    if currency:
        extras.append(f"currency={currency}")
    if value.get("scale") not in (None, ""):
        extras.append(f"scale={value['scale']}")
    if value.get("percent") not in (None, "") and value.get("percent") != scalar:
        extras.append(f"percent={value['percent']}")
    return display_value(scalar), extras


def with_metadata(text: str, extras: list[str]) -> str:
    return f"{text} ({', '.join(extras)})" if extras else text


def render_value(value: Any) -> str:
    if isinstance(value, dict):
        pieces = []
        text_value = str(value.get("text") or "")
        if text_value:
            pieces.append(text_value)
        base, extras = typed_value_text(value.get("value"))
        if base:
            same_number = number_value(base) is not None and number_value(base) == number_value(text_value)
            if text_value and (base == text_value or same_number):
                pieces[0] = with_metadata(text_value, extras)
            else:
                pieces.append(with_metadata(base, extras))
        if value.get("unit") not in (None, ""):
            pieces.append(f"unit={value['unit']}")
        if value.get("state"):
            pieces.append("state=" + json.dumps(value["state"], sort_keys=True, ensure_ascii=False))
        text = "; ".join(pieces) if pieces else display_value(value)
    else:
        text = display_value(value)
    return re.sub(r"\s+", " ", text).strip()[:MAX_FIELD_CHARS]


def clipped(text: Any, max_chars: int) -> str:
    compact = re.sub(r"\s+", " ", str(text or "")).strip()
    return compact if len(compact) <= max_chars else compact[:max_chars - 3].rstrip() + "..."


def compact_schema_type(schema: Any, depth: int = 0) -> str:
    if not isinstance(schema, dict) or depth > 2:
        return "value"
    kind = str(schema.get("type") or ("object" if schema.get("properties") else "value"))
    if kind == "array":
        return f"array<{compact_schema_type(schema.get('items') or {}, depth + 1)}>"
    if kind == "object" and isinstance(schema.get("properties"), dict):
        props = schema["properties"]
        names = sorted(str(name) for name in props)[:10]
        inner = ",".join(f"{name}:{compact_schema_type(props[name], depth + 1)}" for name in names)
        suffix = ",..." if len(props) > len(names) else ""
        return "object{" + inner + suffix + "}"
    return kind


def render_output_schema(schema: dict[str, Any] | None) -> str:
    return clipped(compact_schema_type(schema), MAX_SCHEMA_CHARS) if schema else ""


def render_coverage(coverage: dict[str, Any], *, max_chars: int = MAX_COVERAGE_CHARS) -> str:
    priority = ("complete", "seen", "total", "matched", "pages", "pages_seen", "pages_expected", "stop_reason",
                "state", "start_boundary", "end_boundary", "row_limit")
    pieces = []
    for key in priority:
        value = (coverage or {}).get(key)
        if isinstance(value, (str, int, float, bool)) or value is None:
            if key in (coverage or {}) and len(str(value)) <= 60:
                pieces.append(f"{key}={value}")
    return clipped("; ".join(pieces), max_chars)


def column_names(columns: list[Any]) -> list[str]:
    return [str(col.get("id") or col.get("label") or col) if isinstance(col, dict) else str(col) for col in columns]


def ordered_fields(record: dict[str, Any], names: list[str]) -> list[tuple[str, Any]]:
    fields_map = record.get("row", {}).get("fields") or {}
    ordered, seen = [], set()
    for column in names:
        if column in fields_map:
            ordered.append((column, fields_map[column]))
            seen.add(column)
    ordered.extend((column, value) for column, value in fields_map.items() if column not in seen)
    return ordered


def binder_family(goal: Any, collection: dict[str, Any] | None) -> str:
    """Infer the coarse decision family needed for validation-fit operating thresholds."""
    collection = collection or {}
    columns = " ".join(column_names(collection.get("columns") or [])).casefold()
    collection_text = f"{collection.get('label', '')} {collection.get('kind', '')}".casefold()
    text = f"{collection_text} {columns}"
    goal_text = str(goal or "").casefold()
    if "review" in collection_text or ("author" in columns and "content" in columns):
        return "reviews"
    if "items ordered" in text or "order" in text or ("product-name" in columns and "qty" in columns):
        return "order variants"
    if "rating" in goal_text and ("title" in columns or "search" in text or "cards" in text):
        return "rating"
    if "catalog" in text or "search" in text or "cards" in text or ("title" in columns and "price" in columns):
        return "catalog"
    return "other"


def row_segment_token_types(ids: list[int], sep_id: int | None) -> list[int]:
    """Mark the row payload as segment 1; context before it remains segment 0."""
    if sep_id is None:
        return [0] * len(ids)
    separators, active, out = 0, False, []
    for token_id in ids:
        out.append(1 if active else 0)
        if int(token_id) == int(sep_id):
            separators += 1
            active = separators >= 5
    return out


def render_input(record: dict[str, Any], *, max_chars: int = MAX_RENDER_CHARS) -> str:
    columns = record.get("collection", {}).get("columns") or []
    names = column_names(columns)
    schema = f"collection {record.get('collection', {}).get('label', '')} ({record.get('collection', {}).get('kind', '')}); columns: " + ", ".join(names)
    fields = [f"{column}: {render_value(value)}" for column, value in ordered_fields(record, names)[:MAX_FIELDS]]
    output_schema = render_output_schema(record.get("output_schema"))
    coverage = render_coverage(record.get("coverage") or {})
    parts = [f"goal: {clipped(record.get('goal', ''), MAX_GOAL_CHARS)}",
             f"subgoal: {clipped(record.get('subgoal', ''), MAX_SUBGOAL_CHARS)}", f"schema: {output_schema}",
             clipped(schema, MAX_COLLECTION_CHARS), f"coverage: {coverage}",
             f"row key: {record.get('row', {}).get('key', '')} | " + " | ".join(fields)]
    text = " [SEP] ".join(part for part in parts if part.strip())
    return text[:max_chars]
