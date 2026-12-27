#!/bin/zsh
# usage: train-chunk.sh CONFIG TAG [CHUNK]  -- one resumable chunk (< 2 h); the llama lock stays held across chunks
cd "$(dirname "$0")/../.."
CFG=$1; TAG=$2; CHUNK=${3:-380}
L=/tmp/tg-llama.lock
if ! grep -q "^t3/planner-finetune $TAG training" $L/owner 2>/dev/null; then
  until mkdir $L 2>/dev/null; do sleep 30; done
  echo "t3/planner-finetune $TAG training $(date)" > $L/owner
fi
echo "== chunk $TAG $(date) pressure=$(sysctl -n kern.memorystatus_vm_pressure_level)"
.venv-mlx/bin/python planner/finetune/train_mlx.py --config $CFG --chunk $CHUNK
rc=$?
OUT=$(python3 -c "import json;print(json.load(open('$CFG'))['out'])")
if [ $rc -ne 0 ] || [ -f $OUT/metrics.json ]; then rm -f $L/owner; rmdir $L; fi  # release when finished or failed
echo "== chunk done $(date) rc=$rc"; exit $rc
