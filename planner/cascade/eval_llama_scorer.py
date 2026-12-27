"""Score cascade label files with a llama-server model read as a scorer (no generation beyond one token): the
probability of each label's first token, from one forward pass with ``top_logprobs``. Writes the same out-of-fold
format as ``train_encoder.py`` so ``grounder_planner.cascade_eval`` reads both. A stock model never trained on these
labels, so every example counts as held out.

  planner/.venv/bin/python planner/cascade/eval_llama_scorer.py --task verifier --server http://127.0.0.1:8091 \\
      --data runs/planner-cascade/labels --out runs/planner-cascade/models/verifier-e2b-stock/oof.jsonl

Resumable: ids already in --out are skipped. Caller holds /tmp/tg-llama.lock and serves the model.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from grounder_planner.cascade_labels import ROUTER_LABELS
from grounder_planner.cascade_models import ROUTER_QUESTION, VERIFIER_QUESTION, LlamaLabelScorer


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", choices=("verifier", "router"), required=True)
    ap.add_argument("--server", default="http://127.0.0.1:8091")
    ap.add_argument("--data", default="runs/planner-cascade/labels")
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-seconds", type=float, default=6600)
    a = ap.parse_args()
    labels = ("no", "yes") if a.task == "verifier" else ROUTER_LABELS
    scorer = LlamaLabelScorer(a.server, labels, VERIFIER_QUESTION if a.task == "verifier" else ROUTER_QUESTION)
    rows = [json.loads(line) for line in (Path(a.data) / f"{a.task}.jsonl").open(encoding="utf-8")]
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = {json.loads(line)["id"] for line in out.open()} if out.exists() else set()
    t0 = time.time()
    n = 0
    with out.open("a", encoding="utf-8") as fh:
        for i, r in enumerate(rows):
            if i in done:
                continue
            if (a.limit and n >= a.limit) or time.time() - t0 > a.max_seconds:
                break
            s0 = time.perf_counter()
            p = scorer.scores(r["platform"], r["text"])
            y = int(r["label"]) if a.task == "verifier" else labels.index(r["label"])
            fh.write(json.dumps({"id": i, "fold": r["fold"], "label": y, "scores": [round(p[lab], 6) for lab in labels],
                                 "family": r["family"], "platform": r["platform"], "kind": r.get("kind"),
                                 "task_id": r["task_id"], "ms": round((time.perf_counter() - s0) * 1000, 1)}) + "\n")
            fh.flush()
            n += 1
    print(json.dumps({"scored": n, "total_done": len(done) + n, "of": len(rows), "seconds": round(time.time() - t0, 1)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
