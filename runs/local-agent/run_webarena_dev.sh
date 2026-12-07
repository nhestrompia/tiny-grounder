#!/usr/bin/env bash
# Runs the local-model WebArena dev comparison with a site-state reset before every attempt.
set -u
cd "$(dirname "$0")/../.."
OUT="${OUT:-runs/local-agent/webarena-dev-qwen3}"
LOG="${LOG:-$OUT.log}"
TASKS="${TASKS:-wa-793 wa-238 wa-6 wa-332 wa-335 wa-273 wa-284 wa-43 wa-202 wa-203 wa-345 wa-109}"
MODEL="${MODEL:-qwen3:8b}"
for task in $TASKS; do
  for arm in ${ARMS:-grounder pw-mcp}; do
    uv run --quiet python -m tools.webarena_smoke16 ensure-state >> "$LOG" 2>&1 || { echo "RESET_FAILED $task $arm" >> "$LOG"; exit 1; }
    uv run --quiet python tools/local_agent_bench.py --webarena-dev --task-ids "$task" --models "$MODEL" --arms "$arm" \
      --repeats 1 --max-turns 25 --max-wall-seconds 600 --request-timeout "${REQUEST_TIMEOUT:-300}" --think ${EXTRA_ARGS:-} --out "$OUT" >> "$LOG" 2>&1
    echo "DONE $task $arm" >> "$LOG"
  done
done
echo ALL_DONE >> "$LOG"
