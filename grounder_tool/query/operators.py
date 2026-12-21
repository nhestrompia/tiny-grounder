"""Filter predicates, text operators, and scalar derived-column operators."""

from __future__ import annotations


import re
from dataclasses import replace
from datetime import date, datetime
from typing import Any, Iterable

from grounder.records import Cell, Collection, Row

from .base import ColumnInfo, QueryError, RowCtx, TValue, TEXT_OPS, clean_text, compare_values
from .schema import cell_for_column, column_specs, resolve_column
from .values import canonical_key, coerce_literal, date_sort_key, parse_cell, require_orderable, typed_value

def _word_tokens(text: Any) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(text or "").casefold())


def _stem_token(token: str) -> str:
    """Small deterministic English suffix normalizer used only by the documented `mentions` operator."""
    if len(token) > 4 and token.endswith("ies"):
        token = token[:-3] + "y"
    for suffix in ("ing", "ed"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            token = token[: -len(suffix)]
            break
    for suffix in ("ance", "ence", "ant", "ent"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            token = token[: -len(suffix)]
            break
    if len(token) > 4 and re.search(r"(ss|ch|sh|x|z|o)es$", token):
        token = token[:-2]
    elif len(token) > 2 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        token = token[:-1]
    return token


MENTION_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "being", "by", "for", "from",
    "in", "is", "it", "of", "on", "or", "that", "the", "to", "was", "were", "with",
}


def _concept_tokens(text: Any) -> set[str]:
    return {_stem_token(token) for token in _word_tokens(text) if token not in MENTION_STOPWORDS}


def _noun_suffix(text: str) -> str:
    """Approximate the final noun phrase of a free-text product/display name.

    This is a generic linguistic heuristic, not a product dictionary: discard the leading token, drop trailing
    numeric/measurement/variant tokens, and retain at most the final two alphabetic tokens.
    """
    tokens = re.findall(r"[a-zA-Z]+(?:[-'][a-zA-Z]+)*|\d+(?:\.\d+)?", text)
    if not tokens:
        return ""
    units = {"cm", "mm", "in", "inch", "inches", "ft", "foot", "feet", "oz", "ml", "l", "pack", "size", "color", "style"}
    end = len(tokens)
    while end > 0:
        token = tokens[end - 1].casefold()
        if token in units or re.fullmatch(r"\d+(?:\.\d+)?", token) or any(ch.isdigit() for ch in token):
            end -= 1
        else:
            break
    body = tokens[1:end] if len(tokens) > 1 else tokens[:end]
    words = [token for token in body if re.fullmatch(r"[a-zA-Z]+(?:[-'][a-zA-Z]+)*", token)]
    if not words and len(tokens) > 1:
        words = [tokens[-1]]
    return " ".join(word.capitalize() for word in words[-2:])


def _derive_value(spec: dict[str, Any], row: Row, labels: dict[str, str]) -> str:
    op = spec["op"]
    if op == "concat":
        parts = []
        for column in spec["source_columns"]:
            cell = cell_for_column(row, column)
            text = clean_text(cell.text if cell else "")
            if text:
                parts.append(text)
        return spec["separator"].join(parts)
    cell = cell_for_column(row, spec["column"])
    parsed = parse_cell(cell, spec["column"], labels.get(spec["column"], spec["column"]))
    text = clean_text(cell.text if cell else "")
    if parsed.kind == "null" and not text:
        return ""
    if op == "digits":
        return re.sub(r"\D", "", text or str(parsed.value or ""))
    if op == "first_token":
        match = re.search(r"[A-Za-z0-9]+", text)
        return match.group(0) if match else ""
    if op == "last_token":
        matches = re.findall(r"[A-Za-z0-9]+", text)
        return matches[-1] if matches else ""
    if op == "noun_suffix":
        return _noun_suffix(text)
    if op == "lower":
        return text.casefold()
    if op == "date_trunc":
        if parsed.kind not in {"date", "datetime"}:
            return ""
        value = parsed.value.date() if isinstance(parsed.value, datetime) else parsed.value
        unit = spec["unit"]
        if unit == "year":
            return date(value.year, 1, 1).isoformat()
        if unit == "month":
            return date(value.year, value.month, 1).isoformat()
        if unit == "day":
            return value.isoformat()
    raise QueryError("invalid_query", f"unsupported derive operator {op!r}")


def _derive_parts(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise QueryError("invalid_query", f"derive entries must be objects: {raw!r}")
    op = str(raw.get("op") or "")
    name = str(raw.get("as") or raw.get("name") or "")
    if not name or not op:
        raise QueryError("invalid_query", "derive entries require 'as' and 'op'")
    unit = str(raw.get("unit") or "month").casefold()
    if op == "date_trunc" and unit not in {"year", "month", "day"}:
        raise QueryError("invalid_query", f"date_trunc unit must be year, month, or day, got {unit!r}")
    return {
        "name": name,
        "op": op,
        "column": str(raw.get("column") or ""),
        "columns": raw.get("columns") or [],
        "unit": unit,
        "separator": str(raw.get("separator") if raw.get("separator") is not None else " "),
    }


def _apply_one_derived(collection: Collection, raw: Any) -> Collection:
    spec = _derive_parts(raw)
    specs = column_specs(collection)
    existing = {s["id"] for s in specs}
    if spec["name"] in existing:
        raise QueryError("invalid_query", f"derived column {spec['name']!r} already exists")
    if spec["op"] == "concat":
        names = [spec["columns"]] if isinstance(spec["columns"], str) else list(spec["columns"])
        if not names:
            raise QueryError("invalid_query", "concat requires columns")
        source_columns = [resolve_column(str(name), specs) for name in names]
        column = ""
    else:
        if not spec["column"]:
            raise QueryError("invalid_query", f"{spec['op']} requires a source column")
        column = resolve_column(spec["column"], specs)
        source_columns = [column]
    labels = {s["id"]: s["label"] for s in specs}
    local = {**spec, "column": column, "source_columns": source_columns}
    rows = []
    for row in collection.rows:
        value = _derive_value(local, row, labels)
        rows.append(replace(row, cells=[*row.cells, Cell(spec["name"], value)]))
    label = " ".join(word.capitalize() for word in re.split(r"[-_]+", spec["name"]))
    return replace(collection, columns=[*collection.columns, {"id": spec["name"], "label": label}], rows=rows)


def apply_derived(collection: Collection, derive: Iterable[Any] | None) -> Collection:
    derived = collection
    for raw in derive or []:
        derived = _apply_one_derived(derived, raw)
    return derived


def _predicate_matches(value: TValue, literal: TValue, op: str, info: ColumnInfo) -> bool:
    if literal.kind == "null":
        if op == "eq":
            return value.kind == "null"
        if op == "ne":
            return value.kind != "null"
        return False
    if value.kind == "null":
        return False
    if op in TEXT_OPS:
        if info.kind not in {"string", "null"}:
            raise QueryError("type_mismatch", f"{op} is only valid for string columns, not {info.id!r}")
        target = str(value.value).casefold()
        needle = str(literal.value).casefold()
        if op == "contains":
            return needle in target
        if op == "not_contains":
            return needle not in target
        if op == "starts_with":
            return target.startswith(needle)
        if op == "ends_with":
            return target.endswith(needle)
        if op == "contains_all":
            wanted = set(_word_tokens(literal.value))
            present = set(_word_tokens(value.value))
            return bool(wanted) and wanted <= present
        wanted = _concept_tokens(literal.value)
        present = _concept_tokens(value.value)
        return bool(wanted) and wanted <= present
    left = canonical_key(value, info)
    right = canonical_key(literal, info)
    cmp_result = compare_values(left, right)
    return {
        "eq": cmp_result == 0,
        "ne": cmp_result != 0,
        "lt": cmp_result < 0,
        "le": cmp_result <= 0,
        "gt": cmp_result > 0,
        "ge": cmp_result >= 0,
    }.get(op, False)


def _date_period_matches(value: TValue, start: TValue, end: TValue, info: ColumnInfo) -> bool:
    if value.kind == "null" or start.kind == "null" or end.kind == "null":
        return False
    if info.kind not in {"date", "datetime"}:
        raise QueryError("type_mismatch", f"date_in_period requires a date column, not {info.id!r}")
    point = canonical_key(value, info)
    return canonical_key(start, info) <= point < canonical_key(end, info)

def coerce_filters(filters: list[dict[str, Any]], infos: dict[str, ColumnInfo]) -> list[tuple[dict[str, Any], list[TValue]]]:
    """Validate filter value shape and coerce literals to each column's inferred type."""
    coerced: list[tuple[dict[str, Any], list[TValue]]] = []
    for filt in filters:
        info = infos[filt["column"]]
        if filt["op"] not in TEXT_OPS and filt["value"] is not None:
            require_orderable(info)
        if filt["op"] in {"in", "between", "date_in_period"}:
            raw_values = filt["value"]
            if isinstance(raw_values, dict):
                raw_values = [raw_values.get("start"), raw_values.get("end")]
            if isinstance(raw_values, (str, bytes)) or not isinstance(raw_values, Iterable):
                raise QueryError("type_mismatch", f"{filt['op']} operator for {filt['column']!r} requires a list of values")
            raw_values = list(raw_values)
            if filt["op"] in {"between", "date_in_period"} and len(raw_values) != 2:
                shape = "[min, max] values" if filt["op"] == "between" else "[start, end) values"
                raise QueryError("invalid_query", f"{filt['op']} requires exactly {shape}")
            literals = [coerce_literal(info, value) for value in raw_values]
        else:
            literals = [coerce_literal(info, filt["value"])]
        coerced.append((filt, literals))
    return coerced


def row_matches(ctx: RowCtx, filters: list[tuple[dict[str, Any], list[TValue]]], infos: dict[str, ColumnInfo]) -> bool:
    """Return whether one row satisfies every coerced filter."""
    for filt, literals in filters:
        info = infos[filt["column"]]
        value = typed_value(ctx, info)
        if filt["op"] == "in":
            one = False
            if value.kind != "null":
                left = canonical_key(value, info)
                one = any(lit.kind != "null" and left == canonical_key(lit, info) for lit in literals)
                if any(lit.kind == "null" for lit in literals) and value.kind == "null":
                    one = True
            elif any(lit.kind == "null" for lit in literals):
                one = True
        elif filt["op"] == "date_in_period":
            one = _date_period_matches(value, literals[0], literals[1], info)
        elif filt["op"] == "between":
            if value.kind == "null" or any(lit.kind == "null" for lit in literals):
                one = False
            else:
                point = canonical_key(value, info)
                one = canonical_key(literals[0], info) <= point <= canonical_key(literals[1], info)
        else:
            one = _predicate_matches(value, literals[0], filt["op"], info)
        if not one:
            return False
    return True


def filter_rows(
    contexts: list[RowCtx],
    filters: list[tuple[dict[str, Any], list[TValue]]],
    infos: dict[str, ColumnInfo],
) -> list[RowCtx]:
    """Apply coerced filters while preserving source row order."""
    return [ctx for ctx in contexts if row_matches(ctx, filters, infos)]
