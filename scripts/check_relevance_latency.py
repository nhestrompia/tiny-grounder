"""Measure cold relevance ranking for a fixed pool of 2,000 UI candidates."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from importlib.util import module_from_spec, spec_from_file_location
from math import ceil
from pathlib import Path
from time import perf_counter_ns, process_time_ns

from grounder_tool.server.navigation_model import RulesEdgeRanker
from grounder_tool.server.semantic import NavigationEdge, canonical_label

QUERY = "adjust billing preferences"
TOPICS = ("Account", "Billing", "Invoices", "Shipping", "Notifications", "Security", "Appearance", "Orders")
ACTIONS = ("History", "Settings", "Options", "Details", "Alerts", "Summary", "Information")


def documents() -> list[tuple[str, str]]:
    return [
        (
            f"{TOPICS[i % len(TOPICS)]} {ACTIONS[i % len(ACTIONS)]} {i}",
            f"Administration / Region {i % 41} / Team {i % 53} / {TOPICS[(i + 1) % len(TOPICS)]}",
        )
        for i in range(2000)
    ]


def p95(values: list[float]) -> float:
    return sorted(values)[ceil(len(values) * 0.95) - 1]


def elapsed(run: Callable[[], object]) -> tuple[float, float]:
    start_wall, start_cpu = perf_counter_ns(), process_time_ns()
    run()
    stop_cpu, stop_wall = process_time_ns(), perf_counter_ns()
    return (stop_wall - start_wall) / 1e6, (stop_cpu - start_cpu) / 1e6


def samples(run: Callable[[], object], reset: Callable[[], None], count: int) -> tuple[list[float], list[float]]:
    wall, cpu = [], []
    for index in range(count + 5):
        reset()
        wall_ms, cpu_ms = elapsed(run)
        if index >= 5:
            wall.append(wall_ms)
            cpu.append(cpu_ms)
    return wall, cpu


def reset_caches() -> None:
    from grounder_tool.relevance import _context_terms, _term

    _context_terms.cache_clear()
    _term.cache_clear()


def cold_ranker(count: int) -> tuple[list[float], list[float]]:
    from grounder_tool.relevance import RelevanceQuery

    docs = documents()
    def run():
        return sorted(RelevanceQuery(QUERY).score(docs), key=lambda item: (-item.tier, -item.bm25))

    return samples(run, reset_caches, count)


def edge_pool() -> list[NavigationEdge]:
    return [
        NavigationEdge(i, str(i), label, canonical_label(label), "link", "a", tuple(context.split(" / ")))
        for i, (label, context) in enumerate(documents())
    ]


def compare_edges(baseline: Path, count: int) -> dict[str, tuple[list[float], list[float]]]:
    path = baseline / "grounder_tool" / "server" / "navigation_model.py"
    spec = spec_from_file_location("_baseline_navigation_model", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Cannot load the baseline edge ranker: {path}")
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    edges = edge_pool()
    before, after = module.RulesEdgeRanker(), RulesEdgeRanker()
    results = {name: ([], []) for name in ("Open before", "Open after", "Open extra (paired)")}
    for index in range(count + 5):
        reset_caches()
        rankers = [("Open before", before), ("Open after", after)]
        if index % 2:
            rankers.reverse()
        times = {name: elapsed(lambda: ranker.rank(QUERY, edges, (QUERY,))) for name, ranker in rankers}
        if index < 5:
            continue
        times["Open extra (paired)"] = tuple(
            new - old for old, new in zip(times["Open before"], times["Open after"], strict=True)
        )
        for name, (wall_ms, cpu_ms) in times.items():
            results[name][0].append(wall_ms)
            results[name][1].append(cpu_ms)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-worktree", type=Path, help="Compare open edges with an unchanged baseline worktree")
    args = parser.parse_args()
    count = 100
    results = {"Shared ranker": cold_ranker(count)}
    if args.baseline_worktree:
        results.update(compare_edges(args.baseline_worktree, count))
    for name, (wall, cpu) in results.items():
        print(f"{name}: p95 wall {p95(wall):.2f} ms, p95 CPU {p95(cpu):.2f} ms ({count} cold samples)")
