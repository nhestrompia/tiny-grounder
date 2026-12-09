#!/usr/bin/env bash
# User-run batch labelling driver. This script is resumable and never prints prompt rows to stdout.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PROMPTS="${BINDER_PROMPTS:-runs/binder/llm-prompts-v2.jsonl}"
if [[ -n "${BINDER_RESPONSES:-}" ]]; then
  RESPONSES="$BINDER_RESPONSES"
elif [[ "$(basename "$PROMPTS")" == "llm-prompts-v2.jsonl" ]]; then
  RESPONSES="runs/binder/llm-responses-v2.jsonl"
else
  RESPONSES="runs/binder/llm-responses.jsonl"
fi
SCHEMA="${BINDER_SCHEMA:-runs/binder/llm-response-schema.json}"
ENGINE="${BINDER_LLM_ENGINE:-claude}"
CLAUDE_MODEL="${BINDER_CLAUDE_MODEL:-claude-haiku-5-5}"
CODEX_MODEL="${BINDER_CODEX_MODEL:-gpt-5.6-luna}"
MAX_ATTEMPTS="${BINDER_MAX_ATTEMPTS:-3}"
SYSTEM_INSTRUCTION='You are labelling rows for training a row-evidence binder. Return only one strict JSON object matching the supplied response_schema. Use no markdown, prose, comments, or extra keys. Cover every input row exactly once for every proposed goal. Abstaining rows must have include null.'

if [[ ! -f "$PROMPTS" ]]; then
  echo "missing prompts file: $PROMPTS" >&2
  exit 2
fi
mkdir -p "$(dirname "$RESPONSES")" runs/binder/llm-run-tmp
ISOLATED_CWD="$(mktemp -d)"
trap 'rmdir "$ISOLATED_CWD" 2>/dev/null || true' EXIT
DONE_IDS="runs/binder/llm-run-tmp/done.ids"
python3 - "$RESPONSES" "$DONE_IDS" <<'PY'
import json, pathlib, sys
path, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
ids = []
if path.exists():
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                ids.append(str(json.loads(line).get("prompt_id")))
            except json.JSONDecodeError:
                pass
out.write_text("".join(f"{item}\n" for item in ids), encoding="utf-8")
PY

extract_claude_text() {
  python3 - "$1" <<'PY'
import json, pathlib, sys
outer = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
if isinstance(outer, dict):
    value = outer.get("result", outer.get("response", outer.get("text", "")))
    if not value and isinstance(outer.get("content"), list):
        value = "".join(str(part.get("text", "")) for part in outer["content"] if isinstance(part, dict))
else:
    value = str(outer)
print(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
PY
}

validate_strict_response() {
  python3 - "$1" "$2" <<'PY'
import json, pathlib, sys
reason_codes = {
    "constraint_satisfied", "constraint_not_met", "product_type_mismatch", "brand_mismatch",
    "compatible_not_genuine", "accessory_not_product", "bundle_not_single", "numeric_threshold_failed",
    "date_threshold_failed", "status_mismatch", "aspect_affirmed", "aspect_negated",
    "aspect_not_relevant", "duplicate_row", "insufficient_evidence", "ambiguous_row", "unrelated_row",
}
try:
    value = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    prompt = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
    expected = {str(row.get("key")) for row in prompt.get("rows") or []}
    assert isinstance(value, dict) and set(value) == {"goals"} and 2 <= len(value["goals"]) <= 3
    for index, goal in enumerate(value["goals"], 1):
        assert set(goal) == {"goal_id", "goal", "row_labels"} and goal["goal_id"] == f"g{index}"
        assert isinstance(goal["goal"], str) and isinstance(goal["row_labels"], list)
        seen = set()
        for item in goal["row_labels"]:
            assert set(item) <= {"row_key", "include", "abstain", "reason_code", "confidence"}
            assert {"row_key", "include", "abstain", "reason_code"} <= set(item)
            assert item["reason_code"] in reason_codes and isinstance(item["abstain"], bool)
            assert (item["include"] is None) if item["abstain"] else isinstance(item["include"], bool)
            assert str(item["row_key"]) in expected and str(item["row_key"]) not in seen
            seen.add(str(item["row_key"]))
        assert seen == expected
except (json.JSONDecodeError, AssertionError, KeyError, TypeError):
    raise SystemExit(1)
PY
}

append_response() {
  python3 - "$1" "$2" "$RESPONSES" <<'PY'
import json, pathlib, sys
prompt_id, response_file, out = sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
response = json.loads(response_file.read_text(encoding="utf-8"))
with out.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({"prompt_id": prompt_id, "response": response}, sort_keys=True, ensure_ascii=False) + "\n")
PY
}

run_one() {
  local prompt_json="$1" prompt_id="$2" attempt raw text final delay prompt_file model_input
  for attempt in $(seq 1 "$MAX_ATTEMPTS"); do
    raw="runs/binder/llm-run-tmp/${prompt_id}.raw"
    text="runs/binder/llm-run-tmp/${prompt_id}.text"
    final="runs/binder/llm-run-tmp/${prompt_id}.json"
    prompt_file="runs/binder/llm-run-tmp/${prompt_id}.prompt"
    printf '%s' "$prompt_json" > "$prompt_file"
    model_input="$(printf '%s' "$prompt_json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["prompt"])')"
    if [[ "$ENGINE" == "claude" ]]; then
      # Isolated labeller: no tools, no MCP servers, no slash commands, run from an empty directory, so it can only
      # see the prompt (never repository files such as oracle labels or evaluation logs).
      printf '%s' "$model_input" | (cd "$ISOLATED_CWD" && claude -p --model "$CLAUDE_MODEL" --output-format json \
        --tools "" --strict-mcp-config --disable-slash-commands \
        --append-system-prompt "$SYSTEM_INSTRUCTION") > "$raw" || continue
      extract_claude_text "$raw" > "$text" || continue
    elif [[ "$ENGINE" == "codex" ]]; then
      { printf '%s\n\n' "$SYSTEM_INSTRUCTION"; printf '%s' "$model_input"; } | \
        codex exec -m "$CODEX_MODEL" -s read-only -C "$ISOLATED_CWD" --skip-git-repo-check \
          --output-schema "$ROOT/$SCHEMA" -o "$ROOT/$text" - > "$raw" || continue
    else
      echo "unknown BINDER_LLM_ENGINE: $ENGINE" >&2
      return 2
    fi
    python3 - "$text" "$final" <<'PY' || continue
import json, pathlib, sys
value = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
pathlib.Path(sys.argv[2]).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
PY
    if validate_strict_response "$final" "$prompt_file"; then
      append_response "$prompt_id" "$final"
      printf '%s\n' "$prompt_id" >> "$DONE_IDS"
      return 0
    fi
    delay=$((attempt * 2))
    sleep "$delay"
  done
  printf '%s\n' "$prompt_id" >> runs/binder/llm-run-tmp/failed.ids
  return 1
}

total=$(wc -l < "$PROMPTS" | tr -d ' ')
completed=0
failed=0
while IFS= read -r line; do
  [[ -z "$line" ]] && continue
  prompt_id="$(printf '%s' "$line" | python3 -c 'import json,sys; print(json.load(sys.stdin)["prompt_id"])')"
  if grep -Fxq "$prompt_id" "$DONE_IDS"; then
    continue
  fi
  if run_one "$line" "$prompt_id"; then
    completed=$((completed + 1))
    printf 'labelled %s (%s/%s prompts in file)\n' "$prompt_id" "$completed" "$total"
  else
    failed=$((failed + 1))
    printf 'failed after retries: %s\n' "$prompt_id" >&2
  fi
done < "$PROMPTS"

printf 'done: %s newly labelled, %s failed; responses: %s\n' "$completed" "$failed" "$RESPONSES"
[[ "$failed" -eq 0 ]]
