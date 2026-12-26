"""LoRA (QLoRA on a 4-bit base) fine-tune of a planner base on compact decision turns, with MLX on Apple silicon.

    .venv-mlx/bin/python planner/finetune/train_mlx.py --config planner/finetune/configs/e2b-r1.json

Only the decision tokens are supervised: the prompt is the system prompt plus goal and compact state, rendered with
the base model's own chat template and thinking off (as llama-server renders it at inference); the target is the
canonical decision followed by the template's end-of-turn token. Every ``steps_per_eval`` iterations the adapter is
saved and scored on the validation file (10% of dev families, held out by hash); the best checkpoint is copied to
``best_adapters.safetensors`` (early stopping by selection). Seeds and hyperparameters come from the config and are
written next to the adapter with the loss curve (``metrics.json``).
"""
from __future__ import annotations

import argparse
import json
import math
import random
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import mlx.core as mx
import mlx.optimizers as optim
import numpy as np
from mlx_lm import load
from mlx_lm.tuner.trainer import TrainingArgs, TrainingCallback, evaluate, train
from mlx_lm.tuner.utils import linear_to_lora_layers


def template_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tool-call arguments as objects (chat templates such as Qwen's iterate them); the files store JSON strings,
    as the OpenAI wire format and llama-server do."""
    out = []
    for m in messages:
        if m.get("tool_calls"):
            m = {**m, "tool_calls": [{**c, "function": {**c["function"], "arguments": json.loads(c["function"]["arguments"])
                                                        if isinstance(c["function"]["arguments"], str) else c["function"]["arguments"]}}
                                     for c in m["tool_calls"]]}
        out.append(m)
    return out


def render(tok: Any, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> tuple[list[int], int]:
    """Token ids of the whole turn and the offset where the supervised part (the last assistant message) starts."""
    msgs = template_messages(messages)
    kw: dict[str, Any] = {"tokenize": False, "enable_thinking": False}
    if tools:
        kw["tools"] = tools
    prompt = tok.apply_chat_template(msgs[:-1], add_generation_prompt=True, **kw)
    full = tok.apply_chat_template(msgs, **kw)
    if not full.startswith(prompt):
        raise ValueError("chat template: the full turn does not extend the generation prompt")
    target = full[len(prompt):].rstrip("\n")  # the assistant turn + end-of-turn marker; the trailing newline is not generated
    p_ids = tok.encode(prompt, add_special_tokens=False)
    t_ids = tok.encode(target, add_special_tokens=False)
    return p_ids + t_ids, len(p_ids)


class Tokenized:
    def __init__(self, rows: list[tuple[list[int], int]]) -> None:
        self.rows = rows

    def __getitem__(self, i: int) -> tuple[list[int], int]:
        return self.rows[i]

    def __len__(self) -> int:
        return len(self.rows)


def load_rows(path: Path, tok: Any, max_seq: int) -> tuple[Tokenized, dict[str, int]]:
    rows, dropped, lengths = [], 0, []
    for line in path.open(encoding="utf-8"):
        ex = json.loads(line)
        ids, off = render(tok, ex["messages"], ex.get("tools"))
        if len(ids) > max_seq:
            dropped += 1
            continue
        rows.append((ids, off))
        lengths.append(len(ids))
    stats = {"examples": len(rows), "dropped_too_long": dropped,
             "tokens_median": int(np.median(lengths)) if lengths else 0, "tokens_max": max(lengths) if lengths else 0,
             "supervised_tokens": int(sum(len(i) - o for i, o in rows))}
    return Tokenized(rows), stats


def pressure_level() -> int:
    """macOS kernel memory pressure: 1 normal, 2 warning, 4 critical (0 if unknown)."""
    try:
        return int(subprocess.run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], capture_output=True,
                                  text=True, timeout=5).stdout.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


class MemoryCritical(RuntimeError):
    pass


class Recorder(TrainingCallback):
    """Loss curves, plus a host-memory guard: training aborts when kernel memory pressure turns critical."""

    def __init__(self, abort_at: int = 4) -> None:
        self.train: list[dict[str, float]] = []
        self.val: list[dict[str, float]] = []
        self.max_pressure = 0
        self.abort_at = abort_at

    def on_train_loss_report(self, info: dict[str, Any]) -> None:
        self.train.append({k: float(v) for k, v in info.items() if isinstance(v, (int, float))})
        level = pressure_level()
        self.max_pressure = max(self.max_pressure, level)
        self.train[-1]["pressure"] = level
        print(json.dumps({"train": self.train[-1]}), flush=True)
        if level >= self.abort_at:
            raise MemoryCritical(f"host memory pressure level {level} at iteration {info.get('iteration')}")

    def on_val_loss_report(self, info: dict[str, Any]) -> None:
        self.val.append({k: float(v) for k, v in info.items() if isinstance(v, (int, float))})
        print(json.dumps({"val": self.val[-1]}), flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--iters", type=int, default=0, help="override (smoke tests)")
    args = ap.parse_args()
    cfg = json.loads(Path(args.config).read_text())
    out = Path(cfg["out"])
    out.mkdir(parents=True, exist_ok=True)
    seed = int(cfg["seed"])
    random.seed(seed)
    np.random.seed(seed)
    mx.random.seed(seed)
    if cfg.get("cache_limit_gb"):
        mx.set_cache_limit(int(cfg["cache_limit_gb"] * 1e9))
    abort_at = int(cfg.get("abort_pressure_level", 4))  # 4 = critical (QLoRA); 2 = warn (the optional bf16 LoRA)
    if pressure_level() >= abort_at:
        raise MemoryCritical(f"host memory pressure level {pressure_level()} >= {abort_at}; not starting")
    model, tok = load(cfg["base"])  # for QLoRA, a 4-bit MLX copy of the base (prepare_base.sh); LoRA stays bf16
    train_set, train_stats = load_rows(Path(cfg["data"]) / "train.jsonl", tok, cfg["max_seq_length"])
    val_set, val_stats = load_rows(Path(cfg["data"]) / "valid.jsonl", tok, cfg["max_seq_length"])
    print(json.dumps({"train": train_stats, "valid": val_stats}), flush=True)
    model.freeze()
    linear_to_lora_layers(model, cfg["lora_layers"], {"rank": cfg["rank"], "scale": cfg["scale"], "dropout": cfg["dropout"],
                                                      "keys": cfg.get("keys")})
    trainable = sum(v.size for _, v in __import__("mlx.utils", fromlist=["tree_flatten"]).tree_flatten(model.trainable_parameters()))
    epochs = float(cfg["epochs"])
    batch = int(cfg["batch_size"])
    accum = int(cfg.get("grad_accumulation_steps", 1))
    iters = args.iters or max(1, math.ceil(epochs * len(train_set) / batch))
    warmup = min(int(cfg.get("warmup", 0)), iters // 4)
    sched = optim.cosine_decay(cfg["learning_rate"], iters // accum, cfg["learning_rate"] * 0.1)
    if warmup:
        sched = optim.join_schedules([optim.linear_schedule(1e-7, cfg["learning_rate"], warmup // accum or 1), sched],
                                     [warmup // accum or 1])
    opt = optim.AdamW(learning_rate=sched, weight_decay=cfg.get("weight_decay", 0.0))
    targs = TrainingArgs(batch_size=batch, iters=iters, val_batches=-1, steps_per_report=cfg["steps_per_report"],
                         steps_per_eval=cfg["steps_per_eval"], steps_per_save=cfg["steps_per_eval"],
                         max_seq_length=cfg["max_seq_length"], adapter_file=str(out / "adapters.safetensors"),
                         grad_checkpoint=bool(cfg.get("grad_checkpoint", True)), grad_accumulation_steps=accum)
    (out / "adapter_config.json").write_text(json.dumps({
        "fine_tune_type": "lora", "base_quantization": cfg.get("base_quantization"), "num_layers": cfg["lora_layers"], "model": cfg["base"],
        "lora_parameters": {"rank": cfg["rank"], "scale": cfg["scale"], "dropout": cfg["dropout"], "keys": cfg.get("keys")},
    }, indent=1))
    rec = Recorder(abort_at)
    started = time.time()
    train(model=model, optimizer=opt, train_dataset=train_set, val_dataset=val_set, args=targs, training_callback=rec)
    final_val = evaluate(model=model, dataset=val_set, batch_size=batch, num_batches=-1,
                         max_seq_length=cfg["max_seq_length"])
    # checkpoints: <iter>_adapters.safetensors every steps_per_eval. train() reports validation at the top of loop
    # iteration i as "iteration i-1" (the weights after i-1 updates) and saves after update i, so the report labelled
    # i-1 belongs to checkpoint i (one update apart).
    best = None
    for v in rec.val:
        it = int(v.get("iteration", 0)) + 1
        ckpt = out / f"{it:07d}_adapters.safetensors"
        if it > 0 and ckpt.is_file() and (best is None or v["val_loss"] < best[1]):
            best = (it, v["val_loss"], ckpt)
    if best is None or final_val < best[1]:
        best = (iters, float(final_val), out / "adapters.safetensors")
    shutil.copy(best[2], out / "best_adapters.safetensors")
    metrics = {"config": cfg, "iters": iters, "trainable_parameters": int(trainable), "train_data": train_stats,
               "valid_data": val_stats, "train_curve": rec.train, "val_curve": rec.val, "final_val_loss": float(final_val),
               "best": {"iteration": best[0], "val_loss": best[1]}, "wall_seconds": round(time.time() - started, 1),
               "peak_memory_gb": round(mx.get_peak_memory() / 1e9, 2),
               "max_pressure_level": rec.max_pressure}
    (out / "metrics.json").write_text(json.dumps(metrics, indent=1))
    print(json.dumps({"best": metrics["best"], "wall_seconds": metrics["wall_seconds"], "peak_gb": metrics["peak_memory_gb"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
