from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from grounder.records import Cell, Collection, Page, Row
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.web import WebAdapter
from tests.test_server_query_traversal import ScriptedAdapter


LONG_DESCRIPTION = (
    "This compact sensor fits confined panels and keeps accurate readings during long runtime sessions. "
    "Sealed housing protects the optical assembly while simple two wire installation reduces setup time. "
)

DETAIL_HTML = f"""<!doctype html><title>Alpha Sensor</title><body>
<header>Navigation noise that must not appear</header>
<main>
<nav class="breadcrumbs">Home / Sensors / Alpha</nav>
<h1>Alpha Sensor</h1>
<section class="overview"><p>{LONG_DESCRIPTION}</p>
<ul><li>Calibrated output remains stable in humid enclosures.</li><li>Mounting clips rotate for dense cabinets.</li></ul><p>{LONG_DESCRIPTION * 4}</p></section>
<section class="recommendations">Related noise that must not appear</section>
<section class="reviews">Review noise that must not appear</section>
</main><footer>Footer noise that must not appear</footer>
</body>"""

LIST_HTML = """<!doctype html><title>Products</title><main><h1>Products</h1>
<table aria-label="Products"><thead><tr><th>Name</th><th>Price</th></tr></thead><tbody>
<tr><td><a href="/item-a">Alpha</a></td><td>10</td></tr>
<tr><td><a href="/item-b">Beta</a></td><td>12</td></tr>
<tr><td><a href="/remove-c">Gamma</a></td><td>13</td></tr>
<tr><td><a href="/missing">Delta</a></td><td>14</td></tr>
</tbody></table></main>"""

ITEM_A_HTML = """<!doctype html><title>Alpha</title><main><h1>Alpha</h1>
<p>This frame uses modular panels and paired rails for rapid assembly.</p></main>"""
ITEM_B_HTML = """<!doctype html><title>Beta</title><main><h1>Beta</h1>
<p>The kit was prepaired at the factory before packing.</p></main>"""

ORDER_ROWS_HTML = "\n".join(
    "<tr>"
    + (
        f"<td><a href=\"/orders/view/{index}\">00000000{index}</a></td>"
        if index <= 4 else
        f"<td>00000000{index}</td>"
    )
    + f"<td>2024-01-0{index}</td>"
    + (
        f"<td><a href=\"/orders/reorder/{index}\">Reorder</a></td>"
        if index <= 4 else
        (
            f"<td><a href=\"/orders/reorder/{index}\">Reorder</a> "
            f"<a href=\"/orders/view/{index}\">View Order</a></td>"
            if index <= 6 else
            f"<td><a href=\"/orders/view/{index}\">View Order</a> "
            f"<a href=\"/orders/reorder/{index}\">Reorder</a></td>"
        )
    )
    + "</tr>"
    for index in range(1, 9)
)
ORDERS_HTML = f"""<!doctype html><title>Orders</title><main><h1>Orders</h1>
<table aria-label="Orders"><thead><tr><th>Order</th><th>Date</th><th>Actions</th></tr></thead>
<tbody>{ORDER_ROWS_HTML}</tbody></table></main>"""

MIXED_ORDERS_HTML = """<!doctype html><title>Orders</title><main><h1>Orders</h1>
<table aria-label="Orders"><thead><tr><th>Order</th><th>Date</th><th>Actions</th></tr></thead><tbody>
<tr><td>000000011</td><td>2024-02-01</td><td><a href="/orders/reorder/11">Reorder</a> <a href="/orders/view/11">View Order</a></td></tr>
<tr><td>000000012</td><td>2024-02-02</td><td><a href="/orders/reorder/12">Reorder</a></td></tr>
<tr><td>000000013</td><td>2024-02-03</td><td></td></tr>
</tbody></table></main>"""


PRODUCT_HTML = """<!doctype html><title>Boot Tray</title><main><h1>Boot Tray</h1>
<form><label><input type="radio" name="c">Gray</label><label><input type="radio" name="c">Blue</label>
<label><input type="radio" name="s">Small</label><label><input type="radio" name="s">Large</label>
<input type="number" name="qty" value="1"></form>
<div class="actions"><a href="/save">Save for later</a> <span>SKU 1122</span></div>
<div id="description"><table><tr><td>Color family of the tray</td></tr></table>
<p>Holds up to 9 muddy boots and drains into a removable channel.</p>
<ul><li>Raised ridges keep soles dry overnight.</li><li>Wipes clean with a damp cloth.</li><li>Stacks flat for storage.</li></ul></div>
</main>"""


class FixtureHandler(BaseHTTPRequestHandler):
    requests: list[tuple[str, str]] = []

    def do_GET(self):
        type(self).requests.append((self.command, self.path))
        if self.path.startswith("/orders/view/"):
            order_id = self.path.rsplit("/", 1)[-1]
            detail = "needle part" if order_id == "3" else "ordinary replacement part"
            body = f"<!doctype html><title>Order {order_id}</title><main><h1>Order {order_id}</h1><p>{detail}</p></main>".encode()
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body_by_path = {
            "/": LIST_HTML,
            "/orders": ORDERS_HTML,
            "/mixed-orders": MIXED_ORDERS_HTML,
            "/detail": DETAIL_HTML,
            "/item-a": ITEM_A_HTML,
            "/item-b": ITEM_B_HTML,
            "/remove-c": "<!doctype html><title>action</title>",
            "/missing": "missing",
            "/product": PRODUCT_HTML,
            "/outside/1": "<!doctype html><title>Outside 1</title><main><h1>Outside 1</h1></main>",
            "/outside/2": "<!doctype html><title>Outside 2</title><main><h1>Outside 2</h1></main>",
        }
        body = body_by_path.get(self.path, "missing").encode()
        self.send_response(404 if self.path == "/missing" else 200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        type(self).requests.append((self.command, self.path))
        self.send_response(500)
        self.end_headers()

    def log_message(self, *args):
        return


@pytest.fixture()
def fixture_server():
    FixtureHandler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", FixtureHandler.requests
    server.shutdown()
    server.server_close()


@pytest.fixture()
def web_core():
    adapter = WebAdapter(headless=True, settle_ms=10)
    core = GrounderCore(adapter)
    yield core
    core.close()


def test_compact_open_detail_page_includes_clean_visible_summary(web_core, fixture_server):
    base, _requests = fixture_server
    out = web_core.open(f"{base}/detail", detail="compact")
    assert "error" not in out, out
    summary = out["data"].get("summary")
    assert summary
    assert len(summary) <= 500
    assert "compact sensor fits confined panels" in summary
    assert "Calibrated output remains stable" in summary
    assert "Navigation noise" not in summary
    assert "Footer noise" not in summary
    assert "Related noise" not in summary
    assert "Review noise" not in summary
    assert "Alpha Sensor" not in summary
    assert not summary.endswith(("alphab", "assembl", "cabine"))


def test_compact_open_listing_omits_detail_summary(web_core, fixture_server):
    base, _requests = fixture_server
    out = web_core.open(f"{base}/", detail="compact")
    assert "error" not in out, out
    assert "summary" not in out["data"]


def test_read_rows_linked_matches_literals_skips_actions_and_preserves_state(web_core, fixture_server):
    base, requests = fixture_server
    opened = web_core.open(f"{base}/")
    assert "error" not in opened, opened

    plain = web_core.read_rows("Products", detail="full")
    linked = web_core.read_rows("Products", detail="full", linked="pair|modular")
    assert "error" not in linked, linked
    assert linked["revision"] == plain["revision"]
    assert [item.get("ref") for item in linked["data"].get("row_link_details", [])] == [
        item.get("ref") for item in plain["data"].get("row_link_details", [])
    ]

    compact = web_core.read_rows("Products", linked="pair|modular")
    data = compact["data"]
    assert len(data["linked"]) == data["row_count"] == len(data["rows"]) == len(data["links"])
    first, second, action, missing = data["linked"]
    assert any("modular" in snippet for snippet in first["matches"])
    assert any("paired" in snippet for snippet in first["matches"])
    assert second == {"matches": []}
    assert action == {"skipped": "action-like link not fetched"}
    assert "error" in missing and "matches" not in missing

    assert all(method == "GET" for method, _path in requests)
    assert "/remove-c" not in {path for _method, path in requests}
    assert {"/", "/item-a", "/item-b", "/missing"} <= {path for _method, path in requests}


def linked_fixture_page(count: int = 2) -> Page:
    rows = [
        Row(
            f"r{index}",
            key_quality="source_id",
            cells=[Cell("title", f"Item {index}", href=f"/item-{index}"), Cell("price", "10", 10)],
        )
        for index in range(count)
    ]
    collection = Collection(
        "c1",
        "cards",
        "Products",
        [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
        rows,
        coverage={"seen": len(rows), "total": len(rows), "complete": True},
    )
    return Page("p", "http://fixture.test/", "fixture.test", "Products", [800, 600], [800, 600], [], collections=[collection])


class LinkedScriptedAdapter(ScriptedAdapter):
    def __init__(self, pages):
        super().__init__(pages)
        self.fetched = []

    def fetch_linked_text(self, surface, urls, terms, **kwargs):
        self.fetched.append((list(urls), list(terms)))
        return [{"ok": True, "url": url, "matches": [f"hit {terms[0]}"]} for url in urls]


class SlowLinkedScriptedAdapter(LinkedScriptedAdapter):
    def fetch_linked_text(self, surface, urls, terms, **kwargs):
        time.sleep(0.2)
        return super().fetch_linked_text(surface, urls, terms, **kwargs)


def _limited_linked_read_budget(monkeypatch, seconds=1.0):
    from grounder_tool.server import query_api

    monkeypatch.setattr(query_api, "READ_ROWS_TOTAL_TIME_BUDGET_SECONDS", seconds)


def test_linked_input_validation_errors_are_recoverable():
    core = GrounderCore(LinkedScriptedAdapter([linked_fixture_page()]))
    cases = [
        ({"linked": ""}, "must not be empty"),
        ({"linked": "x" * 101}, "at most 100"),
        ({"linked": "x", "sql": "SELECT title FROM c1"}, "cannot be combined with sql"),
        ({"linked": "x", "group_by": ["title"]}, "cannot be combined with group_by"),
        ({"linked": "x", "measures": [{"op": "count", "as": "n"}]}, "cannot be combined with aggregate"),
    ]
    for kwargs, detail in cases:
        out = core.read_rows("Products", **kwargs)
        assert out["error"]["code"] == "invalid_argument"
        assert detail in out["error"]["detail"]


def test_linked_rows_keep_alignment_without_an_artificial_row_cap():
    adapter = LinkedScriptedAdapter([linked_fixture_page(21)])
    out = GrounderCore(adapter).read_rows("Products", linked="modular")
    data = out["data"]
    assert len(data["linked"]) == 21
    assert data["linked"][0]["matches"] == ["hit modular"]
    assert data["linked"][0]["values"]
    assert data["linked"][20]["matches"] == ["hit modular"]
    assert data["linked_coverage"] == {
        "returned": 21, "verified": 21, "matched": 21, "skipped": 0, "errors": 0, "unchecked": 0, "scan_complete": True,
    }
    assert "linked_note" not in data
    assert [url for call in adapter.fetched for url in call[0]] == [f"http://fixture.test/item-{index}" for index in range(21)]


def test_linked_continuation_exists_when_the_parent_population_is_already_complete(monkeypatch):
    _limited_linked_read_budget(monkeypatch)
    adapter = SlowLinkedScriptedAdapter([linked_fixture_page(21)])
    core = GrounderCore(adapter)
    try:
        first = core.read_rows("Products", scope="traverse", linked="modular")
        assert "error" not in first, first
        assert first["data"]["coverage"]["complete"] is True
        assert first["next"]
        action = first["data"]["coverage_guidance"]["action"]
        assert "1 remaining linked rows" in action
        assert "about 1 more read_rows calls" in action
        guidance_call = first["data"]["coverage_guidance"]["next_call"]
        assert guidance_call["tool"] == "read_rows"
        assert guidance_call["arguments"]["cursor"] == first["next"]
        assert guidance_call["arguments"]["linked"] == "modular"
        calls_before = len(adapter.fetched)
        assert [url for call in adapter.fetched for url in call[0]] == [f"http://fixture.test/item-{index}" for index in range(20)]

        second = core.read_rows("Products", scope="traverse", linked="modular", cursor=first["next"])
        assert "error" not in second, second
        assert adapter.fetched[calls_before][0] == ["http://fixture.test/item-20"]
        assert second["data"]["linked_coverage"]["scan_complete"] is True
        assert second["data"]["linked_coverage"]["verified"] == 21
    finally:
        core.close()


def test_completed_population_cursor_rejects_changed_rows(monkeypatch):
    _limited_linked_read_budget(monkeypatch)
    page = linked_fixture_page(21)
    adapter = SlowLinkedScriptedAdapter([page])
    core = GrounderCore(adapter)
    try:
        first = core.read_rows("Products", scope="traverse", linked="modular")
        assert first["next"]
        page.collections[0].rows[0].cells[0].text = "Changed item"
        resumed = core.read_rows("Products", scope="traverse", linked="modular", cursor=first["next"])
        assert resumed["error"]["code"] == "invalid_cursor"
    finally:
        core.close()


def test_completed_population_cursor_rejects_a_changed_total(monkeypatch):
    _limited_linked_read_budget(monkeypatch)
    page = linked_fixture_page(21)
    adapter = SlowLinkedScriptedAdapter([page])
    core = GrounderCore(adapter)
    try:
        first = core.read_rows("Products", scope="traverse", linked="modular")
        assert first["next"]
        page.collections[0].coverage["total"] = 22
        resumed = core.read_rows("Products", scope="traverse", linked="modular", cursor=first["next"])
        assert resumed["error"]["code"] == "invalid_cursor"
    finally:
        core.close()


def test_linked_continuations_cover_rows_beyond_the_receipt_link_cap():
    adapter = LinkedScriptedAdapter([linked_fixture_page(55)])
    core = GrounderCore(adapter)
    try:
        cursor = None
        outcome = None
        for _step in range(3):
            kwargs = {"scope": "traverse", "linked": "modular"}
            if cursor:
                kwargs["cursor"] = cursor
            outcome = core.read_rows("Products", **kwargs)
            assert "error" not in outcome, outcome
            cursor = outcome.get("next")
        assert outcome is not None
        assert outcome["data"]["linked_coverage"]["verified"] == 55
        assert outcome["data"]["linked_coverage"]["scan_complete"] is True
        fetched = [url for call in adapter.fetched for url in call[0]]
        assert fetched[-1] == "http://fixture.test/item-54"
        assert len(set(fetched)) == 55
    finally:
        core.close()


def test_linked_cursor_resumes_detail_scans_without_refetching_checked_rows():
    from tests.test_round6_static_population import StaticScriptedAdapter, static_page_fixture

    class LinkedStaticAdapter(StaticScriptedAdapter):
        def __init__(self, page):
            super().__init__(page)
            self.linked_fetched = []

        def fetch_static_collections(self, surface, urls, **kwargs):
            out = super().fetch_static_collections(surface, urls, **kwargs)
            for item in out:
                for collection in item.get("collections") or []:
                    for raw_row in collection.get("rows") or []:
                        if raw_row.get("cells"):
                            raw_row["cells"][0]["href"] = f"/detail-{raw_row['key']}"
            return out

        def fetch_linked_text(self, surface, urls, terms, **kwargs):
            self.linked_fetched.append(list(urls))
            return [{"ok": True, "url": url, "matches": ["hit modular"]} for url in urls]

    page = static_page_fixture(total=4)
    page.collections[0].rows[0].cells[0].href = "/detail-p1-0"
    adapter = LinkedStaticAdapter(page)
    core = GrounderCore(adapter)
    try:
        first = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=1, linked="modular")
        assert "error" not in first, first
        assert first["next"]
        guidance = first["data"]["coverage_guidance"]["next_call"]["arguments"]
        assert guidance["linked"] == "modular"
        assert adapter.linked_fetched == [["https://shop.test/detail-p1-0"]]

        second = core.read_rows(
            "Products", columns=["title"], scope="traverse", max_pages=1, cursor=first["next"], linked="modular",
        )
        assert "error" not in second, second
        assert second["data"]["coverage"]["seen"] >= 2
        assert len(second["data"]["linked"]) == len(second["data"]["rows"])
        assert adapter.linked_fetched[-1] == ["https://shop.test/detail-p2-0"]
    finally:
        core.close()



def test_linked_read_reuses_cached_partial_population_when_limit_and_columns_change():
    from tests.test_server_query_traversal import grid_page, row

    class LinkedPagingAdapter(LinkedScriptedAdapter):
        pass

    pages = []
    for page_index, names in enumerate((("Alice", "Bob"), ("Cara", "Dan"), ("Eve", "Finn"))):
        rows = []
        for row_index, name in enumerate(names):
            key = page_index * 2 + row_index
            item = row(f"r{key}", name, (key + 1) * 10)
            item.cells[0].href = f"/item-{key}"
            rows.append(item)
        pages.append(grid_page("", rows, total=6))

    adapter = LinkedPagingAdapter(pages)
    core = GrounderCore(adapter)
    try:
        first = core.read_rows("Orders", columns=["customer"], limit=3, scope="traverse", max_pages=2, detail="full")
        assert "error" not in first, first
        assert first["data"]["coverage"]["complete"] is False
        dispatches = adapter.dispatch_count

        second = core.read_rows("Orders", columns=["total"], limit=2, scope="traverse", max_pages=2, linked="modular", detail="full")
        assert "error" not in second, second
        assert adapter.dispatch_count == dispatches
        assert second["data"]["coverage"]["cache_reused"] is True
        assert "already satisfies this row selection" in second["data"]["coverage"]["end_evidence"]
        assert len(second["data"]["rows"]) == 2
        assert len(second["data"]["linked"]) == 2
    finally:
        core.close()


def test_linked_stage_uses_only_the_remaining_total_read_budget(monkeypatch):
    import time

    import grounder_tool.server.query_api as query_api
    from tests.test_server_query_traversal import grid_page, row

    monkeypatch.setattr(query_api, "READ_ROWS_TOTAL_TIME_BUDGET_SECONDS", 0.4)
    original_traverse = query_api.traverse_collection

    def slow_traverse(*args, **kwargs):
        time.sleep(0.5)
        return original_traverse(*args, **kwargs)

    monkeypatch.setattr(query_api, "traverse_collection", slow_traverse)
    item = row("r1", "Alice", 10)
    item.cells[0].href = "/item-0"
    page = grid_page("", [item], total=1)
    page.collections[0].pager = None
    page.elements = []
    adapter = LinkedScriptedAdapter([page])
    seen_timeouts = []
    original_fetch = adapter.fetch_linked_text

    def fetch(surface, urls, terms, **kwargs):
        seen_timeouts.append(kwargs.get("timeout_seconds"))
        return original_fetch(surface, urls, terms, **kwargs)

    adapter.fetch_linked_text = fetch
    core = GrounderCore(adapter)
    try:
        out = core.read_rows("Orders", scope="traverse", linked="modular", detail="full")
        assert "error" not in out, out
        assert seen_timeouts == []
        assert out["data"]["linked"] == [{"unchecked": "linked-page time budget was exhausted"}]
        assert "not checked" in out["data"]["linked_note"]
        assert "total read_rows budget" in out["data"]["linked_note"]
    finally:
        core.close()


def test_linked_budget_cap_is_reported_and_continuation_uses_the_effective_budget(monkeypatch):
    from grounder_tool.server import query_api

    original_attach = query_api.attach_linked_results

    def compressed_budget_attach(*args, **kwargs):
        kwargs["time_budget_seconds"] = 0.0
        return original_attach(*args, **kwargs)

    monkeypatch.setattr(query_api, "attach_linked_results", compressed_budget_attach)
    adapter = LinkedScriptedAdapter([linked_fixture_page(21)])
    core = GrounderCore(adapter)
    try:
        out = core.read_rows("Products", scope="traverse", linked="modular", population_time_budget_seconds=60)
        assert "error" not in out, out
        note = next(item for item in out["data"]["interpreted_as"] if item["field"] == "population_time_budget_seconds")
        assert note["given"] == 60.0
        assert note["interpreted_as"] == 20.0
        assert "capped at 20 seconds" in note["reason"]
        assert out["data"]["coverage_guidance"]["next_call"]["arguments"]["population_time_budget_seconds"] == 20.0
    finally:
        core.close()


def test_first_linked_read_uses_the_remaining_total_read_budget():
    adapter = LinkedScriptedAdapter([linked_fixture_page(1)])
    seen_timeouts = []
    original_fetch = adapter.fetch_linked_text

    def fetch(surface, urls, terms, **kwargs):
        seen_timeouts.append(kwargs.get("timeout_seconds"))
        return original_fetch(surface, urls, terms, **kwargs)

    adapter.fetch_linked_text = fetch
    out = GrounderCore(adapter).read_rows("Products", linked="modular")
    assert "error" not in out, out
    assert len(seen_timeouts) == 1
    assert seen_timeouts[0] > 18.0


def test_linked_cross_origin_rows_are_skipped_without_fetch():
    page = linked_fixture_page(1)
    row = page.collections[0].rows[0]
    row.cells[0].href = "http://other-origin.test/item-0"
    adapter = LinkedScriptedAdapter([page])
    out = GrounderCore(adapter).read_rows("Products", linked="modular")
    assert out["data"]["linked"] == [{"skipped": "cross-origin link not fetched"}]
    assert adapter.fetched == []


def test_linked_time_budget_marks_unstarted_rows_unchecked():
    import time

    from grounder_tool.server.linked_reads import attach_linked_results

    page = linked_fixture_page(20)
    merged = page.collections[0]
    row_keys = [row.key for row in merged.rows]
    links = {row.key: f"http://fixture.test/item-{index}" for index, row in enumerate(merged.rows)}

    class SlowAdapter:
        def fetch_linked_text(self, surface, urls, terms, **kwargs):
            time.sleep(0.5)
            return [{"ok": True, "url": url, "matches": ["hit"]} for url in urls]

    linked, note = attach_linked_results(
        SlowAdapter(), "s-1", page, merged, [[row.cells[0].text] for row in merged.rows], row_keys, links, "modular",
        time_budget_seconds=0.3,
    )
    assert [item["matches"] for item in linked[:5]] == [["hit"]] * 5
    assert all(item["values"] for item in linked[:5])
    assert all("unchecked" in item for item in linked[5:])
    assert "15 returned rows were not checked" in note


def test_product_page_with_option_radios_and_bullets_shows_its_description(web_core, fixture_server):
    base, _requests = fixture_server
    summary = web_core.open(f"{base}/product", detail="compact")["data"]["summary"]
    assert summary.startswith("Holds up to 9 muddy boots")
    assert "Stacks flat" in summary
    assert "SKU" not in summary and "Save for later" not in summary


def test_find_reports_readable_page_text_instead_of_absent(web_core, fixture_server):
    base, _requests = fixture_server
    web_core.open(f"{base}/product")
    found = web_core.find_text("muddy boot")["data"]
    assert found["status"] == "ok"
    assert found["matches"][0]["type"] == "text"
    assert "9 muddy boots" in found["matches"][0]["text"]
    assert web_core.find_text("uddy boots")["data"]["status"] != "ok"  # word starts only
    assert web_core.find_text("zeppelin")["data"]["status"] == "absent"


def test_slow_linked_pages_get_time_to_answer():
    from grounder_tool.server import linked_reads

    seen = []
    page = linked_fixture_page(6)
    merged = page.collections[0]

    class Adapter:
        def fetch_linked_text(self, surface, urls, terms, *, concurrency, timeout_seconds):
            seen.append((len(urls), concurrency, timeout_seconds))
            return [{"ok": True, "url": url, "matches": []} for url in urls]

    links = {row.key: f"http://fixture.test/item-{index}" for index, row in enumerate(merged.rows)}
    linked_reads.attach_linked_results(
        Adapter(), "s-1", page, merged, [[1]] * 6, [row.key for row in merged.rows], links, "x",
    )
    assert [item[:2] for item in seen] == [(5, 5), (1, 1)]
    assert min(item[2] for item in seen) >= 5


def test_linked_cursor_outcomes_match_relative_and_absolute_href_keys():
    from grounder_tool.server.linked_reads import attach_linked_results

    page = linked_fixture_page(1)
    row = page.collections[0].rows[0]
    row.key = "/item-0"
    row.key_quality = "href"
    merged = page.collections[0]

    class Adapter:
        def __init__(self):
            self.calls = 0

        def fetch_linked_text(self, surface, urls, terms, **kwargs):
            self.calls += 1
            return [{"ok": True, "url": url, "matches": ["new"]} for url in urls]

    adapter = Adapter()
    linked, _note, coverage, outcomes = attach_linked_results(
        adapter, "s-1", page, merged, [["Item 0"]], [row.key], {row.key: "http://fixture.test/item-0"}, "modular",
        prior_outcomes={"http://fixture.test/item-0": {"matches": ["hit"]}}, return_state=True,
    )
    assert adapter.calls == 0
    assert linked == [{"matches": ["hit"], "values": ["Item 0"]}]
    assert coverage["verified"] == 1
    assert outcomes["http://fixture.test/item-0"]["matches"] == ["hit"]


def test_linked_timeouts_are_unchecked_and_retried_with_legacy_error_state():
    from grounder_tool.server.linked_reads import attach_linked_results

    page = linked_fixture_page(2)
    merged = page.collections[0]
    row_keys = [row.key for row in merged.rows]
    links = {row.key: f"http://fixture.test/item-{index}" for index, row in enumerate(merged.rows)}
    values = [[row.cells[0].text] for row in merged.rows]

    class TimeoutAdapter:
        def fetch_linked_text(self, surface, urls, terms, **kwargs):
            return [{"ok": False, "url": url, "error": "timed out", "timeout": True} for url in urls]

    linked, note, coverage, outcomes = attach_linked_results(
        TimeoutAdapter(), "s-1", page, merged, values, row_keys, links, "modular", return_state=True,
    )
    assert all("unchecked" in item for item in linked)
    assert coverage["errors"] == 0
    assert coverage["unchecked"] == 2
    assert outcomes == {}
    assert "timed out or did not complete" in note

    class OkAdapter:
        def __init__(self):
            self.urls = []

        def fetch_linked_text(self, surface, urls, terms, **kwargs):
            self.urls.extend(urls)
            return [{"ok": True, "url": url, "matches": ["hit"]} for url in urls]

    adapter = OkAdapter()
    retried, _note, _coverage, outcomes = attach_linked_results(
        adapter, "s-1", page, merged, values, row_keys, links, "modular",
        prior_outcomes={"r0": {"error": "timed out"}, "r1": {"error": "HTTP 404"}}, return_state=True,
    )
    assert adapter.urls == ["http://fixture.test/item-0"]
    assert retried[0]["matches"] == ["hit"]
    assert retried[1] == {"error": "HTTP 404"}
    assert outcomes["r0"]["matches"] == ["hit"]
    assert outcomes["r1"] == {"error": "HTTP 404"}


def test_serialized_same_cookie_linked_fetches_pipeline_after_probe(web_core):
    import time

    delay = 0.15

    class SerializedHandler(BaseHTTPRequestHandler):
        lock = threading.Lock()

        def do_GET(self):
            if self.path == "/":
                rows = "".join(f'<tr><td><a href="/item-{index}">Item {index}</a></td></tr>' for index in range(6))
                body = f'<!doctype html><title>Orders</title><main><table aria-label="Orders"><thead><tr><th>Order</th></tr></thead><tbody>{rows}</tbody></table></main>'.encode()
                self.send_response(200)
                self.send_header("content-type", "text/html; charset=utf-8")
                self.send_header("content-length", str(len(body)))
                self.send_header("set-cookie", "session=fixture; Path=/")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.startswith("/item-"):
                with type(self).lock:
                    time.sleep(delay)
                    body = b"<!doctype html><title>Item</title><main><p>needle detail</p></main>"
                    self.send_response(200)
                    self.send_header("content-type", "text/html; charset=utf-8")
                    self.send_header("content-length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), SerializedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        opened = web_core.open(f"http://127.0.0.1:{server.server_port}/")
        assert "error" not in opened, opened
        adapter = web_core.adapters["web"]
        original_fetch = adapter.fetch_linked_text
        batches = []

        def fetch(surface, urls, terms, **kwargs):
            batches.append((len(urls), kwargs.get("concurrency")))
            return original_fetch(surface, urls, terms, **kwargs)

        adapter.fetch_linked_text = fetch
        out = web_core.read_rows("Orders", linked="needle")
        assert "error" not in out, out
        assert out["data"]["linked_coverage"]["errors"] == 0
        assert out["data"]["linked_coverage"]["verified"] == 6
        assert batches == [(2, 2), (4, 4)]
    finally:
        server.shutdown()
        server.server_close()


def test_serialized_fixture_scan_leaves_rows_unchecked_instead_of_abandoned():
    import time

    from grounder_tool.server import linked_reads
    from grounder_tool.server.static_http import fetch_html_documents

    delay = 0.3
    row_count = 37

    class LockedHandler(BaseHTTPRequestHandler):
        lock = threading.Lock()

        def do_GET(self):
            time.sleep(delay * 0.48)
            with type(self).lock:
                time.sleep(delay * 0.52)
                body = b"<!doctype html><title>Item</title><main><p>needle detail</p></main>"
                self.send_response(200)
                self.send_header("content-type", "text/html; charset=utf-8")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, *args):
            return

    class Adapter:
        linked_fetch_reports_timing = True

        def __init__(self, origin):
            self.origin = origin
            self.batch_sizes = []

        def fetch_linked_text(self, surface, urls, terms, *, concurrency, timeout_seconds):
            self.batch_sizes.append(len(urls))
            return fetch_html_documents(
                urls,
                origin=self.origin,
                cookies=[{"name": "session", "value": "fixture", "domain": "127.0.0.1", "path": "/"}],
                concurrency=concurrency,
                max_bytes=100_000,
                timeout_seconds=timeout_seconds,
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), LockedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        origin = f"http://127.0.0.1:{server.server_port}"
        page = linked_fixture_page(row_count)
        page.url = f"{origin}/"
        merged = page.collections[0]
        row_keys = [row.key for row in merged.rows]
        links = {row.key: f"{origin}/item-{index}" for index, row in enumerate(merged.rows)}
        adapter = Adapter(origin)
        linked, note, coverage, _outcomes = linked_reads.attach_linked_results(
            adapter, "s-1", page, merged, [[row.cells[0].text] for row in merged.rows], row_keys, links, "needle",
            max_rows=row_count, time_budget_seconds=2.0, return_state=True,
        )
        assert coverage["errors"] == 0
        assert coverage["verified"] >= 9
        assert coverage["unchecked"] == row_count - coverage["verified"]
        assert coverage["unchecked"] > 0
        assert "timed out or did not complete" not in note
        assert all("error" not in item for item in linked)
        assert adapter.batch_sizes[:2] == [2, 5]
    finally:
        server.shutdown()
        server.server_close()


def test_linked_fetch_timeout_is_bounded_by_the_remaining_read_budget():
    from grounder_tool.server.linked_reads import attach_linked_results

    page = linked_fixture_page(1)
    merged = page.collections[0]
    seen = []

    class Adapter:
        def fetch_linked_text(self, surface, urls, terms, *, concurrency, timeout_seconds):
            seen.append(timeout_seconds)
            return [{"ok": True, "url": url, "matches": []} for url in urls]

    attach_linked_results(
        Adapter(), "s-1", page, merged, [["Item 0"]], [merged.rows[0].key],
        {merged.rows[0].key: "http://fixture.test/item-0"}, "modular", time_budget_seconds=0.5,
    )
    assert len(seen) == 1 and 0 < seen[0] <= 0.5


def test_completion_timing_detects_serialization_without_flagging_parallel_fetches():
    from grounder_tool.server.linked_reads import _serialized_session_timing

    assert _serialized_session_timing([
        {"elapsed_seconds": 0.82}, {"elapsed_seconds": 0.41},
    ]) is True
    assert _serialized_session_timing([
        {"elapsed_seconds": 0.41}, {"elapsed_seconds": 0.43},
    ]) is False


@pytest.mark.parametrize("href,label,expected", [
    ("http://x.test/customer/logout", "Sign out", True),
    ("http://x.test/cart/add/id/3", "Lamp", True),
    ("http://x.test/post/deleteItem/3", "Post", True),
    ("http://x.test/list?action=archive&id=2", "Row", True),
    ("http://x.test/orders/reorder/3", "Order 3", True),
    ("http://x.test/row/3", "Remove", True),
    ("http://x.test/orders/view/3", "000000123", False),
    ("http://x.test/orders/view/3", "View Order Reorder", True),
    ("http://x.test/orders/reorder/3", "View Order Reorder", True),
    ("http://x.test/heat-transfer-paper-for-dark-cotton-shirts.html", "Heat Transfer Paper for Dark Cotton Shirts", False),
    ("http://x.test/stain-remover-that-helps-remove-ink.html", "Stain Remover That Helps Remove Ink", False),
    ("http://x.test/admin/order/hold/order_id/7/key/abc", "Order 7", True),
    ("http://x.test/admin/order/email/order_id/7/key/abc", "Order 7", True),
    ("http://x.test/admin/order/view/order_id/7/key/abc", "View", False),
])
def test_action_like_links_are_recognized_without_blocking_items(href, label, expected):
    from grounder_tool.server.linked_reads import action_like_link

    assert action_like_link(href, label) is expected


def test_plain_row_reads_do_not_advertise_a_linked_search_hint():
    core = GrounderCore(LinkedScriptedAdapter([linked_fixture_page(3)]))
    assert "link_hint" not in core.read_rows("Products")["data"]
    assert "link_hint" not in core.read_rows("Products", linked="modular")["data"]


def test_linked_read_prefers_the_detail_link_over_an_action_link(web_core, fixture_server):
    base, requests = fixture_server
    opened = web_core.open(f"{base}/orders")
    assert "error" not in opened, opened

    out = web_core.read_rows("Orders", linked="needle")
    assert "error" not in out, out
    assert len(out["data"]["linked"]) == 8
    assert not any("skipped" in item for item in out["data"]["linked"])
    assert out["data"]["linked"][2]["matches"]
    assert any("2024-01-03" in str(value) for value in out["data"]["linked"][2]["values"])
    assert "/orders/view/3" in {path for _method, path in requests}
    assert "/orders/view/7" in {path for _method, path in requests}
    assert not any(path.startswith("/orders/reorder/") for _method, path in requests)


def test_linked_read_skips_rows_with_only_action_links(web_core, fixture_server):
    base, requests = fixture_server
    opened = web_core.open(f"{base}/mixed-orders")
    assert "error" not in opened, opened

    out = web_core.read_rows("Orders", linked="ordinary")
    assert "error" not in out, out
    first, second, third = out["data"]["linked"]
    assert first["matches"]
    assert second == {"skipped": "action-like link not fetched"}
    assert third == {"skipped": "row has no linked page"}
    assert "/orders/view/11" in {path for _method, path in requests}
    assert not any(path.startswith("/orders/reorder/") for _method, path in requests)



def test_repeated_detail_navigation_surfaces_the_linked_read_once_useful(web_core, fixture_server):
    base, _requests = fixture_server
    assert "error" not in web_core.open(f"{base}/orders")
    first = web_core.open(f"{base}/orders/view/1", detail="compact")
    assert "error" not in first, first
    first_next = first.get("next") or {}
    assert first_next.get("arguments", {}).get("linked") is None

    second = web_core.open(f"{base}/orders/view/2", detail="compact")
    assert "error" not in second, second
    assert second["next"] == {
        "tool": "read_rows",
        "arguments": {"collection": "Orders", "scope": "traverse", "linked": "<text>"},
    }
    third = web_core.open(f"{base}/orders/view/3", detail="compact")
    assert "error" not in third, third
    assert not (third.get("next") or {}).get("arguments", {}).get("linked")

    arguments = dict(second["next"]["arguments"])
    arguments["linked"] = "needle"
    collection = arguments.pop("collection")
    found = web_core.read_rows(collection, **arguments)
    assert "error" not in found, found
    assert found["data"]["linked"][2]["matches"]


def test_linked_hint_survives_returning_to_the_listing_between_detail_clicks(web_core, fixture_server):
    base, _requests = fixture_server
    assert "error" not in web_core.open(f"{base}/orders")

    def ref_for(href: str) -> str:
        snap = web_core.snapshot(budget=2500)
        assert "error" not in snap, snap
        for control in snap["data"].get("other_controls", []):
            if control.get("href") == href:
                return control["ref"]
        raise AssertionError(f"missing ref for {href}")

    first = web_core.act({"op": "click", "ref": ref_for("/orders/view/1")}, detail="compact")
    assert "error" not in first, first
    assert not (first.get("next") or {}).get("arguments", {}).get("linked")

    assert "error" not in web_core.open(f"{base}/orders")
    second = web_core.act({"op": "click", "ref": ref_for("/orders/view/2")}, detail="compact")
    assert "error" not in second, second
    assert second["next"] == {
        "tool": "read_rows",
        "arguments": {"collection": "Orders", "scope": "traverse", "linked": "<text>"},
    }


def test_detail_hint_requires_detail_link_evidence_in_the_listing():
    from dataclasses import replace

    from grounder_tool.server.done_check import DetailNavigationTracker

    listing = linked_fixture_page(8)
    for row in listing.collections[0].rows:
        row.cells[0].href = ""
    tracker = DetailNavigationTracker()
    tracker.observe(listing)
    detail = None
    for index in (1, 2):
        detail = replace(
            listing,
            url=f"http://fixture.test/item-{index}",
            title=f"Item {index}",
            collections=[],
        )
        tracker.observe(detail)
    assert tracker.repeated_detail_source(detail) is None


def test_detail_pages_absent_from_the_listing_do_not_surface_the_linked_hint(web_core, fixture_server):
    base, _requests = fixture_server
    assert "error" not in web_core.open(f"{base}/orders")
    assert "error" not in web_core.open(f"{base}/outside/1", detail="compact")
    second = web_core.open(f"{base}/outside/2", detail="compact")
    assert "error" not in second, second
    assert not (second.get("next") or {}).get("arguments", {}).get("linked")


def test_plain_listing_read_makes_no_linked_detail_requests(web_core, fixture_server):
    base, requests = fixture_server
    assert "error" not in web_core.open(f"{base}/orders")
    requests.clear()
    out = web_core.read_rows("Orders")
    assert "error" not in out, out
    assert not any(path.startswith("/orders/") for _method, path in requests)


def test_run_lookup_rows_uses_the_shared_linked_read_path():
    adapter = LinkedScriptedAdapter([linked_fixture_page(3)])
    core = GrounderCore(adapter)
    out = core.run(
        "const r = await lookupRows('Products', {linked: 'modular'});"
        "return {row_count: r.row_count, linked: r.linked.length, coverage: r.linked_coverage, keys: Object.keys(r).sort()};"
    )
    assert "error" not in out, out
    returned = out["data"]["returned"]
    assert returned["row_count"] == returned["linked"] == 3
    assert returned["coverage"] == {
        "returned": 3,
        "verified": 3,
        "matched": 3,
        "skipped": 0,
        "errors": 0,
        "unchecked": 0,
        "scan_complete": True,
    }
    assert "linked" in returned["keys"] and "linked_coverage" in returned["keys"]
    assert adapter.fetched == [(["http://fixture.test/item-0", "http://fixture.test/item-1", "http://fixture.test/item-2"], ["modular"])]
    assert [operation["op"] for operation in out["receipt"]["operations"]] == ["rows"]
    assert out["receipt"]["effects"]["fetch_rows"] == 0
    core.close()


def test_run_lookup_rows_accepts_legacy_detail_where_as_linked_terms():
    adapter = LinkedScriptedAdapter([linked_fixture_page(2)])
    core = GrounderCore(adapter)
    out = core.run(
        "const r = await lookupRows('Products', {}, 'Ignored detail collection',"
        " {where: [['Title', 'contains', 'modular']]}, {budget: 8});"
        "return {linked: r.linked.length, coverage: r.linked_coverage};"
    )
    assert "error" not in out, out
    assert out["data"]["returned"]["linked"] == 2
    assert adapter.fetched[0][1] == ["modular"]
    core.close()


def test_run_lookup_rows_requires_linked_text():
    core = GrounderCore(LinkedScriptedAdapter([linked_fixture_page(2)]))
    out = core.run("return await lookupRows('Products', {})")
    assert out["error"]["code"] == "script_error"
    assert "requires linked text" in out["error"]["detail"]
    core.close()


def test_run_lookup_rows_accepts_a_collection_object_reference():
    adapter = LinkedScriptedAdapter([linked_fixture_page(2)])
    core = GrounderCore(adapter)
    out = core.run("const r = await lookupRows({collection: 'Products'}, {linked: 'modular'}); return r.linked.length")
    assert "error" not in out, out
    assert out["data"]["returned"] == 2
    assert adapter.fetched
    core.close()


def test_long_linked_listings_advertise_the_linked_read_in_row_snapshot_and_find_receipts():
    core = GrounderCore(LinkedScriptedAdapter([linked_fixture_page(12)]))
    expected = {"tool": "read_rows", "arguments": {"collection": "Products", "scope": "traverse", "linked": "<text>"}}
    assert core.read_rows("Products")["data"]["link_hint"] == expected
    assert core.snapshot()["data"]["link_hint"] == expected
    assert core.find_text("Item 1")["data"]["link_hint"] == expected
    core.close()


def test_paginated_short_listings_advertise_the_linked_read():
    page = linked_fixture_page(3)
    collection = page.collections[0]
    collection.coverage = {"seen": 3, "total": 30, "complete": False}
    collection.pager = {"next_ref": 0}
    core = GrounderCore(LinkedScriptedAdapter([page]))
    hint = core.read_rows("Products")["data"].get("link_hint")
    assert hint == {"tool": "read_rows", "arguments": {"collection": "Products", "scope": "traverse", "linked": "<text>"}}
    core.close()


def test_long_listings_without_detail_links_do_not_advertise_the_linked_read():
    page = linked_fixture_page(12)
    for row in page.collections[0].rows:
        row.cells[0].href = ""
    core = GrounderCore(LinkedScriptedAdapter([page]))
    assert "link_hint" not in core.read_rows("Products")["data"]
    assert "link_hint" not in core.snapshot()["data"]
    assert "link_hint" not in core.find_text("Item 1")["data"]
    core.close()


def test_run_detail_open_loop_receipt_points_to_the_linked_read(web_core, fixture_server):
    import json

    base, _requests = fixture_server
    script = f"""
      const base = {json.dumps(base)};
      await open(base + '/orders');
      await rows('Orders', {{scope: 'visible'}});
      for (const id of [1, 2, 3]) await open(base + '/orders/view/' + id + '/');
      return true;
    """
    out = web_core.run(script)
    assert "error" not in out, out
    assert out["receipt"]["link_hint"] == {
        "tool": "read_rows",
        "arguments": {"collection": "Orders", "scope": "traverse", "linked": "<text>"},
    }


def test_run_receipt_does_not_hint_before_a_detail_open_loop(web_core, fixture_server):
    import json

    base, _requests = fixture_server
    script = f"""
      const base = {json.dumps(base)};
      await open(base + '/orders');
      await rows('Orders', {{scope: 'visible'}});
      for (const id of [1, 2]) await open(base + '/orders/view/' + id + '/');
      return true;
    """
    out = web_core.run(script)
    assert "error" not in out, out
    assert "link_hint" not in out["receipt"]


def test_run_lookup_rows_preserves_linked_cursor_and_continuation_shape(monkeypatch):
    _limited_linked_read_budget(monkeypatch)
    adapter = SlowLinkedScriptedAdapter([linked_fixture_page(21)])
    core = GrounderCore(adapter)
    try:
        out = core.run(
            "const r = await lookupRows('Products', {scope: 'traverse', linked: 'modular'});"
            "return {next: r.next, coverage: r.linked_coverage, guidance: r.coverage_guidance};"
        )
        assert "error" not in out, out
        returned = out["data"]["returned"]
        assert returned["next"]
        assert returned["coverage"]["unchecked"] > 0
        assert returned["guidance"]["next_call"]["tool"] == "read_rows"
        assert returned["guidance"]["next_call"]["arguments"]["cursor"] == returned["next"]
        assert returned["guidance"]["next_call"]["arguments"]["linked"] == "modular"
    finally:
        core.close()


def test_linked_placeholder_from_hint_is_rejected():
    from grounder_tool.server.errors import ServerError
    from grounder_tool.server.linked_reads import validate_linked_input

    with pytest.raises(ServerError, match="placeholder"):
        validate_linked_input("<text>")
    assert validate_linked_input("<b>bold</b> lamp") == "<b>bold</b> lamp"
