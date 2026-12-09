"""Extractor tests: each fixture is loaded in headless Chromium and checked against exact expectations."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from grounder.extract.web import DOM_JS, extract_page_sync, page_from_raw
from grounder.records import ROLES, Element, Page, validate_element

FIXTURES = Path(__file__).parent / "fixtures"
VIEWPORT = {"width": 1280, "height": 800}


@pytest.fixture(scope="module")
def browser_page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport=VIEWPORT)
        yield page
        browser.close()


@pytest.fixture
def extract(browser_page):
    def run(name: str) -> Page:
        browser_page.goto((FIXTURES / f"{name}.html").as_uri())
        return extract_page_sync(browser_page)

    return run


def by_text(page: Page, text: str) -> list[Element]:
    return [e for e in page.elements if e.text == text]


def one(page: Page, text: str) -> Element:
    found = by_text(page, text)
    assert len(found) == 1, f"{text!r}: {[e.text for e in page.elements]}"
    return found[0]


def texts(page: Page) -> list[str]:
    return [e.text for e in page.elements]


ALL_FIXTURES = sorted(p.stem for p in FIXTURES.glob("*.html"))


def test_fixture_count():
    assert len(ALL_FIXTURES) >= 10


@pytest.mark.parametrize("name", ALL_FIXTURES)
def test_invariants(extract, name):
    page = extract(name)
    assert page.viewport == [1280, 800]
    assert [e.id for e in page.elements] == list(range(len(page.elements)))
    vw, vh = page.viewport
    for e in page.elements:
        validate_element(e.to_dict())
        assert e.role in ROLES
        assert e.source == "dom" and e.conf == 1.0
        assert len(e.text) <= 80 and len(e.context) <= 120 and len(e.href) <= 200
        x, y, w, h = e.abs_box
        assert w >= 1 and h >= 1
        assert e.box == pytest.approx([x / vw, y / vh, w / vw, h / vh], abs=1e-3)
        if e.in_viewport:
            assert y < vh and y + h > 0 and x < vw and x + w > 0


def test_extraction_survives_detached_document_root_without_scroll_width_error(browser_page):
    browser_page.set_content("<html><body>detached root regression</body></html>")
    browser_page.evaluate("() => document.documentElement.remove()")
    page = extract_page_sync(browser_page)
    assert page.viewport == [1280, 800]
    assert page.doc_size[0] >= 1280


def test_installed_extractor_is_reused_without_output_drift(browser_page):
    browser_page.goto((FIXTURES / "collection_products.html").as_uri())
    first = extract_page_sync(browser_page)
    assert browser_page.evaluate("() => typeof window.__grounderExtractV1") == "function"
    second = extract_page_sync(browser_page)
    assert second.to_dict() == first.to_dict()


def test_icon_only_and_alt_text(extract):
    page = extract("icon_buttons")
    assert texts(page) == [
        "Open menu", "Search", "Settings", "Acme home", "docs", "Close dialog", "Go", "Reset all",
    ]
    assert one(page, "Open menu").role == "button"
    assert one(page, "Settings").role == "button"  # svg <title>
    home = one(page, "Acme home")
    assert home.role == "link" and home.href == "/home"
    docs = one(page, "docs")  # visible text beats the title tooltip
    assert docs.href == "https://other.example.org/x?y=1"
    assert one(page, "Close dialog").role == "button"
    assert one(page, "Go").tag == "input" and one(page, "Reset all").role == "button"
    assert all("Toolbar" in e.context for e in page.elements)


def test_duplicate_labels_differ_by_context(extract):
    page = extract("product_cards")
    adds = by_text(page, "Add to cart")
    assert len(adds) == 3
    assert [w in e.context for e, w in zip(adds, ["Aurora X1", "Borealis Pro", "Cirrus Mini"])] == [True] * 3
    assert "$99" in adds[0].context and "Add to cart" not in adds[0].context
    assert len({e.context for e in adds}) == 3
    details = by_text(page, "Details")
    assert "Row one" in details[0].context and "Row two" in details[1].context
    assert "Headphones" in details[0].context  # heading of the enclosing main, not a card heading
    assert "Invoice 7" in one(page, "Download").context  # table row


def test_pager_product_text_does_not_shadow_real_next_control(extract):
    page = extract("collection_pager_false_positive")
    collection = next(c for c in page.collections if c.kind == "cards")
    next_ref = collection.pager.get("next_ref")
    prev_ref = collection.pager.get("prev_ref")
    assert next_ref is not None and page.elements[next_ref].text == "Next"
    assert prev_ref is not None and page.elements[prev_ref].text == "Previous"
    assert collection.coverage["total"] == 4


def test_form_labels_and_legends(extract):
    page = extract("form")
    assert texts(page) == [
        "Email address", "Full name", "Referral code", "Password", "Search help",
        "Standard", "Express", "Subscribe to newsletter", "Age", "Comments", "Notes editor", "Create account",
    ]
    roles = {e.text: e.role for e in page.elements}
    assert roles["Email address"] == "textbox" and roles["Full name"] == "textbox"
    assert roles["Search help"] == "searchbox"
    assert roles["Standard"] == "radio" and roles["Subscribe to newsletter"] == "checkbox"
    assert roles["Age"] == "slider" and roles["Comments"] == "textbox" and roles["Notes editor"] == "textbox"
    assert roles["Create account"] == "button"
    assert "Create account" in one(page, "Email address").context  # form heading
    assert "Email address" not in one(page, "Email address").context  # own text removed
    assert "Shipping method" in one(page, "Standard").context
    assert "Shipping method" in one(page, "Express").context
    assert one(page, "Standard").abs_box[2] >= 40  # hidden input measured through its visible label
    assert all("hunter2" not in e.text for e in page.elements)  # password value never used
    assert "csrf" not in " ".join(texts(page)) and "not editable" not in texts(page)


def test_native_select(extract):
    page = extract("native_select")
    dest = one(page, "Destination")
    assert dest.role == "combobox" and dest.tag == "select"
    country = one(page, "Country")  # wrapping label, options excluded
    assert country.role == "combobox"
    assert one(page, "Confirm").role == "button"
    assert "Harbor Research" not in " ".join(texts(page))
    assert len(page.elements) == 3


def test_shadow_roots(extract):
    page = extract("shadow_root")
    assert texts(page) == [
        "Light button", "Shadow declarative", "Shadow link", "Shadow input", "Nested shadow", "After shadow",
    ]
    assert one(page, "Shadow link").href == "/shadow-link"
    assert "Card" in one(page, "Shadow declarative").context  # heading inside the shadow root
    assert one(page, "Shadow input").role == "textbox"
    assert "Closed shadow" not in texts(page)
    nested = one(page, "Nested shadow")
    assert nested.abs_box[2] > 0 and nested.in_viewport


def test_same_origin_iframe_offsets(extract, browser_page):
    page = extract("iframe_same_origin")
    assert texts(page) == ["Host button", "Frame button", "Frame link", "Frame far below"]
    first_frame = browser_page.locator("iframe").first.bounding_box()
    btn = browser_page.frame_locator("iframe").first.get_by_role("button", name="Frame button")
    expected = btn.bounding_box()  # page coordinates incl. frame offset
    got = one(page, "Frame button")
    assert got.abs_box[0] == pytest.approx(expected["x"], abs=1.5)
    assert got.abs_box[1] == pytest.approx(expected["y"], abs=1.5)
    assert got.abs_box[0] > first_frame["x"] + 5
    assert one(page, "Frame link").href == "/in-frame"
    far = one(page, "Frame far below")
    assert not far.in_viewport  # scrolled out of the frame's own viewport
    assert one(page, "Frame button").in_viewport
    assert "Sandboxed cross-origin" not in texts(page) and "Hidden frame button" not in texts(page)


def test_cross_origin_frame_is_skipped(extract):
    page = extract("isolated_frame")
    assert texts(page) == ["Host control"]


def test_hidden_elements_are_dropped(extract):
    page = extract("hidden")
    assert texts(page) == ["Visible button", "Free below", "Overlay passes through"]
    assert one(page, "Free below").in_viewport


def test_nested_interactive(extract):
    page = extract("nested")
    assert texts(page) == [
        "Button in same link", "Outer link Span button", "Clickable card Inner linkInner button",
        "Inner link", "Same-link widget",
    ]
    assert one(page, "Button in same link").role == "link"
    assert one(page, "Button in same link").href == "/same"
    assert "Span button" in one(page, "Outer link Span button").text
    assert one(page, "Inner link").href == "/inner-link"  # different target kept
    assert one(page, "Same-link widget").href == "/wrap"  # outer link wins over the inner widget
    assert not any(e.text == "Inner button" for e in page.elements)


def test_pointer_and_aria_roles(extract):
    page = extract("pointer")
    assert texts(page) == [
        "Pointer div", "Pointer span", "Nested pointer leaf", "Focusable div", "Tab one", "Check item",
        "Spin", "Tree node", "Dialog box", "Dark mode", "Click image", "Onclick span", "More info",
    ]
    roles = {e.text: e.role for e in page.elements}
    assert roles["Pointer div"] == "other" and roles["Focusable div"] == "other"
    assert roles["Tab one"] == "tab" and roles["Check item"] == "menuitem"
    assert roles["Spin"] == "textbox" and roles["Tree node"] == "option"
    assert roles["Dialog box"] == "other" and roles["Dark mode"] == "switch"
    assert roles["Click image"] == "image" and roles["More info"] == "button"
    assert "Negative tabindex" not in texts(page)
    assert not any("Pointer container" in t for t in texts(page))  # container with many children
    assert len([e for e in page.elements if "Nested pointer" in e.text]) == 1


def test_long_page_below_the_fold(extract):
    page = extract("long_page")
    assert page.doc_size[0] == 1280 and page.doc_size[1] > 6000
    assert texts(page) == ["Top button", "Deep link", "Bottom button"]
    top, deep, bottom = page.elements
    assert top.in_viewport and not deep.in_viewport and not bottom.in_viewport
    assert 3.5 < deep.box[1] < 4.5 and bottom.box[1] > 7
    assert deep.abs_box[1] == pytest.approx(deep.box[1] * 800, abs=0.5)
    assert deep.context == "Far below"  # heading of its own section
    assert bottom.context == "Top" and top.context == "Top"  # the section's heading is out of scope


def test_disabled_controls(extract):
    page = extract("disabled")
    enabled = {e.text: e.enabled for e in page.elements}
    assert enabled == {
        "Enabled button": True, "Disabled button": False, "Disabled input": False,
        "Fieldset input": False, "Aria disabled": False, "Disabled select": False,
    }
    assert "Locked" in one(page, "Fieldset input").context


def test_aria_labelledby(extract):
    page = extract("aria_labelledby")
    # An aria-label that shares no word with the visible label keeps both (generic labels such as
    # "Navigation subcategory" otherwise hide the name users read).
    assert texts(page) == ["Shipping address", "Shipping", "Fallback text", "Body (Explicit)", "Hidden label text"]
    assert one(page, "Shipping address").role == "button"


def test_page_from_raw_and_json_roundtrip(browser_page):
    browser_page.goto((FIXTURES / "form.html").as_uri())
    raw = browser_page.evaluate(DOM_JS)
    page = page_from_raw(raw, "u", "pid", "site")
    assert page.page_id == "pid" and page.site == "site" and page.title == "Sign up"
    assert Page.from_dict(page.to_dict()).elements == page.elements


def test_page_records_the_html_lang_attribute(browser_page):
    browser_page.set_content('<html lang="de-AT"><title>Hallo</title><body><a href="/x">Start</a></body></html>')
    page = extract_page_sync(browser_page)
    assert page.lang == "de-AT"
    assert Page.from_dict(page.to_dict()).lang == "de-AT"
    browser_page.set_content('<title>No lang</title><a href="/x">Start</a>')
    assert extract_page_sync(browser_page).lang == ""


def test_robust_and_fast(browser_page):
    html = "<title>Big</title>" + "".join(
        f'<div><a href="/p{i}">Link {i}</a><button>Btn {i}</button><span style="cursor:pointer">S{i}</span></div>'
        for i in range(1500)
    )
    browser_page.set_content(html)
    start = time.perf_counter()
    raw = browser_page.evaluate(DOM_JS)
    elapsed = time.perf_counter() - start
    assert len(raw["elements"]) == 3000
    assert elapsed < 1.5  # generous bound; typical pages take far less
    browser_page.set_content("")
    assert browser_page.evaluate(DOM_JS)["elements"] == []


def test_clipping_never_leaves_half_an_emoji(browser_page):
    browser_page.goto((FIXTURES / "emoji_cut.html").as_uri())
    raw = browser_page.evaluate(DOM_JS)  # before any Python-side cleaning
    assert [e["text"] for e in raw["elements"]] == ["a" * 79]  # the emoji straddles the 80-unit cut and is dropped whole
    raw["elements"][0]["text"].encode("utf-8")  # a lone surrogate would raise


def test_truncated_label_uses_title_and_context_keeps_later_mentions(extract):
    page = extract("truncated_titles")
    assert one(page, "A Study in Scarlet (Sherlock Holmes #1)").href == "/b/656"
    json = next(e for e in page.elements if e.text == "json")
    assert "Package json implements" in json.context
    nav = next(e for e in page.elements if e.href == "/tablets")
    assert nav.text == "Tablets (Navigation subcategory)"


def only_collection(page: Page):
    assert len(page.collections) == 1, [(c.kind, c.label, len(c.rows)) for c in page.collections]
    return page.collections[0]


def cell(row, column: str):
    found = [c for c in row.cells if c.column == column]
    assert len(found) == 1, f"column {column!r}: {row.cells}"
    return found[0]


def test_loading_grid_with_headers_but_no_rows_is_not_confirmed_empty(browser_page):
    browser_page.set_content("""
      <main><div class='data-grid-wrap'>
        <div class='admin__data-grid-loading-mask'>Loading…</div>
        <table class='data-grid'><thead><tr><th>ID</th><th>Customer</th></tr></thead><tbody></tbody></table>
      </div></main>
    """)
    page = extract_page_sync(browser_page)
    collection = page.collections[0]
    assert collection.coverage["state"] == "loading"
    assert collection.coverage["complete"] is False
    assert collection.coverage["total"] is None
    assert collection.rows == []

    browser_page.evaluate("() => document.querySelector('.admin__data-grid-loading-mask').remove()")
    page = extract_page_sync(browser_page)
    collection = page.collections[0]
    assert collection.coverage["state"] == "empty"
    assert collection.coverage["complete"] is True
    assert collection.coverage["total"] == 0


def test_loading_card_collection_reports_loading_not_complete(browser_page):
    items = "".join(
        f"<li class='product-item'><img src='x{i}.png' alt='Product {i}'><strong>Product {i}</strong>"
        f"<span class='price'>${i}.00</span><button>Add to Cart</button></li>"
        for i in range(1, 4)
    )
    browser_page.set_content(f"""
      <main><div class='data-grid-wrap'><div class='admin__data-grid-loading-mask'>Loading…</div>
      <ol class='product-items'>{items}</ol></div></main>
    """)
    page = extract_page_sync(browser_page)
    cards = [collection for collection in page.collections if collection.kind == "cards"]
    assert cards, [(collection.id, collection.kind, len(collection.rows)) for collection in page.collections]
    assert cards[0].coverage["state"] == "loading"
    assert cards[0].coverage["complete"] is False
    assert cards[0].coverage["total"] is None

    browser_page.evaluate("() => document.querySelector('.admin__data-grid-loading-mask').remove()")
    page = extract_page_sync(browser_page)
    cards = [collection for collection in page.collections if collection.kind == "cards"]
    assert cards[0].coverage["state"] == "loaded"
    assert cards[0].coverage["complete"] is True


def test_header_only_grid_with_advertised_total_is_incomplete_not_empty(browser_page):
    browser_page.set_content("""
      <main><div class='data-grid-wrap'><div>Items 1-20 of 308</div>
        <table class='data-grid'><thead><tr><th>ID</th><th>Customer</th></tr></thead><tbody></tbody></table>
      </div></main>
    """)
    page = extract_page_sync(browser_page)
    collection = page.collections[0]
    assert collection.rows == []
    assert collection.coverage["state"] == "loaded"
    assert collection.coverage["total"] == 308
    assert collection.coverage["complete"] is False


def test_review_collection_keeps_author_title_and_rating_together(extract):
    collection = only_collection(extract("collection_reviews"))
    assert collection.kind == "cards"
    assert [c["id"] for c in collection.columns] == ["title", "rating", "author", "date", "content"]
    got = [
        (cell(row, "title").text, cell(row, "author").text, cell(row, "rating").value, cell(row, "date").text)
        for row in collection.rows
    ]
    assert got == [
        ("Great headphones", "A. Lee", 4, "4/20/23"),
        ("Too tight", "B. Kim", 2, "4/21/23"),
        ("Good value", "C. Pat", 5, "4/22/23"),
    ]
    assert cell(collection.rows[0], "rating").state == {"percent": 80, "of": 5}
    assert cell(collection.rows[0], "content").text == "Battery lasts forever, even for $15 headphones."
    assert cell(collection.rows[0], "content").value is None


def test_product_grid_collection_has_source_keys_prices_ratings_and_pager(extract):
    page = extract("collection_products")
    collection = only_collection(page)
    assert collection.kind == "cards"
    assert [row.key for row in collection.rows] == ["101", "102", "103"]
    assert all(row.key_quality == "source_id" for row in collection.rows)
    assert cell(collection.rows[0], "title").href == "/alpha.html"
    assert cell(collection.rows[0], "price").value == 21.9
    assert "rating" not in [c.column for c in collection.rows[0].cells]
    assert cell(collection.rows[1], "rating").value == 2.65
    assert cell(collection.rows[2], "rating").value == 4
    assert collection.coverage == {"seen": 3, "total": 45, "complete": False, "state": "loaded"}
    assert collection.pager["next_ref"] in {e.id for e in page.elements}
    assert page.elements[collection.pager["next_ref"]].text == "Next"


def test_admin_grid_collection_preserves_headers_checkbox_state_and_coverage(extract):
    page = extract("collection_admin_grid")
    collection = only_collection(page)
    assert collection.kind == "grid"
    assert [c["id"] for c in collection.columns] == ["select", "identity-id", "identity-customer", "total", "status", "action"]
    assert [row.key for row in collection.rows] == ["17", "225"]
    assert all(row.key_quality == "source_id" for row in collection.rows)
    first, second = collection.rows
    assert cell(first, "select").state["checked"] is False
    assert cell(second, "select").state["checked"] is True
    assert cell(first, "identity-id").text == "000000017"
    assert cell(first, "identity-customer").text == "Adam Garcia"
    assert cell(first, "total").value == 112
    assert cell(first, "action").href == "/admin/sales/order/view/order_id/17/"
    assert collection.coverage == {"seen": 2, "total": 308, "complete": False, "state": "loaded"}
    assert collection.pager["next_ref"] in {e.id for e in page.elements}
    assert collection.pager["prev_ref"] is None


def test_aria_grid_collection_uses_roles_and_live_checked_state(extract):
    collection = only_collection(extract("collection_aria_grid"))
    assert collection.kind == "grid"
    assert [c["id"] for c in collection.columns] == ["name", "selected", "open"]
    assert [cell(row, "name").text for row in collection.rows] == ["Ada", "Grace"]
    assert cell(collection.rows[0], "selected").state["checked"] is True
    assert cell(collection.rows[1], "selected").state["checked"] is False
    assert [row.key_quality for row in collection.rows] == ["href", "href"]


def test_review_edit_star_radios_use_checked_ordinal_not_database_value(extract):
    page = extract("collection_review_edit")
    collection = only_collection(page)
    rows = {cell(row, "title").text: row for row in collection.rows}
    assert cell(rows["Quality"], "rating").value == 4
    assert cell(rows["Quality"], "rating").state == {"checked_of": [4, 5]}
    assert cell(rows["Price"], "rating").value == 5
    assert "rating" not in [c.column for c in rows["Value"].cells]
    q4 = next(e for e in page.elements if e.group == "ratings[1]" and e.checked is True)
    assert q4.value == "19"  # the control value is preserved separately from the parsed ordinal


def test_adversarial_cards_stay_distinct_float_detaches_layout_table_and_password(extract):
    page = extract("collection_adversarial")
    collection = only_collection(page)
    assert collection.kind == "cards"
    assert len(collection.rows) == 3
    assert len({row.key for row in collection.rows}) == 3
    assert all(row.key_quality == "position" for row in collection.rows)
    assert all(cell(row, "title").text == "Same order" for row in collection.rows)
    assert all(cell(row, "price").value == 10 for row in collection.rows)
    assert "42" not in {c.text for row in collection.rows for c in row.cells}
    assert 42 not in {c.value for row in collection.rows for c in row.cells}
    password = one(page, "Password")
    assert password.value is None
    assert "hunter2" not in str(page.to_dict())


def test_collections_roundtrip_through_page_json(extract):
    page = extract("collection_products")
    assert Page.from_dict(page.to_dict()).collections == page.collections


def test_final_card_page_with_pager_evidence_keeps_two_structured_rows(extract):
    page = extract("collection_review_final_page")
    collection = only_collection(page)
    assert collection.kind == "cards"
    assert len(collection.rows) == 2
    assert [cell(row, "author").text for row in collection.rows] == ["D. Fox", "E. Roe"]
    assert [cell(row, "rating").value for row in collection.rows] == [4, 1]
    assert {row.key_quality for row in collection.rows} == {"position"}
    assert collection.pager["prev_ref"] in {element.id for element in page.elements}
    assert collection.coverage["complete"] is True


def test_semantic_lists_extract_definitions_key_values_and_links_without_chrome(extract):
    page = extract("collection_definition_lists")
    collections = {collection.label: collection for collection in page.collections}
    assert set(collections) == {"Specifications", "Resources", "Facts", "States"}
    assert "Navigation" not in collections
    assert all(collection.kind == "list" for collection in collections.values())

    specifications = collections["Specifications"]
    assert [cell(row, "term").text for row in specifications.rows] == ["Color", "Size", "Dimensions", "Manual"]
    assert cell(specifications.rows[0], "description").text == "Green"
    assert cell(specifications.rows[1], "description").text == "55 cm\nWidth 20 cm"
    assert cell(specifications.rows[1], "description").value is None
    assert cell(specifications.rows[2], "description").text == "55 cm\nWidth 20 cm"
    manual = cell(specifications.rows[3], "description")
    assert manual.text == "Read manual" and manual.href == "/manual"
    assert all("Hidden" not in c.text for row in specifications.rows for c in row.cells)
    assert all("Orphaned" not in c.text for row in specifications.rows for c in row.cells)

    resources = collections["Resources"]
    assert [cell(row, "link").text for row in resources.rows] == ["Guide", "Support"]
    assert [cell(row, "link").href for row in resources.rows] == ["/guide", "/support"]
    assert not any(cell(row, "link").href.startswith("/nav-") for row in resources.rows)

    facts = collections["Facts"]
    assert [(cell(row, "label").text, cell(row, "value").text) for row in facts.rows] == [
        ("Material", "Steel"), ("Weight", "2 kg"),
    ]
    assert cell(facts.rows[1], "value").value == 2
    assert cell(facts.rows[1], "value").unit == "kg"

    states = collections["States"]
    assert [(cell(row, "label").text, cell(row, "value").text) for row in states.rows] == [
        ("Status", "Active"), ("Mode", "Enabled"),
    ]
    assert all(collection.coverage["complete"] and collection.coverage["seen"] == len(collection.rows)
               for collection in collections.values())


def test_grouped_table_sections_repeated_headers_and_row_keyed_tables(extract):
    page = extract("collection_grouped_table")
    collections = {collection.label: collection for collection in page.collections}
    inventory = collections["Inventory"]
    assert inventory.kind == "table"
    assert [c["id"] for c in inventory.columns] == ["name", "section", "value", "section-2"]
    assert len(inventory.rows) == 4
    section_of = [
        next((c.text for c in row.cells if c.column == "section-2"), "")
        for row in inventory.rows
    ]
    assert section_of == ["Finished goods", "Fragile", "Fragile", ""]
    assert [cell(row, "name").text for row in inventory.rows] == ["Chair", "Vase", "Plate", "Loose part"]
    assert all(cell(row, "name").text not in {"Name", "Fragile", "Finished goods"} for row in inventory.rows)

    keyed = collections["Row keyed details"]
    assert keyed.kind == "key_value"
    assert [(cell(row, "field").text, cell(row, "value").text) for row in keyed.rows] == [
        ("Material", "Steel"), ("Weight", "2 kg"),
    ]

    standard = collections["Actual two column"]
    assert standard.kind == "table"
    assert [c["id"] for c in standard.columns] == ["name", "value"]
    assert [cell(row, "name").text for row in standard.rows] == ["Alpha", "Beta"]


def test_multilevel_headers_keep_explicit_top_group_and_full_paths(extract):
    collection = only_collection(extract("collection_multilevel_headers"))
    assert [c["id"] for c in collection.columns] == [
        "sample-name", "sample-measures-mass-metric-kg", "sample-measures-mass-metric-g",
        "sample-measures-dimensions", "sample-owner", "sample-owner-2", "sample-softhyphen",
    ]
    assert [c["label"] for c in collection.columns] == [
        "Sample / Name", "Sample / Measures / Mass / Metric / kg", "Sample / Measures / Mass / Metric / g",
        "Sample / Measures / Dimensions", "Sample / Owner", "Sample / Owner", "Sample / Softhyphen",
    ]
    first = collection.rows[0]
    assert cell(first, "sample-name").text == "Alpha"
    assert cell(first, "sample-measures-mass-metric-kg").value == 2
    assert cell(first, "sample-measures-mass-metric-g").value == 2000
    assert cell(first, "sample-measures-dimensions").text == "10 cm"
    assert cell(first, "sample-owner").text == "Ada"
    assert cell(first, "sample-owner-2").text == "Ada"


class CaptureAdapter:
    name = "web"
    capabilities = {}
    capability_notes = {}

    def __init__(self, page):
        self.page = page

    def list_surfaces(self):
        return [{"id": "web-1", "kind": "browser", "title": self.page.title, "url": self.page.url, "active": True}]

    def extract(self, surface):
        return self.page

    def close(self):
        return None


def test_unnamed_columns_roundtrip_and_read_rows_population_metadata(extract):
    page = extract("collection_unnamed_headers")
    mixed = next(collection for collection in page.collections if collection.label == "Mixed headings")
    columns = mixed.columns
    assert [c["id"] for c in columns] == ["c1", "c2", "identifier", "c4"]
    assert [c["label"] for c in columns] == ["", "***", "Identifier", ""]
    assert [c.get("unnamed") for c in columns] == [True, None, None, True]

    headerless = next(collection for collection in page.collections if collection.label == "Headerless values")
    assert [c["id"] for c in headerless.columns] == ["c1", "c2"]
    assert all(c.get("unnamed") is True for c in headerless.columns)
    one_named = next(collection for collection in page.collections if collection.label == "One named column")
    assert one_named.columns == [{"id": "c1", "label": "", "unnamed": True}, {"id": "name", "label": "Name"}]
    assert cell(one_named.rows[0], "c1").state["checked"] is True
    roundtripped = Page.from_dict(page.to_dict())
    assert roundtripped.collections == page.collections

    from grounder_tool.server.core import GrounderCore

    core = GrounderCore(CaptureAdapter(page))
    try:
        out = core.read_rows("Headerless values", scope="visible", detail="full")
    finally:
        core.close()
    assert "error" not in out, out
    fields = out["data"]["population"]["fields"]
    assert [field["id"] for field in fields] == ["c1", "c2"]
    assert [field.get("unnamed") for field in fields] == [True, True]
