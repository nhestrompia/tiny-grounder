"""Transport tests for bounded server-side static HTML fetching."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from grounder_tool.server.static_http import fetch_html_documents


class StaticHandler(BaseHTTPRequestHandler):
    requests: list[tuple[str, str, str]] = []

    def do_GET(self):
        StaticHandler.requests.append((self.path, self.headers.get("user-agent", ""), self.headers.get("cookie", "")))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("location", self.headers.get("x-target", ""))
            self.end_headers()
            return
        body = f"<html><title>ok</title><body>{self.path}</body></html>".encode()
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def serve(handler=StaticHandler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def stop(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_static_http_preserves_order_cookies_and_browser_user_agent():
    StaticHandler.requests.clear()
    server, thread = serve()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        out = fetch_html_documents(
            [f"{base}/one", f"{base}/two"],
            origin=base,
            cookies=[{"name": "session", "value": "abc", "domain": "127.0.0.1"}],
            concurrency=2,
            max_bytes=10_000,
            user_agent="BrowserUA/1.0",
        )
    finally:
        stop(server, thread)
    assert [item["ok"] for item in out] == [True, True]
    assert [item["url"].rsplit("/", 1)[-1] for item in out] == ["one", "two"]
    assert [item["bytes"] for item in out] == [len(f"<html><title>ok</title><body>/{name}</body></html>") for name in ("one", "two")]
    assert all(request[1] == "BrowserUA/1.0" for request in StaticHandler.requests)
    assert all(request[2] == "session=abc" for request in StaticHandler.requests)


def test_static_http_rejects_cross_origin_redirect_before_following_it():
    class RedirectHandler(StaticHandler):
        target = ""

        def do_GET(self):
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("location", self.target)
                self.end_headers()
                return
            super().do_GET()

    class TargetHandler(StaticHandler):
        hits = 0

        def do_GET(self):
            type(self).hits += 1
            super().do_GET()

    redirect_server, redirect_thread = serve(RedirectHandler)
    target_server, target_thread = serve(TargetHandler)
    try:
        base = f"http://127.0.0.1:{redirect_server.server_port}"
        RedirectHandler.target = f"http://127.0.0.1:{target_server.server_port}/stolen"
        out = fetch_html_documents([f"{base}/redirect"], origin=base, cookies=[], concurrency=1, max_bytes=10_000)
    finally:
        stop(redirect_server, redirect_thread)
        stop(target_server, target_thread)
    assert out[0]["ok"] is False
    assert "redirect left the same origin" in out[0]["error"]
    assert TargetHandler.hits == 0


def test_cookies_follow_browser_rules_for_path_and_secure():
    from grounder_tool.server.static_http import _cookie_header

    cookies = [
        {"name": "session", "value": "a", "domain": "shop.test", "path": "/"},
        {"name": "admin", "value": "b", "domain": "shop.test", "path": "/admin"},
        {"name": "tracker", "value": "c", "domain": "other.test", "path": "/"},
        {"name": "secure_only", "value": "d", "domain": "shop.test", "path": "/", "secure": True},
    ]
    assert _cookie_header(cookies, "http://shop.test/catalog?p=2") == "session=a"
    assert _cookie_header(cookies, "http://shop.test/admin/orders") == "admin=b; session=a"
    assert _cookie_header(cookies, "http://shop.test/administrator") == "session=a"
    assert _cookie_header(cookies, "https://shop.test/catalog") == "secure_only=d; session=a"


def test_static_http_marks_timeouts_as_retryable_transport_results():
    class SlowHandler(StaticHandler):
        def do_GET(self):
            import time

            time.sleep(0.15)
            super().do_GET()

    server, thread = serve(SlowHandler)
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        out = fetch_html_documents([f"{base}/slow"], origin=base, cookies=[], concurrency=1, max_bytes=10_000, timeout_seconds=0.05)
    finally:
        stop(server, thread)
    assert out[0]["ok"] is False
    assert out[0]["timeout"] is True
    assert out[0]["elapsed_seconds"] > 0
