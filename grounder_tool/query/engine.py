"""Typed query execution orchestration and compositional query steps."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Iterable

from grounder.records import Page

from .aggregate import execute_aggregate, execute_grouped, execute_rows
from .base import QueryError, QueryResult, dedupe_names
from .coverage import continuation_guidance, coverage_report
from .format import result_to_collection
from .joins import apply_joins
from .operators import apply_derived, coerce_filters, filter_rows
from .plan import (
    normalize_distinct_on,
    normalize_measures,
    normalize_sort,
    normalize_top_k_per_group,
    normalize_where,
    step_parts,
    validate_limit,
    validate_tie_policy,
)
from .schema import column_specs, row_contexts, resolve_column
from .values import analyze_columns, typed_value


def validate_query_plan(
    collection: Any,
    columns: list[str] | tuple[str, ...] = [],
    where: list[Any] | tuple[Any, ...] = [],
    group_by: list[str] | tuple[str, ...] = [],
    measures: list[Any] | tuple[Any, ...] = [],
    sort: list[Any] | tuple[Any, ...] = [],
    limit: int | None = None,
) -> None:
    """Validate plan syntax and every column reference against collection headers without executing it.

    Traversal uses this preflight check so a misspelled header, unsupported operator or malformed measure is
    rejected before the pager moves the user's UI. It intentionally does not infer value types or compute ties;
    those depend on row values and remain execution-time errors.
    """
    validate_limit(limit)
    specs = column_specs(collection)
    normalize_where(where, specs)
    measure_specs = normalize_measures(measures, specs)
    group_columns = [resolve_column(str(c), specs) for c in (group_by or [])]
    declared_columns = [spec["id"] for spec in specs]
    if group_columns or measure_specs:
        if columns:
            if measure_specs and not group_columns:
                raise QueryError("invalid_query", "row projection columns cannot be combined with ungrouped measures")
            requested = [resolve_column(str(c), specs) for c in columns]
            if group_columns and any(c not in group_columns for c in requested):
                raise QueryError("invalid_query", "projected columns in a grouped query must be group_by columns")
    else:
        for name in (columns or declared_columns):
            resolve_column(str(name), specs)
    measure_names = {m["name"].casefold() for m in measure_specs}
    for raw in normalize_sort(sort):
        if raw["key"].casefold() not in measure_names:
            resolved = resolve_column(raw["key"], specs)
            if group_columns and resolved not in group_columns:
                raise QueryError("invalid_query", f"cannot sort grouped output by non-group column {resolved!r}")



def run_query(
    page: Page,
    collection_id: str,
    columns: list[str] | tuple[str, ...] = [],
    where: list[Any] | tuple[Any, ...] = [],
    group_by: list[str] | tuple[str, ...] = [],
    measures: list[Any] | tuple[Any, ...] = [],
    sort: list[Any] | tuple[Any, ...] = [],
    limit: int | None = None,
    distinct_on: str | list[str] | tuple[str, ...] | None = None,
    joins: list[Any] | tuple[Any, ...] = (),
    derive: list[Any] | tuple[Any, ...] = (),
    tie_policy: str = "stable",
    top_k_per_group: dict[str, Any] | None = None,
) -> QueryResult:
    """Execute a deterministic typed query over one collection in `page`.

    Generic relational operators:
    - `joins`: left/inner lookup joins to another collection in `page`, on typed key equality. Join columns are
      materialized as `<prefix><column>` (default prefix `<collection>.`). Cardinality is `many` (fanout) or `first` (stable lookup).
    - `derive`: scalar derived columns. Supported operators are `concat`, `digits`, `first_token`, `last_token`,
      `noun_suffix`, `lower`, and `date_trunc` (`year`, `month`, or `day`). Derivations compose in order.
    - text filters: `contains` is substring; `contains_all` requires every query token; `mentions` compares
      deterministic suffix-normalized concept tokens after removing generic English stopwords; `not_contains`
      negates substring containment.
    - `date_in_period` takes `[start, end)` and excludes missing dates.
    - measures include `count_distinct`, `collect`, and `collect_distinct`; collect measures skip nulls.
    - `tie_policy` is `stable` (page order), `lexical` (first-output lexical tie-break), `include` (extend a limit
      to the end of a boundary tie), or `error` (reject a limit that cuts a tie).
    - `top_k_per_group={'column': name, 'k': n}` keeps the first n rows per partition after row sorting.

    `distinct_on` accepts a column or columns and, like SQL DISTINCT ON, keeps the first row for each distinct
    key after sorting. Positional row keys are reported with a warning whenever a sort makes those positions
    non-obvious.
    """
    collection = next((c for c in page.collections if c.id == collection_id), None)
    if collection is None:
        available = [c.id for c in page.collections]
        raise QueryError("unknown_collection", f"unknown collection {collection_id!r}; available: {available}")
    limit = validate_limit(limit)
    tie_policy = validate_tie_policy(tie_policy)
    collection = apply_joins(page, collection, joins)
    collection = apply_derived(collection, derive)
    specs = column_specs(collection)
    contexts = row_contexts(collection)
    infos = analyze_columns(contexts, specs)

    filters = normalize_where(where, specs)
    measure_specs = normalize_measures(measures, specs)
    group_columns = [resolve_column(str(c), specs) for c in (group_by or [])]
    distinct_columns = normalize_distinct_on(distinct_on, specs)
    top_k_spec = normalize_top_k_per_group(top_k_per_group, specs)
    raw_sort = normalize_sort(sort)
    if top_k_spec and (group_by or measures):
        raise QueryError("invalid_query", "top_k_per_group is only valid for row-oriented queries")

    declared_columns = [s["id"] for s in specs]
    if group_columns or measure_specs:
        if columns:
            requested = [resolve_column(str(c), specs) for c in columns]
            if group_columns and any(c not in group_columns for c in requested):
                raise QueryError("invalid_query", "projected columns in a grouped query must be group_by columns")
            projection = requested
        else:
            projection = list(group_columns)
    else:
        projection = [resolve_column(str(c), specs) for c in (columns or declared_columns)]
    projection = dedupe_names(projection)

    coerced_filters = coerce_filters(filters, infos)
    filtered = filter_rows(contexts, coerced_filters, infos)

    measure_names = {m["name"].casefold(): m["name"] for m in measure_specs}
    sort_specs: list[dict[str, str]] = []
    for raw in raw_sort:
        folded = raw["key"].casefold()
        if folded in measure_names:
            canonical = measure_names[folded]
            sort_specs.append({"key": canonical, "type": "measure", "direction": raw["direction"]})
        else:
            canonical = resolve_column(raw["key"], specs)
            sort_specs.append({"key": canonical, "type": "column", "direction": raw["direction"]})

    warnings: list[str] = []
    if sort_specs and any(ctx.row.key_quality == "position" for ctx in filtered):
        warnings.append("row identity is positional after a sort; use source_id or href keys for stable references")

    grouped = bool(group_columns)
    if grouped:
        outcome = execute_grouped(filtered, infos, group_columns, measure_specs, sort_specs, limit, tie_policy)
    elif measure_specs:
        if columns:
            raise QueryError("invalid_query", "row projection columns cannot be combined with ungrouped measures")
        outcome = execute_aggregate(filtered, infos, measure_specs, limit, tie_policy)
    else:
        outcome = execute_rows(
            filtered,
            infos,
            projection,
            sort_specs,
            distinct_columns,
            top_k_spec,
            limit,
            tie_policy,
        )

    coverage = coverage_report(collection, len(filtered))
    partial = bool(measure_specs) and not coverage["complete"]
    continuation_hint = continuation_guidance(collection, coverage) if partial else None

    used_columns = set(projection) | {f["column"] for f in filters} | set(group_columns) | set(distinct_columns)
    used_columns.update(m["column"] for m in measure_specs if m["column"])
    used_columns.update(spec["key"] for spec in sort_specs if spec["type"] == "column")
    null_counts = {
        col: sum(1 for ctx in filtered if typed_value(ctx, infos[col]).kind == "null")
        for col in sorted(used_columns)
    }

    scope = {
        "collection": collection.id,
        "label": collection.label,
        "kind": collection.kind,
        "columns": projection,
        "group_by": group_columns,
        "distinct_on": distinct_columns,
        "limit": limit,
        "tie_policy": tie_policy,
        "top_k_per_group": top_k_spec,
        "source_filter": collection.filter,
        "source_sort": collection.sort,
    }
    return QueryResult(
        collection=collection.id,
        headers=outcome.headers,
        rows=outcome.rows,
        row_keys=outcome.row_keys,
        scope=scope,
        filters=filters,
        measures=measure_specs,
        sort=[{"key": s["key"], "direction": s["direction"], "type": s["type"]} for s in sort_specs],
        ties=outcome.ties,
        coverage=coverage,
        partial=partial,
        continuation_hint=continuation_hint,
        warnings=warnings,
        null_counts=null_counts,
        measure_meta=outcome.measure_meta,
        column_types={col: infos[col].kind for col in sorted(used_columns)},
        grouped=grouped,
        pre_limit_count=outcome.pre_limit_count,
    )


def run_query_steps(page: Page, steps: Iterable[Any]) -> dict[str, QueryResult]:
    """Execute named compositional queries, exposing each result as a collection to later steps.

    A step is either `{'name': ..., 'collection': ..., 'query': {...run_query kwargs...}}` or an object with
    `name` and `plan` attributes. Joins can reference earlier step names just like source collections. The final
    output is the ordered name-to-QueryResult mapping; no task-specific control flow is embedded in the engine.
    """
    collections = {collection.id: collection for collection in page.collections}
    results: dict[str, QueryResult] = {}
    for step in steps:
        name, collection_id, query = step_parts(step)
        if name in results:
            raise QueryError("invalid_query", f"duplicate query step name {name!r}")
        working = replace(page, collections=list(collections.values()))
        result = run_query(working, collection_id, **query)
        results[name] = result
        collections[name] = result_to_collection(result, name)
    return results
