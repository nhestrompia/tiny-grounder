"""Real MCP-path tests for queued same-origin parallel opens."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import build_mcp
from grounder_tool.server.web import WebAdapter
from tests.test_server_mcp import SyncMCP


def page_html(label: str) -> bytes:
    return f"<!doctype html><title>T{label}</title><main><h1>Page {label}</h1><p>{label}</p></main>".encode()


class ParallelHandler(BaseHTTPRequestHandler):
    delay = 0.0
    not_found: set[str] = set()
    flaky_once: set[str] = set()

    def setup(self):
        super().setup()
        if not hasattr(self.server, "request_starts"):
            self.server.request_starts = {}
            self.server.request_ends = {}
            self.server.counts = Counter()
            self.server.lock = threading.Lock()

    def log_message(self, *args):
        return

    def do_GET(self):
        label = self.path.strip("/") or "home"
        now = time.monotonic()
        with self.server.lock:
            self.server.request_starts.setdefault(label, []).append(now)
            self.server.counts[label] += 1
            count = self.server.counts[label]
        if label in self.flaky_once and count == 1:
            self.connection.shutdown(socket.SHUT_RDWR)
            self.connection.close()
            return
        if self.delay:
            time.sleep(self.delay)
        body = page_html(label)
        status = 404 if label in self.not_found else 200
        self.send_response(status)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("cache-control", "no-store")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        with self.server.lock:
            self.server.request_ends.setdefault(label, []).append(time.monotonic())


@pytest.fixture
def parallel_server():
    ParallelHandler.delay = 0.0
    ParallelHandler.not_found = set()
    ParallelHandler.flaky_once = set()
    server = ThreadingHTTPServer(("127.0.0.1", 0), ParallelHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        ParallelHandler.delay = 0.0
        ParallelHandler.not_found = set()
        ParallelHandler.flaky_once = set()


def payload(result):
    return json.loads(result.content[0].text)


def direct_payload(result):
    return json.loads(result[0].text)


def call_many_concurrently(client: SyncMCP, calls: list[tuple[str, dict]]):
    async def gather_calls():
        return await asyncio.gather(*(client.session.call_tool(name, args) for name, args in calls))

    return asyncio.run_coroutine_threadsafe(gather_calls(), client.loop).result(timeout=30)


def test_stdio_four_parallel_opens_are_fast_serial_shaped_and_end_on_last(parallel_server):
    ParallelHandler.delay = 1.0
    calls = [("open", {"destination": f"{parallel_server.base_url}/{index}"}) for index in range(4)]

    client = SyncMCP(extra_args=("--no-desktop",)).start()
    try:
        started = time.monotonic()
        parallel_results = call_many_concurrently(client, calls)
        parallel_elapsed = time.monotonic() - started
        parallel_payloads = [payload(result) for result in parallel_results]
    finally:
        client.close()

    assert parallel_elapsed < 2.0
    assert [item["surface"] for item in parallel_payloads] == ["web-1"] * 4
    assert [item["revision"] for item in parallel_payloads] == [1, 2, 3, 4]
    assert [item["data"]["title"] for item in parallel_payloads] == ["T0", "T1", "T2", "T3"]
    assert parallel_payloads[-1]["data"]["url"].endswith("/3")

    # A fresh serial session over the same fixture is the oracle for the exact user-visible receipts.
    client = SyncMCP(extra_args=("--no-desktop",)).start()
    try:
        serial_started = time.monotonic()
        serial_payloads = [payload(client.call(name, args)) for name, args in calls]
        serial_elapsed = time.monotonic() - serial_started
    finally:
        client.close()

    assert serial_elapsed > 3.0
    assert parallel_payloads == serial_payloads


def make_direct_mcp():
    core = GrounderCore(WebAdapter(headless=True, settle_ms=20))
    mcp, pool = build_mcp(core)
    adapter = next(iter(core.adapters.values()))
    return core, mcp, pool, adapter


async def direct_gather(mcp, calls):
    return await asyncio.gather(*(mcp.call_tool(name, args) for name, args in calls))


def test_non_open_call_ends_preload_batch_and_preserves_order(parallel_server):
    ParallelHandler.delay = 0.3
    core, mcp, pool, adapter = make_direct_mcp()
    base = parallel_server.base_url
    try:
        calls = [
            ("open", {"destination": f"{base}/0"}),
            ("open", {"destination": f"{base}/1"}),
            ("find", {"text": "Page"}),
            ("open", {"destination": f"{base}/2"}),
        ]
        results = asyncio.run(direct_gather(mcp, calls))
        payloads = [direct_payload(result) for result in results]
        assert all("error" not in item for item in payloads)
        with parallel_server.lock:
            start0 = parallel_server.request_starts["0"][0]
            start1 = parallel_server.request_starts["1"][0]
            end0 = parallel_server.request_ends["0"][0]
            end1 = parallel_server.request_ends["1"][0]
            start2 = parallel_server.request_starts["2"][0]
        assert abs(start1 - start0) < 0.15
        assert start2 >= end0
        assert start2 >= end1
    finally:
        pool.shutdown(wait=True)
        core.close()


def test_background_pages_are_closed_and_surface_identity_stays_stable(parallel_server):
    ParallelHandler.delay = 0.2
    core, mcp, pool, adapter = make_direct_mcp()
    base = parallel_server.base_url
    try:
        calls = [("open", {"destination": f"{base}/{index}"}) for index in range(4)]
        results = asyncio.run(direct_gather(mcp, calls))
        payloads = [direct_payload(result) for result in results]
        assert [item["surface"] for item in payloads] == ["web-1"] * 4
        assert payloads[-1]["data"]["url"].endswith("/3")

        def inspect_owner_thread():
            return {
                "live_pages": len(adapter._live_pages()),
                "hidden": len(adapter._hidden_page_ids),
                "surface_ids": sorted(adapter._pages),
                "active": adapter.active_surface,
                "active_url": adapter._page(adapter.active_surface).url,
            }

        state = pool.submit(inspect_owner_thread).result(timeout=5)
        assert state == {
            "live_pages": 1,
            "hidden": 0,
            "surface_ids": ["web-1"],
            "active": "web-1",
            "active_url": f"{base}/3",
        }
    finally:
        pool.shutdown(wait=True)
        core.close()


def test_404_middle_preload_preserves_http_error_receipt_shape(parallel_server):
    ParallelHandler.not_found = {"bad"}
    core, mcp, pool, _adapter = make_direct_mcp()
    base = parallel_server.base_url
    try:
        calls = [("open", {"destination": f"{base}/{label}"}) for label in ("0", "bad", "2")]
        results = asyncio.run(direct_gather(mcp, calls))
        payloads = [direct_payload(result) for result in results]
        assert payloads[0]["data"]["status"] == "arrived"
        assert payloads[1]["data"]["status"] == "http_error"
        assert payloads[1]["data"]["http_status"] == 404
        assert payloads[2]["data"]["status"] == "arrived"
        assert [item["revision"] for item in payloads] == [1, 2, 3]
    finally:
        pool.shutdown(wait=True)
        core.close()


def test_failed_preload_falls_back_to_a_normal_navigation(parallel_server):
    ParallelHandler.flaky_once = {"flaky"}
    core, mcp, pool, _adapter = make_direct_mcp()
    base = parallel_server.base_url
    try:
        calls = [("open", {"destination": f"{base}/{label}"}) for label in ("0", "flaky", "2")]
        results = asyncio.run(direct_gather(mcp, calls))
        payloads = [direct_payload(result) for result in results]
        assert all("error" not in item for item in payloads)
        assert payloads[1]["data"]["title"] == "Tflaky"
        with parallel_server.lock:
            assert parallel_server.counts["flaky"] == 2
    finally:
        pool.shutdown(wait=True)
        core.close()
