"""Zero-quota naive-caller check for Playwright-style argument variants.

This is deliberately not a model benchmark: it simulates the first shapes agents repeatedly guessed in
explore128 and sends those exact shapes through the current server. Positive variants should execute or be
interpreted with a receipt; semantic negatives must remain rejected with structured recovery.
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.web import WebAdapter
from tests.test_server_round5e import StaticAdapter, orders_page, product_page
from tests.test_server_snapshot_first import NavigationHandler

REPO = Path(__file__).resolve().parents[1]
DEFAULT_OUT = REPO / "runs" / "tool-v2" / "naive-caller.json"


def _classification(out: dict[str, Any]) -> str:
    error = out.get("error")
    data = out.get("data") if isinstance(out.get("data"), dict) else {}
    if not error and data.get("acknowledged") is False and (data.get("corrected_call") or (data.get("check") or {}).get("issues")):
        return "helpful-error"  # a blocked done receipt: not submitted, with the fix to apply
    if not error:
        normalized = out.get("normalized_plan") or {}
        action = (out.get("data") or {}).get("normalized_action")
        interpreted = bool(normalized.get("interpreted_as") or (out.get("data") or {}).get("interpreted_as") or action)
        return "interpreted" if interpreted else "accepted"
    if error.get("corrected_call") or error.get("valid_options") or error.get("candidates") or error.get("alternatives"):
        return "helpful-error"
    return "dead-end"


def run_checks() -> dict[str, Any]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), NavigationHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    core = GrounderCore(WebAdapter(headless=True, settle_ms=20))
    rows: list[dict[str, Any]] = []

    def record(name: str, positive: bool, fn: Callable[[], dict[str, Any]]) -> None:
        out = fn()
        rows.append({
            "name": name,
            "positive": positive,
            "classification": _classification(out),
            "code": (out.get("error") or {}).get("code", ""),
            "detail": (out.get("error") or {}).get("detail", "")[:240],
        })

    try:
        assert "error" not in core.open(f"{base}/")
        assert "error" not in core.open("Beauty & Personal Care > Skin Care")

        _collection_and_view_shape_checks(record, core)
        assert "error" not in core.open(f"{base}/")
        record("open partial nested destination", True, lambda: core.open("Furniture > Accent"))
        assert "error" not in core.open(f"{base}/")
        assert "error" not in core.open("Beauty & Personal Care > Skin Care")

        record("conflicting operators stay rejected", False, lambda: core.read_rows("Products", where=[{"column": "Price", "op": "ge", "operator": "lt", "value": 10}]))
        record("conflicting embedded operator stays rejected", False, lambda: core.read_rows("Products", where=[{"column": "Price", "op": "eq", "value": "<20"}]))
        record("meaningful unknown key stays rejected", False, lambda: core.read_rows("Products", where=[{"column": "Price", "op": "ge", "value": 10, "approximate": True}]))

        assert "error" not in core.open(f"{base}/options")
        record("input alias", True, lambda: core.act({"op": "fill", "fields": [{"name": "From", "text": "01/01/2024"}]}))
        record("single fill alias shape", True, lambda: core.act({"fill": {"ref": _first_control(core, "To"), "value": "x"}}))
        record("press Enter alias", True, lambda: core.act({"op": "press", "key": "Enter"}))
        record("type submit flag", True, lambda: core.act({"op": "type", "ref": _first_control(core, "Period"), "text": "x", "submit": True}))
        record("coordinate click gets structured refusal", False, lambda: core.act({"op": "click_at", "x": 100, "y": 100}))

        host_answer = {"task_type": "RETRIEVE", "status": "SUCCESS", "retrieved_data": ["x"], "error_details": None}
        record("WebArena host done shape", True, lambda: core.done({"answered": host_answer}))

        _round5e_row_sql_checks(record)
        _round5e_stale_ref_check(record)
        _round5e_done_checks(record, core)

    finally:
        core.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    positive = [row for row in rows if row["positive"]]
    negative = [row for row in rows if not row["positive"]]
    accepted = sum(row["classification"] in {"accepted", "interpreted"} for row in positive)
    negative_safe = sum(row["classification"] == "helpful-error" for row in negative)
    return {
        "positive_variants": len(positive),
        "positive_accepted_or_interpreted": accepted,
        "positive_acceptance_rate": accepted / len(positive) if positive else 0,
        "negative_variants": len(negative),
        "negative_helpful_rejections": negative_safe,
        "dead_end_count": sum(row["classification"] == "dead-end" for row in rows),
        "rows": rows,
    }


def _collection_and_view_shape_checks(record: Callable[[str, bool, Callable[[], dict[str, Any]]], None], core: GrounderCore) -> None:
    for name, collection in (
        ("collection visible title", "Products"),
        ("collection composite title", "Skin Care / Products"),
        ("collection unique kind", "table"),
    ):
        record(name, True, lambda collection=collection: core.read_rows(collection, columns=["Name"], limit=1))
    record("operator >= alias", True, lambda: core.read_rows("Products", where=[{"column": "Price", "operator": ">=", "value": 10}], limit=1))
    record("operator gte alias", True, lambda: core.read_rows("Products", where=[{"column": "Price", "op": "gte", "value": 10}], limit=1))
    record("operator at_least alias", True, lambda: core.read_rows("Products", where=[{"column": "Price", "op": "at_least", "value": 10}], limit=1))
    record("operator lte alias", True, lambda: core.read_rows("Products", where=[{"column": "Price", "op": "lte", "value": 20}], limit=1))
    record("count with fn/as and column", True, lambda: core.read_rows("Products", group_by=["Name"], measures=[{"fn": "count", "field": "Name", "as": "n"}]))
    record("scope all alias", True, lambda: core.read_rows("Products", columns=["Name"], scope="all", limit=1))
    record("max_pages clamp", True, lambda: core.read_rows("Products", columns=["Name"], max_pages=200, limit=1))
    record("harmless annotation ignored", True, lambda: core.read_rows("Products", where=[{"column": "Price", "op": "ge", "value": 10, "note": "agent comment"}], limit=1))
    record("visible collection expansion root", True, lambda: core.snapshot(root="Skin Care / Products", budget=500))
    record("open filter lt alias", True, lambda: core.open("Skin Care", view={"filters": [{"field": "price", "operator": "lt", "value": 20}]}))
    record("open filter lte alias", True, lambda: core.open("Skin Care", view={"filters": [{"field": "price", "operator": "lte", "value": 20}]}))
    record("open natural dict filter", True, lambda: core.open("Skin Care", view={"filter": {"price": "<20"}}))
    record("open typed embedded operator", True, lambda: core.open("Skin Care", view={"filters": [{"field": "Price", "value": "<= 20"}]}))
    record("rows natural dict where", True, lambda: core.read_rows("Products", where={"price": {"lte": "20"}}, limit=1))
    record("rows natural sort object", True, lambda: core.read_rows("Products", columns="Name", sort={"Price": "desc"}, limit=1))
    record("rows SQL select aggregate", True, lambda: core.read_rows("Products", sql="SELECT COUNT(*) AS n, SUM(price) AS total FROM products"))
    record("rows Mongo range where", True, lambda: core.read_rows("Products", where={"Price": {"$gte": 10, "$lte": 15}}, limit=2))
    record("rows Mongo measure object", True, lambda: core.read_rows("Products", group_by=["Name"], measures=[{"sum": "Price"}]))
    record("rows SQL month grouping shape", True, lambda: core.read_rows("Products", group_by=["month(Name)"], measures=[{"sum": "Price"}]))
    record("find text across page", True, lambda: core.find_text("Price", k=5))
    record("SQL write gets schema recovery", False, lambda: core.read_rows("Products", sql="DELETE FROM products"))


def _round5e_row_sql_checks(record: Callable[[str, bool, Callable[[], dict[str, Any]]], None]) -> None:
    product_adapter = StaticAdapter(product_page("Product Showcase"))
    product_core = GrounderCore(product_adapter)
    assert "error" not in product_core.snapshot()
    record("row ref control suffix", True, lambda: product_core.act({"op": "click", "ref": "C1_row_1:btn_add_to_cart"}))
    record("add_to_cart verb product row", True, lambda: product_core.act({"op": "add_to_cart", "product_ref": "C1_row_1"}))
    record("row object plus label", True, lambda: product_core.act({"op": "click", "row": 1, "collection": "C1", "label": "Add to Cart"}))
    record("SQL invented product table", True, lambda: product_core.read_rows("C1", sql="SELECT * FROM Products WHERE Price BETWEEN 50 AND 129.99 ORDER BY Rating DESC LIMIT 1"))
    record("SQL invented showcase table", True, lambda: product_core.read_rows("C1", sql="SELECT title, price, rating FROM product_showcases WHERE price BETWEEN 50 AND 129.99 ORDER BY rating DESC LIMIT 1"))
    record("structured unknown facet column recovery", False, lambda: product_core.read_rows("Products", where=[{"column": "capacity", "op": "ge", "value": 12}]))
    missing_control = product_core.act({"op": "remove", "product_ref": "C1_row_1"})
    record("missing row control copyable recovery", False, lambda: missing_control)
    product_core.close()

    cart_page = product_page()
    cart_page.elements.append(type(cart_page.elements[0])(4, "button", "Clear Shopping Cart", tag="button", node_id="clear"))
    cart_adapter = StaticAdapter(cart_page)
    cart_core = GrounderCore(cart_adapter)
    assert "error" not in cart_core.snapshot()
    record("clear cart verb", True, lambda: cart_core.act({"collection": "Cart", "op": "clear"}))
    cart_core.close()

    order_adapter = StaticAdapter(orders_page())
    order_core = GrounderCore(order_adapter)
    assert "error" not in order_core.snapshot()
    record("unknown collection resolved from SQL", True, lambda: order_core.read_rows("Orders", sql="SELECT MAX(date) AS latest_date FROM Orders WHERE status = 'cancelled'", scope="traverse"))
    order_core.close()


def _round5e_stale_ref_check(record: Callable[[str, bool, Callable[[], dict[str, Any]]], None]) -> None:
    adapter = StaticAdapter(product_page())
    core = GrounderCore(adapter)
    snap = core.snapshot()
    ref = snap["data"]["collections"][0]["sample_row"]["actions"][0]["ref"]
    adapter.page.elements[0].href = "/cart?product=chair"
    adapter.page.elements[0].context = "Category product"
    record("stale ref recorded identity rebind", True, lambda: core.act({"op": "click", "ref": ref}))
    core.close()


def _round5e_done_checks(record: Callable[[str, bool, Callable[[], dict[str, Any]]], None], core: GrounderCore) -> None:
    base = {
        "type": "object",
        "required": ["task_type", "status", "retrieved_data"],
        "properties": {"task_type": {"type": "string", "enum": []}, "status": {"type": "string", "enum": ["SUCCESS", "FAILURE"]}},
    }
    retrieve_schema = json.loads(json.dumps(base))
    retrieve_schema["properties"]["task_type"]["enum"] = ["RETRIEVE"]
    retrieve_schema["properties"]["retrieved_data"] = {"type": "array", "items": {"type": "string"}}
    navigate_schema = json.loads(json.dumps(base))
    navigate_schema["properties"]["task_type"]["enum"] = ["NAVIGATE"]
    navigate_schema["properties"]["retrieved_data"] = {"type": "null"}
    record("done wrong task type is rejected, not rewritten", False, lambda: core.done({"answered": {"task_type": "MUTATE", "status": "SUCCESS", "retrieved_data": [None]}}, retrieve_schema))
    record("done forbidden retrieved data is rejected, not dropped", False, lambda: core.done({"answered": {"task_type": "NAVIGATE", "status": "SUCCESS", "retrieved_data": {"answer": "done"}}}, navigate_schema))


def _first_control(core: GrounderCore, label: str) -> str:
    snap = core.snapshot(text=label, budget=700)
    for control in (snap.get("data") or {}).get("other_controls") or []:
        if control.get("label") == label:
            return str(control["ref"])
    raise AssertionError(f"control {label!r} not found in {snap}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    result = run_checks()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in result.items() if key != "rows"}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
