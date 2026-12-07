from __future__ import annotations

import base64
import urllib.parse

from tools.binder_crawl import (collection_entity_type, dedupe_collections, product_entries_from_listing, report_filter_url,
                                sample_capped_rows, shard_targets, extract_target, target)


def row(key, text):
    return {"key": str(key), "fields": {"title": {"text": text, "value": text}}}


def collection(key, rows):
    return {"id": str(key), "collection": {"label": "Items", "kind": "cards", "columns": ["title"]}, "rows": rows}


def test_row_cap_preserves_boundary_rows_and_cap():
    rows = [row(index, f"ordinary item {index}") for index in range(80)]
    rows[30] = row(30, "compatible with ordinary item 30")
    rows[31] = row(31, "bundle pack ordinary item 31")
    capped = sample_capped_rows(rows, 20)
    assert len(capped) == 20
    assert {item["key"] for item in capped} >= {"30", "31"}


def test_near_identical_collections_dedupe():
    rows = [row(index, f"item {index}") for index in range(12)]
    first = collection("a", rows)
    duplicate = collection("b", list(rows))
    different = collection("c", [*rows[:6], row("x", "different"), row("y", "other"), row("z", "new"), row("w", "novel"), row("v", "changed"), row("u", "another")])
    kept, dropped = dedupe_collections([first, duplicate, different])
    assert dropped == 1
    assert [item["id"] for item in kept] == ["a", "c"]


def test_entity_type_inference_for_extraction_areas():
    assert collection_entity_type({"area": "shop_category"}, {"label": "Toothpaste"}) == "product"
    assert collection_entity_type({"area": "order_detail"}, {"label": "Items Ordered"}) == "order"
    assert collection_entity_type({"area": "shop_category"}, {"label": "DVD Players & Recorders"}) == "product"
    assert collection_entity_type({"area": "admin_customers"}, {"label": "Customers"}) is None


def test_report_filter_url_encodes_date_range_in_path():
    url = report_filter_url("sales/sales", {"period_type": "month", "from": "4/1/2023", "to": "6/30/2023"})
    assert "/reports/report_sales/sales/filter/" in url
    encoded = urllib.parse.unquote(url.rstrip("/").rsplit("/", 1)[-1])
    params = urllib.parse.parse_qs(base64.b64decode(encoded).decode("ascii"))
    assert params["from"] == ["4/1/2023"]
    assert params["to"] == ["6/30/2023"]


def test_product_entries_from_listing_pair_links_with_product_ids():
    html = '<li class="item product product-item"><div id="product-item-info_81868"><a href="/x-y-z.html">x</a></div></li>'
    assert product_entries_from_listing(html, "http://localhost:7770/") == [("http://localhost:7770/x-y-z.html", "81868")]


def test_target_sharding_uses_small_dynamic_chunks():
    targets = [{"key": str(index), "site": "shopping", "area": "shop_search"} for index in range(90)]
    targets += [{"key": f"a{index}", "site": "shopping_admin", "area": "admin_orders"} for index in range(9)]
    shards = shard_targets(targets, 3, chunk_size=12)
    assert len(shards) == 9
    assert [len(shard) for shard in shards] == [12] * 8 + [3]


class FakeCrawlCore:
    def __init__(self, final_url):
        self.final_url = final_url
        self.reads = 0

    def open(self, *args, **kwargs):
        return {"data": {}}

    def snapshot(self, **kwargs):
        return {"data": {"surface": {"url": self.final_url}, "collections": [{"label": "Items", "kind": "cards"}]}}

    def read_rows(self, *args, **kwargs):
        self.reads += 1
        return {"data": {"headers": ["title"], "row_keys": ["111", "222"], "rows": [["alpha"], ["beta"]],
                         "coverage": {"seen": 2}, "scope": {"label": "Items", "kind": "cards", "columns": ["title"]}}}


def empty_fence():
    return {"canonical_urls": [], "search_queries": [], "product_ids": [], "order_ids": [], "category_ids": [], "entity_ids": []}


def test_extract_target_returns_rows_through_read_rows():
    core = FakeCrawlCore("http://localhost:7770/fresh.html")
    rows, stats = extract_target(core, target("http://localhost:7770/fresh.html", "shopping", "shop_category", scope="visible"),
                                 empty_fence(), 60, 1.0)
    assert len(rows) == 1
    assert len(rows[0]["rows"]) == 2
    assert stats["collections"] == 1
    assert core.reads == 1


def test_extract_target_refuses_fenced_final_redirect_url():
    fence = empty_fence()
    fence["canonical_urls"] = ["localhost:7770/evaluated.html"]
    core = FakeCrawlCore("http://localhost:7770/evaluated.html")
    rows, stats = extract_target(core, target("http://localhost:7770/start.html", "shopping", "shop_category", scope="visible"),
                                 fence, 60, 1.0)
    assert rows == []
    assert stats["refused_final_canonical_url"] == 1
    assert core.reads == 0
