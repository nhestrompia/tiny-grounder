"""Seeded synthetic row-binding data with controlled semantic near-misses."""

from __future__ import annotations

import random
from typing import Any

from tools.binder_dataset import stable_id

REASON_INCLUDE = "synthetic_constraint_satisfied"
BRANDS = ["Anker", "Oral-B", "Nike", "Sony", "Belkin", "Logitech"]
PRODUCTS = {
    "charging cable": ("cable", ["charging cable", "USB-C cable"]),
    "toothbrush heads": ("brush heads", ["toothbrush heads", "replacement brush heads"]),
    "running shoes": ("shoes", ["running shoes", "trainers"]),
    "wireless headphones": ("headphones", ["wireless headphones", "over-ear headphones"]),
}
ASPECTS = {
    "customer service": {
        "positive": ["support never answered my emails", "customer service was unhelpful", "I could not get help from support"],
        "negative": ["customer service was excellent", "support solved it quickly", "I have no complaint about support"],
        "unrelated": ["the box arrived late", "the color is nice", "setup was confusing"],
    },
    "battery life": {
        "positive": ["the battery drains before lunch", "battery life is much too short", "it needs charging every few hours"],
        "negative": ["the battery lasts all week", "battery life is not a problem", "it holds a charge well"],
        "unrelated": ["the case feels cheap", "the buttons are loud", "the screen is bright"],
    },
    "print quality": {
        "positive": ["prints look faded and streaky", "the print quality is poor", "photos come out blurry"],
        "negative": ["print quality is crisp", "I do not have print quality issues", "text looks sharp"],
        "unrelated": ["it is bulky", "the price increased", "shipping was fast"],
    },
}


def field(value: Any) -> dict[str, Any]:
    return {"text": str(value), "value": value, "unit": None, "state": {}}


def row(key: str, values: dict[str, Any]) -> dict[str, Any]:
    return {"key": key, "key_quality": "synthetic", "fields": {k: field(v) for k, v in values.items()}}


def base_record(template: str, goal: str, collection: dict[str, Any], group: str) -> dict[str, Any]:
    return {"source": "synthetic", "family": f"synthetic:{template}", "task": template, "goal": goal,
            "subgoal": "select rows that satisfy the goal constraints", "output_schema": None,
            "collection": collection, "coverage": {"complete": True, "required": True}, "group_id": group}


def emit(base: dict[str, Any], item: dict[str, Any], include: bool | None, reason: str, near: str = "") -> dict[str, Any]:
    rec = dict(base)
    rec["row"] = item
    rec["label"] = {"include": include, "abstain": include is None, "reason_code": reason}
    if near:
        rec["near_miss_type"] = near
    rec["id"] = stable_id(base["group_id"], item["key"], reason, include)
    return rec


def catalog_rows(rng: random.Random, brand: str, product: str, price_cap: int, rating_min: int) -> list[dict[str, Any]]:
    noun, aliases = PRODUCTS[product]
    alias = rng.choice(aliases)
    price = price_cap - rng.randint(2, 8)
    other_product = rng.choice([name for name in PRODUCTS if name != product])
    other_alias = rng.choice(PRODUCTS[other_product][1])
    other_brand = rng.choice([name for name in BRANDS if name != brand])
    genuine = rng.choice(["Genuine ", ""])
    rows = [
        row("target", {"title": f"{genuine}{brand} {alias} 2m", "price": price, "rating": rating_min + 0.4}),
        row("compatible", {"title": f"Compatible with {brand} {alias} 2m", "price": price - 3, "rating": 4.8}),
        row("offbrand", {"title": f"{other_brand} {alias} 2m", "price": price - 1, "rating": rating_min + 0.3}),
        row("other_product", {"title": f"{brand} {other_alias}", "price": price - 1, "rating": rating_min + 0.2}),
        row("accessory", {"title": f"{brand} {alias} carrying case", "price": price - 1, "rating": 4.7}),
        row("bundle", {"title": f"{brand} {alias} 2m bundle of 3", "price": price - 2, "rating": 4.6}),
        row("expensive", {"title": f"{brand} {alias} premium", "price": price_cap + 5, "rating": 4.9}),
        row("low_rating", {"title": f"{brand} {alias} basic", "price": price - 4, "rating": rating_min - 0.5}),
    ]
    rng.shuffle(rows)
    return rows


def catalog_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    brand, product = rng.choice(BRANDS), rng.choice(list(PRODUCTS))
    price_cap, rating_min = rng.choice([20, 25, 40, 60]), rng.choice([3, 4])
    goal = rng.choice([
        f"Find genuine {brand} {product} under ${price_cap} with at least {rating_min} stars; exclude accessories, compatible-only items, and bundles.",
        f"Which single genuine {brand} {product} cost less than ${price_cap} and have a rating of {rating_min} stars or higher?",
    ])
    collection = {"label": "Search results", "kind": "catalog", "columns": ["title", "price", "rating"]}
    base = base_record("catalog_boundary", goal, collection, f"synth:catalog:{index}")
    out = []
    for item in catalog_rows(rng, brand, product, price_cap, rating_min):
        key = item["key"]
        labels = {
            "target": (True, REASON_INCLUDE, ""),
            "compatible": (False, "compatible_not_genuine", "genuine_brand_vs_compatible"),
            "offbrand": (False, "brand_mismatch", "genuine_brand_vs_compatible"),
            "other_product": (False, "product_type_mismatch", "product_type_boundary"),
            "accessory": (False, "product_vs_accessory", "product_vs_accessory"),
            "bundle": (False, "bundle_not_single", "bundle_vs_single"),
            "expensive": (False, "price_above_threshold", "price_threshold"),
            "low_rating": (False, "rating_below_threshold", "rating_threshold"),
        }
        out.append(emit(base, item, *labels[key]))
    return out


def review_rows(rng: random.Random, aspect: str) -> list[dict[str, Any]]:
    spec = ASPECTS[aspect]
    rows = []
    for index, text in enumerate(spec["positive"][:2]):
        rows.append(row(f"pos{index}", {"author": f"Reviewer {index}", "content": text, "rating": 2}))
    rows.append(row("negated", {"author": "Happy User", "content": rng.choice(spec["negative"]), "rating": 5}))
    rows.append(row("unrelated", {"author": "Other User", "content": rng.choice(spec["unrelated"]), "rating": 3}))
    duplicate = dict(rows[0])
    duplicate["key"] = "duplicate"
    rows.append(duplicate)
    rng.shuffle(rows)
    return rows


def review_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    aspect = rng.choice(list(ASPECTS))
    goal = rng.choice([
        f"Which reviewers complain about {aspect}?",
        f"List reviewer names whose reviews mention problems with {aspect}.",
    ])
    collection = {"label": "Customer Reviews", "kind": "reviews", "columns": ["author", "content", "rating"]}
    base = base_record("review_aspect", goal, collection, f"synth:review:{index}")
    out = []
    for item in review_rows(rng, aspect):
        key = item["key"]
        include = key.startswith("pos") or key == "duplicate"
        reason = "aspect_affirmed" if include else ("aspect_negated" if key == "negated" else "aspect_not_relevant")
        near = "duplicate" if key == "duplicate" else ("negation" if key == "negated" else "")
        out.append(emit(base, item, include, reason, near))
    return out


def order_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    product = rng.choice(["framed print", "desk lamp", "office chair"])
    color, size = rng.choice(["blue", "green", "black"]), rng.choice(["16 in x 24 in", "small", "large"])
    goal = f"What {rng.choice(['color', 'size'])} was the purchased {product}?"
    rows = [
        row("target", {"product": product, "option-color": color, "option-size": size, "price": 29.99}),
        row("other_variant", {"product": product, "option-color": "red", "option-size": "12 in x 18 in", "price": 19.99}),
        row("other_product", {"product": "poster tube", "option-color": color, "option-size": size, "price": 9.99}),
    ]
    rng.shuffle(rows)
    collection = {"label": "Items Ordered", "kind": "order_items", "columns": ["product", "option-color", "option-size", "price"]}
    base = base_record("order_variant", goal, collection, f"synth:order:{index}")
    return [emit(base, item, item["key"] == "target", "purchased_variant" if item["key"] == "target" else "wrong_order_item",
                 "product_type_boundary" if item["key"] == "other_product" else "") for item in rows]


def file_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    ext, size_cap = rng.choice(["pdf", "csv", "png"]), rng.choice([2, 5, 10])
    goal = f"Select {ext.upper()} files smaller than {size_cap} MB that were modified after 2026-01-01."
    rows = [
        row("target", {"name": f"report.{ext}", "type": ext, "size_mb": size_cap - 1, "modified": "2026-02-03"}),
        row("wrong_type", {"name": f"report.{ext}x", "type": ext + "x", "size_mb": size_cap - 1, "modified": "2026-02-03"}),
        row("too_large", {"name": f"archive.{ext}", "type": ext, "size_mb": size_cap + 4, "modified": "2026-02-03"}),
        row("too_old", {"name": f"old.{ext}", "type": ext, "size_mb": size_cap - 1, "modified": "2025-11-20"}),
    ]
    rng.shuffle(rows)
    collection = {"label": "Files", "kind": "file_list", "columns": ["name", "type", "size_mb", "modified"]}
    base = base_record("file_filter", goal, collection, f"synth:file:{index}")
    reasons = {"target": (True, REASON_INCLUDE, ""), "wrong_type": (False, "type_extension_near_miss", "file_type_near_miss"),
               "too_large": (False, "size_above_threshold", "size_threshold"), "too_old": (False, "date_before_threshold", "date_threshold")}
    return [emit(base, item, *reasons[item["key"]]) for item in rows]


def settings_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    domain, setting = rng.choice(["editor", "terminal", "browser"]), rng.choice(["autosave", "shortcut", "notifications"])
    goal = f"Select enabled {domain} {setting} settings for the workspace profile."
    rows = [
        row("target", {"setting": f"{domain}.{setting}", "enabled": True, "profile": "workspace", "value": "on"}),
        row("similar_name", {"setting": f"{domain}.{setting}.advanced", "enabled": True, "profile": "workspace", "value": "on"}),
        row("wrong_profile", {"setting": f"{domain}.{setting}", "enabled": True, "profile": "user", "value": "on"}),
        row("disabled", {"setting": f"{domain}.{setting}", "enabled": False, "profile": "workspace", "value": "off"}),
    ]
    rng.shuffle(rows)
    collection = {"label": "Settings", "kind": "settings_list", "columns": ["setting", "enabled", "profile", "value"]}
    base = base_record("settings_filter", goal, collection, f"synth:settings:{index}")
    reasons = {"target": (True, REASON_INCLUDE, ""), "similar_name": (False, "setting_name_near_miss", "settings_name_near_miss"),
               "wrong_profile": (False, "wrong_settings_scope", "settings_scope"), "disabled": (False, "setting_disabled", "boolean_state")}
    return [emit(base, item, *reasons[item["key"]]) for item in rows]


def abstain_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    goal = "Find products rated at least 4 stars under $30."
    rows = [row("missing_rating", {"title": "Genuine Acme cable", "price": 19.99}),
            row("other", {"title": "Acme cable case", "price": 9.99})]
    collection = {"label": "Products", "kind": "catalog", "columns": ["title", "price"]}
    base = base_record("missing_evidence", goal, collection, f"synth:abstain:{index}")
    return [emit(base, item, None, "missing_required_column") for item in rows]


def generate_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    if index % 17 == 16:
        return abstain_case(rng, index)
    makers = [catalog_case, review_case, order_case, file_case, settings_case]
    return makers[index % len(makers)](rng, index)


def generate_synthetic_records(*, count: int = 1200, seed: int = 20261207) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    records, index = [], 0
    while len(records) < count:
        records.extend(generate_case(rng, index))
        index += 1
    return records
