#!/bin/zsh
# Skills E2B gate: the host llama lock, one llama-server, then the Mac and Windows chains in parallel and the web set.
#   gate.sh OUTROOT CFG MACIDS|none WINIDS|none WEBIDS|none [WEBSET]
# IDS files hold one task id per line. Restartable: a task with a results.jsonl is skipped. Each chain stops near the
# 2 h job limit (SKILLS_GATE_SECONDS, default 6300). Score with: python planner/skills_gate/score.py name=OUTROOT/...
set -u
OUT=${1:A}; CFG=$2; MACIDS=$3; WINIDS=$4; WEBIDS=$5; WEBSET=${6:-fx}
HERE=${0:A:h}; ROOT=${0:A:h:h:h}
cd $ROOT
until mkdir /tmp/tg-llama.lock 2>/dev/null; do sleep 20; done
echo "$(git branch --show-current) skills-gate $CFG $(date)" > /tmp/tg-llama.lock/owner
trap "$HERE/serve_ctl.sh stop $OUT; rm -f /tmp/tg-llama.lock/owner; rmdir /tmp/tg-llama.lock 2>/dev/null" EXIT INT TERM
$HERE/serve_ctl.sh start $OUT || { echo "llama-server did not start"; exit 1; }
echo "== served $(date)"
DEADLINE=$(( $(date +%s) + ${SKILLS_GATE_SECONDS:-6300} ))
chain() {  # chain OS IDS
  for T in $(cat $2); do
    [[ $(date +%s) -gt $DEADLINE ]] && { echo "== deadline reached $(date)"; return }
    echo "== $(date +%T) $CFG $T"; $HERE/task.sh $1 $CFG $T $OUT/$1 $WEBSET
  done
  echo "== $1 done $(date)"
}
[[ $MACIDS != none ]] && { chain mac $MACIDS > $OUT/mac.log 2>&1 & M=$! }
[[ $WINIDS != none ]] && { chain win $WINIDS > $OUT/win.log 2>&1 & W=$! }
[[ $WEBIDS != none ]] && chain web $WEBIDS > $OUT/web.log 2>&1
wait ${M:-} ${W:-} 2>/dev/null
echo "== gate done $(date)"
