"""Live population-read performance checks on the local WebArena shopping catalog."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urljoin

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.web import WebAdapter
import grounder_tool.server.web as web_module
import grounder_tool.server.query_api as query_api

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "runs" / "tool-v2" / "population-perf.json"
STATE = REPO / "data" / "webarena" / "state-shopping.json"
SHOP = "http://localhost:7770/"
MEN_URL = urljoin(SHOP, "clothing-shoes-jewelry/men.html?price=50-130")
MEN_SQL = (
    "SELECT title, price, rating, review_count FROM c1 "
    "WHERE price > 50 AND price < 129.99 ORDER BY rating DESC, review_count DESC LIMIT 20"
)

BASELINE_PROFILE = {
    "source": "pre-change live profile, Men price-filtered catalog, 146 pages / 1751 rows",
    "read_seconds": 122.824,
    "browser_fetch_total_seconds": 122.543,
    "initial_extract_total_seconds": 0.090,
    "sqlite_load_and_sql_seconds": 0.240,
    "fetch_batches": [
        {"urls": 50, "seconds": 43.810, "rows": 700},
        {"urls": 50, "seconds": 40.805, "rows": 700},
        {"urls": 45, "seconds": 37.928, "rows": 629},
    ],
}


def make_core() -> GrounderCore:
    policy = SafetyPolicy(rules=())
    return GrounderCore(WebAdapter(headless=True, storage_state=str(STATE), settle_ms=100, safety_policy=policy))


def seconds_recorded(metrics: dict[str, Any], key: str, fn: Any, urls_arg: int | None = None) -> Any:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter()
        out = fn(*args, **kwargs)
        elapsed = time.perf_counter() - start
        if urls_arg is None:
            metrics[key].append(elapsed)
        else:
            metrics[key].append({"seconds": elapsed, "urls": len(args[urls_arg])})
        return out

    return wrapper


def instrument(core: GrounderCore) -> dict[str, Any]:
    adapter = core.adapters["web"]
    metrics = {"network": [], "static_calls": [], "initial_extract": [], "sql": [], "query": []}
    web_module.fetch_html_documents = seconds_recorded(metrics, "network", web_module.fetch_html_documents, 0)
    adapter.fetch_static_collections = seconds_recorded(metrics, "static_calls", adapter.fetch_static_collections, 1)
    adapter.extract = seconds_recorded(metrics, "initial_extract", adapter.extract)
    query_api.execute_sql = seconds_recorded(metrics, "sql", query_api.execute_sql)
    query_api.run_query = seconds_recorded(metrics, "query", query_api.run_query)
    return metrics

def timed(call: Any) -> dict[str, Any]:
    start = time.perf_counter()
    out = call()
    return {"seconds": time.perf_counter() - start, "error": out.get("error"), "result": out}


def compact(measured: dict[str, Any]) -> dict[str, Any]:
    data = measured["result"].get("data") or {}
    return {
        "seconds": round(measured["seconds"], 3),
        "error": measured["error"],
        "coverage": data.get("coverage"),
        "row_count": data.get("row_count"),
        "has_continuation": bool(data.get("continuation")),
    }


def read_men(core: GrounderCore) -> dict[str, Any]:
    return timed(lambda: core.read_rows("Men / Products", scope="traverse", sql=MEN_SQL, detail="full"))


def phase_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    network = sum(item["seconds"] for item in metrics["network"])
    static = sum(item["seconds"] for item in metrics["static_calls"])
    return {
        "same_origin_network_seconds": round(network, 3),
        "static_fetch_parse_seconds": round(static, 3),
        "browser_parse_and_call_overhead_seconds": round(max(0.0, static - network), 3),
        "initial_page_extract_seconds": round(sum(metrics["initial_extract"]), 3),
        "sqlite_and_row_query_seconds": round(sum(metrics["sql"]), 3),
        "collection_query_total_seconds": round(sum(metrics["query"]), 3),
        "network_batches": list(metrics["network"]),
    }


def run_rows_check(core: GrounderCore) -> dict[str, Any]:
    script = (
        "const out = await rows('Men / Products', {scope:'traverse', columns:['title'], limit:5});"
        "return {rows: out.rows.length, complete: out.coverage.complete, cache: out.coverage.cache_reused};"
    )
    measured = timed(lambda: core.run(script))
    return {"seconds": round(measured["seconds"], 3), "error": measured["error"], "returned": (measured["result"].get("data") or {}).get("returned")}


def check_men(core: GrounderCore, metrics: dict[str, Any]) -> dict[str, Any]:
    core.open(MEN_URL)
    first = read_men(core)
    data = first["result"].get("data") or {}
    guidance = data.get("coverage_guidance") or {}
    continuation = None
    if guidance.get("next_call"):
        continuation = timed(lambda: core.read_rows(**{**guidance["next_call"]["arguments"], "detail": "full"}))
    repeat = read_men(core)
    return {
        "url": MEN_URL,
        "first_read": compact(first),
        "continuation_read": compact(continuation) if continuation else None,
        "repeat_read_after_completion": compact(repeat),
        "run_rows_after_completion": run_rows_check(core),
        "profile_after": phase_metrics(metrics),
    }


def sony_url() -> str:
    return urljoin(SHOP, "catalogsearch/result/?q=" + quote_plus("sony") + "&product_list_limit=36")


def sony_name() -> str:
    return "Search results for: 'sony' / Products"


def read_sony(core: GrounderCore) -> dict[str, Any]:
    sql = "SELECT title, price FROM c1 ORDER BY price ASC LIMIT 10"
    return timed(lambda: core.read_rows(sony_name(), scope="traverse", sql=sql, detail="full"))


def continuation_read(core: GrounderCore, measured: dict[str, Any]) -> dict[str, Any] | None:
    data = measured["result"].get("data") or {}
    guidance = data.get("coverage_guidance") or {}
    if not guidance.get("next_call"):
        return None
    return timed(lambda: core.read_rows(**{**guidance["next_call"]["arguments"], "detail": "full"}))


def check_sony(core: GrounderCore) -> dict[str, Any]:
    url = sony_url()
    core.open(url)
    first = read_sony(core)
    continuation = continuation_read(core, first)
    repeat = read_sony(core)
    return {"url": url, "first_read": compact(first), "continuation_read": compact(continuation) if continuation else None, "repeat_read": compact(repeat)}


def truthy_coverage(item: dict[str, Any], key: str) -> bool:
    return bool(((item or {}).get("coverage") or {}).get(key))


def checks(receipts: dict[str, Any]) -> dict[str, bool]:
    men = receipts["men_price_filtered"]
    sony = receipts["sony_search"]
    continuation = men.get("continuation_read")
    complete_source = continuation or men["first_read"]
    return {
        "men_first_has_honest_coverage": truthy_coverage(men["first_read"], "pages_seen") and not truthy_coverage(men["first_read"], "complete"),
        "men_time_budget_stop": (men["first_read"].get("coverage") or {}).get("stop_reason") == "time_budget",
        "men_continuation_or_repeat_complete": truthy_coverage(complete_source, "complete"),
        "men_repeat_complete_from_cache": truthy_coverage(men["repeat_read_after_completion"], "complete") and truthy_coverage(men["repeat_read_after_completion"], "cache_reused"),
        "men_repeat_fast": men["repeat_read_after_completion"]["seconds"] < 2.0,
        "run_rows_uses_cache": bool((men["run_rows_after_completion"].get("returned") or {}).get("cache")),
        "sony_first_has_honest_coverage": truthy_coverage(sony["first_read"], "pages_seen"),
        "sony_continuation_or_first_complete": truthy_coverage(sony.get("continuation_read") or sony["first_read"], "complete"),
        "sony_repeat_cache_hit": truthy_coverage(sony["repeat_read"], "complete") and truthy_coverage(sony["repeat_read"], "cache_reused") and sony["repeat_read"]["seconds"] < 2.0,
    }


def main() -> int:
    core = make_core()
    metrics = instrument(core)
    try:
        receipts = {
            "baseline_profile_before": BASELINE_PROFILE,
            "men_price_filtered": check_men(core, metrics),
            "sony_search": check_sony(core),
        }
    finally:
        core.close()
    receipts["checks"] = checks(receipts)
    receipts["all_checks_passed"] = all(receipts["checks"].values())
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(receipts, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(OUT), "checks": receipts["checks"], "all_checks_passed": receipts["all_checks_passed"]}, indent=2))
    return 0 if receipts["all_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
