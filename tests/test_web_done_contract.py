"""Web done checks: the contract's not-found status, a return to a listing after opening one of its items,
and the one-time final-page confirm for checked navigation outcomes."""

from __future__ import annotations

import json

import pytest

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.adapter import DesktopAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.done_check import not_found_status_issue, states_absence

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["GET", "SHOW", "CHANGE"]},
        "status": {"type": "string", "enum": ["SUCCESS", "NOT_FOUND_ERROR", "UNKNOWN_ERROR"]},
        "data": {},
        "error_details": {},
    },
}
SCHEMA_WITHOUT_NOT_FOUND = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["SUCCESS", "UNKNOWN_ERROR"]},
        "data": {},
    },
}


def answer(data, status="SUCCESS", kind="GET", error_details=None):
    return {"kind": kind, "status": status, "data": data, "error_details": error_details}


def answered(value):
    return {"type": "answered", "value": value}


# ---- A: not-found status ------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "no reviews", "None", "none found", "Nothing.", "There are no matching orders",
    "The product page has no customer reviews. The tab only shows the review form.",
    "could not find any order with that number", "zero results", "Item not found",
])
def test_absence_statements_are_detected(text):
    assert states_absence(text)


@pytest.mark.parametrize("text", [
    "No", "No, it is not", "Yes", "0", "No errors", "No longer available", "No Fear Poster",
    "5 results", "Blue cotton blanket", "The order shipped on May 3", "Not available in red",
])
def test_ordinary_values_are_not_absence(text):
    assert not states_absence(text)


@pytest.mark.parametrize("value", [answer([]), answer(["No reviews found"]), answer(["none", "Nothing found"])])
def test_success_with_empty_or_absence_data_flags_when_contract_has_not_found(value):
    issue = not_found_status_issue(answered(value), SCHEMA)
    assert issue is not None and issue["kind"] == "not_found_status"
    assert "NOT_FOUND_ERROR" in issue["detail"] and "status" in issue["detail"]
    assert "call done again unchanged" in issue["detail"]


@pytest.mark.parametrize("value, schema", [
    (answer(None, kind="SHOW"), SCHEMA),                      # navigation outcome: null data
    (answer(None, kind="CHANGE", error_details=""), SCHEMA),  # action outcome with an empty error string
    (answer(None, error_details="No errors"), SCHEMA),
    (answer(["Blue blanket"]), SCHEMA),                       # real data
    (answer([0]), SCHEMA),                                    # a zero count is data
    (answer(["No"]), SCHEMA),                                 # a yes/no answer
    (answer(["no reviews", "Great product"]), SCHEMA),        # mixed: one real value
    (answer([], status="NOT_FOUND_ERROR"), SCHEMA),           # already the not-found status
    (answer([]), SCHEMA_WITHOUT_NOT_FOUND),                   # empty success is legit without a not-found status
    (answer(["No reviews"]), None),
])
def test_not_found_status_negative_cases(value, schema):
    assert not_found_status_issue(answered(value), schema) is None


def test_not_found_status_ignores_untyped_answers():
    assert not_found_status_issue(answered([]), SCHEMA) is None
    assert not_found_status_issue(answered("no reviews"), SCHEMA) is None
    assert not_found_status_issue({"type": "completed"}, SCHEMA) is None


class StaticWebAdapter:
    name = "static"
    capabilities = {"extract": True}
    capability_notes = {}

    def __init__(self, page: Page) -> None:
        self.page = page

    def list_surfaces(self):
        return [{"id": "s", "kind": "web", "title": self.page.title, "active": True}]

    def extract(self, surface):
        return self.page

    def close(self):
        pass


def reviews_page() -> Page:
    return Page("p", "http://shop.test/item.html", "x", "Item", [800, 600], [800, 600], [])


def compact(payload) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def test_core_blocks_once_without_check_and_second_identical_done_passes():
    core = GrounderCore(StaticWebAdapter(reviews_page()))
    try:
        core.snapshot("s")
        first = core.done({"answered": answer([])}, schema=SCHEMA)
        assert first["data"]["acknowledged"] is False
        assert first["data"]["check"]["issues"][0]["kind"] == "not_found_status"
        assert "NOT_FOUND_ERROR" in first["data"]["message"]
        assert core.done_result is None
        second = core.done({"answered": answer([])}, schema=SCHEMA)
        assert second["data"]["acknowledged"] is True
        assert "check" not in second["data"]
        assert core.done_result == answered(answer([]))
    finally:
        core.close()


def test_core_not_found_answer_and_legit_empty_success_receipts_are_unchanged():
    for value, schema in ((answer(None, status="NOT_FOUND_ERROR"), SCHEMA), (answer([]), SCHEMA_WITHOUT_NOT_FOUND)):
        core = GrounderCore(StaticWebAdapter(reviews_page()))
        try:
            core.snapshot("s")
            out = core.done({"answered": value}, schema=schema)
            assert out["data"]["acknowledged"] is True
            assert set(out["data"]) == {"acknowledged", "result", "schema_validated", "corrected", "field_errors"}
        finally:
            core.close()


def test_core_uses_session_context_schema_when_done_has_none():
    core = GrounderCore(StaticWebAdapter(reviews_page()))
    try:
        core.snapshot("s")
        core.session_context.update(output_schema=SCHEMA)
        out = core.done({"answered": answer(["There are no reviews yet"])})
        assert out["data"]["acknowledged"] is False
        assert out["data"]["check"]["issues"][0]["kind"] == "not_found_status"
    finally:
        core.close()


class FakeDesktop(DesktopAdapter):
    name = "uia"
    capabilities = {"extract": True}
    capability_notes = {}

    def surfaces(self):
        return [{"id": "uia-app", "kind": "desktop.window", "title": "Notes", "active": True}]

    def snapshot(self, surface):
        return Page(surface, "uia://notes", "fixture", "Notes", [800, 600], [800, 600], [Element(0, "button", "OK", node_id="ok")])

    def act(self, surface, action, node_id=None):
        return {"ok": True}

    def open_target(self, kind, target, disposition="current"):
        return "uia-app"

    def crop_bounds(self, surface, node_id):
        return None


def test_desktop_done_is_unchanged_by_web_checks():
    for check in (False, True):
        core = GrounderCore(FakeDesktop())
        try:
            core.snapshot("uia-app")
            empty = core.done({"answered": answer([])}, schema=SCHEMA, check=check)
            assert empty["data"]["acknowledged"] is True, empty
            assert all(issue.get("kind") != "not_found_status" for issue in (empty["data"].get("check") or {}).get("issues", []))
        finally:
            core.close()
        core = GrounderCore(FakeDesktop())
        try:
            core.snapshot("uia-app")
            shown = core.done({"completed": True}, check=True)
            assert shown["data"]["acknowledged"] is True, shown
        finally:
            core.close()


# ---- B: final page for navigation outcomes ------------------------------------------------------

BASE = "http://shop.test"


class OpeningAdapter:
    name = "web"
    capabilities = {"extract": True, "open_url": True}
    capability_notes = {}
    settled_after_open = True

    def __init__(self, pages: dict[str, Page], current: str) -> None:
        self.pages = pages
        self.current = current

    def list_surfaces(self):
        return [{"id": "s", "kind": "web", "title": self.pages[self.current].title, "url": self.current, "active": True}]

    def open(self, url: str, disposition: str = "current"):
        self.current = url.split("#", 1)[0]
        return "s"

    def extract(self, surface):
        return self.pages[self.current]

    def close(self):
        pass


def listing(url: str, title: str, links: list[str], label: str = "Products") -> Page:
    rows = [Row(f"r{i}", cells=[Cell("title", f"Item {i}", href=links[i] if i < len(links) else "")]) for i in range(10)]
    collection = Collection(
        "products", "cards", label, [{"id": "title", "label": "Title"}], rows,
        {"seen": 10, "total": 40, "complete": False},
    )
    return Page(title, url, "x", title, [800, 600], [800, 600], [], collections=[collection])


def detail(url: str, title: str) -> Page:
    specs = Collection(
        "specs", "key_value", "Specs", [{"id": "field", "label": "Field"}], [Row("s1", cells=[Cell("field", title)])],
        {"seen": 1, "total": 1, "complete": True},
    )
    return Page(title, url, "x", title, [800, 600], [800, 600], [], collections=[specs])


def store() -> dict[str, Page]:
    return {
        f"{BASE}/search?q=case": listing(f"{BASE}/search?q=case", "Search results for: case", [f"{BASE}/case-black.html"]),
        f"{BASE}/search?q=game+case": listing(f"{BASE}/search?q=game+case", "Search results for: game case", [f"{BASE}/case-black.html", f"{BASE}/other.html"]),
        f"{BASE}/toys.html": listing(f"{BASE}/toys.html", "Toys", [f"{BASE}/toy.html"], label="Toys"),
        f"{BASE}/case-black.html": detail(f"{BASE}/case-black.html", "Card Case, Black"),
        f"{BASE}/toy.html": detail(f"{BASE}/toy.html", "Toy"),
    }


def session(*paths: str) -> GrounderCore:
    core = GrounderCore(OpeningAdapter(store(), f"{BASE}{paths[0]}"))
    for path in paths:
        assert "error" not in core.open(f"{BASE}{path}")
    return core


NAVIGATED = {"kind": "SHOW", "status": "SUCCESS", "data": None, "error_details": None}


def issue_kinds(out) -> list[str]:
    return [issue.get("kind") for issue in (out["data"].get("check") or {}).get("issues", [])]


def test_listing_after_an_opened_item_asks_which_page_once():
    core = session("/search?q=case", "/case-black.html", "/search?q=game+case")
    try:
        first = core.done({"answered": NAVIGATED}, schema=SCHEMA, check=True)
        assert first["data"]["acknowledged"] is False
        issue = first["data"]["check"]["issues"][0]
        assert issue["kind"] == "wrong_final_page"
        assert issue["final_page"] == {"title": "Search results for: game case", "path": "/search?q=game+case"}
        assert issue["detail_page"] == {"title": "Card Case, Black", "path": "/case-black.html"}
        assert "Which page does the task mean?" in first["data"]["message"]
        second = core.done({"answered": NAVIGATED}, schema=SCHEMA, check=True)
        assert second["data"]["acknowledged"] is True
        assert second["data"]["check"].get("enforced") is False
    finally:
        core.close()


def test_returning_to_the_same_listing_source_counts_even_without_a_link():
    pages = store()
    core = GrounderCore(OpeningAdapter(pages, f"{BASE}/search?q=case"))
    try:
        assert "error" not in core.open(f"{BASE}/search?q=case")
        assert "error" not in core.open(f"{BASE}/case-black.html")
        pages[f"{BASE}/search?q=case"] = listing(f"{BASE}/search?q=case", "Search results for: case", [])
        assert "error" not in core.open(f"{BASE}/search?q=case")
        out = core.done({"completed": True}, check=True)
        assert issue_kinds(out) == ["wrong_final_page"]
    finally:
        core.close()


@pytest.mark.parametrize("paths", [
    ("/search?q=case",),                                          # never opened an item
    ("/search?q=case", "/case-black.html"),                       # finished on the opened item
    ("/search?q=case", "/case-black.html", "/toys.html"),         # a different listing that does not lead back
    ("/toys.html", "/case-black.html", "/search?q=game+case"),    # item was not reached through a listing link
])
def test_listing_return_negative_cases(paths):
    core = session(*paths)
    try:
        out = core.done({"answered": NAVIGATED}, schema=SCHEMA, check=True)
        assert "wrong_final_page" not in issue_kinds(out)
    finally:
        core.close()


def test_value_answers_and_unchecked_done_never_get_the_listing_check():
    core = session("/search?q=case", "/case-black.html", "/search?q=game+case")
    try:
        out = core.done({"answered": answer(["Card Case, Black"])}, schema=SCHEMA, check=True)
        assert out["data"]["acknowledged"] is True
    finally:
        core.close()
    core = session("/search?q=case", "/case-black.html", "/search?q=game+case")
    try:
        out = core.done({"answered": NAVIGATED}, schema=SCHEMA)
        assert out["data"]["acknowledged"] is True
        assert "check" not in out["data"]
    finally:
        core.close()


def test_checked_navigation_outcome_on_a_listing_is_accepted_without_a_confirm_round_trip():
    core = session("/search?q=case")
    try:
        first = core.done({"answered": NAVIGATED}, schema=SCHEMA, check=True)
        assert first["data"]["acknowledged"] is True
        assert "confirm_final_page" not in issue_kinds(first)
    finally:
        core.close()


def test_checked_value_answer_has_no_final_page_confirm():
    core = session("/search?q=case")
    try:
        out = core.done({"answered": answer(["Item 1"])}, schema=SCHEMA, check=True)
        assert out["data"]["acknowledged"] is True
        assert "confirm_final_page" not in issue_kinds(out)
    finally:
        core.close()


def test_checked_navigation_outcome_on_a_detail_page_is_accepted_without_confirm():
    core = session("/search?q=case", "/case-black.html")
    try:
        out = core.done({"answered": NAVIGATED}, schema=SCHEMA, check=True)
        assert out["data"]["acknowledged"] is True
        assert "confirm_final_page" not in issue_kinds(out)
    finally:
        core.close()
