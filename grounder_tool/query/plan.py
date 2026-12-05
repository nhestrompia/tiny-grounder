"""Parse and validate user-facing query-plan pieces into canonical internal specifications."""

from __future__ import annotations


import re
from typing import Any, Iterable

from .base import MEASURE_OPS, OPS, QueryError, TIE_POLICIES
from .schema import resolve_column

def normalize_where(where: Iterable[Any], specs: list[dict[str, str]]) -> list[dict[str, Any]]:
    normalized = []
    for item in where or []:
        if isinstance(item, dict):
            column, op, value = item.get("column"), item.get("op"), item.get("value")
            if column in (None, ""):
                raise QueryError(
                    "invalid_query",
                    'missing required field where.column; expected shape: {"column":"status","op":"eq","value":"Canceled"}',
                )
            if op in (None, ""):
                raise QueryError(
                    "invalid_query",
                    'missing required field where.op; expected shape: {"column":"status","op":"eq","value":"Canceled"}',
                )
        elif isinstance(item, (tuple, list)) and len(item) == 3:
            column, op, value = item
        else:
            raise QueryError(
                "invalid_query",
                f'where entries must be (column, op, value) triples or typed objects: {item!r}; expected shape: {{"column":"status","op":"eq","value":"Canceled"}}',
            )
        op = str(op).casefold()
        if op not in OPS:
            raise QueryError("invalid_query", f"unsupported operator {op!r}; supported: {sorted(OPS)}")
        normalized.append({"column": resolve_column(str(column), specs), "op": op, "value": value})
    return normalized


def _measure_name(op: str, column: str | None) -> str:
    return "count_rows" if op == "count_rows" else f"{op}({column})"


def normalize_measures(measures: Iterable[Any], specs: list[dict[str, str]]) -> list[dict[str, Any]]:
    normalized = []
    for item in measures or []:
        alias = ""
        if isinstance(item, str):
            match = re.fullmatch(r"(count_rows|count_distinct|count_nonnull|sum|min|max|avg|collect|collect_distinct)(?:\(([^)]+)\))?", item)
            if not match:
                raise QueryError("invalid_query", f"invalid measure {item!r}")
            op, column = match.group(1), match.group(2)
        elif isinstance(item, (tuple, list)) and 1 <= len(item) <= 2:
            op = str(item[0])
            column = item[1] if len(item) == 2 else None
        elif isinstance(item, dict):
            op = str(item.get("op") or item.get("measure") or "")
            column = item.get("column")
            alias = str(item.get("as") or item.get("alias") or "")
        else:
            raise QueryError("invalid_query", f"invalid measure {item!r}")
        if op not in MEASURE_OPS:
            raise QueryError("invalid_query", f"unsupported measure {op!r}; supported: {sorted(MEASURE_OPS)}")
        if op == "count_rows":
            if column not in (None, ""):
                raise QueryError("invalid_query", "count_rows does not take a column")
            canonical_column = None
        else:
            if column in (None, ""):
                raise QueryError("invalid_query", f"{op} requires a column")
            canonical_column = resolve_column(str(column), specs)
        name = alias or _measure_name(op, canonical_column)
        normalized.append({"op": op, "column": canonical_column, "name": name})
    if len({m["name"] for m in normalized}) != len(normalized):
        raise QueryError("invalid_query", "measure names must be unique")
    return normalized


def normalize_sort(sort: Iterable[Any]) -> list[dict[str, str]]:
    normalized = []
    for item in sort or []:
        if isinstance(item, dict):
            key = item.get("column") or item.get("key")
            direction = item.get("direction") or item.get("dir") or "asc"
            if key in (None, ""):
                raise QueryError(
                    "invalid_query",
                    'missing required field sort.column; expected shape: {"column":"cancellations","direction":"desc"}',
                )
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            key, direction = item
        else:
            raise QueryError("invalid_query", f"sort entries must be (column, asc|desc): {item!r}")
        direction = str(direction).casefold()
        direction = {"ascending": "asc", "descending": "desc"}.get(direction, direction)
        if direction not in {"asc", "desc"}:
            raise QueryError("invalid_query", f"sort direction must be asc or desc, got {direction!r}")
        normalized.append({"key": str(key), "direction": direction})
    return normalized


def validate_tie_policy(value: Any) -> str:
    policy = str(value or "stable").casefold().replace("_", "-")
    policy = {"include-ties": "include", "strict": "error"}.get(policy, policy)
    if policy not in TIE_POLICIES:
        raise QueryError("invalid_query", f"tie_policy must be one of {sorted(TIE_POLICIES)}, got {value!r}")
    return policy


def normalize_top_k_per_group(raw: Any, specs: list[dict[str, str]]) -> dict[str, Any] | None:
    if raw in (None, False):
        return None
    if not isinstance(raw, dict) or not raw.get("column"):
        raise QueryError("invalid_query", "top_k_per_group requires {'column': name, 'k': positive integer}")
    k = raw.get("k", raw.get("limit", 1))
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise QueryError("invalid_query", "top_k_per_group k must be a positive integer")
    return {"column": resolve_column(str(raw["column"]), specs), "k": k}


def normalize_distinct_on(distinct_on: str | Iterable[str] | None, specs: list[dict[str, str]]) -> list[str]:
    if distinct_on is None or distinct_on == "":
        return []
    names = [distinct_on] if isinstance(distinct_on, str) else list(distinct_on)
    return [resolve_column(str(name), specs) for name in names]


def validate_limit(limit: Any) -> int | None:
    if limit is None:
        return None
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise QueryError("invalid_query", "limit must be a non-negative integer")
    return limit


def step_parts(step: Any) -> tuple[str, str, dict[str, Any]]:
    if isinstance(step, dict):
        name = str(step.get("name") or "")
        collection = str(step.get("collection") or "")
        query = dict(step.get("query") or {})
    else:
        name = str(getattr(step, "name", ""))
        plan = getattr(step, "plan", None)
        collection = str(getattr(plan, "collection", ""))
        query = dict(plan.query_kwargs()) if plan is not None and hasattr(plan, "query_kwargs") else {}
    if not name or not collection:
        raise QueryError("invalid_query", f"query steps require a name and collection: {step!r}")
    return name, collection, query
