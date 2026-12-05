"""Execution of compositional typed binding programs over offline captures."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, datetime
from typing import Any, Sequence

from grounder.records import Page
from grounder_tool.query import QueryError, QueryResult, run_query_steps
from tools.binding.model import ExecutionOutcome, MONTH_NAMES, Program


def parse_date_value(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T.*", text):
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            return None
    formats = (
        "%Y-%m-%d", "%m/%d/%y", "%m/%d/%Y", "%b %d, %Y %I:%M:%S %p",
        "%B %d, %Y %I:%M:%S %p", "%b %d, %Y", "%B %d, %Y",
    )
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def _shape_value(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {"value", "scale"}:
        return value["value"]
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T.*", value):
        return value[:10]
    return value


def _shape_row(row: Sequence[Any]) -> list[Any]:
    return [_shape_value(value) for value in row]


def _scalar_rows(result: QueryResult) -> list[Any]:
    values = [row[0] if len(row) == 1 else _shape_row(row) for row in result.rows]
    values = [_shape_value(value) for value in values]
    if result.headers == ["id"]:
        return [int(str(value)) if str(value).isdigit() else value for value in values]
    return values


def _object_rows(result: QueryResult, keys: Sequence[str]) -> list[dict[str, Any]]:
    use_keys = list(keys) or result.headers
    return [dict(zip(use_keys, _shape_row(row))) for row in result.rows]


def shape_simple(result: QueryResult, shaper: str, output_keys: Sequence[str]) -> Any:
    """Arrange typed query output; this function performs no selection, joining, or aggregation."""
    if shaper == "values":
        return _scalar_rows(result)
    if shaper == "objects":
        return _object_rows(result, output_keys)
    if shaper == "first_column":
        return [_shape_value(row[0]) for row in result.rows if row]
    if shaper == "last_column":
        return [_shape_value(row[-1]) for row in result.rows if row]
    if shaper == "first":
        return _scalar_rows(result)[:1]
    if shaper == "measure":
        return [_shape_value(result.rows[0][0])] if result.rows and result.rows[0] else []
    if shaper == "measure_or_empty":
        value = _shape_value(result.rows[0][0]) if result.rows and result.rows[0] else None
        return [] if value is None else [value]
    if shaper == "measure_zero":
        value = _shape_value(result.rows[0][0]) if result.rows and result.rows[0] else None
        return [0 if value is None else value]
    if shaper == "measure_object":
        if not result.rows or not result.rows[0]:
            return []
        return [dict(zip(output_keys or result.headers, _shape_row(result.rows[0])))]
    if shaper == "month_count":
        output = []
        for row in result.rows:
            parsed = parse_date_value(row[0])
            if parsed:
                count = int(row[1]) if len(row) > 1 and row[1] is not None else 1
                output.append({"month": MONTH_NAMES[parsed.month], "count": count})
        return output
    if shaper == "month_sum":
        output = []
        for row in result.rows:
            parsed = parse_date_value(row[0])
            if parsed and len(row) > 1 and row[1] is not None:
                output.append({"month": MONTH_NAMES[parsed.month][:3], "total": round(float(row[1]), 2)})
        return output
    raise ValueError(f"unknown shaper {shaper!r}")


def merged_page(page: Page, pages: dict[str, Page] | None = None) -> Page:
    """Expose all offline capture collections to the generic join operator."""
    collections = []
    seen = set()
    for source in [page, *(pages or {}).values()]:
        for collection in source.collections:
            if collection.id not in seen:
                collections.append(collection)
                seen.add(collection.id)
    return replace(page, collections=collections)


def execute_program(page: Page, program: Program, pages: dict[str, Page] | None = None) -> ExecutionOutcome:
    working = merged_page(page, pages)
    try:
        results = run_query_steps(working, program.steps)
        final = results[program.steps[-1].name]
    except QueryError as exc:
        return ExecutionOutcome("error", cause=exc.code, detail=str(exc))
    except (KeyError, TypeError, ValueError) as exc:
        return ExecutionOutcome("error", cause="executor", detail=f"{type(exc).__name__}: {exc}")
    try:
        data = shape_simple(final, program.shaper, program.output_keys)
    except (TypeError, ValueError, IndexError) as exc:
        return ExecutionOutcome("error", cause="format", detail=f"{type(exc).__name__}: {exc}", result=final)
    return ExecutionOutcome(
        "ok",
        data=data,
        result=final,
        coverage_complete=bool(final.coverage.get("complete", True)),
    )


def response_for(data: Any, expected_status: str = "") -> dict[str, Any]:
    empty = data in (None, [], {})
    status = "NOT_FOUND_ERROR" if empty else "SUCCESS"
    return {
        "task_type": "RETRIEVE",
        "status": status,
        "retrieved_data": None if empty else data,
        "error_details": "No matching records found" if empty else None,
    }
