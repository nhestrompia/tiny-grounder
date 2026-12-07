"""Goal/evidence binding protocol and the dev-gate oracle implementation.

A binder is deliberately evidence-only: it may classify rows, expose exact/normalized fields already present in
those rows, state coverage requirements, or abstain. It must never emit the host task's final answer.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

BINDER_ROW_BATCH = 256
MAX_SURFACE_MATCHES = 32
MAX_SURFACE_EXCLUSIONS = 8


@dataclass
class GoalContext:
    """Session-level intent supplied once by the host agent or benchmark harness."""

    goal: str = ""
    output_schema: dict[str, Any] | None = None
    current_date: str = ""

    def update(self, *, goal: str | None = None, output_schema: dict[str, Any] | None = None,
               current_date: str | None = None, clear: bool = False) -> None:
        if clear:
            self.goal, self.output_schema, self.current_date = "", None, ""
        if goal is not None:
            self.goal = str(goal)
        if output_schema is not None:
            if not isinstance(output_schema, dict):
                raise ValueError("output_schema must be an object")
            self.output_schema = dict(output_schema)
        if current_date is not None:
            self.current_date = str(current_date)

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "output_schema": self.output_schema,
            "current_date": self.current_date,
            "present": bool(self.goal or self.output_schema or self.current_date),
        }


@dataclass(frozen=True)
class BindingRequest:
    """Bounded evidence batch presented to a binder."""

    goal: str
    subgoal: str
    output_schema: dict[str, Any] | None
    current_date: str
    collection: dict[str, Any]
    rows: list[dict[str, Any]]
    coverage: dict[str, Any]


@dataclass(frozen=True)
class RowVerdict:
    row_key: str
    include: bool
    confidence: float
    reason_code: str
    reason: str = ""
    aspect: str = ""
    polarity: str = ""
    evidence_span: str = ""
    fields: dict[str, Any] = field(default_factory=dict)
    abstain: bool = False

    def to_dict(self, *, compact: bool = False) -> dict[str, Any]:
        data = {key: value for key, value in asdict(self).items() if value not in ("", {}, None)}
        if not self.abstain:
            data.pop("abstain", None)
        if compact:
            data.pop("fields", None)
        return data


@dataclass(frozen=True)
class BindingResult:
    abstain: bool
    rows: list[RowVerdict] = field(default_factory=list)
    required_columns: list[str] = field(default_factory=list)
    population: dict[str, Any] = field(default_factory=dict)
    output_shape: dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.0
    reason_code: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Binder(Protocol):
    """Evidence-binding plug-in interface implemented by oracle or learned binders."""

    def bind(self, request: BindingRequest) -> BindingResult:
        """Classify one bounded row batch for the supplied goal/subgoal and output schema."""


def _regex(value: str) -> re.Pattern[str]:
    return re.compile(value, re.IGNORECASE)


def _collection_matches(spec: dict[str, Any], collection: dict[str, Any]) -> bool:
    label = str(collection.get("label") or "")
    kind = str(collection.get("kind") or "")
    if spec.get("kind") and spec["kind"] != kind:
        return False
    if spec.get("label_regex") and not _regex(str(spec["label_regex"])).search(label):
        return False
    if spec.get("label_contains") and str(spec["label_contains"]).casefold() not in label.casefold():
        return False
    return True


def _verdict(row_key: str, spec: dict[str, Any]) -> RowVerdict:
    return RowVerdict(
        row_key=row_key,
        include=bool(spec.get("include", False)),
        confidence=float(spec.get("confidence", 1.0)),
        reason_code=str(spec.get("reason_code", "oracle")),
        reason=str(spec.get("reason", "")),
        aspect=str(spec.get("aspect", "")),
        polarity=str(spec.get("polarity", "")),
        evidence_span=str(spec.get("evidence_span", "")),
        fields=dict(spec.get("fields") or {}),
    )


class OracleBinder:
    """Perfect binder replaying offline, dev-only labels for one matching task/collection."""

    def __init__(self, labels_path: str | Path, *, task_id: str = "") -> None:
        self.path = Path(labels_path)
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"oracle binder labels are unreadable: {exc}") from exc
        if not isinstance(payload.get("tasks"), dict):
            raise ValueError("oracle binder labels must be an object with a tasks object")
        self.payload = payload
        self.task_id = task_id

    def _task_for(self, request: BindingRequest) -> tuple[str, dict[str, Any]] | tuple[None, None]:
        tasks = self.payload["tasks"]
        if self.task_id and self.task_id in tasks:
            return self.task_id, tasks[self.task_id]
        text = f"{request.goal}\n{request.subgoal}"
        for task_id, spec in tasks.items():
            pattern = str(spec.get("goal_regex") or "")
            if pattern and _regex(pattern).search(text):
                return str(task_id), spec
        return None, None

    @staticmethod
    def _collection_spec(task: dict[str, Any], collection: dict[str, Any]) -> dict[str, Any] | None:
        specs = task.get("collections") or []
        return next((spec for spec in specs if _collection_matches(spec.get("match") or {}, collection)), None)

    @staticmethod
    def _row_verdicts(spec: dict[str, Any], rows: list[dict[str, Any]]) -> list[RowVerdict]:
        labelled = spec.get("rows") or {}
        default = spec.get("default_exclude") or {}
        verdicts = []
        for row in rows:
            key = str(row.get("key") or "")
            row_spec = labelled.get(key)
            if row_spec is None and default:
                row_spec = {**default, "include": False}
            if row_spec is not None:
                verdicts.append(_verdict(key, row_spec))
        return verdicts

    def bind(self, request: BindingRequest) -> BindingResult:
        task_id, task = self._task_for(request)
        if task is None:
            return BindingResult(True, reason_code="no_matching_task", reason="no oracle labels match this task")
        requires_goal = bool(task.get("requires_goal", True))
        if requires_goal and not (request.goal.strip() or request.subgoal.strip()):
            return BindingResult(True, reason_code="missing_goal_context", reason="oracle requires session or per-call goal context")
        if task.get("abstain"):
            return BindingResult(True, reason_code=str(task.get("reason_code", "oracle_abstain")),
                                reason=str(task.get("reason", "oracle labels specify abstention")))
        spec = self._collection_spec(task, request.collection)
        if spec is None:
            return BindingResult(True, reason_code="other_collection", reason=f"{task_id} labels do not apply to this collection")
        rows = self._row_verdicts(spec, request.rows)
        population = _population_with_sufficiency(
            dict(spec.get("population") or task.get("population") or {}),
            rows,
            complete=bool(request.coverage.get("complete", True)),
        )
        confidence = float(spec.get("confidence", task.get("confidence", 1.0)))
        return BindingResult(
            False,
            rows=rows,
            required_columns=list(spec.get("required_columns") or task.get("required_columns") or []),
            population=population,
            output_shape=dict(spec.get("output_shape") or task.get("output_shape") or {}),
            confidence=confidence,
            reason_code="oracle_labels",
            reason=f"oracle labels for {task_id}",
        )


def _population_with_sufficiency(population: dict[str, Any], rows: list[RowVerdict], *, complete: bool) -> dict[str, Any]:
    """Compute coverage sufficiency for an oracle-labelled population.

    Complete extraction is always sufficient. For an oracle that also knows the expected number of
    positive rows, observing that many distinct included units is sufficient even when extraction is
    partial; without either fact the binder cannot promise population coverage.
    """
    out = dict(population)
    out.setdefault("required", True)
    expected = out.get("expected_cardinality")
    included_units = set()
    for row in rows:
        if not row.include:
            continue
        dedupe = row.fields.get("dedupe_key") if isinstance(row.fields, dict) else None
        unit = (dedupe.get("normalized") or dedupe.get("exact")) if isinstance(dedupe, dict) else None
        included_units.add(str(unit) if unit not in (None, "") else row.row_key)
    expected_observed = isinstance(expected, (int, float)) and len(included_units) >= int(expected)
    out["complete"] = bool(complete)
    out["sufficient"] = bool(complete) or not bool(out.get("required")) or bool(expected_observed)
    if expected_observed and not complete:
        out["sufficiency_basis"] = "expected_cardinality_observed"
    return out


def merge_binding_results(results: list[BindingResult]) -> BindingResult:
    """Merge per-batch binder results without changing the binder's bounded-row request contract."""
    if not results:
        return BindingResult(True, reason_code="empty_binding", reason="no rows were presented to the binder")
    if len(results) == 1:
        return results[0]
    positive = [result for result in results if not result.abstain]
    rows: list[RowVerdict] = []
    required_columns: list[str] = []
    confidences: list[float] = []
    for result in results:
        rows.extend(result.rows)
        for column in result.required_columns:
            if column not in required_columns:
                required_columns.append(column)
        if not result.abstain:
            confidences.append(float(result.confidence))
    base = positive[0] if positive else results[0]
    complete = all(bool(result.population.get("complete", True)) for result in results)
    population = _population_with_sufficiency(base.population, rows, complete=complete)
    abstentions = len(results) - len(positive)
    if abstentions:
        population["batch_abstentions"] = abstentions
        population["sufficient"] = False
    row_abstentions = sum(1 for row in rows if row.abstain)
    if row_abstentions:
        population["row_abstentions"] = row_abstentions
        population["sufficient"] = False
    return BindingResult(
        not positive,
        rows=rows,
        required_columns=required_columns,
        population=population,
        output_shape=dict(base.output_shape),
        confidence=min(confidences) if confidences else base.confidence,
        reason_code=base.reason_code,
        reason=base.reason,
    )


def binder_from_spec(spec: str, *, task_id: str = "") -> Binder | None:
    """Construct a binder from `none`, `oracle:<labels.json>`, or `model:<model-dir>`."""
    value = str(spec or "none")
    if value in {"", "none"}:
        return None
    if value.startswith("oracle:") and len(value) > len("oracle:"):
        return OracleBinder(value.removeprefix("oracle:"), task_id=task_id)
    if value.startswith("model:") and len(value) > len("model:"):
        from grounder_tool.server.model_binder import ModelBinder
        return ModelBinder(value.removeprefix("model:"))
    raise ValueError("binder must be none, oracle:<labels.json>, or model:<model-dir>")


def compact_binding(result: BindingResult) -> dict[str, Any]:
    """Model-facing compact binding summary; raw query rows remain unchanged elsewhere in the response."""
    data = result.to_dict()
    rows = [RowVerdict(**row) for row in data.pop("rows", [])]
    included = [row for row in rows if row.include]
    abstained = [row for row in rows if row.abstain]
    excluded = [row for row in rows if not row.include and not row.abstain]
    out = {
        "abstain": result.abstain,
        "confidence": result.confidence,
        "reason_code": result.reason_code,
        "reason": result.reason,
        "required_columns": result.required_columns,
        "population": result.population,
        "output_shape": result.output_shape,
        "matches": [row.to_dict() for row in included[:MAX_SURFACE_MATCHES]],
        "match_count": len(included),
        "excluded_count": len(excluded),
        "abstained_count": len(abstained),
    }
    if len(included) > MAX_SURFACE_MATCHES:
        out["matches_truncated"] = len(included) - MAX_SURFACE_MATCHES
    if excluded:
        out["excluded_sample"] = [row.to_dict(compact=True) for row in excluded[:MAX_SURFACE_EXCLUSIONS]]
    if abstained:
        out["abstained_sample"] = [row.to_dict(compact=True) for row in abstained[:MAX_SURFACE_EXCLUSIONS]]
    return {key: value for key, value in out.items() if value not in ("", [], {}, None)}
