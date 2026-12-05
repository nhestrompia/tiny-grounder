"""Materialize and compactly format typed query results."""

from __future__ import annotations


import json
from typing import Any

from grounder.records import Cell, Collection, Row
from grounder_tool.views import est_tokens

from .base import QueryResult, clean_text

def _result_cell(column: str, value: Any) -> Cell:
    if value is None:
        return Cell(column)
    if isinstance(value, bool):
        return Cell(column, "true" if value else "false")
    if isinstance(value, (int, float)):
        return Cell(column, str(value), value)
    if isinstance(value, (list, dict)):
        import json
        return Cell(column, json.dumps(value, ensure_ascii=False, sort_keys=True))
    return Cell(column, str(value))


def result_to_collection(result: QueryResult, collection_id: str) -> Collection:
    """Materialize a query result as an ordinary collection for a later compositional query step."""
    columns = [{"id": header, "label": header.replace("-", " ").replace("_", " ").title()} for header in result.headers]
    rows = []
    for index, row in enumerate(result.rows):
        rows.append(Row(
            key=f"{collection_id}-{index}",
            key_quality="position",
            cells=[_result_cell(header, value) for header, value in zip(result.headers, row)],
        ))
    return Collection(
        collection_id,
        "table",
        label=f"Query step {collection_id}",
        columns=columns,
        rows=rows,
        coverage=dict(result.coverage),
    )


def _format_value(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, dict) and "value" in value and "scale" in value:
        return f"{value['value']}/{value['scale']}"
    if isinstance(value, float):
        return f"{value:g}"
    return clean_text(value)


def _key_label(keys: Any) -> str:
    if isinstance(keys, list):
        if not keys:
            return "[]"
        if len(keys) == 1:
            return str(keys[0])
        return f"{keys[0]}+{len(keys) - 1}"
    return str(keys)


def format_result(result: QueryResult, budget: int) -> str:
    """Render a QueryResult compactly, using the shared ceil(chars/3.5) token estimate.

    Rows are atomic: when the budget is short, later rows are omitted rather than split. Essential coverage
    and partial-subtotal metadata precede data rows.
    """
    char_budget = max(0, int(budget * 3.5))
    total = result.coverage.get("total")
    total_text = str(total) if total is not None else "?"
    completeness = "complete" if result.coverage.get("complete") else "partial-coverage"
    lines = [f"{result.collection} coverage {result.coverage.get('seen', 0)}/{total_text} {completeness}"]
    echo = []
    if result.filters:
        echo.append(
            "where "
            + ",".join(f"{f['column']} {f['op']} {_format_value(f['value'])}" for f in result.filters)
        )
    if result.sort:
        echo.append("sort " + ",".join(f"{s['key']} {s['direction']}" for s in result.sort))
    echo.append("ties stable-page-order")
    lines.append("; ".join(echo))
    if result.partial:
        lines.append("partial subtotal" + (f": {result.continuation_hint}" if result.continuation_hint else ""))
    lines.extend(f"warning: {warning}" for warning in result.warnings)
    lines.append("#key|" + "|".join(result.headers))

    row_lines = [
        f"{_key_label(keys)}|" + "|".join(_format_value(value) for value in row)
        for keys, row in zip(result.row_keys, result.rows)
    ]
    chosen: list[str] = []

    def fits(candidate: list[str]) -> bool:
        return est_tokens("\n".join(candidate)) <= budget

    base = list(lines)
    if len(base) > 2 and not fits(base):
        del base[1]
    while len(base) > 2 and not fits(base):
        del base[-2]
    for line in row_lines:
        if fits([*base, *chosen, line]):
            chosen.append(line)
        else:
            break
    while len(chosen) < len(row_lines):
        omitted = f"+{len(row_lines) - len(chosen)} rows omitted"
        if fits([*base, *chosen, omitted]):
            chosen.append(omitted)
            break
        if not chosen:
            break
        chosen.pop()
    text = "\n".join([*base, *chosen])
    if est_tokens(text) > budget:
        text = text[:char_budget]
    return text
