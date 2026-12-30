#!/bin/zsh
# Run a command holding the shared GPU lock /tmp/tg-llama.lock (owner file "t3/step-split-pilot <what> <date>").
#   tools/step_split/with_lock.sh "<what>" <command...>
# Waits while another owner holds it. The lock is taken over only when it is stale: the owner is not this branch, the
# lock is older than 30 min, and no process of the owner is alive (no llama-server/mlx process outside this run).
set -u
LOCK=/tmp/tg-llama.lock
what=$1; shift
while ! mkdir $LOCK 2>/dev/null; do
  owner=$(cat $LOCK/owner 2>/dev/null || echo "?")
  age=$(( $(date +%s) - $(stat -f %m $LOCK 2>/dev/null || date +%s) ))
  if [[ $owner != t3/step-split-pilot* && $age -gt 1800 ]] && ! pgrep -f "llama-server|mlx_lm|train_mlx" >/dev/null; then
    echo "stale lock ($owner, ${age}s, no owner process): taking it over"; rm -rf $LOCK; continue
  fi
  echo "$(date +%T) lock held by: $owner (${age}s); waiting"; sleep 60
done
echo "t3/step-split-pilot $what $(date)" > $LOCK/owner
trap 'rm -rf $LOCK' EXIT INT TERM
"$@"
