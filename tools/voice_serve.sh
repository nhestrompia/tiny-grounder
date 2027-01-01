#!/bin/zsh
# Start the local E4B llama-server for grounder-voice while holding /tmp/tg-llama.lock; Ctrl-C (or any exit)
# stops the server and releases the lock. It refuses to start if another process holds the lock.
# It also makes sure grounder-voice's speech recognizer is ready: TinyASR (the default, [speech] asr) needs its helper
# built and its weights fetched, both checked by sha256 (planner/speech/tinyasr_helper/fetch.sh; a no-op when done).
# grounder-voice starts the helper itself (one resident process: the turn and the interrupt listener).
#   tools/voice_serve.sh [config]        # default planner/configs/voice-v5.toml
#   VOICE_ASR=parakeet tools/voice_serve.sh   # skip the TinyASR check (a Parakeet config)
set -u
cd "$(dirname "$0")/.."
CFG=${1:-planner/configs/voice-v5.toml}
if [ "${VOICE_ASR:-tinyasr}" = "tinyasr" ]; then
  planner/speech/tinyasr_helper/fetch.sh >/tmp/tinyasr-fetch.$$.log 2>&1 || { cat /tmp/tinyasr-fetch.$$.log >&2; rm -f /tmp/tinyasr-fetch.$$.log; echo "TinyASR setup failed" >&2; exit 1; }
  echo "TinyASR ready: $(tail -1 /tmp/tinyasr-fetch.$$.log)"; rm -f /tmp/tinyasr-fetch.$$.log
fi
if ! mkdir /tmp/tg-llama.lock 2>/dev/null; then
  echo "/tmp/tg-llama.lock is held: $(cat /tmp/tg-llama.lock/owner 2>/dev/null || echo 'no owner file')" >&2
  echo "a local model server is already running (or a stale lock: only remove it if no llama-server is running)" >&2
  exit 1
fi
echo "grounder-voice serve $CFG $(date) pid $$" > /tmp/tg-llama.lock/owner
PORT=$(planner/.venv/bin/python -c "import sys,tomllib; print(tomllib.load(open(sys.argv[1],'rb'))['runtime'].get('port', 8091))" "$CFG" 2>/dev/null || echo 8091)
SRV=""
cleanup() { [ -n "$SRV" ] && kill $SRV 2>/dev/null && wait $SRV 2>/dev/null; rm -f /tmp/tg-llama.lock/owner; rmdir /tmp/tg-llama.lock 2>/dev/null; }
trap cleanup EXIT INT TERM
planner/.venv/bin/grounder-planner serve --config "$CFG" &
SRV=$!
for i in {1..90}; do
  curl -s -m 2 http://127.0.0.1:$PORT/health | grep -q ok && { echo "model server ready on http://127.0.0.1:$PORT (Ctrl-C to stop)"; break; }
  kill -0 $SRV 2>/dev/null || { echo "the server exited" >&2; exit 1; }
  sleep 2
done
wait $SRV
