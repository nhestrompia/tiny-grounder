#!/bin/zsh
# Memory at 8K context with --cache-ram 0 (one ~7K-token (8685 at 26K chars overflowed) native prompt), per GGUF. Runs inside my llama-lock hold.
cd "$(dirname "$0")/../.."
grep -q "^t3/planner-finetune" /tmp/tg-llama.lock/owner || { echo "lock not mine"; exit 1; }
O=runs/planner-ft/mem8k; mkdir -p $O
python3 - <<'PY'
import json
rows=[json.loads(l) for l in open("runs/planner-sft/native-v1/valid.jsonl")]
rows.sort(key=lambda r: len(json.dumps(r["messages"])))
pick=[r for r in rows if len(json.dumps(r["messages"]))<21000][-1]   # longest prompt that fits 8K tokens
json.dump({"messages": pick["messages"][:-1], "tools": pick["tools"], "temperature": 0, "max_tokens": 64,
           "chat_template_kwargs": {"enable_thinking": False}}, open("runs/planner-ft/mem8k/req.json","w"))
PY
for CFG in compact-e2b compact-e2b-ft1 compact-e2b-ft1-q4km plain-qwen35-4b-w3 plain-qwen3-4b-2507-w3; do
  sed -e 's/^ctx = .*/ctx = 8192/' -e '/^\[runtime\]/a\
extra_args = ["--cache-ram", "0"]' planner/configs/$CFG.toml | sed "s/^name = \"\(.*\)\"/name = \"\1-8k\"/" > $O/$CFG-8k.toml
  planner/.venv/bin/grounder-planner serve --config $O/$CFG-8k.toml --memory-out $O/$CFG.mem.json > $O/$CFG.serve.log 2>&1 &
  SRV=$!
  for i in {1..120}; do curl -sf http://127.0.0.1:8091/health >/dev/null && break; sleep 2; done
  for k in 1 2; do curl -s -o $O/$CFG.reply$k.json -w "$CFG try$k %{time_total}s\n" -H "Content-Type: application/json" -d @$O/req.json http://127.0.0.1:8091/v1/chat/completions; done
  python3 -c "import json;u=json.load(open('$O/$CFG.reply2.json')).get('usage',{});print('  prompt_tokens',u.get('prompt_tokens'))"
  kill $SRV; wait $SRV 2>/dev/null
  python3 -c "import json;d=json.load(open('$O/$CFG.mem.json'));print('  peak_rss_mb',d.get('peak_rss_mb_sampled'),'peak_footprint_mb',d.get('peak_footprint_mb'))"
done
