from __future__ import annotations

import json

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.completion import lenient_answer_value, validate_answer_schema
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.inputs import (
    normalize_measures_with_notes,
    normalize_read_rows_plan,
    normalize_sort_with_notes,
    normalize_where_with_notes,
)
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.receipts import bounded_receipt_labels, receipt_headers, receipt_label, slim_collection
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.sql_rows import execute_sql
from grounder_tool.server.sql_translate import translate_plan_to_sql
from tests.test_server_mcp import SyncMCP, fixture_server  # noqa: F401
from tests.test_server_snapshot_first import nav_server, web_core  # noqa: F401


def orders_collection(rows=10) -> Collection:
    body = [
        Row(f"r{i}", cells=[
            Cell("date", f"Jan {min(i, 28)}, 2023" if i % 2 else f"Feb {min(i, 28)}, 2023"),
            Cell("order-total", f"${i}.50", i + 0.5),
        ])
        for i in range(1, rows + 1)
    ]
    return Collection(
        "table-1", "table", "My Orders",
        [{"id": "date", "label": "Date"}, {"id": "order-total", "label": "Order Total"}],
        body, {"seen": len(body), "total": len(body), "complete": True},
    )


def test_sql_select_typed_dates_aggregates_and_result_cap():
    collection = orders_collection(rows=1005)
    out = execute_sql(
        collection,
        "SELECT strftime('%m', date) AS month, SUM(order_total) AS total FROM my_orders GROUP BY month ORDER BY month",
        handle="C1", title="My Orders",
    )
    assert out["columns"] == ["month", "total"]
    assert out["rows"][0][0] in {"01", "02"}
    assert out["sql"]["tables"] == ["c1", "my_orders"]
    capped = execute_sql(collection, "SELECT * FROM c1", handle="C1", title="My Orders")
    assert capped["row_count"] == 1000 and capped["truncated"] is True


def test_sql_rejects_writes_multiple_statements_attach_and_reports_schema():
    collection = orders_collection()
    for sql in [
        "DELETE FROM my_orders",
        "SELECT * FROM c1; DELETE FROM c1",
        "ATTACH DATABASE 'x' AS x",
        "PRAGMA writable_schema=ON",
    ]:
        out = None
        try:
            execute_sql(collection, sql, handle="C1", title="My Orders")
        except Exception as exc:  # ServerError without depending on exact class hierarchy here
            out = exc
        assert out is not None, sql
        assert getattr(out, "code", "") == "invalid_sql"
    try:
        execute_sql(collection, "SELECT nope FROM c1", handle="C1", title="My Orders")
    except Exception as exc:
        detail = getattr(exc, "detail", "")
        assert "order_total" in detail and "corrected_call" in getattr(exc, "recovery", {})
    else:
        raise AssertionError("unknown SQL column must fail")


def test_mongo_operator_measure_and_sort_shapes_are_translated():
    where, notes = normalize_where_with_notes({"Date": {"$gte": "2023-01-01", "$lte": "2023-03-31"}})
    assert where == [{"column": "Date", "op": "between", "value": ["2023-01-01", "2023-03-31"]}]
    assert notes
    measures, _ = normalize_measures_with_notes([{"sum": "Order Total"}, {"total": "sum"}])
    assert measures == [{"measure": "sum", "column": "Order Total"}, {"measure": "sum", "column": "total"}]
    sort, _ = normalize_sort_with_notes({"sum_order_total": -1})
    assert sort == [{"column": "sum_order_total", "direction": "desc"}]


def test_sql_like_month_grouping_translates_and_executes():
    collection = orders_collection()
    sql, plan = translate_plan_to_sql(
        collection, handle="C1", group_by=["month(Date)"], measures=[{"sum": "Order Total"}], sort={"sum_order_total": -1}, limit=5,
    )
    assert "strftime('%m'" in sql and "GROUP BY" in sql
    assert plan["interpreted_as"]
    out = execute_sql(collection, sql, handle="C1", title="My Orders")
    assert out["columns"] == ["month_date", "sum_order_total"]
    assert {row[0] for row in out["rows"]} == {"01", "02"}


def test_page_level_year_filter_points_to_date_controls():
    collection = Collection("report", "table", "Report", [{"id": "sku", "label": "SKU"}], [], {})
    page = Page(
        "p", "http://x", "x", "Report", [800, 600], [800, 600],
        [
            Element(1, "textbox", "From", node_id="n1"),
            Element(2, "textbox", "To", node_id="n2"),
        ],
        collections=[collection],
    )
    state = SurfaceState("web-1", "web", "web")
    try:
        normalize_read_rows_plan(page, collection="Report", where={"year": 2023}, state=state)
    except Exception as exc:
        assert getattr(exc, "code", "") == "unknown_column"
        recovery = getattr(exc, "recovery", {})
        assert recovery["date_filter_controls"] == {"from": "web-1:r0:n1", "to": "web-1:r0:n2"}
        fields = recovery["corrected_call"]["arguments"]["action"]["fields"]
        assert fields[0]["value"] == "2023-01-01" and fields[1]["value"] == "2023-12-31"
    else:
        raise AssertionError("page-level year should produce a date-filter hint")


def test_lenient_done_value_coercions_and_validation():
    schema = {
        "type": "object",
        "required": ["task_type", "status", "retrieved_data", "error_details"],
        "properties": {
            "task_type": {"type": "string", "enum": ["RETRIEVE"]},
            "status": {"type": "string"},
            "retrieved_data": {"type": "array", "items": {"type": "number"}},
            "error_details": {},
        },
        "additionalProperties": False,
    }
    raw = {"task_type": "retrieve", "status": "SUCCESS", "retrieved_data": "[1, 2]", "error_details": ""}
    value, notes = lenient_answer_value(raw, schema)
    assert notes and value["retrieved_data"] == [1, 2]
    fixed, errors, _corrected = validate_answer_schema(value, schema)
    assert errors == [] and fixed["retrieved_data"] == [1, 2]
    nav_schema = {"type": "object", "properties": {"task_type": {"enum": ["NAVIGATE"]}, "retrieved_data": {"type": "null"}}}
    nav, notes = lenient_answer_value({"task_type": "NAVIGATE", "retrieved_data": []}, nav_schema)
    assert nav["retrieved_data"] is None and notes


def test_read_rows_sql_mongo_and_expression_work_end_to_end(web_core, nav_server):  # noqa: F811
    web_core.open(f"{nav_server}/")
    out = web_core.open("Beauty & Personal Care > Skin Care")
    assert "error" not in out, out
    sql = web_core.read_rows("Products", sql="SELECT COUNT(*) AS n, SUM(price) AS total FROM products")
    assert "error" not in sql, sql
    assert sql["data"]["rows"] == [[3, 41.989999999999995]]
    mongo = web_core.read_rows("Products", where={"Price": {"$gte": 10, "$lte": 15}}, sort={"Price": 1})
    assert "error" not in mongo, mongo
    assert [row[0] for row in mongo["data"]["rows"]] == ["Beta", "Gamma"]
    grouped = web_core.read_rows(
        "Products", columns=["Name", "Price"], group_by=["Name"], measures=[{"sum": "Price"}], sort={"sum_price": -1}, detail="full",
    )
    assert "error" not in grouped, grouped
    assert "normalized_plan" not in grouped
    assert grouped["data"]["scope"]["columns"] == ["name"]
    expression = web_core.read_rows("Products", group_by=["month(Name)"], measures=[{"sum": "Price"}])
    assert "error" not in expression, expression
    assert "normalized_plan" not in expression
    assert any("SELECT strftime" in str(note.get("interpreted_as")) for note in expression["data"]["interpreted_as"])


def test_find_returns_compact_copyable_control_navigation_and_row_matches(web_core, nav_server):  # noqa: F811
    web_core.open(f"{nav_server}/")
    web_core.open("Beauty & Personal Care > Skin Care")
    out = web_core.find_text("Price", k=6)
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] in {"ok", "near_matches"}
    assert data["next_call"]["tool"] in {"act", "open", "read_rows"}
    assert len(json.dumps(data, separators=(",", ":"))) < 2500
    assert any(match["type"] == "row" and match.get("collection") == "C1" for match in data["matches"])
    nav = web_core.find_text("Skin Care", k=4)
    assert any(match["type"] == "navigation" and match["call"]["tool"] == "open" for match in nav["data"]["matches"])


def test_compact_open_receipt_is_small_and_full_remains_available(web_core, nav_server):  # noqa: F811
    compact = web_core.open(f"{nav_server}/", detail="compact")
    full = web_core.open(f"{nav_server}/", detail="full")
    assert "error" not in compact and "error" not in full
    compact_chars = len(json.dumps(compact, separators=(",", ":")))
    full_chars = len(json.dumps(full, separators=(",", ":")))
    assert compact["data"]["detail"] == "compact"
    assert compact_chars < full_chars
    assert compact_chars < 1200
    assert {"status", "url", "title"} <= set(compact["data"])


def test_compact_receipts_include_executable_form_control_handles(web_core, nav_server):  # noqa: F811
    out = web_core.open(f"{nav_server}/options", detail="compact")
    assert "error" not in out, out
    labels = {item.get("label") for item in ((out["data"].get("handles") or {}).get("controls") or [])}
    assert {"Period", "From", "To"} & labels
    assert all(item.get("ref") for item in ((out["data"].get("handles") or {}).get("controls") or []))


def test_compact_act_receipt_redacts_registered_secret_values(web_core, nav_server):  # noqa: F811
    web_core.open(f"{nav_server}/options")
    web_core.safety.remember("s3cret-password")
    out = web_core.act({"op": "fill", "fields": [{"name": "From", "text": "s3cret-password"}]}, detail="compact")
    assert "error" not in out, out
    encoded = json.dumps(out, ensure_ascii=False)
    assert "s3cret-password" not in encoded
    assert "[redacted]" in encoded


def test_code_mode_document_error_shows_rows_equivalent(web_core):  # noqa: F811
    out = web_core.run("return document.querySelector('table').innerText;")
    assert out["error"]["code"] == "script_error"
    assert out["error"]["no_page_dom"] is True
    assert "no browser page DOM" in out["error"]["message"]
    assert "rows('Products'" in out["error"]["corrected_example"]


def test_find_control_context_is_weak_evidence_not_a_label_match():
    page = Page(
        "p", "http://x", "x", "Orders", [800, 600], [800, 600],
        [
            Element(1, "link", "Contact Us", "Orders and Returns", node_id="n1"),
            Element(2, "button", "Continue", "Orders and Returns", node_id="n2"),
            Element(3, "link", "Orders and Returns", "footer", node_id="n3"),
        ],
    )
    out = find_text_data(SurfaceState("web-1", "web", "web"), page, "orders", 5)
    assert out["matches"][0]["text"] == "Orders and Returns"
    assert not [item for item in out["matches"] if item["text"] in {"Contact Us", "Continue"}]
    weak_page = Page(
        "p", "http://x", "x", "Orders", [800, 600], [800, 600],
        [Element(1, "link", "Contact Us", "Orders and Returns", node_id="n1")],
    )
    weak_only = find_text_data(SurfaceState("web-1", "web", "web"), weak_page, "orders", 5)
    assert weak_only["status"] == "near_matches"
    assert weak_only["matches"] and "next_call" not in weak_only


def test_sql_translation_escapes_contains_literals():
    collection = orders_collection()
    sql, _plan = translate_plan_to_sql(
        collection,
        handle="C1",
        where=[{"column": "Date", "op": "contains", "value": "' OR 1=1 --"}],
        group_by=["month(Date)"],
        measures=[{"sum": "Order Total"}],
    )
    assert "'' OR 1=1 --" in sql
    out = execute_sql(collection, sql, handle="C1", title="My Orders")
    assert out["rows"] == []


def test_small_profile_hides_run_and_full_profile_exposes_find():
    small = SyncMCP(extra_args=("--profile", "small", "--no-desktop"))
    full = SyncMCP(extra_args=("--profile", "full", "--no-desktop"))
    try:
        small.start(); full.start()
        import asyncio
        small_listing = asyncio.run_coroutine_threadsafe(small.session.list_tools(), small.loop).result(timeout=10)
        full_listing = asyncio.run_coroutine_threadsafe(full.session.list_tools(), full.loop).result(timeout=10)
        small_names = sorted(tool.name for tool in small_listing.tools)
        full_names = sorted(tool.name for tool in full_listing.tools)
        assert "run" not in small_names
        assert "find" in small_names
        assert "run" in full_names and "find" in full_names
    finally:
        small.close(); full.close()


def test_open_receipts_include_real_heading_and_all_grid_headers(web_core, fixture_server):  # noqa: F811
    for detail in ("compact", "full"):
        out = web_core.open(f"{fixture_server}/collection_aria_grid.html", detail=detail)
        assert "error" not in out, out
        data = out["data"]
        assert (data["title"] if detail == "compact" else data["identity"]["title"]) == "ARIA grid"
        assert data["heading"] == "People"
        assert data["collection"]["headers"] == ["Name", "Selected", "Open"]


def test_open_receipt_admin_grid_headers_extend_beyond_the_first_five(web_core, fixture_server):  # noqa: F811
    out = web_core.open(f"{fixture_server}/collection_admin_grid.html", detail="compact")
    assert "error" not in out, out
    headers = out["data"]["collection"]["headers"]
    assert len(headers) > 5
    assert headers[-1] == "Action"


def test_open_receipt_unnamed_headers_do_not_use_synthetic_column_ids(web_core, fixture_server):  # noqa: F811
    out = web_core.open(f"{fixture_server}/collection_unnamed_headers.html", detail="full")
    assert "error" not in out, out
    headers = out["data"]["collection"]["headers"]
    assert headers == ["***", "Identifier"]
    assert not {"c1", "c2", "c4"} & set(headers)


def test_receipt_label_count_character_and_heading_caps():
    columns = [{"id": f"h{index}", "label": f"H{index}"} for index in range(1, 14)]
    collection = Collection("table-1", "table", "T", columns)
    assert receipt_headers(collection) == [f"H{index}" for index in range(1, 13)]

    long_header = "x" * 70
    assert receipt_label(long_header, 48) == "x" * 45 + "..."
    capped = bounded_receipt_labels(["x" * 60, "y" * 60, "z" * 60, "w" * 60, "v" * 60], 12, 160)
    assert capped == ["x" * 45 + "...", "y" * 45 + "...", "z" * 45 + "...", "w" * 13 + "..."]
    assert sum(len(label) for label in capped) == 160

    heading = receipt_label("heading " * 20, 80)
    assert len(heading) == 80 and heading.endswith("...")

    class HeadingAdapter:
        name = "web"
        capabilities = {}
        capability_notes = {}

        def list_surfaces(self):
            return []

        def extract(self, surface):
            return page

        def arrival_heading(self, surface):
            return "heading " * 20

        def close(self):
            return None

    page = Page("p", "http://x", "x", "T", [800, 600], [800, 600], [])
    core = GrounderCore(HeadingAdapter())
    try:
        arrival = core._arrival_location(SurfaceState("web-1", "web", "web"), page, [])
    finally:
        core.close()
    assert len(arrival["heading"]) == 80 and arrival["heading"].endswith("...")

    breadcrumb = bounded_receipt_labels(["x" * 60, "y" * 60, "z" * 60], 6, 100)
    assert breadcrumb == ["x" * 45 + "...", "y" * 45 + "...", "z..."]
    assert sum(len(label) for label in breadcrumb) == 100


def test_receipt_headers_are_omitted_for_lists_cards_and_unlabeled_tables():
    assert receipt_headers(Collection("cards-1", "cards", "Cards")) == []
    assert receipt_headers(Collection("list-1", "list", "List")) == []
    unlabeled = Collection("table-1", "table", "T", [{"id": "c1", "label": "", "unnamed": True}])
    assert receipt_headers(unlabeled) == []
    assert "headers" not in slim_collection({"kind": "cards", "fields": [], "headers": []})


def test_open_waits_for_network_backed_grid_rows_before_receipt(fixture_server, web_core):  # noqa: F811
    out = web_core.open(f"{fixture_server}/open_delayed_grid.html", detail="compact")["data"]
    assert out["status"] == "arrived"
    collection = out["collection"]
    assert collection["state"] == "loaded"
    assert collection["visible"] == 2
    assert collection["first_rows"][0]["cells"]["Order"] == "000000230"


def test_open_resolves_root_relative_href_against_current_surface(fixture_server, web_core):  # noqa: F811
    web_core.open(f"{fixture_server}/collection_products.html", detail="compact")
    envelope = web_core.open("/collection_reviews.html", detail="compact")
    out = envelope["data"]
    assert out["status"] == "arrived"
    assert out["url"].endswith("/collection_reviews.html")


def test_destination_leaf_token_inside_parent_slug_is_not_arrival():
    from grounder_tool.server.navigation_model import parse_destination, verify_destination

    destination = parse_destination({"path": ["Women", "Shoes"], "kind": "category"})
    rows = [Row("r1", cells=[Cell("title", "Example")])]
    collection = Collection("cards-1", "cards", "Products", rows=rows, coverage={"seen": 1, "total": 1, "complete": True})
    page = Page("p1", "http://shop.example/clothing-shoes-jewelry.html", "shop", "Shop", [800, 600], [800, 600], [], collections=[collection])
    assert verify_destination(page, destination, [], None).arrived is False
    page.url = "http://shop.example/women/shoes.html"
    assert verify_destination(page, destination, [], None).arrived is True


def test_navigation_trigger_button_is_structural_edge():
    from grounder_tool.server.semantic import navigation_edges

    page = Page(
        "p1", "uia://Settings", "Settings", "Settings", [800, 600], [800, 600],
        [Element(id=1, role="button", text="Open Navigation", node_id="nav-trigger", in_viewport=True, enabled=True)],
    )
    edges = navigation_edges(page)
    assert len(edges) == 1
    assert edges[0].label == "Open Navigation"
    assert edges[0].kind == "menu"


def test_web_menu_button_keeps_mainline_navigation_edges():
    from grounder_tool.server.semantic import navigation_edges

    page = Page(
        "p1", "https://shop.example/", "shop", "Shop", [800, 600], [800, 600],
        [
            Element(id=1, role="button", text="Menu", tag="button", node_id="menu-button", in_viewport=True, enabled=True),
            Element(id=2, role="link", text="Menu", tag="a", node_id="menu-link", href="/menu", in_viewport=True, enabled=True),
        ],
    )
    edges = navigation_edges(page)
    assert [(edge.element_id, edge.label, edge.kind) for edge in edges] == [(2, "Menu", "link")]


def test_native_destination_location_label_verifies_after_edge_activation():
    from grounder_tool.server.navigation_model import parse_destination, verify_destination
    from grounder_tool.server.semantic import NavigationEdge, canonical_label

    destination = parse_destination("Bluetooth & devices")
    target = canonical_label(destination.final)
    edge = NavigationEdge(
        element_id=1,
        node_id="nav-item",
        label="Bluetooth & devices",
        canonical=target,
        role="option",
        tag="listitem",
        parent_path=(),
        kind="option",
    )
    base = [
        Element(id=1, role="option", text="Bluetooth & devices", node_id="nav-item"),
        Element(id=2, role="text", text="Bluetooth & devices", node_id="page-heading"),
    ]
    page = Page("p1", "uia://Settings", "Settings", "Settings", [800, 600], [800, 600], list(base))
    arrival = verify_destination(page, destination, [edge], edge)
    assert arrival.arrived is True
    assert arrival.partial is True
    assert "destination location label" in arrival.evidence

    page.elements = [base[0]]
    assert verify_destination(page, destination, [edge], edge).arrived is False

    page.elements = list(base)
    page.url = "https://settings.example/"
    assert verify_destination(page, destination, [edge], edge).arrived is False


def test_small_complete_collection_open_receipt_carries_rows_and_needs_no_read(fixture_server, web_core):  # noqa: F811
    envelope = web_core.open(f"{fixture_server}/collection_reviews.html", detail="compact")
    out = envelope["data"]
    assert out["status"] == "arrived"
    collection = out.get("collection") or {}
    if collection.get("state") == "loaded" and collection.get("coverage", {}).get("complete") is True and len(collection.get("first_rows") or []) == collection.get("visible"):
        assert out.get("next") is None
        assert len(collection["first_rows"]) > 2


def test_sql_accepts_exact_hyphenated_collection_identifier_as_safe_view():
    collection = orders_collection()
    collection.id = "table-2"
    out = execute_sql(collection, "SELECT COUNT(*) FROM table-2", handle="C1", title="My Orders")
    assert out["row_count"] == 1
    assert out["rows"][0][0] == 10
    assert "table_2" in out["sql"]["tables"]
    assert out["interpreted_as"][0]["interpreted_as"] == "table_2"


def test_sql_collection_identifier_rewrite_does_not_touch_quoted_literals():
    collection = orders_collection()
    collection.id = "table-2"
    out = execute_sql(
        collection,
        "SELECT COUNT(*) FROM table-2 WHERE 'table-2' <> 'table_2'",
        handle="C1",
        title="My Orders",
    )
    assert out["rows"][0][0] == 10
    assert out["interpreted_as"][0]["interpreted_as"] == "table_2"
    untouched = execute_sql(
        collection,
        "SELECT COUNT(*) FROM my_orders WHERE 'table-2' <> 'table_2'",
        handle="C1",
        title="My Orders",
    )
    assert untouched["rows"][0][0] == 10
    assert "interpreted_as" not in untouched


def test_active_filter_remove_control_can_be_identified_by_href_and_stripped_generically():
    from grounder_tool.server.semantic import active_view_state

    row = Row(
        "r1",
        cells=[Cell("label", "Price"), Cell("value", "$0.00 - $25.00 Remove This Item")],
        actions=[7],
    )
    collection = Collection("active-1", "table", "Active filters", rows=[row])
    page = Page(
        "p1", "http://shop.example/cat", "shop", "Category", [800, 600], [800, 600],
        [Element(7, "link", "Remove This Item", href="/cat?price=clear")], collections=[collection],
    )
    filters, _sorts = active_view_state(page)
    assert "Price: $0.00 - $25.00" in filters

    href_only = Element(8, "link", "", href="/search?remove-filter=price")
    row.actions = [8]
    page.elements = [href_only]
    filters, _sorts = active_view_state(page)
    assert "Price: $0.00 - $25.00" in filters


def test_open_waits_when_loading_indicator_precedes_the_grid_markup(fixture_server, web_core):  # noqa: F811
    out = web_core.open(f"{fixture_server}/open_shell_delayed_grid.html", detail="compact")["data"]
    assert out["status"] == "arrived"
    collection = out["collection"]
    assert collection["state"] == "loaded"
    assert collection["visible"] == 1
    assert collection["first_rows"][0]["cells"]["Order"] == "000000230"


def test_native_open_expands_navigation_trigger_before_selecting_destination():
    from grounder_tool.server.navigation import DestinationNavigator
    from grounder_tool.server.navigation_model import ViewRequest, parse_destination
    from grounder_tool.server.refs import SurfaceState
    from grounder_tool.server.safety import SafetyPolicy

    state = SurfaceState("uia-1", "uia", "desktop.window")
    stage = {"name": "collapsed"}
    calls = []

    def element(identifier, role, text, node_id, selected=None):
        return Element(id=identifier, role=role, text=text, node_id=node_id, selected=selected, in_viewport=True, enabled=True)

    def page_for(stage_name):
        if stage_name == "collapsed":
            elements = [element(1, "button", "Open Navigation", "trigger")]
        elif stage_name == "expanded":
            elements = [
                element(1, "button", "Close Navigation", "trigger"),
                element(2, "option", "Bluetooth & devices", "target", selected=False),
            ]
        else:
            elements = [
                element(1, "button", "Open Navigation", "trigger"),
                element(3, "text", "Bluetooth & devices", "heading"),
            ]
        return Page("p1", "uia://Settings", "Settings", "Settings", [800, 600], [800, 600], elements)

    class Adapter:
        capabilities = {"click": True, "select": True}

        def resolve(self, surface, node_id):
            return {"enabled": True}

    def dispatch(_state, action, node_id):
        calls.append((action["op"], node_id))
        if node_id == "trigger":
            stage["name"] = "expanded" if stage["name"] == "collapsed" else "collapsed"
        elif node_id == "target":
            stage["name"] = "arrived"
        return {}

    navigator = DestinationNavigator(
        extract=lambda _state: page_for(stage["name"]),
        adapter_for=lambda _state: Adapter(),
        safety_policy=SafetyPolicy.default(),
        allowed_schemes=set(),
        dispatch_action=dispatch,
    )
    result = navigator.navigate(state, parse_destination("Bluetooth & devices"), ViewRequest())
    assert result.status == "arrived"
    assert calls == [("click", "trigger"), ("select", "target")]
