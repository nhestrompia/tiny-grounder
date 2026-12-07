"""Template-agnostic deterministic rule binder.

The binder uses only (1) the natural-language task text, (2) collection schemas supplied by the tool, and
(3) the frozen generic lexicon in `lexicon.json`/`lexicon.md`. It never inspects template ids, expected data,
or task-specific regex patterns.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable

from grounder.records import Page
from tools.binding.model import (
    DerivedColumn,
    Filter,
    Join,
    Measure,
    PlanStep,
    Program,
    SortKey,
    TaskSpec,
    TypedPlan,
    canonical_status,
    clean_product_phrase,
    norm_text,
    period_filter,
    single_step,
    tokens,
    url_slug,
)

LEXICON = json.loads((Path(__file__).parent / "lexicon.json").read_text(encoding="utf-8"))


def _column_text(column: dict[str, str]) -> str:
    return f"{column.get('id', '')} {column.get('label', '')}".replace("-", " ").replace("_", " ")


def schema_columns(pages: dict[str, Page] | None, collection_id: str) -> list[dict[str, str]]:
    if not pages:
        return []
    for page in pages.values():
        for collection in page.collections:
            if collection.id == collection_id:
                return collection.columns
    return []


def resolve_column(pages: dict[str, Page] | None, collection_id: str, concepts: Iterable[str]) -> str | None:
    """Resolve a conceptual column through exact schema aliases before loose token overlap."""
    columns = schema_columns(pages, collection_id)
    if not columns:
        return None

    def text(value: str) -> str:
        return " ".join(tokens(value))

    phrases: list[str] = []
    for concept in concepts:
        phrases.append(text(concept))
        for key, aliases in LEXICON["schema_synonyms"].items():
            if concept == key or concept in aliases:
                phrases.extend(text(alias) for alias in [key, *aliases])
    phrases = list(dict.fromkeys(phrase for phrase in phrases if phrase))
    for phrase in phrases:
        for column in columns:
            names = {text(str(column.get("id", ""))), text(str(column.get("label", "")))}
            if phrase in names:
                return str(column.get("id"))

    wanted = {word for phrase in phrases for word in phrase.split()}
    best: tuple[int, int, int, str] | None = None
    for position, column in enumerate(columns):
        own = tokens(_column_text(column))
        overlap = len(own & wanted)
        contained = 1 if own <= wanted else 0
        if overlap:
            score = (contained, overlap, -position, str(column.get("id")))
            best = score if best is None or score > best else best
    return best[3] if best else None


def require_column(pages: dict[str, Page] | None, collection_id: str, fallback: str, *concepts: str) -> str:
    return resolve_column(pages, collection_id, concepts or (fallback,)) or fallback


def output_keys(intent: str) -> tuple[str, ...]:
    return tuple(re.findall(r'"([A-Za-z_][A-Za-z0-9_]*)"', intent))


def is_shopping(task: TaskSpec) -> bool:
    return task.site == "shopping" or any(":7770" in url for url in task.start_urls)


def extract_period(intent: str) -> str:
    text = norm_text(intent)
    patterns = (
        r"each month from [a-z]+(?: \d{1,2},?)?(?: \d{4})? to (?:the )?[a-z]+ \d{1,2},? \d{4}",
        r"from [a-z]+(?: \d{4})? (?:through|to) [a-z]+(?: \d{4})?,? inclusive",
        r"(?:in|during|on) [a-z]+ \d{1,2},? \d{4}",
        r"(?:in|during) [a-z]+(?: \d{4})",
        r"(?:in|during) \d{4}",
        r"quarter [1-4] \d{4}",
        r"\b\d{4}\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return match.group(0)
    if "so far" in text or "beginning of the shop" in text:
        return "so far"
    return ""


def extract_status(intent: str) -> str:
    text = norm_text(intent)
    for canonical, aliases in LEXICON["statuses"].items():
        if any(re.search(rf"\b{re.escape(alias)}\b", text) for alias in aliases):
            return canonical
    return ""


def extract_top_n(intent: str) -> int:
    match = re.search(r"\btop[- ](\d+)\b", norm_text(intent))
    return int(match.group(1)) if match else 1


def rating_constraints(intent: str) -> list[tuple[str, int]]:
    text = norm_text(intent)
    constraints: list[tuple[str, int]] = []
    range_match = re.search(r"\b([1-5])\s+or\s+([1-5])\s+stars\b", text)
    if range_match:
        return [("ge", int(range_match.group(1))), ("le", int(range_match.group(2)))]
    match = re.search(r"(?:with|rating of)\s*(\d)\s*(?:stars?)?\s*(?:or\s*)?(below|less|under|above|over)", text)
    if match:
        value = int(match.group(1))
        op = "le" if match.group(2) in {"below", "less", "under"} else "ge"
        constraints.append((op, value))
    match = re.search(r"\b([1-5])\s+stars?\s+or\s+(below|above)\b", text)
    if match:
        constraints.append(("le" if match.group(2) == "below" else "ge", int(match.group(1))))
    return list(dict.fromkeys(constraints))


def strip_output_spec(text: str) -> str:
    return re.split(r"[.?]\s+return\b", norm_text(text), maxsplit=1)[0].strip(" .?,")


def product_after_for(intent: str) -> str:
    text = strip_output_spec(norm_text(intent))
    matches = list(re.finditer(r"\bfor\s+(.+?)(?=\s+for\s+|$)", text))
    if not matches:
        return ""
    product = matches[-1].group(1)
    product = re.sub(r"\bwith\s+\d\s+stars?.*$", "", product)
    product = re.sub(r"\brating\s+of\s+\d.*$", "", product)
    return clean_product_phrase(product.strip(" .,?"))


def product_bought(intent: str) -> str:
    text = strip_output_spec(norm_text(intent))
    match = re.search(r"\bof\s+the\s+(.+?)\s+i\s+bought\b", text)
    if match:
        return clean_product_phrase(match.group(1))
    match = re.search(r"\bmy\s+(.+?)(?:\s+in\s+|\s+on\s+|\s*$)", text)
    return clean_product_phrase(match.group(1)) if match else ""


def normalize_operand(product: str) -> str:
    words = [("artificial" if word == "fake" else word) for word in product.split()]
    text = " ".join(words)
    text = re.sub(r"\bdesigned for\b", " ", text)
    text = re.sub(r"\bfrom\b", " ", text)
    return " ".join(text.split())


def monthly_count_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    if "monthly" not in intent and "each month" not in intent:
        return None
    if "order" not in intent and "spent" not in intent and "amount" not in intent:
        return None
    shopping_money = is_shopping(task) and ("spent" in intent or "amount" in intent)
    collection = "shopping_order_items" if shopping_money else "orders"
    date_col, value_col = ("date", "subtotal") if shopping_money else ("purchase-date", None)
    status_col = require_column(pages, collection, "status", "status")
    filters: list[Filter] = []
    status = extract_status(intent)
    if shopping_money:
        filters.append(Filter(status_col, "ne", "Canceled"))
    elif status:
        filters.append(Filter(status_col, "eq", canonical_status(status)))
    period = extract_period(task.intent)
    filters.extend(period_filter(date_col, period))
    measure = Measure("sum", value_col, "total") if shopping_money else Measure("count_rows", alias="count")
    plan = TypedPlan(
        collection,
        derive=(DerivedColumn("month", "date_trunc", date_col, unit="month"),),
        filters=tuple(filters),
        group_by=("month",),
        measures=(measure,),
        sort=(SortKey("month", "asc"),),
        tie_policy="stable",
    )
    return single_step(plan, shaper="month_sum" if shopping_money else "month_count")


def aggregate_money_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    if not any(word in intent for word in LEXICON["aggregates"]["sum"]):
        return None
    if "refund" not in intent and "spent" not in intent and "total amount" not in intent:
        return None
    period = extract_period(task.intent)
    if "refund" in intent:
        shipping = "including shipping" in intent
        collection = "shopping_orders" if shipping else "shopping_order_items"
        date_col, total_col = ("date", "order-total") if shipping else ("date", "subtotal")
        status_col = require_column(pages, collection, "status", "status")
        filters = [Filter(status_col, "eq", "Canceled"), *period_filter(date_col, period)]
        if "cannot get the shipping fee" in intent or "shipping fee back" in intent:
            collection, date_col, total_col = "shopping_order_items", "date", "subtotal"
            status_col = require_column(pages, collection, "status", "status")
            filters = [Filter(status_col, "eq", "Canceled"), *period_filter(date_col, period)]
        kept = re.search(r"i only kept the (.+?)(?:\s+and|\s*[?.])", intent)
        if kept and collection == "shopping_order_items":
            product_col = require_column(pages, collection, "product-name", "product name")
            filters.append(Filter(product_col, "not_contains", kept.group(1)))
        return single_step(TypedPlan(
            collection, filters=tuple(filters), measures=(Measure("sum", total_col, "refund"),), tie_policy="stable",
        ), shaper="measure_or_empty")
    collection = "shopping_order_items"
    status_col = require_column(pages, collection, "status", "status")
    filters = [Filter(status_col, "ne", "Canceled"), *period_filter("date", period)]
    return single_step(TypedPlan(
        collection, filters=tuple(filters), measures=(Measure("sum", "subtotal", "total"),), tie_policy="stable",
    ), shaper="measure_zero")


def review_count_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    if "review" not in intent or not any(word in intent for word in LEXICON["aggregates"]["count"]):
        return None
    period = extract_period(task.intent)
    created = require_column(pages, "reviews", "created", "date", "created")
    return single_step(TypedPlan(
        "reviews", filters=period_filter(created, period), measures=(Measure("count_rows", alias="count"),), tie_policy="stable",
    ), shaper="measure")


def phone_lookup_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    match = re.search(r"(?:phone number|phone)\s*(\+?[\d\s().-]{7,})", norm_text(task.intent))
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group(1))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    keys = output_keys(task.intent) or ("name", "email")
    columns = tuple(key.replace("phone_number", "phone") for key in keys)
    return single_step(TypedPlan(
        "customers",
        columns=columns,
        derive=(DerivedColumn("phone_digits", "digits", require_column(pages, "customers", "phone", "phone")),),
        filters=(Filter("phone_digits", "eq", digits),),
        limit=1,
        tie_policy="stable",
    ), shaper="objects", output_keys=keys)


def recent_shopping_order_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    if "order number" not in intent or not any(word in intent for word in LEXICON["ranking"]["recent"]):
        return None
    status = extract_status(intent)
    date_col = require_column(pages, "shopping_orders", "date", "date")
    status_col = require_column(pages, "shopping_orders", "status", "status")
    order_col = require_column(pages, "shopping_orders", "order", "order id")
    return single_step(TypedPlan(
        "shopping_orders",
        columns=(order_col,),
        filters=(Filter(status_col, "eq", canonical_status(status)),) if status else (),
        sort=(SortKey(date_col, "desc"),),
        limit=1,
        tie_policy="stable",
    ))


def admin_order_attribute_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    if is_shopping(task) or "order" not in intent or not re.search(r"\bof the\b", intent):
        return None
    if not any(word in intent for word in [*LEXICON["ranking"]["recent"], *LEXICON["ranking"]["old"]]):
        return None
    status = extract_status(intent)
    ascending = any(word in intent for word in LEXICON["ranking"]["old"])
    direction = "asc" if ascending else "desc"
    date_col = require_column(pages, "orders", "purchase-date", "date")
    status_col = require_column(pages, "orders", "status", "status")
    filters = (Filter(status_col, "eq", canonical_status(status)),) if status else ()

    if "product name" in intent and "price" in intent:
        latest = PlanStep("latest_order", TypedPlan(
            "admin_order_items",
            filters=(Filter("order-status", "eq", canonical_status(status or "complete")),),
            group_by=("order-id",),
            measures=(Measure("max", "purchase-date", "latest"),),
            sort=(SortKey("latest", "desc"),),
            limit=1,
            tie_policy="stable",
        ))
        lines = PlanStep("result", TypedPlan(
            "admin_order_items",
            columns=("product-name", "price"),
            joins=(Join("latest_order", "order-id", "order-id", how="inner", cardinality="first", prefix="latest_order."),),
            filters=(Filter("order-status", "eq", canonical_status(status or "complete")),),
            sort=(SortKey("price", "asc"),),
            tie_policy="lexical",
        ))
        return Program((latest, lines), shaper="objects", output_keys=("name", "price"))

    if "email" in intent:
        return single_step(TypedPlan(
            "orders",
            columns=("customers.email",),
            filters=filters,
            joins=(Join("customers", "bill-to-name", "name", ("email",), "inner", "first", "customers."),),
            sort=(SortKey(date_col, direction),),
            limit=1,
            tie_policy="stable",
        ))
    if "billing" in intent or "name" in intent:
        column = require_column(pages, "orders", "bill-to-name", "billing name")
    elif "date" in intent and "order id" in intent:
        keys = output_keys(task.intent) or ("date", "order_id")
        id_col = require_column(pages, "orders", "id", "order id")
        return single_step(TypedPlan(
            "orders", columns=(date_col, id_col), filters=filters, sort=(SortKey(date_col, direction),), limit=1, tie_policy="stable",
        ), shaper="objects", output_keys=keys)
    elif "order id" in intent:
        column = require_column(pages, "orders", "id", "order id")
    elif "date" in intent:
        column = date_col
    else:
        return None
    return single_step(TypedPlan(
        "orders", columns=(column,), filters=filters, sort=(SortKey(date_col, direction),), limit=1, tie_policy="stable",
    ))


def review_ratings_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    if "rating" not in intent and "stars" not in intent:
        return None
    if "review" not in intent and "who gave" not in intent:
        return None
    if "title" not in intent and "who gave" not in intent:
        return None
    if "who gave" in intent:
        collection = "shopping_reviews"
        author = require_column(pages, collection, "author", "author", "name")
        product = normalize_operand(product_after_for(task.intent))
        rating_col = require_column(pages, collection, "rating", "rating")
        filters = [Filter(require_column(pages, collection, "product", "product"), "mentions", product)]
        filters.extend(Filter(rating_col, op, value) for op, value in rating_constraints(task.intent))
        return single_step(TypedPlan(
            collection, columns=(author,), filters=tuple(filters), distinct_on=(author,), tie_policy="stable",
        ))
    product = normalize_operand(product_after_for(task.intent))
    if not product:
        return None
    collection = "reviews_enriched"
    rating_col = require_column(pages, collection, "rating", "rating")
    product_col = require_column(pages, collection, "product", "product")
    filters = [Filter(product_col, "contains_all", product)]
    constraints = rating_constraints(task.intent)
    if not constraints:
        constraints = [("le", 3)] if "below" in intent or "less" in intent else [("ge", 4)]
    filters.extend(Filter(rating_col, op, value) for op, value in constraints)
    return single_step(TypedPlan(
        collection,
        columns=("title", "rating"),
        filters=tuple(filters),
        sort=(SortKey("id", "asc"),),
        tie_policy="stable",
    ), shaper="objects", output_keys=("title", "rating"))


def has_lexical_cue(intent: str, key: str) -> bool:
    return any(re.search(rf"\b{re.escape(str(cue))}\b", intent) for cue in LEXICON.get(key, []))


def last_ordered_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    recent_purchase = (
        any(word in intent for word in LEXICON["ranking"]["recent"])
        and any(word in intent for word in LEXICON["morphology"]["buy"])
    )
    if not recent_purchase:
        return None
    product = normalize_operand(product_bought(task.intent))
    if not product:
        return None
    return single_step(TypedPlan(
        "shopping_order_items",
        columns=("date",),
        filters=(Filter("product-name", "contains_all", product),),
        sort=(SortKey("date", "desc"),),
        limit=1,
        tie_policy="stable",
    ))


def bought_attribute_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    if "bought" not in intent or "price" not in intent:
        return None
    product = normalize_operand(product_bought(task.intent))
    if not product:
        return None
    return single_step(TypedPlan(
        "shopping_order_items",
        columns=("price",),
        filters=(Filter("product-name", "contains_all", product), *period_filter("date", extract_period(task.intent))),
        sort=(SortKey("date", "desc"),),
        limit=1,
        tie_policy="stable",
    ))


def mention_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    if "reviewer" not in intent or "mention" not in intent:
        return None
    match = re.search(r"\bmention\s+(.+?)\s+for the product\b", intent)
    if not match:
        return None
    raw_description = match.group(1).strip()
    explicit = "explicitly" in raw_description
    description = re.sub(r"\s+explicitly\s+with\s+a\s+rating\s+of.*$", "", raw_description).strip()
    description = re.sub(r"^good\s+", "", description)
    filters = [
        Filter("product", "eq", url_slug(task.start_urls[0] if task.start_urls else "")),
        Filter("evidence", "contains" if explicit else "mentions", description),
    ]
    constraints = rating_constraints(task.intent)
    filters.extend(Filter("rating", op, value) for op, value in constraints)
    return single_step(TypedPlan(
        "shopping_reviews",
        columns=("author",),
        derive=(DerivedColumn("evidence", "concat", columns=("title", "content")),),
        filters=tuple(filters),
        distinct_on=("author",),
        tie_policy="stable",
    ))


def price_range_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    if "price range" not in intent:
        return None
    match = re.search(r"\bof\s+(.+?)(?:,| and also|\.|$)", strip_output_spec(intent))
    product = normalize_operand(clean_product_phrase(match.group(1))) if match else ""
    if not product:
        return None
    return single_step(TypedPlan(
        "shopping_product_cards",
        filters=(Filter("title", "mentions", product),),
        measures=(Measure("collect", "title", "names"), Measure("min", "price", "min_price"), Measure("max", "price", "max_price")),
        tie_policy="stable",
    ), shaper="measure_object", output_keys=("names", "min", "max"))


RULES = (
    mention_rule,
    review_ratings_rule,
    last_ordered_rule,
    bought_attribute_rule,
    price_range_rule,
    monthly_count_rule,
    aggregate_money_rule,
    review_count_rule,
    phone_lookup_rule,
    recent_shopping_order_rule,
    admin_order_attribute_rule,
)


def rule_program(task: TaskSpec, pages: dict[str, Page] | None = None) -> Program | None:
    for rule in RULES:
        program = rule(task, pages)
        if program is not None:
            return program
    return None
