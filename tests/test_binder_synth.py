from __future__ import annotations

from tools.binder_synth import catalog_case, file_case, generate_synthetic_records, order_case, review_case
import random

from tools import binder_synth as synth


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


def test_catalog_v2_groups_are_long_and_have_exact_positive_sets():
    from tools.binder_synth import catalog_v2_case
    for seed in range(8):
        rows = catalog_v2_case(random.Random(seed), seed)
        assert 50 <= len(rows) <= 300
        assert {rec["group_id"] for rec in rows} == {rows[0]["group_id"]}
        assert all(not rec["row"]["key"].isdigit() for rec in rows)
        positive_count = sum(rec["label"]["include"] is True for rec in rows)
        assert 2 <= positive_count
        if not rows[0]["goal"].startswith("Provide me with the full names of all products"):
            assert positive_count <= max(12, len(rows) // 2)
        negative_reasons = {rec["label"]["reason_code"] for rec in rows if rec["label"]["include"] is False}
        assert negative_reasons & {"accessory_not_product", "compatible_not_genuine", "replacement_part_not_product"}


def test_catalog_v2_single_unit_goal_excludes_every_pack_title():
    from tools.binder_synth import catalog_v2_case
    for seed in range(40):
        rows = catalog_v2_case(random.Random(seed), seed)
        if "single-unit" not in rows[0]["goal"]:
            continue
        for rec in rows:
            title = rec["row"]["fields"]["title"]["text"].casefold()
            packed = any(term in title for term in ("pack of", "-pack", "bundle of", "count value pack"))
            if packed:
                assert rec["label"]["include"] is False
                assert rec["label"]["reason_code"] == "bundle_not_single"
        return
    raise AssertionError("no single-unit case generated in deterministic sample")


def test_catalog_v2_generation_is_seeded_and_varies_goal_shapes():
    from tools.binder_synth import generate_catalog_v2_records
    first = generate_catalog_v2_records(groups=4, seed=11)
    assert first == generate_catalog_v2_records(groups=4, seed=11)
    goals = {rec["goal"] for rec in first}
    assert len(goals) == 4
    assert len({rec["group_id"] for rec in first}) == 4
    lengths = [len(rec["row"]["fields"]["title"]["text"]) for rec in first[:80]]
    assert max(lengths) > 80 and min(lengths) < 60


def test_catalog_v2_single_unit_positive_titles_do_not_use_bundle_noise():
    from tools.binder_synth import catalog_v2_case
    checked = 0
    for seed in range(80):
        rows = catalog_v2_case(random.Random(seed), seed)
        if "single-unit" not in rows[0]["goal"]:
            continue
        checked += 1
        for rec in rows:
            title = rec["row"]["fields"]["title"]["text"].casefold()
            if rec["label"]["include"] is True:
                assert "gift set" not in title and "club pack" not in title
        if checked >= 3:
            return
    raise AssertionError("insufficient single-unit cases generated")


def test_catalog_v2_has_missing_attribute_near_negatives():
    from tools.binder_synth import generate_catalog_v2_records
    rows = generate_catalog_v2_records(groups=12, seed=19)
    missing = [rec for rec in rows if rec.get("near_miss_type") == "catalog_v2_missing_attribute"]
    assert missing
    assert all(rec["label"]["include"] is False for rec in missing)
    assert {rec["label"]["reason_code"] for rec in missing} == {"product_type_mismatch"}


def catalog_v2_groups(records):
    groups = {}
    for rec in records:
        groups.setdefault(rec["group_id"], []).append(rec)
    return groups


def normalized_text(value):
    return value.casefold().replace("-", " ")


def test_catalog_v2_has_branded_price_range_goal_shape_and_brand_boundaries():
    from tools.binder_synth import generate_catalog_v2_records
    groups = catalog_v2_groups(generate_catalog_v2_records(groups=24, seed=29))
    branded = [rows for rows in groups.values() if " from " in rows[0]["goal"] and "price range" in rows[0]["goal"]]
    assert len(branded) >= 3
    for rows in branded:
        wrong_brand = [rec for rec in rows if rec.get("near_miss_type") == "catalog_v2_wrong_brand"]
        assert wrong_brand
        assert all(rec["label"]["include"] is False and rec["label"]["reason_code"] == "brand_mismatch" for rec in wrong_brand)


def test_catalog_v2_device_distractors_are_product_type_mismatches():
    from tools.binder_synth import generate_catalog_v2_records
    rows = generate_catalog_v2_records(groups=18, seed=31)
    device = [rec for rec in rows if rec.get("near_miss_type") == "catalog_v2_device"]
    assert device
    assert all(rec["label"]["include"] is False for rec in device)
    assert {rec["label"]["reason_code"] for rec in device} == {"product_type_mismatch"}


def test_catalog_v2_attribute_goal_positives_all_carry_requested_attribute():
    from tools.binder_synth import generate_catalog_v2_records
    groups = catalog_v2_groups(generate_catalog_v2_records(groups=30, seed=37))
    checked = 0
    for rows in groups.values():
        goal = rows[0]["goal"]
        if (not goal.startswith("Provide me with the full names of ") or " from " in goal
                or "all products" in goal or " with " not in goal or "price range" not in goal):
            continue
        attribute = normalized_text(goal.rsplit(" with ", 1)[1].split(",", 1)[0])
        positives = [rec for rec in rows if rec["label"]["include"] is True]
        assert positives
        assert all(attribute in normalized_text(rec["row"]["fields"]["title"]["text"]) for rec in positives)
        checked += 1
    assert checked >= 2


def test_catalog_v2_positive_brand_surface_varies_case_and_punctuation():
    from tools.binder_synth import generate_catalog_v2_records
    rows = [rec for rec in generate_catalog_v2_records(groups=12, seed=41) if rec["label"]["include"] is True]
    titles = [rec["row"]["fields"]["title"]["text"] for rec in rows]
    assert any(title.isupper() or any(part.isupper() for part in title.split()[:2]) for title in titles)
    from tools.binder_synth import brand_surface
    variants = {brand_surface(random.Random(index), "Oral-B") for index in range(30)}
    assert "Oral B" in variants and "ORAL-B" in variants


def test_catalog_v2_goal_uses_natural_type_surfaces_and_query_labels():
    rows = [rec for index in range(30, 60) for rec in synth.catalog_v2_case(random.Random(index), index)]
    goals = [row["goal"] for row in rows]
    labels = [row["collection"]["label"] for row in rows]
    assert "USB chargers" in synth.CATALOG_V2_GOAL_SURFACES["usb charger"]
    assert "Bluetooth headset" in synth.CATALOG_V2_GOAL_SURFACES["bluetooth headphones"]
    assert any(label.startswith("Search results for:") for label in labels)


def test_catalog_v2_rows_include_incomplete_coverage_and_type_before_brand_titles():
    rows = [rec for index in range(60, 90) for rec in synth.catalog_v2_case(random.Random(index), index)]
    assert any(not row["coverage"]["complete"] for row in rows)
    branded_titles = [r["row"]["fields"]["title"]["text"] for r in rows if r["label"]["include"]]
    assert any(" by " in title.lower() for title in branded_titles)


def test_catalog_v2_compatible_titles_use_indirect_fit_language():
    rows = [rec for index in range(90, 120) for rec in synth.catalog_v2_case(random.Random(index), index)]
    compatible = [
        r["row"]["fields"]["title"]["text"]
        for r in rows
        if not r["label"]["include"] and r["label"]["reason_code"] in {"compatible_not_genuine", "wrong_entity"}
    ]
    assert any(title.lower().startswith(("compatible with", "for use with")) or " for " in title.lower() for title in compatible)


def test_catalog_v2_goal_surfaces_do_not_broaden_beyond_positive_type():
    rows = [rec for index in range(30, 80) for rec in synth.catalog_v2_case(random.Random(index), index)]
    bluetooth_goals = {row["goal"].casefold() for row in rows if "bluetooth" in row["goal"].casefold()}
    assert bluetooth_goals
    assert not any("names of headphones from" in goal or "names of all products that are headphones" in goal for goal in bluetooth_goals)


def test_catalog_v2_device_distractors_are_long_marketplace_titles():
    rows = [rec for index in range(80, 110) for rec in synth.catalog_v2_case(random.Random(index), index)]
    device = [rec for rec in rows if rec.get("near_miss_type") == "catalog_v2_device"]
    assert device
    assert max(len(rec["row"]["fields"]["title"]["text"]) for rec in device) > 70


def test_catalog_v2_positive_rate_is_sparse_and_hard_negative_dominated():
    rows = [rec for index in range(120, 150) for rec in synth.catalog_v2_case(random.Random(index), index)]
    positive_rate = sum(rec["label"]["include"] is True for rec in rows) / len(rows)
    hard = sum(bool(rec.get("near_miss_type")) for rec in rows) / len(rows)
    assert positive_rate < 0.18
    assert hard > 0.45
