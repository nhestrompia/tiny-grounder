"""Concurrency contract for same-origin static population fetches."""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from grounder_tool.server.static_http import fetch_html_documents


def test_static_html_fetching_overlaps_parallel_pages():
    starts: list[float] = []
    started_at = time.monotonic()

    class SlowHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            starts.append(time.monotonic() - started_at)
            time.sleep(0.25)
            payload = b"<!doctype html><title>p</title><table aria-label='Items'><tr><td>x</td></tr></table>"
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        started = time.monotonic()
        out = fetch_html_documents(
            [f"{base}/p{n}" for n in range(5)],
            origin=base,
            cookies=[],
            concurrency=5,
            max_bytes=100_000,
            timeout_seconds=3,
        )
        elapsed = time.monotonic() - started
        assert all(item["ok"] for item in out)
        assert elapsed < 0.55  # five 250 ms responses overlap rather than taking ~1.25 s serially
        assert len(starts) == 5
        assert max(starts) < 0.15  # pages 2..n enter the worker pool immediately
    finally:
        server.shutdown()
        server.server_close()
