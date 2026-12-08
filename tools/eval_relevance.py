"""Replay frozen relevance items and score unseen pages with matched rankers."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from time import perf_counter

from grounder.baselines import bm25 as legacy_bm25, exact as legacy_exact
from grounder.records import Element
from grounder_tool.relevance import RELEVANCE_TOP_K, RelevanceCandidate, RelevanceQuery, normalized_label
from grounder_tool.relevance_model import RelevanceEncoder
from grounder_tool.server.destination_match import choose_path_match, discover_paths
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.navigation_model import RulesEdgeRanker
from grounder_tool.server.records_view import row_score, row_search_text
from scripts.replay_relevance import Capture
from tools.relevance_data import candidates, query_overlap, read_json, read_lines, verify_fence, write_json
from tools.train_relevance import calibrate, load_labels

PROBE_HASHES = {
    "items.jsonl": "ecce86724568087828625c8f5f2ee6f356123f57b052b8540295f4717a8f7696",
    "pools.json": "c6c932c0cc7b5d12e3bfbd1dc0d20c671f9dcd6f0611c2a52226f348b8be062f",
}
METHODS = ("native", "paths_or_order", "bm25", "exact_bm25", "probe_bm25", "probe_exact_bm25")
CALLS = ("snapshot", "find", "open", "rows")
SLICES = ("literal", "paraphrase", "icon")
GATE_METHOD = "gated_tuned_int8"
K = (5, 10)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frozen_probe(directory: Path) -> tuple[list[dict], dict]:
    for name, expected in PROBE_HASHES.items():
        if digest(directory / name) != expected:
            raise ValueError(f"Unexpected frozen probe checksum: {name}")
    items = read_lines(directory / "items.jsonl")
    return [{**item, "origin": "probe_public" if item["source"].startswith("https:") else "probe_fixture"}
            for item in items], read_json(directory / "pools.json")


def fresh_pool(capture: Capture, call: str, scope: int | None) -> list[dict]:
    if call == "open":
        result = {}
        for edge in capture.edges:
            candidate = {"id": f"e:{edge.element_id}", "label": edge.label, "role": edge.kind,
                         "context": " ".join(edge.parent_path)}
            result.setdefault(candidate["id"], candidate)
        return list(result.values())
    if call == "rows":
        collection = capture.page.collections[scope]
        return [{"id": f"r:{scope}:{i}", "label": next((c.text for c in row.cells if c.text), ""),
                 "role": "row", "context": row_search_text(collection, row)}
                for i, row in enumerate(collection.rows)]
    return candidates(capture.page)


def fresh_items(annotations: list[dict], captures: dict[str, Capture], sources: dict[str, str]) -> tuple[list[dict], dict]:
    items = []
    pools = {}
    groups = set()
    for n, annotation in enumerate(annotations):
        name, call, query, slice_name = (annotation[k] for k in ("capture", "call", "query", "slice"))
        scope = annotation.get("scope")
        if (name not in sources or call not in CALLS or slice_name not in SLICES or not normalized_label(query)
                or (name, call, scope, normalized_label(query)) in groups):
            raise ValueError(f"Invalid or repeated fresh annotation at index {n}.")
        groups.add((name, call, scope, normalized_label(query)))
        key = f"fresh:{name}:{call}:{scope}"
        if key not in pools:
            pools[key] = fresh_pool(captures[name], call, scope)
        pool = pools[key]
        target = annotation["label"]
        ids = [item["id"] for item in pool if target is not None
               and normalized_label(item["label"]) == normalized_label(target)]
        if target is not None:
            padded_label = f" {normalized_label(target)} "
            literal = padded_label in f" {normalized_label(query)} "
            if not ids or (slice_name == "literal" and not literal) or (slice_name == "paraphrase" and literal):
                raise ValueError(f"Fresh positive annotation does not resolve or has the wrong slice: {name}, {target}")
        items.append({"id": f"fresh:{n}", "source": sources[name], "capture": name, "call": call,
                      "query": query, "slice": slice_name, "scope": scope, "pool": key,
                      "candidate_ids": [item["id"] for item in pool], "relevant_ids": ids, "origin": "fresh"})
    return items, pools


def rule_replay(capture: Capture, item: dict) -> dict:
    call, query, scope = (item[key] for key in ("call", "query", "scope"))
    if call == "snapshot":
        outcome = capture.replay(call, query)
        return {"rank": outcome["rank"], "confidence": float(outcome["lexical_confidence"]),
                "confident": outcome["lexical_confidence"] >= 2 or not outcome["over_budget"],
                "over_budget": outcome["over_budget"], "kept": outcome["kept"], "control": []}
    if call == "find":
        result = find_text_data(capture.state, capture.page, query, len(item["candidate_ids"]) + 1)
        return {"rank": capture.project(call, result["matches"]), "status": result["status"],
                "confidence": result["matches"][0]["score"] if result["matches"] else 0,
                "confident": result["status"] == "ok", "control": []}
    if call == "open":
        ranked = RulesEdgeRanker().rank(query, capture.edges, (query,))
        decided, paths = choose_path_match((query,), discover_paths(capture.edges))
        return {"rank": list(dict.fromkeys(f"e:{x.edge.element_id}" for x in ranked)),
                "confidence": ranked[0].score if ranked else 0,
                "confident": decided is not None or any(edge.dispatchable for edge in ranked),
                "control": list(dict.fromkeys(f"e:{x.edge.element_id}" for x in paths))}
    collection = capture.page.collections[scope]
    scored = sorted(((i, row_score(query, collection, row)) for i, row in enumerate(collection.rows)),
                    key=lambda pair: -pair[1])
    return {"rank": [f"r:{scope}:{i}" for i, score in scored if score > 0],
            "confidence": scored[0][1] if scored else 0, "confident": bool(scored and scored[0][1] >= 900),
            "control": [f"r:{scope}:{i}" for i, _ in enumerate(collection.rows)]}


def lexical(query: str, pool: list[RelevanceCandidate]) -> tuple[list[int], list[int], float, float]:
    scores = RelevanceQuery(query).score([(item.label, item.context) for item in pool])
    bm25 = sorted(range(len(pool)), key=lambda i: -scores[i].bm25)
    exact = sorted(bm25, key=lambda i: -scores[i].tier)
    b_score = scores[bm25[0]].bm25 if bm25 else 0.0
    e_score = scores[exact[0]] if exact else None
    return exact, bm25, (e_score.tier + e_score.bm25 / (1 + e_score.bm25)) if e_score else 0.0, b_score


def join_rank(head: list[int], tail: list[int]) -> list[int]:
    return list(dict.fromkeys([*head, *tail]))


def score_models(item, pool, rule, models, revision):
    query = item["query"]
    ids = [candidate["id"] for candidate in pool]
    projected = set(ids)
    candidates = [RelevanceCandidate(c["label"], c["role"], c["context"]) for c in pool]
    elements = [Element(i, c.role, c.label, c.context) for i, c in enumerate(candidates)]
    start = perf_counter()
    exact, bm25, e_conf, b_conf = lexical(query, candidates)
    lexical_ms = (perf_counter() - start) * 1000
    # In the rank replay the shared lexical gate keeps the fixed exact + BM25 order.
    # Runtime call sites still apply their own safety, projection, and response rules.
    result = {
        "native": ([i for i in rule["rank"] if i in projected], rule["confidence"]),
        "paths_or_order": ([i for i in rule["control"] if i in projected], float(bool(rule["control"]))),
        "bm25": ([ids[i] for i in bm25], b_conf),
        "exact_bm25": ([ids[i] for i in exact], e_conf),
    }
    for key, baseline in (("probe_bm25", legacy_bm25), ("probe_exact_bm25", legacy_exact)):
        ranked = baseline.rank_elements(query, elements)
        result[key] = ([ids[i] for i in ranked.ids], ranked.scores[0] if ranked.scores else 0.0)
    timings = {}
    for name, model in models.items():
        start = perf_counter()
        ranked = model.score(query, candidates, exact, revision)
        same_revision = lexical_ms + (perf_counter() - start) * 1000
        start = perf_counter()
        fresh = model.score(query, candidates, exact)
        fresh_revision = lexical_ms + (perf_counter() - start) * 1000
        top5_changed = [i for i, _ in ranked[:5]] != [i for i, _ in fresh[:5]]
        ranked = fresh
        scores = {i: s for i, s in ranked}
        top = ranked[0][1] if ranked else -2.0
        rank = join_rank([i for i, _ in ranked], exact)
        result[name] = ([ids[i] for i in rank], top)
        if rule["confident"]:
            hybrid = exact
            hybrid_confidence = 5.0 + e_conf
        else:
            hybrid = join_rank([i for i in rank if scores.get(i, -2.0) >= model.threshold], exact)
            hybrid_confidence = top
        result[f"gated_{name}"] = ([ids[i] for i in hybrid], hybrid_confidence)
        timings[name] = {
            "same_revision": same_revision, "fresh_revision": fresh_revision,
            "gated_same_revision": lexical_ms if rule["confident"] else same_revision,
            "gated_fresh_revision": lexical_ms if rule["confident"] else fresh_revision,
            "cache_top5_order_changed": top5_changed,
        }
    return result, timings


def auc(rows: list[dict], method: str) -> tuple[float | None, int]:
    samples = defaultdict(lambda: ([], []))
    for item in rows:
        if method == "paths_or_order" and item["call"] not in {"open", "rows"}:
            continue
        samples[item["call"]][not item["relevant_ids"]].append(item["rankings"][method][1])
    wins = pairs = 0
    for positives, negatives in samples.values():
        pairs += len(positives) * len(negatives)
        wins += sum((p > n) + 0.5 * (p == n) for p in positives for n in negatives)
    return (100 * wins / pairs if pairs else None), pairs


def metric(rows: list[dict], method: str) -> dict:
    if method == "paths_or_order":
        rows = [item for item in rows if item["call"] in {"open", "rows"}]
    positive = [item for item in rows if item["relevant_ids"]]
    recalls = defaultdict(float)
    rr = 0.0
    for item in positive:
        relevant = set(item["relevant_ids"])
        rank = item["rankings"][method][0]
        for k in K:
            recalls[k] += len(relevant.intersection(rank[:k])) / len(relevant)
        rr += next((1 / i for i, cid in enumerate(rank, 1) if cid in relevant), 0.0)
    n = len(positive)
    area, pairs = auc(rows, method)
    return {"positive": n, "absent": len(rows) - n, "recall5": 100 * recalls[5] / n if n else None,
            "recall10": 100 * recalls[10] / n if n else None, "mrr": 100 * rr / n if n else None,
            "abstention_auc": area, "auc_pairs": pairs}


def percentile(values: list[float]) -> dict:
    return {"n": len(values), "p50": median(values) if values else None,
            "p95": sorted(values)[math.ceil(0.95 * len(values)) - 1] if values else None}


def gate(rows: list[dict], sizes: dict, timing: dict) -> dict:
    web = [item for item in rows if item["origin"] != "probe_fixture"]
    cohorts = {
        "find_misses": [item for item in web if item["call"] == "find" and item["rule"]["status"] != "ok"],
        "paraphrase": [item for item in web if item["slice"] == "paraphrase"],
        "snapshot_over_budget": [item for item in web if item["call"] == "snapshot" and item["rule"]["over_budget"]],
        "literal": [item for item in web if item["slice"] == "literal"],
    }
    results = {}
    for cohort, group in cohorts.items():
        allowed = METHODS if cohort in {"literal", "paraphrase"} else METHODS[:1] + METHODS[2:]
        results[cohort] = {}
        for k in K:
            key = f"recall{k}"
            model = metric(group, GATE_METHOD)
            # Only compare fixed methods that cover the whole cohort.
            baselines = {m: metric(group, m)[key] for m in allowed
                         if m != "paths_or_order" or all(i["call"] in {"rows", "open"} for i in group)}
            available = {m: v for m, v in baselines.items() if v is not None}
            best = max(available, key=available.get) if available else None
            baseline = available.get(best)
            delta = model[key] - baseline if baseline is not None and model[key] is not None else None
            limit = -0.5 if cohort == "literal" else 8.0
            results[cohort][key] = {"n": model["positive"], "baseline": best, "baseline_recall": baseline,
                                    "model_recall": model[key], "delta_points": delta, "limit_points": limit,
                                    "pass": delta is not None and delta + 1e-9 >= limit}
    size = sizes.get("tuned_int8")
    p95 = timing.get("tuned_int8", {}).get("model_routed_fresh_revision", {}).get("p95")
    size_ok = size is not None and size <= 25_000_000
    latency_ok = p95 is not None and p95 <= 50
    passed = size_ok and latency_ok and all(entry["pass"] for group in results.values() for entry in group.values())
    return {"verdict": "PASS" if passed else "FAIL", "cohorts": results, "bundle_bytes": size,
            "size_pass": size_ok, "fresh_p95_ms": p95, "latency_pass": latency_ok}


def summarize(rows, methods, model_names, sizes, starts) -> dict:
    summary = {}
    for origin in ("all", "probe_public", "probe_fixture", "fresh"):
        subset = [item for item in rows if origin == "all" or origin == item["origin"]]
        summary[origin] = {}
        for call in ("all", *CALLS):
            for slice_name in ("all", *SLICES):
                group = [item for item in subset if (call == "all" or item["call"] == call)
                         and (slice_name == "all" or item["slice"] == slice_name)]
                if group:
                    summary[origin][f"{call}:{slice_name}"] = {method: metric(group, method) for method in methods}
    timing = {name: {key: percentile([i["timings"][name][key] for i in rows])
                     for key in ("same_revision", "fresh_revision", "gated_same_revision", "gated_fresh_revision")}
              | {"model_routed_fresh_revision": percentile(
                  [i["timings"][name]["fresh_revision"] for i in rows if not i["rule"]["confident"]]),
                  "cache_top5_order_changed": sum(i["timings"][name]["cache_top5_order_changed"] for i in rows),
                  "lazy_load_and_first_request": percentile(starts[name])}
              for name in model_names}
    return {"quality": summary, "timing_ms": timing, "bundle_bytes": sizes, "gate": gate(rows, sizes, timing)}


def run(args):
    if os.environ.get("TINY_GROUNDER_RELEVANCE_MODEL"):
        raise ValueError("Unset the runtime model flag before comparing rule replays.")
    items, pools = frozen_probe(args.probe)
    captures = {name: Capture(args.probe / "captures" / f"{name}.json")
                for name in sorted({item["capture"] for item in items})}
    fresh_captures = [read_json(path) for path in sorted((args.work / "captures").glob("*.json"))]
    verify_fence(items, fresh_captures)
    eval_sources = {page["page"]["page_id"]: page["source"] for page in fresh_captures if page["split"] == "eval"}
    for name in eval_sources:
        captures[name] = Capture(args.work / "captures" / f"{name}.json")
    extra, extra_pools = fresh_items(read_json(args.work / "fresh-annotations.json"), captures, eval_sources)
    if len({item["source"] for item in extra}) < 2 or set(item["call"] for item in extra) != set(CALLS):
        raise ValueError("Fresh evaluation must cover multiple pages and all four call sites.")
    items.extend(extra)
    pools.update(extra_pools)
    train, validation = load_labels(args.work / "labels")
    audit = query_overlap([row["query"] for page in train for row in page["queries"]], [item["query"] for item in items])
    write_json(args.work / "query-overlap.json", audit)
    bundle = args.work / "model"
    train_result = read_json(args.work / "training.json")
    zero_tokenizer = args.probe / "models" / "ettin.tokenizer.json"
    configs = {
        "zero_fp32": (args.probe / "models" / "ettin.fp32.onnx", zero_tokenizer),
        "zero_int8": (args.probe / "models" / "ettin.int8.onnx", zero_tokenizer),
        "tuned_fp32": (bundle / "model.fp32.onnx", bundle / "tokenizer.json"),
        "tuned_int8": (bundle / "model.int8.onnx", bundle / "tokenizer.json"),
    }
    models = {}
    sizes = {}
    starts = {}
    for name, (path, tokenizer) in configs.items():
        if name.startswith("zero"):
            threshold = calibrate(path, tokenizer, validation)["threshold"]
        else:
            threshold = train_result["exports"][name.removeprefix("tuned_")]["threshold"]
        starts[name] = []
        sample = sorted(pools.values(), key=len)[len(pools) // 2][:RELEVANCE_TOP_K]
        for _ in range(10):
            start = perf_counter()
            model = RelevanceEncoder(path, tokenizer, threshold)
            model.score("show the settings for this page",
                        [RelevanceCandidate(c["label"], c["role"], c["context"]) for c in sample],
                        list(range(len(sample))))
            starts[name].append((perf_counter() - start) * 1000)
        models[name] = model
        sizes[name] = path.stat().st_size + tokenizer.stat().st_size
    sizes["tuned_int8"] += (bundle / "relevance.json").stat().st_size
    by_pool = {name: {candidate["id"]: candidate for candidate in pool} for name, pool in pools.items()}
    rows = []
    for item in sorted(items, key=lambda entry: entry["capture"]):
        pool = [by_pool[item["pool"]][cid] for cid in item["candidate_ids"]]
        rule = rule_replay(captures[item["capture"]], item)
        rankings, timing = score_models(item, pool, rule, models, (item["capture"], 1))
        rows.append({**item, "rule": rule, "rankings": rankings, "timings": timing})
    result = summarize(rows, [*METHODS, *models, *(f"gated_{name}" for name in models)], models, sizes, starts)
    result["data"] = {
        "items": dict(Counter(item["origin"] for item in items)), "fresh_annotations_sha256": digest(args.work / "fresh-annotations.json"),
        "train": {p["site"]: sum(len(q["queries"]) for q in train if q["site"] == p["site"]) for p in train},
        "validation": {p["site"]: sum(len(q["queries"]) for q in validation if q["site"] == p["site"]) for p in validation},
        "query_overlap": {key: value for key, value in audit.items() if key != "matches"},
    }
    write_json(args.work / "results.json", result)
    print(json.dumps(result["gate"], indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=Path("runs/relevance-finetune"))
    parser.add_argument("--probe", type=Path, default=Path("runs/relevance-probe"))
    run(parser.parse_args())


if __name__ == "__main__":
    main()
