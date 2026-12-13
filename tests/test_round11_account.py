"""Round 11 regression tests for generic account order-history reads."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from grounder.extract.web import extract_page_sync
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.web import WebAdapter

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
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
        browser_page.goto((FIXTURES / f"{name}.html").resolve().as_uri())
        return extract_page_sync(browser_page)

    return run


def cell(row, column):
    return next((item for item in row.cells if item.column == column), None)


def test_order_history_pager_exposes_total_page_size_and_limiter(extract):
    page = extract("account_order_history_page1")
    orders = next(collection for collection in page.collections if collection.label == "Orders")
    assert len(orders.rows) == 4
    assert orders.coverage["total"] == 9
    assert orders.pager is not None
    assert orders.pager["next_ref"] is not None
    assert orders.pager["page_size"] == 4
    assert orders.pager["limiter"]["label"] == "Items per page"
    assert orders.pager["limiter"]["value"] == "4"
    action = cell(orders.rows[0], "action")
    assert action is not None and action.href == "/orders/100000009"


def test_order_detail_extracts_items_totals_fields_and_page_facts(extract):
    page = extract("account_order_detail_100000001")
    items = next(collection for collection in page.collections if collection.label == "Items Ordered")
    assert items.kind == "table"
    first = items.rows[0]
    assert cell(first, "product-name").text.startswith("Aurora Desk Lamp")
    assert cell(first, "sku").text == "AUR-LAMP-1"
    assert cell(first, "price").value == 18
    assert cell(first, "qty").value == 2
    assert cell(first, "subtotal").value == 36
    assert cell(first, "option-color").text == "Brass"

    key_values = {
        collection.label: {
            cell(row, "field").text: cell(row, "value").text
            for row in collection.rows
        }
        for collection in page.collections
        if collection.kind == "key_value"
    }
    assert key_values["Items Ordered Totals"]["Grand Total"] == "$36.00"
    assert key_values["Order Information"]["Shipping Method"] == "Flat Rate - Fixed"
    assert "Portland, OR 97205" in key_values["Order Information"]["Shipping Address"]
    assert key_values["Order Information"]["Payment Method"] == "Check / Money order"
    assert key_values["Summary"]["Status"] == "Complete"
    assert key_values["Summary"]["Date"] == "March 14, 2023"


class AccountFixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        name = None
        if parsed.path in {"/", "/account"}:
            name = "account_dashboard"
        elif parsed.path == "/orders":
            page = int((query.get("p") or ["1"])[0])
            if 1 <= page <= 3:
                name = f"account_order_history_page{page}"
        elif parsed.path.startswith("/orders/"):
            order = parsed.path.rsplit("/", 1)[-1]
            if order in {"100000001", "100000007", "100000009"}:
                name = f"account_order_detail_{order}"
        if name is None:
            payload = b"not found"
            self.send_response(404)
        else:
            payload = (FIXTURES / f"{name}.html").read_bytes()
            self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return


@pytest.fixture(scope="module")
def account_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), AccountFixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture()
def web_core():
    adapter = WebAdapter(headless=True, settle_ms=20)
    core = GrounderCore(adapter)
    yield core
    core.close()


def open_orders(core: GrounderCore, base: str):
    opened = core.open(f"{base}/orders")
    assert "error" not in opened, opened
    return opened


def test_traversed_history_is_typed_filterable_sorted_and_linked(web_core, account_server):
    open_orders(web_core, account_server)
    result = web_core.read_rows(
        "Orders",
        scope="traverse",
        sort=[("Date", "desc")],
        limit=9,
    )
    assert "error" not in result, result
    data = result["data"]
    assert data["row_count"] == 9
    assert data["coverage"]["complete"] is True
    assert data["coverage"]["total"] == 9
    assert data["rows"][0][0] == 100000009
    assert data["rows"][-1][0] == 100000001
    links = data["links"]
    assert len(links) == data["row_count"] == 9
    assert links[0] == "/orders/100000009"
    assert data["link_call"] == {"tool": "open", "arguments": {"destination": "<link>"}}
    assert "row_links" not in data

    envelope_chars = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    baseline = json.loads(json.dumps(result))
    for key in ("links", "link_call", "row_links", "links_note"):
        baseline["data"].pop(key, None)
    baseline_chars = len(json.dumps(baseline, ensure_ascii=False, separators=(",", ":")))
    assert envelope_chars <= int(baseline_chars * 1.25)

    visible = web_core.read_rows("Orders", limit=1, detail="full")
    assert "error" not in visible, visible
    assert visible["data"]["row_link_details"][0]["ref"]

    latest_complete = web_core.read_rows(
        "Orders",
        where=[("Status", "eq", "Complete")],
        sort=[("Date", "desc")],
        limit=1,
    )
    assert "error" not in latest_complete, latest_complete
    assert latest_complete["data"]["rows"][0][0] == 100000009
    assert latest_complete["data"]["coverage"]["complete"] is True

    march = web_core.read_rows(
        "Orders",
        scope="traverse",
        where=[("Date", "date_in_period", ["2023-03-01", "2023-03-31"])],
    )
    assert "error" not in march, march
    assert march["data"]["rows"] == [[100000001, "2023-03-14", "Avery Stone", {"value": 36, "currency": "USD", "currency_symbol": "$"}, "Complete", "View Order"]]


def test_order_detail_open_receipt_contains_compact_fields(web_core, account_server):
    opened = web_core.open(f"{account_server}/orders/100000001", detail="compact")
    assert "error" not in opened, opened
    collection = opened["data"].get("collection") or {}
    assert collection.get("name") == "Items Ordered"
    key_values = collection.get("key_values") or {}
    assert key_values["Summary"]["Status"] == "Complete"
    assert key_values["Summary"]["Date"] == "March 14, 2023"
    assert key_values["Order Information"]["Shipping Method"] == "Flat Rate - Fixed"
    assert key_values["Order Information"]["Payment Method"] == "Check / Money order"
    assert key_values["Items Ordered Totals"]["Grand Total"] == "$36.00"
    handles = (opened["data"].get("handles") or {}).get("collections") or []
    inlined = [item for item in handles if item.get("name") in key_values]
    assert inlined
    assert all("first_rows" not in item for item in inlined)
    assert all(set(item) <= {"handle", "name", "kind", "total"} for item in inlined)


def test_lookup_rows_finds_item_across_bounded_detail_pages(web_core, account_server):
    open_orders(web_core, account_server)
    script = """
return await lookupRows(
  'Orders',
  {sort: [['Date', 'desc']]},
  'Items Ordered',
  {where: [['Product Name', 'contains', 'Aurora']], limit: 2},
  {budget: 3, match_limit: 2}
)
"""
    result = web_core.run(script)
    assert "error" not in result, result
    returned = result["data"]["returned"]
    assert returned["linked"][0]["matches"]
    assert returned["linked"][0]["values"][0] == 100000009
    assert returned["linked_coverage"]["matched"] == 2
    assert returned["linked_coverage"]["errors"] == 6
    assert returned["row_count"] == 9


def test_lookup_rows_reports_an_incomplete_linked_scan_honestly(web_core, account_server):
    open_orders(web_core, account_server)
    script = """
return await lookupRows(
  'Orders',
  {sort: [['Date', 'desc']]},
  'Items Ordered',
  {where: [['Product Name', 'contains', 'No Such Product']], limit: 1},
  {budget: 2}
)
"""
    result = web_core.run(script)
    assert "error" not in result, result
    returned = result["data"]["returned"]
    assert all(not item.get("matches") for item in returned["linked"])
    assert returned["linked_coverage"]["matched"] == 0
    assert returned["linked_coverage"]["errors"] == 6
    assert returned["linked_coverage"]["scan_complete"] is False
    assert "not verified" in returned["linked_note"]
