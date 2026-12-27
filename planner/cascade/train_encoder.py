"""Train a small encoder classifier for the cascade's verifier (yes/no) or router (next tool), with family folds.

Runs outside the planner environment (it needs torch and transformers); the planner itself only loads the exported
ONNX file with onnxruntime. Data come from ``grounder_planner.cascade_labels`` (one JSONL per task, with a ``fold``
per family). For every fold the model is trained on the other folds and scores the held-out one, so every example
gets an out-of-fold score from a model that never saw its family; then a final model is trained on all folds and
exported.

  uv run --no-project --with torch --with transformers --with onnx --with onnxscript --with tokenizers \\
      python planner/cascade/train_encoder.py --task verifier --model jhu-clsp/ettin-encoder-17m \\
      --data runs/planner-cascade/labels --out runs/planner-cascade/models/verifier-ettin17m

Writes ``oof.jsonl`` (id, fold, label, scores), ``final/`` (model.onnx, tokenizer.json, meta.json) and
``train.json`` (settings, per-fold losses, timings). Chunk with ``--folds 0,1`` / ``--final-only`` under the 2 h
job limit; ``oof.jsonl`` is appended per fold and a fold already present is skipped.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from pathlib import Path

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from grounder_planner.cascade_labels import ROUTER_LABELS, classifier_text, goal_core  # noqa: E402

LABELS = {"verifier": ["no", "yes"], "router": list(ROUTER_LABELS)}


def load(path: Path, task: str) -> list[dict]:
    rows = [json.loads(line) for line in path.open(encoding="utf-8")]
    labels = LABELS[task]
    for i, r in enumerate(rows):
        r["id"] = i
        r["y"] = int(r["label"]) if task == "verifier" else labels.index(r["label"])
        r["input"] = classifier_text(r["platform"], r["text"])
    return rows


def encode(tok, texts: list[str], max_len: int) -> dict[str, torch.Tensor]:
    """Head-truncate the goal line, tail-truncate the rest: the most recent receipt is last and must survive."""
    ids_all = []
    for t in texts:
        goal, _, rest = t.partition("\n")
        g = tok(goal, add_special_tokens=False)["input_ids"][:96]
        r = tok(rest, add_special_tokens=False)["input_ids"]
        room = max_len - len(g) - 3
        r = r[-room:] if len(r) > room else r
        ids_all.append([tok.cls_token_id, *g, tok.sep_token_id, *r, tok.sep_token_id])
    n = max(len(x) for x in ids_all)
    ids = torch.full((len(ids_all), n), tok.pad_token_id, dtype=torch.long)
    mask = torch.zeros((len(ids_all), n), dtype=torch.long)
    for i, x in enumerate(ids_all):
        ids[i, :len(x)] = torch.tensor(x)
        mask[i, :len(x)] = 1
    return {"input_ids": ids, "attention_mask": mask}


def class_weights(rows: list[dict], n: int, power: float) -> torch.Tensor:
    counts = torch.zeros(n)
    for r in rows:
        counts[r["y"]] += 1
    w = (counts.sum() / counts.clamp(min=1)) ** power
    return w / w.mean()


def cap_rows(rows: list[dict], spec: str, seed: int) -> list[dict]:
    if not spec:
        return rows
    kind, _, n = spec.partition(":")
    pool = [r for r in rows if r.get("kind") == kind]
    keep = {id(r) for r in random.Random(seed).sample(pool, min(int(n), len(pool)))}
    return [r for r in rows if r.get("kind") != kind or id(r) in keep]


def train(rows: list[dict], args, device: str, n_labels: int, log: list) -> tuple:
    rows = cap_rows(rows, args.train_cap, args.seed)
    log.append({"train_rows": len(rows)})
    tok = AutoTokenizer.from_pretrained(args.model)
    model = AutoModelForSequenceClassification.from_pretrained(args.model, num_labels=n_labels).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    steps = math.ceil(len(rows) / args.bs) * args.epochs
    sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: min(1.0, (s + 1) / max(1, int(0.06 * steps))) * max(0.0, (steps - s) / steps))
    weights = class_weights(rows, n_labels, args.weight_power).to(device)
    rng = random.Random(args.seed)
    step = 0
    model.train()
    for ep in range(args.epochs):
        order = sorted(rows, key=lambda r: len(r["input"]))  # length buckets, shuffled across batches
        batches = [order[i:i + args.bs] for i in range(0, len(order), args.bs)]
        rng.shuffle(batches)
        tot = 0.0
        for b in batches:
            enc = {k: v.to(device) for k, v in encode(tok, [r["input"] for r in b], args.max_len).items()}
            y = torch.tensor([r["y"] for r in b], device=device)
            logits = model(**enc).logits
            loss = torch.nn.functional.cross_entropy(logits, y, weight=weights)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            opt.zero_grad()
            tot += loss.item()
            step += 1
        log.append({"epoch": ep, "loss": round(tot / len(batches), 4)})
        print(json.dumps(log[-1]), flush=True)
    return tok, model


@torch.no_grad()
def predict(tok, model, rows: list[dict], args, device: str) -> list[list[float]]:
    model.eval()
    out = [None] * len(rows)
    order = sorted(range(len(rows)), key=lambda i: len(rows[i]["input"]))
    for i in range(0, len(order), args.bs * 2):
        idx = order[i:i + args.bs * 2]
        enc = {k: v.to(device) for k, v in encode(tok, [rows[j]["input"] for j in idx], args.max_len).items()}
        p = torch.softmax(model(**enc).logits.float(), -1).cpu().tolist()
        for j, pj in zip(idx, p):
            out[j] = [round(x, 6) for x in pj]
    return out


def export(tok, model, out: Path, args, n_labels: int) -> None:
    out.mkdir(parents=True, exist_ok=True)
    model = model.to("cpu").eval()
    enc = encode(tok, ["GOAL: x\n[1] act {}\n{}"], 32)

    class Wrap(torch.nn.Module):
        def __init__(self, m):
            super().__init__()
            self.m = m

        def forward(self, input_ids, attention_mask):
            return torch.softmax(self.m(input_ids=input_ids, attention_mask=attention_mask).logits, -1)

    torch.onnx.export(Wrap(model), (enc["input_ids"], enc["attention_mask"]), str(out / "model.onnx"),
                      input_names=["input_ids", "attention_mask"], output_names=["probs"],
                      dynamic_axes={"input_ids": {0: "b", 1: "t"}, "attention_mask": {0: "b", 1: "t"}, "probs": {0: "b"}},
                      opset_version=17, dynamo=False)
    tok.backend_tokenizer.save(str(out / "tokenizer.json"))
    meta = {"task": args.task, "labels": LABELS[args.task], "base": args.model, "max_len": args.max_len,
            "goal_tokens": 96, "cls": tok.cls_token_id, "sep": tok.sep_token_id, "pad": tok.pad_token_id}
    (out / "meta.json").write_text(json.dumps(meta, indent=1))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", choices=sorted(LABELS), required=True)
    ap.add_argument("--model", default="jhu-clsp/ettin-encoder-17m")
    ap.add_argument("--data", default="runs/planner-cascade/labels")
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-len", type=int, default=768)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--bs", type=int, default=16)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--weight-power", type=float, default=0.5, help="class weight = (N/n_c)^power")
    ap.add_argument("--seed", type=int, default=17)
    ap.add_argument("--folds", default="all", help="comma list of folds to run, or 'all' or 'none'")
    ap.add_argument("--train-cap", default="", help="KIND:N caps training rows of one kind (seeded); scoring keeps all")
    ap.add_argument("--final", action="store_true", help="also train on all folds and export ONNX")
    ap.add_argument("--device", default="cpu", help="cpu (default: the GPU is often busy with MLX training) or mps")
    ap.add_argument("--threads", type=int, default=5)
    args = ap.parse_args()
    torch.manual_seed(args.seed)
    torch.set_num_threads(args.threads)
    rows = load(Path(args.data) / f"{args.task}.jsonl", args.task)
    n_labels = len(LABELS[args.task])
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    oof_path = out / "oof.jsonl"
    done = {json.loads(line)["fold"] for line in oof_path.open()} if oof_path.exists() else set()
    folds = sorted({r["fold"] for r in rows}) if args.folds == "all" else ([] if args.folds == "none" else [int(f) for f in args.folds.split(",")])
    info_path = out / "train.json"
    info = json.loads(info_path.read_text()) if info_path.exists() else {"settings": vars(args), "folds": {}}
    for f in folds:
        if f in done:
            print(f"fold {f} already scored; skipped")
            continue
        t0 = time.time()
        log: list = []
        tr = [r for r in rows if r["fold"] != f]
        te = [r for r in rows if r["fold"] == f]
        tok, model = train(tr, args, args.device, n_labels, log)
        scores = predict(tok, model, te, args, args.device)
        with oof_path.open("a", encoding="utf-8") as fh:
            for r, s in zip(te, scores):
                fh.write(json.dumps({"id": r["id"], "fold": f, "label": r["y"], "scores": s, "family": r["family"],
                                     "platform": r["platform"], "kind": r.get("kind"), "task_id": r["task_id"]}) + "\n")
        export(tok, model, out / f"fold{f}", args, n_labels)  # scores this fold's families in a VM run
        (out / f"fold{f}" / "heldout.json").write_text(json.dumps(
            {"families": sorted({r["family"] for r in te}), "goals": sorted({goal_core(r["goal"]) for r in te})}, indent=1))
        info["folds"][str(f)] = {"train": len(tr), "test": len(te), "log": log, "seconds": round(time.time() - t0, 1)}
        info_path.write_text(json.dumps(info, indent=1))
        del model
    if args.final:
        t0 = time.time()
        log = []
        tok, model = train(rows, args, args.device, n_labels, log)
        export(tok, model, out / "final", args, n_labels)
        info["final"] = {"train": len(rows), "log": log, "seconds": round(time.time() - t0, 1)}
        info_path.write_text(json.dumps(info, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
