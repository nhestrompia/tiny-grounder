"""Evaluate the agentq Ettin fine-tune with the same gate metrics, without INT8 or all-candidate extras."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Sequence

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from grounder.ranking import Ranked  # noqa: E402
from tools.grounding_gate import (  # noqa: E402
    RERANK_K,
    TorchCrossEncoder,
    bypass_rank,
    candidate_passage,
    evaluate_rankings,
    examples_candidates,
    finish_model_rank,
    latency_worker,
    load_fresh_dataset,
    load_regression_dataset,
    model_query,
    rank_bm25,
    rank_exact,
    rank_rules,
    unique_exact_match,
    write_json,
)

DATASETS = ("webarena-fresh-dev", "guirilla-regression", "heldout-regression", "mac-regression")


def model_rerank50_batch(dataset, scorer) -> tuple[list[Ranked], int, int]:
    """FP32 rerank50 exactly as the gate defines it, but pairs outside the BM25 shortlist are never scored."""
    plans: list[dict[str, Any]] = []
    pair_texts: list[tuple[str, str]] = []
    bypassed = 0
    for example in dataset.examples:
        candidates = examples_candidates(dataset, example)
        hit = unique_exact_match(example.formatted_query, candidates)
        if hit is not None:
            plans.append({"bypass": bypass_rank(example.formatted_query, candidates, hit)})
            bypassed += 1
            continue
        if not candidates:
            plans.append({"bypass": Ranked([], [], 0.0)})
            continue
        pre = rank_bm25(example.formatted_query, candidates)
        position_by_id = {c.id: i for i, c in enumerate(candidates)}
        selected_positions = [position_by_id[eid] for eid in pre.ids[:RERANK_K] if eid in position_by_id]
        start = len(pair_texts)
        pair_texts.extend((model_query(example), candidate_passage(candidates[pos])) for pos in selected_positions)
        plans.append({
            "candidates": candidates, "pre": pre, "selected_positions": selected_positions,
            "start": start, "count": len(selected_positions),
        })
    scores = scorer.score_pairs(pair_texts) if pair_texts else np.array([])
    rankings: list[Ranked] = []
    for plan in plans:
        if "bypass" in plan:
            rankings.append(plan["bypass"])
            continue
        selected_scores = scores[plan["start"]:plan["start"] + plan["count"]]
        rankings.append(finish_model_rank(plan["candidates"], plan["selected_positions"], selected_scores, plan["pre"]))
    return rankings, bypassed, len(pair_texts)


def lexical_rankings(dataset) -> dict[str, list[Ranked]]:
    rows = {"exact": [], "bm25": [], "rules-strongest": []}
    for example in dataset.examples:
        candidates = examples_candidates(dataset, example)
        rows["exact"].append(rank_exact(example.formatted_query, candidates))
        rows["bm25"].append(rank_bm25(example.formatted_query, candidates))
        rows["rules-strongest"].append(rank_rules(example.formatted_query, candidates))
    return rows


def evaluate_one(dataset, scorer) -> tuple[dict[str, Any], dict[str, Any]]:
    rankings = lexical_rankings(dataset)
    model, bypassed, scored_pairs = model_rerank50_batch(dataset, scorer)
    rankings["ettin-agentq-rerank50"] = model
    result = evaluate_rankings(dataset, rankings)
    info = {"exact_bypasses": bypassed, "candidate_pairs_scored": scored_pairs}
    return result, info


def load_dataset(name: str, out_dir: Path):
    return load_fresh_dataset(out_dir=out_dir) if name == "webarena-fresh-dev" else load_regression_dataset(name)


def compact_policy(metrics: dict[str, Any], policy: str) -> dict[str, Any]:
    return metrics["policies"][policy]


def compare_with_e17(results: dict[str, Any], old_metrics_path: Path) -> dict[str, Any]:
    if not old_metrics_path.exists():
        return {}
    old = json.loads(old_metrics_path.read_text())
    out = {}
    for name, result in results.items():
        old_policy = (((old.get(name) or {}).get("policies") or {}).get("ettin-rerank50") or {})
        new_policy = compact_policy(result, "ettin-agentq-rerank50")
        out[name] = {
            "e17_top1": old_policy.get("top1"),
            "e17_top3": old_policy.get("top3"),
            "agentq_top1": new_policy.get("top1"),
            "agentq_top3": new_policy.get("top3"),
            "top1_delta_points": 100 * (new_policy.get("top1", 0.0) - old_policy.get("top1", 0.0)),
            "top3_delta_points": 100 * (new_policy.get("top3", 0.0) - old_policy.get("top3", 0.0)),
            "no_regression_pass": (new_policy.get("top3", 0.0) - old_policy.get("top3", 0.0)) >= -0.01,
        }
    return out


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", default="runs/ettin/e17-agentq")
    parser.add_argument("--out", default="runs/grounding/agentq-eval")
    parser.add_argument("--grounding-dir", default="runs/grounding")
    parser.add_argument("--datasets", nargs="*", default=list(DATASETS))
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--skip-latency", action="store_true")
    args = parser.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    scorer = TorchCrossEncoder(Path(args.model_dir), quantized=False, threads=args.threads)
    results: dict[str, Any] = {}
    infos: dict[str, Any] = {}
    started = time.perf_counter()
    for name in args.datasets:
        dataset = load_dataset(name, Path(args.grounding_dir))
        result, info = evaluate_one(dataset, scorer)
        results[name] = result
        infos[name] = info
        write_json(out / f"metrics-{name}.json", result)
        print(f"{name}: evaluated {len(dataset.examples)} examples, scored {info['candidate_pairs_scored']} pairs", file=sys.stderr)
    write_json(out / "metrics.json", results)

    latency = {}
    if not args.skip_latency:
        latency = latency_worker("torch", model_dir=Path(args.model_dir), out_dir=out)
        write_json(out / "latency-torch.json", latency)
        rows = [{
            "backend": "lexical", "cold_load_s": 0.0, "rss_mib_after_load": 0.0, "rss_delta_mib": 0.0,
            "rows": latency_worker("lexical", model_dir=Path(args.model_dir), out_dir=out)["rows"],
        }]
        combined_rows = [*latency["rows"], *rows[0]["rows"]]
        combined = {"rows": combined_rows, "loads": {"torch": {k: latency[k] for k in ("cold_load_s", "rss_mib_after_load", "rss_delta_mib")}},
                    "gate": {"warm_p95_ms_max": 50.0}}
        write_json(out / "latency.json", combined)
        latency = combined

    old_metrics = Path(args.grounding_dir) / "metrics.json"
    summary = {
        "model_dir": args.model_dir,
        "evaluation_seconds": time.perf_counter() - started,
        "scoring": infos,
        "results": results,
        "comparison_with_e17_rerank50": compare_with_e17(results, old_metrics),
        "latency": latency,
    }
    write_json(out / "summary.json", summary)
    print(json.dumps({
        "evaluation_seconds": summary["evaluation_seconds"],
        "comparison_with_e17_rerank50": summary["comparison_with_e17_rerank50"],
    }, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
