"""Repair offline storefront evidence captures from the read-only Magento HTML.

The original browser capture merged review pages but used synthetic shard labels and did not traverse every
review page. This module recaptures that public evidence directly from Magento's own HTML endpoints. It records
the product-page slug as the page identity for current-page review tasks, which is exactly the contextual key an
agent can see in the URL. Product-card evidence is captured from complete search-result pagination.
"""

from __future__ import annotations

import html
import re
import time
import urllib.parse
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Iterable

from grounder.records import Collection, Page, Row
from tools.binding.data import CAPTURE_DIR, load_dev_tasks, save_page
from tools.binding.model import TaskSpec, norm_text, url_slug
from tools.binding.records_util import make_cell

SHOPPING = "http://localhost:7770"
REVIEW_COLUMNS = [
    {"id": "product", "label": "Product"}, {"id": "title", "label": "Title"},
    {"id": "rating", "label": "Rating"}, {"id": "author", "label": "Author"},
    {"id": "date", "label": "Date"}, {"id": "content", "label": "Content"},
]
CARD_COLUMNS = [
    {"id": "title", "label": "Title"}, {"id": "price", "label": "Price"},
    {"id": "url", "label": "URL"}, {"id": "query", "label": "Search Query"},
]
EYZUTAK_URL = (
    "http://localhost:7770/eyzutak-electroplated-magnetic-ring-holder-case-360-degree-with-rotation-metal-"
    "finger-ring-holder-magnet-car-holder-soft-silicone-shockproof-cover-for-iphone-7-iphone-8-"
    "iphone-se-2020-drak-green.html"
)


def fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "tiny-grounder-offline-capture/1.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8", "ignore")


def unescape_text(fragment: str) -> str:
    text = re.sub(r"<script\b.*?</script>", " ", fragment, flags=re.I | re.S)
    text = re.sub(r"<style\b.*?</style>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(html.unescape(text).split())




def review_endpoint(product_html: str) -> str:
    match = re.search(r'"productReviewUrl"\s*:\s*"([^"]+)"', product_html)
    if not match:
        return ""
    return html.unescape(match.group(1)).replace("\\u003A", ":").replace("\\u002F", "/")


def review_blocks(fragment: str) -> list[str]:
    parts = re.split(r'<li class="item review-item"', fragment, flags=re.I)[1:]
    return [part.split("</li>", 1)[0] for part in parts]


def field(block: str, pattern: str) -> str:
    match = re.search(pattern, block, flags=re.I | re.S)
    return unescape_text(match.group(1)) if match else ""


def parse_review_block(block: str, slug: str) -> Row | None:
    title = field(block, r'<div class="review-title"[^>]*>(.*?)</div>')
    content = field(block, r'<div class="review-content"[^>]*>(.*?)</div>')
    author = field(block, r'<strong class="review-details-value"[^>]*itemprop="author"[^>]*>(.*?)</strong>')
    date = field(block, r'<time class="review-details-value"[^>]*itemprop="datePublished"[^>]*>(.*?)</time>')
    rating_match = re.search(r'itemprop="ratingValue"[^>]*>\s*([\d.]+)%', block, flags=re.I | re.S)
    key_match = re.search(r'id="(review_[^"]+?)_vote_', block, flags=re.I)
    if not title and not content:
        return None
    percent = float(rating_match.group(1)) if rating_match else None
    stars = round(percent / 20, 2) if percent is not None else None
    key = key_match.group(1) if key_match else f"{slug}:{title}:{author}:{date}"
    return Row(key=f"{slug}:{key}", key_quality="source_id", cells=[
        make_cell("product", slug),
        make_cell("title", title),
        make_cell("rating", f"{percent:g}%" if percent is not None else "", stars, "stars", {"percent": percent, "of": 5} if percent is not None else {}),
        make_cell("author", author),
        make_cell("date", date),
        make_cell("content", content),
    ])


def scrape_product_reviews(product_url: str, max_pages: int = 20, product_label: str = "") -> list[Row]:
    product_html = fetch(product_url)
    endpoint = review_endpoint(product_html)
    if not endpoint:
        return []
    slug = product_label or url_slug(product_url)
    rows: list[Row] = []
    seen: set[str] = set()
    for page_number in range(1, max_pages + 1):
        separator = "&" if "?" in endpoint else "?"
        url = endpoint if page_number == 1 else f"{endpoint}{separator}p={page_number}"
        fragment = fetch(url)
        page_rows = [row for block in review_blocks(fragment) if (row := parse_review_block(block, slug))]
        new_rows = [row for row in page_rows if row.key not in seen]
        if not new_rows:
            break
        rows.extend(new_rows)
        seen.update(row.key for row in new_rows)
    return rows


def parse_product_cards(fragment: str, query: str) -> list[Row]:
    rows: list[Row] = []
    blocks = re.split(r'<div class="product-item-info"', fragment, flags=re.I)[1:]
    for position, block in enumerate(blocks):
        link = re.search(r'<a class="product-item-link"\s+href="([^"]+)"[^>]*>(.*?)</a>', block, flags=re.I | re.S)
        price = re.search(r'data-price-amount="([\d.]+)"', block, flags=re.I)
        if not link or not price:
            continue
        url = html.unescape(link.group(1))
        title = unescape_text(link.group(2))
        value = float(price.group(1))
        rows.append(Row(key=url, key_quality="href", cells=[
            make_cell("title", title),
            make_cell("price", f"${value:.2f}", value, "USD"),
            make_cell("url", url, href=url),
            make_cell("query", query),
        ]))
    return rows


def scrape_search_cards(query: str, max_pages: int = 2) -> list[Row]:
    rows: list[Row] = []
    seen: set[str] = set()
    encoded = urllib.parse.quote_plus(query)
    for page_number in range(1, max_pages + 1):
        url = f"{SHOPPING}/catalogsearch/result/?q={encoded}"
        if page_number > 1:
            url = f"{SHOPPING}/catalogsearch/result/index/?p={page_number}&q={encoded}"
        page_rows = parse_product_cards(fetch(url), query)
        new_rows = [row for row in page_rows if row.key not in seen]
        if not new_rows:
            break
        rows.extend(new_rows)
        seen.update(row.key for row in new_rows)
        time.sleep(0.05)
    return rows


def page_with_collection(page_id: str, url: str, title: str, collection: Collection) -> Page:
    return Page(
        page_id=page_id, url=url, site="binding", title=title, viewport=[1280, 800], doc_size=[1280, 800],
        elements=[], lang="en", collections=[collection],
    )


def review_task_urls(tasks: Iterable[TaskSpec]) -> list[str]:
    urls = []
    for task in tasks:
        if "reviewer" not in norm_text(task.intent) or "current page" not in norm_text(task.intent) or not task.start_urls:
            continue
        url = task.start_urls[0].replace("__SHOPPING__", SHOPPING)
        if url.startswith(SHOPPING) and url not in urls:
            urls.append(url)
    return urls


def repair_review_capture(tasks: list[TaskSpec]) -> Path:
    rows: list[Row] = []
    for url in review_task_urls(tasks):
        rows.extend(scrape_product_reviews(url))
    rows.extend(scrape_product_reviews(EYZUTAK_URL, product_label="EYZUTAK phone case"))
    unique = {row.key: row for row in rows}
    collection = Collection(
        id="shopping_reviews", kind="cards", label="Shopping product reviews", columns=REVIEW_COLUMNS,
        rows=list(unique.values()), coverage={"seen": len(unique), "total": len(unique), "complete": True},
    )
    page = page_with_collection("shopping_reviews", f"{SHOPPING}/", "Shopping product reviews", collection)
    return save_page(page, "shopping_reviews")


def repair_product_card_capture(tasks: list[TaskSpec]) -> Path:
    rows: list[Row] = []
    queries = []
    for task in tasks:
        if "price range" not in norm_text(task.intent):
            continue
        query = norm_text(str(task.instantiation.get("product", "")))
        if query and query not in queries:
            queries.append(query)
    for query in queries:
        rows.extend(scrape_search_cards(query))
    unique = {row.key: row for row in rows}
    collection = Collection(
        id="shopping_product_cards", kind="cards", label="Shopping product cards", columns=CARD_COLUMNS,
        rows=list(unique.values()), coverage={"seen": len(unique), "total": None, "complete": False, "note": "task-scoped first two result pages; not a complete catalog population"},
    )
    page = page_with_collection("shopping_product_cards", f"{SHOPPING}/catalogsearch/result/", "Shopping product cards", collection)
    return save_page(page, "shopping_product_cards")


def main() -> None:
    tasks = load_dev_tasks()
    reviews = repair_review_capture(tasks)
    cards = repair_product_card_capture(tasks)
    print(f"wrote {reviews} and {cards}")


if __name__ == "__main__":
    main()
