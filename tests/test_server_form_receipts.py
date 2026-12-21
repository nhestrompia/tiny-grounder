"""Compact primary-form controls in open and act receipts."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.form_receipt import receipt_form_controls
from grounder_tool.server.refs import SurfaceState, commit_page
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.web import WebAdapter

FORM_HTML = """<!doctype html><title>Report</title>
<header><label>Site search<input id="hs"></label><button>Search</button></header>
<main><h1>Report filters</h1>
<form onsubmit="window.submitted=true;return false">
<label for="from">From date</label><input id="from" type="date">
<label for="status">Status</label><select id="status"><option>All</option><option>Open</option><option>Closed</option><option>Archived</option><option>Draft</option><option>Paid</option><option>Cancelled</option></select>
<label for="q">Keyword</label><input id="q" type="text">
<label for="notes">Notes</label><textarea id="notes"></textarea>
<button type="submit">Run report</button>
</form><section class="results"></section></main>
<footer><label>Newsletter<input id="nl"></label><button type="submit">Join</button></footer>"""


class FormHandler(BaseHTTPRequestHandler):
    html = FORM_HTML

    def log_message(self, *args):
        return

    def do_GET(self):
        body = self.html.encode()
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def form_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FormHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def make_core(**adapter_kwargs):
    policy = SafetyPolicy(disabled_rule_ids=frozenset({"shared.blocked.submit"}))
    return GrounderCore(WebAdapter(headless=True, settle_ms=20, safety_policy=policy, **adapter_kwargs))


def test_open_receipt_exposes_compact_labelled_form_controls(form_server):
    core = make_core()
    try:
        out = core.open(f"{form_server.base_url}/", detail="compact")
        assert "error" not in out
        form = out["data"]["form"]
        labels = [item["label"] for item in form]
        assert labels == ["From date", "Status", "Keyword", "Notes", "Run report"]
        assert "Site search" not in labels and "Newsletter" not in labels
        status = next(item for item in form if item["label"] == "Status")
        assert status["role"] == "combobox"
        assert status["value"] == "All"
        assert status["options"] == ["All", "Open", "Closed", "Archived", "Draft", "Paid"]
        submit = form[-1]
        assert submit["kind"] == "submit" and submit["ref"].startswith("web-1:r")
        assert len(form) <= 12
        assert len(json.dumps(form, ensure_ascii=False, separators=(",", ":"))) <= 900
    finally:
        core.close()


def test_batch_fill_receipt_refreshes_form_refs_and_submit_can_be_used(form_server):
    core = make_core()
    try:
        opened = core.open(f"{form_server.base_url}/", detail="compact")
        form = opened["data"]["form"]
        refs = {item["label"]: item["ref"] for item in form}
        batch = [
            {"op": "type", "ref": refs["Keyword"], "text": "alpha", "replace": True},
            {"op": "select_option", "ref": refs["Status"], "values": ["Open"]},
        ]
        filled = core.act(batch)
        assert "error" not in filled
        updated = filled["data"]["form"]
        by_label = {item["label"]: item for item in updated}
        assert by_label["Keyword"]["value"] == "alpha"
        assert by_label["Status"]["value"] == "Open"
        submit_ref = by_label["Run report"]["ref"]
        assert submit_ref != refs["Run report"]  # input state changed the revision; the receipt gives fresh refs
        clicked = core.act({"op": "click", "ref": submit_ref})
        assert "error" not in clicked, clicked.get("error")
        assert clicked["data"]["dispatched"] is True
    finally:
        core.close()


def control_page(with_rows: bool, kind: str) -> Page:
    elements = [
        Element(0, "textbox", "Keyword", node_id="n1", tag="input", value=""),
        Element(1, "button", "Run report", node_id="n2", tag="button"),
    ]
    rows = [Row("r1", cells=[Cell("name", "alpha")])] if with_rows else []
    collection = Collection("c1", kind, "Results", [{"id": "name", "label": "Name"}], rows, {"seen": len(rows), "total": len(rows), "complete": True})
    page = Page("p", "http://x/", "test", "T", [800, 600], [800, 600], elements, collections=[collection])
    page.form_controls = [
        {"element": 0, "kind": "field"},
        {"element": 1, "kind": "submit"},
    ]
    return page


def test_form_is_omitted_when_listing_or_detail_collection_has_rows():
    for kind in ("table", "key_value"):
        state = SurfaceState("s-1", "fake", "test")
        page = control_page(with_rows=True, kind=kind)
        commit_page(state, page)
        assert receipt_form_controls(state, page) == []


def test_fallback_form_is_bounded_and_excludes_row_controls():
    elements = [
        Element(0, "textbox", "Keyword", node_id="n1", tag="input", value=""),
        Element(1, "button", "Run report", node_id="n2", tag="button"),
        Element(2, "textbox", "Row editor", node_id="n3", tag="input", value=""),
    ]
    row = Row("r1", cells=[Cell("name", "alpha", ref=2)], actions=[2])
    empty = Collection("c1", "table", "Results", [{"id": "name", "label": "Name"}], [], {"seen": 0, "complete": True})
    secondary = Collection("c2", "table", "Audit", [{"id": "name", "label": "Name"}], [row], {"seen": 1, "complete": True})
    page = Page("p", "http://x/", "test", "T", [800, 600], [800, 600], elements, collections=[empty, secondary])
    state = SurfaceState("s-1", "fake", "test")
    commit_page(state, page)
    form = receipt_form_controls(state, page)
    assert [item["label"] for item in form] == ["Keyword", "Run report"]
    assert len(form) <= 12
    assert len(json.dumps(form, separators=(",", ":"))) <= 900


def test_desktop_form_survives_a_file_listing_collection():
    state = SurfaceState("uia-1", "uia", "desktop.window")
    page = control_page(with_rows=True, kind="table")
    page.elements.append(Element(2, "button", "Save", node_id="n3", tag="button"))
    for element in page.elements:
        element.active_region = True
    page.form_controls = None
    commit_page(state, page)
    form = receipt_form_controls(state, page)
    assert [item["label"] for item in form] == ["Keyword", "Run report", "Save"]
def test_desktop_fallback_form_requires_a_submit_affordance():
    elements = [
        Element(0, "textbox", "Document body", node_id="n1", tag="AXTextArea", value="hello"),
        Element(1, "slider", "Line weight", node_id="n2", tag="AXSlider", value="1"),
    ]
    page = Page("p", "ax://x/", "test", "Editor", [800, 600], [800, 600], elements)
    state = SurfaceState("ax-1", "ax", "desktop.window")
    commit_page(state, page)
    assert receipt_form_controls(state, page) == []


def test_desktop_fallback_form_keeps_field_and_native_submit():
    elements = [
        Element(0, "textbox", "Save As", node_id="n1", tag="AXTextField", value=""),
        Element(1, "button", "Save", node_id="n2", tag="AXButton", active_region=True),
        Element(2, "button", "Cancel", node_id="n3", tag="AXButton"),
    ]
    page = Page("p", "ax://x/", "test", "Save", [800, 600], [800, 600], elements)
    state = SurfaceState("ax-1", "ax", "desktop.window")
    commit_page(state, page)
    assert [item["label"] for item in receipt_form_controls(state, page)] == ["Save As", "Save"]


def test_desktop_form_budget_preserves_native_submit_over_trailing_fields():
    elements = [
        *(Element(index, "checkbox", f"Repeat day {index} with a long label", node_id=f"n{index}", tag="AXCheckBox") for index in range(10)),
        Element(10, "textbox", "Alarm", node_id="n10", tag="AXTextField", value=""),
        Element(11, "button", "Save", node_id="n11", tag="AXButton", active_region=True),
    ]
    page = Page("p", "ax://x/", "test", "Alarm", [800, 600], [800, 600], list(elements))
    state = SurfaceState("ax-1", "ax", "desktop.window")
    commit_page(state, page)
    form = receipt_form_controls(state, page)
    assert form[-1]["label"] == "Save"
    assert len(json.dumps(form, separators=(",", ":"))) <= 1200


def test_desktop_toolbar_menu_button_does_not_create_a_form():
    elements = [
        Element(0, "textbox", "Document body", node_id="n0", tag="AXTextArea", value="body"),
        Element(1, "button", "Save", node_id="n1", tag="AXMenuButton"),
    ]
    page = Page("p", "ax://x/", "test", "Editor", [800, 600], [800, 600], elements)
    state = SurfaceState("ax-1", "ax", "desktop.window")
    commit_page(state, page)
    assert receipt_form_controls(state, page) == []

def test_desktop_form_keeps_disambiguating_positional_context():
    elements = [
        Element(0, "text", "Starts:", node_id="l0", tag="AXStaticText"),
        Element(1, "textbox", "2026-12-14 06:00:00", node_id="n1", tag="AXDateTimeArea", value="2026-12-14 06:00:00",
                context="Calendar · Starts: start-datepicker · Ends:"),
        Element(2, "textbox", "2026-12-14 06:00:00", node_id="n2", tag="AXDateTimeArea", value="2026-12-14 06:00:00",
                context="Calendar · Starts: start-timepicker · Ends:"),
        Element(3, "button", "Show", node_id="n3", tag="AXButton", active_region=True),
    ]
    page = Page("p", "ax://x/", "test", "Calendar", [800, 600], [800, 600], elements)
    state = SurfaceState("ax-1", "ax", "desktop.window")
    commit_page(state, page)
    form = receipt_form_controls(state, page)
    assert form[0]["context"] == "Starts: start-datepicker · Ends:"
    assert form[1]["context"] == "Starts: start-timepicker · Ends:"
    assert "value" not in form[0]
    assert form[0]["input_hint"] == "type full date/time directly; no initial click"
