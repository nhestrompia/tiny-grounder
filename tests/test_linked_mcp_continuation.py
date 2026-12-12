from __future__ import annotations

import copy
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from tests.test_server_mcp import SyncMCP, call

REPO = Path(__file__).resolve().parents[1]
ROW_COUNT = 37
PAGE_SIZE = 4
DETAIL_DELAY_SECONDS = 0.1


def _listing_html(mode: str, page_number: int, page_size: int) -> str:
    start = (page_number - 1) * page_size
    end = min(start + page_size, ROW_COUNT)
    rows = "".join(
        f'<tr><td data-th="Order #" class="col id">{100000000 + index}</td>'
        f'<td data-th="Date" class="col date">2024-01-{(index % 28) + 1:02d}</td>'
        f'<td data-th="Action" class="col actions"><a class="action view" href="/detail/{100000000 + index}"><span>View Order</span></a></td></tr>'
        for index in range(start, end)
    )
    next_href = ""
    if end < ROW_COUNT:
        if mode == "static":
            next_href = f"/orders?p={page_number + 1}&limit={page_size}"
        else:
            next_href = f"/orders/page/{page_number + 1}"
    next_link = f'<a class="action next" href="{next_href}" title="Next"><span>Next</span></a>' if next_href else ""
    limiter = ""
    if mode == "static":
        selected_small = "selected" if page_size == PAGE_SIZE else ""
        selected_large = "selected" if page_size == 40 else ""
        limiter = (
            '<div class="limiter"><label for="limiter">Show</label>'
            f'<select id="limiter" name="limit" aria-label="Items per page"><option value="4" {selected_small}>4</option>'
            f'<option value="40" {selected_large}>40</option></select><span>per page</span></div>'
        )
    return f"""<!doctype html><title>Orders</title><body><main><h1>Orders</h1>
<p class="toolbar-amount"><span>Items <span class="toolbar-number">{start + 1}</span> to <span class="toolbar-number">{end}</span> of <span class="toolbar-number">{ROW_COUNT}</span> total</span></p>
{limiter}
<div class="pages"><ul class="items pages-items"><li class="item pages-item-next">{next_link}</li></ul></div>
<table class="data table" aria-label="Orders"><thead><tr><th>Order #</th><th>Date</th><th>Action</th></tr></thead><tbody>{rows}</tbody></table>
</main></body>"""


class LinkedContinuationHandler(BaseHTTPRequestHandler):
    mode = "static"

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/detail/"):
            time.sleep(DETAIL_DELAY_SECONDS)
            body = b"<!doctype html><title>Order detail</title><main><p>needle detail</p></main>"
        elif self.mode == "static" and parsed.path == "/orders":
            query = parse_qs(parsed.query)
            page_number = int((query.get("p") or ["1"])[0])
            page_size = int((query.get("limit") or [str(PAGE_SIZE)])[0])
            body = _listing_html("static", page_number, page_size).encode()
        elif self.mode == "dynamic" and (parsed.path == "/orders" or parsed.path.startswith("/orders/page/")):
            page_number = 1 if parsed.path == "/orders" else int(parsed.path.rsplit("/", 1)[-1])
            body = _listing_html("dynamic", page_number, PAGE_SIZE).encode()
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


def _server(mode: str):
    class Handler(LinkedContinuationHandler):
        pass

    Handler.mode = mode
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _copyable_scan_reaches_completion(base: str) -> None:
    client = SyncMCP(extra_args=("--no-desktop",), module=str(REPO / "tests" / "mcp_linked_budget_runner.py")).start()
    try:
        opened = call(client, "open", {"destination": f"{base}/orders"})
        assert "error" not in opened, opened
        first_arguments = {
            "collection": "Orders",
            "scope": "traverse",
            "columns": ["Order #", "Date"],
            "linked": "needle",
        }
        outcome = call(client, "read_rows", first_arguments)
        assert "error" not in outcome, outcome
        first_coverage = outcome["data"]["linked_coverage"]
        assert first_coverage["returned"] == ROW_COUNT
        assert first_coverage["unchecked"] > 0

        for _step in range(8):
            coverage = outcome["data"]["linked_coverage"]
            if coverage["scan_complete"]:
                break
            guidance = outcome["data"]["coverage_guidance"]["next_call"]
            assert guidance["tool"] == "read_rows"
            arguments = copy.deepcopy(guidance["arguments"])
            outcome = call(client, "read_rows", arguments)
            assert "error" not in outcome, outcome
            assert outcome.get("error", {}).get("code") != "invalid_cursor"
        else:
            pytest.fail("linked scan did not complete after eight copyable continuations")

        coverage = outcome["data"]["linked_coverage"]
        assert coverage["scan_complete"] is True
        assert coverage["returned"] == ROW_COUNT
        assert coverage["verified"] == ROW_COUNT
        assert coverage["unchecked"] == 0
    finally:
        client.close()


def test_copyable_linked_continuation_completes_static_http_population():
    server = _server("static")
    try:
        _copyable_scan_reaches_completion(f"http://127.0.0.1:{server.server_port}")
    finally:
        server.shutdown()
        server.server_close()


def test_copyable_linked_continuation_completes_browser_traversed_population():
    server = _server("dynamic")
    try:
        _copyable_scan_reaches_completion(f"http://127.0.0.1:{server.server_port}")
    finally:
        server.shutdown()
        server.server_close()
