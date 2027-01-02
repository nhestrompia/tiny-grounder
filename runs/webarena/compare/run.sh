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

attempt_state() {
  RECORD="$OUT/logs/$1" uv run python - <<'PY'
import glob, json, os, re
from pathlib import Path
from demo.benchmark_attempts import authentication_failed, load_attempt, zero_usage_launch

base = os.environ["RECORD"]
try:
    record = load_attempt(Path(base + ".json"))
except (OSError, RuntimeError, ValueError):
    print("unverified")
    raise SystemExit
if record is None:
    print("unverified")
    raise SystemExit
parts = [record.get("agent_error") or ""]  # never inspect tool results for rate limits
for path in glob.glob(glob.escape(base) + "__*.agent.jsonl"):
    if record.get("launch_id") and os.path.basename(path) != record["launch_id"] + ".agent.jsonl":
        continue
    api_limit = False
    for line in open(path, encoding="utf-8", errors="ignore"):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "assistant" and event.get("is_api_error_message"):
            api_limit |= event.get("error") == "rate_limit" or event.get("api_error_status") == 429
        if event.get("type") == "result" and not event.get("is_error"):
            api_limit = False
        # only events the CLI itself marks as failures; a successful result's usage counters (e.g. 42953 tokens)
        # once matched the "usage ... 429" pattern
        failed = event.get("type") in {"error", "turn.failed"} or (event.get("type") == "result" and event.get("is_error"))
        if failed:
            parts.append(json.dumps(event))
    if api_limit:
        parts.append("rate_limit")
text = "\n".join(parts).lower()
hit = any(n in text for n in ("usage limit", "rate limit", "rate_limit", "too many requests")) or (
    "hit your" in text and "limit" in text) or bool(re.search(r"(?:rate|usage|quota|limit).{0,80}429", text))
if authentication_failed(record):
    if zero_usage_launch(record):
        print("auth_refused")
    else:
        print("auth_interrupted" if record.get("mcp_ready") is True else "limited_unverified")
elif record.get("mcp_ready") is not True:
    if zero_usage_launch(record):
        print("refused" if hit else "unready")
    else:
        print("limited_unverified" if hit else "unverified")
elif hit:
    print("refused" if zero_usage_launch(record) else "interrupted")
else:
    print("ready")
PY
}

require_verified_attempt() {
  case "$1" in
    unverified|limited_unverified)
      echo "UNVERIFIED_ATTEMPT $2 retained; inspect readiness and usage before continuing" >> "$LOG"
      if [ "$1" = limited_unverified ]; then exit 2; fi
      exit 1 ;;
  esac
}

remove_attempt() {  # archive, not delete, so a flagged attempt can be inspected; launch logs carry __<launch-id>
  mkdir -p "$OUT/limited"
  local archive
  archive=$(mktemp -d "$OUT/limited/attempt.XXXXXXXX")
  for f in "$OUT/logs/$1".json "$OUT/logs/$1".har "$OUT/logs/$1"__*.jsonl; do
    if [ -e "$f" ]; then mv "$f" "$archive/"; fi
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
    traces=("$OUT/logs/$rid"__*.jsonl)
    if [ -f "$OUT/logs/$rid.json" ] || [ -f "${traces[0]}" ]; then
      state=$(attempt_state "$rid")
      require_verified_attempt "$state" "$rid"
      if [ "$state" = ready ] || [ "$state" = interrupted ] || [ "$state" = auth_interrupted ]; then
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
      state=$(attempt_state "$rid")
      require_verified_attempt "$state" "$rid"
      if [ "$state" = auth_refused ] || [ "$state" = auth_interrupted ]; then
        echo "AUTH_FAILED $rid retained; restore login before resuming $(date)" >> "$LOG"
        exit 2
      fi
      if [ "$state" = unready ]; then
        remove_attempt "$rid"
        echo "MCP_NOT_READY $rid archived; aborting $(date)" >> "$LOG"
        exit 1
      fi
      if [ "$state" = interrupted ]; then
        echo "LIMIT_AFTER_WORK $rid retained; resume after reset $(date)" >> "$LOG"
        exit 2
      fi
      if [ "$state" = refused ]; then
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
