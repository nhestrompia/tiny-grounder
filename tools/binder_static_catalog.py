"""Fast server-rendered Magento catalog extraction for train-safe row collections."""

from __future__ import annotations

import html as html_lib
import json
import re
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from tools.binder_crawl import add_query, build_catalog_targets, collection_record, dedupe_collections, fetch_text, output_breakdown
from tools.binder_url_fence import fence_url_reason, filter_fenced_rows, load_fence

LISTING_LIMIT = 36
PRODUCT_START_RE = re.compile(r'<li\s+class="item product product-item"')


def clean_html_text(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def field(text: str, value: Any) -> dict[str, Any]:
    return {"text": text, "value": value, "unit": None, "state": {}}


def parse_price(item: str) -> tuple[str, dict[str, Any]]:
    match = re.search(r'data-price-amount="([0-9.]+)"', item)
    amount = float(match.group(1)) if match else None
    if amount is None:
        price = re.search(r'<span class="price">\$?([0-9.,]+)</span>', item)
        amount = float(price.group(1).replace(",", "")) if price else 0.0
    return f"{amount:.2f}", {"currency": "USD", "currency_symbol": "$", "value": amount}


def parse_rating(item: str) -> tuple[dict[str, Any], dict[str, Any]]:
    rating = re.search(r'class="rating-result"[^>]+title="(\d+)%"', item)
    reviews = re.search(r'class="action view"[^>]*>\s*(\d+)\s*&nbsp;<span>Reviews', item)
    if not rating:
        return field("", None), field("", None)
    percent = int(rating.group(1))
    count = int(reviews.group(1)) if reviews else 0
    stars = round(percent / 20, 2)
    return (field(str(stars), {"percent": percent, "scale": 5, "value": stars}),
            field(str(count), {"unit": "reviews", "value": count}))


def parse_product_item(item: str) -> dict[str, Any] | None:
    product = re.search(r'product-item-info_(\d+)', item)
    title = re.search(r'class="product-item-link"[^>]*>(.*?)</a>', item, flags=re.DOTALL)
    if not product or not title:
        return None
    price_text, price_value = parse_price(item)
    rating, review_count = parse_rating(item)
    name = clean_html_text(title.group(1))
    return {"key": str(int(product.group(1))), "key_quality": "trace_row_key",
            "fields": {"title": field(name, name), "price": field(price_text, price_value),
                       "rating": rating, "review_count": review_count}}


def parse_listing_rows(page_html: str) -> list[dict[str, Any]]:
    chunks = page_html.split('<li class="item product product-item"')[1:]
    rows = []
    for chunk in chunks:
        end = chunk.find('<li class="item product product-item"')
        row = parse_product_item(chunk[:end if end >= 0 else len(chunk)])
        if row and row not in rows:
            rows.append(row)
    return rows


def listing_title(page_html: str, fallback: str) -> str:
    match = re.search(r'data-ui-id="page-title-wrapper"[^>]*>(.*?)</span>', page_html, flags=re.DOTALL)
    return clean_html_text(match.group(1)) if match else fallback


def listing_total(page_html: str) -> int | None:
    match = re.search(r'toolbar-amount.*?of\s*<span class="toolbar-number">(\d+)</span>', page_html, flags=re.DOTALL)
    return int(match.group(1)) if match else None


def target_label(target: dict[str, Any], first_html: str) -> str:
    if target.get("area") == "shop_search":
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(target["url"]).query).get("q", [""])[0]
        fallback = f"Search results for: '{query}'"
    else:
        fallback = urllib.parse.urlsplit(target["url"]).path.strip("/").removesuffix(".html").split("/")[-1].replace("-", " ").title()
    return listing_title(first_html, fallback)


def fetch_static_target(target: dict[str, Any], fence: dict[str, Any], row_cap: int, timeout: float) -> tuple[dict[str, Any] | None, Counter]:
    stats = Counter()
    if fence_url_reason(target["url"], fence):
        stats["refused_canonical_url"] += 1
        return None, stats
    pages = max(1, min(8, (row_cap + LISTING_LIMIT - 1) // LISTING_LIMIT + 1))
    pages_html, first_error = [], None
    for page in range(1, pages + 1):
        try:
            pages_html.append(fetch_text(add_query(target["url"], p=str(page)), timeout=timeout))
        except OSError as exc:
            first_error = first_error or str(exc)
            break
    if not pages_html:
        stats["open_errors"] += 1
        return None, stats
    rows, seen = [], set()
    for page_html in pages_html:
        for row in parse_listing_rows(page_html):
            if row["key"] not in seen and len(rows) < row_cap:
                rows.append(row)
                seen.add(row["key"])
    rows, dropped = filter_fenced_rows(rows, fence, "product")
    stats["fence_rows_dropped"] += dropped
    if len(rows) < 2:
        stats["empty_or_read_errors"] += 1
        return None, stats
    label = target_label(target, pages_html[0])
    collection = {"label": label, "kind": "cards", "columns": ["title", "price", "rating", "review_count"]}
    total = listing_total(pages_html[0]) or len(rows)
    data = {"coverage": {"complete": len(rows) >= total, "seen": len(rows), "total": total, "matched": len(rows),
                         "pages_seen": len(pages_html), "stop_reason": "static_row_cap" if len(rows) >= row_cap else "listing_end"}}
    record = collection_record(target, target["url"], collection, data, rows, 0)
    record["coverage"]["fence_rows_dropped"] = dropped
    if first_error:
        record["coverage"]["static_fetch_warning"] = first_error[:160]
    stats["collections"] += 1
    return record, stats


def extract_static_catalog(fence_path: Path, *, target_limit: int, row_cap: int, workers: int,
                           timeout: float = 5.0, target_offset: int = 0) -> dict[str, Any]:
    fence = load_fence(fence_path)
    planned = build_catalog_targets(fence, limit=max(240, target_offset + target_limit))
    targets = planned[target_offset:target_offset + target_limit]
    stats = Counter()
    rows = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(lambda item: fetch_static_target(item, fence, row_cap, timeout), targets))
    for record, item_stats in results:
        stats.update(item_stats)
        if record:
            rows.append(record)
    rows, duplicates = dedupe_collections(rows)
    stats.update({"targets": len(targets), "target_offset": target_offset, "dedupe_dropped": duplicates,
                  "output_collections": len(rows)})
    return {"rows": rows, "stats": dict(stats), "errors": [], "targets": targets}


def write_static_outputs(result: dict[str, Any], out_path: Path, stats_path: Path) -> None:
    from tools.binder_crawl import write_outputs
    write_outputs(result["rows"], result["stats"], result["errors"], out_path, stats_path)
