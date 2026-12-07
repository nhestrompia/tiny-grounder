#!/usr/bin/env bash
# Rebuild binder v2 data and retrain both small arms. If the operator has written
# runs/binder/llm-responses-v2.jsonl, those labels are parsed before dataset construction.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

DATASET="${BINDER_V2_DATASET:-runs/binder/dataset-v2-synth.jsonl}"
OUT_ROOT="${BINDER_V2_MODEL_ROOT:-runs/binder/models}"
EPOCHS_TINY="${BINDER_V2_EPOCHS_TINY:-8}"
EPOCHS_SCRATCH="${BINDER_V2_EPOCHS_SCRATCH:-8}"
CATALOG_V2_WEIGHT="${BINDER_V2_CATALOG_WEIGHT:-2.5}"
LLM_CATALOG_WEIGHT="${BINDER_V2_LLM_CATALOG_WEIGHT:-0.5}"
SILVER_WEIGHT="${BINDER_V2_SILVER_WEIGHT:-2.0}"
INCLUDE_LOSS_WEIGHT="${BINDER_V2_INCLUDE_LOSS:-0}"
SYNTH_V2_GROUPS="${BINDER_V2_SYNTH_GROUPS:-55}"

if [[ -f runs/binder/llm-responses-v2.jsonl && -f runs/binder/llm-prompts-v2.jsonl ]]; then
  uv run python tools/binder_llm_label.py parse \
    --prompts runs/binder/llm-prompts-v2.jsonl \
    --responses runs/binder/llm-responses-v2.jsonl \
    --out runs/binder/llm-records-v2.jsonl
fi

SILVER_ARGS=()
if [[ "${BINDER_V2_SILVER:-0}" == "1" && -f runs/binder/llm-collections-v2-typefix.jsonl ]]; then
  uv run python tools/binder_real_labels.py build \
    --collections runs/binder/llm-collections-v2-typefix.jsonl \
    --out runs/binder/silver-records.jsonl
  SILVER_ARGS=(--silver)
fi

uv run python tools/binder_dataset.py build \
  --synth-count 1500 --synth-v2-groups "$SYNTH_V2_GROUPS" ${SILVER_ARGS[@]+"${SILVER_ARGS[@]}"} \
  --out "$DATASET" --stats runs/binder/stats-v2-synth.json
uv run python tools/binder_dataset.py check --dataset "$DATASET"

if [[ "${BINDER_V2_SKIP_TRAIN:-0}" != "1" ]]; then
  TINY_OUT="${BINDER_V2_TINY_OUT:-$OUT_ROOT/binder-v2-pipeline-tiny}"
  SCRATCH_OUT="${BINDER_V2_SCRATCH_OUT:-$OUT_ROOT/binder-v2-pipeline-scratch}"
  uv run python tools/train_binder.py train --dataset "$DATASET" \
    --model-name cross-encoder/ms-marco-TinyBERT-L2-v2 --epochs "$EPOCHS_TINY" \
    --learning-rate 2e-5 --catalog-v2-weight "$CATALOG_V2_WEIGHT" \
    --llm-catalog-weight "$LLM_CATALOG_WEIGHT" --silver-weight "$SILVER_WEIGHT" --include-loss-weight "$INCLUDE_LOSS_WEIGHT" --out "$TINY_OUT"
  uv run python tools/train_binder.py tune-threshold --model-dir "$TINY_OUT" --dataset "$DATASET"
  uv run python tools/train_binder.py train --dataset "$DATASET" --scratch \
    --epochs "$EPOCHS_SCRATCH" --learning-rate 5e-4 --catalog-v2-weight "$CATALOG_V2_WEIGHT" \
    --llm-catalog-weight "$LLM_CATALOG_WEIGHT" --silver-weight "$SILVER_WEIGHT" --include-loss-weight "$INCLUDE_LOSS_WEIGHT" --out "$SCRATCH_OUT"
  uv run python tools/train_binder.py tune-threshold --model-dir "$SCRATCH_OUT" --dataset "$DATASET"
  uv run python tools/binder_eval.py evaluate --model "$TINY_OUT" \
    --train-dataset "$DATASET" --out runs/binder/eval-results-v2-tiny.json
  uv run python tools/binder_eval.py evaluate --model "$SCRATCH_OUT" \
    --train-dataset "$DATASET" --out runs/binder/eval-results-v2-scratch.json
fi
