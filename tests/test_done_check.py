"""Offline tests for the optional done self-check."""

from __future__ import annotations

import json

from grounder.records import Cell, Collection, Element, Page, Row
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


def test_a_small_count_matching_a_partial_read_does_not_block_a_specific_answer():
    evidence = read_evidence(complete=False)
    evidence.add_envelope("find", {"matches": [{"text": "Zero support"}]})
    alone = done_check_payload({"type": "answered", "value": 2}, None, None, evidence)
    assert alone["ok"] is False
    specific = done_check_payload(
        {"type": "answered", "value": [{"title": "Zero support", "rating": 2}]}, None, None, evidence,
    )
    assert specific["ok"] is True
    still_partial = done_check_payload(
        {"type": "answered", "value": [{"title": "Alpha", "rating": 2}]}, None, None, evidence,
    )
    assert still_partial["ok"] is False


def test_dense_incomplete_filtered_list_produces_one_nonblocking_warning():
    evidence = EvidenceIndex()
    next_call = {"tool": "read_rows", "arguments": {"collection": "Products", "scope": "traverse", "cursor": "cursor-1", "where": {"customer": "Alice"}}}
    evidence.add_envelope("read_rows", {
        "coverage": {
            "seen": 20, "total": 3082, "complete": False,
            "match_pages": [[3, 10], [4, 10], [5, 10]],
        },
        "collection": "Products",
        "rows": [["Alpha"]],
        "coverage_guidance": {"next_call": next_call},
    })
    out = done_check_payload({"type": "answered", "value": "Answer prose without receipt atoms"}, None, None, evidence)
    assert out["ok"] is True
    assert "issues" not in out
    warnings = [item for item in out["warnings"] if item["detail"] == "answer may come from an incomplete filtered list"]
    assert len(warnings) == 1
    assert warnings[0]["severity"] == "warn"
    assert warnings[0]["next_call"] == next_call

    evidence.add_envelope("read_rows", {
        "coverage": {"seen": 40, "total": 3082, "complete": False, "match_pages": [[1, 10], [0, 10]]},
        "collection": "Products", "rows": [["Beta"]], "coverage_guidance": {"next_call": next_call},
    })
    out = done_check_payload({"type": "answered", "value": "Answer prose without receipt atoms"}, None, None, evidence)
    assert not any(item["detail"] == "answer may come from an incomplete filtered list" for item in out.get("warnings", []))


def test_dense_incomplete_unfiltered_scan_does_not_use_the_filtered_list_warning():
    evidence = EvidenceIndex()
    evidence.add_envelope("read_rows", {
        "coverage": {
            "seen": 20, "total": 3082, "complete": False,
            "match_pages": [[10, 10], [10, 10], [10, 10]],
        },
        "collection": "Products",
        "rows": [["Alpha"]],
    })
    out = done_check_payload({"type": "answered", "value": "unmatched prose"}, None, None, evidence)
    assert not any(item["detail"] == "answer may come from an incomplete filtered list" for item in out.get("warnings", []))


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


def test_core_done_check_warns_without_blocking_after_a_dense_partial_filtered_read():
    from tests.test_server_query_traversal import ScriptedAdapter, grid_page, row

    first = grid_page("", [row("r1", "Alice", 10)], total=3)
    second = grid_page("", [row("r2", "Alice", 20)], total=3)
    core = GrounderCore(ScriptedAdapter([first, second]))
    try:
        rows = core.read_rows(
            "grid-1", columns=["customer"], where=[("customer", "eq", "Alice")], scope="traverse", max_pages=2,
        )
        assert "error" not in rows, rows
        assert rows["data"]["coverage"]["match_pages"] == [[1, 1], [1, 1]]
        out = core.done({"answered": "a summary not present as a row scalar"}, check=True)
        assert out["data"]["acknowledged"] is True
        check = out["data"]["check"]
        assert check["ok"] is True
        warnings = [item for item in check["warnings"] if item["detail"] == "answer may come from an incomplete filtered list"]
        assert len(warnings) == 1
        assert warnings[0]["severity"] == "warn"
        assert warnings[0]["next_call"]["arguments"]["cursor"] == rows["next"]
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


def duplicate_row_evidence() -> EvidenceIndex:
    evidence = EvidenceIndex()
    evidence.add_envelope("read_rows", {
        "coverage": {"seen": 3, "total": 3, "complete": True},
        "collection": "Products",
        "rows": [["Alpha", 1], ["Alpha", 1], ["Bob", 2]],
        "duplicate_rows": [[0, 1]],
    })
    return evidence


def test_duplicate_answer_items_block_only_with_duplicate_row_evidence():
    out = done_check_payload(
        {"type": "answered", "value": {"items": ["alpha", "Alpha", "Bob"]}},
        None, None, duplicate_row_evidence(),
    )
    assert out["ok"] is False
    issue = out["issues"][0]
    assert issue["kind"] == "duplicate_answer_items"
    assert "Your list repeats 'alpha'" in issue["detail"]
    assert "next_call" not in issue

    no_duplicate_metadata = read_evidence()
    clean = done_check_payload(
        {"type": "answered", "value": ["Alpha", "Alpha"]},
        None, None, no_duplicate_metadata,
    )
    assert clean == {"ok": True}

    other_value = done_check_payload(
        {"type": "answered", "value": ["Bob", "Bob"]},
        None, None, duplicate_row_evidence(),
    )
    assert other_value == {"ok": True}


def test_duplicate_answer_items_block_once_even_without_check_and_never_alter_answer():
    core = core_for(products_page())
    answer = ["Alpha", "Alpha"]
    try:
        core._evidence_index.add_envelope("read_rows", {
            "coverage": {"seen": 2, "total": 2, "complete": True},
            "rows": [["Alpha", 1], ["Alpha", 1]],
            "duplicate_rows": [[0, 1]],
        })
        first = core.done({"answered": answer}, check=False)
        assert first["data"]["acknowledged"] is False
        assert first["data"]["check"]["issues"][0]["kind"] == "duplicate_answer_items"
        assert "call done again unchanged" in first["data"]["message"]
        assert core.done_result is None

        second = core.done({"answered": answer}, check=False)
        assert second["data"]["acknowledged"] is True
        assert second["data"]["result"] == {"type": "answered", "value": answer}
    finally:
        core.close()


class OpeningAdapter:
    name = "web"
    capabilities = {"extract": True, "open_url": True, "click": True}
    capability_notes = {}
    settled_after_open = True

    def __init__(self, pages: dict[str, Page], current: str) -> None:
        self.pages = pages
        self.current = current

    def list_surfaces(self):
        return [{"id": "s", "kind": "web", "title": self.pages[self.current].title, "url": self.current, "active": True}]

    def open(self, url: str, disposition: str = "current"):
        self.current = url.split("#", 1)[0]
        return "s"

    def extract(self, surface):
        return self.pages[self.current]

    def dispatch(self, surface, spec, node):
        self.current = self.pages[self.current].elements[0].href
        return {"before": {}, "after": {}}

    def resolve(self, surface, node):
        return {"enabled": True}

    def close(self):
        pass


def collection_page(url: str, first_href: str = "") -> Page:
    row = Row("r1", cells=[Cell("name", "Alpha")])
    collection = Collection(
        "items", "table", "Items", [{"id": "name", "label": "Name"}], [row],
        {"seen": 1, "total": 20, "complete": False},
    )
    elements = [Element(1, "link", "detail", href=first_href, node_id="n1")] if first_href else []
    return Page("items", url, "x", "Items", [800, 600], [800, 600], elements, collections=[collection])


def detail_page(url: str, title: str, href: str = "") -> Page:
    elements = [Element(1, "link", "next", href=href, node_id="n1")] if href else []
    specs = Collection(
        "specs", "table", "Specs", [{"id": "name", "label": "Name"}], [Row("s1", cells=[Cell("name", title)])],
        {"seen": 1, "total": None, "complete": True}, {"next_ref": None, "prev_ref": None},
    )
    return Page(title.lower(), url, "x", title, [800, 600], [800, 600], elements, collections=[specs])


def navigation_core() -> GrounderCore:
    base = "http://example.test"
    pages = {f"{base}/items": collection_page(f"{base}/items", f"{base}/a")}
    next_href = {"a": f"{base}/b", "b": f"{base}/c", "c": ""}
    for slug, title in (("a", "Detail A"), ("b", "Detail B"), ("c", "Detail C")):
        pages[f"{base}/{slug}"] = detail_page(f"{base}/{slug}", title, next_href[slug])
    return GrounderCore(OpeningAdapter(pages, f"{base}/items"))


def open_detail_sequence(core: GrounderCore, *paths: str) -> None:
    base = "http://example.test"
    assert "error" not in core.open(f"{base}/items")
    for path in paths:
        assert "error" not in core.open(f"{base}/{path}")


def test_wrong_final_page_blocks_once_after_three_detail_pages():
    core = navigation_core()
    try:
        open_detail_sequence(core, "a", "b", "c")
        first = core.done({"completed": True}, check=True)
        assert first["data"]["acknowledged"] is False
        issue = first["data"]["check"]["issues"][0]
        assert issue["kind"] == "wrong_final_page"
        assert "Detail C" in issue["detail"] and "(/c)" in issue["detail"]
        assert "open the right one first" in first["data"]["message"]
        assert core.done_result is None

        second = core.done({"completed": True}, check=True)
        assert second["data"]["acknowledged"] is True
    finally:
        core.close()


def test_wrong_final_page_covers_typed_answers_without_data_but_not_value_answers():
    for value, blocked in (
        ({"kind": "SHOWN", "data": None}, True),
        ({"kind": "FOUND", "data": ["Alpha"], "error": None}, False),
        ({"kind": "FOUND", "data": "Alpha Beta", "error": None}, False),
    ):
        core = navigation_core()
        try:
            open_detail_sequence(core, "a", "b", "c")
            out = core.done({"answered": value}, check=True)
            kinds = [issue.get("kind") for issue in out["data"].get("check", {}).get("issues", [])]
            assert ("wrong_final_page" in kinds) is blocked, value
        finally:
            core.close()


def test_wrong_final_page_negative_cases():
    core = navigation_core()
    try:
        open_detail_sequence(core, "a", "b")
        out = core.done({"completed": True}, check=True)
        assert out["data"]["acknowledged"] is True
    finally:
        core.close()

    core = navigation_core()
    try:
        open_detail_sequence(core, "a", "b", "c")
        out = core.done({"answered": "Alpha"}, check=True)
        assert out["data"]["acknowledged"] is True
        assert all(issue.get("kind") != "wrong_final_page" for issue in out["data"].get("check", {}).get("issues", []))
    finally:
        core.close()

    core = navigation_core()
    try:
        open_detail_sequence(core, "a", "b", "c", "a", "c")
        out = core.done({"completed": True}, check=True)
        assert out["data"]["acknowledged"] is True
    finally:
        core.close()


def test_wrong_final_page_tracks_detail_pages_opened_through_act():
    core = navigation_core()
    try:
        assert "error" not in core.open("http://example.test/items")
        for _ in range(3):
            state = core.states["s"]
            ref = next(iter(state.refs))
            acted = core.act({"op": "click", "ref": ref})
            assert "error" not in acted, acted
        out = core.done({"completed": True}, check=True)
        assert out["data"]["acknowledged"] is False
        assert out["data"]["check"]["issues"][0]["kind"] == "wrong_final_page"
    finally:
        core.close()


def test_detail_navigation_ignores_hash_when_counting_distinct_pages():
    core = navigation_core()
    try:
        open_detail_sequence(core, "a#one", "a#two", "b")
        out = core.done({"completed": True}, check=True)
        assert out["data"]["acknowledged"] is True
    finally:
        core.close()


def test_duplicate_answer_uses_actual_read_rows_duplicate_receipt():
    rows = [
        Row("r1", cells=[Cell("name", "Alpha"), Cell("price", "10", 10)]),
        Row("r2", cells=[Cell("name", "Alpha"), Cell("price", "10", 10)]),
    ]
    collection = Collection(
        "products", "table", "Products", [{"id": "name", "label": "Name"}, {"id": "price", "label": "Price"}],
        rows, {"seen": 2, "total": 2, "complete": True},
    )
    page = Page("p", "http://x/items", "x", "Items", [800, 600], [800, 600], [], collections=[collection])
    core = core_for(page)
    try:
        read = core.read_rows("Products", columns=["name", "price"], scope="visible")
        assert "error" not in read, read
        assert read["data"]["duplicate_rows"] == [[0, 1]]
        out = core.done({"answered": ["Alpha", "Alpha"]}, check=False)
        assert out["data"]["acknowledged"] is False
        assert out["data"]["check"]["issues"][0]["kind"] == "duplicate_answer_items"
    finally:
        core.close()


def test_wrong_final_page_requires_same_origin_and_resets_at_a_collection_page():
    base = "http://example.test"
    other = "http://other.test"
    pages = {f"{base}/items": collection_page(f"{base}/items")}
    for origin in (base, other):
        for slug in ("a", "b"):
            pages[f"{origin}/{slug}"] = detail_page(f"{origin}/{slug}", f"{origin} {slug}")
    core = GrounderCore(OpeningAdapter(pages, f"{base}/items"))
    try:
        assert "error" not in core.open(f"{base}/items")
        for url in (f"{base}/a", f"{other}/a", f"{other}/b", f"{base}/b"):
            assert "error" not in core.open(url)
        out = core.done({"completed": True}, check=True)
        assert out["data"]["acknowledged"] is True
    finally:
        core.close()

    core = navigation_core()
    try:
        open_detail_sequence(core, "a", "b", "c")
        assert "error" not in core.open(f"{base}/items")
        assert "error" not in core.open(f"{base}/c")
        out = core.done({"completed": True}, check=True)
        assert out["data"]["acknowledged"] is True
    finally:
        core.close()
