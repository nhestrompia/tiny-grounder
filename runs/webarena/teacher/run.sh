#!/bin/bash
# Teacher trajectories for local-model SFT: one CLI agent on the current grounder tool (small profile, the same
# surface the local model gets), dev-only tasks whose families are disjoint from the local eval set.
# Usage: AGENT=claude:claude-haiku-5-5 [TASKS="wa-1 wa-2"] bash runs/webarena/teacher/run.sh
cd "$(dirname "$0")/../../.."
set -uo pipefail

OUT=${OUT:-runs/webarena/teacher}
TASKS_FILE=${TASKS_FILE:-runs/webarena/teacher/tasks.yaml}
LOG=$OUT/teacher.log
AGENT=${AGENT:?set AGENT, e.g. claude:claude-haiku-5-5}
BINDER=${BINDER:-none}
GOAL_CONTEXT=${GOAL_CONTEXT:-off}
ANSWER_FORMAT=${ANSWER_FORMAT:-off}
EFFORT=${EFFORT:-}  # optional agent reasoning effort (low|medium|high...), passed to the CLI
# One repeat index per invocation, so every attempt starts from a fresh state reset.
REPEAT=${REPEAT:-0}
LOCK=$OUT/.lock
mkdir -p "$OUT"
mkdir "$LOCK" 2>/dev/null || { echo "another teacher loop is running ($LOCK)"; exit 1; }
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT
export MCP_TIMEOUT=180000
mkdir -p "$OUT/logs"
: >> "$LOG"

all_tasks() { uv run python -c 'import sys, yaml; print(" ".join(t["id"] for t in yaml.safe_load(open(sys.argv[1]))))' "$TASKS_FILE"; }
TASKS=${TASKS:-$(all_tasks)}
rid_for() { printf '%s__grounder__%s__%s' "${AGENT//:/-}" "$1" "$REPEAT"; }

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
  for f in "$OUT/logs/$1".json "$OUT/logs/$1".har "$OUT/logs/$1"__*.jsonl; do [ -e "$f" ] && mv "$f" "$OUT/limited/"; done
}

# cli_bench's per-attempt report requires every attempt to be scored whenever scores.jsonl exists;
# scores are regenerated for all attempts at the end, so drop the stale file first.
rm -f "$OUT/scores.jsonl"
echo "TEACHER_START $AGENT binder=$BINDER goal_context=$GOAL_CONTEXT answer_format=$ANSWER_FORMAT repeat=$REPEAT effort=${EFFORT:-default} $(date)" >> "$LOG"
for task in $TASKS; do
  rid=$(rid_for "$task")
  if [ -f "$OUT/logs/$rid.json" ]; then echo "SKIP_EXISTING $rid" >> "$LOG"; continue; fi
  for retry in $(seq 1 12); do
    uv run --extra demo python -m tools.webarena_smoke16 ensure-state >> "$LOG" 2>&1 || { echo "RESET_FAILED $rid" >> "$LOG"; exit 1; }
    uv run --extra demo python -m demo.cli_bench --out "$OUT" --tasks-file "$TASKS_FILE" --tasks "$task" \
      --agents "$AGENT" --arms grounder=grounder-mcp --grounder-profile small \
      --grounder-binder "$BINDER" --grounder-context "$GOAL_CONTEXT" --grounder-answer-format "$ANSWER_FORMAT" --parallel 1 --live \
      --repeats "$((REPEAT + 1))" ${EFFORT:+--effort "$EFFORT"} --timeout 900 --max-calls 80 >> "$LOG" 2>&1 || { echo "CLI_FAILED $rid" >> "$LOG"; exit 1; }
    if ! mcp_was_ready "$rid"; then  # infrastructure failure, not an agent result: archive and stop loudly
      remove_attempt "$rid"
      echo "MCP_NOT_READY $rid archived; aborting $(date)" >> "$LOG"
      exit 1
    fi
    if rate_limited "$rid"; then
      remove_attempt "$rid"
      echo "LIMIT_HIT $rid retry in 30 min $(date)" >> "$LOG"
      sleep 1800
      continue
    fi
    echo "DONE $rid $(date)" >> "$LOG"
    break
  done
done
uv run --extra demo python -m tools.webarena score "$OUT" >> "$LOG" 2>&1 || echo "SCORE_FAILED" >> "$LOG"
echo "TEACHER_ALL_DONE $AGENT $(date)" >> "$LOG"
