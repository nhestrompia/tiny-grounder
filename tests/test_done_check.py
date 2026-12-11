"""Offline tests for the optional done self-check."""

from __future__ import annotations

import json

from grounder.records import Cell, Collection, Page, Row
from grounder_tool.server.bench import BenchRecorder
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.done_check import EvidenceIndex, done_check_payload


class StaticAdapter:
    name = "static"
    capabilities = {"extract": True}
    capability_notes = {}

    def __init__(self, page: Page) -> None:
        self.page = page

    def list_surfaces(self):
        return [{"id": "s", "kind": "web", "title": self.page.title, "active": True}]

    def extract(self, surface):
        return self.page

    def close(self):
        pass


def products_page(*, complete: bool = True, sort: str = "", filter_: str = "") -> Page:
    rows = [
        Row("r1", cells=[Cell("name", "Alpha"), Cell("price", "$10.00", 10.0, "$")]),
        Row("r2", cells=[Cell("name", "Bob"), Cell("price", "$20.00", 20.0, "$")]),
    ]
    coverage = {"seen": 2, "total": 2 if complete else 4, "complete": complete}
    collection = Collection(
        "products", "table", "Products",
        [{"id": "name", "label": "Name"}, {"id": "price", "label": "Price"}],
        rows, coverage, sort=sort, filter=filter_,
    )
    return Page("p", "http://x/orders", "x", "Orders", [800, 600], [800, 600], [], collections=[collection])


def core_for(page: Page) -> GrounderCore:
    return GrounderCore(StaticAdapter(page))


def compact(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def read_evidence(*, complete: bool = True, query_sufficient: bool | None = None, best_first: bool = False) -> EvidenceIndex:
    coverage = {"seen": 2, "total": 2 if complete else 4, "complete": complete}
    if query_sufficient is not None:
        coverage["query_sufficient"] = query_sufficient
    if best_first:
        coverage["best_first_definitive"] = True
        coverage["definitive_for"] = "first 2 matched rows in price desc order"
    evidence = EvidenceIndex()
    evidence.add_envelope("read_rows", {
        "coverage": coverage,
        "collection": "Products",
        "headers": ["Name", "Price"],
        "row_count": 2,
        "rows": [["Alpha", "$10.00"], ["Bob", "$20.00"]],
    })
    return evidence


def test_done_default_and_explicit_false_response_is_byte_identical():
    core = core_for(products_page())
    try:
        expected = (
            '{"surface":"s","revision":0,"kind":"done","data":'
            '{"acknowledged":true,"result":{"type":"answered","value":"Alpha"}}}'
        )
        assert compact(core.done({"answered": "Alpha"})) == expected
        assert compact(core.done({"answered": "Alpha"}, check=False)) == expected
    finally:
        core.close()


def test_answer_grounding_accepts_returned_count_sum_currency_and_prose():
    evidence = read_evidence()
    for value in ("Alpha", 2, 30, "$30", "USD 30", "Alpha is the answer"):
        assert done_check_payload({"type": "answered", "value": value}, None, None, evidence) == {"ok": True}


def test_answer_grounding_warns_but_never_blocks():
    evidence = read_evidence()
    envelope = {"task_type": "NAVIGATE", "status": "SUCCESS", "retrieved_data": None, "error_details": None}
    for value in ("Zulu", envelope):
        out = done_check_payload({"type": "answered", "value": value}, None, None, evidence)
        assert out["ok"] is True and "issues" not in out
        assert out["warnings"][0]["kind"] == "ungrounded_answer"
        assert "text" in out["warnings"][0]["next_call"]["arguments"]

    partial = done_check_payload({"type": "answered", "value": ["Alpha", "Zulu"]}, None, None, evidence)
    assert partial["ok"] is True
    assert partial["warnings"][0]["severity"] == "warn"
    assert partial["warnings"][0]["values"] == ["Zulu"]


def test_incomplete_coverage_blocks_unless_query_sufficient():
    deficient = done_check_payload(
        {"type": "answered", "value": "Alpha"}, None, None, read_evidence(complete=False),
    )
    assert deficient["ok"] is False
    issue = deficient["issues"][0]
    assert issue["kind"] == "incomplete_coverage"
    assert issue["next_call"]["tool"] == "read_rows"
    assert issue["next_call"]["arguments"]["scope"] == "traverse"

    sufficient = done_check_payload(
        {"type": "answered", "value": "Alpha"}, None, None,
        read_evidence(complete=False, query_sufficient=True),
    )
    assert sufficient == {"ok": True}


def test_best_first_partial_coverage_is_warning_not_block():
    out = done_check_payload(
        {"type": "answered", "value": "Alpha"}, None, None,
        read_evidence(complete=False, query_sufficient=False, best_first=True),
    )
    assert out["ok"] is True
    assert "issues" not in out
    warning = out["warnings"][0]
    assert warning["kind"] == "incomplete_coverage"
    assert warning["severity"] == "warn"
    assert "best-first prefix" in warning["detail"]


def test_query_sufficient_best_first_limit_has_no_coverage_warning():
    out = done_check_payload(
        {"type": "answered", "value": "Alpha"}, None, None,
        read_evidence(complete=False, query_sufficient=True, best_first=True),
    )
    assert out == {"ok": True}


def test_navigation_state_claims_flag_only_clear_contradictions():
    evidence = read_evidence()
    page = products_page(sort="Price desc", filter_="price: 0-20")
    correct = done_check_payload(
        {"type": "answered", "value": "Alpha, sorted by price descending, filtered by price 0-20, on the orders page."},
        page, None, evidence,
    )
    assert correct == {"ok": True}

    wrong = done_check_payload(
        {"type": "answered", "value": "Alpha, sorted by price ascending, filtered by price 30-40, on the users page."},
        page, None, evidence,
    )
    assert wrong["ok"] is False
    details = [issue["detail"] for issue in wrong["issues"]]
    assert any("sort" in detail for detail in details)
    assert any("filter" in detail for detail in details)
    assert any("destination" in detail for detail in details)

    ordinary = done_check_payload({"type": "answered", "value": "Alpha"}, page, None, evidence)
    assert ordinary == {"ok": True}


def test_navigation_state_tolerates_structured_sort_and_filter_labels():
    page = products_page()
    page.collections[0].sort = {"field": "price", "direction": "desc"}
    page.collections[0].filter = {"field": "price", "value": "0-20"}
    out = done_check_payload(
        {"type": "answered", "value": "Alpha, sorted by price descending."},
        page, None, read_evidence(),
    )
    assert out == {"ok": True}


def test_core_check_blocks_once_and_second_done_always_finishes():
    core = core_for(products_page(complete=False))
    try:
        rows = core.read_rows("Products", columns=["name"], scope="visible")
        assert "error" not in rows, rows
        blocked = core.done({"answered": "Alpha"}, check=True)
        assert blocked["data"]["acknowledged"] is False
        assert blocked["data"]["check"]["ok"] is False
        assert blocked["data"]["check"]["issues"][0]["kind"] == "incomplete_coverage"
        assert "call done again" in blocked["data"]["next"]
        assert core.done_result is None

        finished_without_check = core.done({"answered": "Alpha"})
        assert finished_without_check["data"]["acknowledged"] is True
        assert "check" not in finished_without_check["data"]
        assert core.done_result == {"type": "answered", "value": "Alpha"}
    finally:
        core.close()

    core = core_for(products_page(complete=False))
    try:
        assert "error" not in core.read_rows("Products", columns=["name"], scope="visible")
        assert core.done({"answered": "Alpha"}, check=True)["data"]["acknowledged"] is False
        second = core.done({"answered": "Alpha"}, check=True)
        assert second["data"]["acknowledged"] is True
        assert second["data"]["check"]["ok"] is False
        assert second["data"]["check"]["enforced"] is False
        assert core.done_result is not None
    finally:
        core.close()


def test_core_check_true_success_adds_only_tiny_ok_object():
    core = core_for(products_page())
    try:
        assert "error" not in core.read_rows("Products", columns=["name"])
        out = core.done({"answered": "Alpha"}, check=True)
        assert out["data"]["acknowledged"] is True
        assert out["data"]["check"] == {"ok": True}
    finally:
        core.close()


def test_bench_recorder_does_not_finish_on_blocked_check(tmp_path):
    core = core_for(products_page())
    log = tmp_path / "run.server.jsonl"
    recorder = BenchRecorder(core, log_path=log, task_id="t", goal="", check={})
    blocked_text = json.dumps({
        "surface": "s", "revision": 1, "kind": "done",
        "data": {"acknowledged": False, "check": {"ok": False, "issues": []}},
    })
    finished_text = json.dumps({
        "surface": "s", "revision": 1, "kind": "done",
        "data": {"acknowledged": True, "result": {"type": "completed"}},
    })
    try:
        recorder.invoke("done", lambda: blocked_text, {"result": {"completed": True}, "check": True})
        assert recorder.finished is False
        assert recorder.done_called is False
        recorder.invoke("done", lambda: finished_text, {"result": {"completed": True}})
        assert recorder.finished is True
        assert recorder.done_called is True
    finally:
        if not recorder.finished:
            recorder.finish("test_cleanup")
        core.close()


def test_evidence_index_is_bounded_and_ignores_suggested_calls():
    evidence = EvidenceIndex(max_keys=4)
    evidence.add_envelope("read_rows", {
        "coverage": {"complete": True},
        "rows": [[index] for index in range(10)],
        "next_call": {"tool": "find", "arguments": {"subgoal": "Zulu"}},
        "recovery": {"corrected_call": {"tool": "done", "arguments": {"result": {"answered": "Zulu"}}}},
    })
    assert len(evidence.values) <= 4
    assert evidence.match("Zulu") == []
    assert evidence.match(9)


def test_omitted_nullable_field_does_not_reject_the_answer():
    from grounder_tool.server.completion import validate_schema_value

    schema = {
        "type": "object", "required": ["status", "data", "error_details", "extra"],
        "properties": {"status": {"type": "string"}, "data": {"type": "array"}, "error_details": {}, "extra": {"type": ["string", "null"]}},
        "additionalProperties": False,
    }
    value, errors, changed = validate_schema_value({"status": "ok", "data": []}, schema)
    assert errors == [] and changed
    assert value == {"status": "ok", "data": [], "error_details": None, "extra": None}
    _value, errors, _changed = validate_schema_value({"status": "ok"}, schema)
    assert [item["path"] for item in errors] == ["$.data"]
    _value, errors, _changed = validate_schema_value({"status": "ok"}, {**schema, "required": ["status", "total"], "properties": {"status": {}, "total": {}}})
    assert [item["path"] for item in errors] == ["$.total"]
