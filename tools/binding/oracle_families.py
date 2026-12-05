"""Family-shaped oracle rules for offline binding evaluation only.

These rules encode specific WebArena dev-task families and fixed join plans. They are diagnostic evaluation
tooling, not product logic, and they are deliberately excluded from the generic rule binder in `rule.py`.
"""

from __future__ import annotations

import re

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
    clean_product_phrase,
    norm_text,
    parse_period,
    period_filter,
    single_step,
    status_filter,
)
from tools.binding.rule import (
    extract_period,
    extract_top_n,
    has_lexical_cue,
    output_keys,
    require_column,
    strip_output_spec,
)

def bestseller_period_key(period: str) -> str:
    parsed = parse_period(period)
    if not parsed:
        return ""
    start, end = parsed
    return f"{start.replace('-', '')}_to_{end.replace('-', '')}"


def cancellation_leaders() -> PlanStep:
    return PlanStep("top_customers", TypedPlan(
        "orders",
        filters=(status_filter("status", "canceled"),),
        group_by=("bill-to-name",),
        measures=(Measure("count_rows", alias="cancellations"),),
        sort=(SortKey("cancellations", "desc"),),
        limit=1,
        tie_policy="stable",
    ))


def cancellation_detail_steps(attribute: str) -> tuple[PlanStep, ...]:
    leaders = cancellation_leaders()
    if attribute in {"count", "contact", "email", "name", "phone"}:
        return (leaders,)
    customer_orders = PlanStep("latest_canceled_order", TypedPlan(
        "orders",
        joins=(Join(
            "top_customers", left="bill-to-name", right="bill-to-name", how="inner",
            cardinality="first", prefix="top_customers.",
        ),),
        filters=(status_filter("status", "canceled"),),
        group_by=("id",),
        measures=(Measure("max", "purchase-date", "latest"),),
        sort=(SortKey("latest", "desc"),),
        limit=1,
        tie_policy="stable",
    ))
    items = PlanStep("latest_order_items", TypedPlan(
        "admin_order_items",
        joins=(Join(
            "latest_canceled_order", left="order-id", right="id", how="inner",
            cardinality="first", prefix="latest_canceled_order.",
        ),),
        columns=("sku", "row-total"),
        tie_policy="stable",
    ))
    return leaders, customer_orders, items


def unhappy_customer_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    negative_superlative = "most" in intent and has_lexical_cue(intent, "sentiment_negative")
    if not negative_superlative:
        return None
    match = re.search(r"\bwith\s+(.+?)(?:\s+return\b|[.?]?$)", strip_output_spec(intent))
    product = clean_product_phrase(match.group(1)) if match else ""
    if not product:
        return None
    review = PlanStep("unhappy_review", TypedPlan(
        "reviews_enriched",
        columns=("nickname",),
        filters=(Filter("product", "contains_all", product), Filter("rating", "ne", None)),
        sort=(SortKey("rating", "asc"),),
        limit=1,
        tie_policy="stable",
    ))
    if "email" not in intent:
        return Program((review,))
    contact = PlanStep("customer_contact", TypedPlan(
        "customers",
        columns=("email",),
        joins=(Join("unhappy_review", "name", "nickname", how="inner", cardinality="first", prefix="unhappy_review."),),
        limit=1,
        tie_policy="stable",
    ))
    return Program((review, contact))


def cancellation_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    cancellation_noun_superlative = re.search(r"\bmost\s+(?:\w+\s+){0,2}cancellations?\b", intent)
    cancellation_population = bool(cancellation_noun_superlative) and has_lexical_cue(intent, "people")
    if not cancellation_population:
        return None
    leaders = cancellation_leaders()
    if "total number" in intent or "number of cancellations" in intent:
        return Program((leaders,), shaper="last_column")
    if "sku" in intent or "total spend" in intent:
        customer_orders = PlanStep("latest_canceled_order", TypedPlan(
            "orders",
            joins=(Join("top_customers", "bill-to-name", "bill-to-name", how="inner", cardinality="first", prefix="top_customers."),),
            filters=(Filter("status", "eq", "Canceled"),),
            group_by=("id",),
            measures=(Measure("max", "purchase-date", "latest"),),
            sort=(SortKey("latest", "desc"),),
            limit=1,
            tie_policy="stable",
        ))
        if "sku" in intent:
            final = PlanStep("result", TypedPlan(
                "admin_order_items",
                columns=("sku",),
                joins=(Join("latest_canceled_order", "order-id", "id", how="inner", cardinality="first", prefix="latest_canceled_order."),),
                tie_policy="stable",
            ))
            return Program((leaders, customer_orders, final))
        final = PlanStep("result", TypedPlan(
            "admin_order_items",
            joins=(Join("latest_canceled_order", "order-id", "id", how="inner", cardinality="first", prefix="latest_canceled_order."),),
            measures=(Measure("sum", "row-total", "spend"),),
            tie_policy="stable",
        ))
        return Program((leaders, customer_orders, final), shaper="measure")
    wanted_email, wanted_phone = "email" in intent, "phone" in intent
    wanted_name = "name" in intent or wanted_email or wanted_phone
    columns = []
    keys = output_keys(task.intent)
    if wanted_name and (len(keys) > 1 or not (wanted_email or wanted_phone)):
        columns.append("name")
    if wanted_email:
        columns.append("email")
    if wanted_phone:
        columns.append("phone")
    contact = PlanStep("contact", TypedPlan(
        "customers",
        columns=tuple(columns or ["name"]),
        joins=(Join("top_customers", "name", "bill-to-name", how="inner", cardinality="first", prefix="top_customers."),),
        limit=1,
        tie_policy="stable",
    ))
    if len(columns) == 1 and not keys:
        return Program((leaders, contact))
    return Program((leaders, contact), shaper="objects", output_keys=keys or tuple(columns))


def bestseller_rule(task: TaskSpec, pages: dict[str, Page] | None) -> Program | None:
    intent = norm_text(task.intent)
    if "best-selling" not in intent and "best selling" not in intent:
        return None
    if "brand" in intent:
        group_column = "brand"
        derive = (DerivedColumn("brand", "first_token", "product"),)
    elif "product type" in intent or re.search(r"\btype\b", intent):
        group_column = "product_type"
        derive = (DerivedColumn("product_type", "noun_suffix", "product"),)
    else:
        group_column = "product"
        derive = ()
    period = extract_period(task.intent)
    quantity = require_column(pages, "bestsellers", "ordered-quantity", "quantity")
    product = require_column(pages, "bestsellers", "product", "product")
    key = bestseller_period_key(period)
    return single_step(TypedPlan(
        "bestsellers",
        derive=derive,
        filters=(Filter("period", "eq", key),) if key else (),
        group_by=(group_column if group_column != "product" else product,),
        measures=(Measure("sum", quantity, "quantity"),),
        sort=(SortKey("quantity", "desc"),),
        limit=extract_top_n(task.intent),
        tie_policy="stable",
    ), shaper="first_column")


ORACLE_FAMILY_RULES = (
    unhappy_customer_rule,
    cancellation_rule,
    bestseller_rule,
)


def oracle_family_program(task: TaskSpec, pages: dict[str, Page] | None = None) -> Program | None:
    """Run only the seen-family oracle rules; used for offline diagnostics, never as the generic binder."""
    for rule in ORACLE_FAMILY_RULES:
        program = rule(task, pages)
        if program is not None:
            return program
    return None
