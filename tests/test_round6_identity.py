"""Round 6 regression tests for stable collection handles and executable recovery."""

from __future__ import annotations

from grounder.records import Cell, Collection, Page, Row
from grounder_tool.server.collection_identity import remember_collection_aliases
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
