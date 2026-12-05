from __future__ import annotations

import json

from tools.gap_ledger import Call, detect_repeat_loops, estimate_removals, load_calls


def call(n: int, name: str, args: dict | None = None, result: str = "", is_error: bool = False) -> Call:
    return Call(n=n, raw_n=n, name=name, args=args or {}, result=result, is_error=is_error, chars=len(result))


def test_repeat_loop_detector_counts_only_excess_members():
    calls = [
        call(1, "read", {"query": "orders for John Lee", "budget": 400}),
        call(2, "read", {"query": "orders for Grace Nguyen", "budget": 400}),
        call(3, "read", {"query": "orders for Emma Lopez", "budget": 400}),
    ]
    loops = detect_repeat_loops(calls)
    assert len(loops) == 1
    assert loops[0].calls == [1, 2, 3]
    assert loops[0].total_calls == 3 and loops[0].excess_calls == 2


def test_repeat_loop_ignores_non_state_changing_interleave():
    calls = [
        call(1, "read", {"query": "customer total", "budget": 400}),
        call(2, "observe", {"goal": "inspect the grid", "budget": 400}),
        call(3, "read", {"query": "customer total", "budget": 400}),
        call(4, "observe", {"goal": "inspect the pager", "budget": 400}),
        call(5, "read", {"query": "customer total", "budget": 400}),
    ]
    loops = detect_repeat_loops(calls)
    assert [loop.calls for loop in loops] == [[1, 3, 5]]


def test_navigation_caused_click_error_breaks_repeat_loop():
    calls = [
        call(1, "read", {"query": "same evidence", "budget": 400}),
        call(2, "click", {"id": 9}, "Page.evaluate: Execution context was destroyed, most likely because of a navigation", True),
        call(3, "read", {"query": "same evidence", "budget": 400}),
        call(4, "read", {"query": "same evidence", "budget": 400}),
    ]
    assert detect_repeat_loops(calls) == []


def test_distinct_queries_do_not_form_repeat_loop():
    calls = [
        call(1, "read", {"query": "reviewer names mentioning battery life", "budget": 400}),
        call(2, "read", {"query": "price filters in the left column", "budget": 400}),
        call(3, "read", {"query": "order totals for march", "budget": 400}),
    ]
    assert detect_repeat_loops(calls) == []


def test_row_group_rule_removes_inspect_after_find():
    est = estimate_removals([
        call(1, "find", {"query": "Cute but only for a short time review"}),
        call(2, "inspect", {"id": 44}, "44|group|review|Cute but only for a short time"),
    ])
    assert 2 in est["fixes"]["a_row_group"]
    assert est["counts"]["a_row_group"] == 1


def test_coverage_rule_removes_repeat_excess_and_explicit_pagination():
    est = estimate_removals([
        call(1, "read", {"query": "orders for John Lee", "budget": 400}),
        call(2, "read", {"query": "orders for Grace Nguyen", "budget": 400}),
        call(3, "read", {"query": "orders for Emma Lopez", "budget": 400}),
        call(4, "read", {"query": "go to the next page", "budget": 400}),
    ])
    removed = set(est["fixes"]["b_query_coverage"])
    assert {2, 3, 4} <= removed and 1 not in removed


def test_coverage_rule_removes_excess_date_filters_only_after_first():
    est = estimate_removals([
        call(1, "fill", {"fields": [{"id": 1, "text": "02/01/2022"}], "submit_id": 2}),
        call(2, "fill", {"fields": [{"id": 1, "text": "03/01/2022"}], "submit_id": 2}),
        call(3, "fill", {"fields": [{"id": 1, "text": "04/01/2022"}], "submit_id": 2}),
    ])
    assert set(est["fixes"]["b_query_coverage"]) == {2, 3}


def test_open_url_rule_retains_first_click_but_removes_failed_retry():
    href_result = "12|link|Details|Open details role: link href: http://example.com/item/1"
    est = estimate_removals([
        call(1, "inspect", {"id": 12}, href_result),
        call(2, "click", {"id": 12}, "refused: the element at that point is not a <a>", True),
        call(3, "click", {"id": 12}, "refused: the element at that point is not a <a>", True),
    ])
    assert est["fixes"]["c_open_url"] == [3]


def test_coverage_rule_removes_reads_after_excess_date_filters():
    calls = []
    n = 1
    for date in ["02/01/2022", "03/01/2022", "04/01/2022"]:
        calls.append(call(n, "fill", {"fields": [{"id": 1, "text": date}], "submit_id": 2})); n += 1
        calls.append(call(n, "read", {"query": "records count", "budget": 200})); n += 1
        calls.append(call(n, "click", {"id": 9}, "opened filters")); n += 1
    est = estimate_removals(calls)
    removed = set(est["fixes"]["b_query_coverage"])
    assert {4, 5, 7, 8} <= removed
    assert 1 not in removed and 2 not in removed


def test_coverage_rule_removes_explicit_exhaustive_scan_continuations():
    est = estimate_removals([
        call(1, "read", {"query": "every canceled order row with bill-to name", "budget": 2000}),
        call(2, "read", {"query": "canceled order rows for names starting D through Z", "budget": 2000}),
        call(3, "read", {"query": "canceled rows with bill-to name not yet listed", "budget": 2000}),
    ])
    assert set(est["fixes"]["b_query_coverage"]) == {2, 3}


def test_action_delta_rule_removes_generic_post_action_confirmation():
    est = estimate_removals([
        call(1, "observe", {"goal": "open form", "budget": 600}, "url: http://example.com/"),
        call(2, "click", {"id": 5}, "clicked\nurl: http://example.com/"),
        call(3, "observe", {"goal": "", "budget": 600}, "url: http://example.com/"),
        call(4, "read", {"query": "customer email", "budget": 400}, "email row"),
    ])
    assert est["fixes"]["d_action_delta"] == [3]
    assert 4 not in est["fixes"]["d_action_delta"]


def test_action_delta_rule_counts_generic_followup_even_after_navigation():
    est = estimate_removals([
        call(1, "observe", {"goal": "open form", "budget": 600}, "url: http://example.com/"),
        call(2, "click", {"id": 5}, "clicked"),
        call(3, "observe", {"goal": "", "budget": 600}, "url: http://example.com/new-page"),
    ])
    assert est["fixes"]["d_action_delta"] == [3]


def test_done_validation_records_malformed_answer_without_removing_calls():
    est = estimate_removals([call(1, "done", {"answer": '{"task_type":"RETRIEVE", "status":"NOT_FOUND_ERROR"'})])
    assert est["malformed_done"] and est["fixes"]["e_done_validate"] == []
    assert est["counts"]["e_done_validate"] == 0


def test_load_calls_assigns_unique_ordinals_when_server_reuses_n(tmp_path):
    path = tmp_path / "x.server.jsonl"
    rows = [
        {"type": "call", "n": 1, "name": "read", "args": {}, "result": ""},
        {"type": "call", "n": 2, "name": "read", "args": {}, "result": ""},
        {"type": "call", "n": 2, "name": "read", "args": {}, "result": ""},
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows))
    calls = load_calls(path)
    assert [c.n for c in calls] == [1, 2, 3]
    assert [c.raw_n for c in calls] == [1, 2, 2]
