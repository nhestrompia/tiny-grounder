"""High-precision weak labels for train-safe real catalog rows.

The rules intentionally label only confident positives and hard negatives. Rows whose title is ambiguous are
omitted rather than converted into noisy supervision. Input collections must already be URL/entity fenced.
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Any

from tools.binder_dataset import read_jsonl, stable_id, validate_record, write_jsonl
from tools.binder_synth import (CATALOG_V2_DEVICE_DISTRACTORS, CATALOG_V2_GOAL_SURFACES,
                                CATALOG_V2_INCOMPLETE_TYPES, CATALOG_V2_TYPE_BRANDS,
                                CATALOG_V2_TYPES)

COMPATIBLE_RE = re.compile(r"^\s*(compatible with|for use with|aftermarket|replica)\b", re.IGNORECASE)
SECONDARY_COMPATIBLE_RE = re.compile(r"\b(compatible with|for use with)\b", re.IGNORECASE)
PART_RE = re.compile(
    r"\b(replacement part|spare part|repair kit|repair part|replacement filter|replacement lid|"
    r"replacement bulb|replacement ear|replacement cap|refill pouch|battery replacement)\b", re.IGNORECASE)
ACCESSORY_RE = re.compile(
    r"\b(carrying case|protective case|case for|cover for|charging case cover|silicone case|"
    r"screen protector|stand|holder|pouch|mounting bracket|wall mount|cable organizer|"
    r"charging cable|charger cable|charging dock|head cover|protective cap|shoe bag|replacement laces|"
    r"insoles|travel case|dust cover|strap)\b", re.IGNORECASE)
ACCESSORY_PRIMARY_RE = re.compile(
    r"^\s*(carrying case|protective case|case|cover|stand|holder|pouch|mounting bracket|wall mount|"
    r"cable organizer|charging cable|charger cable|charging dock|head cover|protective cap|shoe bag|"
    r"replacement laces|insoles|travel case|dust cover|strap)\b", re.IGNORECASE)
BUNDLE_RE = re.compile(r"\b(bundle|multipack|multi-pack|pack of \d+|\d+\s*[- ]\s*pack|\d+ count)\b", re.IGNORECASE)
GENERIC_WRONG_TYPE_RE = re.compile(
    r"\b(spy camera|hidden camera|security camera|nanny cam|stickers?|party favors?|candy|chocolate|"
    r"cleaning kit|descaling solution|shampoo barber cape|nail dust collector)\b", re.IGNORECASE)


def norm_text(text: str) -> str:
    text = str(text or "").casefold().replace("&", " and ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


def pluralize_phrase(phrase: str) -> str:
    words = phrase.split()
    if not words or words[-1].endswith("s"):
        return phrase
    last = words[-1]
    if last.endswith(("ch", "sh", "x")):
        last += "es"
    elif last.endswith("y") and len(last) > 1 and last[-2] not in "aeiou":
        last = last[:-1] + "ies"
    else:
        last += "s"
    return " ".join([*words[:-1], last])


def phrase_variants(phrase: str) -> set[str]:
    base = norm_text(phrase)
    variants = {base, pluralize_phrase(base)}
    if base.endswith("es") and len(base) > 3:
        variants.add(base[:-2])
    elif base.endswith("s") and len(base) > 2:
        variants.add(base[:-1])
    return {item for item in variants if len(item) >= 4}


def phrase_in_text(text: str, phrase: str) -> bool:
    compact = norm_text(text)
    for variant in phrase_variants(phrase):
        pattern = rf"(?<![a-z0-9]){re.escape(variant)}(?![a-z0-9])"
        if re.search(pattern, compact):
            return True
    return False



def phrase_position(text: str, phrase: str) -> int | None:
    compact = norm_text(text)
    positions = []
    for variant in phrase_variants(phrase):
        pattern = rf"(?<![a-z0-9]){re.escape(variant)}(?![a-z0-9])"
        match = re.search(pattern, compact)
        if match:
            positions.append(match.start())
    return min(positions) if positions else None


def type_position(title: str, product: str) -> int | None:
    positions = [phrase_position(title, phrase) for phrase in type_phrases(product)]
    positions = [position for position in positions if position is not None]
    return min(positions) if positions else None


def primary_type_match(title: str, product: str) -> str | None:
    position = type_position(title, product)
    if position is not None and position <= 48:
        return type_match(title, product)
    return None


def compatible_accessory_for_target(title: str, product: str) -> bool:
    match = SECONDARY_COMPATIBLE_RE.search(title)
    if not match or type_position(title, product) is None or type_position(title, product) < match.end():
        return False
    prefix = title[:match.start()].casefold()
    nouns = ("charger", "charging cable", "cable", "adapter", "case", "cover", "dock", "stand", "band", "strap", "filter")
    return any(re.search(rf"\b{re.escape(noun)}\b", prefix) for noun in nouns)

def title_text(row: dict[str, Any]) -> str:
    field = (row.get("fields") or {}).get("title") or {}
    return str(field.get("text") or field.get("value") or "")


def type_phrases(product: str) -> list[str]:
    spec = CATALOG_V2_TYPES[product]
    return sorted({product, *spec.get("aliases", [])}, key=len, reverse=True)


def type_match(title: str, product: str) -> str | None:
    for phrase in type_phrases(product):
        if phrase_in_text(title, phrase):
            return phrase
    return None


def distractor_phrases(product: str) -> set[str]:
    phrases = set(CATALOG_V2_DEVICE_DISTRACTORS.get(product) or [])
    phrases.update(CATALOG_V2_INCOMPLETE_TYPES.get(product) or [])
    if not phrases:
        for values in CATALOG_V2_DEVICE_DISTRACTORS.values():
            phrases.update(values[:2])
    return phrases


def competing_type_match(title: str, product: str) -> str | None:
    target_phrases = set(type_phrases(product))
    for other in sorted(CATALOG_V2_TYPES):
        if other == product:
            continue
        phrases = [item for item in type_phrases(other) if item not in target_phrases]
        if any(phrase_in_text(title, phrase) for phrase in phrases):
            return other
    return None


def distractor_match(title: str, product: str) -> str | None:
    for phrase in sorted(distractor_phrases(product), key=len, reverse=True):
        if phrase_in_text(title, phrase) and not type_match(title, product):
            return phrase
    return None



def product_accessory_primary(title: str, product: str) -> bool:
    compact = norm_text(title)
    accessory_nouns = {"case", "cover", "charger", "cable", "stand", "holder", "band", "strap", "dock", "filter", "lid", "cap"}
    for phrase in type_phrases(product):
        for variant in phrase_variants(phrase):
            pattern = rf"(?<![a-z0-9]){re.escape(variant)}(?![a-z0-9])"
            match = re.search(pattern, compact)
            if not match:
                continue
            following = compact[match.end():].strip().split()
            if following and following[0] in accessory_nouns:
                return True
            prefix = compact[:match.start()]
            if re.search(r"\b(charger|charging cable|cable|case|cover|dock|stand|holder|band|strap|filter)\b", prefix) and re.search(r"\bfor\b", prefix):
                return True
    return False

def boundary_reason(title: str, product: str | None = None) -> str | None:
    if COMPATIBLE_RE.search(title):
        return "compatible_not_genuine"
    if product and (compatible_accessory_for_target(title, product) or product_accessory_primary(title, product)):
        return "accessory_not_product"
    if PART_RE.search(title):
        return "replacement_part_not_product"
    if ACCESSORY_RE.search(title):
        return "accessory_not_product"
    return None



def incomplete_type_match(title: str, product: str) -> str | None:
    for phrase in sorted(CATALOG_V2_INCOMPLETE_TYPES.get(product) or [], key=len, reverse=True):
        if phrase_in_text(title, phrase):
            return phrase
    return None

def strong_wrong_type(title: str, product: str) -> str | None:
    if GENERIC_WRONG_TYPE_RE.search(title):
        return "generic_wrong_type"
    return distractor_match(title, product) or competing_type_match(title, product)


def accessory_ambiguous(title: str, product: str, boundary: str | None) -> bool:
    return (boundary == "accessory_not_product" and type_match(title, product) is not None
            and not ACCESSORY_PRIMARY_RE.search(title)
            and not compatible_accessory_for_target(title, product)
            and not product_accessory_primary(title, product))


def classify_type_only(title: str, product: str) -> tuple[bool, str] | None:
    if incomplete_type_match(title, product):
        return False, "product_type_mismatch"
    boundary = boundary_reason(title, product)
    if accessory_ambiguous(title, product, boundary):
        return None
    if boundary:
        return False, boundary
    wrong = strong_wrong_type(title, product)
    matched = type_match(title, product)
    if matched and primary_type_match(title, product) and not wrong:
        return True, "constraint_satisfied"
    if wrong and not matched:
        return False, "product_type_mismatch"
    return None


def brand_phrases(brand: str) -> set[str]:
    base = norm_text(brand)
    return {base, base.replace(" ", ""), base.replace(" ", "-")}


def brand_in_title(title: str, brand: str) -> bool:
    compact = norm_text(title).replace(" ", "")
    return any(norm_text(item).replace(" ", "") in compact for item in brand_phrases(brand))


def title_brand(title: str, product: str) -> str | None:
    hits = [brand for brand in CATALOG_V2_TYPE_BRANDS.get(product) or [] if brand_in_title(title, brand)]
    return hits[0] if hits else None


def classify_brand_type(title: str, product: str, brand: str) -> tuple[bool, str] | None:
    if incomplete_type_match(title, product):
        return False, "product_type_mismatch"
    boundary = boundary_reason(title, product)
    if accessory_ambiguous(title, product, boundary):
        return None
    if boundary:
        return False, boundary
    matched, wrong = type_match(title, product), strong_wrong_type(title, product)
    target_brand, other_brand = brand_in_title(title, brand), title_brand(title, product)
    if matched and primary_type_match(title, product) and target_brand and not wrong:
        return True, "constraint_satisfied"
    if matched and other_brand and not target_brand:
        return False, "brand_mismatch"
    if wrong and not matched:
        return False, "product_type_mismatch"
    return None


def query_type(collection: dict[str, Any]) -> str | None:
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(str(collection.get("url") or "")).query).get("q", [""])[0]
    query = norm_text(query)
    for product in sorted(CATALOG_V2_TYPES):
        if query == norm_text(product):
            return product
    return None


def base_for_goal(group: dict[str, Any], product: str, goal: str, suffix: str) -> dict[str, Any]:
    group_id = stable_id("silver", group["id"], product) + ":" + suffix
    return {"source": "silver", "family": "crawl", "task": "crawl-shopping", "goal": goal,
            "subgoal": "select rows that satisfy the goal constraints", "output_schema": None,
            "collection": group["collection"], "coverage": group.get("coverage") or {"complete": False},
            "group_id": group_id, "url": group.get("url"), "area": group.get("area"), "site": group.get("site")}


def emit_record(base: dict[str, Any], row: dict[str, Any], label: tuple[bool, str]) -> dict[str, Any]:
    include, reason = label
    record = dict(base)
    record["row"] = row
    record["label"] = {"include": include, "abstain": False, "reason_code": reason}
    record["id"] = stable_id(record["source"], record["task"], record["group_id"], row.get("key"), include)
    return record


def type_goal_text(product: str) -> str:
    surface = (CATALOG_V2_GOAL_SURFACES.get(product) or [product])[0]
    return (f"Provide me with the full names of all products that are {surface}, excluding accessories, "
            "parts, refills and cases, and also share the price range. Return names, min and max only.")


def group_records(group: dict[str, Any], product: str, suffix: str, goal: str,
                  classifier: Any) -> tuple[list[dict[str, Any]], Counter]:
    base = base_for_goal(group, product, goal, suffix)
    records, counts = [], Counter()
    for row in group.get("rows") or []:
        label = classifier(title_text(row))
        if label is None:
            counts["ambiguous_skipped"] += 1
            continue
        records.append(emit_record(base, row, label))
        counts["include" if label[0] else "exclude"] += 1
    return records, counts


def dominant_brand(group: dict[str, Any], product: str) -> str | None:
    counts = Counter()
    for row in group.get("rows") or []:
        title = title_text(row)
        if type_match(title, product) and not boundary_reason(title, product) and not strong_wrong_type(title, product):
            brand = title_brand(title, product)
            if brand:
                counts[brand] += 1
    return counts.most_common(1)[0][0] if counts and counts.most_common(1)[0][1] >= 2 else None


def silver_records_for_group(group: dict[str, Any], *, brand_goals: bool = True) -> tuple[list[dict[str, Any]], Counter]:
    product = query_type(group)
    counts = Counter()
    if not product or len(group.get("rows") or []) < 10:
        return [], counts
    counts["collections"] = 1
    records, item_counts = group_records(group, product, "type", type_goal_text(product),
                                         lambda title: classify_type_only(title, product))
    if item_counts["include"] >= 2 and item_counts["exclude"] >= 3:
        counts.update(item_counts)
        counts["type_groups"] += 1
    else:
        records = []
        counts["type_groups_rejected"] += 1
    if brand_goals:
        brand = dominant_brand(group, product)
        if brand:
            goal = (f"Provide me with the full names of {product} from {brand}, and also share the price range "
                    "for the available models. Return names, min and max only.")
            extra, brand_counts = group_records(group, product, "brand", goal,
                                                lambda title: classify_brand_type(title, product, brand))
            if brand_counts["include"] >= 2 and brand_counts["exclude"] >= 3:
                counts.update({f"brand_{key}": value for key, value in brand_counts.items()})
                counts["brand_groups"] += 1
                records.extend(extra)
            else:
                counts["brand_groups_rejected"] += 1
    return records, counts


def build_silver_records(collections: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    records, counts = [], Counter()
    for group in collections:
        item_records, item_counts = silver_records_for_group(group)
        records.extend(item_records)
        counts.update(item_counts)
    for record in records:
        validate_record(record)
    return records, dict(sorted(counts.items()))


def load_collection_files(paths: list[str]) -> list[dict[str, Any]]:
    groups = []
    for name in paths:
        groups.extend(read_jsonl(Path(name)))
    return groups


def command_build(args: argparse.Namespace) -> int:
    groups = load_collection_files(str(args.collections).split(","))
    records, stats = build_silver_records(groups)
    write_jsonl(Path(args.out), records)
    print(json.dumps({"out": args.out, "records": len(records), "stats": stats}, indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    build = sub.add_parser("build")
    build.add_argument("--collections", required=True, help="comma-separated collection JSONL paths")
    build.add_argument("--out", default="runs/binder/silver-records.jsonl")
    build.set_defaults(func=command_build)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
