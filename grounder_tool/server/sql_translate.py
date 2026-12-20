"""Translate forgiving structured read_rows plans to SQL when they contain SQL-like grouping."""

from __future__ import annotations

import re
from typing import Any

from grounder.records import Collection
from grounder_tool.query.schema import column_specs, resolve_column
from grounder_tool.server.errors import ServerError
from grounder_tool.server.inputs import (
    normalize_measures_with_notes,
    normalize_sort_with_notes,
    normalize_where_with_notes,
)
from grounder_tool.server.sql_rows import sql_name

_EXPRESSION = re.compile(r"\s*([A-Za-z_][\w]*)\s*\((.*)\)\s*$")


def needs_sql_translation(group_by: Any) -> bool:
    items = [group_by] if isinstance(group_by, str) else list(group_by or [])
    return any(isinstance(item, str) and ("(" in item or ")" in item) for item in items)


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def _column_map(collection: Collection) -> dict[str, str]:
    used: set[str] = set()
    out = {}
    for index, spec in enumerate(column_specs(collection), 1):
        base = sql_name(spec["id"], fallback=f"column_{index}")
        name = base
        suffix = 2
        while name in used:
            name = f"{base}_{suffix}"
            suffix += 1
        used.add(name)
        out[spec["id"]] = name
    return out


def _resolve(name: Any, collection: Collection) -> str:
    specs = column_specs(collection)
    try:
        return resolve_column(str(name), specs)
    except Exception as exc:
        raise ServerError("unknown_column", f"unknown column {name!r} in SQL translation", {"available_columns": specs}) from exc


def _group_expression(raw: str, collection: Collection, mapping: dict[str, str]) -> tuple[str, str]:
    text = raw.strip()
    match = _EXPRESSION.fullmatch(text)
    if not match:
        column = _resolve(text, collection)
        return _quote(mapping[column]), mapping[column]
    fn, argument = match.group(1).casefold(), match.group(2).strip()
    parts = [part.strip() for part in argument.split(",")]
    if fn == "month" and len(parts) == 1:
        column = _resolve(parts[0], collection)
        return f"strftime('%m', {_quote(mapping[column])})", f"month_{mapping[column]}"
    if fn == "year" and len(parts) == 1:
        column = _resolve(parts[0], collection)
        return f"strftime('%Y', {_quote(mapping[column])})", f"year_{mapping[column]}"
    if fn == "date" and len(parts) == 1:
        column = _resolve(parts[0], collection)
        return f"date({_quote(mapping[column])})", f"date_{mapping[column]}"
    if fn == "strftime" and len(parts) == 2 and re.fullmatch(r"['\"].*['\"]", parts[0]):
        column = _resolve(parts[1], collection)
        fmt = parts[0].strip('"')
        alias = "strftime_" + re.sub(r"[^a-z0-9]+", "_", fmt.strip("'").casefold()).strip("_")
        return f"strftime({fmt}, {_quote(mapping[column])})", f"{alias}_{mapping[column]}"
    raise ServerError(
        "invalid_argument",
        f"unsupported group_by expression {raw!r}; supported forms are month(Date), year(Date), date(Date) and strftime('%m', Date)",
    )


def _measure_sql(item: Any, collection: Collection, mapping: dict[str, str]) -> tuple[str, str]:
    if isinstance(item, str):
        if item == "count_rows":
            return "COUNT(*)", "count_rows"
        raise ServerError("invalid_argument", f"measure {item!r} requires a column in SQL translation")
    op = item.get("measure") or item.get("op")
    column = item.get("column")
    alias = sql_name(item.get("as") or (f"{op}_{column}" if column else op), fallback="measure")
    if op == "count_rows":
        return "COUNT(*)", alias
    resolved = _resolve(column, collection)
    target = _quote(mapping[resolved])
    functions = {
        "sum": f"SUM({target})", "avg": f"AVG({target})", "min": f"MIN({target})", "max": f"MAX({target})",
        "count_nonnull": f"COUNT({target})", "count_distinct": f"COUNT(DISTINCT {target})",
    }
    if op not in functions:
        raise ServerError("invalid_argument", f"measure {op!r} cannot be translated to SQL aggregates")
    return functions[op], alias


def _where_sql(item: Any, collection: Collection, mapping: dict[str, str]) -> str:
    if isinstance(item, dict):
        column, op, value = item.get("column"), item.get("op"), item.get("value")
    elif isinstance(item, (list, tuple)) and len(item) == 3:
        column, op, value = item
    else:
        raise ServerError("invalid_argument", f"cannot translate where item {item!r} to SQL")
    target = _quote(mapping[_resolve(column, collection)])
    op = str(op or "eq")
    if op == "eq":
        return f"{target} = {_literal(value)}"
    if op == "ne":
        return f"{target} IS NOT {_literal(value)}"
    if op in {"gt", "ge", "lt", "le"}:
        operator = {"gt": ">", "ge": ">=", "lt": "<", "le": "<="}[op]
        return f"{target} {operator} {_literal(value)}"
    if op == "between" and isinstance(value, (list, tuple)) and len(value) == 2:
        return f"{target} BETWEEN {_literal(value[0])} AND {_literal(value[1])}"
    if op == "date_in_period" and isinstance(value, (list, tuple)) and len(value) == 2:
        return f"({target} >= {_literal(value[0])} AND {target} < {_literal(value[1])})"
    if op in {"contains", "not_contains", "starts_with", "ends_with"}:
        text = str(value).replace("%", "\\%").replace("_", "\\_").replace("'", "''")
        pattern = text + "%" if op == "starts_with" else "%" + text if op == "ends_with" else "%" + text + "%"
        negate = "NOT " if op == "not_contains" else ""
        comparison = f"LOWER({target}) {negate}LIKE LOWER('{pattern}')" if op in {"starts_with", "ends_with"} else f"{target} {negate}LIKE '{pattern}'"
        return f"{comparison} ESCAPE '\\'"
    if op == "in" and isinstance(value, (list, tuple)):
        return f"{target} IN ({','.join(_literal(item) for item in value)})"
    raise ServerError("invalid_argument", f"operator {op!r} cannot be translated to SQL")


def translate_plan_to_sql(
    collection_obj: Collection,
    *,
    handle: str,
    columns: Any = None,
    where: Any = None,
    group_by: Any = None,
    measures: Any = None,
    sort: Any = None,
    limit: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """Translate the supported relational subset; used only when grouping is SQL-like."""
    mapping = _column_map(collection_obj)
    notes: list[dict[str, Any]] = []
    groups_in = [group_by] if isinstance(group_by, str) else list(group_by or [])
    groups = [_group_expression(str(item), collection_obj, mapping) for item in groups_in]
    measure_items, measure_notes = normalize_measures_with_notes(measures)
    measure_parts = [_measure_sql(item, collection_obj, mapping) for item in measure_items]
    select_parts = [f"{expr} AS {_quote(alias)}" for expr, alias in groups]
    select_parts += [f"{expr} AS {_quote(alias)}" for expr, alias in measure_parts]
    if not select_parts:
        select_parts = ["*"]
    sql = f"SELECT {', '.join(select_parts)} FROM {_quote(sql_name(handle, fallback='rows'))}"
    where_items, where_notes = normalize_where_with_notes(where)
    notes.extend(measure_notes + where_notes)
    if where_items:
        sql += " WHERE " + " AND ".join(f"({_where_sql(item, collection_obj, mapping)})" for item in where_items)
    if groups:
        sql += " GROUP BY " + ", ".join(expr for expr, _alias in groups)
    sql = _add_order_limit(sql, sort, limit, groups, measure_parts, collection_obj, mapping, notes)
    interpreted = {"sql": sql, "group_by": [alias for _expr, alias in groups], "measures": measure_items, "interpreted_as": notes}
    return sql, interpreted


def _add_order_limit(sql: str, sort: Any, limit: Any, groups: list[tuple[str, str]], measures: list[tuple[str, str]], collection: Collection, mapping: dict[str, str], notes: list[dict[str, Any]]) -> str:
    sort_items, sort_notes = normalize_sort_with_notes(sort)
    notes.extend(sort_notes)
    order = []
    measure_aliases = {alias.casefold(): alias for _expr, alias in measures}
    group_aliases = {alias.casefold(): alias for _expr, alias in groups}
    for item in sort_items:
        key = str(item["column"])
        alias = measure_aliases.get(key.casefold()) or group_aliases.get(key.casefold())
        if alias is None:
            alias = mapping[_resolve(key, collection)]
        order.append(f"{_quote(alias)} {item['direction'].upper()}")
    if order:
        sql += " ORDER BY " + ", ".join(order)
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ServerError("invalid_argument", "limit must be a non-negative integer")
        sql += f" LIMIT {limit}"
    return sql
