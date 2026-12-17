from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.filtering import collection_filter_evidence
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.navigation import DestinationNavigator
from grounder_tool.server.navigation_model import FilterRequest
from grounder_tool.server.refs import SurfaceState, commit_page
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.web import WebAdapter


PRODUCT_HEAD = "<thead><tr><th>Name</th><th>Color</th><th>Category</th><th>Brand</th><th>Price</th></tr></thead>"


def product_table(rows: list[tuple[str, str, str, str, str]]) -> str:
    body = "".join(
        f"<tr><td>{name}</td><td>{color}</td><td>{category}</td><td>{brand}</td><td>{price}</td></tr>"
        for name, color, category, brand, price in rows
    )
    return f'<table aria-label="Products">{PRODUCT_HEAD}<tbody id="product-rows">{body}</tbody></table>'


ALL_PRODUCTS = [
    ("Scarlet shoe", "Red", "Shoes", "Acme", "18"),
    ("Azure shoe", "Blue", "Shoes", "Acme", "22"),
    ("Scarlet hat", "Red", "Hats", "Beta", "12"),
]
RED_PRODUCTS = [row for row in ALL_PRODUCTS if row[1] == "Red"]
SHOE_PRODUCTS = [row for row in ALL_PRODUCTS if row[2] == "Shoes"]
ACME_SHOES = [row for row in SHOE_PRODUCTS if row[3] == "Acme"]


def encoded_html(color: str = "") -> str:
    rows = RED_PRODUCTS if color == "red" else ALL_PRODUCTS if color != "blue" else [row for row in ALL_PRODUCTS if row[1] == "Blue"]
    active = ""
    if color:
        active = f'''<table aria-label="Active filters"><thead><tr><th>Filter</th><th>Selection</th></tr></thead>
        <tbody><tr><td>Color</td><td>{color.title()} <a href="/encoded?remove-filter=color">×</a></td></tr></tbody></table>'''
    return f"""<!doctype html><title>Encoded facets</title><main>
<nav aria-label="Color filters"><h2>Color</h2>
<a href="/encoded?color=red">Red 2 items</a>
<a href="/encoded?color=blue">Blue 1 item</a>
</nav>{active}{product_table(rows)}</main>"""


SPA_HTML = """<!doctype html><title>In place filters</title><main>
<section aria-labelledby="color-heading"><h2 id="color-heading">Color</h2>
<label><input id="red-filter" type="checkbox" value="red"> Red</label>
<label><input id="blue-filter" type="checkbox" value="blue"> Blue</label>
</section>
<div id="count">3 items</div>
<table aria-label="Products"><thead><tr><th>Name</th><th>Color</th></tr></thead><tbody id="product-rows">
<tr><td>Scarlet shoe</td><td>Red</td></tr><tr><td>Azure shoe</td><td>Blue</td></tr><tr><td>Scarlet hat</td><td>Red</td></tr>
</tbody></table>
<script>
function renderRows(rows){
  document.querySelector('#product-rows').innerHTML=rows.map(row=>`<tr><td>${row[0]}</td><td>${row[1]}</td></tr>`).join('')
  document.querySelector('#count').textContent=`${rows.length} items`
}
for (const control of [document.querySelector("#red-filter"), document.querySelector("#blue-filter")]) control.addEventListener('change', ()=>{
  const color=control.checked?control.value:''
  fetch(`/spa-rows?color=${color}`).then(r=>r.json()).then(renderRows)
})
</script></main>"""


WRONG_ROWS_HTML = """<!doctype html><title>Wrong rows filter</title><main>
<section aria-labelledby="color-heading"><h2 id="color-heading">Color</h2>
<label><input id="red-filter" type="checkbox" value="red"> Red</label>
</section>
<table aria-label="Products"><thead><tr><th>Name</th><th>Color</th></tr></thead><tbody id="product-rows">
<tr><td>Scarlet shoe</td><td>Red</td></tr><tr><td>Azure shoe</td><td>Blue</td></tr><tr><td>Scarlet hat</td><td>Red</td></tr>
</tbody></table>
<script>
document.querySelector("#red-filter").addEventListener('change',()=>{
  document.querySelector('#product-rows').innerHTML='<tr><td>Azure shoe</td><td>Blue</td></tr>'
})
</script></main>"""


DARK_RED_HTML = """<!doctype html><title>Dark red only</title><main>
<section aria-labelledby="color-heading"><h2 id="color-heading">Color</h2>
<label><input id="dark-red-filter" type="checkbox" value="dark-red"> Dark Red</label>
</section>
<table aria-label="Products"><thead><tr><th>Name</th><th>Color</th></tr></thead><tbody>
<tr><td>Scarlet shoe</td><td>Dark Red</td></tr>
</tbody></table></main>"""


SELECT_HTML = """<!doctype html><title>Select filters</title><main>
<label for="color-select">Color</label><select id="color-select">
<option value="">All colors</option><option value="red">Red</option><option value="blue">Blue</option>
</select>
<table aria-label="Products"><thead><tr><th>Name</th><th>Color</th></tr></thead><tbody id="product-rows">
<tr><td>Scarlet shoe</td><td>Red</td></tr><tr><td>Azure shoe</td><td>Blue</td></tr><tr><td>Scarlet hat</td><td>Red</td></tr>
</tbody></table>
<script>
colorSelect=document.querySelector('#color-select')
colorSelect.addEventListener('change',()=>fetch(`/spa-rows?color=${colorSelect.value}`).then(r=>r.json()).then(rows=>{
  document.querySelector('#product-rows').innerHTML=rows.map(row=>`<tr><td>${row[0]}</td><td>${row[1]}</td></tr>`).join('')
}))
</script></main>"""


ALREADY_ACTIVE_HTML = """<!doctype html><title>Already filtered</title><main>
<section aria-labelledby="color-heading"><h2 id="color-heading">Color</h2>
<label><input id="red-filter" type="checkbox" value="red" checked> Red</label>
</section>
<table aria-label="Active filters"><thead><tr><th>Filter</th><th>Selection</th></tr></thead>
<tbody><tr><td>Color</td><td>Red <button aria-label="Remove Color filter">×</button></td></tr></tbody></table>
<table aria-label="Products"><thead><tr><th>Name</th><th>Color</th></tr></thead><tbody>
<tr><td>Scarlet shoe</td><td>Red</td></tr><tr><td>Scarlet hat</td><td>Red</td></tr>
</tbody></table>
<script>
document.querySelector("#red-filter").addEventListener('change',()=>{
  if(!document.querySelector("#red-filter").checked)document.querySelector('main').dataset.toggledOff='yes'
})
</script></main>"""


ACTIVE_ONLY_HTML = """<!doctype html><title>Active filter without control</title><main>
<table aria-label="Active filters"><thead><tr><th>Filter</th><th>Selection</th></tr></thead>
<tbody><tr><td>Color</td><td>Red <a href="?color=">Remove This Item</a></td></tr></tbody></table>
<table aria-label="Products"><thead><tr><th>Name</th><th>Color</th></tr></thead><tbody>
<tr><td>Scarlet shoe</td><td>Red</td></tr><tr><td>Scarlet hat</td><td>Red</td></tr>
</tbody></table></main>"""


ACTIVE_NO_COLUMN_HTML = """<!doctype html><title>Active category filter</title><main>
<table aria-label="Active filters"><thead><tr><th>Filter</th><th>Selection</th></tr></thead>
<tbody><tr><td>Category</td><td>Shoes <a href="/shoes.html">Remove This Item</a></td></tr></tbody></table>
<table aria-label="Products"><thead><tr><th>Name</th><th>Price</th></tr></thead><tbody>
<tr><td>Scarlet shoe</td><td>$19.99</td></tr><tr><td>Azure shoe</td><td>$24.99</td></tr>
</tbody></table></main>"""


DEPENDENT_HTML = """<!doctype html><title>Dependent filters</title><main>
<section aria-labelledby="category-heading"><h2 id="category-heading">Category</h2>
<label><input id="category-shoes" type="checkbox" value="shoes"> Shoes</label>
</section>
<section aria-labelledby="brand-heading"><h2 id="brand-heading">Brand</h2><div id="brand-host">
<label><input id="brand-beta" type="checkbox" value="beta"> Beta</label>
</div></section>
<table aria-label="Products"><thead><tr><th>Name</th><th>Category</th><th>Brand</th></tr></thead><tbody id="product-rows">
<tr><td>Scarlet shoe</td><td>Shoes</td><td>Acme</td></tr><tr><td>Azure shoe</td><td>Shoes</td><td>Beta</td></tr><tr><td>Scarlet hat</td><td>Hats</td><td>Beta</td></tr>
</tbody></table>
<script>
const rows=[
  ['Scarlet shoe','Shoes','Acme'],['Azure shoe','Shoes','Beta'],['Scarlet hat','Hats','Beta']
]
function render(items){
  document.querySelector('#product-rows').innerHTML=items.map(row=>`<tr><td>${row[0]}</td><td>${row[1]}</td><td>${row[2]}</td></tr>`).join('')
}
document.addEventListener('change',(event)=>{
  if(event.target.id==='category-shoes'&&event.target.checked){
    document.querySelector('#brand-host').innerHTML='<label><input id="brand-acme" type="checkbox" value="acme"> Acme</label><label><input id="brand-beta" type="checkbox" value="beta"> Beta</label>'
    render(rows.filter(row=>row[1]==='Shoes'))
  }
  if(event.target.id==='brand-acme'&&event.target.checked){
    render(rows.filter(row=>row[1]==='Shoes'&&row[2]==='Acme'))
  }
})
</script></main>"""


TEXT_APPLY_HTML = """<!doctype html><title>Text apply filters</title><main>
<label for="brand-filter">Brand</label><input id="brand-filter" type="text">
<button id="apply-filter" type="button">Apply</button>
<table aria-label="Products"><thead><tr><th>Name</th><th>Brand</th></tr></thead><tbody id="product-rows">
<tr><td>Scarlet shoe</td><td>Acme</td></tr><tr><td>Azure shoe</td><td>Beta</td></tr>
</tbody></table>
<script>
applyFilter=document.querySelector('#apply-filter')
applyFilter.addEventListener('click',()=>{
  const wanted=document.querySelector('#brand-filter').value.trim().toLowerCase()
  const rows=[['Scarlet shoe','Acme'],['Azure shoe','Beta']].filter(row=>!wanted||row[1].toLowerCase()===wanted)
  document.querySelector('#product-rows').innerHTML=rows.map(row=>`<tr><td>${row[0]}</td><td>${row[1]}</td></tr>`).join('')
})
</script></main>"""


def opaque_range_html(raw: str = "") -> str:
    rows = ALL_PRODUCTS
    if "-" in raw:
        try:
            lo, hi = [float(part) for part in raw.split("-", 1)]
            rows = [row for row in rows if lo <= float(row[4]) <= hi]
        except ValueError:
            pass
    return f"""<!doctype html><title>Opaque range facets</title><main>
<nav aria-label="Price filters"><h2>Price</h2><a href="/opaque-range?f=0-20">$0.00 - $19.99 2 item</a><a href="/opaque-range?f=20-50">$20.00 - $49.99 1 item</a></nav>
{product_table(rows)}</main>"""


ACTIVE_RANGE_HTML = """<!doctype html><title>Active range filter</title><main>
<nav aria-label="Price filters"><h2>Price</h2><a href="/active-range?f=0-20">$0.00 - $19.99 2 item</a><a href="/active-range?f=20-50">$20.00 - $49.99 1 item</a></nav>
<table aria-label="Active filters"><thead><tr><th>Filter</th><th>Selection</th></tr></thead>
<tbody><tr><td>Price</td><td>0-20 <button aria-label="Remove Price filter">×</button></td></tr></tbody></table>
""" + product_table(RED_PRODUCTS) + "</main>"


BUTTON_RANGE_HTML = """<!doctype html><title>Button range facets</title><main>
<section aria-labelledby="price-heading"><h2 id="price-heading">Price</h2><button type="button">$0.00 - $19.99 2 item</button><button type="button">$20.00 - $49.99 1 item</button></section>
""" + product_table(ALL_PRODUCTS) + "</main>"


PRODUCT_ONLY_HTML = """<!doctype html><title>Product-only shoes</title><main>
<a href="/products/red-shoe">Red running shoes</a>
""" + product_table(ALL_PRODUCTS) + "</main>"


OPTION_HTML = """<!doctype html><title>Option filters</title><main>
<section aria-labelledby="color-heading"><h2 id="color-heading">Color</h2><div role="listbox" aria-label="Color">
<div id="color-red" role="option" tabindex="0" aria-checked="false">Red</div>
<div id="color-blue" role="option" tabindex="0" aria-checked="false">Blue</div>
</div></section>
<table aria-label="Products"><thead><tr><th>Name</th><th>Color</th></tr></thead><tbody id="product-rows">
<tr><td>Scarlet shoe</td><td>Red</td></tr><tr><td>Azure shoe</td><td>Blue</td></tr><tr><td>Scarlet hat</td><td>Red</td></tr>
</tbody></table>
<script>
document.querySelector('#color-red').addEventListener('click',()=>{
  document.querySelector('#color-red').setAttribute('aria-checked','true')
  document.querySelector('#product-rows').innerHTML='<tr><td>Scarlet shoe</td><td>Red</td></tr><tr><td>Scarlet hat</td><td>Red</td></tr>'
})
</script></main>"""


class FilterHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path == "/spa-rows":
            color = (query.get("color") or [""])[0]
            rows = [row for row in ALL_PRODUCTS if not color or row[1].casefold() == color]
            payload = json.dumps([[row[0], row[1]] for row in rows]).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
        else:
            if parsed.path == "/encoded":
                body = encoded_html((query.get("color") or [""])[0])
            elif parsed.path == "/spa":
                body = SPA_HTML
            elif parsed.path == "/dark-red":
                body = DARK_RED_HTML
            elif parsed.path == "/wrong-rows":
                body = WRONG_ROWS_HTML
            elif parsed.path == "/select":
                body = SELECT_HTML
            elif parsed.path == "/already":
                body = ALREADY_ACTIVE_HTML
            elif parsed.path == "/active-only":
                body = ACTIVE_ONLY_HTML
            elif parsed.path == "/active-no-column":
                body = ACTIVE_NO_COLUMN_HTML
            elif parsed.path == "/dependent":
                body = DEPENDENT_HTML
            elif parsed.path == "/text-apply":
                body = TEXT_APPLY_HTML
            elif parsed.path == "/opaque-range":
                body = opaque_range_html((query.get("f") or [""])[0])
            elif parsed.path == "/active-range":
                body = ACTIVE_RANGE_HTML
            elif parsed.path == "/button-range":
                body = BUTTON_RANGE_HTML
            elif parsed.path == "/product-only":
                body = PRODUCT_ONLY_HTML
            elif parsed.path == "/option":
                body = OPTION_HTML
            else:
                body = "<!doctype html><title>Filter fixtures</title><main></main>"
            payload = body.encode()
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        return


@pytest.fixture(scope="module")
def filter_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FilterHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture()
def web_core():
    adapter = WebAdapter(headless=True, settle_ms=30)
    core = GrounderCore(adapter)
    yield core
    core.close()


def filter_result(out, field: str) -> dict:
    assert "error" not in out, out
    return next(item for item in out["data"]["filter_results"] if item["field"].casefold() == field.casefold())


def test_url_encoded_facet_link_applies_and_verifies_collection(web_core, filter_server):
    out = web_core.open(f"{filter_server}/encoded", view={"filters": [{"field": "Color", "operator": "eq", "value": "Red"}]})
    result = filter_result(out, "Color")
    assert result["outcome"] == "applied"
    assert result["evidence"]["mechanism"] == "facet_control"
    assert "color=red" in out["data"]["identity"]["url"]
    assert result["evidence"]["collection"]["consistent"] is True


def test_in_place_checkbox_fetch_filter_applies_without_url_change(web_core, filter_server):
    out = web_core.open(f"{filter_server}/spa", view={"filters": [{"field": "Color", "operator": "eq", "value": "Red"}]})
    result = filter_result(out, "Color")
    assert result["outcome"] == "applied"
    assert result["evidence"]["mechanism"] == "checkbox"
    assert result["evidence"]["control"]["checked"] is True
    assert urlparse(out["data"]["identity"]["url"]).path == "/spa"
    assert not urlparse(out["data"]["identity"]["url"]).query
    assert result["evidence"]["collection"]["changed"] is True


def test_checked_control_with_contradictory_rows_is_not_reported_applied(web_core, filter_server):
    out = web_core.open(f"{filter_server}/wrong-rows", view={"filters": [{"field": "Color", "operator": "eq", "value": "Red"}]})
    result = filter_result(out, "Color")
    assert result["outcome"] == "ambiguous"
    assert result["evidence"]["control"]["checked"] is True
    assert result["evidence"]["collection"]["changed"] is True
    assert result["evidence"]["collection"]["consistent"] is False
    assert result["evidence"]["collection"]["contradicted"] is True
    assert "not consistently" in result["error"]


def test_select_dropdown_filter_applies_by_option(web_core, filter_server):
    out = web_core.open(f"{filter_server}/select", view={"filters": [{"field": "Color", "operator": "eq", "value": "Red"}]})
    result = filter_result(out, "Color")
    assert result["outcome"] == "applied"
    assert result["evidence"]["mechanism"] == "select"
    assert result["evidence"]["control"]["selected_option"] == "Red"


def test_already_active_filter_is_reported_without_toggling_it_off(web_core, filter_server):
    out = web_core.open(f"{filter_server}/already", view={"filters": [{"field": "Color", "operator": "eq", "value": "Red"}]})
    result = filter_result(out, "Color")
    assert result["outcome"] == "applied"
    assert result["evidence"]["already_active"] is True
    assert result["actions"] == []
    snap = web_core.snapshot()
    assert "toggled" not in json.dumps(snap).casefold()


def test_active_filter_without_a_visible_control_is_not_reapplied(web_core, filter_server):
    out = web_core.open(f"{filter_server}/active-only", view={"filters": [{"field": "Color", "operator": "eq", "value": "Red"}]})
    result = filter_result(out, "Color")
    assert result["outcome"] == "applied"
    assert result["evidence"]["mechanism"] == "active_filter"
    assert result["evidence"]["already_active"] is True
    assert result["actions"] == []


def test_active_filter_without_a_matching_row_column_is_still_applied(web_core, filter_server):
    out = web_core.open(f"{filter_server}/active-no-column", view={"filters": [{"field": "Category", "operator": "eq", "value": "Shoes"}]})
    result = filter_result(out, "Category")
    assert result["outcome"] == "applied"
    assert result["evidence"]["mechanism"] == "active_filter"
    assert result["evidence"]["collection"]["rows_checked"] == 0
    assert result["actions"] == []


def test_remove_controls_are_not_returned_as_available_filter_values(web_core, filter_server):
    out = web_core.open(f"{filter_server}/active-only", view={"filters": [{"field": "Color", "operator": "eq", "value": "Green"}]})
    result = filter_result(out, "Color")
    assert result["outcome"] == "not_applied"
    assert all("remove" not in value.casefold() for value in result.get("available_values") or [])


def test_unavailable_filter_value_returns_closest_available_values(web_core, filter_server):
    out = web_core.open(f"{filter_server}/spa", view={"filters": [{"field": "Color", "operator": "eq", "value": "Green"}]})
    result = filter_result(out, "Color")
    assert result["outcome"] == "not_applied"
    assert result["available_values"] == ["Red", "Blue"]
    assert result["actions"] == []


def test_longer_facet_value_is_not_applied_as_an_exact_match(web_core, filter_server):
    out = web_core.open(f"{filter_server}/dark-red", view={"filters": [{"field": "Color", "operator": "eq", "value": "Red"}]})
    result = filter_result(out, "Color")
    assert result["outcome"] == "not_applied"
    assert result["actions"] == []
    assert result["available_values"] == ["Dark Red"]


def test_multi_filter_sequence_reextracts_replaced_second_control(web_core, filter_server):
    out = web_core.open(f"{filter_server}/dependent", view={"filters": [
        {"field": "Category", "operator": "eq", "value": "Shoes"},
        {"field": "Brand", "operator": "eq", "value": "Acme"},
    ]})
    category = filter_result(out, "Category")
    brand = filter_result(out, "Brand")
    assert category["outcome"] == "applied"
    assert brand["outcome"] == "applied"
    assert brand["evidence"]["control"]["checked"] is True
    assert out["data"]["status"] == "arrived"


def test_text_filter_input_uses_apply_button_and_verifies_rows(web_core, filter_server):
    out = web_core.open(f"{filter_server}/text-apply", view={"filters": [{"field": "Brand", "operator": "eq", "value": "Acme"}]})
    result = filter_result(out, "Brand")
    assert result["outcome"] == "applied"
    assert result["evidence"]["mechanism"] == "text_input"
    assert any("apply" in action.casefold() for action in result["actions"])


def test_duplicate_filter_request_is_not_stacked_or_toggled_twice(web_core, filter_server):
    request = {"field": "Color", "operator": "eq", "value": "Red"}
    out = web_core.open(f"{filter_server}/already", view={"filters": [request, dict(request)]})
    results = [item for item in out["data"]["filter_results"] if item["field"] == "Color"]
    assert len(results) == 2
    assert all(item["outcome"] == "applied" for item in results)
    assert all(item["actions"] == [] for item in results)
    assert results[1]["evidence"]["duplicate_of_first_request"] is True


class DesktopFilterAdapter:
    name = "ax"
    capabilities = {"extract": True, "click": True, "set_checked": True, "select": True, "type": False, "select_option": False}
    capability_notes = {}

    def __init__(self, before: Page, after: Page):
        self.pages = [before, after]
        self.index = 0
        self.dispatched = []

    def extract(self, surface):
        return self.pages[self.index]

    def resolve(self, surface, node_id):
        element = next((item for item in self.pages[self.index].elements if item.node_id == node_id), None)
        if element is None:
            return None
        return {"enabled": element.enabled, "checked": element.checked, "selected": element.selected, "value": element.value}

    def dispatch(self, surface, action, node_id=None):
        self.dispatched.append(dict(action))
        self.index = 1
        return {"before": {}, "after": {}}


def desktop_filter_page(checked: bool) -> Page:
    control = Element(1, "checkbox", "Red", "Color", tag="axcheckbox", checked=checked, node_id="color-red")
    rows = RED_PRODUCTS if checked else ALL_PRODUCTS
    collection = Collection(
        "products", "table", "Products", [{"id": "color", "label": "Color"}],
        [Row(f"row-{index}", cells=[Cell("color", row[1])]) for index, row in enumerate(rows)],
        {"seen": len(rows), "total": len(rows), "complete": True, "state": "loaded"},
    )
    return Page("desktop", "", "app", "Products", [800, 600], [800, 600], [control], collections=[collection])


def test_desktop_checkbox_filter_uses_adapter_control_path():
    before = desktop_filter_page(False)
    after = desktop_filter_page(True)
    adapter = DesktopFilterAdapter(before, after)
    state = SurfaceState("desktop-1", "ax", "window")
    commit_page(state, before)

    def extract(current):
        page = adapter.extract(current.id)
        commit_page(current, page)
        return page

    navigator = DestinationNavigator(
        extract=extract,
        adapter_for=lambda current: adapter,
        safety_policy=SafetyPolicy.default(),
        allowed_schemes=set(),
    )
    _page, observation = navigator._apply_filter(state, before, FilterRequest("Color", "eq", "Red"))
    assert observation["outcome"] == "applied"
    assert observation["evidence"]["mechanism"] == "checkbox"
    assert len(adapter.dispatched) == 1
    action = adapter.dispatched[0]
    assert action["op"] == "set_checked"
    # uia emits compressed refs; ax keeps canonical form until compression is measured there
    assert action["ref"] in {"r1:color-red", "desktop-1:r1:color-red"}, action["ref"]
    assert action["checked"] is True


def test_find_checkbox_facet_returns_idempotent_set_checked_call():
    element = Element(1, "checkbox", "Red", "Color", tag="input", checked=True, node_id="red")
    page = Page("p", "http://x", "x", "Products", [800, 600], [800, 600], [element])
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    out = find_text_data(state, page, "Red", 2)
    match = out["matches"][0]
    assert match["type"] == "control"
    assert match["checked"] is True
    assert match["call"]["arguments"]["action"]["op"] == "set_checked"
    assert match["call"]["arguments"]["action"]["checked"] is True


def test_find_option_facet_returns_idempotent_select_call():
    element = Element(1, "option", "Red", "Color", selected=False, node_id="red")
    page = Page("p", "http://x", "x", "Products", [800, 600], [800, 600], [element])
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    out = find_text_data(state, page, "Red", 2)
    match = out["matches"][0]
    assert match["type"] == "view_control"
    assert match["selected"] is False
    assert match["call"]["arguments"]["action"]["op"] == "select"


def test_currency_range_facet_rows_are_not_mistaken_for_product_evidence():
    columns = [{"id": "price", "label": "Price"}]
    facet_rows = [
        Row("/catalog?price=0-100", cells=[Cell("price", "$0.00")]),
        Row("/catalog?price=100-200", cells=[Cell("price", "$100.00")]),
    ]
    product_rows = [Row("row-0", cells=[Cell("price", "19.99")])]
    facets = Collection("facets", "cards", "Price / Products", columns, facet_rows, {})
    products = Collection("products", "grid", "Products", columns, product_rows, {})
    page = Page("p", "http://x", "x", "Catalog", [800, 600], [800, 600], [], collections=[facets, products])
    evidence = collection_filter_evidence(page, page, FilterRequest("Price", "le", 20))
    assert evidence["collection"] == "Products"
    assert evidence["consistent"] is True

    from grounder_tool.server.navigation import _range_row_evidence

    facet_only = Page("p", "http://x", "x", "Catalog", [800, 600], [800, 600], [], collections=[facets])
    rows = _range_row_evidence(facet_only, "price", "le", (None, 20.0))
    assert rows["rows_checked"] == 0


def test_compact_open_receipt_keeps_structured_filter_outcome(web_core, filter_server):
    out = web_core.open(
        f"{filter_server}/spa",
        view={"filters": [{"field": "Color", "operator": "eq", "value": "Red"}]},
        detail="compact",
    )
    result = filter_result(out, "Color")
    assert result["outcome"] == "applied"
    assert result["evidence"]["control"]["checked"] is True
    assert result["evidence"]["collection"]["consistent"] is True


def test_url_encoded_already_active_filter_does_not_reclick_facet(web_core, filter_server):
    out = web_core.open(f"{filter_server}/encoded?color=red", view={"filters": [{"field": "Color", "operator": "eq", "value": "Red"}]})
    result = filter_result(out, "Color")
    assert result["outcome"] == "applied"
    assert result["evidence"]["already_active"] is True
    assert result["actions"] == []


def test_bare_count_suffix_does_not_hide_a_textual_facet_value():
    from grounder_tool.server.filtering import discover_filter_controls, matching_filter_controls

    link = Element(1, "link", "Shoes 4", "", tag="a", href="/catalog?category=shoes", node_id="shoes")
    row = Row("row-0", cells=[Cell("term", "Category"), Cell("description", "Shoes 4")], actions=[1])
    collection = Collection("shop-by", "list", "Shop By", [], [row], {})
    page = Page("p", "http://x", "x", "Catalog", [800, 600], [800, 600], [link], collections=[collection])
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    matches = matching_filter_controls(discover_filter_controls(page, state), FilterRequest("Category", "eq", "Shoes"))
    assert matches
    assert matches[0].label == "Shoes 4"


def test_facet_row_term_value_structure_supplies_field_semantics():
    from grounder_tool.server.filtering import discover_filter_controls, matching_filter_controls

    link = Element(1, "link", "Shoes 4 items", "", tag="a", href="/catalog?category=shoes", node_id="shoes")
    row = Row("row-0", cells=[Cell("term", "Category"), Cell("description", "Shoes 4 items")], actions=[1])
    collection = Collection("shop-by", "list", "Shop By", [], [row], {})
    page = Page("p", "http://x", "x", "Catalog", [800, 600], [800, 600], [link], collections=[collection])
    state = SurfaceState("web-1", "web", "web")
    commit_page(state, page)
    controls = discover_filter_controls(page, state)
    matches = matching_filter_controls(controls, FilterRequest("Category", "eq", "Shoes"))
    assert matches
    assert matches[0].field_label == "Category"
    assert matches[0].ref.endswith(":shoes")


def test_opaque_range_url_key_is_used_only_when_facet_hrefs_demonstrate_it(web_core, filter_server):
    out = web_core.open(f"{filter_server}/opaque-range", view={"filters": [{"field": "Price", "operator": "lt", "value": 15}]})
    result = filter_result(out, "Price")
    assert result["outcome"] == "applied"
    assert "f=0-15" in out["data"]["identity"]["url"]
    assert result["evidence"]["mechanism"] == "url_parameter"


def test_active_range_filter_state_does_not_reclick_facet(web_core, filter_server):
    out = web_core.open(f"{filter_server}/active-range", view={"filters": [{"field": "Price", "operator": "le", "value": 20}]})
    result = filter_result(out, "Price")
    assert result["outcome"] == "applied"
    assert result["evidence"]["already_active"] is True
    assert result["actions"] == []
    assert not urlparse(out["data"]["identity"]["url"]).query


def test_range_url_key_is_never_invented_without_demonstrated_href(web_core, filter_server):
    out = web_core.open(f"{filter_server}/button-range", view={"filters": [{"field": "Price", "operator": "lt", "value": 15}]})
    result = filter_result(out, "Price")
    assert result["outcome"] == "not_applied"
    assert result["available_values"]
    assert not urlparse(out["data"]["identity"]["url"]).query


def test_product_title_containing_value_is_not_confused_with_a_filter_control(web_core, filter_server):
    out = web_core.open(f"{filter_server}/product-only", view={"filters": [{"field": "Category", "operator": "eq", "value": "Shoes"}]})
    result = filter_result(out, "Category")
    assert result["outcome"] == "not_applied"
    assert result["actions"] == []
    assert not urlparse(out["data"]["identity"]["url"]).query


def test_already_active_range_url_filter_does_not_reopen_or_click(web_core, filter_server):
    out = web_core.open(f"{filter_server}/opaque-range?f=0-20", view={"filters": [{"field": "Price", "operator": "le", "value": 20}]})
    result = filter_result(out, "Price")
    assert result["outcome"] == "applied"
    assert result["evidence"]["already_active"] is True
    assert result["actions"] == []


def test_option_role_filter_uses_idempotent_select_action(web_core, filter_server):
    out = web_core.open(f"{filter_server}/option", view={"filters": [{"field": "Color", "operator": "eq", "value": "Red"}]})
    result = filter_result(out, "Color")
    assert result["outcome"] == "applied"
    assert any(action.startswith("select ") for action in result["actions"])
    assert result["evidence"]["collection"]["consistent"] is True
