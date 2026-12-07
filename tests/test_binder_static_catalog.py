from __future__ import annotations

from tools.binder_static_catalog import listing_total, parse_listing_rows


def listing_fixture() -> str:
    return '''
    <p class="toolbar-amount">Items <span class="toolbar-number">1</span>-<span class="toolbar-number">2</span> of <span class="toolbar-number">2</span></p>
    <ol><li class="item product product-item">
      <div class="product-item-info" id="product-item-info_42">
      <a class="product-item-link" href="http://localhost:7770/example.html">
      Train Safe Bluetooth Headphones Pro &amp; Wireless</a>
      <div class="product-reviews-summary"><div class="rating-result" id="rating-result_42" title="80%"><span>80%</span></div>
      <a class="action view" href="#">3&nbsp;<span>Reviews</span></a></div>
      <span id="product-price-42" data-price-amount="29.99"><span class="price">$29.99</span></span>
      </div></li>
      <li class="item product product-item">
      <div class="product-item-info" id="product-item-info_43">
      <a class="product-item-link" href="http://localhost:7770/other.html">Plain Wired Headphones</a>
      <span id="product-price-43" data-price-amount="19.5"><span class="price">$19.50</span></span>
      </div></li></ol>
    '''


def test_static_listing_parser_extracts_product_keys_prices_and_ratings():
    rows = parse_listing_rows(listing_fixture())
    assert [row["key"] for row in rows] == ["42", "43"]
    first = rows[0]["fields"]
    assert first["title"]["value"] == "Train Safe Bluetooth Headphones Pro & Wireless"
    assert first["price"]["value"]["value"] == 29.99
    assert first["rating"]["value"] == {"percent": 80, "scale": 5, "value": 4.0}
    assert first["review_count"]["value"] == {"unit": "reviews", "value": 3}
    assert rows[1]["fields"]["rating"]["value"] is None
    assert listing_total(listing_fixture()) == 2


def test_static_target_offsets_use_stable_full_plan(monkeypatch, tmp_path):
    import json
    from collections import Counter
    import tools.binder_static_catalog as static_catalog
    fence_path = tmp_path / "fence.json"
    fence_path.write_text(json.dumps({"canonical_urls": [], "search_queries": [], "product_ids": [], "order_ids": [], "category_ids": [], "entity_ids": []}))
    captured = {}

    def fake_build(fence, limit=240):
        captured["limit"] = limit
        return [{"key": str(index), "url": "http://localhost:7770/x.html", "site": "shopping", "area": "shop_search"}
                for index in range(240)]

    monkeypatch.setattr(static_catalog, "build_catalog_targets", fake_build)
    monkeypatch.setattr(static_catalog, "fetch_static_target", lambda *args: (None, Counter()))
    static_catalog.extract_static_catalog(fence_path, target_limit=18, row_cap=72, workers=1, target_offset=80)
    assert captured["limit"] == 240
