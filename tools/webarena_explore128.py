"""Dev-only task selection and deterministic attempt planning for the explore128 WebArena study.

The selector consumes only split.json's `dev` and `pilot_exposed` lists. It never reads or emits the locked `test` list.
"""
from __future__ import annotations

import argparse
import copy
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

import yaml

from tools.webarena import DATASET, SITES, render_prompt, resolve, task_type

REPO = Path(__file__).resolve().parent.parent
SPLIT_FILE = REPO / "runs/webarena/split/split.json"
TASKS_OUT = REPO / "runs/webarena/explore128/tasks.yaml"
SEED = 20261203
TARGET_TASKS = 32
SMOKE16_IDS = {25, 121, 289, 241}
VALID_SITES = ("shopping", "shopping_admin")
VALID_TYPES = ("retrieve", "navigate")
ARM_GROUNDER = "grounder"
ARM_PW = "pw-mcp"
ARM_ETTIN = "grounder+ettin"
ARMS = (ARM_GROUNDER, ARM_PW)
AGENTS = ("claude:claude-haiku-5-5", "codex:gpt-5.6-luna")
STATUSES = (
    "SUCCESS",
    "NOT_FOUND_ERROR",
    "ACTION_NOT_ALLOWED_ERROR",
    "PERMISSION_DENIED_ERROR",
    "DATA_VALIDATION_ERROR",
    "UNKNOWN_ERROR",
)


def official_response_schema(results_schema: dict[str, Any], kind: str) -> dict[str, Any]:
    """Wrap WebArena-Verified's official `results_schema` in the terminal response contract."""
    return {
        "type": "object",
        "required": ["task_type", "status", "retrieved_data", "error_details"],
        "properties": {
            "task_type": {"type": "string", "enum": [kind.upper()]},
            "status": {"type": "string", "enum": list(STATUSES)},
            "retrieved_data": copy.deepcopy(results_schema),
            "error_details": {},
        },
        "additionalProperties": False,
    }


def response_evaluator(task: dict[str, Any]) -> dict[str, Any]:
    return next(e for e in task["eval"] if e["evaluator"] == "AgentResponseEvaluator")


def _split_member(path: Path, key: str) -> set[int]:
    """Decode one named split array without materializing any other split member."""
    text = path.read_text(encoding="utf-8")
    match = re.search(rf'"{re.escape(key)}"\s*:\s*\[', text)
    if not match:
        raise ValueError(f"{path}: missing split member {key!r}")
    value, end = json.JSONDecoder().raw_decode(text[match.end() - 1:])
    if not isinstance(value, list) or not all(isinstance(item, int) for item in value):
        raise ValueError(f"{path}: split member {key!r} is not an integer array")
    return set(value)


def load_dev_split(path: Path = SPLIT_FILE) -> tuple[set[int], set[int]]:
    """Return (dev, pilot_exposed); the locked test member is never decoded or accessed."""
    return _split_member(path, "dev"), _split_member(path, "pilot_exposed")


def iter_allowed_tasks(path: Path, allowed_ids: set[int]) -> Iterable[dict[str, Any]]:
    """Stream the monolithic official dataset and materialize only allowed dev/pilot task objects.

    The official distribution is one array, so bytes for later entries must be scanned to reach the end; this
    iterator nevertheless never builds, stores, prints or returns an out-of-split task object.
    """
    import ijson

    with path.open("rb") as handle:
        for task in ijson.items(handle, "item"):
            if int(task.get("task_id", -1)) in allowed_ids:
                yield task


def canonical_task(task: dict[str, Any]) -> dict[str, Any] | None:
    if len(task.get("sites") or ()) != 1 or task["sites"][0] not in VALID_SITES:
        return None
    kind = task_type(task)
    if kind not in VALID_TYPES:
        return None
    return {
        "task_id": int(task["task_id"]),
        "family": str(task["intent_template_id"]),
        "site": task["sites"][0],
        "task_type": kind,
        "raw": task,
    }


def eligible_dev_rows(dataset: Iterable[dict[str, Any]], dev: set[int], pilot_exposed: set[int],
                      excluded: set[int] | None = None) -> list[dict[str, Any]]:
    excluded = set(excluded or ())
    rows = []
    for task in dataset:
        tid = int(task.get("task_id", -1))
        if tid not in dev or tid in pilot_exposed or tid in excluded:
            continue
        row = canonical_task(task)
        if row is not None:
            rows.append(row)
    return rows


def _seeded_order(keys: Iterable[str], seed: int | str) -> list[str]:
    keys = sorted(keys)
    random.Random(str(seed)).shuffle(keys)
    return keys


def allocated_counts(weights: dict[str, int], total: int, *, seed: int | str = SEED) -> dict[str, int]:
    """Largest-remainder allocation, with one slot per nonempty stratum when feasible.

    Ties are deterministic. Allocation weights are the number of unexposed sibling opportunities, so a
    stratum cannot be starved merely because it has few large families, while proportional balance is retained.
    """
    keys = sorted(weights)
    out = {key: 0 for key in keys}
    positive = [key for key in keys if weights[key] > 0]
    if total <= 0 or not positive:
        return out
    if total >= len(positive):
        for key in positive:
            out[key] = 1
        remaining = total - len(positive)
    else:
        remaining = total
    if remaining == 0:
        return out
    weight_sum = sum(weights[key] for key in positive)
    quotas = {key: remaining * weights[key] / weight_sum for key in positive}
    floors = {key: int(quotas[key]) for key in positive}
    for key in positive:
        out[key] += floors[key]
    left = total - sum(out.values())
    tie_order = _seeded_order(positive, f"{seed}:allocation-ties")
    tie_rank = {key: index for index, key in enumerate(tie_order)}
    ranked = sorted(positive, key=lambda key: (-(quotas[key] - floors[key]), tie_rank[key]))
    for key in ranked[:left]:
        out[key] += 1
    return out


def _validate_rows(rows: list[dict[str, Any]]) -> None:
    ids = [row["task_id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate task_id in selection input")
    for row in rows:
        if row["site"] not in VALID_SITES or row["task_type"] not in VALID_TYPES:
            raise ValueError(f"task {row['task_id']} is not a shopping retrieve/navigate row")


def _choose_within_family(candidates: list[dict[str, Any]], seed: int) -> list[dict[str, Any]]:
    ordered = sorted(candidates, key=lambda row: row["task_id"])
    random.Random(f"{seed}:family:{ordered[0]['family']}").shuffle(ordered)
    return ordered


def select_explore_tasks(rows: list[dict[str, Any]], *, target: int = TARGET_TASKS, seed: int = SEED) -> list[dict[str, Any]]:
    """Select at most one task per family, then stratified second siblings from large families.

    The real dev pool has fewer families than the target, so all eligible families enter the frozen set. When a
    hypothetical pool has more families than the target, families themselves are allocated across site x type strata
    by the same seeded largest-remainder rule.
    """
    rows = [dict(row) for row in rows]
    _validate_rows(rows)
    families: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        families[str(row["family"])].append(row)
    if not families:
        raise ValueError("no eligible families")
    strata: dict[tuple[str, str], list[str]] = defaultdict(list)
    for family, members in families.items():
        kinds = {(row["site"], row["task_type"]) for row in members}
        if len(kinds) != 1:
            raise ValueError(f"family {family} has mixed site/type strata")
        strata[next(iter(kinds))].append(family)

    if len(families) > target:
        family_weights = {key: len(value) for key, value in strata.items()}
        family_alloc = allocated_counts(family_weights, target, seed=f"{seed}:families")
        chosen_families: list[str] = []
        for stratum, count in family_alloc.items():
            candidates = strata[stratum]
            tie_order = _seeded_order(candidates, f"{seed}:family-ties:{stratum}")
            tie_rank = {family: index for index, family in enumerate(tie_order)}
            ordered = sorted(candidates, key=lambda family: (-len(families[family]), tie_rank[family]))
            chosen_families.extend(ordered[:count])
    else:
        chosen_families = sorted(families)

    selected: list[dict[str, Any]] = []
    ordered_members: dict[str, list[dict[str, Any]]] = {}
    for family in chosen_families:
        ordered = _choose_within_family(families[family], seed)
        ordered_members[family] = ordered
        first = dict(ordered[0])
        first.update(sibling_index=1, family_size=len(ordered))
        selected.append(first)

    extra = target - len(selected)
    if extra > 0:
        capacity: dict[tuple[str, str], int] = {}
        for stratum, fams in strata.items():
            capacity[stratum] = sum(max(0, len(families[f]) - 1) for f in fams if f in chosen_families)
        allocation = allocated_counts(capacity, extra, seed=f"{seed}:siblings")
        for stratum, count in allocation.items():
            fams = [f for f in strata[stratum] if f in chosen_families and len(families[f]) > 1]
            tie_order = _seeded_order(fams, f"{seed}:sibling-family-ties:{stratum}")
            tie_rank = {family: index for index, family in enumerate(tie_order)}
            fams.sort(key=lambda family: (-len(families[family]), tie_rank[family]))
            for family in fams[:count]:
                second = dict(ordered_members[family][1])
                second.update(sibling_index=2, family_size=len(families[family]))
                selected.append(second)
    if len(selected) < target:
        raise ValueError(f"only {len(selected)} unique-family/sibling tasks are eligible, short of target {target}")
    if len(selected) > target:
        selected = selected[:target]

    shuffled = list(selected)
    random.Random(f"{seed}:frozen-order").shuffle(shuffled)
    out = []
    for index, row in enumerate(shuffled, 1):
        row.pop("raw", None)
        row.update(selection_seed=seed, selection_order=index, stratum=f"{row['site']}:{row['task_type']}")
        out.append(row)
    return out


def _task_ids_from_text(text: str, patterns: tuple[str, ...]) -> set[int]:
    ids: set[int] = set()
    for pattern in patterns:
        ids.update(int(match) for match in re.findall(pattern, text))
    return ids


def offline_exposure_families(repo: Path = REPO) -> dict[str, set[str]]:
    """Family ids appearing in prior offline analyses, using only explicit WebArena task references."""
    dev, pilot = load_dev_split(repo / "runs/webarena/split/split.json")
    allowed = dev | pilot
    id_to_family = {
        int(task["task_id"]): str(task["intent_template_id"])
        for task in iter_allowed_tasks(DATASET, allowed)
    }
    sources: dict[str, set[int]] = {"gaps_ledger": set(), "binding_oracle": set(), "navtest": set()}
    gaps = repo / "runs/gaps/ledger.json"
    if gaps.exists():
        sources["gaps_ledger"] = _task_ids_from_text(gaps.read_text(encoding="utf-8"), (r"\bwa-(\d+)\b",))
    binding_text = "".join(
        path.read_text(encoding="utf-8")
        for path in (repo / "runs/binding/analysis-v2.json", repo / "runs/binding/replay-v2.json", repo / "runs/binding/results.json")
        if path.exists()
    )
    sources["binding_oracle"] = _task_ids_from_text(binding_text, (r"\bwa-(\d+)\b", r'"task_id"\s*:\s*(\d+)'))
    nav_text = "".join(
        path.read_text(encoding="utf-8")
        for path in (repo / "runs/navtest/ledger.jsonl", repo / "runs/navtest/results.jsonl")
        if path.exists()
    )
    sources["navtest"] = _task_ids_from_text(nav_text, (r"\b(?:dev|pilot)-wa(\d+)\b", r"__wa-(\d+)__"))
    return {
        source: {id_to_family[tid] for tid in ids if tid in id_to_family}
        for source, ids in sources.items()
    }


def selected_task_yaml(row: dict[str, Any], raw: dict[str, Any], exposures: dict[str, set[str]]) -> dict[str, Any]:
    site = row["site"]
    starts = [resolve(url) for url in raw["start_urls"]]
    evaluator = response_evaluator(raw)
    caveats = [source for source, families in exposures.items() if row["family"] in families]
    return {
        "id": f"wa-{row['task_id']}",
        "start_url": starts[0],
        "goal": render_prompt(site, raw["intent"], starts),
        "check": {"url_regex": "."},
        "max_steps": 40,
        "allow_actions": True,
        "site": site,
        "storage_state": SITES[site]["state"],
        "record_har": True,
        "tags": [site, row["task_type"]],
        "answer_schema": official_response_schema(evaluator["results_schema"], row["task_type"]),
        "family": row["family"],
        "task_type": row["task_type"],
        "stratum": row["stratum"],
        "selection_seed": row["selection_seed"],
        "selection_order": row["selection_order"],
        "sibling_index": row["sibling_index"],
        "family_size": row["family_size"],
        "offline_analysis_caveats": caveats,
    }


def select_and_write(out: Path = TASKS_OUT, *, seed: int = SEED, target: int = TARGET_TASKS) -> list[dict[str, Any]]:
    dev, pilot = load_dev_split()
    rows = eligible_dev_rows(iter_allowed_tasks(DATASET, dev), dev, pilot, SMOKE16_IDS)
    raw_by_id = {int(row["raw"]["task_id"]): row["raw"] for row in rows}
    selected = select_explore_tasks(rows, target=target, seed=seed)
    exposures = offline_exposure_families(REPO)
    yaml_rows = [selected_task_yaml(row, raw_by_id[row["task_id"]], exposures) for row in selected]
    out.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# Frozen explore128 dev-only selection. Seed 20261203; generated by tools.webarena_explore128 select.\n"
        "# Excludes pilot_exposed, smoke16 wa-25/121/289/241, mutate tasks and multi-site tasks.\n"
        "# Locked test tasks are outside the dev-only input; their objects are never decoded or accessed.\n"
    )
    out.write_text(header + yaml.safe_dump(yaml_rows, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")
    return yaml_rows


class PlanRow(tuple):
    __slots__ = ()

    def __new__(cls, task: str, agent: str, arm: str):
        return tuple.__new__(cls, (task, agent, arm))

    @property
    def task(self) -> str: return self[0]
    @property
    def agent(self) -> str: return self[1]
    @property
    def arm(self) -> str: return self[2]


def plan_rows(tasks: list[str], agents: list[str], arms: list[str], *, seed: int = SEED) -> list[PlanRow]:
    """Sequential cells with the two paired arm attempts adjacent, arm order seeded per task x agent."""
    rows: list[PlanRow] = []
    for task in tasks:
        for agent in agents:
            ordered = list(arms)
            random.Random(f"{seed}:arm-order:{task}:{agent}").shuffle(ordered)
            rows.extend(PlanRow(task, agent, arm) for arm in ordered)
    return rows


def load_task_ids(path: Path) -> list[str]:
    rows = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [str(row["id"]) for row in rows]


def cmd_select(args: argparse.Namespace) -> None:
    rows = select_and_write(Path(args.out), seed=args.seed, target=args.target)
    print(f"{len(rows)} frozen tasks -> {args.out}")


def cmd_plan(args: argparse.Namespace) -> None:
    tasks = load_task_ids(Path(args.tasks))
    agents = args.agents.split() if args.agents else list(AGENTS)
    arms = args.arms.split() if args.arms else list(ARMS)
    for row in plan_rows(tasks, agents, arms, seed=args.seed):
        print("|".join(row))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    select = sub.add_parser("select", help="select and freeze the dev-only task set")
    select.add_argument("--out", default=str(TASKS_OUT))
    select.add_argument("--seed", type=int, default=SEED)
    select.add_argument("--target", type=int, default=TARGET_TASKS)
    plan = sub.add_parser("plan", help="print task|agent|arm rows in the frozen sequential order")
    plan.add_argument("--tasks", default=str(TASKS_OUT))
    plan.add_argument("--agents", default="")
    plan.add_argument("--arms", default="")
    plan.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args(argv)
    {"select": cmd_select, "plan": cmd_plan}[args.cmd](args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
