from __future__ import annotations

from tools.binder_real_labels import (build_silver_records, classify_brand_type, classify_type_only,
                                      dominant_brand, query_type, silver_records_for_group)
from tools.binder_synth import row as synth_row


def make_row(key, title):
    return synth_row(key, {"title": title, "price": 19.99, "rating": 4.5})


def group_for(query, titles):
    return {"id": "g1", "url": f"http://localhost:7770/catalogsearch/result/?q={query.replace(' ', '+')}",
            "area": "shop_search", "site": "shopping", "coverage": {"complete": True},
            "collection": {"label": f"Search results for: '{query}'", "kind": "cards", "columns": ["title", "price", "rating"]},
            "rows": [make_row(str(index), title) for index, title in enumerate(titles)]}


def test_type_only_labels_positive_and_hard_negative_but_skips_ambiguous_rows():
    positive = classify_type_only("Sony WH-1000XM4 Wireless Headphones, Noise Cancelling Over Ear Bluetooth Headset", "bluetooth headphones")
    negative = classify_type_only("Sony Bluetooth media receiver with remote control", "bluetooth headphones")
    accessory = classify_type_only("Carrying case for Sony wireless headphones", "bluetooth headphones")
    ambiguous = classify_type_only("Ergonomic office accessory with adjustable padding", "bluetooth headphones")
    assert positive == (True, "constraint_satisfied")
    assert negative == (False, "product_type_mismatch")
    assert accessory == (False, "accessory_not_product")
    assert ambiguous is None


def test_accessory_mention_after_product_name_is_not_labeled_negative():
    assert classify_type_only("Sony wireless headphones with carrying case included", "bluetooth headphones") is None


def test_brand_type_distinguishes_wrong_brand_and_brand_wrong_type():
    wrong_brand = classify_brand_type("JBL wireless headphones with microphone", "bluetooth headphones", "Sony")
    wrong_type = classify_brand_type("Sony Bluetooth media receiver with remote control", "bluetooth headphones", "Sony")
    positive = classify_brand_type("Sony wireless headphones with microphone", "bluetooth headphones", "Sony")
    unknown_brand = classify_brand_type("Acme wireless headphones with microphone", "bluetooth headphones", "Sony")
    assert wrong_brand == (False, "brand_mismatch")
    assert wrong_type == (False, "product_type_mismatch")
    assert positive == (True, "constraint_satisfied")
    assert unknown_brand is None


def test_silver_records_require_positive_and_negative_evidence():
    group = group_for("bluetooth headphones", [
        "Sony wireless headphones with microphone",
        "Sony Bluetooth headset noise cancelling",
        "JBL wireless headphones with microphone",
        "Sony Bluetooth media receiver with remote control",
        "Carrying case for Sony wireless headphones",
        "Bluetooth audio transmitter for television",
        *["plain unrelated item"] * 6,
    ])
    assert query_type(group) == "bluetooth headphones"
    assert dominant_brand(group, "bluetooth headphones") == "Sony"
    records, counts = silver_records_for_group(group)
    assert counts["type_groups"] == 1
    assert counts["brand_groups"] == 1
    assert sum(1 for item in records if item["label"]["include"]) >= 3
    assert {item["source"] for item in records} == {"silver"}
    assert all(item["task"] == "crawl-shopping" for item in records)
    validated, stats = build_silver_records([group])
    assert len(validated) == len(records)
    assert stats["collections"] == 1


def test_device_compatibility_in_a_primary_product_is_not_aftermarket_negative():
    title = "Hamile 1.55 inch Smart Watch for Android Phones Compatible with iPhone, Fitness Watch with Heart Rate"
    assert classify_type_only(title, "smart watch") == (True, "constraint_satisfied")


def test_charger_compatible_with_watch_is_accessory_negative():
    title = "Updated Charger Compatible with Samsung Galaxy Smart Watch 42mm 46mm, Replacement Charging Dock"
    assert classify_type_only(title, "smart watch") == (False, "accessory_not_product")


def test_type_name_late_in_title_is_ambiguous_not_positive():
    title = "Bluetooth 5.0 True Wireless Mini Earbuds Pods Buds Headset with Portable Charger (Black)"
    assert classify_type_only(title, "portable charger") is None


def test_product_specific_cases_and_chargers_are_hard_negatives():
    case = "Navitech Hard Protective Grey with Red Zip Smart Watch Case Compatible with Garmin Legacy"
    charger = "MEROM Charger for TINECO Cordless Vacuum A10 A11 iFLOOR S3 Series Cordless Stick Vacuum Cleaner"
    assert classify_type_only(case, "smart watch") == (False, "accessory_not_product")
    assert classify_type_only(charger, "vacuum cleaner") == (False, "accessory_not_product")


def test_incomplete_product_subtype_is_negative_even_when_type_word_is_present():
    lip_balm = "Banana Boat Aloe Vera with Vitamin E Sunscreen Lip Balm, SPF 45"
    charging_cable = "USB charging cable for portable charger power banks"
    assert classify_type_only(lip_balm, "sunscreen") == (False, "product_type_mismatch")
    assert classify_type_only(charging_cable, "portable charger") == (False, "product_type_mismatch")
