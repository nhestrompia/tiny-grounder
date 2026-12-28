from __future__ import annotations

from dataclasses import replace

import pytest

from grounder_tool.server.errors import ServerError
from grounder_tool.server.query_api import QueryOperationsMixin, QueryRequest, compact_query_data
from test_server_native_sort import paged_native_sort_core, row


def native_read(monkeypatch, *, integrity="clean", filtered=True, detail="full", complete=False):
    """Supply deterministic static-scan outcomes without I/O or time-budget sleeps."""
    core, _adapter, _url = paged_native_sort_core()

    def scan(**kwargs):
        collection = kwargs["initial_collection"]
        rows = [row(f"r{i}", f"Match {i}", 60 - i) for i in range(6)]
        counts = [2, 2, 2]
        succeeded = [True, True, True]
        index = {"pages_attempted": 3, "page_size": 2}
        if integrity == "error":
            index["error_count"] = 1
        elif integrity == "error_list":
            index["errors"] = [{"error": "failed"}]
        elif integrity == "failed_page":
            succeeded[1] = False
        elif integrity == "missing_success":
            succeeded.pop()
        elif integrity == "missing_count":
            counts.pop()
        elif integrity == "short_page":
            counts[1] = 1
            rows.pop()
        elif integrity == "short_final":
            counts[-1] = 1
            rows.pop()
        total = len(rows) if complete else 18
        coverage = {
            "seen": len(rows), "total": total, "complete": complete,
            "pages": 3, "stop_reason": "matched_row_bound",
            "static_index": index,
            "_static_resume": {"page_succeeded": succeeded, "page_row_counts": counts},
        }
        merged = replace(collection, rows=rows, coverage=coverage)
        page = replace(kwargs["initial_page"], collections=[merged])
        return page, merged, coverage

    monkeypatch.setattr("grounder_tool.server.query_api.static_catalog_population", scan)
    try:
        out = core.read_rows(
            "Products", columns=["title", "price"],
            where=["title", "contains", "match"] if filtered else None,
            sort="-price", limit=3, scope="traverse", detail=detail,
        )
        assert "error" not in out, out
        return out["data"]
    finally:
        core.close()


@pytest.mark.parametrize("filtered", [False, True])
@pytest.mark.parametrize("integrity", ["error", "error_list", "failed_page", "missing_success", "missing_count", "short_page"])
def test_enough_rows_do_not_prove_a_native_prefix_with_gaps(monkeypatch, filtered, integrity):
    data = native_read(monkeypatch, integrity=integrity, filtered=filtered)
    assert len(data["rows"]) == 3
    assert data["coverage"]["query_sufficient"] is False
    assert not data["coverage"].get("best_first_definitive")
    assert data["answerability"]["definitive"] is False
    assert data["answerability"]["winner_definitive"] is False
    assert "not a definitive ranked prefix" in data["coverage"]["end_evidence"]
    assert "not a definitive population winner" in " ".join(data["warnings"])


@pytest.mark.parametrize("filtered", [False, True])
def test_clean_native_prefix_remains_sufficient(monkeypatch, filtered):
    data = native_read(monkeypatch, filtered=filtered)
    assert data["coverage"]["query_sufficient"] is True
    assert data["answerability"]["definitive"] is True
    assert data["answerability"]["winner_definitive"] is True
    assert not data["coverage"]["complete"]
    if not filtered:
        assert "site results in price desc order only" in data["coverage"]["definitive_for"]
        assert compact_query_data(data)["coverage"]["definitive_for"] == data["coverage"]["definitive_for"]


def test_errors_cannot_be_overridden_by_a_complete_flag_or_row_total(monkeypatch):
    data = native_read(monkeypatch, integrity="error", complete=True)
    assert data["coverage"]["complete"] is False
    assert data["coverage"]["query_sufficient"] is False
    assert data["answerability"]["definitive"] is False


def test_legitimate_short_final_page_is_complete(monkeypatch):
    data = native_read(monkeypatch, integrity="short_final", complete=True)
    assert data["coverage"]["complete"] is True
    assert data["coverage"]["query_sufficient"] is True


def test_compact_failed_prefix_keeps_integrity_evidence(monkeypatch):
    data = native_read(monkeypatch, integrity="failed_page", detail="compact")
    assert data["coverage"]["query_sufficient"] is False
    assert "not a definitive ranked prefix" in data["coverage"]["end_evidence"]
    assert "not a definitive population winner" in " ".join(data["warnings"])


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_best_first_winner_is_distinct_from_the_entire_requested_result(detail):
    core, _adapter, _url = paged_native_sort_core()
    try:
        out = core.read_rows(
            "Products", columns=["title", "price"], where=["title", "contains", "ordinary"],
            sort="-price", scope="traverse", max_pages=1, detail=detail,
        )
        assert "error" not in out, out
        data = out["data"]
        assert data["coverage"]["query_sufficient"] is False
        assert data["coverage"]["best_first_definitive"] is True
        assert "first returned row" in " ".join(data["warnings"])
        assert "not a definitive population winner" not in " ".join(data["warnings"])
        assert "first returned row is definitive" in data["coverage_guidance"]["action"]
        if detail == "full":
            assert data["answerability"]["definitive"] is False
            assert data["answerability"]["winner_definitive"] is True
            assert "entire requested result is incomplete" in data["answerability"]["reason"]
    finally:
        core.close()


def test_gap_result_does_not_authorize_an_extremum(monkeypatch):
    data = native_read(monkeypatch, integrity="failed_page", filtered=False)
    request = QueryRequest(
        surface="s-1", collection="Products", columns=None, where=None,
        group_by=None, measures=["max(price)"], sort=None, limit=None,
        scope="traverse", cursor=None, max_pages=3, collection_match=None,
    )
    with pytest.raises(ServerError, match="incomplete population coverage"):
        QueryOperationsMixin._check_global_coverage(request, data["coverage"])


def test_common_compact_receipt_does_not_gain_diagnostics():
    data = {"coverage": {"seen": 1, "total": 1, "complete": True}, "rows": [[1]], "answerability": {"definitive": True}}
    assert compact_query_data(data) == {
        "coverage": {"seen": 1, "total": 1, "complete": True},
        "partial": False, "row_count": 1, "rows": [[1]],
    }
