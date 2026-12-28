"""Round 6 regression tests for static complete-population catalog indexing."""

from __future__ import annotations

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.population_cache import StaticPopulationCache
from grounder_tool.server.static_population import larger_page_size_target, pagination_plan, static_catalog_population


def coll(cid: str, rows: list[Row]) -> Collection:
    return Collection(
        cid,
        "cards",
        "Products",
        [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
        rows,
        {"seen": len(rows), "total": 4, "complete": False},
        {"next_ref": 1},
    )


def row(key: str, title: str) -> Row:
    return Row(key, "source_id", [Cell("title", title), Cell("price", "$10.00", 10, "$", {"currency": "USD"})])


def test_numeric_pagination_parameter_expands_to_complete_population_urls():
    urls, parameter = pagination_plan("https://shop.test/cat", "https://shop.test/cat?p=2", 5, 2)
    assert parameter == "p"
    assert urls == ["https://shop.test/cat?p=2", "https://shop.test/cat?p=3"]


def test_canonical_first_page_path_change_still_expands_numeric_pagination():
    urls, parameter = pagination_plan("https://shop.test/result/?q=anker", "https://shop.test/result/index/?p=2&q=anker", 5, 2)
    assert parameter == "p"
    assert urls == ["https://shop.test/result/index/?q=anker&p=2", "https://shop.test/result/index/?q=anker&p=3"]


def test_changed_non_numeric_query_is_not_accepted_as_pagination():
    urls, parameter = pagination_plan("https://shop.test/result/?q=anker", "https://shop.test/result/index/?p=2&q=sony", 5, 2)
    assert (urls, parameter) == ([], "")


def test_ajax_endpoint_path_is_not_accepted_as_canonical_pagination():
    urls, parameter = pagination_plan("https://shop.test/product.html", "https://shop.test/review/product/listAjax/id/1/?p=2", 5, 2)
    assert (urls, parameter) == ([], "")


class FakeAdapter:
    name = "web"

    def __init__(self) -> None:
        self.fetch_kwargs: list[dict] = []

    def fetch_static_collections(self, surface, urls, **kwargs):
        self.fetch_kwargs.append(dict(kwargs))
        out = []
        for url in urls:
            page_no = int(url.rsplit("=", 1)[1])
            rows = [row(f"p{page_no}-{index}", f"Product {page_no}-{index}") for index in range(2)]
            item = coll("cards-1", rows).to_dict()
            item.pop("pager", None)
            out.append({"url": url, "finalUrl": url, "ok": True, "collections": [item]})
        return out


def test_static_index_reads_all_pages_without_clicking_the_pager():
    initial_rows = [row("p1-0", "Product 1-0"), row("p1-1", "Product 1-1")]
    collection = coll("cards-1", initial_rows)
    page = Page(
        "p", "https://shop.test/cat", "shop", "Products", [800, 600], [800, 600],
        [Element(1, "link", "Next", "pager", href="/cat?p=2", node_id="n1")],
        collections=[collection],
    )
    adapter = FakeAdapter()
    result = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=collection, row_limit=100,
    )
    assert result is not None
    _page, merged, coverage = result
    assert len(merged.rows) == 4
    assert coverage["complete"] is True
    assert coverage["pages"] == 2
    assert coverage["static_index"]["page_parameter"] == "p"
    assert [row.key for row in merged.rows] == ["p1-0", "p1-1", "p2-0", "p2-1"]
    assert adapter.fetch_kwargs[0]["concurrency"] == 1


def test_static_population_fetches_with_bounded_concurrency_twelve():
    adapter = FakeAdapter()
    initial_rows = [row("p1-0", "Product 1-0"), row("p1-1", "Product 1-1")]
    collection = coll("cards-1", initial_rows)
    collection.coverage["total"] = 24
    page = Page(
        "p", "https://shop.test/cat", "shop", "Products", [800, 600], [800, 600],
        [Element(1, "link", "Next", "pager", href="/cat?p=2", node_id="n1")],
        collections=[collection],
    )
    result = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=collection, row_limit=24,
    )
    assert result is not None
    assert adapter.fetch_kwargs
    assert max(int(kwargs.get("concurrency") or 0) for kwargs in adapter.fetch_kwargs) <= 12
    assert adapter.fetch_kwargs[0]["concurrency"] == 8


class StaticScriptedAdapter:
    name = "web"
    capabilities = {"extract": True}
    capability_notes = {}

    def __init__(self, page: Page, *, total_pages: int = 10, delay: float = 0.0) -> None:
        self.page = page
        self.total_pages = total_pages
        self.delay = delay
        self.fetch_calls: list[list[str]] = []

    def list_surfaces(self):
        return [{"id": "s-1", "kind": "test", "title": "Scripted", "active": True}]

    def supported_operations(self):
        return ["extract"]

    def open(self, target, disposition="current"):
        return "s-1"

    def extract(self, surface):
        return self.page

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

    def fetch_static_collections(self, surface, urls, **kwargs):
        import time

        if self.delay:
            time.sleep(self.delay)
        self.fetch_calls.append(list(urls))
        out = []
        for url in urls:
            page_no = int(url.rsplit("p=", 1)[1].split("&", 1)[0])
            rows = [row(f"p{page_no}-0", f"Product {page_no}-0")]
            item = coll("cards-1", rows).to_dict()
            item.pop("pager", None)
            out.append({"url": url, "finalUrl": url, "ok": True, "collections": [item]})
        return out


def static_page_fixture(total: int = 10) -> Page:
    collection = Collection(
        "cards-1", "cards", "Products",
        [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
        [row("p1-0", "Product 1-0")],
        {"seen": 1, "total": total, "complete": False},
        {"next_ref": 1},
    )
    return Page(
        "p", "https://shop.test/cat", "shop", "Products", [800, 600], [800, 600],
        [Element(1, "link", "Next", "pager", href="/cat?p=2", node_id="n1")],
        collections=[collection],
    )


def test_static_filtered_partial_coverage_reports_match_density_per_page():
    from grounder_tool.server.core import GrounderCore

    class DensityAdapter(StaticScriptedAdapter):
        def fetch_static_collections(self, surface, urls, **kwargs):
            self.fetch_calls.append(list(urls))
            out = []
            for url in urls:
                page_no = int(url.rsplit("p=", 1)[1].split("&", 1)[0])
                title = "Wanted item" if page_no == 2 else f"Other {page_no}"
                item = coll("cards-1", [row(f"p{page_no}-0", title)]).to_dict()
                item.pop("pager", None)
                out.append({"url": url, "finalUrl": url, "ok": True, "collections": [item]})
            return out

    page = static_page_fixture(total=10)
    page.collections[0].rows[0].cells[0].text = "Wanted initial"
    adapter = DensityAdapter(page)
    core = GrounderCore(adapter)
    result = core.read_rows(
        "Products",
        columns=["title"],
        where=[{"column": "title", "op": "contains", "value": "Wanted"}],
        scope="traverse",
        max_pages=3,
    )
    assert "error" not in result, result
    coverage = result["data"]["coverage"]
    assert coverage["complete"] is False
    assert "match_pages" not in coverage
    assert coverage["matched"] == 2
    assert "no matches on the last scanned page" in result["data"]["coverage_guidance"]["action"]

    resumed = core.read_rows(
        "Products",
        columns=["title"],
        where=[{"column": "title", "op": "contains", "value": "Wanted"}],
        scope="traverse",
        max_pages=3,
        cursor=result["next"],
    )
    assert "error" not in resumed, resumed
    assert "no matches in the last" in resumed["data"]["coverage_guidance"]["action"]
    assert adapter.fetch_calls[-1] == ["https://shop.test/cat?p=4", "https://shop.test/cat?p=5", "https://shop.test/cat?p=6"]
    core.close()


def test_time_budget_returns_partial_static_coverage_and_copyable_continuation(monkeypatch):
    from grounder_tool.server.core import GrounderCore
    import grounder_tool.server.static_population as static_population

    monkeypatch.setattr(static_population, "STATIC_POPULATION_BATCH_SIZE", 2)
    adapter = StaticScriptedAdapter(static_page_fixture(total=10), delay=0.6)
    core = GrounderCore(adapter)
    first = core.read_rows(
        "Products", columns=["title"], scope="traverse", max_pages=20, population_time_budget_seconds=1, detail="full",
    )
    assert "error" not in first, first
    coverage = first["data"]["coverage"]
    assert coverage["complete"] is False
    assert coverage["stop_reason"] == "time_budget"
    assert 1 < coverage["pages_seen"] < coverage["pages_expected"] == 10
    guidance = first["data"]["coverage_guidance"]
    assert guidance["next_call"]["tool"] == "read_rows"
    assert guidance["next_call"]["arguments"]["cursor"] == first["next"]
    assert guidance["next_call"]["arguments"]["population_time_budget_seconds"] == 1

    calls_before = len(adapter.fetch_calls)
    adapter.delay = 0.0
    second = core.read_rows(
        "Products", columns=["title"], scope="traverse", max_pages=20,
        cursor=first["next"], population_time_budget_seconds=1, detail="full",
    )
    assert "error" not in second, second
    assert second["data"]["coverage"]["complete"] is True
    assert second["data"]["coverage"]["pages_seen"] == 10
    assert second["data"]["coverage"]["seen"] == 10
    resume_page = coverage["static_index"]["next_url_index"] + 2
    assert adapter.fetch_calls[0] == ["https://shop.test/cat?p=2", "https://shop.test/cat?p=3"]
    assert adapter.fetch_calls[calls_before][0] == f"https://shop.test/cat?p={resume_page}"
    core.close()


def test_static_population_cache_reuses_complete_rows_and_invalidates_changed_content():
    from grounder_tool.server.population_cache import StaticPopulationCache

    cache = StaticPopulationCache()
    adapter = StaticScriptedAdapter(static_page_fixture(total=2), total_pages=2)
    page = static_page_fixture(total=2)
    first = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
        row_limit=100, cache=cache,
    )
    assert first is not None
    assert first[2]["complete"] is True
    assert len(adapter.fetch_calls) == 1

    second = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
        row_limit=100, cache=cache,
    )
    assert second is not None
    assert len(adapter.fetch_calls) == 1
    assert second[2]["cache_reused"] is True
    assert [item.key for item in second[1].rows] == [item.key for item in first[1].rows]

    changed_page = static_page_fixture(total=2)
    changed_page.collections[0].rows[0].cells[0].text = "Changed first product"
    third = static_catalog_population(
        adapter=adapter, surface="s", initial_page=changed_page, initial_collection=changed_page.collections[0],
        row_limit=100, cache=cache,
    )
    assert third is not None
    assert len(adapter.fetch_calls) == 2
    assert third[2]["cache_reused"] is False


def test_static_row_bound_is_explicitly_incomplete_never_silent():
    adapter = StaticScriptedAdapter(static_page_fixture(total=10))
    page = static_page_fixture(total=10)
    result = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0], row_limit=2,
    )
    assert result is not None
    _page, merged, coverage = result
    assert len(merged.rows) == 2
    assert coverage["seen"] == 2
    assert coverage["total"] == 10
    assert coverage["complete"] is False
    assert coverage["stop_reason"] == "row_bound"
    assert coverage["pages_seen"] < coverage["pages_expected"]
    assert sum(len(call) for call in adapter.fetch_calls) == 1


def test_run_rows_uses_same_static_population_cache():
    from grounder_tool.server.core import GrounderCore

    adapter = StaticScriptedAdapter(static_page_fixture(total=2), total_pages=2)
    core = GrounderCore(adapter)
    script = (
        "const a = await rows('Products', {columns:['title'], scope:'traverse', detail:'full'});"
        "const b = await rows('Products', {columns:['title'], scope:'traverse', detail:'full'});"
        "return {aRows:a.rows.length, bRows:b.rows.length, bCache:b.coverage.cache_reused};"
    )
    out = core.run(script)
    assert "error" not in out, out
    assert out["data"]["returned"] == {"aRows": 2, "bRows": 2, "bCache": True}
    assert len(adapter.fetch_calls) == 1
    core.close()


def test_sql_population_continuation_resumes_static_index_without_cache(monkeypatch):
    from grounder_tool.server.core import GrounderCore
    import grounder_tool.server.static_population as static_population

    monkeypatch.setattr(static_population, "STATIC_POPULATION_BATCH_SIZE", 2)
    adapter = StaticScriptedAdapter(static_page_fixture(total=10), delay=0.6)
    core = GrounderCore(adapter)
    first = core.read_rows(
        "Products", scope="traverse", max_pages=20, sql="SELECT title FROM c1", population_time_budget_seconds=1, detail="full",
    )
    assert "error" not in first, first
    assert first["data"]["coverage"]["stop_reason"] == "time_budget"
    wrong = core.read_rows(
        "Products", scope="traverse", max_pages=20, sql="SELECT price FROM c1",
        cursor=first["next"], population_time_budget_seconds=1, detail="full",
    )
    assert wrong["error"]["code"] == "invalid_cursor"

    calls_before = len(adapter.fetch_calls)
    core.static_population_cache.clear()
    adapter.delay = 0.0
    args = dict(first["data"]["coverage_guidance"]["next_call"]["arguments"])
    collection = args.pop("collection")
    second = core.read_rows(collection, **args)
    assert "error" not in second, second
    assert second["data"]["coverage"]["complete"] is True
    assert second["data"]["coverage"]["seen"] == 10
    resume_page = first["data"]["coverage"]["static_index"]["next_url_index"] + 2
    assert adapter.fetch_calls[calls_before][0] == f"https://shop.test/cat?p={resume_page}"
    core.close()


def test_run_rows_honors_population_time_budget(monkeypatch):
    from grounder_tool.server.core import GrounderCore
    import grounder_tool.server.static_population as static_population

    monkeypatch.setattr(static_population, "STATIC_POPULATION_BATCH_SIZE", 2)
    adapter = StaticScriptedAdapter(static_page_fixture(total=10), delay=0.6)
    core = GrounderCore(adapter)
    script = (
        "const out = await rows('Products', {columns:['title'], scope:'traverse', population_time_budget_seconds:1, detail:'full'});"
        "return {complete: out.coverage.complete, stop: out.coverage.stop_reason, pages: out.coverage.pages_seen};"
    )
    out = core.run(script)
    assert "error" not in out, out
    assert out["data"]["returned"]["complete"] is False
    assert out["data"]["returned"]["stop"] == "time_budget"
    assert 1 < out["data"]["returned"]["pages"] < 10
    core.close()


def test_small_max_pages_uses_static_index_and_resumes_static_cursor():
    from grounder_tool.server.core import GrounderCore

    adapter = StaticScriptedAdapter(static_page_fixture(total=10))
    core = GrounderCore(adapter)
    first = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=2)
    assert "error" not in first, first
    assert first["data"]["coverage"]["stop_reason"] == "page_bound"
    assert first["data"]["coverage"]["pages"] == 2
    assert first["data"]["coverage"]["seen"] == 2
    assert first["next"]
    guidance = first["data"]["coverage_guidance"]
    assert guidance["next_call"]["tool"] == "read_rows"
    assert guidance["next_call"]["arguments"]["cursor"] == first["next"]
    assert guidance["next_call"]["arguments"]["columns"] == ["title"]
    assert "cursor" not in guidance
    assert adapter.fetch_calls == [["https://shop.test/cat?p=2"]]

    second = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=2, cursor=first["next"])
    assert "error" not in second, second
    assert second["data"]["coverage"]["stop_reason"] == "page_bound"
    assert second["data"]["coverage"]["pages"] == 4
    assert second["data"]["coverage"]["seen"] == 4
    assert adapter.fetch_calls[-1] == ["https://shop.test/cat?p=3", "https://shop.test/cat?p=4"]
    core.close()


def test_static_cache_reuse_still_respects_a_smaller_fresh_page_bound():
    from grounder_tool.server.core import GrounderCore

    adapter = StaticScriptedAdapter(static_page_fixture(total=10))
    core = GrounderCore(adapter)
    warm = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=3)
    assert warm["data"]["coverage"]["pages"] == 3
    calls_after_warm = sum(len(call) for call in adapter.fetch_calls)

    bounded = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=1)
    assert bounded["data"]["coverage"]["pages"] == 1
    assert bounded["data"]["coverage"]["seen"] == 1
    assert len(bounded["data"]["rows"]) == 1
    assert bounded["next"]
    assert sum(len(call) for call in adapter.fetch_calls) == calls_after_warm

    resumed = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=1, cursor=bounded["next"])
    assert resumed["data"]["coverage"]["pages"] == 2
    assert resumed["data"]["coverage"]["seen"] == 2
    assert len(resumed["data"]["rows"]) == 2
    core.close()


def test_default_static_indexing_is_not_capped_at_twenty_pages():
    from grounder_tool.server.core import GrounderCore

    for total in (25, 120):
        adapter = StaticScriptedAdapter(static_page_fixture(total=total))
        core = GrounderCore(adapter)
        out = core.read_rows(
            "Products", scope="traverse", measures=[{"op": "max", "column": "price", "as": "best"}],
        )
        assert "error" not in out, out
        assert out["data"]["coverage"]["complete"] is True
        assert out["data"]["coverage"]["pages"] == total
        assert out["data"]["coverage"]["seen"] == total
        core.close()


def test_explicit_page_bound_does_not_mask_static_time_budget(monkeypatch):
    from grounder_tool.server.core import GrounderCore
    import grounder_tool.server.static_population as static_population

    monkeypatch.setattr(static_population, "STATIC_POPULATION_BATCH_SIZE", 2)
    adapter = StaticScriptedAdapter(static_page_fixture(total=30), delay=0.6)
    core = GrounderCore(adapter)
    out = core.read_rows(
        "Products", columns=["title"], scope="traverse", max_pages=5, population_time_budget_seconds=1,
    )
    assert "error" not in out, out
    assert out["data"]["coverage"]["stop_reason"] == "time_budget"
    assert out["data"]["coverage"]["pages"] < 5
    core.close()


def test_static_page_bound_uses_attempted_pages_when_a_fetch_fails():
    from grounder_tool.server.core import GrounderCore

    class FailingAdapter(StaticScriptedAdapter):
        def fetch_static_collections(self, surface, urls, **kwargs):
            out = super().fetch_static_collections(surface, urls, **kwargs)
            for item in out:
                if "p=2" in item["url"]:
                    item["ok"] = False
                    item["error"] = "boom"
                    item["collections"] = []
            return out

    adapter = FailingAdapter(static_page_fixture(total=10))
    core = GrounderCore(adapter)
    out = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=3, detail="full")
    assert "error" not in out, out
    coverage = out["data"]["coverage"]
    assert coverage["stop_reason"] == "page_bound"
    assert coverage["pages"] == 2
    assert coverage["static_index"]["pages_attempted"] == 3
    assert coverage["seen"] == 2
    core.close()


def test_static_cursor_resume_reuses_warm_cache_without_refetching():
    from grounder_tool.server.core import GrounderCore

    adapter = StaticScriptedAdapter(static_page_fixture(total=10))
    core = GrounderCore(adapter)
    warm = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=3)
    assert warm["data"]["coverage"]["pages"] == 3
    bounded = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=1)
    calls = sum(len(call) for call in adapter.fetch_calls)
    resumed = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=1, cursor=bounded["next"])
    assert resumed["data"]["coverage"]["pages"] == 2
    assert len(resumed["data"]["rows"]) == 2
    assert sum(len(call) for call in adapter.fetch_calls) == calls
    core.close()


def test_code_mode_rows_exposes_and_resumes_compact_cursor():
    from grounder_tool.server.core import GrounderCore

    adapter = StaticScriptedAdapter(static_page_fixture(total=10))
    core = GrounderCore(adapter)
    script = (
        "const a = await rows('Products', {columns:['title'], scope:'traverse', max_pages:1});"
        "const b = await rows('Products', {columns:['title'], scope:'traverse', max_pages:1, cursor:a.next});"
        "return {aNext:!!a.next, aRows:a.rows.length, bRows:b.rows.length, bSeen:b.coverage.seen};"
    )
    out = core.run(script)
    assert "error" not in out, out
    assert out["data"]["returned"] == {"aNext": True, "aRows": 1, "bRows": 2, "bSeen": 2}
    core.close()


def test_static_cursor_resume_uses_attempted_position_after_failed_pages():
    from grounder_tool.server.core import GrounderCore

    class SelectiveFailureAdapter(StaticScriptedAdapter):
        failing = {2}

        def fetch_static_collections(self, surface, urls, **kwargs):
            out = super().fetch_static_collections(surface, urls, **kwargs)
            for item in out:
                page_no = int(item["url"].rsplit("p=", 1)[1].split("&", 1)[0])
                if page_no in self.failing:
                    item["ok"] = False
                    item["error"] = "boom"
                    item["collections"] = []
            return out

    adapter = SelectiveFailureAdapter(static_page_fixture(total=10))
    core = GrounderCore(adapter)
    first = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=2, detail="full")
    assert first["data"]["coverage"]["pages"] == 1
    assert first["data"]["coverage"]["static_index"]["pages_attempted"] == 2
    calls = sum(len(call) for call in adapter.fetch_calls)
    resumed = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=1, cursor=first["next"], detail="full")
    assert "error" not in resumed, resumed
    coverage = resumed["data"]["coverage"]
    assert coverage["static_index"]["pages_attempted"] == 3
    assert coverage["pages"] == 2
    assert coverage["seen"] == 2
    assert sum(len(call) for call in adapter.fetch_calls) == calls + 1
    assert adapter.fetch_calls[-1] == ["https://shop.test/cat?p=3"]
    core.close()


def test_static_cursor_resume_does_not_rewind_after_two_failed_pages():
    from grounder_tool.server.core import GrounderCore

    class SelectiveFailureAdapter(StaticScriptedAdapter):
        failing = {2, 3}

        def fetch_static_collections(self, surface, urls, **kwargs):
            out = super().fetch_static_collections(surface, urls, **kwargs)
            for item in out:
                page_no = int(item["url"].rsplit("p=", 1)[1].split("&", 1)[0])
                if page_no in self.failing:
                    item["ok"] = False
                    item["error"] = "boom"
                    item["collections"] = []
            return out

    adapter = SelectiveFailureAdapter(static_page_fixture(total=10))
    core = GrounderCore(adapter)
    first = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=3, detail="full")
    assert first["data"]["coverage"]["pages"] == 1
    resumed = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=1, cursor=first["next"], detail="full")
    assert "error" not in resumed, resumed
    assert resumed["data"]["coverage"]["static_index"]["pages_attempted"] == 4
    assert resumed["data"]["coverage"]["pages"] == 2
    assert adapter.fetch_calls[-1] == ["https://shop.test/cat?p=4"]
    core.close()


def test_explicit_static_max_pages_above_default_is_honored_and_errors_are_counted_compactly():
    from grounder_tool.server.core import GrounderCore

    class FailingAdapter(StaticScriptedAdapter):
        def fetch_static_collections(self, surface, urls, **kwargs):
            out = super().fetch_static_collections(surface, urls, **kwargs)
            for item in out:
                if "p=2" in item["url"]:
                    item["ok"] = False
                    item["error"] = "boom"
                    item["collections"] = []
            return out

    bounded_core = GrounderCore(StaticScriptedAdapter(static_page_fixture(total=30)))
    bounded = bounded_core.read_rows("Products", columns=["title"], scope="traverse", max_pages=21)
    assert bounded["data"]["coverage"]["stop_reason"] == "page_bound"
    assert bounded["data"]["coverage"]["pages"] == 21
    bounded_core.close()

    failing_core = GrounderCore(FailingAdapter(static_page_fixture(total=10)))
    failed = failing_core.read_rows("Products", columns=["title"], scope="traverse", max_pages=2)
    assert failed["data"]["coverage"]["error_count"] == 1
    failing_core.close()

    unbounded = GrounderCore(StaticScriptedAdapter(static_page_fixture(total=30))).read_rows("Products", columns=["title"], scope="traverse")
    assert unbounded["data"]["coverage"]["pages"] == 30


def test_direct_query_and_sql_query_restore_static_indexing_compat_default():
    from grounder_tool.server.core import GrounderCore

    core = GrounderCore(StaticScriptedAdapter(static_page_fixture(total=25)))
    structured = core.query("s-1", "Products", columns=["title"], scope="traverse")
    assert "error" not in structured, structured
    assert structured["data"]["coverage"]["complete"] is True
    assert structured["data"]["coverage"]["seen"] == 25

    sql = core.sql_query("s-1", "Products", "SELECT title FROM products", scope="traverse")
    assert "error" not in sql, sql
    assert sql["data"]["coverage"]["complete"] is True
    assert len(sql["data"]["rows"]) == 25
    core.close()


def test_static_compact_error_count_is_uncapped_when_seven_pages_fail():
    from grounder_tool.server.core import GrounderCore

    class MostlyFailingAdapter(StaticScriptedAdapter):
        def fetch_static_collections(self, surface, urls, **kwargs):
            out = super().fetch_static_collections(surface, urls, **kwargs)
            for item in out:
                page_no = int(item["url"].rsplit("p=", 1)[1].split("&", 1)[0])
                if 2 <= page_no <= 8:
                    item["ok"] = False
                    item["error"] = "boom"
                    item["collections"] = []
            return out

    core = GrounderCore(MostlyFailingAdapter(static_page_fixture(total=10)))
    out = core.read_rows("Products", columns=["title"], scope="traverse", max_pages=8, detail="full")
    assert "error" not in out, out
    static = out["data"]["coverage"]["static_index"]
    assert len(static["errors"]) == 5
    assert static["error_count"] == 7

    compact_core = GrounderCore(MostlyFailingAdapter(static_page_fixture(total=10)))
    compact = compact_core.read_rows("Products", columns=["title"], scope="traverse", max_pages=8)
    assert compact["data"]["coverage"]["error_count"] == 7
    core.close()
    compact_core.close()


class PagedSizeAdapter:
    name = "web"

    def __init__(self, total: int, *, honor_limit: bool = True) -> None:
        self.total = total
        self.honor_limit = honor_limit
        self.requests: list[str] = []

    def fetch_static_collections(self, surface, urls, **kwargs):
        from urllib.parse import parse_qs, urlparse

        out = []
        for url in urls:
            self.requests.append(url)
            query = parse_qs(urlparse(url).query)
            size = int(query.get("limit", ["10"])[0]) if self.honor_limit else 10
            page_no = int(query.get("p", ["1"])[0])
            start = (page_no - 1) * size
            count = max(0, min(size, self.total - start))
            rows = [row(f"r{index}", f"Product {index}") for index in range(start, start + count)]
            item = coll("cards-1", rows).to_dict()
            item["coverage"]["total"] = self.total
            item.pop("pager", None)
            next_url = ""
            if start + count < self.total:
                next_url = f"https://shop.test/cat?p={page_no + 1}&limit={size}"
            out.append({
                "url": url,
                "finalUrl": url,
                "ok": True,
                "collections": [item],
                "pagination": {"next_url": next_url, "total": self.total},
            })
        return out


def sized_page_fixture(total: int = 37, rows: int = 10) -> Page:
    collection = Collection(
        "cards-1", "cards", "Products",
        [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
        [row(f"r{index}", f"Product {index}") for index in range(rows)],
        {"seen": rows, "total": total, "complete": False},
        {
            "next_ref": 1,
            "limiter": {
                "value": str(rows),
                "page_size": rows,
                "name": "limit",
                "options": [
                    {"value": "10", "label": "10"},
                    {"value": "20", "label": "20"},
                    {"value": "50", "label": "50"},
                ],
            },
        },
    )
    return Page(
        "p", "https://shop.test/cat", "shop", "Products", [800, 600], [800, 600],
        [Element(1, "link", "Next", "pager", href="/cat?p=2", node_id="n1")],
        collections=[collection],
    )


def test_static_population_uses_verified_larger_page_size_for_single_fetch():
    page = sized_page_fixture(total=37, rows=10)
    adapter = PagedSizeAdapter(37)
    result = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0], row_limit=100,
    )
    assert result is not None
    _page, merged, coverage = result
    assert adapter.requests == ["https://shop.test/cat?limit=50"]
    assert len(merged.rows) == 37
    assert coverage["complete"] is True
    assert coverage["page_size"] == 50
    assert coverage["pages_expected"] == 1
    assert coverage["static_index"]["page_size"] == 50


def test_static_population_falls_back_to_original_page_size_when_large_size_is_not_honored():
    page = sized_page_fixture(total=37, rows=10)
    adapter = PagedSizeAdapter(37, honor_limit=False)
    result = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0], row_limit=100,
    )
    assert result is not None
    _page, merged, coverage = result
    assert adapter.requests[0] == "https://shop.test/cat?limit=50"
    assert len(merged.rows) == 37
    assert len({item.key for item in merged.rows}) == 37
    assert [item.key for item in merged.rows][:12] == [*(f"r{index}" for index in range(12))]
    assert coverage["complete"] is True
    assert coverage["page_size"] == 10
    assert coverage["pages_expected"] == 4
    assert coverage["pages_seen"] == 4


def test_static_population_cursor_resume_reuses_verified_page_size_without_reprobing_first_page():
    page = sized_page_fixture(total=60, rows=10)
    adapter = PagedSizeAdapter(60)
    first = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
        row_limit=100, max_pages=1,
    )
    assert first is not None
    assert first[2]["page_size"] == 50
    assert first[2]["stop_reason"] == "page_bound"
    assert adapter.requests == ["https://shop.test/cat?limit=50"]

    cursor_state = {
        "rows": [item.to_dict() for item in first[1].rows],
        "static_index": first[2]["_static_resume"],
    }
    adapter.requests.clear()
    resumed = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
        row_limit=100, cursor_state=cursor_state,
    )
    assert resumed is not None
    assert resumed[2]["complete"] is True
    assert resumed[2]["page_size"] == 50
    assert resumed[2]["pages_expected"] == 2
    assert "https://shop.test/cat?limit=50" not in adapter.requests
    assert adapter.requests == ["https://shop.test/cat?limit=50&p=2"]

def test_larger_page_size_prefers_the_size_parameter_already_in_urls():
    page = sized_page_fixture(total=37, rows=10)
    page = Page(
        page.page_id, "https://shop.test/cat?product_list_limit=10", page.site, page.title,
        page.viewport, page.doc_size, page.elements, collections=page.collections,
    )
    page.elements[0].href = "/cat?p=2&product_list_limit=10"
    target = larger_page_size_target(page, page.collections[0], "https://shop.test/cat?p=2&product_list_limit=10")
    assert target is not None
    first_url, size, parameter = target
    assert size == 50
    assert parameter == "product_list_limit"
    assert "product_list_limit=50" in first_url
    assert "limit=50" not in first_url.replace("product_list_limit=50", "")

    page.elements[0].href = "/cat?p=2&discount=10"
    page = Page(
        page.page_id, "https://shop.test/cat?discount=10", page.site, page.title,
        page.viewport, page.doc_size, page.elements, collections=page.collections,
    )
    target = larger_page_size_target(page, page.collections[0], "https://shop.test/cat?p=2&discount=10")
    assert target is not None
    assert target[2] == "limit"


def test_static_population_cache_reuses_verified_page_size_without_reprobing_first_page():
    page = sized_page_fixture(total=60, rows=10)
    adapter = PagedSizeAdapter(60)
    cache = StaticPopulationCache()
    first = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
        row_limit=100, cache=cache, max_pages=1,
    )
    assert first is not None
    assert adapter.requests == ["https://shop.test/cat?limit=50"]

    second = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
        row_limit=100, cache=cache, max_pages=1,
    )
    assert second is not None
    assert second[2]["cache_reused"] is True
    assert second[2]["page_size"] == 50
    assert adapter.requests == ["https://shop.test/cat?limit=50"]


class TwelveRowStaticAdapter(StaticScriptedAdapter):
    def fetch_static_collections(self, surface, urls, **kwargs):
        self.fetch_calls.append(list(urls))
        out = []
        for url in urls:
            page_no = int(url.rsplit("p=", 1)[1].split("&", 1)[0])
            rows = [row(f"p{page_no}-{index}", f"Product {page_no}-{index}") for index in range(12)]
            item = coll("cards-1", rows).to_dict()
            item.pop("pager", None)
            out.append({"url": url, "finalUrl": url, "ok": True, "collections": [item]})
        return out


def twelve_row_catalog_page(total: int) -> Page:
    rows = [row(f"p1-{index}", f"Product 1-{index}") for index in range(12)]
    collection = coll("cards-1", rows)
    collection.coverage = {"seen": len(rows), "total": total, "complete": False}
    return Page(
        "p", "https://shop.test/cat", "shop", "Products", [800, 600], [800, 600],
        [Element(1, "link", "Next", "pager", href="/cat?p=2", node_id="n1")],
        collections=[collection],
    )


def test_unsorted_limit_static_read_fetches_exactly_enough_pages():
    from grounder_tool.server.core import GrounderCore

    page = twelve_row_catalog_page(12 * 2306)
    adapter = TwelveRowStaticAdapter(page)
    core = GrounderCore(adapter)
    result = core.read_rows("Products", limit=48, detail="full")
    assert "error" not in result, result
    coverage = result["data"]["coverage"]
    assert len(result["data"]["rows"]) == 48
    assert adapter.fetch_calls == [[
        "https://shop.test/cat?p=2", "https://shop.test/cat?p=3", "https://shop.test/cat?p=4",
    ]]
    assert 1 + sum(len(call) for call in adapter.fetch_calls) == 4
    assert coverage["pages"] == 4
    assert coverage["seen"] == 48
    assert coverage["complete"] is False
    assert coverage["stop_reason"] == "row_bound"
    assert result["data"]["answerability"]["definitive"] is False
    core.close()


def test_filtered_unsorted_static_read_stops_after_batch_reaches_limit():
    from grounder_tool.server.core import GrounderCore

    page = twelve_row_catalog_page(12 * 200)
    for item in page.collections[0].rows:
        item.cells[0].text = f"wanted {item.key}"
    adapter = TwelveRowStaticAdapter(page)
    original_fetch = adapter.fetch_static_collections

    def matching_fetch(surface, urls, **kwargs):
        out = original_fetch(surface, urls, **kwargs)
        for item in out:
            for collection in item["collections"]:
                for raw_row in collection["rows"]:
                    raw_row["cells"][0]["text"] = f"wanted {raw_row['key']}"
        return out

    adapter.fetch_static_collections = matching_fetch
    core = GrounderCore(adapter)
    result = core.read_rows("Products", where=["title", "contains", "wanted"], limit=24, detail="full")
    assert "error" not in result, result
    coverage = result["data"]["coverage"]
    assert len(result["data"]["rows"]) == 24
    assert len(adapter.fetch_calls) == 1
    assert coverage["complete"] is False
    assert coverage["stop_reason"] == "matched_row_bound"
    assert result["data"]["answerability"]["definitive"] is False
    core.close()


def test_unsorted_limit_static_read_tops_up_after_short_and_duplicate_pages():
    from grounder_tool.server.core import GrounderCore

    page = twelve_row_catalog_page(12 * 200)
    adapter = TwelveRowStaticAdapter(page)
    original_fetch = adapter.fetch_static_collections

    def irregular_fetch(surface, urls, **kwargs):
        out = original_fetch(surface, urls, **kwargs)
        for item in out:
            page_no = int(item["url"].rsplit("p=", 1)[1].split("&", 1)[0])
            rows = item["collections"][0]["rows"]
            if page_no == 2:
                item["collections"][0]["rows"] = rows[:6]
            elif page_no == 3:
                for index, raw_row in enumerate(item["collections"][0]["rows"]):
                    raw_row["key"] = f"p1-{index}"
        return out

    adapter.fetch_static_collections = irregular_fetch
    core = GrounderCore(adapter)
    result = core.read_rows("Products", limit=48, detail="full")
    assert "error" not in result, result
    coverage = result["data"]["coverage"]
    assert len(result["data"]["rows"]) == 48
    assert [len(call) for call in adapter.fetch_calls] == [3, 2]
    assert coverage["pages"] == 6
    assert coverage["seen"] == 48
    assert coverage["stop_reason"] == "row_bound"
    core.close()


def test_static_deadline_exhausted_before_probe_fetches_nothing(monkeypatch):
    import grounder_tool.server.static_population as population

    monkeypatch.setattr(population.time, "monotonic", lambda: 10.0)
    page = sized_page_fixture(total=60)
    adapter = PagedSizeAdapter(60)
    result = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
        row_limit=100, time_budget_seconds=0,
    )
    assert adapter.requests == []
    assert result[2]["stop_reason"] == "time_budget"
    assert result[2]["static_index"]["next_url_index"] == 0
    assert result[2]["static_index"]["error_count"] == 0


def test_static_larger_page_probe_spends_same_deadline_as_pagination(monkeypatch):
    import grounder_tool.server.static_population as population

    now = [10.0]
    monkeypatch.setattr(population.time, "monotonic", lambda: now[0])

    class SlowProbe(PagedSizeAdapter):
        def fetch_static_collections(self, surface, urls, *, deadline, **kwargs):
            assert deadline == 11.0
            result = super().fetch_static_collections(surface, urls, **kwargs)
            now[0] = deadline
            return result

    page = sized_page_fixture(total=60)
    adapter = SlowProbe(60, honor_limit=False)
    result = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
        row_limit=100, time_budget_seconds=1,
    )
    assert adapter.requests == ["https://shop.test/cat?limit=50"]
    assert result[2]["stop_reason"] == "time_budget"
    assert result[2]["static_index"]["next_url_index"] == 0


def test_static_partial_batch_resumes_at_first_unfinished_page_in_order(monkeypatch):
    import grounder_tool.server.static_population as population

    monkeypatch.setattr(population.time, "monotonic", lambda: 10.0)
    page = static_page_fixture(total=5)

    class PartialAdapter(StaticScriptedAdapter):
        partial = True

        def fetch_static_collections(self, surface, urls, *, deadline, **kwargs):
            assert deadline == 11.0
            results = super().fetch_static_collections(surface, urls, **kwargs)
            if self.partial:
                self.partial = False
                results[1] = {"url": urls[1], "ok": False, "deadline_exceeded": True}
            return results

    adapter = PartialAdapter(page)
    first = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
        row_limit=100, time_budget_seconds=1,
    )
    assert [item.key for item in first[1].rows] == ["p1-0", "p2-0"]
    assert first[2]["stop_reason"] == "time_budget"
    assert first[2]["static_index"]["next_url_index"] == 1
    assert first[2]["static_index"]["error_count"] == 0
    cursor = {"rows": [item.to_dict() for item in first[1].rows], "static_index": first[2]["_static_resume"]}
    resumed = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
        row_limit=100, cursor_state=cursor, time_budget_seconds=1,
    )
    assert adapter.fetch_calls[-1][0] == "https://shop.test/cat?p=3"
    assert [item.key for item in resumed[1].rows] == [f"p{index}-0" for index in range(1, 6)]
    assert resumed[2]["complete"] is True


def test_static_adapter_short_prefix_can_resume_without_skipping_pages():
    page = static_page_fixture(total=5)

    class PrefixAdapter(StaticScriptedAdapter):
        def fetch_static_collections(self, surface, urls, *, concurrency, max_rows, deadline):
            return super().fetch_static_collections(surface, urls[:1])

    adapter = PrefixAdapter(page)
    cache = StaticPopulationCache()
    result = None
    for _ in range(4):
        result = static_catalog_population(
            adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
            row_limit=100, cache=cache,
        )
    assert [item.key for item in result[1].rows] == [f"p{index}-0" for index in range(1, 6)]
    assert result[2]["complete"] is True
    assert result[2]["static_index"]["error_count"] == 0


def test_static_gap_retries_only_missing_page_and_restores_pending_cursor_pages():
    page = static_page_fixture(total=5)

    class GapAdapter(StaticScriptedAdapter):
        attempts = 0

        def fetch_static_collections(self, surface, urls, **kwargs):
            results = super().fetch_static_collections(surface, urls, **kwargs)
            self.attempts += 1
            if self.attempts < 3:
                results[0] = {"url": urls[0], "ok": False, "deadline_exceeded": True}
            return results

    adapter = GapAdapter(page)
    cursor = None
    for attempt in range(3):
        result = static_catalog_population(
            adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
            row_limit=100, cursor_state=cursor,
        )
        if attempt < 2:
            assert [item.key for item in result[1].rows] == ["p1-0"]
            assert result[2]["complete"] is False
            assert result[2]["static_index"]["pending_pages"] == 3
        cursor = {"rows": [item.to_dict() for item in result[1].rows], "static_index": result[2]["_static_resume"]}
    assert adapter.fetch_calls[1:] == [["https://shop.test/cat?p=2"]] * 2
    assert [item.key for item in result[1].rows] == [f"p{index}-0" for index in range(1, 6)]
    assert result[2]["complete"] is True


def test_static_repeated_gap_stops_after_bounded_reads_without_skipping_or_refetching():
    page = static_page_fixture(total=5)

    class StalledAdapter(StaticScriptedAdapter):
        def fetch_static_collections(self, surface, urls, **kwargs):
            results = super().fetch_static_collections(surface, urls, **kwargs)
            results[0] = {"url": urls[0], "ok": False, "timeout": True}
            return results

    adapter = StalledAdapter(page)
    cache = StaticPopulationCache()
    cursor = None
    for _ in range(5):
        result = static_catalog_population(
            adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
            row_limit=100, cache=cache, cursor_state=cursor,
        )
        assert [item.key for item in result[1].rows] == ["p1-0"]
        assert result[2]["complete"] is False
        cursor = {"rows": [item.to_dict() for item in result[1].rows], "static_index": result[2]["_static_resume"]}
    assert adapter.fetch_calls[1:] == [["https://shop.test/cat?p=2"]] * 2
    assert result[2]["stop_reason"] == "static_fetch_incomplete"
    assert result[2]["static_index"]["next_url_index"] == 0
    assert "3 reads without advancing past page 2" in result[2]["end_evidence"]


def test_static_pending_pages_respect_resume_page_bound():
    page = static_page_fixture(total=5)

    class GapAdapter(StaticScriptedAdapter):
        first = True

        def fetch_static_collections(self, surface, urls, **kwargs):
            results = super().fetch_static_collections(surface, urls, **kwargs)
            if self.first:
                self.first = False
                results[0] = {"url": urls[0], "ok": False, "deadline_exceeded": True}
            return results

    adapter = GapAdapter(page)
    result = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0], row_limit=100,
    )
    cursor = {"rows": [item.to_dict() for item in result[1].rows], "static_index": result[2]["_static_resume"]}
    resumed = static_catalog_population(
        adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
        row_limit=100, cursor_state=cursor, max_pages=1,
    )
    assert [item.key for item in resumed[1].rows] == ["p1-0", "p2-0"]
    assert resumed[2]["stop_reason"] == "page_bound"
    assert len(resumed[2]["_static_resume"]["pending_pages"]) == 3


def test_static_pending_pages_respect_row_bound_and_can_resume_after_it():
    page = static_page_fixture(total=5)

    class GapAdapter(StaticScriptedAdapter):
        first = True

        def fetch_static_collections(self, surface, urls, **kwargs):
            results = super().fetch_static_collections(surface, urls, **kwargs)
            if self.first:
                self.first = False
                results[0] = {"url": urls[0], "ok": False, "deadline_exceeded": True}
            return results

    adapter = GapAdapter(page)
    cursor = None
    for bound in (100, 2, 100):
        result = static_catalog_population(
            adapter=adapter, surface="s", initial_page=page, initial_collection=page.collections[0],
            row_limit=bound, cursor_state=cursor,
        )
        if bound == 2:
            assert [item.key for item in result[1].rows] == ["p1-0", "p2-0"]
            assert result[2]["stop_reason"] == "row_bound"
            assert len(result[2]["_static_resume"]["pending_pages"]) == 3
        cursor = {"rows": [item.to_dict() for item in result[1].rows], "static_index": result[2]["_static_resume"]}
    assert len(adapter.fetch_calls) == 2
    assert result[2]["complete"] is True
    assert [item.key for item in result[1].rows] == [f"p{index}-0" for index in range(1, 6)]

def test_fresh_static_read_can_recover_after_stalled_continuation_without_refetching_completed_pages():
    page = static_page_fixture(total=5)

    class RecoveringAdapter(StaticScriptedAdapter):
        def fetch_static_collections(self, surface, urls, **kwargs):
            results = super().fetch_static_collections(surface, urls, **kwargs)
            if len(self.fetch_calls) <= 3:
                results[0] = {"url": urls[0], "ok": False, "timeout": True}
            return results

    from grounder_tool.server.core import GrounderCore

    adapter = RecoveringAdapter(page)
    core = GrounderCore(adapter)
    try:
        args = {"collection": "Products", "columns": ["title"], "scope": "traverse"}
        result = core.read_rows(**args)
        for _ in range(2):
            assert result["data"]["coverage"]["stop_reason"] == "time_budget"
            result = core.read_rows(**result["data"]["coverage_guidance"]["next_call"]["arguments"])
        assert result["data"]["coverage"]["stop_reason"] == "static_fetch_incomplete"
        assert not result.get("next")
        assert "without a cursor" in result["data"]["continuation_action"]
        assert len(adapter.fetch_calls) == 3
        fresh = core.read_rows(**args)
        assert fresh["data"]["coverage"]["complete"] is True
        assert fresh["data"]["rows"] == [[f"Product {i}-0"] for i in range(1, 6)]
        assert adapter.fetch_calls[1:] == [["https://shop.test/cat?p=2"]] * 3
    finally:
        core.close()
