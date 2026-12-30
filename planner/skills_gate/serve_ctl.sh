#!/bin/zsh
# llama-server control for the skills E2B gate (the caller holds /tmp/tg-llama.lock for the whole gate).
#   serve_ctl.sh start OUT     start the server, write OUT/serve.pid, wait for /health
#   serve_ctl.sh ensure OUT    /health ok: nothing; else restart once (under a restart lock), log it to OUT/watchdog.log
#   serve_ctl.sh stop OUT      stop the server in OUT/serve.pid
# Env: SKILLS_GATE_CFG (planner config, default planner/configs/skills-e2b.toml), SKILLS_GATE_PORT (default 8091),
#      SKILLS_GATE_SERVE (the serve command; default: grounder-planner serve --config $SKILLS_GATE_CFG),
#      SKILLS_GATE_RESTART_LOCK (default /tmp/tg-llama-restart.lock: one restart at a time across the chains).
set -u
ROOT=${0:A:h:h:h}
CMD=$1; OUT=$2
CFG=${SKILLS_GATE_CFG:-planner/configs/skills-e2b.toml}
PORT=${SKILLS_GATE_PORT:-8091}
mkdir -p $OUT
healthy() { curl -sf --max-time 5 http://127.0.0.1:$PORT/health >/dev/null }
start() {
  local n=$(ls $OUT/serve-*.log 2>/dev/null | wc -l | tr -d ' ')
  local serve=${SKILLS_GATE_SERVE:-"planner/.venv/bin/grounder-planner serve --config $CFG"}
  (cd $ROOT && nohup ${=serve} > $OUT/serve-$n.log 2>&1 &
   echo $! > $OUT/serve.pid)
  for i in {1..120}; do healthy && return 0; sleep 2; done
  return 1
}
stop() { [[ -f $OUT/serve.pid ]] && { kill $(cat $OUT/serve.pid) 2>/dev/null; sleep 2; rm -f $OUT/serve.pid } ; return 0 }
case $CMD in
  start) start ;;
  stop) stop ;;
  ensure)
    healthy && exit 0
    RLOCK=${SKILLS_GATE_RESTART_LOCK:-/tmp/tg-llama-restart.lock}
    until mkdir $RLOCK 2>/dev/null; do sleep 5; done
    trap "rmdir $RLOCK 2>/dev/null" EXIT INT TERM
    healthy && exit 0  # the other chain restarted it meanwhile
    echo "$(date '+%F %T') llama-server down (no /health): restarting" >> $OUT/watchdog.log
    stop; start && echo "$(date '+%F %T') llama-server back" >> $OUT/watchdog.log \
      || { echo "$(date '+%F %T') llama-server did not come back" >> $OUT/watchdog.log; exit 1 } ;;
  *) echo "usage: serve_ctl.sh start|ensure|stop OUT" >&2; exit 2 ;;
esac
