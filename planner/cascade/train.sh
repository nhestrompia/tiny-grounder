#!/bin/zsh
# usage: planner/cascade/train.sh TASK MODEL NAME [train_encoder args]   (run from the repo root)
task=$1; model=$2; name=$3; shift 3
out=runs/planner-cascade/models/$task-$name
mkdir -p $out
uv run --no-project --with torch --with transformers --with onnx --with onnxscript --with 'tokenizers<1' \
  python planner/cascade/train_encoder.py --task $task --model $model --out $out "$@" >> $out/log.txt 2>&1
echo "exit $?" >> $out/log.txt
