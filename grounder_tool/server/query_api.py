"""Typed collection querying and immutable-population traversal operations."""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import asdict, dataclass, replace
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlparse

from grounder.records import Collection, Element, Page, Row
from grounder_tool.pager import pager_next, pager_prev
from grounder_tool.query import QueryError, run_query, validate_query_plan
from grounder_tool.query.schema import column_matches, column_specs
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.errors import ServerError
from grounder_tool.server.collection_identity import unique_collection_source
from grounder_tool.server.inputs import normalize_read_rows_plan
from grounder_tool.server.linked_reads import LINKED_TIME_BUDGET_SECONDS, _retriable_error_outcome, attach_linked_results, collection_linked_read_hint, rank_linked_hint, select_row_link
from grounder_tool.server.refs import SurfaceState, expand_ref, fingerprint_page, ref_for_element
from grounder_tool.server.semantic import canonical_label
from grounder_tool.server.serialization import jsonable
from grounder_tool.server.sql_rows import execute_sql
from grounder_tool.server.native_sort import (
    NATIVE_SORT_PROBE_JS,
    active_plan_if_sorted,
    parse_probe_result,
    plan_from_controls,
)
from grounder_tool.server.static_population import DEFAULT_POPULATION_TIME_BUDGET_SECONDS, MAX_PAGE_SIZE, larger_page_size_target, pagination_plan, population_base_key, static_catalog_population
from grounder_tool.server.traverse import (
    CONTINUATION_STOP_REASONS,
    DEFAULT_TRAVERSE_MAX_PAGES,
    DEFAULT_TRAVERSE_ROW_LIMIT,
    MAX_TRAVERSE_PAGES,
    canonical_query,
    find_collection,
    population_info,
    rediscover_collection,
    row_population_fingerprint,
    traverse_collection,
)


_NUMBER_OR_UNIT_RE = re.compile(
    r"^(?:"
    r"(?P<prefix_currency>[$€£¥₹₩₽])\s*(?P<prefix_number>-?\d[\d,]*(?:\.\d+)?)|"
    r"(?P<suffix_number>-?\d[\d,]*(?:\.\d+)?)\s*(?P<suffix_currency>[$€£¥₹₩₽])|"
    r"(?P<percent_number>-?\d[\d,]*(?:\.\d+)?)\s*(?P<percent>%)|"
    r"(?P<unit_number>-?\d[\d,]*(?:\.\d+)?)\s*(?P<unit>(?:mm|cm|m|km|in|inch|inches|ft|foot|feet|oz|lb|lbs|g|kg|ml|l)\.?)|"
    r"(?P<plain_number>-?\d[\d,]*(?:\.\d+)?)"
    r")$",
    re.IGNORECASE,
)


def _population_cursor_key(request: "QueryRequest") -> str:
    """Scan identity for continuation validation: what the walk covers, independent of presentation.

    Row filters, limits and column selections only decide which already-scanned rows are shown,
    so restating them differently on resume keeps the continuation valid. SQL text and requested
    ordering change what the answer means rather than just how rows are displayed, so they stay
    part of the identity and a mismatch is still invalid_cursor.
    """
    return json.dumps({
        "surface": request.surface,
        "collection": str(request.collection),
        "scope": request.scope,
        "sql": str(request.sql) if request.sql is not None else None,
        "sort": jsonable(list(request.sort or [])),
    }, sort_keys=True, separators=(",", ":"))


def _unit_sort_class(unit: str) -> str:
    value = unit.strip().casefold().rstrip(".")
    value = {"inch": "in", "inches": "in", "foot": "ft", "feet": "ft", "lbs": "lb"}.get(value, value)
    if value in {"$", "€", "£", "¥", "₹", "₩", "₽"}:
        return f"currency:{value}"
    if value == "%":
        return "unit:%"
    return f"unit:{value}" if value else "number"


def _numeric_sort_parts(value: Any, unit: str = "") -> tuple[float, str] | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value), _unit_sort_class(unit)
    if not isinstance(value, str):
        return None
    match = _NUMBER_OR_UNIT_RE.fullmatch(value.strip())
    if match is None:
        return None
    parts = match.groupdict()
    token = (
        parts.get("prefix_number") or parts.get("suffix_number") or parts.get("percent_number")
        or parts.get("unit_number") or parts.get("plain_number")
    )
    try:
        number = float(str(token).replace(",", ""))
    except (TypeError, ValueError):
        return None
    if parts.get("prefix_currency") or parts.get("suffix_currency"):
        return number, _unit_sort_class(str(parts.get("prefix_currency") or parts.get("suffix_currency")))
    if parts.get("percent"):
        return number, _unit_sort_class("%")
    if parts.get("unit"):
        return number, _unit_sort_class(str(parts["unit"]))
    return number, _unit_sort_class(unit)

LONG_PAGED_READ_PAGES = 5
PAGE_SIZE_TIMEOUT_SECONDS = 10.0
READ_ROWS_TOTAL_TIME_BUDGET_SECONDS = 20.0


@dataclass(frozen=True)
class QueryRequest:
    """Validated input bundle for one typed collection query."""

    surface: str
    collection: str
    columns: list[str] | None
    where: list[Any] | None
    group_by: list[str] | None
    measures: list[Any] | None
    sort: list[Any] | None
    limit: int | None
    scope: str
    cursor: str | None
    max_pages: int
    collection_match: dict[str, Any] | None
    sql: str | None = None
    subgoal: str = ""
    population_time_budget_seconds: float = DEFAULT_POPULATION_TIME_BUDGET_SECONDS
    detail: str = "compact"
    use_static_index: bool = False
    static_max_pages: int | None = None
    max_pages_explicit: bool = True
    linked: str | None = None


def _sql_visible_columns(data: dict[str, Any], sql_text: str) -> set[str] | None:
    """Map simple SQL output names back to source columns; unknown aliases conservatively mean all."""
    if re.search(r"\bselect\s+\*", sql_text, re.I):
        return None
    sql_meta = data.get("sql") or {}
    output_names = {str(name).casefold() for name in data.get("columns") or []}
    visible = {
        str(column["id"]) for column in sql_meta.get("columns") or []
        if str(column.get("sql") or "").casefold() in output_names or str(column.get("id") or "").casefold() in output_names
    }
    return visible or None


def _duplicate_row_groups(rows: list[Any], *, max_groups: int = 5) -> list[list[int]]:
    """Zero-based groups of rows identical across every projected output column."""
    positions: dict[str, list[int]] = {}
    rows_by_key: dict[str, Any] = {}
    for index, row in enumerate(rows or []):
        try:
            key = json.dumps(row, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            continue
        positions.setdefault(key, []).append(index)
        rows_by_key[key] = row
    groups = [indices for key, indices in positions.items() if len(indices) > 1 and isinstance(rows_by_key.get(key), list)]
    groups.sort(key=lambda indices: (indices[0], len(indices)))
    return groups[:max_groups]


_ORDER_BY_RE = re.compile(r"\border\s+by\b", re.I)
MAX_TIE_NOTE_VALUES = 6


def _numeric_cell(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict) and isinstance(value.get("value"), (int, float)) and not isinstance(value.get("value"), bool):
        return float(value["value"])
    return None


def rank_tie_note(rows: list[Any], columns: list[Any], sql: str) -> dict[str, Any] | None:
    """For an ordered SQL result whose leading ranks tie, show how row rank and distinct-value rank differ.

    "The 5th most" can mean the 5th row or the rows holding the 5th distinct value; with ties these differ."""
    if not sql or not _ORDER_BY_RE.search(sql) or not rows or not all(isinstance(row, list) for row in rows):
        return None
    width = len(rows[0])
    for index in range(width):
        values = [_numeric_cell(row[index]) if index < len(row) else None for row in rows]
        if any(value is None for value in values):
            continue
        descending = all(a >= b for a, b in zip(values, values[1:]))
        ascending = all(a <= b for a, b in zip(values, values[1:]))
        if not (descending or ascending) or len(set(values)) == len(values):
            continue
        head = values[: max(10, MAX_TIE_NOTE_VALUES * 2)]
        if len(set(head)) == len(head):
            continue  # ties only far down the result do not change a leading rank
        distinct: list[dict[str, Any]] = []
        for position, value in enumerate(values, start=1):
            if distinct and distinct[-1]["value"] == value:
                distinct[-1]["rows"][1] = position
                continue
            if len(distinct) >= MAX_TIE_NOTE_VALUES:
                break
            shown = int(value) if value == int(value) else value
            distinct.append({"value": shown, "rows": [position, position]})
        name = str(columns[index]) if index < len(columns) else str(index)
        return {
            "column": name.strip('"'),
            "distinct_ranks": [{"rank": rank, "value": item["value"], "rows": f"{item['rows'][0]}-{item['rows'][1]}" if item["rows"][0] != item["rows"][1] else str(item["rows"][0])} for rank, item in enumerate(distinct, start=1)],
            "note": "values tie, so the Nth row and the rows holding the Nth distinct value differ; for an 'Nth most/least' request, pick the reading it means",
        }
    return None

MAX_RESULT_LINKS = 50
COMPACT_COVERAGE_KEYS = ("seen", "total", "complete", "overlap_rows", "coverage_note", "pages", "pages_expected", "state", "stop_reason", "scan_stop_reason", "population_scope", "query_sufficient", "best_first_definitive", "definitive_for", "native_sort")


def _present(value: Any) -> bool:
    return value not in (None, "", [], {})


def _compact_coverage(coverage: dict[str, Any]) -> dict[str, Any]:
    out = {key: coverage[key] for key in COMPACT_COVERAGE_KEYS if coverage.get(key) is not None}
    if coverage.get("stop_reason") == "row_bound" and coverage.get("row_limit") is not None:
        out["row_limit"] = coverage["row_limit"]
    for key in ("unvisited", "collapsed_rows"):
        if coverage.get(key):
            out[key] = coverage[key]
    return out


def _compact_ties(ties: dict[str, Any]) -> dict[str, Any] | None:
    if not ties.get("boundary") and not ties.get("groups"):
        return None
    return {key: value for key, value in ties.items() if _present(value) or key in {"boundary", "groups"}}


def _relative_link(href: str, base_url: str) -> str:
    """Keep compact row actions host-relative when they stay on the current origin."""
    if not href or not base_url:
        return href
    target, base = urlparse(href), urlparse(base_url)
    if target.scheme and (target.scheme, target.hostname, target.port) != (base.scheme, base.hostname, base.port):
        return href
    if not target.netloc:
        return href
    out = target.path or "/"
    if target.query:
        out += f"?{target.query}"
    if target.fragment:
        out += f"#{target.fragment}"
    return out


def _compact_row_links(data: dict[str, Any], page_url: str) -> list[str | None]:
    links = data.get("links") or {}
    row_keys = data.get("row_keys") or []
    if not links or not row_keys:
        return []
    compact: list[str | None] = []
    row_count = len(data.get("rows") or row_keys)
    for item in row_keys[:row_count]:
        if isinstance(item, list):
            compact.append(None)
            continue
        href = links.get(str(item))
        compact.append(_relative_link(href, page_url) if href else None)
    while len(compact) < row_count:
        compact.append(None)
    return compact if any(compact) else []


def _project_binding_rows(binding: dict[str, Any], row_keys: list[Any]) -> dict[str, Any]:
    """Attach projected row positions so compact consumers need neither verbose row_keys nor positional guesses."""
    projected = {
        str(key): index for index, key in enumerate(row_keys)
        if not isinstance(key, list)
    }
    out = dict(binding)
    for section in ("matches", "excluded_sample", "abstained_sample"):
        entries = []
        for entry in binding.get(section) or []:
            item = dict(entry)
            index = projected.get(str(item.get("row_key") or ""))
            if index is not None:
                item["row"] = index
            entries.append(item)
        if entries:
            out[section] = entries
    return out


def _predicate_text_column(collection: Collection, types: dict[str, str]) -> str | None:
    """Only suggest substring filtering on a uniquely addressable text field."""
    specs = column_specs(collection)
    text = [spec for spec in specs if types.get(spec["id"]) == "string"]
    names = [spec for spec in text if any(
        canonical_label(spec[key]) in {"title", "name"} for key in ("id", "label")
    )]
    candidates = names or text
    if len(candidates) != 1:
        return None
    column = candidates[0]["id"]
    return column if len(column_matches(column, specs)[0]) == 1 else None


def _predicate_template(request: QueryRequest, where: list[list[str]]) -> dict[str, Any]:
    arguments = {
        "surface": request.surface, "collection": request.collection,
        "scope": request.scope, "sort": request.sort, "where": where,
    }
    for key in ("columns", "linked", "subgoal", "limit"):
        value = getattr(request, key)
        if value is not None and value != "":
            arguments[key] = value
    if request.max_pages_explicit:
        arguments["max_pages"] = request.max_pages
    if request.population_time_budget_seconds != DEFAULT_POPULATION_TIME_BUDGET_SECONDS:
        arguments["population_time_budget_seconds"] = request.population_time_budget_seconds
    return {
        "tool": "read_rows", "arguments": arguments,
        "note": "Only for a user-confirmed substring. Replace the placeholder and restart this search without a cursor.",
    }


def _ranked_search_evidence(
    data: dict[str, Any], page: Page, collection: Collection, request: QueryRequest,
) -> dict[str, Any] | None:
    """Separate a broad source search from predicates actually checked by this query.

    Search parameters describe the source, not an implicit AND over row titles. Keep
    repeated parameters and their site-defined semantics; never turn them into where.
    """
    if not request.sort or request.sql is not None or request.measures or request.group_by or data["coverage"].get("complete"):
        return None
    source = urlparse(page.url)
    if source.scheme not in {"http", "https"}:
        return None
    source_query = [
        [key, value] for key, value in parse_qsl(source.query)
        if key.casefold() in {"q", "query", "search", "search_query", "term", "keyword", "keywords"}
    ]
    scope = data.get("scope") or {}
    source_filter = scope.get("source_filter")
    if not source_query and not source_filter:
        return None
    coverage = data["coverage"]
    total, seen = coverage.get("total"), coverage.get("seen")
    broad = (
        isinstance(total, int) and isinstance(seen, int) and total > 0 and seen / total < 0.25
    ) or (total is None and not coverage.get("complete"))
    if not broad:
        return None
    answerability = data["answerability"]
    guarantee = "requested_query" if answerability["definitive"] else (
        "first_match" if answerability["winner_definitive"] else "sample_only"
    )
    evidence = {
        "source_match": "site_defined",
        "where": data.get("filters") or [],
        "sort": data.get("sort") or [],
        "ordering": "native" if coverage.get("native_sort") else "local",
        "guarantee": guarantee,
        "guarantee_scope": "source_results_with_explicit_where_only",
        "next_step": {
            "action": "verify_required_attributes_or_set_where",
            "columns": [column["id"] for column in collection.columns],
            "preserve": ["sort", "source_query", "source_filter"],
        },
    }
    if source_query:
        evidence["source_query"] = source_query
    if source_filter:
        evidence["source_filter"] = source_filter
    if not request.where and not evidence["where"] and guarantee != "first_match":
        column = _predicate_text_column(collection, data.get("column_types") or {})
        if column:
            where = [[column, "contains", "<user-confirmed substring>"]]
            if guarantee == "sample_only":
                evidence["predicate_template"] = _predicate_template(request, where)
            elif coverage.get("native_sort"):
                # The requested prefix is valid. Show how to narrow it without
                # claiming the site enforced an unstated attribute.
                evidence["where_example"] = where
    return evidence


def compact_query_data(data: dict[str, Any], page_url: str = "", linked_hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Project a query result to the operational default while `detail="full"` retains diagnostics."""
    full_coverage = dict(data.get("coverage") or {})
    coverage = _compact_coverage(full_coverage)
    compact: dict[str, Any] = {"coverage": coverage, "partial": bool(data.get("partial"))}
    for key in ("warnings", "binding", "answer_format", "interpreted_as", "linked", "linked_coverage", "linked_note", "duplicate_rows", "source_url"):
        if _present(data.get(key)):
            compact[key] = data[key]
    if search := data.get("ranked_search"):
        # The source filter, sort and visible columns already accompany the rows.
        # Keep the actual predicates separate from the site's relevance ranking.
        ranked = {"guarantee": search["guarantee"], "where": search["where"]}
        if "source_query" in search:
            pairs = search["source_query"]
            if len(pairs) <= 4 and sum(len(value) for _, value in pairs) <= 120:
                ranked["site_search"] = pairs
            else:
                ranked["site_search_omitted"] = True
        if not coverage.get("definitive_for") or ranked["where"]:
            ranked["scope"] = "Site results only. Use where for required attributes."
        for key in ("predicate_template", "where_example"):
            if key in search:
                ranked[key] = search[key]
        compact["ranked_search"] = ranked
        if isinstance(coverage.get("native_sort"), dict):
            # URL implementation details remain available with detail=full.
            coverage["native_sort"] = {
                k: v for k, v in coverage["native_sort"].items()
                if k not in {"option_value", "order_parameter", "direction_parameter", "reason"}
            }
    source = data.get("source_collection") if isinstance(data.get("source_collection"), dict) else {}
    collection = data.get("collection") or source.get("id")
    if _present(collection):
        compact["collection"] = collection
    if _present(data.get("headers")):
        compact["headers"] = data["headers"]
    elif _present(data.get("columns")):
        compact["columns"] = data["columns"]
    rows = data.get("rows") or []
    row_count = len(rows)
    compact["row_count"] = row_count
    compact["rows"] = rows
    matched = full_coverage.get("matched")
    if isinstance(matched, int) and (matched != coverage.get("seen") or matched != row_count):
        coverage["matched"] = matched
    if data.get("truncated") is True:
        compact["truncated"] = True
    static_index = full_coverage.get("static_index") if isinstance(full_coverage.get("static_index"), dict) else {}
    error_count = len(data.get("errors") or [])
    if not error_count:
        error_count = int(static_index.get("error_count") or len(static_index.get("errors") or []))
    incomplete = not bool(coverage.get("complete", True))
    insufficient = incomplete and not bool(full_coverage.get("query_sufficient"))
    if insufficient or error_count:
        evidence = str(full_coverage.get("end_evidence") or "")
        if evidence:
            coverage["end_evidence"] = evidence[:180]
        if error_count:
            coverage["error_count"] = error_count
        if (data.get("coverage_guidance") or {}).get("next_call"):
            action = "for complete coverage, copy coverage_guidance.next_call"
        elif data.get("continuation"):
            action = "resume the top-level next cursor only if complete coverage is required"
        elif coverage.get("stop_reason") == "static_fetch_incomplete" and static_index.get("stalled_reads"):
            action = "after the timeout clears, retry the same read without a cursor to fill the gap"
        elif (data.get("scope") or {}).get("requested") == "visible":
            action = "if the task needs all rows, rerun this read_rows call with scope='traverse'"
        else:
            action = "narrow the query or inspect coverage before treating rows as definitive"
        compact["continuation_action"] = action
    ties = _compact_ties(dict(data.get("ties") or {}))
    if ties is not None:
        compact["ties"] = ties
    null_counts = {key: value for key, value in (data.get("null_counts") or {}).items() if value}
    if null_counts:
        compact["null_counts"] = null_counts
    scope = data.get("scope") or {}
    source_scope = {
        key: scope[key] for key in ("source_filter", "source_sort")
        if _present(scope.get(key))
    }
    if source_scope:
        compact["scope"] = source_scope
    if _present(data.get("measure_meta")):
        compact["measure_meta"] = data["measure_meta"]
    if _present(data.get("continuation_hint")):
        compact["continuation_hint"] = data["continuation_hint"]
    if isinstance(compact.get("binding"), dict):
        compact["binding"] = _project_binding_rows(compact["binding"], data.get("row_keys") or [])
    if linked_hint is not None:
        compact["link_hint"] = linked_hint
    row_links = _compact_row_links(data, page_url)
    if row_links:
        compact["links"] = row_links
        compact["link_call"] = {"tool": "open", "arguments": {"destination": "<link>"}}
        if _present(data.get("links_note")):
            compact["links_note"] = data["links_note"]
    guidance = data.get("coverage_guidance")
    if isinstance(guidance, dict) and _present(guidance.get("next_call")):
        compact["coverage_guidance"] = {
            "action": guidance.get("action"),
            "next_call": guidance["next_call"],
        }
    return compact


def _evidence_surfaces_before_rows(data: dict[str, Any]) -> dict[str, Any]:
    """Keep compact binding/form metadata ahead of potentially large row payloads in serialized responses."""
    ordered = {}
    for key in ("coverage", "partial", "answerability", "warnings", "binding", "answer_format"):
        if key in data:
            ordered[key] = data[key]
    for key, value in data.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


class QueryOperationsMixin:
    # ---- typed query and traversal ---------------------------------------------------------

    def _click_collection_control(self, state: SurfaceState, page: Page, collection: Collection, direction: str) -> None:
        control_ref = pager_next(collection) if direction == "next" else pager_prev(collection)
        if control_ref is None:
            raise ServerError(f"no_{direction}", f"the collection has no {direction} control")
        element = None
        if isinstance(control_ref, int):
            element = next((item for item in page.elements if item.id == control_ref), None)
        elif isinstance(control_ref, str) and expand_ref(control_ref, state.id) in state.refs:
            element = state.refs[expand_ref(control_ref, state.id)]
        if element is None or not element.node_id:
            raise ServerError("stale_ref", f"the collection {direction} control is not resolvable")
        adapter = self._adapter(state)
        resolution = adapter.resolve(state.id, element.node_id)
        if resolution is None or not resolution.get("enabled", False):
            raise ServerError("disabled", f"the collection {direction} control is not enabled")
        href = str((resolution or {}).get("href") or "")
        scheme = urlparse(href).scheme
        if href and scheme and scheme not in self.allowed_schemes:
            raise ServerError("navigation_refused", f"pager navigates to disallowed scheme {scheme!r}")
        state.image_revision = None
        state.image_frame = None
        pager = collection.pager or {}
        if str(pager.get("kind") or "") == "scroll":
            # Desktop virtualized lists advance by scrolling, not clicking: the pager ref is a row of the
            # collection and the adapter walks from it to the nearest scrollable owner. Forward steps move
            # one viewport so every row realizes; backward rewind jumps many viewports because intermediate
            # rows do not need to realize and scrolling clamps at the boundary.
            op = {"op": "scroll", "direction": "down" if direction == "next" else "up"}
            if direction == "prev":
                op["pages"] = 10
            state.mutations += 1
            adapter.dispatch(state.id, op, element.node_id)
            return
        state.mutations += 1
        adapter.dispatch(state.id, {"op": "click"}, element.node_id)

    def _click_collection_next(self, state: SurfaceState, page: Page, collection: Collection) -> None:
        self._click_collection_control(state, page, collection, "next")

    def _click_collection_prev(self, state: SurfaceState, page: Page, collection: Collection) -> None:
        self._click_collection_control(state, page, collection, "prev")

    @staticmethod
    def _valid_limit(request: QueryRequest) -> int | None:
        limit = request.limit
        if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0:
            return limit
        return None

    @classmethod
    def _population_row_limit(cls, request: QueryRequest) -> int:
        limit = cls._valid_limit(request)
        if (
            limit is not None
            and not request.where
            and not request.sort
            and not request.sql
            and not request.group_by
            and not request.measures
        ):
            return min(DEFAULT_TRAVERSE_ROW_LIMIT, limit)
        return DEFAULT_TRAVERSE_ROW_LIMIT

    def _matched_limit_stop(self, request: QueryRequest, page: Page, collection: Collection):
        limit = self._valid_limit(request)
        if (
            limit is None
            or not request.where
            or request.sort
            or request.sql
            or request.group_by
            or request.measures
        ):
            return None

        def enough_matches(rows) -> bool:
            return self._matched_count(page, collection, list(rows), request) >= limit

        return enough_matches

    def _traverse(self, state: SurfaceState, collection_name: str, max_pages: int, cursor_state: dict[str, Any] | None, reference_collection: Collection | None = None, semantic_name: str = "", initial_page: Page | None = None, time_budget_seconds: float | None = None, row_limit: int = DEFAULT_TRAVERSE_ROW_LIMIT, matched_stop=None):
        """Compatibility orchestration shim used by older in-repo tooling."""
        return traverse_collection(
            extract=lambda: self._extract(state),
            extract_candidate=lambda: self._extract(state, allow_cache=False),
            click_next=lambda page, collection: self._click_collection_next(state, page, collection),
            click_prev=lambda page, collection: self._click_collection_prev(state, page, collection),
            fingerprint_page=fingerprint_page,
            collection_name=collection_name,
            max_pages=max_pages,
            cursor_state=cursor_state,
            row_limit=row_limit,
            reference_collection=reference_collection,
            semantic_name=semantic_name,
            initial_page=initial_page,
            time_budget_seconds=time_budget_seconds,
            matched_stop=matched_stop,
        )

    @staticmethod
    def _clone_collection(collection: Collection) -> Collection:
        return Collection.from_dict(collection.to_dict())

    @staticmethod
    def _population_capture_key(state: SurfaceState, collection: Collection, revision: int) -> str:
        payload = {
            "surface": state.id,
            "collection": collection.id,
            "filter": collection.filter or "",
            "sort": collection.sort or "",
            "freshness_revision": revision,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":"))

    def _remember_population_capture(self, key: str, collection: Collection, traversal: dict[str, Any], coverage_hint: dict[str, Any] | None = None) -> None:
        while len(self.population_captures) >= self.max_population_captures:
            self.population_captures.pop(next(iter(self.population_captures)), None)
        public_traversal = {k: v for k, v in traversal.items() if not k.startswith("_")}
        hint = dict(coverage_hint or {})
        hint["private_traversal"] = {k: v for k, v in traversal.items() if k.startswith("_")}
        self.population_captures[key] = (self._clone_collection(collection), jsonable(public_traversal), jsonable(hint))

    def _remember_population_capture_keys(self, keys: list[str], collection: Collection, traversal: dict[str, Any], coverage_hint: dict[str, Any]) -> None:
        for key in dict.fromkeys(keys):
            self._remember_population_capture(key, collection, traversal, coverage_hint)

    @staticmethod
    def _validate_query_request(request: QueryRequest) -> None:
        if request.scope not in {"visible", "loaded", "traverse"}:
            raise ServerError("invalid_argument", "scope must be visible, loaded or traverse")
        if request.detail not in {"compact", "full"}:
            raise ServerError("invalid_argument", "detail must be compact or full", {"valid_options": ["compact", "full"]})
        max_pages = request.max_pages
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or not 1 <= max_pages <= MAX_TRAVERSE_PAGES:
            raise ServerError("invalid_argument", f"max_pages must be an integer between 1 and {MAX_TRAVERSE_PAGES}")
        budget = request.population_time_budget_seconds
        if isinstance(budget, bool) or not isinstance(budget, (int, float)) or not 1 <= float(budget) <= 300:
            raise ServerError("invalid_argument", "population_time_budget_seconds must be a number between 1 and 300")

    def _prepare_query(self, request: QueryRequest):
        state = self._state(request.surface)
        self._validate_query_request(request)
        canonical = canonical_query(
            request.collection, request.columns, request.where, request.group_by,
            request.measures, request.sort, request.limit, request.scope, request.sql, request.linked,
        )
        cursor_state = self.cursors.get(
            request.cursor, canonical=canonical, surface=request.surface,
            population_key=_population_cursor_key(request),
        ) if request.cursor else None
        initial_page = self._extract(state)
        initial_collection = find_collection(initial_page, request.collection)
        # Reject malformed plans and unknown headers before any pager control is dispatched.
        if request.sql is None:
            validate_query_plan(
                initial_collection,
                list(request.columns or []),
                list(request.where or []),
                list(request.group_by or []),
                list(request.measures or []),
                list(request.sort or []),
                request.limit,
            )
        return state, canonical, cursor_state, initial_page, initial_collection

    def _cached_population(
        self,
        initial_page: Page,
        initial_collection: Collection,
        capture_key: str,
        request: QueryRequest,
    ) -> tuple[Page, Collection, dict[str, Any]] | None:
        cached = self.population_captures.get(capture_key)
        if cached is None:
            return None
        cached_collection, cached_traversal, coverage_hint = cached
        complete = bool(cached_traversal.get("complete"))
        if not complete:
            # A partial capture is reusable only for the same row selection/order when the
            # explicit row limit is already satisfied. Columns and linked-page probes do not
            # alter the population scan, so they are deliberately absent from this shape.
            if request.sql or request.group_by or request.measures:
                return None
            if coverage_hint.get("where") != jsonable(list(request.where or [])):
                return None
            if coverage_hint.get("sort") != jsonable(list(request.sort or [])):
                return None
            if not isinstance(request.limit, int) or isinstance(request.limit, bool) or request.limit < 1:
                return None
            if int(coverage_hint.get("matched_rows") or 0) < request.limit:
                return None
        merged = self._clone_collection(cached_collection)
        traversal = dict(cached_traversal)
        private_traversal = coverage_hint.get("private_traversal")
        if isinstance(private_traversal, dict):
            traversal.update(private_traversal)
        evidence = (
            "reused the immutable complete capture because surface, collection, filter, sort and freshness revision are unchanged"
            if complete else
            "reused the cached partial population because it already satisfies this row selection and explicit limit"
        )
        traversal.update({
            "cache_reused": True,
            "end_evidence": evidence,
            "ui": {
                "left_at": {
                    "page_label": (initial_collection.pager or {}).get("page_label", ""),
                    "has_next": pager_next(initial_collection) is not None,
                    "has_prev": pager_prev(initial_collection) is not None,
                },
                "url": initial_page.url,
            },
        })
        page = replace(initial_page, collections=[merged, *[c for c in initial_page.collections if c.id != merged.id]])
        return page, merged, traversal

    @staticmethod
    def _probable_static_page_count(page: Page, collection: Collection) -> int | None:
        """Estimate traversal pages after the larger static page size that can be derived locally."""
        total = collection.coverage.get("total")
        rows_per_page = len(collection.rows)
        if not isinstance(total, int) or total <= 0 or not rows_per_page:
            return None
        next_ref = dict(collection.pager or {}).get("next_ref")
        element = next((item for item in page.elements if item.id == next_ref), None)
        next_url = urljoin(page.url, element.href) if element is not None and element.href else ""
        effective_size = rows_per_page
        if not next_url:
            return None
        if math.ceil(total / rows_per_page) > 1 and not pagination_plan(page.url, next_url, total, rows_per_page)[0]:
            return None
        target = larger_page_size_target(page, collection, next_url)
        if target is not None:
            effective_size = target[1]
        return math.ceil(total / max(1, effective_size))

    @staticmethod
    def _native_sort_spec(request: QueryRequest) -> tuple[str, str, int, int, str, bool, int | None] | None:
        """Return ordering plus scan requirements for a server-orderable read.

        Filters do not disqualify native ordering: even when the matching rows are sparse, a
        best-first scan of the site's own ordering is cheaper and more meaningful than scanning an
        arbitrary page order. ``required_rows`` is the explicit limit when one was supplied.
        """
        if request.scope != "traverse" or request.group_by:
            return None
        if len(request.sort or []) == 1 and not request.measures:
            item = (request.sort or [])[0]
            if not isinstance(item, dict):
                return None
            column = str(item.get("column") or item.get("key") or "")
            direction = str(item.get("direction") or "").casefold()
            limit = request.limit
            if not column or direction not in {"asc", "desc"} or isinstance(limit, bool) or (limit is not None and (not isinstance(limit, int) or limit < 1)):
                return None
            filtered = bool(request.where)
            desired = (limit + 1) if isinstance(limit, int) and not filtered else DEFAULT_TRAVERSE_ROW_LIMIT
            required = limit if isinstance(limit, int) else 0
            return column, direction, desired, required, "sort", filtered, limit
        if not request.sort and not request.columns and not request.where and len(request.measures or []) == 1:
            measure = (request.measures or [])[0]
            op = ""
            column = ""
            if isinstance(measure, dict):
                op = str(measure.get("measure") or measure.get("op") or "").casefold()
                column = str(measure.get("column") or "")
            elif isinstance(measure, str):
                match = re.fullmatch(r"(min|max)\(([^)]+)\)", measure.strip(), re.I)
                if match:
                    op, column = match.group(1).casefold(), match.group(2)
            if op in {"min", "max"} and column:
                return column, "asc" if op == "min" else "desc", 2, 1, f"{op}_measure", False, 1
        return None

    @staticmethod
    def _matched_count(page: Page, collection: Collection, rows: list[Any], request: QueryRequest) -> int:
        """Count rows matching the validated filters inside one already gathered native-ordered prefix."""
        if not request.where:
            return len(rows)
        if not collection.columns:
            return 0
        first_column = str(collection.columns[0].get("id") or "")
        if not first_column:
            return 0
        probe_collection = replace(
            collection,
            rows=list(rows),
            coverage={"seen": len(rows), "total": len(rows), "complete": True, "state": "loaded"},
        )
        probe_page = replace(page, collections=[probe_collection])
        try:
            result = run_query(probe_page, probe_collection.id, [first_column], list(request.where or []), [], [], [], None)
        except QueryError:
            return 0
        return int(result.pre_limit_count or len(result.rows or []))

    def _probe_native_sort_controls(self, state: SurfaceState) -> list[dict[str, Any]]:
        adapter = self._adapter(state)
        evaluate = getattr(adapter, "evaluate_readonly", None)
        if evaluate is None:
            return []
        try:
            return parse_probe_result(evaluate(state.id, NATIVE_SORT_PROBE_JS))
        except Exception:
            return []

    def _native_sort_plan(self, page: Page, collection: Collection, column: str, direction: str, state: SurfaceState):
        active = active_plan_if_sorted(page, collection, column, direction)
        if active is not None:
            return active
        controls = self._probe_native_sort_controls(state)
        return plan_from_controls(page, collection, column, direction, controls)

    @staticmethod
    def _rows_match_native_order(collection: Collection, column: str, direction: str) -> bool:
        entries: list[tuple[Any, tuple[float, str] | None]] = []
        for row in collection.rows:
            cell = next((item for item in row.cells if item.column == column), None)
            if cell is None:
                return False
            raw = cell.value if cell.value is not None else canonical_label(cell.text)
            numeric = _numeric_sort_parts(cell.text, cell.unit)
            if numeric is None:
                numeric = _numeric_sort_parts(cell.value, cell.unit)
            entries.append((raw, numeric))
        total = collection.coverage.get("total")
        required = min(2, total) if isinstance(total, int) and not isinstance(total, bool) and total > 0 else 2
        if len(entries) < required:
            return False
        numeric_types = {numeric is not None for _raw, numeric in entries}
        if len(numeric_types) != 1:
            return False
        if numeric_types.pop():
            classes = {str(numeric[1]) for _raw, numeric in entries if numeric is not None}
            if len(classes) == 1:
                values = [float(numeric[0]) for _raw, numeric in entries if numeric is not None]
            else:
                values = [str(raw).casefold() for raw, _numeric in entries]
        else:
            values = [str(raw).casefold() for raw, _numeric in entries]
        if direction == "desc":
            return all(left >= right for left, right in zip(values, values[1:]))
        return all(left <= right for left, right in zip(values, values[1:]))

    def _static_sorted_page(
        self,
        state: SurfaceState,
        initial_page: Page,
        reference: Collection,
        plan: Any,
        request: QueryRequest,
        rows_needed: int,
    ) -> tuple[SurfaceState, Page, Collection, Any] | None:
        adapter = self._adapter(state)
        fetch = getattr(adapter, "fetch_static_collections", None)
        if fetch is None or not plan.target_url:
            return None
        try:
            fetched = fetch(
                state.id,
                [plan.target_url],
                concurrency=1,
                max_rows=max(len(reference.rows), rows_needed),
            )
            item = (fetched or [{}])[0]
            if not item.get("ok"):
                return None
            collections = [Collection.from_dict(raw) for raw in item.get("collections") or []]
            url = str(item.get("finalUrl") or item.get("url") or plan.target_url)
            elements: list[Element] = []
            pagination = item.get("pagination") if isinstance(item.get("pagination"), dict) else {}
            next_url = str(pagination.get("next_url") or "")
            if next_url:
                elements.append(Element(1, "link", "Next", "pager", href=next_url))
            page = Page(
                initial_page.page_id,
                url,
                initial_page.site,
                str(item.get("title") or initial_page.title),
                initial_page.viewport,
                initial_page.doc_size,
                elements,
                collections=collections,
            )
            collection = rediscover_collection(
                page,
                reference,
                fallback_name=request.collection,
                semantic_name=str((request.collection_match or {}).get("name") or ""),
            )
        except (AdapterError, QueryError, ServerError, TypeError, ValueError):
            return None
        if not collection.rows:
            return None
        coverage = dict(collection.coverage)
        total = pagination.get("total")
        if isinstance(total, int) and total >= 0:
            coverage["total"] = total
            coverage["complete"] = len(collection.rows) >= total
        else:
            coverage["complete"] = False
        coverage["seen"] = len(collection.rows)
        coverage["state"] = "loaded"
        pager = dict(collection.pager or {})
        limiter = (reference.pager or {}).get("limiter")
        if isinstance(limiter, dict) and not isinstance(pager.get("limiter"), dict):
            pager["limiter"] = limiter
        if next_url:
            pager["next_ref"] = 1
        else:
            pager.pop("next_ref", None)
        collection = replace(collection, coverage=coverage, pager=pager or None)
        page = replace(page, collections=[collection, *[candidate for candidate in page.collections if candidate.id != collection.id]])
        verified = active_plan_if_sorted(page, collection, plan.column, plan.direction)
        if verified is None:
            return None
        return state, page, collection, verified

    def _page_after_native_sort(self, state: SurfaceState, plan: Any, reference: Collection, request: QueryRequest, rows_needed: int, initial_page: Page) -> tuple[SurfaceState, Page, Collection, Any] | None:
        if plan.already_active:
            return state, self._extract(state), reference, plan
        adapter = self._adapter(state)
        if getattr(adapter, "name", "") == "web":
            static = self._static_sorted_page(state, initial_page, reference, plan, request, rows_needed)
            if static is not None:
                return static
            if bool(request.where) and plan.target_url:
                return None
        if not adapter.capabilities.get("open_url"):
            return None
        try:
            sid = adapter.open(plan.target_url, "current")
            self._sync_surfaces()
            navigated_state = self._state(sid)
            page = self._extract(navigated_state)
            collection = rediscover_collection(
                page,
                reference,
                fallback_name=request.collection,
                semantic_name=str((request.collection_match or {}).get("name") or ""),
            )
        except (AdapterError, QueryError, ServerError):
            return None
        verified = active_plan_if_sorted(page, collection, plan.column, plan.direction)
        if verified is None:
            return None
        return navigated_state, page, collection, verified

    def _desktop_native_sorted_read(
        self,
        state: SurfaceState,
        request: QueryRequest,
        initial_page: Page,
        initial_collection: Collection,
    ) -> tuple[Page, Collection, dict[str, Any]] | None:
        """Answer sort-prefix reads from the desktop list's own column ordering.

        For largest/newest-style questions on virtualized desktop lists, clicking the column
        header and reading the realized top rows is orders of magnitude cheaper than traversing
        the whole population, and the extremal rows are exactly as definitive. The read is used
        only when the ordering verifies against visible row values; any doubt falls back to the
        ordinary traversal path so a wrong answer is never produced silently.
        """
        adapter = self._adapter(state)
        if getattr(adapter, "name", "") == "web" or not hasattr(adapter, "dispatch"):
            return None
        spec = self._native_sort_spec(request)
        if spec is None and request.scope != "traverse" and len(request.sort or []) == 1 and not request.where and not request.group_by and not request.measures:
            item = (request.sort or [])[0]
            if isinstance(item, dict):
                column = str(item.get("column") or item.get("key") or "")
                direction = str(item.get("direction") or "").casefold()
                limit = request.limit
                if column and direction in {"asc", "desc"} and isinstance(limit, int) and not isinstance(limit, bool) and limit >= 1:
                    spec = (column, direction, limit + 1, limit, "sort", False, limit)
        if spec is None:
            return None
        column, direction, desired_rows, required_rows, _reason, filtered, _explicit = spec
        if filtered or required_rows < 1:
            return None
        if bool(initial_collection.coverage.get("complete")) and len(initial_collection.rows) >= desired_rows:
            return None
        wanted = str(column).casefold()
        colspec = next(
            (c for c in initial_collection.columns if str(c.get("id") or "").casefold() == wanted or str(c.get("label") or "").casefold() == wanted),
            None,
        )
        if colspec is None or colspec.get("ref") is None:
            return None
        element = next((item for item in initial_page.elements if item.id == colspec.get("ref")), None)
        if element is None or not element.node_id:
            return None
        column_id = str(colspec.get("id") or column)

        def ordered_enough(rows: list[Any], want: str) -> str | None:
            """Direction the visible row prefix is sorted in, or None when unordered/undecidable."""
            values: list[tuple[float | None, str]] = []
            for row in rows[:4]:
                cell = next((c for c in row.cells if str(c.column) == column_id), None)
                if cell is None:
                    return None
                numeric = _numeric_sort_parts(cell.text, cell.unit) or _numeric_sort_parts(cell.value, cell.unit)
                values.append((float(numeric[0]) if numeric else None, str(cell.text).casefold()))
            if len(values) < 2:
                return None

            def key(item: tuple[float | None, str]) -> Any:
                return item[0] if item[0] is not None else item[1]

            keys = [key(v) for v in values]
            ascending = all(keys[i] <= keys[i + 1] for i in range(len(keys) - 1))
            descending = all(keys[i] >= keys[i + 1] for i in range(len(keys) - 1))
            if ascending and descending:
                return "asc"  # constant prefix: either direction click is a no-op, accept as-is
            if ascending:
                return "asc"
            if descending:
                return "desc"
            return None

        page, collection = initial_page, initial_collection
        clicks = 0
        observed = ordered_enough(collection.rows, direction)
        for _attempt in range(2):
            if observed == direction:
                break
            if clicks >= 2:
                return None
            try:
                state.image_revision = None
                state.image_frame = None
                state.mutations += 1
                adapter.dispatch(state.id, {"op": "click"}, element.node_id)
            except Exception:
                return None
            clicks += 1
            deadline = time.monotonic() + 4.0
            page = self._extract(state, allow_cache=False)
            collection = find_collection(page, request.collection)
            while ordered_enough(collection.rows, direction) is None and time.monotonic() < deadline:
                time.sleep(0.2)
                page = self._extract(state, allow_cache=False)
                collection = find_collection(page, request.collection)
            observed = ordered_enough(collection.rows, direction)
        if observed != direction:
            return None
        if len(collection.rows) < required_rows:
            return None
        rows_reported = min(len(collection.rows), desired_rows)
        coverage = {
            "seen": len(collection.rows),
            "total": collection.coverage.get("total"),
            "complete": False,
            "pages": 1,
            "state": collection.coverage.get("state", "loaded"),
            "native_sort": {"column": column_id, "direction": direction, "verified": True, "clicks": clicks},
        }
        traversal = {
            "seen": len(collection.rows),
            "total": collection.coverage.get("total"),
            "complete": False,
            "pages": 1,
            "state": collection.coverage.get("state", "loaded"),
            "stop_reason": "native_sorted_prefix",
            "population_scope": request.scope,
            "native_sort": {"column": column_id, "direction": direction, "verified": True},
            "end_evidence": (
                f"the list's own column sort by {colspec.get('label') or column_id} ({direction}) was clicked and verified "
                f"against visible row values; the {rows_reported} realized rows are the definitive top of that ordering "
                "but the population was not fully scanned"
            ),
            "cache_reused": False,
        }
        return page, collection, traversal

    def _native_sorted_population(
        self,
        state: SurfaceState,
        request: QueryRequest,
        cursor_state: dict[str, Any] | None,
        initial_page: Page,
        initial_collection: Collection,
    ) -> tuple[Page, Collection, dict[str, Any]] | None:
        native_cursor = None
        if cursor_state is not None:
            candidate = cursor_state.get("native_sort")
            if isinstance(candidate, dict) and isinstance(cursor_state.get("static_index"), dict):
                native_cursor = candidate
            else:
                return None
        if getattr(self._adapter(state), "name", "") != "web":
            return None
        spec = self._native_sort_spec(request)
        if spec is None:
            return None
        column, direction, desired_rows, required_rows, reason, filtered, explicit_limit = spec
        origin_base_key = population_base_key(initial_page, initial_collection)
        total = initial_collection.coverage.get("total")
        if isinstance(total, int) and total >= 0:
            desired_rows = min(desired_rows, total)
            required_rows = min(required_rows, total)
        rows_per_page = max(1, len(initial_collection.rows))
        expected_pages = math.ceil(total / rows_per_page) if isinstance(total, int) and total > 0 else request.max_pages
        if filtered:
            probable_static_pages = self._probable_static_page_count(initial_page, initial_collection)
            if native_cursor is None and probable_static_pages is not None and probable_static_pages <= 8:
                return None
            # Matching rows may be sparse, so the required prefix length is unknowable. Scan in
            # native order up to the caller's page/time bounds and stop early once the explicit
            # match limit is satisfied.
            scan_pages = min(expected_pages, request.max_pages)
        else:
            scan_pages = math.ceil(desired_rows / rows_per_page)
            if scan_pages > request.max_pages or required_rows < 1:
                return None
        if scan_pages < 1:
            return None
        if native_cursor is not None:
            if str(native_cursor.get("field") or "") != column or str(native_cursor.get("direction") or "") != direction:
                raise ServerError("invalid_cursor", "the native sort cursor does not match the requested ordering; restart the read")
            plan = SimpleNamespace(
                column=column,
                direction=direction,
                option_value=str(native_cursor.get("option_value") or ""),
                order_parameter=str(native_cursor.get("order_parameter") or ""),
                direction_parameter=str(native_cursor.get("direction_parameter") or ""),
                source=str(native_cursor.get("source") or "url"),
            )
            page, collection = initial_page, initial_collection
        else:
            plan = self._native_sort_plan(initial_page, initial_collection, column, direction, state)
            if plan is None:
                return None
            navigated = self._page_after_native_sort(state, plan, initial_collection, request, min(desired_rows, MAX_PAGE_SIZE), initial_page)
            if navigated is None:
                return None
            state, page, collection, plan = navigated
        merged = collection
        coverage: dict[str, Any] = {
            "seen": len(collection.rows),
            "total": collection.coverage.get("total"),
            "complete": bool(collection.coverage.get("complete", True)),
            "pages": 1,
            "state": collection.coverage.get("state", "loaded"),
        }

        matched_stop = None
        if filtered and isinstance(explicit_limit, int):
            matched_stop = lambda rows: self._matched_count(page, collection, list(rows), request) >= required_rows

        if len(collection.rows) < desired_rows and hasattr(self._adapter(state), "fetch_static_collections"):
            indexed = static_catalog_population(
                adapter=self._adapter(state),
                surface=state.id,
                initial_page=page,
                initial_collection=collection,
                row_limit=desired_rows,
                cache=self.static_population_cache,
                cursor_state=cursor_state if native_cursor is not None else None,
                time_budget_seconds=float(request.population_time_budget_seconds),
                max_pages=scan_pages,
                matched_stop=matched_stop,
            )
            if indexed is not None:
                page, merged, coverage = indexed
                if origin_base_key and isinstance(coverage.get("_static_resume"), dict):
                    coverage["_static_resume"]["origin_base_key"] = origin_base_key
        if not merged.rows or not self._rows_match_native_order(merged, plan.column, plan.direction):
            return None
        rows_read = len(merged.rows)
        total = merged.coverage.get("total", coverage.get("total"))
        complete = bool(coverage.get("complete")) or (isinstance(total, int) and rows_read >= total)
        scan_stop = str(coverage.get("stop_reason") or "")
        matched_rows = self._matched_count(page, merged, list(merged.rows), request) if filtered else rows_read
        static_index = coverage.get("static_index") if isinstance(coverage.get("static_index"), dict) else {}
        resume = coverage.get("_static_resume") if isinstance(coverage.get("_static_resume"), dict) else {}
        attempted_pages = int(static_index.get("pages_attempted") or 0)
        succeeded = [bool(value) for value in resume.get("page_succeeded") or []]
        scan_has_errors = bool(static_index.get("error_count") or static_index.get("errors"))
        scan_has_gaps = bool(attempted_pages) and (len(succeeded) < attempted_pages or not all(succeeded[:attempted_pages]))
        page_counts = [int(value) for value in resume.get("page_row_counts") or [] if isinstance(value, (int, float))]
        scan_page_size = int(static_index.get("page_size") or rows_per_page or 1)
        if attempted_pages and len(page_counts) < attempted_pages:
            scan_has_gaps = True
        elif isinstance(total, int):
            for ordinal, count in enumerate(page_counts[:attempted_pages], 1):
                expected_count = min(scan_page_size, max(0, total - (ordinal - 1) * scan_page_size))
                if count < expected_count:
                    scan_has_gaps = True
                    break
        clean_scanned_prefix = not scan_has_errors and not scan_has_gaps
        # Enough surviving rows do not prove a ranked prefix when an earlier page is missing.
        complete = complete and clean_scanned_prefix
        if filtered:
            query_sufficient = clean_scanned_prefix and (
                complete or (isinstance(explicit_limit, int) and matched_rows >= required_rows)
            )
        else:
            query_sufficient = clean_scanned_prefix and required_rows > 0 and rows_read >= required_rows
        best_first_definitive = bool(
            filtered and matched_rows and not complete and clean_scanned_prefix
            and (query_sufficient or scan_stop in {"time_budget", "page_bound", "matched_row_bound"})
        )
        if expected_pages is None and isinstance(total, int) and rows_per_page:
            expected_pages = math.ceil(total / rows_per_page)
        native = {
            "field": column,
            "direction": direction,
            "option_value": plan.option_value,
            "order_parameter": plan.order_parameter,
            "direction_parameter": plan.direction_parameter,
            "source": plan.source,
            "rows_required": required_rows,
            "rows_read": rows_read,
            "reason": reason,
        }
        if filtered:
            native["filtered"] = True
            native["matched_rows_read"] = matched_rows
        evidence = (
            f"the site orders pages by {column} {direction}; read the first {rows_read} row(s) "
            f"instead of scanning {total if isinstance(total, int) else 'the whole population'}"
        )
        if filtered:
            evidence = (
                f"the site orders pages by {column} {direction}; scanned {rows_read} row(s) best-first "
                f"and found {matched_rows} matching row(s)"
            )
            if best_first_definitive:
                evidence += "; returned matches precede all unscanned matches in that order"
        if not clean_scanned_prefix:
            evidence += "; fetch errors or gaps mean this is not a definitive ranked prefix"
        coverage.update({
            "seen": rows_read,
            "total": total,
            "complete": complete,
            "pages": coverage.get("pages", 1),
            "pages_expected": coverage.get("pages_expected", expected_pages),
            "state": coverage.get("state", "loaded"),
            "stop_reason": "native_sort" if complete or (query_sufficient and not filtered) else scan_stop or "native_sort",
            "scan_stop_reason": scan_stop,
            "population_scope": request.scope,
            "end_evidence": evidence,
            "query_sufficient": query_sufficient,
            "native_sort": native,
            "cache_reused": bool(coverage.get("cache_reused", False)),
        })
        if best_first_definitive:
            coverage["best_first_definitive"] = True
            coverage["definitive_for"] = f"first {matched_rows} matched rows in {column} {direction} order"
        elif query_sufficient and not complete and not filtered:
            # The site's search relevance may have changed when the sort changed.
            # No client-side predicate was applied to the ordered rows.
            coverage["definitive_for"] = (
                f"site results in {column} {direction} order only. "
                "Check required attributes or apply where before ranking."
            )
        merged_coverage = dict(merged.coverage)
        merged_coverage.update({key: value for key, value in coverage.items() if key in {"seen", "total", "complete", "state"}})
        merged = replace(merged, coverage=merged_coverage, sort=f"{column} {direction}")
        page = replace(page, collections=[merged, *[item for item in page.collections if item.id != merged.id]])
        return page, merged, coverage

    @staticmethod
    def _static_source_page(item: dict[str, Any], fallback: Page) -> Page:
        collections = [Collection.from_dict(raw) for raw in item.get("collections") or []]
        url = str(item.get("finalUrl") or item.get("url") or "")
        elements: list[Element] = []
        pagination = item.get("pagination") if isinstance(item.get("pagination"), dict) else {}
        primary_index = max(range(len(collections)), key=lambda index: len(collections[index].rows), default=-1)
        total = pagination.get("total") if isinstance(pagination.get("total"), int) else None
        if total is not None and primary_index >= 0 and len(collections[primary_index].rows) < total:
            collection = collections[primary_index]
            coverage = dict(collection.coverage)
            coverage.update({"seen": len(collection.rows), "total": total, "complete": False, "state": coverage.get("state", "loaded")})
            collections[primary_index] = replace(collection, coverage=coverage)
        next_url = str(pagination.get("next_url") or "")
        if next_url:
            elements.append(Element(1, "link", "Next", "pager", href=next_url))
            if primary_index >= 0:
                collection = collections[primary_index]
                pager = dict(collection.pager or {})
                pager["next_ref"] = 1
                collections[primary_index] = replace(collection, pager=pager)
        return Page(
            fallback.page_id,
            url,
            fallback.site,
            str(item.get("title") or fallback.title),
            fallback.viewport,
            fallback.doc_size,
            elements,
            collections=collections,
        )

    def _read_rows_session_source(
        self,
        state: SurfaceState,
        current_page: Page,
        request: dict[str, Any],
        cursor: str | None,
        max_pages: int,
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Read one uniquely remembered collection through its earlier static GET URL, without moving the tab."""
        overall_started = time.monotonic()
        source = unique_collection_source(state, str(request.get("collection") or ""), current_url=current_page.url)
        if source is None:
            return None
        adapter = self._adapter(state)
        fetch = getattr(adapter, "fetch_static_collections", None)
        if fetch is None:
            return None
        try:
            fetched = fetch(state.id, [source["url"]], concurrency=1, max_rows=500)
        except Exception:
            return None
        item = (fetched or [{}])[0]
        if not item.get("ok"):
            return None
        static_page = self._static_source_page(item, current_page)
        try:
            collection_id, normalized = normalize_read_rows_plan(
                static_page,
                collection=request["collection"],
                columns=request.get("columns"),
                where=request.get("where"),
                group_by=request.get("group_by"),
                measures=request.get("measures"),
                sort=request.get("sort"),
                limit=request.get("limit"),
                scope=request.get("scope"),
                state=state,
            )
        except ServerError:
            return None
        collection = next((candidate for candidate in static_page.collections if candidate.id == collection_id), None)
        if collection is None:
            return None
        source_columns = [str(part) for part in source.get("columns") or []]
        fetched_columns = [str(column.get("id") or "") for column in collection.columns or []]
        if source_columns and fetched_columns != source_columns:
            return None
        if "filter" in source and str(source.get("filter") or "") != str(collection.filter or ""):
            return None
        if "sort" in source and str(source.get("sort") or "") != str(collection.sort or ""):
            return None
        scope = str(normalized.get("scope") or "visible")
        requested_population_budget = float(request.get("population_time_budget_seconds", DEFAULT_POPULATION_TIME_BUDGET_SECONDS))
        population_budget = requested_population_budget
        if request.get("linked"):
            population_budget = min(population_budget, READ_ROWS_TOTAL_TIME_BUDGET_SECONDS)
        query_request = QueryRequest(
            state.id,
            collection_id,
            normalized.get("columns"),
            normalized.get("where"),
            normalized.get("group_by"),
            normalized.get("measures"),
            normalized.get("sort"),
            normalized.get("limit"),
            scope,
            cursor,
            max_pages,
            normalized.get("collection_match"),
            sql=request.get("sql"),
            subgoal=str(request.get("subgoal") or ""),
            population_time_budget_seconds=population_budget,
            detail=str(request.get("detail") or "compact"),
            use_static_index=True,
            static_max_pages=max_pages,
            max_pages_explicit=True,
            linked=request.get("linked"),
        )
        try:
            self._validate_query_request(query_request)
            validate_query_plan(
                collection,
                list(query_request.columns or []),
                list(query_request.where or []),
                list(query_request.group_by or []),
                list(query_request.measures or []),
                list(query_request.sort or []),
                query_request.limit,
            )
        except Exception:
            return None
        canonical = canonical_query(
            collection_id, query_request.columns, query_request.where, query_request.group_by,
            query_request.measures, query_request.sort, query_request.limit, scope, query_request.sql, query_request.linked,
        )
        try:
            cursor_state = self.cursors.get(cursor, canonical=canonical, surface=state.id) if cursor else None
        except ServerError:
            return None
        page = static_page
        merged = collection
        if scope == "traverse":
            try:
                indexed = static_catalog_population(
                    adapter=adapter,
                    surface=state.id,
                    initial_page=static_page,
                    initial_collection=collection,
                    row_limit=self._population_row_limit(query_request),
                    cache=self.static_population_cache,
                    cursor_state=cursor_state,
                    time_budget_seconds=float(query_request.population_time_budget_seconds),
                    max_pages=max_pages,
                    matched_stop=self._matched_limit_stop(query_request, static_page, collection),
                )
            except (AdapterError, ServerError):
                indexed = None
            if indexed is not None:
                page, merged, traversal = indexed
            else:
                total = collection.coverage.get("total")
                complete = bool(collection.coverage.get("complete", True)) and (
                    not isinstance(total, int) or len(collection.rows) >= total
                )
                if not complete:
                    return None
                page, merged = static_page, collection
                traversal = {
                    "seen": len(collection.rows),
                    "total": total,
                    "complete": True,
                    "pages": 1,
                    "state": collection.coverage.get("state", "loaded"),
                    "stop_reason": "no_next",
                    "population_scope": scope,
                    "end_evidence": "the remembered static document already contains the complete collection",
                    "cache_reused": False,
                }
        else:
            if cursor_state is not None:
                return None
            traversal = {
                "seen": len(collection.rows),
                "total": collection.coverage.get("total"),
                "complete": bool(collection.coverage.get("complete", True)),
                "pages": 1,
                "state": collection.coverage.get("state", "loaded"),
                "stop_reason": "scope_visible",
                "population_scope": scope,
                "end_evidence": "read from the remembered static document without navigating the visible page",
                "cache_reused": False,
            }
        self._check_global_coverage(query_request, traversal)
        data = self._sql_data(merged, traversal, query_request) if query_request.sql is not None else self._query_data(state, page, merged, traversal, query_request, overall_started, cursor_state)
        if request.get("linked") and requested_population_budget > READ_ROWS_TOTAL_TIME_BUDGET_SECONDS:
            note = {
                "field": "population_time_budget_seconds",
                "given": requested_population_budget,
                "interpreted_as": READ_ROWS_TOTAL_TIME_BUDGET_SECONDS,
                "reason": f"one read is capped at {READ_ROWS_TOTAL_TIME_BUDGET_SECONDS:g} seconds; continue the returned cursor",
            }
            data["interpreted_as"] = [note, *data.get("interpreted_as", [])]
        binding = self._binding_for_collection(merged, merged.rows, data.get("coverage") or traversal, query_request.subgoal)
        if binding is not None:
            data["binding"] = binding
        visible_columns = {str(column) for column in query_request.columns} if query_request.columns else None
        answer_format = self._answer_format_for_collection(merged, data, visible_columns)
        if answer_format is not None:
            data["answer_format"] = answer_format
        data["source_url"] = str(item.get("finalUrl") or item.get("url") or source["url"])
        data = _evidence_surfaces_before_rows(data)
        next_cursor = self._continuation_cursor(state, query_request, canonical, merged, traversal, data)
        if query_request.detail == "compact":
            hint = None
            if not query_request.linked:
                hint = collection_linked_read_hint(
                    page,
                    merged,
                    str((query_request.collection_match or {}).get("name") or merged.label or query_request.collection),
                    safety_policy=self.safety_policy,
                )
            data = compact_query_data(data, page.url, hint)
        self._attach_rank_hint(data, page, merged, query_request)
        return self._envelope(state.id, state.revision, "query", data, next_cursor), normalized

    def _attach_rank_hint(self, data: dict[str, Any], page: Page, merged: Collection, request: QueryRequest) -> None:
        if isinstance(data, dict) and request.sql:
            note = rank_tie_note(list(data.get("rows") or []), list(data.get("columns") or data.get("headers") or []), str(request.sql))
            if note is not None:
                data["rank_ties"] = note
        if request.linked or request.sql or not isinstance(data, dict):
            return
        context = getattr(self, "session_context", None)
        intent = " ".join(part for part in (str(getattr(context, "goal", "") or ""), str(request.subgoal or "")) if part)
        if not intent.strip():
            return
        name = str((request.collection_match or {}).get("name") or merged.label or request.collection)
        hint = rank_linked_hint(page, merged, name, intent, safety_policy=getattr(self, "safety_policy", None))
        if hint is not None:
            data["rank_hint"] = hint

    def _select_page_size(self, state: SurfaceState, page: Page, collection: Collection, value: str) -> bool:
        limiter = (collection.pager or {}).get("limiter") or {}
        element = next((item for item in page.elements if item.id == limiter.get("ref")), None)
        if element is None or not element.node_id:
            return False
        state.image_revision = None
        state.image_frame = None
        try:
            state.mutations += 1
            self._adapter(state).dispatch(state.id, {"op": "select_option", "values": [value]}, element.node_id)
        except (AdapterError, ServerError):
            return False
        return True

    def _larger_page_size(self, state: SurfaceState, page: Page, collection: Collection) -> str | None:
        """The page-size option that makes a long paged read cheap, or None when paging is already short."""
        limiter = (collection.pager or {}).get("limiter") or {}
        total, rows = collection.coverage.get("total"), len(collection.rows)
        if not isinstance(total, int) or not rows or total < LONG_PAGED_READ_PAGES * rows or pager_next(collection) is None:
            return None
        element = next((item for item in page.elements if item.id == limiter.get("ref")), None)
        if element is None or not element.node_id:
            return None
        resolution = self._adapter(state).resolve(state.id, element.node_id) or {}
        sizes = {
            int(label): label for option in resolution.get("options") or []
            if not option.get("disabled") and (label := str(option.get("label") or "").strip()).isdigit()
        }
        larger = sorted(size for size in sizes if rows < size <= MAX_PAGE_SIZE)
        if not larger:
            return None
        return sizes[next((size for size in larger if size >= total), larger[-1])]

    def _with_larger_pages(
        self, state: SurfaceState, initial_page: Page, initial_collection: Collection,
    ) -> tuple[Page, Collection]:
        if getattr(self._adapter(state), "name", "") != "web":
            return initial_page, initial_collection
        size = self._larger_page_size(state, initial_page, initial_collection)
        if size is None or not self._select_page_size(state, initial_page, initial_collection, size):
            return initial_page, initial_collection
        before, deadline = len(initial_collection.rows), time.monotonic() + PAGE_SIZE_TIMEOUT_SECONDS
        page = initial_page
        while time.monotonic() < deadline:
            page = self._extract(state, allow_cache=False)
            found = next((item for item in page.collections if item.id == initial_collection.id), None)
            if found is not None and len(found.rows) > before and found.coverage.get("state") != "loading":
                return page, found
            time.sleep(0.1)
        return page, next((item for item in page.collections if item.id == initial_collection.id), initial_collection)

    def _restore_page_size(self, state: SurfaceState, original: Collection) -> None:
        """Sites may persist the page size as a user preference, so put the original value back."""
        value = str(((original.pager or {}).get("limiter") or {}).get("value") or "")
        page = self._extract(state)
        current = next((item for item in page.collections if item.id == original.id), None)
        if value and current is not None and self._select_page_size(state, page, current, value):
            self._extract(state)

    def _traverse_population(
        self,
        state: SurfaceState,
        request: QueryRequest,
        cursor_state: dict[str, Any] | None,
        initial_page: Page,
        initial_collection: Collection,
    ) -> tuple[Page, Collection, dict[str, Any]]:
        capture_key = self._population_capture_key(state, initial_collection, state.revision)
        cached = self._cached_population(initial_page, initial_collection, capture_key, request) if cursor_state is None else None
        if cached is not None:
            return cached
        original = initial_collection
        if cursor_state is None:
            initial_page, initial_collection = self._with_larger_pages(state, initial_page, initial_collection)
        page, merged, traversal = self._traverse(
            state, request.collection, request.max_pages, cursor_state,
            reference_collection=initial_collection,
            semantic_name=str((request.collection_match or {}).get("name") or ""),
            initial_page=initial_page,
            time_budget_seconds=float(request.population_time_budget_seconds),
            row_limit=self._population_row_limit(request),
            matched_stop=self._matched_limit_stop(request, initial_page, initial_collection),
        )
        if initial_collection is not original and traversal.get("complete") is True:
            self._restore_page_size(state, original)
        traversal["cache_reused"] = False
        if cursor_state is None:
            end_key = self._population_capture_key(state, merged, state.revision)
            self._remember_population_capture(end_key, merged, traversal, self._population_coverage_hint(request, page, merged))
        return page, merged, traversal

    def _population_coverage_hint(self, request: QueryRequest, page: Page, merged: Collection) -> dict[str, Any]:
        if request.sql or request.group_by or request.measures:
            return {}
        return {
            "where": jsonable(list(request.where or [])),
            "sort": jsonable(list(request.sort or [])),
            "matched_rows": self._matched_count(page, merged, list(merged.rows), request),
        }

    @staticmethod
    def _completed_cursor_population(initial_page: Page, initial_collection: Collection, cursor_state: dict[str, Any] | None) -> tuple[Page, Collection, dict[str, Any]] | None:
        if not cursor_state or not cursor_state.get("population_complete"):
            return None
        schema = cursor_state.get("collection_schema") if isinstance(cursor_state.get("collection_schema"), dict) else {}
        try:
            rows = [Row.from_dict(raw) for raw in cursor_state.get("rows") or []]
        except Exception:
            return None
        if str(initial_collection.filter or "") != str(schema.get("filter") or "") or str(initial_collection.sort or "") != str(schema.get("sort") or ""):
            raise ServerError("invalid_cursor", "the collection filter or sort changed after this cursor was created; restart the read")
        initial_total = initial_collection.coverage.get("total")
        cursor_total = (cursor_state.get("population_meta") or {}).get("total") if isinstance(cursor_state.get("population_meta"), dict) else None
        if isinstance(initial_total, int) and isinstance(cursor_total, int) and initial_total != cursor_total:
            raise ServerError("invalid_cursor", "the population size changed after this cursor was created; restart the read")
        if initial_collection.rows:
            cursor_fingerprints = {row_population_fingerprint(row, base_url=initial_page.url) for row in rows}
            visible_fingerprints = [row_population_fingerprint(row, base_url=initial_page.url) for row in initial_collection.rows]
            if len(initial_collection.rows) == len(rows):
                compatible = visible_fingerprints == [row_population_fingerprint(row, base_url=initial_page.url) for row in rows]
            else:
                compatible = all(fingerprint in cursor_fingerprints for fingerprint in visible_fingerprints)
            if not compatible:
                raise ServerError("invalid_cursor", "the population changed after this cursor was created; restart the read")
        meta = dict(cursor_state.get("population_meta") or {})
        coverage = dict(schema.get("coverage") or {})
        coverage.update({
            "seen": len(rows),
            "total": meta.get("total", len(rows)),
            "complete": True,
            "state": meta.get("state", coverage.get("state", "loaded")),
        })
        merged = Collection(
            str(schema.get("id") or ""),
            str(schema.get("kind") or "table"),
            str(schema.get("label") or ""),
            list(schema.get("columns") or []),
            rows,
            coverage,
            schema.get("pager"),
            str(schema.get("sort") or ""),
            str(schema.get("filter") or ""),
        )
        page = replace(initial_page, collections=[merged, *[item for item in initial_page.collections if item.id != merged.id]])
        traversal = {
            **meta,
            "seen": len(rows),
            "total": coverage["total"],
            "complete": True,
            "state": coverage["state"],
            "pages": meta.get("pages", 1),
            "stop_reason": meta.get("stop_reason", "no_next"),
            "population_scope": "traverse",
            "end_evidence": "reused the completed population stored in the cursor; no population pages were reread",
            "cache_reused": True,
        }
        return page, merged, traversal

    def _population_for_scope(
        self,
        state: SurfaceState,
        request: QueryRequest,
        cursor_state: dict[str, Any] | None,
        initial_page: Page,
        initial_collection: Collection,
    ) -> tuple[Page, Collection, dict[str, Any]]:
        if request.scope == "traverse":
            completed = self._completed_cursor_population(initial_page, initial_collection, cursor_state)
            if completed is not None:
                return completed
            capture_key = self._population_capture_key(state, initial_collection, state.revision)
            cached = self._cached_population(initial_page, initial_collection, capture_key, request) if cursor_state is None else None
            if cached is not None:
                return cached
            native_static_cursor = cursor_state is not None and isinstance(cursor_state.get("native_sort"), dict)
            native = self._native_sorted_population(state, request, cursor_state, initial_page, initial_collection)
            if native is not None:
                if cursor_state is None:
                    page, merged, traversal = native
                    end_key = self._population_capture_key(state, merged, state.revision)
                    self._remember_population_capture_keys(
                        [capture_key, end_key], merged, traversal, self._population_coverage_hint(request, page, merged),
                    )
                return native
            if native_static_cursor:
                raise ServerError("invalid_cursor", "the native sorted population cursor cannot be resumed; restart the read")
            if cursor_state is None:
                desktop_native = self._desktop_native_sorted_read(state, request, initial_page, initial_collection)
                if desktop_native is not None:
                    return desktop_native
            adapter = self._adapter(state)
            static_cursor = cursor_state is not None and cursor_state.get("static_index") is not None
            if request.use_static_index and (cursor_state is None or static_cursor) and getattr(adapter, "name", "") == "web" and hasattr(adapter, "fetch_static_collections"):
                try:
                    indexed = static_catalog_population(
                        adapter=adapter,
                        surface=state.id,
                        initial_page=initial_page,
                        initial_collection=initial_collection,
                        row_limit=self._population_row_limit(request),
                        cache=self.static_population_cache,
                        cursor_state=cursor_state if static_cursor else None,
                        time_budget_seconds=float(request.population_time_budget_seconds),
                        max_pages=request.static_max_pages,
                        matched_stop=self._matched_limit_stop(request, initial_page, initial_collection),
                    )
                except (AdapterError, ServerError):
                    if static_cursor:
                        raise
                    indexed = None
                if indexed is not None:
                    if cursor_state is None:
                        page, merged, traversal = indexed
                        end_key = self._population_capture_key(state, merged, state.revision)
                        self._remember_population_capture_keys(
                            [capture_key, end_key], merged, traversal, self._population_coverage_hint(request, page, merged),
                        )
                    return indexed
            return self._traverse_population(state, request, cursor_state, initial_page, initial_collection)
        return initial_page, initial_collection, {
            "seen": len(initial_collection.rows),
            "total": initial_collection.coverage.get("total"),
            "complete": bool(initial_collection.coverage.get("complete", True)),
            "pages": 1,
            "state": initial_collection.coverage.get("state", "loaded"),
            "stop_reason": "scope_visible" if request.scope == "visible" else "scope_loaded",
            "population_scope": request.scope,
            "end_evidence": "only the extracted scope was requested",
            "cache_reused": False,
        }

    @staticmethod
    def _check_global_coverage(request: QueryRequest, traversal: dict[str, Any]) -> None:
        measure_ops = []
        for item in request.measures or []:
            if isinstance(item, dict):
                measure_ops.append(str(item.get("measure") or item.get("op") or ""))
            elif isinstance(item, str):
                measure_ops.append(item.split("(", 1)[0])
        # Row-valued sorted reads can honestly report a partial ranked sample; only extremum
        # measures are refused because one scalar can look authoritative even when it is wrong.
        global_measure = any(op in {"min", "max"} for op in measure_ops)
        if global_measure and request.scope != "visible" and not bool(traversal.get("complete", True)) and not bool(traversal.get("query_sufficient")) and not bool(traversal.get("best_first_definitive")):
            raise ServerError(
                "incomplete_coverage",
                "refusing a global sort/extremum over incomplete population coverage",
                {
                    "coverage": {**{key: value for key, value in traversal.items() if not key.startswith("_")}, "population_scope": request.scope},
                    "action": "increase max_pages, continue the cursor, or request scope='visible' for a visibly scoped result",
                },
            )

    def _run_collection_query(self, page: Page, merged: Collection, request: QueryRequest):
        return run_query(
            page,
            merged.id,
            list(request.columns or []),
            list(request.where or []),
            list(request.group_by or []),
            list(request.measures or []),
            list(request.sort or []),
            request.limit,
        )

    @staticmethod
    def _population_page_sizes(merged: Collection, traversal: dict[str, Any]) -> list[int]:
        static_resume = traversal.get("_static_resume") if isinstance(traversal.get("_static_resume"), dict) else {}
        raw_counts = static_resume.get("page_row_counts") or traversal.get("_page_row_counts") or []
        counts = [int(item) for item in raw_counts if isinstance(item, int) and item >= 0]
        if len(counts) < 2:
            return []
        sizes: list[int] = []
        remaining = len(merged.rows)
        for count in counts:
            if remaining <= 0:
                break
            take = min(count, remaining)
            sizes.append(take)
            remaining -= take
        if remaining or sum(sizes) != len(merged.rows):
            return []
        return sizes

    @staticmethod
    def _match_page_density(page: Page, merged: Collection, traversal: dict[str, Any], request: QueryRequest) -> tuple[list[list[int]], int]:
        """[matches, rows] per scanned population page for a filtered incomplete row read.

        This is diagnostic scan evidence, not part of the row payload. Complete reads already have an exact
        matched count; incomplete filtered reads need density to distinguish a sparse relevance stream from
        one where matches have dried up. Only the trailing pages are returned because those drive resume/stop.
        """
        if (
            not request.where
            or request.sql
            or request.group_by
            or request.measures
            or bool(traversal.get("complete"))
        ):
            return [], 0
        sizes = QueryOperationsMixin._population_page_sizes(merged, traversal)
        if len(sizes) < 2:
            return [], 0
        omitted = max(0, len(sizes) - 12)
        pairs: list[list[int]] = []
        position = sum(sizes[:omitted])
        for size in sizes[omitted:]:
            rows = merged.rows[position:position + size]
            position += size
            pairs.append([QueryOperationsMixin._matched_count(page, merged, rows, request), size])
        return pairs, omitted

    @staticmethod
    def _coverage_data(raw_data: dict[str, Any], traversal: dict[str, Any], request: QueryRequest) -> dict[str, Any]:
        coverage = dict(raw_data.get("coverage") or {})
        coverage.update({key: value for key, value in traversal.items() if not key.startswith("_")})
        coverage["complete"] = bool(coverage.get("complete")) and bool(traversal.get("complete", True))
        coverage["population_scope"] = request.scope
        return {key: value for key, value in coverage.items() if not key.startswith("_")}

    def _result_links(self, page: Page, merged: Collection, row_keys: list[Any], *, resolve_elements: bool = True) -> dict[str, str]:
        rows = {str(row.key): row for row in merged.rows}
        links: dict[str, str] = {}
        for item in row_keys:
            if len(links) >= MAX_RESULT_LINKS:
                break
            keys = item if isinstance(item, list) else [item]
            for key in keys:
                if len(links) >= MAX_RESULT_LINKS:
                    break
                row = rows.get(str(key))
                if row is None or str(key) in links:
                    continue
                choice, _candidates = select_row_link(
                    row,
                    merged.columns or [],
                    page=page,
                    page_url=page.url,
                    safety_policy=getattr(self, "safety_policy", None),
                    resolve_elements=resolve_elements,
                )
                if choice is not None:
                    links[str(key)] = choice["href"]
        return links

    def _row_link_details(
        self,
        state: SurfaceState,
        page: Page,
        merged: Collection,
        row_keys: list[Any],
        links: dict[str, str],
        *,
        include_refs: bool,
        resolve_elements: bool = True,
    ) -> list[dict[str, Any]]:
        rows = {str(row.key): row for row in merged.rows}
        columns = merged.columns or []
        details: list[dict[str, Any]] = []
        for index, item in enumerate(row_keys):
            if len(details) >= MAX_RESULT_LINKS or isinstance(item, list):
                continue
            key = str(item)
            href = links.get(key)
            row = rows.get(key)
            if not href or row is None:
                continue
            choice, _candidates = select_row_link(
                row,
                columns,
                page=page,
                page_url=page.url,
                safety_policy=getattr(self, "safety_policy", None),
                resolve_elements=resolve_elements,
            )
            detail: dict[str, Any] = {"row": index, "key": key, "href": href}
            if choice is not None:
                label = str(choice.get("label") or "")
                if label:
                    detail["label"] = label[:80]
                element = choice.get("element")
                if include_refs and element is not None:
                    ref = ref_for_element(state, element)
                    if ref:
                        detail["ref"] = ref
            detail["next_call"] = {"tool": "open", "arguments": {"destination": href}}
            details.append(detail)
        return details

    def _query_data(
        self,
        state: SurfaceState,
        page: Page,
        merged: Collection,
        traversal: dict[str, Any],
        request: QueryRequest,
        overall_started: float | None = None,
        cursor_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        result = self._run_collection_query(page, merged, request)
        raw_data = asdict(result)
        coverage = self._coverage_data(raw_data, traversal, request)
        partial = bool(raw_data.get("partial"))
        if result.partial or not coverage["complete"]:
            partial = bool(result.measures) or partial
        match_pages, match_pages_offset = self._match_page_density(page, merged, traversal, request)
        if match_pages:
            coverage["match_pages"] = match_pages
            if match_pages_offset:
                coverage["match_pages_offset"] = match_pages_offset
        data = {"coverage": coverage, "partial": partial}
        if int(raw_data.get("pre_limit_count") or 0) > len(raw_data.get("rows") or []):
            data["truncated"] = True
        for key, value in raw_data.items():
            if key not in data:
                data[key] = value
        query_sufficient = bool(coverage.get("query_sufficient"))
        definitive = bool(coverage["complete"]) or query_sufficient
        best_first_definitive = bool(coverage.get("best_first_definitive"))
        winner_definitive = definitive or best_first_definitive
        filtered_rows = bool(request.where) and not (request.sort or request.measures or request.group_by)
        partial_reason = (
            "partial population coverage; matched rows are evidence only, not a complete population result"
            if filtered_rows else
            "partial population coverage; ranked rows and extrema are evidence only, not a definitive winner"
        )
        data["answerability"] = {
            "definitive": definitive,
            "winner_definitive": winner_definitive,
            "reason": "complete population coverage" if coverage["complete"] else (
                "server-side native ordering makes the returned prefix definitive without scanning the population"
                if query_sufficient else (
                    "native ordering proves the first returned row, but the entire requested result is incomplete"
                    if best_first_definitive else partial_reason
                )
            ),
        }
        if not definitive:
            warnings = list(data.get("warnings") or [])
            notice = (
                "partial coverage: native ordering proves the first returned row; the entire requested result is incomplete"
                if best_first_definitive else
                "partial coverage: matched rows are evidence only, not a complete population result"
                if filtered_rows else
                "partial coverage: the first row, min/max or argmax is not a definitive population winner"
            )
            if notice not in warnings:
                warnings.append(notice)
            data["warnings"] = warnings
        data["scope"]["requested"] = request.scope
        data["scope"]["max_pages"] = request.max_pages
        data["scope"]["traverse_row_limit"] = DEFAULT_TRAVERSE_ROW_LIMIT
        ranked_search = _ranked_search_evidence(data, page, merged, request)
        if ranked_search is not None:
            data["ranked_search"] = ranked_search
        data["population"] = population_info(merged, result, traversal)
        duplicate_rows = _duplicate_row_groups(result.rows)
        if duplicate_rows:
            data["duplicate_rows"] = duplicate_rows
        resolve_link_elements = request.scope != "traverse"
        links = self._result_links(page, merged, result.row_keys, resolve_elements=resolve_link_elements)
        if links:
            data["links"] = links
            data["row_link_details"] = self._row_link_details(
                state, page, merged, result.row_keys, links,
                include_refs=request.scope != "traverse", resolve_elements=resolve_link_elements,
            )
            if len(links) >= MAX_RESULT_LINKS:
                data["links_note"] = "at most the first 50 returned row keys are linked; narrow or limit the query for complete row actions"
        if request.linked:
            linked_budget = LINKED_TIME_BUDGET_SECONDS
            if overall_started is not None:
                linked_budget = max(0.0, READ_ROWS_TOTAL_TIME_BUDGET_SECONDS - (time.monotonic() - overall_started))
            prior_scan = (cursor_state or {}).get("linked_scan") if isinstance((cursor_state or {}).get("linked_scan"), dict) else {}
            prior_outcomes = prior_scan.get("outcomes") if prior_scan.get("text") == request.linked else {}
            prior_outcome_count = (
                sum(1 for outcome in prior_outcomes.values() if not (isinstance(outcome, dict) and _retriable_error_outcome(outcome)))
                if isinstance(prior_outcomes, dict) else 0
            )
            linked_rows, linked_note, linked_coverage, linked_outcomes = attach_linked_results(
                self._adapter(state), state.id, page, merged, result.rows, result.row_keys, links, request.linked,
                safety_policy=getattr(self, "safety_policy", None),
                time_budget_seconds=linked_budget,
                prior_outcomes=prior_outcomes if isinstance(prior_outcomes, dict) else {},
                return_state=True,
                resolve_elements=resolve_link_elements,
            )
            data["linked"] = linked_rows
            data["linked_coverage"] = linked_coverage
            data["_linked_scan"] = {
                "text": request.linked,
                "outcomes": linked_outcomes,
                "unchecked": int(linked_coverage.get("unchecked") or 0),
                "resolved_this_read": max(0, len(linked_outcomes) - prior_outcome_count),
            }
            notes = [linked_note] if linked_note else []
            budget_unchecked = any(isinstance(item, dict) and item.get("unchecked") for item in linked_rows)
            total_budget = READ_ROWS_TOTAL_TIME_BUDGET_SECONDS
            if budget_unchecked and linked_budget + 0.25 < total_budget:
                notes.append(f"linked-page checking was limited to {linked_budget:.1f} seconds by the {total_budget:g} second total read_rows budget")
            if notes:
                data["linked_note"] = "; ".join(notes)
        return data

    @staticmethod
    def _continuation_guidance(request: QueryRequest, cursor: str, data: dict[str, Any], linked_scan: dict[str, Any] | None = None) -> dict[str, Any]:
        coverage = data.get("coverage") or {}
        total = coverage.get("total")
        seen = coverage.get("seen", 0)
        broad = isinstance(total, int) and isinstance(seen, int) and total > 0 and seen / total < 0.25
        arguments = {
            "collection": request.collection, "surface": request.surface, "scope": "traverse", "cursor": cursor,
            "population_time_budget_seconds": request.population_time_budget_seconds,
        }
        if request.max_pages_explicit:
            arguments["max_pages"] = request.max_pages
        if request.sql:
            arguments["sql"] = request.sql
        for key in ("columns", "where", "group_by", "measures", "sort", "limit", "linked"):
            value = getattr(request, key)
            if value not in (None, [], {}):
                arguments[key] = value
        linked_coverage = data.get("linked_coverage") if isinstance(data.get("linked_coverage"), dict) else {}
        matched = coverage.get("matched")
        match_note = ""
        if isinstance(matched, int) and isinstance(seen, int) and seen > 0 and matched < seen:
            match_note = f"only {matched}/{seen} scanned rows match; "
        match_pages = coverage.get("match_pages") if isinstance(coverage.get("match_pages"), list) else []
        zero_tail = 0
        for pair in reversed(match_pages):
            if not (isinstance(pair, list) and len(pair) == 2 and pair[1] and pair[0] == 0):
                break
            zero_tail += 1
        if zero_tail:
            match_note += "no matches on the last scanned page; " if zero_tail == 1 else f"no matches in the last {zero_tail} scanned pages; "
        linked_unchecked = int(linked_coverage.get("unchecked") or 0)
        if linked_unchecked:
            resolved = int((linked_scan or {}).get("resolved_this_read") or 0)
            if resolved:
                estimate = f"; at the observed rate about {math.ceil(linked_unchecked / resolved)} more read_rows calls are needed"
            else:
                estimate = "; the checking rate is not measurable yet"
            action = (
                f"{linked_unchecked} remaining linked rows{estimate}; "
                "continue this cursor to check them; skipped or errored rows are not verified"
            )
        elif coverage.get("best_first_definitive"):
            action = match_note + "the first returned row is definitive; continue this cursor if the entire requested result is required"
        elif broad:
            action = (
                f"the population is broad; {match_note}prefer a narrower visible category, filter or search first, "
                "or continue this cursor when exhaustive coverage is required"
            )
        else:
            action = (
                match_note +
                "continue this cursor only if the task requires complete population coverage; otherwise report that the evidence is non-definitive"
            )
        return {"cursor": cursor, "next_call": {"tool": "read_rows", "arguments": arguments}, "action": action}

    def _continuation_cursor(
        self,
        state: SurfaceState,
        request: QueryRequest,
        canonical: str,
        merged: Collection,
        traversal: dict[str, Any],
        data: dict[str, Any],
    ) -> str | None:
        linked_scan = data.pop("_linked_scan", None)
        linked_unchecked = int(linked_scan.get("unchecked") or 0) if isinstance(linked_scan, dict) else 0
        population_continues = traversal.get("stop_reason") in CONTINUATION_STOP_REASONS
        if request.scope == "traverse" and (population_continues or linked_unchecked):
            if request.cursor:
                self.cursors.discard(request.cursor)
            population_meta = {key: value for key, value in traversal.items() if not key.startswith("_")}
            cursor_state = {
                "canonical": canonical,
                "surface": request.surface,
                "population_key": _population_cursor_key(request),
                "rows": [row.to_dict() for row in merged.rows],
                "last_page_fingerprint": traversal.get("_last_page_fingerprint"),
                "last_page_content_fingerprint": traversal.get("_last_page_content_fingerprint"),
                "content_fingerprints": traversal.get("_content_fingerprints", []),
                "next_page_ordinal": traversal.get("_next_page_ordinal", 0),
                "page_row_counts": traversal.get("_page_row_counts", []),
                "static_index": traversal.get("_static_resume"),
                "native_sort": traversal.get("native_sort"),
                "created_revision": state.revision,
                "population_complete": bool(traversal.get("complete")),
                "population_meta": jsonable(population_meta),
                "collection_schema": jsonable({
                    "id": merged.id,
                    "kind": merged.kind,
                    "label": merged.label,
                    "columns": merged.columns,
                    "coverage": merged.coverage,
                    "pager": merged.pager,
                    "sort": merged.sort,
                    "filter": merged.filter,
                }),
            }
            if isinstance(linked_scan, dict):
                cursor_state["linked_scan"] = jsonable(linked_scan)
            cursor = self.cursors.put(cursor_state)
            reason = str(traversal.get("end_evidence") or "population coverage is incomplete")
            if linked_unchecked:
                linked_reason = f"{linked_unchecked} linked rows remain unchecked"
                reason = f"{reason}; {linked_reason}" if population_continues else linked_reason
            data["continuation"] = {"cursor": cursor, "reason": reason}
            data["coverage_guidance"] = self._continuation_guidance(request, cursor, data, linked_scan=linked_scan)
            return cursor
        if request.cursor:
            self.cursors.discard(request.cursor)
        return None


    def _sql_data(self, merged: Collection, traversal: dict[str, Any], request: QueryRequest) -> dict[str, Any]:
        handle = str((request.collection_match or {}).get("handle") or merged.id)
        data = execute_sql(merged, str(request.sql), handle=handle, title=merged.label)
        coverage = {key: value for key, value in traversal.items() if not key.startswith("_")}
        coverage.setdefault("seen", len(merged.rows))
        coverage.setdefault("complete", True)
        coverage["population_scope"] = request.scope
        data["coverage"] = coverage
        data["partial"] = not bool(coverage.get("complete", True))
        if data["partial"]:
            data["warnings"] = ["partial coverage: SQL rows are evidence only, not a definitive population result"]
        data["answerability"] = {
            "definitive": bool(coverage.get("complete", True)),
            "winner_definitive": bool(coverage.get("complete", True)),
            "reason": "complete population coverage" if coverage.get("complete", True) else "partial population coverage; SQL results are evidence only",
        }
        data["scope"] = {"requested": request.scope, "max_pages": request.max_pages, "traverse_row_limit": DEFAULT_TRAVERSE_ROW_LIMIT}
        data["source_collection"] = {"id": merged.id, "title": merged.label, "rows": len(merged.rows)}
        return data

    def _query_impl(self, request: QueryRequest) -> dict[str, Any]:
        overall_started = time.monotonic()
        state, canonical, cursor_state, initial_page, initial_collection = self._prepare_query(request)
        requested_population_budget = float(request.population_time_budget_seconds)
        linked_budget_capped = request.linked and requested_population_budget > READ_ROWS_TOTAL_TIME_BUDGET_SECONDS
        if linked_budget_capped:
            request = replace(request, population_time_budget_seconds=READ_ROWS_TOTAL_TIME_BUDGET_SECONDS)
        population_request = request
        page, merged, traversal = self._population_for_scope(
            state, population_request, cursor_state, initial_page, initial_collection
        )
        self._check_global_coverage(request, traversal)
        data = self._sql_data(merged, traversal, request) if request.sql is not None else self._query_data(state, page, merged, traversal, request, overall_started, cursor_state)
        if linked_budget_capped:
            note = {
                "field": "population_time_budget_seconds",
                "given": requested_population_budget,
                "interpreted_as": READ_ROWS_TOTAL_TIME_BUDGET_SECONDS,
                "reason": f"one read is capped at {READ_ROWS_TOTAL_TIME_BUDGET_SECONDS:g} seconds; continue the returned cursor",
            }
            data["interpreted_as"] = [note, *data.get("interpreted_as", [])]
        binding = self._binding_for_collection(merged, merged.rows, data.get("coverage") or traversal, request.subgoal)
        if binding is not None:
            data["binding"] = binding
        visible_columns = _sql_visible_columns(data, str(request.sql)) if request.sql is not None else (
            {str(column) for column in request.columns} if request.columns else None
        )
        answer_format = self._answer_format_for_collection(merged, data, visible_columns)
        if answer_format is not None:
            data["answer_format"] = answer_format
        data = _evidence_surfaces_before_rows(data)
        next_cursor = self._continuation_cursor(state, request, canonical, merged, traversal, data)
        if request.detail == "compact":
            hint = None
            if not request.linked:
                hint = collection_linked_read_hint(
                    page,
                    merged,
                    str((request.collection_match or {}).get("name") or merged.label or request.collection),
                    safety_policy=self.safety_policy,
                )
            data = compact_query_data(data, page.url, hint)
        self._attach_rank_hint(data, page, merged, request)
        return self._envelope(request.surface, state.revision, "query", data, next_cursor)

    def query(
        self,
        surface: str,
        collection: str,
        columns: list[str] | None = None,
        where: list[Any] | None = None,
        group_by: list[str] | None = None,
        measures: list[Any] | None = None,
        sort: list[Any] | None = None,
        limit: int | None = None,
        scope: str = "visible",
        cursor: str | None = None,
        max_pages: int = DEFAULT_TRAVERSE_MAX_PAGES,
        collection_match: dict[str, Any] | None = None,
        subgoal: str = "",
        population_time_budget_seconds: float = DEFAULT_POPULATION_TIME_BUDGET_SECONDS,
        detail: str = "full",
        use_static_index: bool | None = None,
        static_max_pages: int | None = None,
        max_pages_explicit: bool = True,
        linked: str | None = None,
    ) -> dict[str, Any]:
        resolved_static_index = max_pages >= DEFAULT_TRAVERSE_MAX_PAGES if use_static_index is None else bool(use_static_index)
        request = QueryRequest(
            surface, collection, columns, where, group_by, measures, sort,
            limit, scope, cursor, max_pages, collection_match, subgoal=subgoal,
            population_time_budget_seconds=population_time_budget_seconds,
            detail=detail,
            use_static_index=resolved_static_index,
            static_max_pages=static_max_pages,
            max_pages_explicit=max_pages_explicit,
            linked=linked,
        )
        return self._call(surface, lambda: self._query_impl(request))

    def sql_query(
        self,
        surface: str,
        collection: str,
        sql: str,
        scope: str = "traverse",
        max_pages: int = DEFAULT_TRAVERSE_MAX_PAGES,
        collection_match: dict[str, Any] | None = None,
        subgoal: str = "",
        population_time_budget_seconds: float = DEFAULT_POPULATION_TIME_BUDGET_SECONDS,
        cursor: str | None = None,
        detail: str = "full",
        use_static_index: bool | None = None,
        static_max_pages: int | None = None,
        max_pages_explicit: bool = True,
    ) -> dict[str, Any]:
        resolved_static_index = max_pages >= DEFAULT_TRAVERSE_MAX_PAGES if use_static_index is None else bool(use_static_index)
        request = QueryRequest(
            surface, collection, None, None, None, None, None,
            None, scope, cursor, max_pages, collection_match, sql, subgoal,
            population_time_budget_seconds=population_time_budget_seconds,
            detail=detail,
            use_static_index=resolved_static_index,
            static_max_pages=static_max_pages,
            max_pages_explicit=max_pages_explicit,
        )
        return self._call(surface, lambda: self._query_impl(request))


