from __future__ import annotations

import json

from grounder.records import Cell, Collection, Element, Page, Row
from tools.evidence_eval import (
    EvidenceTask, MAX_TASK_URLS, evidence_tasks, flat_text, flatten_gold, gold_values, mutating_url,
    navigation_urls, normalize_gold, observability, pilot_logs_by_task, value_present,
)


def test_gold_normalisation_strings_and_numbers():
    assert normalize_gold("  Quest   LumaFlex™ Band ") == ["quest lumaflex™ band"]
    assert normalize_gold(12) == ["12", "12.00"]
    assert normalize_gold(12.5) == ["12.5", "12.50"]
    assert normalize_gold(True) == ["true"]


def test_gold_flattening_handles_nested_shapes():
    task = {"eval": [{"evaluator": "AgentResponseEvaluator", "expected": {
        "task_type": "retrieve",
        "retrieved_data": [{"name": "Ada", "count": 2}, ["x", 12.5], True],
    }}]}
    assert flatten_gold(task["eval"][0]["expected"]["retrieved_data"]) == [2, "Ada", "x", 12.5, True]
    assert gold_values(task) == [2, "Ada", "x", 12.5, True]


def synthetic_page(texts: list[str]) -> Page:
    return Page("p", "http://x", "site", "title", [800, 600], [800, 600],
                [Element(i, "text", text) for i, text in enumerate(texts)])


def test_value_matching_uses_normalised_text_and_numeric_boundaries():
    page_text = "The total was $112.00\nfor ORDER   ABC"
    assert value_present(page_text, "order abc")
    assert value_present(page_text, 112.0)
    assert not value_present("count 1125", 12)
    assert not value_present("count 1125", 12.0)


def test_observability_requires_every_gold_value_on_one_page():
    page = synthetic_page(["Ada Lovelace", "total 12.50"])
    assert observability(page, ["ada lovelace", 12.5]) == (True, 2)
    assert observability(page, ["ada lovelace", "missing"]) == (False, 1)


def test_flat_text_includes_collection_cells_and_state():
    page = synthetic_page([])
    page.collections.append(Collection(
        id="c", kind="table", label="Orders", columns=[{"id": "rating", "label": "Rating"}],
        rows=[Row("r1", cells=[Cell("rating", "", value=4, state={"checked_of": [4, 5]})])],
    ))
    text = flat_text(page)
    assert "orders" in text and "r1" in text and "4/5" in text and "4" in text


def test_navigation_urls_filters_to_successful_html_documents(tmp_path):
    events = [
        {"request": {"method": "GET", "url": "http://localhost:7770/a", "headers": [
            {"name": "accept", "value": "text/html,application/xhtml+xml"}]}, "response": {"status": 200}},
        {"request": {"method": "GET", "url": "http://localhost:7770/api", "headers": [
            {"name": "accept", "value": "application/json"}]}, "response": {"status": 200}},
        {"request": {"method": "POST", "url": "http://localhost:7770/post", "headers": [
            {"name": "accept", "value": "text/html"}]}, "response": {"status": 200}},
        {"request": {"method": "GET", "url": "http://localhost:7770/missing", "headers": [
            {"name": "accept", "value": "text/html"}]}, "response": {"status": 404}},
        {"request": {"method": "GET", "url": "http://localhost:7770/a", "headers": [
            {"name": "accept", "value": "text/html"}]}, "response": {"status": 200}},
    ]
    path = tmp_path / "run.net.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in events))
    assert navigation_urls(path) == ["http://localhost:7770/a"]


def test_mutating_url_denylist_checks_paths_case_insensitively():
    assert mutating_url("http://localhost:7770/checkout/cart/")
    assert mutating_url("http://localhost:7770/catalog/product/WISHLIST/ADD/1")
    assert mutating_url("http://localhost:7780/admin/customer/index/delete/1")
    assert mutating_url("http://localhost:7780/admin/cms/page/save")
    assert mutating_url("http://localhost:7770/review/product/post/id/1")
    assert mutating_url("http://localhost:7770/checkout-success")
    assert not mutating_url("http://localhost:7770/sales/order/history/?x=cart/add")
    assert not mutating_url("http://localhost:7770/sales/order/history/")


def _write_net_log(path, events):
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")


def _document_event(url, status=200, method="GET"):
    return {
        "request": {"method": method, "url": url, "headers": [{"name": "accept", "value": "text/html"}]},
        "response": {"status": status},
    }


def test_all_runs_uses_start_urls_and_failure_logs_with_denylist_and_cap(tmp_path):
    dataset_path = tmp_path / "dataset.json"
    split_path = tmp_path / "split.json"
    scores_path = tmp_path / "scores.jsonl"
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    task = {
        "task_id": 1, "intent": "retrieve evidence", "start_urls": ["__SHOPPING__"],
        "eval": [{"evaluator": "AgentResponseEvaluator", "expected": {
            "task_type": "retrieve", "retrieved_data": ["gold"],
        }}],
    }
    dataset_path.write_text(json.dumps([task]), encoding="utf-8")
    split_path.write_text(json.dumps({"dev": [1], "test": []}), encoding="utf-8")
    scores_path.write_text(
        json.dumps({"run": "agent__arm__wa-1__0", "task": "wa-1", "score": 1.0}) + "\n"
        + json.dumps({"run": "agent__arm__wa-1__1", "task": "wa-1", "score": 0.0}) + "\n",
        encoding="utf-8",
    )
    success_events = [
        _document_event("http://localhost:7770/ok"),
        _document_event("http://localhost:7770/missing", status=404),
        _document_event("http://localhost:7770/post", method="POST"),
    ]
    failure_events = [
        _document_event("http://localhost:7770/failure-only"),
        _document_event("http://localhost:7770/checkout/delete/1"),
        *[_document_event(f"http://localhost:7770/page-{index}") for index in range(30)],
    ]
    _write_net_log(logs_dir / "agent__arm__wa-1__0.net.jsonl", success_events)
    _write_net_log(logs_dir / "agent__arm__wa-1__1.net.jsonl", failure_events)

    success_task = evidence_tasks(dataset_path, split_path, scores_path, logs_dir)[0]
    assert success_task.urls == ["http://localhost:7770/ok"]

    all_task = evidence_tasks(dataset_path, split_path, scores_path, logs_dir, pages_from="all-runs")[0]
    assert len(all_task.urls) == MAX_TASK_URLS
    assert all_task.urls[0] == "http://localhost:7770"
    assert "http://localhost:7770/ok" in all_task.urls
    assert "http://localhost:7770/failure-only" in all_task.urls
    assert "http://localhost:7770/checkout/delete/1" not in all_task.urls
    assert "http://localhost:7770/post" not in all_task.urls
    assert "http://localhost:7770/missing" not in all_task.urls
    assert pilot_logs_by_task(logs_dir)[1] == [
        logs_dir / "agent__arm__wa-1__0.net.jsonl", logs_dir / "agent__arm__wa-1__1.net.jsonl",
    ]
