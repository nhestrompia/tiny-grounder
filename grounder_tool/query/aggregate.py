"""Grouping, measures, sorting, ties, distinct rows, and top-k execution."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from functools import cmp_to_key
from typing import Any, Iterable

from .base import ColumnInfo, MeasureValue, QueryError, RowCtx, TValue, clean_text, compare_values, decimal_output, primitive_value
from .values import canonical_key, display_value, require_orderable, typed_value

def _unit_check(values: list[TValue], op: str, column: str) -> str:
    units = {v.unit for v in values}
    if len(units) > 1:
        display = sorted(unit if unit else "<no unit>" for unit in units)
        raise QueryError(
            "mixed_units",
            f"cannot {op} column {column!r} across mixed units or currencies: {display}",
        )
    return next(iter(units), "")


def _measure_compute(spec: dict[str, Any], rows: list[RowCtx], infos: dict[str, ColumnInfo]) -> MeasureValue:
    op, column = spec["op"], spec["column"]
    if op == "count_rows":
        return MeasureValue(len(rows), len(rows), {"nulls": 0, "unit": ""})
    if column is None:
        raise QueryError("invalid_query", f"measure {op!r} requires a column")
    info = infos[column]
    values = [typed_value(ctx, info) for ctx in rows]
    nonnull = [v for v in values if v.kind != "null"]
    meta = {"nulls": len(values) - len(nonnull), "unit": ""}
    if op == "count_nonnull":
        return MeasureValue(len(nonnull), len(nonnull), meta)
    if op == "count_distinct":
        if info.kind == "mixed":
            raise QueryError("type_mismatch", f"column {column!r} mixes incompatible value types")
        distinct = {canonical_key(v, info) for v in nonnull}
        return MeasureValue(len(distinct), len(distinct), meta)
    if op in {"collect", "collect_distinct"}:
        if info.kind == "mixed":
            raise QueryError("type_mismatch", f"column {column!r} mixes incompatible value types")
        output_values = []
        seen = set()
        for value in nonnull:
            key = canonical_key(value, info)
            if op == "collect_distinct" and key in seen:
                continue
            seen.add(key)
            output_values.append(display_value(value, info))
        return MeasureValue(output_values, len(output_values), meta)
    if info.kind == "mixed":
        raise QueryError("type_mismatch", f"column {column!r} mixes incompatible value types")
    if op in {"sum", "avg"} and info.kind not in {"number", "rating"}:
        raise QueryError("type_mismatch", f"{op} requires a numeric column, got {column!r} ({info.kind})")
    if not nonnull:
        return MeasureValue(None, None, meta)
    if op in {"sum", "avg"}:
        meta["unit"] = _unit_check(nonnull, op, column)
    keys = [canonical_key(v, info) for v in nonnull]
    if op == "sum":
        total = sum(keys, Decimal(0))
        return MeasureValue(decimal_output(total), total, meta)
    if op == "avg":
        average = sum(keys, Decimal(0)) / Decimal(len(keys))
        return MeasureValue(decimal_output(average), average, meta)
    extreme = min(keys) if op == "min" else max(keys)
    index = keys.index(extreme)
    output = display_value(nonnull[index], info)
    return MeasureValue(output, extreme, meta)


def _sort_items(items: list[Any], key_functions: list[tuple[Any, str]]) -> list[Any]:
    def compare_items(left: Any, right: Any) -> int:
        for key_fn, direction in key_functions:
            a, b = key_fn(left), key_fn(right)
            if a is None and b is None:
                continue
            if a is None or b is None:
                return 1 if a is None else -1
            result = compare_values(a, b)
            if result:
                return -result if direction == "desc" else result
        return 0

    return sorted(items, key=cmp_to_key(compare_items))


def _tie_report(items: list[Any], key_fn, keys_fn, limit: int | None, policy: str = "stable") -> dict[str, Any]:
    groups = []
    boundary = False
    pos = 0
    while pos < len(items):
        end = pos + 1
        key = key_fn(items[pos])
        while end < len(items) and key_fn(items[end]) == key:
            end += 1
        if end - pos > 1:
            tied = items[pos:end]
            groups.append({
                "key": [primitive_value(k) for k in key],
                "row_keys": keys_fn(tied),
                "span": [pos + 1, end],
            })
            if limit is not None and pos < limit < end:
                boundary = True
        pos = end
    labels = {"stable": "stable page order", "lexical": "lexical tie-break", "include": "include boundary ties", "error": "error on boundary ties"}
    return {"policy": labels[policy], "groups": groups, "boundary": boundary}


def _tie_blocks(items: list[Any], key_fn) -> Iterable[list[Any]]:
    pos = 0
    while pos < len(items):
        end = pos + 1
        key = key_fn(items[pos])
        while end < len(items) and key_fn(items[end]) == key:
            end += 1
        yield items[pos:end]
        pos = end


def _lexicalize_ties(items: list[Any], key_fn, label_fn) -> list[Any]:
    """Deterministically order rows inside equal sort-key blocks by their first output value."""
    output = []
    for block in _tie_blocks(items, key_fn):
        if len(block) == 1:
            output.extend(block)
        else:
            output.extend(sorted(block, key=lambda item: clean_text(label_fn(item)).casefold()))
    return output


def _limited_by_tie_policy(items: list[Any], key_fn, limit: int | None, policy: str) -> list[Any]:
    if limit is None or len(items) <= limit:
        return list(items)
    if policy in {"stable", "lexical"}:
        return list(items[:limit])
    end = limit
    boundary_key = key_fn(items[limit - 1]) if limit else None
    while end < len(items) and key_fn(items[end]) == boundary_key:
        end += 1
    if end > limit and policy == "error":
        raise QueryError("ambiguous_tie", f"limit {limit} cuts through a tie group; choose a tie-breaker or tie_policy='include'")
    return list(items[:end]) if policy == "include" else list(items[:limit])


def _apply_top_k_per_group(rows: list[RowCtx], spec: dict[str, Any], infos: dict[str, ColumnInfo]) -> list[RowCtx]:
    counts: dict[Any, int] = {}
    output = []
    info = infos[spec["column"]]
    for ctx in rows:
        key = canonical_key(typed_value(ctx, info), info)
        count = counts.get(key, 0)
        if count < spec["k"]:
            output.append(ctx)
            counts[key] = count + 1
    return output



@dataclass
class ExecutionOutcome:
    """Tabular output shared by row, aggregate, and grouped execution branches."""

    headers: list[str]
    rows: list[list[Any]]
    row_keys: list[Any]
    ties: dict[str, Any]
    measure_meta: list[dict[str, Any]]
    pre_limit_count: int = 0


def execute_grouped(
    filtered: list[RowCtx],
    infos: dict[str, ColumnInfo],
    group_columns: list[str],
    measure_specs: list[dict[str, Any]],
    sort_specs: list[dict[str, str]],
    limit: int | None,
    tie_policy: str,
) -> ExecutionOutcome:
    """Group filtered rows, compute per-group measures, sort, apply ties, and project output."""
    group_objects: dict[tuple[Any, ...], dict[str, Any]] = {}
    for ctx in filtered:
        values = [typed_value(ctx, infos[col]) for col in group_columns]
        key = tuple(canonical_key(v, infos[col]) for v, col in zip(values, group_columns))
        if key not in group_objects:
            group_objects[key] = {"values": values, "rows": []}
        group_objects[key]["rows"].append(ctx)
    groups = list(group_objects.values())

    measure_meta = []
    for spec in measure_specs:
        computed = _measure_compute(spec, filtered, infos)
        measure_meta.append({**spec, **computed.meta})

    for group in groups:
        group["measure_values"] = {spec["name"]: _measure_compute(spec, group["rows"], infos) for spec in measure_specs}

    group_key_functions = []
    for spec in sort_specs:
        if spec["type"] == "measure":
            group_key_functions.append((lambda group, name=spec["key"]: group["measure_values"][name].key, spec["direction"]))
        else:
            if spec["key"] not in group_columns:
                raise QueryError("invalid_query", f"cannot sort grouped output by non-group column {spec['key']!r}")
            pos = group_columns.index(spec["key"])
            group_key_functions.append((lambda group, pos=pos: canonical_key(group["values"][pos], infos[group_columns[pos]]), spec["direction"]))
    if group_key_functions:
        groups = _sort_items(groups, group_key_functions)

    def group_tie_key(group):
        out = []
        for spec in sort_specs:
            if spec["type"] == "measure":
                out.append(group["measure_values"][spec["key"]].key)
            else:
                pos = group_columns.index(spec["key"])
                out.append(canonical_key(group["values"][pos], infos[group_columns[pos]]))
        return tuple(out)

    if sort_specs and tie_policy == "lexical":
        groups = _lexicalize_ties(
            groups,
            group_tie_key,
            lambda group: str(display_value(group["values"][0], infos[group_columns[0]])),
        )
    all_sorted_groups = list(groups)
    limited_groups = _limited_by_tie_policy(all_sorted_groups, group_tie_key, limit, tie_policy)
    ties = _tie_report(
        all_sorted_groups,
        group_tie_key,
        lambda tied: [[ctx.row.key for ctx in group["rows"]] for group in tied],
        limit,
        tie_policy,
    ) if sort_specs else _tie_report([], group_tie_key, lambda tied: [], limit, tie_policy)

    headers = list(group_columns) + [m["name"] for m in measure_specs]
    rows_out = []
    row_keys = []
    for group in limited_groups:
        row = [display_value(v, infos[col]) for v, col in zip(group["values"], group_columns)]
        row.extend(group["measure_values"][m["name"]].output for m in measure_specs)
        rows_out.append(row)
        row_keys.append([ctx.row.key for ctx in group["rows"]])
    return ExecutionOutcome(headers, rows_out, row_keys, ties, measure_meta, len(all_sorted_groups))


def execute_aggregate(
    filtered: list[RowCtx],
    infos: dict[str, ColumnInfo],
    measure_specs: list[dict[str, Any]],
    limit: int | None,
    tie_policy: str,
) -> ExecutionOutcome:
    """Compute one ungrouped aggregate row over all filtered rows."""
    computed_values = []
    measure_meta = []
    for spec in measure_specs:
        computed = _measure_compute(spec, filtered, infos)
        computed_values.append(computed.output)
        measure_meta.append({**spec, **computed.meta})
    return ExecutionOutcome(
        headers=[m["name"] for m in measure_specs],
        rows=[computed_values],
        row_keys=[[ctx.row.key for ctx in filtered]],
        ties=_tie_report([], lambda item: (), lambda tied: [], limit, tie_policy),
        measure_meta=measure_meta,
        pre_limit_count=1,
    )


def execute_rows(
    filtered: list[RowCtx],
    infos: dict[str, ColumnInfo],
    projection: list[str],
    sort_specs: list[dict[str, str]],
    distinct_columns: list[str],
    top_k_spec: dict[str, Any] | None,
    limit: int | None,
    tie_policy: str,
) -> ExecutionOutcome:
    """Sort row-oriented results, apply top-k/distinct/limit policies, and project columns."""

    def row_sort_key_fn(ctx: RowCtx):
        keys = []
        for spec in sort_specs:
            if spec["type"] == "measure":
                raise QueryError("invalid_query", "measures can only sort grouped or aggregate results")
            keys.append(canonical_key(typed_value(ctx, infos[spec["key"]]), infos[spec["key"]]))
        return tuple(keys)

    row_key_functions = []
    for spec in sort_specs:
        info = infos[spec["key"]]
        require_orderable(info)
        row_key_functions.append((lambda ctx, col=spec["key"]: canonical_key(typed_value(ctx, infos[col]), infos[col]), spec["direction"]))
    sorted_rows = _sort_items(filtered, row_key_functions) if row_key_functions else list(filtered)
    if sort_specs and tie_policy == "lexical":
        first_column = projection[0]
        sorted_rows = _lexicalize_ties(
            sorted_rows,
            row_sort_key_fn,
            lambda ctx: str(display_value(typed_value(ctx, infos[first_column]), infos[first_column])),
        )
    if top_k_spec:
        sorted_rows = _apply_top_k_per_group(sorted_rows, top_k_spec, infos)
    if distinct_columns:
        seen = set()
        distinct_rows = []
        for ctx in sorted_rows:
            key = tuple(canonical_key(typed_value(ctx, infos[col]), infos[col]) for col in distinct_columns)
            if key not in seen:
                seen.add(key)
                distinct_rows.append(ctx)
        sorted_rows = distinct_rows
    all_sorted_rows = list(sorted_rows)
    limited_rows = _limited_by_tie_policy(all_sorted_rows, row_sort_key_fn, limit, tie_policy)
    ties = _tie_report(
        all_sorted_rows,
        row_sort_key_fn,
        lambda tied: [ctx.row.key for ctx in tied],
        limit,
        tie_policy,
    ) if sort_specs else _tie_report([], row_sort_key_fn, lambda tied: [], limit, tie_policy)
    rows_out = [
        [display_value(typed_value(ctx, infos[col]), infos[col]) for col in projection]
        for ctx in limited_rows
    ]
    return ExecutionOutcome(
        headers=projection,
        rows=rows_out,
        row_keys=[ctx.row.key for ctx in limited_rows],
        ties=ties,
        measure_meta=[],
        pre_limit_count=len(all_sorted_rows),
    )

