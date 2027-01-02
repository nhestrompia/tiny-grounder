"""Forgiving input normalization for the snapshot-first tool surface.

The compatibility layer is explicit: every accepted alias is echoed in ``normalized_plan`` and every
non-obvious interpretation is reported in ``interpreted_as``. Conflicting spellings remain errors; the
layer never chooses between two different meanings supplied in one call.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from grounder.records import Collection, Page
from grounder_tool.query.schema import column_matches, column_specs
from grounder_tool.server.column_recovery import unknown_column_error
from grounder_tool.server.collection_identity import (
    ambiguous_collection_error,
    collection_choice,
    rediscover_aliased_collection,
)
from grounder_tool.server.errors import ServerError
from grounder_tool.server.natural_input import interpret_filter_value, natural_filter_entries
from grounder_tool.server.refs import SurfaceState, ref_for_element
from grounder_tool.server.semantic import canonical_label, collection_title_contradiction, semantic_collection_names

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
    word = _canonical_word(value).lstrip("$")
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


_PLAIN_OPERATOR_RE = re.compile(r"(>=|<=|!=|=|>|<|\bcontains\b)", re.IGNORECASE)
_PLAIN_NUMBER_RE = re.compile(r"[+-]?(?:\d[\d,]*(?:\.\d*)?|\.\d+)")
_STRUCTURED_WHERE_EXAMPLE = [{"column": "<column>", "op": "contains", "value": "x"}]


def _plain_where_error() -> None:
    raise ServerError(
        "invalid_argument",
        f"unsupported plain-text where; use structured filters such as {_STRUCTURED_WHERE_EXAMPLE!r}",
        {"valid_options": _STRUCTURED_WHERE_EXAMPLE},
    )


def _quote_mask(text: str) -> str:
    """Replace quoted content with spaces while preserving positions."""
    chars = list(text)
    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            chars[index] = " "
            if char == quote:
                if index + 1 < len(text) and text[index + 1] == quote:
                    chars[index + 1] = " "
                    index += 2
                    continue
                quote = ""
        elif char in {"'", '"'}:
            quote = char
            chars[index] = " "
        index += 1
    return "".join(chars)


def _split_plain_where(text: str) -> list[str]:
    mask = _quote_mask(text)
    if re.search(r"\bor\b", mask, re.IGNORECASE) or re.search(r"\bnot\b", mask, re.IGNORECASE) or "(" in mask or ")" in mask:
        _plain_where_error()
    parts: list[str] = []
    start = 0
    for match in re.finditer(r"\band\b", mask, re.IGNORECASE):
        parts.append(text[start:match.start()].strip())
        start = match.end()
    parts.append(text[start:].strip())
    if any(not part for part in parts):
        _plain_where_error()
    return parts


def _plain_quoted_value(text: str) -> tuple[bool, Any]:
    if len(text) < 2 or text[0] not in {"'", '"'}:
        return False, None
    quote = text[0]
    out: list[str] = []
    index = 1
    while index < len(text):
        char = text[index]
        if char == quote:
            if index + 1 < len(text) and text[index + 1] == quote:
                out.append(quote)
                index += 2
                continue
            if text[index + 1:].strip():
                return False, None
            return True, "".join(out)
        out.append(char)
        index += 1
    return False, None


def _plain_filter_value(text: str, *, allow_words: bool = False) -> Any:
    text = text.strip()
    quoted, value = _plain_quoted_value(text)
    if quoted:
        return value
    if not _PLAIN_NUMBER_RE.fullmatch(text):
        # `Title contains Shoe Rack`: bare words are one literal value when nothing else could be meant.
        if allow_words and not re.search(r"""['"=<>]|\bcontains\b""", text, re.IGNORECASE):
            return text
        _plain_where_error()
    number = float(text.replace(",", ""))
    return int(number) if number.is_integer() else number


def parse_plain_where(where: str) -> list[dict[str, Any]]:
    if not where.strip() or len(where) > 1000:
        _plain_where_error()
    filters = []
    for part in _split_plain_where(where):
        mask = _quote_mask(part)
        match = _PLAIN_OPERATOR_RE.search(mask)
        if match is None:
            _plain_where_error()
        column = part[:match.start()].strip()
        value_text = part[match.end():].strip()
        if not column or not value_text or any(char in column for char in "'\""):
            _plain_where_error()
        operator = "contains" if match.group(1).casefold() == "contains" else normalize_operator(match.group(1))
        filters.append({"column": column, "op": operator, "value": _plain_filter_value(value_text, allow_words=operator in {"contains", "eq", "ne"})})
    return filters


def _expand_natural_where(where: Any) -> tuple[list[tuple[Any, int]], list[dict[str, Any]], bool]:
    if not isinstance(where, (list, dict)):
        raise ServerError("invalid_argument", "where must be a filter object, a list of filter objects, or [column, operator, value] triples")
    single_triple = (
        isinstance(where, (list, tuple))
        and len(where) == 3
        and isinstance(where[0], str)
        and isinstance(where[1], str)
    )
    raw_items = [where] if isinstance(where, dict) else [list(where)] if single_triple else list(where or [])
    expanded: list[tuple[Any, int]] = []
    notes: list[dict[str, Any]] = []
    for source_index, item in enumerate(raw_items):
        if isinstance(item, dict):
            entries, natural = natural_filter_entries(item, context=f"where[{source_index}]", harmless_keys=HARMLESS_KEYS)
            if natural:
                for entry in entries:
                    typed = {"field": entry["field"], "value": entry["value"]}
                    if entry["operator"] is not None:
                        typed["operator"] = entry["operator"]
                    expanded.append((typed, source_index))
                    notes.append({
                        "field": f"where[{source_index}]",
                        "given": entry["given"],
                        "interpreted_as": typed,
                        "reason": "natural field/value filter object",
                    })
                continue
        expanded.append((item, source_index))
    return expanded, notes, isinstance(where, dict)


def _normalize_where_object(item: dict[str, Any], index: int, notes: list[dict[str, Any]]) -> None:
    _reject_meaningful_unknown_keys(
        item,
        {"column", "field", "op", "operator", "value", *HARMLESS_KEYS},
        context=f"where[{index}]",
        notes=notes,
    )
    raw_operator = _single_value(item, ("op", "operator"), field="operator", index=index, canonicalize=normalize_operator)
    explicit_operator = raw_operator is not None
    if explicit_operator:
        original = item.get("op", item.get("operator"))
        item["op"] = normalize_operator(raw_operator)
        item.pop("operator", None)
        _note(notes, f"where[{index}].operator", original, item["op"], "operator alias")
    else:
        item["op"] = "eq"
    column = _single_value(item, ("column", "field"), field="column", index=index)
    if column is not None:
        item["column"] = column
        item.pop("field", None)
    if "value" in item:
        item["op"], item["value"], embedded_notes = interpret_filter_value(
            field=str(item.get("column") or item.get("field") or ""),
            operator=str(item["op"]),
            value=item["value"],
            explicit_operator=explicit_operator,
            context=f"where[{index}].value",
        )
        notes.extend(embedded_notes)
    elif item.get("column") not in (None, ""):
        raise ServerError("invalid_argument", f"where[{index}].value is required")
    if not explicit_operator:
        notes.append({
            "field": f"where[{index}].operator",
            "given": None,
            "interpreted_as": item["op"],
            "reason": "omitted filter operator defaults to equality unless the value embeds one",
        })
    for key in HARMLESS_KEYS:
        item.pop(key, None)


def normalize_where_with_notes(where: list[Any] | dict[str, Any] | str | None) -> tuple[list[Any], list[dict[str, Any]]]:
    string_notes: list[dict[str, Any]] = []
    if isinstance(where, str):
        parsed = parse_plain_where(where)
        string_notes.append({
            "field": "where",
            "given": where,
            "interpreted_as": deepcopy(parsed),
            "reason": "plain string filters joined by AND",
        })
        normalized, notes = normalize_where_with_notes(parsed)
        return normalized, [*string_notes, *notes]
    expanded, notes, _was_dict = _expand_natural_where(where or [])
    out = []
    for index, (item, _source_index) in enumerate(expanded):
        item = deepcopy(item)
        if isinstance(item, dict):
            _normalize_where_object(item, index, notes)
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            item = list(item)
            original = item[1]
            item[1] = normalize_operator(item[1])
            _note(notes, f"where[{index}][1]", original, item[1], "operator alias")
            if len(item) >= 3:
                item[1], item[2], embedded_notes = interpret_filter_value(
                    field=str(item[0]),
                    operator=str(item[1]),
                    value=item[2],
                    explicit_operator=True,
                    context=f"where[{index}][2]",
                )
                notes.extend(embedded_notes)
        out.append(item)
    return out, notes


def normalize_where(where: list[Any] | dict[str, Any] | str | None) -> list[Any]:
    return normalize_where_with_notes(where)[0]


def _normalize_one_measure(item: Any, index: int, notes: list[dict[str, Any]]) -> Any:
    if not isinstance(item, dict):
        if isinstance(item, str):
            word = _canonical_word(item)
            return MEASURE_ALIASES.get(word, item)
        return deepcopy(item)
    out = deepcopy(item)
    if len(out) == 1 and not any(key in out for key in ("op", "measure", "fn", "column", "field", "key", "as", "alias", "name")):
        key, value = next(iter(out.items()))
        key_word = MEASURE_ALIASES.get(_canonical_word(key), _canonical_word(key))
        value_word = MEASURE_ALIASES.get(_canonical_word(value), _canonical_word(value)) if isinstance(value, str) else ""
        if value_word in MEASURE_ALIASES.values():
            out = {"measure": value_word, "column": key}
        elif key_word in MEASURE_ALIASES.values():
            out = {"measure": key_word, "column": value}
        notes.append({"field": f"measures[{index}]", "given": item, "interpreted_as": deepcopy(out), "reason": "Mongo-style single-key measure object"})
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


def normalize_measures_with_notes(measures: list[Any] | dict[str, Any] | str | None) -> tuple[list[Any], list[dict[str, Any]]]:
    if measures in (None, ""):
        return [], []
    if not isinstance(measures, list):
        measures = [measures]
    notes: list[dict[str, Any]] = []
    return [_normalize_one_measure(item, index, notes) for index, item in enumerate(measures)], notes


def normalize_measures(measures: list[Any] | dict[str, Any] | str | None) -> list[Any]:
    return normalize_measures_with_notes(measures)[0]


def _as_list(value: Any, field: str, notes: list[dict[str, Any]]) -> list[Any]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        notes.append({"field": field, "given": value, "interpreted_as": [value], "reason": "single string means one item"})
        return [value]
    if isinstance(value, tuple):
        return list(value)
    return list(deepcopy(value))


def _sort_text(item: str) -> tuple[str, str]:
    text = item.strip()
    if len(text) > 1 and text.startswith("-"):
        return text[1:].strip(), "desc"
    if len(text) > 1 and text.startswith("+"):
        return text[1:].strip(), "asc"
    parts = text.rsplit(None, 1)
    if len(parts) == 2 and parts[1].casefold() in {"asc", "ascending", "desc", "descending"}:
        return parts[0], parts[1]
    return text, "asc"


def _sort_parts(item: Any, index: int) -> tuple[Any, Any]:
    if isinstance(item, str):
        return _sort_text(item)
    if isinstance(item, (list, tuple)) and len(item) == 2:
        return item[0], item[1]
    if isinstance(item, dict):
        key = _single_value(item, ("column", "field", "key"), field="sort column", index=index)
        direction = _single_value(item, ("direction", "dir"), field="sort direction", index=index)
        if key not in (None, ""):
            return key, direction or "asc"
    raise ServerError(
        "invalid_argument",
        f"sort[{index}] must be a column string, [column, direction], or {{column, direction}}",
        {"valid_options": [{"column": "Price", "direction": "desc"}, ["Price", "desc"], "Price desc", "-price"]},
    )


def _canonical_sort_object(item: Any) -> bool:
    if not isinstance(item, dict) or item.get("direction") not in {"asc", "desc"} or "dir" in item:
        return False
    columns = [key for key in ("column", "field", "key") if item.get(key) not in (None, "")]
    return len(columns) == 1


def _canonical_sort_input(sort: Any) -> bool:
    if isinstance(sort, dict):
        return _canonical_sort_object(sort)
    if isinstance(sort, (list, tuple)) and sort:
        return all(_canonical_sort_object(item) for item in sort)
    return False


def normalize_sort_with_notes(sort: Any) -> tuple[list[Any], list[dict[str, Any]]]:
    notes: list[dict[str, Any]] = []
    canonical_input = _canonical_sort_input(sort)
    if isinstance(sort, dict) and not any(key in sort for key in ("column", "field", "key", "direction", "dir")):
        raw_items = [{"column": key, "direction": value} for key, value in sort.items()]
        notes.append({"field": "sort", "given": sort, "interpreted_as": raw_items, "reason": "natural column/direction object"})
    elif sort in (None, ""):
        raw_items = []
    elif isinstance(sort, (str, dict)):
        raw_items = [sort]
        if not canonical_input:
            notes.append({"field": "sort", "given": sort, "interpreted_as": raw_items, "reason": "single sort means one sort key"})
    elif (
        isinstance(sort, (list, tuple))
        and len(sort) == 2
        and isinstance(sort[0], str)
        and str(sort[1]).casefold() in {"asc", "ascending", "desc", "descending"}
    ):
        raw_items = [sort]
        notes.append({"field": "sort", "given": sort, "interpreted_as": [dict(zip(("column", "direction"), sort))], "reason": "single column/direction pair"})
    else:
        raw_items = list(sort)
    out = []
    for index, item in enumerate(raw_items):
        key, direction = _sort_parts(item, index)
        direction = {-1: "desc", 1: "asc"}.get(direction, direction)
        direction = {"ascending": "asc", "descending": "desc", "-1": "desc", "1": "asc"}.get(str(direction).casefold(), str(direction).casefold())
        if direction not in {"asc", "desc"}:
            raise ServerError("invalid_argument", f"sort[{index}].direction must be asc or desc", {"valid_options": ["asc", "desc"]})
        out.append({"column": str(key), "direction": direction})
    if out and not canonical_input:
        for note in notes:
            if note.get("field") == "sort":
                note["interpreted_as"] = list(out)
        if not any(note.get("field") == "sort" for note in notes):
            notes.append({"field": "sort", "given": sort, "interpreted_as": list(out), "reason": "parsed sort keys"})
    return out, notes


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


def _lexical_matches(candidates: list[dict[str, Any]], requested: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Whole-token subset match either way, excluding positively contradicted composite titles."""
    wanted_tokens = set(canonical_label(requested).split())
    if not wanted_tokens:
        return [], []
    matches = []
    contradicted = []
    for item in candidates:
        if collection_title_contradiction(requested, str(item.get("title") or ""), str(item.get("label") or "")):
            contradicted.append(item)
            continue
        for text in _candidate_canonicals(item):
            tokens = set(text.split())
            if wanted_tokens <= tokens or tokens <= wanted_tokens:
                matches.append(item)
                break
    return _unique_match(matches), _unique_match(contradicted)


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

    unique_lexical, contradicted_lexical = _lexical_matches(candidates, value)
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
    if contradicted_lexical:
        raise ServerError(
            "unknown_collection",
            f"collection {requested!r} is not on this page",
            {
                "available_collections": available,
                "contradicted_collections": contradicted_lexical[:5],
                "action": "copy a handle or visible title exactly as shown in snapshot",
            },
        )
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


def _unresolved_column(name: Any, specs: list[dict[str, str]]) -> bool:
    if not isinstance(name, str) or not name.strip():
        return False
    matches, _match_class = column_matches(name, specs, allow_partial=True)
    return not matches


def _remember_unknown(unknown: list[dict[str, Any]], field: str, name: Any, specs: list[dict[str, str]], **extra: Any) -> None:
    if _unresolved_column(name, specs):
        existing = next((item for item in unknown if item["name"] == name), None)
        if existing is None:
            unknown.append({"field": field, "name": str(name), **extra})
        elif extra:
            # A projection may mention the field before its filter supplies useful recovery context.
            existing.update(extra)


def _resolve_where_columns(normalized: dict[str, Any], specs: list[dict[str, str]], notes: list[dict[str, Any]]) -> None:
    for index, item in enumerate(normalized["where"]):
        if isinstance(item, dict) and "column" in item:
            item["column"] = _resolve_column_input(item["column"], specs, field=f"where[{index}].column", notes=notes)
        elif isinstance(item, list) and item:
            item[0] = _resolve_column_input(item[0], specs, field=f"where[{index}][0]", notes=notes)


def _resolve_measure_columns(normalized: dict[str, Any], specs: list[dict[str, str]], notes: list[dict[str, Any]]) -> tuple[set[str], dict[str, str]]:
    measure_names = set()
    generated: dict[str, str] = {}
    for index, item in enumerate(normalized["measures"]):
        if not isinstance(item, dict):
            continue
        if item.get("column") not in (None, ""):
            item["column"] = _resolve_column_input(item["column"], specs, field=f"measures[{index}].column", notes=notes)
        if item.get("as"):
            measure_names.add(str(item["as"]).casefold())
        elif item.get("measure") and item.get("column"):
            engine_name = f"{item['measure']}({item['column']})"
            generated[f"{item['measure']}_{_canonical_word(item['column'])}".casefold()] = engine_name
            measure_names.add(engine_name.casefold())
    return measure_names, generated


def _sort_column(item: Any) -> Any:
    if isinstance(item, dict):
        return item.get("column") or item.get("key")
    if isinstance(item, list) and item:
        return item[0]
    return None


def _set_sort_column(item: Any, value: Any) -> None:
    if isinstance(item, dict):
        if "column" in item:
            item["column"] = value
        else:
            item["key"] = value
    elif isinstance(item, list) and item:
        item[0] = value


def _resolve_sort_columns(normalized: dict[str, Any], specs: list[dict[str, str]], notes: list[dict[str, Any]], measure_names: set[str], generated: dict[str, str]) -> None:
    for index, item in enumerate(normalized["sort"]):
        key = _sort_column(item)
        if not isinstance(key, str):
            continue
        replacement = generated.get(key.casefold())
        if replacement is not None:
            notes.append({"field": f"sort[{index}].column", "given": key, "interpreted_as": replacement, "reason": "measure alias uses SQL-style operation_column spelling"})
            key = replacement
            _set_sort_column(item, key)
        if key.casefold() not in measure_names:
            resolved = _resolve_column_input(key, specs, field=f"sort[{index}].column", notes=notes)
            _set_sort_column(item, resolved)


def _remember_unknown_references(normalized: dict[str, Any], specs: list[dict[str, str]], measure_names: set[str]) -> None:
    unknown: list[dict[str, Any]] = []
    for index, name in enumerate(normalized["columns"]):
        _remember_unknown(unknown, f"columns[{index}]", name, specs)
    for index, name in enumerate(normalized["group_by"]):
        _remember_unknown(unknown, f"group_by[{index}]", name, specs)
    for index, item in enumerate(normalized["where"]):
        if isinstance(item, dict):
            _remember_unknown(unknown, f"where[{index}].column", item.get("column"), specs, operator=item.get("op"), value=item.get("value"))
        elif isinstance(item, list) and item:
            _remember_unknown(unknown, f"where[{index}][0]", item[0], specs, operator=item[1] if len(item) > 1 else None, value=item[2] if len(item) > 2 else None)
    for index, item in enumerate(normalized["measures"]):
        if isinstance(item, dict):
            _remember_unknown(unknown, f"measures[{index}].column", item.get("column"), specs)
    for index, item in enumerate(normalized["sort"]):
        key = _sort_column(item)
        if isinstance(key, str) and key.casefold() not in measure_names:
            _remember_unknown(unknown, f"sort[{index}].column", key, specs)
    if unknown:
        normalized["_unknown_columns"] = unknown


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
    _resolve_where_columns(normalized, specs, notes)
    measure_names, generated = _resolve_measure_columns(normalized, specs, notes)
    _resolve_sort_columns(normalized, specs, notes, measure_names, generated)
    _remember_unknown_references(normalized, specs, measure_names)


def normalize_scope(scope: str | None, *, aggregate: bool, population_default: bool = False, notes: list[dict[str, Any]]) -> str:
    if scope in (None, ""):
        if aggregate or population_default:
            if population_default and not aggregate:
                notes.append({
                    "field": "scope", "given": None, "interpreted_as": "traverse",
                    "reason": "sorted reads, or limits beyond the visible rows, default to the whole population of a paginated or sortable collection",
                })
            return "traverse"
        return "visible"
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




def _collection_note(collection: str, match: dict[str, Any]) -> dict[str, Any] | None:
    if str(collection) == match["name"] or match["matched_by"] == "id":
        return None
    return {
        "field": "collection",
        "given": collection,
        "interpreted_as": match["name"],
        "reason": f"unique {match['matched_by']} match",
    }


def _where_column_value(item: Any) -> tuple[str, Any]:
    if isinstance(item, dict):
        return str(item.get("column") or ""), item.get("value")
    if isinstance(item, list) and len(item) >= 3:
        return str(item[0]), item[2]
    return "", None


def _date_controls(page: Page, state: SurfaceState | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for element in page.elements:
        if element.role not in {"textbox", "searchbox", "combobox", "button"}:
            continue
        label = canonical_label(f"{element.text} {element.context}")
        ref = ref_for_element(state, element) if state is not None else ""
        if not ref:
            continue
        if "from" in label or "start date" in label:
            out.setdefault("from", ref)
        if label.startswith("to ") or " end date" in label or canonical_label(element.text) == "to":
            out.setdefault("to", ref)
        if "period" in label or "date range" in label:
            out.setdefault("period", ref)
    return out


def _raise_page_date_filter_hint(page: Page, normalized: dict[str, Any], collection: Collection, state: SurfaceState | None) -> None:
    specs = column_specs(collection)
    known = {canonical_label(spec["id"]) for spec in specs} | {canonical_label(spec["label"]) for spec in specs}
    for item in normalized.get("where") or []:
        column, value = _where_column_value(item)
        if canonical_label(column) in known or canonical_label(column) not in {"year", "date", "period", "date range"}:
            continue
        controls = _date_controls(page, state)
        if not controls:
            continue
        year = int(value) if isinstance(value, int) or str(value).isdigit() else None
        fields = []
        if year and controls.get("from") and controls.get("to"):
            fields = [
                {"ref": controls["from"], "value": f"{year}-01-01"},
                {"ref": controls["to"], "value": f"{year}-12-31"},
            ]
        raise ServerError(
            "unknown_column",
            f"{column!r} is a page-level report date filter, not a row column",
            {
                "available_columns": specs,
                "date_filter_controls": controls,
                "corrected_call": {"tool": "act", "arguments": {"action": {"op": "fill", "fields": fields}}} if fields else None,
                "action": "apply the report date-range controls, then call read_rows again without the year column filter",
            },
        )


def _drop_nongroup_projection(normalized: dict[str, Any], notes: list[dict[str, Any]]) -> None:
    groups = list(normalized.get("group_by") or [])
    columns = list(normalized.get("columns") or [])
    if not groups or not columns or not normalized.get("measures"):
        return
    kept = [column for column in columns if column in groups]
    dropped = [column for column in columns if column not in groups]
    if not dropped:
        return
    normalized["columns"] = kept
    notes.append({
        "field": "columns",
        "given": columns,
        "interpreted_as": kept,
        "reason": f"grouped queries can project only group_by columns; dropped non-grouped columns {dropped}",
    })


def _validate_collection_columns(page: Page, state: SurfaceState | None, collection: Collection, normalized: dict[str, Any], notes: list[dict[str, Any]]) -> None:
    _normalize_column_references(normalized, collection, notes)
    _raise_page_date_filter_hint(page, normalized, collection, state)
    unknown = normalized.pop("_unknown_columns", [])
    if unknown:
        first = unknown[0]
        raise unknown_column_error(
            page,
            state,
            collection,
            name=first["name"],
            unknown_columns=unknown,
            plan=normalized,
            operator=first.get("operator"),
            value=first.get("value"),
        )
    _drop_nongroup_projection(normalized, notes)


def _collection_population_scoped(page: Page, collection: Collection) -> bool:
    coverage = collection.coverage or {}
    pager = collection.pager or {}
    if pager.get("next_ref") is not None or pager.get("prev_ref") is not None:
        return True
    total = coverage.get("total")
    if coverage.get("complete") is False or (isinstance(total, int) and total > len(collection.rows)):
        return True
    if collection.sort:
        return True
    for element in page.elements:
        label = canonical_label(f"{element.text} {element.context}")
        if element.role in {"combobox", "listbox", "button", "link"} and (
            "sort by" in label or "sort direction" in label or "set ascending direction" in label or "set descending direction" in label
        ):
            return True
    return False


def normalize_read_rows_plan(
    page: Page,
    *,
    collection: str,
    columns: list[str] | str | None = None,
    where: list[Any] | dict[str, Any] | str | None = None,
    group_by: list[str] | str | None = None,
    measures: list[Any] | dict[str, Any] | str | None = None,
    sort: list[Any] | dict[str, Any] | str | None = None,
    limit: int | None = None,
    scope: str | None = None,
    state: SurfaceState | None = None,
) -> tuple[str, dict[str, Any]]:
    collection_id, collection_match = resolve_collection_name(page, collection, state)
    notes: list[dict[str, Any]] = []
    collection_note = _collection_note(collection, collection_match)
    if collection_note:
        notes.append(collection_note)
    normalized_where, where_notes = normalize_where_with_notes(where)
    normalized_measures, measure_notes = normalize_measures_with_notes(measures)
    notes.extend(where_notes)
    notes.extend(measure_notes)
    aggregate = bool(group_by or normalized_measures)
    normalized_sort, sort_notes = normalize_sort_with_notes(sort)
    notes.extend(sort_notes)
    collection_obj = next((item for item in page.collections if item.id == collection_id), None)
    population_default = bool(
        collection_obj is not None
        and _collection_population_scoped(page, collection_obj)
        and (normalized_sort or (isinstance(limit, int) and not isinstance(limit, bool) and limit > len(collection_obj.rows)))
    )
    normalized = {
        "collection": collection_id,
        "collection_match": collection_match,
        "columns": _as_list(columns, "columns", notes),
        "where": normalized_where,
        "group_by": _as_list(group_by, "group_by", notes),
        "measures": normalized_measures,
        "sort": normalized_sort,
        "limit": limit,
        "scope": normalize_scope(scope, aggregate=aggregate, population_default=population_default, notes=notes),
    }
    if collection_obj is not None:
        _validate_collection_columns(page, state, collection_obj, normalized, notes)
    normalized["interpreted_as"] = notes
    return collection_id, normalized
