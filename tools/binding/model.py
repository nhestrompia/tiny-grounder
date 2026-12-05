"""Typed plan model and task-schema objects for the offline binding experiment."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Literal

from grounder_tool.query import QueryResult

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dec": 12, "december": 12,
}
MONTH_NAMES = [
    "", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]


@dataclass(frozen=True)
class Filter:
    column: str
    op: str
    value: Any


@dataclass(frozen=True)
class Measure:
    op: str
    column: str | None = None
    alias: str = ""


@dataclass(frozen=True)
class SortKey:
    column: str
    direction: str = "asc"


@dataclass(frozen=True)
class DerivedColumn:
    name: str
    op: str
    column: str = ""
    columns: tuple[str, ...] = ()
    unit: str = "month"
    separator: str = " "

    def query_arg(self) -> dict[str, Any]:
        return {
            "as": self.name,
            "op": self.op,
            "column": self.column,
            "columns": list(self.columns),
            "unit": self.unit,
            "separator": self.separator,
        }


@dataclass(frozen=True)
class Join:
    collection: str
    left: str
    right: str
    columns: tuple[str, ...] = ()
    how: Literal["left", "inner"] = "left"
    cardinality: Literal["many", "first"] = "many"
    prefix: str = ""

    def query_arg(self) -> dict[str, Any]:
        return {
            "collection": self.collection,
            "left": self.left,
            "right": self.right,
            "columns": list(self.columns),
            "how": self.how,
            "cardinality": self.cardinality,
            "prefix": self.prefix or f"{self.collection}.",
        }


@dataclass(frozen=True)
class TopKPerGroup:
    column: str
    k: int


@dataclass(frozen=True)
class TypedPlan:
    collection: str
    columns: tuple[str, ...] = ()
    filters: tuple[Filter, ...] = ()
    group_by: tuple[str, ...] = ()
    measures: tuple[Measure, ...] = ()
    sort: tuple[SortKey, ...] = ()
    limit: int | None = None
    distinct_on: tuple[str, ...] = ()
    joins: tuple[Join, ...] = ()
    derive: tuple[DerivedColumn, ...] = ()
    tie_policy: Literal["stable", "lexical", "include", "error"] = "stable"
    top_k_per_group: TopKPerGroup | None = None

    def query_kwargs(self) -> dict[str, Any]:
        return {
            "columns": list(self.columns),
            "where": [asdict(f) for f in self.filters],
            "group_by": list(self.group_by),
            "measures": [
                {"op": m.op, "column": m.column, "as": m.alias} if m.alias else
                (m.op, m.column) if m.column is not None else (m.op,)
                for m in self.measures
            ],
            "sort": [(s.column, s.direction) for s in self.sort],
            "limit": self.limit,
            "distinct_on": list(self.distinct_on) or None,
            "joins": [j.query_arg() for j in self.joins],
            "derive": [d.query_arg() for d in self.derive],
            "tie_policy": self.tie_policy,
            "top_k_per_group": asdict(self.top_k_per_group) if self.top_k_per_group else None,
        }


@dataclass(frozen=True)
class PlanStep:
    name: str
    plan: TypedPlan


@dataclass(frozen=True)
class Program:
    """A compositional typed plan plus deterministic output shaping.

    Every data operation is in `steps`; there are no named escape-hatch pipelines. `shaper` only renames and
    arranges already-computed typed values into the evaluator's requested JSON shape.
    """

    steps: tuple[PlanStep, ...]
    shaper: str = "values"
    output_keys: tuple[str, ...] = ()

    @property
    def plan(self) -> TypedPlan:
        return self.steps[0].plan


@dataclass(frozen=True)
class TaskSpec:
    task_id: int
    wa: str
    site: str
    intent: str
    template_id: int
    template: str
    instantiation: dict[str, Any]
    start_urls: tuple[str, ...]
    expected_status: str
    expected_data: Any
    labels: tuple[str, ...]


@dataclass
class ExecutionOutcome:
    status: Literal["ok", "error", "unsupported"]
    data: Any = None
    cause: str = ""
    detail: str = ""
    result: QueryResult | None = None
    coverage_complete: bool = True


@dataclass(frozen=True)
class ComponentScores:
    collection: float
    columns: float
    filters: float
    measures: float
    sort: float

    @property
    def mean(self) -> float:
        return (self.collection + self.columns + self.filters + self.measures + self.sort) / 5


def url_slug(url: str) -> str:
    """Return the final extensionless path segment, a literal page-context identifier visible in the URL."""
    path = str(url or "").split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"\.html$", "", path)


def norm_text(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def tokens(value: Any) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", norm_text(value)))


def f1_overlap(expected: Iterable[str], actual: Iterable[str]) -> float:
    exp, act = set(expected), set(actual)
    if not exp and not act:
        return 1.0
    if not exp or not act:
        return 0.0
    overlap = len(exp & act)
    precision = overlap / len(act)
    recall = overlap / len(exp)
    return 0.0 if overlap == 0 else 2 * precision * recall / (precision + recall)


def compare_components(gold: TypedPlan, actual: TypedPlan) -> ComponentScores:
    gold_filters = {(f.column, f.op, norm_text(f.value)) for f in gold.filters}
    actual_filters = {(f.column, f.op, norm_text(f.value)) for f in actual.filters}
    gold_measures = {(m.op, m.column or "") for m in gold.measures}
    actual_measures = {(m.op, m.column or "") for m in actual.measures}
    gold_sort = {(s.column, s.direction) for s in gold.sort}
    actual_sort = {(s.column, s.direction) for s in actual.sort}
    return ComponentScores(
        collection=1.0 if gold.collection == actual.collection else 0.0,
        columns=f1_overlap(gold.columns, actual.columns),
        filters=f1_overlap(gold_filters, actual_filters),
        measures=f1_overlap(gold_measures, actual_measures),
        sort=f1_overlap(gold_sort, actual_sort),
    )


def single_step(plan: TypedPlan, shaper: str = "values", output_keys: Iterable[str] = ()) -> Program:
    return Program((PlanStep("result", plan),), shaper=shaper, output_keys=tuple(output_keys))


def _parse_exact_day(text: str) -> date | None:
    cleaned = re.sub(r"\b(?:on|in|during)\b", "", norm_text(text)).strip()
    for fmt in ("%B %d %Y", "%b %d %Y", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            pass
    match = re.search(r"\b([a-z]+)\s+(\d{1,2})(?:,)?\s+(20\d\d)\b", cleaned)
    if match and match.group(1) in MONTHS:
        return date(int(match.group(3)), MONTHS[match.group(1)], int(match.group(2)))
    return None


def _add_months(day: date, count: int) -> date:
    zero_based = day.year * 12 + day.month - 1 + count
    return date(zero_based // 12, zero_based % 12 + 1, 1)


def parse_period(text: str) -> tuple[str, str] | None:
    """Return a [start, end) ISO date interval for ordinary English calendar periods."""
    s = norm_text(text)
    if not s or "so far" in s or "beginning" in s:
        return None
    exact = _parse_exact_day(s)
    if exact is not None and not re.search(r"\b(?:through|to|each month|from)\b", s):
        return exact.isoformat(), (exact + timedelta(days=1)).isoformat()
    years = [int(y) for y in re.findall(r"\b(20\d\d)\b", s)]
    months = sorted({MONTHS[m] for m in MONTHS if re.search(rf"\b{re.escape(m)}\b", s)})
    quarter = re.search(r"\bquarter\s*([1-4])\b", s)
    if quarter and years:
        start_month = (int(quarter.group(1)) - 1) * 3 + 1
        start = date(years[0], start_month, 1)
        return start.isoformat(), _add_months(start, 3).isoformat()
    if months:
        year = years[-1] if years else None
        if year is None:
            return None
        start = date(year, months[0], 1)
        end_month = months[-1]
        end = _add_months(date(year, end_month, 1), 1)
        return start.isoformat(), end.isoformat()
    if years:
        return f"{years[0]}-01-01", f"{years[0] + 1}-01-01"
    return None


def period_filter(column: str, period: str) -> tuple[Filter, ...]:
    parsed = parse_period(period)
    return (Filter(column, "date_in_period", list(parsed)),) if parsed else ()


def canonical_status(status: str) -> str:
    text = norm_text(status)
    if "cancel" in text:
        return "Canceled"
    if "complete" in text:
        return "Complete"
    if "pending" in text:
        return "Pending"
    if "fraud" in text:
        return "Fraud"
    if "on hold" in text:
        return "On Hold"
    if "under delivery" in text or "processing" in text:
        return "Processing"
    if "closed" in text:
        return "Closed"
    return status


def status_filter(column: str, status: str) -> Filter:
    return Filter(column, "eq", canonical_status(status))


def clean_product_phrase(product: str) -> str:
    text = re.sub(r"'s products\b", "", norm_text(product))
    text = re.sub(r"\b(the style of|products|product|the|available|models?|designed for|from)\b", " ", text)
    return " ".join(text.split())
