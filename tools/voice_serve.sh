#!/bin/zsh
# Start the local E4B llama-server for grounder-voice while holding /tmp/tg-llama.lock; Ctrl-C (or any exit)
# stops the server and releases the lock. It refuses to start if another process holds the lock.
#   tools/voice_serve.sh [config]        # default planner/configs/voice-v4.toml
set -u
cd "$(dirname "$0")/.."
CFG=${1:-planner/configs/voice-v4.toml}
if ! mkdir /tmp/tg-llama.lock 2>/dev/null; then
  echo "/tmp/tg-llama.lock is held: $(cat /tmp/tg-llama.lock/owner 2>/dev/null || echo 'no owner file')" >&2
  echo "a local model server is already running (or a stale lock: only remove it if no llama-server is running)" >&2
  exit 1
fi
echo "grounder-voice serve $CFG $(date) pid $$" > /tmp/tg-llama.lock/owner
SRV=""
cleanup() { [ -n "$SRV" ] && kill $SRV 2>/dev/null && wait $SRV 2>/dev/null; rm -f /tmp/tg-llama.lock/owner; rmdir /tmp/tg-llama.lock 2>/dev/null; }
trap cleanup EXIT INT TERM
planner/.venv/bin/grounder-planner serve --config "$CFG" &
SRV=$!
for i in {1..90}; do
  curl -s -m 2 http://127.0.0.1:8091/health | grep -q ok && { echo "E4B ready on http://127.0.0.1:8091 (Ctrl-C to stop)"; break; }
  kill -0 $SRV 2>/dev/null || { echo "the server exited" >&2; exit 1; }
  sleep 2
done
wait $SRV
