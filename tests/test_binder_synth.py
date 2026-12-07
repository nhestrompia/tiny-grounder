from __future__ import annotations

from tools.binder_synth import catalog_case, file_case, generate_synthetic_records, order_case, review_case
import random


def by_key(records):
    return {rec["row"]["key"]: rec for rec in records}


def test_catalog_hard_near_miss_labels_exact_by_construction():
    rows = by_key(catalog_case(random.Random(3), 0))
    assert rows["target"]["label"]["include"] is True
    expected_false = {"compatible", "offbrand", "other_product", "accessory", "bundle", "expensive", "low_rating"}
    assert {key for key, rec in rows.items() if rec["label"]["include"] is False} == expected_false
    assert rows["compatible"]["near_miss_type"] == "genuine_brand_vs_compatible"
    assert rows["accessory"]["near_miss_type"] == "product_vs_accessory"
    assert rows["bundle"]["near_miss_type"] == "bundle_vs_single"


def test_review_aspect_negation_and_duplicate_labels():
    rows = by_key(review_case(random.Random(4), 1))
    assert rows["pos0"]["label"]["include"] is True
    assert rows["pos1"]["label"]["include"] is True
    assert rows["duplicate"]["label"]["include"] is True
    assert rows["negated"]["label"]["include"] is False
    assert rows["negated"]["label"]["reason_code"] == "aspect_negated"
    assert rows["unrelated"]["label"]["include"] is False


def test_order_and_file_constraints_have_single_positive():
    order = order_case(random.Random(5), 2)
    files = file_case(random.Random(6), 3)
    assert [rec["row"]["key"] for rec in order if rec["label"]["include"]] == ["target"]
    assert [rec["row"]["key"] for rec in files if rec["label"]["include"]] == ["target"]
    assert {rec["label"]["reason_code"] for rec in files if not rec["label"]["include"]} == {
        "type_extension_near_miss", "size_above_threshold", "date_before_threshold"}


def test_synthetic_generation_is_seeded_and_reproducible():
    first = generate_synthetic_records(count=40, seed=9)
    second = generate_synthetic_records(count=40, seed=9)
    assert first == second
    assert len({rec["group_id"] for rec in first}) > 1


def test_settings_near_misses_have_single_workspace_enabled_positive():
    from tools.binder_synth import settings_case

    rows = settings_case(random.Random(7), 4)
    assert [rec["row"]["key"] for rec in rows if rec["label"]["include"]] == ["target"]
    assert {rec["near_miss_type"] for rec in rows if not rec["label"]["include"]} == {
        "settings_name_near_miss", "settings_scope", "boolean_state"}


def test_synthetic_count_never_truncates_a_group():
    records = generate_synthetic_records(count=1200, seed=20261207)
    groups = {}
    for rec in records:
        groups.setdefault(rec["group_id"], []).append(rec)
    assert len(records) >= 1200

    def expected_size(index: int) -> int:
        if index % 17 == 16:
            return 2
        return [8, 5, 3, 4, 4][index % 5]

    for group_id, rows in groups.items():
        index = int(group_id.rsplit(":", 1)[1])
        assert len(rows) == expected_size(index)
