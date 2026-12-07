from __future__ import annotations

import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from grounder_tool.server import GrounderCore, WebAdapter
from test_server_mcp import SyncMCP, call, open_page
from grounder_tool.server import compat_v1

REPO = Path(__file__).resolve().parents[1]
PRODUCT_URL = (
    "http://localhost:7770/6s-wireless-headphones-over-ear-noise-canceling-hi-fi-bass-foldable-stereo-"
    "wireless-kid-headsets-earbuds-with-built-in-mic-micro-sd-tf-fm-for-iphone-samsung-ipad-pc-black-gold.html"
)
ADMIN_ORDERS_URL = "http://localhost:7780/admin/sales/order/"


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


LIVE_AVAILABLE = (
    port_open(7770)
    and port_open(7780)
    and (REPO / "data/webarena/state-shopping.json").exists()
    and (REPO / "data/webarena/state-shopping_admin.json").exists()
)
pytestmark = pytest.mark.skipif(not LIVE_AVAILABLE, reason="local WebArena dev sites or storage states are unavailable")


def wait_for_collection(core: GrounderCore, surface: str, minimum_rows: int, timeout: float = 12.0):
    deadline = time.monotonic() + timeout
    page = None
    while time.monotonic() < deadline:
        page = core._extract(core.states[surface])
        if page.collections and max(len(collection.rows) for collection in page.collections) >= minimum_rows:
            return page
        time.sleep(0.3)
    raise AssertionError(
        f"collection did not reach {minimum_rows} rows; "
        f"collections={[(c.id, len(c.rows)) for c in (page.collections if page else [])]}"
    )


def open_product_reviews(core: GrounderCore) -> tuple[str, int]:
    opened = compat_v1.open_target(core, PRODUCT_URL)
    surface = opened["surface"]
    clicked = None
    advertised = 0
    for _ in range(3):
        found = core.find(surface, "12 Reviews", k=8)
        target = next(
            result for result in found["data"]["results"]
            if result["role"] == "link" and re.fullmatch(r"(\d+)\s+Reviews", result["label"])
        )
        advertised = int(re.fullmatch(r"(\d+)\s+Reviews", target["label"]).group(1))
        clicked = compat_v1.act_action(core, surface, found["revision"], {"click": target["ref"]})
        if clicked.get("error", {}).get("code") != "stale_revision":
            break
    assert clicked is not None and "error" not in clicked, clicked
    assert clicked["data"]["dispatched"] is True
    assert advertised > 0
    return surface, advertised


def review_collection(page):
    matches = [
        collection for collection in page.collections
        if collection.kind == "cards" and len(collection.rows) >= 3
        and {"title", "rating", "author", "date", "content"} <= {column["id"] for column in collection.columns}
    ]
    assert matches, [(collection.id, len(collection.rows), collection.columns) for collection in page.collections]
    return max(matches, key=lambda collection: len(collection.rows))


def wait_for_review_collection(core: GrounderCore, surface: str, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    page = None
    while time.monotonic() < deadline:
        page = core._extract(core.states[surface])
        try:
            return page, review_collection(page)
        except AssertionError:
            time.sleep(0.3)
    raise AssertionError(
        f"review collection did not appear; collections={[(c.id, len(c.rows)) for c in (page.collections if page else [])]}"
    )




def admin_grid_collection(page):
    grids = [collection for collection in page.collections if collection.kind in {"table", "grid"} and len(collection.rows) >= 2]
    assert grids, [(collection.id, collection.kind, len(collection.rows)) for collection in page.collections]
    return max(grids, key=lambda collection: len(collection.rows))


def ensure_admin_first_page(core: GrounderCore, surface: str):
    for _ in range(12):
        page = core._extract(core.states[surface])
        collection = admin_grid_collection(page)
        total = collection.coverage.get("total") or len(collection.rows)
        first_page_rows = min(200, total)
        previous = collection.pager and collection.pager.get("prev_ref")
        if previous is None and len(collection.rows) == first_page_rows:
            return page
        if previous is None:
            time.sleep(0.4)
            continue
        found = core.find(surface, "Previous Page", k=5)
        target = next((result for result in found["data"]["results"] if result["state"].get("enabled")), None)
        assert target is not None, found["data"]["results"]
        clicked = compat_v1.act_action(core, surface, found["revision"], {"click": target["ref"]})
        assert "error" not in clicked, clicked
        time.sleep(0.5)
    raise AssertionError("admin orders grid did not return to page 1")


def test_webarena_shopping_reviews_observe():
    core = GrounderCore(WebAdapter(storage_state=str(REPO / "data/webarena/state-shopping.json")))
    try:
        surface, _advertised = open_product_reviews(core)
        page, collection = wait_for_review_collection(core, surface)
        assert collection.kind == "cards"

        observed = core.observe(surface, "customer reviews", view="compact", budget=700)
        assert "error" not in observed, observed
        assert "Customer Reviews" in observed["data"]["text"] or "Great" in observed["data"]["text"]
        assert "Jenna Kaufman" in observed["data"]["text"]
        assert observed["data"]["collections"][0]["row_count"] >= 3
    finally:
        core.close()


def test_webarena_shopping_reviews_traverse_complete_and_find_record():
    core = GrounderCore(WebAdapter(storage_state=str(REPO / "data/webarena/state-shopping.json")))
    try:
        surface, advertised = open_product_reviews(core)
        _page, collection = wait_for_review_collection(core, surface)

        found = core.find(surface, "Great Jenna Kaufman", k=5)
        assert "error" not in found, found
        row_hit = next((result for result in found["data"]["results"] if result["role"] == "row"), None)
        assert row_hit is not None, found["data"]["results"]
        values = row_hit["record"]["values"]
        assert values["title"]["text"] == "Great"
        assert values["author"]["text"] == "Jenna Kaufman"
        assert values["rating"]["value"] == 5
        assert values["rating"]["state"]["rating"] == {"value": 5, "scale": 5, "percent": 100}
        assert "battery lasts forever" in values["content"]["text"].casefold()

        result = core.query(
            surface,
            collection.id,
            columns=["title", "rating", "author", "date", "content"],
            scope="traverse",
        )
        assert "error" not in result, result
        data = result["data"]
        coverage = data["coverage"]
        assert coverage["pages"] >= 2
        assert coverage["complete"] is True
        assert coverage["stop_reason"] == "no_next"
        assert coverage["seen"] == advertised == 12
        assert len(data["rows"]) == advertised
        assert len(set(data["row_keys"])) == advertised
        assert all(key.startswith("review_") for key in data["row_keys"])
        by_title = {row[0]: row for row in data["rows"]}
        assert by_title["Great"][2] == "Jenna Kaufman"
        assert by_title["Great"][1] == {"value": 5, "scale": 5, "percent": 100}
        assert "battery lasts forever" in by_title["Great"][4].casefold()
        assert all(isinstance(row[4], str) and row[4] for row in data["rows"])
    finally:
        core.close()


def restore_admin_bookmarks():
    subprocess.run(
        [sys.executable, "-m", "tools.webarena", "restore-light", "--site", "shopping_admin"],
        cwd=REPO, check=True, capture_output=True, text=True,
    )


def test_webarena_admin_orders_traverse_and_pagination_click():
    restore_admin_bookmarks()
    core = GrounderCore(WebAdapter(storage_state=str(REPO / "data/webarena/state-shopping_admin.json")))
    try:
        opened = compat_v1.open_target(core, ADMIN_ORDERS_URL)
        surface = opened["surface"]
        wait_for_collection(core, surface, 2)
        ensure_admin_first_page(core, surface)

        result = core.query(
            surface,
            "table-2",
            columns=["id", "bill-to-name", "grand-total-purchased", "status"],
            sort=[["grand-total-purchased", "desc"]],
            limit=3,
            scope="traverse",
            max_pages=2,
        )
        assert "error" not in result, result
        data = result["data"]
        assert len(data["rows"]) == 3
        assert data["coverage"]["seen"] == 308
        assert data["coverage"]["total"] == 308
        assert data["coverage"]["complete"] is True
        assert data["coverage"]["pages"] == 2
        assert data["coverage"]["stop_reason"] == "no_next"
        assert len(data["row_keys"]) == 3

        found = core.find(surface, "Previous Page", k=5)
        target = next(result for result in found["data"]["results"] if result["state"].get("enabled"))
        clicked = compat_v1.act_action(core, surface, found["revision"], {"click": target["ref"]})
        assert "error" not in clicked, clicked
        assert clicked["data"]["dispatched"] is True
        ensure_admin_first_page(core, surface)
    finally:
        core.close()
        restore_admin_bookmarks()



def test_webarena_admin_orders_repeated_traverse_aggregate_is_immutable():
    restore_admin_bookmarks()
    core = GrounderCore(WebAdapter(storage_state=str(REPO / "data/webarena/state-shopping_admin.json")))
    try:
        opened = compat_v1.open_target(core, ADMIN_ORDERS_URL)
        surface = opened["surface"]
        wait_for_collection(core, surface, 2)
        ensure_admin_first_page(core, surface)

        args = {
            "columns": [],
            "group_by": ["bill-to-name"],
            "measures": [{"op": "max", "column": "grand-total-purchased", "as": "highest_total"}],
            "sort": [{"column": "highest_total", "direction": "desc"}],
            "limit": 1,
            "scope": "traverse",
        }
        first = core.query(surface, "table-2", **args)
        assert "error" not in first, first
        second = core.query(surface, "table-2", **args)
        assert "error" not in second, second

        first_data = first["data"]
        second_data = second["data"]
        assert first_data["coverage"]["complete"] is True
        assert first_data["coverage"]["seen"] == first_data["coverage"]["total"] == 308
        assert first_data["answerability"]["winner_definitive"] is True
        assert second_data["coverage"]["cache_reused"] is True
        assert len(first_data["rows"]) == 1
        assert first_data["rows"][0][0]
        assert second_data["rows"] == first_data["rows"]
        assert second_data["row_keys"] == first_data["row_keys"]
        ignored = {"cache_reused", "end_evidence", "ui"}
        assert {
            key: value for key, value in second_data["coverage"].items() if key not in ignored
        } == {
            key: value for key, value in first_data["coverage"].items() if key not in ignored
        }
        assert second_data["coverage"]["seen"] == second_data["coverage"]["total"] == 308
        assert second_data["coverage"]["complete"] is True
        assert second_data["answerability"]["winner_definitive"] is True
    finally:
        core.close()
        restore_admin_bookmarks()


def ensure_mcp_admin_first_page(client: SyncMCP, surface: str) -> None:
    for _ in range(12):
        observed = call(client, "observe", {"surface": surface, "goal": "orders", "view": "compact", "budget": 500})
        assert "error" not in observed, observed
        ready = [item for item in observed["data"]["collections"] if item["kind"] in {"table", "grid"} and item["row_count"] >= 2]
        if not ready:
            time.sleep(0.4)
            continue
        collection = max(ready, key=lambda item: item["row_count"])
        total = collection["coverage"].get("total") or collection["row_count"]
        first_page_rows = min(200, total)
        previous = (collection.get("pager") or {}).get("prev_ref")
        if previous is None and collection["row_count"] == first_page_rows:
            return
        if previous is None:
            time.sleep(0.4)
            continue
        acted = call(client, "act", {"surface": surface, "revision": observed["revision"], "action": {"click": previous}})
        assert "error" not in acted, acted
        time.sleep(0.5)
    raise AssertionError("admin orders grid did not return to page 1 through the MCP client")


def test_webarena_admin_orders_mcp_client_traverse_without_max_pages():
    restore_admin_bookmarks()
    client = SyncMCP(extra_args=(
        "--storage-state", str(REPO / "data/webarena/state-shopping_admin.json"),
        "--no-desktop", "--compat-v1",
    )).start()
    try:
        opened = open_page(client, ADMIN_ORDERS_URL)
        surface = opened["surface"]
        deadline = time.monotonic() + 15
        collection_id = None
        while time.monotonic() < deadline:
            observed = call(client, "observe", {"surface": surface, "goal": "orders", "view": "compact", "budget": 500})
            assert "error" not in observed, observed
            collections = observed["data"]["collections"]
            ready = [item for item in collections if item["kind"] in {"table", "grid"} and item["row_count"] >= 2]
            if ready:
                collection_id = max(ready, key=lambda item: item["row_count"])["id"]
                break
            time.sleep(0.3)
        assert collection_id is not None, "orders grid did not appear through the MCP observe path"
        ensure_mcp_admin_first_page(client, surface)

        result = call(client, "query", {
            "surface": surface,
            "collection": collection_id,
            "columns": ["id", "bill-to-name", "grand-total-purchased", "status"],
            "scope": "traverse",
        })
        assert "error" not in result, result
        data = result["data"]
        assert data["coverage"]["complete"] is True, data["coverage"]
        assert data["coverage"]["seen"] == data["coverage"]["total"] == 308
        assert data["coverage"]["stop_reason"] == "no_next"
        assert len(data["row_keys"]) == 308
        assert len(set(data["row_keys"])) == 308
    finally:
        client.close()
        restore_admin_bookmarks()
