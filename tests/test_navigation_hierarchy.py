from __future__ import annotations

import copy
from pathlib import Path

import pytest

from grounder.extract.web import extract_page_sync
from grounder.records import Page
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.done_check import EvidenceIndex, done_check_payload
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.receipts import compact_act_receipt
from grounder_tool.server.refs import SurfaceState, commit_page
from grounder_tool.server.semantic import canonical_navigation_hint, view_control_state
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
    page.url = "http://shop.test/lighting"
    state = state_for(page)
    hint = canonical_navigation_hint(page, state)
    assert hint is not None
    assert hint["label"] == "Lighting"
    assert hint["href"] == "/collections/home/lighting"
    assert hint["ref"]


def test_act_compact_receipt_preserves_canonical_hint(extract_fixture):
    page = extract_fixture("navigation_mega_menu")
    page = copy.copy(page)
    page.url = "http://shop.test/lighting"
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
