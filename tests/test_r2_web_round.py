"""Round-2 web fixes: totals footers, find ranking, run errors, done checks, traversal coverage."""

from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def browser_page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        yield page
        browser.close()


def _extract(browser_page, name):
    from grounder.extract.web import extract_page_sync

    browser_page.goto((FIXTURES / f"{name}.html").as_uri())
    return extract_page_sync(browser_page)


def test_plain_td_footer_of_label_value_table_is_reachable(browser_page):
    page = _extract(browser_page, "r2_totals_td_footer")
    texts = {
        cell.text: next((c.text for c in row.cells if c.column == "value"), None)
        for collection in page.collections if collection.kind == "key_value"
        for row in collection.rows for cell in row.cells if cell.column == "field"
    }
    assert texts.get("Grand Total") == "$36.39"
    # A multi-column data table's footer is not turned into label/value rows.
    assert "Total" not in texts


def _totals_page():
    from grounder.records import Cell, Collection, Page, Row

    rows = [
        Row("shipping-information", cells=[Cell("field", "Shipping Information"), Cell("value", "Flat Rate - Fixed Total Shipping Charges: $5.00")]),
        Row("tax", cells=[Cell("field", "Tax"), Cell("value", "$2.39")]),
    ]
    page = Page("p1", "http://shop.test/invoice/1", "t", "Invoice", [1280, 800], [1280, 800], [], collections=[
        Collection("kv-1", "key_value", "Payment & Shipping", [{"id": "field", "label": "Field"}, {"id": "value", "label": "Value"}], rows,
                   {"seen": 2, "total": 2, "complete": True}),
    ])
    page.hidden_navigation = [{"label": "Order Total", "path": ["Reports", "Customers", "Order Total"], "href": "/reports/total/"}]
    return page


def test_hidden_menu_item_with_partial_match_ranks_below_visible_rows():
    from grounder_tool.server.find_text import find_text_data
    from grounder_tool.server.refs import SurfaceState

    out = find_text_data(SurfaceState("web-1", "web", "web"), _totals_page(), "Grand Total", 5)
    assert out["matches"], out
    assert out["matches"][0]["type"] == "row"
    hidden = [item for item in out["matches"] if item.get("hidden")]
    assert hidden and out["matches"].index(hidden[0]) > 0


def test_hidden_menu_item_with_full_match_keeps_its_rank():
    from grounder_tool.server.find_text import find_text_data
    from grounder_tool.server.refs import SurfaceState

    out = find_text_data(SurfaceState("web-1", "web", "web"), _totals_page(), "Order Total", 5)
    assert out["matches"][0].get("hidden") is True


def test_run_undefined_function_error_lists_available_functions():
    from grounder_tool.server.code_mode import _script_error

    script = "const r = await evaluate(() => 1);\nreturn r;"
    out = _script_error("'evaluate' is not defined", script)
    assert "page.evaluate" in out["message"] and "rows" in out["message"]
    assert "\n" not in out["available_functions"]
    assert "page.evaluate(" in out["corrected_example"]


# ---- D / E: done checks -------------------------------------------------------------------------

class _StaticWeb:
    name = "static"
    capabilities = {"extract": True}
    capability_notes = {}

    def __init__(self, page):
        self.page = page

    def list_surfaces(self):
        return [{"id": "s", "kind": "web", "title": self.page.title, "url": self.page.url, "active": True}]

    def extract(self, surface):
        return self.page

    def close(self):
        pass


def _admin_page():
    from grounder.records import Page

    page = Page("p", "http://admin.test/design/config/", "x", "Design Configuration", [800, 600], [800, 600], [])
    page.hidden_navigation = [
        {"label": "Themes", "path": ["Content", "Design", "Themes"], "href": "/design/theme/"},
        {"label": "Configuration", "path": ["Content", "Design", "Configuration"], "href": "/design/config/"},
        {"label": "Orders", "path": ["Sales", "Orders"], "href": "/sales/order/"},
    ]
    return page


def _nav(status, details=None, data=None):
    return {"task_type": "NAVIGATE", "status": status, "retrieved_data": data, "error_details": details}


def test_navigation_not_found_lists_unopened_menu_entries_once():
    from grounder_tool.server.core import GrounderCore

    core = GrounderCore(_StaticWeb(_admin_page()))
    try:
        core.snapshot("s")
        value = _nav("NOT_FOUND_ERROR", "No page for the blank theme settings exists; only the configuration grid.")
        first = core.done({"answered": value})
        assert first["data"]["acknowledged"] is False
        issue = first["data"]["check"]["issues"][0]
        assert issue["kind"] == "navigation_not_found"
        paths = [item["path"] for item in issue["menu_entries"]]
        assert paths[0] == "Content > Design > Themes"
        assert all("Configuration" not in path for path in paths)  # the page on screen is not suggested
        assert "Sales > Orders" not in paths  # no shared word
        second = core.done({"answered": value})
        assert second["data"]["acknowledged"] is True
    finally:
        core.close()


@pytest.mark.parametrize("value", [
    _nav("NOT_FOUND_ERROR", "Nothing related on this site."),  # no shared word
    {"task_type": "RETRIEVE", "status": "NOT_FOUND_ERROR", "retrieved_data": None, "error_details": "No theme reviews"},
    _nav("SUCCESS"),
])
def test_navigation_not_found_stays_quiet_otherwise(value):
    from grounder_tool.server.core import GrounderCore

    core = GrounderCore(_StaticWeb(_admin_page()))
    try:
        core.snapshot("s")
        out = core.done({"answered": value})
        assert out["data"]["acknowledged"] is True
    finally:
        core.close()


def test_label_only_navigation_outcome_has_no_ungrounded_warning():
    from grounder_tool.server.core import GrounderCore
    from grounder.records import Page

    page = Page("p", "http://shop.test/item-1.html", "x", "Item 1", [800, 600], [800, 600], [])
    core = GrounderCore(_StaticWeb(page))
    try:
        core.snapshot("s")
        out = core.done({"answered": _nav("SUCCESS")}, check=True)
        assert out["data"]["acknowledged"] is True
        assert "warnings" not in out["data"].get("check", {})
    finally:
        core.close()


def test_retrieved_values_still_get_ungrounded_warning():
    from grounder_tool.server.core import GrounderCore
    from grounder.records import Page

    page = Page("p", "http://shop.test/item-1.html", "x", "Item 1", [800, 600], [800, 600], [])
    core = GrounderCore(_StaticWeb(page))
    try:
        core.snapshot("s")
        value = {"task_type": "RETRIEVE", "status": "SUCCESS", "retrieved_data": ["Blue Widget 42"], "error_details": None}
        out = core.done({"answered": value}, check=True)
        kinds = [item["kind"] for item in out["data"]["check"].get("warnings", [])]
        assert "ungrounded_answer" in kinds
    finally:
        core.close()


# ---- F: traversal coverage -------------------------------------------------------------------------

def _grid_rows(names, quality="position"):
    from grounder.records import Cell, Row

    return [Row(f"row-{index}", key_quality=quality, cells=[Cell("customer", name), Cell("total", "1")]) for index, name in enumerate(names)]


def _grid(rows, *, total, next_ref=None, prev_ref=None, limiter=None):
    from grounder.records import Collection, Element, Page

    elements = [Element(0, "button", "Next", node_id="next", source="dom"), Element(1, "button", "Previous", node_id="prev", source="dom")]
    pager = {}
    if next_ref is not None:
        pager["next_ref"] = next_ref
    if prev_ref is not None:
        pager["prev_ref"] = prev_ref
    if limiter is not None:
        pager["limiter"] = limiter
    collection = Collection(
        id="grid-1", kind="grid", label="Reviews",
        columns=[{"id": "customer", "label": "Customer"}, {"id": "total", "label": "Total"}],
        rows=rows, coverage={"seen": len(rows), "total": total, "complete": False}, pager=pager,
    )
    return Page("p", "http://x/list", "test", "List", [800, 600], [800, 600], elements, collections=[collection])


class _Pager:
    name = "scripted"
    capabilities = {"extract": True, "click": True, "wait": True, "open_url": False}
    capability_notes = {}

    def __init__(self, pages, index=0, hide_prev_extracts=8):
        self.pages, self.index, self.extracts, self.hide_prev_extracts = pages, index, 0, hide_prev_extracts

    def list_surfaces(self):
        return [{"id": "s-1", "kind": "test", "title": "Scripted", "active": True}]

    def supported_operations(self):
        return sorted(k for k, v in self.capabilities.items() if v)

    def open(self, target, disposition="current"):
        return "s-1"

    def extract(self, surface):
        from dataclasses import replace

        self.extracts += 1
        page = self.pages[self.index]
        if self.extracts <= self.hide_prev_extracts:
            collection = page.collections[0]
            pager = {key: value for key, value in (collection.pager or {}).items() if key != "prev_ref"}
            elements = [element for element in page.elements if element.node_id != "prev"]
            page = replace(page, elements=elements, collections=[replace(collection, pager=pager)])
        return page

    def body_text(self, surface):
        return ""

    def resolve(self, surface, node_id):
        return {"enabled": True, "modal_owner": True, "visible": True}

    def dispatch(self, surface, action, node_id=None):
        self.index = max(self.index - 1, 0) if node_id == "prev" else min(self.index + 1, len(self.pages) - 1)
        return {"before": {}, "after": {}}

    def close(self):
        pass


def _query(adapter):
    from grounder_tool.server.core import GrounderCore

    core = GrounderCore(adapter)
    try:
        return core.query("s-1", "grid-1", columns=["customer"], scope="traverse", max_pages=5, detail="full")
    finally:
        core.close()


def test_overlapping_pages_report_incomplete_coverage_and_page_size_hint():
    limiter = {"ref": None, "label": "Items per page", "page_size": 3}
    first = _grid(_grid_rows(["Ann", "Bob", "Cy"]), total=None, next_ref=0, limiter=limiter)
    second = _grid(_grid_rows(["Bob", "Cy"]), total=None, prev_ref=1, limiter=limiter)
    result = _query(_Pager([first, second]))
    coverage = result["data"]["coverage"]
    assert coverage["overlap_rows"] == 2
    assert coverage["complete"] is False
    assert coverage["seen"] == 3
    assert "page size" in coverage["coverage_note"]


def test_overlapping_pages_without_a_page_size_control_stay_complete_without_a_hint():
    # A review pager that re-shows its last rows offers nothing to change: the end evidence decides and no hint
    # sends the caller hunting for a control that does not exist.
    first = _grid(_grid_rows(["Ann", "Bob", "Cy"]), total=None, next_ref=0)
    second = _grid(_grid_rows(["Bob", "Cy"]), total=None, prev_ref=1)
    coverage = _query(_Pager([first, second]))["data"]["coverage"]
    assert coverage["overlap_rows"] == 2
    assert coverage["complete"] is True
    assert coverage["seen"] == 3
    assert "coverage_note" not in coverage


def test_distinct_pages_stay_complete():
    first = _grid(_grid_rows(["Ann", "Bob"]), total=4, next_ref=0)
    second = _grid(_grid_rows(["Cy", "Dee"]), total=4, prev_ref=1)
    coverage = _query(_Pager([first, second]))["data"]["coverage"]
    assert coverage["complete"] is True and "overlap_rows" not in coverage


def test_pager_missing_from_one_extraction_is_found_again():
    names = [["Ann", "Bob"], ["Cy", "Dee"], ["Eve", "Fay"]]
    pages = []
    for index, group in enumerate(names):
        rows = _grid_rows(group, "source_id")
        for offset, row in enumerate(rows):
            row.key = f"k{index}{offset}"
        pages.append(_grid(rows, total=6, next_ref=0 if index < 2 else None, prev_ref=1 if index else None))

    class Flaky(_Pager):
        hidden_once = False

        def extract(self, surface):
            from dataclasses import replace

            page = super().extract(surface)
            if self.index == 1 and not self.hidden_once:
                self.hidden_once = True
                collection = page.collections[0]
                page = replace(page, collections=[replace(collection, pager={"prev_ref": 1})])
            return page

    coverage = _query(Flaky(pages))["data"]["coverage"]
    assert coverage["seen"] == 6, coverage
    assert coverage["complete"] is True


# ---- C: ranking by an attribute the listing does not show ----------------------------------------

@pytest.mark.parametrize("intent, fields, expected", [
    ("open the most recent controller released in 2021", ["Title", "Price"], "date"),
    ("the newest order", ["Order", "Date", "Total"], None),
    ("best storage for 31 cards", ["Title", "Price"], "storage"),
    ("largest capacity tent", ["Title", "Capacity"], None),
    ("highest rated mouse", ["Title", "Rating"], None),
    ("most expensive item", ["Title", "Price"], None),
    ("blue cotton blanket", ["Title", "Price"], None),
])
def test_rank_attribute_term(intent, fields, expected):
    from grounder_tool.server.linked_reads import rank_attribute_term

    assert rank_attribute_term(intent, fields) == expected


def _listing_page():
    from grounder.records import Cell, Collection, Page, Row

    rows = [Row(f"r{i}", cells=[Cell("title", f"Controller {i}", href=f"/controller-{i}.html"), Cell("price", f"${i}.00")]) for i in range(10)]
    return Page("p", "http://shop.test/search?q=controller", "x", "Search results for: controller", [800, 600], [800, 600], [], collections=[
        Collection("cards-1", "cards", "Products", [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}], rows,
                   {"seen": 10, "total": 30, "complete": False}),
    ])


def test_rank_linked_hint_points_at_a_linked_read_over_candidates():
    from grounder_tool.server.linked_reads import rank_linked_hint

    page = _listing_page()
    hint = rank_linked_hint(page, page.collections[0], "Products", "most recent controller")
    assert hint["call"] == {"tool": "read_rows", "arguments": {"collection": "Products", "linked": "date"}}
    assert rank_linked_hint(page, page.collections[0], "Products", "cheapest controller") is None


def test_find_with_ranking_subgoal_carries_rank_hint():
    from grounder_tool.server.core import GrounderCore

    core = GrounderCore(_StaticWeb(_listing_page()))
    try:
        core.snapshot("s")
        out = core.find_text("Controller", subgoal="most recent controller")
        assert out["data"]["rank_hint"]["call"]["arguments"]["linked"] == "date"
        plain = core.find_text("Controller")
        assert "rank_hint" not in plain["data"]
    finally:
        core.close()


def test_checked_navigation_outcome_on_listing_mentions_linked_reads():
    from grounder_tool.server.core import GrounderCore

    core = GrounderCore(_StaticWeb(_listing_page()))
    try:
        core.snapshot("s")
        # The live done no longer spends a round trip on the confirm; the opt-in issue still names linked reads.
        assert core.done({"answered": _nav("SUCCESS")}, check=True)["data"]["acknowledged"] is True
    finally:
        core.close()
    from grounder_tool.server.done_check import final_page_confirm_issue

    issue = final_page_confirm_issue({"type": "answered", "value": _nav("SUCCESS")}, _listing_page())
    assert issue is not None and "linked=" in issue["detail"]


def test_read_rows_with_ranking_subgoal_carries_rank_hint():
    from grounder_tool.server.core import GrounderCore

    core = GrounderCore(_StaticWeb(_listing_page()))
    try:
        core.snapshot("s")
        out = core.read_rows("Products", subgoal="most recent controller")
        assert "error" not in out, out
        assert out["data"]["rank_hint"]["call"]["arguments"] == {"collection": "Products", "linked": "date"}
        assert "rank_hint" not in core.read_rows("Products")["data"]
    finally:
        core.close()


# ---- G: tie note ----------------------------------------------------------------------------------

def test_rank_tie_note_shows_distinct_value_ranks():
    from grounder_tool.server.query_api import rank_tie_note

    rows = [["a", 9], ["b", 8], ["c", 8], ["d", 7], ["e", 6], ["f", 5], ["g", 5]]
    note = rank_tie_note(rows, ["email", "n"], "SELECT email, COUNT(*) AS n FROM c1 GROUP BY email ORDER BY n DESC")
    assert note["column"] == "n"
    assert note["distinct_ranks"][1] == {"rank": 2, "value": 8, "rows": "2-3"}
    assert note["distinct_ranks"][4] == {"rank": 5, "value": 5, "rows": "6-7"}


@pytest.mark.parametrize("rows, sql", [
    ([["a", 3], ["b", 2], ["c", 1]], "SELECT e, n FROM c1 ORDER BY n DESC"),  # no ties
    ([["a", 3], ["b", 3]], "SELECT e, n FROM c1"),  # unordered
    ([["a", 1], ["b", 3], ["c", 1]], "SELECT e, n FROM c1 ORDER BY e"),  # numeric column not monotonic
])
def test_rank_tie_note_stays_quiet(rows, sql):
    from grounder_tool.server.query_api import rank_tie_note

    assert rank_tie_note(rows, ["e", "n"], sql) is None
