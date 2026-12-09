from __future__ import annotations

import base64
import urllib.parse

from tools.binder_crawl import (collection_entity_type, collection_record, dedupe_collections, product_entries_from_listing, report_filter_url,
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


def test_listing_view_parameters_do_not_bypass_url_fence():
    from tools.binder_url_fence import canonical_url
    base = "http://localhost:7770/beauty-personal-care/oral-care.html"
    paged = base + "?product_list_limit=36&p=2"
    assert canonical_url(base) == canonical_url(paged)


def test_catalog_targets_request_36_rows_per_listing_page():
    from tools.binder_crawl import listing_url
    assert "product_list_limit=36" in listing_url("http://localhost:7770/catalogsearch/result/?q=brush")


def test_fetch_text_retries_transient_timeout(monkeypatch):
    from tools import binder_crawl

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"ok"

    calls = []

    def fake_urlopen(request, timeout):
        calls.append(timeout)
        if len(calls) == 1:
            raise TimeoutError("timed out")
        return Response()

    monkeypatch.setattr(binder_crawl.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(binder_crawl.time, "sleep", lambda _seconds: None)
    assert binder_crawl.fetch_text("http://example.test/", timeout=1.0) == "ok"
    assert calls == [1.0, 1.0]


def test_collection_record_falls_back_to_collection_columns():
    item = collection_record({"key": "t", "site": "shopping", "area": "shop_category"}, "http://localhost:7770/x",
                             {"label": "Items", "kind": "cards", "columns": ["title", "price"]},
                             {"scope": {"label": "Items", "kind": "cards"}, "coverage": {}}, [], 0)
    assert item["collection"]["columns"] == ["title", "price"]


def test_dedupe_canonicalizes_listing_view_parameters_and_keeps_larger_collection():
    rows = [row(index, f"item {index}") for index in range(8)]
    small = collection("small", rows[:5])
    small["url"] = "http://localhost:7770/catalogsearch/result/?q=chargers"
    small["area"] = "shop_search"
    large = collection("large", rows)
    large["url"] = "http://localhost:7770/catalogsearch/result/?q=chargers&product_list_limit=36"
    large["area"] = "shop_search"
    kept, dropped = dedupe_collections([small, large])
    assert dropped == 1
    assert [item["id"] for item in kept] == ["large"]


def test_dedupe_drops_high_containment_subsets():
    rows = [row(index, f"item {index}") for index in range(40)]
    subset = collection("subset", rows[:37])
    full = collection("full", rows)
    kept, dropped = dedupe_collections([subset, full])
    assert dropped == 1
    assert [item["id"] for item in kept] == ["full"]


def test_catalog_targets_prioritize_exact_type_queries(monkeypatch):
    from tools import binder_crawl
    monkeypatch.setattr(binder_crawl, "shop_category_urls", lambda: [
        "http://localhost:7770/electronics/headphones/earbud-headphones.html",
        "http://localhost:7770/home-kitchen/home-decor-products/artificial-plants-flowers.html",
    ])
    targets = binder_crawl.build_catalog_targets(empty_fence(), limit=30)
    queries = [urllib.parse.parse_qs(urllib.parse.urlsplit(item["url"]).query).get("q", [""])[0]
               for item in targets if item["area"] == "shop_search"]
    assert "bluetooth headphones" in queries[:12]
    assert "usb charger" in queries[:20]
    assert queries.index("bluetooth headphones") < queries.index("earbud headphones")
