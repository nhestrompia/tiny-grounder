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


def test_exhausted_deadline_does_not_create_http_client(monkeypatch):
    import grounder_tool.server.static_http as transport

    monkeypatch.setattr(transport.time, "monotonic", lambda: 10.0)

    def unexpected_client(**kwargs):
        raise AssertionError("expired work must not start a client")

    monkeypatch.setattr(transport.httpx, "Client", unexpected_client)
    urls = ["https://shop.test/one", "https://shop.test/two"]
    results = fetch_html_documents(urls, origin=urls[0], cookies=[], concurrency=2, max_bytes=100, deadline=10.0)
    assert [item["url"] for item in results] == urls
    assert all(item["deadline_exceeded"] for item in results)


def test_redirect_requests_recalculate_timeout_from_remaining_budget(monkeypatch):
    import httpx
    import grounder_tool.server.static_http as transport

    now = [10.0]
    monkeypatch.setattr(transport.time, "monotonic", lambda: now[0])
    timeouts = []

    def handle(request):
        timeouts.append(request.extensions["timeout"])
        now[0] += 0.4
        return httpx.Response(302, headers={"location": "/next"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        result = transport._fetch_one(client, "https://shop.test/start", "https://shop.test", 100, [], deadline=11.0)
    assert result["deadline_exceeded"] is True
    assert len(timeouts) == 3
    assert all(0 < options["read"] <= 1.0 for options in timeouts)
    assert timeouts[1]["read"] < timeouts[0]["read"]
    assert timeouts[2]["read"] < timeouts[1]["read"]


def test_streamed_body_stops_at_deadline_before_reading_more_chunks(monkeypatch):
    import httpx
    import grounder_tool.server.static_http as transport

    now = [10.0]
    monkeypatch.setattr(transport.time, "monotonic", lambda: now[0])
    chunks_read = []

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            for index in range(5):
                now[0] += 0.6
                chunks_read.append(index)
                yield b"<html>"

    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Body()))) as client:
        result = transport._fetch_one(client, "https://shop.test/start", "https://shop.test", 100, [], deadline=11.0)
    assert result["deadline_exceeded"] is True
    assert chunks_read == [0, 1]


def test_http_workers_stop_scheduling_at_deadline_and_preserve_slots(monkeypatch):
    import httpx
    import grounder_tool.server.static_http as transport

    now = [10.0]
    monkeypatch.setattr(transport.time, "monotonic", lambda: now[0])
    requests = []
    original_client = httpx.Client

    def handle(request):
        requests.append(str(request.url))
        now[0] += 0.6
        return httpx.Response(200, text="<html>ok</html>", headers={"content-type": "text/html"})

    monkeypatch.setattr(transport.httpx, "Client", lambda **kwargs: original_client(transport=httpx.MockTransport(handle), **kwargs))

    class ImmediateThread:
        def __init__(self, *, target, args, daemon):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

        def join(self, timeout=None):
            assert timeout == 0.0

    monkeypatch.setattr(transport.threading, "Thread", ImmediateThread)
    urls = [f"https://shop.test/{index}" for index in range(4)]
    results = fetch_html_documents(urls, origin=urls[0], cookies=[], concurrency=1, max_bytes=100, deadline=11.0)
    assert requests == urls[:2]
    assert results[0]["ok"] is True
    assert all(item["deadline_exceeded"] for item in results[1:])
    assert [item["url"] for item in results] == urls


def test_deadline_join_returns_completed_slots_without_waiting_for_unfinished_workers(monkeypatch):
    import grounder_tool.server.static_http as transport

    now = [10.0]
    monkeypatch.setattr(transport.time, "monotonic", lambda: now[0])
    pending = []

    class PendingThread:
        def __init__(self, *, target, args, daemon):
            self.output = args[6]
            pending.append(self)

        def start(self):
            self.output[0] = {"url": "https://shop.test/one", "ok": True, "html": "<html>ok</html>"}

        def join(self, timeout=None):
            assert timeout == 1.0
            now[0] += timeout

    monkeypatch.setattr(transport.threading, "Thread", PendingThread)
    urls = ["https://shop.test/one", "https://shop.test/two"]
    results = fetch_html_documents(urls, origin=urls[0], cookies=[], concurrency=1, max_bytes=100, deadline=11.0)
    assert results[0]["ok"] is True
    assert results[1]["deadline_exceeded"] is True
    pending[0].output[1] = {"url": urls[1], "ok": True}
    assert results[1]["deadline_exceeded"] is True


def test_web_static_adapter_forwards_deadline_and_retains_unfinished_positions(monkeypatch):
    from types import SimpleNamespace
    import grounder_tool.server.static_http as transport
    from grounder_tool.server.web import WebAdapter

    import grounder_tool.server.web as web
    monkeypatch.setattr(web.time, "monotonic", lambda: 10.0)

    urls = ["https://shop.test/one", "https://shop.test/two", "https://shop.test/three"]

    def fetch(requested, **kwargs):
        assert requested == urls
        assert kwargs["deadline"] == 10.75
        return [
            {"url": urls[0], "ok": True, "html": "<html>ok</html>"},
            {"url": urls[1], "ok": False, "deadline_exceeded": True},
            {"url": urls[2], "ok": True, "html": "<html>ok</html>"},
        ]

    def evaluate(script, arg):
        return [{"url": item["url"], "ok": True, "collections": []} for item in arg["items"]]

    monkeypatch.setattr(transport, "fetch_html_documents", fetch)
    adapter = WebAdapter.__new__(WebAdapter)
    adapter._context = None
    adapter._static_user_agent = "UA"
    adapter._page = lambda surface: SimpleNamespace(url="https://shop.test", evaluate=evaluate)
    adapter._guard = lambda callback: callback()
    results = adapter.fetch_static_collections("s", urls, deadline=11.0)
    assert [item["url"] for item in results] == urls
    assert [item["ok"] for item in results] == [True, False, True]
    assert results[1]["deadline_exceeded"] is True


def test_web_static_extraction_skips_expired_work_and_bounds_parse_batches(monkeypatch):
    from types import SimpleNamespace
    import grounder_tool.server.static_http as transport
    import grounder_tool.server.web as web

    now = [10.0]
    monkeypatch.setattr(web.time, "monotonic", lambda: now[0])
    urls = [f"https://shop.test/{index}" for index in range(5)]
    batches = []
    expire_during_http = [False]

    def fetch(requested, **kwargs):
        assert kwargs["deadline"] == 10.75
        if expire_during_http[0]:
            now[0] = 11.0
        return [{"url": url, "ok": True, "html": "<html>ok</html>"} for url in requested]

    def evaluate(script, arg):
        batches.append([item["url"] for item in arg["items"]])
        assert arg["maxRows"] == 17
        now[0] = 11.0
        return [{"url": item["url"], "ok": True, "collections": []} for item in arg["items"]]

    monkeypatch.setattr(transport, "fetch_html_documents", fetch)
    adapter = web.WebAdapter.__new__(web.WebAdapter)
    adapter._context = None
    adapter._static_user_agent = "UA"
    adapter._page = lambda surface: SimpleNamespace(url="https://shop.test", evaluate=evaluate)
    adapter._guard = lambda callback: callback()
    result = adapter.fetch_static_collections("s", urls, deadline=11.0, max_rows=17)
    assert batches == [urls[:2]]
    assert [item["url"] for item in result] == urls
    assert all(item["ok"] for item in result[:2])
    assert all(item["deadline_exceeded"] for item in result[2:])
    assert all("html" not in item for item in result)

    now[0] = 10.0
    batches.clear()
    expire_during_http[0] = True
    result = adapter.fetch_static_collections("s", urls, deadline=11.0)
    assert batches == []
    assert all(item["deadline_exceeded"] for item in result)
