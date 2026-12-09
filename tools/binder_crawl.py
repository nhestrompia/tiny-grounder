"""Bounded scripted crawl planner and extractor for binder row collections.

Every collection row is obtained through ``GrounderCore.read_rows`` on the local WebArena pages. URL
discovery is passive HTML parsing; no benchmark test data or agent CLI is used.
"""

from __future__ import annotations

import atexit
import base64
import hashlib
import json
import multiprocessing as mp
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable

from tools.binder_dataset import REPO, reconstruct_rows, stable_id
from tools.binder_url_fence import canonical_url, fence_url_reason, filter_fenced_rows, load_fence, norm_query
from tools.webarena import SITES

SHOP = "http://localhost:7770"
ADMIN = "http://localhost:7780/admin"
MAX_ROWS_PER_COLLECTION = 200
GENERIC_QUERY_WORDS = {
    "accessories", "care", "products", "equipment", "supplies", "clothing", "men", "women", "tools",
    "sets", "kits", "parts", "personal", "home", "other",
}


def fetch_text(url: str, cookie: str = "", timeout: float = 8.0, attempts: int = 2) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "binder-crawl/1.0", **({"Cookie": cookie} if cookie else {})})
    for attempt in range(max(1, attempts)):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read().decode("utf-8", "ignore")
        except (OSError, urllib.error.URLError):
            if attempt + 1 >= max(1, attempts):
                raise
            time.sleep(0.2 * (attempt + 1))
    raise AssertionError("unreachable")


def html_links(html: str, base: str) -> list[str]:
    raw = re.findall(r"href=[\"']([^\"']+\.html)[\"']", html, flags=re.IGNORECASE)
    return list(dict.fromkeys(urllib.parse.urljoin(base, item) for item in raw))


def slug_path(url: str) -> str:
    return urllib.parse.urlsplit(url).path.strip("/").removesuffix(".html")


def looks_product_url(url: str) -> bool:
    slug = slug_path(url)
    return "/" not in slug and (len(slug) > 34 or slug.count("-") >= 6)


def shop_category_urls() -> list[str]:
    links = html_links(fetch_text(f"{SHOP}/"), f"{SHOP}/")
    return [url for url in links if not looks_product_url(url)]


def add_query(url: str, **params: str) -> str:
    parts = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
    query.update(params)
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def query_variants(slug: str) -> list[str]:
    words = [word for word in slug.replace("-", " ").split() if word not in GENERIC_QUERY_WORDS]
    forms = [" ".join(words)]
    if len(words) > 1:
        forms.extend([" ".join(words[:2]), " ".join(words[-2:]), words[0], words[-1]])
    return list(dict.fromkeys(form for form in forms if len(form) >= 3))


def search_queries(categories: list[str], fence: dict[str, Any], limit: int) -> list[str]:
    blocked = set(fence["search_queries"])
    queries = []
    leaves = sorted({slug_path(url).split("/")[-1] for url in categories if "/" in slug_path(url)})
    for slug in leaves:
        for query in query_variants(slug):
            if norm_query(query) not in blocked and query not in queries:
                queries.append(query)
    return queries[:limit]


def cookie_header(state_path: Path) -> str:
    try:
        cookies = json.loads(state_path.read_text(encoding="utf-8")).get("cookies") or []
    except (OSError, json.JSONDecodeError):
        return ""
    return "; ".join(f"{item['name']}={item['value']}" for item in cookies if item.get("name"))


def safe_fetch(url: str) -> str:
    try:
        return fetch_text(url)
    except OSError:
        return ""


def rating_product_entries(html: str, base: str) -> list[tuple[str, str]]:
    found = []
    for match in re.finditer(r"rating-summary", html, flags=re.IGNORECASE):
        prefix = html[max(0, match.start() - 2600):match.start()]
        suffix = html[match.start():match.start() + 500]
        links = re.findall(r"href=[\"']([^\"']+\.html)[\"'][^>]*class=[\"'][^\"']*product-item-link", prefix)
        links += re.findall(r"class=[\"'][^\"']*product-item-link[^\"']*[\"'][^>]*href=[\"']([^\"']+\.html)[\"']", prefix)
        product = re.search(r"rating-result_(\d+)", suffix)
        if links and product:
            item = (urllib.parse.urljoin(base, links[-1]), product.group(1))
            if item not in found:
                found.append(item)
    return found


def rating_product_links(html: str, base: str) -> list[str]:
    return [url for url, _product_id in rating_product_entries(html, base)]


def review_product_id(html: str) -> str | None:
    match = re.search(r"listAjax(?:\\u002F|/)id(?:\\u002F|/)(\d+)", html)
    return match.group(1) if match else None


def product_review_endpoints(categories: list[str], limit: int, fence: dict[str, Any]) -> list[str]:
    blocked = set(fence["search_queries"])
    terms = ["the", "pack", "organic", "gluten free", "shampoo", "coffee", "vitamin", "dog", "toy", "lamp",
             "wireless", "kitchen", "cream", "candy", "snack", "cleaning", "baby", "supplement", "tea", "chocolate"]
    searches = [f"{SHOP}/catalogsearch/result/?q={urllib.parse.quote_plus(term)}" for term in terms
                if norm_query(term) not in blocked]
    seeds = [f"{SHOP}/", *searches]
    with ThreadPoolExecutor(max_workers=6) as pool:
        pages = list(pool.map(safe_fetch, seeds))
    endpoints = []
    for base, html in zip(seeds, pages):
        for _product_url, product_id in rating_product_entries(html, base):
            url = f"{SHOP}/review/product/listAjax/id/{product_id}/"
            if url not in endpoints:
                endpoints.append(url)
    return endpoints[:limit]



def product_entries_from_listing(html: str, base: str) -> list[tuple[str, str | None]]:
    entries = []
    for item in re.split(r"<li\s+class=[\"'][^\"']*product-item", html)[1:]:
        link = re.search(r"href=[\"']([^\"']+\.html)[\"']", item)
        if not link:
            continue
        product = re.search(r"product-item-info_(\d+)", item) or re.search(r"product-image-container-(\d+)", item)
        entry = (urllib.parse.urljoin(base, link.group(1)), product.group(1) if product else None)
        if entry not in entries:
            entries.append(entry)
    return entries


def product_urls(categories: list[str], limit: int, fence: dict[str, Any]) -> list[str]:
    leaves = [url for url in categories if "/" in slug_path(url)]
    chosen = leaves[:: max(1, len(leaves) // 28)][:28]
    with ThreadPoolExecutor(max_workers=7) as pool:
        pages = list(pool.map(safe_fetch, chosen))
    found = []
    blocked = {str(item) for item in fence["product_ids"]}
    for base, html in zip(chosen, pages):
        for url, product_id in product_entries_from_listing(html, base):
            if looks_product_url(url) and product_id and product_id not in blocked and url not in found:
                found.append(url)
    return found[:limit]


def order_detail_urls(limit: int, fence: dict[str, Any] | None = None) -> list[str]:
    state = REPO / str(SITES["shopping"]["state"])
    cookie = cookie_header(state)

    def fetch_page(page: int) -> str:
        try:
            return fetch_text(f"{SHOP}/sales/order/history/?p={page}", cookie=cookie)
        except OSError:
            return ""

    with ThreadPoolExecutor(max_workers=4) as pool:
        pages = list(pool.map(fetch_page, range(1, 9)))
    urls = []
    for html in pages:
        for order_id in dict.fromkeys(re.findall(r"/sales/order/view/order_id/(\d+)/", html)):
            url = f"{SHOP}/sales/order/view/order_id/{order_id}/"
            if fence is not None and fence_url_reason(url, fence):
                continue
            if url not in urls:
                urls.append(url)
    return urls[:limit]


def target(url: str, site: str, area: str, *, view: dict[str, Any] | None = None,
           scope: str = "traverse", collections: int = 1) -> dict[str, Any]:
    return {"url": url, "site": site, "area": area, "view": view, "scope": scope,
            "max_collections": collections, "key": stable_id("target", url, area, view or {})}


def shop_targets(categories: list[str], fence: dict[str, Any]) -> list[dict[str, Any]]:
    out = [target(url, "shopping", "shop_category", scope=("traverse" if index % 40 == 0 else "visible"))
           for index, url in enumerate(categories)]
    leaves = [url for url in categories if "/" in slug_path(url)]
    sampled = leaves[:: max(1, len(leaves) // 12)][:12]
    for url in sampled:
        out.append(target(add_query(url, product_list_order="price", product_list_dir="asc"), "shopping", "shop_category_sort", scope="visible"))
        out.append(target(add_query(url, product_list_order="price", product_list_dir="desc"), "shopping", "shop_category_sort", scope="visible"))
    for index, url in enumerate(sampled):
        band = ("10-20", "20-50", "50-100", "100-*")[index % 4]
        out.append(target(add_query(url, price=band), "shopping", "shop_category_filter", scope="visible"))
    for query in search_queries(categories, fence, 320):
        quoted = urllib.parse.quote_plus(query)
        out.append(target(f"{SHOP}/catalogsearch/result/?q={quoted}", "shopping", "shop_search",
                           scope=("traverse" if len(out) % 20 == 0 else "visible")))
    return out


def admin_filter(field: str, name: str, value: Any, *, input_control: bool = False) -> dict[str, Any]:
    return {"field": field, "name": name, "value": value, "input": input_control}


def admin_variants() -> dict[str, tuple[str, list[list[dict[str, Any]]]]]:
    return {
        "orders": (f"{ADMIN}/sales/order/", [
            [admin_filter("Status", "status", value)] for value in ("pending", "processing", "complete", "closed")
        ] + [[admin_filter("Purchase Date", "created_at[from]", "4/1/2023", input_control=True),
              admin_filter("Purchase Date", "created_at[to]", "6/30/2023", input_control=True)]]),
        "customers": (f"{ADMIN}/customer/index/", [
            [admin_filter("Group", "group_id", value)] for value in ("1", "2", "3")
        ]),
        "products": (f"{ADMIN}/catalog/product/", [
            [admin_filter("Type", "type_id", value)] for value in ("simple", "configurable", "bundle")
        ] + [[admin_filter("Updated", "updated_at[from]", "1/1/2023", input_control=True),
              admin_filter("Updated", "updated_at[to]", "12/31/2023", input_control=True)]]),
        "reviews": (f"{ADMIN}/review/product/", [
            [admin_filter("Status", "status", value)] for value in ("1", "2", "3")
        ] + [[admin_filter("Created", "created_at[from]", "1/1/2023", input_control=True),
              admin_filter("Created", "created_at[to]", "12/31/2023", input_control=True)]]),
    }


def report_filter_url(path: str, params: dict[str, str]) -> str:
    query = urllib.parse.urlencode(params)
    encoded = base64.b64encode(query.encode("ascii")).decode("ascii")
    return f"{ADMIN}/reports/report_{path}/filter/{urllib.parse.quote(encoded, safe='')}/"


def admin_targets() -> list[dict[str, Any]]:
    out = []
    for area, (url, variants) in admin_variants().items():
        out.append(target(url, "shopping_admin", f"admin_{area}"))
        for filters in variants:
            out.append(target(url, "shopping_admin", f"admin_{area}_filter", view={"filters": filters}, scope="visible"))
    reports = [("sales", "sales/sales"), ("refunded", "sales/refunded"), ("tax", "sales/tax")]
    periods = [("1/1/2023", "3/31/2023"), ("4/1/2023", "6/30/2023"), ("7/1/2023", "9/30/2023")]
    for name, path in reports:
        for start, end in periods:
            params = {"report_type": "created_at_order", "period_type": "month", "from": start,
                      "to": end, "show_order_statuses": "0", "show_empty_rows": "0"}
            out.append(target(report_filter_url(path, params), "shopping_admin", f"admin_report_{name}", scope="visible"))
    return out


def catalog_type_queries(fence: dict[str, Any]) -> list[str]:
    from tools.binder_synth import CATALOG_V2_TYPES
    blocked = set(fence["search_queries"])
    return [name for name in sorted(CATALOG_V2_TYPES) if norm_query(name) not in blocked]


def listing_url(url: str) -> str:
    return add_query(url, product_list_limit="36")


def build_catalog_targets(fence: dict[str, Any], limit: int = 240) -> list[dict[str, Any]]:
    categories = shop_category_urls()
    leaves = [url for url in categories if "/" in slug_path(url)]
    category_count = min(90, max(0, limit // 3))
    sampled = leaves[:: max(1, len(leaves) // max(category_count, 1))][:category_count]
    targets = [target(listing_url(url), "shopping", "shop_category", scope="traverse") for url in sampled]
    category_queries = search_queries(categories, fence, limit * 2)
    priority_queries = catalog_type_queries(fence)
    queries = priority_queries + [query for query in category_queries if query not in set(priority_queries)]
    for query in queries[: max(0, limit - len(targets))]:
        quoted = urllib.parse.quote_plus(query)
        url = listing_url(f"{SHOP}/catalogsearch/result/?q={quoted}")
        targets.append(target(url, "shopping", "shop_search", scope="traverse"))
    return list({item["key"]: item for item in targets}.values())[:limit]


def build_targets(fence: dict[str, Any], product_limit: int = 20, order_limit: int = 12) -> list[dict[str, Any]]:
    categories = shop_category_urls()
    targets = shop_targets(categories, fence)
    for url in product_urls(categories, product_limit, fence):
        targets.append(target(url, "shopping", "product_page",
                          scope="visible", collections=2))
    for url in product_review_endpoints(categories, 140, fence):
        targets.append(target(url, "shopping", "product_reviews", scope="visible", collections=1))
    targets.append(target(f"{SHOP}/sales/order/history/", "shopping", "order_history", collections=1))
    for page in (2, 3, 4):
        targets.append(target(f"{SHOP}/sales/order/history/?p={page}", "shopping", "order_history", collections=1))
    for url in order_detail_urls(order_limit, fence):
        targets.append(target(url, "shopping", "order_detail", scope="visible", collections=2))
    targets.extend(admin_targets())
    return list({item["key"]: item for item in targets}.values())


def wait_for_grid(core: Any, timeout: float = 7.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    snap = core.snapshot(budget=500)
    while time.monotonic() < deadline:
        collections = (snap.get("data") or {}).get("collections") or []
        if not collections or any(int(item.get("visible") or 0) > 0 for item in collections):
            return snap
        time.sleep(0.45)
        snap = core.snapshot(budget=500)
    return snap


def compact_columns(data: dict[str, Any], collection: dict[str, Any]) -> list[Any]:
    columns = ((data.get("scope") or {}).get("columns") or data.get("headers") or collection.get("fields")
               or collection.get("columns") or [])
    return list(columns)


def collection_record(target_row: dict[str, Any], page_url: str, collection: dict[str, Any],
                      data: dict[str, Any], rows: list[dict[str, Any]], index: int) -> dict[str, Any]:
    scope = data.get("scope") or {}
    label = str(scope.get("label") or collection.get("label") or collection.get("name") or "collection")
    site = target_row["site"]
    return {
        "id": stable_id("crawl", target_row["key"], label, index, [row.get("key") for row in rows[:3]]),
        "task": f"crawl-{site}", "family": "crawl", "site": site, "url": page_url,
        "area": target_row["area"], "collection": {"label": label, "kind": str(scope.get("kind") or collection.get("kind") or "table"),
                                                   "columns": compact_columns(data, collection)},
        "coverage": dict(data.get("coverage") or {}), "rows": rows,
    }


def sample_capped_rows(rows: list[dict[str, Any]], cap: int) -> list[dict[str, Any]]:
    if len(rows) <= cap:
        return rows
    boundary_terms = re.compile(r"compatible|only|not|without|bundle|pack|refurbished|used|cancel|pending|complete", re.I)
    special = [row for row in rows if boundary_terms.search(json.dumps(row.get("fields") or {}, default=str))]
    stride = max(1, len(rows) // cap)
    chosen, seen = [], set()
    for row in [*special, *rows[::stride], *rows]:
        if len(chosen) >= cap:
            break
        if id(row) not in seen:
            seen.add(id(row))
            chosen.append(row)
    order = {id(row): index for index, row in enumerate(rows)}
    return sorted(chosen, key=lambda row: order[id(row)])


def collection_entity_type(target_row: dict[str, Any], collection: dict[str, Any]) -> str | None:
    text = f"{target_row.get('area')} {collection.get('label')} {collection.get('name')}".casefold()
    if "product" in text or "search" in text or "category" in text or target_row.get("area", "").startswith("shop_"):
        return "product"
    if "order" in text:
        return "order"
    return None


def read_collection(core: Any, collection: dict[str, Any], target_row: dict[str, Any], row_cap: int, budget: float) -> dict[str, Any]:
    name = str(collection.get("name") or collection.get("label") or collection.get("handle") or "")
    read_limit = min(220, row_cap)
    read = core.read_rows(name, scope=str(target_row.get("scope") or "traverse"), limit=read_limit,
                          population_time_budget_seconds=budget, detail="full")
    data = read.get("data") or {}
    return {"data": data, "rows": sample_capped_rows(reconstruct_rows(data), row_cap), "error": read.get("error")}


def active_browser_page(core: Any) -> Any:
    adapter = core.adapters.get("web")
    if adapter is None or not getattr(adapter, "_pages", None):
        raise ValueError("browser page unavailable")
    if adapter.active_surface in adapter._pages:
        return adapter._pages[adapter.active_surface]
    return next(iter(adapter._pages.values()))


def apply_admin_report(core: Any, target_row: dict[str, Any]) -> bool:
    spec = ((target_row.get("view") or {}).get("report") or {})
    if not spec:
        return False
    page = active_browser_page(core)
    if page.locator('select[name="period_type"]').count():
        page.select_option('select[name="period_type"]', value=str(spec.get("period") or "month"), timeout=2500)
    page.fill('input[name="from"]', str(spec.get("from") or ""), timeout=2500)
    page.fill('input[name="to"]', str(spec.get("to") or ""), timeout=2500)
    page.locator('button:has-text("Show Report")').first.click(timeout=2500)
    page.wait_for_timeout(2200)
    return True


def apply_admin_filters(core: Any, target_row: dict[str, Any]) -> bool:
    filters = ((target_row.get("view") or {}).get("filters") or [])
    if not filters:
        return False
    page = active_browser_page(core)
    button = page.locator('button:has-text("Filters")').first
    if button.count():
        button.click(timeout=2500)
    for item in filters:
        name = str(item.get("name") or "")
        value = str(item.get("value") or "")
        if item.get("input"):
            page.fill(f'input[name="{name}"]', value, timeout=2500)
        else:
            page.select_option(f'select[name="{name}"]', value=value, timeout=2500)
    page.locator('button:has-text("Apply Filters")').first.click(timeout=2500)
    page.wait_for_timeout(2000)
    return True


def extract_target(core: Any, target_row: dict[str, Any], fence: dict[str, Any], row_cap: int, budget: float) -> tuple[list[dict[str, Any]], Counter]:
    stats = Counter()
    reason = fence_url_reason(target_row["url"], fence)
    if reason:
        stats[f"refused_{reason}"] += 1
        return [], stats
    is_admin = target_row["site"] == "shopping_admin"
    open_view = None if is_admin else target_row.get("view")
    opened = core.open(target_row["url"], view=open_view, detail="compact", stability="quick")
    if opened.get("error"):
        stats["open_errors"] += 1
        return [], stats
    if is_admin:
        wait_for_grid(core, timeout=3.0)
        try:
            if not apply_admin_report(core, target_row):
                apply_admin_filters(core, target_row)
        except Exception:
            stats["admin_filter_errors"] += 1
    snap = wait_for_grid(core) if is_admin else core.snapshot(budget=650)
    data = snap.get("data") or {}
    page_url = str((data.get("surface") or {}).get("url") or target_row["url"])
    final_reason = fence_url_reason(page_url, fence)
    if final_reason:
        stats[f"refused_final_{final_reason}"] += 1
        return [], stats
    return extract_collections(core, target_row, data, page_url, fence, row_cap, budget)


def extract_collections(core: Any, target_row: dict[str, Any], data: dict[str, Any], page_url: str,
                        fence: dict[str, Any], row_cap: int, budget: float) -> tuple[list[dict[str, Any]], Counter]:
    stats = Counter()
    out = []
    collections = (data.get("collections") or [])[: int(target_row.get("max_collections") or 1)]
    for index, collection in enumerate(collections):
        result = read_collection(core, collection, target_row, row_cap, budget)
        rows, read_data = result["rows"], result["data"]
        if result["error"] or len(rows) < 2:
            stats["empty_or_read_errors"] += 1
            continue
        rows, fence_dropped = filter_fenced_rows(rows, fence, collection_entity_type(target_row, collection))
        if fence_dropped:
            stats["fence_rows_dropped"] += fence_dropped
        if len(rows) < 2:
            stats["refused_entity_id_in_rows"] += 1
            continue
        record = collection_record(target_row, page_url, collection, read_data, rows, index)
        record["coverage"]["fence_rows_dropped"] = fence_dropped
        out.append(record)
        stats["collections"] += 1
    return out, stats


_WORKER_CORES: dict[str, Any] = {}


def cores_for_site(cores: dict[str, Any], site: str) -> Any:
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.web import WebAdapter

    if site not in cores:
        state = REPO / str(SITES[site]["state"])
        adapter = WebAdapter(headless=True, storage_state=str(state), settle_ms=80)
        cores[site] = GrounderCore(adapter)
    return cores[site]


def close_worker_cores() -> None:
    for core in list(_WORKER_CORES.values()):
        try:
            core.close()
        except Exception:
            pass
    _WORKER_CORES.clear()


atexit.register(close_worker_cores)


def worker_extract(args: tuple[int, list[dict[str, Any]], str, int, float]) -> dict[str, Any]:
    _worker, targets, fence_path, row_cap, budget = args
    fence = load_fence(Path(fence_path))
    cores = _WORKER_CORES
    rows, stats = [], Counter()
    started = time.monotonic()
    try:
        for item in targets:
            try:
                extracted, item_stats = extract_target(cores_for_site(cores, item["site"]), item, fence, row_cap, budget)
                rows.extend(extracted)
                stats.update(item_stats)
                print(json.dumps({"event": "target_done", "key": item["key"], "area": item["area"],
                                  "collections": len(extracted), "elapsed": round(time.monotonic() - started, 1),
                                  "stats": dict(item_stats)}, sort_keys=True), flush=True)
                time.sleep(0.12)
            except Exception as exc:
                stats["target_exceptions"] += 1
                rows.append({"id": stable_id("error", item["key"]), "error": str(exc)[:240], "task": "crawl-error",
                             "family": "crawl-error", "site": item["site"], "url": item["url"], "rows": []})
    finally:
        if stats["target_exceptions"]:
            close_worker_cores()
    return {"rows": [row for row in rows if row.get("rows")], "stats": dict(stats),
            "errors": [row for row in rows if not row.get("rows") and row.get("error")]}


def row_fingerprint(row: dict[str, Any]) -> str:
    cells = []
    for column, field in sorted((row.get("fields") or {}).items()):
        value = (field or {}).get("value", (field or {}).get("text"))
        cells.append(f"{column}={json.dumps(value, sort_keys=True, default=str)}")
    return hashlib.sha1("|".join(cells).encode("utf-8")).hexdigest()[:12]


def collection_signature(row: dict[str, Any]) -> tuple[str, frozenset[str]]:
    columns = json.dumps((row.get("collection") or {}).get("columns") or [], sort_keys=True, default=str)
    return columns, frozenset(row_fingerprint(item) for item in row.get("rows") or [])


def near_duplicate(left: dict[str, Any], right: dict[str, Any], threshold: float = 0.92) -> bool:
    left_columns, left_rows = collection_signature(left)
    right_columns, right_rows = collection_signature(right)
    if left_columns != right_columns or not left_rows or not right_rows:
        return False
    containment = len(left_rows & right_rows) / max(1, min(len(left_rows), len(right_rows)))
    return containment >= threshold


def collection_dedupe_key(row: dict[str, Any]) -> tuple[str, str, str]:
    collection = row.get("collection") or {}
    label = re.sub(r"\s+", " ", str(collection.get("label") or "")).strip().casefold()
    url = canonical_url(str(row.get("url") or ""))
    identity = url or str(row.get("id") or "")
    return str(row.get("area") or ""), identity, label


def dedupe_collections(rows: Iterable[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    kept, keys = [], {}
    dropped = 0
    for row in rows:
        key = collection_dedupe_key(row)
        duplicate_index = keys.get(key)
        if duplicate_index is None:
            duplicate_index = next((index for index, old in enumerate(kept[-160:]) if near_duplicate(row, old)), None)
            duplicate_index = None if duplicate_index is None else max(0, len(kept) - 160) + duplicate_index
        if duplicate_index is None:
            keys[key] = len(kept)
            kept.append(row)
            continue
        dropped += 1
        if len(row.get("rows") or []) > len(kept[duplicate_index].get("rows") or []):
            kept[duplicate_index] = row
            keys[key] = duplicate_index
    return kept, dropped


def shard_targets(targets: list[dict[str, Any]], workers: int, chunk_size: int = 12) -> list[list[dict[str, Any]]]:
    del workers
    return [targets[index:index + chunk_size] for index in range(0, len(targets), chunk_size)]


def execute_extraction_jobs(targets: list[dict[str, Any]], workers: int, fence_path: Path,
                            row_cap: int, budget: float) -> list[dict[str, Any]]:
    shards = shard_targets(targets, max(1, workers))
    jobs = [(index, shard, str(fence_path), row_cap, budget) for index, shard in enumerate(shards) if shard]
    if not jobs:
        return []
    pool = mp.Pool(processes=min(len(jobs), max(1, workers)))
    try:
        results = list(pool.imap(worker_extract, jobs, chunksize=1))
    except Exception:
        pool.terminate()
        pool.join()
        raise
    pool.close()
    pool.join()
    return results


def run_extraction(out_path: Path, fence_path: Path, *, workers: int = 6, row_cap: int = MAX_ROWS_PER_COLLECTION,
                   budget: float = 1.0, target_limit: int = 1000, areas: set[str] | None = None,
                   catalog_v2: bool = False, skip_keys: set[str] | None = None) -> dict[str, Any]:
    del out_path
    fence = load_fence(fence_path)
    targets = build_catalog_targets(fence, limit=target_limit) if catalog_v2 else build_targets(fence)
    if areas is not None:
        targets = [item for item in targets if item["area"] in areas]
    targets = targets[:target_limit]
    if skip_keys:
        targets = [item for item in targets if item["key"] not in skip_keys]
    shop = [item for item in targets if item["site"] == "shopping"]
    admin = [item for item in targets if item["site"] != "shopping"]
    results = execute_extraction_jobs(shop, workers, fence_path, row_cap, budget)
    results += execute_extraction_jobs(admin, 1, fence_path, row_cap, budget)
    merged = [row for result in results for row in result["rows"]]
    rows, duplicates = dedupe_collections(merged)
    stats = Counter()
    for result in results:
        stats.update(result["stats"])
    errors = [error for result in results for error in result["errors"]]
    stats["dedupe_dropped"] = duplicates
    stats["targets"] = len(targets)
    stats["skipped_successful_targets"] = len(skip_keys or set())
    stats["output_collections"] = len(rows)
    return {"rows": rows, "stats": dict(stats), "errors": errors, "targets": targets}


def output_breakdown(rows: list[dict[str, Any]]) -> dict[str, Any]:
    areas, sites, kinds = Counter(), Counter(), Counter()
    lengths = []
    for row in rows:
        areas[str(row.get("area") or "unknown")] += 1
        sites[str(row.get("site") or "unknown")] += 1
        kinds[str((row.get("collection") or {}).get("kind") or "unknown")] += 1
        lengths.append(len(row.get("rows") or []))
    return {
        "collections_by_area": dict(sorted(areas.items())), "collections_by_site": dict(sorted(sites.items())),
        "collections_by_kind": dict(sorted(kinds.items())), "rows_total": sum(lengths),
        "rows_min": min(lengths or [0]), "rows_max": max(lengths or [0]),
        "rows_mean": round(sum(lengths) / len(lengths), 2) if lengths else 0,
    }


def write_outputs(rows: list[dict[str, Any]], stats: dict[str, Any], errors: list[dict[str, Any]],
                  out_path: Path, stats_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
    payload = {"stats": stats, "breakdown": output_breakdown(rows), "errors": errors[:100]}
    stats_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
