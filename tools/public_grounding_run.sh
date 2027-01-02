#!/usr/bin/env bash
# Offline public-grounding study: stock E2B and LoRA arms at public shares SHARES (default 0%, 30%, and 30% without
# the research_only Mind2Web rows), equal steps.
#
#   MLX_PY=<venv with mlx_lm>/bin/python TRAINER=<planner/finetune/train_mlx.py> tools/public_grounding_run.sh
#
# Hold the shared host lock (/tmp/tg-llama.lock) before calling this. Each call does pending work in order and
# returns before BUDGET_MIN minutes (background jobs die after 2 h), so call it again until it prints "all done".
# Training uses the trainer's --chunk resume. Every step checks host memory pressure first and stops on critical.
# Inputs: runs/planner-sft/native-v1, runs/planner-sft/public-grounding (tools/public_grounding_convert.py build),
# runs/planner-ft/base/e2b-q4 (prepare_base.sh). Outputs: runs/planner-ft-public/ (gitignored).
set -euo pipefail
cd "$(dirname "$0")/.."
: "${MLX_PY:?set MLX_PY}" "${TRAINER:?set TRAINER}"
BUDGET_MIN=${BUDGET_MIN:-100}
ITERS=${ITERS:-480}
CHUNK=${CHUNK:-240}
MAX_SEQ=${MAX_SEQ:-6144}
OUT=runs/planner-ft-public
BASE=runs/planner-ft/base/e2b-q4
EVAL=runs/planner-sft/public-grounding/eval
START=$(date +%s)
mkdir -p "$OUT/eval" "$OUT/configs"

left() { echo $(( BUDGET_MIN - ( $(date +%s) - START ) / 60 )); }
pressure() { sysctl -n kern.memorystatus_vm_pressure_level 2>/dev/null || echo 0; }
guard() {
  if [ "$(pressure)" -ge 4 ]; then echo "memory pressure critical; stopping"; exit 3; fi
  if [ "$(left)" -lt "$1" ]; then echo "time budget: $(left) min left, next step needs ~$1; call again"; exit 0; fi
}

evaluate() {  # name adapter-dir|"" data out
  local out=$OUT/eval/$1-$4.json
  [ -s "$out" ] && return 0
  guard 30
  local adapter=()
  [ -n "$2" ] && adapter=(--adapter "$2")
  echo "eval $1 on $4"
  "$MLX_PY" -m tools.public_grounding_eval --data "$3" --mlx "$BASE" ${adapter[@]+"${adapter[@]}"} --out "$out.part"
  mv "$out.part" "$out"
}

config() {  # share-tag
  local cfg=$OUT/configs/e2b-pg$1.json
  [ -s "$cfg" ] || cat > "$cfg" <<EOF
{"name": "e2b-pg$1", "base": "$BASE",
 "base_quantization": {"bits": 4, "group_size": 64, "mode": "affine", "tool": "mlx_lm convert -q"},
 "base_repo": "google/gemma-4-E2B-it", "base_revision": "4adf15748de9e1a0097b6274cee9c15836c41c37",
 "data": "$OUT/mix-$1", "out": "$OUT/train/e2b-pg$1", "seed": 17,
 "lora_layers": -1, "rank": 16, "scale": 2.0, "dropout": 0.05,
 "keys": ["self_attn.q_proj", "self_attn.k_proj", "self_attn.v_proj", "self_attn.o_proj", "mlp.gate_proj", "mlp.up_proj", "mlp.down_proj"],
 "learning_rate": 0.0001, "weight_decay": 0.0, "warmup": 40, "epochs": 1, "batch_size": 1, "grad_accumulation_steps": 4,
 "max_seq_length": $MAX_SEQ, "grad_checkpoint": true, "steps_per_report": 40, "steps_per_eval": 240, "steps_per_save": 240,
 "val_batches": 24, "cache_limit_gb": 2,
 "format": "native-v1 train + public grounding, arm $1 (tools/public_grounding_convert.py mix; c = no Mind2Web)"}
EOF
  echo "$cfg"
}

train() {  # share-tag
  local cfg; cfg=$(config "$1")
  while [ ! -s "$OUT/train/e2b-pg$1/metrics.json" ]; do
    guard 75
    echo "train e2b-pg$1 (chunk $CHUNK of $ITERS)"
    "$MLX_PY" "$TRAINER" --config "$cfg" --iters "$ITERS" --chunk "$CHUNK"
  done
}

evaluate stock "" "$EVAL/native-valid-act-ref.jsonl" native-act-ref
evaluate stock "" "$EVAL/public-eval.jsonl" public
# arm tags: NN = NN% public from all sources; NNc = NN% from the licence-clean (train_ok) sources only, no Mind2Web
for share in ${SHARES:-00 30 30c}; do
  if [ ! -s "$OUT/mix-$share/train.jsonl" ]; then
    pct=${share%c}; extra=()
    [ "$share" != "$pct" ] && extra=(--exclude-sources mind2web)
    uv run python -m tools.public_grounding_convert mix --share "0.$pct" ${extra[@]+"${extra[@]}"} --out "$OUT/mix-$share"
  fi
  train "$share"
  evaluate "pg$share" "$OUT/train/e2b-pg$share" "$EVAL/native-valid-act-ref.jsonl" native-act-ref
  evaluate "pg$share" "$OUT/train/e2b-pg$share" "$EVAL/public-eval.jsonl" public
done
if [ "${FULL_NATIVE:-0}" = 1 ]; then
  for arm in stock $(for s in ${SHARES:-00 30 30c}; do echo pg$s; done); do
    adapter=""
    [ "$arm" != stock ] && adapter=$OUT/train/e2b-$arm
    evaluate "$arm" "$adapter" runs/planner-sft/native-v1/valid.jsonl native-full
  done
fi
echo "all done"
