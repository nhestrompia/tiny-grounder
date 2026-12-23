"""Typed collection pager traversal and continuation-cursor storage."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import urljoin

from grounder.records import Collection, Page, Row
from grounder_tool.pager import pager_next, pager_prev
from grounder_tool.query import QueryError
from grounder_tool.server.errors import ServerError
from grounder_tool.server.serialization import jsonable
from grounder_tool.server.semantic import canonical_label, semantic_collection_names
from grounder_tool.server.waits import wait_until

DEFAULT_TRAVERSE_MAX_PAGES = 20
MAX_TRAVERSE_PAGES = 100
DEFAULT_TRAVERSE_ROW_LIMIT = 10_000
PAGER_APPEAR_TIMEOUT_SECONDS = 0.75
POPULATION_LOAD_TIMEOUT_SECONDS = 5.0
PAGE_CHANGE_TIMEOUT_SECONDS = 5.0
CURSOR_TTL_SECONDS = 900.0
CONTINUATION_STOP_REASONS = {"page_bound", "row_bound", "time_budget"}

ExtractPage = Callable[[], Page]
ClickNext = Callable[[Page, Collection], None]
FingerprintPage = Callable[[Page], str]
LocateCollection = Callable[[Page], Collection]


def collection_choice_payload(page: Page) -> list[str]:
    names = semantic_collection_names(page)
    return [
        f"{names[collection.id]} (id={collection.id}, rows={len(collection.rows)})"
        for collection in page.collections
    ]


def _column_ids(collection: Collection) -> set[str]:
    ids = {str(spec.get("id", "")) for spec in collection.columns if spec.get("id")}
    if ids:
        return ids
    return {cell.column for row in collection.rows for cell in row.cells}


def collection_match_score(reference: Collection, candidate: Collection, *, semantic_name: str = "", page: Page | None = None) -> float:
    """Conservative structural identity score for rediscovering one collection after a re-render."""
    score = 0.0
    if candidate.id == reference.id:
        score += 2.0
    if canonical_label(candidate.label) and canonical_label(candidate.label) == canonical_label(reference.label):
        score += 3.0
    if page is not None and semantic_name:
        names = semantic_collection_names(page)
        if canonical_label(names.get(candidate.id, "")) == canonical_label(semantic_name):
            score += 3.0
    if candidate.kind == reference.kind:
        score += 1.0
    left, right = _column_ids(reference), _column_ids(candidate)
    if left and right:
        overlap = len(left & right) / max(1, len(left | right))
        score += 3.0 * overlap
        if overlap < 0.34:
            score -= 3.0
    ref_total, cand_total = reference.coverage.get("total"), candidate.coverage.get("total")
    if isinstance(ref_total, int) and isinstance(cand_total, int) and ref_total == cand_total:
        score += 0.5
    return score


def rediscover_collection(
    page: Page,
    reference: Collection,
    *,
    fallback_name: str,
    semantic_name: str = "",
) -> Collection:
    """Find the same logical collection despite positional extractor ids changing across pager transitions."""
    scored = [
        (collection_match_score(reference, candidate, semantic_name=semantic_name, page=page), candidate)
        for candidate in page.collections
    ]
    viable = [(score, collection) for score, collection in scored if score >= 4.0]
    if viable:
        best = max(score for score, _collection in viable)
        winners = [collection for score, collection in viable if score == best]
        unique = list({collection.id: collection for collection in winners}.values())
        if len(unique) == 1:
            return unique[0]
        raise QueryError(
            "ambiguous_collection",
            f"collection {fallback_name!r} is ambiguous after the page transition",
            collection_choice_payload(page),
        )
    raise QueryError(
        "unknown_collection",
        f"collection {fallback_name!r} could not be rediscovered after the page transition",
        collection_choice_payload(page),
    )


def find_collection(page: Page, collection_name: str) -> Collection:
    collection = next((c for c in page.collections if c.id == collection_name), None)
    if collection is None:
        collection = next((c for c in page.collections if c.label == collection_name), None)
    if collection is None:
        raise QueryError(
            "unknown_collection",
            f"unknown collection {collection_name!r}",
            collection_choice_payload(page),
        )
    return collection


def canonical_query(collection: str, columns, where, group_by, measures, sort, limit, scope, sql: str | None = None, linked: str | None = None) -> str:
    payload = {
        "collection": collection, "columns": columns or [], "where": where or [],
        "group_by": group_by or [], "measures": measures or [], "sort": sort or [],
        "limit": limit, "scope": scope, "sql": sql or "", "linked": linked or "",
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def row_content_fingerprint(row: Row) -> str:
    """Content-only row fingerprint; positional key text never participates in repeat detection."""
    payload = {
        "cells": [
            {
                "column": cell.column,
                "text": cell.text,
                "value": cell.value,
                "unit": cell.unit,
                "state": jsonable(cell.state, sort_keys=True),
                "href": cell.href,
            }
            for cell in row.cells
        ],
        "selected": row.selected,
        "expanded": row.expanded,
        "depth": row.depth,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def row_population_fingerprint(row: Row, *, base_url: str = "") -> str:
    """Visible-row identity that is stable across the live and static HTML extractors.

    The extractors legitimately differ in typed values, element refs and whether hrefs are
    resolved. Population-cursor validation only needs to know that the user-visible rows are
    the same, so this fingerprint uses normalized text and consistently resolved hrefs.
    """
    payload = {
        "cells": [
            {
                "column": cell.column,
                "text": " ".join(str(cell.text or "").split()),
                "unit": cell.unit,
                "href": urljoin(base_url, cell.href) if cell.href else "",
            }
            for cell in row.cells
        ],
        "selected": row.selected,
        "expanded": row.expanded,
        "depth": row.depth,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def collection_content_fingerprint(collection: Collection) -> str:
    rows = [row_content_fingerprint(row) for row in collection.rows]
    raw = json.dumps({"rows": rows, "filter": collection.filter, "sort": collection.sort}, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def positional_merge_key(row: Row, page_ordinal: int) -> str:
    digest = row_content_fingerprint(row)[:16]
    return f"p{page_ordinal}:{row.key}:h{digest}"


def merge_row(row: Row, page_ordinal: int) -> Row:
    if row.key_quality != "position":
        return row
    return replace(row, key=positional_merge_key(row, page_ordinal))


class CursorStore:
    """Small expiring/evicting store for continuation state."""

    def __init__(self, *, max_size: int = 32, ttl_seconds: float = CURSOR_TTL_SECONDS, clock: Callable[[], float] = time.time) -> None:
        self.max_size = max(1, int(max_size))
        self.ttl_seconds = float(ttl_seconds)
        self.clock = clock
        self._items: dict[str, dict[str, Any]] = {}

    def __len__(self) -> int:
        self._prune_expired()
        return len(self._items)

    def _prune_expired(self) -> None:
        now = self.clock()
        for token in [key for key, item in self._items.items() if float(item.get("expires_at", 0)) <= now]:
            self._items.pop(token, None)

    def put(self, state: dict[str, Any]) -> str:
        self._prune_expired()
        while len(self._items) >= self.max_size:
            self._items.pop(next(iter(self._items)), None)
        token = f"q-{uuid.uuid4().hex[:16]}"
        self._items[token] = dict(state, expires_at=self.clock() + self.ttl_seconds)
        return token

    def get(self, token: str, *, canonical: str, surface: str, population_key: str | None = None) -> dict[str, Any]:
        self._prune_expired()
        state = self._items.get(token)
        if state is None or state.get("surface") != surface:
            raise ServerError("invalid_cursor", "the cursor is unknown, expired or bound to a different query/surface")
        if state.get("canonical") != canonical:
            # Row filters, limits, column selections and SQL presentation do not change what the
            # underlying population scan walks, so a continuation stays valid when the scan identity
            # matches even if the agent restated the presentation differently on resume.
            if not population_key or state.get("population_key") != population_key:
                raise ServerError("invalid_cursor", "the cursor is unknown, expired or bound to a different query/surface")
        return state

    def discard(self, token: str | None) -> None:
        if token:
            self._items.pop(token, None)

    def clear(self) -> None:
        self._items.clear()


def _wait_for_initial_pager(
    extract: ExtractPage,
    locate_collection: Callable[[Page], Collection],
    page: Page,
    collection: Collection,
) -> tuple[Page, Collection]:
    total_rows = collection.coverage.get("total")
    should_wait = (
        isinstance(total_rows, int)
        and len(collection.rows) < total_rows
        and pager_prev(collection) is None
    )
    if not should_wait:
        return page, collection
    latest = (page, collection)

    def ready() -> tuple[Page, Collection] | None:
        nonlocal latest
        candidate = extract()
        candidate_collection = locate_collection(candidate)
        latest = (candidate, candidate_collection)
        return latest if pager_next(candidate_collection) is not None else None

    return wait_until(ready, PAGER_APPEAR_TIMEOUT_SECONDS) or latest


def _wait_for_page_change(
    extract_candidate: ExtractPage,
    locate_collection: Callable[[Page], Collection],
    old_url: str,
    previous_fingerprint: str,
) -> Page | None:
    def changed() -> Page | None:
        candidate = extract_candidate()
        try:
            candidate_collection = locate_collection(candidate)
        except QueryError:
            return None
        # A committed URL is only navigation evidence, not collection-readiness evidence. During a full-page
        # transition the new document can be queryable before its deferred collections render; waiting on the
        # URL alone makes rediscovery race the repaint and misreports a stable collection as missing.
        if not candidate_collection.rows:
            return None
        if candidate.url != old_url:
            return candidate
        if collection_content_fingerprint(candidate_collection) != previous_fingerprint:
            return candidate
        return None

    return wait_until(changed, PAGE_CHANGE_TIMEOUT_SECONDS)


def collection_state(collection: Collection) -> str:
    """Normalise the extraction-time population state: loading, confirmed empty, or loaded."""
    state = str((collection.coverage or {}).get("state") or "")
    if state in {"loading", "empty", "loaded"}:
        return state
    if (collection.coverage or {}).get("loading") is True:
        return "loading"
    if not collection.rows and (collection.coverage or {}).get("total") == 0:
        return "empty"
    return "loaded"


def _wait_for_population_ready(
    extract: ExtractPage,
    locate_collection: Callable[[Page], Collection],
    page: Page,
    collection: Collection,
) -> tuple[Page, Collection]:
    """Wait for a loading collection to become loaded or confirmed empty.

    A placeholder row such as "We couldn't find any records" is not evidence of absence while the grid is
    busy. The wait is bounded; callers receive explicit incomplete coverage when the population never settles.
    """
    def needs_wait(candidate: Collection) -> bool:
        if collection_state(candidate) == "loading":
            return True
        total = candidate.coverage.get("total")
        return bool(
            isinstance(total, int)
            and len(candidate.rows) < total
            and pager_next(candidate) is None
            and pager_prev(candidate) is None
        )

    if not needs_wait(collection):
        return page, collection
    latest = (page, collection)

    def ready() -> tuple[Page, Collection] | None:
        nonlocal latest
        candidate = extract()
        candidate_collection = locate_collection(candidate)
        latest = (candidate, candidate_collection)
        return latest if not needs_wait(candidate_collection) else None

    return wait_until(ready, POPULATION_LOAD_TIMEOUT_SECONDS) or latest


def _collection_page_position(collection: Collection) -> dict[str, Any]:
    pager = collection.pager or {}
    return {
        "page_label": pager.get("page_label", ""),
        "has_next": pager_next(collection) is not None,
        "has_prev": pager_prev(collection) is not None,
    }


@dataclass
class TraversalProgress:
    """Mutable bookkeeping for one bounded scan of an immutable population."""

    rows_by_key: dict[tuple[str, str], Row]
    content_fingerprints_seen: set[str]
    page_ordinal_offset: int
    columns: list[dict[str, str]]
    label: str
    kind: str = "table"
    total: int | None = None
    first_filter: Any = None
    first_sort: Any = None
    pages_seen: int = 0
    boundary_steps: int = 0
    stop_reason: str = "page_bound"
    end_evidence: str = "page bound reached before the pager was exhausted"
    first_page: Page | None = None
    last_page: Page | None = None
    last_collection: Collection | None = None
    steps: int = 0
    last_page_fingerprint: str = ""
    last_page_content_fingerprint: str = ""
    last_resume_boundary: bool = False
    page_row_counts: list[int] = field(default_factory=list)
    # Rows on a later page whose content already appeared on an earlier page of the same scan: the pager
    # overlapped (or repeated) pages, so some rows of the population were likely never shown.
    overlap_rows: int = 0
    content_page: dict[str, int] = field(default_factory=dict)
    pager_refound: bool = False
    restart_at_boundary: Page | None = None

    @classmethod
    def initial(cls, collection_name: str, cursor_state: dict[str, Any] | None) -> "TraversalProgress":
        rows_by_key: dict[tuple[str, str], Row] = {}
        fingerprints: set[str] = set()
        offset = 0
        if cursor_state:
            for raw in cursor_state.get("rows", []):
                row = Row.from_dict(raw)
                rows_by_key[(row.key_quality, row.key)] = row
            fingerprints.update(str(item) for item in cursor_state.get("content_fingerprints", []))
            offset = int(cursor_state.get("next_page_ordinal", 0))
        progress = cls(rows_by_key, fingerprints, offset, [], collection_name)
        if cursor_state:
            progress.page_row_counts = [int(item) for item in cursor_state.get("page_row_counts", []) if isinstance(item, int) and item >= 0]
        return progress


def _collection_locator(reference: Collection, collection_name: str, semantic_name: str) -> Callable[[Page], Collection]:
    def locate(candidate: Page) -> Collection:
        return rediscover_collection(
            candidate,
            reference,
            fallback_name=collection_name,
            semantic_name=semantic_name,
        )
    return locate


def _boundary_unavailable_result(
    page: Page,
    collection: Collection,
    progress: TraversalProgress,
    row_limit: int,
) -> tuple[Page, Collection, dict[str, Any]]:
    coverage = {
        "seen": 0, "total": collection.coverage.get("total"), "complete": False,
        "pages": 0, "boundary_steps": progress.boundary_steps, "start_boundary": False,
        "stop_reason": progress.stop_reason, "end_evidence": progress.end_evidence, "row_limit": row_limit,
        "state": collection_state(collection),
        "ui": {"left_at": _collection_page_position(collection), "url": page.url},
    }
    merged = Collection(progress.label, "table", progress.label, progress.columns, [], coverage, None)
    return page, merged, coverage


def _step_to_previous_boundary(
    extract: ExtractPage,
    extract_candidate: ExtractPage,
    click_prev: ClickNext,
    locate_collection: Callable[[Page], Collection],
    page: Page,
    collection: Collection,
) -> tuple[Page, Collection, str]:
    previous_fp = collection_content_fingerprint(collection)
    old_url = page.url
    try:
        click_prev(page, collection)
    except ServerError as exc:
        return page, collection, f"could not return to the population boundary: {exc.detail}"
    _wait_for_page_change(extract_candidate, locate_collection, old_url, previous_fp)
    page = extract()
    collection = locate_collection(page)
    page, collection = _wait_for_population_ready(extract, locate_collection, page, collection)
    return page, collection, ""


def _rewind_to_boundary(
    extract: ExtractPage,
    extract_candidate: ExtractPage,
    click_prev: ClickNext | None,
    locate_collection: Callable[[Page], Collection],
    page: Page,
    collection: Collection,
    progress: TraversalProgress,
    max_pages: int,
    cursor_state: dict[str, Any] | None,
) -> tuple[Page, Collection]:
    boundary_error = ""
    while not cursor_state and pager_prev(collection) is not None and progress.boundary_steps < max_pages:
        if click_prev is None:
            progress.stop_reason = "traversal_error"
            progress.end_evidence = "the collection is not at its first page and no previous-page dispatch is available"
            return page, collection
        page, collection, boundary_error = _step_to_previous_boundary(
            extract, extract_candidate, click_prev, locate_collection, page, collection
        )
        if boundary_error:
            progress.stop_reason = "traversal_error"
            progress.end_evidence = boundary_error
            break
        progress.boundary_steps += 1
        progress.first_page = page
        progress.last_page = page
        progress.last_collection = collection
    if not cursor_state and pager_prev(collection) is not None and progress.boundary_steps >= max_pages and not boundary_error:
        progress.stop_reason = "traversal_error"
        progress.end_evidence = f"could not reach the population boundary within {max_pages} previous-page steps"
    elif not boundary_error and progress.stop_reason != "traversal_error":
        progress.stop_reason = "page_bound"
        progress.end_evidence = "page bound reached before the pager was exhausted"
    return page, collection


def _scan_page(
    extract: ExtractPage,
    locate_collection: Callable[[Page], Collection],
    boundary_page: Page,
    boundary_collection: Collection,
    progress: TraversalProgress,
    prefetched_page: Page | None = None,
) -> tuple[Page, Collection]:
    if progress.steps == 1:
        return boundary_page, boundary_collection
    page = prefetched_page if prefetched_page is not None else extract()
    collection = locate_collection(page)
    return _wait_for_population_ready(extract, locate_collection, page, collection)


def _merge_collection_page(
    page: Page,
    collection: Collection,
    progress: TraversalProgress,
    cursor_state: dict[str, Any] | None,
    fingerprint_page: FingerprintPage,
) -> bool:
    progress.first_page = progress.first_page or page
    progress.last_page = page
    progress.last_collection = collection
    progress.label, progress.kind = collection.label, collection.kind
    if progress.first_filter is None:
        progress.first_filter = collection.filter
        progress.first_sort = collection.sort
    elif collection.filter != progress.first_filter or collection.sort != progress.first_sort:
        progress.stop_reason = "changed_filters"
        progress.end_evidence = "the collection filter or sort changed while traversing; restart the query for the new population"
        return False
    if not progress.columns:
        progress.columns = list(collection.columns)
    else:
        known = {column.get("id") for column in progress.columns}
        progress.columns.extend(column for column in collection.columns if column.get("id") not in known)
    progress.total = max(
        [value for value in (progress.total, collection.coverage.get("total")) if isinstance(value, int)],
        default=None,
    )

    page_fp = fingerprint_page(page)
    content_fp = collection_content_fingerprint(collection)
    progress.last_page_fingerprint = page_fp
    progress.last_page_content_fingerprint = content_fp
    boundary_fp = str((cursor_state or {}).get("last_page_content_fingerprint", ""))
    progress.last_resume_boundary = bool(
        cursor_state and progress.steps == 1 and (
            page_fp == cursor_state.get("last_page_fingerprint") or content_fp == boundary_fp
        )
    )
    if progress.last_resume_boundary:
        progress.content_fingerprints_seen.add(content_fp)
        return True
    if content_fp in progress.content_fingerprints_seen:
        progress.stop_reason = "repeated_cursor"
        progress.end_evidence = "following the pager returned the same collection content again"
        return False
    _merge_rows_on_page(collection, progress, content_fp)
    return True


def _merge_rows_on_page(collection: Collection, progress: TraversalProgress, content_fp: str) -> None:
    ordinal = progress.page_ordinal_offset + progress.pages_seen + 1
    before = len(progress.rows_by_key)
    for source_row in collection.rows:
        row_fp = row_content_fingerprint(source_row)
        first_page = progress.content_page.setdefault(row_fp, ordinal)
        if first_page < ordinal:
            progress.overlap_rows += 1
            if source_row.key_quality == "position":
                continue  # the same row shown again on a later page is not a new population member
        row = merge_row(source_row, ordinal)
        progress.rows_by_key.setdefault((row.key_quality, row.key), row)
    progress.page_row_counts.append(len(progress.rows_by_key) - before)
    progress.pages_seen += 1
    progress.content_fingerprints_seen.add(content_fp)


def _short_of_total(progress: TraversalProgress) -> bool:
    return isinstance(progress.total, int) and len(progress.rows_by_key) < progress.total


def _finish_without_next(progress: TraversalProgress) -> None:
    if isinstance(progress.total, int) and len(progress.rows_by_key) < progress.total:
        progress.stop_reason = "lost_next"
        progress.end_evidence = (
            f"the next control disappeared after {len(progress.rows_by_key)} of {progress.total} advertised rows; "
            "coverage is incomplete. If the listing is not on its first page, go to the first page (or raise its "
            "page size) and read again"
        )
    else:
        progress.stop_reason = "no_next"
        progress.end_evidence = "the collection exposes no enabled next control at the end of the population"


def _scan_population(
    extract: ExtractPage,
    extract_candidate: ExtractPage,
    click_next: ClickNext,
    locate_collection: Callable[[Page], Collection],
    fingerprint_page: FingerprintPage,
    boundary_page: Page,
    boundary_collection: Collection,
    progress: TraversalProgress,
    max_pages: int,
    row_limit: int,
    cursor_state: dict[str, Any] | None,
    deadline: float | None = None,
    matched_stop: Callable[[list[Row]], bool] | None = None,
) -> None:
    prefetched_page: Page | None = None
    while progress.pages_seen < max_pages and progress.steps <= max_pages:
        if deadline is not None and time.monotonic() >= deadline:
            progress.stop_reason = "time_budget"
            progress.end_evidence = "stopped at the population time budget before the pager was exhausted"
            break
        progress.steps += 1
        page, collection = _scan_page(
            extract, locate_collection, boundary_page, boundary_collection, progress, prefetched_page,
        )
        prefetched_page = None
        if not _merge_collection_page(page, collection, progress, cursor_state, fingerprint_page):
            break
        next_ref = pager_next(collection)
        coverage = dict(collection.coverage or {})
        coverage_total = coverage.get("total")
        if (
            next_ref is not None
            and coverage.get("complete") is True
            and isinstance(coverage_total, int)
            and not isinstance(coverage_total, bool)
            and len(progress.rows_by_key) >= coverage_total
        ):
            # A fully-realized population never needs the pager: direct Win32 list reads and
            # small in-viewport lists arrive complete in one extraction, and scrolling further
            # can only rediscover the same rows. Finishing here is what makes a 500-row direct
            # read cost one extraction instead of a wasteful repeated_cursor scroll cycle.
            progress.stop_reason = "no_next"
            progress.end_evidence = "the collection reported its full population in a single extraction"
            break
        if matched_stop is not None and next_ref is not None and matched_stop(list(progress.rows_by_key.values())):
            progress.stop_reason = "matched_row_bound"
            progress.end_evidence = "stopped after the requested matching rows were found with a next control still present"
            break
        if len(progress.rows_by_key) >= row_limit and next_ref is not None:
            progress.stop_reason = "row_bound"
            progress.end_evidence = f"stopped at the traverse row bound of {row_limit} rows with a next control still present"
            break
        if next_ref is None and _short_of_total(progress) and not progress.pager_refound:
            # A grid re-render (a column toggle, a late pager) can drop the pager from one extraction. Look again
            # once before calling the population short.
            progress.pager_refound = True
            fresh = extract()
            try:
                fresh_collection = locate_collection(fresh)
            except ServerError:
                fresh_collection = None
            if fresh_collection is not None and pager_next(fresh_collection) is not None:
                page, collection, next_ref = fresh, fresh_collection, pager_next(fresh_collection)
            elif (
                fresh_collection is not None and pager_prev(fresh_collection) is not None
                and not cursor_state and progress.pages_seen == 1
            ):
                # The scan began on a later page whose previous control was not visible at the start.
                progress.restart_at_boundary = fresh
                progress.stop_reason = "restart"
                break
        if next_ref is None:
            _finish_without_next(progress)
            break
        if not progress.last_resume_boundary and progress.pages_seen >= max_pages:
            progress.stop_reason = "page_bound"
            progress.end_evidence = f"stopped at max_pages={max_pages} with a next control still present"
            break
        if deadline is not None and time.monotonic() >= deadline:
            progress.stop_reason = "time_budget"
            progress.end_evidence = "stopped at the population time budget before dispatching to the next page"
            break
        try:
            click_next(page, collection)
        except ServerError as exc:
            progress.stop_reason = "traversal_error"
            progress.end_evidence = exc.detail
            break
        content_fp = collection_content_fingerprint(collection)
        prefetched_page = _wait_for_page_change(extract_candidate, locate_collection, page.url, content_fp)


def _has_page_size_control(*collections: Collection | None) -> bool:
    return any(isinstance(((item.pager or {}) if item is not None else {}).get("limiter"), dict) for item in collections)


def _traversal_result(
    boundary_page: Page,
    boundary_collection: Collection,
    progress: TraversalProgress,
    collection_name: str,
    row_limit: int,
    extract: ExtractPage,
) -> tuple[Page, Collection, dict[str, Any]]:
    rows = list(progress.rows_by_key.values())
    final_collection = progress.last_collection or boundary_collection
    # Repeated rows only make a read incomplete when the caller can do something about it: a page-size control
    # that fits the population on one page. Without one (review pagers that re-show the last rows), the repeats
    # are a fact about the pager, the end evidence still decides, and a hint would only send callers hunting.
    overlap_actionable = bool(progress.overlap_rows) and _has_page_size_control(boundary_collection, final_collection)
    complete = progress.stop_reason == "no_next" and collection_state(final_collection) != "loading" and (
        progress.total is None or len(rows) >= progress.total
    ) and not overlap_actionable
    state = "loading" if progress.stop_reason == "loading" else "empty" if complete and not rows else "loaded"
    coverage = {
        "seen": len(rows),
        "total": progress.total,
        "complete": complete,
        "pages": progress.pages_seen,
        "boundary_steps": progress.boundary_steps,
        "start_boundary": pager_prev(boundary_collection) is None and progress.stop_reason != "traversal_error",
        "stop_reason": progress.stop_reason,
        "end_evidence": progress.end_evidence,
        "row_limit": row_limit,
        "state": state,
        "ui": {"left_at": _collection_page_position(final_collection), "url": (progress.last_page or boundary_page).url},
        "_last_page_fingerprint": progress.last_page_fingerprint,
        "_last_page_content_fingerprint": progress.last_page_content_fingerprint,
        "_content_fingerprints": sorted(progress.content_fingerprints_seen),
        "_next_page_ordinal": progress.page_ordinal_offset + progress.pages_seen,
        "_page_row_counts": list(progress.page_row_counts),
    }
    if overlap_actionable:
        coverage["overlap_rows"] = progress.overlap_rows
        coverage["coverage_note"] = (
            f"later pages repeated {progress.overlap_rows} row(s) already shown on an earlier page, so some rows were "
            "likely never shown; set the listing's page size (a 'Show N per page' or limit control) large enough "
            "for one page and read again"
        )
    elif progress.overlap_rows:
        coverage["overlap_rows"] = progress.overlap_rows
    merged = Collection(
        id=collection_name,
        kind=progress.kind if progress.kind in {"table", "grid", "cards", "list", "key_value"} else "table",
        label=progress.label,
        columns=progress.columns,
        rows=rows,
        coverage=coverage,
        pager=None,
        sort=str(progress.first_sort or ""),
        filter=str(progress.first_filter or ""),
    )
    base = progress.first_page or extract()
    traversed_page = replace(base, collections=[merged, *[c for c in base.collections if c.id != collection_name]])
    return traversed_page, merged, coverage


def _initial_boundary(
    extract: ExtractPage,
    collection_name: str,
    reference_collection: Collection | None,
    semantic_name: str,
    progress: TraversalProgress,
    initial_page: Page | None = None,
) -> tuple[Page, Collection, LocateCollection]:
    """Extract and settle the starting collection, then initialise first/last page bookkeeping."""
    boundary_page = initial_page if initial_page is not None else extract()
    boundary_collection = find_collection(boundary_page, collection_name)
    reference = reference_collection or boundary_collection
    locate_collection = _collection_locator(reference, collection_name, semantic_name)
    boundary_page, boundary_collection = _wait_for_population_ready(
        extract, locate_collection, boundary_page, boundary_collection
    )
    progress.first_page = boundary_page
    progress.last_page = boundary_page
    progress.last_collection = boundary_collection
    return boundary_page, boundary_collection, locate_collection


def traverse_collection(
    *,
    extract: ExtractPage,
    extract_candidate: ExtractPage,
    click_next: ClickNext,
    fingerprint_page: FingerprintPage,
    collection_name: str,
    max_pages: int,
    cursor_state: dict[str, Any] | None = None,
    row_limit: int = DEFAULT_TRAVERSE_ROW_LIMIT,
    click_prev: ClickNext | None = None,
    reference_collection: Collection | None = None,
    semantic_name: str = "",
    initial_page: Page | None = None,
    time_budget_seconds: float | None = None,
    matched_stop: Callable[[list[Row]], bool] | None = None,
) -> tuple[Page, Collection, dict[str, Any]]:
    """Traverse one immutable population from its first page and merge rows without positional identity leaks.

    The scan first settles loading states, then walks backwards to the population boundary when the UI was
    left on a later page. Position-keyed rows are stored under `(page ordinal, position, content hash)`.
    Repeat detection uses row contents, never positional key equality. Coverage distinguishes a natural end
    (`no_next`) from a control that disappeared before the advertised total (`lost_next`).
    """
    progress = TraversalProgress.initial(collection_name, cursor_state)
    deadline = time.monotonic() + float(time_budget_seconds) if time_budget_seconds is not None else None
    # Move to the population boundary before scanning. This is what prevents a second all-pages query from
    # becoming an unmarked suffix when the first scan left the pager on its last page.
    boundary_page, boundary_collection, locate_collection = _initial_boundary(
        extract, collection_name, reference_collection, semantic_name, progress, initial_page,
    )

    if not cursor_state and click_prev is None and pager_prev(boundary_collection) is not None:
        progress.stop_reason = "traversal_error"
        progress.end_evidence = "the collection is not at its first page and no previous-page dispatch is available"
        return _boundary_unavailable_result(boundary_page, boundary_collection, progress, row_limit)

    boundary_page, boundary_collection = _rewind_to_boundary(
        extract, extract_candidate, click_prev, locate_collection,
        boundary_page, boundary_collection, progress, max_pages, cursor_state,
    )
    if collection_state(boundary_collection) == "loading":
        progress.stop_reason = "loading"
        progress.end_evidence = f"the collection was still loading after {POPULATION_LOAD_TIMEOUT_SECONDS:g}s"
    elif progress.stop_reason != "traversal_error":
        _scan_population(
            extract, extract_candidate, click_next, locate_collection, fingerprint_page,
            boundary_page, boundary_collection, progress, max_pages, row_limit, cursor_state, deadline, matched_stop,
        )
        restart = progress.restart_at_boundary
        if restart is not None and click_prev is not None:
            previous = progress
            progress = TraversalProgress.initial(collection_name, None)
            progress.pager_refound = True
            try:
                restart_collection = locate_collection(restart)
            except ServerError:
                progress = previous
                _finish_without_next(progress)
                return _traversal_result(boundary_page, boundary_collection, progress, collection_name, row_limit, extract)
            progress.first_page, progress.last_page, progress.last_collection = restart, restart, restart_collection
            boundary_page, boundary_collection = _rewind_to_boundary(
                extract, extract_candidate, click_prev, locate_collection,
                restart, restart_collection, progress, max_pages, None,
            )
            if progress.stop_reason != "traversal_error":
                _scan_population(
                    extract, extract_candidate, click_next, locate_collection, fingerprint_page,
                    boundary_page, boundary_collection, progress, max_pages, row_limit, None, deadline, matched_stop,
                )
        elif restart is not None:
            _finish_without_next(progress)
    return _traversal_result(boundary_page, boundary_collection, progress, collection_name, row_limit, extract)


def population_info(collection: Collection, result: Any, traversal: dict[str, Any]) -> dict[str, Any]:
    units: dict[str, set[str]] = {}
    key_qualities = set()
    for row in collection.rows:
        key_qualities.add(row.key_quality)
        for cell in row.cells:
            if cell.unit:
                units.setdefault(cell.column, set()).add(cell.unit)
    metadata = {str(spec.get("id", "")): dict(spec) for spec in collection.columns}
    column_ids = [spec.get("id", "") for spec in collection.columns]
    if not column_ids:
        column_ids = sorted({cell.column for row in collection.rows for cell in row.cells})
    fields = [
        {
            "id": column,
            "label": metadata.get(column, {}).get("label", column),
            "type": result.column_types.get(column),
            "units": sorted(units.get(column, set())),
            **({"unnamed": True} if metadata.get(column, {}).get("unnamed") is True else {}),
        }
        for column in column_ids
    ]
    return {
        "collection": collection.id,
        "label": collection.label,
        "kind": collection.kind,
        "fields": fields,
        "row_grain": {
            "unit": "row",
            "key_qualities": sorted(key_qualities),
            "stable": bool(key_qualities) and "position" not in key_qualities,
        },
        "active_filters": {"source": collection.filter or None, "query": result.filters},
        "active_sort": collection.sort or None,
        "observed_count": len(collection.rows),
        "advertised_total": traversal.get("total", collection.coverage.get("total")),
        "coverage_complete": bool(traversal.get("complete", collection.coverage.get("complete", True))),
        "next_page": {
            "capable": pager_next(collection) is not None or traversal.get("stop_reason") in CONTINUATION_STOP_REASONS,
            "stop_reason": traversal.get("stop_reason"),
        },
    }
