"""An action that opens a slow page waits for it instead of reporting a blank or old page as the result."""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.web import WebAdapter

HOME = b"""<!doctype html><title>Home</title><form action="/late-body"><input name="q" aria-label="Search"></form>
<a href="/late-headers">Late headers</a> <a href="/nothing">Nothing</a> <a href="/file">File</a>"""
DELAY = 3.6  # longer than the 3 seconds an action used to wait


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/nothing":
            self.send_response(204)
            self.end_headers()
            return
        if path == "/late-headers":
            time.sleep(DELAY)
        self.send_response(200)
        if path == "/file":
            self.send_header("Content-Disposition", "attachment; filename=a.txt")
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        if path == "/":
            self.wfile.write(HOME)
        elif path == "/late-body":
            self.wfile.write(b"<!doctype html>" + b" " * 4096)
            self.wfile.flush()
            time.sleep(DELAY)
            self.wfile.write(b"<title>Results</title><h1>Results</h1><a href='/'>Home again</a>")
        else:
            self.wfile.write(b"<title>Arrived</title><h1>Arrived</h1>")


@pytest.fixture()
def core():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    out = GrounderCore(WebAdapter(headless=True, settle_ms=50))
    opened = out.open(f"http://127.0.0.1:{server.server_port}/")
    assert "error" not in opened, opened
    yield out
    out.close()
    server.shutdown()


def ref(core, text):
    return core.find_text(text)["data"]["matches"][0]["ref"]


def title(core):
    return core.snapshot()["data"]["surface"]["title"]


def test_submitting_a_search_waits_for_a_slow_body(core):
    out = core.act({"op": "type", "ref": ref(core, "Search"), "text": "x", "submit": True})
    assert "error" not in out, out
    assert title(core) == "Results"


def test_clicking_a_link_waits_for_slow_headers(core):
    out = core.act({"op": "click", "ref": ref(core, "Late headers")})
    assert "error" not in out, out
    assert title(core) == "Arrived"


@pytest.mark.parametrize("link", ["Nothing", "File"])
def test_a_link_that_never_becomes_a_page_does_not_wait(core, link):
    target = ref(core, link)
    started = time.monotonic()
    out = core.act({"op": "click", "ref": target})
    assert "error" not in out, out
    assert time.monotonic() - started < 3
    assert title(core) == "Home"
