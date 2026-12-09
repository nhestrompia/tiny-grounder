from __future__ import annotations

import copy
from pathlib import Path

import pytest

from grounder.extract.web import extract_page_sync
from grounder.records import Page
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.destination_match import DiscoveredPath, choose_path_match
from grounder_tool.server.done_check import EvidenceIndex, done_check_payload
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.receipts import compact_act_receipt
from grounder_tool.server.refs import SurfaceState, commit_page
from grounder_tool.server.semantic import NavigationEdge, canonical_navigation_hint, view_control_state
from grounder_tool.server.snapshot import compact_post_state, snapshot_data

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def browser_page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        yield page
        browser.close()


@pytest.fixture
def extract_fixture(browser_page):
    def run(name: str) -> Page:
        browser_page.goto((FIXTURES / f"{name}.html").as_uri())
        return extract_page_sync(browser_page)

    return run


@pytest.fixture
def extract_html(browser_page):
    def run(html: str) -> Page:
        browser_page.set_content(html)
        return extract_page_sync(browser_page)

    return run


def state_for(page: Page) -> SurfaceState:
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    return state


def nav_entry(data: dict, label: str) -> dict:
    return next(item for item in data.get("navigation", []) if item.get("label") == label)


def test_hover_menu_hidden_leaves_are_exposed_as_openable_hierarchy(extract_fixture):
    page = extract_fixture("navigation_hover_menu")
    state = state_for(page)
    snap = snapshot_data(state, page, budget=1200)
    tents = nav_entry(snap, "Tents")
    assert tents["openable"] == "Shop > Outdoors > Tents"
    assert tents["hidden"] is True
    assert not tents.get("ref")
    assert tents["next_call"] == {"tool": "open", "arguments": {"destination": "Shop > Outdoors > Tents"}}

    found = find_text_data(state, page, "Tents", 4)
    assert found["status"] == "ok"
    match = next(item for item in found["matches"] if item["type"] == "navigation" and item["text"] == "Tents")
    assert match["path"] == ["Shop", "Outdoors", "Tents"]
    assert match["hidden"] is True
    assert match["call"] == {"tool": "open", "arguments": {"destination": "Shop > Outdoors > Tents"}}


def test_mega_menu_hidden_leaves_use_full_parent_path_without_duplicate_sidebar_entries(extract_fixture):
    page = extract_fixture("navigation_mega_menu")
    state = state_for(page)
    snap = snapshot_data(state, page, budget=1400)
    lighting = nav_entry(snap, "Lighting")
    assert lighting["openable"] == "Collections > Home > Lighting"
    assert lighting["hidden"] is True
    office = nav_entry(snap, "Office")
    assert office["openable"] == "Collections > Office"
    assert lighting["next_call"]["arguments"]["destination"] == "Collections > Home > Lighting"

    duplicate = extract_fixture("navigation_duplicate_sidebar")
    duplicate_state = state_for(duplicate)
    duplicate_snap = snapshot_data(duplicate_state, duplicate, budget=1200)
    lighting_entries = [item for item in duplicate_snap["navigation"] if item.get("label") == "Lighting"]
    assert len(lighting_entries) == 1
    assert lighting_entries[0].get("hidden") is not True
    assert lighting_entries[0].get("ref")


def test_nested_list_menu_paths_follow_list_containers_not_siblings(extract_fixture):
    page = extract_fixture("navigation_nested_list")
    state = state_for(page)
    floss = find_text_data(state, page, "Dental Floss", 5)
    match = next(item for item in floss["matches"] if item["type"] == "navigation")
    assert match["path"] == ["Beauty & Personal Care", "Oral Care", "Dental Floss & Picks"]
    manual = find_text_data(state, page, "Manual Brushes", 5)
    match = next(item for item in manual["matches"] if item["type"] == "navigation")
    assert match["path"] == [
        "Beauty & Personal Care",
        "Oral Care",
        "Toothbrushes & Accessories",
        "Manual Brushes",
    ]


def test_breadth_first_hidden_collection_reaches_last_top_level_depth_two_item(extract_html):
    parts = ["<!doctype html><title>Wide nav</title><nav><ul>"]
    for top in range(10):
        parts.append(f'<li><button>Category {top}</button><ul style="display:none">')
        for group in range(18):
            parts.append(f'<li><a href="/c{top}/g{group}">Group {top}-{group}</a><ul>')
            label = "Target Leaf" if top == 9 and group == 17 else f"Leaf {top}-{group}"
            parts.append(f'<li><a href="/c{top}/g{group}/leaf">{label}</a>')
            if top == 0 and group == 0:
                parts.append("<ul>")
                for deep in range(250):
                    parts.append(f'<li><a href="/c0/g0/deep{deep}">Deep {deep}</a></li>')
                parts.append("</ul>")
            parts.append("</li></ul></li>")
        parts.append("</ul></li>")
    parts.append("</ul></nav><main>wide</main>")
    page = extract_html("".join(parts))
    state = state_for(page)
    found = find_text_data(state, page, "Target Leaf", 5)
    assert found["status"] == "ok"
    match = next(item for item in found["matches"] if item["type"] == "navigation" and item["text"] == "Target Leaf")
    assert match["path"] == ["Category 9", "Group 9-17", "Target Leaf"]


def test_canonical_hint_suppressed_for_parent_breadcrumb_product_suffix_and_refined_routes(extract_fixture):
    page = extract_fixture("canonical_catalog")
    correct = copy.copy(page)
    correct.url = "http://shop.test/electronics/headphones.html"
    assert canonical_navigation_hint(correct, state_for(correct)) is None

    filtered = copy.copy(page)
    filtered.url = "http://shop.test/electronics/headphones.html?color=black&sort=price"
    assert canonical_navigation_hint(filtered, state_for(filtered)) is None

    admin_filtered = copy.copy(page)
    admin_filtered.url = "http://shop.test/electronics/headphones/filter/Y29sb3I9YmxhY2s/"
    assert canonical_navigation_hint(admin_filtered, state_for(admin_filtered)) is None

    product = copy.copy(page)
    product.title = "H2 Wireless Headphones"
    product.url = "http://shop.test/products/p37292.html"
    assert canonical_navigation_hint(product, state_for(product)) is None


def test_nonsearch_page_has_no_canonical_hint_or_done_block(extract_fixture):
    page = extract_fixture("navigation_duplicate_sidebar")
    page = copy.copy(page)
    page.url = "http://shop.test/lighting"
    state = state_for(page)
    assert canonical_navigation_hint(page, state) is None
    payload = done_check_payload(
        {"type": "done", "reason": "Finished."},
        page,
        state,
        EvidenceIndex(),
    )
    assert payload == {"ok": True}


def test_admin_nested_menu_paths_use_noninteractive_group_titles(extract_fixture):
    page = extract_fixture("navigation_admin_nested")
    state = state_for(page)
    found = find_text_data(state, page, "Orders", 8)
    matches = [item for item in found["matches"] if item["type"] == "navigation" and item["text"] == "Orders"]
    paths = {tuple(item["path"]) for item in matches}
    assert ("Sales", "Operations", "Orders") in paths
    assert ("Reports", "Sales", "Orders") in paths


def test_sales_orders_path_match_prefers_top_level_branch_over_report_suffix():
    def edge(label: str, path: tuple[str, ...], href: str) -> NavigationEdge:
        return NavigationEdge(-1, "", label, label.casefold(), "link", "a", path[:-1], href, kind="menu", hidden=True)

    entries = [
        DiscoveredPath(("Sales", "Operations", "Orders"), edge("Orders", ("Sales", "Operations", "Orders"), "/admin/sales/order/")),
        DiscoveredPath(("Reports", "Sales", "Orders"), edge("Orders", ("Reports", "Sales", "Orders"), "/admin/reports/report_sales/sales/")),
    ]
    match, _candidates = choose_path_match(("Sales", "Orders"), entries)
    assert match is not None
    assert match.path == ("Sales", "Operations", "Orders")
    assert match.edge.href == "/admin/sales/order/"


def test_canonical_hint_not_emitted_for_nonsearch_admin_grid_terminal_word(extract_fixture):
    page = extract_fixture("admin_product_grid")
    page = copy.copy(page)
    page.url = "http://admin.test/x/catalog/product/"
    assert canonical_navigation_hint(page, state_for(page)) is None


def test_sort_dropdown_selected_direction_is_reported_in_view_state(extract_fixture):
    page = extract_fixture("sort_dropdown")
    state = state_for(page)
    view = view_control_state(page, state)
    assert view["sort"] == {"field": "price", "direction": "desc"}
    post = compact_post_state(state, page)
    assert post["view_state"]["sort"] == {"field": "price", "direction": "desc"}


class FixtureOpenAdapter:
    name = "web"
    capabilities = {"extract": True, "open_url": True}
    capability_notes = {}
    settled_after_open = True

    def __init__(self, page: Page) -> None:
        self.template = page
        self.page = copy.copy(page)

    def list_surfaces(self):
        return [{"id": "s", "kind": "web", "title": self.page.title, "active": True, "url": self.page.url}]

    def open(self, target, disposition="current"):
        self.page = copy.copy(self.template)
        self.page.url = target
        return "s"

    def extract(self, surface):
        return self.page

    def resolve(self, surface, node_id):
        return {"enabled": True, "modal_owner": True, "visible": True}

    def close(self):
        pass


def test_checked_filter_control_is_reported_in_view_state(extract_fixture):
    page = extract_fixture("filter_checkbox")
    state = state_for(page)
    view = view_control_state(page, state)
    assert view["filters"][0]["field"] == "Color"
    assert view["filters"][0]["label"] == "Red"
    assert view["filters"][0]["active"] is True
    post = compact_post_state(state, page)
    assert post["view_state"]["filters"][0]["value"] == "Red"


def test_done_check_accepts_checked_filter_view_state(extract_fixture):
    page = extract_fixture("filter_checkbox")
    state = state_for(page)
    payload = done_check_payload(
        {"type": "done", "reason": "Done. Filtered by red."},
        page,
        state,
        EvidenceIndex(),
    )
    assert payload == {"ok": True}


def test_open_compact_receipt_reports_observed_canonical_navigation_hint(extract_fixture):
    page = extract_fixture("navigation_mega_menu")
    core = GrounderCore(FixtureOpenAdapter(page))
    try:
        out = core.open("http://shop.test/search?q=lighting", detail="compact")
        assert "error" not in out, out
        canonical = out["data"].get("canonical")
        assert canonical is not None
        assert canonical["label"] == "Lighting"
        assert canonical["href"] == "/collections/home/lighting"
        assert not canonical.get("ref")
        assert canonical["openable"] == "Collections > Home > Lighting"
    finally:
        core.close()


def test_canonical_hint_uses_visible_navigation_ref_when_available(extract_fixture):
    page = extract_fixture("navigation_duplicate_sidebar")
    page = copy.copy(page)
    page.url = "http://shop.test/search?q=lighting"
    state = state_for(page)
    hint = canonical_navigation_hint(page, state)
    assert hint is not None
    assert hint["label"] == "Lighting"
    assert hint["href"] == "/collections/home/lighting"
    assert hint["ref"]


def test_act_compact_receipt_preserves_canonical_hint(extract_fixture):
    page = extract_fixture("navigation_mega_menu")
    page = copy.copy(page)
    page.url = "http://shop.test/search?q=lighting"
    state = state_for(page)
    hint = canonical_navigation_hint(page, state)
    assert hint is not None
    out = compact_act_receipt({
        "status": "settled",
        "action": {"op": "click"},
        "canonical": hint,
        "post_state": compact_post_state(state, page),
    })
    assert out["canonical"]["href"] == "/collections/home/lighting"



def test_done_check_flags_search_url_when_canonical_navigation_exists(extract_fixture):
    page = extract_fixture("navigation_mega_menu")
    page = copy.copy(page)
    page.url = "http://shop.test/search?q=lighting"
    state = state_for(page)
    payload = done_check_payload(
        {"type": "done", "reason": "Reached the lighting page."},
        page,
        state,
        EvidenceIndex(),
    )
    assert payload["ok"] is False
    issue = next(item for item in payload["issues"] if item["kind"] == "canonical_navigation")
    assert issue["severity"] == "block"
    assert issue["next_call"] == {
        "tool": "open",
        "arguments": {"destination": "Collections > Home > Lighting"},
    }


def test_done_check_accepts_combined_sort_dropdown_view_state(extract_fixture):
    page = extract_fixture("sort_dropdown")
    state = state_for(page)
    payload = done_check_payload(
        {"type": "done", "reason": "Done. Sorted by price descending."},
        page,
        state,
        EvidenceIndex(),
    )
    assert payload == {"ok": True}


def test_done_check_blocks_sort_not_reflected_in_view_state(extract_fixture):
    page = extract_fixture("sort_dropdown")
    state = state_for(page)
    payload = done_check_payload(
        {"type": "done", "reason": "Done. Sorted by price ascending."},
        page,
        state,
        EvidenceIndex(),
    )
    assert payload["ok"] is False
    assert any(item["kind"] == "navigation_state" for item in payload["issues"])
