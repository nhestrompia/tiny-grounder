#!/bin/bash
# Multi-model macOS app pilot: per task, every model runs every arm (arms rotated per task by demo.macapps.bench,
# model order rotated per task). One GUI VM, so attempts are serial. Resumable: finished attempts are skipped.
#   OUT=runs/multimodel/mac-2026-12-18 TASKS="1 3 4" bash runs/multimodel/run_mac.sh
cd "$(dirname "$0")/../.."
set -uo pipefail

OUT=${OUT:?set OUT}
TASKS=${TASKS:?set TASKS}
read -r -a MODELS <<< "${MODELS:-claude-haiku-5-5-low gpt-6-1-terra-low-priority gpt-6-luna-low-priority gemini-3-8-flash-low}"
ARMS=${ARMS:-tiny-grounder computer-use-mcp cua-driver agent-desktop peekaboo}
EARLY_STOP_TASKS=${EARLY_STOP_TASKS:-2}
K=${MACVM_SSH_DIR:-$HOME/Projects/tiny-grounder/runs/macvm/ssh}
export MACVM_HOST=${MACVM_HOST:-192.168.65.2} MACVM_KEY=$K/id_ed25519 MACVM_KNOWN_HOSTS=$K/known_hosts MACVM_USER=testtt
LOG=$OUT/run.log
mkdir -p "$OUT/logs"

passes() {
  .venv/bin/python - "$OUT/logs" "devin-$1" <<'PY'
import glob, json, sys
print(sum(json.load(open(p)).get("success", False) for p in glob.glob(f"{sys.argv[1]}/{sys.argv[2]}__*__0.json")))
PY
}

deploy=""
stopped=" "
echo "START models=${MODELS[*]} arms=$ARMS tasks=$TASKS $(date)" >> "$LOG"
task_index=-1
for task in $TASKS; do
  task_index=$((task_index + 1))
  for position in $(seq 0 $((${#MODELS[@]} - 1))); do
    model=${MODELS[$(( (task_index + position) % ${#MODELS[@]} ))]}
    case "$stopped" in *" $model "*) continue ;; esac
    if [ "$task_index" -ge "$EARLY_STOP_TASKS" ] && [ "$(passes "$model")" = 0 ]; then
      stopped="$stopped$model "
      echo "EARLY_STOP $model 0 passes on first $EARLY_STOP_TASKS tasks across all arms $(date)" >> "$LOG"
      continue
    fi
    for retry in $(seq 1 6); do  # bench exits 2 on a rate/quota-invalid attempt and re-runs it on resume
      # shellcheck disable=SC2086
      .venv/bin/python -m demo.macapps.bench --out "$OUT" --agent-backend devin --agent-model "$model" \
        --tools $ARMS --tasks "$task" --split dev --repeats 1 $deploy > "$OUT/.last.log" 2>&1
      rc=$?
      cat "$OUT/.last.log" >> "$LOG"
      grep -q Traceback "$OUT/.last.log" && rc=9
      [ $rc = 2 ] || break
      echo "LIMIT_HIT $model $task retry $retry $(date)" >> "$LOG"
      [ "$retry" = 6 ] && break
      sleep "$((15 << (retry - 1)))"
    done
    [ $rc = 2 ] && { echo "QUOTA_STOP $model $(date)" >> "$LOG"; stopped="$stopped$model "; }
    [ $rc -gt 2 ] && { echo "BENCH_FAILED rc=$rc $model $task $(date)" >> "$LOG"; exit 1; }
    deploy="--no-deploy"
  done
done
echo "ALL_DONE $(date)" >> "$LOG"
