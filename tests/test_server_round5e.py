"""Round 5e no-dead-end coverage for SQL, row actions, stale refs, and done coercion."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.completion import lenient_answer_value, validate_answer_schema


class StaticAdapter:
    name = "web"
    capabilities = {"extract": True, "click": True, "fill": True}
    capability_notes: dict[str, str] = {}

    def __init__(self, page: Page):
        self.page = page
        self.dispatched: list[tuple[dict[str, Any], str | None]] = []

    def list_surfaces(self):
        return [{"id": "web-1", "kind": "browser", "title": self.page.title, "url": self.page.url, "active": True}]

    def supported_operations(self):
        return sorted(self.capabilities)

    def open(self, target: str, disposition: str = "current") -> str:
        return "web-1"

    def extract(self, surface: str) -> Page:
        return deepcopy(self.page)

    def body_text(self, surface: str) -> str:
        return "\n".join(element.text for element in self.page.elements)

    def screenshot(self, surface: str):
        return b"", {"viewport": [800, 600]}

    def resolve(self, surface: str, node_id: str):
        element = next((item for item in self.page.elements if item.node_id == node_id), None)
        if element is None:
            return None
        return {"exists": True, "enabled": element.enabled, "modal_owner": True, "href": element.href, "text": element.text}

    def dispatch(self, surface: str, action: dict[str, Any], node_id: str | None = None):
        self.dispatched.append((dict(action), node_id))
        return {"ok": True}

    def close(self) -> None:
        return None


def product_page(collection_label: str = "Products") -> Page:
    buttons = [
        Element(1, "button", "Add to Cart", context="Chair", tag="button", node_id="n1"),
        Element(2, "button", "Add to Cart", context="Table", tag="button", node_id="n2"),
    ]
    rows = [
        Row("chair", cells=[Cell("Title", "Chair"), Cell("Price", "99", 99), Cell("Rating", "4.8", 4.8)], actions=[1]),
        Row("table", cells=[Cell("Title", "Table"), Cell("Price", "120", 120), Cell("Rating", "4.1", 4.1)], actions=[2]),
    ]
    collection = Collection(id="C1", kind="table", label=collection_label, rows=rows)
    return Page(page_id="p", url="http://shop.example/category", site="shop", title="Products", viewport=[800, 600], doc_size=[800, 1200], elements=buttons, collections=[collection])


def orders_page() -> Page:
    rows = [
        Row("o1", cells=[Cell("Order", "100"), Cell("Status", "cancelled"), Cell("Order Date", "2024-01-02")]),
        Row("o2", cells=[Cell("Order", "101"), Cell("Status", "cancelled"), Cell("Order Date", "2024-02-03")]),
    ]
    collection = Collection(id="C1", kind="table", label="Order History", rows=rows)
    return Page(page_id="orders", url="http://shop.example/orders", site="shop", title="My Orders", viewport=[800, 600], doc_size=[800, 1200], elements=[], collections=[collection])


def core_for(page: Page) -> tuple[GrounderCore, StaticAdapter]:
    adapter = StaticAdapter(page)
    core = GrounderCore(adapter)
    snap = core.snapshot()
    assert "error" not in snap, snap
    return core, adapter


def test_sql_invented_table_names_resolve_to_the_one_collection_with_notes():
    core, _adapter = core_for(product_page("Product Showcase"))
    sql = "SELECT * FROM Products WHERE Price BETWEEN 50 AND 129.99 ORDER BY Rating DESC LIMIT 1"
    out = core.read_rows("C1", sql=sql)
    assert "error" not in out, out
    assert out["data"]["row_count"] == 1
    assert any(note["field"] == "sql.table" and note["given"] == "Products" for note in out["data"]["interpreted_as"])

    sql = "SELECT title, price, rating FROM product_showcases WHERE price BETWEEN 50 AND 129.99 ORDER BY rating DESC LIMIT 1"
    out = core.read_rows("C1", sql=sql)
    assert "error" not in out, out
    assert out["data"]["row_count"] == 1
    assert any(note["given"] == "product_showcases" for note in out["data"]["interpreted_as"])


def test_unknown_collection_and_missing_date_column_resolve_from_sql_with_notes():
    core, _adapter = core_for(orders_page())
    sql = "SELECT MAX(date) AS latest_date FROM Orders WHERE status = 'cancelled'"
    out = core.read_rows("Orders", sql=sql, scope="traverse")
    assert "error" not in out, out
    assert out["data"]["rows"] == [["2024-02-03"]]
    assert "normalized_plan" not in out
    notes = out["data"].get("interpreted_as", [])
    assert any(note["field"] == "collection" for note in notes)
    assert any(note["field"] == "sql.column" and note["given"] == "date" for note in notes)


def test_sql_cte_names_are_not_rewritten_but_invented_base_tables_are():
    core, _adapter = core_for(orders_page())
    sql = "WITH latest AS (SELECT MAX(order_date) AS d FROM Orders) SELECT d FROM latest"
    out = core.read_rows("Order History", sql=sql)
    assert "error" not in out, out
    assert out["data"]["rows"] == [["2024-02-03"]]
    notes = out["data"]["interpreted_as"]
    assert [note["given"] for note in notes if note["field"] == "sql.table"] == ["Orders"]


def test_structured_unknown_column_reports_nearest_columns_and_visible_facet():
    page = product_page()
    page.elements.append(Element(3, "checkbox", "12", context="Capacity", tag="input", node_id="capacity12"))
    core, _adapter = core_for(page)
    out = core.read_rows("Products", where=[{"column": "capacity", "op": "ge", "value": 12}])
    assert "error" in out
    error = out["error"]
    assert error["code"] == "unknown_column"
    assert error["recovery"]["nearest_columns"]
    assert error["recovery"]["visible_filter"]["present"] is True
    assert error["recovery"]["visible_filter"]["controls"]
    assert error["corrected_call"] or error["recovery"].get("corrected_call")


def test_row_scoped_action_ref_product_ref_and_clear_verb_interpret_to_clicks():
    core, adapter = core_for(product_page())
    for action in (
        {"op": "click", "ref": "C1_row_1:btn_add_to_cart"},
        {"op": "add_to_cart", "product_ref": "C1_row_1"},
        {"op": "click", "row": 1, "collection": "C1", "label": "Add to Cart"},
    ):
        out = core.act(action)
        assert "error" not in out, out
        assert out["data"]["normalized_action"]["ref"].endswith(":n1")
        assert out["data"]["interpreted_as"][0]["row"]["row"] == 1

    page = product_page()
    page.elements.append(Element(4, "button", "Clear Shopping Cart", tag="button", node_id="clear"))
    core, adapter = core_for(page)
    out = core.act({"collection": "Cart", "op": "clear"})
    assert "error" not in out, out
    assert adapter.dispatched[-1][1] == "clear"
    assert "verb" in out["data"]["interpreted_as"][0]["reason"] or "control" in out["data"]["interpreted_as"][0]["reason"]


def test_missing_row_scoped_control_returns_actual_controls_and_copyable_calls():
    core, _adapter = core_for(product_page())
    out = core.act({"op": "add_to_cart", "product_ref": "C1_row_9"})
    assert "error" in out
    assert out["error"]["code"] == "invalid_argument"

    out = core.act({"op": "remove", "product_ref": "C1_row_1"})
    assert "error" in out
    recovery = out["error"]["recovery"]
    assert recovery["row"]["row"] == 1
    assert recovery["available_controls"][0]["act_call"]["arguments"]["action"]["ref"].endswith(":n1")


def test_recorded_identity_rebinds_stale_ref_after_href_revision_change():
    core, adapter = core_for(product_page())
    snap = core.snapshot()
    ref = next(item["ref"] for item in snap["data"]["collections"][0]["sample_row"]["actions"] if item["label"] == "Add to Cart")
    adapter.page.elements[0].href = "/cart?product=chair"
    adapter.page.elements[0].context = "Category product"
    out = core.act({"op": "click", "ref": ref})
    assert "error" not in out, out
    assert adapter.dispatched[-1][1] == "n1"
    assert out["data"]["resolution"]["identity_match"] == "recorded_visible_identity"


def test_stale_row_control_never_rebinds_to_a_different_item():
    page = product_page()
    page.elements[0].href = "/checkout/cart/add"
    core, adapter = core_for(page)
    snap = core.snapshot()
    ref = next(item["ref"] for item in snap["data"]["collections"][0]["sample_row"]["actions"] if item["label"] == "Add to Cart")
    lamp = Row("lamp", cells=[Cell("Title", "Lamp"), Cell("Price", "35", 35), Cell("Rating", "4.0", 4.0)], actions=[1])
    adapter.page.collections[0].rows = [lamp]
    adapter.page.elements = [Element(1, "button", "Add to Cart", context="Lamp", tag="button", href="/checkout/cart/add", node_id="n9")]
    out = core.act({"op": "click", "ref": ref})
    assert "error" in out, out
    assert not adapter.dispatched


def test_recorded_identity_rebinds_same_label_and_href_after_context_change():
    page = product_page()
    page.elements.append(Element(5, "link", "View details", context="old parent", tag="a", href="/details/chair", node_id="details"))
    core, adapter = core_for(page)
    ref = f"web-1:r{core.states['web-1'].revision}:details"
    adapter.page.elements[-1].context = "new parent"
    out = core.act({"op": "click", "ref": ref})
    assert "error" not in out, out
    assert adapter.dispatched[-1][1] == "details"
    assert out["data"]["resolution"]["identity_match"] == "recorded_visible_identity"


def retrieval_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["task_type", "status", "retrieved_data"],
        "properties": {
            "task_type": {"type": "string", "enum": ["RETRIEVE"]},
            "status": {"type": "string", "enum": ["SUCCESS", "FAILURE"]},
            "retrieved_data": {"type": "array", "items": {"type": "string"}},
            "error_details": {"type": ["string", "null"]},
        },
    }


def navigation_schema() -> dict[str, Any]:
    schema = retrieval_schema()
    schema["properties"] = dict(schema["properties"])
    schema["properties"]["task_type"] = {"type": "string", "enum": ["NAVIGATE"]}
    schema["properties"]["retrieved_data"] = {"type": "null"}
    return schema


def test_done_leniency_never_rewrites_the_task_type_or_drops_the_answer():
    for schema in (retrieval_schema(), navigation_schema()):
        given = {"task_type": "MUTATE", "status": "SUCCESS", "retrieved_data": ["kept"], "error_details": None}
        value, notes = lenient_answer_value(given, schema)
        assert value == given and notes == []
        assert any(item["path"] == "$.task_type" for item in validate_answer_schema(value, schema)[1])


def test_done_leniency_converts_values_to_the_schema_type():
    value, _notes = lenient_answer_value(
        {"task_type": "RETRIEVE", "status": "SUCCESS", "retrieved_data": [42], "error_details": ""},
        retrieval_schema(),
    )
    value, errors, corrected = validate_answer_schema(value, retrieval_schema())
    assert not errors
    assert corrected is True
    assert value["retrieved_data"] == ["42"]


def test_sql_collection_ambiguity_returns_candidates_instead_of_guessing():
    first = Collection(id="C1", kind="table", label="Products", rows=[Row("a", cells=[Cell("Title", "A")])])
    second = Collection(id="C2", kind="table", label="Products", rows=[Row("b", cells=[Cell("Title", "B")])])
    page = Page(page_id="p", url="http://shop.example/", site="shop", title="Products", viewport=[800, 600], doc_size=[800, 600], elements=[], collections=[first, second])
    core, _adapter = core_for(page)
    out = core.read_rows("Inventory", sql="SELECT * FROM Products")
    assert "error" in out
    assert out["error"]["code"] in {"ambiguous_collection", "unknown_collection"}
    payload = out["error"].get("recovery", {})
    candidates = payload.get("candidates") or payload.get("available_collections") or (out["error"].get("valid_options") or {}).get("collections")
    assert candidates
    assert out["error"]["corrected_call"]["tool"] == "read_rows"


def test_sql_unknown_column_without_clear_match_lists_schema_and_nearest_columns():
    core, _adapter = core_for(product_page())
    out = core.read_rows("C1", sql="SELECT capacity FROM Products")
    assert "error" in out
    assert out["error"]["code"] == "invalid_sql"
    recovery = out["error"]["recovery"]
    assert recovery["missing_column"] == "capacity"
    assert recovery["columns"]
    assert recovery["nearest_columns"]
    assert recovery["corrected_call"]["tool"] == "read_rows"


def test_blank_control_labels_cannot_match_or_be_suggested_by_word():
    for label in ("", "  ", "…", "(42)"):
        page = product_page()
        page.elements = [Element(4, "button", label, tag="button", node_id="blank")]
        page.collections = []
        core, adapter = core_for(page)
        out = core.act({"op": "waait"})
        assert not adapter.dispatched
        error = out["error"]
        assert error["code"] == "unknown_control"
        assert not error["recovery"].get("corrected_call")
        assert not error["recovery"].get("available_controls")


def test_empty_control_does_not_make_a_valid_substring_match_ambiguous():
    page = product_page()
    page.elements = [
        Element(4, "button", "", tag="button", node_id="blank"),
        Element(5, "button", "Checkout", tag="button", node_id="checkout"),
    ]
    page.collections = []
    core, adapter = core_for(page)
    out = core.act({"op": "check"})
    assert "error" not in out
    assert [node for _, node in adapter.dispatched] == ["checkout"]


def test_named_control_miss_cannot_fall_back_to_clicking_the_row():
    page = product_page()
    page.elements[0].text = ""
    core, adapter = core_for(page)
    row = {"op": "click", "row": 1, "collection": "C1"}
    assert core.act({**row, "label": "Remove"})["error"]["code"] == "unknown_control"
    assert core.act({"op": "click", "ref": "C1_row_1:Remove"})["error"]["code"] == "unknown_control"
    assert not adapter.dispatched
    assert "error" not in core.act(row)
    assert [node for _, node in adapter.dispatched] == ["n1"]
