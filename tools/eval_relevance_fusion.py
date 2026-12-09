"""Tune BM25 and encoder fusion on validation labels, then run a frozen replay."""

from __future__ import annotations

import argparse
import json
import os
import shutil
from collections import Counter
from itertools import product
from pathlib import Path
from time import perf_counter

import numpy as np

from grounder_tool.relevance import (
    FusionConfig,
    RelevanceCandidate,
    fuse_relevance,
    plan_fusion,
    relevance_passage,
)
from grounder_tool.relevance_model import RelevanceEncoder
from scripts.replay_relevance import Capture
from tools.eval_relevance import (
    CALLS, K, METHODS, SLICES, digest, fresh_items, frozen_probe, join_rank,
    metric, percentile, rule_replay, score_models,
)
from tools.relevance_data import query_overlap, read_json, verify_fence, write_json
from tools.train_relevance import load_labels

FRESH_V1_SHA256 = "48257bc351ba8cd9acc6a6b0a788e54c8bf9f41824e8fd9368231b5941836729"
MIN_NONLITERAL_MODEL_COVERAGE = 0.20


def candidate_objects(pool):
    return [RelevanceCandidate(item["label"], item["role"], item["context"]) for item in pool]


def exact_order(plan):
    return sorted(range(len(plan.scores)), key=lambda i: (plan.scores[i].tier, plan.scores[i].bm25), reverse=True)


def validation_scores(model, pages):
    for page in pages:
        pool = page["pool"]
        candidates = candidate_objects(pool)
        targets = {c["id"]: i for i, c in enumerate(pool)}
        # Validation reuses the same quantized vectors for all parameter settings.
        # Held-out latency and rankings use the runtime scorer, with no candidate cache.
        vectors = model._encode([relevance_passage(c) for c in candidates])
        queries = model._encode([row["query"] for row in page["queries"]])
        for row, vector in zip(page["queries"], queries):
            plan = plan_fusion(row["query"], candidates)
            scored = vectors @ vector
            if not np.isfinite(scored).all():
                raise ValueError("Non-finite validation scores.")
            ranked = {
                top_k: sorted(((i, float(scored[i])) for i in plan.model_order(top_k)), key=lambda pair: -pair[1])
                for top_k in (32, 64)
            }
            yield row["style"], targets.get(row["id"]), plan, exact_order(plan), ranked


def tune(model, validation):
    samples = list(validation_scores(model, validation))
    totals = Counter(style if style == "literal" or target is None else "nonliteral"
                     for style, target, *_ in samples)
    if not all(totals[style] for style in ("literal", "nonliteral", "absent")):
        raise ValueError("Fusion tuning needs literal, nonliteral, and absent validation queries.")
    baseline = {k: sum(target in exact[:k] for style, target, _, exact, _ in samples if style == "literal")
                for k in K}
    results = []
    for method, top_k, weight, threshold in product(
        ("rrf", "linear"), (32, 64), (0.25, 0.5, 0.75, 0.9, 1.0),
        (*[i / 20 for i in range(4, 20)], 1.001),
    ):
        config = FusionConfig(method, top_k, weight, threshold)
        literal = dict.fromkeys(K, 0)
        nonliteral = dict.fromkeys(K, 0)
        rejected = 0
        routed = 0
        for style, target, plan, exact, scores in samples:
            ranked = fuse_relevance(plan, scores[top_k], config)
            if target is None:
                rejected += not ranked and not plan.pins
                continue
            order = join_rank([i for i, _ in ranked], exact) if ranked else exact
            hits = literal if style == "literal" else nonliteral
            routed += style != "literal" and bool(ranked)
            for k in K:
                hits[k] += target in order[:k]
        literal_delta = [100 * (literal[k] - baseline[k]) / totals["literal"] for k in K]
        recalls = [nonliteral[k] / totals["nonliteral"] for k in K]
        rejection = rejected / totals["absent"]
        result = {"config": config._asdict(), "literal_delta_points": literal_delta,
                  "nonliteral_recall": recalls, "absent_rejected": rejection, "counts": dict(totals),
                  "nonliteral_model_coverage": routed / totals["nonliteral"],
                  "objective": (sum(recalls) / len(K) + rejection) / 2}
        results.append(result)
    return sorted(results, key=lambda r: (r["nonliteral_model_coverage"] >= MIN_NONLITERAL_MODEL_COVERAGE,
                                         min(r["literal_delta_points"]) >= -0.5, r["objective"],
                                         -r["config"]["top_k"], r["absent_rejected"]), reverse=True)


def get_v1_data(work, probe):
    items, pools = frozen_probe(probe)
    captures = {name: Capture(probe / "captures" / f"{name}.json")
                for name in sorted({item["capture"] for item in items})}
    fresh_captures = [read_json(path) for path in sorted((work / "captures").glob("*.json"))]
    verify_fence(items, fresh_captures)
    eval_sources = {p["page"]["page_id"]: p["source"] for p in fresh_captures if p["split"] == "eval"}
    for name in eval_sources:
        captures[name] = Capture(work / "captures" / f"{name}.json")
    annotations = work / "fresh-annotations.json"
    if digest(annotations) != FRESH_V1_SHA256:
        raise ValueError("V1 fresh annotations do not match the published checksum.")
    extra, extra_pools = fresh_items(read_json(annotations), captures, eval_sources)
    return items + extra, pools | extra_pools, captures


def get_v2_data(work):
    from tools.relevance_data_v2 import inspect_corpus

    directory = work / "captures"
    eval_records = {r["page"]["page_id"]: r for r in inspect_corpus(directory) if r["split"] == "eval"}
    captures = {name: Capture(directory / f"{name}.json") for name in eval_records}
    sources = {name: r["source"] for name, r in eval_records.items()}
    annotations = read_json(work / "fresh-annotations.json")
    items, pools = fresh_items(annotations, captures, sources)
    for item in items:
        if eval_records[item["capture"]]["kind"] == "desktop":
            item["origin"] = "probe_fixture"
    if len({captures[i["capture"]].page.site for i in items if i["origin"] != "probe_fixture"}) < 2:
        raise ValueError("V2 replay needs at least two held-out web sites.")
    if set(i["call"] for i in items) != set(CALLS):
        raise ValueError("V2 replay needs annotations for all four call sites.")
    return items, pools, captures


def rank_fusion(model, query, candidates, config):
    start = perf_counter()
    plan = plan_fusion(query, candidates)
    ranked = model.score_all(query, candidates, plan.model_order(config.top_k))
    fused = fuse_relevance(plan, ranked, config)
    order = join_rank([i for i, _ in fused], exact_order(plan))
    confidence = 2.0 if plan.pins else ranked[0][1] if ranked else -2.0
    return order, confidence, bool(fused or plan.pins), (perf_counter() - start) * 1000


def replay(model, configs, items, pools, captures):
    by_pool = {name: {c["id"]: c for c in pool} for name, pool in pools.items()}
    for item in sorted(items, key=lambda item: item["capture"]):
        pool = [by_pool[item["pool"]][cid] for cid in item["candidate_ids"]]
        candidates = candidate_objects(pool)
        rule = rule_replay(captures[item["capture"]], item)
        ranks, _ = score_models(item, pool, rule, {}, None)
        accepted, timings = {}, {}
        for name, config in configs.items():
            order, confidence, accepted[name], timings[name] = rank_fusion(model, item["query"], candidates, config)
            ranks[name] = ([pool[i]["id"] for i in order], confidence)
        yield {**item, "rule": rule, "rankings": ranks, "accepted": accepted, "timings": timings}


def cohort(rows, group, method, cutoffs=K):
    result = {}
    score = metric(rows, method)
    allowed = METHODS if group in {"literal", "paraphrase"} else tuple(m for m in METHODS if m != "paths_or_order")
    baselines = {m: metric(rows, m) for m in allowed
                 if m != "paths_or_order" or all(row["call"] in {"open", "rows"} for row in rows)}
    for k in cutoffs:
        key = f"recall{k}"
        best = max((m for m in baselines if baselines[m][key] is not None),
                   key=lambda m: baselines[m][key], default=None)
        base = baselines[best][key] if best else None
        delta = score[key] - base if base is not None else None
        target = -0.5 if group == "literal" else 8.0
        result[key] = {"n": score["positive"], "baseline": best, "baseline_recall": base,
                       "fusion_recall": score[key], "delta_points": delta,
                       "pass": delta is not None and delta + 1e-9 >= target}
    return result


def summarize(rows, configs, onnx_size, bundle_size):
    quality, gate = {}, {}
    for origin in ("all", *sorted({row["origin"] for row in rows})):
        quality[origin] = {}
        for call, slice_name in product(("all", *CALLS), ("all", *SLICES)):
            group = [row for row in rows if (origin == "all" or row["origin"] == origin)
                     and (call == "all" or row["call"] == call)
                     and (slice_name == "all" or row["slice"] == slice_name)]
            if group:
                quality[origin][f"{call}:{slice_name}"] = {m: metric(group, m) for m in (*METHODS, *configs)}
    for method in configs:
        gate[method] = {}
        for call in ("all", *CALLS):
            timed = [row for row in rows if call in ("all", row["call"])]
            web = [row for row in timed if row["origin"] != "probe_fixture"]
            groups = {s: [row for row in web if row["slice"] == s] for s in ("literal", "paraphrase")}
            if call in ("all", "find"):
                groups["find_misses"] = [r for r in web if r["call"] == "find" and r["rule"]["status"] != "ok"]
            if call in ("all", "snapshot"):
                groups["snapshot_over_budget"] = [r for r in web if r["call"] == "snapshot" and r["rule"]["over_budget"]]
            cohorts = {g: cohort(group, g, method) for g, group in groups.items()}
            timing = percentile([r["timings"][method] for r in timed])
            latency_ok = timing["p95"] is not None and timing["p95"] <= 50
            size_ok = onnx_size <= 25_000_000 and bundle_size <= 25_000_000
            absent = [r for r in timed if not r["relevant_ids"]]
            gate[method][call] = {
                "verdict": "PASS" if latency_ok and size_ok and all(
                    x["pass"] for group in cohorts.values() for x in group.values()) else "FAIL",
                "cohorts": cohorts, "uncached_candidate_latency_ms": timing,
                "latency_pass": latency_ok, "size_pass": size_ok,
                "absent_queries": len(absent), "absent_model_abstentions": sum(not r["accepted"][method] for r in absent),
            }
    return {"quality": quality, "gate": gate, "onnx_bytes": onnx_size, "bundle_bytes": bundle_size}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=Path("runs/relevance-finetune"))
    parser.add_argument("--probe", type=Path, default=Path("runs/relevance-probe"))
    parser.add_argument("--out", type=Path, default=Path("runs/relevance-fusion-v1"))
    parser.add_argument("--protocol", choices=("v1", "v2"), default="v1")
    parser.add_argument("--validation-only", action="store_true")
    args = parser.parse_args()
    if os.environ.get("TINY_GROUNDER_RELEVANCE_MODEL"):
        raise ValueError("Unset the runtime model flag before comparing rule replays.")
    args.out.mkdir(parents=True, exist_ok=True)
    bundle = args.work / "model"
    graph = bundle / "model.int8.onnx"
    metadata = bundle / "relevance.json"
    model = RelevanceEncoder.from_bundle(bundle)
    train, validation = load_labels(args.work / "labels", protocol=args.protocol)
    tuning = tune(model, validation)
    champion = tuning[0]["config"]["method"]
    winners = {name: next(r for r in tuning if r["config"]["method"] == name) for name in ("rrf", "linear")}
    write_json(args.out / "fusion-validation.json", {"selected": champion, "winners": winners, "grid": tuning})
    export_dir = args.out / "model"
    if export_dir.resolve() == bundle.resolve():
        raise ValueError("The fusion output must not overwrite the input bundle.")
    export_dir.mkdir(exist_ok=True)
    for name in ("model.int8.onnx", "tokenizer.json"):
        shutil.copyfile(bundle / name, export_dir / name)
    exported_metadata = export_dir / "relevance.json"
    write_json(exported_metadata, read_json(metadata) | {"fusion": winners[champion]["config"]})
    print(json.dumps({"selected": champion, "validation": winners}), flush=True)
    if args.validation_only:
        return
    configs = {name: FusionConfig.from_dict(result["config"]) for name, result in winners.items()}
    items, pools, captures = (
        get_v2_data(args.work) if args.protocol == "v2" else get_v1_data(args.work, args.probe)
    )
    if args.protocol == "v2":
        queries = [row["query"] for page in train + validation for row in page["queries"]]
        audit = query_overlap(queries, [i["query"] for i in items if i["slice"] != "literal"])
        write_json(args.out / "query-overlap-nonliteral.json", audit)
        if audit["near_including_exact"]:
            raise ValueError("Nonliteral V2 eval queries overlap training or validation. See the overlap audit.")
        write_json(args.out / "query-overlap-all.json", query_overlap(queries, [i["query"] for i in items]))
    rows = list(replay(model, configs, items, pools, captures))
    sizes = (graph.stat().st_size, graph.stat().st_size + (bundle / "tokenizer.json").stat().st_size
             + exported_metadata.stat().st_size)
    result = summarize(rows, configs, *sizes) | {"selected": champion, "validation": winners}
    write_json(args.out / "fusion-results.json", result)
    print(json.dumps(result["gate"], indent=2))


if __name__ == "__main__":
    main()
