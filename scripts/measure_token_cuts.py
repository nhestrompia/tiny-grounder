"""Offline token/latency measurement on recorded fixtures.

The web fixtures are extracted with headless Chromium directly from tests/fixtures; desktop fixtures are
serialized AX/UIA trees. No network or shared benchmark site is used. Token counts are exact tiktoken counts.
"""
from __future__ import annotations

import json
import statistics
import time
from dataclasses import replace
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import tiktoken

from grounder.extract.ax import page_from_dump
from grounder.extract.uia import page_from_tree
from grounder.extract.web import extract_page_sync
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.refs import SurfaceState, commit_page
from grounder_tool.server.snapshot import snapshot_data
from tests.test_server_query_traversal import ScriptedAdapter

FIXTURES = REPO / "tests" / "fixtures"
WEB_FIXTURES = [
    "collection_products.html",
    "collection_admin_grid.html",
    "collection_multipage_page1.html",
    "collection_multipage_page2.html",
    "collection_multipage_page3.html",
    "agent_form.html",
]
CL100K = tiktoken.get_encoding("cl100k_base")
try:
    O200K = tiktoken.get_encoding("o200k_base")
except Exception:
    O200K = None


def compact_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def token_counts(value) -> dict[str, int | None]:
    text = compact_json(value)
    return {
        "bytes": len(text.encode()),
        "cl100k": len(CL100K.encode(text)),
        "o200k": len(O200K.encode(text)) if O200K is not None else None,
    }


def web_pages() -> dict[str, object]:
    from playwright.sync_api import sync_playwright

    pages = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        for name in WEB_FIXTURES:
            page.goto((FIXTURES / name).as_uri())
            pages[name] = extract_page_sync(page)
        browser.close()
    return pages


def desktop_pages() -> dict[str, object]:
    ax_raw = json.loads((FIXTURES / "desktop" / "font_book_window.json").read_text())
    uia_raw = json.loads((FIXTURES / "uia" / "explorer_details.json").read_text())
    return {
        "font_book_window.json": page_from_dump(ax_raw, "ax-font-book", "fixture"),
        "explorer_details.json": page_from_tree(uia_raw, "uia-explorer", "fixture"),
    }


def envelope(core: GrounderCore, kind: str, data) -> dict:
    return {"surface": next(iter(core.surfaces), "s"), "revision": 1, "kind": kind, "data": data}


def measure() -> dict:
    pages = web_pages()
    pages.update(desktop_pages())
    out: dict[str, object] = {"token_metric": "tiktoken cl100k/o200k", "fixtures": sorted(pages)}
    snapshot_full = {}
    snapshot_budget = {}
    snapshot_times = {}
    read_rows = {}
    finds = {}

    for name, page in pages.items():
        state = SurfaceState(f"s-{name}", "test", "window")
        commit_page(state, page)
        full = snapshot_data(state, page, budget=1_000_000)
        packed = snapshot_data(state, page, budget=500)
        full_counts = token_counts({"surface": state.id, "revision": 1, "kind": "snapshot", "data": full})
        packed_counts = token_counts({"surface": state.id, "revision": 1, "kind": "snapshot", "data": packed})
        snapshot_full[name] = full_counts
        total_items = sum(len(full.get(key, [])) for key in ("navigation", "other_controls", "collections", "breadcrumb", "active_filters", "active_sort"))
        packed_items = sum(len(packed.get(key, [])) for key in ("navigation", "other_controls", "collections", "breadcrumb", "active_filters", "active_sort"))
        packed_items += len(packed.get("find", {}).get("matches", []))
        snapshot_budget[name] = {**packed_counts, "items": packed_items, "available_items": total_items}
        times = []
        for _ in range(5):
            started = time.perf_counter()
            snapshot_data(state, page, budget=500)
            times.append(time.perf_counter() - started)
        snapshot_times[name] = {"median_ms": round(statistics.median(times) * 1000, 3), "min_ms": round(min(times) * 1000, 3)}

    # read_rows uses the real three-page collection fixture replayed through the scripted offline adapter.
    sequence = [pages[f"collection_multipage_page{i}.html"] for i in (1, 2, 3)]
    core = GrounderCore(ScriptedAdapter(sequence))
    try:
        rows_env = core.read_rows("Products", scope="traverse", max_pages=3)
        if "error" in rows_env:
            rows_env = core.read_rows(next(iter(sequence[0].collections), None).id if sequence[0].collections else "collection", scope="traverse", max_pages=3)
        read_rows["collection_multipage"] = token_counts(rows_env)
    finally:
        core.close()

    # Find is measured on the first real page, before traversal advances the scripted surface.
    find_core = GrounderCore(ScriptedAdapter([pages["collection_multipage_page1.html"]]))
    try:
        finds["collection_multipage_page1_alpha"] = token_counts(find_core.find_text("Alpha", k=5))
    finally:
        find_core.close()

    # This uses the real agent form but clears source context in memory so navigation/control matches
    # exercise the empty-parent omission path without needing network access or a synthetic page.
    empty_parent_page = pages["agent_form.html"]
    empty_parent_page = replace(
        empty_parent_page,
        elements=[replace(element, context="") for element in empty_parent_page.elements],
    )
    empty_core = GrounderCore(ScriptedAdapter([empty_parent_page]))
    try:
        finds["agent_form_empty_parent_create"] = token_counts(empty_core.find_text("Create account", k=3))
    finally:
        empty_core.close()

    # Populated compact receipts built from the real product collection snapshot.
    from grounder_tool.server.receipts import compact_act_receipt, compact_open_receipt
    from grounder_tool.server.snapshot import collection_snapshot
    from grounder_tool.server.semantic import semantic_collection_names

    product_page = pages["collection_products.html"]
    state = SurfaceState("s-products", "test", "window")
    commit_page(state, product_page)
    collection = product_page.collections[0]
    names = semantic_collection_names(product_page)
    collection_data = collection_snapshot(state, product_page, collection, names[collection.id])
    open_data = {
        "status": "arrived", "identity": {"url": product_page.url, "title": product_page.title},
        "breadcrumb": [product_page.title], "collection": collection_data,
        "first_relevant_row": collection_data.get("sample_row"),
        "post_state": {
            "url": product_page.url, "title": product_page.title,
            "collections": [{"handle": collection_data.get("handle"), "name": collection_data.get("name")}],
        },
    }
    act_data = {
        "status": "done", "dispatched": True, "normalized_action": {"op": "click", "ref": "s-products:r1:n1"},
        "target": {"ref": "s-products:r1:n1", "label": "Next"},
        "post_state": {
            "url": product_page.url, "title": product_page.title, "revision": 1,
            "collections": [{"handle": collection_data.get("handle"), "name": collection_data.get("name")}],
        },
    }
    receipts = {
        "open": token_counts({"surface": state.id, "revision": 1, "kind": "open", "data": compact_open_receipt(open_data)}),
        "act": token_counts({"surface": state.id, "revision": 1, "kind": "act", "data": compact_act_receipt(act_data)}),
    }
    out["receipts"] = receipts
    out["snapshot_full_fit"] = snapshot_full
    out["snapshot_500_token_budget"] = snapshot_budget
    out["snapshot_data_time"] = snapshot_times
    out["read_rows"] = read_rows
    out["find"] = finds
    return out


def main() -> int:
    print(json.dumps(measure(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
