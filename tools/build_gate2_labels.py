"""Build the dev-only Gate-2 oracle labels by joining official expected answers to live extracted rows.

The output is benchmark evidence and is written only under runs/ (gitignored). The script never reads any
WebArena test-split artifact; task specs come from the same dev dataset already used to generate teacher/tasks.yaml.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import urllib.request
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urljoin

from tools.webarena import DATASET, SITES, resolve
from tools.webarena_explore128 import iter_allowed_tasks, load_dev_split

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "runs" / "gate2" / "oracle-labels.json"
DERIVATION = REPO / "runs" / "gate2" / "label-derivation.json"
SHOP = SITES["shopping"]["url"]
STATE = REPO / SITES["shopping"]["state"]

CATALOG_QUERIES = {
    "wa-279": "sony",
    "wa-280": "anker",
    "wa-281": '"oral b kids"',
    "wa-282": "nike",
}
REVIEW_ASPECT_ALIASES = {
    "wa-21": ("ear cups small", ("ear cups", "too small", "small")),
    "wa-22": ("under water photo", ("under water", "underwater", "photo")),
    "wa-23": ("good fingerprint resistant", ("fingerprint", "resistant")),
    "wa-24": ("price being unfair", ("price", "unfair", "expensive")),
    "wa-25": ("print quality", ("print quality", "printing")),
    "wa-26": ("complain of the customer service", ("customer service", "customer support", "service")),
}
ORDER_TARGETS = {
    "wa-146": {"order": "175", "kind": "frame_size"},
    "wa-148": {"order": "175", "kind": "frame_color"},
    "wa-149": {"order": "157", "kind": "plant_color"},
    "wa-150": {"order": "148", "kind": "price"},
}
REVIEW_RATING_TASKS = {
    "wa-387": {"field": "author", "min_percent": 80},
    "wa-388": {"field": "author", "max_percent": 40},
}
REVIEW_PRODUCT_QUERIES = {
    "wa-387": "eyzutak phone case",
    "wa-388": "eyzutak phone case",
}


def norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def canonical_title(text: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").casefold())


def load_tasks() -> dict[str, dict[str, Any]]:
    dev, _pilot = load_dev_split()
    return {f"wa-{task['task_id']}": task for task in iter_allowed_tasks(DATASET, dev)}


def expected(task: dict[str, Any]) -> dict[str, Any]:
    return next(item["expected"] for item in task["eval"] if item["evaluator"] == "AgentResponseEvaluator")


def answer_values(task: dict[str, Any]) -> list[Any]:
    value = expected(task).get("retrieved_data")
    if isinstance(value, list) and value and isinstance(value[0], dict) and "names" in value[0]:
        return list(value[0]["names"])
    return list(value or [])


def accepted_strings(values: list[Any]) -> set[str]:
    out = set()
    for value in values:
        if isinstance(value, str):
            out.add(norm(value))
        elif isinstance(value, list):
            out.update(norm(item) for item in value if isinstance(item, str))
    return out


def parse_catalog_page(html: str) -> tuple[list[dict[str, Any]], int]:
    segments = html.split('<li class="item product product-item">')[1:]
    rows = []
    for segment in segments:
        key_match = re.search(r'id="product-item-info_(\d+)"', segment)
        link_match = re.search(r'<a class="product-item-link"\s+href="([^"]+)"[^>]*>(.*?)</a>', segment, flags=re.S)
        price_match = re.search(r'data-price-amount="([0-9.]+)"', segment)
        rating_match = re.search(r'class="rating-result"[^>]*title="(\d+)%"', segment)
        if not key_match or not link_match:
            continue
        key = key_match.group(1)
        title = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", link_match.group(2)))).strip()
        price = None
        if price_match:
            amount = float(price_match.group(1))
            price = {"value": amount, "currency": "USD", "currency_symbol": "$", "raw": f"${amount:.2f}"}
        cells = {"title": title, "price": price}
        if rating_match:
            percent = int(rating_match.group(1))
            cells["rating"] = {"value": percent * 5 / 100, "scale": 5, "percent": percent}
        rows.append({"key": key, "cells": cells, "row": cells})
    total_match = re.search(r'of\s*<span class="toolbar-number">(\d+)</span>', html)
    return rows, int(total_match.group(1)) if total_match else len(rows)


def fetch_catalog_page(url: str) -> tuple[list[dict[str, Any]], int]:
    with urllib.request.urlopen(url, timeout=20) as response:
        return parse_catalog_page(response.read().decode("utf-8", "ignore"))


def database_product_rows(names: list[Any]) -> list[dict[str, Any]]:
    escaped = [str(name).replace("'", "''") for name in names]
    prefixes = [name[:40].replace("%", "").replace("_", " ") for name in escaped]
    matches = " or ".join(f"v.value like '{prefix}%'" for prefix in prefixes)
    sql = (
        "select v.entity_id, v.value, d.value "
        "from catalog_product_entity_varchar v "
        "left join catalog_product_entity_decimal d "
        "on d.entity_id=v.entity_id and d.attribute_id=77 "
        f"where v.attribute_id=73 and v.store_id=0 and ({matches})"
    )
    encoded_sql = base64.b64encode(sql.encode("utf-8")).decode("ascii")
    php = "$x=require '/var/www/magento2/app/etc/env.php'; echo $x['db']['connection']['default']['password'];"
    encoded_php = base64.b64encode(php.encode("utf-8")).decode("ascii")
    # Read Magento's local fixture password inside the container; do not copy credentials into this public repo.
    script = (
        f"SQL=$(printf %s {encoded_sql} | base64 -d); "
        f"PHP=$(printf %s {encoded_php} | base64 -d); "
        'DBPASS=$(php -r "$PHP"); '
        'mysql -h127.0.0.1 -umagentouser -p"$DBPASS" magentodb --batch --raw --skip-column-names -e "$SQL"'
    )
    result = subprocess.run(
        ["docker", "exec", "wa-shopping", "sh", "-lc", script],
        check=True, capture_output=True, text=True, timeout=20,
    )
    rows = []
    for line in result.stdout.splitlines():
        key, title, price_text = line.split("\t", 2)
        amount = float(price_text) if price_text not in {"", "NULL"} else None
        price = {"value": amount, "currency": "USD", "currency_symbol": "$", "raw": f"${amount:.2f}"} if amount is not None else None
        cells = {"title": title, "price": price}
        rows.append({"key": key, "cells": cells, "row": cells})
    return rows


def display_text(value: Any) -> str:
    return str(value.get("value")) if isinstance(value, dict) and "value" in value else str(value or "")


def catalog_entry(task: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    gold_values = [str(value) for value in answer_values(task) if isinstance(value, str)]
    wanted = accepted_strings(answer_values(task))
    by_norm = {norm(value): str(value) for value in gold_values}
    by_canonical = {canonical_title(value): str(value) for value in gold_values}
    matches = {}
    unmatched = sorted(wanted)
    for row in rows:
        title = norm(row["cells"].get("title"))
        canonical = canonical_title(row["cells"].get("title"))
        gold_text = by_norm.get(title) or by_canonical.get(canonical)
        if gold_text is None:
            candidates = [
                (candidate, value) for candidate, value in by_canonical.items()
                if canonical.startswith(candidate) and 0 < len(canonical) - len(candidate) <= 2
            ]
            if candidates:
                _candidate, gold_text = max(candidates, key=lambda item: len(item[0]))
        if gold_text is not None:
            unmatched = [item for item in unmatched if canonical_title(item) != canonical and not canonical.startswith(canonical_title(item))]
            exact = str(row["cells"].get("title") or "")
            price = row["cells"].get("price")
            matches[row["key"]] = {
                "include": True,
                "reason_code": "requested_product_type",
                "reason": "row title satisfies the requested product constraint",
                "fields": {"title": {"exact": exact, "normalized": gold_text}, "price": {"exact": price, "normalized": display_text(price)}},
            }
    spec = {
        "goal_regex": re.escape(str(task["intent"][:80])),
        "required_columns": ["title", "price"],
        "output_shape": {"names": "normalized full product titles", "min": "number", "max": "number"},
        "population": {"required": True, "expected_cardinality": len(answer_values(task))},
        "collections": [{
            "match": {"label_regex": "Products|Search results"},
            "rows": matches,
            "default_exclude": {"reason_code": "product_type_boundary", "reason": "row is outside the requested product constraint boundary"},
        }],
    }
    return spec, {"gold_names": len(wanted), "joined_rows": len(matches), "unmatched": unmatched}

def clean_html(fragment: str) -> str:
    text = unescape(re.sub(r"<[^>]+>", "", fragment))
    return re.sub(r"\s+", " ", text).strip()


def parse_review_html(html: str) -> list[dict[str, Any]]:
    rows = []
    for segment in re.findall(r'<li class="item review-item".*?</li>', html, flags=re.S):
        key_match = re.search(r'id="review_(\d+)_vote_', segment)
        author_match = re.search(r'itemprop="author"[^>]*>(.*?)</strong>', segment, flags=re.S)
        content_match = re.search(r'<div class="review-content"[^>]*>(.*?)</div>', segment, flags=re.S)
        title_match = re.search(r'<div class="review-title"[^>]*>(.*?)</div>', segment, flags=re.S)
        rating_match = re.search(r'class="rating-result"[^>]*title="(\d+)%"', segment)
        if not key_match or not author_match:
            continue
        cells = {
            "author": clean_html(author_match.group(1)),
            "content": clean_html(content_match.group(1)) if content_match else "",
            "title": clean_html(title_match.group(1)) if title_match else "",
        }
        if rating_match:
            percent = int(rating_match.group(1))
            cells["rating"] = {"value": percent * 5 / 100, "scale": 5, "percent": percent}
        rows.append({"key": f"review_{key_match.group(1)}", "cells": cells, "row": cells})
    return rows


def direct_reviews(start_url: str) -> list[dict[str, Any]]:
    url = resolve(start_url)
    html = urllib.request.urlopen(url, timeout=20).read().decode("utf-8", "ignore")
    product = re.search(r'listAjax(?:\\u002F|/)id(?:\\u002F|/)(\d+)', html)
    if not product:
        return []
    endpoint = urljoin(SHOP, f"review/product/listAjax/id/{product.group(1)}/")
    rows = []
    seen = set()
    for page_number in range(1, 11):
        page_url = f"{endpoint}?limit=50&p={page_number}"
        reviews = urllib.request.urlopen(page_url, timeout=20).read().decode("utf-8", "ignore")
        page_rows = parse_review_html(reviews)
        new_rows = [row for row in page_rows if row["key"] not in seen]
        rows.extend(new_rows)
        seen.update(row["key"] for row in new_rows)
        if not new_rows or "pages-item-next" not in reviews:
            break
    return rows


def first_product_url(query: str, required_token: str = "") -> str:
    url = urljoin(SHOP, "catalogsearch/result/?q=" + quote_plus(query))
    html = urllib.request.urlopen(url, timeout=20).read().decode("utf-8", "ignore")
    for href, title_html in re.findall(r'<a class="product-item-link"\s+href="([^"]+)"[^>]*>(.*?)</a>', html, flags=re.S):
        title = clean_html(title_html)
        if not required_token or required_token.casefold() in title.casefold():
            return href
    raise RuntimeError(f"no product search result for {query!r}")


def read_reviews(start_url: str) -> list[dict[str, Any]]:
    return direct_reviews(start_url)


def duplicate_display(raw: str) -> str:
    half = len(raw) // 2
    return raw[:half] if len(raw) % 2 == 0 and raw[:half] == raw[half:] else raw


def evidence_span(content: str, aliases: tuple[str, ...]) -> str:
    folded = content.casefold()
    positions = [folded.find(alias.casefold()) for alias in aliases if folded.find(alias.casefold()) >= 0]
    center = min(positions) if positions else 0
    start = max(0, center - 100)
    end = min(len(content), center + 180)
    return re.sub(r"\s+", " ", content[start:end]).strip(" .")


def preferred_author_normalization(author: str, wanted: set[str]) -> str:
    """Choose an accepted reviewer spelling, preferring exact source text over duplicate-display cleanup."""
    deduplicated = duplicate_display(author)
    if norm(author) in wanted:
        return author
    if norm(deduplicated) in wanted:
        return deduplicated
    return author


def review_entry(task_id: str, task: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    wanted = accepted_strings(answer_values(task))
    aspect, aliases = REVIEW_ASPECT_ALIASES[task_id]
    matches = {}
    for row in rows:
        author = str(row["cells"].get("author") or "")
        normalized_author = preferred_author_normalization(author, wanted)
        if norm(author) in wanted or norm(duplicate_display(author)) in wanted:
            content = str(row["cells"].get("content") or "")
            matches[row["key"]] = {
                "include": True,
                "reason_code": "aspect_affirmed",
                "reason": "reviewer evidence affirms the requested aspect",
                "aspect": aspect,
                "polarity": "affirmed",
                "evidence_span": evidence_span(content, aliases),
                "fields": {"author": {"exact": author, "normalized": normalized_author}},
            }
    uses_cleanup = any(
        str(item.get("fields", {}).get("author", {}).get("normalized")) != str(item.get("fields", {}).get("author", {}).get("exact"))
        for item in matches.values()
    )
    author_shape = ("accepted reviewer author strings; use normalized author when it differs from exact source text"
                    if uses_cleanup else "exact raw source author strings")
    spec = {
        "goal_regex": re.escape(str(task["intent"][:80])),
        "required_columns": ["author", "rating", "title", "content"],
        "output_shape": {"retrieved_data": author_shape},
        "population": {"required": True, "expected_cardinality": len(answer_values(task))},
        "collections": [{
            "match": {"label_regex": "Customer Reviews"},
            "rows": matches,
            "default_exclude": {"reason_code": "aspect_not_relevant", "reason": "review row does not affirm the requested aspect"},
        }],
    }
    return spec, {"gold_answer_entries": len(answer_values(task)), "accepted_reviewer_spellings": len(wanted), "joined_rows": len(matches), "extracted_rows": len(rows)}


def review_rating_match(row: dict[str, Any], field: str, percent: float, raw_value: str, normalized_value: str) -> dict[str, Any]:
    rating = row["cells"].get("rating")
    return {
        "include": True,
        "reason_code": "requested_review_rating",
        "reason": "review rating satisfies the requested star boundary",
        "aspect": f"rating {percent / 20:g} of 5 stars",
        "polarity": "affirmed",
        "fields": {
            field: {"exact": raw_value, "normalized": normalized_value},
            "rating": {"exact": rating, "normalized": percent},
            "dedupe_key": {"exact": norm(normalized_value), "normalized": norm(normalized_value)},
        },
    }


def review_rating_entry(task_id: str, task: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    config = REVIEW_RATING_TASKS[task_id]
    field = str(config["field"])
    wanted = accepted_strings(answer_values(task))
    matches = {}
    for row in rows:
        rating = row["cells"].get("rating")
        percent = rating.get("percent") if isinstance(rating, dict) else None
        if percent is None:
            continue
        if "min_percent" in config and percent < int(config["min_percent"]):
            continue
        if "max_percent" in config and percent > int(config["max_percent"]):
            continue
        raw_value = str(row["cells"].get(field) or "")
        normalized_value = preferred_author_normalization(raw_value, wanted) if field == "author" else raw_value
        matches[row["key"]] = review_rating_match(row, field, percent, raw_value, normalized_value)
    unique_values = {norm(item["fields"][field]["normalized"]) for item in matches.values()}
    expected_values = accepted_strings(answer_values(task))
    spec = {
        "goal_regex": re.escape(str(task["intent"][:80])),
        "required_columns": [field, "rating", "content"],
        "output_shape": {"retrieved_data": f"unique normalized review {field} strings"},
        "population": {"required": True, "expected_cardinality": len(answer_values(task))},
        "collections": [{
            "match": {"label_regex": "Customer Reviews"},
            "rows": matches,
            "default_exclude": {"reason_code": "rating_outside_boundary", "reason": "review rating is outside the requested star boundary"},
        }],
    }
    derivation = {
        "joined_rows": len(matches),
        "unique_normalized_values": len(unique_values),
        "gold_answer_entries": len(answer_values(task)),
        "expected_values_covered": len(unique_values & expected_values),
        "unexpected_values": sorted(unique_values - expected_values),
        "missing_values": sorted(expected_values - unique_values),
        "extracted_rows": len(rows),
    }
    return spec, derivation


def build_review_ratings(tasks: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    specs, derivations = {}, {}
    product_cache = {}
    for task_id in REVIEW_RATING_TASKS:
        task = tasks[task_id]
        if task_id in REVIEW_PRODUCT_QUERIES:
            query = REVIEW_PRODUCT_QUERIES[task_id]
            if query not in product_cache:
                product_cache[query] = first_product_url(query, "eyzutak")
            start_url = product_cache[query]
        else:
            start_url = task["start_urls"][0]
        rows = read_reviews(start_url)
        spec, derivation = review_rating_entry(task_id, task, rows)
        derivation["review_source"] = start_url
        specs[task_id], derivations[task_id] = spec, derivation
    return specs, derivations


def parse_order_html(html: str) -> list[dict[str, Any]]:
    rows = []
    for match in re.finditer(r'<tr id="(order-item-row-\d+)">(.*?)</tr>', html, flags=re.S):
        key, segment = match.groups()
        product_match = re.search(r'<strong class="product name product-item-name">(.*?)</strong>', segment, flags=re.S)
        cells = {"product": clean_html(product_match.group(1)) if product_match else ""}
        price_match = re.search(r'<td class="col price".*?<span class="price">\$?([0-9,.]+)</span>', segment, flags=re.S)
        if price_match:
            amount = float(price_match.group(1).replace(",", ""))
            cells["price"] = {"value": amount, "currency": "USD", "currency_symbol": "$", "raw": f"${amount:.2f}"}
        for dt, dd in re.findall(r'<dt>(.*?)</dt>\s*<dd>\s*(.*?)\s*</dd>', segment, flags=re.S):
            cells[f"option-{clean_html(dt).casefold()}"] = clean_html(dd)
        rows.append({"key": key, "cells": cells, "row": cells})
    return rows


def order_rows(order_id: str) -> tuple[list[dict[str, Any]], str]:
    state = json.loads(STATE.read_text(encoding="utf-8"))
    cookie = "; ".join(f"{item['name']}={item['value']}" for item in state.get("cookies", []))
    path = f"sales/order/view/order_id/{order_id}/"
    request = urllib.request.Request(urljoin(SHOP, path), headers={"Cookie": cookie})
    html = urllib.request.urlopen(request, timeout=20).read().decode("utf-8", "ignore")
    return parse_order_html(html), path

def cell_has_value(row: dict[str, Any], needle: str) -> bool:
    values = []
    for value in row["cells"].values():
        if isinstance(value, dict):
            values.extend(str(value.get(key)) for key in ("value", "raw", "text") if value.get(key) is not None)
        else:
            values.append(str(value))
    return any(norm(value) == norm(needle) or norm(needle) in norm(value) for value in values)


def row_matches_gold(row: dict[str, Any], gold: Any) -> bool:
    """String gold: the value appears in a cell. Dimension gold ({width, height} number patterns): both numbers
    appear together in one cell (e.g. 16"x24" or 16*24), so prices or quantities cannot match by accident."""
    if not isinstance(gold, dict):
        return cell_has_value(row, str(gold))
    numbers = [gold_number(value) for value in gold.values()]
    if not all(numbers):
        return False
    pattern = r"\D{1,6}".join(rf"(?<!\d){re.escape(number)}(?!\d)" for number in numbers)
    return any(re.search(pattern, str(value)) for value in row["cells"].values())


def gold_number(pattern: Any) -> str:
    match = re.search(r"\^?(\d+(?:\.\d+)?)", str(pattern))
    return match.group(1) if match else ""


def order_entry(task_id: str, task: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    gold = answer_values(task)[0]
    kind = ORDER_TARGETS[task_id]["kind"]
    row = next((item for item in rows if row_matches_gold(item, gold)), None)
    if row is None:
        raise RuntimeError(f"{task_id}: no extracted row matches gold evidence {gold!r}")
    fields = {}
    output_shape = {"retrieved_data": "exact source values"}
    if kind == "frame_color" or kind == "plant_color":
        fields["color"] = {"exact": str(gold), "normalized": str(gold)}
        output_shape["color"] = "exact configured option source string"
    elif kind == "price":
        price = row["cells"].get("price")
        fields["price"] = {"exact": price, "normalized": price.get("value") if isinstance(price, dict) else gold}
        output_shape["price"] = "number in USD"
    else:
        width, height = gold_number(gold.get("width")), gold_number(gold.get("height"))
        fields["width"] = {"exact": f'{width}"', "normalized": f"{width} in"}
        fields["height"] = {"exact": f'{height}"', "normalized": f"{height} in"}
        output_shape.update({"width": "number with inch unit", "height": "number with inch unit"})
    spec = {
        "goal_regex": re.escape(str(task["intent"][:80])),
        "required_columns": ["product", "option-color", "option-size", "price"],
        "output_shape": output_shape,
        "population": {"required": False, "expected_cardinality": 1},
        "collections": [{
            "match": {"label_regex": "^Items Ordered$"},
            "rows": {row["key"]: {
                "include": True,
                "reason_code": "purchased_variant",
                "reason": "extracted order-item row contains the requested purchased item evidence",
                "fields": fields,
            }},
            "default_exclude": {"reason_code": "wrong_order_item", "reason": "not the purchased variant requested by the goal"},
        }],
    }
    return spec, {"order": ORDER_TARGETS[task_id]["order"], "row_key": row["key"], "kind": kind}


def rating_entry(task: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    gold_percent = answer_values(task)[0]
    matches = {}
    for row in rows:
        title = norm(row["cells"].get("title"))
        rating = row["cells"].get("rating")
        percent = rating.get("percent") if isinstance(rating, dict) else None
        if percent == gold_percent and all(part in title for part in ("ugreen", "lightning", "3.5mm")):
            matches[row["key"]] = {
                "include": True,
                "reason_code": "requested_product_rating",
                "reason": "extracted row is the requested product and exposes the typed percent rating",
                "fields": {"rating": {"exact": rating, "normalized": percent}},
            }
    spec = {
        "goal_regex": re.escape(str(task["intent"][:80])),
        "required_columns": ["title", "rating"],
        "output_shape": {"rating": "percent integer, not raw scale"},
        "population": {"required": False, "expected_cardinality": 1},
        "collections": [{
            "match": {"label_regex": "Products|Search results"},
            "rows": matches,
            "default_exclude": {"reason_code": "wrong_product", "reason": "not the requested UGREEN adapter row"},
        }],
    }
    return spec, {"joined_rows": len(matches), "gold_percent": gold_percent}


def build_catalog(tasks: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    specs, derivations = {}, {}
    for task_id, query in CATALOG_QUERIES.items():
        rows = database_product_rows(answer_values(tasks[task_id]))
        spec, derivation = catalog_entry(tasks[task_id], rows)
        derivation.update({"query": query, "source_join": "dev-gold title prefix/exact match to Magento catalog_product_entity_varchar; entity_id is the extractor source_id row key", "candidate_source_rows": len(rows)})
        specs[task_id], derivations[task_id] = spec, derivation
    return specs, derivations


def build_reviews(tasks: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    specs, derivations = {}, {}
    for task_id in REVIEW_ASPECT_ALIASES:
        rows = read_reviews(tasks[task_id]["start_urls"][0])
        specs[task_id], derivations[task_id] = review_entry(task_id, tasks[task_id], rows)
    return specs, derivations


def build_orders(tasks: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    specs, derivations = {"wa-147": {"abstain": True, "reason_code": "ambiguous_referent", "reason": "2022 contains both a 16x24 frame candidate and a literal 18x24 poster-frame candidate"}}, {"wa-147": {"derivation": "manual abstention because Round-6 traces show benchmark referent ambiguity"}}
    cache = {}
    for task_id, config in ORDER_TARGETS.items():
        if config["order"] not in cache:
            cache[config["order"]] = order_rows(config["order"])
        rows, path = cache[config["order"]]
        spec, derivation = order_entry(task_id, tasks[task_id], rows)
        derivation["order_path"] = path
        specs[task_id], derivations[task_id] = spec, derivation
    return specs, derivations


def build_rating(tasks: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    first_url = urljoin(SHOP, "catalogsearch/result/?q=" + quote_plus("Ugreen lightning to 3.5mm cable") + "&product_list_limit=36")
    rows, _total = fetch_catalog_page(first_url)
    spec, derivation = rating_entry(tasks["wa-386"], rows)
    derivation["extracted_rows"] = len(rows)
    return {"wa-386": spec}, {"wa-386": derivation}


def main() -> int:
    print("building gate2 oracle labels", flush=True)
    tasks = load_tasks()
    all_specs, all_derivations = {}, {}
    for builder in (build_catalog, build_reviews, build_orders, build_rating, build_review_ratings):
        specs, derivations = builder(tasks)
        all_specs.update(specs)
        all_derivations.update(derivations)
        print(f"finished {builder.__name__}", flush=True)
    labels = {
        "version": 1,
        "split": "dev-only webarena-verified task ids present in runs/webarena/teacher/tasks.yaml",
        "derivation": "official AgentResponseEvaluator expected values joined to live rows extracted by the Round-6 tool; no test split inspected",
        "tasks": all_specs,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(labels, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    DERIVATION.write_text(json.dumps(all_derivations, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(OUT), "tasks": sorted(all_specs), "derivation": str(DERIVATION)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
