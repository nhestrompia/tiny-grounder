from __future__ import annotations

import json

import pytest

from grounder.records import Cell, Collection, Row
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.navigation import DestinationNavigator
from grounder_tool.server.relevance_oracle import RelevanceOracle, TargetMatcher
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.snapshot import snapshot_data
from tests.test_relevance import edge, element, page_with, state
from tools.canary_oracle import LatestOrder, native_targets, web_targets, write_annotations


def oracle(*targets: TargetMatcher):
    surface = state()
    surface.relevance_oracle = RelevanceOracle(targets)
    return surface


def test_snapshot_retains_existing_control_under_same_budget():
    page = page_with([element(i, "button", f"Filler action {i}") for i in range(30)]
                     + [element(30, "button", "Export report")])
    match = TargetMatcher("report", "button", "EXPORT report")
    baseline = snapshot_data(state(), page, budget=260)
    preferred = snapshot_data(oracle(match), page, budget=260)
    complete = snapshot_data(state(), page, budget=10_000)
    assert "Export report" not in {item["label"] for item in baseline["other_controls"]}
    assert preferred["other_controls"][0]["label"] == "Export report"
    assert all(item in complete["other_controls"] for item in preferred["other_controls"])
    assert preferred["budget"]["requested"] == baseline["budget"]["requested"] == 260
    assert preferred["budget"]["estimated_tokens"] <= 260
    assert snapshot_data(oracle(match), page, budget=10_000) == complete


def test_find_reorders_existing_rows_without_rewriting_result_fields():
    page = page_with([])
    page.collections = [Collection("inventory", "grid", "Inventory", rows=[
        Row("one", "source_id", [Cell("item", "Stock")]),
        Row("two", "source_id", [Cell("item", "Additional stock")]),
    ])]
    match = TargetMatcher("important", "row", context="Inventory", row_key="two")
    baseline = find_text_data(state(), page, "stock", 2)
    preferred = find_text_data(oracle(match), page, "stock", 1)
    assert [item["row_key"] for item in baseline["matches"]] == ["one", "two"]
    assert preferred["matches"] == [baseline["matches"][1]]
    assert preferred["next_call"] == baseline["matches"][1]["call"]
    page.collections[0].rows[1].key_quality = "position"
    assert find_text_data(oracle(match), page, "stock", 1) == find_text_data(state(), page, "stock", 1)


def test_find_retains_observed_target_for_annotated_lexical_miss_only():
    page = page_with([element(0, "button", "OK", context="Close window"),
                      element(1, "button", "OK", context="Publish form")])
    target = TargetMatcher("publish", "button", "OK", context="Publish form", query="make public")
    assert find_text_data(state(), page, "make public", 1)["matches"] == []
    found = find_text_data(oracle(target), page, "make public", 1)
    observed = find_text_data(state(), page, "OK", 2)["matches"][1]
    assert found["status"] == "near_matches"
    assert found["matches"] == [{**observed, "score": 12.0}]
    assert "next_call" not in found
    assert find_text_data(oracle(target), page, "unrelated", 1) == find_text_data(state(), page, "unrelated", 1)


def test_scoped_nonmatch_leaves_snapshot_and_find_identical():
    page = page_with([element(i, "button", f"Open settings {i}") for i in range(30)])
    miss = oracle(TargetMatcher("elsewhere", "button", "Open settings 20", location=r"^/elsewhere$"))
    assert snapshot_data(miss, page, text="settings", budget=260) == snapshot_data(
        state(), page, text="settings", budget=260,
    )
    assert find_text_data(miss, page, "settings", 5) == find_text_data(state(), page, "settings", 5)


def test_open_prefers_annotated_dispatchable_edge_without_changing_safety():
    nav = DestinationNavigator(extract=None, adapter_for=None, safety_policy=SafetyPolicy.default(),
                               allowed_schemes={"https"})
    edges = [edge(1, "Documentation"), edge(2, "User Manual"), edge(3, "Privacy", ("User Manual",))]
    args = ("user manual", edges, ("user manual",), set())
    baseline = nav._choose_edge(*args)
    assert baseline[0].edge == edges[1]
    missing = RelevanceOracle((TargetMatcher("absent", "link", "Missing"),))
    assert nav._choose_edge(*args, missing) == baseline
    unsafe = RelevanceOracle((TargetMatcher("context-only", "link", "Privacy"),))
    assert nav._choose_edge(*args, unsafe) == baseline
    preferred = RelevanceOracle((TargetMatcher("docs", "link", "Documentation", href=r"^/1$"),))
    chosen = nav._choose_edge(*args, preferred)
    assert chosen[0].edge == edges[0]
    assert chosen[1:] == baseline[1:]
    assert nav._choose_edge(*args[:-1], {nav._edge_key(edges[0])}, preferred) == baseline


def test_web_annotations_load_private_values_from_config_and_strip_session_key(tmp_path):
    config = {"task_id": 204, "eval": [{"expected": {"retrieved_data": [{"name": "Synthetic Item"}]}}]}
    order = LatestOrder("https://example.test/admin/sales/order/index/key/private/",
                        "https://example.test/admin/sales/order/view/order_id/99/key/private/", "synthetic-row")
    path = write_annotations(tmp_path, web_targets(config, order))
    assert "private" not in path.read_text()
    loaded = RelevanceOracle.load(path)
    page = page_with([element(0, "link", "View", href="/admin/sales/order/view/order_id/99/key/new/")])
    page.url = "https://example.test/admin/sales/order/index/key/new/"
    assert loaded.matched_ids(page, []) == {"order-view"}
    page.url = "https://example.test/admin/sales/order/view/order_id/99/key/new/"
    page.collections = [Collection("items", "table", columns=[{"id": "product", "label": "Product"},
                                                             {"id": "price", "label": "Price"}],
                                   rows=[Row("synthetic-item", "source_id", [Cell("product", "Synthetic Item SKU 123")])])]
    assert loaded.matched_ids(page, []) == {"order-items", "order-item-1"}


def test_native_file_and_editable_body_resolve_without_volatile_refs():
    configured = RelevanceOracle(native_targets("mac-document", "grounder-canary-test.txt"))
    page = page_with([element(0, "textbox", "", node_id="new-node")])
    page.url = "ax://pid-999"
    page.title = "grounder-canary-test.txt"
    assert configured.matched_ids(page, []) == {"document-body"}
    page.title = "grounder-canary-test"
    page.collections = [Collection("items", "table", rows=[
        Row("fresh-row", "source_id", [Cell("name", "grounder-canary-test.txt"), Cell("size", "1 KB")]),
    ])]
    assert configured.matched_ids(page, []) == {"document-body", "scratch-file"}


def test_duplicate_matchers_are_rejected(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps([{"id": "copy", "role": "button"}] * 2))
    with pytest.raises(ValueError, match="Cannot load relevance oracle matchers"):
        RelevanceOracle.load(path)
