#!/bin/zsh
# 4-bit MLX copy of a planner base for QLoRA (host memory rules out a bf16 LoRA while the eval VMs are up).
#   planner/finetune/prepare_base.sh <hf-snapshot-dir> <out-dir>
set -euo pipefail
.venv-mlx/bin/python -m mlx_lm convert --hf-path "$1" --mlx-path "$2" -q --q-bits 4 --q-group-size 64
