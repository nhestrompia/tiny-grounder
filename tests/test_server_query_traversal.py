from __future__ import annotations

from typing import ClassVar

import pytest

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.query_api import QueryOperationsMixin, QueryRequest
from grounder_tool.server.traverse import rediscover_collection
from grounder_tool.query import QueryError


class FullDetailCore(GrounderCore):
    def query(self, *args, **kwargs):
        kwargs.setdefault("detail", "full")
        return super().query(*args, **kwargs)

    def read_rows(self, *args, **kwargs):
        kwargs.setdefault("detail", "full")
        return super().read_rows(*args, **kwargs)


class ScriptedAdapter:
    name = "scripted"
    capabilities: ClassVar[dict[str, bool]] = {"extract": True, "click": True, "wait": True, "open_url": False}
    capability_notes: ClassVar[dict[str, str]] = {}

    def __init__(self, pages: list[Page], advance_on_click: bool = True, initial_index: int = 0) -> None:
        self.pages = pages
        self.index = initial_index
        self.advance_on_click = advance_on_click
        self.dispatch_count = 0

    def list_surfaces(self):
        return [{"id": "s-1", "kind": "test", "title": "Scripted", "active": True}]

    def supported_operations(self):
        return sorted(k for k, v in self.capabilities.items() if v)

    def open(self, target, disposition="current"):
        return "s-1"

    def extract(self, surface):
        return self.pages[min(self.index, len(self.pages) - 1)]

    def body_text(self, surface):
        return ""

    def screenshot(self, surface):
        raise AssertionError("not used")

    def resolve(self, surface, node_id):
        return {"enabled": True, "modal_owner": True, "visible": True}

    def dispatch(self, surface, action, node_id=None):
        self.dispatch_count += 1
        if self.advance_on_click:
            if node_id == "prev":
                self.index = max(self.index - 1, 0)
            else:
                self.index = min(self.index + 1, len(self.pages) - 1)
        return {"before": {}, "after": {}}

    def close(self):
        pass


def grid_page(filter_text: str, rows: list[Row], *, total: int = 4) -> Page:
    next_button = Element(0, "button", "Next", node_id="next", source="dom")
    collection = Collection(
        id="grid-1",
        kind="grid",
        label="Orders",
        columns=[{"id": "customer", "label": "Customer"}, {"id": "total", "label": "Total"}],
        rows=rows,
        coverage={"seen": len(rows), "total": total, "complete": False},
        pager={"next_ref": 0},
        filter=filter_text,
    )
    return Page("p", "http://x", "test", "Grid", [800, 600], [800, 600], [next_button], collections=[collection])


def row(key: str, customer: str, total: float) -> Row:
    return Row(key, key_quality="source_id", cells=[
        Cell("customer", customer),
        Cell("total", f"${total:.2f}", total, "$"),
    ])


def test_traversal_detects_repeated_cursor_without_claiming_coverage_progress():
    first = grid_page("Status: active", [row("r1", "Alice", 10), row("r2", "Bob", 20)])
    adapter = ScriptedAdapter([first], advance_on_click=False)
    core = FullDetailCore(adapter)
    result = core.query("s-1", "grid-1", columns=["customer"], scope="traverse", max_pages=3)
    assert "error" not in result, result
    assert result["data"]["coverage"]["stop_reason"] == "repeated_cursor"
    assert result["data"]["coverage"]["pages"] == 1
    assert result["data"]["coverage"]["complete"] is False
    core.close()


def test_traversal_detects_changed_filters_as_a_new_population():
    first = grid_page("Status: active", [row("r1", "Alice", 10)])
    second = grid_page("Status: complete", [row("r3", "Cara", 30)])
    adapter = ScriptedAdapter([first, second])
    core = FullDetailCore(adapter)
    result = core.query("s-1", "grid-1", columns=["customer"], scope="traverse", max_pages=3)
    assert "error" not in result, result
    assert result["data"]["coverage"]["stop_reason"] == "changed_filters"
    assert result["data"]["coverage"]["complete"] is False
    assert "restart" in result["data"]["coverage"]["end_evidence"]
    core.close()


class CountingScriptedAdapter(ScriptedAdapter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.extract_count = 0

    def extract(self, surface):
        self.extract_count += 1
        return super().extract(surface)


class SlowPagerAdapter(ScriptedAdapter):
    def extract(self, surface):
        if self.index == 0:
            self.index = 1
            return self.pages[0]
        return super().extract(surface)


def test_traversal_waits_for_asynchronous_initial_pager_control():
    loading = grid_page("", [row("r1", "Alice", 10), row("r2", "Bob", 20)])
    loading.collections[0].pager = None
    ready = grid_page("", [row("r1", "Alice", 10), row("r2", "Bob", 20)])
    last = grid_page("", [row("r3", "Cara", 30), row("r4", "Dan", 40)])
    last.collections[0].pager = None
    adapter = SlowPagerAdapter([loading, ready, last])
    core = FullDetailCore(adapter)
    result = core.query("s-1", "grid-1", columns=["customer"], scope="traverse", max_pages=3)
    assert "error" not in result, result
    assert result["data"]["coverage"]["seen"] == 4
    assert result["data"]["coverage"]["pages"] == 2
    assert result["data"]["coverage"]["complete"] is True
    assert result["data"]["coverage"]["stop_reason"] == "no_next"
    core.close()


def position_row(index: int, name: str, amount: float) -> Row:
    return Row(f"row-{index}", key_quality="position", cells=[
        Cell("customer", name),
        Cell("total", f"${amount:.2f}", amount, "$"),
    ])


def positional_grid_page(kind: str, rows: list[Row], *, has_next: bool, total: int = 6) -> Page:
    elements = [Element(0, "button", "Next", node_id="next", source="dom")] if has_next else []
    collection = Collection(
        id="grid-1",
        kind=kind,
        label="Orders",
        columns=[{"id": "customer", "label": "Customer"}, {"id": "total", "label": "Total"}],
        rows=rows,
        coverage={"seen": len(rows), "total": total, "complete": not has_next},
        pager={"next_ref": 0} if has_next else None,
    )
    return Page("p", "http://x", "test", "Grid", [800, 600], [800, 600], elements, collections=[collection])


def positional_pages(kind: str) -> list[Page]:
    names = [("Alice", 10), ("Bob", 20), ("Cara", 30), ("Dan", 40), ("Eve", 50), ("Finn", 60)]
    return [
        positional_grid_page(kind, [position_row(0, *names[0]), position_row(1, *names[1])], has_next=True),
        positional_grid_page(kind, [position_row(0, *names[2]), position_row(1, *names[3])], has_next=True),
        positional_grid_page(kind, [position_row(0, *names[4]), position_row(1, *names[5])], has_next=False),
    ]


def assert_position_traversal(core: GrounderCore) -> dict:
    result = core.query("s-1", "grid-1", columns=["customer"], scope="traverse")
    assert "error" not in result, result
    data = result["data"]
    assert data["coverage"]["seen"] == 6
    assert data["coverage"]["pages"] == 3
    assert data["coverage"]["stop_reason"] == "no_next"
    assert len(set(data["row_keys"])) == 6
    assert data["scope"]["max_pages"] == 20
    assert data["population"]["row_grain"]["stable"] is False
    return data


def test_position_keyed_card_rows_traverse_three_pages_by_default():
    core = FullDetailCore(ScriptedAdapter(positional_pages("cards")))
    data = assert_position_traversal(core)
    assert [row[0] for row in data["rows"]] == ["Alice", "Bob", "Cara", "Dan", "Eve", "Finn"]
    core.close()


def test_position_keyed_table_rows_traverse_three_pages_by_default():
    core = FullDetailCore(ScriptedAdapter(positional_pages("table")))
    data = assert_position_traversal(core)
    assert [row[0] for row in data["rows"]] == ["Alice", "Bob", "Cara", "Dan", "Eve", "Finn"]
    core.close()


def test_traversal_reuses_boundary_and_page_change_extractions():
    pages = positional_pages("table")
    for page in pages[1:]:
        element_id = len(page.elements)
        page.elements.append(Element(element_id, "button", "Previous", node_id="prev", source="dom"))
        page.collections[0].pager = dict(page.collections[0].pager or {}, prev=element_id)
    adapter = CountingScriptedAdapter(pages)
    core = FullDetailCore(adapter)
    data = assert_position_traversal(core)
    assert [row[0] for row in data["rows"]] == ["Alice", "Bob", "Cara", "Dan", "Eve", "Finn"]
    assert adapter.extract_count == 3
    core.close()


def test_position_keyed_cursor_resume_merges_without_false_repeated_cursor():
    core = FullDetailCore(ScriptedAdapter(positional_pages("cards")))
    args = {"columns": ["customer"], "scope": "traverse", "max_pages": 1}
    first = core.query("s-1", "grid-1", **args)
    assert "error" not in first, first
    assert first["data"]["coverage"]["stop_reason"] == "page_bound"
    assert first["next"]
    second = core.query("s-1", "grid-1", **args, cursor=first["next"])
    assert "error" not in second, second
    assert second["data"]["coverage"]["stop_reason"] == "page_bound"
    assert second["data"]["coverage"]["seen"] == 4
    assert second["next"]
    third = core.query("s-1", "grid-1", **args, cursor=second["next"])
    assert "error" not in third, third
    assert third["data"]["coverage"]["stop_reason"] == "no_next"
    assert third["data"]["coverage"]["seen"] == 6
    assert len(set(third["data"]["row_keys"])) == 6
    assert [row[0] for row in third["data"]["rows"]] == ["Alice", "Bob", "Cara", "Dan", "Eve", "Finn"]
    core.close()


def loading_grid_page() -> Page:
    page = grid_page("", [], total=0)
    collection = page.collections[0]
    collection.pager = None
    collection.coverage = {"seen": 0, "total": None, "complete": False, "state": "loading"}
    return page


def empty_grid_page() -> Page:
    page = grid_page("", [], total=0)
    collection = page.collections[0]
    collection.pager = None
    collection.coverage = {"seen": 0, "total": 0, "complete": True, "state": "empty"}
    return page


def test_initially_empty_loading_grid_becomes_loaded_before_coverage_is_reported():
    first = grid_page("", [row("r1", "Alice", 10), row("r2", "Bob", 20)])
    last = grid_page("", [row("r3", "Cara", 30), row("r4", "Dan", 40)])
    last.collections[0].pager = None
    adapter = SlowPagerAdapter([loading_grid_page(), first, last])
    core = FullDetailCore(adapter)
    result = core.query("s-1", "grid-1", columns=["customer"], scope="traverse", max_pages=3)
    assert "error" not in result, result
    coverage = result["data"]["coverage"]
    assert coverage["state"] == "loaded"
    assert coverage["seen"] == 4
    assert coverage["complete"] is True
    assert result["data"]["rows"] == [["Alice"], ["Bob"], ["Cara"], ["Dan"]]
    core.close()


def test_genuinely_empty_grid_is_confirmed_empty_not_loading_or_partial():
    core = FullDetailCore(ScriptedAdapter([empty_grid_page()]))
    result = core.query("s-1", "grid-1", columns=["customer"], scope="traverse")
    assert "error" not in result, result
    coverage = result["data"]["coverage"]
    assert coverage["state"] == "empty"
    assert coverage["seen"] == 0
    assert coverage["total"] == 0
    assert coverage["complete"] is True
    assert result["data"]["rows"] == []
    assert result["data"]["answerability"]["definitive"] is True
    core.close()


def paged_grid(first_rows: list[Row], last_rows: list[Row], *, total: int = 4) -> tuple[Page, Page]:
    first = grid_page("", first_rows, total=total)
    first.collections[0].pager = {"next_ref": 0, "page_label": "1"}
    prev_button = Element(0, "button", "Previous", node_id="prev", source="dom")
    last = grid_page("", last_rows, total=total)
    last.elements = [prev_button]
    last.collections[0].pager = {"prev_ref": 0, "page_label": "2"}
    return first, last


def test_traversal_starting_on_last_page_returns_to_population_boundary():
    first, last = paged_grid(
        [row("r1", "Alice", 10), row("r2", "Bob", 20)],
        [row("r3", "Cara", 30), row("r4", "Dan", 40)],
    )
    adapter = ScriptedAdapter([first, last], initial_index=1)
    core = FullDetailCore(adapter)
    result = core.query("s-1", "grid-1", columns=["customer"], scope="traverse", max_pages=3)
    assert "error" not in result, result
    coverage = result["data"]["coverage"]
    assert coverage["boundary_steps"] == 1
    assert coverage["start_boundary"] is True
    assert coverage["seen"] == 4
    assert coverage["complete"] is True
    assert [item[0] for item in result["data"]["rows"]] == ["Alice", "Bob", "Cara", "Dan"]
    assert coverage["ui"]["left_at"]["page_label"] == "2"
    assert coverage["ui"]["left_at"]["has_prev"] is True
    core.close()


def test_lost_next_control_is_incomplete_coverage_not_a_natural_end():
    first_rows = [row(f"r{index}", f"Customer {index}", float(index)) for index in range(1, 55)]
    last_rows = [row(f"r{index}", f"Customer {index}", float(index)) for index in range(55, 109)]
    first, last = paged_grid(first_rows, last_rows, total=308)
    adapter = ScriptedAdapter([first, last])
    core = FullDetailCore(adapter)
    result = core.query("s-1", "grid-1", columns=["customer"], scope="traverse", max_pages=3)
    assert "error" not in result, result
    coverage = result["data"]["coverage"]
    assert coverage["stop_reason"] == "lost_next"
    assert coverage["complete"] is False
    assert coverage["seen"] == 108
    assert coverage["total"] == 308
    assert result["data"]["answerability"]["winner_definitive"] is False
    assert any("not a definitive population winner" in item for item in result["data"]["warnings"])
    core.close()


def test_two_identical_consecutive_queries_reuse_complete_capture_and_return_identical_results():
    first, last = paged_grid(
        [row("r1", "Alice", 10), row("r2", "Bob", 20)],
        [row("r3", "Cara", 30), row("r4", "Dan", 40)],
    )
    adapter = ScriptedAdapter([first, last])
    core = FullDetailCore(adapter)
    args = {
        "columns": ["customer"], "measures": [{"op": "max", "column": "total", "as": "best"}],
        "group_by": ["customer"], "sort": [{"column": "best", "direction": "desc"}], "limit": 1,
        "scope": "traverse", "max_pages": 3,
    }
    one = core.query("s-1", "grid-1", **args)
    assert "error" not in one, one
    assert list(one["data"])[:2] == ["coverage", "partial"]
    dispatches_after_first = adapter.dispatch_count
    two = core.query("s-1", "grid-1", **args)
    assert "error" not in two, two
    assert adapter.dispatch_count == dispatches_after_first
    assert two["data"]["coverage"]["cache_reused"] is True
    for key in ("rows", "row_keys", "ties"):
        assert two["data"][key] == one["data"][key]
    for key in ("seen", "total", "complete", "pages", "stop_reason", "state"):
        assert two["data"]["coverage"][key] == one["data"]["coverage"][key]
    assert one["data"]["answerability"]["winner_definitive"] is True
    core.close()


def test_population_capture_is_invalidated_when_visible_collection_data_changes():
    first, last = paged_grid(
        [row("r1", "Alice", 10), row("r2", "Bob", 20)],
        [row("r3", "Cara", 30), row("r4", "Dan", 40)],
    )
    adapter = ScriptedAdapter([first, last])
    core = FullDetailCore(adapter)
    args = {"columns": ["customer"], "scope": "traverse", "max_pages": 3}
    one = core.query("s-1", "grid-1", **args)
    assert "error" not in one, one
    dispatches_after_first = adapter.dispatch_count

    _unchanged_first, changed_last = paged_grid(
        [row("r1", "Alice", 10), row("r2", "Bob", 20)],
        [row("r3", "Cara", 30), row("r5", "Zoe", 50)],
    )
    adapter.pages[1] = changed_last
    two = core.query("s-1", "grid-1", **args)
    assert "error" not in two, two
    assert two["data"]["coverage"]["cache_reused"] is False
    assert adapter.dispatch_count > dispatches_after_first
    assert [item[0] for item in two["data"]["rows"]] == ["Alice", "Bob", "Cara", "Zoe"]
    core.close()


def test_invalid_query_plan_is_rejected_before_any_pager_dispatch():
    adapter = ScriptedAdapter([grid_page("", [row("r1", "Alice", 10)])])
    core = FullDetailCore(adapter)
    result = core.query("s-1", "grid-1", columns=["custome"], scope="traverse")
    assert result["error"]["code"] == "unknown_column"
    assert adapter.dispatch_count == 0

    bad_filter = core.query("s-1", "grid-1", where=[{"column": "customer", "op": "=", "value": "Alice"}], scope="traverse")
    assert bad_filter["error"]["code"] == "invalid_query"
    assert adapter.dispatch_count == 0

    bad_measure = core.query("s-1", "grid-1", measures=[{"op": "count", "column": "customer"}], scope="traverse")
    assert bad_measure["error"]["code"] == "invalid_query"
    assert adapter.dispatch_count == 0
    core.close()


def bidirectional_grid_page(kind: str, rows: list[Row], *, index: int, last: int, collection_id: str) -> Page:
    elements = []
    pager = {}
    if index < last:
        elements.append(Element(0, "button", "Next", node_id="next", source="dom"))
        pager["next_ref"] = 0
    if index > 0:
        elements.append(Element(1, "button", "Previous", node_id="prev", source="dom"))
        pager["prev_ref"] = 1
    collection = Collection(
        id=collection_id,
        kind=kind,
        label="Orders",
        columns=[{"id": "customer", "label": "Customer"}, {"id": "total", "label": "Total"}],
        rows=rows,
        coverage={"seen": len(rows), "total": 6, "complete": index == last},
        pager=pager or None,
    )
    return Page("p", "http://x", "test", "Grid", [800, 600], [800, 600], elements, collections=[collection])


def rekeyed_bidirectional_pages() -> list[Page]:
    names = [("Alice", 10), ("Bob", 20), ("Cara", 30), ("Dan", 40), ("Eve", 50), ("Finn", 60)]
    out = []
    for index, pair in enumerate((0, 2, 4)):
        rows = [position_row(0, *names[pair]), position_row(1, *names[pair + 1])]
        # Re-rendered collections often receive fresh extractor ids even though their logical identity is unchanged.
        out.append(bidirectional_grid_page("cards", rows, index=index, last=2, collection_id=f"cards-{index + 1}"))
    return out


def test_positional_collection_id_alone_does_not_rebind_to_a_different_entity():
    reference = Collection(
        "cards-1", "cards", "Orders", [{"id": "customer", "label": "Customer"}], [],
        {"seen": 12, "total": 228, "complete": False},
    )
    different = Collection(
        "cards-1", "cards", "Price", [{"id": "price", "label": "Price"}], [],
        {"seen": 10, "total": 228, "complete": False},
    )
    page = Page("p", "http://x", "test", "x", [800, 600], [800, 600], [], collections=[different])
    with pytest.raises(QueryError) as excinfo:
        rediscover_collection(page, reference, fallback_name="Orders")
    assert excinfo.value.code == "unknown_collection"


def test_full_population_traversal_repeats_from_first_middle_and_last_after_ids_change():
    expected = ["Alice", "Bob", "Cara", "Dan", "Eve", "Finn"]
    for start in (0, 1, 2):
        adapter = ScriptedAdapter(rekeyed_bidirectional_pages(), initial_index=start)
        core = FullDetailCore(adapter)
        result = core.query("s-1", "Orders", columns=["customer"], scope="traverse", max_pages=5)
        assert "error" not in result, result
        data = result["data"]
        assert data["coverage"]["complete"] is True
        assert data["coverage"]["seen"] == 6
        assert data["coverage"]["pages"] == 3
        assert data["coverage"]["start_boundary"] is True
        assert [row[0] for row in data["rows"]] == expected
        core.close()


def test_incomplete_filtered_coverage_warning_does_not_claim_a_winner():
    adapter = ScriptedAdapter(positional_pages("cards"))
    core = FullDetailCore(adapter)
    result = core.query(
        "s-1", "grid-1", columns=["customer"], where=[("customer", "contains", "Alice")], scope="traverse", max_pages=1,
    )
    assert "error" not in result, result
    assert result["data"]["coverage"]["complete"] is False
    assert any("matched rows are evidence only" in item for item in result["data"]["warnings"])
    assert not any("population winner" in item for item in result["data"]["warnings"])
    core.close()


def test_global_sort_on_incomplete_coverage_returns_honest_partial_rows():
    adapter = ScriptedAdapter(positional_pages("cards"))
    core = FullDetailCore(adapter)
    result = core.query(
        "s-1", "grid-1", columns=["customer", "total"], sort=[("total", "desc")], scope="traverse", max_pages=1,
    )
    assert "error" not in result, result
    assert [item[0] for item in result["data"]["rows"]] == ["Bob", "Alice"]
    coverage = result["data"]["coverage"]
    assert coverage["complete"] is False
    assert coverage["stop_reason"] == "page_bound"
    assert coverage["seen"] == 2
    assert result["data"]["answerability"]["definitive"] is False
    assert any("not a definitive population winner" in item for item in result["data"]["warnings"])
    core.close()


def test_page_change_wait_tolerates_transient_document_before_collection_repaint():
    pages = rekeyed_bidirectional_pages()
    blank = Page("blank", "http://x?p=2", "test", "Loading", [800, 600], [800, 600], [], collections=[])

    class TransientAdapter(ScriptedAdapter):
        def __init__(self) -> None:
            super().__init__(pages)
            self.blank_pending = False

        def dispatch(self, surface, action, node_id=None):
            out = super().dispatch(surface, action, node_id)
            self.blank_pending = True
            return out

        def extract(self, surface):
            if self.blank_pending:
                self.blank_pending = False
                return blank
            return super().extract(surface)

    adapter = TransientAdapter()
    core = FullDetailCore(adapter)
    result = core.query("s-1", "Orders", columns=["customer"], scope="traverse", max_pages=5)
    assert "error" not in result, result
    assert result["data"]["coverage"]["complete"] is True
    assert result["data"]["coverage"]["seen"] == 6
    core.close()


def test_incomplete_sql_traversal_returns_copyable_coverage_guidance():
    adapter = ScriptedAdapter(positional_pages("cards"))
    core = FullDetailCore(adapter)
    result = core.read_rows("Orders", sql="SELECT customer FROM orders", scope="traverse", max_pages=1)
    assert "error" not in result, result
    data = result["data"]
    assert data["coverage"]["complete"] is False
    guidance = data["coverage_guidance"]
    call = guidance["next_call"]
    assert call["tool"] == "read_rows"
    assert call["arguments"]["cursor"] == guidance["cursor"] == data["continuation"]["cursor"]
    assert call["arguments"]["sql"] == "SELECT customer FROM orders"
    assert call["arguments"]["scope"] == "traverse"
    assert "complete population coverage" in guidance["action"]
    core.close()


def test_dynamic_filtered_partial_coverage_reports_match_density_per_page():
    first = grid_page("", [row("r1", "Alice", 10)], total=3)
    second = grid_page("", [row("r2", "Bob", 20)], total=3)
    adapter = ScriptedAdapter([first, second])
    core = FullDetailCore(adapter)
    result = core.query(
        "s-1", "grid-1", columns=["customer"], where=[("customer", "eq", "Alice")], scope="traverse", max_pages=2,
    )
    assert "error" not in result, result
    coverage = result["data"]["coverage"]
    assert coverage["complete"] is False
    assert coverage["match_pages"] == [[1, 1], [0, 1]]
    assert "no matches on the last scanned page" in result["data"]["coverage_guidance"]["action"]
    core.close()


def test_dense_filtered_partial_coverage_guidance_does_not_push_more_scanning():
    first = grid_page("", [row("r1", "Alice", 10)], total=3)
    second = grid_page("", [row("r2", "Alice", 20)], total=3)
    adapter = ScriptedAdapter([first, second])
    core = FullDetailCore(adapter)
    result = core.query(
        "s-1", "grid-1", columns=["customer"], where=[("customer", "eq", "Alice")], scope="traverse", max_pages=2,
    )
    assert "error" not in result, result
    action = result["data"]["coverage_guidance"]["action"]
    # Dense matches on a partial filtered read do not push extra scanning; relevance-ranked
    # searches are dense by construction and the extra reads cost tokens without changing answers.
    assert "matches are still dense" not in action
    call = result["data"]["coverage_guidance"]["next_call"]
    assert call["tool"] == "read_rows"
    assert call["arguments"]["cursor"] == result["next"]
    assert call["arguments"]["where"] == [["customer", "eq", "Alice"]]
    core.close()


def test_unfiltered_partial_coverage_omits_match_density():
    first = grid_page("", [row("r1", "Alice", 10)], total=3)
    second = grid_page("", [row("r2", "Bob", 20)], total=3)
    core = FullDetailCore(ScriptedAdapter([first, second]))
    result = core.query("s-1", "grid-1", columns=["customer"], scope="traverse", max_pages=2)
    assert "error" not in result, result
    assert "match_pages" not in result["data"]["coverage"]
    core.close()


def test_broad_partial_coverage_guidance_recommends_narrowing_before_exhaustion():
    request = QueryRequest(
        surface="s-1", collection="Orders", columns=None, where=None, group_by=None, measures=None,
        sort=None, limit=None, scope="traverse", cursor=None, max_pages=1, collection_match=None,
    )
    guidance = QueryOperationsMixin._continuation_guidance(request, "cursor-1", {"coverage": {"total": 100, "seen": 2, "matched": 1}})
    assert "narrow" in guidance["action"]
    assert "only 1/2 scanned rows match" in guidance["action"]
    assert guidance["next_call"]["arguments"]["cursor"] == "cursor-1"


def test_read_rows_compact_default_keeps_operational_shape_and_full_keeps_diagnostics():
    core = GrounderCore(ScriptedAdapter(positional_pages("table")))
    args = {"columns": ["customer"], "scope": "traverse", "max_pages": 1}
    compact = core.read_rows("grid-1", **args)
    assert "error" not in compact, compact
    data = compact["data"]
    assert data["coverage"]["stop_reason"] == "page_bound"
    assert data["row_count"] == 2
    assert data["headers"] == ["customer"]
    assert compact["next"]
    for key in ("scope", "population", "answerability", "row_keys"):
        assert key not in data
    assert data["coverage_guidance"]["next_call"]["arguments"]["cursor"] == compact["next"]
    assert "cursor" not in data["coverage_guidance"]
    assert "end_evidence" in data["coverage"]
    for key in ("ui", "cache_reused"):
        assert key not in data["coverage"]
    assert data["continuation_action"]

    resumed = core.read_rows("grid-1", **args, cursor=compact["next"])
    assert "error" not in resumed, resumed
    assert resumed["data"]["coverage"]["seen"] == 4

    full = core.query("s-1", "grid-1", **args, detail="full")
    assert "row_keys" in full["data"]
    assert "population" in full["data"]
    assert "scope" in full["data"]
    assert "ui" in full["data"]["coverage"]
    core.close()


def test_compact_read_rows_sql_source_filter_and_limit_trust_signals():
    core = GrounderCore(ScriptedAdapter(positional_pages("table")))
    sql = core.read_rows("grid-1", sql="SELECT customer FROM orders LIMIT 1", scope="traverse", max_pages=1)
    assert "error" not in sql, sql
    assert sql["data"]["row_count"] == 1
    assert sql["data"]["columns"] == ["customer"]
    assert sql["data"]["warnings"]
    assert sql["data"]["continuation_action"]
    assert "answerability" not in sql["data"]

    page = positional_pages("table")[0]
    page.collections[0].filter = {"field": "status", "op": "eq", "value": "open"}
    filtered = GrounderCore(ScriptedAdapter([page])).read_rows("grid-1", columns=["customer"])
    assert filtered["data"]["scope"] == {"source_filter": {"field": "status", "op": "eq", "value": "open"}}
    core.close()


def test_compact_read_rows_grouped_ties_nulls_links_and_conditional_truncation():
    rows = [
        row("r1", "Alice", 10), row("r2", "Bob", 10), row("r3", "Cara", 8), row("r4", "Dan", 8),
    ]
    rows[0].cells[1] = Cell("total", "", None)
    rows[1].cells[1] = Cell("total", "", None)
    for item in rows:
        item.cells[0].href = f"/order/{item.key}"
    page = grid_page("", rows, total=4)
    page.collections[0].coverage["complete"] = True
    page.collections[0].pager = None
    core = GrounderCore(ScriptedAdapter([page]))
    out = core.read_rows(
        "grid-1", group_by=["total"], measures=[{"op": "count", "as": "n"}], sort=[("n", "desc")], limit=1,
    )
    assert "error" not in out, out
    assert out["data"]["truncated"] is True
    assert out["data"]["coverage"]["matched"] == 4
    assert out["data"]["ties"]["boundary"] is True
    assert out["data"]["null_counts"] == {"total": 2}
    assert "row_keys" not in out["data"]
    assert "row_links" not in out["data"]
    assert "links" not in out["data"]

    rows[0].cells[1] = Cell("total", "$10.00", 10, "$")
    rows[1].cells[1] = Cell("total", "$10.00", 10, "$")
    ungrouped = core.read_rows("grid-1", columns=["customer"], sort=[("total", "desc")], limit=2)
    assert "error" not in ungrouped, ungrouped
    assert ungrouped["data"]["truncated"] is True
    assert ungrouped["data"]["links"] == ["/order/r1", "/order/r2"]
    assert ungrouped["data"]["link_call"] == {"tool": "open", "arguments": {"destination": "<link>"}}
    assert "row_links" not in ungrouped["data"]

    full = core.read_rows("grid-1", columns=["customer"], sort=[("total", "desc")], limit=2, detail="full")
    assert full["data"]["row_link_details"] == [
        {
            "row": 0, "key": "r1", "href": "http://x/order/r1", "label": "Alice",
            "next_call": {"tool": "open", "arguments": {"destination": "http://x/order/r1"}},
        },
        {
            "row": 1, "key": "r2", "href": "http://x/order/r2", "label": "Bob",
            "next_call": {"tool": "open", "arguments": {"destination": "http://x/order/r2"}},
        },
    ]

    unlimited_grouped = core.read_rows("grid-1", group_by=["total"], measures=[{"op": "count", "as": "n"}])
    assert "truncated" not in unlimited_grouped["data"]
    unlimited_aggregate = core.read_rows("grid-1", measures=[{"op": "count", "as": "n"}])
    assert "truncated" not in unlimited_aggregate["data"]
    core.close()


def test_compact_read_rows_preserves_unvisited_source_sort_and_error_count():
    rows = [row("r1", "Alice", 10), row("r2", "Bob", 20)]
    rows[1].unvisited = 3
    page = grid_page("", rows, total=2)
    page.collections[0].coverage.update({"complete": False, "collapsed_rows": 1})
    page.collections[0].sort = {"field": "total", "direction": "desc"}
    page.collections[0].pager = None
    core = GrounderCore(ScriptedAdapter([page]))
    out = core.read_rows("grid-1", columns=["customer"])
    assert "error" not in out, out
    assert out["data"]["coverage"]["unvisited"] == 3
    assert out["data"]["coverage"]["collapsed_rows"] == 1
    assert out["data"]["scope"] == {"source_sort": {"field": "total", "direction": "desc"}}
    core.close()


def test_core_read_rows_full_detail_round_trips_diagnostics():
    core = GrounderCore(ScriptedAdapter(positional_pages("table")))
    out = core.read_rows("grid-1", columns=["customer"], scope="traverse", max_pages=1, detail="full")
    assert "error" not in out, out
    assert "row_keys" in out["data"]
    assert "population" in out["data"]
    assert "answerability" in out["data"]
    core.close()


def test_compact_binding_verdicts_include_projected_row_positions():
    from grounder_tool.server.binder import BindingResult, RowVerdict

    class DummyBinder:
        def bind(self, request):
            return BindingResult(
                False,
                rows=[
                    RowVerdict("r1", True, 0.9, "test_include"),
                    RowVerdict("r2", False, 0.8, "test_exclude"),
                    RowVerdict("r3", False, 0.1, "test_abstain", abstain=True),
                ],
            )

    rows = [row("r1", "Alice", 10), row("r2", "Bob", 20), row("r3", "Cara", 30)]
    page = grid_page("", rows, total=3)
    page.collections[0].coverage["complete"] = True
    page.collections[0].pager = None
    core = GrounderCore(ScriptedAdapter([page]))
    core.binder = DummyBinder()
    out = core.read_rows("grid-1", columns=["customer"], limit=2, subgoal="bind rows")
    assert "error" not in out, out
    binding = out["data"]["binding"]
    assert binding["matches"][0]["row_key"] == "r1"
    assert binding["matches"][0]["row"] == 0
    assert binding["excluded_sample"][0]["row_key"] == "r2"
    assert binding["excluded_sample"][0]["row"] == 1
    assert binding["abstained_sample"][0]["row_key"] == "r3"
    assert "row" not in binding["abstained_sample"][0]
    assert "row_keys" not in out["data"]
    core.close()


def limited_interactive_pages() -> list[Page]:
    names = ["Alice", "Bob1", "Cara1", "Alice", "Cara2", "Bob2", "Alice", "Bob3"]
    pages = []
    for page_index in range(4):
        rows = []
        for column_index in range(2):
            row_index = page_index * 2 + column_index
            rows.append(position_row(row_index, names[row_index], float(row_index + 1)))
        pages.append(positional_grid_page("table", rows, has_next=page_index < 3, total=8))
    return pages


def test_unsorted_limit_interactive_traversal_stops_at_enough_rows():
    adapter = ScriptedAdapter(limited_interactive_pages())
    core = FullDetailCore(adapter)
    result = core.query("s-1", "grid-1", columns=["customer"], limit=4, scope="traverse")
    assert "error" not in result, result
    coverage = result["data"]["coverage"]
    assert len(result["data"]["rows"]) == 4
    assert coverage["pages"] == 2
    assert coverage["seen"] == 4
    assert coverage["complete"] is False
    assert coverage["stop_reason"] == "row_bound"
    assert adapter.dispatch_count == 1
    core.close()


def test_filtered_unsorted_interactive_traversal_stops_at_enough_matches():
    adapter = ScriptedAdapter(limited_interactive_pages())
    core = FullDetailCore(adapter)
    result = core.query(
        "s-1", "grid-1", columns=["customer"],
        where=[{"column": "customer", "op": "eq", "value": "Alice"}],
        limit=2, scope="traverse",
    )
    assert "error" not in result, result
    coverage = result["data"]["coverage"]
    assert result["data"]["rows"] == [["Alice"], ["Alice"]]
    assert coverage["pages"] == 2
    assert coverage["complete"] is False
    assert coverage["stop_reason"] == "matched_row_bound"
    assert adapter.dispatch_count == 1
    core.close()
