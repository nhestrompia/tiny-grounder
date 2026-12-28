"""Complete static catalog-population indexing through same-origin paginated GETs."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from grounder.records import Collection, Element, Page, Row
from grounder_tool.server.errors import ServerError
from grounder_tool.server.population_cache import StaticPopulationCache, StaticPopulationEntry
from grounder_tool.server.static_fetch import MAX_FETCH_CONCURRENCY, MAX_FETCH_ROWS
from grounder_tool.server.traverse import collection_content_fingerprint, collection_match_score, merge_row

STATIC_CATALOG_MAX_PAGES = 250
STATIC_POPULATION_BATCH_SIZE = 36
STATIC_POPULATION_PROBE_BATCH_SIZE = 8
MAX_PAGE_SIZE = 500
DEFAULT_POPULATION_TIME_BUDGET_SECONDS = 8.0
STATIC_EXTRACTOR_VERSION = "static-population-v2"
STATIC_POPULATION_MAX_STALLED_READS = 3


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
    entry.pending_pages = {int(ordinal): item for ordinal, item in (resume.get("pending_pages") or {}).items()}
    entry.stalled_reads = max(0, int(resume.get("stalled_reads") or 0))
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
    end: int,
) -> str | None:
    start_index = entry.next_index
    for offset, item in enumerate(fetched[:len(batch)]):
        if not item.get("deadline_exceeded") and not item.get("timeout"):
            entry.pending_pages[start_index + offset + 2] = item
    if _consume_pending(entry, reference, row_limit, end):
        return "row_bound"
    return "time_budget" if entry.next_index < start_index + len(batch) else None


def _consume_pending(entry: StaticPopulationEntry, reference: Collection, row_limit: int, end: int) -> bool:
    """Merge a contiguous prefix in order, retaining completed pages beyond a gap or limit."""
    while entry.next_index < end and entry.next_index + 2 in entry.pending_pages:
        ordinal = entry.next_index + 2
        item = entry.pending_pages.pop(ordinal)
        entry.next_index += 1
        _record_static_item(entry, reference, item, ordinal)
        if len(entry.rows_by_key) >= row_limit:
            return True
    return False


def _fetch_static_batch(adapter: Any, surface: str, urls: list[str], *, deadline: float, **kwargs: Any) -> list[dict[str, Any]]:
    """Keep probes and subsequent page requests on the same monotonic deadline."""
    if time.monotonic() >= deadline:
        return []
    return adapter.fetch_static_collections(surface, urls, deadline=deadline, **kwargs)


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
    effective_page_size: int | None = None,
) -> str:
    rows_per_page = max(1, int(effective_page_size or len(reference.rows) or 1))
    entry.pages_fetched_last_read = 0
    entry.reused_pages = entry.pages_seen
    pages_per_second: float | None = None
    end = len(urls) if page_bound_end is None else min(len(urls), max(0, page_bound_end))
    if entry.stalled_reads >= STATIC_POPULATION_MAX_STALLED_READS:
        return "static_fetch_incomplete"
    read_start_index = entry.next_index
    while entry.next_index < end:
        if len(entry.rows_by_key) >= row_limit:
            return "row_bound"
        if entry.next_index + 2 in entry.pending_pages:
            entry.stalled_reads = 0
            if _consume_pending(entry, reference, row_limit, end):
                return "row_bound"
            if matched_stop is not None and matched_stop(list(entry.rows_by_key.values())):
                return "matched_row_bound"
            if entry.next_index >= end:
                break
        time_left = deadline - time.monotonic()
        rows_needed = max(0, row_limit - len(entry.rows_by_key))
        pages_needed = math.ceil(rows_needed / max(1, rows_per_page))
        remaining = min(end - entry.next_index, pages_needed)
        size = _batch_size(remaining, time_left, pages_per_second)
        if time_left <= 0 or size <= 0:
            return "time_budget"
        for offset in range(1, size):
            if entry.next_index + offset + 2 in entry.pending_pages:
                size = offset
                break
        batch = urls[entry.next_index:entry.next_index + size]
        batch_started = time.monotonic()
        fetched = _fetch_static_batch(
            adapter, surface, batch, deadline=deadline,
            concurrency=min(MAX_FETCH_CONCURRENCY, len(batch)), max_rows=min(MAX_FETCH_ROWS, rows_per_page + 5),
        )
        elapsed = max(0.001, time.monotonic() - batch_started)
        pages_per_second = len(fetched) / elapsed
        batch_stop = _record_fetch_batch(entry, reference, batch, fetched, row_limit, end)
        if batch_stop is not None:
            entry.stalled_reads = entry.stalled_reads + 1 if entry.next_index == read_start_index else 0
            if entry.stalled_reads >= STATIC_POPULATION_MAX_STALLED_READS:
                return "static_fetch_incomplete"
            return batch_stop
        entry.stalled_reads = 0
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
    if entry.stalled_reads >= STATIC_POPULATION_MAX_STALLED_READS:
        evidence += f"; stopped after {entry.stalled_reads} reads without advancing past page {entry.next_index + 2}"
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
            "pending_pages": len(entry.pending_pages),
            "stalled_reads": entry.stalled_reads,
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


def _positive_int(value: Any) -> int | None:
    text = str(value or "").strip().replace(",", "")
    return int(text) if text.isdigit() else None


def _url_like(value: str) -> bool:
    return value.startswith(("/", "?", "http://", "https://"))


def _size_parameter_from_urls(current_size: int, *urls: str) -> str:
    for url in urls:
        for key, value in parse_qsl(urlparse(url).query, keep_blank_values=True):
            if _positive_int(value) == current_size and re_search_size_parameter(key):
                return key
    return ""


def re_search_size_parameter(key: str) -> bool:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key or "")).casefold()
    parts = [part for part in re.split(r"[^a-z0-9]+", text) if part]
    compact = "".join(parts)
    return any(part in {"limit", "size", "count"} for part in parts) or "perpage" in compact


def _query_ints(url: str) -> dict[str, int]:
    return {
        key: number
        for key, value in parse_qsl(urlparse(url).query, keep_blank_values=True)
        if (number := _positive_int(value)) is not None
    }


def larger_page_size_target(initial_page: Page, collection: Collection, next_url: str) -> tuple[str, int, str] | None:
    """Choose the largest URL-derivable page-size offer, without using or changing live controls."""
    pager = collection.pager or {}
    limiter = pager.get("limiter") if isinstance(pager.get("limiter"), dict) else {}
    options = limiter.get("options") if isinstance(limiter.get("options"), list) else []
    current = _positive_int(limiter.get("page_size")) or _positive_int(limiter.get("value")) or len(collection.rows)
    if not current:
        return None
    offers: dict[int, dict[str, str]] = {}
    for raw in options:
        if not isinstance(raw, dict) or raw.get("disabled"):
            continue
        size = _positive_int(raw.get("label")) or _positive_int(raw.get("value"))
        if size is None or size <= current or size > MAX_PAGE_SIZE:
            continue
        value = str(raw.get("value") or "")
        href = str(raw.get("href") or "")
        if not href and _url_like(value):
            href = value
        offers[size] = {"href": href, "value": value}
    if not offers:
        return None
    size = max(offers)
    offer = offers[size]
    parameter = ""
    first_url = ""
    if offer["href"]:
        first_url = urljoin(initial_page.url, offer["href"])
        if not _same_origin(first_url, initial_page.url):
            return None
        for key, number in _query_ints(first_url).items():
            if number == size and re_search_size_parameter(key):
                parameter = key
                break
    if not parameter:
        parameter = _size_parameter_from_urls(current, initial_page.url, next_url)
    if not parameter:
        parameter = str(limiter.get("name") or "")
    if not parameter:
        return None
    if not first_url:
        first_url = _with_query_value(initial_page.url, parameter, size)
    elif parameter and _query_ints(first_url).get(parameter) != size:
        first_url = _with_query_value(first_url, parameter, size)
    return first_url, size, parameter


def _matching_static_collection(reference: Collection, item: dict[str, Any]) -> Collection | None:
    collections = [Collection.from_dict(raw) for raw in item.get("collections") or []]
    return _match_static_collection(reference, collections)


def _large_static_first_page(
    adapter: Any,
    surface: str,
    initial_page: Page,
    initial_collection: Collection,
    next_url: str,
    total: int,
    deadline: float,
) -> tuple[Page, Collection, str, str, int, str] | None:
    """Fetch and verify a larger first page; invalid results fall back to the original pagination."""
    target = larger_page_size_target(initial_page, initial_collection, next_url)
    if target is None:
        return None
    first_url, size, parameter = target
    try:
        fetched = _fetch_static_batch(
            adapter, surface,
            [first_url],
            deadline=deadline,
            concurrency=1,
            max_rows=min(MAX_FETCH_ROWS, size + 5),
        )
    except Exception:
        return None
    item = (fetched or [{}])[0]
    if not item.get("ok"):
        return None
    collection = _matching_static_collection(initial_collection, item)
    if collection is None:
        return None
    pagination = item.get("pagination") if isinstance(item.get("pagination"), dict) else {}
    observed_total = pagination.get("total") if isinstance(pagination.get("total"), int) else collection.coverage.get("total")
    expected_rows = min(size, total)
    if len(collection.rows) != expected_rows or observed_total != total:
        return None
    final_url = str(item.get("finalUrl") or item.get("url") or first_url)
    large_next = str(pagination.get("next_url") or next_url)
    if large_next and parameter and _query_ints(large_next).get(parameter) != size:
        large_next = _with_query_value(large_next, parameter, size)
    elements = [Element(1, "link", "Next", "pager", href=large_next, node_id="static-next")] if large_next else []
    pager = dict(initial_collection.pager or {})
    if large_next:
        pager["next_ref"] = 1
    else:
        pager.pop("next_ref", None)
    collection = replace(collection, pager=pager or None)
    page = Page(
        initial_page.page_id,
        final_url,
        initial_page.site,
        str(item.get("title") or initial_page.title),
        initial_page.viewport,
        initial_page.doc_size,
        elements,
        collections=[collection],
    )
    return page, collection, final_url, large_next, size, parameter


def _expanded_page_urls(first_url: str, next_url: str, total: int, page_size: int) -> tuple[list[str], str, bool]:
    if total <= 0 or page_size <= 0:
        return [], "", False
    if math.ceil(total / page_size) <= 1:
        return [], "", True
    urls, parameter = pagination_plan(first_url, next_url, total, page_size)
    return urls, parameter, bool(urls)


def _population_plan_parts(initial_page: Page, initial_collection: Collection) -> tuple[int, int, str, str] | None:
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
    return total, rows_per_page, initial_page.url, next_url


def population_base_key(initial_page: Page, initial_collection: Collection) -> str | None:
    """Population identity for the currently visible page, before any page-size probing."""
    parts = _population_plan_parts(initial_page, initial_collection)
    if parts is None:
        return None
    total, rows_per_page, first_url, next_url = parts
    _urls, parameter, valid = _expanded_page_urls(first_url, next_url, total, rows_per_page)
    return static_population_key(initial_page, initial_collection, parameter) if valid else None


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
        pending_pages=dict(entry.pending_pages),
        stalled_reads=entry.stalled_reads,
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
    deadline = time.monotonic() + max(0.0, float(time_budget_seconds))
    parts = _population_plan_parts(initial_page, initial_collection)
    if parts is None:
        return None
    total, original_page_size, original_first_url, original_next_url = parts
    original_urls, original_parameter, original_valid = _expanded_page_urls(
        original_first_url, original_next_url, total, original_page_size,
    )
    if not original_valid:
        return None
    base_key = static_population_key(initial_page, initial_collection, original_parameter)

    rows_per_page = original_page_size
    first_url, next_url = original_first_url, original_next_url
    urls, parameter = original_urls, original_parameter
    effective_page, effective_collection = initial_page, initial_collection
    resume = dict(cursor_state.get("static_index") or {}) if cursor_state is not None else {}
    resume_base = str(resume.get("origin_base_key") or resume.get("base_key") or "")
    if resume_base and resume_base != base_key:
        raise ServerError("invalid_cursor", "the population changed after this static cursor was created; restart the read")
    resumed_with_effective_plan = bool(
        resume_base
        and resume.get("cache_key")
        and isinstance(resume.get("page_size"), int)
        and resume.get("first_url")
    )
    if resumed_with_effective_plan:
        rows_per_page = max(1, int(resume.get("page_size") or original_page_size))
        first_url = str(resume.get("first_url") or first_url)
        next_url = str(resume.get("next_url") or next_url)
        urls, parameter, valid = _expanded_page_urls(first_url, next_url, total, rows_per_page)
        if not valid:
            raise ServerError("invalid_cursor", "the static pagination plan changed after this cursor was created; restart the read")
        key = str(resume.get("cache_key"))
    else:
        key = ""
        cached_plan = cache.get_plan(base_key) if cache is not None and cursor_state is None else None
        if cached_plan:
            candidate_key = str(cached_plan.get("cache_key") or "")
            candidate_size = cached_plan.get("page_size")
            if candidate_key and isinstance(candidate_size, int) and cache is not None and cache.get(candidate_key) is not None:
                candidate_first = str(cached_plan.get("first_url") or first_url)
                candidate_next = str(cached_plan.get("next_url") or next_url)
                candidate_urls, candidate_parameter, candidate_valid = _expanded_page_urls(
                    candidate_first, candidate_next, total, max(1, candidate_size),
                )
                if candidate_valid:
                    rows_per_page = max(1, candidate_size)
                    first_url, next_url = candidate_first, candidate_next
                    urls, parameter = candidate_urls, candidate_parameter
                    key = candidate_key
        if not key:
            probed = _large_static_first_page(adapter, surface, initial_page, initial_collection, original_next_url, total, deadline)
            if probed is not None:
                probe_page, probe_collection, probe_first, probe_next, probe_size, probe_parameter = probed
                probe_urls, probe_plan_parameter, probe_valid = _expanded_page_urls(probe_first, probe_next, total, probe_size)
                if probe_valid:
                    effective_page, effective_collection = probe_page, probe_collection
                    first_url, next_url = probe_first, probe_next
                    rows_per_page = probe_size
                    urls, parameter = probe_urls, probe_plan_parameter or probe_parameter
            key = static_population_key(effective_page, effective_collection, parameter)
        if cache is not None and cursor_state is None:
            cache.put_plan(base_key, {
                "cache_key": key,
                "page_size": rows_per_page,
                "first_url": first_url,
                "next_url": next_url,
                "page_parameter": parameter,
            })
    entry, cache_reused = _population_entry(cache, key, effective_collection, cursor_state)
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
        # A continuation stops after repeated stalls. A new traversal can retry
        # the missing page without throwing away the ordered prefix or later pages.
        if (cursor_state is None and entry.stalled_reads >= STATIC_POPULATION_MAX_STALLED_READS
                and len(entry.rows_by_key) < row_limit
                and (page_bound_end is None or entry.next_index < page_bound_end)):
            entry.stalled_reads = 0
        fetch_stop = _fetch_population_rows(
            adapter=adapter, surface=surface, urls=urls, reference=effective_collection,
            entry=entry, row_limit=row_limit, deadline=deadline, page_bound_end=page_bound_end,
            matched_stop=matched_stop, effective_page_size=rows_per_page,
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
        parameter=parameter, initial_page=initial_page, initial_collection=effective_collection,
        entry=view_entry, fetch_stop=fetch_stop, cache_reused=cache_reused, time_budget_seconds=time_budget_seconds,
    )
    coverage["page_size"] = rows_per_page
    coverage["static_index"]["page_size"] = rows_per_page
    coverage["_static_resume"].update({
        "base_key": base_key,
        "page_size": rows_per_page,
        "first_url": first_url,
        "next_url": next_url,
        "page_parameter": parameter,
    })
    page, merged = _merged_static_collection(initial_page, initial_collection, rows, coverage)
    return page, merged, coverage
