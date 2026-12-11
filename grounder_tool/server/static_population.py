"""Complete static catalog-population indexing through same-origin paginated GETs."""

from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from grounder.records import Collection, Page, Row
from grounder_tool.server.errors import ServerError
from grounder_tool.server.population_cache import StaticPopulationCache, StaticPopulationEntry
from grounder_tool.server.static_fetch import MAX_FETCH_ROWS
from grounder_tool.server.traverse import collection_content_fingerprint, collection_match_score, merge_row

STATIC_CATALOG_MAX_PAGES = 250
STATIC_POPULATION_BATCH_SIZE = 36
STATIC_POPULATION_PROBE_BATCH_SIZE = 8
STATIC_POPULATION_FETCH_CONCURRENCY = 5
DEFAULT_POPULATION_TIME_BUDGET_SECONDS = 8.0
STATIC_EXTRACTOR_VERSION = "static-population-v2"


def _same_origin(url: str, base: str) -> bool:
    target, origin = urlparse(url), urlparse(base)
    return (target.scheme, target.hostname, target.port) == (origin.scheme, origin.hostname, origin.port)


def _with_query_value(url: str, key: str, value: int) -> str:
    parts = urlparse(url)
    pairs = [(name, val) for name, val in parse_qsl(parts.query, keep_blank_values=True) if name != key]
    pairs.append((key, str(value)))
    return urlunparse(parts._replace(query=urlencode(pairs)))


def _canonical_page_path(first_path: str, next_path: str) -> bool:
    first = first_path.rstrip("/")
    following = next_path.rstrip("/")
    if first == following:
        return True
    return following == f"{first}/index" or first == f"{following}/index"


def pagination_plan(first_url: str, next_url: str, total: int, page_size: int, max_pages: int = STATIC_CATALOG_MAX_PAGES) -> tuple[list[str], str]:
    """Infer a numeric page query parameter from the first-next link and expand it into page URLs."""
    if total <= 0 or page_size <= 0:
        return [], ""
    first, following = urlparse(first_url), urlparse(urljoin(first_url, next_url))
    if (first.scheme, first.netloc) != (following.scheme, following.netloc):
        return [], ""
    first_params = dict(parse_qsl(first.query, keep_blank_values=True))
    next_params = dict(parse_qsl(following.query, keep_blank_values=True))
    # Sites often canonicalise a first-page route only inside pagination hrefs (for example
    # /result/ -> /result/index/). Do not treat a different data/AJAX endpoint as pagination.
    if not _canonical_page_path(first.path, following.path):
        return [], ""
    if {
        key: value for key, value in first_params.items() if not value.isdigit()
    } != {key: value for key, value in next_params.items() if not value.isdigit()}:
        return [], ""
    candidates = []
    for key, value in next_params.items():
        try:
            next_number = int(value)
        except (TypeError, ValueError):
            continue
        try:
            first_number = int(first_params.get(key, "1"))
        except (TypeError, ValueError):
            continue
        if next_number == first_number + 1:
            candidates.append(key)
    if len(candidates) != 1:
        return [], ""
    page_count = math.ceil(total / page_size)
    bounded = min(page_count, max_pages)
    base = urlunparse(following)
    return [_with_query_value(base, candidates[0], number) for number in range(2, bounded + 1)], candidates[0]


def _match_static_collection(reference: Collection, candidates: list[Collection]) -> Collection | None:
    scored = [(collection_match_score(reference, candidate), candidate) for candidate in candidates]
    viable = [(score, collection) for score, collection in scored if score >= 4.0]
    if not viable:
        return None
    best = max(score for score, _collection in viable)
    winners = {collection.id: collection for score, collection in viable if score == best}
    return next(iter(winners.values())) if len(winners) == 1 else None


def _merge_page_rows(rows_by_key: dict[tuple[str, str], Row], collection: Collection, page_ordinal: int) -> None:
    for source in collection.rows:
        row = merge_row(source, page_ordinal)
        rows_by_key.setdefault((row.key_quality, row.key), row)


def _static_page(item: dict[str, Any]) -> Page:
    collections = [Collection.from_dict(raw) for raw in item.get("collections") or []]
    url = str(item.get("finalUrl") or item.get("url") or "")
    return Page(url, url, "web", str(item.get("title") or ""), [0, 0], [0, 0], [], collections=collections)


def _canonical_population_url(url: str, page_parameter: str) -> str:
    parts = urlparse(url)
    pairs = [pair for pair in parse_qsl(parts.query, keep_blank_values=True) if pair[0] != page_parameter]
    pairs.sort()
    return urlunparse(parts._replace(query=urlencode(pairs)))


def static_population_key(page: Page, collection: Collection, page_parameter: str) -> str:
    """Content-aware identity for the immutable population, not for incidental page revisions."""
    payload = {
        "extractor": STATIC_EXTRACTOR_VERSION,
        "url": _canonical_population_url(page.url, page_parameter),
        "collection": {
            "id": collection.id,
            "kind": collection.kind,
            "label": collection.label,
            "columns": [str(column.get("id") or "") for column in collection.columns],
        },
        "filter": collection.filter or "",
        "sort": collection.sort or "",
        "total": collection.coverage.get("total"),
        "visible_content": collection_content_fingerprint(collection),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _seed_entry(key: str, collection: Collection) -> StaticPopulationEntry:
    rows_by_key: dict[tuple[str, str], Row] = {}
    _merge_page_rows(rows_by_key, collection, 1)
    return StaticPopulationEntry(key=key, rows_by_key=rows_by_key, page_row_counts=[len(rows_by_key)], page_succeeded=[True])


def _entry_from_cursor(key: str, cursor_state: dict[str, Any]) -> StaticPopulationEntry:
    rows = [Row.from_dict(raw) for raw in cursor_state.get("rows") or []]
    resume = dict(cursor_state.get("static_index") or {})
    entry = StaticPopulationEntry.from_rows(str(resume.get("cache_key") or key), rows)
    entry.next_index = max(0, int(resume.get("next_url_index") or 0))
    entry.pages_seen = max(1, int(resume.get("pages_seen") or 1))
    entry.errors = list(resume.get("errors") or [])
    counts = [max(0, int(value)) for value in resume.get("page_row_counts") or [] if isinstance(value, (int, float))]
    if counts:
        entry.page_row_counts = counts
    elif rows:
        entry.page_row_counts = [len(rows)]
    succeeded = [bool(value) for value in resume.get("page_succeeded") or []]
    if succeeded:
        entry.page_succeeded = succeeded
    else:
        entry.page_succeeded = [True] + [True] * max(0, len(entry.page_row_counts) - 1)
    return entry


def _population_entry(
    cache: StaticPopulationCache | None,
    key: str,
    initial_collection: Collection,
    cursor_state: dict[str, Any] | None,
) -> tuple[StaticPopulationEntry, bool]:
    if cursor_state is not None:
        resume = dict(cursor_state.get("static_index") or {})
        resume_key = str(resume.get("cache_key") or key)
        if resume_key != key:
            raise ServerError("invalid_cursor", "the population changed after this static cursor was created; restart the read")
        cached = cache.get(resume_key) if cache is not None else None
        resume_attempted_pages = max(1, int(resume.get("next_url_index") or 0) + 1)
        if cached is not None and cached.next_index + 1 >= resume_attempted_pages:
            return cached, True
        entry = _entry_from_cursor(resume_key, cursor_state)
        if cache is not None:
            cache.put(entry)
        return entry, False
    cached = cache.get(key) if cache is not None else None
    if cached is not None:
        return cached, True
    entry = _seed_entry(key, initial_collection)
    if cache is not None:
        cache.put(entry)
    return entry, False


def _batch_size(remaining: int, time_left: float, pages_per_second: float | None) -> int:
    if remaining <= 0 or time_left <= 0:
        return 0
    if pages_per_second is None:
        return min(STATIC_POPULATION_PROBE_BATCH_SIZE, STATIC_POPULATION_BATCH_SIZE, remaining)
    fit = int(pages_per_second * time_left * 0.85)
    return max(0, min(STATIC_POPULATION_BATCH_SIZE, remaining, fit))


def _record_static_item(entry: StaticPopulationEntry, reference: Collection, item: dict[str, Any], ordinal: int) -> None:
    while len(entry.page_row_counts) < ordinal:
        entry.page_row_counts.append(0)
    while len(entry.page_succeeded) < ordinal:
        entry.page_succeeded.append(False)
    if not item.get("ok"):
        entry.errors.append({"url": item.get("url"), "error": item.get("error", "fetch failed"), "ordinal": ordinal})
        return
    collection = _match_static_collection(reference, _static_page(item).collections)
    if collection is None:
        entry.errors.append({"url": item.get("url"), "error": "collection not found in static page", "ordinal": ordinal})
        return
    entry.page_succeeded[ordinal - 1] = True
    before = len(entry.rows_by_key)
    _merge_page_rows(entry.rows_by_key, collection, ordinal)
    added = len(entry.rows_by_key) - before
    entry.page_row_counts[ordinal - 1] += added
    entry.pages_seen += 1
    entry.pages_fetched_last_read += 1
    if not added:
        entry.errors.append({"url": item.get("url"), "error": "page contributed no new rows", "ordinal": ordinal})


def _record_fetch_batch(
    entry: StaticPopulationEntry,
    reference: Collection,
    batch: list[str],
    fetched: list[dict[str, Any]],
    row_limit: int,
) -> bool:
    for item in fetched:
        ordinal = entry.next_index + 2
        entry.next_index += 1
        _record_static_item(entry, reference, item, ordinal)
        if len(entry.rows_by_key) >= row_limit:
            return True
    for missing in batch[len(fetched):]:
        ordinal = entry.next_index + 2
        entry.next_index += 1
        entry.errors.append({"url": missing, "error": "static fetch returned no result", "ordinal": ordinal})
    return False


def _fetch_population_rows(
    *,
    adapter: Any,
    surface: str,
    urls: list[str],
    reference: Collection,
    entry: StaticPopulationEntry,
    row_limit: int,
    deadline: float,
    page_bound_end: int | None = None,
    matched_stop: Any | None = None,
) -> str:
    rows_per_page = len(reference.rows)
    entry.pages_fetched_last_read = 0
    entry.reused_pages = entry.pages_seen
    pages_per_second: float | None = None
    end = len(urls) if page_bound_end is None else min(len(urls), max(0, page_bound_end))
    while entry.next_index < end:
        if len(entry.rows_by_key) >= row_limit:
            return "row_bound"
        time_left = deadline - time.monotonic()
        rows_needed = max(0, row_limit - len(entry.rows_by_key))
        pages_needed = math.ceil(rows_needed / max(1, rows_per_page))
        remaining = min(end - entry.next_index, pages_needed)
        size = _batch_size(remaining, time_left, pages_per_second)
        if time_left <= 0 or size <= 0:
            return "time_budget"
        batch = urls[entry.next_index:entry.next_index + size]
        batch_started = time.monotonic()
        fetched = adapter.fetch_static_collections(
            surface, batch, concurrency=min(STATIC_POPULATION_FETCH_CONCURRENCY, len(batch)), max_rows=min(MAX_FETCH_ROWS, rows_per_page + 5),
        )
        elapsed = max(0.001, time.monotonic() - batch_started)
        pages_per_second = len(batch) / elapsed
        if _record_fetch_batch(entry, reference, batch, fetched, row_limit):
            return "row_bound"
        if matched_stop is not None and matched_stop(list(entry.rows_by_key.values())):
            return "matched_row_bound"
    if entry.next_index < len(urls):
        return "page_bound"
    return "exhausted"


def _stop_reason(entry: StaticPopulationEntry, fetch_stop: str, rows: list[Row], total: int, expected_pages: int, row_limit: int) -> tuple[bool, str]:
    row_bound = fetch_stop in {"row_bound", "matched_row_bound"} or (len(rows) >= row_limit and len(rows) < total)
    fetched_all_pages = entry.pages_seen >= expected_pages and fetch_stop == "exhausted"
    complete = fetched_all_pages and not entry.errors and not row_bound and len(rows) >= total
    if complete:
        return True, "no_next"
    if row_bound:
        return False, "matched_row_bound" if fetch_stop == "matched_row_bound" else "row_bound"
    if fetch_stop == "time_budget":
        return False, "time_budget"
    if fetch_stop == "page_bound":
        return False, "page_bound"
    return False, "static_fetch_incomplete"


def _static_coverage(
    *,
    rows: list[Row],
    total: int,
    expected_pages: int,
    row_limit: int,
    parameter: str,
    initial_page: Page,
    initial_collection: Collection,
    entry: StaticPopulationEntry,
    fetch_stop: str,
    cache_reused: bool,
    time_budget_seconds: float,
) -> dict[str, Any]:
    complete, stop_reason = _stop_reason(entry, fetch_stop, rows, total, expected_pages, row_limit)
    evidence = (
        f"indexed {entry.pages_seen}/{expected_pages} paginated URLs by expanding the numeric {parameter!r} parameter; "
        f"{len(rows)} unique rows"
    )
    if stop_reason == "time_budget":
        evidence += f"; stopped at the {time_budget_seconds:g}s population time budget"
    if stop_reason == "page_bound":
        evidence += "; stopped at the requested page bound"
    if entry.errors:
        evidence += f"; {len(entry.errors)} page fetches failed or lacked the collection"
    return {
        "seen": len(rows), "total": total, "complete": complete, "pages": entry.pages_seen,
        "pages_seen": entry.pages_seen, "pages_expected": expected_pages,
        "boundary_steps": 0, "start_boundary": True, "stop_reason": stop_reason,
        "end_evidence": evidence, "row_limit": row_limit, "state": "loaded",
        "cache_reused": cache_reused, "time_budget_seconds": time_budget_seconds,
        "static_index": {
            "pages_expected": expected_pages, "page_parameter": parameter, "errors": entry.errors[:5],
            "next_url_index": entry.next_index, "pages_attempted": entry.next_index + 1,
            "pages_fetched_this_read": entry.pages_fetched_last_read,
            "error_count": len(entry.errors),
        },
        "ui": {"left_at": {"page_label": (initial_collection.pager or {}).get("page_label", "")}, "url": initial_page.url},
        "_static_resume": entry.cursor_state(),
    }


def _merged_static_collection(initial_page: Page, initial_collection: Collection, rows: list[Row], coverage: dict[str, Any]) -> tuple[Page, Collection]:
    merged = Collection(
        id=initial_collection.id,
        kind=initial_collection.kind,
        label=initial_collection.label,
        columns=initial_collection.columns,
        rows=rows,
        coverage=coverage,
        pager=None,
        sort=initial_collection.sort,
        filter=initial_collection.filter,
    )
    page = replace(initial_page, collections=[merged, *[c for c in initial_page.collections if c.id != merged.id]])
    return page, merged


def _population_plan(initial_page: Page, initial_collection: Collection) -> tuple[int, int, list[str], str] | None:
    """(total, rows_per_page, page URLs, page parameter) when the visible next link implies a same-origin pager."""
    total = initial_collection.coverage.get("total")
    rows_per_page = len(initial_collection.rows)
    if not isinstance(total, int) or not rows_per_page or math.ceil(total / rows_per_page) <= 1:
        return None
    next_ref = dict(initial_collection.pager or {}).get("next_ref")
    element = next((item for item in initial_page.elements if item.id == next_ref), None)
    if element is None or not element.href:
        return None
    next_url = urljoin(initial_page.url, element.href)
    if not _same_origin(next_url, initial_page.url):
        return None
    urls, parameter = pagination_plan(initial_page.url, next_url, total, rows_per_page)
    return (total, rows_per_page, urls, parameter) if urls else None


def _truncated_entry(entry: StaticPopulationEntry, target_pages: int | None) -> StaticPopulationEntry:
    """Present at most the requested page-attempt bound without mutating the shared cache entry."""
    attempted_pages = entry.next_index + 1
    if target_pages is None or attempted_pages <= target_pages:
        return entry
    target = max(1, target_pages)
    counts = list(entry.page_row_counts)
    succeeded = list(entry.page_succeeded)
    while len(counts) < attempted_pages:
        counts.append(0)
    while len(succeeded) < attempted_pages:
        succeeded.append(False)
    row_allowance = sum(counts[:target])
    rows = dict(list(entry.rows_by_key.items())[:row_allowance])
    view = StaticPopulationEntry(
        key=entry.key,
        rows_by_key=rows,
        errors=[item for item in entry.errors if int(item.get("ordinal") or 0) <= target],
        next_index=max(0, target - 1),
        pages_seen=sum(1 for ok in succeeded[:target] if ok),
        pages_fetched_last_read=entry.pages_fetched_last_read,
        reused_pages=entry.reused_pages,
        page_row_counts=counts[:target],
        page_succeeded=succeeded[:target],
    )
    return view


def static_catalog_population(
    *,
    adapter: Any,
    surface: str,
    initial_page: Page,
    initial_collection: Collection,
    row_limit: int,
    cache: StaticPopulationCache | None = None,
    cursor_state: dict[str, Any] | None = None,
    time_budget_seconds: float = DEFAULT_POPULATION_TIME_BUDGET_SECONDS,
    max_pages: int | None = None,
    matched_stop: Any | None = None,
) -> tuple[Page, Collection, dict[str, Any]] | None:
    """Index inferrable pagination URLs without moving the user's browser surface.

    Rows already gathered for the same visible population are reused. When the wall-clock budget ends,
    coverage remains honestly partial and `_static_resume` carries the static page position for a cursor.
    """
    plan = _population_plan(initial_page, initial_collection)
    if plan is None:
        return None
    total, rows_per_page, urls, parameter = plan
    key = static_population_key(initial_page, initial_collection, parameter)
    entry, cache_reused = _population_entry(cache, key, initial_collection, cursor_state)
    deadline = time.monotonic() + max(0.1, float(time_budget_seconds))
    expected_pages = math.ceil(total / rows_per_page)
    target_pages = None
    page_bound_end = None
    if max_pages is not None:
        if cursor_state is None:
            target_pages = max(1, int(max_pages))
        else:
            resume = dict(cursor_state.get("static_index") or {})
            resume_attempted_pages = max(1, int(resume.get("next_url_index") or 0) + 1)
            target_pages = resume_attempted_pages + max(0, int(max_pages))
        attempted_pages = entry.next_index + 1
        pages_needed = max(0, target_pages - attempted_pages)
        page_bound_end = entry.next_index + pages_needed
    if matched_stop is not None and matched_stop(list(entry.rows_by_key.values())):
        fetch_stop = "matched_row_bound"
    else:
        fetch_stop = _fetch_population_rows(
            adapter=adapter, surface=surface, urls=urls, reference=initial_collection,
            entry=entry, row_limit=row_limit, deadline=deadline, page_bound_end=page_bound_end,
            matched_stop=matched_stop,
        )
    if (
        target_pages is not None
        and fetch_stop == "exhausted"
        and entry.next_index + 1 >= target_pages
        and target_pages < expected_pages
    ):
        fetch_stop = "page_bound"
    view_entry = _truncated_entry(entry, target_pages)
    rows = list(view_entry.rows_by_key.values())[:row_limit]
    coverage = _static_coverage(
        rows=rows, total=total, expected_pages=expected_pages, row_limit=row_limit,
        parameter=parameter, initial_page=initial_page, initial_collection=initial_collection,
        entry=view_entry, fetch_stop=fetch_stop, cache_reused=cache_reused, time_budget_seconds=time_budget_seconds,
    )
    page, merged = _merged_static_collection(initial_page, initial_collection, rows, coverage)
    return page, merged, coverage
