"""Same-origin static table fetching for sandboxed code mode."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any
from urllib.parse import urljoin, urlparse

from grounder.records import Collection, Page
from grounder_tool.query import QueryError, run_query, validate_query_plan
from grounder_tool.server.errors import ServerError
from grounder_tool.server.inputs import normalize_read_rows_plan
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.semantic import semantic_collection_names

MAX_FETCH_URLS = 50
MAX_FETCH_CONCURRENCY = 12
MAX_FETCH_BYTES = 1_000_000
MAX_FETCH_ROWS = 500
FETCH_OPTION_KEYS = {
    "surface", "columns", "where", "group_by", "measures", "sort", "limit", "scope", "concurrency",
}


def _surface_url(core: Any, state: SurfaceState) -> str:
    if state.page is not None and state.page.url:
        return state.page.url
    for item in core._sync_surfaces():
        if item.get("id") == state.id:
            return str(item.get("url") or "")
    return ""


def _same_origin_url(value: Any, base: str, allowed_schemes: set[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ServerError("invalid_argument", "fetchRows urls must be non-empty strings")
    resolved = urljoin(base, value.strip())
    target, origin = urlparse(resolved), urlparse(base)
    if target.scheme not in allowed_schemes:
        raise ServerError("navigation_refused", f"fetchRows only permits configured read schemes: {sorted(allowed_schemes)}")
    if (target.scheme, target.hostname, target.port) != (origin.scheme, origin.hostname, origin.port):
        raise ServerError(
            "navigation_refused",
            f"fetchRows is same-origin only; {resolved!r} is outside {origin.scheme}://{origin.netloc}",
            {"valid_options": {"origin": f"{origin.scheme}://{origin.netloc}", "methods": ["GET"]}},
        )
    return resolved


def _urls(target: Any, base: str, allowed_schemes: set[str]) -> tuple[list[str], bool]:
    many = isinstance(target, list)
    raw = target if many else [target]
    if not raw or len(raw) > MAX_FETCH_URLS or not all(isinstance(item, str) for item in raw):
        raise ServerError("invalid_argument", f"fetchRows accepts one URL or a list of at most {MAX_FETCH_URLS} URL strings")
    return [_same_origin_url(item, base, allowed_schemes) for item in raw], many


def _validate_options(options: Any) -> dict[str, Any]:
    if options is None:
        return {}
    if not isinstance(options, dict):
        raise ServerError("invalid_argument", "fetchRows options must be an object")
    unknown = sorted(set(options) - FETCH_OPTION_KEYS)
    if unknown:
        raise ServerError("invalid_argument", f"unexpected fetchRows option {unknown[0]!r}", {"valid_options": sorted(FETCH_OPTION_KEYS)})
    return dict(options)


def _static_page(item: dict[str, Any]) -> tuple[Page, dict[str, str]]:
    collections = [Collection.from_dict(raw) for raw in item.get("collections") or []]
    links = {
        str(key): str(value)
        for raw in item.get("collections") or []
        for key, value in (raw.get("links") or {}).items()
    }
    url = str(item.get("finalUrl") or item.get("url") or "")
    page = Page(
        page_id=url,
        url=url,
        site=urlparse(url).hostname or "web",
        title=str(item.get("title") or ""),
        viewport=[0, 0],
        doc_size=[0, 0],
        elements=[],
        collections=collections,
    )
    return page, links


def _query_static_page(page: Page, collection: str, options: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    collection_id, normalized = normalize_read_rows_plan(
        page,
        collection=collection,
        columns=options.get("columns"),
        where=options.get("where"),
        group_by=options.get("group_by"),
        measures=options.get("measures"),
        sort=options.get("sort"),
        limit=options.get("limit"),
        scope=options.get("scope") or "visible",
    )
    target = next(item for item in page.collections if item.id == collection_id)
    validate_query_plan(
        target,
        list(normalized["columns"] or []),
        list(normalized["where"] or []),
        list(normalized["group_by"] or []),
        list(normalized["measures"] or []),
        list(normalized["sort"] or []),
        normalized["limit"],
    )
    result = run_query(
        page,
        collection_id,
        list(normalized["columns"] or []),
        list(normalized["where"] or []),
        list(normalized["group_by"] or []),
        list(normalized["measures"] or []),
        list(normalized["sort"] or []),
        normalized["limit"],
    )
    return asdict(result), normalized


def _key_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)]


def _linked_rows(row_keys: list[Any], links: dict[str, str]) -> dict[str, str]:
    wanted = {key for item in row_keys for key in _key_list(item)}
    return {key: links[key] for key in sorted(wanted) if key in links}


def _fetched_collection_data(item: dict[str, Any], collection: str, options: dict[str, Any]) -> dict[str, Any]:
    if not item.get("ok"):
        return {"url": item.get("url"), "error": {"code": "fetch_error", "detail": item.get("error", "fetch failed")}}
    page, links = _static_page(item)
    try:
        data, normalized = _query_static_page(page, collection, options)
    except (ServerError, QueryError) as exc:
        code = getattr(exc, "code", "invalid_query")
        detail = getattr(exc, "detail", str(exc))
        recovery = getattr(exc, "recovery", None)
        return {"url": item.get("url"), "error": {"code": code, "detail": detail, **({"recovery": recovery} if recovery else {})}}
    names = semantic_collection_names(page)
    data.update({
        "url": item.get("finalUrl") or item.get("url"),
        "requested_url": item.get("url"),
        "status": item.get("status"),
        "collection_name": names.get(data.get("collection"), data.get("collection")),
        "links": _linked_rows(data.get("row_keys") or [], links),
        "fetch": {"bytes": item.get("bytes"), "static": True},
    })
    if normalized.get("interpreted_as"):
        data["interpreted_as"] = normalized["interpreted_as"]
    return data


def fetch_rows(core: Any, target: Any, collection: Any, options: Any = None) -> dict[str, Any]:
    """Fetch static same-origin HTML without changing browser state and query one collection per document."""
    opts = _validate_options(options)
    state = core._resolve_surface(opts.get("surface"))
    adapter = core._adapter(state)
    if getattr(adapter, "name", "") != "web" or not hasattr(adapter, "fetch_static_collections"):
        raise ServerError("unsupported", "fetchRows is available only on web surfaces")
    base = _surface_url(core, state)
    if not base:
        raise ServerError("unknown_surface", "fetchRows needs an open web surface to establish the same-origin read scope")
    urls, many = _urls(target, base, core.allowed_schemes)
    if not isinstance(collection, str) or not collection.strip():
        raise ServerError("invalid_argument", "fetchRows collection must be a visible collection title or handle")
    concurrency = opts.get("concurrency", MAX_FETCH_CONCURRENCY)
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or not 1 <= concurrency <= MAX_FETCH_CONCURRENCY:
        raise ServerError("invalid_argument", f"concurrency must be an integer between 1 and {MAX_FETCH_CONCURRENCY}")
    fetched = adapter.fetch_static_collections(
        state.id,
        urls,
        concurrency=concurrency,
        max_bytes=MAX_FETCH_BYTES,
        max_rows=MAX_FETCH_ROWS,
    )
    results = [_fetched_collection_data(item, collection, opts) for item in fetched]
    payload: Any = results if many else results[0]
    return core._envelope(state.id, state.revision, "fetch_rows", payload)
