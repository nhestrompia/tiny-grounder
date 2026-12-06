#!/bin/bash
# Gate 2 primary contrast (runs/roadmap/gate2-prereg.md): A1 (context on, no binder) vs A3 (context on, oracle binder).
# Interleaves arms within each task and repeat, alternating which arm goes first; every attempt gets its own state
# reset inside runs/webarena/teacher/run.sh. Resumable: finished attempts are skipped.
cd "$(dirname "$0")/../../.."
set -uo pipefail

AGENT=${AGENT:-claude:claude-haiku-5-5}
LABELS=${LABELS:-$PWD/runs/gate2/oracle-labels.json}
TASKS=${TASKS:-"wa-21 wa-23 wa-25 wa-26 wa-279 wa-280 wa-281 wa-282 wa-146 wa-148 wa-149 wa-386 wa-22 wa-24 wa-147 wa-274 wa-231 wa-298"}
OUT_ROOT=${OUT_ROOT:-runs/webarena/gate2}
LOG=$OUT_ROOT/gate2.log
mkdir -p "$OUT_ROOT"
[ -f "$LABELS" ] || { echo "missing oracle labels $LABELS" >&2; exit 1; }

run_arm() {  # $1 arm  $2 task  $3 repeat
  case "$1" in
    A1) binder=none ;;
    A3) binder="oracle:$LABELS" ;;
  esac
  OUT="$OUT_ROOT/$1" AGENT="$AGENT" TASKS="$2" REPEAT="$3" BINDER="$binder" GOAL_CONTEXT=on ANSWER_FORMAT="${ANSWER_FORMAT:-off}" EFFORT="${EFFORT:-}" \
    bash runs/webarena/teacher/run.sh || { echo "ARM_FAILED $1 $2 $3 $(date)" >> "$LOG"; exit 1; }
}

echo "GATE2_START $AGENT $(date)" >> "$LOG"
for task in $TASKS; do
  for repeat in 0 1 2; do
    if [ $((repeat % 2)) -eq 0 ]; then order="A1 A3"; else order="A3 A1"; fi
    for arm in $order; do run_arm "$arm" "$task" "$repeat"; done
    echo "GATE2_DONE $task $repeat $(date)" >> "$LOG"
  done
done
echo "GATE2_ALL_DONE $(date)" >> "$LOG"
