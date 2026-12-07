"""Generic goal/schema cue detection for answer formatting."""

from __future__ import annotations

import re
from typing import Any, Iterable

from grounder_tool.server.answer_units import _ANY_UNIT_RE, _EXPLICIT_UNIT_RE, _NAME_UNIT_RE, _canonical_unit

_DIMENSION_WORDS = {"size", "sizes", "dimension", "dimensions", "width", "height", "length", "depth", "weight"}
_NUMERIC_DATE_RE = re.compile(r"\b(?:[Dd]{2}/[Mm]{2}/[Yy]{4}|[Mm]{2}/[Dd]{2}/[Yy]{4}|[Yy]{4}/[Mm]{2}/[Dd]{2})\b")
_STOP_WORDS = {
    "the", "a", "an", "of", "for", "and", "or", "to", "in", "on", "with", "what", "is", "are", "get", "return",
    "list", "object", "objects", "keys", "key", "item", "items", "current", "page", "product", "task",
}


def _norm_text(value: Any) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).split())


def _tokens(value: Any) -> set[str]:
    return {token for token in _norm_text(value).split() if token and token not in _STOP_WORDS}


def _answer_value_schema(schema: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(schema, dict):
        return {}
    properties = schema.get("properties")
    if isinstance(properties, dict) and isinstance(properties.get("retrieved_data"), dict):
        return properties["retrieved_data"]
    return schema


def _schema_leaves(schema: dict[str, Any], name: str = "") -> Iterable[tuple[str, dict[str, Any]]]:
    if not isinstance(schema, dict):
        return
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for key, child in properties.items():
            if isinstance(child, dict):
                yield from _schema_leaves(child, str(key))
        return
    items = schema.get("items")
    if isinstance(items, dict):
        yield from _schema_leaves(items, name)
        return
    yield name, schema


def _schema_type(schema: dict[str, Any]) -> str:
    raw = schema.get("type")
    if isinstance(raw, list):
        values = [str(item) for item in raw if item != "null"]
        return values[0] if values else ""
    return str(raw or "")


def _unit_from_text(text: str) -> str:
    text = _NUMERIC_DATE_RE.sub(" ", text)
    explicit = _EXPLICIT_UNIT_RE.search(text)
    if explicit:
        return _canonical_unit(explicit.group(1))
    units = {_canonical_unit(match.group(1)) for match in _ANY_UNIT_RE.finditer(text)}
    units.update(_canonical_unit(match.group(1)) for match in _NAME_UNIT_RE.finditer(text))
    units.discard("")
    return next(iter(units)) if len(units) == 1 else ""


def _unit_from_name(name: str) -> str:
    units = {_canonical_unit(part) for part in re.split(r"[^a-zA-Z]+", name)}
    units.discard("")
    return next(iter(units)) if len(units) == 1 else ""


def _date_format(text: str, schema: dict[str, Any]) -> str:
    if re.search(r"\b[Dd]{2}/[Mm]{2}/[Yy]{4}\b", text):
        return "%d/%m/%Y"
    if re.search(r"\b[Mm]{2}/[Dd]{2}/[Yy]{4}\b", text):
        return "%m/%d/%Y"
    if re.search(r"\b[Yy]{4}/[Mm]{2}/[Dd]{2}\b", text):
        return "%Y/%m/%d"
    if re.search(r"\byyyy-mm-dd\b|\biso(?:\s+date)?\b", text, re.I) or schema.get("format") in {"date", "date-time"}:
        return "iso"
    return ""


def _embedded_simple_string_cue(goal: str) -> bool:
    """Infer exact-string output from the standard embedded response instructions without using task identity."""
    if "return a list of objects only if explicitly requested" not in goal.casefold():
        return False
    match = re.search(r"task\s+objective:\*\*\s*`([^`]+)`", goal, re.I)
    objective = match.group(1) if match else goal
    return not re.search(r"\b(?:list\s+of\s+)?objects?\b|\bkeys?\b", objective, re.I)


def detect_format_cues(goal: str = "", output_schema: dict[str, Any] | None = None) -> dict[str, Any]:
    """Infer generic output-form cues from goal text plus answer property names/types/descriptions."""
    value_schema = _answer_value_schema(output_schema)
    fields: dict[str, dict[str, Any]] = {}
    exact_schema = False
    date_format = ""
    for name, leaf in _schema_leaves(value_schema):
        description = str(leaf.get("description") or leaf.get("title") or "")
        text = f"{name} {description}"
        unit = _unit_from_name(name) or _unit_from_text(text)
        kind = _schema_type(leaf)
        if name:
            fields[name] = {key: value for key, value in {"unit": unit, "type": kind}.items() if value}
        dimensionish = bool(_tokens(name) & _DIMENSION_WORDS)
        exact_schema = exact_schema or (kind == "string" and not unit and not dimensionish)
        date_format = date_format or _date_format(text, leaf)
    goal_unit = _unit_from_text(goal)
    field_units = {str(cue.get("unit")) for cue in fields.values() if cue.get("unit")}
    explicit_unit = goal_unit or (next(iter(field_units)) if len(field_units) == 1 else "")
    combined = f"{goal} {jsonish_schema_text(value_schema)}"
    percent = bool(re.search(r"\bpercent(?:age)?\b|%|\bout\s+of\s+100\b", combined, re.I))
    scaled = bool(re.search(r"\bout\s+of\s+(?!100\b)\d+(?:\.\d+)?\b|\bstars?\b|\braw\s+(?:rating|scale)\b", combined, re.I))
    words = _tokens(combined)
    return {
        "unit": explicit_unit,
        "unit_required": bool(words & _DIMENSION_WORDS),
        "rating": "" if percent == scaled else ("percent" if percent else "scaled"),
        "exact_strings": (
            bool(re.search(r"\b(?:exact|verbatim|full|as\s+shown|source\s+string)\b", combined, re.I))
            or exact_schema or _embedded_simple_string_cue(goal)
        ),
        "date_format": date_format or _date_format(goal, {}),
        "fields": fields,
    }


def jsonish_schema_text(schema: dict[str, Any]) -> str:
    parts = []
    for name, leaf in _schema_leaves(schema):
        parts.extend([name, str(leaf.get("description") or ""), str(leaf.get("title") or "")])
    return " ".join(parts)
