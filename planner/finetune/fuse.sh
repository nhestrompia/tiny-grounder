#!/bin/zsh
# Fuse a QLoRA adapter into its 4-bit base, dequantized to bf16, ready for llama.cpp's convert_hf_to_gguf.py.
#   planner/finetune/fuse.sh <q4-base> <adapter-dir> <out-dir>
set -euo pipefail
work=$(mktemp -d)
cp "$2/adapter_config.json" "$work/"
cp "$2/best_adapters.safetensors" "$work/adapters.safetensors"
.venv-mlx/bin/python -m mlx_lm fuse --model "$1" --adapter-path "$work" --save-path "$3" --dequantize
