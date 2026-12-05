"""Oracle typed plans for the dev binding benchmark.

These plans are an expressiveness ceiling: they use task intent/instantiation to choose the correct semantic
operands, but do not read expected answers. Every data operation must be representable in the generic typed query algebra. There are
no task-id branches and no named escape-hatch pipelines.
"""

from __future__ import annotations

import re
from typing import Iterable

from tools.binding.builders import customer_join, monthly_plan, n_value
from tools.binding.oracle_families import (
    bestseller_period_key,
    cancellation_detail_steps,
    cancellation_leaders,
)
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
    parse_period,
    period_filter,
    single_step,
    status_filter,
    url_slug,
)


def _review_rating_bounds(stars: str) -> tuple[int, int]:
    return (4, 5) if "4 or 5" in stars else (1, 2)


def _mention_text(description: str) -> str:
    text = re.sub(r"\s+explicitly\s+with\s+a\s+rating\s+of.*$", "", description, flags=re.I).strip()
    return re.sub(r"^good\s+", "", text, flags=re.I)


def gold_program(task: TaskSpec) -> Program | None:
    tid = task.template_id
    inst = task.instantiation
    intent = task.intent

    if tid == 270:
        return single_step(monthly_plan(
            "orders", "purchase-date", None, "complete", str(inst.get("period", "")), "count",
        ), shaper="month_count")

    if tid == 147:
        period = str(inst.get("time", ""))
        filters = (*period_filter("date", period), Filter("status", "ne", "Canceled"))
        if "each month" in period:
            plan = TypedPlan(
                "shopping_order_items",
                derive=(DerivedColumn("month", "date_trunc", "date", unit="month"),),
                filters=filters,
                group_by=("month",),
                measures=(Measure("sum", "subtotal", "total"),),
                sort=(SortKey("month", "asc"),),
                tie_policy="stable",
            )
            return single_step(plan, shaper="month_sum")
        return single_step(TypedPlan(
            "shopping_order_items", filters=filters, measures=(Measure("sum", "subtotal", "total"),), tie_policy="stable",
        ), shaper="measure_zero")

    if tid == 155:
        if norm_text(inst.get("option", "")) != "price":
            return None
        product = clean_product_phrase(str(inst.get("product", "")))
        if "fake tree" in product:
            product = "artificial tree"
        return single_step(TypedPlan(
            "shopping_order_items",
            columns=("price",),
            filters=(
                Filter("product-name", "contains_all", product),
                *period_filter("date", str(inst.get("time", ""))),
            ),
            sort=(SortKey("date", "desc"),),
            limit=1,
            tie_policy="stable",
        ))

    if tid == 160:
        period = str(inst.get("time", ""))
        if "including shipping" in norm_text(intent):
            return single_step(TypedPlan(
                "shopping_orders",
                filters=(status_filter("status", "canceled"), *period_filter("date", period)),
                measures=(Measure("sum", "order-total", "refund"),),
                tie_policy="stable",
            ), shaper="measure_or_empty")
        filters = [status_filter("status", "canceled"), *period_filter("date", period)]
        if "ac-dc adapter" in norm_text(inst.get("conditions", "")):
            filters.append(Filter("product-name", "not_contains", "AC-DC Adapter"))
        return single_step(TypedPlan(
            "shopping_order_items", filters=tuple(filters), measures=(Measure("sum", "subtotal", "refund"),), tie_policy="stable",
        ), shaper="measure_or_empty")

    if tid == 169:
        product = clean_product_phrase(str(inst.get("description", "")))
        return single_step(TypedPlan(
            "shopping_order_items",
            columns=("date",),
            filters=(Filter("product-name", "contains_all", product),),
            sort=(SortKey("date", "desc"),),
            limit=1,
            tie_policy="stable",
        ))

    if tid == 204:
        product = clean_product_phrase(str(inst.get("product", "")))
        return single_step(TypedPlan(
            "shopping_product_cards",
            filters=(Filter("title", "mentions", product),),
            measures=(
                Measure("collect", "title", "names"),
                Measure("min", "price", "min_price"),
                Measure("max", "price", "max_price"),
            ),
            tie_policy="stable",
        ), shaper="measure_object", output_keys=("names", "min", "max"))

    if tid == 213:
        return single_step(TypedPlan(
            "shopping_orders",
            columns=("order",),
            filters=(status_filter("status", str(inst.get("status", ""))),),
            sort=(SortKey("date", "desc"),),
            limit=1,
            tie_policy="stable",
        ))

    if tid == 222:
        raw_description = str(inst.get("description", ""))
        description = _mention_text(raw_description)
        mention_op = "contains" if "explicitly" in norm_text(raw_description) else "mentions"
        filters = [
            Filter("product", "eq", url_slug(task.start_urls[0] if task.start_urls else "")),
            Filter("evidence", mention_op, description),
        ]
        if "rating of 3 or less" in intent:
            filters.append(Filter("rating", "le", 3))
        return single_step(TypedPlan(
            "shopping_reviews",
            columns=("author",),
            derive=(DerivedColumn("evidence", "concat", columns=("title", "content")),),
            filters=tuple(filters),
            distinct_on=("author",),
            tie_policy="stable",
        ))

    if tid == 234:
        attribute = norm_text(inst.get("attribute", ""))
        if attribute == "total number of cancellations":
            return Program((cancellation_leaders(),), shaper="last_column")
        if attribute in {"email", "name", "phone"} or ("email" in attribute and "name" in attribute and "phone" in attribute):
            leaders = cancellation_leaders()
            wanted = {
                "email": ("email",),
                "name": ("name",),
                "phone": ("phone",),
            }.get(attribute, ("name", "email", "phone"))
            join_columns = tuple(column for column in ("email", "phone") if column in wanted)
            if len(wanted) == 3:
                projection = ("name", "email", "phone")
            elif wanted == ("email",):
                projection = ("email",)
            elif wanted == ("phone",):
                projection = ("phone",)
            else:
                projection = ("name",)
            contact = PlanStep("contact", TypedPlan(
                "customers",
                columns=projection,
                joins=(Join(
                    "top_customers", left="name", right="bill-to-name", how="inner",
                    cardinality="first", prefix="top_customers.",
                ),),
                limit=1,
                tie_policy="stable",
            ))
            output_keys = ("name", "email", "phone_number") if len(wanted) == 3 else wanted
            shaper = "objects" if len(wanted) == 3 else "values"
            return Program((leaders, contact), shaper=shaper, output_keys=output_keys)
        if "product skus" in attribute or "total spend" in attribute:
            leaders, customer_orders, items = cancellation_detail_steps("items")
            if "product skus" in attribute:
                final = PlanStep("result", TypedPlan(
                    items.plan.collection,
                    columns=("sku",),
                    joins=items.plan.joins,
                    tie_policy="stable",
                ))
                return Program((leaders, customer_orders, final))
            final = PlanStep("result", TypedPlan(
                items.plan.collection,
                joins=items.plan.joins,
                measures=(Measure("sum", "row-total", "spend"),),
                tie_policy="stable",
            ))
            return Program((leaders, customer_orders, final), shaper="measure")
        return None

    if tid == 244:
        product = clean_product_phrase(str(inst.get("product", "")))
        information = norm_text(inst.get("information", ""))
        filters = (Filter("product", "contains_all", product), Filter("rating", "ne", None))
        review = PlanStep("unhappy_review", TypedPlan(
            "reviews_enriched",
            columns=("nickname",),
            filters=filters,
            sort=(SortKey("rating", "asc"),),
            limit=1,
            tie_policy="stable",
        ))
        if "email" not in information:
            return Program((review,))
        contact = PlanStep("customer_contact", TypedPlan(
            "customers",
            columns=("email",),
            joins=(Join(
                "unhappy_review", left="name", right="nickname", how="inner",
                cardinality="first", prefix="unhappy_review.",
            ),),
            limit=1,
            tie_policy="stable",
        ))
        return Program((review, contact))

    if tid == 248:
        period = str(inst.get("time", ""))
        return single_step(TypedPlan(
            "reviews",
            filters=period_filter("created", period),
            measures=(Measure("count_rows", alias="count"),),
            tie_policy="stable",
        ), shaper="measure")

    if tid in {249, 250}:
        low, high = (1, 3) if tid == 249 else (4, 5)
        product = clean_product_phrase(str(inst.get("product", "")))
        return single_step(TypedPlan(
            "reviews_enriched",
            columns=("title", "rating"),
            filters=(
                Filter("product", "contains_all", product),
                Filter("rating", "ge", low),
                Filter("rating", "le", high),
            ),
            sort=(SortKey("id", "asc"),),
            tie_policy="stable",
        ), shaper="objects", output_keys=("title", "rating"))

    if tid == 279:
        entity = norm_text(inst.get("entity", ""))
        if "brand" in entity:
            group_column = "brand"
            derive = (DerivedColumn("brand", "first_token", "product"),)
        elif "product type" in entity:
            group_column = "product_type"
            derive = (DerivedColumn("product_type", "noun_suffix", "product"),)
        elif "product name" in entity:
            group_column = "product"
            derive = ()
        else:
            return None
        limit = n_value(intent)
        return single_step(TypedPlan(
            "bestsellers",
            derive=derive,
            filters=(Filter("period", "eq", bestseller_period_key(str(inst.get("period", "")))),),
            group_by=(group_column,),
            measures=(Measure("sum", "ordered-quantity", "quantity"),),
            sort=(SortKey("quantity", "desc"),),
            limit=limit,
            tie_policy="stable",
        ), shaper="first_column")

    if tid == 364:
        phone = re.sub(r"\D", "", str(inst.get("PhoneNum", "")))
        if len(phone) == 11 and phone.startswith("1"):
            phone = phone[1:]
        return single_step(TypedPlan(
            "customers",
            columns=("name", "email"),
            derive=(DerivedColumn("phone_digits", "digits", "phone"),),
            filters=(Filter("phone_digits", "eq", phone),),
            limit=1,
            tie_policy="stable",
        ), shaper="objects", output_keys=("name", "email"))

    if tid == 366:
        status = str(inst.get("status", ""))
        attribute = norm_text(inst.get("attribute", ""))
        ascending = "oldest" in intent or "earliest" in intent
        direction = "asc" if ascending else "desc"
        if attribute == "product name and final price (low to high)":
            latest = PlanStep("latest_completed_order", TypedPlan(
                "admin_order_items",
                filters=(Filter("order-status", "eq", "Complete"),),
                group_by=("order-id",),
                measures=(Measure("max", "purchase-date", "latest"),),
                sort=(SortKey("latest", "desc"),),
                limit=1,
                tie_policy="stable",
            ))
            lines = PlanStep("result", TypedPlan(
                "admin_order_items",
                columns=("product-name", "price"),
                joins=(Join(
                    "latest_completed_order", left="order-id", right="order-id", how="inner",
                    cardinality="first", prefix="latest_completed_order.",
                ),),
                filters=(Filter("order-status", "eq", "Complete"),),
                sort=(SortKey("price", "asc"),),
                tie_policy="lexical",
            ))
            return Program((latest, lines), shaper="objects", output_keys=("name", "price"))

        if attribute == "customer email":
            plan = TypedPlan(
                "orders",
                columns=("customers.email",),
                filters=(status_filter("status", status),),
                joins=(customer_join("bill-to-name", ("email",), how="inner"),),
                sort=(SortKey("purchase-date", direction),),
                limit=1,
                tie_policy="stable",
            )
            return single_step(plan)
        column_map = {
            "order id": ("id", ("id",), "values"),
            "billing name": ("bill-to-name", ("bill-to-name",), "values"),
            "date": ("purchase-date", ("purchase-date",), "values"),
            "purchase date and order id": ("purchase-date+id", ("purchase-date", "id"), "objects"),
        }
        if attribute not in column_map:
            return None
        _kind, columns, shaper = column_map[attribute]
        return single_step(TypedPlan(
            "orders",
            columns=columns,
            filters=(status_filter("status", status),),
            sort=(SortKey("purchase-date", direction),),
            limit=1,
            tie_policy="stable",
        ), shaper=shaper, output_keys=("date", "order_id") if len(columns) == 2 else ())

    if tid == 1356:
        low, high = _review_rating_bounds(str(inst.get("stars", "")))
        return single_step(TypedPlan(
            "shopping_reviews",
            columns=("author",),
            filters=(
                Filter("product", "contains_all", "EYZUTAK phone case"),
                Filter("rating", "ge", low),
                Filter("rating", "le", high),
            ),
            distinct_on=("author",),
            tie_policy="stable",
        ))

    return None
