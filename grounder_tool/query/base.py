"""Shared typed query model, constants, and small generic helpers."""

from __future__ import annotations


from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Iterable, Literal

from grounder.records import Cell, Row

OPS = {
    "eq", "ne", "contains", "not_contains", "starts_with", "ends_with", "contains_all", "mentions",
    "lt", "le", "gt", "ge", "in", "between", "date_in_period",
}


TEXT_OPS = {"contains", "not_contains", "starts_with", "ends_with", "contains_all", "mentions"}


MEASURE_OPS = {"count_rows", "count_distinct", "count_nonnull", "sum", "min", "max", "avg", "collect", "collect_distinct"}


TIE_POLICIES = {"stable", "lexical", "include", "error"}


class QueryError(ValueError):
    """A typed query cannot be executed safely. `code` is stable for programmatic recovery."""

    def __init__(self, code: str, detail: str, available_columns: Iterable[str] | None = None) -> None:
        self.code = code
        self.detail = detail
        self.available_columns = list(available_columns or [])
        suffix = f" Available columns: {', '.join(self.available_columns)}." if self.available_columns else ""
        super().__init__(f"{code}: {detail}{suffix}")


@dataclass
class QueryResult:
    """Rows or groups plus the evidence needed to audit how they were produced.

    `row_keys` is aligned with `rows`: one key per projected row, or one list of contributing keys per
    aggregate/group row. `ties["policy"]` is always "stable page order"; equal sort keys never reorder rows.
    """

    collection: str
    headers: list[str]
    rows: list[list[Any]]
    row_keys: list[Any]
    scope: dict[str, Any]
    filters: list[dict[str, Any]]
    measures: list[dict[str, Any]]
    sort: list[dict[str, str]]
    ties: dict[str, Any]
    coverage: dict[str, Any]
    partial: bool = False
    continuation_hint: str | None = None
    warnings: list[str] = field(default_factory=list)
    null_counts: dict[str, int] = field(default_factory=dict)
    measure_meta: list[dict[str, Any]] = field(default_factory=list)
    column_types: dict[str, str] = field(default_factory=dict)
    grouped: bool = False
    pre_limit_count: int = 0


@dataclass(frozen=True)
class TValue:
    kind: Literal["null", "string", "number", "rating", "date", "datetime", "time", "bool"]
    value: Any = None
    unit: str = ""
    scale: Decimal | None = None
    style: str = ""
    text: str = ""
    currency: str = ""


@dataclass
class ColumnInfo:
    id: str
    label: str
    identifier: bool = False
    kind: str = "null"
    units: set[str] = field(default_factory=set)
    scale: Decimal | None = None
    scale_conflict: bool = False
    nulls: int = 0


@dataclass
class RowCtx:
    index: int
    row: Row
    cells: dict[str, Cell]
    parsed: dict[str, TValue] = field(default_factory=dict)


@dataclass
class MeasureValue:
    output: Any
    key: Any
    meta: dict[str, Any]


def as_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def decimal_output(value: Decimal) -> int | float:
    if value == value.to_integral_value():
        return int(value)
    return float(value)


def clean_text(text: Any) -> str:
    return " ".join(str(text or "").split())


def compare_values(left: Any, right: Any) -> int:
    return (left > right) - (left < right)


def dedupe_names(names: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(names))


def numeric_output(value: Decimal) -> int | float:
    return decimal_output(value)


def primitive_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return decimal_output(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return value
