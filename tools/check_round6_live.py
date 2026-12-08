"""Live WebArena Round-6 checks for lossless structured evidence and population access."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import quote_plus, urljoin

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.web import WebAdapter

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "runs" / "tool-v2" / "round6-live-checks.json"
STATE = REPO / "data" / "webarena" / "state-shopping.json"
SHOP = "http://localhost:7770/"

BEFORE = {
    "wa-146-149": "Order item text ended at the 160-character cap; wa-149 showed only 'Color G' rather than 'Green-vines'.",
    "wa-21": "Customer Reviews rows existed but content cells ended at about 500 characters.",
    "wa-24": "The two-review tab yielded no usable Customer Reviews collection; read_rows returned unknown_collection.",
    "wa-26": "All 12 rows could be read, but decisive customer-service evidence was beyond the 500-character prefixes.",
    "wa-323": "Order Totals was an unknown collection; shipping and grand-total rows were unavailable.",
    "wa-279-282": "Catalog traversal was incomplete or slow (for example 240/5578 rows after 20 pages), and exact titles were capped at 160 characters.",
    "wa-386": "Ratings were exposed only as raw-scale numbers such as 3.25 rather than scale plus percent.",
}

REVIEW_URLS = {
    "wa-21": "http://localhost:7770/6s-wireless-headphones-over-ear-noise-canceling-hi-fi-bass-foldable-stereo-wireless-kid-headsets-earbuds-with-built-in-mic-micro-sd-tf-fm-for-iphone-samsung-ipad-pc-black-gold.html",
    "wa-24": "http://localhost:7770/haflinger-men-s-wool-felt-open-back-slippers-beige-550-peat-us-7.html",
    "wa-26": "http://localhost:7770/epson-workforce-wf-3620-wifi-direct-all-in-one-color-inkjet-printer-copier-scanner-amazon-dash-replenishment-ready.html",
}

CATALOG_QUERIES = {
    "wa-279": "sony",
    "wa-280": "anker",
    "wa-281": "\"oral b kids\"",
    "wa-282": "nike",
}


def make_core() -> GrounderCore:
    policy = SafetyPolicy(rules=())
    return GrounderCore(WebAdapter(headless=True, storage_state=str(STATE), settle_ms=100, safety_policy=policy))


def payload_size(out: dict) -> int:
    return len(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str))


def slim_read(out: dict, *, row_limit: int = 8) -> dict:
    data = out.get("data") or {}
    rows = data.get("rows") or []
    return {
        "error": out.get("error"),
        "rows": rows[:row_limit],
        "row_count_returned": len(rows),
        "row_keys": (data.get("row_keys") or [])[:row_limit],
        "coverage": data.get("coverage"),
        "output_chars": payload_size(out),
    }


def collection_names(snapshot: dict) -> list[str]:
    return [str(item.get("name") or "") for item in (snapshot.get("data") or {}).get("collections", [])]


def read_order_detail(core: GrounderCore, target: dict) -> dict:
    core.open(urljoin(SHOP, target["path"]))
    snapshot = core.snapshot(budget=1200)
    names = collection_names(snapshot)
    items = core.read_rows("Items Ordered", scope="visible", limit=20, detail="full")
    totals_name = next((name for name in names if name.endswith("Totals")), "")
    totals = core.read_rows(totals_name, scope="visible", limit=20, detail="full") if totals_name else {"error": "no totals collection"}
    item_rows = (items.get("data") or {}).get("rows") or []
    return {
        **target,
        "collections": names,
        "items": slim_read(items, row_limit=20),
        "totals_name": totals_name,
        "totals": slim_read(totals, row_limit=20),
        "max_product_chars": max((len(str(row[0])) for row in item_rows), default=0),
    }


def check_orders() -> dict:
    core = make_core()
    try:
        core.open(urljoin(SHOP, "sales/order/history/"))
        orders = core.read_rows("Orders", columns=["order", "date", "order-total", "status"], scope="traverse", limit=100, detail="full")
        data = orders.get("data") or {}
        rows = data.get("rows") or []
        keys = data.get("row_keys") or []
        wanted_ids = {175, 157, 173}
        targets = [
            {"order": row[0], "date": str(row[1]), "order_total": row[2], "status": str(row[3]), "path": key}
            for row, key in zip(rows, keys) if int(row[0]) in wanted_ids
        ]
        targets.sort(key=lambda item: [175, 157, 173].index(int(item["order"])))
        details = [read_order_detail(core, target) for target in targets]
        interesting = [d for d in details if re.search(r"frame|poster|plant", json.dumps(d["items"]["rows"]), re.I)]
        return {
            "before": {"wa-146-149": BEFORE["wa-146-149"], "wa-323": BEFORE["wa-323"]},
            "orders_population": slim_read(orders, row_limit=4),
            "target_order_count": len(targets),
            "details": details,
            "frame_or_plant_evidence": interesting,
        }
    finally:
        core.close()


def activate_reviews(core: GrounderCore, surface: str) -> dict:
    found = core.find_text("Reviews", k=8)
    matches = (found.get("data") or {}).get("matches") or []
    tab = next(
        (match for match in matches if match.get("type") == "control" and match.get("role") == "tab"),
        next((match for match in matches if match.get("type") == "control"), None),
    )
    if tab is None:
        return {"find_error": found.get("error") or "no Reviews control found"}
    click = core.act({"op": "click", "ref": tab["ref"]})
    if click.get("error"):
        return {"target": tab, "click_error": click["error"]}
    wait = core.wait_for(surface, {"text_present": "Customer Reviews"}, 8000)
    return {
        "target": {"text": tab.get("text"), "role": tab.get("role"), "ref": tab.get("ref")},
        "click_error": click.get("error"),
        "wait_matched": (wait.get("data") or {}).get("matched"),
        "wait_error": wait.get("error"),
    }


def check_review(task: str, url: str) -> dict:
    core = make_core()
    try:
        opened = core.open(url)
        activation = activate_reviews(core, opened["surface"])
        snapshot = core.snapshot(budget=1500)
        names = collection_names(snapshot)
        read = core.read_rows("Customer Reviews", scope="traverse", limit=30, detail="full") if "Customer Reviews" in names else {"error": "not extracted"}
        rows = (read.get("data") or {}).get("rows") or []
        return {
            "task": task,
            "before": BEFORE[task],
            "activation": activation,
            "collections": names,
            "reviews": slim_read(read, row_limit=30),
            "content_lengths": [len(str(row[-1])) for row in rows],
            "authors": [row[2] for row in rows if len(row) > 2],
            "rating_examples": [row[1] for row in rows[:3] if len(row) > 1],
        }
    finally:
        core.close()


def catalog_receipt(task: str, query: str) -> dict:
    core = make_core()
    try:
        url = urljoin(SHOP, "catalogsearch/result/?q=" + quote_plus(query) + "&product_list_limit=36")
        core.open(url)
        snapshot = core.snapshot(budget=1000)
        names = collection_names(snapshot)
        name = names[0] if names else "Search Results"
        rows = core.read_rows(name, columns=["title", "price"], scope="traverse", limit=250, detail="full")
        aggregates = core.read_rows(name, measures=[("min", "price"), ("max", "price"), "count_rows"], scope="traverse", detail="full")
        items = (rows.get("data") or {}).get("rows") or []
        titles = sorted((str(row[0]) for row in items), key=len, reverse=True)
        return {
            "task": task,
            "query": query,
            "collection": name,
            "rows_read": slim_read(rows, row_limit=5),
            "aggregates": slim_read(aggregates, row_limit=5),
            "longest_titles": [{"chars": len(title), "title": title} for title in titles[:4]],
            "titles_over_160_chars": sum(len(title) > 160 for title in titles),
        }
    finally:
        core.close()


def check_catalog() -> dict:
    return {
        "before": BEFORE["wa-279-282"],
        "tasks": {task: catalog_receipt(task, query) for task, query in CATALOG_QUERIES.items()},
    }


def check_rating() -> dict:
    core = make_core()
    try:
        query = "Ugreen lightning to 3.5mm cable"
        core.open(urljoin(SHOP, "catalogsearch/result/?q=" + quote_plus(query)))
        name = f"Search results for: '{query}' / Products"
        read = core.read_rows(name, columns=["title", "price", "rating"], scope="visible", limit=5, detail="full")
        rows = (read.get("data") or {}).get("rows") or []
        exact = next((row for row in rows if str(row[0]).startswith("UGREEN Lightning to 3.5mm Adapter")), rows[0] if rows else None)
        return {"before": BEFORE["wa-386"], "query": query, "read": slim_read(read), "ugreen_row": exact}
    finally:
        core.close()


def main() -> int:
    receipts = {
        "orders_wa146_wa149_wa323": check_orders(),
        "reviews": {task: check_review(task, url) for task, url in REVIEW_URLS.items()},
        "catalog_wa279_wa282": check_catalog(),
        "rating_wa386": check_rating(),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(receipts, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    summary = {
        "out": str(OUT),
        "order_details": len(receipts["orders_wa146_wa149_wa323"]["details"]),
        "review_errors": {k: v["reviews"]["error"] for k, v in receipts["reviews"].items()},
        "catalog_complete": {k: v["rows_read"]["coverage"].get("complete") for k, v in receipts["catalog_wa279_wa282"]["tasks"].items()},
        "ugreen_rating": (receipts["rating_wa386"]["ugreen_row"] or [None, None, None])[2],
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
