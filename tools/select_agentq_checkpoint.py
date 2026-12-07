"""Site-held-out agentq dev evaluation for TinyBERT checkpoint selection.

The dev metric uses the same production-shaped BM25 rerank50 shortlist as the grounding gate, but it
scores the checkpoint directly (no unique-exact bypass) so checkpoint differences are not diluted by the
lexical wrapper. Examples are a deterministic stratified subset by default; real harvested/realq rows are
intentionally oversampled relative to synthetic augmentation rows because they are the validation target.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Sequence

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from grounder.baselines.bm25 import rank_elements  # noqa: E402
from grounder.baselines.tinybert import element_string, query_string  # noqa: E402
from grounder.data.pages import load_examples, load_page, page_paths  # noqa: E402
from grounder.eval import shares_words  # noqa: E402
from grounder.ranking import positive_ids  # noqa: E402
from grounder.records import Example, Page  # noqa: E402
from tools.grounding_gate import RERANK_K  # noqa: E402

PAGE_DIRS = [
    "data/pages/train", "data/pages/dev", "data/pages_ax/train", "data/pages_s2ax/train",
    "data/deskforge/pages/train", "data/deskforge/pages/dev", "data/mind2web/pages/train",
    "data/groundcua/pages", "data/agentnet/pages", "data/nextstep/pages_mac_train_v2",
    "data/realq/pages", "data/agentq/pages",
]


def stratified_subset(examples: Sequence[Example], n: int, seed: int = 0, real_fraction: float = 0.35) -> list[Example]:
    if n <= 0 or len(examples) <= n:
        return list(examples)
    rng = random.Random(seed)
    groups: dict[str, list[Example]] = defaultdict(list)
    for ex in examples:
        key = "harvest" if ex.source.startswith("agentq-log") else ex.source or "other"
        groups[key].append(ex)
    real_keys = [key for key in ("harvest", "realq") if key in groups]
    synthetic_keys = [key for key in sorted(groups) if key not in real_keys]
    real_total = sum(len(groups[key]) for key in real_keys)
    target_real = min(real_total, round(n * real_fraction))
    out: list[Example] = []
    for key in real_keys:
        rows = list(groups[key])
        rng.shuffle(rows)
        take = round(target_real * len(rows) / max(1, real_total))
        out.extend(rows[:take])
    for key in synthetic_keys:
        rows = list(groups[key])
        rng.shuffle(rows)
        take = round((n - target_real) * len(rows) / max(1, sum(len(groups[k]) for k in synthetic_keys)))
        out.extend(rows[:take])
    rng.shuffle(out)
    return out[:n]


def load_needed_pages(page_dirs: Sequence[str | Path], page_ids: set[str]) -> dict[str, Page]:
    paths: dict[str, Path] = {}
    for directory in page_dirs:
        for path in page_paths(directory):
            if path.name.endswith(".json.gz"):
                page_id = path.name[:-len(".json.gz")]
                if page_id in page_ids:
                    paths.setdefault(page_id, path)
    missing = sorted(page_ids - set(paths))
    if missing:
        raise FileNotFoundError(f"missing {len(missing)} page files, first: {missing[:5]}")
    return {pid: load_page(paths[pid]) for pid in sorted(page_ids)}


class BatchCrossEncoder:
    def __init__(self, model_dir: str | Path, device: str = "mps", batch_size: int = 128) -> None:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self.tokenizer = AutoTokenizer.from_pretrained(str(model_dir))
        self.model = AutoModelForSequenceClassification.from_pretrained(str(model_dir), num_labels=1).to(device).eval()
        self.device = device
        self.batch_size = batch_size
        self.torch = torch

    def score(self, pairs: Sequence[tuple[str, str]]) -> np.ndarray:
        if not pairs:
            return np.array([], dtype=float)
        out = np.zeros(len(pairs), dtype=float)
        with self.torch.no_grad():
            for start in range(0, len(pairs), self.batch_size):
                part = pairs[start:start + self.batch_size]
                batch = self.tokenizer(
                    [q for q, _ in part], [p for _, p in part], truncation=True, max_length=128,
                    padding=True, return_tensors="pt",
                ).to(self.device)
                logits = self.model(**batch).logits.squeeze(-1).float().cpu().numpy().reshape(-1)
                out[start:start + len(part)] = logits
        return out


def evaluate_checkpoint(model_dir: str | Path, pages: dict[str, Page], examples: Sequence[Example],
                        device: str = "mps", batch_size: int = 128) -> dict[str, Any]:
    scorer = BatchCrossEncoder(model_dir, device=device, batch_size=batch_size)
    plans: list[dict[str, Any]] = []
    pairs: list[tuple[str, str]] = []
    for index, ex in enumerate(examples):
        elements = list(pages[ex.page_id].elements)
        query = query_string(ex)
        lexical = rank_elements(query, elements)
        positions = {e.id: i for i, e in enumerate(elements)}
        selected_positions = [positions[eid] for eid in lexical.ids[:RERANK_K] if eid in positions]
        start = len(pairs)
        pairs.extend((query, element_string(elements[pos])) for pos in selected_positions)
        plans.append({"index": index, "elements": elements, "positions": selected_positions, "start": start})
    scores = scorer.score(pairs)
    rows = []
    for ex, plan in zip(examples, plans, strict=True):
        selected_scores = scores[plan["start"]:plan["start"] + len(plan["positions"])]
        order = sorted(range(len(plan["positions"])), key=lambda i: (-selected_scores[i], plan["positions"][i]))
        ordered_ids = [plan["elements"][plan["positions"][i]].id for i in order]
        rest = [eid for eid in rank_elements(query_string(ex), plan["elements"]).ids if eid not in set(ordered_ids)]
        ranking = [*ordered_ids, *rest]
        positives = positive_ids(ex)
        hit = next((i + 1 for i, eid in enumerate(ranking) if eid in positives), None)
        rows.append({
            "ex": ex,
            "hit": hit,
            "top1": hit == 1,
            "top3": hit is not None and hit <= 3,
            "overlap": shares_words(pages[ex.page_id], ex),
        })

    def metrics(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
        return {
            "n": len(items),
            "top1": sum(x["top1"] for x in items) / max(1, len(items)),
            "top3": sum(x["top3"] for x in items) / max(1, len(items)),
            "mrr": sum(1 / x["hit"] for x in items if x["hit"]) / max(1, len(items)),
        }

    by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_variant: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        key = "harvest" if row["ex"].source.startswith("agentq-log") else row["ex"].source or "other"
        by_source[key].append(row)
        variant = next((tag for tag in row["ex"].tags if tag in {
            "verbatim", "role", "partial", "disjunction", "row-context", "row-context-hard", "typo-case", "agent-context",
        }), "harvest/real")
        by_variant[variant].append(row)
    return {
        "model_dir": str(model_dir),
        "examples": len(examples),
        "pairs_scored": len(pairs),
        "overall": metrics(rows),
        "zero_overlap": metrics([r for r in rows if not r["overlap"]]),
        "shared_overlap": metrics([r for r in rows if r["overlap"]]),
        "by_source": {k: metrics(v) for k, v in sorted(by_source.items())},
        "by_variant": {k: metrics(v) for k, v in sorted(by_variant.items())},
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model_dirs", nargs="+")
    parser.add_argument("--examples", default="data/agentq/dev.jsonl")
    parser.add_argument("--max-examples", type=int, default=1500, help="0 means the full dev split")
    parser.add_argument("--device", default="mps")
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--real-fraction", type=float, default=0.35)
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)

    all_examples = load_examples(args.examples)
    examples = stratified_subset(all_examples, args.max_examples, real_fraction=args.real_fraction)
    pages = load_needed_pages(PAGE_DIRS, {ex.page_id for ex in examples})
    results = []
    for model_dir in args.model_dirs:
        start = time.perf_counter()
        result = evaluate_checkpoint(model_dir, pages, examples, device=args.device, batch_size=args.batch_size)
        result["seconds"] = time.perf_counter() - start
        results.append(result)
        print(f"{model_dir}: top1 {result['overall']['top1']:.4f} top3 {result['overall']['top3']:.4f}", file=sys.stderr)
    best = max(results, key=lambda r: (r["overall"]["top3"], r["overall"]["top1"]))
    output = {
        "examples_file": args.examples,
        "dev_examples_evaluated": len(examples),
        "dev_total": len(all_examples),
        "stratified": args.max_examples > 0,
        "real_fraction": args.real_fraction,
        "selection": "best top3, tie top1",
        "best_model_dir": best["model_dir"],
        "results": results,
    }
    text = json.dumps(output, indent=2, sort_keys=True) + "\n"
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text, end="")


if __name__ == "__main__":
    main()
