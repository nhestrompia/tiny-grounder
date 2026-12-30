#!/bin/zsh
# GPU stages of the step-split pilot. Run each under the shared lock:
#   tools/step_split/with_lock.sh "<what>" tools/step_split/gpu.sh baselines|train <cfg>|export <cfg>|ft-eval <cfg>
# <cfg> names tools/step_split/configs/<cfg>.json (e4b-ss1, e4b-ss1-opus10, e2b-ss1).
# Own llama-server on port 8097 (never 8091). Everything heavy lives under runs/step-split-pilot/ (gitignored).
set -euo pipefail
cd "$(dirname $0)/../.."
R=runs/step-split-pilot
PY=planner/.venv/bin/python
MLX=${MLX_PY:-$HOME/Projects/tiny-grounder/.venv-mlx/bin/python}
CONVERT_PY=${CONVERT_PY:-$HOME/.unsloth/studio/unsloth_studio/bin/python}
LLAMA_CPP=${LLAMA_CPP:-$HOME/.unsloth/llama.cpp}
HF=$HOME/.cache/huggingface/hub
E2B_GGUF=$HF/models--ggml-org--gemma-4-E2B-it-GGUF/snapshots/2a8538c2e2d4687953a86c422c7c623cfd022880/gemma-4-E2B-it-Q4_0.gguf
E4B_GGUF=$HF/models--unsloth--gemma-4-E4B-it-GGUF/snapshots/bfc15c382204943c3a8fff0c750b94ae2364d7a3/gemma-4-E4B-it-Q4_K_M.gguf
PORT=8097
mkdir -p $R/logs

serve_eval() {  # <gguf> <name> <prompt>
  while lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; do sleep 1; done  # the previous server has exited
  llama-server -m "$1" --host 127.0.0.1 --port $PORT -c 8192 -ngl 99 --jinja -np 1 > $R/logs/server-$2.log 2>&1 &
  local pid=$!
  trap "kill $pid 2>/dev/null || true" EXIT
  for i in {1..120}; do curl -sf http://127.0.0.1:$PORT/health >/dev/null && break; sleep 1; done
  $PY -m tools.step_split.evaluate server --name $2 --prompt $3 --url http://127.0.0.1:$PORT | tee -a $R/logs/eval.log
  kill $pid; wait $pid 2>/dev/null || true
  trap - EXIT
}

case $1 in
  baselines)
    serve_eval $E2B_GGUF e2b-zs zeroshot
    serve_eval $E4B_GGUF e4b-zs zeroshot ;;
  train)
    $MLX planner/finetune/train_mlx.py --config tools/step_split/configs/$2.json 2>&1 | tee $R/logs/train-$2.log ;;
  export)
    T=$R/train/$2
    rm -rf $R/fused/$2 && mkdir -p $R/fused $R/gguf
    work=$(mktemp -d); cp $T/adapter_config.json $work/; cp $T/best_adapters.safetensors $work/adapters.safetensors
    $MLX -m mlx_lm fuse --model $(jq -r .base tools/step_split/configs/$2.json) --adapter-path $work \
      --save-path $R/fused/$2 --dequantize 2>&1 | tail -3
    PYTHONPATH=$LLAMA_CPP/gguf-py $CONVERT_PY $LLAMA_CPP/convert_hf_to_gguf.py $R/fused/$2 --outtype q8_0 \
      --outfile $R/gguf/$2-ft-q8_0.gguf 2>&1 | tail -3
    q=$([[ $2 == e4b* ]] && echo Q4_K_M || echo Q4_0)
    llama-quantize --allow-requantize $R/gguf/$2-ft-q8_0.gguf $R/gguf/$2-ft-$q.gguf $q 2>&1 | tail -1
    rm -rf $R/fused/$2 $R/gguf/$2-ft-q8_0.gguf ;;  # the host is short of disk
  ft-eval)
    q=$([[ $2 == e4b* ]] && echo Q4_K_M || echo Q4_0)
    serve_eval $R/gguf/$2-ft-$q.gguf $2-ft $([[ $2 == *-conv ]] && echo conv || echo ft) ;;
  wait-flag)  # hold until the offline data step writes its flag file
    until [[ -f $R/data/$2 ]]; do sleep 20; done ;;
esac
