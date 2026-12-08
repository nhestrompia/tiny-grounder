"""Live WebArena Round-5e smoke checks for row actions and forgiving SQL."""

from __future__ import annotations

import json
from pathlib import Path

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.web import WebAdapter

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "runs" / "tool-v2" / "round5e-live-checks.json"
STATE = REPO / "data" / "webarena" / "state-shopping.json"


def slim(out: dict) -> dict:
    data = out.get("data") or {}
    return {
        "error": out.get("error"),
        "revision": out.get("revision"),
        "status": data.get("status"),
        "url": data.get("url"),
        "title": data.get("title"),
        "normalized_action": data.get("normalized_action"),
        "interpreted_as": data.get("interpreted_as") or (out.get("normalized_plan") or {}).get("interpreted_as"),
        "rows": data.get("rows"),
        "columns": data.get("columns"),
        "row_count": data.get("row_count"),
        "sql": data.get("sql"),
        "target": data.get("target"),
    }


def main() -> int:
    policy = SafetyPolicy(rules=())
    core = GrounderCore(WebAdapter(headless=True, storage_state=str(STATE), settle_ms=100, safety_policy=policy))
    try:
        category = core.open("http://localhost:7770/clothing-shoes-jewelry/men.html")
        row_click = core.act({"op": "click", "ref": "C1_row_1:btn_add_to_cart"})
    finally:
        core.close()
    core = GrounderCore(WebAdapter(headless=True, storage_state=str(STATE), settle_ms=100, safety_policy=policy))
    try:
        orders_open = core.open("http://localhost:7770/sales/order/history/")
        orders_sql = core.read_rows(
            "Orders",
            sql="SELECT MAX(date) AS latest_date FROM customer_orders",
            scope="traverse",
            detail="full",
        )
    finally:
        core.close()
    receipts = {
        "category_open": slim(category),
        "row_scoped_add_to_cart": slim(row_click),
        "orders_open": slim(orders_open),
        "invented_table_sql": slim(orders_sql),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(receipts, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "row_scoped_add_to_cart": "error" if receipts.get("row_scoped_add_to_cart", {}).get("error") else "ok",
        "invented_table_sql": "error" if receipts.get("invented_table_sql", {}).get("error") else "ok",
        "out": str(OUT),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
