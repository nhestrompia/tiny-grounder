#!/bin/zsh
# One task of the skills E2B gate: health check, run, and one automatic rerun when the model server failed mid-task.
#   task.sh mac|win|web CFG TASK OUTROOT [WEBSET]
# mac/win run under the shared VM lock (/tmp/tg-macvm.lock, /tmp/tg-winvm.lock: owner file, released by trap, then
# 30 s). A run whose planner trace ended in model_error (the local model server did not answer) is INVALID: it is
# moved to OUTROOT/invalid/ and the task runs once more after the server is healthy again. So is a failed run whose
# log or results show an ssh reset ('Connection reset by <host> port'): the VM link dropped, not the planner.
# Env (read, never printed): SKILLS_GATE_MACENV / SKILLS_GATE_WINENV, scripts that export the VM settings
# (MACVM_HOST/MACVM_KEY, WINVM_KEY/WINVM_KNOWN_HOSTS). A TASK of the form id@tasks.json picks the Windows task file.
set -u
OS=$1; CFG=$2; TASK=$3; OUT=$4; WEBSET=${5:-fx}
ROOT=${0:A:h:h:h}; HERE=${0:A:h}
cd $ROOT
TFILE=demo/winapps/planner_families.json
if [[ $TASK == *@* ]]; then TFILE=${TASK#*@}; TASK=${TASK%@*}; fi
DIR=$OUT/$CFG/$TASK
[[ -f $DIR/results.jsonl ]] && { echo "skip $CFG $TASK (done)"; exit 0; }

model_down() { find $DIR -name '*.planner.jsonl' -exec grep -l '"outcome": "model_error"' {} + 2>/dev/null | grep -q . }

ssh_reset() {
  grep -rqsE '"success": *true' $DIR --include=results.jsonl && return 1
  grep -qsE 'Connection reset by [^ ]+ port' $DIR.log && return 0
  grep -rqsE 'Connection reset by [^ ]+ port' $DIR
}

run_once() {
  mkdir -p $DIR
  if [[ -n ${SKILLS_GATE_RUN:-} ]]; then ${=SKILLS_GATE_RUN} $OS $CFG $TASK $DIR > $DIR.log 2>&1; return; fi  # tests
  case $OS in
    mac) [[ -n ${SKILLS_GATE_MACENV:-} ]] && source $SKILLS_GATE_MACENV
         uv run --extra demo python -m demo.macapps.bench --agent planner:$CFG --tasks $TASK --repeats 1 --out $DIR ;;
    win) [[ -n ${SKILLS_GATE_WINENV:-} ]] && source $SKILLS_GATE_WINENV
         uv run --extra demo python -m demo.winapps.bench --agent planner:$CFG --tasks-file $TFILE --tasks $TASK \
           --repeats 1 --out $DIR ;;
    web) uv run --extra demo python -m tools.local_agent_bench --models planner:$CFG --arms grounder --max-turns 25 \
           --max-wall-seconds 300 --task-set $WEBSET --task-ids $TASK --repeats 1 --out $DIR ;;
  esac > $DIR.log 2>&1
  grep -E "PASS|FAIL|INVALID" $DIR.log | tail -1
}

locked() {
  [[ $OS == web ]] && { run_once; return }
  local lock=/tmp/tg-${OS/win/winvm}.lock; [[ $OS == mac ]] && lock=/tmp/tg-macvm.lock
  until mkdir $lock 2>/dev/null; do sleep 20; done
  echo "$(git branch --show-current) $CFG $TASK $(date)" > $lock/owner
  trap "rm -f $lock/owner; rmdir $lock 2>/dev/null" EXIT INT TERM
  [[ $OS == mac ]] && $HERE/warmup.sh $TASK $OUT/$CFG  # cold apps make the bench setup's osascript time out
  run_once
  rm -f $lock/owner; rmdir $lock 2>/dev/null; trap - EXIT INT TERM
  sleep 30
}

$HERE/serve_ctl.sh ensure $OUT || { echo "INVALID $TASK: llama-server down"; exit 1; }
locked
why=""; if model_down; then why=model_error; elif ssh_reset; then why=ssh_reset; fi
if [[ -n $why ]]; then
  mkdir -p $OUT/invalid
  ts=$(date +%s); mv $DIR $OUT/invalid/$TASK-$ts; mv $DIR.log $OUT/invalid/$TASK-$ts.log 2>/dev/null
  echo "$(date '+%F %T') $TASK: $why mid-task, INVALID; rerunning once" >> $OUT/watchdog.log
  $HERE/serve_ctl.sh ensure $OUT || { echo "INVALID $TASK: llama-server down"; exit 1; }
  locked
fi
