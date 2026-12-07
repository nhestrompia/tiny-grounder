"""Typed left and inner joins between collections in one page."""

from __future__ import annotations


from dataclasses import replace
from typing import Any, Iterable

from grounder.records import Cell, Collection, Page, Row

from .base import QueryError, clean_text, as_decimal
from .schema import cell_for_column, column_specs, resolve_column
from .values import date_sort_key, parse_cell, time_sort_key

def _join_key(cell: Cell | None, column: str, label: str) -> Any:
    parsed = parse_cell(cell, column, label)
    if parsed.kind == "null":
        return None
    if parsed.kind == "number":
        return ("number", as_decimal(parsed.value).normalize())
    if parsed.kind in {"date", "datetime"}:
        return ("date", date_sort_key(parsed))
    if parsed.kind == "time":
        return ("time", time_sort_key(parsed))
    if parsed.kind == "bool":
        return ("bool", bool(parsed.value))
    return ("text", clean_text(parsed.value).casefold())


def _join_parts(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise QueryError("invalid_query", f"join entries must be objects: {raw!r}")
    required = ("collection", "left", "right")
    missing = [key for key in required if not raw.get(key)]
    if missing:
        raise QueryError("invalid_query", f"join is missing required keys: {missing}")
    how = str(raw.get("how") or raw.get("type") or "left").casefold()
    if how not in {"left", "inner"}:
        raise QueryError("invalid_query", f"join type must be left or inner, got {how!r}")
    cardinality = str(raw.get("cardinality") or "many").casefold()
    if cardinality not in {"many", "first"}:
        raise QueryError("invalid_query", f"join cardinality must be many or first, got {cardinality!r}")
    columns = raw.get("columns")
    if isinstance(columns, str):
        columns = [columns]
    return {
        "collection": str(raw["collection"]),
        "left": str(raw["left"]),
        "right": str(raw["right"]),
        "columns": list(columns or []),
        "how": how,
        "cardinality": cardinality,
        "prefix": str(raw.get("prefix") or f"{raw['collection']}."),
    }


def _apply_one_join(page: Page, left_collection: Collection, raw_join: Any) -> Collection:
    spec = _join_parts(raw_join)
    right_collection = next((c for c in page.collections if c.id == spec["collection"]), None)
    if right_collection is None:
        available = [c.id for c in page.collections]
        raise QueryError("unknown_collection", f"unknown join collection {spec['collection']!r}; available: {available}")
    left_specs = column_specs(left_collection)
    right_specs = column_specs(right_collection)
    left_key = resolve_column(spec["left"], left_specs)
    right_key = resolve_column(spec["right"], right_specs)
    right_selected = spec["columns"] or [s["id"] for s in right_specs if s["id"] != right_key]
    right_columns = [resolve_column(str(name), right_specs) for name in right_selected]
    right_labels = {s["id"]: s["label"] for s in right_specs}
    output_names = [spec["prefix"] + name for name in right_columns]
    existing = {s["id"] for s in left_specs}
    duplicates = sorted(set(output_names) & existing)
    if duplicates:
        raise QueryError("invalid_query", f"join output columns already exist: {duplicates}; choose another prefix")

    def key_for(row: Row, collection: Collection, column: str, labels: dict[str, str]) -> Any:
        return _join_key(cell_for_column(row, column), column, labels.get(column, column))

    right_labels_map = {s["id"]: s["label"] for s in right_specs}
    left_labels_map = {s["id"]: s["label"] for s in left_specs}
    index: dict[Any, list[Row]] = {}
    for row in right_collection.rows:
        index.setdefault(key_for(row, right_collection, right_key, right_labels_map), []).append(row)

    rows: list[Row] = []
    for left_row in left_collection.rows:
        key = key_for(left_row, left_collection, left_key, left_labels_map)
        matches = list(index.get(key, [])) if key is not None else []
        if spec["cardinality"] == "first":
            matches = matches[:1]
        if not matches and spec["how"] == "inner":
            continue
        for match in matches or [None]:
            cells = list(left_row.cells)
            for source_name, output_name in zip(right_columns, output_names):
                source = cell_for_column(match, source_name) if match is not None else None
                if source is None:
                    cells.append(Cell(output_name))
                else:
                    cells.append(replace(source, column=output_name))
            if match is None:
                row_key, quality = left_row.key, left_row.key_quality
            elif len(matches) == 1:
                row_key, quality = f"{left_row.key}/{match.key}", "position"
            else:
                row_key, quality = f"{left_row.key}/{match.key}", "position"
            rows.append(replace(left_row, key=row_key, key_quality=quality, cells=cells))

    columns = list(left_collection.columns)
    labels = {s["id"]: s["label"] for s in right_specs}
    columns.extend({"id": out, "label": f"{labels[src]} ({spec['collection']})"} for src, out in zip(right_columns, output_names))
    return replace(left_collection, columns=columns, rows=rows)


def apply_joins(page: Page, collection: Collection, joins: Iterable[Any] | None) -> Collection:
    joined = collection
    for raw in joins or []:
        joined = _apply_one_join(page, joined, raw)
    return joined
