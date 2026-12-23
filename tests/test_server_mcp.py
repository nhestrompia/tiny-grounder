from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures"


def products_page2() -> str:
    src = (FIXTURES / "collection_products.html").read_text(encoding="utf-8")
    out = src
    for old, new in [("101", "104"), ("102", "105"), ("103", "106")]:
        out = out.replace(f"product-item-info_{old}", f"product-item-info_{new}")
        out = out.replace(f'data-product-id="{old}"', f'data-product-id="{new}"')
    for old, new in [
        ("Alpha Headphones", "Delta Headphones"), ("Beta Earbuds", "Epsilon Earbuds"),
        ("Gamma Headset", "Zeta Headset"), ("/alpha.html", "/delta.html"),
        ("/beta.html", "/epsilon.html"), ("/gamma.html", "/zeta.html"),
    ]:
        out = out.replace(old, new)
    out = out.replace("Items <span>1</span>-<span>3</span> of <span>45</span>", "Items <span>4</span>-<span>6</span> of <span>6</span>")
    return re.sub(r'<a class="action next".*?</a>', "", out, flags=re.S)


CONTROLS_HTML = """<!doctype html><title>Controls</title><main>
<label for="size">Size</label><select id="size"><option value="s">Small</option><option value="m" selected>Medium</option></select>
<input type="checkbox" id="check" aria-label="Check me">
</main>"""

WAIT_HTML = """<!doctype html><title>Wait</title><main>before</main>
<script>setTimeout(() => document.body.insertAdjacentHTML('beforeend', '<p>Late text</p>'), 250)</script>"""


class FixtureHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FIXTURES), **kwargs)

    def log_message(self, *args):
        return

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/cat.html":
            page = parse_qs(parsed.query).get("p", ["1"])[0]
            body = products_page2() if page == "2" else (FIXTURES / "collection_products.html").read_text(encoding="utf-8").replace("of <span>45</span>", "of <span>6</span>")
        elif parsed.path == "/controls.html":
            body = CONTROLS_HTML
        elif parsed.path == "/wait.html":
            body = WAIT_HTML
        elif parsed.path == "/slow.html":
            time.sleep(1.0)
            body = CONTROLS_HTML
        else:
            return super().do_GET()
        payload = body.encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class SyncMCP:
    def __init__(self, extra_args=(), module: str = "grounder_tool.server.mcp_app", default_args=("--settle-ms", "20")):
        self.extra_args = list(extra_args)
        self.module = module
        self.default_args = tuple(part for part in default_args if part.strip())
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.session = None
        self._stdio_cm = None
        self._session_cm = None

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def start(self):
        self.thread.start()

        async def spawn():
            self._ready = self.loop.create_future()
            self._close_requested = asyncio.Event()
            self._owner = asyncio.create_task(self._own_lifecycle())
            self.session = await self._ready
            return self

        return asyncio.run_coroutine_threadsafe(spawn(), self.loop).result(timeout=30)

    async def _own_lifecycle(self):
        try:
            env = {**os.environ, "PYTHONPATH": str(REPO)}
            params = StdioServerParameters(
                command=sys.executable,
                args=([self.module] if self.module.endswith(".py") else ["-m", self.module]) + [*self.default_args, *self.extra_args],
                cwd=str(REPO),
                env=env,
            )
            self._stdio_cm = stdio_client(params)
            streams = await self._stdio_cm.__aenter__()
            self._session_cm = ClientSession(*streams)
            session = await self._session_cm.__aenter__()
            await session.initialize()
            if not self._ready.done():
                self._ready.set_result(session)
        except Exception as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
            return
        await self._close_requested.wait()
        await self._session_cm.__aexit__(None, None, None)
        await self._stdio_cm.__aexit__(None, None, None)

    def call(self, name: str, arguments: dict | None = None):
        future = asyncio.run_coroutine_threadsafe(self.session.call_tool(name, arguments or {}), self.loop)
        return future.result(timeout=60)

    def close(self):
        if self.session is not None:
            async def finish():
                self._close_requested.set()
                await self._owner

            asyncio.run_coroutine_threadsafe(finish(), self.loop).result(timeout=15)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=5)


@pytest.fixture(scope="module")
def fixture_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def mcp_client():
    client = SyncMCP(extra_args=("--compat-v1",)).start()
    yield client
    client.close()


def payload(result) -> dict:
    texts = [part.text for part in result.content if getattr(part, "type", "") == "text"]
    assert len(texts) == 1
    text = texts[0]
    structured = getattr(result, "structuredContent", None)
    if structured is not None:
        assert structured == {"result": text}
    return json.loads(text)


def call(client: SyncMCP, name: str, arguments: dict | None = None) -> dict:
    return payload(client.call(name, arguments))


def open_page(client: SyncMCP, url: str) -> dict:
    out = call(client, "open", {"target": url})
    assert out["kind"] == "open", out
    assert "error" not in out, out
    return out


def test_surfaces_open_and_observe_views(mcp_client, fixture_server):
    before = call(mcp_client, "surfaces")
    assert before["kind"] == "surfaces"
    opened = open_page(mcp_client, f"{fixture_server}/collection_reviews.html")
    surface = opened["surface"]
    assert opened["data"]["surface"]["kind"] == "web.tab"
    assert "extract" in opened["data"]["surface"]["supported_operations"]

    auto = call(mcp_client, "observe", {"surface": surface, "goal": "reviews", "view": "auto", "budget": 400})
    compact = call(mcp_client, "observe", {"surface": surface, "goal": "reviews", "view": "compact", "budget": 400})
    full = call(mcp_client, "observe", {"surface": surface, "goal": "reviews", "view": "full", "budget": 400})
    for result in (auto, compact, full):
        assert "error" not in result, result
        assert result["kind"] == "observe"
    assert auto["data"]["view"] in {"auto", "full", "compact"}
    assert compact["data"]["view"] == "compact"
    assert compact["data"]["tokens"] <= 400
    assert "Great headphones" in compact["data"]["text"]
    assert "ref|role|name|context|state" in full["data"]["text"]
    assert re.search(r"web-\d+:r\d+:n\d+\|", full["data"]["text"]) or not full["data"]["scope"]["elements"]
    assert full["data"]["collections"][0]["row_count"] == 3

    image = call(mcp_client, "observe", {"surface": surface, "view": "image", "budget": 400})
    assert image["data"]["mime_type"] == "image/png"
    assert image["data"]["coordinate_frame"]["units"] == "css_pixels"
    assert len(image["data"]["image_base64"]) > 1000


def test_find_click_and_stale_ref_after_navigation(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/collection_products.html")
    surface, revision = opened["surface"], opened["revision"]
    found = call(mcp_client, "find", {"surface": surface, "subgoal": "Alpha Headphones", "k": 3})
    assert found["data"]["status"] == "ok"
    target = found["data"]["results"][0]
    assert target["role"] == "link"
    assert target["actions"] == ["click"]

    acted = call(mcp_client, "act", {"surface": surface, "revision": found["revision"], "action": {"click": target["ref"]}})
    assert "error" not in acted, acted
    assert acted["data"]["dispatched"] is True
    assert acted["data"]["url_changed"] is True
    assert acted["data"]["view_tokens"] <= 150

    stale_revision = call(mcp_client, "act", {"surface": surface, "revision": revision, "action": {"click": target["ref"]}})
    assert stale_revision["error"]["code"] == "stale_revision"
    assert "fresh ref" in json.dumps(stale_revision["error"]["recovery"])

    fresh = call(mcp_client, "observe", {"surface": surface, "view": "compact", "budget": 200})
    stale_ref = call(mcp_client, "act", {"surface": surface, "revision": fresh["revision"], "action": {"click": target["ref"]}})
    assert stale_ref["error"]["code"] == "stale_revision"
    assert "original target is gone" in stale_ref["error"]["detail"]
    assert stale_ref["error"]["recovery"]["dispatched"] is False
    assert "view" in stale_ref["error"]["recovery"]


def test_set_checked_and_select_option_readback(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/controls.html")
    surface = opened["surface"]

    select = call(mcp_client, "find", {"surface": surface, "subgoal": "Size"})
    select_ref = select["data"]["results"][0]["ref"]
    selected = call(mcp_client, "act", {
        "surface": surface,
        "revision": select["revision"],
        "action": {"select_option": {"ref": select_ref, "values": ["s"]}},
    })
    assert "error" not in selected, selected
    assert selected["data"]["readback"]["value"] == "s"

    box = call(mcp_client, "find", {"surface": surface, "subgoal": "Check me"})
    box_ref = box["data"]["results"][0]["ref"]
    checked = call(mcp_client, "act", {
        "surface": surface,
        "revision": box["revision"],
        "action": {"set_checked": {"ref": box_ref, "checked": True}},
    })
    assert "error" not in checked, checked
    assert checked["data"]["readback"]["checked"] is True


def test_query_visible(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/collection_reviews.html")
    result = call(mcp_client, "query", {
        "surface": opened["surface"],
        "collection": "cards-1",
        "columns": ["title", "rating", "author"],
        "where": [{"column": "rating", "op": "ge", "value": 4}],
        "sort": [["rating", "desc"]],
    })
    assert "error" not in result, result
    rows = result["data"]["rows"]
    assert [row[0] for row in rows] == ["Good value", "Great headphones"]
    assert rows[0][1] == {"value": 5, "scale": 5, "percent": 100}
    assert result["data"]["row_keys"] == ["row-2", "row-0"]
    assert result["data"]["coverage"]["matched"] == 2


def test_query_traverse_two_fixture_pages(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/cat.html?p=1")
    result = call(mcp_client, "query", {
        "surface": opened["surface"],
        "collection": "cards-1",
        "columns": ["title", "price"],
        "scope": "traverse",
        "max_pages": 2,
    })
    assert "error" not in result, result
    data = result["data"]
    titles = [row[0] for row in data["rows"]]
    assert titles == ["Alpha Headphones", "Beta Earbuds", "Gamma Headset", "Delta Headphones", "Epsilon Earbuds", "Zeta Headset"]
    assert len(set(data["row_keys"])) == 6
    assert data["coverage"]["pages"] == 2
    assert data["coverage"]["stop_reason"] == "no_next"
    assert data["coverage"]["complete"] is True
    assert data["links"]["101"] == f"{fixture_server}/alpha.html"
    assert data["links"]["102"] == f"{fixture_server}/beta.html"


def test_query_continuation_max_pages_one_makes_progress(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/cat.html?p=1")
    args = {
        "surface": opened["surface"],
        "collection": "cards-1",
        "columns": ["title"],
        "scope": "traverse",
        "max_pages": 1,
    }
    first = call(mcp_client, "query", args)
    assert first["data"]["coverage"]["pages"] == 1
    assert first["data"]["coverage"]["stop_reason"] == "page_bound"
    cursor = first["next"]
    assert cursor

    second = call(mcp_client, "query", {**args, "cursor": cursor})
    assert "error" not in second, second
    assert [row[0] for row in second["data"]["rows"]] == [
        "Alpha Headphones", "Beta Earbuds", "Gamma Headset", "Delta Headphones", "Epsilon Earbuds", "Zeta Headset"
    ]
    assert second["data"]["coverage"]["pages"] == 1
    assert second["data"]["coverage"]["stop_reason"] == "no_next"
    assert second["data"]["coverage"]["complete"] is True


def test_wait_for_and_done_validation(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/wait.html")
    waited = call(mcp_client, "wait_for", {
        "surface": opened["surface"],
        "predicate": {"text_present": "Late text"},
        "timeout_ms": 2000,
    })
    assert waited["data"]["matched"] is True
    assert waited["data"]["timeout"] is False

    done = call(mcp_client, "done", {"result": {"answered": {"status": "ok"}}})
    assert done["data"]["acknowledged"] is True
    assert done["data"]["result"] == {"type": "answered", "value": {"status": "ok"}}
    invalid = call(mcp_client, "done", {"result": {"answered": {}, "blocked": "ambiguous"}})
    assert invalid["error"]["code"] == "invalid_result"


def test_done_check_uses_fixture_evidence_and_blocks_once(fixture_server):
    client = SyncMCP(extra_args=("--no-desktop",)).start()
    try:
        opened = call(client, "open", {"destination": f"{fixture_server}/cat.html"})
        assert "error" not in opened, opened

        grounded = call(client, "done", {"result": {"answered": "Alpha Headphones"}, "check": True})
        assert grounded["data"]["acknowledged"] is True
        assert grounded["data"]["check"] == {"ok": True}

        rows = call(client, "read_rows", {
            "collection": "cards-1", "columns": ["Title"], "population_time_budget_seconds": 60,
        })
        assert "error" not in rows, rows
        assert rows["data"]["coverage"]["complete"] is False
        budget_note = next(item for item in rows["data"]["interpreted_as"] if item["field"] == "population_time_budget_seconds")
        assert budget_note["given"] == 60
        assert budget_note["interpreted_as"] == 20.0
        assert "capped at 20 seconds" in budget_note["reason"]
        blocked = call(client, "done", {
            "result": {"answered": ["Alpha Headphones", "Beta Earbuds"]},
            "check": True,
        })
        assert blocked["data"]["acknowledged"] is False
        assert blocked["data"]["check"]["ok"] is False
        assert blocked["data"]["check"]["issues"][0]["kind"] == "incomplete_coverage"

        second = call(client, "done", {
            "result": {"answered": ["Alpha Headphones", "Beta Earbuds"]},
            "check": True,
        })
        assert second["data"]["acknowledged"] is True
        assert second["data"]["check"]["ok"] is False
        assert second["data"]["check"]["enforced"] is False
    finally:
        client.close()


def test_password_values_are_never_emitted(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/collection_adversarial.html")
    surface = opened["surface"]
    replies = [opened]
    replies.append(call(mcp_client, "observe", {"surface": surface, "view": "full", "budget": 1000}))
    replies.append(call(mcp_client, "find", {"surface": surface, "subgoal": "Password"}))
    blob = json.dumps(replies, ensure_ascii=False)
    assert "hunter2" not in blob
    assert "Password" in blob


@pytest.mark.skipif(bool(os.environ.get("CI")), reason="startup preload timing is calibrated for developer hardware, not shared CI runners")
def test_start_url_preload_does_not_block_mcp_initialize(fixture_server):
    started = time.monotonic()
    client = SyncMCP(extra_args=("--no-desktop", "--start-url", f"{fixture_server}/slow.html")).start()
    elapsed = time.monotonic() - started
    try:
        assert elapsed < 0.8
        first_started = time.monotonic()
        snap = call(client, "snapshot", {})
        first_elapsed = time.monotonic() - first_started
        assert "error" not in snap, snap
        assert first_elapsed >= 0.4
        assert "startup_error" not in snap
    finally:
        client.close()


def test_bench_ready_waits_for_start_url_load(tmp_path, fixture_server):
    log = tmp_path / "bench.jsonl"
    started_wall = time.time()
    started = time.monotonic()
    client = SyncMCP(extra_args=(
        "--no-desktop", "--start-url", f"{fixture_server}/slow.html",
        "--log", str(log), "--task-id", "fixture", "--goal", "fixture", "--check", "{}",
    )).start()
    elapsed = time.monotonic() - started
    try:
        assert elapsed >= 0.8
    finally:
        client.close()
    events = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    ready = next(item for item in events if item.get("type") == "ready")
    assert ready["wall_time"] - started_wall >= 0.8


def test_wait_for_startup_open_is_bounded_and_does_not_raise_errors():
    from concurrent.futures import ThreadPoolExecutor

    from grounder_tool.server.mcp_app import wait_for_startup_open

    pool = ThreadPoolExecutor(max_workers=2)
    try:
        release = threading.Event()
        future = pool.submit(release.wait)
        started = time.monotonic()
        assert wait_for_startup_open({"future": future}, timeout=0.05) is False
        assert time.monotonic() - started < 0.5
        release.set()

        failing = pool.submit(lambda: (_ for _ in ()).throw(ValueError("boom")))
        assert wait_for_startup_open({"future": failing}, timeout=1) is True
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def test_start_url_failure_is_structured_on_first_surface_call():
    client = SyncMCP(extra_args=("--no-desktop", "--start-url", "ftp://example.invalid/")).start()
    try:
        first = call(client, "snapshot", {})
        startup_error = first.get("startup_error")
        assert startup_error is not None, first
        assert startup_error["code"] == "startup_open_failed"
        assert startup_error["source_error"]["code"] == "navigation_refused"
        second = call(client, "snapshot", {})
        assert "startup_error" not in second
    finally:
        client.close()


def test_open_new_surface_and_non_http_refused(mcp_client, fixture_server):
    first = open_page(mcp_client, f"{fixture_server}/collection_reviews.html")
    second = call(mcp_client, "open", {"target": f"{fixture_server}/collection_products.html", "disposition": "new"})
    assert "error" not in second, second
    assert second["surface"] != first["surface"]
    surfaces = call(mcp_client, "surfaces")
    ids = {s["id"] for s in surfaces["data"]["surfaces"]}
    assert {first["surface"], second["surface"]} <= ids
    assert sum(1 for s in surfaces["data"]["surfaces"] if s["active"]) == 1

    refused = call(mcp_client, "open", {"target": "file:///etc/passwd"})
    assert refused["error"]["code"] == "navigation_refused"


def test_find_returns_enclosing_review_record_with_rating_author_and_content(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/collection_reviews.html")
    found = call(mcp_client, "find", {"surface": opened["surface"], "subgoal": "Battery lasts forever author rating"})
    assert "error" not in found, found
    assert found["data"]["status"] == "ok"
    top = found["data"]["results"][0]
    assert top["role"] == "row"
    record = top["record"]
    assert record["row_key"] == "row-0"
    values = record["values"]
    assert values["content"]["text"] == "Battery lasts forever, even for $15 headphones."
    assert values["author"]["text"] == "A. Lee"
    assert values["rating"]["state"]["rating"] == {"value": 4, "scale": 5, "percent": 80}
    assert {field["label"] for field in record["fields"]} >= {"Title", "Rating", "Author", "Date", "Content"}


def test_find_returns_rating_group_membership_for_review_edit(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/collection_review_edit.html")
    found = call(mcp_client, "find", {"surface": opened["surface"], "subgoal": "Quality rating"})
    assert "error" not in found, found
    top = found["data"]["results"][0]
    record = top["record"]
    assert record["values"]["rating"]["state"]["rating"] == {"value": 4, "scale": 5, "percent": 80}
    assert record["group"]["name"] == "ratings[1]"
    assert len(record["group"]["members"]) == 5
    checked = [member for member in record["group"]["members"] if member["checked"] is True]
    assert len(checked) == 1 and checked[0]["label"] == "4 stars"
    assert len(record["action_refs"]) == 5


def test_action_reply_contains_deterministic_record_diff(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/controls.html")
    surface = opened["surface"]
    box = call(mcp_client, "find", {"surface": surface, "subgoal": "Check me"})
    box_ref = box["data"]["results"][0]["ref"]
    acted = call(mcp_client, "act", {
        "surface": surface,
        "revision": box["revision"],
        "action": {"set_checked": {"ref": box_ref, "checked": True}},
    })
    assert "error" not in acted, acted
    diff = acted["data"]["record_diff"]
    assert diff["changed"] is True
    assert diff["counts"]["elements_changed"] >= 1
    changed_entries = [entry for entry in diff["entries"] if entry.get("type") == "element_changed"]
    assert any(entry.get("changes", {}).get("checked") == {"before": False, "after": True} for entry in changed_entries)
    assert acted["data"]["change_hint"] == "records changed"


def test_done_schema_correction_and_field_errors(mcp_client, fixture_server):
    schema = {
        "type": "object",
        "required": ["count", "label"],
        "properties": {
            "count": {"type": "integer"},
            "label": {"type": "string", "maxLength": 5},
        },
        "additionalProperties": False,
    }
    corrected = call(mcp_client, "done", {"result": {"answered": {"count": "9", "label": " orders "}}, "schema": schema})
    assert "error" not in corrected, corrected
    assert corrected["data"]["corrected"] is True
    assert corrected["data"]["result"]["value"] == {"count": 9, "label": "order"}

    bad_args = {"result": {"answered": {"count": "not-a-number", "extra": 1}}, "schema": schema}
    blocked = call(mcp_client, "done", bad_args)
    # The first rejection is a blocked receipt (hosts end the session on a done error); the second is the error.
    assert blocked["data"]["acknowledged"] is False
    assert blocked["data"]["check"]["issues"][0]["kind"] == "answer_schema"
    bad = call(mcp_client, "done", bad_args)
    assert bad["error"]["code"] == "invalid_result"
    errors = bad["error"].get("field_errors") or bad["error"]["recovery"]["field_errors"]
    assert any(error["path"] == "$.count" for error in errors)
    assert any(error["path"] == "$.label" for error in errors)
    assert any(error["path"] == "$.extra" for error in errors)



def test_done_compat_explicit_null_result_does_not_conflict_with_answer(mcp_client):
    result = call(mcp_client, "done", {"result": None, "answer": "42"})
    assert "error" not in result, result
    assert result["data"]["result"] == {"type": "answered", "value": "42"}


def test_query_population_metadata_and_missing_advertised_last_page(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/collection_multipage_page1.html")
    result = call(mcp_client, "query", {
        "surface": opened["surface"],
        "collection": "cards-1",
        "measures": [["max", "price"]],
        "scope": "traverse",
        "max_pages": 5,
    })
    assert "error" not in result, result
    data = result["data"]
    assert data["coverage"]["seen"] == 9
    assert data["coverage"]["total"] == 11
    assert data["coverage"]["complete"] is False
    assert data["partial"] is True
    population = data["population"]
    assert population["observed_count"] == 9
    assert population["advertised_total"] == 11
    assert population["coverage_complete"] is False
    assert population["row_grain"]["unit"] == "row"
    assert {field["id"] for field in population["fields"]} >= {"title", "price"}
    price = next(field for field in population["fields"] if field["id"] == "price")
    assert price["units"] == ["$"]
    assert population["active_filters"]["query"] == []
    assert population["next_page"]["stop_reason"] == "lost_next"


def assert_noid_traversal_data(data: dict, first_titles: list[str], expected_max_pages: int = 20, expected_pages: int = 3) -> None:
    assert data["coverage"]["seen"] == 9
    assert data["coverage"]["pages"] == expected_pages
    assert data["coverage"]["complete"] is True
    assert data["coverage"]["stop_reason"] == "no_next"
    assert data["scope"]["max_pages"] == expected_max_pages
    assert len(set(data["row_keys"])) == 9
    assert data["population"]["row_grain"]["stable"] is False
    assert data["population"]["row_grain"]["key_qualities"] == ["position"]
    assert [row[0] for row in data["rows"][:3]] == first_titles


def test_query_no_id_card_fixture_traverses_three_pages_by_default(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/collection_noid_cards_page1.html")
    result = call(mcp_client, "query", {
        "surface": opened["surface"],
        "collection": "cards-1",
        "scope": "traverse",
    })
    assert "error" not in result, result
    assert_noid_traversal_data(result["data"], ["Alpha Headphones", "Beta Earbuds", "Gamma Headset"])


def test_query_no_id_table_fixture_traverses_three_pages_by_default(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/collection_noid_table_page1.html")
    result = call(mcp_client, "query", {
        "surface": opened["surface"],
        "collection": "table-1",
        "scope": "traverse",
    })
    assert "error" not in result, result
    assert_noid_traversal_data(result["data"], ["Ada Lovelace", "Grace Hopper", "Katherine Johnson"])


def test_query_no_id_card_fixture_cursor_resume_uses_content_fingerprints(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/collection_noid_cards_page1.html")
    args = {
        "surface": opened["surface"],
        "collection": "cards-1",
        "scope": "traverse",
        "max_pages": 1,
    }
    first = call(mcp_client, "query", args)
    assert "error" not in first, first
    assert first["data"]["coverage"]["stop_reason"] == "page_bound"
    assert first["next"]

    second = call(mcp_client, "query", {**args, "cursor": first["next"]})
    assert "error" not in second, second
    assert second["data"]["coverage"]["stop_reason"] == "page_bound"
    assert second["data"]["coverage"]["seen"] == 6
    assert second["next"]

    third = call(mcp_client, "query", {**args, "cursor": second["next"]})
    assert "error" not in third, third
    assert_noid_traversal_data(third["data"], ["Alpha Headphones", "Beta Earbuds", "Gamma Headset"], expected_max_pages=1, expected_pages=1)


def test_open_reports_destination_and_scoped_initial_evidence(mcp_client, fixture_server):
    opened = open_page(mcp_client, f"{fixture_server}/collection_reviews.html")
    assert opened["data"]["destination"]["title"] == "Reviews"
    assert opened["data"]["destination"]["url"].endswith("/collection_reviews.html")
    assert "Great headphones" in opened["data"]["view"]["text"]


def test_ax_mcp_end_to_end_actions_with_fake_adapter():
    script = str(REPO / "tests" / "support_ax_mcp_server.py")
    client = SyncMCP(module=script).start()
    try:
        surfaces = call(client, "surfaces")["data"]["surfaces"]
        assert surfaces[0]["id"] == "ax-fixture"
        assert "click" in surfaces[0]["supported_operations"]

        observed = call(client, "observe", {"surface": "ax-fixture", "budget": 500})
        revision = observed["revision"]

        select_ref = f"ax-fixture:r{revision}:ax0"
        selected = call(client, "act", {
            "surface": "ax-fixture", "revision": revision,
            "action": {"select": {"ref": select_ref}},
        })
        assert "error" not in selected, selected
        assert selected["revision"] == revision + 1
        assert selected["data"]["readback"]["selected"] is True
        assert selected["data"]["record_diff"]["counts"]["elements_changed"] >= 1

        revision = selected["revision"]
        typed = call(client, "act", {
            "surface": "ax-fixture", "revision": revision,
            "action": {"type": {"ref": f"ax-fixture:r{revision}:ax1", "text": "invented", "replace": True}},
        })
        assert typed["data"]["readback"]["value"] == "invented"
        # Desktop receipts carry diff counts, not node entries: verification facts live in readback
        # and post_state, while node-level churn was noise that dominated real receipts.
        assert typed["data"]["record_diff"]["counts"]["elements_changed"] >= 1

        revision = typed["revision"]
        checked = call(client, "act", {
            "surface": "ax-fixture", "revision": revision,
            "action": {"set_checked": {"ref": f"ax-fixture:r{revision}:ax2", "checked": True}},
        })
        assert checked["data"]["readback"]["checked"] is True

        revision = checked["revision"]
        expanded = call(client, "act", {
            "surface": "ax-fixture", "revision": revision,
            "action": {"expand": {"ref": f"ax-fixture:r{revision}:ax3", "expanded": True}},
        })
        assert expanded["data"]["readback"]["expanded"] is True

        menu = call(client, "act", {
            "surface": "ax-fixture", "revision": expanded["revision"],
            "action": {"menu": {"path": ["Fixture", "Choose"]}},
        })
        assert menu["data"]["action"] == "menu"
        assert menu["data"]["record_diff"]["counts"]["elements_added"] >= 1
    finally:
        client.close()
