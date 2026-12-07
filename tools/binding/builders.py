"""Reusable typed-plan constructors shared by oracle and baseline binders."""

from __future__ import annotations

import re
from typing import Iterable

from tools.binding.model import (
    DerivedColumn,
    Join,
    Measure,
    PlanStep,
    SortKey,
    TypedPlan,
    period_filter,
    status_filter,
)


def n_value(text: str, default: int = 1) -> int:
    match = re.search(r"top[- ]?(\d+)", text, re.I)
    return int(match.group(1)) if match else default


def customer_join(left: str, columns: Iterable[str] = ("email", "phone"), *, how: str = "left") -> Join:
    return Join(
        "customers", left=left, right="name", columns=tuple(columns),
        how=how, cardinality="first", prefix="customers.",  # type: ignore[arg-type]
    )


def monthly_plan(collection: str, date_column: str, value_column: str | None, status: str | None,
                 period: str, count_alias: str) -> TypedPlan:
    filters = list(period_filter(date_column, period))
    if status:
        filters.insert(0, status_filter("status", status))
    measures = (Measure("count_rows", alias=count_alias),) if value_column is None else (Measure("sum", value_column, count_alias),)
    return TypedPlan(
        collection,
        derive=(DerivedColumn("month", "date_trunc", date_column, unit="month"),),
        filters=tuple(filters),
        group_by=("month",),
        measures=measures,
        sort=(SortKey("month", "asc"),),
        tie_policy="stable",
    )
