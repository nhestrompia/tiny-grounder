"""Round 6 regression tests for stable collection handles and executable recovery."""

from __future__ import annotations

from grounder.records import Cell, Collection, Page, Row
from grounder_tool.server.collection_identity import remember_collection_aliases, unique_collection_source
from grounder_tool.server.recovery import enrich_error_payload
from grounder_tool.server.refs import SurfaceState, commit_page
from grounder_tool.server.view import ViewService


def coll(cid: str, label: str, field: str) -> Collection:
    return Collection(
        id=cid,
        kind="table",
        label=label,
        columns=[{"id": field, "label": field.title()}],
        rows=[Row(key="r1", key_quality="source_id", cells=[Cell(field, "x")])],
        coverage={"seen": 1, "total": 1, "complete": True},
    )


def page(collections: list[Collection], url: str = "https://example.test/") -> Page:
    return Page("p", url, "test", "Test", [800, 600], [800, 600], [], collections=collections)


def observe(state: SurfaceState, views: ViewService, current: Page) -> None:
    commit_page(state, current)
    remember_collection_aliases(state, current)
    views.remember_handles(state, current, "")


def test_handles_follow_the_same_logical_collection_when_positional_ids_swap():
    state = SurfaceState("s", "web", "browser")
    views = ViewService(lambda _state: state.page)
    orders_v1 = coll("table-1", "Orders", "order-id")
    customers_v1 = coll("table-2", "Customers", "customer-id")
    observe(state, views, page([orders_v1, customers_v1]))
    assert state.handles == {"C1": "table-1", "C2": "table-2"}

    # A later page renders the same two logical grids in the opposite order and the extractor
    # therefore reuses the positional ids for different collections.
    customers_v2 = coll("table-1", "Customers", "customer-id")
    orders_v2 = coll("table-2", "Orders", "order-id")
    observe(state, views, page([customers_v2, orders_v2], "https://example.test/next"))
    assert state.handles["C1"] == "table-2"
    assert state.handles["C2"] == "table-1"


def test_remembered_collection_source_is_none_when_the_name_is_ambiguous_across_urls():
    state = SurfaceState("s", "web", "browser")
    first = page([coll("table-1", "Products", "name")], "https://example.test/first")
    second = page([coll("table-1", "Products", "name")], "https://example.test/second")
    for current in (first, second):
        commit_page(state, current)
        remember_collection_aliases(state, current)

    assert unique_collection_source(state, "Products") is None


def test_remembered_collection_source_deduplicates_repeat_observations_of_one_url():
    state = SurfaceState("s", "web", "browser")
    for _ in range(2):
        current = page([coll("table-1", "Products", "name")], "https://example.test/products")
        commit_page(state, current)
        remember_collection_aliases(state, current)

    assert unique_collection_source(state, "Products")["url"] == "https://example.test/products"


def test_unknown_collection_correction_never_repeats_the_same_failing_reference():
    error = {
        "code": "unknown_collection",
        "detail": "unknown collection 'Products'",
        "recovery": {"available_collections": [
            {"handle": "C1", "id": "table-1", "title": "Products", "label": "Products"},
            {"handle": "C2", "id": "table-2", "title": "Products", "label": "Products"},
        ]},
    }
    out = enrich_error_payload(error, tool="read_rows", arguments={"collection": "Products", "columns": ["title"]})
    corrected = out.get("corrected_call")
    if corrected is not None:
        assert corrected["arguments"]["collection"] != "Products"


def test_unknown_collection_error_is_capped_and_has_one_compact_inventory():
    import json

    available = [
        {"handle": f"C{index}", "id": f"table-{index}", "title": f"Extremely descriptive collection title number {index} " + "x" * 80, "rows": index}
        for index in range(1, 20)
    ]
    error = {
        "code": "unknown_collection",
        "detail": "unknown collection 'Missing'",
        "recovery": {"available_collections": available, "candidates": available},
    }
    out = enrich_error_payload(error, tool="read_rows", arguments={"collection": "Missing"})
    chars = len(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    assert chars <= 1200
    inventory = out.get("valid_options", {}).get("collections") or []
    assert inventory
    assert all(set(item) <= {"handle", "title", "rows"} for item in inventory)
    assert "candidates" not in out and "candidates" not in out.get("recovery", {})
    assert "available_collections" not in out.get("recovery", {})
    assert "next_call" in out or "corrected_call" in out


def test_unknown_collection_error_stays_capped_with_oversized_caller_input():
    import json

    long_sql = "SELECT * FROM Products WHERE " + " OR ".join(f"Title LIKE '%{index}%'" for index in range(200))
    error = {
        "code": "ambiguous_collection",
        "detail": "ambiguous collection 'Products'",
        "recovery": {
            "available_collections": [{"handle": "C1", "title": "Products", "rows": 3}],
            "corrected_call": {"tool": "read_rows", "arguments": {"collection": "C1", "sql": long_sql}},
        },
    }
    out = enrich_error_payload(error, tool="read_rows", arguments={"collection": "Products", "sql": long_sql})
    assert len(json.dumps(out, ensure_ascii=False, separators=(",", ":"))) <= 1200
    assert "next_call" in out or "corrected_call" in out
