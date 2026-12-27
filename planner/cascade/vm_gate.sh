#!/bin/zsh
# VM gate for the cascade: one task at a time under the shared VM lock, the two arms interleaved per task.
#   planner/cascade/vm_gate.sh mac|windows OUTROOT ARM_A ARM_B [MAX_SECONDS]
# The caller serves the model (llama-server on :8091, holding /tmp/tg-llama.lock). Resumable: a task/arm pair with a
# line in OUTROOT/<plat>/done.txt is skipped. Env: macOS needs MACVM_HOST/MACVM_KEY, Windows WINVM_KEY (and
# WINVM_KNOWN_HOSTS if set); they are read from the environment, never printed.
set -u
PLAT=$1; OUT=$2; A=$3; B=$4; MAXS=${5:-6600}
ROOT=${0:A:h:h:h}
cd $ROOT
BRANCH=$(git branch --show-current)
START=$SECONDS
if [[ $PLAT == mac ]]; then
  LOCK=/tmp/tg-macvm.lock
  TASKS=(${=$(uv run --extra demo python -c "
import json
t=json.load(open('demo/macapps/tasks.json')); t=t['tasks'] if isinstance(t,dict) else t
print(' '.join(x['id'] for x in t if x.get('split','dev')=='dev' and not x.get('held_out') and x.get('available',True)))")})
else
  LOCK=/tmp/tg-winvm.lock
  TASKS=(${=$(uv run --extra demo python -c "
from demo.winapps.families import PILOT; print(' '.join(f'{f}-{k}' for k in (1,2,3) for f in PILOT))")})
fi
mkdir -p $OUT/$PLAT
touch $OUT/$PLAT/done.txt
i=0
for T in $TASKS; do
  i=$((i+1))
  if (( i % 2 )); then ARMS=($A $B); else ARMS=($B $A); fi
  for ARM in $ARMS; do
    grep -qx "$ARM $T" $OUT/$PLAT/done.txt && continue
    (( SECONDS - START > MAXS )) && { echo "time budget used; stopping before $ARM $T"; exit 0; }
    until mkdir $LOCK 2>/dev/null; do sleep 20; done
    echo "$BRANCH vm-gate $PLAT $ARM $T $(date)" > $LOCK/owner
    trap "rm -f $LOCK/owner; rmdir $LOCK 2>/dev/null" EXIT INT TERM
    if [[ $PLAT == mac ]]; then
      uv run --extra demo python -m demo.macapps.bench --agent planner:$ARM --tasks $T --repeats 1 --out $OUT/$PLAT/$ARM \
        > $OUT/$PLAT/$ARM-$T.log 2>&1
    else
      uv run --extra demo python -m demo.winapps.bench --agent planner:$ARM --tasks-file demo/winapps/planner_families.json \
        --tasks $T --repeats 1 --out $OUT/$PLAT/$ARM > $OUT/$PLAT/$ARM-$T.log 2>&1
    fi
    rc=$?
    rm -f $LOCK/owner; rmdir $LOCK 2>/dev/null
    trap - EXIT INT TERM
    echo "$ARM $T rc=$rc $(date +%H:%M:%S)"
    [[ $rc == 0 ]] && echo "$ARM $T" >> $OUT/$PLAT/done.txt
    sleep 30
  done
done
echo "gate $PLAT complete"
