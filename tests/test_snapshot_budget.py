from __future__ import annotations

import json

import pytest

from grounder.extract.ax import page_from_dump
from grounder.extract.uia import page_from_tree
from grounder.extract.web import extract_page_sync
from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.redaction import Safety
from grounder_tool.server.refs import SurfaceState, commit_page
from grounder_tool.server.serialization import jsonable
from grounder_tool.server.snapshot import snapshot_data
from grounder_tool.views import est_tokens

QUERY = "CAFE\u0301 SETTINGS"
EXACT = "Café—Settings"


def _element(index: int, role: str, text: str, **overrides) -> Element:
    values = {
        "id": index,
        "role": role,
        "text": text,
        "tag": "a" if role == "link" else "button",
        "box": [0.0, 0.0, 0.1, 0.02],
        "abs_box": [0.0, float(index), 100.0, 20.0],
        "href": f"/{index}" if role == "link" else "",
        "node_id": f"n{index}",
    }
    values.update(overrides)
    return Element(**values)


def large_elements() -> list[Element]:
    elements = []
    for index in range(150):
        label = f"Café Settings phrase {index}" if index < 6 else f"Navigation link {index}"
        elements.append(_element(index, "link", label))
    for index in range(150, 300):
        elements.append(_element(index, "button", f"Ordinary action {index}"))
    elements.append(_element(300, "button", EXACT))
    return elements


def web_page() -> Page:
    return Page(
        page_id="budget", url="https://example.test/", site="example", title="Budget",
        viewport=[1000, 800], doc_size=[1000, 5000], elements=large_elements(),
    )


def ax_page() -> Page:
    page = web_page()
    return page_from_dump({
        "viewport": page.viewport,
        "doc_size": page.doc_size,
        "title": page.title,
        "elements": [element.to_dict() for element in page.elements],
    }, "budget", "example")


def uia_page() -> Page:
    children = []
    for element in large_elements():
        children.append({
            "control_type": "Hyperlink" if element.role == "link" else "Button",
            "name": element.text,
            "runtime_id": element.node_id,
            "rect": [0, element.id, 100, 20],
            "enabled": True,
            "children": [],
        })
    return page_from_tree({
        "title": "Budget",
        "window": {"control_type": "Window", "name": "Budget", "rect": [0, 0, 1000, 800], "children": children},
    }, page_id="budget", site="example")


def state_for(page: Page) -> SurfaceState:
    state = SurfaceState("s", "test", "window")
    commit_page(state, page)
    return state


def compact_envelope(state: SurfaceState, data: dict) -> str:
    return json.dumps(
        jsonable({"surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data}),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def assert_exact_estimate(state: SurfaceState, data: dict, budget: int) -> None:
    assert data["budget"]["estimated_tokens"] == est_tokens(compact_envelope(state, data))
    if not data["budget"].get("exceeded", False):
        assert data["budget"]["estimated_tokens"] <= budget


def included_count(data: dict, key: str) -> int:
    if key == "find_matches":
        return len(data.get("find", {}).get("matches", []))
    if key == "fields":
        return sum(len(item.get("fields", [])) for item in data.get("collections", []))
    if key == "sample_rows":
        return sum(item.get("sample_row") is not None for item in data.get("collections", []))
    return len(data.get(key, []))


@pytest.mark.parametrize("page_factory", [web_page, ax_page, uia_page], ids=["web", "ax", "uia"])
@pytest.mark.parametrize("budget", [80, 200, 500, 30000])
def test_exact_unicode_match_wins_and_envelope_accounting_is_exact(page_factory, budget):
    page = page_factory()
    state = state_for(page)
    data = snapshot_data(state, page, text=QUERY, budget=budget)

    canonical = ["surface", "breadcrumb", "navigation", "active_filters", "active_sort", "collections", "other_controls", "find", "root", "budget"]
    positions = [canonical.index(key) for key in data if key in canonical]
    assert positions == sorted(positions)
    assert_exact_estimate(state, data, budget)
    matches = data["find"]["matches"]
    labels = [match.get("label", "") for match in matches]
    if budget >= 500:
        assert labels[0] == EXACT
        assert data["find"]["matches"][0]["score"] == 1.0
    elif EXACT in labels:
        assert labels[0] == EXACT
        assert data["find"]["matches"][0]["score"] == 1.0

    expected_totals = {
        "find_matches": 7,
        "navigation": 150,
        "other_controls": 151,
        "collections": 0,
        "fields": 0,
        "sample_rows": 0,
        "breadcrumb": 0,
        "active_filters": 0,
        "active_sort": 0,
    }
    for key, total in expected_totals.items():
        assert data.get("omitted", {}).get(key, 0) == total - included_count(data, key)


@pytest.mark.parametrize("page_factory", [web_page, ax_page, uia_page], ids=["web", "ax", "uia"])
def test_large_budget_find_matches_are_not_capped_and_bytes_are_stable(page_factory):
    page = page_factory()
    state = state_for(page)
    first = snapshot_data(state, page, text=QUERY, budget=30000)
    second = snapshot_data(state, page, text=QUERY, budget=30000)
    assert len(first["find"]["matches"]) == 7
    assert "omitted" not in first
    assert compact_envelope(state, first) == compact_envelope(state, second)
    trimmed_first = snapshot_data(state, page, text=QUERY, budget=500)
    trimmed_second = snapshot_data(state, page, text=QUERY, budget=500)
    assert compact_envelope(state, trimmed_first) == compact_envelope(state, trimmed_second)


def test_budget_estimate_uses_expanding_safety_redaction():
    secret = "pw"
    safety = Safety()
    safety.remember(secret)
    page = Page(
        page_id="redaction", url="https://example.test/redaction", site="example", title="Redaction",
        viewport=[1000, 800], doc_size=[1000, 800], elements=[_element(1, "button", secret)],
    )
    state = state_for(page)
    redacted = snapshot_data(state, page, budget=500, redact=safety.redact)
    plain = snapshot_data(state, page, budget=500)
    envelope = json.dumps(
        jsonable({
            "surface": state.id,
            "revision": state.revision,
            "kind": "snapshot",
            "data": safety.redact(jsonable(redacted)),
        }),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert redacted["budget"]["estimated_tokens"] == est_tokens(envelope)
    assert redacted["budget"]["estimated_tokens"] > plain["budget"]["estimated_tokens"]
    assert secret not in envelope
    assert "[redacted]" in envelope


@pytest.mark.parametrize("page_factory", [web_page, ax_page, uia_page], ids=["web", "ax", "uia"])
def test_omitted_exact_matches_block_lower_lexical_tiers(page_factory):
    page = page_factory()
    state = state_for(page)
    data = snapshot_data(state, page, text=QUERY, budget=80)
    assert_exact_estimate(state, data, 80)
    exact_present = any(item.get("label") == EXACT for item in data["find"]["matches"])
    exact_present = exact_present or any(item.get("label") == EXACT for item in data.get("other_controls", []))
    if not exact_present:
        assert not data["find"]["matches"]
        assert not any("Café Settings phrase" in item.get("label", "") for item in data.get("navigation", []))
        assert not any("Café Settings phrase" in item.get("label", "") for item in data.get("other_controls", []))


def test_multiple_omitted_exact_controls_block_phrase_matches_at_trimming_budget():
    elements = [_element(index, "link", f"Café Settings phrase {index}") for index in range(5)]
    elements.extend(_element(10 + index, "button", EXACT) for index in range(3))
    page = Page(
        page_id="exact-trim", url="https://example.test/exact", site="example", title="Exact trim",
        viewport=[1000, 800], doc_size=[1000, 1000], elements=elements,
    )
    state = state_for(page)
    data = snapshot_data(state, page, text=QUERY, budget=200)
    exact_refs = {
        item.get("ref")
        for section in ("find_matches", "navigation", "other_controls")
        for item in (data["find"]["matches"] if section == "find_matches" else data.get(section, []))
        if item.get("label") == EXACT
    }
    assert 0 < len(exact_refs) < 3
    labels = [item.get("label", "") for item in data["find"]["matches"]]
    labels += [item.get("label", "") for item in data.get("navigation", [])]
    labels += [item.get("label", "") for item in data.get("other_controls", [])]
    assert not any("Café Settings phrase" in label for label in labels)


def test_no_query_attention_and_current_state_win_limited_budget():
    elements = [_element(index, "link", f"Early navigation {index}") for index in range(12)]
    elements.extend(_element(12 + index, "button", f"Filler action {index}") for index in range(8))
    elements.extend([
        _element(20, "button", "Focused editor action", focused=True),
        _element(21, "button", "Dialog action", active_region=True),
        _element(22, "tab", "Selected tab", selected=True),
        _element(23, "button", "Current regular action", current=True),
    ])
    page = Page(
        page_id="attention", url="https://example.test/attention", site="example", title="Attention",
        viewport=[1000, 800], doc_size=[1000, 1000], elements=elements,
    )
    state = state_for(page)
    data = snapshot_data(state, page, budget=500)
    labels = {item["label"] for item in data.get("other_controls", [])}
    navigation = {item["label"] for item in data.get("navigation", [])}
    assert "Focused editor action" in labels
    assert "Dialog action" in labels
    assert "Current regular action" in labels
    assert "Selected tab" in navigation
    assert data.get("omitted", {})


def test_uia_budget_preserves_collection_schema_before_generic_controls():
    elements = [
        Element(index, "button", f"Unrelated action {index}", node_id=f"button-{index}")
        for index in range(118)
    ]
    elements.extend([
        Element(118, "button", "Focused control", node_id="focused", focused=True),
        Element(119, "tab", "Selected control", node_id="selected", selected=True),
    ])
    collection = Collection(
        id="files", kind="table", label="Files",
        columns=[{"id": "name", "label": "Name"}, {"id": "size", "label": "Size"}],
        rows=[Row("file-1", cells=[Cell("name", "alpha.txt"), Cell("size", "2 KB")])],
        coverage={"seen": 460, "total": 460, "complete": True},
    )
    page = Page(
        page_id="uia-listing", url="uia://Files", site="windows", title="Files",
        viewport=[900, 600], doc_size=[900, 600], elements=elements, collections=[collection],
    )
    state = SurfaceState("uia-listing", "uia", "desktop.window")
    commit_page(state, page)

    data = snapshot_data(state, page, budget=600)

    assert data["collections"]
    assert data["collections"][0]["coverage"]["seen"] == 460
    assert data["collections"][0]["fields"]
    assert data["collections"][0]["sample_row"] is not None
    assert data["omitted"].get("other_controls", 0) > 0
    labels = {item["label"] for item in data.get("other_controls", [])}
    navigation = {item["label"] for item in data.get("navigation", [])}
    assert "Focused control" in labels
    assert "Selected control" in navigation


@pytest.mark.parametrize(
    ("adapter_name", "page_factory", "expected_default"),
    [("uia", uia_page, 600), ("ax", ax_page, 1200)],
    ids=["uia-default-changed", "ax-default-preserved"],
)
def test_desktop_snapshot_default_budget_is_adapter_specific_and_explicit_wins(adapter_name, page_factory, expected_default):
    from grounder_tool.server.adapter import DesktopAdapter
    from grounder_tool.server.core import GrounderCore

    page = page_factory()

    class FakeDesktop(DesktopAdapter):
        name = adapter_name
        capabilities = {"extract": True, "click": True}
        capability_notes = {}

        def surfaces(self):
            return [{"id": "desktop-budget", "kind": "desktop.window", "title": page.title, "active": True}]

        def snapshot(self, surface):
            return page

        def act(self, surface, action, node_id=None):
            return {"ok": True}

        def open_target(self, kind, target, disposition="current"):
            return "desktop-budget"

        def crop_bounds(self, surface, node_id):
            return None

    core = GrounderCore(FakeDesktop())
    try:
        assert core.snapshot("desktop-budget")["data"]["budget"]["requested"] == expected_default
        assert core.snapshot("desktop-budget", budget=500)["data"]["budget"]["requested"] == 500
    finally:
        core.close()


def test_row_tail_match_remains_visible_in_projected_snippet():
    filler = "filler " * 80
    row = Row(key="r1", cells=[Cell(column="a", text=filler), Cell(column="b", text=f"tail {EXACT}")])
    collection = Collection(
        id="table-1", kind="table", label="Results",
        columns=[{"id": "a", "label": "A"}, {"id": "b", "label": "B"}], rows=[row],
        coverage={"seen": 1, "total": 1, "complete": True},
    )
    page = Page(
        page_id="rows", url="https://example.test/rows", site="example", title="Rows",
        viewport=[1000, 800], doc_size=[1000, 800], elements=[], collections=[collection],
    )
    state = state_for(page)
    data = snapshot_data(state, page, text=QUERY, budget=30000)
    match = next(item for item in data["find"]["matches"] if item.get("row_key") == "r1")
    assert len(match["text"]) <= 240
    assert "tail" in match["text"] and "Café" in match["text"]


def test_uia_focused_ancestor_group_marks_active_region():
    page = page_from_tree({
        "title": "UIA focus",
        "window": {
            "control_type": "Window", "name": "UIA focus", "rect": [0, 0, 800, 600],
            "children": [
                {"control_type": "Group", "name": "Settings", "children": [
                    {"control_type": "Edit", "name": "Focused field", "focused": True, "rect": [1, 1, 100, 20]},
                    {"control_type": "Button", "name": "Apply", "rect": [1, 30, 100, 20]},
                ]},
                {"control_type": "Button", "name": "Outside", "rect": [1, 60, 100, 20]},
                {"control_type": "Menu", "name": "Hidden menu", "offscreen": True, "children": [
                    {"control_type": "MenuItem", "name": "Hidden command", "rect": [1, 90, 100, 20]},
                ]},
            ],
        },
    })
    by_text = {element.text: element for element in page.elements}
    assert by_text["Focused field"].focused is True
    assert by_text["Focused field"].active_region is True
    assert by_text["Apply"].active_region is True
    assert by_text["Outside"].active_region is False
    assert by_text["Hidden command"].active_region is False


@pytest.fixture(scope="module")
def browser_page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1000, "height": 700})
        yield page
        browser.close()


def test_chromium_extractor_observes_focus_dialog_and_aria_current_without_navigation(browser_page):
    browser_page.set_content("""
      <main>
        <form aria-label="Settings form">
          <label for="focused-input">Focused input</label><input id="focused-input">
          <button type="button">Apply settings</button>
        </form>
        <div role="dialog" aria-label="Confirm"><button type="button">Confirm dialog</button></div>
        <nav><a href="/current" aria-current="page">Current page</a></nav>
      </main>
    """)
    browser_page.evaluate("() => document.getElementById('focused-input').focus()")
    page = extract_page_sync(browser_page)
    by_text = {element.text: element for element in page.elements}
    assert by_text["Focused input"].focused is True
    assert by_text["Focused input"].active_region is True
    assert by_text["Apply settings"].active_region is True
    assert by_text["Confirm dialog"].active_region is True
    assert by_text["Current page"].current is True


def test_incremental_budget_packing_matches_legacy_output_on_large_pages():
    page = web_page()
    state = state_for(page)
    for budget in (200, 500, 2000, 5000):
        legacy = snapshot_data(state, page, text=QUERY, budget=budget, _legacy_budgeting=True)
        incremental = snapshot_data(state, page, text=QUERY, budget=budget)
        assert incremental == legacy
        assert_exact_estimate(state, incremental, budget)


def test_incremental_budget_packing_is_faster_than_legacy_on_large_pages():
    import time

    page = web_page()
    state = state_for(page)

    def best_time(legacy: bool) -> float:
        times = []
        for _ in range(3):
            start = time.perf_counter()
            snapshot_data(state, page, text=QUERY, budget=2000, _legacy_budgeting=legacy)
            times.append(time.perf_counter() - start)
        return min(times)

    legacy = best_time(True)
    incremental = best_time(False)
    assert incremental < legacy * 1.25


def test_incremental_budget_packing_uses_far_fewer_exact_envelope_estimates(monkeypatch):
    import grounder_tool.server.snapshot as snapshot_module

    page = web_page()
    state = state_for(page)
    calls = 0
    real_estimate = snapshot_module._estimate

    def counting_estimate(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_estimate(*args, **kwargs)

    monkeypatch.setattr(snapshot_module, "_estimate", counting_estimate)
    snapshot_data(state, page, text=QUERY, budget=2000, _legacy_budgeting=True)
    legacy_calls = calls
    calls = 0
    snapshot_data(state, page, text=QUERY, budget=2000)
    incremental_calls = calls
    assert incremental_calls * 10 < legacy_calls


def test_legacy_equivalence_with_collections_redaction_unicode_root_and_floor_budget():
    row = Row(
        key="r1",
        cells=[Cell(column="name", text="Café secret-token \"escaped\""), Cell(column="price", text="$12", value=12)],
    )
    collection = Collection(
        id="table-1", kind="table", label="Café Results",
        columns=[{"id": "name", "label": "Name"}, {"id": "price", "label": "Price"}],
        rows=[row], coverage={"seen": 1, "total": 1, "complete": True},
    )
    page = Page(
        page_id="collection-equivalence", url="https://example.test/collections", site="example", title="Collections",
        viewport=[1000, 800], doc_size=[1000, 800], elements=[_element(0, "button", "Café action")], collections=[collection],
    )
    state = state_for(page)
    safety = Safety()
    safety.remember("secret-token")
    for budget in (80, 200, 500, 2000):
        legacy = snapshot_data(state, page, text=QUERY, root="table-1", budget=budget, redact=safety.redact, _legacy_budgeting=True)
        incremental = snapshot_data(state, page, text=QUERY, root="table-1", budget=budget, redact=safety.redact)
        assert incremental == legacy
        assert incremental["budget"]["estimated_tokens"] == legacy["budget"]["estimated_tokens"]
        if budget == 2000:
            item = incremental["collections"][0]
            assert item["fields"]
            assert item["sample_row"] is not None


def test_incremental_rebuild_restores_accepted_collection_fields_and_sample_rows():
    row = Row(
        key="r1",
        cells=[Cell(column="name", text="Alpha"), Cell(column="price", text="$10", value=10)],
    )
    collection = Collection(
        id="table-1", kind="table", label="Results",
        columns=[{"id": "name", "label": "Name"}, {"id": "price", "label": "Price"}],
        rows=[row], coverage={"seen": 1, "total": 1, "complete": True},
    )
    page = web_page()
    page.collections.append(collection)
    state = state_for(page)
    legacy = snapshot_data(state, page, budget=3000, _legacy_budgeting=True)
    incremental = snapshot_data(state, page, budget=3000)
    assert incremental == legacy
    assert_exact_estimate(state, incremental, 3000)
    assert incremental.get("omitted")
    packed = incremental["collections"][0]
    assert packed["fields"]
    assert packed["sample_row"] is not None


def test_desktop_tabs_survive_compact_budget_with_active_form_controls():
    elements = [
        Element(id=index, role="textbox" if index < 5 else "button", text=f"Control {index}", tag="edit" if index < 5 else "button", node_id=f"control-{index}", active_region=True)
        for index in range(30)
    ]
    elements.extend([
        Element(id=100, role="menuitem", text="Fixture", tag="menuitem", node_id="menu-fixture"),
        Element(id=101, role="tab", text="General", tag="tabitem", node_id="tab-general", selected=True),
        Element(id=102, role="tab", text="Advanced", tag="tabitem", node_id="tab-advanced", selected=False),
    ])
    collections = [
        Collection(
            id=f"collection-{index}", kind="list", label=f"Rows {index}",
            columns=[{"id": "name", "label": "Name"}],
            rows=[Row(key=str(row), cells=[Cell(column="name", text=f"row {row}")]) for row in range(50)],
            coverage={"seen": 50, "total": 50, "complete": True},
        )
        for index in range(2)
    ]
    page = Page(
        page_id="tabs", url="uia://Fixture", site="Fixture", title="Fixture",
        viewport=[700, 700], doc_size=[700, 700], elements=elements, collections=collections,
    )
    data = snapshot_data(SurfaceState("uia-tabs", "uia", "desktop.window", revision=1), page, budget=500)
    labels = {item.get("label") for item in data.get("navigation", [])}
    assert {"General", "Advanced"} <= labels


def test_window_chrome_controls_sort_behind_task_controls() -> None:
    elements = [
        _element(0, "button", "Minimize Calculator", chrome=True),
        _element(1, "button", "Maximize Calculator", chrome=True),
        _element(2, "button", "Close Calculator", chrome=True),
        *(_element(index, "button", f"Digit {index}") for index in range(3, 15)),
    ]
    page = Page(
        page_id="ax-1", url="ax://Calculator", site="Calculator", title="Calculator",
        viewport=[400, 600], doc_size=[400, 600], elements=elements,
    )
    state = SurfaceState("ax-1", "ax", "desktop.window")
    commit_page(state, page)
    data = snapshot_data(state, page, budget=500)
    labels = [control.get("label") for control in data.get("other_controls", [])]
    assert labels[0] == "Digit 3"
    assert labels[-3:] == ["Minimize Calculator", "Maximize Calculator", "Close Calculator"]


def test_uia_extraction_marks_titlebar_descendants_chrome() -> None:
    tree = {
        "window": {
            "control_type": "window",
            "name": "App",
            "rect": [0, 0, 400, 600],
            "children": [
                {
                    "control_type": "titlebar",
                    "name": "",
                    "children": [
                        {"control_type": "button", "name": "Close App", "rect": [380, 0, 20, 20]},
                    ],
                },
                {"control_type": "button", "name": "Save", "rect": [10, 100, 60, 30]},
            ],
        },
        "title": "App",
    }
    page = page_from_tree(tree, page_id="uia-1", site="App")
    by_text = {element.text: element for element in page.elements}
    assert by_text["Close App"].chrome is True
    assert by_text["Save"].chrome is False


def test_uia_snapshot_default_budget_is_600_and_explicit_budget_wins() -> None:
    from grounder_tool.server.adapter import DesktopAdapter
    from grounder_tool.server.core import GrounderCore

    class FakeDesktop(DesktopAdapter):
        name = "uia"
        capabilities = {"extract": True, "surfaces": True}

        def surfaces(self):
            return [{"id": "uia-1", "title": "Calc", "adapter": "uia", "active": True}]

        def list_surfaces(self):
            return self.surfaces()

        def snapshot(self, surface):
            elements = [Element(id=i, role="button", text=f"B{i}", node_id=f"n{i}") for i in range(80)]
            return Page(
                page_id="uia-1", url="uia://Calc", site="Calc", title="Calc",
                viewport=[400, 600], doc_size=[400, 600], elements=elements,
            )

        def act(self, *args, **kwargs):
            return {}

        def crop_bounds(self, *args, **kwargs):
            return None

        def open_target(self, *args, **kwargs):
            return {}

        def close(self):
            pass

    core = GrounderCore([FakeDesktop()])
    assert core.snapshot("uia-1")["data"]["budget"]["requested"] == 600
    assert core.snapshot("uia-1", budget=300)["data"]["budget"]["requested"] == 300
def test_desktop_snapshot_drops_overlapping_navigation_child_duplicates() -> None:
    backing = Element(
        0, "other", "", tag="AXRow", node_id="n0", source="ax",
        abs_box=[10.0, 10.0, 160.0, 20.0], box=[0.0, 0.0, 0.2, 0.03],
    )
    duplicate = Element(
        1, "other", "Downloads", tag="AXCell", node_id="n1", source="ax",
        abs_box=[18.0, 10.0, 100.0, 20.0], box=[0.0, 0.0, 0.1, 0.03],
    )
    elsewhere = Element(
        2, "other", "Downloads", tag="AXCell", node_id="n2", source="ax",
        abs_box=[300.0, 200.0, 100.0, 20.0], box=[0.0, 0.5, 0.1, 0.03],
    )
    collection = Collection(
        id="c0", kind="list", label="sidebar",
        rows=[Row(key="r0", cells=[Cell(column="name", text="Downloads")], actions=[0], depth=1)],
    )
    page = Page(
        page_id="ax-1", url="ax://Finder", site="Finder", title="Finder",
        viewport=[500, 400], doc_size=[500, 400], elements=[backing, duplicate, elsewhere], collections=[collection],
    )
    state = SurfaceState("ax-1", "ax", "desktop.window")
    commit_page(state, page)

    data = snapshot_data(state, page, budget=500)

    assert [item.get("label") for item in data.get("navigation", [])] == ["Downloads"]
    controls = [item.get("label") for item in data.get("other_controls", [])]
    assert controls.count("Downloads") == 1


def test_desktop_projection_drops_only_window_title_duplicate_parent() -> None:
    elements = [
        _element(0, "button", "Digit 1", context="Calculator"),
        _element(1, "button", "Equals", context="Calculator · Edit field"),
    ]
    page = Page(
        page_id="ax-1", url="ax://Calculator", site="Calculator", title="Calculator",
        viewport=[400, 600], doc_size=[400, 600], elements=elements,
    )
    state = SurfaceState("ax-1", "ax", "desktop.window")
    commit_page(state, page)
    data = snapshot_data(state, page, budget=500)
    by_label = {control.get("label"): control for control in data.get("other_controls", [])}
    assert "parent" not in by_label["Digit 1"]
    assert by_label["Equals"]["parent"] == "Calculator · Edit field"


def test_uia_budget_prioritizes_form_controls_over_empty_collections():
    elements = [
        Element(index, "combobox" if index == 0 else "checkbox", f"Form control {index}",
                tag="ComboBox" if index == 0 else "CheckBox", node_id=f"n{index}", source="uia")
        for index in range(40)
    ]
    collections = [Collection(id=f"c{index}", kind="list", label=f"empty list {index}", rows=[], coverage={"seen": 0}) for index in range(5)]
    page = Page("u-budget", "uia://Dialog", "Dialog", "Dialog", [800, 600], [800, 600], elements, collections=collections)
    state = SurfaceState("u-budget", "uia", "desktop.window")
    commit_page(state, page)

    data = snapshot_data(state, page, budget=600)

    controls = data.get("other_controls", [])
    assert controls
    assert controls[0]["role"] == "combobox"
    assert any(item["role"] == "checkbox" for item in controls)
    assert len(data.get("collections", [])) <= 3
    assert data.get("omitted", {}).get("collections", 0) == len(collections) - len(data.get("collections", []))
    assert data.get("omitted", {}).get("other_controls", 0) > 0


def test_web_search_input_survives_navigation_and_find_offers_same_action(browser_page):
    from grounder_tool.server.find_text import find_text_data

    links = "".join(f'<a href="/category/{i}">Category {i}</a> ' for i in range(50))
    browser_page.set_content(f'<nav>{links}</nav><input role="combobox" aria-label="Search">')
    page = extract_page_sync(browser_page)
    state = SurfaceState("s", "web", "web.page")
    commit_page(state, page)
    data = snapshot_data(state, page, budget=500)
    assert_exact_estimate(state, data, 500)
    assert data["navigation"] and data["omitted"]["navigation"]
    control = next(e for e in data["other_controls"] if e["label"] == "Search")
    assert control["operations"] == ["type"]
    action = control["example"]
    assert action == {"op": "type", "ref": control["ref"], "text": "<query>", "replace": True, "submit": True}
    assert find_text_data(state, page, "Search", 5)["next_call"]["arguments"]["action"] == action


@pytest.mark.parametrize("reason", ["disabled", "readonly", "offscreen", "ambiguous", "dialog", "focused", "root", "query", "goal"])
def test_search_input_does_not_override_scoped_or_ambiguous_snapshot(reason):
    page = web_page()
    search = _element(301, "combobox", "Search", tag="input", enabled=reason != "disabled",
                      readonly=reason == "readonly", in_viewport=reason != "offscreen")
    page.elements.append(search)
    if reason == "ambiguous":
        page.elements.append(_element(302, "searchbox", "Search products", tag="input"))
    page.elements[0].active_region = reason == "dialog"
    page.elements[0].focused = reason == "focused"
    state = SurfaceState("s", "web", "web.page")
    commit_page(state, page)
    data = snapshot_data(state, page, budget=500, root="root" if reason == "root" else None,
                         text="Navigation" if reason == "query" else None,
                         ranking_text="Navigation" if reason == "goal" else "")
    assert not any(e["label"] == "Search" for e in data.get("other_controls", []))
    assert_exact_estimate(state, data, 500)


def test_native_select_and_readonly_input_do_not_suggest_search_submission(browser_page):
    from grounder_tool.server.control_ops import control_descriptor

    browser_page.set_content('<input readonly role="combobox" aria-label="Search">'
                             '<select aria-label="Search"><option>All</option></select>')
    fields = {e.tag: control_descriptor(e, "r") for e in extract_page_sync(browser_page).elements}
    assert "type" not in fields["input"]["operations"]
    assert fields["input"]["example"] == {"op": "click", "ref": "r"}
    assert fields["select"]["example"]["op"] == "select_option"


@pytest.mark.parametrize("role", ["textbox", "combobox"])
def test_search_related_label_does_not_suggest_submitting_an_ordinary_field(role):
    from grounder_tool.server.control_ops import control_descriptor
    from grounder_tool.server.find_text import _control_call

    field = _element(1, role, "Search engine name", tag="input")
    assert "submit" not in control_descriptor(field, "r")["example"]
    assert "submit" not in _control_call(field, "r")["arguments"]["action"]
