#!/bin/zsh
# usage: planner/cascade/with_llama.sh CONFIG_TOML -- command...
# Takes the shared host lock /tmp/tg-llama.lock (mkdir, owner file), serves CONFIG on :8091, runs the command,
# then stops the server and releases the lock. Aborts if memory pressure is critical before serving.
CFG=$1; shift 2
ROOT=${0:A:h:h:h}
cd $ROOT
L=/tmp/tg-llama.lock
until mkdir $L 2>/dev/null; do sleep 30; done
echo "$(git branch --show-current) cascade $(date)" > $L/owner
trap 'kill $SRV 2>/dev/null; wait $SRV 2>/dev/null; rm -f $L/owner; rmdir $L 2>/dev/null' EXIT INT TERM
if memory_pressure | grep -qi critical; then echo "memory pressure critical; not serving"; exit 3; fi
mkdir -p runs/planner-cascade/serve
planner/.venv/bin/grounder-planner serve --config $CFG --memory-out runs/planner-cascade/serve/${CFG:t:r}.mem.json \
  > runs/planner-cascade/serve/${CFG:t:r}.serve.log 2>&1 &
SRV=$!
for i in {1..120}; do curl -sf http://127.0.0.1:8091/health >/dev/null && break; sleep 2; done
"$@"
