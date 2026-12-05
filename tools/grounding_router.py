"""Runtime-signal routers over rules-strongest and FP32 Ettin rerank50 rankings."""

from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import numpy as np

from grounder.features import content_tokens, query_tokens
from grounder.ranking import Ranked
from tools.grounding_gate import (
    BOOTSTRAP_ROUNDS,
    BOOTSTRAP_SEED,
    GROUNDING_DIR,
    RERANK_K,
    REPO,
    TorchCrossEncoder,
    bypass_rank,
    candidate_passage,
    candidates_from_page,
    clustered_paired_bootstrap,
    examples_candidates,
    finish_model_rank,
    label_ambiguity,
    load_fresh_dataset,
    load_regression_dataset,
    model_query,
    rank_bm25,
    rank_rules,
    summarize_rows,
    unique_exact_match,
    zero_overlap,
)

DATASET_NAMES = ("webarena-fresh-dev", "guirilla-regression", "heldout-regression", "mac-regression")
TAU_GRID = (0.2, 0.34, 0.5, 0.67, 0.8)
LAMBDA_GRID = (0.02, 0.05, 0.1, 0.2, 0.34, 0.5, 0.67, 0.8, 1.0)
CACHE_VERSION = 1
LATENCY_SIZES = (25, 100, 500, 2000)


def load_dataset(name: str, root: Path = REPO, out_dir: Path = GROUNDING_DIR):
    if name == "webarena-fresh-dev":
        return load_fresh_dataset(root, out_dir)
    return load_regression_dataset(name, root)


def ordered_ranked(ids: Sequence[int]) -> Ranked:
    return Ranked(list(ids), [float(len(ids) - i) for i in range(len(ids))], 0.0)


def hit_rank(ids: Sequence[int], positives: set[int]) -> int | None:
    return next((i + 1 for i, eid in enumerate(ids) if eid in positives), None)


def coverage_share(query: str, text: str) -> float:
    q_tokens = query_tokens(query)
    if not q_tokens:
        return 0.0
    return len(q_tokens & content_tokens(text)) / len(q_tokens)


def bm25_top_margin(scores: Sequence[float]) -> float:
    if not scores:
        return 0.0
    top = float(scores[0])
    if top <= 0:
        return 0.0
    second = float(scores[1]) if len(scores) > 1 else 0.0
    return max(0.0, min(1.0, (top - second) / max(abs(top), 1e-12)))


def cache_path(out_dir: Path, dataset_name: str) -> Path:
    return out_dir / f"router-cache-{dataset_name}.json.gz"


def build_cache_rows(dataset, scorer) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    plans: list[dict[str, Any]] = []
    pair_texts: list[tuple[str, str]] = []
    exact_bypasses = 0
    for example_index, example in enumerate(dataset.examples):
        candidates = examples_candidates(dataset, example)
        query = example.formatted_query
        rules = rank_rules(query, candidates)
        bm25 = rank_bm25(query, candidates)
        by_id = {c.id: i for i, c in enumerate(candidates)}
        top_rules_position = by_id.get(rules.ids[0], 0) if rules.ids else 0
        top_candidate = candidates[top_rules_position] if candidates else None
        exact_position = unique_exact_match(query, candidates)
        row: dict[str, Any] = {
            "example_id": example.id,
            "family": example.family or example.page_id,
            "candidate_count": len(candidates),
            "unique_exact": exact_position is not None,
            "coverage_label": coverage_share(query, top_candidate.label) if top_candidate else 0.0,
            "coverage_label_context": coverage_share(query, f"{top_candidate.label} {top_candidate.context}") if top_candidate else 0.0,
            "bm25_margin": bm25_top_margin(bm25.scores),
            "rules_ids": list(rules.ids),
            "rules_scores": [float(x) for x in rules.scores],
            "bm25_ids": list(bm25.ids),
            "bm25_scores": [float(x) for x in bm25.scores],
            "ettin_ids": [],
            "ettin_score_ids": [],
            "ettin_scores": [],
            "model_scored": False,
        }
        if exact_position is not None:
            ettin = bypass_rank(query, candidates, exact_position)
            row["ettin_ids"] = list(ettin.ids)
            exact_bypasses += 1
        elif not candidates:
            row["ettin_ids"] = []
        else:
            selected_positions = [by_id[eid] for eid in bm25.ids[:RERANK_K] if eid in by_id]
            start = len(pair_texts)
            pair_texts.extend((model_query(example), candidate_passage(candidates[pos])) for pos in selected_positions)
            row["model_scored"] = bool(selected_positions)
            plans.append({
                "row": row,
                "candidates": candidates,
                "bm25": bm25,
                "selected_positions": selected_positions,
                "start": start,
                "count": len(selected_positions),
            })
        rows.append(row)
    scores = scorer.score_pairs(pair_texts) if pair_texts else np.array([])
    for plan in plans:
        start, count = plan["start"], plan["count"]
        selected_scores = scores[start:start + count]
        ettin = finish_model_rank(plan["candidates"], plan["selected_positions"], selected_scores, plan["bm25"])
        row = plan["row"]
        row["ettin_ids"] = list(ettin.ids)
        selected_ids = [plan["candidates"][pos].id for pos in plan["selected_positions"]]
        row["ettin_score_ids"] = selected_ids
        row["ettin_scores"] = [float(x) for x in selected_scores]
    info = {
        "examples": len(rows),
        "exact_bypasses": exact_bypasses,
        "model_scored": sum(bool(r["model_scored"]) for r in rows),
        "candidate_pairs_scored": len(pair_texts),
    }
    return rows, info


def write_cache(path: Path, dataset, rows: list[dict[str, Any]], info: dict[str, Any], model_dir: Path) -> None:
    payload = {
        "version": CACHE_VERSION,
        "dataset": dataset.name,
        "model_dir": str(model_dir),
        "rerank_k": RERANK_K,
        "created_at": datetime.now(UTC).isoformat(),
        "info": info,
        "rows": rows,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("wb", delete=False, dir=path.parent, prefix=path.name, suffix=".tmp") as handle:
        tmp = Path(handle.name)
    with gzip.open(tmp, "wt", encoding="utf-8") as handle:
        json.dump(payload, handle, separators=(",", ":"))
    tmp.replace(path)


def read_cache(path: Path) -> dict[str, Any]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    if payload.get("version") != CACHE_VERSION:
        raise ValueError(f"unsupported router cache version in {path}")
    return payload


def build_caches(out_dir: Path = GROUNDING_DIR, datasets: Sequence[str] = DATASET_NAMES,
                 model_dir: Path = REPO / "runs/ettin/e17", force: bool = False) -> dict[str, dict[str, Any]]:
    missing = [name for name in datasets if force or not cache_path(out_dir, name).exists()]
    loaded: dict[str, dict[str, Any]] = {}
    for name in datasets:
        path = cache_path(out_dir, name)
        if name not in missing:
            loaded[name] = read_cache(path)
    if missing:
        scorer = TorchCrossEncoder(model_dir, quantized=False, threads=1)
        for name in missing:
            dataset = load_dataset(name, out_dir=out_dir)
            rows, info = build_cache_rows(dataset, scorer)
            path = cache_path(out_dir, name)
            write_cache(path, dataset, rows, info, model_dir)
            print(f"{name}: cache wrote {len(rows)} rows, scored {info['candidate_pairs_scored']} pairs", file=sys.stderr)
            loaded[name] = read_cache(path)
    return loaded


def merge_shortlist(rules_ids: Sequence[int], ettin_ids: Sequence[int], rules_keep: int, ettin_keep: int) -> list[int]:
    top: list[int] = []
    seen: set[int] = set()

    def add(eid: int) -> bool:
        if eid in seen:
            return False
        seen.add(eid)
        top.append(eid)
        return True

    for eid in rules_ids[:rules_keep]:
        add(eid)
    wanted = rules_keep + ettin_keep
    for eid in ettin_ids:
        if len(top) >= wanted:
            break
        add(eid)
    rest: list[int] = []
    rest_seen = set(top)
    for eid in [*rules_ids, *ettin_ids]:
        if eid not in rest_seen:
            rest_seen.add(eid)
            rest.append(eid)
    return [*top, *rest]


def r1_decision(row: dict[str, Any], tau: float, signal: str) -> bool:
    """True when R1 invokes Ettin; false when it keeps the rules ranking."""
    if row["unique_exact"]:
        return False
    return float(row[signal]) < tau


def route_r1_ids(row: dict[str, Any], tau: float, signal: str) -> list[int]:
    return list(row["ettin_ids"] if r1_decision(row, tau, signal) else row["rules_ids"])


def z_normalise(values: Sequence[float]) -> np.ndarray:
    x = np.asarray(values, dtype=float)
    if not len(x):
        return x
    scale = float(x.std())
    if scale <= 1e-12:
        return np.zeros_like(x)
    return (x - float(x.mean())) / scale


def blend_ids(row: dict[str, Any], lam: float, lexical: str) -> list[int]:
    ids = list(row[f"{lexical}_ids"])
    if not row["ettin_score_ids"]:
        return ids
    score_by_id = dict(zip(row[f"{lexical}_ids"], row[f"{lexical}_scores"]))
    z_by_id = dict(zip(ids, z_normalise([score_by_id.get(eid, 0.0) for eid in ids])))
    model_score = dict(zip(row["ettin_score_ids"], row["ettin_scores"]))
    selected = [eid for eid in row["ettin_score_ids"] if eid in z_by_id]
    lexical_position = {eid: i for i, eid in enumerate(ids)}
    selected.sort(key=lambda eid: (-(z_by_id[eid] + lam * model_score[eid]), lexical_position[eid]))
    selected_set = set(selected)
    return [*selected, *[eid for eid in ids if eid not in selected_set]]


def evaluation_meta(dataset) -> list[dict[str, Any]]:
    metas = []
    for example in dataset.examples:
        candidates = examples_candidates(dataset, example)
        target_label = example.target_label
        if not target_label and example.target_id is not None:
            target = next((c for c in candidates if c.id == example.target_id), None)
            target_label = target.label if target else ""
        metas.append({
            "id": example.id,
            "family": example.family or example.page_id,
            "positives": example.positives,
            "unmappable": example.unmappable,
            "absent": example.kind == "null",
            "zero_overlap": zero_overlap(example.query, target_label) if target_label else None,
            "ambiguous_label": example.ambiguous_label
            if example.ambiguous_label is not None else label_ambiguity(candidates, target_label),
        })
    return metas


def rows_for_ids(metas: Sequence[dict[str, Any]], ids_list: Sequence[Sequence[int]]) -> list[dict[str, Any]]:
    rows = []
    for meta, ids in zip(metas, ids_list, strict=True):
        rank = hit_rank(ids, meta["positives"])
        rows.append({
            "id": meta["id"],
            "family": meta["family"],
            "rank": rank,
            "top1": rank == 1,
            "top3": rank is not None and rank <= 3,
            "unmappable": meta["unmappable"],
            "absent": meta["absent"],
            "zero_overlap": meta["zero_overlap"],
            "ambiguous_label": meta["ambiguous_label"],
            "false_positive": bool(ids) if meta["absent"] else False,
        })
    return rows


def eval_ids(metas: Sequence[dict[str, Any]], ids_list: Sequence[Sequence[int]]) -> dict[str, Any]:
    rows = rows_for_ids(metas, ids_list)
    return {"summary": summarize_rows(rows), "rows": rows}


def prepare_truth(cache_rows: Sequence[dict[str, Any]], metas: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    truth = []
    for row, meta in zip(cache_rows, metas, strict=True):
        if row["example_id"] != meta["id"]:
            raise ValueError(f"cache/example order mismatch: {row['example_id']} != {meta['id']}")
        positives = meta["positives"]
        truth.append({
            "absent": meta["absent"],
            "rules_hit": hit_rank(row["rules_ids"], positives),
            "ettin_hit": hit_rank(row["ettin_ids"], positives),
            "positives": positives,
        })
    return truth


def hit_metrics(hits: Sequence[int | None], absent: Sequence[bool]) -> tuple[float, float]:
    scored = [hit for hit, is_absent in zip(hits, absent, strict=True) if not is_absent]
    if not scored:
        return 0.0, 0.0
    top1 = sum(hit == 1 for hit in scored) / len(scored)
    top3 = sum(hit is not None and hit <= 3 for hit in scored) / len(scored)
    return top1, top3


def make_family_folds(rows: Sequence[dict[str, Any]], n_folds: int = 5) -> tuple[dict[str, int], list[list[str]]]:
    counts = Counter(row["family"] for row in rows)
    families = sorted(counts, key=lambda family: (-counts[family], family))
    k = max(1, min(n_folds, len(families)))
    fold_sizes = [0] * k
    fold_families: list[list[str]] = [[] for _ in range(k)]
    assignment = {}
    for family in families:
        fold = min(range(k), key=lambda i: (fold_sizes[i], i))
        assignment[family] = fold
        fold_sizes[fold] += counts[family]
        fold_families[fold].append(family)
    return assignment, fold_families


def select_r1_tau(rows: Sequence[dict[str, Any]], truth: Sequence[dict[str, Any]], indices: Sequence[int],
                  signal: str, grid: Sequence[float] = TAU_GRID) -> dict[str, Any]:
    best: dict[str, Any] | None = None
    for tau in grid:
        hits = []
        absent = []
        invoked = 0
        for i in indices:
            use_model = r1_decision(rows[i], tau, signal)
            invoked += bool(use_model)
            hits.append(truth[i]["ettin_hit"] if use_model else truth[i]["rules_hit"])
            absent.append(truth[i]["absent"])
        top1, top3 = hit_metrics(hits, absent)
        invocation = invoked / max(1, len(indices))
        result = {"tau": tau, "top1": top1, "top3": top3, "invocation_fraction": invocation}
        key = (round(top3, 12), round(top1, 12), -invocation, -tau)
        if best is None or key > best["key"]:
            best = {**result, "key": key}
    assert best is not None
    return {k: v for k, v in best.items() if k != "key"}


def cv_r1(rows: Sequence[dict[str, Any]], truth: Sequence[dict[str, Any]], signal: str,
          grid: Sequence[float] = TAU_GRID, n_folds: int = 5) -> dict[str, Any]:
    assignment, fold_families = make_family_folds(rows, n_folds)
    fold_ids = sorted(set(assignment.values()))
    indices_by_fold = {fold: [i for i, row in enumerate(rows) if assignment[row["family"]] == fold] for fold in fold_ids}
    chosen_ids: list[list[int] | None] = [None] * len(rows)
    invoked = [False] * len(rows)
    folds = []
    for fold in fold_ids:
        test_indices = indices_by_fold[fold]
        train_indices = [i for other, part in indices_by_fold.items() if other != fold for i in part]
        selection = select_r1_tau(rows, truth, train_indices, signal, grid)
        tau = selection["tau"]
        for i in test_indices:
            use_model = r1_decision(rows[i], tau, signal)
            chosen_ids[i] = route_r1_ids(rows[i], tau, signal)
            invoked[i] = use_model
        hits = [truth[i]["ettin_hit"] if r1_decision(rows[i], tau, signal) else truth[i]["rules_hit"] for i in test_indices]
        absent = [truth[i]["absent"] for i in test_indices]
        top1, top3 = hit_metrics(hits, absent)
        folds.append({
            "fold": fold,
            "families": fold_families[fold],
            "test_n": len(test_indices),
            "chosen_on_train": selection,
            "test_top1": top1,
            "test_top3": top3,
        })
    assert all(ids is not None for ids in chosen_ids)
    final = select_r1_tau(rows, truth, list(range(len(rows))), signal, grid)
    return {
        "ids": [ids for ids in chosen_ids if ids is not None],
        "invoked": invoked,
        "invocation_fraction": sum(invoked) / max(1, len(invoked)),
        "folds": folds,
        "final_tau": final["tau"],
        "final_selection": final,
    }


def select_blend_lambda(rows: Sequence[dict[str, Any]], truth: Sequence[dict[str, Any]], indices: Sequence[int],
                        lexical: str, grid: Sequence[float] = LAMBDA_GRID) -> dict[str, Any]:
    best: dict[str, Any] | None = None
    for lam in grid:
        hits = []
        absent = []
        for i in indices:
            hits.append(hit_rank(blend_ids(rows[i], lam, lexical), truth[i]["positives"]))
            absent.append(truth[i]["absent"])
        top1, top3 = hit_metrics(hits, absent)
        invocation = sum(bool(rows[i]["model_scored"]) for i in indices) / max(1, len(indices))
        result = {"lambda": lam, "top1": top1, "top3": top3, "invocation_fraction": invocation}
        key = (round(top3, 12), round(top1, 12), -invocation, -lam)
        if best is None or key > best["key"]:
            best = {**result, "key": key}
    assert best is not None
    return {k: v for k, v in best.items() if k != "key"}


def cv_blend(rows: Sequence[dict[str, Any]], truth: Sequence[dict[str, Any]], lexical: str,
             grid: Sequence[float] = LAMBDA_GRID, n_folds: int = 5) -> dict[str, Any]:
    assignment, fold_families = make_family_folds(rows, n_folds)
    fold_ids = sorted(set(assignment.values()))
    indices_by_fold = {fold: [i for i, row in enumerate(rows) if assignment[row["family"]] == fold] for fold in fold_ids}
    chosen_ids: list[list[int] | None] = [None] * len(rows)
    invoked = [bool(row["model_scored"]) for row in rows]
    folds = []
    for fold in fold_ids:
        test_indices = indices_by_fold[fold]
        train_indices = [i for other, part in indices_by_fold.items() if other != fold for i in part]
        selection = select_blend_lambda(rows, truth, train_indices, lexical, grid)
        lam = selection["lambda"]
        for i in test_indices:
            chosen_ids[i] = blend_ids(rows[i], lam, lexical)
        hits = [hit_rank(blend_ids(rows[i], lam, lexical), truth[i]["positives"]) for i in test_indices]
        absent = [truth[i]["absent"] for i in test_indices]
        top1, top3 = hit_metrics(hits, absent)
        folds.append({
            "fold": fold,
            "families": fold_families[fold],
            "test_n": len(test_indices),
            "chosen_on_train": selection,
            "test_top1": top1,
            "test_top3": top3,
        })
    assert all(ids is not None for ids in chosen_ids)
    final = select_blend_lambda(rows, truth, list(range(len(rows))), lexical, grid)
    return {
        "ids": [ids for ids in chosen_ids if ids is not None],
        "invoked": invoked,
        "invocation_fraction": sum(invoked) / max(1, len(invoked)),
        "folds": folds,
        "final_lambda": final["lambda"],
        "final_selection": final,
    }


def latency_tables(latency: dict[str, Any]) -> dict[str, dict[int, float]]:
    tables: dict[str, dict[int, float]] = {"rules-strongest": {}, "ettin-rerank50": {}}
    for row in latency.get("rows", []):
        if row.get("threads") != 1 or row.get("policy") not in tables:
            continue
        tables[row["policy"]][int(row["candidates"])] = float(row["p95_ms"])
    return tables


def latency_size(candidate_count: int) -> int:
    for size in LATENCY_SIZES:
        if candidate_count <= size:
            return size
    return LATENCY_SIZES[-1]


def estimate_latency(rows: Sequence[dict[str, Any]], invoked: Sequence[bool], latency: dict[str, Any]) -> dict[str, float]:
    tables = latency_tables(latency)
    estimates = []
    for row, use_model in zip(rows, invoked, strict=True):
        size = latency_size(int(row["candidate_count"]))
        estimate = tables["rules-strongest"].get(size, 0.0)
        if use_model:
            estimate += tables["ettin-rerank50"].get(size, 0.0)
        estimates.append(estimate)
    return {
        "ettin_fraction": sum(bool(x) for x in invoked) / max(1, len(invoked)),
        "p50_ms": float(np.percentile(estimates, 50)) if estimates else 0.0,
        "p95_ms": float(np.percentile(estimates, 95)) if estimates else 0.0,
        "max_ms": max(estimates, default=0.0),
    }


def compact_summary(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "valid_n": summary.get("valid_n", summary["n"]),
        "top1": summary["top1"],
        "top3": summary["top3"],
        "zero_overlap": summary["zero_overlap"],
        "ambiguous_label": summary["ambiguous_label"],
        "shared_overlap": summary["shared_overlap"],
        "target_available": summary.get("target_available", 1.0),
        "unmappable": summary["unmappable"],
    }


def bootstrap_delta(policy_rows: Sequence[dict[str, Any]], baseline_rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return clustered_paired_bootstrap(
        policy_rows, baseline_rows, "top3", rounds=BOOTSTRAP_ROUNDS, seed=BOOTSTRAP_SEED
    )


def evaluate_router_set(caches: dict[str, dict[str, Any]], latency: dict[str, Any],
                        out_dir: Path = GROUNDING_DIR) -> dict[str, Any]:
    datasets = {name: load_dataset(name, out_dir=out_dir) for name in caches}
    metas = {name: evaluation_meta(dataset) for name, dataset in datasets.items()}
    truths = {name: prepare_truth(caches[name]["rows"], metas[name]) for name in caches}

    fresh_rows = caches["webarena-fresh-dev"]["rows"]
    fresh_truth = truths["webarena-fresh-dev"]
    r1_signals = {
        "coverage": "coverage_label_context",
        "label-coverage": "coverage_label",
        "bm25-margin": "bm25_margin",
    }
    cv: dict[str, Any] = {"r1": {}, "r3": {}}
    for name, signal in r1_signals.items():
        cv["r1"][name] = cv_r1(fresh_rows, fresh_truth, signal)
    for lexical in ("rules", "bm25"):
        cv["r3"][lexical] = cv_blend(fresh_rows, fresh_truth, lexical)

    result: dict[str, Any] = {
        "created_at": datetime.now(UTC).isoformat(),
        "method": {
            "datasets": list(caches),
            "tau_grid": list(TAU_GRID),
            "lambda_grid": list(LAMBDA_GRID),
            "cv": "5 family-grouped folds; families assigned greedily by descending size; parameter chosen on train folds only",
            "tie_break": "top-3, then top-1, then lower Ettin invocation fraction, then lower parameter value",
            "latency": "per-example candidate count is rounded up to the existing 25/100/500/2000 benchmark; rules p95 is always included and FP32 Ettin rerank50 p95 is added only for routed calls",
        },
        "cv": cv,
        "datasets": {},
        "gate": {},
    }

    for dataset_name, dataset in datasets.items():
        rows = caches[dataset_name]["rows"]
        meta = metas[dataset_name]
        baseline_evals = {
            "rules-strongest": eval_ids(meta, [row["rules_ids"] for row in rows]),
            "bm25": eval_ids(meta, [row["bm25_ids"] for row in rows]),
            "ettin-rerank50": eval_ids(meta, [row["ettin_ids"] for row in rows]),
        }
        baseline_rows = baseline_evals["rules-strongest"]["rows"]
        routers: dict[str, Any] = {}

        def add_router(name: str, ids_list: Sequence[Sequence[int]], invoked: Sequence[bool], **extra: Any) -> None:
            evaluated = eval_ids(meta, ids_list)
            boot = bootstrap_delta(evaluated["rows"], baseline_rows)
            lat = estimate_latency(rows, invoked, latency)
            routers[name] = {
                "summary": compact_summary(evaluated["summary"]),
                "bootstrap_vs_rules_top3": boot,
                "latency": lat,
                **extra,
            }

        for signal_name, signal in r1_signals.items():
            if dataset_name == "webarena-fresh-dev":
                selected = cv["r1"][signal_name]
                ids_list = selected["ids"]
                invoked = selected["invoked"]
                parameter = {"mode": "family-cv-honest", "final_tau": selected["final_tau"]}
            else:
                tau = cv["r1"][signal_name]["final_tau"]
                ids_list = [route_r1_ids(row, tau, signal) for row in rows]
                invoked = [r1_decision(row, tau, signal) for row in rows]
                parameter = {"mode": "frozen-full-fresh-dev-tau", "tau": tau}
            add_router(f"r1-{signal_name}", ids_list, invoked, parameter=parameter)

        for name, rules_keep, ettin_keep in (
            ("r2-rules2-ettin1", 2, 1),
            ("r2-rules1-ettin2", 1, 2),
        ):
            ids_list = [merge_shortlist(row["rules_ids"], row["ettin_ids"], rules_keep, ettin_keep) for row in rows]
            invoked = [bool(row["model_scored"]) for row in rows]
            add_router(name, ids_list, invoked, parameter={"rules_keep": rules_keep, "ettin_keep": ettin_keep})

        for lexical in ("rules", "bm25"):
            if dataset_name == "webarena-fresh-dev":
                selected = cv["r3"][lexical]
                ids_list = selected["ids"]
                parameter = {"mode": "family-cv-honest", "final_lambda": selected["final_lambda"], "lexical": lexical}
            else:
                lam = cv["r3"][lexical]["final_lambda"]
                ids_list = [blend_ids(row, lam, lexical) for row in rows]
                parameter = {"mode": "frozen-full-fresh-dev-lambda", "lambda": lam, "lexical": lexical}
            invoked = [bool(row["model_scored"]) for row in rows]
            add_router(f"r3-{lexical}-blend", ids_list, invoked, parameter=parameter)

        sweeps: dict[str, Any] = {"r1": {}, "r3": {}}
        for signal_name, signal in r1_signals.items():
            tau_rows = {}
            for tau in TAU_GRID:
                ids_list = [route_r1_ids(row, tau, signal) for row in rows]
                invoked = [r1_decision(row, tau, signal) for row in rows]
                evaluated = eval_ids(meta, ids_list)
                tau_rows[str(tau)] = {
                    "summary": compact_summary(evaluated["summary"]),
                    "latency": estimate_latency(rows, invoked, latency),
                }
            sweeps["r1"][signal_name] = tau_rows
        for lexical in ("rules", "bm25"):
            lambda_rows = {}
            for lam in LAMBDA_GRID:
                ids_list = [blend_ids(row, lam, lexical) for row in rows]
                invoked = [bool(row["model_scored"]) for row in rows]
                evaluated = eval_ids(meta, ids_list)
                lambda_rows[str(lam)] = {
                    "summary": compact_summary(evaluated["summary"]),
                    "latency": estimate_latency(rows, invoked, latency),
                }
            sweeps["r3"][lexical] = lambda_rows

        result["datasets"][dataset_name] = {
            "platform": dataset.platform,
            "provenance": dataset.provenance,
            "baselines": {name: compact_summary(value["summary"]) for name, value in baseline_evals.items()},
            "routers": routers,
            "sweeps": sweeps,
        }

    fresh = result["datasets"]["webarena-fresh-dev"]
    gate_rows = {}
    for name, router in fresh["routers"].items():
        delta = router["bootstrap_vs_rules_top3"]["delta"]
        p95 = router["latency"]["p95_ms"]
        gate_rows[name] = {
            "top3_delta": delta,
            "ci_low": router["bootstrap_vs_rules_top3"]["ci_low"],
            "ci_high": router["bootstrap_vs_rules_top3"]["ci_high"],
            "accuracy_pass": delta >= 0.05,
            "latency_p95_ms": p95,
            "latency_pass": p95 <= 50.0,
            "gate_pass": delta >= 0.05 and p95 <= 50.0,
            "no_regression_pass": delta >= -0.01,
            "zero_overlap_top3": router["summary"]["zero_overlap"]["top3"],
            "shared_overlap_top3": router["summary"]["shared_overlap"]["top3"],
            "ettin_fraction": router["latency"]["ettin_fraction"],
        }
    result["gate"] = {
        "accuracy_threshold": 0.05,
        "latency_threshold_ms": 50.0,
        "no_regression_threshold": -0.01,
        "routers": gate_rows,
        "any_gate_pass": any(row["gate_pass"] for row in gate_rows.values()),
        "any_no_regression_pass": any(row["no_regression_pass"] for row in gate_rows.values()),
    }
    result["cv"] = {
        section: {
            name: {key: value for key, value in data.items() if key not in {"ids", "invoked"}}
            for name, data in section_data.items()
        }
        for section, section_data in cv.items()
    }
    return result


def pct(value: float) -> str:
    return f"{100 * value:.1f}"


def point(value: float) -> str:
    return f"{100 * value:+.1f}"


def render_markdown(result: dict[str, Any]) -> str:
    lines = [
        "# Runtime-signal grounding routers",
        "",
        "Routers use only information available at runtime: the query, candidate text/context, lexical rankings, lexical score margins, and whether a unique exact match exists. Target labels and overlap/ambiguity slice membership are used only for evaluation, never for routing.",
        "",
        "R1 `coverage` is the share of query content tokens covered by the rules top candidate's label plus context; `label-coverage` and the normalized BM25 top-score margin are ablations. R3 z-normalizes the rules or BM25 scores within each page and blends them with Ettin logits only for the BM25 top-50 candidates that the runtime reranker scores.",
        "",
        "Ettin is the FP32 torch rerank50 policy from the grounding gate. The latency estimate is conservative: candidate counts are rounded up to the existing benchmark sizes, the rules p95 is always included, and the Ettin rerank50 p95 is added only when the router invokes Ettin.",
        "",
        "## Gate and no-regression verdicts",
        "",
        "| router | fresh-dev top-3 delta vs rules | 95% CI | Ettin fraction | est. p95 ms | gate (+5 pts and <=50 ms) | no-regression (>= -1 pt) |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for name, row in sorted(result["gate"]["routers"].items()):
        lines.append(
            f"| {name} | {point(row['top3_delta'])} | [{point(row['ci_low'])}, {point(row['ci_high'])}] | "
            f"{pct(row['ettin_fraction'])}% | {row['latency_p95_ms']:.1f} | {'PASS' if row['gate_pass'] else 'FAIL'} | "
            f"{'PASS' if row['no_regression_pass'] else 'FAIL'} |"
        )
    best = max(result["gate"]["routers"].items(), key=lambda item: item[1]["top3_delta"])
    lines += [
        "",
        f"Best fresh-dev point delta: **{best[0]}** at {point(best[1]['top3_delta'])} points. "
        f"Overall gate: **{'PASS' if result['gate']['any_gate_pass'] else 'FAIL'}**. "
        f"No-regression: **{'PASS' if result['gate']['any_no_regression_pass'] else 'FAIL'}** for at least one router.",
    ]
    fresh_rules = result["datasets"]["webarena-fresh-dev"]["baselines"]["rules-strongest"]
    r1cov = result["gate"]["routers"].get("r1-coverage", {})
    lines += [
        "",
        f"Fresh-dev slice context: rules-strongest top-3 is {pct(fresh_rules['zero_overlap']['top3'])}% on zero-overlap "
        f"and {pct(fresh_rules['shared_overlap']['top3'])}% on shared-overlap queries. For {best[0]}, those numbers are "
        f"{pct(best[1]['zero_overlap_top3'])}% and {pct(best[1]['shared_overlap_top3'])}%.",
        "",
        "No router literally ties rules on shared-overlap queries while winning zero-overlap. "
        f"r1-coverage comes closest on the zero-overlap side: {pct(r1cov.get('zero_overlap_top3', 0.0))}% versus "
        f"{pct(fresh_rules['zero_overlap']['top3'])}% for rules, but shared-overlap falls to "
        f"{pct(r1cov.get('shared_overlap_top3', 0.0))}% from {pct(fresh_rules['shared_overlap']['top3'])}%. "
        f"The no-regression survivor, {best[0]}, is much closer on shared-overlap "
        f"({pct(best[1]['shared_overlap_top3'])}%) but gains only to {pct(best[1]['zero_overlap_top3'])}% on zero-overlap.",
        "",
        "The selected R1 tau and the R3 rules-blend lambda are at the lower edge of their grids on fresh dev. Within the tested grid, family CV therefore prefers keeping more traffic on rules; it does not show that a value below the grid would help.",
        "",
        "## Family-grouped CV choices",
        "",
        "CV-honest fresh-dev metrics use the parameter chosen on the other four family folds. Regression-set metrics use the final parameter selected on all fresh-dev families.",
        "",
        "| router | final parameter | fold choices |",
        "|---|---:|---|",
    ]
    for signal, data in sorted(result["cv"]["r1"].items()):
        choices = ",".join(str(fold["chosen_on_train"]["tau"]) for fold in data["folds"])
        lines.append(f"| r1-{signal} | tau={data['final_tau']} | {choices} |")
    for lexical, data in sorted(result["cv"]["r3"].items()):
        choices = ",".join(str(fold["chosen_on_train"]["lambda"]) for fold in data["folds"])
        lines.append(f"| r3-{lexical}-blend | lambda={data['final_lambda']} | {choices} |")

    lines += [
        "",
        "## Main router metrics",
        "",
    ]
    for dataset_name, dataset in result["datasets"].items():
        lines += [
            f"### {dataset_name}",
            "",
            "| policy | top-1 % | top-3 % | zero-overlap n/top-3 % | ambiguous n/top-3 % | delta vs rules, pts [95% CI] | Ettin % | est. p95 ms |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for baseline_name, summary in sorted(dataset["baselines"].items()):
            zero = summary["zero_overlap"]
            ambiguous = summary["ambiguous_label"]
            lines.append(
                f"| {baseline_name} | {pct(summary['top1'])} | {pct(summary['top3'])} | "
                f"{zero['n']}/{pct(zero['top3'])} | {ambiguous['n']}/{pct(ambiguous['top3'])} | — | — | — |"
            )
        for router_name, router in sorted(dataset["routers"].items()):
            summary = router["summary"]
            zero = summary["zero_overlap"]
            ambiguous = summary["ambiguous_label"]
            boot = router["bootstrap_vs_rules_top3"]
            lat = router["latency"]
            lines.append(
                f"| {router_name} | {pct(summary['top1'])} | {pct(summary['top3'])} | "
                f"{zero['n']}/{pct(zero['top3'])} | {ambiguous['n']}/{pct(ambiguous['top3'])} | "
                f"{point(boot['delta'])} [{point(boot['ci_low'])}, {point(boot['ci_high'])}] | "
                f"{pct(lat['ettin_fraction'])}% | {lat['p95_ms']:.1f} |"
            )
        lines.append("")

    lines += [
        "## R1 fixed-tau transparency",
        "",
        "Fresh-dev rows here are fixed constants for transparency; the gate table above uses the CV-honest fold-specific routing.",
        "",
        "| dataset | signal | tau | top-1 % | top-3 % | zero-overlap top-3 % | ambiguous top-3 % | Ettin % | est. p95 ms |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for dataset_name, dataset in result["datasets"].items():
        for signal, tau_rows in sorted(dataset["sweeps"]["r1"].items()):
            for tau, row in sorted(tau_rows.items(), key=lambda item: float(item[0])):
                summary = row["summary"]
                lat = row["latency"]
                lines.append(
                    f"| {dataset_name} | {signal} | {tau} | {pct(summary['top1'])} | {pct(summary['top3'])} | "
                    f"{pct(summary['zero_overlap']['top3'])} | {pct(summary['ambiguous_label']['top3'])} | "
                    f"{pct(lat['ettin_fraction'])}% | {lat['p95_ms']:.1f} |"
                )
    lines += [
        "",
        "## R3 fixed-lambda transparency",
        "",
        "| dataset | lexical score | lambda | top-1 % | top-3 % | zero-overlap top-3 % | ambiguous top-3 % | Ettin % | est. p95 ms |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for dataset_name, dataset in result["datasets"].items():
        for lexical, lambda_rows in sorted(dataset["sweeps"]["r3"].items()):
            for lam, row in sorted(lambda_rows.items(), key=lambda item: float(item[0])):
                summary = row["summary"]
                lat = row["latency"]
                lines.append(
                    f"| {dataset_name} | {lexical} | {lam} | {pct(summary['top1'])} | {pct(summary['top3'])} | "
                    f"{pct(summary['zero_overlap']['top3'])} | {pct(summary['ambiguous_label']['top3'])} | "
                    f"{pct(lat['ettin_fraction'])}% | {lat['p95_ms']:.1f} |"
                )
    lines += [
        "",
        "Machine-readable details, including fold families and every fixed-parameter sweep point, are in `runs/grounding/router.json`.",
        "",
    ]
    return "\n".join(lines)


def write_outputs(result: dict[str, Any], out_dir: Path = GROUNDING_DIR) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "router.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out_dir / "router.md").write_text(render_markdown(result), encoding="utf-8")


def cmd_build_cache(args: argparse.Namespace) -> None:
    build_caches(Path(args.out), model_dir=Path(args.model_dir), force=args.force)


def cmd_evaluate(args: argparse.Namespace) -> None:
    out_dir = Path(args.out)
    caches = build_caches(out_dir, model_dir=Path(args.model_dir), force=False)
    latency = json.loads((out_dir / "latency.json").read_text())
    result = evaluate_router_set(caches, latency, out_dir)
    write_outputs(result, out_dir)
    print(f"wrote {out_dir / 'router.md'} and {out_dir / 'router.json'}", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(GROUNDING_DIR))
    parser.add_argument("--model-dir", default=str(REPO / "runs/ettin/e17"))
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build-cache")
    build.add_argument("--force", action="store_true")
    build.set_defaults(func=cmd_build_cache)
    evaluate = sub.add_parser("evaluate")
    evaluate.set_defaults(func=cmd_evaluate)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
