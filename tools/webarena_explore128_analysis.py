"""Preregistered analysis for explore128, driven exclusively by enriched official scores.jsonl rows."""
from __future__ import annotations

import argparse
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable

from tools.webarena_explore128 import AGENTS, ARM_GROUNDER, ARM_PW, SEED

REQUIRED_FIELDS = (
    "run", "task", "family", "agent", "arm", "score", "status",
    "input_tokens", "uncached_input_tokens", "cache_read_tokens", "cache_creation_tokens", "output_tokens",
    "tool_calls", "tool_errors", "wall_seconds",
)
METRICS = {"calls": "tool_calls", "errors": "tool_errors", "wall_seconds": "wall_seconds"}


def _num(row: dict[str, Any], field: str) -> float:
    value = row.get(field)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"score row {row.get('run', '<unknown>')} missing numeric {field}")
    return float(value)


def validate_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = [dict(row) for row in rows]
    if not rows:
        raise ValueError("scores.jsonl has no rows")
    runs = [str(row.get("run", "")) for row in rows]
    duplicates = sorted(run for run in set(runs) if runs.count(run) > 1)
    if duplicates:
        raise ValueError(f"duplicate official score rows: {duplicates}")
    expected_arms = {ARM_GROUNDER, ARM_PW}
    for row in rows:
        if "success" in row:
            raise ValueError(f"score row {row.get('run')} contains a harness success field; use only official score")
        missing = [field for field in REQUIRED_FIELDS if field not in row]
        if missing:
            raise ValueError(f"score row {row.get('run')} missing required field(s): {missing}")
        if row["arm"] not in expected_arms:
            raise ValueError(f"unexpected arm {row['arm']!r} in score row {row['run']}; preregistration has {sorted(expected_arms)}")
        if row["agent"] not in AGENTS:
            raise ValueError(f"unexpected agent {row['agent']!r} in score row {row['run']}")
        if not str(row["family"]):
            raise ValueError(f"score row {row['run']} has an empty family")
        _num(row, "score")
        for field in ("input_tokens", "uncached_input_tokens", "cache_read_tokens", "cache_creation_tokens", "output_tokens",
                      "tool_calls", "tool_errors", "wall_seconds"):
            _num(row, field)
    family_by_task: dict[str, str] = {}
    for row in rows:
        task = str(row["task"])
        family = str(row["family"])
        if task in family_by_task and family_by_task[task] != family:
            raise ValueError(f"inconsistent family for task {task}: {family_by_task[task]!r} versus {family!r}")
        family_by_task[task] = family
    return rows


def paired_cells(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in rows:
        key = (str(row["task"]), str(row["agent"]))
        arm = str(row["arm"])
        if arm in grouped[key]:
            raise ValueError(f"duplicate {arm} row for paired cell {key}")
        grouped[key][arm] = row
    for key, arms in grouped.items():
        if set(arms) == {ARM_GROUNDER, ARM_PW} and str(arms[ARM_GROUNDER]["family"]) != str(arms[ARM_PW]["family"]):
            raise ValueError(f"arm family mismatch in paired cell {key}")
    incomplete = [key for key, arms in grouped.items() if set(arms) != {ARM_GROUNDER, ARM_PW}]
    if incomplete:
        raise ValueError(f"incomplete paired task x agent cell(s): {incomplete}")
    return [
        {"task": task, "agent": agent, "family": str(arms[ARM_GROUNDER]["family"]), ARM_GROUNDER: arms[ARM_GROUNDER], ARM_PW: arms[ARM_PW]}
        for (task, agent), arms in sorted(grouped.items())
    ]


def _win(row: dict[str, Any]) -> float:
    return 1.0 if float(row["score"]) >= 1.0 else 0.0


def success_difference(cells: list[dict[str, Any]]) -> float:
    return sum(_win(cell[ARM_GROUNDER]) - _win(cell[ARM_PW]) for cell in cells) / len(cells)


def _cost(total_input: float, wins: float) -> float:
    return math.inf if wins == 0 else total_input / wins


def token_ratio(cells: list[dict[str, Any]]) -> float:
    ours_input = sum(_num(cell[ARM_GROUNDER], "input_tokens") for cell in cells)
    pw_input = sum(_num(cell[ARM_PW], "input_tokens") for cell in cells)
    ours_wins = sum(_win(cell[ARM_GROUNDER]) for cell in cells)
    pw_wins = sum(_win(cell[ARM_PW]) for cell in cells)
    ours = _cost(ours_input, ours_wins)
    pw = _cost(pw_input, pw_wins)
    if math.isinf(ours) and math.isinf(pw):
        return math.nan
    if math.isinf(pw):
        return 0.0
    if math.isinf(ours):
        return math.inf
    return ours / pw


def metric_difference(cells: list[dict[str, Any]], field: str) -> float:
    return sum(_num(cell[ARM_GROUNDER], field) - _num(cell[ARM_PW], field) for cell in cells) / len(cells)


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return math.nan
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[index]


def cluster_bootstrap(cells: list[dict[str, Any]], statistic: Callable[[list[dict[str, Any]]], float], *,
                      bootstrap: int, seed: int) -> dict[str, Any]:
    by_family: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for cell in cells:
        by_family[str(cell["family"])].append(cell)
    families = sorted(by_family)
    rng = random.Random(seed)
    values: list[float] = []
    undefined = 0
    for _ in range(bootstrap):
        sampled = [cell for _ in range(len(families)) for cell in by_family[rng.choice(families)]]
        value = statistic(sampled)
        if math.isnan(value):
            undefined += 1
        else:
            values.append(value)
    estimate = statistic(cells)
    return {
        "estimate": estimate,
        "ci95": [_percentile(values, 0.025), _percentile(values, 0.975)],
        "bootstrap_replicates": len(values),
        "undefined_replicates": undefined,
        "families": len(families),
    }


def _arm_totals(cells: list[dict[str, Any]], field: str) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for arm in (ARM_GROUNDER, ARM_PW):
        values = [_num(cell[arm], field) for cell in cells]
        out[arm] = {"total": sum(values), "mean": sum(values) / len(values)}
    return out


def analyze_rows(rows: Iterable[dict[str, Any]], *, bootstrap: int = 10_000, seed: int = SEED) -> dict[str, Any]:
    rows = validate_rows(rows)
    cells = paired_cells(rows)
    result: dict[str, Any] = {
        "attempts": len(rows),
        "complete_cells": len(cells),
        "agents": sorted({str(row["agent"]) for row in rows}),
        "tasks": sorted({str(row["task"]) for row in rows}),
        "families": sorted({str(row["family"]) for row in rows}),
        "primary": {
            "success_difference": cluster_bootstrap(cells, success_difference, bootstrap=bootstrap, seed=seed),
            "token_ratio": cluster_bootstrap(cells, token_ratio, bootstrap=bootstrap, seed=seed + 1),
        },
        "secondary": {},
        "official_status": {arm: Counter() for arm in (ARM_GROUNDER, ARM_PW)},
        "token_composition": {},
    }
    for metric, field in METRICS.items():
        result["secondary"][metric] = {
            "arms": _arm_totals(cells, field),
            "paired_difference": cluster_bootstrap(cells, lambda sample, f=field: metric_difference(sample, f), bootstrap=bootstrap, seed=seed + 2 + len(result["secondary"])),
        }
    for arm in (ARM_GROUNDER, ARM_PW):
        arm_rows = [row for row in rows if row["arm"] == arm]
        result["token_composition"][arm] = {
            key: sum(_num(row, key) for row in arm_rows)
            for key in ("input_tokens", "uncached_input_tokens", "cache_read_tokens", "cache_creation_tokens", "output_tokens")
        }
    for row in rows:
        result["official_status"][row["arm"]][str(row["status"])] += 1
    result["official_status"] = {arm: dict(counter) for arm, counter in result["official_status"].items()}
    return result


def futility_decision(rows: Iterable[dict[str, Any]], *, bootstrap: int = 10_000, seed: int = SEED) -> dict[str, Any]:
    result = analyze_rows(rows, bootstrap=bootstrap, seed=seed)
    diff = result["primary"]["success_difference"]["estimate"]
    ratio = result["primary"]["token_ratio"]["estimate"]
    low, high = result["primary"]["token_ratio"]["ci95"]
    ratio_excludes_one = not math.isnan(low) and low > 1.0
    stop = bool(diff <= -0.25 and ratio > 1.5 and ratio_excludes_one)
    return {
        "stop": stop,
        "success_difference": diff,
        "success_threshold": -0.25,
        "token_ratio": ratio,
        "token_ratio_ci95": [low, high],
        "token_ratio_point_threshold": 1.5,
        "rule": "stop when grounder is at least 25 points behind and R>1.5 with the family-cluster 95% CI above 1",
        "attempts": result["attempts"],
        "complete_cells": result["complete_cells"],
    }


def fmt(value: float, digits: int = 3) -> str:
    if math.isnan(value):
        return "undefined"
    if math.isinf(value):
        return "∞"
    return f"{value:.{digits}f}"


def _estimate_line(name: str, estimate: dict[str, Any], scale: float = 1.0, unit: str = "") -> str:
    low, high = estimate["ci95"]
    undefined = estimate.get("undefined_replicates", 0)
    caveat = f"; {undefined} undefined bootstrap replicate(s)" if undefined else ""
    return (f"| {name} | {fmt(estimate['estimate'] * scale)}{unit} | "
            f"{fmt(low * scale)}{unit} | {fmt(high * scale)}{unit} | {estimate['families']} |{caveat} |")


def render_markdown(result: dict[str, Any]) -> str:
    lines = [
        "# explore128 results",
        "",
        "Outcomes are joined exclusively from `scores.jsonl` (`score >= 1`); harness completion bits are not inputs.",
        "The paired unit is task x agent. Intervals are percentile 95% family-cluster bootstrap intervals (10,000 replicates unless noted), resampling all cells of a family with replacement.",
        "",
        "## Primary endpoints",
        "",
        "| endpoint | estimate | CI low | CI high | families | notes |",
        "|---|---:|---:|---:|---:|---|",
        _estimate_line("official success difference, grounder − pw-mcp", result["primary"]["success_difference"], 100, " pp"),
        _estimate_line("token ratio R (input/official win, grounder ÷ pw-mcp)", result["primary"]["token_ratio"]),
        "",
        "Positive success differences favor grounder. R < 1 favors grounder on total input per official success; failed attempts remain in each input numerator.",
        "",
        "## Secondary endpoints",
        "",
        "| metric | grounder total | grounder mean | pw-mcp total | pw-mcp mean | paired mean difference | CI low | CI high |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    labels = {"calls": "tool calls", "errors": "tool errors", "wall_seconds": "wall seconds"}
    for key, label in labels.items():
        item = result["secondary"][key]
        diff = item["paired_difference"]
        lines.append(
            f"| {label} | {item['arms'][ARM_GROUNDER]['total']:,.1f} | {item['arms'][ARM_GROUNDER]['mean']:,.2f} "
            f"| {item['arms'][ARM_PW]['total']:,.1f} | {item['arms'][ARM_PW]['mean']:,.2f} "
            f"| {fmt(diff['estimate'])} | {fmt(diff['ci95'][0])} | {fmt(diff['ci95'][1])} |"
        )
    lines += [
        "",
        "## Token composition",
        "",
        "| arm | total input | uncached input | cache read | cache creation | output |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for arm in (ARM_GROUNDER, ARM_PW):
        comp = result["token_composition"][arm]
        lines.append(
            f"| {arm} | {comp['input_tokens']:,.0f} | {comp['uncached_input_tokens']:,.0f} "
            f"| {comp['cache_read_tokens']:,.0f} | {comp['cache_creation_tokens']:,.0f} | {comp['output_tokens']:,.0f} |"
        )
    lines += [
        "",
        "## Coverage and official statuses",
        "",
        f"- attempts: {result['attempts']} in {result['complete_cells']} complete task x agent cells",
        f"- tasks: {len(result['tasks'])}; families: {len(result['families'])}; agents: {len(result['agents'])}",
    ]
    for arm in (ARM_GROUNDER, ARM_PW):
        statuses = ", ".join(f"{k}: {v}" for k, v in sorted(result["official_status"][arm].items())) or "none"
        lines.append(f"- {arm} official statuses: {statuses}")
    lines.append("")
    return "\n".join(lines)


def read_scores_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{number}: malformed score JSON: {exc}") from exc
    return rows


def write_results(scores_path: Path, out_path: Path, *, bootstrap: int = 10_000, seed: int = SEED) -> dict[str, Any]:
    result = analyze_rows(read_scores_jsonl(scores_path), bootstrap=bootstrap, seed=seed)
    out_path.write_text(render_markdown(result), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scores", default="runs/webarena/explore128/scores.jsonl")
    parser.add_argument("--out", default="runs/webarena/explore128/results.md")
    parser.add_argument("--bootstrap", type=int, default=10_000)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--futility-json", default="", help="write the preregistered futility decision to this path instead of results.md")
    args = parser.parse_args(argv)
    rows = read_scores_jsonl(Path(args.scores))
    if args.futility_json:
        decision = futility_decision(rows, bootstrap=args.bootstrap, seed=args.seed)
        Path(args.futility_json).write_text(json.dumps(decision, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(decision, sort_keys=True))
        return 0
    write_results(Path(args.scores), Path(args.out), bootstrap=args.bootstrap, seed=args.seed)
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
