from __future__ import annotations

import time

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.native_sort import build_sorted_url, infer_url_sort
from grounder_tool.server.query_api import QueryOperationsMixin


def row(key: str, title: str, price: float) -> Row:
    return Row(key, "source_id", [
        Cell("title", title),
        Cell("price", f"${price:.2f}", price, "$", {"currency": "USD"}),
    ])


def catalog_page(url: str, rows: list[Row], *, sort_value: str = "position", descending_control: bool = True, sort_controls: bool = True, total: int = 30, complete: bool = False, pager: bool = True) -> Page:
    elements = [Element(1, "link", "Next", "pager", href="/cat?p=2", node_id="next")] if pager else []
    if sort_controls:
        direction = "Set Descending Direction" if descending_control else "Set Ascending Direction"
        elements.extend([
            Element(2, "combobox", "Sort By", "sort controls", value=sort_value, node_id="sort"),
            Element(3, "link", direction, "sort controls", node_id="direction"),
        ])
    collection = Collection(
        "cards-1", "cards", "Products",
        [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
        rows,
        {"seen": len(rows), "total": total, "complete": complete},
        {"next_ref": 1} if pager else None,
    )
    return Page("p", url, "shop", "Products", [800, 600], [800, 600], elements, collections=[collection])


class NativeSortAdapter:
    name = "web"
    capabilities = {"extract": True, "open_url": True, "click": True, "wait": True}
    capability_notes = {}

    def __init__(self, page: Page, sorted_page: Page | None = None) -> None:
        self.page = page
        self.sorted_page = sorted_page
        self.open_targets: list[str] = []
        self.extract_count = 0
        self.opened = True

    def list_surfaces(self):
        return [{"id": "s-1", "kind": "test", "title": "Scripted", "active": self.opened, "url": self.page.url}]

    def supported_operations(self):
        return sorted(key for key, value in self.capabilities.items() if value)

    def open(self, target, disposition="current"):
        self.open_targets.append(target)
        self.opened = True
        if self.sorted_page is not None:
            self.page = self.sorted_page
        return "s-1"

    def extract(self, surface):
        self.extract_count += 1
        return self.page

    def evaluate_readonly(self, surface, script, arg=None):
        return [{
            "label": "Sort By",
            "data_role": "sorter",
            "value": "position",
            "selected_label": "Position",
            "options": [
                {"value": "position", "label": "Position", "selected": True},
                {"value": "price", "label": "Price", "selected": False},
            ],
            "direction": {"text": "Set Descending Direction", "data_value": "desc", "class_name": "action sort-asc"},
        }]

    def body_text(self, surface):
        return ""

    def screenshot(self, surface):
        raise AssertionError("not used")

    def resolve(self, surface, node_id):
        return {"enabled": True, "modal_owner": True, "visible": True}

    def dispatch(self, surface, action, node_id=None):
        return {"before": {}, "after": {}}

    def close(self):
        pass


def sorted_rows() -> list[Row]:
    return [row("a", "Alpha", 30), row("b", "Beta", 20), row("c", "Cara", 10)]


def test_sort_url_parameters_are_inferred_and_expanded_without_ordering_state():
    assert infer_url_sort("https://shop.test/cat?product_list_order=price&product_list_dir=desc").field == "price"
    assert build_sorted_url(
        "https://shop.test/cat?p=4&cat=67&price=10-20&product_list_order=name&product_list_dir=asc",
        "product_list_order", "product_list_dir", "price", "desc",
    ) == "https://shop.test/cat?cat=67&price=10-20&product_list_order=price&product_list_dir=desc"


def test_native_order_verification_requires_enough_rows_for_the_population():
    one_row_page = catalog_page("https://shop.test/cat", [row("a", "Alpha", 30)], total=30)
    collection = one_row_page.collections[0]
    assert QueryOperationsMixin._rows_match_native_order(collection, "price", "desc") is False

    singleton_page = catalog_page("https://shop.test/cat", [row("a", "Alpha", 30)], total=1, complete=True)
    singleton = singleton_page.collections[0]
    assert QueryOperationsMixin._rows_match_native_order(singleton, "price", "desc") is True

    assert QueryOperationsMixin._rows_match_native_order(catalog_page("https://shop.test/cat", sorted_rows()).collections[0], "price", "desc") is True

    mixed_format_rows = [
        row("a", "Alpha", 30),
        Row("b", "source_id", [Cell("title", "Beta"), Cell("price", "$20.00")]),
        Row("c", "source_id", [Cell("title", "Cara"), Cell("price", "$10.00")]),
    ]
    mixed = catalog_page("https://shop.test/cat", mixed_format_rows).collections[0]
    assert QueryOperationsMixin._rows_match_native_order(mixed, "price", "desc") is True
    assert QueryOperationsMixin._rows_match_native_order(mixed, "price", "asc") is False


def test_single_row_extremum_is_not_verified_unless_it_is_the_whole_population():
    active = "https://shop.test/cat?product_list_order=price&product_list_dir=desc"
    partial_page = catalog_page(active, [row("a", "Alpha", 30)], sort_value="price", descending_control=False, total=30, pager=False)
    partial_core = GrounderCore(NativeSortAdapter(partial_page))
    partial = partial_core.read_rows("Products", measures=[{"op": "max", "column": "price", "as": "best"}], detail="full")
    assert partial["error"]["code"] == "incomplete_coverage"
    partial_core.close()

    singleton_page = catalog_page(active, [row("a", "Alpha", 30)], sort_value="price", descending_control=False, total=1, complete=True, pager=False)
    singleton_core = GrounderCore(NativeSortAdapter(singleton_page))
    singleton = singleton_core.read_rows("Products", measures=[{"op": "max", "column": "price", "as": "best"}], detail="full")
    assert "error" not in singleton, singleton
    assert singleton["data"]["coverage"]["stop_reason"] == "native_sort"
    assert singleton["data"]["rows"][0][0]["value"] == 30
    singleton_core.close()


def test_filtered_sorted_url_preserves_filters_and_matches_traversal_extremum():
    filtered = "https://shop.test/cat?cat=67&price=10-20"
    initial_rows = [row("b", "Beta", 10), row("a", "Alpha", 20)]
    initial = catalog_page(filtered, initial_rows, total=2, complete=True, pager=False)
    sorted_url = build_sorted_url(filtered, "product_list_order", "product_list_dir", "price", "desc")
    sorted_page = catalog_page(sorted_url, [row("a", "Alpha", 20), row("b", "Beta", 10)], sort_value="price", descending_control=False, total=2, complete=True, pager=False)
    native_adapter = NativeSortAdapter(initial, sorted_page)
    native_core = GrounderCore(native_adapter)
    native = native_core.read_rows("Products", measures=[{"op": "max", "column": "price", "as": "best"}], detail="full")
    assert "error" not in native, native
    assert native_adapter.open_targets == [sorted_url]
    assert "cat=67" in native_adapter.open_targets[0]
    assert "price=10-20" in native_adapter.open_targets[0]
    native_max = native["data"]["rows"][0][0]["value"]
    assert native_max == 20
    assert native["data"]["coverage"]["stop_reason"] == "native_sort"
    assert native["data"]["coverage"]["native_sort"]["rows_required"] == 1
    assert native["data"]["coverage"]["native_sort"]["rows_read"] == 2
    native_core.close()

    traversal_adapter = NativeSortAdapter(initial)
    traversal_adapter.evaluate_readonly = lambda surface, script, arg=None: []
    traversal_core = GrounderCore(traversal_adapter)
    traversed = traversal_core.read_rows("Products", measures=[{"op": "max", "column": "price", "as": "best"}], detail="full")
    assert "error" not in traversed, traversed
    assert traversed["data"]["rows"][0][0]["value"] == native_max
    assert traversed["data"]["coverage"]["complete"] is True
    traversal_core.close()


def test_sorted_read_uses_active_sort_url_params_without_navigating_or_scanning():
    url = "https://shop.test/cat?product_list_order=price&product_list_dir=desc"
    page = catalog_page(url, sorted_rows(), sort_value="price", descending_control=False)
    adapter = NativeSortAdapter(page)
    core = GrounderCore(adapter)
    out = core.read_rows("Products", columns=["title", "price"], sort="-price", limit=2, detail="full")
    assert "error" not in out, out
    assert adapter.open_targets == []
    assert [item[1]["value"] for item in out["data"]["rows"]] == [30, 20]
    coverage = out["data"]["coverage"]
    assert coverage["stop_reason"] == "native_sort"
    assert coverage["query_sufficient"] is True
    assert coverage["complete"] is False
    assert out["data"]["answerability"]["definitive"] is True
    core.close()


def test_sorted_read_navigates_to_native_sort_url_and_reads_only_the_needed_prefix():
    initial = catalog_page("https://shop.test/cat", [row("c", "Cara", 10), row("b", "Beta", 20), row("a", "Alpha", 30)])
    sorted_url = "https://shop.test/cat?product_list_order=price&product_list_dir=desc"
    sorted_page = catalog_page(sorted_url, sorted_rows(), sort_value="price", descending_control=False)
    adapter = NativeSortAdapter(initial, sorted_page)
    core = GrounderCore(adapter)
    out = core.read_rows("Products", columns=["title", "price"], sort={"field": "Price", "direction": "desc"}, limit=2)
    assert "error" not in out, out
    assert adapter.open_targets == [sorted_url]
    assert [item[0] for item in out["data"]["rows"]] == ["Alpha", "Beta"]
    assert out["data"]["coverage"]["stop_reason"] == "native_sort"
    assert out["data"]["coverage"]["query_sufficient"] is True
    core.close()


def test_reopening_the_current_url_reuses_the_fresh_page():
    page = catalog_page("https://shop.test/cat", sorted_rows())
    adapter = NativeSortAdapter(page)
    adapter.opened = False
    core = GrounderCore(adapter)
    first = core.open("https://shop.test/cat")
    second = core.open("https://shop.test/cat")
    assert "error" not in first, first
    assert "error" not in second, second
    assert adapter.open_targets == ["https://shop.test/cat"]
    core.close()


class FallbackStaticAdapter(NativeSortAdapter):
    def __init__(self, page: Page) -> None:
        super().__init__(page)
        self.fetch_calls = 0

    def evaluate_readonly(self, surface, script, arg=None):
        return []

    def fetch_static_collections(self, surface, urls, **kwargs):
        time.sleep(0.5)
        self.fetch_calls += 1
        out = []
        for url in urls:
            page_no = int(url.rsplit("p=", 1)[1].split("&", 1)[0])
            item = Collection(
                "cards-1", "cards", "Products",
                [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
                [row(f"p{page_no}", f"Product {page_no}", float(page_no))],
                {"seen": 1, "total": 30, "complete": False},
            ).to_dict()
            item.pop("pager", None)
            out.append({"url": url, "finalUrl": url, "ok": True, "collections": [item]})
        return out


def test_sorted_fallback_time_budget_returns_honest_partial_coverage(monkeypatch):
    import grounder_tool.server.static_population as static_population

    monkeypatch.setattr(static_population, "STATIC_POPULATION_BATCH_SIZE", 2)
    page = catalog_page("https://shop.test/cat", [row("p1", "Product 1", 1)], sort_controls=False)
    adapter = FallbackStaticAdapter(page)
    core = GrounderCore(adapter)
    out = core.read_rows(
        "Products", columns=["title"], sort="-price", limit=3,
        scope="traverse", population_time_budget_seconds=1, detail="full",
    )
    assert "error" not in out, out
    coverage = out["data"]["coverage"]
    assert coverage["stop_reason"] == "time_budget"
    assert coverage["complete"] is False
    assert coverage["seen"] < coverage["total"]
    assert coverage.get("query_sufficient") is not True
    assert any("not a definitive population winner" in item for item in out["data"]["warnings"])
    core.close()


class PagedNativeSortAdapter(NativeSortAdapter):
    def __init__(self, page: Page, sorted_page: Page) -> None:
        super().__init__(page, sorted_page)
        self.fetch_calls: list[list[str]] = []

    def fetch_static_collections(self, surface, urls, **kwargs):
        self.fetch_calls.append(list(urls))
        rows_by_page = {
            1: [row("p1a", "Ordinary high", 60), row("p1b", "Other high", 50)],
            2: [row("p2a", "Match high", 40), row("p2b", "Ordinary middle", 30)],
            3: [row("p3a", "Match low", 20), row("p3b", "Ordinary low", 10)],
        }
        out = []
        for url in urls:
            page_no = int(url.rsplit("p=", 1)[1].split("&", 1)[0]) if "p=" in url else 1
            collection = Collection(
                "cards-1", "cards", "Products",
                [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
                rows_by_page[page_no],
                {"seen": 2, "total": 18, "complete": False},
            ).to_dict()
            collection.pop("pager", None)
            pagination = {"next_url": "https://shop.test/cat?p=2&product_list_order=price&product_list_dir=desc", "total": 18} if page_no == 1 else {}
            out.append({"url": url, "finalUrl": url, "ok": True, "collections": [collection], "pagination": pagination})
        return out


def paged_native_sort_core() -> tuple[GrounderCore, PagedNativeSortAdapter, str]:
    sorted_url = "https://shop.test/cat?product_list_order=price&product_list_dir=desc"
    initial = catalog_page("https://shop.test/cat", [row("u1", "Ordinary low", 10), row("u2", "Ordinary high", 60)], total=18)
    sorted_page = catalog_page(
        sorted_url,
        [row("p1a", "Ordinary high", 60), row("p1b", "Other high", 50)],
        sort_value="price", descending_control=False, total=18,
    )
    sorted_page.elements[0].href = "/cat?p=2&product_list_order=price&product_list_dir=desc"
    adapter = PagedNativeSortAdapter(initial, sorted_page)
    return GrounderCore(adapter), adapter, sorted_url


def test_filtered_native_sort_stops_after_enough_matching_rows(monkeypatch):
    import grounder_tool.server.static_population as static_population

    monkeypatch.setattr(static_population, "STATIC_POPULATION_BATCH_SIZE", 1)
    monkeypatch.setattr(static_population, "STATIC_POPULATION_PROBE_BATCH_SIZE", 1)
    core, adapter, sorted_url = paged_native_sort_core()
    out = core.read_rows(
        "Products", columns=["title", "price"], where=["title", "contains", "match"],
        sort="-price", limit=1, scope="traverse", detail="full",
    )
    assert "error" not in out, out
    assert adapter.open_targets == []
    assert adapter.fetch_calls == [
        [sorted_url],
        ["https://shop.test/cat?product_list_order=price&product_list_dir=desc&p=2"],
    ]
    assert [item[0] for item in out["data"]["rows"]] == ["Match high"]
    coverage = out["data"]["coverage"]
    assert coverage["query_sufficient"] is True
    assert coverage["native_sort"]["filtered"] is True
    assert coverage["native_sort"]["matched_rows_read"] == 1
    assert coverage["best_first_definitive"] is True
    assert out["data"]["answerability"]["definitive"] is True
    core.close()


def test_native_sorted_linked_reread_reuses_cached_population_without_refetch():
    core, adapter, _sorted_url = paged_native_sort_core()
    first = core.read_rows(
        "Products", columns=["title", "price"], sort="-price", limit=1, scope="traverse", detail="full",
    )
    assert "error" not in first, first
    calls_after_first = [list(call) for call in adapter.fetch_calls]

    second = core.read_rows(
        "Products", columns=["title"], sort="-price", limit=1, scope="traverse", linked="match", detail="full",
    )
    assert "error" not in second, second
    assert adapter.fetch_calls == calls_after_first
    coverage = second["data"]["coverage"]
    assert coverage["cache_reused"] is True
    assert "already satisfies this row selection" in coverage["end_evidence"]
    core.close()


def test_native_sorted_cache_does_not_reuse_rows_for_a_different_where():
    core, adapter, _sorted_url = paged_native_sort_core()
    first = core.read_rows(
        "Products", columns=["title", "price"], sort="-price", limit=1, scope="traverse", detail="full",
    )
    assert "error" not in first, first
    calls_after_first = len(adapter.fetch_calls)

    second = core.read_rows(
        "Products", columns=["title", "price"], where=["title", "contains", "match"], sort="-price", limit=1,
        scope="traverse", max_pages=2, detail="full",
    )
    assert "error" not in second, second
    assert len(adapter.fetch_calls) > calls_after_first
    assert second["data"]["coverage"]["cache_reused"] is False
    core.close()


def test_filtered_native_sort_time_budget_marks_best_first_prefix(monkeypatch):
    import grounder_tool.server.static_population as static_population

    monkeypatch.setattr(static_population, "STATIC_POPULATION_BATCH_SIZE", 1)
    monkeypatch.setattr(static_population, "STATIC_POPULATION_PROBE_BATCH_SIZE", 1)

    core, adapter, _sorted_url = paged_native_sort_core()
    original_fetch = adapter.fetch_static_collections

    def slow_fetch(surface, urls, **kwargs):
        time.sleep(0.5)
        return original_fetch(surface, urls, **kwargs)

    adapter.fetch_static_collections = slow_fetch
    out = core.read_rows(
        "Products", columns=["title", "price"], where=["title", "contains", "match"],
        sort="-price", scope="traverse", population_time_budget_seconds=1, detail="full",
    )
    assert "error" not in out, out
    assert [item[0] for item in out["data"]["rows"]] == ["Match high"]
    coverage = out["data"]["coverage"]
    assert coverage["complete"] is False
    assert coverage["scan_stop_reason"] == "time_budget"
    assert coverage["query_sufficient"] is False
    assert coverage["best_first_definitive"] is True
    assert coverage["definitive_for"] == "first 1 matched rows in price desc order"
    assert out["data"]["answerability"]["definitive"] is False
    core.close()


def test_filtered_native_sort_page_bound_keeps_best_first_partial_result():
    core, _adapter, _sorted_url = paged_native_sort_core()
    out = core.read_rows(
        "Products", columns=["title", "price"], where=["title", "contains", "ordinary"],
        sort="-price", scope="traverse", max_pages=1, detail="full",
    )
    assert "error" not in out, out
    coverage = out["data"]["coverage"]
    assert coverage["complete"] is False
    assert coverage["scan_stop_reason"] == "page_bound"
    assert coverage["query_sufficient"] is False
    assert coverage["best_first_definitive"] is True
    assert coverage["definitive_for"] == "first 1 matched rows in price desc order"
    assert out["data"]["answerability"]["definitive"] is False
    core.close()


def test_sorted_filtered_fallback_page_bound_returns_rows_instead_of_discarding_work():
    page = catalog_page("https://shop.test/cat", [row("p1", "Product 1", 1)], sort_controls=False)
    adapter = FallbackStaticAdapter(page)
    core = GrounderCore(adapter)
    out = core.read_rows(
        "Products", columns=["title", "price"], where=["title", "contains", "product"],
        sort="-price", scope="traverse", max_pages=2, detail="full",
    )
    assert "error" not in out, out
    assert out["data"]["rows"]
    coverage = out["data"]["coverage"]
    assert coverage["complete"] is False
    assert coverage["stop_reason"] == "page_bound"
    assert coverage.get("query_sufficient") is not True
    assert out["data"]["answerability"]["definitive"] is False
    assert any("not a definitive population winner" in item for item in out["data"]["warnings"])
    core.close()


def test_min_max_measure_still_refuses_incomplete_page_bound_coverage():
    page = catalog_page("https://shop.test/cat", [row("p1", "Product 1", 1)], sort_controls=False)
    adapter = FallbackStaticAdapter(page)
    core = GrounderCore(adapter)
    out = core.read_rows(
        "Products", measures=[{"op": "max", "column": "price", "as": "best"}],
        scope="traverse", max_pages=2, detail="full",
    )
    assert out["error"]["code"] == "incomplete_coverage"
    assert "refusing a global sort/extremum" in out["error"]["detail"]
    core.close()


def test_min_max_measure_still_refuses_incomplete_time_budget_coverage(monkeypatch):
    import grounder_tool.server.static_population as static_population

    monkeypatch.setattr(static_population, "STATIC_POPULATION_BATCH_SIZE", 2)
    page = catalog_page("https://shop.test/cat", [row("p1", "Product 1", 1)], sort_controls=False)
    adapter = FallbackStaticAdapter(page)
    core = GrounderCore(adapter)
    out = core.read_rows(
        "Products", measures=[{"op": "max", "column": "price", "as": "best"}],
        scope="traverse", population_time_budget_seconds=1, detail="full",
    )
    assert out["error"]["code"] == "incomplete_coverage"
    assert "refusing a global sort/extremum" in out["error"]["detail"]
    core.close()


def test_identical_projected_rows_are_annotated_without_dropping_rows():
    page = catalog_page(
        "https://shop.test/cat",
        [row("a", "Same", 10), row("b", "Same", 10), row("c", "Other", 12)],
        total=3, complete=True, pager=False,
    )
    core = GrounderCore(NativeSortAdapter(page))
    out = core.read_rows("Products", columns=["title", "price"])
    assert "error" not in out, out
    assert out["data"]["row_count"] == 3
    assert len(out["data"]["rows"]) == 3
    assert out["data"]["duplicate_rows"] == [[0, 1]]
    core.close()


def test_static_sorted_page_preserves_live_page_size_limiter_metadata():
    from types import SimpleNamespace

    sorted_url = "https://shop.test/cat?product_list_order=price&product_list_dir=desc"
    initial = catalog_page("https://shop.test/cat", [row("u1", "Ordinary low", 10), row("u2", "Ordinary high", 60)], total=18)
    initial.collections[0].pager = {
        "next_ref": 1,
        "limiter": {
            "value": "2", "page_size": 2, "name": "limit",
            "options": [{"value": "2", "label": "2"}, {"value": "36", "label": "36"}],
        },
    }
    core, _adapter, _sorted_url = paged_native_sort_core()
    state = core._state("s-1")
    plan = SimpleNamespace(target_url=sorted_url, column="price", direction="desc")
    request = SimpleNamespace(collection="Products", collection_match={})
    out = core._static_sorted_page(state, initial, initial.collections[0], plan, request, 10)
    assert out is not None
    _state, _page, collection, _plan = out
    assert collection.pager["next_ref"] == 1
    assert collection.pager["limiter"]["name"] == "limit"
    assert collection.pager["limiter"]["options"][-1]["label"] == "36"
    core.close()


def test_filtered_native_sort_is_skipped_when_static_population_is_small():
    sorted_url = "https://shop.test/cat?product_list_order=price&product_list_dir=desc"
    initial = catalog_page("https://shop.test/cat", [row("u1", "Ordinary low", 10), row("u2", "Ordinary high", 60)], total=6)
    sorted_page = catalog_page(
        sorted_url,
        [row("p1a", "Ordinary high", 60), row("p1b", "Other high", 50)],
        sort_value="price", descending_control=False, total=6,
    )
    adapter = PagedNativeSortAdapter(initial, sorted_page)
    core = GrounderCore(adapter)
    out = core.read_rows(
        "Products", columns=["title", "price"], where=["title", "contains", "match"],
        sort="-price", scope="traverse", detail="full",
    )
    assert "error" not in out, out
    assert adapter.open_targets == []
    assert adapter.fetch_calls
    assert all("product_list_order" not in url for call in adapter.fetch_calls for url in call)
    assert "native_sort" not in out["data"]["coverage"]
    core.close()


def test_best_first_claim_is_dropped_when_scanned_prefix_has_an_error(monkeypatch):
    import grounder_tool.server.static_population as static_population

    monkeypatch.setattr(static_population, "STATIC_POPULATION_BATCH_SIZE", 1)
    monkeypatch.setattr(static_population, "STATIC_POPULATION_PROBE_BATCH_SIZE", 1)

    class GapNativeSortAdapter(PagedNativeSortAdapter):
        def fetch_static_collections(self, surface, urls, **kwargs):
            self.fetch_calls.append(list(urls))
            out = []
            for url in urls:
                page_no = int(url.rsplit("p=", 1)[1].split("&", 1)[0]) if "p=" in url else 1
                if page_no == 2:
                    out.append({"url": url, "finalUrl": url, "ok": False, "error": "boom"})
                    continue
                rows = [row("p1a", "Match high", 60), row("p1b", "Other high", 50)] if page_no == 1 else [
                    row(f"p{page_no}a", f"Ordinary {page_no}a", 40),
                    row(f"p{page_no}b", f"Ordinary {page_no}b", 30),
                ]
                collection = Collection(
                    "cards-1", "cards", "Products",
                    [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
                    rows,
                    {"seen": 2, "total": 18, "complete": False},
                ).to_dict()
                collection.pop("pager", None)
                pagination = {"next_url": "https://shop.test/cat?p=2&product_list_order=price&product_list_dir=desc", "total": 18} if page_no == 1 else {}
                out.append({"url": url, "finalUrl": url, "ok": True, "collections": [collection], "pagination": pagination})
            return out

    sorted_url = "https://shop.test/cat?product_list_order=price&product_list_dir=desc"
    initial = catalog_page("https://shop.test/cat", [row("u1", "Ordinary low", 10), row("u2", "Ordinary high", 60)], total=18)
    sorted_page = catalog_page(
        sorted_url,
        [row("p1a", "Match high", 60), row("p1b", "Other high", 50)],
        sort_value="price", descending_control=False, total=18,
    )
    sorted_page.elements[0].href = "/cat?p=2&product_list_order=price&product_list_dir=desc"
    adapter = GapNativeSortAdapter(initial, sorted_page)
    original_fetch = adapter.fetch_static_collections

    def slow_fetch(surface, urls, **kwargs):
        time.sleep(0.5)
        return original_fetch(surface, urls, **kwargs)

    adapter.fetch_static_collections = slow_fetch
    core = GrounderCore(adapter)
    out = core.read_rows(
        "Products", columns=["title", "price"], where=["title", "contains", "match"],
        sort="-price", scope="traverse", population_time_budget_seconds=1, detail="full",
    )
    assert "error" not in out, out
    coverage = out["data"]["coverage"]
    assert coverage["complete"] is False
    assert coverage["query_sufficient"] is False
    assert coverage["scan_stop_reason"] == "time_budget"
    assert "best_first_definitive" not in coverage
    assert "not a definitive ranked prefix" in coverage["end_evidence"]
    core.close()

def test_best_first_claim_is_dropped_when_an_intermediate_page_is_short(monkeypatch):
    import grounder_tool.server.static_population as static_population

    monkeypatch.setattr(static_population, "STATIC_POPULATION_BATCH_SIZE", 1)
    monkeypatch.setattr(static_population, "STATIC_POPULATION_PROBE_BATCH_SIZE", 1)

    class ShortPageNativeSortAdapter(PagedNativeSortAdapter):
        def fetch_static_collections(self, surface, urls, **kwargs):
            self.fetch_calls.append(list(urls))
            out = []
            for url in urls:
                page_no = int(url.rsplit("p=", 1)[1].split("&", 1)[0]) if "p=" in url else 1
                rows = [row("p1a", "Match high", 60), row("p1b", "Other high", 50)] if page_no == 1 else [
                    row(f"p{page_no}a", f"Ordinary {page_no}a", 40),
                ][:1 if page_no == 2 else 2]
                collection = Collection(
                    "cards-1", "cards", "Products",
                    [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
                    rows,
                    {"seen": len(rows), "total": 18, "complete": False},
                ).to_dict()
                collection.pop("pager", None)
                pagination = {"next_url": "https://shop.test/cat?p=2&product_list_order=price&product_list_dir=desc", "total": 18} if page_no == 1 else {}
                out.append({"url": url, "finalUrl": url, "ok": True, "collections": [collection], "pagination": pagination})
            return out

    sorted_url = "https://shop.test/cat?product_list_order=price&product_list_dir=desc"
    initial = catalog_page("https://shop.test/cat", [row("u1", "Ordinary low", 10), row("u2", "Ordinary high", 60)], total=18)
    sorted_page = catalog_page(
        sorted_url,
        [row("p1a", "Match high", 60), row("p1b", "Other high", 50)],
        sort_value="price", descending_control=False, total=18,
    )
    sorted_page.elements[0].href = "/cat?p=2&product_list_order=price&product_list_dir=desc"
    adapter = ShortPageNativeSortAdapter(initial, sorted_page)
    original_fetch = adapter.fetch_static_collections

    def slow_fetch(surface, urls, **kwargs):
        time.sleep(0.5)
        return original_fetch(surface, urls, **kwargs)

    adapter.fetch_static_collections = slow_fetch
    core = GrounderCore(adapter)
    out = core.read_rows(
        "Products", columns=["title", "price"], where=["title", "contains", "match"],
        sort="-price", scope="traverse", population_time_budget_seconds=1, detail="full",
    )
    assert "error" not in out, out
    coverage = out["data"]["coverage"]
    assert coverage["scan_stop_reason"] == "time_budget"
    assert "best_first_definitive" not in coverage
    assert "not a definitive ranked prefix" in coverage["end_evidence"]
    core.close()

def test_filtered_static_native_sort_uses_larger_page_size_in_coverage_and_requests():
    sorted_url = "https://shop.test/cat?product_list_order=price&product_list_dir=desc"

    class LargePagedNativeSortAdapter(PagedNativeSortAdapter):
        def fetch_static_collections(self, surface, urls, **kwargs):
            from urllib.parse import parse_qs, urlparse

            self.fetch_calls.append(list(urls))
            out = []
            for url in urls:
                query = parse_qs(urlparse(url).query)
                size = int(query.get("limit", ["12"])[0])
                page_no = int(query.get("p", ["1"])[0])
                start = (page_no - 1) * size
                count = min(size, 777 - start)
                rows = [
                    row(f"r{index}", "Match high" if index == 0 else f"Product {index}", float(777 - index))
                    for index in range(start, start + count)
                ]
                collection = Collection(
                    "cards-1", "cards", "Products",
                    [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
                    rows,
                    {"seen": len(rows), "total": 777, "complete": False},
                ).to_dict()
                collection.pop("pager", None)
                next_url = ""
                if start + count < 777:
                    next_url = f"https://shop.test/cat?p={page_no + 1}&product_list_order=price&product_list_dir=desc"
                    if "limit" in query:
                        next_url += f"&limit={size}"
                out.append({"url": url, "finalUrl": url, "ok": True, "collections": [collection], "pagination": {"next_url": next_url, "total": 777}})
            return out

    initial_rows = [row(f"u{index}", f"Unsorted {index}", float(index)) for index in range(12)]
    initial = catalog_page("https://shop.test/cat", initial_rows, total=777)
    initial.collections[0].pager = {
        "next_ref": 1,
        "limiter": {
            "value": "12", "page_size": 12, "name": "limit",
            "options": [{"value": "12", "label": "12"}, {"value": "36", "label": "36"}],
        },
    }
    sorted_page = catalog_page(sorted_url, sorted_rows(), sort_value="price", descending_control=False, total=777)
    adapter = LargePagedNativeSortAdapter(initial, sorted_page)
    core = GrounderCore(adapter)
    out = core.read_rows(
        "Products", columns=["title", "price"], where=["title", "contains", "match"],
        sort="-price", scope="traverse", max_pages=1, detail="full",
    )
    assert "error" not in out, out
    assert adapter.open_targets == []
    assert adapter.fetch_calls[0] == [sorted_url]
    assert len(adapter.fetch_calls) == 2
    probe_url = adapter.fetch_calls[1][0]
    assert "limit=36" in probe_url
    assert "product_list_order=price" in probe_url
    assert "product_list_dir=desc" in probe_url
    coverage = out["data"]["coverage"]
    assert coverage["native_sort"]["filtered"] is True
    assert coverage["page_size"] == 36
    assert coverage["pages_expected"] == 22
    assert coverage["seen"] == 36
    assert coverage["complete"] is False
    assert coverage["query_sufficient"] is False
    assert coverage["best_first_definitive"] is True
    core.close()

def test_filtered_native_sort_cursor_resumes_static_sorted_population():
    core, adapter, _sorted_url = paged_native_sort_core()
    first = core.read_rows(
        "Products", columns=["title", "price"], where=["title", "contains", "ordinary"],
        sort="-price", scope="traverse", max_pages=1, detail="full",
    )
    assert "error" not in first, first
    assert first["data"]["coverage"]["pages"] == 1
    assert "next" in first, first

    calls = [list(call) for call in adapter.fetch_calls]
    resumed = core.read_rows(
        "Products", columns=["title", "price"], where=["title", "contains", "ordinary"],
        sort="-price", scope="traverse", max_pages=1, cursor=first["next"], detail="full",
    )
    assert "error" not in resumed, resumed
    coverage = resumed["data"]["coverage"]
    assert coverage["pages"] == 2
    assert coverage["seen"] == 4
    assert coverage["complete"] is False
    assert coverage["query_sufficient"] is False
    assert coverage["best_first_definitive"] is True
    assert adapter.open_targets == []
    assert adapter.fetch_calls[-1] == ["https://shop.test/cat?product_list_order=price&product_list_dir=desc&p=2"]
    assert sum(len(call) for call in adapter.fetch_calls) == sum(len(call) for call in calls) + 1
    core.close()


def test_native_order_numeric_compare_requires_one_unit_class():
    same_unit_rows = [
        Row("a", "source_id", [Cell("title", "Alpha"), Cell("price", "5 m")]),
        Row("b", "source_id", [Cell("title", "Beta"), Cell("price", "40 m")]),
    ]
    same_unit = catalog_page("https://shop.test/cat", same_unit_rows).collections[0]
    assert QueryOperationsMixin._rows_match_native_order(same_unit, "price", "asc") is True

    mixed_unit_rows = [
        Row("a", "source_id", [Cell("title", "Alpha"), Cell("price", "5 m")]),
        Row("b", "source_id", [Cell("title", "Beta"), Cell("price", "40 in")]),
    ]
    mixed_units = catalog_page("https://shop.test/cat", mixed_unit_rows).collections[0]
    assert QueryOperationsMixin._rows_match_native_order(mixed_units, "price", "asc") is False

    mixed_currency_rows = [
        Row("a", "source_id", [Cell("title", "Alpha"), Cell("price", "$5.00")]),
        Row("b", "source_id", [Cell("title", "Beta"), Cell("price", "€40.00")]),
    ]
    mixed_currencies = catalog_page("https://shop.test/cat", mixed_currency_rows).collections[0]
    assert QueryOperationsMixin._rows_match_native_order(mixed_currencies, "price", "asc") is False
