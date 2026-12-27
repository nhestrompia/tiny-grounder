"""Offline gates for the cascade's scorers: threshold choice and metrics on held-out-family (out-of-fold) scores.

Verifier: the threshold is the lowest score at which precision on "goal met" stays at or above the target for that
threshold *and every higher one* (so a lucky pocket of high precision below a bad stretch is never chosen), which
maximises recall under the precision floor. Router: top-1 accuracy, macro-averaged over families.

    uv run python -m grounder_planner.cascade_eval verifier --oof runs/.../oof.jsonl --labels runs/.../verifier.jsonl
    uv run python -m grounder_planner.cascade_eval router --oof runs/.../oof.jsonl
"""
from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path
from typing import Any, Iterable, Sequence


def pr_at(scores: Sequence[float], labels: Sequence[int], t: float) -> tuple[float, float, int, int]:
    """Precision, recall, true yes and false yes at threshold ``t`` (yes when score >= t)."""
    tp = sum(1 for s, y in zip(scores, labels) if s >= t and y == 1)
    fp = sum(1 for s, y in zip(scores, labels) if s >= t and y == 0)
    pos = sum(labels)
    return (tp / (tp + fp) if tp + fp else 1.0), (tp / pos if pos else 0.0), tp, fp


def pick_threshold(scores: Sequence[float], labels: Sequence[int], min_precision: float = 0.98) -> dict[str, Any]:
    """The lowest threshold whose precision, and the precision of every higher candidate, is >= ``min_precision``.
    Candidates are the distinct scores; None when even the top score misses the floor."""
    cands = sorted(set(scores), reverse=True)
    chosen = None
    for t in cands:
        p, r, tp, fp = pr_at(scores, labels, t)
        if p < min_precision:
            break
        chosen = {"threshold": t, "precision": round(p, 4), "recall": round(r, 4), "tp": tp, "fp": fp}
    return chosen or {"threshold": None, "precision": None, "recall": 0.0, "tp": 0, "fp": 0}


def average_precision(scores: Sequence[float], labels: Sequence[int]) -> float:
    """Area under the precision-recall curve (step-wise, ties broken pessimistically)."""
    order = sorted(zip(scores, labels), key=lambda x: (-x[0], x[1]))
    pos = sum(labels)
    tp = fp = 0
    ap = 0.0
    for _, y in order:
        if y:
            tp += 1
            ap += tp / (tp + fp)
        else:
            fp += 1
    return ap / pos if pos else 0.0


def family_macro(rows: Iterable[dict[str, Any]], key: str = "family") -> float:
    by: dict[str, list[int]] = collections.defaultdict(list)
    for r in rows:
        by[r[key]].append(int(r["correct"]))
    return sum(sum(v) / len(v) for v in by.values()) / len(by) if by else 0.0


def verifier_report(oof: list[dict[str, Any]], labels_rows: list[dict[str, Any]] | None, target: float,
                    fixed: float | None = None) -> dict[str, Any]:
    scores = [r["scores"][1] for r in oof]
    ys = [int(r["label"]) for r in oof]
    pick = pick_threshold(scores, ys, target)
    t = fixed if fixed is not None else pick["threshold"]
    out: dict[str, Any] = {"examples": len(oof), "positives": sum(ys), "target_precision": target,
                           "average_precision": round(average_precision(scores, ys), 4),
                           "recall_at_precision": {str(q): pick_threshold(scores, ys, q)["recall"] for q in (0.98, 0.95, 0.9, 0.8)},
                           "picked": pick}
    if t is None:
        t = 0.5
    p, r, tp, fp = pr_at(scores, ys, t)
    out["at_threshold"] = {"threshold": t, "precision": round(p, 4), "recall": round(r, 4), "tp": tp, "fp": fp}
    by_plat = {}
    for plat in sorted({x["platform"] for x in oof}):
        s = [x["scores"][1] for x in oof if x["platform"] == plat]
        y = [int(x["label"]) for x in oof if x["platform"] == plat]
        pp, rr, a, b = pr_at(s, y, t)
        by_plat[plat] = {"precision": round(pp, 4), "recall": round(rr, 4), "tp": a, "fp": b, "positives": sum(y)}
    out["by_platform"] = by_plat
    if labels_rows:
        from .cascade import wants_value

        goal_of = {r["id"]: r.get("goal", "") for r in labels_rows}
        by_goal = {}
        for name, want in (("value_goals", True), ("action_goals", False)):
            sel = [x for x in oof if wants_value(goal_of.get(x["id"], "")) == want]
            s2 = [x["scores"][1] for x in sel]
            y2 = [int(x["label"]) for x in sel]
            pp, rr, a, b = pr_at(s2, y2, t)
            by_goal[name] = {"examples": len(sel), "positives": sum(y2), "precision": round(pp, 4), "recall": round(rr, 4),
                             "tp": a, "fp": b, "average_precision": round(average_precision(s2, y2), 4),
                             "recall_at_0.98": pick_threshold(s2, y2, 0.98)["recall"],
                             "recall_at_0.9": pick_threshold(s2, y2, 0.9)["recall"]}
        out["by_goal_type"] = by_goal
    # false-success negatives (the state before a done whose checker failed): how many would the verifier accept?
    fs = [x for x in oof if x.get("kind") == "false_success"]
    out["false_success_states"] = {"n": len(fs), "accepted": sum(1 for x in fs if x["scores"][1] >= t)}
    text = {r["id"]: r for r in labels_rows} if labels_rows else {}
    false_yes = []
    for x in sorted((x for x in oof if x["label"] == 0 and x["scores"][1] >= t), key=lambda x: -x["scores"][1]):
        row = text.get(x["id"], {})
        false_yes.append({"p_yes": round(x["scores"][1], 4), "platform": x["platform"], "task_id": x["task_id"],
                          "kind": x.get("kind"), "step": row.get("step"), "last": (row.get("text") or "")[-300:]})
    out["false_yes"] = false_yes
    # precision/recall curve for the doc
    curve = []
    for t2 in (0.5, 0.7, 0.8, 0.9, 0.95, 0.97, 0.98, 0.99, 0.995):
        a, b, c, d = pr_at(scores, ys, t2)
        curve.append({"threshold": t2, "precision": round(a, 4), "recall": round(b, 4), "fp": d})
    out["curve"] = curve
    return out


def router_report(oof: list[dict[str, Any]], labels: Sequence[str], mask: Sequence[str] = ()) -> dict[str, Any]:
    rows = []
    for x in oof:
        s = list(x["scores"])
        for i, lab in enumerate(labels):
            if lab in mask:
                s[i] = -1.0
        pred = max(range(len(s)), key=lambda i: s[i])
        rows.append({**x, "pred": labels[pred], "gold": labels[x["label"]], "correct": pred == x["label"]})
    conf: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in rows:
        conf[r["gold"]][r["pred"]] += 1
    return {"examples": len(rows), "micro": round(sum(r["correct"] for r in rows) / max(1, len(rows)), 4),
            "macro_family": round(family_macro(rows), 4),
            "by_platform": {p: round(family_macro([r for r in rows if r["platform"] == p]), 4)
                            for p in sorted({r["platform"] for r in rows})},
            "per_label_recall": {g: round(c[g] / sum(c.values()), 3) for g, c in sorted(conf.items())},
            "confusion": {g: dict(c) for g, c in sorted(conf.items())}}


def _load(path: str | Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in Path(path).open(encoding="utf-8") if line.strip()]


def main(argv: list[str] | None = None) -> int:
    from .cascade_labels import ROUTER_LABELS

    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verifier")
    v.add_argument("--oof", required=True)
    v.add_argument("--labels", default="")
    v.add_argument("--target", type=float, default=0.98)
    v.add_argument("--threshold", type=float, default=None)
    v.add_argument("--out", default="")
    r = sub.add_parser("router")
    r.add_argument("--oof", required=True)
    r.add_argument("--out", default="")
    a = ap.parse_args(argv)
    if a.cmd == "verifier":
        labels_rows = None
        if a.labels:
            labels_rows = [{**row, "id": i} for i, row in enumerate(_load(a.labels))]
        rep = verifier_report(_load(a.oof), labels_rows, a.target, a.threshold)
    else:
        rep = router_report(_load(a.oof), ROUTER_LABELS)
    text = json.dumps(rep, indent=1, ensure_ascii=False)
    if a.out:
        Path(a.out).write_text(text)
    print(text if len(text) < 6000 else json.dumps({k: v for k, v in rep.items() if k != "false_yes"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
