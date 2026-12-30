"""Synthetic broad-search replays; no captured values or live adapters."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from grounder.records import Cell, Element
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.query_api import (
    QueryRequest, _ranked_search_evidence, compact_query_data,
)
from tests.test_server_native_sort import NativeSortAdapter, catalog_page, paged_native_sort_core, row


def search_page():
    page = catalog_page(
        "https://example.test/results?q=ceramic&q=blue&product_list_order=price&product_list_dir=desc",
        [row("a", "Same title", 30), row("b", "Same title", 20), row("c", "Same title", 10)],
        sort_value="price", descending_control=False, total=60, pager=False,
    )
    collection = page.collections[0]
    collection.columns.append({"id": "material", "label": "Material"})
    for item, material in zip(collection.rows, ["steel", "ceramic", "ceramic"]):
        item.cells.append(Cell("material", material))
    collection.filter = "source facet: blue"
    return page


def replay(*, detail="compact", where=None, page=None, sort="-price"):
    core = GrounderCore(NativeSortAdapter(page or search_page()))
    try:
        out = core.read_rows(
            "Products", columns=["title", "material", "price"], where=where,
            sort=sort, limit=1, scope="traverse", detail=detail,
        )
        assert "error" not in out, out
        return out["data"]
    finally:
        core.close()


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_native_search_prefix_does_not_imply_search_terms_are_row_predicates(detail):
    data = replay(detail=detail)
    evidence = data["ranked_search"]
    assert evidence["where"] == []
    assert evidence["guarantee"] == "requested_query"
    assert "predicate_template" not in evidence
    assert evidence["where_example"] == [["title", "contains", "<user-confirmed substring>"]]
    if detail == "compact":
        assert evidence["site_search"] == [["q", "ceramic"], ["q", "blue"]]
        assert data["scope"]["source_filter"] == "source facet: blue"
        assert data["coverage"]["native_sort"]["field"] == "price"
        assert "apply where" in data["coverage"]["definitive_for"]
    else:
        assert evidence["source_query"] == [["q", "ceramic"], ["q", "blue"]]
        assert evidence["source_filter"] == "source facet: blue"
        assert evidence["source_match"] == "site_defined"
        assert evidence["sort"] == [{"key": "price", "direction": "desc", "type": "column"}]
        assert evidence["ordering"] == "native"
        assert evidence["guarantee_scope"] == "source_results_with_explicit_where_only"
        assert evidence["next_step"]["columns"] == ["title", "price", "material"]
    assert data["coverage"]["query_sufficient"] is True
    assert data["coverage"]["complete"] is False
    assert data["rows"][0][1] == "steel"  # Deliberately irrelevant; never silently filtered.


def test_one_corrected_read_preserves_rank_and_uses_explicit_attribute_predicate():
    data = replay(where=["material", "eq", "ceramic"])
    evidence = data["ranked_search"]
    assert evidence["where"] == [{"column": "material", "op": "eq", "value": "ceramic"}]
    assert data["coverage"]["native_sort"]["direction"] == "desc"
    assert evidence["guarantee"] == "requested_query"
    assert data["coverage"]["best_first_definitive"] is True
    assert data["rows"][0][1] == "ceramic"
    assert data["rows"][0][2]["value"] == 20


@pytest.mark.parametrize("sort", ["-price", "price desc", "-Price"])
def test_only_exact_sort_echo_is_omitted_from_compact_search(sort):
    compact = replay(sort=sort)
    full = replay(sort=sort, detail="full")
    notes = full["interpreted_as"]
    assert any(n["field"] == "sort" and n["given"] == sort for n in notes)
    assert compact.get("interpreted_as", []) == ([] if sort == "-price" else notes)
    assert compact["coverage"]["native_sort"]["field"] == "price"
    assert compact["coverage"]["native_sort"]["direction"] == "desc"


@pytest.mark.parametrize("term,guarantee", [("ordinary", "first_match"), ("unseen", "sample_only")])
def test_bounded_compact_search_proves_only_the_observed_prefix(term, guarantee):
    core, adapter, _ = paged_native_sort_core()
    try:
        adapter.page = adapter.sorted_page
        adapter.page.url += "&q=ordinary"
        adapter.page.elements[0].href += "&q=ordinary"
        data = core.read_rows(
            "Products", columns=["title", "price"], where=["title", "contains", term],
            sort="-price", scope="traverse", max_pages=1, detail="compact",
        )["data"]
        ranked = data["ranked_search"]
        assert ranked["site_search"] == [["q", "ordinary"]]
        assert ranked["where"] == [{"column": "title", "op": "contains", "value": term}]
        assert ranked["guarantee"] == guarantee
        assert data["coverage"]["complete"] is False
        assert data["coverage"]["query_sufficient"] is False
        assert bool(data["coverage"].get("best_first_definitive")) == (guarantee == "first_match")
        assert [row[0] for row in data["rows"]] == (["Ordinary high"] if guarantee == "first_match" else [])
    finally:
        core.close()


def request(**changes):
    base = QueryRequest("web", "cards-1", None, None, None, None,
                        [{"column": "price", "direction": "desc"}], 1,
                        "traverse", None, 1, None)
    return replace(base, **changes)


@pytest.mark.parametrize(
    "coverage,answerability,expected",
    [
        ({"query_sufficient": True, "native_sort": {"field": "price"}},
         {"definitive": True, "winner_definitive": True}, "requested_query"),
        ({"best_first_definitive": True, "native_sort": {"field": "price"}},
         {"definitive": False, "winner_definitive": True}, "first_match"),
        ({"native_sort": {"field": "price"}, "error_count": 1},
         {"definitive": False, "winner_definitive": False}, "sample_only"),
        ({}, {"definitive": False, "winner_definitive": False}, "sample_only"),
    ],
)
def test_guarantee_respects_existing_coverage_proof(coverage, answerability, expected):
    page = search_page()
    data = {
        "coverage": {"seen": 3, "total": 60, "complete": False, **coverage},
        "answerability": answerability, "filters": [{"column": "material", "op": "eq", "value": "ceramic"}],
        "sort": [{"key": "price", "direction": "desc", "type": "column"}],
    }
    evidence = _ranked_search_evidence(data, page, page.collections[0], request())
    assert evidence["guarantee"] == expected
    assert evidence["ordering"] == ("native" if coverage.get("native_sort") else "local")
    assert evidence["where"] == data["filters"]


@pytest.mark.parametrize("kind", ["ordinary", "unranked", "complete", "small", "desktop", "sql", "aggregate", "unknown_total"])
def test_targeted_scope_does_not_expand_ordinary_receipts(kind):
    page = search_page()
    collection = page.collections[0]
    req = request()
    data = {"coverage": {"seen": 3, "total": 60, "complete": False},
            "answerability": {"definitive": False, "winner_definitive": False}}
    if kind == "ordinary":
        page.url = "https://example.test/catalog?sort=price"
        collection.filter = ""
    elif kind == "unranked":
        req = replace(req, sort=None)
    elif kind == "complete":
        data["coverage"].update(seen=60, complete=True)
    elif kind == "small":
        data["coverage"]["total"] = 6
    elif kind == "desktop":
        page.url = "ax://window"
    elif kind == "sql":
        req = replace(req, sql="select * from rows")
    elif kind == "aggregate":
        req = replace(req, measures=[{"op": "max", "column": "price"}])
    elif kind == "unknown_total":
        data["coverage"]["total"] = None
    result = _ranked_search_evidence(data, page, collection, req)
    assert (result is not None) == (kind == "unknown_total")


def test_source_query_is_allowlisted_and_not_split_into_implicit_and_terms():
    page = search_page()
    page.url = "https://example.test/results?query=blue+ceramic&token=secret&p=3&sort=price"
    collection = page.collections[0]
    collection.filter = ""
    data = {"coverage": {"seen": 3, "total": 60, "complete": False},
            "answerability": {"definitive": False, "winner_definitive": False}}
    evidence = _ranked_search_evidence(data, page, collection, request())
    assert evidence["source_query"] == [["query", "blue ceramic"]]
    assert evidence["where"] == []
    assert "secret" not in json.dumps(evidence)
    assert "source_filter" not in evidence


def test_source_filter_without_recognized_search_parameter_is_retained():
    page = search_page()
    page.url = "https://example.test/results?custom=blue"
    data = {"coverage": {"seen": 3, "total": 60, "complete": False},
            "scope": {"source_filter": page.collections[0].filter},
            "answerability": {"definitive": False, "winner_definitive": False}}
    evidence = _ranked_search_evidence(data, page, page.collections[0], request())
    assert evidence["source_filter"] == "source facet: blue"
    assert "source_query" not in evidence
    assert evidence["where"] == []


def test_compact_search_limits_url_echo_and_keeps_source_provenance():
    page = search_page()
    page.url += "&q=" + "x" * 300
    data = replay(page=page)
    assert data["ranked_search"]["site_search_omitted"]
    assert "x" * 300 not in json.dumps(data)
    assert "source_filter" in data["scope"]


@pytest.mark.parametrize("where", [None, ["material", "eq", "ceramic"]])
def test_compact_receipt_is_smaller_than_original_and_preserves_rows_and_proof(where):
    data = replay(where=where)
    full = replay(detail="full", where=where)
    baseline = compact_query_data({key: value for key, value in full.items() if key != "ranked_search"})
    assert data["rows"] == baseline["rows"]
    for key in ("complete", "seen", "total", "query_sufficient", "best_first_definitive"):
        assert data["coverage"].get(key) == baseline["coverage"].get(key)
    assert len(json.dumps(data)) < len(json.dumps(baseline))


@pytest.mark.parametrize("detail", ["compact", "full"])
@pytest.mark.parametrize("scope", ["visible", "loaded", "traverse"])
def test_failed_search_template_replays_in_one_corrected_public_read(detail, scope):
    class UnorderedSearchAdapter(NativeSortAdapter):
        def evaluate_readonly(self, surface, script, arg=None):
            return []

    page = search_page()
    page.url = "https://example.test/results?q=ceramic&q=blue"
    # A bounded population with a real pager, but no native ordering controls.
    page.elements = [Element(1, "link", "Next", "pager", href="?q=ceramic&q=blue&p=2", node_id="next")]
    page.collections[0].pager = {"next_ref": 1}
    for item, title in zip(page.collections[0].rows, ["Other high", "Eligible middle", "Eligible low"]):
        item.cells[0].text = title
    adapter = UnorderedSearchAdapter(page)
    core = GrounderCore(adapter)
    try:
        initial = core.read_rows(
            "Products", surface="s-1", columns=["title", "material", "price"],
            sort="-price", limit=1, scope=scope, max_pages=1, detail=detail,
            population_time_budget_seconds=2,
        )
        assert "error" not in initial, initial
        data = initial["data"]
        ranked = data["ranked_search"]
        assert ranked["guarantee"] == "sample_only"
        assert ranked["where"] == []
        template = ranked["predicate_template"]
        assert template["tool"] == "read_rows"
        arguments = json.loads(json.dumps(template["arguments"]))
        assert arguments == {
            "surface": "s-1", "collection": "cards-1", "scope": scope,
            "sort": [{"column": "price", "direction": "desc"}], "limit": 1,
            "where": [["title", "contains", "<user-confirmed substring>"]],
            "columns": ["title", "material", "price"], "max_pages": 1,
            "population_time_budget_seconds": 2,
        }
        assert "user-confirmed" in template["note"]
        assert "cursor" not in arguments
        assert data["rows"][0][0] == "Other high"
        reads_before = adapter.extract_count
        # This eligibility comes from the caller, never from URL search terms.
        arguments["where"][0][2] = "Eligible"
        corrected = core.read_rows(**arguments)
        assert "error" not in corrected, corrected
        result = corrected["data"]
        assert result["rows"][0][0] == "Eligible middle"
        assert result["rows"][0][2]["value"] == 20
        assert result["ranked_search"]["where"] == [
            {"column": "title", "op": "contains", "value": "Eligible"},
        ]
        assert result["ranked_search"]["guarantee"] == "sample_only"
        assert "predicate_template" not in result["ranked_search"]
        assert result["coverage"]["complete"] is False
        assert result["scope"]["source_filter"] == "source facet: blue"
        assert adapter.page.url == page.url
        assert adapter.open_targets == []
        assert adapter.extract_count - reads_before == reads_before  # One ordinary read, no discovery calls.
        if detail == "compact":
            receipt_bytes = len(json.dumps(data, separators=(",", ":")).encode())
            baseline = json.loads(json.dumps(data))
            del baseline["ranked_search"]["predicate_template"]
            added_bytes = receipt_bytes - len(json.dumps(baseline, separators=(",", ":")).encode())
            assert added_bytes < 500
    finally:
        core.close()


@pytest.mark.parametrize("kind", ["ambiguous", "numeric", "missing_type", "existing_where", "first_match", "header_collision"])
def test_predicate_template_requires_unambiguous_supported_text_and_failed_unfiltered_read(kind):
    page = search_page()
    collection = page.collections[0]
    req = request(cursor="stale-cursor")
    data = {
        "coverage": {"seen": 3, "total": 60, "complete": False},
        "answerability": {"definitive": False, "winner_definitive": False},
        "column_types": {"title": "string", "material": "string", "price": "number"},
    }
    if kind == "ambiguous":
        collection.columns.append({"id": "name", "label": "Name"})
        data["column_types"]["name"] = "string"
    elif kind == "numeric":
        data["column_types"] = {"title": "number", "price": "number"}
    elif kind == "missing_type":
        del data["column_types"]
    elif kind == "existing_where":
        req = replace(req, where=[["material", "eq", "ceramic"]])
    elif kind == "first_match":
        data["answerability"]["winner_definitive"] = True
    elif kind == "header_collision":
        collection.columns.append({"id": "other", "label": "title"})
        data["column_types"] = {"title": "string", "price": "number"}
    evidence = _ranked_search_evidence(data, page, collection, req)
    assert "predicate_template" not in evidence


def test_single_text_column_template_omits_old_cursor_and_implicit_page_budget():
    page = search_page()
    collection = page.collections[0]
    collection.columns[0] = {"id": "description", "label": "Description"}
    data = {
        "coverage": {"seen": 3, "total": None, "complete": False},
        "answerability": {"definitive": False, "winner_definitive": False},
        "column_types": {"description": "string", "price": "number"},
    }
    evidence = _ranked_search_evidence(
        data, page, collection, request(cursor="stale-cursor", max_pages_explicit=False),
    )
    arguments = evidence["predicate_template"]["arguments"]
    assert arguments["where"] == [["description", "contains", "<user-confirmed substring>"]]
    assert "cursor" not in arguments
    assert "max_pages" not in arguments
