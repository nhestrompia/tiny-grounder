#!/bin/bash
# Six-arm WebArena DEV comparison: one CLI agent, one fresh site state per attempt, arms interleaved per task and
# rotated so no arm always pays first-attempt or reset cost. Usage:
#   AGENT=claude:claude-haiku-5-5 bash runs/webarena/compare/run.sh
set -euo pipefail
cd "$(dirname "$0")/../../.."

OUT=${OUT:-runs/webarena/compare}
TASKS_FILE=${TASKS_FILE:-runs/webarena/compare/tasks.yaml}
LOG=$OUT/compare.log
AGENT=${AGENT:?set AGENT, e.g. claude:claude-haiku-5-5}
BINDER=${BINDER:-none}
GOAL_CONTEXT=${GOAL_CONTEXT:-off}
LOCK=$OUT/.lock
read -r -a ARMS <<< "${ARMS_LIST:-grounder pw-mcp pw-mcp-compact agent-browser wdio-mcp cdt-mcp}"
mkdir -p "$OUT"
mkdir "$LOCK" 2>/dev/null || { echo "another compare loop is running ($LOCK)"; exit 1; }
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT
export MCP_TIMEOUT=180000
mkdir -p "$OUT/logs"
: >> "$LOG"

all_tasks() { uv run python -c 'import sys, yaml; print(" ".join(t["id"] for t in yaml.safe_load(open(sys.argv[1]))))' "$TASKS_FILE"; }
TASKS=${TASKS:-$(all_tasks)}
TASK_IDS=()
for task in $TASKS; do TASK_IDS+=("$task"); done
if [ "${#TASK_IDS[@]}" -eq 0 ] || [ "${#ARMS[@]}" -eq 0 ]; then
  echo "EMPTY_SELECTION" >> "$LOG"
  exit 1
fi
rid_for() { printf '%s__%s__%s__0' "${AGENT//:/-}" "$2" "$1"; }

rate_limited() {
  RECORD="$OUT/logs/$1" uv run python - <<'PY'
import glob, json, os, re
base = os.environ["RECORD"]
parts = []  # only the agent's own error/result events; page text in tool results must never count
try:
    parts.append(json.load(open(base + ".json")).get("agent_error") or "")
except (OSError, ValueError):
    pass
for path in glob.glob(glob.escape(base) + "__*.agent.jsonl"):
    for line in open(path, errors="ignore"):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        # only events the CLI itself marks as failures; a successful result's usage counters (e.g. 42953 tokens)
        # once matched the "usage ... 429" pattern
        failed = event.get("type") in {"error", "turn.failed"} or (event.get("type") == "result" and event.get("is_error"))
        if failed:
            parts.append(json.dumps(event))
text = "\n".join(parts).lower()
hit = any(n in text for n in ("usage limit", "rate limit", "rate_limit", "too many requests")) or (
    "hit your" in text and "limit" in text) or bool(re.search(r"(?:rate|usage|quota|limit).{0,80}429", text))
raise SystemExit(0 if hit else 1)
PY
}

mcp_was_ready() {
  RECORD="$OUT/logs/$1.json" uv run python -c 'import json, os, sys; sys.exit(0 if json.load(open(os.environ["RECORD"])).get("mcp_ready") else 1)'
}

remove_attempt() {  # archive, not delete, so a flagged attempt can be inspected; launch logs carry __<launch-id>
  mkdir -p "$OUT/limited"
  for f in "$OUT/logs/$1".json "$OUT/logs/$1".har "$OUT/logs/$1"__*.jsonl; do
    if [ -e "$f" ]; then mv "$f" "$OUT/limited/"; fi
  done
}

arm_spec() {
  if [ "$1" = grounder ]; then printf 'grounder=grounder-mcp'; else printf '%s' "$1"; fi
}

# Retire the entire previous publication before reading any possibly damaged attempt.
# cli_bench publishes provisional results during the sweep. Only the final join is official.
for artifact in results.md runs.jsonl scores.jsonl; do
  if [ -f "$OUT/$artifact" ]; then
    mkdir -p "$OUT/previous"
    mv -f "$OUT/$artifact" "$OUT/previous/$artifact"
  fi
done
echo "COMPARE_START $AGENT tasks=$(echo $TASKS | wc -w | tr -d ' ') arms=${ARMS[*]} $(date)" >> "$LOG"
task_index=-1
for task in "${TASK_IDS[@]}"; do
  task_index=$((task_index + 1))
  for position in $(seq 0 $((${#ARMS[@]} - 1))); do
    arm_index=$(( (task_index + position) % ${#ARMS[@]} ))
    arm=${ARMS[$arm_index]}
    spec=$(arm_spec "$arm")
    rid=$(rid_for "$task" "$arm")
    if [ -f "$OUT/logs/$rid.json" ]; then
      if mcp_was_ready "$rid" && ! rate_limited "$rid"; then
        echo "SKIP_EXISTING $rid" >> "$LOG"
        continue
      fi
      remove_attempt "$rid"
      echo "INVALID_EXISTING $rid archived" >> "$LOG"
    fi
    completed=false
    for retry in $(seq 1 12); do
      uv run --extra demo python -m tools.webarena_smoke16 ensure-state >> "$LOG" 2>&1 || { echo "RESET_FAILED $rid" >> "$LOG"; exit 1; }
      uv run --extra demo python -m demo.cli_bench --out "$OUT" --tasks-file "$TASKS_FILE" --tasks "$task" \
        --agents "$AGENT" --arms "$spec" --grounder-profile full \
        --grounder-binder "$BINDER" --grounder-context "$GOAL_CONTEXT" --parallel 1 --live \
        --repeats 1 --timeout 900 --max-calls 80 >> "$LOG" 2>&1 || { echo "CLI_FAILED $rid" >> "$LOG"; exit 1; }
      if ! mcp_was_ready "$rid"; then  # infrastructure failure, not an agent result: archive and stop loudly
        remove_attempt "$rid"
        echo "MCP_NOT_READY $rid archived; aborting $(date)" >> "$LOG"
        exit 1
      fi
      if rate_limited "$rid"; then
        remove_attempt "$rid"
        echo "LIMIT_HIT $rid retry in 30 min $(date)" >> "$LOG"
        if [ "$retry" -lt 12 ]; then sleep 1800; fi
        continue
      fi
      echo "DONE $rid $(date)" >> "$LOG"
      completed=true
      break
    done
    if [ "$completed" != true ]; then
      echo "RETRIES_EXHAUSTED $rid $(date)" >> "$LOG"
      exit 1
    fi
  done
done
# A resumed selection may skip every attempt. Refresh its provisional report as well, so a scoring failure
# cannot leave an older final report looking like the current result.
uv run --extra demo python -m demo.cli_report --out "$OUT" >> "$LOG" 2>&1 || {
  echo "REPORT_FAILED" >> "$LOG"
  exit 1
}
uv run --extra demo python -m tools.webarena score "$OUT" \
  --tasks "${TASK_IDS[@]}" --agents "$AGENT" --arms "${ARMS[@]}" >> "$LOG" 2>&1 || {
  echo "SCORE_FAILED" >> "$LOG"
  exit 1
}
uv run --extra demo python -m demo.cli_report --out "$OUT" >> "$LOG" 2>&1 || {
  echo "REPORT_FAILED" >> "$LOG"
  exit 1
}
echo "COMPARE_ALL_DONE $AGENT $(date)" >> "$LOG"
