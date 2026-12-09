"""Round 6 regression tests for lossless detail evidence and typed detail substructures."""

from __future__ import annotations

from pathlib import Path

import pytest

from grounder.records import Cell, Collection, Row
from grounder.extract.web import extract_page_sync
from grounder_tool.server.sql_rows import execute_sql

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def browser_page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        yield page
        browser.close()


@pytest.fixture
def extract(browser_page):
    def run(name: str):
        browser_page.goto((FIXTURES / f"{name}.html").as_uri())
        return extract_page_sync(browser_page)

    return run


def cell(row, column):
    return next((c for c in row.cells if c.column == column), None)


def test_order_item_cells_are_lossless_and_options_are_typed(extract):
    page = extract("collection_order_detail")
    items = next(c for c in page.collections if c.label == "Items Ordered")
    row = items.rows[0]
    product = cell(row, "product-name")
    assert product is not None
    assert len(product.text) > 160
    assert "even beyond one hundred sixty characters total" in product.text
    color = cell(row, "option-color")
    size = cell(row, "option-size")
    assert color is not None and color.text == "Green-vines"
    assert color.state["option"] == "Color"
    assert size is not None and size.text == "55 cm"
    assert size.unit == "cm"


def test_order_totals_become_key_value_rows(extract):
    page = extract("collection_order_detail")
    totals = next(c for c in page.collections if c.label in {"Order Totals", "Items Ordered Totals"})
    assert totals.kind == "key_value"
    values = {cell(row, "field").text: cell(row, "value") for row in totals.rows}
    assert values["Shipping & Handling"].text == "$5.00"
    assert values["Shipping & Handling"].value == 5
    assert values["Tax"].text == "$3.28"
    assert values["Grand Total"].text == "$49.28"
    assert values["Grand Total"].unit == "$"
    assert values["Grand Total"].state["currency"] == "USD"


def test_two_review_blocks_form_a_complete_typed_collection_with_lossless_content(extract):
    page = extract("collection_reviews_small")
    reviews = next(c for c in page.collections if c.kind == "cards")
    assert reviews.label == "Customer Reviews"
    assert len(reviews.rows) == 2
    first = reviews.rows[0]
    content = cell(first, "content")
    assert content is not None and len(content.text) > 500
    assert content.text.endswith("precise.")
    rating = cell(first, "rating")
    assert rating.value == 3.25
    assert rating.state == {"percent": 65, "of": 5}
    assert cell(first, "author").text == "A. Bee"
    assert cell(first, "date").text == "3/4/24"


def test_product_review_counts_are_typed_and_break_rating_ties_in_sql(extract):
    page = extract("collection_product_review_counts")
    products = next(c for c in page.collections if c.kind == "cards")
    rows = {cell(row, "title").text: row for row in products.rows}
    beta_count = cell(rows["Beta Vest"], "review_count")
    assert beta_count is not None
    assert beta_count.value == 7
    assert beta_count.unit == "reviews"
    result = execute_sql(
        products,
        "SELECT title, review_count FROM c1 ORDER BY rating DESC, review_count DESC LIMIT 1",
        handle="C1",
        title=products.label,
    )
    assert result["rows"] == [["Beta Vest", 7]]


def test_static_product_extraction_preserves_review_count_columns(browser_page):
    from urllib.parse import quote

    from grounder_tool.server.web_js import STATIC_COLLECTIONS_JS

    html = (FIXTURES / "collection_product_review_counts.html").read_text(encoding="utf-8")
    url = "data:text/html;charset=utf-8," + quote(html)
    browser_page.goto("about:blank")
    fetched = browser_page.evaluate(
        STATIC_COLLECTIONS_JS,
        {"urls": [url], "concurrency": 1, "maxBytes": 200_000, "maxRows": 100},
    )
    collection = fetched[0]["collections"][0]
    beta = next(row for row in collection["rows"] if row["key"] == "202")
    count = next(cell for cell in beta["cells"] if cell["column"] == "review_count")
    assert count["value"] == 7
    assert count["unit"] == "reviews"


def test_sql_reads_do_not_truncate_long_cells():
    long_text = "x" * 900 + " exact-tail"
    collection = Collection(
        id="table-1",
        kind="table",
        label="Long rows",
        columns=[{"id": "body", "label": "Body"}],
        rows=[Row(key="r1", key_quality="source_id", cells=[Cell("body", long_text)])],
    )
    result = execute_sql(collection, "SELECT body FROM long_rows", handle="C1", title="Long rows")
    assert result["rows"] == [[long_text]]


def test_snapshot_sample_abbreviates_and_points_to_lossless_read(extract):
    from grounder_tool.server.refs import SurfaceState
    from grounder_tool.server.snapshot import collection_snapshot

    page = extract("collection_reviews_small")
    reviews = next(c for c in page.collections if c.kind == "cards")
    snap = collection_snapshot(SurfaceState("web-1", "web", "web"), page, reviews, "Customer Reviews")
    content = snap["sample_row"]["cells"]["Content"]
    assert len(content) <= 181
    assert snap["sample_row"]["abbreviated"] is True
    assert "read_rows" in snap["sample_row"]["note"]
    assert "read_rows_example" not in snap
    assert len(reviews.rows[0].cells[-1].text) > 500


def test_admin_product_cells_split_configuration_noise_and_sku(extract):
    page = extract("order_admin_product_metadata")
    items = next(c for c in page.collections if c.label == "Items Ordered")
    row = items.rows[0]
    product = cell(row, "product")
    sku = cell(row, "sku")
    size = cell(row, "option-size")
    price = cell(row, "price")
    assert product.text == "Configurable Example Shoe"
    assert sku is not None and sku.text == "CFG-SHOE-9"
    assert size is not None and size.text == "9"
    assert price is not None and price.value == 45


def test_active_filter_rows_are_detected_from_generic_remove_controls(extract):
    from grounder_tool.server.semantic import active_view_state

    page = extract("active_filters_generic")
    filters, _sorts = active_view_state(page)
    assert "Brand: Acme" in filters
    assert "Color: Green" in filters
