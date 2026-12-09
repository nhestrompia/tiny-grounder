"""Typed collection querying and immutable-population traversal operations."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, replace
from typing import Any
from urllib.parse import urljoin, urlparse

from grounder.records import Collection, Page
from grounder_tool.pager import pager_next, pager_prev
from grounder_tool.query import run_query, validate_query_plan
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState, fingerprint_page
from grounder_tool.server.serialization import jsonable
from grounder_tool.server.sql_rows import execute_sql
from grounder_tool.server.static_population import DEFAULT_POPULATION_TIME_BUDGET_SECONDS, static_catalog_population
from grounder_tool.server.traverse import (
    CONTINUATION_STOP_REASONS,
    DEFAULT_TRAVERSE_MAX_PAGES,
    DEFAULT_TRAVERSE_ROW_LIMIT,
    MAX_TRAVERSE_PAGES,
    canonical_query,
    find_collection,
    population_info,
    traverse_collection,
)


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


MAX_RESULT_LINKS = 50
COMPACT_COVERAGE_KEYS = ("seen", "total", "complete", "pages", "pages_expected", "state", "stop_reason", "population_scope")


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


def _compact_row_links(data: dict[str, Any]) -> list[dict[str, Any]]:
    links = data.get("links") or {}
    if not links:
        return []
    compact = []
    for index, item in enumerate(data.get("row_keys") or []):
        if isinstance(item, list):
            continue
        keys = [item]
        href = next((links[str(key)] for key in keys if str(key) in links), None)
        if href:
            compact.append({"row": index, "href": href})
    return compact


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


def compact_query_data(data: dict[str, Any]) -> dict[str, Any]:
    """Project a query result to the operational default while `detail="full"` retains diagnostics."""
    full_coverage = dict(data.get("coverage") or {})
    coverage = _compact_coverage(full_coverage)
    compact: dict[str, Any] = {"coverage": coverage, "partial": bool(data.get("partial"))}
    for key in ("warnings", "binding", "answer_format", "interpreted_as"):
        if _present(data.get(key)):
            compact[key] = data[key]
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
    if incomplete or error_count:
        evidence = str(full_coverage.get("end_evidence") or "")
        if evidence:
            coverage["end_evidence"] = evidence[:180]
        if error_count:
            coverage["error_count"] = error_count
        if data.get("continuation"):
            action = "resume the top-level next cursor only if complete coverage is required"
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
    row_links = _compact_row_links(data)
    if row_links:
        compact["row_links"] = row_links
        if _present(data.get("links_note")):
            compact["links_note"] = data["links_note"]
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
        elif isinstance(control_ref, str) and control_ref in state.refs:
            element = state.refs[control_ref]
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
        adapter.dispatch(state.id, {"op": "click"}, element.node_id)

    def _click_collection_next(self, state: SurfaceState, page: Page, collection: Collection) -> None:
        self._click_collection_control(state, page, collection, "next")

    def _click_collection_prev(self, state: SurfaceState, page: Page, collection: Collection) -> None:
        self._click_collection_control(state, page, collection, "prev")

    def _traverse(self, state: SurfaceState, collection_name: str, max_pages: int, cursor_state: dict[str, Any] | None, reference_collection: Collection | None = None, semantic_name: str = "", initial_page: Page | None = None):
        """Compatibility orchestration shim used by older in-repo tooling."""
        return traverse_collection(
            extract=lambda: self._extract(state),
            extract_candidate=lambda: self._extract(state),
            click_next=lambda page, collection: self._click_collection_next(state, page, collection),
            click_prev=lambda page, collection: self._click_collection_prev(state, page, collection),
            fingerprint_page=fingerprint_page,
            collection_name=collection_name,
            max_pages=max_pages,
            cursor_state=cursor_state,
            reference_collection=reference_collection,
            semantic_name=semantic_name,
            initial_page=initial_page,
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

    def _remember_population_capture(self, key: str, collection: Collection, traversal: dict[str, Any]) -> None:
        while len(self.population_captures) >= self.max_population_captures:
            self.population_captures.pop(next(iter(self.population_captures)), None)
        public_traversal = {k: v for k, v in traversal.items() if not k.startswith("_")}
        self.population_captures[key] = (self._clone_collection(collection), jsonable(public_traversal))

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
            request.measures, request.sort, request.limit, request.scope, request.sql,
        )
        cursor_state = self.cursors.get(request.cursor, canonical=canonical, surface=request.surface) if request.cursor else None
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
    ) -> tuple[Page, Collection, dict[str, Any]] | None:
        cached = self.population_captures.get(capture_key)
        if cached is None:
            return None
        cached_collection, cached_traversal = cached
        merged = self._clone_collection(cached_collection)
        traversal = dict(cached_traversal)
        traversal.update({
            "cache_reused": True,
            "end_evidence": "reused the immutable complete capture because surface, collection, filter, sort and freshness revision are unchanged",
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

    def _traverse_population(
        self,
        state: SurfaceState,
        request: QueryRequest,
        cursor_state: dict[str, Any] | None,
        initial_page: Page,
        initial_collection: Collection,
    ) -> tuple[Page, Collection, dict[str, Any]]:
        capture_key = self._population_capture_key(state, initial_collection, state.revision)
        cached = self._cached_population(initial_page, initial_collection, capture_key) if cursor_state is None else None
        if cached is not None:
            return cached
        page, merged, traversal = self._traverse(
            state, request.collection, request.max_pages, cursor_state,
            reference_collection=initial_collection,
            semantic_name=str((request.collection_match or {}).get("name") or ""),
            initial_page=initial_page,
        )
        traversal["cache_reused"] = False
        if traversal.get("complete") is True and cursor_state is None:
            end_key = self._population_capture_key(state, merged, state.revision)
            self._remember_population_capture(end_key, merged, traversal)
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
            adapter = self._adapter(state)
            static_cursor = cursor_state is not None and cursor_state.get("static_index") is not None
            if request.use_static_index and (cursor_state is None or static_cursor) and getattr(adapter, "name", "") == "web" and hasattr(adapter, "fetch_static_collections"):
                try:
                    indexed = static_catalog_population(
                        adapter=adapter,
                        surface=state.id,
                        initial_page=initial_page,
                        initial_collection=initial_collection,
                        row_limit=DEFAULT_TRAVERSE_ROW_LIMIT,
                        cache=self.static_population_cache,
                        cursor_state=cursor_state if static_cursor else None,
                        time_budget_seconds=float(request.population_time_budget_seconds),
                        max_pages=request.static_max_pages,
                    )
                except (AdapterError, ServerError):
                    if static_cursor:
                        raise
                    indexed = None
                if indexed is not None:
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
        global_read = bool(request.sort) or any(op in {"min", "max"} for op in measure_ops)
        if global_read and request.scope != "visible" and not bool(traversal.get("complete", True)):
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
    def _coverage_data(raw_data: dict[str, Any], traversal: dict[str, Any], request: QueryRequest) -> dict[str, Any]:
        coverage = dict(raw_data.get("coverage") or {})
        coverage.update({key: value for key, value in traversal.items() if not key.startswith("_")})
        coverage["complete"] = bool(coverage.get("complete")) and bool(traversal.get("complete", True))
        coverage["population_scope"] = request.scope
        return {key: value for key, value in coverage.items() if not key.startswith("_")}

    @staticmethod
    def _result_links(page: Page, merged: Collection, row_keys: list[Any]) -> dict[str, str]:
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
                title = next((cell for cell in row.cells if cell.column == "title" and cell.href), None)
                cell = title or next((candidate for candidate in row.cells if candidate.href), None)
                if cell is not None:
                    links[str(key)] = urljoin(page.url, cell.href)
        return links

    def _query_data(
        self,
        page: Page,
        merged: Collection,
        traversal: dict[str, Any],
        request: QueryRequest,
    ) -> dict[str, Any]:
        result = self._run_collection_query(page, merged, request)
        raw_data = asdict(result)
        coverage = self._coverage_data(raw_data, traversal, request)
        partial = bool(raw_data.get("partial"))
        if result.partial or not coverage["complete"]:
            partial = bool(result.measures) or partial
        data = {"coverage": coverage, "partial": partial}
        if int(raw_data.get("pre_limit_count") or 0) > len(raw_data.get("rows") or []):
            data["truncated"] = True
        for key, value in raw_data.items():
            if key not in data:
                data[key] = value
        data["answerability"] = {
            "definitive": bool(coverage["complete"]),
            "winner_definitive": bool(coverage["complete"]),
            "reason": "complete population coverage" if coverage["complete"] else (
                "partial population coverage; ranked rows and extrema are evidence only, not a definitive winner"
            ),
        }
        if not coverage["complete"]:
            warnings = list(data.get("warnings") or [])
            notice = "partial coverage: the first row, min/max or argmax is not a definitive population winner"
            if notice not in warnings:
                warnings.append(notice)
            data["warnings"] = warnings
        data["scope"]["requested"] = request.scope
        data["scope"]["max_pages"] = request.max_pages
        data["scope"]["traverse_row_limit"] = DEFAULT_TRAVERSE_ROW_LIMIT
        data["population"] = population_info(merged, result, traversal)
        links = self._result_links(page, merged, result.row_keys)
        if links:
            data["links"] = links
            if len(links) >= MAX_RESULT_LINKS:
                data["links_note"] = "at most the first 50 returned row keys are linked; narrow or limit the query for complete row actions"
        return data

    @staticmethod
    def _continuation_guidance(request: QueryRequest, cursor: str, data: dict[str, Any]) -> dict[str, Any]:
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
        for key in ("columns", "where", "group_by", "measures", "sort", "limit"):
            value = getattr(request, key)
            if value not in (None, [], {}):
                arguments[key] = value
        action = (
            "the population is broad; narrow it with the site's filters or search before continuing unless the task requires exhaustive coverage"
            if broad else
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
        if request.scope == "traverse" and traversal.get("stop_reason") in CONTINUATION_STOP_REASONS:
            cursor = self.cursors.put({
                "canonical": canonical,
                "surface": request.surface,
                "rows": [row.to_dict() for row in merged.rows],
                "last_page_fingerprint": traversal.get("_last_page_fingerprint"),
                "last_page_content_fingerprint": traversal.get("_last_page_content_fingerprint"),
                "content_fingerprints": traversal.get("_content_fingerprints", []),
                "next_page_ordinal": traversal.get("_next_page_ordinal", 0),
                "static_index": traversal.get("_static_resume"),
                "created_revision": state.revision,
            })
            data["continuation"] = {"cursor": cursor, "reason": traversal.get("end_evidence")}
            data["coverage_guidance"] = self._continuation_guidance(request, cursor, data)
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
        state, canonical, cursor_state, initial_page, initial_collection = self._prepare_query(request)
        page, merged, traversal = self._population_for_scope(
            state, request, cursor_state, initial_page, initial_collection
        )
        self._check_global_coverage(request, traversal)
        data = self._sql_data(merged, traversal, request) if request.sql is not None else self._query_data(page, merged, traversal, request)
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
            data = compact_query_data(data)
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


