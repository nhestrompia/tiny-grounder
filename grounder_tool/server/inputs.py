"""Forgiving input normalization for the snapshot-first tool surface.

The compatibility layer is explicit: every accepted alias is echoed in ``normalized_plan`` and every
non-obvious interpretation is reported in ``interpreted_as``. Conflicting spellings remain errors; the
layer never chooses between two different meanings supplied in one call.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from grounder.records import Collection, Page
from grounder_tool.query.schema import column_matches, column_specs
from grounder_tool.server.collection_identity import (
    ambiguous_collection_error,
    collection_choice,
    rediscover_aliased_collection,
)
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.semantic import canonical_label, semantic_collection_names

OPERATOR_ALIASES = {
    "=": "eq", "==": "eq", "equals": "eq", "equal": "eq", "is": "eq", "eq": "eq",
    "!=": "ne", "≠": "ne", "ne": "ne", "neq": "ne", "not_equals": "ne", "not_equal": "ne", "is_not": "ne",
    ">": "gt", "gt": "gt", "greater_than": "gt", "more_than": "gt", "after": "gt",
    "<": "lt", "lt": "lt", "less_than": "lt", "fewer_than": "lt", "before": "lt",
    ">=": "ge", "≥": "ge", "gte": "ge", "ge": "ge", "at_least": "ge", "min": "ge", "minimum": "ge", "on_or_after": "ge",
    "<=": "le", "≤": "le", "lte": "le", "le": "le", "at_most": "le", "max": "le", "maximum": "le", "on_or_before": "le",
    "contains": "contains", "contain": "contains", "includes": "contains", "include": "contains", "has": "contains", "substring": "contains",
    "not_contains": "not_contains", "does_not_contain": "not_contains", "excludes": "not_contains", "without": "not_contains",
    "contains_all": "contains_all", "mentions": "mentions",
    "in": "in", "one_of": "in", "any_of": "in",
    "between": "between", "range": "between", "within": "between",
    "date_in_period": "date_in_period", "in_period": "date_in_period",
}
MEASURE_ALIASES = {
    "count": "count_rows", "count_rows": "count_rows", "row_count": "count_rows", "rows": "count_rows", "num_rows": "count_rows",
    "count_nonnull": "count_nonnull", "count_non_null": "count_nonnull", "count_values": "count_nonnull",
    "count_distinct": "count_distinct", "distinct_count": "count_distinct", "nunique": "count_distinct",
    "sum": "sum", "total": "sum", "min": "min", "minimum": "min", "max": "max", "maximum": "max",
    "avg": "avg", "average": "avg", "mean": "avg", "collect": "collect", "collect_distinct": "collect_distinct",
}
SCOPE_ALIASES = {
    "visible": "visible", "current": "visible", "current_page": "visible", "page": "visible",
    "loaded": "loaded",
    "traverse": "traverse", "all": "traverse", "full": "traverse", "everything": "traverse", "all_pages": "traverse",
}
HARMLESS_KEYS = {"_", "comment", "description", "note", "notes", "meta", "metadata", "explain", "rationale"}
MAX_TRAVERSAL_PAGES = 100


def _canonical_word(value: Any) -> str:
    return str(value or "").strip().casefold().replace("-", "_").replace(" ", "_")


def normalize_operator(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    word = _canonical_word(value)
    return OPERATOR_ALIASES.get(word, word)


def _note(notes: list[dict[str, Any]], field: str, given: Any, interpreted: Any, reason: str) -> None:
    if given != interpreted:
        notes.append({"field": field, "given": given, "interpreted_as": interpreted, "reason": reason})


def _conflicting_values(item: dict[str, Any], keys: tuple[str, ...]) -> list[Any]:
    values = [item[key] for key in keys if key in item and item[key] not in (None, "")]
    return list(dict.fromkeys(values))


def _single_value(
    item: dict[str, Any],
    keys: tuple[str, ...],
    *,
    field: str,
    index: int,
    canonicalize=None,
) -> Any:
    present = [(key, item[key]) for key in keys if key in item and item[key] not in (None, "")]
    if not present:
        return None
    values = [canonicalize(value) if canonicalize else value for _key, value in present]
    if len({repr(value) for value in values}) > 1:
        shaped = " or ".join(f"{key}={value!r}" for key, value in present)
        raise ServerError(
            "invalid_argument",
            f"conflicting {field} values at entry {index}: {shaped}",
            {"valid_options": list(keys), "action": "pass only one spelling, or make both spellings denote the same value"},
        )
    return present[0][1]


def _reject_meaningful_unknown_keys(item: dict[str, Any], allowed: set[str], *, context: str, notes: list[dict[str, Any]]) -> None:
    unknown = sorted(set(item) - allowed)
    meaningful = [key for key in unknown if key not in HARMLESS_KEYS]
    if meaningful:
        key = meaningful[0]
        raise ServerError(
            "invalid_argument",
            f"unexpected key {context}.{key}",
            {"valid_options": sorted(allowed - HARMLESS_KEYS)},
        )
    for key in sorted(set(item) & HARMLESS_KEYS):
        notes.append({"field": f"{context}.{key}", "given": item[key], "interpreted_as": "ignored", "reason": "annotation keys do not change execution"})


def normalize_where_with_notes(where: list[Any] | None) -> tuple[list[Any], list[dict[str, Any]]]:
    out = deepcopy(where or [])
    notes: list[dict[str, Any]] = []
    if not isinstance(out, list):
        raise ServerError("invalid_argument", "where must be a list of filter objects or [column, operator, value] triples")
    for index, item in enumerate(out):
        if isinstance(item, dict):
            _reject_meaningful_unknown_keys(
                item,
                {"column", "field", "op", "operator", "value", *HARMLESS_KEYS},
                context=f"where[{index}]",
                notes=notes,
            )
            raw_operator = _single_value(item, ("op", "operator"), field="operator", index=index, canonicalize=normalize_operator)
            if raw_operator is not None:
                original = item.get("op", item.get("operator"))
                item["op"] = normalize_operator(raw_operator)
                item.pop("operator", None)
                _note(notes, f"where[{index}].operator", original, item["op"], "operator alias")
            column = _single_value(item, ("column", "field"), field="column", index=index)
            if column is not None:
                item["column"] = column
                item.pop("field", None)
            for key in HARMLESS_KEYS:
                item.pop(key, None)
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            original = item[1]
            item[1] = normalize_operator(item[1])
            _note(notes, f"where[{index}][1]", original, item[1], "operator alias")
    return out, notes


def normalize_where(where: list[Any] | None) -> list[Any]:
    return normalize_where_with_notes(where)[0]


def _normalize_one_measure(item: Any, index: int, notes: list[dict[str, Any]]) -> Any:
    if not isinstance(item, dict):
        if isinstance(item, str):
            word = _canonical_word(item)
            return MEASURE_ALIASES.get(word, item)
        return deepcopy(item)
    out = deepcopy(item)
    _reject_meaningful_unknown_keys(
        out,
        {"op", "measure", "fn", "column", "field", "key", "as", "alias", "name", *HARMLESS_KEYS},
        context=f"measures[{index}]",
        notes=notes,
    )
    raw_op = _single_value(out, ("op", "measure", "fn"), field="measure", index=index, canonicalize=lambda v: MEASURE_ALIASES.get(_canonical_word(v), _canonical_word(v)))
    if raw_op is not None:
        op = MEASURE_ALIASES.get(_canonical_word(raw_op), _canonical_word(raw_op))
        out["measure"] = op
        for key in ("op", "fn"):
            out.pop(key, None)
        _note(notes, f"measures[{index}].measure", raw_op, op, "measure alias")
    column = _single_value(out, ("column", "field", "key"), field="measure column", index=index)
    if column is not None:
        out["column"] = column
        for key in ("field", "key"):
            out.pop(key, None)
    alias = _single_value(out, ("as", "alias", "name"), field="measure alias", index=index)
    if alias is not None:
        out["as"] = alias
        for key in ("alias", "name"):
            out.pop(key, None)
    for key in HARMLESS_KEYS:
        out.pop(key, None)
    if out.get("measure") == "count_rows" and out.get("column") not in (None, ""):
        column = out.pop("column")
        notes.append({
            "field": f"measures[{index}]",
            "given": f"count_rows({column})",
            "interpreted_as": "count_rows",
            "reason": "count_rows counts rows; the column was ignored (use count_nonnull to count non-empty values)",
        })
    return out


def normalize_measures_with_notes(measures: list[Any] | None) -> tuple[list[Any], list[dict[str, Any]]]:
    if measures in (None, ""):
        return [], []
    if not isinstance(measures, list):
        measures = [measures]
    notes: list[dict[str, Any]] = []
    return [_normalize_one_measure(item, index, notes) for index, item in enumerate(measures)], notes


def normalize_measures(measures: list[Any] | None) -> list[Any]:
    return normalize_measures_with_notes(measures)[0]


def normalize_sort(sort: list[Any] | None) -> list[Any]:
    return deepcopy(sort or [])


def collection_candidates(page: Page, state: SurfaceState | None = None) -> list[dict[str, Any]]:
    names = semantic_collection_names(page)
    handles = {collection_id: handle for handle, collection_id in (state.handles.items() if state is not None else [])}
    return [
        collection_choice(page, collection, names[collection.id], handles.get(collection.id, ""))
        for collection in page.collections
    ]


def _candidate_canonicals(item: dict[str, Any]) -> set[str]:
    return {
        canonical_label(str(item.get(key) or ""))
        for key in ("title", "label")
        if canonical_label(str(item.get(key) or ""))
    }


def _unique_match(matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return list({item["id"]: item for item in matches}.values())


def _resolve_exact_candidate(candidates: list[dict[str, Any]], requested: str) -> tuple[dict[str, Any] | None, str]:
    if requested.startswith("C") and requested[1:].isdigit():
        handle = [item for item in candidates if item.get("handle") == requested]
        if len(handle) == 1:
            return handle[0], "handle"
    exact_id = [item for item in candidates if item["id"] == requested]
    if exact_id:
        return exact_id[0], "id"
    wanted = canonical_label(requested)
    for key, matched_by in (("title", "semantic_name"), ("label", "label")):
        exact = [item for item in candidates if canonical_label(str(item.get(key) or "")) == wanted]
        exact = _unique_match(exact)
        if len(exact) == 1:
            return exact[0], matched_by
        if len(exact) > 1:
            raise ambiguous_collection_error(requested, exact)
    return None, ""


def _resolution(requested: str, item: dict[str, Any], matched_by: str) -> tuple[str, dict[str, Any]]:
    return item["id"], {
        "requested": requested,
        "collection": item["id"],
        "matched_by": matched_by,
        "name": item["title"],
        "handle": item.get("handle") or item["id"],
    }


def _lexical_matches(candidates: list[dict[str, Any]], requested: str) -> list[dict[str, Any]]:
    """Whole-token subset match either way, so 'Products' finds 'Video Games / Products' but 'item' never matches 'items'."""
    wanted_tokens = set(canonical_label(requested).split())
    if not wanted_tokens:
        return []
    matches = []
    for item in candidates:
        for text in _candidate_canonicals(item):
            tokens = set(text.split())
            if wanted_tokens <= tokens or tokens <= wanted_tokens:
                matches.append(item)
                break
    return _unique_match(matches)


def _kind_matches(candidates: list[dict[str, Any]], wanted: str) -> list[dict[str, Any]]:
    kinds = {"table", "grid"} if wanted == "table" else {wanted}
    return [item for item in candidates if canonical_label(str(item["kind"])) in kinds]


def resolve_collection_name(page: Page, requested: str, state: SurfaceState | None = None) -> tuple[str, dict[str, Any]]:
    """Resolve a handle, visible title/heading/composite name, label, unique kind or structural alias."""
    value = str(requested or "").strip()
    if not value:
        raise ServerError("invalid_argument", "collection is required", {"valid_options": collection_candidates(page, state)})
    candidates = collection_candidates(page, state)
    exact, matched_by = _resolve_exact_candidate(candidates, value)
    if exact is not None:
        return _resolution(requested, exact, matched_by)

    unique_lexical = _lexical_matches(candidates, value)
    if len(unique_lexical) == 1:
        return _resolution(requested, unique_lexical[0], "visible_title")
    if len(unique_lexical) > 1:
        raise ambiguous_collection_error(requested, unique_lexical)

    kind_matches = _kind_matches(candidates, canonical_label(value))
    if len(kind_matches) == 1:
        return _resolution(requested, kind_matches[0], "kind")
    if len(kind_matches) > 1:
        raise ambiguous_collection_error(requested, kind_matches)

    rediscovered = rediscover_aliased_collection(page, value, state)
    if rediscovered is not None:
        names = semantic_collection_names(page)
        return rediscovered.id, {
            "requested": requested,
            "collection": rediscovered.id,
            "matched_by": "structural_history",
            "name": names[rediscovered.id],
            "handle": next((h for h, cid in (state.handles.items() if state else []) if cid == rediscovered.id), rediscovered.id),
        }

    available = candidates
    raise ServerError(
        "unknown_collection",
        f"unknown collection {requested!r}",
        {"available_collections": available, "action": "copy a handle or visible title exactly as shown in snapshot"},
    )


def _resolve_column_input(name: Any, specs: list[dict[str, str]], *, field: str, notes: list[dict[str, Any]]) -> Any:
    if not isinstance(name, str):
        return name
    matches, match_class = column_matches(name, specs, allow_partial=True)
    unique = list({spec["id"]: spec for spec in matches}.values())
    if len(unique) == 1:
        resolved = unique[0]["id"]
        if match_class != "exact" or resolved != name:
            _note(notes, field, name, resolved, f"unique {match_class} column match")
        return resolved
    return name


def _normalize_column_references(normalized: dict[str, Any], collection: Collection, notes: list[dict[str, Any]]) -> None:
    specs = column_specs(collection)
    normalized["columns"] = [
        _resolve_column_input(name, specs, field=f"columns[{index}]", notes=notes)
        for index, name in enumerate(normalized["columns"])
    ]
    normalized["group_by"] = [
        _resolve_column_input(name, specs, field=f"group_by[{index}]", notes=notes)
        for index, name in enumerate(normalized["group_by"])
    ]
    for index, item in enumerate(normalized["where"]):
        if isinstance(item, dict) and "column" in item:
            item["column"] = _resolve_column_input(item["column"], specs, field=f"where[{index}].column", notes=notes)
        elif isinstance(item, list) and item:
            item[0] = _resolve_column_input(item[0], specs, field=f"where[{index}][0]", notes=notes)
    measure_names = set()
    for index, item in enumerate(normalized["measures"]):
        if isinstance(item, dict):
            if item.get("column") not in (None, ""):
                item["column"] = _resolve_column_input(item["column"], specs, field=f"measures[{index}].column", notes=notes)
            if item.get("as"):
                measure_names.add(str(item["as"]).casefold())
    for index, item in enumerate(normalized["sort"]):
        key = None
        if isinstance(item, dict):
            key = item.get("column") or item.get("key")
        elif isinstance(item, list) and item:
            key = item[0]
        if isinstance(key, str) and key.casefold() not in measure_names:
            resolved = _resolve_column_input(key, specs, field=f"sort[{index}].column", notes=notes)
            if isinstance(item, dict):
                if "column" in item:
                    item["column"] = resolved
                else:
                    item["key"] = resolved
            elif isinstance(item, list) and item:
                item[0] = resolved


def normalize_scope(scope: str | None, *, aggregate: bool, notes: list[dict[str, Any]]) -> str:
    if scope in (None, ""):
        return "traverse" if aggregate else "visible"
    word = _canonical_word(scope)
    canonical = SCOPE_ALIASES.get(word)
    if canonical is None:
        raise ServerError(
            "invalid_argument",
            f"unknown scope {scope!r}",
            {"valid_options": ["visible", "loaded", "traverse"], "corrected_call": {"scope": "traverse" if aggregate else "visible"}},
        )
    _note(notes, "scope", scope, canonical, "scope alias")
    return canonical


def normalize_max_pages(value: Any, notes: list[dict[str, Any]]) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float) and value.is_integer():
        notes.append({"field": "max_pages", "given": value, "interpreted_as": int(value), "reason": "integral number"})
        value = int(value)
    if isinstance(value, int) and value > MAX_TRAVERSAL_PAGES:
        notes.append({
            "field": "max_pages",
            "given": value,
            "interpreted_as": MAX_TRAVERSAL_PAGES,
            "reason": "the server traversal safety bound is 100 pages; larger means as many as safely possible",
        })
        return MAX_TRAVERSAL_PAGES
    return value


def normalize_read_rows_plan(
    page: Page,
    *,
    collection: str,
    columns: list[str] | None = None,
    where: list[Any] | None = None,
    group_by: list[str] | None = None,
    measures: list[Any] | None = None,
    sort: list[Any] | None = None,
    limit: int | None = None,
    scope: str | None = None,
    state: SurfaceState | None = None,
) -> tuple[str, dict[str, Any]]:
    collection_id, collection_match = resolve_collection_name(page, collection, state)
    notes: list[dict[str, Any]] = []
    if str(collection) != collection_match["name"] and collection_match["matched_by"] != "id":
        notes.append({
            "field": "collection",
            "given": collection,
            "interpreted_as": collection_match["name"],
            "reason": f"unique {collection_match['matched_by']} match",
        })
    normalized_where, where_notes = normalize_where_with_notes(where)
    normalized_measures, measure_notes = normalize_measures_with_notes(measures)
    notes.extend(where_notes)
    notes.extend(measure_notes)
    aggregate = bool(group_by or normalized_measures)
    normalized = {
        "collection": collection_id,
        "collection_match": collection_match,
        "columns": deepcopy(columns or []),
        "where": normalized_where,
        "group_by": deepcopy(group_by or []),
        "measures": normalized_measures,
        "sort": normalize_sort(sort),
        "limit": limit,
        "scope": normalize_scope(scope, aggregate=aggregate, notes=notes),
    }
    collection_obj = next((item for item in page.collections if item.id == collection_id), None)
    if collection_obj is not None:
        _normalize_column_references(normalized, collection_obj, notes)
    normalized["interpreted_as"] = notes
    return collection_id, normalized
