"""Collection-level canonical answer forms and compact response shaping."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from grounder.records import Collection
from grounder_tool.query.base import ColumnInfo, TValue
from grounder_tool.query.schema import column_specs, row_contexts
from grounder_tool.query.values import analyze_columns, typed_value
from grounder_tool.server.answer_cues import _DIMENSION_WORDS, _norm_text, _tokens, detect_format_cues
from grounder_tool.server.answer_units import (
    _decimal, _extract_dimension, _extract_quantities, _format_decimal, _number, _quantity_forms,
)

MAX_EVIDENCE_ROWS = 256
MAX_SURFACE_COLUMNS = 8
MAX_SURFACE_EXAMPLES = 2


def _typed_quantity(value: TValue, cues: dict[str, Any]) -> dict[str, Any] | None:
    number = _decimal(value.value)
    if number is None:
        return None
    return _quantity_forms(number, str(value.unit or ""), cues)


def _money_format(value: TValue) -> dict[str, Any] | None:
    number = _decimal(value.value)
    symbol = value.unit if value.unit in {"$", "€", "£", "¥", "₹", "₩", "₽"} else ""
    if number is None or not (value.currency or symbol):
        return None
    numeric = _format_decimal(number)
    formatted = f"{symbol}{numeric}" if symbol else f"{numeric} {value.currency}"
    forms: dict[str, Any] = {"numeric": _number(number), "formatted": formatted}
    if value.currency:
        forms["iso"] = f"{numeric} {value.currency}"
    out = {"value": _number(number), "forms": forms}
    if value.currency:
        out["currency"] = value.currency
    if symbol:
        out["currency_symbol"] = symbol
    return out


def _rating_values(value: TValue, info: ColumnInfo) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    scale = value.scale if value.scale not in (None, Decimal(0)) else info.scale
    raw = _decimal(value.value)
    if raw is None:
        return None, scale, None
    if value.style == "percent":
        percent = raw
        scaled = raw / Decimal(100) * scale if scale not in (None, Decimal(0)) else None
    else:
        source_scale = value.scale if value.scale not in (None, Decimal(0)) else scale
        scaled = raw / source_scale * scale if source_scale not in (None, Decimal(0)) and scale not in (None, Decimal(0)) else raw
        percent = scaled / scale * Decimal(100) if scale not in (None, Decimal(0)) else None
    return scaled, scale, percent


def _rating_format(value: TValue, info: ColumnInfo, cues: dict[str, Any]) -> dict[str, Any]:
    raw, scale, percent = _rating_values(value, info)
    forms: dict[str, Any] = {}
    if raw is not None:
        forms["raw"] = {"value": _number(raw), **({"scale": _number(scale)} if scale is not None else {})}
    if percent is not None:
        forms["percent"] = _number(percent)
    preference = str(cues.get("rating") or "")
    preferred = forms.get("percent" if preference == "percent" else "raw") if preference else None
    out = {"forms": forms}
    if preferred is not None:
        out["preferred"] = preferred
    return out


def _typed_json(value: TValue) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": value.kind}
    if value.value is not None:
        raw = value.value.isoformat() if hasattr(value.value, "isoformat") else value.value
        out["value"] = _number(raw) if isinstance(raw, Decimal) else raw
    for key in ("unit", "currency", "style"):
        if getattr(value, key, ""):
            out[key] = getattr(value, key)
    if value.scale is not None:
        out["scale"] = _number(value.scale)
    return out


def _shortened_prefix(exact: str) -> str:
    match = re.match(r"^([A-Za-z][^\n]*?)(\s+\d[\w.\s/*×x\"-]*)$", exact)
    prefix = match.group(1).strip() if match else ""
    if not prefix or prefix == exact or prefix.endswith(("x", "×", "*", "/", "-")):
        return ""
    return prefix


def _source_format(exact: str) -> dict[str, Any]:
    prefix = _shortened_prefix(exact)
    punctuation = bool(re.search(r"[^\w\s]", exact))
    out: dict[str, Any] = {}
    if prefix:
        out["shortened_form"] = prefix
        out["drops_characters"] = True
    elif punctuation:
        out["drops_characters"] = bool(re.sub(r"[^\w\s]", "", exact) != exact)
    return out


def _date_format_output(value: TValue, cues: dict[str, Any]) -> dict[str, Any]:
    iso = value.value.isoformat() if hasattr(value.value, "isoformat") else str(value.value)
    forms = {"iso": iso}
    requested = str(cues.get("date_format") or "")
    if requested and requested != "iso" and hasattr(value.value, "strftime"):
        forms["requested"] = value.value.strftime(requested)
    preferred = forms.get("requested") or (iso if requested == "iso" else "")
    return {"forms": forms, **({"preferred": preferred} if preferred else {})}


def _cell_format(row_key: str, cell: Any, typed: TValue, info: ColumnInfo, cues: dict[str, Any]) -> dict[str, Any] | None:
    exact = str(cell.text or typed.text or ("" if typed.value is None else typed.value))
    out: dict[str, Any] = {"row_key": row_key, "exact": exact, "typed": _typed_json(typed)}
    if typed.kind == "rating":
        out["rating"] = _rating_format(typed, info, cues)
    elif typed.kind == "number":
        money = _money_format(typed)
        out["money" if money else "quantity"] = money or _typed_quantity(typed, cues)
    elif typed.kind in {"date", "datetime"}:
        out["date"] = _date_format_output(typed, cues)
    elif typed.kind == "string" and exact:
        source = _source_format(exact)
        if source:
            out["source"] = source
        dimension = _extract_dimension(exact, cues)
        quantities = [] if dimension else _extract_quantities(exact, cues)
        if dimension:
            out["dimension"] = dimension
        if quantities:
            out["quantities"] = quantities
    if len(out) == 3 and typed.kind != "string":
        return None
    structured_dimension = isinstance(out.get("dimension"), dict) and bool(out["dimension"].get("preferred"))
    if structured_dimension:
        out["preferred"] = out["dimension"]["preferred"]
    elif isinstance(out.get("rating"), dict) and "preferred" in out["rating"]:
        out["preferred"] = out["rating"]["preferred"]
    elif isinstance(out.get("quantity"), dict) and out["quantity"].get("preferred"):
        out["preferred"] = out["quantity"]["preferred"]
    elif isinstance(out.get("date"), dict) and out["date"].get("preferred"):
        out["preferred"] = out["date"]["preferred"]
    if cues.get("exact_strings") and typed.kind == "string" and not structured_dimension:
        out["preferred"] = exact
    return out


def _field_match(column: str, label: str, cues: dict[str, Any]) -> dict[str, Any]:
    wanted = {_norm_text(column), _norm_text(label)}
    for name, cue in (cues.get("fields") or {}).items():
        normalized = _norm_text(name)
        if normalized and (normalized in wanted or any(normalized in text or text in normalized for text in wanted)):
            return dict(cue)
    return {}


def _relevance(kind: str, column: str, label: str, entries: list[dict[str, Any]], cues: dict[str, Any], goal: str) -> int:
    words = _tokens(f"{column} {label}")
    goal_words = set(_tokens(goal))
    for name in cues.get("fields") or {}:
        goal_words.update(_tokens(name))
    dimension_overlap = bool(words & _DIMENSION_WORDS and goal_words & _DIMENSION_WORDS)
    overlap = bool(words & goal_words or any(word in goal_words for word in words) or dimension_overlap)
    exactish = bool(words & {"title", "name", "author", "reviewer", "option", "color", "size", "variant", "sku"})
    has_dimension = any("dimension" in entry for entry in entries)
    typed_interest = (
        (kind == "rating" and (overlap or bool(cues.get("rating"))))
        or (kind in {"date", "datetime"} and (overlap or bool(cues.get("date_format"))))
        or (has_dimension and (overlap or bool(cues.get("unit") or cues.get("unit_required"))))
    )
    unit_cue = bool(cues.get("unit") or cues.get("unit_required"))
    numeric_interest = kind == "number" and (overlap or unit_cue) and any(
        entry.get("quantity", {}).get("unit") or entry.get("money") for entry in entries
    )
    return int(overlap) * 4 + int(exactish) * 2 + int(typed_interest) * 2 + int(numeric_interest)


def _preferred_column_form(entries: list[dict[str, Any]], cues: dict[str, Any]) -> str:
    if any(isinstance(entry.get("dimension"), dict) and entry["dimension"].get("preferred") for entry in entries):
        return "dimension.preferred"
    if cues.get("exact_strings") and any((entry.get("typed") or {}).get("kind") == "string" for entry in entries):
        return "exact"
    if any(isinstance(entry.get("quantity"), dict) and entry["quantity"].get("preferred") for entry in entries):
        return "quantity.preferred"
    if cues.get("rating") and any(isinstance(entry.get("rating"), dict) and "preferred" in entry["rating"] for entry in entries):
        return f"rating.{cues['rating']}"
    if cues.get("date_format") and any(isinstance(entry.get("date"), dict) and "preferred" in entry["date"] for entry in entries):
        return "date.preferred"
    return ""


def _column_cues(info: ColumnInfo, cues: dict[str, Any]) -> dict[str, Any]:
    merged = dict(cues)
    field = _field_match(info.id, info.label, cues)
    if field.get("unit"):
        merged["unit"] = field["unit"]
    return merged


def _column_entries(contexts: list[Any], info: ColumnInfo, cues: dict[str, Any]) -> list[dict[str, Any]]:
    entries = []
    column_cues = _column_cues(info, cues)
    for ctx in contexts:
        cell = ctx.cells.get(info.id)
        if cell is None:
            continue
        formatted = _cell_format(ctx.row.key, cell, typed_value(ctx, info), info, column_cues)
        if formatted is not None:
            entries.append(formatted)
    return entries


def analyze_collection(
    collection: Collection,
    goal: str = "",
    output_schema: dict[str, Any] | None = None,
    *,
    row_keys: set[str] | None = None,
    column_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Produce canonical answer forms for relevant typed cells in a collection."""
    cues = detect_format_cues(goal, output_schema)
    specs = column_specs(collection)
    if column_ids is not None:
        wanted = {str(item) for item in column_ids}
        specs = [spec for spec in specs if spec["id"] in wanted or spec["label"] in wanted]
    contexts = row_contexts(collection)
    if row_keys is not None:
        contexts = [ctx for ctx in contexts if ctx.row.key in row_keys]
    contexts = contexts[:MAX_EVIDENCE_ROWS]
    infos = analyze_columns(contexts, specs)
    columns: dict[str, Any] = {}
    for info in infos.values():
        entries = _column_entries(contexts, info, cues)
        if not entries:
            continue
        field_cue = _field_match(info.id, info.label, cues)
        relevance = _relevance(info.kind, info.id, info.label, entries, cues, goal)
        if relevance <= 0:
            continue
        preferred_form = _preferred_column_form(entries, cues)
        columns[info.id] = {
            "id": info.id, "label": info.label, "kind": info.kind, "relevance": relevance,
            **({"preferred_form": preferred_form} if preferred_form else {}),
            **({"exact_source": True} if any((entry.get("typed") or {}).get("kind") == "string" for entry in entries) else {}),
            **({"field_cue": field_cue} if field_cue else {}), "entries": entries,
        }
    return {"cues": cues, "columns": columns}


def compact_answer_format(analysis: dict[str, Any], *, max_columns: int = MAX_SURFACE_COLUMNS,
                          max_examples: int = MAX_SURFACE_EXAMPLES) -> dict[str, Any]:
    """Bound the assistant payload without changing raw rows or dropping the exact forms in the chosen examples."""
    columns = sorted((analysis.get("columns") or {}).values(), key=lambda item: (-int(item.get("relevance", 0)), item["label"]))
    chosen = {}
    for column in columns[:max_columns]:
        compact = {key: value for key, value in column.items() if key not in {"entries", "relevance"}}
        examples = []
        for entry in column.get("entries", [])[:max_examples]:
            # The model needs the exact answer form and which row it came from; the typed wrapper restates
            # exact verbatim for string cells, and source provenance is noise at this size.
            slim = {key: value for key, value in entry.items() if key != "source"}
            typed = slim.get("typed")
            if isinstance(typed, dict) and typed.get("kind") == "string" and typed.get("value") == slim.get("exact"):
                slim.pop("typed", None)
            examples.append(slim)
        compact["examples"] = examples
        if len(column.get("entries", [])) > max_examples:
            compact["example_count"] = len(column["entries"])
        chosen[column.get("id") or column.get("label") or len(chosen)] = compact
    cues = dict(analysis.get("cues") or {})
    cues.pop("fields", None)
    return {"cues": {key: value for key, value in cues.items() if value not in ("", False, {}, None)}, "columns": chosen}


def result_row_keys(data: dict[str, Any]) -> set[str] | None:
    keys = data.get("row_keys")
    if not isinstance(keys, list):
        return None
    out: set[str] = set()
    for item in keys:
        if isinstance(item, list):
            out.update(str(part) for part in item)
        else:
            out.add(str(item))
    return out
