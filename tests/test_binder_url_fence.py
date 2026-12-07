from __future__ import annotations

import tools.binder_url_fence as fence_module
from tools.binder_url_fence import (
    artifact_files,
    canonical_url,
    collection_rows_fence_hit,
    explicit_id_map,
    fence_url_reason,
    filter_fenced_rows,
    row_entity_id_map,
)


def fence_fixture():
    return {
        "canonical_urls": [canonical_url("http://localhost:7770/beauty-health.html?p=2")],
        "search_queries": ["wireless headphones"],
        "product_ids": ["123"], "order_ids": ["456"], "category_ids": ["789"], "entity_ids": ["123", "456", "789"],
    }


def test_fence_refuses_exact_canonical_url_and_normalized_query():
    fence = fence_fixture()
    assert fence_url_reason("http://localhost:7770/beauty-health.html/?p=2", fence) == "canonical_url"
    assert fence_url_reason("http://localhost:7770/catalogsearch/result/?q=Wireless%20%20Headphones", fence) == "search_query"


def test_fence_refuses_typed_url_entity_ids_without_cross_type_blocking():
    fence = fence_fixture()
    assert fence_url_reason("http://localhost:7770/product_id/123/", fence).startswith("entity_id_in_url:product")
    assert fence_url_reason("http://localhost:7770/sales/order/view/order_id/456/", fence).startswith("entity_id_in_url:order")
    assert fence_url_reason("http://localhost:7770/product_id/456/", fence) is None
    assert fence_url_reason("http://localhost:7770/catalog/category/view/id/999/", fence) is None


def test_row_entity_map_uses_explicit_typed_fields_and_default_numeric_key():
    row = {"key": "123", "fields": {"order_id": {"text": "456", "value": 456}}}
    ids = row_entity_id_map(row, "product")
    assert ids["product"] == {"123"}
    assert ids["order"] == {"456"}


def test_filter_rows_drops_matching_type_but_not_cross_type_collision():
    fence = fence_fixture()
    rows = [
        {"key": "123", "fields": {}},
        {"key": "456", "fields": {}},
        {"key": "999", "fields": {}},
    ]
    kept, dropped = filter_fenced_rows(rows, fence, "product")
    assert dropped == 1
    assert [row["key"] for row in kept] == ["456", "999"]
    kept, dropped = filter_fenced_rows(rows, fence, "order")
    assert dropped == 1
    assert [row["key"] for row in kept] == ["123", "999"]


def test_artifact_scanning_includes_har_network_traces(tmp_path):
    har = tmp_path / "agent__wa-123__0.har"
    har.write_text("{}", encoding="utf-8")
    other = tmp_path / "agent__wa-999__0.har"
    other.write_text("{}", encoding="utf-8")
    assert list(artifact_files(tmp_path, {"wa-123"})) == [har]


def test_magento_entity_paths_are_typed():
    ids = explicit_id_map(b"http://localhost:7770/review/product/listAjax/id/123/")
    assert ids["product"] == {"123"}
    ids = explicit_id_map(b"http://localhost:7770/sales/order/view/order_id/456/")
    assert ids["order"] == {"456"}


def test_collection_row_hit_count_drives_fail_closed_refusal():
    fence = fence_fixture()
    rows = [{"key": "999", "fields": {}}, {"key": "123", "fields": {}}]
    assert collection_rows_fence_hit(rows, fence, "product") == 1
    assert collection_rows_fence_hit(rows, fence, "order") == 0


def test_aggregate_evaluation_artifacts_are_scanned(tmp_path):
    aggregate = tmp_path / "runs.jsonl"
    aggregate.write_text("{}", encoding="utf-8")
    assert aggregate in list(artifact_files(tmp_path, set()))


def test_fence_scan_covers_heldout_family_instances(monkeypatch):
    monkeypatch.setattr(fence_module, "local_eval_task_ids", lambda repo: {"wa-local"})
    evaluation, heldout, local, scanned = fence_module.fence_task_ids(
        {"evaluation_tasks": ["wa-1"], "heldout_eval_tasks": {"wa-2": {}}}
    )
    assert evaluation == {"wa-1"}
    assert heldout == {"wa-2"}
    assert local == {"wa-local"}
    assert scanned == {"wa-1", "wa-2"}


def test_loaded_fence_normalizes_legacy_listing_view_parameters():
    import json
    from tools.binder_url_fence import fence_url_reason, load_fence
    import tempfile
    from pathlib import Path
    payload = {"canonical_urls": ["localhost:7770/catalogsearch/result?product_list_limit=36&q=train-safe"],
               "search_queries": [], "product_ids": [], "order_ids": [], "category_ids": [], "entity_ids": []}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "fence.json"
        path.write_text(json.dumps(payload))
        fence = load_fence(path)
    assert fence["canonical_urls"] == ["localhost:7770/catalogsearch/result?q=train-safe"]
