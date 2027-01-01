"""An MLX LoRA adapter (tools/voice_distill_train.py) as a Hugging Face PEFT adapter, for llama.cpp's
convert_lora_to_gguf.py; llama-server then applies it with --lora on the pinned base GGUF (no fused model on disk).

    python -I tools/voice_lora_to_peft.py ADAPTER.safetensors ADAPTER_CONFIG.json OUT_DIR

MLX keeps lora_a as (in, r) and lora_b as (r, out) and adds scale * (x @ a @ b); PEFT keeps lora_A as (r, in) and
lora_B as (out, r) with scaling lora_alpha / r, so the matrices are transposed and lora_alpha = scale * r.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from safetensors.numpy import load_file, save_file


def main(argv: list[str]) -> int:
    weights, cfg_path, out = load_file(argv[1]), json.loads(Path(argv[2]).read_text()), Path(argv[3])
    lp = cfg_path["lora_parameters"]
    r, scale = int(lp["rank"]), float(lp["scale"])
    out.mkdir(parents=True, exist_ok=True)
    peft: dict[str, np.ndarray] = {}
    modules: set[str] = set()
    for k, v in weights.items():
        # language_model.model.layers.N.<mod>.lora_a  ->  base_model.model.model.language_model.layers.N.<mod>.lora_A.weight
        stem, part = k.rsplit(".", 1)
        assert stem.startswith("language_model.model."), k
        name = "base_model.model.model.language_model." + stem[len("language_model.model."):]
        modules.add(stem.rsplit(".", 1)[1])
        peft[name + (".lora_A.weight" if part == "lora_a" else ".lora_B.weight")] = np.ascontiguousarray(v.T.astype(np.float32))
    save_file(peft, str(out / "adapter_model.safetensors"))
    (out / "adapter_config.json").write_text(json.dumps({
        "peft_type": "LORA", "r": r, "lora_alpha": scale * r, "lora_dropout": 0.0, "bias": "none",
        "target_modules": sorted(modules), "task_type": "CAUSAL_LM", "base_model_name_or_path": "google/gemma-4-E2B-it"},
        indent=1))
    print(len(peft), "tensors, r", r, "alpha", scale * r)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
