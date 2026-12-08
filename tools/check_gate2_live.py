"""Scripted live Gate-2 checks: oracle evidence surfacing without running an agent CLI."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote_plus, urljoin

from grounder_tool.server.binder import GoalContext, OracleBinder
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.web import WebAdapter
from tools.build_gate2_labels import OUT as LABELS, first_product_url, load_tasks

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "runs" / "gate2" / "live-checks.json"
STATE = REPO / "data" / "webarena" / "state-shopping.json"
SHOP = "http://localhost:7770/"

REVIEW_URL = "http://localhost:7770/6s-wireless-headphones-over-ear-noise-canceling-hi-fi-bass-foldable-stereo-wireless-kid-headsets-earbuds-with-built-in-mic-micro-sd-tf-fm-for-iphone-samsung-ipad-pc-black-gold.html"


def objective(task_id: str) -> str:
    task = load_tasks()[task_id]
    return str(task["intent"])


def make_core(task_id: str, *, binder: bool = True) -> GrounderCore:
    policy = SafetyPolicy(rules=())
    oracle = OracleBinder(LABELS, task_id=task_id) if binder else None
    context = GoalContext(goal=objective(task_id), output_schema={"retrieved_data": "official response shape"})
    return GrounderCore(WebAdapter(headless=True, storage_state=str(STATE), settle_ms=100, safety_policy=policy),
                        binder=oracle, session_context=context)


def compact_read(out: dict, limit: int = 12) -> dict:
    data = out.get("data") or {}
    return {
        "error": out.get("error"),
        "row_keys": (data.get("row_keys") or [])[:limit],
        "row_count": len(data.get("rows") or []),
        "coverage": data.get("coverage"),
        "binding": data.get("binding"),
    }


def activate_reviews(core: GrounderCore) -> None:
    found = core.find_text("Reviews", k=8)
    matches = (found.get("data") or {}).get("matches") or []
    tab = next((item for item in matches if item.get("type") == "control" and item.get("role") == "tab"), None)
    if tab is None:
        raise RuntimeError("reviews tab not found")
    core.act({"op": "click", "ref": tab["ref"]})
    surface = next((item["id"] for item in core._sync_surfaces() if item.get("active")), "")
    core.wait_for(surface, {"text_present": "Customer Reviews"}, 5000)


def check_review() -> dict:
    core = make_core("wa-21")
    try:
        core.open(REVIEW_URL)
        activate_reviews(core)
        bound = core.read_rows("Customer Reviews", scope="traverse", limit=30, subgoal="reviewers mentioning small ear cups", detail="full")
        core.binder = None
        plain = core.read_rows("Customer Reviews", scope="traverse", limit=30, detail="full")
        return {
            "task": "wa-21",
            "bound": compact_read(bound, 30),
            "raw_rows_unchanged": (bound.get("data") or {}).get("rows") == (plain.get("data") or {}).get("rows"),
        }
    finally:
        core.close()


def check_order() -> dict:
    core = make_core("wa-146")
    try:
        core.open(urljoin(SHOP, "sales/order/view/order_id/175/"))
        out = core.read_rows("Items Ordered", scope="visible", limit=20, subgoal="purchased picture frame size", detail="full")
        return {"task": "wa-146", "read": compact_read(out, 20)}
    finally:
        core.close()


def check_catalog() -> dict:
    core = make_core("wa-281")
    try:
        query = "Kids By Oral-b Stages Power Star Wars Replacement Heads 4 Pack"
        core.open(urljoin(SHOP, "catalogsearch/result/?q=" + quote_plus(query) + "&product_list_limit=36"))
        out = core.read_rows("Products", columns=["title", "price"], scope="visible", limit=36,
                             subgoal="children Oral-B brush heads and price range", detail="full")
        return {"task": "wa-281", "read": compact_read(out, 20)}
    finally:
        core.close()


def check_rating() -> dict:
    core = make_core("wa-386")
    try:
        query = "Ugreen lightning to 3.5mm cable"
        core.open(urljoin(SHOP, "catalogsearch/result/?q=" + quote_plus(query)))
        out = core.read_rows("Products", columns=["title", "rating"], scope="visible", limit=8,
                             subgoal="rating as percent", detail="full")
        return {"task": "wa-386", "read": compact_read(out, 8)}
    finally:
        core.close()


def check_followup_order() -> dict:
    core = make_core("wa-150")
    try:
        core.open(urljoin(SHOP, "sales/order/view/order_id/148/"))
        out = core.read_rows("Items Ordered", scope="visible", limit=20, subgoal="price of purchased fake tree", detail="full")
        return {"task": "wa-150", "read": compact_read(out, 20)}
    finally:
        core.close()


def check_followup_reviewers(task_id: str) -> dict:
    core = make_core(task_id)
    try:
        core.open(first_product_url("eyzutak phone case", "eyzutak"))
        activate_reviews(core)
        out = core.read_rows("Customer Reviews", scope="traverse", limit=30, subgoal="reviewer names by star rating", detail="full")
        return {"task": task_id, "read": compact_read(out, 30)}
    finally:
        core.close()


def main() -> int:
    receipts = {
        "review_oracle": check_review(),
        "order_oracle": check_order(),
        "catalog_oracle": check_catalog(),
        "rating_oracle": check_rating(),
        "followup_order_oracle": check_followup_order(),
        "followup_high_reviewer_oracle": check_followup_reviewers("wa-387"),
        "followup_low_reviewer_oracle": check_followup_reviewers("wa-388"),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(receipts, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    summary = {
        "out": str(OUT),
        "wa21_matches": receipts["review_oracle"]["bound"]["binding"].get("match_count"),
        "wa21_raw_rows_unchanged": receipts["review_oracle"]["raw_rows_unchanged"],
        "wa146_matches": receipts["order_oracle"]["read"]["binding"].get("match_count"),
        "wa281_matches": receipts["catalog_oracle"]["read"]["binding"].get("match_count"),
        "wa281_coverage_complete": receipts["catalog_oracle"]["read"]["coverage"].get("complete"),
        "wa386_matches": receipts["rating_oracle"]["read"]["binding"].get("match_count"),
        "wa150_matches": receipts["followup_order_oracle"]["read"]["binding"].get("match_count"),
        "wa387_matches": receipts["followup_high_reviewer_oracle"]["read"]["binding"].get("match_count"),
        "wa388_matches": receipts["followup_low_reviewer_oracle"]["read"]["binding"].get("match_count"),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    expected = {"wa21_matches": 5, "wa146_matches": 1, "wa281_matches": 2, "wa386_matches": 1, "wa150_matches": 1, "wa387_matches": 7, "wa388_matches": 3}
    failed = [key for key, value in expected.items() if summary.get(key) != value]
    if not summary["wa21_raw_rows_unchanged"]:
        failed.append("raw_rows_unchanged")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
