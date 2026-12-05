"""Binding-surface literalness and paired template-clustered statistics."""

from __future__ import annotations

import random
import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Any, Iterable

from grounder.records import Collection, Page
from tools.binding.model import Program, TaskSpec, TypedPlan, norm_text


@dataclass(frozen=True)
class SurfaceComponent:
    step: str
    collection: str
    column: str
    label: str
    roles: tuple[str, ...]
    literal: bool
    matched_surface: str


def surface_text(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", norm_text(text)))


def phrase_visible(phrase: str, text: str) -> bool:
    needle = surface_text(phrase)
    if not needle:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", text) is not None


def collection_map(pages: dict[str, Page]) -> dict[str, Collection]:
    return {collection.id: collection for page in pages.values() for collection in page.collections}


def column_specs(collection: Collection) -> dict[str, dict[str, str]]:
    return {str(spec.get("id")): spec for spec in collection.columns}


def visible_column(column: str, collection: Collection, task_text: str) -> tuple[bool, str, str]:
    specs = column_specs(collection)
    spec = specs.get(column)
    if spec is None:
        return True, "", ""
    label = str(spec.get("label", ""))
    for surface in (column, label):
        if phrase_visible(surface, task_text):
            return True, surface, label
    return False, "", label


def add_column_ref(
    refs: dict[tuple[str, str, str], set[str]],
    step: str,
    collection: str,
    column: str | None,
    role: str,
) -> None:
    if not column or not collection:
        return
    # Joined projections use a collection prefix; intermediate-step references are not schema columns.
    if "." in column:
        prefix, column = column.split(".", 1)
        if prefix:
            collection = prefix
    refs[(step, collection, column)].add(role)


def plan_column_refs(step_name: str, plan: TypedPlan, internal_steps: set[str]) -> dict[tuple[str, str, str], set[str]]:
    refs: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    base = plan.collection
    for column in plan.columns:
        add_column_ref(refs, step_name, base, column, "projection")
    for filt in plan.filters:
        add_column_ref(refs, step_name, base, filt.column, "filter")
    for column in plan.group_by:
        add_column_ref(refs, step_name, base, column, "group")
    for measure in plan.measures:
        add_column_ref(refs, step_name, base, measure.column, "measure")
    for sort in plan.sort:
        add_column_ref(refs, step_name, base, sort.column, "sort")
    for column in plan.distinct_on:
        add_column_ref(refs, step_name, base, column, "distinct")
    for derived in plan.derive:
        for column in (derived.column, *derived.columns):
            if column:
                add_column_ref(refs, step_name, base, column, "derive-source")
    if plan.top_k_per_group:
        add_column_ref(refs, step_name, base, plan.top_k_per_group.column, "top-k")
    for join in plan.joins:
        if join.collection not in internal_steps:
            add_column_ref(refs, step_name, join.collection, join.right, "join-key")
            for column in join.columns:
                add_column_ref(refs, step_name, join.collection, column, "join-projection")
        add_column_ref(refs, step_name, base, join.left, "join-key")
    return refs


def surface_analysis(task: TaskSpec, program: Program, pages: dict[str, Page]) -> dict[str, Any]:
    """Classify whether every real schema column in a gold plan is verbatim-visible in task context.

    This is intentionally a mechanical surface test, not a model-competence judgment. Date formatting and
    free-text operand difficulty are separate; this metric asks only whether the column id or label itself
    appears verbatim in the intent/output specification/start URL context.
    """
    collections = collection_map(pages)
    context = surface_text(" ".join([task.intent, *task.start_urls]))
    internal = {step.name for step in program.steps}
    merged: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for step in program.steps:
        for key, roles in plan_column_refs(step.name, step.plan, internal).items():
            merged[key].update(roles)
    components: list[SurfaceComponent] = []
    for (step, collection_id, column), roles in sorted(merged.items()):
        collection = collections.get(collection_id)
        if collection is None or column not in column_specs(collection):
            continue
        literal, matched, label = visible_column(column, collection, context)
        components.append(SurfaceComponent(
            step=step, collection=collection_id, column=column, label=label,
            roles=tuple(sorted(roles)), literal=literal, matched_surface=matched,
        ))
    nonliteral = [component for component in components if not component.literal]
    return {
        "task_id": task.task_id,
        "template_id": task.template_id,
        "literal": not nonliteral,
        "literal_components": len(components) - len(nonliteral),
        "component_count": len(components),
        "nonliteral_columns": list(dict.fromkeys(component.column for component in nonliteral)),
        "components": [asdict(component) for component in components],
    }


def surface_report(tasks: Iterable[TaskSpec], golds: dict[int, Program | None], pages: dict[str, Page]) -> list[dict[str, Any]]:
    return [surface_analysis(task, golds[task.task_id], pages) for task in tasks if golds.get(task.task_id) is not None]


def paired_rows(gold_rows: list[dict[str, Any]], rule_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rules = {row["task_id"]: row for row in rule_rows}
    rows = []
    for gold in gold_rows:
        rule = rules.get(gold["task_id"])
        if not rule or not isinstance(gold.get("score"), (int, float)) or not isinstance(rule.get("score"), (int, float)):
            continue
        diff = float(gold["score"]) - float(rule["score"])
        rows.append({
            "task_id": gold["task_id"], "template_id": gold["template_id"],
            "gold": float(gold["score"]), "rules": float(rule["score"]), "diff": diff,
        })
    return rows


def clustered_bootstrap(rows: list[dict[str, Any]], resamples: int = 10000, seed: int = 202502) -> dict[str, Any]:
    if not rows:
        return {"n": 0, "clusters": 0, "mean_diff": None, "ci95": [None, None]}
    clusters: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        clusters[int(row["template_id"])].append(row)
    keys = sorted(clusters)
    rng = random.Random(seed)
    estimates: list[float] = []
    for _ in range(resamples):
        sampled = [clusters[key] for key in rng.choices(keys, k=len(keys))]
        flat = [row for cluster in sampled for row in cluster]
        estimates.append(sum(row["diff"] for row in flat) / len(flat))
    estimates.sort()
    lo = estimates[int(0.025 * (resamples - 1))]
    hi = estimates[int(0.975 * (resamples - 1))]
    mean = sum(row["diff"] for row in rows) / len(rows)
    return {
        "n": len(rows),
        "clusters": len(keys),
        "mean_diff": mean,
        "ci95": [lo, hi],
        "gold_mean": sum(row["gold"] for row in rows) / len(rows),
        "rules_mean": sum(row["rules"] for row in rows) / len(rows),
        "discordant": {
            "gold_only": sum(1 for row in rows if row["gold"] == 1.0 and row["rules"] == 0.0),
            "rules_only": sum(1 for row in rows if row["gold"] == 0.0 and row["rules"] == 1.0),
            "both_wrong": sum(1 for row in rows if row["gold"] == 0.0 and row["rules"] == 0.0),
            "both_right": sum(1 for row in rows if row["gold"] == 1.0 and row["rules"] == 1.0),
        },
    }
