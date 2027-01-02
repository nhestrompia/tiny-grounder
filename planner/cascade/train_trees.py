"""Gradient-boosted trees over the hand-written cascade features (``grounder_planner.cascade_features``), with the
same family folds as the encoders. Optionally stacks an encoder's out-of-fold score as one more feature.

  uv run --no-project --with scikit-learn python planner/cascade/train_trees.py --task verifier \\
      --data runs/planner-cascade/labels --out runs/planner-cascade/models/verifier-trees \\
      [--stack runs/planner-cascade/models/verifier-ettin17m/oof.jsonl]

Writes oof.jsonl (the encoders' format), and final/model.json (+ fold<k>/model.json with heldout.json), loadable by
:class:`grounder_planner.cascade_features.TreeScorer`. Only the verifier (binary) is supported.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.ensemble import GradientBoostingClassifier

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from grounder_planner.cascade_labels import goal_core  # noqa: E402

STACK = "encoder_p_yes"


def export(model: GradientBoostingClassifier, names: list[str], path: Path) -> None:
    trees = []
    for est in model.estimators_[:, 0]:
        t = est.tree_
        trees.append({"f": [int(x) for x in t.feature], "t": [float(x) for x in t.threshold],
                      "l": [int(x) for x in t.children_left], "r": [int(x) for x in t.children_right],
                      "v": [float(x) for x in t.value[:, 0, 0]]})
    prior = model.init_.class_prior_[1]
    init = float(np.log(prior / (1 - prior)))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"names": names, "init": init, "lr": model.learning_rate, "trees": trees,
                                "labels": ["no", "yes"], "kind": "binary"}))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", default="verifier", choices=["verifier"])
    ap.add_argument("--data", default="runs/planner-cascade/labels")
    ap.add_argument("--out", required=True)
    ap.add_argument("--stack", default="", help="an encoder oof.jsonl whose p(yes) becomes a feature")
    ap.add_argument("--trees", type=int, default=300)
    ap.add_argument("--depth", type=int, default=3)
    ap.add_argument("--lr", type=float, default=0.05)
    ap.add_argument("--seed", type=int, default=17)
    a = ap.parse_args()
    rows = [json.loads(line) for line in (Path(a.data) / f"{a.task}.jsonl").open(encoding="utf-8")]
    stack = {}
    if a.stack:
        stack = {json.loads(line)["id"]: json.loads(line)["scores"][1] for line in Path(a.stack).open()}
        missing = sum(1 for i in range(len(rows)) if i not in stack)
        if missing:
            raise SystemExit(f"stack file lacks {missing} rows; finish the encoder folds first")
    names = sorted({k for r in rows for k in r["features"]}) + ([STACK] if stack else [])
    idx = {n: i for i, n in enumerate(names)}
    X = np.zeros((len(rows), len(names)))
    for i, r in enumerate(rows):
        for k, v in r["features"].items():
            X[i, idx[k]] = v
        if stack:
            X[i, idx[STACK]] = stack[i]
    y = np.array([int(r["label"]) for r in rows])
    folds = np.array([r["fold"] for r in rows])
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    def fit(mask):
        m = GradientBoostingClassifier(n_estimators=a.trees, max_depth=a.depth, learning_rate=a.lr, subsample=0.8,
                                       random_state=a.seed)
        m.fit(X[mask], y[mask])
        return m

    with (out / "oof.jsonl").open("w") as fh:
        for f in sorted(set(folds)):
            m = fit(folds != f)
            p = m.predict_proba(X[folds == f])[:, 1]
            export(m, names, out / f"fold{f}" / "model.json")
            te = [r for r in rows if r["fold"] == f]
            (out / f"fold{f}" / "heldout.json").write_text(json.dumps(
                {"families": sorted({r["family"] for r in te}), "goals": sorted({goal_core(r["goal"]) for r in te})}))
            for i, pi in zip(np.where(folds == f)[0], p):
                r = rows[i]
                fh.write(json.dumps({"id": int(i), "fold": int(f), "label": int(y[i]), "scores": [round(1 - pi, 6), round(pi, 6)],
                                     "family": r["family"], "platform": r["platform"], "kind": r.get("kind"),
                                     "task_id": r["task_id"]}) + "\n")
    m = fit(np.ones(len(rows), dtype=bool))
    export(m, names, out / "final" / "model.json")
    imp = sorted(zip(names, m.feature_importances_), key=lambda x: -x[1])[:25]
    (out / "train.json").write_text(json.dumps({"settings": vars(a), "features": len(names),
                                                 "importance": [[n, round(float(v), 4)] for n, v in imp]}, indent=1))
    print(json.dumps(imp[:15]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
