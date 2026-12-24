"""Leakage guard for planner training data: fail when a candidate example comes from a validation, confirmation
or held-out task family, or is a near duplicate of one.

    uv run python -m tools.split_guard CANDIDATE.jsonl [--split configs/planner-splits.json]

A candidate file is JSONL (or a JSON list) of trajectories or decisions. Each example identifies its task with
some of these fields, at the top level or under ``meta``/``metadata``:

* ``platform`` (web, mac, windows) and ``task_id``;
* ``goal`` (or ``instruction``, ``prompt``, ``task``; else the first user message in ``messages``);
* ``scope`` (or ``site``, ``app``; else the host of ``start_url``/``url``);
* ``answer`` (or ``final_answer``), the value the example finishes with.

An example fails when any check fires:

1. ``family:<split>``: its task id belongs to a family frozen as validation, confirmation or held out, or it uses
   an unknown id with a held-out benchmark prefix (``waa-``, ``mw-``, ``inv-``);
2. ``near_duplicate:<split>``: its goal is close to the goal of a non-dev task. Same platform and scope:
   :func:`tools.task_families.similarity` >= ``FAMILY_THRESHOLD`` (0.6), or IDF-weighted containment >=
   ``HELD_OUT_CONTAINMENT`` (0.5) against a held-out benchmark task; any scope on the platform: similarity >=
   ``CROSS_SCOPE_THRESHOLD`` (0.8). An example of a known dev task is only flagged when it is at least as close to
   the non-dev goal as to its own family's goals, so a dev template never fails on a neighbour it merely resembles;
3. ``same_answer:<split>``: same platform and scope, and the same normalized answer as a non-dev task (from the
   task specs and from the inventory's successful runs). Generic answers (yes/no, numbers under 1000, empty)
   are ignored;
4. ``unidentifiable``: no platform, or neither a task id nor a goal.

The thresholds are justified in docs/planner-data-freeze.md. Answer values are compared as sha256 hashes and are
never printed.
"""
from __future__ import annotations

import argparse
import collections
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any, Iterable, Iterator

from tools.task_families import (
    FAMILY_THRESHOLD,
    HELD_OUT_CONTAINMENT,
    GoalSig,
    Idf,
    TaskSpec,
    answer_hash,
    default_roots,
    goals_of,
    load_specs,
    norm_scope,
    objective,
    scope_of_url,
    similarity,
    task_hash,
)

REPO = Path(__file__).resolve().parents[1]
DEFAULT_SPLIT = REPO / "configs/planner-splits.json"
CROSS_SCOPE_THRESHOLD = 0.8
HELD_OUT_PREFIXES = {"waa-": "held_out", "mw-": "held_out", "inv-": "held_out"}


@dataclasses.dataclass
class Ref:
    family_id: str
    split: str
    platform: str
    scope: str
    held_out_benchmark: bool
    sigs: list[GoalSig]


def _field(example: dict[str, Any], *names: str) -> Any:
    for container in (example, example.get("meta") or {}, example.get("metadata") or {}):
        if not isinstance(container, dict):
            continue
        for name in names:
            value = container.get(name)
            if value not in (None, ""):
                return value
    return None


def example_goal(example: dict[str, Any]) -> str:
    goal = _field(example, "goal", "instruction", "prompt", "task")
    if isinstance(goal, str):
        return objective(goal)
    for message in example.get("messages") or []:
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, list):
                content = " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
            if isinstance(content, str) and content.strip():
                return objective(content)
    return ""


class Guard:
    """Checks examples against a frozen split. ``specs`` supply goal text for the split's task hashes;
    ``inventory_rows`` add the answers of successful runs of non-dev families."""

    def __init__(
        self,
        split: dict[str, Any],
        specs: Iterable[TaskSpec],
        inventory_rows: Iterable[dict[str, Any]] = (),
    ) -> None:
        self.split = split
        self.family_of_hash: dict[str, str] = {}
        for fid, fam in split["families"].items():
            for h in fam["task_hashes"]:
                self.family_of_hash[h] = fid
        specs = list(specs)
        self.idf = Idf(g for s in specs for g in goals_of(s))
        self.spec_of: dict[tuple[str, str], TaskSpec] = {s.key: s for s in specs}
        self.refs: list[Ref] = []
        self.family_sigs: dict[str, list[GoalSig]] = collections.defaultdict(list)
        self.answers: dict[tuple[str, str], dict[str, str]] = collections.defaultdict(dict)  # (plat, scope) -> {hash: split}
        self.family_answers: dict[str, set[str]] = collections.defaultdict(set)
        for spec in specs:
            fid = self.family_of_hash.get(task_hash(spec.platform, spec.task_id))
            if fid is None:
                continue
            sigs = [GoalSig.of(g) for g in goals_of(spec)]
            self.family_sigs[fid].extend(sigs)
            fam_split = split["families"][fid]["split"]
            hashes = {h for h in (answer_hash(a) for a in spec.answers) if h}
            self.family_answers[fid] |= hashes
            if fam_split == "dev":
                continue
            scope = norm_scope(spec.scope)
            self.refs.append(Ref(fid, fam_split, spec.platform, scope, bool(spec.held_out), sigs))
            for h in hashes:
                self.answers[(spec.platform, scope)].setdefault(h, fam_split)
        for row in inventory_rows:
            if not row.get("success"):
                continue
            fid = self.family_of_hash.get(task_hash(row["platform"], row["task_id"]))
            if fid is None:
                continue
            h = answer_hash(row.get("answer", ""))
            if not h:
                continue
            self.family_answers[fid].add(h)
            fam_split = split["families"][fid]["split"]
            spec = self.spec_of.get((row["platform"], row["task_id"]))
            if fam_split != "dev" and spec is not None:
                self.answers[(row["platform"], norm_scope(spec.scope))].setdefault(h, fam_split)
        self.by_platform: dict[str, list[Ref]] = collections.defaultdict(list)
        for ref in self.refs:
            self.by_platform[ref.platform].append(ref)
        self._cache: dict[tuple, list[str]] = {}

    def family_split(self, platform: str, task_id: str) -> tuple[str | None, str | None]:
        fid = self.family_of_hash.get(task_hash(platform, task_id))
        return fid, (self.split["families"][fid]["split"] if fid else None)

    def check(self, example: dict[str, Any]) -> list[str]:
        platform = str(_field(example, "platform") or "").casefold()
        task_id = str(_field(example, "task_id") or "")
        goal = example_goal(example)
        scope = _field(example, "scope", "site", "app")
        if not scope:
            url = _field(example, "start_url", "url")
            scope = scope_of_url(url) if isinstance(url, str) else ""
        spec = self.spec_of.get((platform, task_id))
        if not scope and spec is not None:
            scope = spec.scope
        if not goal and spec is not None:
            goal = goals_of(spec)[0]
        answer = _field(example, "answer", "final_answer")
        key = (platform, task_id, goal, norm_scope(str(scope or "")), answer_hash(answer) if answer is not None else "")
        if key not in self._cache:
            self._cache[key] = self._check(*key)
        return self._cache[key]

    def _check(self, platform: str, task_id: str, goal: str, scope: str, ahash: str) -> list[str]:
        if not platform or not (task_id or goal):
            return ["unidentifiable"]
        problems: list[str] = []
        fid, fam_split = self.family_split(platform, task_id) if task_id else (None, None)
        if fam_split and fam_split != "dev":
            problems.append(f"family:{fam_split}")
        if not scope and fid is None:
            # Without a site or app, paraphrase detection drops to 33-81% (docs/planner-data-freeze.md), so an
            # example of an unknown task must say where it ran before it may enter training.
            problems.append("missing_scope")
        if task_id and fam_split is None:
            for prefix, label in HELD_OUT_PREFIXES.items():
                if task_id.startswith(prefix):
                    problems.append(f"family:{label}")
        if goal:
            sig = GoalSig.of(goal)
            own = max((similarity(sig, s) for s in self.family_sigs.get(fid, [])), default=0.0) if fid else 0.0
            for ref in self.by_platform.get(platform, []):
                if ref.family_id == fid:
                    continue
                same_scope = bool(scope) and ref.scope == scope
                best = max(similarity(sig, s) for s in ref.sigs)
                hit = best >= CROSS_SCOPE_THRESHOLD or (same_scope and best >= FAMILY_THRESHOLD)
                closeness = best
                if not hit and same_scope and ref.held_out_benchmark:
                    contain = max(self.idf.containment(sig.tokens, s.tokens) for s in ref.sigs)
                    hit, closeness = contain >= HELD_OUT_CONTAINMENT, contain
                if hit and (fid is None or fam_split != "dev" or closeness >= own):
                    problems.append(f"near_duplicate:{ref.split}")
                    break
        if ahash and scope:
            hit_split = self.answers.get((platform, scope), {}).get(ahash)
            if hit_split and not (fid and fam_split == "dev" and ahash in self.family_answers.get(fid, set())):
                problems.append(f"same_answer:{hit_split}")
        return sorted(set(problems))


def read_examples(path: Path) -> Iterator[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if stripped.startswith("["):
        for item in json.loads(text):
            if isinstance(item, dict):
                yield item
        return
    for line in text.splitlines():
        if line.strip():
            item = json.loads(line)
            if isinstance(item, dict):
                yield item


def load_guard(split_path: Path = DEFAULT_SPLIT, inventory: Path | None = None) -> Guard:
    split = json.loads(split_path.read_text(encoding="utf-8"))
    specs, _ = load_specs(default_roots())
    rows: list[dict[str, Any]] = []
    if inventory is not None and (inventory / "runs.jsonl").is_file():
        with (inventory / "runs.jsonl").open(encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
    from tools.task_families import fallback_spec

    known = {s.key for s in specs}
    extra = [fallback_spec(r["platform"], r["task_id"]) for r in rows if (r["platform"], r["task_id"]) not in known]
    return Guard(split, list({s.key: s for s in specs + extra}.values()), rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("candidates", type=Path, help="candidate training file (JSONL or JSON list)")
    parser.add_argument("--split", type=Path, default=DEFAULT_SPLIT)
    parser.add_argument("--inventory", type=Path, default=REPO / "runs/planner-data/inventory")
    parser.add_argument("--report", type=Path, help="write one JSON line per failing example here")
    args = parser.parse_args(argv)
    guard = load_guard(args.split, args.inventory)
    counts: collections.Counter = collections.Counter()
    failing = 0
    total = 0
    out = args.report.open("w", encoding="utf-8") if args.report else None
    try:
        for n, example in enumerate(read_examples(args.candidates)):
            total += 1
            problems = guard.check(example)
            if problems:
                failing += 1
                counts.update(problems)
                if out:
                    out.write(json.dumps({"index": n, "task_id": _field(example, "task_id"), "problems": problems}) + "\n")
    finally:
        if out:
            out.close()
    print(json.dumps({"examples": total, "failing": failing, "problems": dict(counts.most_common())}, indent=1))
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
