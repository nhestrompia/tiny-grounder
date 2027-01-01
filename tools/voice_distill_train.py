"""LoRA-train a small Gemma 4 (MLX) on tools/voice_distill.py rows: the prompt as llama-server renders it, the teacher's
completion plus the end-of-turn token. Only the completion is supervised.

    MLX_PY tools/voice_distill_train.py DATA_DIR OUT_DIR [--base mlx-community/gemma-4-e2b-it-4bit]
        [--revision REV] [--iters N] [--rank 16] [--lr 1e-4] [--max-seq 3600]

Run it with the MLX venv (mlx-lm 0.32). Writes OUT_DIR/adapters.safetensors and adapter_config.json (runs/, gitignored);
fuse and convert with mlx_lm fuse --dequantize, then llama.cpp's convert_hf_to_gguf.py and llama-quantize.
"""
from __future__ import annotations

import argparse
import json
import math
import types
from pathlib import Path

import mlx.optimizers as optim
from mlx_lm import load
from mlx_lm.tuner.datasets import CacheDataset
from mlx_lm.tuner.trainer import TrainingArgs, train
from mlx_lm.tuner.utils import linear_to_lora_layers, print_trainable_parameters

EOT = "<turn|>"
KEYS = ["self_attn.q_proj", "self_attn.k_proj", "self_attn.v_proj", "self_attn.o_proj",
        "mlp.gate_proj", "mlp.up_proj", "mlp.down_proj"]


class Rendered:
    """(tokens, offset) rows: offset = prompt length, so the loss covers only the completion."""

    def __init__(self, rows: list[dict], tokenizer, max_seq: int) -> None:
        self.items = []
        for r in rows:
            # llama-server adds <bos> when it tokenizes the rendered prompt; /apply-template leaves it out
            p = [tokenizer.bos_token_id] + tokenizer.encode(r["prompt"], add_special_tokens=False)
            c = tokenizer.encode(r["completion"] + EOT, add_special_tokens=False)
            if len(p) + len(c) <= max_seq:
                self.items.append((p + c, len(p)))

    def __getitem__(self, i: int):
        return self.items[i]

    def __len__(self) -> int:
        return len(self.items)

    def process(self, d):
        return d


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("data")
    ap.add_argument("out")
    ap.add_argument("--base", default="mlx-community/gemma-4-e2b-it-4bit")
    ap.add_argument("--revision", default="238767527555cb75a05732a84dff5d6ba0dd6809")
    ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--batch", type=int, default=1)
    ap.add_argument("--max-seq", type=int, default=3600)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--val-batches", type=int, default=16)
    ap.add_argument("--eval-every", type=int, default=500)
    ap.add_argument("--save-every", type=int, default=250)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    model, tokenizer = load(args.base, revision=args.revision) if args.revision else load(args.base)
    rows = lambda f: [json.loads(x) for x in (Path(args.data) / f).read_text().splitlines() if x.strip()]  # noqa: E731
    tr, va = Rendered(rows("train.jsonl"), tokenizer, args.max_seq), Rendered(rows("valid.jsonl"), tokenizer, args.max_seq)
    iters = math.ceil(args.epochs * len(tr) / args.batch)
    model.freeze()
    lora = {"rank": args.rank, "scale": 2.0, "dropout": 0.05, "keys": KEYS}
    linear_to_lora_layers(model, -1, lora)
    print_trainable_parameters(model)
    cfg = {"base": args.base, "revision": args.revision, "fine_tune_type": "lora", "num_layers": -1,
           "lora_parameters": lora, "iters": iters, "lr": args.lr, "batch": args.batch, "seed": args.seed,
           "train_rows": len(tr), "valid_rows": len(va), "model": args.base}
    (out / "adapter_config.json").write_text(json.dumps(cfg, indent=1))
    sched = optim.join_schedules([optim.linear_schedule(1e-7, args.lr, 50), optim.cosine_decay(args.lr, max(1, iters - 50))], [50])
    targs = TrainingArgs(batch_size=args.batch, iters=iters, val_batches=args.val_batches, steps_per_report=25,
                         steps_per_eval=args.eval_every, steps_per_save=args.save_every, max_seq_length=args.max_seq, adapter_file=str(out / "adapters.safetensors"),
                         grad_checkpoint=True)
    import mlx.core as mx
    mx.random.seed(args.seed)
    train(model=model, optimizer=optim.AdamW(learning_rate=sched, weight_decay=0.0), train_dataset=CacheDataset(tr),
          val_dataset=CacheDataset(va), args=targs)
    print(json.dumps({"done": True, "iters": iters, "train_rows": len(tr)}))


if __name__ == "__main__":
    main()
