"""Regression tests for lower-turn agent guidance and receipt shapes."""

from __future__ import annotations

from pathlib import Path

import pytest

from grounder.extract.web import extract_page_sync
from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.inputs import normalize_read_rows_plan, normalize_sort_with_notes
from grounder_tool.server.navigation import read_rows_filter_alternative
from grounder_tool.server.navigation_model import Destination, FilterRequest
from grounder_tool.server.mcp_app import INSTRUCTIONS
from grounder_tool.server.query_api import compact_query_data
from grounder_tool.server.receipts import compact_act_receipt, compact_open_receipt
from grounder_tool.server.refs import SurfaceState, commit_page
from grounder_tool.server.semantic import semantic_collection_names, view_control_state
from grounder_tool.server.snapshot import collection_row_previews, compact_post_state
from grounder_tool.views import est_tokens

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
def extract_fixture(browser_page):
    def run(name: str):
        browser_page.goto((FIXTURES / f"{name}.html").as_uri())
        return extract_page_sync(browser_page)

    return run


def paginated_grid() -> Page:
    rows = [
        Row("r1", cells=[Cell("customer", "Alice"), Cell("total", "$10.00", 10, "$")]),
        Row("r2", cells=[Cell("customer", "Bob"), Cell("total", "$20.00", 20, "$")]),
    ]
    collection = Collection(
        "grid-1", "grid", "Orders",
        [{"id": "customer", "label": "Customer"}, {"id": "total", "label": "Total"}],
        rows,
        {"seen": 2, "total": 4, "complete": False},
        pager={"next_ref": 0},
    )
    return Page("p", "http://x", "x", "Orders", [800, 600], [800, 600], [], collections=[collection])


def test_minus_sort_is_echoed_and_sorted_limit_reads_default_to_population_scope():
    page = paginated_grid()
    collection_id, plan = normalize_read_rows_plan(page, collection="Orders", sort="-total", limit=1, state=SurfaceState("web-1", "web", "web"))
    assert collection_id == "grid-1"
    assert plan["sort"] == [{"column": "total", "direction": "desc"}]
    assert plan["scope"] == "traverse"
    sort_note = next(note for note in plan["interpreted_as"] if note["field"] == "sort")
    assert sort_note["interpreted_as"] == plan["sort"]
    scope_note = next(note for note in plan["interpreted_as"] if note["field"] == "scope")
    assert scope_note["interpreted_as"] == "traverse"
    assert "whole population" in scope_note["reason"]


def test_limit_only_read_stays_visible_by_default():
    page = paginated_grid()
    _collection_id, plan = normalize_read_rows_plan(page, collection="Orders", limit=1, state=SurfaceState("web-1", "web", "web"))
    assert plan["scope"] == "visible"
    assert not any(note.get("field") == "scope" for note in plan["interpreted_as"])


def test_limit_beyond_visible_rows_defaults_to_population_scope():
    page = paginated_grid()
    _collection_id, plan = normalize_read_rows_plan(page, collection="Orders", limit=3, state=SurfaceState("web-1", "web", "web"))
    assert plan["scope"] == "traverse"
    scope_note = next(note for note in plan["interpreted_as"] if note.get("field") == "scope")
    assert scope_note["interpreted_as"] == "traverse"


def test_canonical_sort_objects_do_not_add_interpretation_notes():
    for sort in (
        {"field": "total", "direction": "desc"},
        [{"field": "total", "direction": "desc"}],
        [{"column": "total", "direction": "asc"}, {"field": "customer", "direction": "desc"}],
    ):
        normalized, notes = normalize_sort_with_notes(sort)
        assert normalized
        assert notes == []


class TwoPageAdapter:
    name = "scripted"
    capabilities = {"extract": True, "click": True, "wait": True}
    capability_notes = {}

    def __init__(self, first: Page, last: Page) -> None:
        self.pages = [first, last]
        self.index = 0

    def list_surfaces(self):
        return [{"id": "s-1", "kind": "test", "title": "Scripted", "active": True}]

    def open(self, target, disposition="current"):
        return "s-1"

    def extract(self, surface):
        return self.pages[self.index]

    def body_text(self, surface):
        return ""

    def screenshot(self, surface):
        raise AssertionError("not used")

    def resolve(self, surface, node_id):
        return {"enabled": True, "modal_owner": True, "visible": True}

    def dispatch(self, surface, action, node_id=None):
        self.index = min(self.index + 1, len(self.pages) - 1)
        return {"before": {}, "after": {}}

    def close(self):
        pass


def two_page_grid() -> tuple[Page, Page]:
    first = paginated_grid()
    first.elements = [Element(1, "button", "Next", node_id="next")]
    first.collections[0].pager = {"next_ref": 1, "page_label": "1"}
    last_rows = [
        Row("r3", cells=[Cell("customer", "Cara"), Cell("total", "$30.00", 30, "$")]),
        Row("r4", cells=[Cell("customer", "Dan"), Cell("total", "$40.00", 40, "$")]),
    ]
    last = paginated_grid()
    last.elements = [Element(1, "button", "Previous", node_id="prev")]
    last.collections[0].rows = last_rows
    last.collections[0].coverage = {"seen": 2, "total": 4, "complete": False}
    last.collections[0].pager = {"prev_ref": 1, "page_label": "2"}
    return first, last


def test_sorted_limit_read_traverses_population_without_explicit_scope():
    first, last = two_page_grid()
    core = GrounderCore(TwoPageAdapter(first, last))
    try:
        out = core.read_rows("Orders", columns=["customer"], sort="-total", limit=1, max_pages=2)
    finally:
        core.close()
    assert "error" not in out, out
    assert out["data"]["rows"] == [["Dan"]]
    assert out["data"]["coverage"]["seen"] == 4
    assert out["data"]["coverage"]["complete"] is True
    assert out["data"]["coverage"]["population_scope"] == "traverse"
    scope_note = next(note for note in out["data"]["interpreted_as"] if note.get("field") == "scope")
    assert scope_note["interpreted_as"] == "traverse"


def test_explicit_visible_scope_still_wins_for_sorted_limited_reads():
    page = paginated_grid()
    _collection_id, plan = normalize_read_rows_plan(
        page, collection="Orders", sort={"total": -1}, limit=1, scope="visible", state=SurfaceState("web-1", "web", "web")
    )
    assert plan["sort"] == [{"column": "total", "direction": "desc"}]
    assert plan["scope"] == "visible"


def test_view_control_state_exposes_sort_direction_toggle_without_navigation():
    elements = [
        Element(1, "combobox", "Sort by", node_id="sort", value="Price"),
        Element(2, "link", "Set Descending Direction", node_id="direction", href="#"),
    ]
    collection = Collection("products", "table", "Products", [{"id": "price", "label": "Price"}], [], {}, sort="Price:asc")
    page = Page("p", "http://x", "x", "Products", [800, 600], [800, 600], elements, collections=[collection])
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    view = view_control_state(page, state)
    assert view["sort"] == {"field": "Price", "direction": "asc"}
    direction = next(item for item in view["controls"] if item["kind"] == "sort_direction")
    assert direction["label"] == "Set Descending Direction"
    assert direction["ref"].endswith(":direction")


def test_collection_row_previews_preserve_displayed_currency_text():
    collection = Collection(
        "products", "table", "Products", [{"id": "price", "label": "Price"}],
        [Row("r1", cells=[Cell("price", "$45.00", 45.0, "$")])], {"seen": 1, "total": 1, "complete": True},
    )
    page = Page("p", "http://x", "x", "Products", [800, 600], [800, 600], [], collections=[collection])
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    preview = collection_row_previews(state, page, collection, 1)[0]
    assert preview["cells"]["Price"]["text"] == "$45.00"
    assert preview["cells"]["Price"]["value"] == 45.0


def test_find_prefers_counted_facet_control_over_generic_navigation():
    elements = [
        Element(1, "link", "Shoes", "main navigation", href="/shoes", node_id="nav-shoes"),
        Element(2, "link", "Shoes 5 items", "filter by category", href="/women?cat=shoes", node_id="facet-shoes"),
    ]
    page = Page("p", "http://x", "x", "Women", [800, 600], [800, 600], elements)
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    out = find_text_data(state, page, "Shoes", 4)
    assert out["status"] == "ok"
    first = out["matches"][0]
    assert first["type"] == "view_control"
    assert first["call"]["tool"] == "act"
    assert first["call"]["arguments"]["action"]["ref"].endswith(":facet-shoes")
    assert out["next_call"] == first["call"]


def test_find_turns_sort_direction_into_click_not_open_destination():
    elements = [Element(1, "link", "Set Descending Direction", "sort controls", href="#", node_id="direction")]
    page = Page("p", "http://x", "x", "Products", [800, 600], [800, 600], elements)
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    out = find_text_data(state, page, "Set Descending Direction", 3)
    assert out["status"] == "ok"
    assert out["matches"][0]["type"] == "view_control"
    assert out["next_call"]["tool"] == "act"
    assert out["next_call"]["arguments"]["action"]["ref"].endswith(":direction")


class ReceiptAdapter:
    name = "test"
    capabilities = {}
    capability_notes = {}

    def list_surfaces(self):
        return []

    def close(self):
        pass


def collection_receipt_summary(page: Page, destination: Destination | None = None):
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    core = GrounderCore([ReceiptAdapter()])
    try:
        summary, _first = core._collection_receipt(state, page, destination)
    finally:
        core.close()
    return summary


def test_order_detail_receipt_uses_heading_names_and_first_rows(extract_fixture):
    page = extract_fixture("collection_order_detail")
    assert len(page.collections) >= 2
    page.collections = list(reversed(page.collections))  # key-value totals first, items table second
    names = semantic_collection_names(page)
    assert names[page.collections[0].id] == "Order Totals"
    assert names[page.collections[1].id] == "Items Ordered"

    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    core = GrounderCore([ReceiptAdapter()])
    try:
        summary, first = core._collection_receipt(state, page, None)
    finally:
        core.close()
    assert summary["name"] == "Items Ordered"
    assert len(summary["first_rows"]) == 1
    product = summary["first_rows"][0]["cells"].get("Product Name")
    assert product is not None
    assert first["key"] == summary["first_rows"][0]["key"]
    assert first["cells"]["Price"]["text"] == "$41.00"


@pytest.mark.parametrize("target", ["Order Totals", "Totals"])
def test_matched_key_value_collection_is_not_replaced_by_data_table(extract_fixture, target):
    page = extract_fixture("collection_order_detail")
    page.collections = list(reversed(page.collections))
    summary = collection_receipt_summary(page, Destination((target,)))
    assert summary["name"] == "Order Totals"
    assert summary["kind"] == "key_value"


def test_default_key_value_override_skips_empty_and_structural_collections():
    key_value = Collection(
        "totals", "key_value", "Order Totals", [{"id": "label", "label": "Label"}],
        [Row("total-row", cells=[Cell("label", "Grand Total")])], {"seen": 1, "total": 1, "complete": True},
    )
    empty = Collection("empty-table", "table", "Empty Table", [{"id": "name", "label": "Name"}], [], {"seen": 0, "total": 0, "complete": True})
    structural = Collection(
        "tree", "table", "Categories", [{"id": "name", "label": "Name"}],
        [Row("child", cells=[Cell("name", "Shoes")], depth=1)], {"seen": 1, "total": 1, "complete": True},
    )
    data = Collection(
        "data-table", "table", "Data Table", [{"id": "name", "label": "Name"}],
        [Row("data-row", cells=[Cell("name", "Alpha")])], {"seen": 1, "total": 1, "complete": True},
    )
    page = Page("p", "http://x", "x", "Collections", [800, 600], [800, 600], [], collections=[key_value, empty, structural, data])
    summary = collection_receipt_summary(page)
    assert summary["name"] == "Data Table"


def test_admin_section_titles_name_order_detail_collections(extract_fixture):
    page = extract_fixture("collection_order_detail_admin_sections")
    names = semantic_collection_names(page)
    values = set(names.values())
    assert "Items Ordered" in values
    assert "Order Totals" in values
    assert not any("table" in name.casefold() and "items ordered" not in name.casefold() and "order totals" not in name.casefold() for name in values)


def test_compact_open_receipt_keeps_row_refs_and_view_state():
    data = {
        "status": "arrived",
        "identity": {"url": "http://x", "title": "Products"},
        "collection": {
            "handle": "C1", "name": "Products", "kind": "table", "coverage": {"state": "loaded", "seen": 2, "total": 4, "complete": False},
            "fields": ["Name", "Price"],
            "first_rows": [{
                "key": "r1",
                "cells": {"Name": {"text": "Alpha", "ref": "web-1:r1:n8"}, "Price": {"text": "$45.00", "value": 45.0, "currency_symbol": "$"}, "Extra": "x", "Fourth": "y", "Fifth": "z"},
                "actions": [{"ref": "web-1:r1:n9", "role": "button", "label": "Add to Cart"}],
            }],
        },
        "post_state": {
            "url": "http://x", "title": "Products", "collections": [], "navigation": [], "controls": [],
            "view_state": {"sort": {"field": "Price", "direction": "asc"}, "controls": [{"kind": "sort_direction", "label": "Set Descending Direction", "ref": "web-1:r1:n4"}]},
        },
    }
    out = compact_open_receipt(data)
    row = out["collection"]["first_rows"][0]
    assert row["cells"]["Name"] == {"text": "Alpha", "ref": "web-1:r1:n8"}
    assert row["cells"]["Price"] == "$45.00"
    assert row["actions"] == [{"ref": "web-1:r1:n9", "label": "Add to Cart"}]
    assert out["view_state"]["sort"] == {"field": "Price", "direction": "asc"}


def test_compact_act_receipt_keeps_changed_collection_rows_and_view_controls():
    row = {
        "key": "r1",
        "cells": {"Name": {"text": "Alpha", "ref": "web-1:r2:n8"}, "Price": "$19.99"},
        "actions": [{"ref": "web-1:r2:n9", "role": "link", "label": "View"}],
    }
    out = compact_act_receipt({
        "status": "ok",
        "normalized_action": {"op": "click", "ref": "web-1:r1:n2"},
        "target": {"ref": "web-1:r1:n2"},
        "collections": [{
            "handle": "C1", "name": "Products", "kind": "table", "state": "loaded",
            "rows_visible": 2, "total": 4, "complete": False, "first_rows": [row],
        }],
        "post_state": {
            "collections": [
                {"handle": "C1", "id": "products", "title": "Products", "kind": "table", "rows_visible": 2},
                {"handle": "C2", "id": "facets", "title": "Shop By", "kind": "list", "rows_visible": 2},
            ], "navigation": [], "controls": [],
            "active_filters": ["price: 0-20"], "active_sort": ["Price desc"],
            "view_state": {"sort": {"field": "Price", "direction": "desc"}, "controls": [{"kind": "sort_direction", "label": "Set Ascending Direction", "ref": "web-1:r2:n4"}]},
        },
    })
    changed_row = out["collections"][0]["first_rows"][0]
    assert changed_row["cells"]["Name"] == {"text": "Alpha", "ref": "web-1:r2:n8"}
    assert changed_row["actions"] == [{"ref": "web-1:r2:n9", "label": "View"}]
    assert out["view_state"]["sort"] == {"field": "Price", "direction": "desc"}
    assert out["view_state"]["controls"][0]["ref"] == "web-1:r2:n4"
    assert [item["handle"] for item in out["handles"]["collections"]] == ["C2"]


def small_facet_page() -> Page:
    facet_columns = [{"id": "category", "label": "Category"}]
    facets = Collection(
        "facets", "list", "Shop By", facet_columns,
        [
            Row("f1", cells=[Cell("category", "Accessories")]),
            Row("f2", cells=[Cell("category", "Bags")]),
        ],
        {"seen": 2, "total": 2, "complete": True},
    )
    products = Collection(
        "products", "cards", "Products", [{"id": "name", "label": "Name"}, {"id": "price", "label": "Price"}],
        [Row("p1", cells=[Cell("name", "Alpha"), Cell("price", "$20.00", 20.0, "$")])],
        {"seen": 1, "total": 20, "complete": False},
    )
    return Page("p", "http://x", "x", "Products", [800, 600], [800, 600], [], collections=[facets, products])


def test_open_post_state_previews_small_facet_collections():
    page = small_facet_page()
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    without_previews = compact_post_state(state, page)
    with_previews = compact_post_state(state, page, include_row_previews=True)
    before_facets = next(item for item in without_previews["collections"] if item["title"] == "Shop By")
    after_facets = next(item for item in with_previews["collections"] if item["title"] == "Shop By")
    assert "first_rows" not in before_facets
    assert [row["cells"]["Category"] for row in after_facets["first_rows"]] == ["Accessories", "Bags"]


def relevant_collections_for(page: Page) -> list[dict]:
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    core = GrounderCore([ReceiptAdapter()])
    try:
        return core._relevant_collections(state, page, {"page_replaced": True, "entries": []})
    finally:
        core.close()


def test_act_relevant_collections_expose_exact_field_labels():
    relevant = relevant_collections_for(small_facet_page())
    products = next(item for item in relevant if item["name"] == "Products")
    assert products["fields"] == ["Name", "Price"]


def compact_collections_for(fields: list[str], cells: dict[str, object]) -> list[dict]:
    return compact_act_receipt({
        "status": "ok",
        "collections": [{
            "handle": "C1",
            "name": "Products",
            "fields": fields,
            "first_rows": [{"key": "r1", "cells": cells}],
        }],
    })["collections"]


def test_compact_act_receipt_omits_fields_duplicated_by_first_row():
    collections = compact_collections_for(["Name", "Price"], {"Name": "Alpha", "Price": "$19.99"})
    assert "fields" not in collections[0]
    assert list(collections[0]["first_rows"][0]["cells"]) == ["Name", "Price"]


def test_compact_act_receipt_keeps_fields_missing_from_first_row():
    collections = compact_collections_for(["Name", "Price", "Rating"], {"Name": "Alpha", "Price": "$19.99"})
    assert collections[0]["fields"] == ["Name", "Price", "Rating"]


def test_compact_act_receipt_keeps_fields_beyond_visible_preview_cells():
    fields = ["Name", "Price", "Rating", "Stock", "SKU"]
    cells = {"Name": "Alpha", "Price": "$19.99", "Rating": "4", "Stock": "3", "SKU": "a-1"}
    collections = compact_collections_for(fields, cells)
    assert collections[0]["fields"] == fields
    assert list(collections[0]["first_rows"][0]["cells"]) == fields[:4]


def test_visible_incomplete_read_rows_receipt_names_traverse_retry():
    out = compact_query_data({
        "coverage": {"seen": 2, "total": 4, "complete": False, "population_scope": "visible"},
        "partial": False,
        "rows": [["Alice"], ["Bob"]],
        "scope": {"requested": "visible"},
    })
    assert out["coverage"]["complete"] is False
    assert out["continuation_action"] == "if the task needs all rows, rerun this read_rows call with scope='traverse'"


def test_agent_instructions_stay_within_prior_character_budget():
    assert len(INSTRUCTIONS) <= 1140
    assert est_tokens(INSTRUCTIONS) <= 326


def test_filter_fallback_uses_a_real_collection_column():
    page = small_facet_page()
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    out = read_rows_filter_alternative(state, page, FilterRequest("price", "le", 25))
    assert out is not None
    assert out["arguments"]["collection"] == "Products"
    assert out["arguments"]["where"] == [{"column": "Price", "op": "le", "value": 25}]


def test_filter_fallback_is_omitted_when_rows_do_not_have_the_column():
    page = small_facet_page()
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    assert read_rows_filter_alternative(state, page, FilterRequest("Category", "eq", "Shoes")) is None


def test_fixture_filter_fallback_uses_extracted_column_label(extract_fixture):
    page = extract_fixture("collection_products")
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    out = read_rows_filter_alternative(state, page, FilterRequest("price", "le", 25))
    assert out is not None
    assert out["arguments"]["where"][0]["column"] == "Price"


def test_fixture_filter_fallback_omits_unknown_category_column(extract_fixture):
    page = extract_fixture("collection_products")
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    assert read_rows_filter_alternative(state, page, FilterRequest("Category", "eq", "Shoes")) is None
