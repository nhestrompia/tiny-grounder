"""Render the final agentq fine-tune report from the build, training, gate and router artifacts."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATASETS = ("webarena-fresh-dev", "guirilla-regression", "heldout-regression", "mac-regression")
REGRESSIONS = DATASETS[1:]


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def pct(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:.1f}"


def point(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:+.1f}"


def points_already(x: float | None) -> str:
    return "-" if x is None else f"{x:+.1f}"


def train_wall_seconds(train_log: Path) -> float | None:
    if not train_log.exists():
        return None
    # The trainer prints no timestamps. The caller writes train-meta.json; this fallback is only for readability.
    meta = train_log.with_name("train-meta.json")
    if meta.exists():
        return read_json(meta, {}).get("wall_seconds")
    return None


def final_loss(train_log: Path) -> float | None:
    if not train_log.exists():
        return None
    losses = re.findall(r"step \d+ loss ([0-9.]+)", train_log.read_text(errors="ignore"))
    return float(losses[-1]) if losses else None


def latency_rerank_p95(latency: dict[str, Any]) -> float | None:
    rows = [r for r in latency.get("rows", []) if r.get("policy") == "ettin-rerank50"]
    return max((float(r["p95_ms"]) for r in rows), default=None)


def collect(args: argparse.Namespace) -> dict[str, Any]:
    grounding = Path(args.grounding_dir)
    eval_dir = Path(args.eval_dir)
    router_dir = Path(args.router_dir)
    counts = read_json(Path("data/agentq/counts.json"), {})
    leakage = read_json(Path("data/agentq/leakage-audit.json"), {})
    eval_summary = read_json(eval_dir / "summary.json", {})
    selection = read_json(Path(args.selection_json), {})
    dev_e17 = read_json(Path("runs/ettin/e17-agentq/dev-e17.json"), {})
    router = read_json(router_dir / "router.json", {})
    old_metrics = read_json(grounding / "metrics.json", {})
    results = eval_summary.get("results", {})
    latency = eval_summary.get("latency", {})

    datasets: dict[str, Any] = {}
    for name in DATASETS:
        result = results.get(name, {})
        policies = result.get("policies", {})
        agent = policies.get("ettin-agentq-rerank50", {})
        rules = policies.get("rules-strongest", {})
        old = ((old_metrics.get(name) or {}).get("policies") or {}).get("ettin-rerank50", {})
        interval = (result.get("intervals_vs_rules", {}).get("ettin-agentq-rerank50") or {}).get("top3", {})
        datasets[name] = {
            "n": agent.get("n"),
            "agentq": agent,
            "rules": rules,
            "e17": old,
            "bootstrap_vs_rules_top3": interval,
            "delta_vs_rules_points": 100 * (agent.get("top3", 0.0) - rules.get("top3", 0.0)),
            "delta_vs_e17_top3_points": 100 * (agent.get("top3", 0.0) - old.get("top3", 0.0)),
        }

    p95 = latency_rerank_p95(latency)
    fresh = datasets.get("webarena-fresh-dev", {})
    fresh_delta = (fresh.get("bootstrap_vs_rules_top3") or {}).get("delta")
    if fresh_delta is None:
        fresh_delta = (fresh.get("delta_vs_rules_points") or 0.0) / 100
    accuracy_pass = fresh_delta >= 0.05
    latency_pass = p95 is not None and p95 <= 50.0
    regression = {}
    for name in REGRESSIONS:
        delta = datasets.get(name, {}).get("delta_vs_e17_top3_points")
        regression[name] = {"top3_delta_vs_e17_points": delta, "pass": delta is not None and delta >= -1.0}
    result = {
        "created_at": datetime.now(UTC).isoformat(),
        "data": {"counts": counts, "leakage_audit": leakage},
        "training": {
            "base_model": "runs/ettin/e17",
            "output_model": "runs/ettin/e17-agentq",
            "steps": 15000,
            "batch_size": 16,
            "lr": 1e-5,
            "device": "mps",
            "wall_seconds": read_json(Path("runs/ettin/e17-agentq/train-meta.json"), {}).get("wall_seconds"),
            "final_logged_loss": final_loss(Path("runs/ettin/e17-agentq/train.log")),
            "checkpoint_selection": selection,
        },
        "datasets": datasets,
        "agentq_dev": selection,
        "agentq_dev_e17": dev_e17,
        "latency": {"fp32_rerank50_max_warm_p95_ms": p95, "rows": latency.get("rows", [])},
        "verdicts": {
            "gate_accuracy_pass": accuracy_pass,
            "gate_latency_pass": latency_pass,
            "gate_pass": accuracy_pass and latency_pass,
            "fresh_delta_vs_rules_points": 100 * fresh_delta,
            "no_regression_pass": all(row["pass"] for row in regression.values()) if regression else False,
            "regression": regression,
        },
        "router": router,
    }
    return result


def render(result: dict[str, Any]) -> str:
    counts = result["data"].get("counts", {})
    leakage = result["data"].get("leakage_audit", {})
    lines = [
        "# Agent-query Ettin fine-tune (e17-agentq)",
        "",
        "## Verdicts",
        "",
    ]
    v = result["verdicts"]
    gate = "PASS" if v["gate_pass"] else "FAIL"
    noreg = "PASS" if v["no_regression_pass"] else "FAIL"
    lines += [
        f"- **Grounding gate: {gate}** — fresh WebArena dev top-3 delta vs rules-strongest "
        f"{points_already(v.get('fresh_delta_vs_rules_points'))} points (target +5.0); FP32 rerank50 max warm p95 "
        f"{result['latency'].get('fp32_rerank50_max_warm_p95_ms')} ms (target ≤ 50 ms).",
        f"- **No regression: {noreg}** — regression top-3 must not drop more than 1.0 point vs e17.",
        "",
        "## Training data",
        "",
        "| source | train rows |",
        "|---|---:|",
    ]
    for source, count in (counts.get("train_counts_by_source") or {}).items():
        lines.append(f"| {source} | {count:,} |")
    lines += [
        f"| **total** | **{counts.get('train_total', 0):,}** |",
        "",
        "### Agent-query additions",
        "",
        "| component | count |",
        "|---|---:|",
        f"| harvested log examples before filtering | {((counts.get('harvest') or {}).get('deduped_examples') or 0):,} |",
        f"| harvested train oversampling factor | {counts.get('harvest_repeat', 1)}x |",
        f"| existing realq examples | {counts.get('realq_examples', 0):,} |",
        f"| synthetic literal examples | {(counts.get('synthetic') or {}).get('examples', 0):,} |",
        f"| additions after leakage filtering | {counts.get('added_after_leakage_filter', 0):,} |",
        f"| agentq additions in train | {counts.get('added_train', 0):,} |",
        f"| agentq additions in site-held-out dev | {counts.get('added_dev', 0):,} |",
        f"| retained mix_v3 rows | {counts.get('original_retained', 0):,} |",
        "",
        "Synthetic variants:",
        "",
        "| variant | count |",
        "|---|---:|",
    ]
    for variant, count in ((counts.get("synthetic") or {}).get("variants") or {}).items():
        lines.append(f"| {variant} | {count:,} |")
    harvest = counts.get("harvest") or {}
    lines += [
        "",
        f"Harvest scan: {harvest.get('log_files_scanned_with_frozen_tasks', 0):,} non-WebArena frozen-task log files, "
        f"{harvest.get('task_ids', 0)} tasks, {harvest.get('raw_pairs', 0):,} raw pre-action pairs, "
        f"{harvest.get('pages_extracted', 0)} offline HAR page extractions. Target remapping: "
        + ", ".join(f"{k}={v}" for k, v in (harvest.get("target_resolutions") or {}).items()),
        "",
        "## Leakage audit",
        "",
        "| check | overlaps |",
        "|---|---:|",
    ]
    for key, value in (leakage.get("overlap_counts") or {}).items():
        lines.append(f"| {key} | {value} |")
    lines += [
        "",
        f"Audit verdict: **{'PASS' if leakage.get('ok') else 'FAIL'}**. WebArena (all forms), GUIrilla test_unseen_apps, "
        "nextstep mac_test_v2, heldout select, and data/pages/test contribute blocked page ids, sites and exact "
        "normalised query strings. Rows filtered from the mixture: "
        f"{counts.get('dropped_added', {})} additions, {counts.get('dropped_original', {})} original mix. "
        "The dev split is disjoint from train by site: "
        f"**{counts.get('dev_site_disjoint')}**.",
        "",
        "## Training",
        "",
        "| field | value |",
        "|---|---|",
        f"| base | `{result['training']['base_model']}` |",
        f"| output | `{result['training']['output_model']}` |",
        f"| steps | {result['training']['steps']:,} |",
        f"| batch size | {result['training']['batch_size']} |",
        f"| learning rate | {result['training']['lr']} |",
        f"| device | {result['training']['device']} |",
        f"| wall time | {result['training'].get('wall_seconds')} s |",
        f"| final logged loss | {result['training'].get('final_logged_loss')} |",
        "",
        "## Accuracy",
        "",
        "| dataset | policy | top-1 % | top-3 % | zero-overlap n/top-3 % | shared-overlap n/top-3 % | ambiguous n/top-3 % | unique-label n/top-3 % | Δ top-3 vs rules, points [95% CI] |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name in DATASETS:
        d = result["datasets"].get(name, {})
        boot = d.get("bootstrap_vs_rules_top3") or {}
        for label, key in (("rules-strongest", "rules"), ("e17-rerank50", "e17"), ("e17-agentq-rerank50", "agentq")):
            m = d.get(key) or {}
            zero = m.get("zero_overlap") or {}
            shared = m.get("shared_overlap") or {}
            amb = m.get("ambiguous_label") or {}
            unique = m.get("unique_label") or {}
            interval = ""
            if key == "agentq" and boot:
                interval = f"{point(boot.get('delta', 0.0))} [{point(boot.get('ci_low', 0.0))}, {point(boot.get('ci_high', 0.0))}]"
            lines.append(
                f"| {name} | {label} | {pct(m.get('top1'))} | {pct(m.get('top3'))} | "
                f"{zero.get('n', 0)}/{pct(zero.get('top3'))} | {shared.get('n', 0)}/{pct(shared.get('top3'))} | "
                f"{amb.get('n', 0)}/{pct(amb.get('top3'))} | {unique.get('n', 0)}/{pct(unique.get('top3'))} | {interval} |"
            )
    lines += [
        "",
        "## Regression comparison",
        "",
        "| dataset | e17-agentq top-3 % | e17 top-3 % | delta, points | no-regression pass |",
        "|---|---:|---:|---:|---|",
    ]
    for name in REGRESSIONS:
        d = result["datasets"].get(name, {})
        reg = v.get("regression", {}).get(name, {})
        lines.append(
            f"| {name} | {pct((d.get('agentq') or {}).get('top3'))} | {pct((d.get('e17') or {}).get('top3'))} | "
            f"{points_already(reg.get('top3_delta_vs_e17_points'))} | {reg.get('pass')} |"
        )
    lines += [
        "",
        "## Agentq site-held-out dev",
        "",
    ]
    selection = result.get("agentq_dev") or {}
    rows = selection.get("results") or []
    if rows:
        lines.append(
            "The deterministic selection subset oversamples real harvested/realq rows to "
            f"{selection.get('real_fraction', 0.35):.0%} of the subset; synthetic rows are augmentation, not the target distribution."
        )
        lines += [
            "",
            "| checkpoint | n | top-1 % | top-3 % | harvest/real top-3 % | zero-overlap top-3 % | shared-overlap top-3 % | seconds |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        e17_rows = (result.get("agentq_dev_e17") or {}).get("results") or []
        table_rows = []
        if e17_rows:
            table_rows.append({**e17_rows[0], "model_dir": "runs/ettin/e17 (baseline)"})
        table_rows.extend(rows)
        for row in table_rows:
            real_parts = [(row.get("by_source") or {}).get(key) or {} for key in ("harvest", "realq")]
            real_n = sum(part.get("n", 0) for part in real_parts)
            real_top3 = sum(part.get("n", 0) * part.get("top3", 0.0) for part in real_parts) / max(1, real_n)
            lines.append(
                f"| {row.get('model_dir')} | {row.get('examples')} | {pct((row.get('overall') or {}).get('top1'))} | "
                f"{pct((row.get('overall') or {}).get('top3'))} | {pct(real_top3)} | "
                f"{pct((row.get('zero_overlap') or {}).get('top3'))} | {pct((row.get('shared_overlap') or {}).get('top3'))} | "
                f"{row.get('seconds', 0.0):.1f} |"
            )
        lines.append(f"\nSelected by dev top-3 (tie top-1): `{selection.get('best_model_dir')}`.")
    else:
        lines.append("No checkpoint-selection artifact found.")
    lines += [
        "",
        "## Latency",
        "",
        "| policy | threads | candidates | warm p50 ms | warm p95 ms |",
        "|---|---:|---:|---:|---:|",
    ]
    for row in sorted(result["latency"].get("rows", []), key=lambda r: (r.get("policy", ""), r.get("threads", 0), r.get("candidates", 0))):
        if row.get("policy") in {"rules-strongest", "ettin-rerank50"}:
            lines.append(f"| {row['policy']} | {row['threads']} | {row['candidates']} | {row['p50_ms']:.1f} | {row['p95_ms']:.1f} |")
    lines += [
        "",
        "## Router rerun",
        "",
    ]
    router_gate = ((result.get("router") or {}).get("gate") or {}).get("routers") or {}
    if router_gate:
        lines += [
            "| router | top-3 delta vs rules, points | 95% CI | Ettin fraction | est. p95 ms | gate pass | no-regression pass |",
            "|---|---:|---|---:|---:|---|---|",
        ]
        for name, row in sorted(router_gate.items()):
            lines.append(
                f"| {name} | {point(row.get('top3_delta', 0.0))} | "
                f"[{point(row.get('ci_low', 0.0))}, {point(row.get('ci_high', 0.0))}] | "
                f"{100 * row.get('ettin_fraction', 0.0):.1f}% | {row.get('latency_p95_ms', 0.0):.1f} | "
                f"{row.get('gate_pass')} | {row.get('no_regression_pass')} |"
            )
        lines.append(f"\nAny router gate pass: **{(result.get('router') or {}).get('gate', {}).get('any_gate_pass')}**.")
    else:
        lines.append("No router artifact found.")
    lines += [
        "",
        "Machine-readable details are in `runs/grounding/agentq.json`.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grounding-dir", default="runs/grounding")
    parser.add_argument("--eval-dir", default="runs/grounding/agentq-eval")
    parser.add_argument("--router-dir", default="runs/grounding/agentq-router")
    parser.add_argument("--selection-json", default="runs/ettin/e17-agentq/checkpoint-selection.json")
    parser.add_argument("--out-prefix", default="runs/grounding/agentq")
    args = parser.parse_args(argv)
    result = collect(args)
    prefix = Path(args.out_prefix)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    prefix.with_suffix(".md").write_text(render(result), encoding="utf-8")
    print(f"wrote {prefix.with_suffix('.md')} and {prefix.with_suffix('.json')}")


if __name__ == "__main__":
    main()
