from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.web import WebAdapter

FIXTURES = Path(__file__).parent / "fixtures"


def test_open_follows_css_hover_menu_hierarchy_to_canonical_leaf():
    html = (FIXTURES / "navigation_hover_menu.html").read_text()
    table = '<table aria-label="Products"><thead><tr><th>Name</th></tr></thead><tbody><tr><td>Canvas tent</td></tr></tbody></table>'

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body_html = html
            if self.path.startswith("/shop/outdoors/tents"):
                body_html = body_html.replace("Hover navigation fixture", "Tents").replace(
                    "<h1>Store home</h1>", "<h1>Tents</h1>" + table
                )
            body = body_html.encode()
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    adapter = WebAdapter(headless=True, settle_ms=20)
    core = GrounderCore(adapter)
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        initial = core.open(base + "/")
        assert "error" not in initial, initial
        assert initial["data"]["status"] == "arrived"
        out = core.open("Shop > Outdoors > Tents")
        assert "error" not in out, out
        assert out["data"]["status"] == "arrived"
        assert out["data"]["identity"]["url"].endswith("/shop/outdoors/tents")
    finally:
        core.close()
        server.shutdown()
        server.server_close()


def test_open_admin_sales_orders_uses_unambiguous_hidden_menu_path():
    html = (FIXTURES / "navigation_admin_nested.html").read_text()
    table = '<table aria-label="Orders"><thead><tr><th>Id</th></tr></thead><tbody><tr><td>1</td></tr></tbody></table>'

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body_html = html
            if self.path.startswith("/admin/reports/report_sales/sales/"):
                body_html = body_html.replace("Admin navigation fixture", "Orders Report").replace(
                    "<h1>Dashboard</h1>", "<h1>Orders Report</h1>" + table
                )
            if self.path.startswith("/admin/sales/order/"):
                body_html = body_html.replace("Admin navigation fixture", "Orders").replace(
                    "<h1>Dashboard</h1>", "<h1>Orders</h1>" + table
                )
            body = body_html.encode()
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    adapter = WebAdapter(headless=True, settle_ms=20)
    core = GrounderCore(adapter)
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        initial = core.open(base + "/")
        assert "error" not in initial, initial
        out = core.open("Sales > Orders")
        assert "error" not in out, out
        assert out["data"]["status"] == "arrived"
        assert out["data"]["identity"]["url"].endswith("/admin/sales/order/")
        report = core.open("Reports > Sales > Orders")  # same leaf and parent label, different menu branch
        assert "error" not in report, report
        assert report["data"]["status"] == "arrived"
        assert report["data"]["identity"]["url"].endswith("/admin/reports/report_sales/sales/")
    finally:
        core.close()
        server.shutdown()
        server.server_close()
