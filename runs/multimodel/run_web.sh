#!/bin/bash
# Multi-model WebArena DEV pilot: one model per invocation, arms interleaved and rotated per task, same neutral
# cli_bench prompt and server argv per arm as the claude backend. Several models may run at once (the compare tasks
# are read-only); the state check/reset is serialized with a lock. Resumable: finished attempts are skipped.
#   MODEL=gpt-6-luna-low-priority OUT=runs/multimodel/web-2026-12-18 bash runs/multimodel/run_web.sh
cd "$(dirname "$0")/../.."
set -uo pipefail

MODEL=${MODEL:?set MODEL}
BACKEND=${BACKEND:-devin}
OUT=${OUT:?set OUT}
TASKS_FILE=${TASKS_FILE:-$OUT/tasks.yaml}
read -r -a ARMS <<< "${ARMS_LIST:-grounder pw-mcp pw-mcp-compact agent-browser wdio-mcp cdt-mcp}"
TASKS=${TASKS:?set TASKS}
EARLY_STOP_TASKS=${EARLY_STOP_TASKS:-2}
LOG=$OUT/run-$MODEL.log
STATE_LOCK=$OUT/.state-lock
mkdir -p "$OUT/logs"
export MCP_TIMEOUT=180000
export PATH="$PWD/.venv/bin:$PATH"
AGENT="$BACKEND:$MODEL"
rid_for() { printf '%s__%s__%s__0' "${AGENT//:/-}" "$2" "$1"; }
arm_spec() { if [ "$1" = grounder ]; then printf 'grounder=grounder-mcp'; else printf '%s' "$1"; fi; }

ensure_state() {
  until mkdir "$STATE_LOCK" 2>/dev/null; do sleep 2; done
  .venv/bin/python -m tools.webarena_smoke16 ensure-state >> "$LOG" 2>&1
  local rc=$?
  rmdir "$STATE_LOCK"
  return $rc
}

passes() {
  .venv/bin/python - "$OUT/logs" "${AGENT//:/-}" <<'PY'
import glob, json, sys
print(sum(json.load(open(p)).get("success", False) for p in glob.glob(f"{sys.argv[1]}/{sys.argv[2]}__*__0.json")))
PY
}

rate_limited() {
  .venv/bin/python - "$OUT/logs/$1.json" <<'PY'
import json, re, sys
rec = json.load(open(sys.argv[1]))
sys.exit(0 if re.search(r"rate limit|usage limit|quota", rec.get("cli_error") or "", re.I) else 1)
PY
}

echo "START $AGENT arms=${ARMS[*]} $(date)" >> "$LOG"
task_index=-1
for task in $TASKS; do
  task_index=$((task_index + 1))
  if [ "$task_index" = "$EARLY_STOP_TASKS" ] && [ "$(passes)" = 0 ]; then
    echo "EARLY_STOP $AGENT 0 passes on first $EARLY_STOP_TASKS tasks across all arms $(date)" >> "$LOG"
    exit 3
  fi
  for position in $(seq 0 $((${#ARMS[@]} - 1))); do
    arm=${ARMS[$(( (task_index + position) % ${#ARMS[@]} ))]}
    rid=$(rid_for "$task" "$arm")
    [ -f "$OUT/logs/$rid.json" ] && { echo "SKIP_EXISTING $rid" >> "$LOG"; continue; }
    for retry in $(seq 1 20); do
    ensure_state || { echo "RESET_FAILED $rid" >> "$LOG"; exit 1; }
    .venv/bin/python -m demo.cli_bench --out "$OUT" --tasks-file "$TASKS_FILE" --tasks "$task" \
      --agent-backend "$BACKEND" --agent-model "$MODEL" --arms "$(arm_spec "$arm")" --grounder-profile full \
      --grounder-binder none --grounder-context off --parallel 1 --live \
      --repeats 1 --timeout 900 --max-calls 80 >> "$LOG" 2>&1 || { echo "CLI_FAILED $rid" >> "$LOG"; exit 1; }
    if rate_limited "$rid"; then  # the attempt never got a fair run: archive it and retry after a pause
      mkdir -p "$OUT/limited"
      for f in "$OUT/logs/$rid".json "$OUT/logs/$rid"__*; do [ -e "$f" ] && mv "$f" "$OUT/limited/"; done
      echo "LIMIT_HIT $rid retry $retry $(date)" >> "$LOG"
      sleep 60
      continue
    fi
    echo "DONE $rid $(date)" >> "$LOG"
    break
    done
  done
done
echo "ALL_DONE $AGENT $(date)" >> "$LOG"
