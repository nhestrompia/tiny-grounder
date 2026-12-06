"""Complete static catalog-population indexing through same-origin paginated GETs."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from grounder.records import Collection, Page, Row
from grounder_tool.server.static_fetch import MAX_FETCH_CONCURRENCY, MAX_FETCH_ROWS, MAX_FETCH_URLS
from grounder_tool.server.traverse import collection_match_score, merge_row

STATIC_CATALOG_MAX_PAGES = 250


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


def _fetch_population_rows(
    *,
    adapter: Any,
    surface: str,
    urls: list[str],
    reference: Collection,
    rows_by_key: dict[tuple[str, str], Row],
    row_limit: int,
) -> tuple[int, list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    pages_seen = 1
    rows_per_page = len(reference.rows)
    batches = [urls[index:index + MAX_FETCH_URLS] for index in range(0, len(urls), MAX_FETCH_URLS)]
    for batch in batches:
        if len(rows_by_key) >= row_limit:
            break
        fetched = adapter.fetch_static_collections(
            surface,
            batch,
            concurrency=min(MAX_FETCH_CONCURRENCY, len(batch)),
            max_rows=min(MAX_FETCH_ROWS, rows_per_page + 5),
        )
        for ordinal, item in enumerate(fetched, pages_seen + 1):
            if not item.get("ok"):
                errors.append({"url": item.get("url"), "error": item.get("error", "fetch failed")})
                continue
            collection = _match_static_collection(reference, _static_page(item).collections)
            if collection is None:
                errors.append({"url": item.get("url"), "error": "collection not found in static page"})
                continue
            _merge_page_rows(rows_by_key, collection, ordinal)
            pages_seen += 1
    return pages_seen, errors


def _static_coverage(
    *,
    rows: list[Row],
    total: int,
    pages_seen: int,
    expected_pages: int,
    errors: list[dict[str, Any]],
    row_limit: int,
    parameter: str,
    initial_page: Page,
    initial_collection: Collection,
) -> dict[str, Any]:
    fetched_all_pages = pages_seen >= expected_pages
    row_bound = len(rows) >= row_limit and len(rows) < total
    complete = fetched_all_pages and not errors and not row_bound and len(rows) >= total
    stop_reason = "no_next" if complete else "row_bound" if row_bound else "static_fetch_incomplete"
    evidence = (
        f"indexed {pages_seen}/{expected_pages} paginated URLs by expanding the numeric {parameter!r} parameter; "
        f"{len(rows)} unique rows"
    )
    if errors:
        evidence += f"; {len(errors)} page fetches failed or lacked the collection"
    return {
        "seen": len(rows), "total": total, "complete": complete, "pages": pages_seen,
        "boundary_steps": 0, "start_boundary": True, "stop_reason": stop_reason,
        "end_evidence": evidence, "row_limit": row_limit, "state": "loaded",
        "static_index": {"pages_expected": expected_pages, "page_parameter": parameter, "errors": errors[:5]},
        "ui": {"left_at": {"page_label": (initial_collection.pager or {}).get("page_label", "")}, "url": initial_page.url},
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


def static_catalog_population(
    *,
    adapter: Any,
    surface: str,
    initial_page: Page,
    initial_collection: Collection,
    row_limit: int,
) -> tuple[Page, Collection, dict[str, Any]] | None:
    """Index all inferrable pagination URLs without moving the user's browser surface.

    This is generic server-side pagination expansion: the only site contract used is the already-visible
    next-page URL containing a numeric page query parameter. Coverage remains honestly partial whenever a
    URL cannot be fetched or the bound is reached.
    """
    plan = _population_plan(initial_page, initial_collection)
    if plan is None:
        return None
    total, rows_per_page, urls, parameter = plan
    rows_by_key: dict[tuple[str, str], Row] = {}
    _merge_page_rows(rows_by_key, initial_collection, 1)
    pages_seen, errors = _fetch_population_rows(
        adapter=adapter,
        surface=surface,
        urls=urls,
        reference=initial_collection,
        rows_by_key=rows_by_key,
        row_limit=row_limit,
    )
    expected_pages = math.ceil(total / rows_per_page)
    rows = list(rows_by_key.values())[:row_limit]
    coverage = _static_coverage(
        rows=rows,
        total=total,
        pages_seen=pages_seen,
        expected_pages=expected_pages,
        errors=errors,
        row_limit=row_limit,
        parameter=parameter,
        initial_page=initial_page,
        initial_collection=initial_collection,
    )
    page, merged = _merged_static_collection(initial_page, initial_collection, rows, coverage)
    return page, merged, coverage
