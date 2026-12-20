from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from grounder.extract.ax import page_from_dump
from grounder.extract.uia import page_from_tree
from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server import snapshot_first as snapshot_first_module
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.navigation import NavigationResult
from grounder_tool.server.navigation_model import Arrival
from grounder_tool.server.refs import SurfaceState, commit_page
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.semantic import navigation_edges, semantic_collection_names
from grounder_tool.server.web import WebAdapter
from tests.test_server_mcp import SyncMCP, call

HOME_HTML = """<!doctype html><title>Home</title><nav>
<button id="beauty" aria-expanded="false">Beauty &amp; Personal Care</button>
<div id="sub" hidden><a href="/skin" role="menuitem">Skin Care</a></div>
<button id="sports" aria-expanded="false">Sports &amp; Outdoors</button>
<button id="clothing" aria-expanded="false">Clothing, Shoes &amp; Jewelry</button>
<a id="home" href="/home-kitchen" role="menuitem">Home &amp; Kitchen</a>
<div id="homeSub" hidden><a id="furniture" href="/home-kitchen/furniture" role="menuitem">Furniture</a>
<div id="furnitureSub" hidden><a href="/home-kitchen/furniture/accent-furniture" role="menuitem">Accent Furniture</a>
<a href="/home-kitchen/furniture/kitchen-furniture" role="menuitem">Kitchen Furniture</a></div></div>
</nav><main>home</main><script>
beauty.onclick=()=>{sub.hidden=!sub.hidden;beauty.setAttribute('aria-expanded',sub.hidden?'false':'true')}
home.onmouseover=()=>{homeSub.hidden=false}
furniture.onmouseover=()=>{furnitureSub.hidden=false}
home.onclick=(event)=>event.preventDefault()
furniture.onclick=(event)=>event.preventDefault()
</script>"""

ACCENT_HTML = """<!doctype html><title>Accent Furniture</title><nav>
<a href="/home-kitchen">Home &amp; Kitchen</a><a href="/home-kitchen/furniture">Furniture</a><a href="/home-kitchen/furniture/accent-furniture" aria-current="page">Accent Furniture</a>
</nav><table aria-label="Products"><thead><tr><th>Name</th><th>Price</th></tr></thead><tbody>
<tr><td>Accent Chair</td><td>180</td></tr><tr><td>Accent Table</td><td>210</td></tr></tbody></table>"""

SKIN_HTML = """<!doctype html><title>Skin Care</title><nav>
<button aria-expanded="true">Beauty &amp; Personal Care</button><a href="/skin" aria-current="page">Skin Care</a>
</nav><label for="sort">Sort by</label><select id="sort" aria-label="Sort by" onchange="render(true)"><option>Position</option><option>Price</option></select>
<a id="dir" href="#" onclick="event.preventDefault();render(textContent.includes('Descending'))">Set Descending Direction</a>
<nav aria-label="Filters"><a href="/skin?price=0-20">Price 0-20</a><a href="/skin?price=0-20">Price $0.00 - $19.99 2 item</a></nav>
<table aria-label="Products"><thead><tr><th>Name</th><th>Price</th></tr></thead><tbody id="rows">
<tr><td>Alpha</td><td>19.99</td></tr><tr><td>Beta</td><td>10</td></tr><tr><td>Gamma</td><td>12</td></tr></tbody></table><script>
function render(desc){let rows=[...document.querySelectorAll('#rows tr')];
rows.sort((a,b)=>{let av=+a.children[1].textContent,bv=+b.children[1].textContent;return desc?bv-av:av-bv});
rows.forEach(r=>document.querySelector('#rows').appendChild(r));dir.textContent=desc?'Set Ascending Direction':'Set Descending Direction'}
const range=(location.search.match(/price=([0-9]+(?:[.][0-9]+)?)-([0-9]+(?:[.][0-9]+)?)?/)||[]).slice(1).map(x=>x===undefined?undefined:Number(x));
if(range.length)document.querySelectorAll('#rows tr').forEach(r=>{const v=+r.children[1].textContent;if(v<range[0]||(range[1]!==undefined&&v>range[1]))r.remove()});
</script>"""

def paged_source_html(page_no: int) -> str:
    start = (page_no - 1) * 2
    rows = []
    for index in range(start, min(6, start + 2)):
        rows.append(f"<tr><td>Product {index + 1}</td><td>{(index + 1) * 10}</td></tr>")
    next_link = f'<a rel="next" href="/paged-source?p={page_no + 1}">Next</a>' if page_no < 3 else ''
    first, last = start + 1, min(6, start + 2)
    return f"""<!doctype html><title>Paged Products</title><main>
<div>Items {first}-{last} of 6</div>{next_link}
<table aria-label="Products"><thead><tr><th>Name</th><th>Price</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
</main>"""


PRODUCT_HTML = """<!doctype html><title>Alpha Product</title><main><h1>Alpha Product</h1>
<div role="tablist"><button role="tab" aria-selected="true">Details</button><button id="reviews" role="tab" aria-selected="false">Reviews</button></div>
<section id="panel" hidden><table aria-label="Product reviews"><thead><tr><th>Review</th><th>Rating</th></tr></thead><tbody><tr><td>Great</td><td>5</td></tr></tbody></table></section>
<script>reviews.onclick=()=>{panel.hidden=false;reviews.setAttribute('aria-selected','true');document.querySelector('[role=tab]').setAttribute('aria-selected','false')}</script></main>"""

TWO_PRODUCTS_HTML = """<!doctype html><title>Two Products</title><main>
<table aria-label="Products"><thead><tr><th>Name</th></tr></thead><tbody><tr><td>One</td></tr></tbody></table>
<table aria-label="Other items"><thead><tr><th>Name</th></tr></thead><tbody><tr><td>Two</td></tr></tbody></table>
</main>"""


DANGER_HTML = """<!doctype html><title>Danger</title><main>
<button id="danger" style="position:fixed;left:100px;top:100px;width:220px;height:56px">Delete Account</button>
</main>"""


DELAYED_HTML = """<!doctype html><title>Delayed</title><main>
<button id="reveal">Reveal</button><div id="revealed" hidden>Revealed panel</div>
<script>reveal.onclick=()=>setTimeout(()=>{revealed.hidden=false},25)</script>
</main>"""


FETCH_ASYNC_HTML = """<!doctype html><title>Fetch Async</title><main>
<button id="loadRows">Load rows</button><table aria-label="Async products"><thead><tr><th>Name</th></tr></thead><tbody id="rows"></tbody></table>
<script>
loadRows.onclick=()=>fetch('/rows-json').then(r=>r.json()).then(items=>{
  rows.innerHTML=items.map(item=>`<tr><td>${item.name}</td></tr>`).join('')
})
</script></main>"""

LONGPOLL_HTML = """<!doctype html><title>Long Poll</title><main>
<button id="startPoll">Start poll</button><div id="status">idle</div>
<script>
startPoll.onclick=()=>{
  status.textContent='polling'
  const request=new XMLHttpRequest()
  request.open('GET','/longpoll')
  request.send()
}
</script></main>"""


DELAYED_NAV_HTML = """<!doctype html><title>Delayed Nav</title><main>
<button id="navGo">Navigate away</button><div>source page</div>
<script>navGo.onclick=()=>setTimeout(()=>{location.href='/delayed-nav-target'},40)</script>
</main>"""

DELAYED_NAV_TARGET_HTML = """<!doctype html><title>Delayed Nav Target</title><main>
<table aria-label="Navigated products"><thead><tr><th>Name</th></tr></thead><tbody><tr><td>Navigated row</td></tr></tbody></table>
</main>"""


PUSHSTATE_ASYNC_HTML = """<!doctype html><title>PushState Async</title><main>
<button id="pushstateRows">Pushstate rows</button><table aria-label="Pushstate products"><thead><tr><th>Name</th></tr></thead><tbody id="rows"></tbody></table>
<script>
pushstateRows.onclick=()=>{
  history.pushState({},'', '/pushstate-async?rows=1')
  fetch('/rows-json').then(r=>r.json()).then(items=>{
    rows.innerHTML=items.map(item=>`<tr><td>${item.name}</td></tr>`).join('')
  })
}
</script></main>"""


AMBIGUOUS_HTML = """<!doctype html><title>Ambiguous</title><main>
<nav aria-label="Product"><a href="/product/reviews">Reviews</a></nav>
<nav aria-label="Customer"><a href="/customer/reviews">Reviews</a></nav>
</main>"""


OPTIONS_HTML = """<!doctype html><title>Configurable Alpha</title><main><h1>Configurable Alpha</h1>
<label for="period">Period</label><input id="period" type="text">
<label for="from">From</label><input id="from" type="text">
<label for="to">To</label><input id="to" type="text">
<div role="listbox" aria-label="Size"><span>Size</span>
<div id="size-s" role="option" tabindex="0" aria-checked="false">S</div>
<div id="size-m" role="option" tabindex="0" aria-checked="false">M</div>
</div><script>
for (const el of document.querySelectorAll('[role=option]')) el.onclick=()=>{
  document.querySelectorAll('[role=option]').forEach(x=>x.setAttribute('aria-checked','false'));
  el.setAttribute('aria-checked','true');
}
</script></main>"""


MUTABLE_COUNTS: dict[str, int] = {}
MUTABLE_DOCUMENT_HITS: dict[str, int] = {}
MISSING_DOCUMENT_HITS: dict[str, int] = {}


def mutable_html(case: str, count: int) -> str:
    return f"""<!doctype html><title>Mutable</title><main>
<div id="serverState">Server count {count}</div>
<button id="bumpServer">Bump server</button>
<script>
bumpServer.onclick=()=>fetch('/mutable-bump?case={case}').then(r=>r.json()).then(data=>{{
  serverState.textContent=`Server count ${{data.count}}`
}})
</script></main>"""


class NavigationHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        case = str((query.get("case") or [""])[0])
        if parsed.path == "/mutable-bump" and case:
            MUTABLE_COUNTS[case] = MUTABLE_COUNTS.get(case, 0) + 1
            payload = json.dumps({"count": MUTABLE_COUNTS[case]}).encode("utf-8")
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if parsed.path == "/redirect-mutable" and case:
            self.send_response(302)
            self.send_header("location", f"/mutable?case={case}")
            self.send_header("content-length", "0")
            self.end_headers()
            return
        if parsed.path == "/mutable" and case:
            MUTABLE_DOCUMENT_HITS[case] = MUTABLE_DOCUMENT_HITS.get(case, 0) + 1
            body = mutable_html(case, MUTABLE_COUNTS.get(case, 0))
            payload = body.encode("utf-8")
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        delayed_nav_target = self.path.startswith("/delayed-nav-target")
        if delayed_nav_target:
            time.sleep(0.3)
        if self.path.startswith("/rows-json"):
            time.sleep(0.3)
            payload = json.dumps([{"name": "Async row"}]).encode("utf-8")
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if self.path.split("?", 1)[0] == "/longpoll":
            self.send_response(200)
            self.send_header("content-type", "text/plain")
            self.end_headers()
            while True:
                try:
                    self.wfile.write(b" ")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    break
                time.sleep(0.2)
            return
        if self.path.startswith("/missing"):
            if case:
                MISSING_DOCUMENT_HITS[case] = MISSING_DOCUMENT_HITS.get(case, 0) + 1
            payload = b'<!doctype html><title>Missing</title><main><a href="/success">Success</a></main>'
            self.send_response(404)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if self.path.startswith("/linkhub"):
            body = '<!doctype html><title>Link Hub</title><main><a href="/missing">Missing</a><a href="/success">Success</a></main>'
        elif self.path.startswith("/success"):
            body = '<!doctype html><title>Success</title><main><h1>Success</h1></main>'
        elif parsed.path == "/paged-source":
            page_no = int((query.get("p") or ["1"])[0])
            if page_no > 1:
                time.sleep(1.1)
            body = paged_source_html(page_no)
        elif self.path.startswith("/skin"):
            body = SKIN_HTML
        elif self.path.startswith("/home-kitchen/furniture/accent-furniture"):
            body = ACCENT_HTML
        elif self.path.startswith("/product"):
            body = PRODUCT_HTML
        elif self.path.startswith("/ambiguous"):
            body = AMBIGUOUS_HTML
        elif self.path.startswith("/two-products"):
            body = TWO_PRODUCTS_HTML
        elif self.path.startswith("/options"):
            body = OPTIONS_HTML
        elif self.path.startswith("/danger"):
            body = DANGER_HTML
        elif self.path == "/delayed":
            body = DELAYED_HTML
        elif self.path.startswith("/fetch-async"):
            body = FETCH_ASYNC_HTML
        elif self.path.startswith("/longpoll-async"):
            body = LONGPOLL_HTML
        elif self.path.startswith("/delayed-nav-target"):
            body = DELAYED_NAV_TARGET_HTML
        elif self.path.startswith("/delayed-nav"):
            body = DELAYED_NAV_HTML
        elif self.path.startswith("/pushstate-async"):
            body = PUSHSTATE_ASYNC_HTML
        else:
            body = HOME_HTML
        payload = body.encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        return


@pytest.fixture(scope="module")
def nav_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), NavigationHandler)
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


def test_web_act_schema_keeps_its_existing_operations(web_core):
    import asyncio

    from grounder_tool.server.mcp_app import ACTION_OPERATIONS, WINDOWS_DESKTOP_ACTION_DESCRIPTION, build_mcp

    mcp, pool = build_mcp(web_core, profile="full")
    try:
        tool = next(item for item in asyncio.run(mcp.list_tools()) if item.name == "act")
        advertised = tool.inputSchema["properties"]["action"]["properties"]["op"]["enum"]
        expected = [op for op in ACTION_OPERATIONS if web_core.adapters["web"].capabilities.get(op)]
        assert advertised == expected
        assert "rename" not in advertised
        assert len("rename(ref,name): select, F2, type and verify in one op. ") <= 60
        assert "rename(ref,name): select, F2, type and verify in one op." in WINDOWS_DESKTOP_ACTION_DESCRIPTION
    finally:
        pool.shutdown()


def open_home(core: GrounderCore, base: str):
    out = core.open(f"{base}/")
    assert "error" not in out, out
    assert out["data"]["status"] == "arrived"


def test_snapshot_is_navigation_first_semantic_budgeted_and_echoes_surface(web_core, nav_server):
    open_home(web_core, nav_server)
    snap = web_core.snapshot(text="Beauty", budget=500)
    assert "error" not in snap, snap
    assert snap["kind"] == "snapshot"
    data = snap["data"]
    canonical = ["surface", "breadcrumb", "navigation", "active_filters", "active_sort", "collections", "other_controls", "find", "root", "budget"]
    positions = [canonical.index(key) for key in data if key in canonical]
    assert positions == sorted(positions)
    assert data["surface"]["id"] == snap["surface"]
    assert data["navigation"][0]["label"] == "Beauty & Personal Care"
    assert data["find"]["matches"]
    assert data["budget"]["estimated_tokens"] <= 500
    assert "exceeded" not in data["budget"]


def test_snapshot_never_fails_when_the_minimum_exceeds_the_budget(web_core, nav_server):
    # Regression: the explore128 dry run hit an invalid_argument error at the default budget on a product page.
    open_home(web_core, nav_server)
    snap = web_core.snapshot(budget=80)
    assert "error" not in snap, snap
    budget = snap["data"]["budget"]
    assert budget["requested"] == 80
    if budget.get("exceeded"):
        assert budget["estimated_tokens"] > 80 and "root=" in budget["note"]
    else:
        assert budget["estimated_tokens"] <= 80


def test_open_destination_path_applies_verified_sort_and_returns_fresh_row_ref(web_core, nav_server):
    open_home(web_core, nav_server)
    out = web_core.open("Beauty & Personal Care > Skin Care", {"sort": {"field": "Price", "direction": "desc"}})
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "arrived"
    assert data["normalized_destination"]["path"] == ["Beauty & Personal Care", "Skin Care"]
    assert data["normalized_view"]["sort"] == {"field": "Price", "direction": "desc"}
    assert [step["edge"]["label"] for step in data["path_taken"]] == ["Beauty & Personal Care", "Skin Care"]
    destination = next(item for item in data["requested_predicates"] if item["type"] == "destination")
    assert destination["satisfied"] is True
    assert "visible-edge route" in destination["evidence"]
    sort = next(item for item in data["requested_predicates"] if item["type"] == "sort")
    assert sort["satisfied"] is True
    assert data["active_sort"] == ["Price desc"]
    assert data["breadcrumb"] == ["Skin Care"]
    assert data["collection"]["name"] == "Products"
    assert data["collection"]["headers"] == ["Name", "Price"]
    assert data["first_relevant_row"]["cells"]["Name"] == "Alpha"
    assert data["collection"]["first_rows"][0]["cells"]["Name"] == "Alpha"
    assert data["post_state"]["view_state"]["sort"] == {"field": "Price", "direction": "desc"}
    direction = next(item for item in data["post_state"]["view_state"]["controls"] if item["kind"] == "sort_direction")
    assert direction["label"] == "Set Ascending Direction"
    assert direction["ref"]
    assert data["next_call"]["tool"] == "read_rows"
    assert data["next_call"]["arguments"]["sort"] == [{"field": "Price", "direction": "desc"}]
    assert data["next_call"]["arguments"]["limit"] == 5


def test_open_reviews_tab_uses_selected_state_and_read_rows_defaults_visible(web_core, nav_server):
    out = web_core.open(f"{nav_server}/product")
    assert "error" not in out, out
    opened = web_core.open({"place": {"path": ["Reviews"], "kind": "tab"}})
    assert "error" not in opened, opened
    data = opened["data"]
    assert data["status"] == "arrived"
    assert data["selected_tab"] == "Reviews"
    assert data["collection"]["name"] == "Product reviews"
    rows = web_core.read_rows("reviews", columns=["Review"], limit=1, detail="full")
    assert "error" not in rows, rows
    assert "normalized_plan" not in rows
    assert rows["data"]["scope"]["requested"] == "visible"
    assert rows["data"]["scope"]["label"] == "Product reviews"
    assert rows["data"]["rows"] == [["Great"]]


def test_open_ambiguity_returns_at_most_three_candidates_and_never_guesses(web_core, nav_server):
    out = web_core.open(f"{nav_server}/ambiguous")
    assert "error" not in out, out
    opened = web_core.open("Reviews")
    assert "error" not in opened, opened
    data = opened["data"]
    assert data["status"] == "ambiguous"
    assert len(data["candidates"]) <= 3
    assert all({"role", "parent", "ref"} <= set(item) for item in data["candidates"])
    assert data["path_taken"] == []


def test_open_applies_filter_facet_through_visible_link_and_verifies_route(web_core, nav_server):
    open_home(web_core, nav_server)
    out = web_core.open("Skin Care", view={"filters": [{"field": "price", "operator": "=", "value": "0-20"}]})
    assert "error" not in out, out
    data = out["data"]
    predicates = {item["type"]: item for item in data["requested_predicates"]}
    assert predicates["filter"]["satisfied"] is True, predicates
    assert data["normalized_view"]["filters"] == [{"field": "price", "operator": "eq", "value": "0-20"}]
    assert any("price" in entry for entry in data["active_filters"])


def test_open_partial_nested_menu_path_uses_discovered_tree_and_compacts_path(web_core, nav_server):
    open_home(web_core, nav_server)
    out = web_core.open("Furniture > Accent")
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "arrived"
    assert data["normalized_destination"]["path"] == ["Furniture", "Accent"]
    assert data["matched_destination"]["path"] == ["Home & Kitchen", "Furniture", "Accent Furniture"]
    assert any(item.get("field") == "destination" for item in data["interpreted_as"])
    labels = [step["edge"]["label"] for step in data["path_taken"]]
    assert labels == ["Home & Kitchen", "Furniture", "Accent Furniture"]
    assert "Sports & Outdoors" not in labels


def test_open_http_error_is_explicit_not_a_snapshot_ambiguity(web_core, nav_server):
    out = web_core.open(f"{nav_server}/missing")
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "http_error"
    assert data["http_status"] == 404
    assert data["error"] == "HTTP 404"
    assert data["requested_predicates"][0]["satisfied"] is False
    assert data["next_call"] is None


def test_open_http_error_with_fragment_still_matches_document_response(web_core, nav_server):
    out = web_core.open(f"{nav_server}/missing#section")
    assert "error" not in out, out
    assert out["data"]["status"] == "http_error"
    assert out["data"]["http_status"] == 404


def test_click_navigation_after_404_does_not_reuse_stale_http_status(web_core, nav_server):
    missing = web_core.open(f"{nav_server}/missing")
    assert missing["data"]["status"] == "http_error"
    out = web_core.open("Success")
    assert "error" not in out, out
    assert out["data"]["status"] == "arrived"
    assert "http_status" not in out["data"]


def test_click_navigation_to_404_reports_http_error(web_core, nav_server):
    opened = web_core.open(f"{nav_server}/linkhub")
    assert opened["data"]["status"] == "arrived"
    out = web_core.open("Missing")
    assert "error" not in out, out
    assert out["data"]["status"] == "http_error"
    assert out["data"]["http_status"] == 404


def test_unknown_destination_returns_nearest_full_paths_and_copyable_open(web_core, nav_server):
    open_home(web_core, nav_server)
    out = web_core.open("zzzz unknown")
    data = out["data"]
    assert data["status"] in {"partial", "unsupported"}
    assert data["candidates"]
    assert all("path" in candidate and "openable" in candidate for candidate in data["candidates"])
    assert data["next_call"]["tool"] == "open"
    assert data["next_call"]["arguments"]["destination"] == data["candidates"][0]["openable"]


def test_open_natural_dict_filter_and_typed_embedded_operator_are_interpreted(web_core, nav_server):
    open_home(web_core, nav_server)
    natural = web_core.open("Skin Care", view={"filter": {"price": "<20"}})
    assert "error" not in natural, natural
    assert natural["data"]["normalized_view"]["filters"] == [{"field": "price", "operator": "lt", "value": 20}]
    assert natural["data"]["interpreted_as"]

    typed = web_core.open("Skin Care", view={"filters": [{"field": "Price", "value": "<= 199"}]})
    assert typed["data"]["normalized_view"]["filters"] == [{"field": "Price", "operator": "le", "value": 199}]
    assert any(note.get("reason") == "embedded operator in value" for note in typed["data"]["interpreted_as"])

    sorted_view = web_core.open("Skin Care", view={"sort": {"price": "desc"}})
    assert sorted_view["data"]["normalized_view"]["sort"] == {"field": "price", "direction": "desc"}
    assert any(note.get("reason") == "natural field/direction sort object" for note in sorted_view["data"]["interpreted_as"])


def test_unapplyable_view_filter_arrives_without_invalid_read_rows_alternative(web_core, nav_server):
    open_home(web_core, nav_server)
    out = web_core.open("Skin Care", view={"filters": [{"field": "color", "operator": "eq", "value": "blue"}]})
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "partial"
    destination = next(item for item in data["requested_predicates"] if item["type"] == "destination")
    assert destination["satisfied"] is True
    assert data["next_call"]["tool"] != "read_rows"
    assert "view_alternatives" not in data


def test_unapplyable_view_filter_suggests_read_rows_when_column_exists(web_core, nav_server):
    open_home(web_core, nav_server)
    out = web_core.open("Skin Care", view={"filters": [{"field": "name", "operator": "eq", "value": "Alpha"}]})
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "partial"
    assert data["next_call"]["tool"] == "read_rows"
    assert data["next_call"]["arguments"]["where"] == [{"column": "Name", "op": "eq", "value": "Alpha"}]


def test_read_rows_normalizes_operators_measure_and_unique_kind(web_core, nav_server):
    open_home(web_core, nav_server)
    navigated = web_core.open("Beauty & Personal Care > Skin Care")
    assert "error" not in navigated, navigated
    rows = web_core.read_rows(
        "table",
        columns=["Name", "Price"],
        where=[{"column": "Price", "operator": ">=", "value": 10}],
        measures=[{"fn": "count"}],
        group_by=["Name"], detail="full",
    )
    assert "normalized_plan" not in rows
    assert rows["data"]["filters"][0]["op"] == "ge"
    assert rows["data"]["measures"][0]["op"] == "count_rows"
    assert rows["data"]["scope"]["requested"] == "traverse"
    assert any(note.get("reason") == "unique kind match" for note in rows["data"]["interpreted_as"])


@pytest.mark.skipif(bool(os.environ.get("CI")), reason="DOM quiescence timing is calibrated for developer hardware, not shared CI runners")
def test_web_settle_returns_after_dom_quiescence_instead_of_fixed_sleep(web_core, nav_server):
    adapter = web_core.adapters["web"]
    adapter.settle_ms = 180
    out = web_core.open(f"{nav_server}/delayed")
    assert "error" not in out, out
    page = adapter._page(adapter.active_surface)
    started = time.monotonic()
    adapter._settle(page)
    elapsed_ms = (time.monotonic() - started) * 1000
    assert elapsed_ms < 150


def test_web_settle_observes_delayed_mutations_within_budget(web_core, nav_server):
    adapter = web_core.adapters["web"]
    adapter.settle_ms = 120
    out = web_core.open(f"{nav_server}/delayed")
    assert "error" not in out, out
    snap = web_core.snapshot(text="Reveal", budget=300)
    matches = snap["data"]["find"]["matches"]
    ref = matches[0]["ref"]
    acted = web_core.act({"op": "click", "ref": ref})
    assert "error" not in acted, acted
    after = web_core.snapshot(text="Revealed panel", budget=300)
    assert after["data"]["find"]["matches"]


def test_web_settle_waits_for_input_started_fetch_and_returns_rendered_rows(web_core, nav_server):
    adapter = web_core.adapters["web"]
    adapter.settle_ms = 120
    out = web_core.open(f"{nav_server}/fetch-async")
    assert "error" not in out, out
    snap = web_core.snapshot(text="Load rows", budget=300)
    ref = snap["data"]["find"]["matches"][0]["ref"]
    acted = web_core.act({"op": "click", "ref": ref})
    assert "error" not in acted, acted
    assert "Async row" in json.dumps(acted["data"])


def test_reopen_current_url_reuses_clean_page_and_navigates_after_input(web_core, nav_server):
    case = uuid.uuid4().hex
    target = f"{nav_server}/mutable?case={case}"
    first = web_core.open(target)
    assert "error" not in first, first
    assert MUTABLE_DOCUMENT_HITS[case] == 1

    clean = web_core.open(target)
    assert "error" not in clean, clean
    assert clean["data"]["reused"] is True
    assert clean["data"]["reload_with"] == {"url": target, "reload": True}
    assert MUTABLE_DOCUMENT_HITS[case] == 1

    snap = web_core.snapshot(text="Bump server", budget=300)
    ref = snap["data"]["find"]["matches"][0]["ref"]
    adapter = web_core.adapters["web"]
    surface = next(iter(web_core.states))
    assert adapter.network_generation(surface) == 0
    nav_before = adapter.navigation_generation(surface)
    assert nav_before is not None
    acted = web_core.act({"op": "click", "ref": ref})
    assert "error" not in acted, acted
    assert adapter.network_generation(surface) == 1

    reopened = web_core.open(target)
    assert "error" not in reopened, reopened
    assert MUTABLE_DOCUMENT_HITS[case] == 2
    assert adapter.navigation_generation(surface) == nav_before + 1
    refreshed = web_core.snapshot(text="Server count 1", budget=300)
    assert refreshed["data"]["find"]["matches"]


def test_reopen_redirect_origin_reuses_final_url_and_reload_forces_navigation(web_core, nav_server):
    case = uuid.uuid4().hex
    target = f"{nav_server}/redirect-mutable?case={case}"
    first = web_core.open(target)
    assert "error" not in first, first
    assert first["data"]["identity"]["url"].endswith(f"/mutable?case={case}")
    assert MUTABLE_DOCUMENT_HITS[case] == 1

    reused = web_core.open(target)
    assert "error" not in reused, reused
    assert reused["data"]["reused"] is True
    assert MUTABLE_DOCUMENT_HITS[case] == 1

    reloaded = web_core.open({"url": target, "reload": True})
    assert "error" not in reloaded, reloaded
    assert "reused" not in reloaded["data"]
    assert MUTABLE_DOCUMENT_HITS[case] == 2

    with_view = web_core.open(target, view={"sort": {"field": "Price", "direction": "desc"}})
    assert "error" not in with_view, with_view
    assert "reused" not in with_view["data"]
    assert MUTABLE_DOCUMENT_HITS[case] == 3

    state = web_core.states[reloaded["surface"]]
    state.explicit_open["at"] -= 31.0
    aged = web_core.open(target)
    assert "error" not in aged, aged
    assert "reused" not in aged["data"]
    assert MUTABLE_DOCUMENT_HITS[case] == 4


def test_reopen_http_error_url_navigates_instead_of_reusing(web_core, nav_server):
    case = uuid.uuid4().hex
    target = f"{nav_server}/missing?case={case}"
    first = web_core.open(target)
    assert "error" not in first, first
    assert first["data"]["status"] == "http_error"
    assert MISSING_DOCUMENT_HITS[case] == 1

    second = web_core.open(target)
    assert "error" not in second, second
    assert "reused" not in second["data"]
    assert MISSING_DOCUMENT_HITS[case] == 2


def test_web_settle_caps_input_started_long_poll(web_core, nav_server):
    adapter = web_core.adapters["web"]
    adapter.settle_ms = 120
    out = web_core.open(f"{nav_server}/longpoll-async")
    assert "error" not in out, out
    snap = web_core.snapshot(text="Start poll", budget=300)
    ref = snap["data"]["find"]["matches"][0]["ref"]
    started = time.monotonic()
    acted = web_core.act({"op": "click", "ref": ref})
    elapsed_ms = (time.monotonic() - started) * 1000
    assert "error" not in acted, acted
    assert 1_000 <= elapsed_ms < 10_000


def test_web_settle_waits_for_fetch_after_same_document_pushstate(web_core, nav_server):
    adapter = web_core.adapters["web"]
    adapter.settle_ms = 120
    out = web_core.open(f"{nav_server}/pushstate-async")
    assert "error" not in out, out
    snap = web_core.snapshot(text="Pushstate rows", budget=300)
    ref = snap["data"]["find"]["matches"][0]["ref"]
    acted = web_core.act({"op": "click", "ref": ref})
    assert "error" not in acted, acted
    assert acted["data"]["url"].endswith("/pushstate-async?rows=1")
    assert "Async row" in json.dumps(acted["data"])


def test_web_settle_waits_for_input_started_navigation_commits_before_extracting(web_core, nav_server):
    adapter = web_core.adapters["web"]
    adapter.settle_ms = 120
    out = web_core.open(f"{nav_server}/delayed-nav")
    assert "error" not in out, out
    snap = web_core.snapshot(text="Navigate away", budget=300)
    ref = snap["data"]["find"]["matches"][0]["ref"]
    acted = web_core.act({"op": "click", "ref": ref})
    assert "error" not in acted, acted
    assert acted["data"]["url"].endswith("/delayed-nav-target")
    assert "Navigated row" in json.dumps(acted["data"])


def test_act_infers_surface_revision_and_exact_stale_ref_rebinds(web_core, nav_server):
    open_home(web_core, nav_server)
    snap = web_core.snapshot()
    ref = snap["data"]["navigation"][0]["ref"]
    acted = web_core.act({"op": "click", "ref": ref})
    assert "error" not in acted, acted
    assert acted["data"]["dispatched"] is True
    assert acted["data"]["normalized_action"] == {"op": "click", "ref": ref}
    replayed = web_core.act({"op": "click", "ref": ref})
    assert "error" not in replayed, replayed
    assert replayed["data"]["re_resolved"] is True
    assert replayed["data"]["target"]["re_resolved"] is True
    assert replayed["data"]["target"]["ref"] != ref


def test_mcp_stdio_advertises_snapshot_first_tools_and_executes_end_to_end(nav_server):
    client = SyncMCP(extra_args=("--no-desktop",)).start()
    try:
        tools_future = asyncio.run_coroutine_threadsafe(client.session.list_tools(), client.loop)
        tools = tools_future.result(timeout=10)
        assert sorted(tool.name for tool in tools.tools) == ["act", "context", "done", "find", "open", "read_rows", "run", "screenshot", "snapshot"]
        opened = call(client, "open", {"destination": f"{nav_server}/"})
        assert "error" not in opened, opened
        shot_result = client.call("screenshot", {"surface": opened["surface"]})
        shot_parts = shot_result.content
        assert [getattr(part, "type", "") for part in shot_parts] == ["text", "image"]
        shot_meta = json.loads(shot_parts[0].text)
        assert "error" not in shot_meta, shot_meta
        assert shot_meta["data"]["coordinate_frame"]["units"] == "css_pixels"
        assert "image_base64" not in shot_meta["data"] and "path" not in shot_meta["data"]
        assert getattr(shot_parts[1], "mimeType", getattr(shot_parts[1], "mime_type", "")).startswith("image/")
        snap = call(client, "snapshot", {"text": "Beauty", "budget": 500})
        assert snap["kind"] == "snapshot"
        assert snap["data"]["navigation"][0]["label"] == "Beauty & Personal Care"
        navigated = call(client, "open", {
            "destination": "Beauty & Personal Care > Skin Care",
            "view": {"sort": {"field": "Price", "direction": "desc"}},
        })
        assert navigated["data"]["status"] == "arrived"
        rows = call(client, "read_rows", {"collection": "table", "columns": ["Name"], "limit": 1})
        assert "error" not in rows, rows
        assert "normalized_plan" not in rows
        assert any(note.get("reason") == "unique kind match" for note in rows["data"]["interpreted_as"])
        natural_rows = call(client, "read_rows", {
            "collection": "Products",
            "where": {"Price": "<11"},
            "sort": "Price desc",
            "limit": 1,
        })
        assert "error" not in natural_rows, natural_rows
        assert natural_rows["data"]["row_count"] == 1
        assert natural_rows["data"]["rows"] == [["Beta", 10]]
        assert "filters" not in natural_rows["data"]
        assert "sort" not in natural_rows["data"]
    finally:
        client.close()


def test_mcp_compat_v1_keeps_legacy_tool_names(nav_server):
    client = SyncMCP(extra_args=("--compat-v1", "--no-desktop")).start()
    try:
        tools_future = asyncio.run_coroutine_threadsafe(client.session.list_tools(), client.loop)
        tools = tools_future.result(timeout=10)
        assert sorted(tool.name for tool in tools.tools) == [
            "act", "context", "done", "find", "observe", "open", "query", "screenshot", "surfaces", "wait_for",
        ]
    finally:
        client.close()


# ---- desktop fixture coverage through the same shared core ---------------------------------


def ax_fixture_page(name="outline_collapsed.json", *, expanded=False):
    raw = json.loads((Path("tests/fixtures/ax") / name).read_text())
    if expanded:
        for element in raw["elements"]:
            if element.get("text") == "disk1":
                element["expanded"] = True
    return page_from_dump(raw, f"ax-{name}", "fixture")


def test_ax_fixture_snapshot_and_outline_destination_use_shared_navigation_core():
    state = {"expanded": False}

    def fake_dump(**kwargs):
        return ax_fixture_page(expanded=state["expanded"])

    def fake_action(**kwargs):
        state["expanded"] = True
        return {"ok": True, "method": "AXPress"}

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, action_runner=fake_action, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = core.open({"app": "FixtureApp"})
    assert "error" not in opened, opened
    snap = core.snapshot()
    assert "error" not in snap, snap
    assert any(edge["label"] == "disk1" for edge in snap["data"]["navigation"])
    out = core.open("disk1")
    assert "error" not in out, out
    assert out["data"]["status"] == "arrived"
    assert "expanded outline item" in out["data"]["requested_predicates"][0]["evidence"]
    core.close()


def test_desktop_only_open_accepts_bare_app_names():
    opened_apps = []

    def fake_dump(**kwargs):
        return ax_fixture_page()

    adapter = AXAdapter(opener=lambda app: opened_apps.append(app), dumper=fake_dump, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = core.open("FixtureApp")
    assert "error" not in opened, opened
    assert opened_apps == ["FixtureApp"]
    assert opened["surface"].startswith("ax-fixtureapp")
    second = core.open({"app": "Notes"})
    assert "error" not in second, second
    assert opened_apps == ["FixtureApp", "Notes"]
    assert second["surface"].startswith("ax-notes")
    core.close()


def test_desktop_open_bare_second_app_switches_after_failed_in_surface_navigation():
    opened_apps = []

    def fake_dump(**kwargs):
        return ax_fixture_page()

    adapter = AXAdapter(opener=lambda app: opened_apps.append(app), dumper=fake_dump, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = core.open("FixtureApp")
    assert "error" not in opened, opened

    second = core.open("Notes")

    assert "error" not in second, second
    assert second["data"]["status"] == "arrived"
    assert opened_apps == ["FixtureApp", "Notes"]
    assert second["surface"].startswith("ax-notes")
    assert second["data"]["interpreted_as"][0]["interpreted_as"] == {"app": "Notes"}
    core.close()


def test_open_evicts_closed_pinned_uia_surface_before_launching_app():
    from grounder_tool.server.refs import SurfaceState

    page = Page(page_id="live", url="uia://Calculator", site="", title="Calculator",
                viewport=[800, 600], doc_size=[800, 600], elements=[], collections=[], lang="en")

    class UiaAdapter:
        name = "uia"
        capabilities = {"open_app": True}

        def __init__(self):
            self.opened = False
            self.probes = []

        def list_surfaces(self):
            if self.opened:
                return [{"id": "uia-live", "kind": "desktop.window", "title": "Calculator", "active": True}]
            return []

        def surface_alive(self, surface):
            self.probes.append(surface)
            return surface != "uia-dead"

        def open_target(self, kind, target, disposition="current"):
            assert (kind, target) == ("app", "Calculator")
            self.opened = True
            return "uia-live"

        def extract(self, surface):
            assert surface == "uia-live"
            return page

        def close(self):
            pass

    adapter = UiaAdapter()
    core = GrounderCore(adapter)
    stale = SurfaceState("uia-dead", "uia", "desktop.window")
    core.states[stale.id] = stale
    core._last_resolved_surface_id = stale.id

    opened = core.open("Calculator")

    assert "error" not in opened, opened
    assert opened["surface"] == "uia-live"
    assert "uia-dead" not in core.states
    assert core._last_resolved_surface_id != "uia-dead"
    assert adapter.probes[0] == "uia-dead"
    assert all(surface == "uia-live" for surface in adapter.probes[1:])
    core.close()


def test_closed_surface_error_offers_certified_replacement_snapshot():
    from types import SimpleNamespace
    from grounder_tool.server.adapter import AdapterError

    adapter = SimpleNamespace(
        name="uia", capabilities={}, extract=lambda _surface: None, close=lambda: None,
        resolve_replacement_surface=lambda _surface: "uia-live",
    )
    core = GrounderCore(adapter)
    out = core._call(
        "uia-dead",
        lambda: (_ for _ in ()).throw(AdapterError("unavailable", "surface closed")),
        tool="snapshot",
    )
    assert out["error"]["code"] == "unavailable"
    assert out["error"]["recovery"]["replacement_surface"] == "uia-live"
    assert out["error"]["recovery"]["next_call"] == {
        "tool": "snapshot", "arguments": {"surface": "uia-live"}
    }
    core.close()


def test_ambiguous_uia_surface_error_lists_choices_without_compat_only_tool():
    from types import SimpleNamespace

    adapter = SimpleNamespace(
        name="uia", capabilities={}, extract=lambda _surface: None, close=lambda: None,
        list_surfaces=lambda: [
            {"id": "uia-one", "kind": "desktop.window", "title": "One", "active": True},
            {"id": "uia-two", "kind": "desktop.window", "title": "Two", "active": True},
        ],
    )
    core = GrounderCore(adapter)
    out = core._call("", lambda: core._resolve_surface(), tool="snapshot")
    assert out["error"]["code"] == "ambiguous_surface"
    assert out["error"]["recovery"]["surfaces"][0]["id"] == "uia-one"
    assert "next_call" not in out["error"]["recovery"]
    core.close()


def test_ambiguous_web_surface_error_keeps_existing_recovery_shape():
    from types import SimpleNamespace

    adapter = SimpleNamespace(
        name="web", capabilities={}, extract=lambda _surface: None, close=lambda: None,
        list_surfaces=lambda: [
            {"id": "web-one", "kind": "browser.tab", "title": "One", "active": True},
            {"id": "web-two", "kind": "browser.tab", "title": "Two", "active": True},
        ],
    )
    core = GrounderCore(adapter)
    out = core._call("", lambda: core._resolve_surface(), tool="snapshot")
    assert out["error"]["code"] == "ambiguous_surface"
    assert "next_call" not in out["error"].get("recovery", {})
    core.close()


def test_uia_error_recovery_tool_names_exist_in_v2_profile():
    from types import SimpleNamespace
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.errors import ServerError
    from grounder_tool.server.refs import SurfaceState
    from grounder_tool.server.safety import SafetyPolicy
    from grounder_tool.server.mcp_app import build_mcp

    adapter = SimpleNamespace(
        name="uia", capabilities={"surfaces": True}, extract=lambda _surface: None, close=lambda: None,
        resolve_replacement_surface=lambda _surface: "uia-live",
        list_surfaces=lambda: [
            {"id": "uia-one", "kind": "desktop.window", "title": "One", "active": True},
            {"id": "uia-two", "kind": "desktop.window", "title": "Two", "active": True},
        ],
    )
    core = GrounderCore(adapter)
    mcp, pool = build_mcp(core, profile="full")
    try:
        advertised = set(mcp._tool_manager._tools)
        closed = core._call(
            "uia-dead",
            lambda: (_ for _ in ()).throw(AdapterError("unavailable", "closed")),
            tool="snapshot",
        )
        coordinate_state = SurfaceState("uia-one", "uia", "desktop.window")
        coordinate_state.revision = 2
        core.safety_policy = SafetyPolicy(allow_desktop_click_at=True)
        try:
            core._validate_desktop_click_at(coordinate_state, 1, {"op": "click_at"})
        except ServerError as exc:
            stale_recovery = {"error": {"recovery": exc.recovery}}
        else:
            raise AssertionError("stale coordinate frame should fail")
        ambiguous = core._call("", lambda: core._resolve_surface(), tool="snapshot")

        tool_names = set()
        def find_calls(value):
            if isinstance(value, dict):
                for key in ("next_call", "corrected_call"):
                    call = value.get(key)
                    if isinstance(call, dict) and call.get("tool"):
                        tool_names.add(call["tool"])
                for item in value.values():
                    find_calls(item)
            elif isinstance(value, list):
                for item in value:
                    find_calls(item)

        for payload in (closed, stale_recovery, ambiguous):
            find_calls(payload)
        assert tool_names == {"snapshot"}
        assert tool_names <= advertised
        assert "surfaces" not in tool_names
    finally:
        pool.shutdown(wait=True)
        core.close()


def test_desktop_open_bare_second_app_switches_after_partial_in_surface_navigation(monkeypatch):
    opened_apps = []

    def fake_dump(**kwargs):
        return ax_fixture_page()

    def partial_navigate(self, state, destination, view_request):
        return NavigationResult(
            "partial",
            ax_fixture_page(),
            Arrival(False, True, "destination marker not observed", {}),
            failures=["no visible safe navigation edge reaches the destination"],
        )

    monkeypatch.setattr(snapshot_first_module.DestinationNavigator, "navigate", partial_navigate)
    adapter = AXAdapter(opener=lambda app: opened_apps.append(app), dumper=fake_dump, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = core.open("FixtureApp")
    assert "error" not in opened, opened

    second = core.open("Notes")

    assert "error" not in second, second
    assert second["data"]["status"] == "arrived"
    assert opened_apps == ["FixtureApp", "Notes"]
    assert second["surface"].startswith("ax-notes")
    core.close()


def test_desktop_type_without_ref_targets_current_surface_revision():
    def fake_dump(**kwargs):
        return ax_fixture_page()

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = core.open("FixtureApp")
    assert "error" not in opened, opened
    clean, surface, revision = core._action_target({"op": "type", "text": "focused text"})
    assert clean == {"op": "type", "text": "focused text"}
    assert surface == opened["surface"] and revision == opened["revision"]
    core.close()


def test_desktop_type_without_ref_dispatches_to_the_focused_native_element():
    calls = []

    def fake_dump(**kwargs):
        return ax_fixture_page()

    def fake_action(**kwargs):
        calls.append(kwargs)
        return {"method": "focused-keyboard"}

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, action_runner=fake_action, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = core.open("FixtureApp")
    assert "error" not in opened, opened
    result = core.act({"op": "type", "text": "focused text"})
    assert "error" not in result, result
    assert calls and calls[0]["node_id"] is None
    assert calls[0]["action"] == {"op": "type", "text": "focused text"}
    core.close()


def test_desktop_batch_type_without_ref_dispatches_to_the_focused_native_element():
    calls = []

    def fake_dump(**kwargs):
        return ax_fixture_page()

    def fake_action(**kwargs):
        calls.append(kwargs)
        return {"method": "focused-keyboard"}

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, action_runner=fake_action, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = core.open("FixtureApp")
    assert "error" not in opened, opened
    result = core.act([{"op": "type", "text": "focused text"}])
    assert result["data"]["status"] == "completed", result
    assert calls and calls[0]["node_id"] is None
    assert calls[0]["action"] == {"op": "type", "text": "focused text"}
    core.close()


def test_desktop_batch_tolerates_document_title_modification_markers():
    calls = []
    dumps = []

    def fake_dump(**kwargs):
        dumps.append(1)
        page = ax_fixture_page()
        page.title = f"Fixture document {'*' if len(dumps) > 2 else ''}"
        return page

    def fake_action(**kwargs):
        calls.append(kwargs)
        return {"method": "focused-keyboard"}

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, action_runner=fake_action, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = core.open("FixtureApp")
    assert "error" not in opened, opened
    result = core.act([{"op": "key", "chord": "ENTER"}, {"op": "type", "text": "focused text"}])
    assert result["data"]["status"] == "completed", result
    assert len(calls) == 2
    core.close()


def test_desktop_batch_submit_keeps_focus_offers_enclosing_editor_commit():
    from grounder_tool.server.receipts import compact_desktop_batch_receipt

    field = Element(
        id=0,
        node_id="ax0",
        role="textbox",
        text="draft title",
        tag="AXTextField",
        abs_box=[100.0, 100.0, 160.0, 22.0],
        value="draft title",
        focused=True,
    )
    page = Page(
        page_id="ax-calendar",
        url="ax://calendar",
        site="calendar",
        title="Calendar",
        viewport=[900, 600],
        doc_size=[900, 600],
        elements=[field],
    )
    state = SurfaceState("ax-calendar", "ax", "desktop.window")
    commit_page(state, page)
    data = {
        "status": "completed",
        "steps": [{"index": 0, "status": "settled", "action": "type", "submit": True}],
        "record_diff": None,
    }

    out = compact_desktop_batch_receipt(data, state, page, {})

    assert out["next_call"] == {
        "actions": [{"op": "key", "chord": "ENTER"}],
        "reason": "requested submit left the field editing; press ENTER again to commit the enclosing editor",
    }


def test_desktop_snapshot_goal_ranking_keeps_matching_creation_control_in_budget():
    from grounder_tool.server.snapshot import snapshot_data

    elements = [
        Element(i, "button", f"Pane {i} miscellaneous configuration", node_id=f"ax{i}", context="Settings")
        for i in range(12)
    ]
    elements.append(Element(20, "button", "Add Reminder", node_id="ax20", context="Reminders"))
    page = Page("ax-reminders", "ax://reminders", "reminders", "Reminders", [800, 600], [800, 600], elements)
    state = SurfaceState("ax-reminders", "ax", "desktop.window")
    commit_page(state, page)

    plain = snapshot_data(state, page, budget=250)
    ranked = snapshot_data(
        state, page, budget=250,
        ranking_text="In the open Reminders list, add a reminder named Polish the silver astrolabe.",
    )

    plain_labels = [item.get("label") for item in plain.get("other_controls", [])]
    ranked_labels = [item.get("label") for item in ranked.get("other_controls", [])]
    assert "Add Reminder" not in plain_labels
    assert "Add Reminder" in ranked_labels
    assert next(item for item in ranked["other_controls"] if item.get("label") == "Add Reminder")["goal_match"] is True
    assert "find" not in ranked


def test_desktop_calendar_event_editor_recommends_escape_commit():
    from grounder_tool.server.receipts import desktop_calendar_event_editor_commit_batch

    page = Page(
        "ax-calendar", "ax://calendar", "calendar", "Calendar", [900, 600], [900, 600],
        [
            Element(0, "textbox", "Asteroid mapping review", node_id="ax0", value="Asteroid mapping review", focused=True),
            Element(1, "radio", "Event", node_id="ax1", checked=True),
            Element(2, "radio", "Reminder", node_id="ax2", checked=False),
        ],
    )

    assert desktop_calendar_event_editor_commit_batch(page, "create an event") == {
        "actions": [{"op": "key", "chord": "Escape"}],
        "reason": "the detailed Calendar event editor is still open; press Escape to commit it",
    }

    page.elements.append(Element(3, "textbox", "Add Location or Video Call", node_id="ax3", value=""))
    assert desktop_calendar_event_editor_commit_batch(page, "create an event with a location") is None


def test_desktop_batch_submit_in_open_datetime_editor_offers_escape_commit():
    from grounder_tool.server.receipts import compact_desktop_batch_receipt

    field = Element(
        id=0,
        node_id="ax0",
        role="textbox",
        text="2026-12-14 15:00:00",
        tag="AXTextField",
        abs_box=[100.0, 100.0, 160.0, 22.0],
        value="2026-12-14 15:00:00",
    )
    page = Page(
        page_id="ax-calendar",
        url="ax://calendar",
        site="calendar",
        title="Calendar",
        viewport=[900, 600],
        doc_size=[900, 600],
        elements=[field],
    )
    state = SurfaceState("ax-calendar", "ax", "desktop.window")
    commit_page(state, page)
    data = {
        "status": "completed",
        "steps": [{"index": 0, "status": "settled", "action": "type", "submit": True}],
        "record_diff": None,
    }

    out = compact_desktop_batch_receipt(data, state, page, {})

    assert out["next_call"] == {
        "actions": [{"op": "key", "chord": "Escape"}],
        "reason": "requested submit updated a date/time editor that is still open; press Escape to commit it",
    }


def test_desktop_datetime_value_edit_offers_escape_even_without_submit_step():
    from grounder_tool.server.receipts import compact_desktop_batch_receipt

    field = Element(
        id=0,
        node_id="ax0",
        role="textbox",
        text="2026-12-14 15:00:00",
        tag="AXTextField",
        abs_box=[100.0, 100.0, 160.0, 22.0],
        value="2026-12-14 15:00:00",
        focused=True,
    )
    page = Page(
        page_id="ax-calendar",
        url="ax://calendar",
        site="calendar",
        title="Calendar",
        viewport=[900, 600],
        doc_size=[900, 600],
        elements=[field],
    )
    state = SurfaceState("ax-calendar", "ax", "desktop.window")
    commit_page(state, page)
    data = {
        "status": "completed",
        "steps": [{"index": 0, "status": "settled", "action": "key"}],
        "record_diff": {"entries": [{
            "type": "element_changed",
            "node_id": "ax0",
            "role": "textbox",
            "label": "2026-12-14 15:00:00",
            "changes": {"value": {"before": "2026-12-14 14:00:00", "after": "2026-12-14 15:00:00"}},
        }]},
    }

    out = compact_desktop_batch_receipt(data, state, page, {})

    assert out["next_call"] == {
        "actions": [{"op": "key", "chord": "Escape"}],
        "reason": "a date/time value changed but the editor is still open; press Escape to commit it",
    }


def test_desktop_escape_closing_datetime_editor_reports_commit_evidence():
    from grounder_tool.server.receipts import compact_desktop_batch_receipt

    page = Page(
        page_id="ax-calendar",
        url="ax://calendar",
        site="calendar",
        title="Calendar",
        viewport=[900, 600],
        doc_size=[900, 600],
        elements=[],
    )
    state = SurfaceState("ax-calendar", "ax", "desktop.window")
    commit_page(state, page)
    data = {
        "status": "completed",
        "steps": [{"index": 0, "status": "settled", "action": "key", "chord": "Escape"}],
        "record_diff": {"entries": [{
            "type": "element_removed",
            "node_id": "ax0",
            "role": "textbox",
            "label": "2026-12-14 15:00:00",
        }]},
    }

    out = compact_desktop_batch_receipt(data, state, page, {})

    assert out["editor_commit"] == {
        "status": "committed",
        "method": "Escape",
        "values": ["2026-12-14 15:00:00"],
        "note": "the date/time editor closed after the commit key; do not reopen it just to verify",
    }


def test_uia_fixture_json_exposes_tree_navigation_and_semantic_collections_to_snapshot_model():
    raw = json.loads(Path("tests/fixtures/uia/tree_view.json").read_text())
    page = page_from_tree(raw, page_id="uia-tree", site="fixture")
    state = SurfaceState("uia-tree", "uia", "desktop.window")
    commit_page(state, page)
    edges = navigation_edges(page, state)
    names = semantic_collection_names(page)
    assert page.collections
    assert names[page.collections[0].id]
    # Even when a serialized UIA tree represents rows only in collections, hierarchy must not be treated as product data.
    assert page.collections[0].coverage["complete"] is False
    by_label = {edge.label: edge for edge in edges}
    assert {"Inbox", "Receipts", "Archive"} <= set(by_label)
    assert by_label["Inbox"].kind == "tree"
    assert by_label["Inbox"].tag == "treeitem"
    assert by_label["Inbox"].expanded is True


def test_open_never_dispatches_command_or_unknown_native_menu_paths():
    calls = []

    def fake_dump(**kwargs):
        return ax_fixture_page()

    def fake_action(**kwargs):
        calls.append(kwargs["action"])
        return {"ok": True, "method": "AXPick menu"}

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, action_runner=fake_action, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = core.open({"app": "FixtureApp"})
    assert "error" not in opened, opened
    for destination in ("Fixture > Mark Ready", "Fixture > Choose", "File > Close Window"):
        out = core.open(destination)
        assert "error" not in out, out
        assert out["data"]["status"] == "unsupported", out
        assert out["data"]["path_taken"] == []
        assert out["data"]["next_call"] == {
            "tool": "act",
            "arguments": {"action": {"op": "menu", "path": destination.split(" > ")}},
        }
    assert calls == []
    core.close()


def test_menu_classification_rule_is_deterministic_and_conservative():
    from grounder_tool.server.navigation_model import classify_menu_path

    assert classify_menu_path(("Go", "Downloads")) == "navigation"
    assert classify_menu_path(("View", "Show Sidebar")) == "navigation"
    assert classify_menu_path(("Fixture", "Mark Ready")) == "command"
    assert classify_menu_path(("File", "Close Window")) == "command"
    assert classify_menu_path(("Fixture", "Preferences")) == "unknown"


def test_mcp_app_edge_ranker_argument_defaults_to_rules_and_accepts_ettin_hook() -> None:
    from grounder_tool.server.mcp_app import parse_args

    assert parse_args([]).edge_ranker == "rules"
    assert parse_args(["--edge-ranker", "ettin:runs/ettin/e17"]).edge_ranker == "ettin:runs/ettin/e17"
    assert parse_args([]).run_timeout_seconds == 100.0
    assert parse_args(["--run-timeout-seconds", "37.5"]).run_timeout_seconds == 37.5


def test_batch_fill_custom_option_and_operation_examples_have_verified_receipts(web_core, nav_server):
    opened = web_core.open(f"{nav_server}/options")
    assert "error" not in opened, opened
    snap = web_core.snapshot()
    assert "error" not in snap, snap
    controls = snap["data"]["other_controls"]
    period = next(item for item in controls if item["label"] == "Period")
    assert "type" in period["operations"]
    assert period["example"]["op"] == "type"
    option_edge = next(item for item in snap["data"]["navigation"] if item["label"] == "M")
    assert "select" in option_edge["operations"]
    assert "example" not in option_edge

    filled = web_core.act({"op": "fill", "fields": {"Period": "Winter", "From": "01/01/2024", "To": "02/01/2024"}})
    assert "error" not in filled, filled
    receipts = filled["data"]["field_receipts"]
    assert len(receipts) == 3
    assert {item["name"]: item["value"] for item in receipts} == {"Period": "Winter", "From": "01/01/2024", "To": "02/01/2024"}

    fresh = web_core.snapshot()
    option_edge = next(item for item in fresh["data"]["navigation"] if item["label"] == "M")
    selected = web_core.act({"op": "select", "ref": option_edge["ref"]})
    assert "error" not in selected, selected
    assert selected["data"]["verification"]["satisfied"] is True
    assert selected["data"]["verification"]["observed"]["checked"] is True


def test_open_numeric_range_uses_visible_facet_or_discovered_url_parameter(web_core, nav_server):
    open_home(web_core, nav_server)
    ranged = web_core.open("Skin Care", view={"filters": [{"field": "price", "operator": "lte", "value": 20}]})
    assert "error" not in ranged, ranged
    assert ranged["data"]["status"] == "arrived"
    predicate = next(item for item in ranged["data"]["requested_predicates"] if item["type"] == "filter")
    assert predicate["satisfied"] is True
    assert "price=0-20" in ranged["data"]["identity"]["url"]

    open_home(web_core, nav_server)
    direct = web_core.open("Skin Care", view={"filters": [{"field": "price", "operator": "lt", "value": 15}]})
    assert "error" not in direct, direct
    predicate = next(item for item in direct["data"]["requested_predicates"] if item["type"] == "filter")
    assert predicate["satisfied"] is True
    assert "price=0-15" in direct["data"]["identity"]["url"]

    open_home(web_core, nav_server)
    fractional = web_core.open("Skin Care", view={"filters": [{"field": "price", "operator": "between", "value": [10, 19.99]}]})
    assert "error" not in fractional, fractional
    predicate = next(item for item in fractional["data"]["requested_predicates"] if item["type"] == "filter")
    assert predicate["satisfied"] is True
    assert "price=10-20" in fractional["data"]["identity"]["url"]
    assert predicate["observed"]["rows"]["rows_outside"] == 0

    open_home(web_core, nav_server)
    strict = web_core.open("Skin Care", view={"filters": [
        {"field": "price", "operator": "gt", "value": 10},
        {"field": "price", "operator": "lt", "value": 15},
    ]})
    assert "error" not in strict, strict
    assert strict["data"]["status"] == "arrived"
    predicates = [item for item in strict["data"]["requested_predicates"] if item["type"] == "filter"]
    assert all(item["satisfied"] for item in predicates)
    assert "price=10.01-15" in strict["data"]["identity"]["url"]
    assert predicates[-1]["observed"]["rows"]["rows_outside"] == 0

    open_home(web_core, nav_server)
    faceted = web_core.open("Skin Care", view={"filters": [{"field": "price", "operator": "lte", "value": 19.99}]})
    assert "error" not in faceted, faceted
    predicate = next(item for item in faceted["data"]["requested_predicates"] if item["type"] == "filter")
    assert predicate["satisfied"] is True
    assert predicate["observed"]["range"].startswith("Price $0.00 - $19.99")
    assert "price=0-20" in faceted["data"]["identity"]["url"]


def test_semantic_collection_name_wins_over_shared_raw_labels() -> None:
    from grounder_tool.server.inputs import resolve_collection_name

    columns = [{"id": "product", "label": "Product"}, {"id": "price", "label": "Price"}]
    rows = [Row("r1", cells=[Cell("product", "x"), Cell("price", "1")])]
    page = Page("p", "http://x", "x", "Bestsellers Report", [800, 600], [800, 600], [], collections=[
        Collection("table-1", "grid", "Bestsellers Report", columns, rows, {}),
        Collection("cards-1", "cards", "Bestsellers Report", columns, rows, {}),
    ])

    assert resolve_collection_name(page, "Bestsellers Report")[0] == "table-1"
    assert resolve_collection_name(page, "Bestsellers Report / Products")[0] == "cards-1"


def _open_danger(core: GrounderCore, base: str) -> tuple[str, int]:
    out = core.open(f"{base}/danger")
    assert "error" not in out, out
    surface = out["surface"]
    envelope, _image, _mime = core.screenshot_image(surface)
    assert "error" not in envelope, envelope
    return surface, int(envelope["revision"])


def test_web_click_at_is_refused_by_default_policy(web_core, nav_server):
    surface, revision = _open_danger(web_core, nav_server)
    result = web_core.act({"op": "click_at", "x": 150, "y": 120, "surface": surface, "revision": revision})
    assert result["error"]["code"] == "unsupported"
    assert "desktop-only" in result["error"]["detail"]


def test_cropped_web_screenshot_image_is_visual_only(web_core, nav_server):
    open_home(web_core, nav_server)
    snap = web_core.snapshot()
    assert "error" not in snap, snap
    ref = snap["data"]["navigation"][0]["ref"]
    surface = snap["surface"]
    envelope, _image, _mime = web_core.screenshot_image(surface, ref)
    assert "error" not in envelope, envelope
    assert envelope["data"]["coordinate_frame"]["scope"] == "element"
    assert envelope["data"]["coordinate_use"] == "visual read only; act with refs"
    state = web_core.states[surface]
    assert state.image_revision is None and state.image_frame is None


def test_web_click_at_refused_and_screenshot_never_authorizes_when_policy_enabled(nav_server):
    policy = dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True)
    adapter = WebAdapter(headless=True, settle_ms=20, safety_policy=policy)
    core = GrounderCore(adapter, safety_policy=policy)
    try:
        surface, revision = _open_danger(core, nav_server)
        state = core.states[surface]
        assert state.image_revision is None and state.image_frame is None
        envelope, _image, _mime = core.screenshot_image(surface)
        assert envelope["data"]["coordinate_use"] == "visual read only; act with refs"
        assert state.image_revision is None and state.image_frame is None
        result = core.act({"op": "click_at", "x": 150, "y": 120, "surface": surface, "revision": revision})
        assert result["error"]["code"] == "unsupported"
        assert "desktop-only" in result["error"]["detail"]
        with pytest.raises(Exception, match="desktop-only"):
            adapter.dispatch(surface, {"op": "click_at", "x": 150, "y": 120})
    finally:
        core.close()


def test_compat_style_web_image_observe_clears_prior_coordinate_authority(web_core, nav_server):
    open_home(web_core, nav_server)
    state = next(iter(web_core.states.values()))
    state.image_revision = state.revision
    state.image_frame = {"scope": "window", "viewport": [1, 1]}
    result = web_core.observe(state.id, view="image")
    assert "error" not in result, result
    assert state.image_revision is None and state.image_frame is None


def test_read_rows_reads_unique_collection_from_remembered_static_url(web_core, nav_server):
    opened = web_core.open(f"{nav_server}/skin")
    assert "error" not in opened, opened
    surface = opened["surface"]
    skin_revision = opened["revision"]
    moved = web_core.open(f"{nav_server}/")
    assert "error" not in moved, moved

    rows = web_core.read_rows("Products", columns=["Name"], surface=surface)
    assert "error" not in rows, rows
    assert rows["revision"] == moved["revision"]
    assert rows["data"]["source_url"].startswith(f"{nav_server}/skin")
    assert rows["data"]["rows"] == [["Alpha"], ["Beta"], ["Gamma"]]
    state = web_core.states[surface]
    assert state.page is not None and state.page.url == f"{nav_server}/"
    assert skin_revision < rows["revision"]


def test_read_rows_remembered_source_sort_limit_partial_is_not_definitive(web_core, nav_server, monkeypatch):
    import grounder_tool.server.static_population as static_population

    monkeypatch.setattr(static_population, "STATIC_POPULATION_BATCH_SIZE", 1)
    monkeypatch.setattr(static_population, "STATIC_POPULATION_PROBE_BATCH_SIZE", 1)
    opened = web_core.open(f"{nav_server}/paged-source")
    assert "error" not in opened, opened
    surface = opened["surface"]
    moved = web_core.open(f"{nav_server}/")
    assert "error" not in moved, moved

    rows = web_core.read_rows(
        "Products", columns=["Name", "Price"], sort="-price", limit=2,
        scope="traverse", population_time_budget_seconds=1, surface=surface, detail="full",
    )
    assert "error" not in rows, rows
    coverage = rows["data"]["coverage"]
    assert coverage["complete"] is False
    assert coverage["stop_reason"] == "time_budget"
    assert coverage.get("query_sufficient") is not True
    assert rows["data"]["answerability"]["definitive"] is False
    assert rows["data"]["answerability"]["winner_definitive"] is False
    assert rows["data"]["rows"] == [["Product 4", 40], ["Product 3", 30]]


def test_read_rows_remembered_source_never_shadows_visible_collection_match(web_core, nav_server):
    opened = web_core.open(f"{nav_server}/skin")
    assert "error" not in opened, opened
    surface = opened["surface"]
    moved = web_core.open(f"{nav_server}/two-products")
    assert "error" not in moved, moved

    rows = web_core.read_rows("Products", surface=surface)
    assert "error" not in rows, rows
    assert "source_url" not in rows["data"]
    assert rows["data"]["rows"] == [["One"]]


def test_desktop_post_state_reports_stateful_controls():
    from grounder.records import Element, Page
    from grounder_tool.server.snapshot import desktop_post_state

    page = Page(
        page_id="p", url="uia-1", site="fixture", title="Preferences", viewport=[800, 600], doc_size=[800, 600], elements=[
            Element(id=1, role="checkbox", text="Show playlist tree", checked=True),
            Element(id=2, role="checkbox", text="Start in fullscreen", checked=False),
            Element(id=3, role="combobox", text="Output module", selected_option="DirectX audio"),
            Element(id=4, role="edit", text="", value="C:\\out", context="Destination folder"),
            Element(id=5, role="treeitem", text="Interface", expanded=True),
            Element(id=6, role="pushbutton", text="Save"),
        ], collections=[],
    )
    state = SurfaceState("uia-1", "uia", "desktop.window")
    commit_page(state, page)
    out = desktop_post_state(state, page)
    controls = out.get("controls") or []
    flat = json.dumps(controls)
    assert any(c.get("label") == "Show playlist tree" and c.get("checked") is True for c in controls), flat
    assert any(c.get("label") == "Start in fullscreen" and c.get("checked") is False for c in controls), flat
    assert any(c.get("option") == "DirectX audio" for c in controls), flat
    assert any(c.get("value") == "C:\\out" for c in controls), flat
    assert any(c.get("label") == "Interface" and c.get("expanded") is True for c in controls), flat
    # stateless pushbuttons never appear
    assert not any(c.get("label") == "Save" for c in controls), flat


def test_uia_post_state_keeps_role_for_stateful_controls():
    from grounder.records import Element, Page
    from grounder_tool.server.snapshot import desktop_post_state

    state = SurfaceState("uia-1", "uia", "desktop.window")
    page = Page(page_id="p", url=state.id, site="fixture", title="Preferences", viewport=[800, 600],
                doc_size=[800, 600], elements=[Element(id=1, role="radio", text="Interface", checked=True)], collections=[])
    result = desktop_post_state(state, page)
    assert result["controls"] == [{"label": "Interface", "checked": True, "role": "radio"}]


def test_hidden_uia_document_points_to_owned_modal_dismiss_button():
    from grounder.records import Element, Page
    from grounder_tool.server.snapshot_first import _blocking_modal_hint

    target = SurfaceState("uia-2", "uia", "desktop.window")
    blocker = SurfaceState("uia-1", "uia", "desktop.window")
    blocker.page = Page(page_id="p", url=blocker.id, site="fixture", title="Welcome", viewport=[800, 600],
                        doc_size=[800, 600], elements=[Element(id=1, role="button", text="Close", node_id="uia-close")],
                        collections=[])
    surfaces = [
        {"id": "uia-2", "adapter": "uia", "pid": 33, "handle": 200},
        {"id": "uia-1", "adapter": "uia", "pid": 33, "handle": 100, "owner_handle": 200,
         "title": "Welcome to LibreOffice!", "active": True},
    ]
    hint = _blocking_modal_hint(target, surfaces, {"uia-1": blocker})
    ref = hint["button"]["ref"]
    assert hint == {
        "title": "Welcome to LibreOffice!",
        "button": {"label": "Close", "ref": ref},
        "next_call": {"tool": "act", "arguments": {"action": {"op": "click", "ref": ref}}},
    }
    assert ref == "u00:000"
    unrelated = [dict(surfaces[0]), {**surfaces[1], "owner_handle": 0, "pid": 44, "class_name": "VLC"}]
    assert _blocking_modal_hint(target, unrelated, {"uia-1": blocker}) is None
