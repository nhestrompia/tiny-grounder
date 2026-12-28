# Reproduce the TinyGrounder README comparison

The reference is the four TinyGrounder rows at `086bd194`. Run the candidate on the same development tasks with Claude Haiku 5.5. Use one fresh output directory per code revision. Keep attempts with failed task checks. Archive infrastructure failures separately and resolve them before accepting a suite. Never combine attempts from different code revisions.

The checker in [tools/readme_bench.py](../tools/readme_bench.py) fixes the task IDs, repeats, and five limits for each suite. The 11 web IDs match all three archived compare-v4 runs. The 12-task comparison adds `wa-793`, which is outside the README denominator. The 26 macOS app IDs come from the available dev tasks at `d3c26c9`. The current dev file includes four later additions. The other suites use 29 available macOSWorld tasks and 21 Windows dev tasks.

## Prepare

Use a Bash shell at the repository root with the locked development and demo dependencies, the Claude CLI authenticated, and the repository's WebArena-Verified dataset and evaluator installed. Follow the platform benchmark setup instructions for the disposable guests, including SSH environment variables and an unlocked GUI session. Run one environment at a time. Avoid running unrelated training or tests during timed measurements.

Create a fresh directory for a new schedule. For a resume, set `OUT_ROOT` to the original directory. Keep the revision and lockfile record with the run. The checks below stop on changed tracked files, a different commit, or a changed lockfile. They cannot establish the origin of logs manually copied into a directory.

```bash
set -euo pipefail
export AGENT=claude:claude-haiku-5-5
if [[ -z "${OUT_ROOT:-}" ]]; then
  OUT_ROOT=$(mktemp -d "$PWD/runs/readme-$(git rev-parse --short HEAD).XXXXXXXX")
  git rev-parse HEAD > "$OUT_ROOT/revision"
  shasum -a 256 uv.lock > "$OUT_ROOT/lock.sha256"
fi
export OUT_ROOT
printf 'Run directory %s\n' "$OUT_ROOT"
verify_candidate() {
  git diff --quiet HEAD --
  git rev-parse HEAD | cmp - "$OUT_ROOT/revision"
  shasum -a 256 -c "$OUT_ROOT/lock.sha256"
}
verify_candidate
suite_tasks() { .venv/bin/python -c 'from tools.readme_bench import TASKS; import sys; print(TASKS[sys.argv[1]])' "$1"; }
```

## WebArena

Start only the disposable WebArena shopping and shopping-admin fixtures. Verify the baseline with `python -m tools.webarena check-state` and refresh both local logins with `python -m tools.webarena login`. Regenerate the dev task definitions including answer schemas, then select the 11 published IDs. Each repeat gets a distinct folder because the comparison driver uses repeat zero for every cell.

```bash
.venv/bin/python -m tools.webarena_explore128 select --out "$OUT_ROOT/dev.yaml"
for repeat in 1 2 3; do
  verify_candidate
  OUT="$OUT_ROOT/web-$repeat" TASKS_FILE="$OUT_ROOT/dev.yaml" TASKS="$(suite_tasks web)" \
    ARMS_LIST=grounder BINDER=none GOAL_CONTEXT=off bash runs/webarena/compare/run.sh
  verify_candidate
done
```

The driver retires stale reports before resuming. It archives failed startups only with explicit evidence of zero usage. If an attempt is corrupt, a launch trace has no record, or MCP startup failed with billed or unknown usage, the driver preserves the evidence and stops with `UNVERIFIED_ATTEMPT`. Reconcile the original evidence or run a fresh schedule in a separate directory. Check for `COMPARE_ALL_DONE` in each comparison log. Before the official evaluator finishes, a successful harness completion alone does not establish task success. New score rows carry the launch ID. Older unbound score files remain readable by the report generator but cannot pass the candidate checker.

## Resume after an agent usage limit

Keep the output directory and repeat the same command after the limit resets. The drivers can replace a refused launch only when its usage record shows zero input tokens, output tokens and tool calls and no charge. They archive those refusals outside the active set. If the agent already did work, the driver stops the sweep and preserves the attempt and its cost on resume. The official evaluator still scores a retained web attempt. On desktop, an interruption after work counts as a failure. A legacy invalid record with evidence of work stays invalid and blocks acceptance.

## Desktop guests

After the web run, stop its fixtures. Reserve each guest only while idle. The VM helpers deploy the current source, so keep the checkout unchanged during all runs.

If a desktop runner stops after launch and leaves traces without an attempt record, resume stops before launching that cell again. Recover the original record or preserve the interrupted directory and repeat the entire schedule in a new directory. A server-side `done` event alone cannot establish final usage or the independent checker result.

```bash
verify_candidate
.venv/bin/python -m demo.winapps.bench --agent "$AGENT" --tools tiny-grounder \
  --tasks-file demo/winapps/devset.json --repeats 2 --out "$OUT_ROOT/win"
verify_candidate
```

Release Windows before starting the Mac. Build all three native helpers from the checkout, then run the two Mac suites sequentially. On resume, verify the existing binaries against their original hashes. A changed build needs a fresh schedule.

```bash
verify_candidate
if [[ ! -e "$OUT_ROOT/helpers.sha256" ]]; then
  test ! -e "$OUT_ROOT/mac" && test ! -e "$OUT_ROOT/world" || exit 1
  swift build --package-path grounder/extract/macos -c release
  shasum -a 256 grounder/extract/macos/.build/release/{axdump,mouseclick,ocrlines} > "$OUT_ROOT/helpers.sha256"
fi
verify_mac_build() {
  verify_candidate
  shasum -a 256 -c "$OUT_ROOT/helpers.sha256"
}
verify_mac_build
read -r -a mac_tasks <<< "$(suite_tasks mac)"
.venv/bin/python -m demo.macapps.bench --agent "$AGENT" --tools tiny-grounder \
  --split dev --tasks "${mac_tasks[@]}" --repeats 3 --out "$OUT_ROOT/mac"
verify_mac_build
.venv/bin/python -m demo.macapps.bench --agent "$AGENT" --tools tiny-grounder \
  --task-file demo/macapps/macosworld.json --repeats 2 --out "$OUT_ROOT/world"
verify_mac_build
```

## Interpret results

Run `verify_mac_build` and then `.venv/bin/python -m tools.readme_bench "$OUT_ROOT"` in the same shell. The Python checker validates the 211 attempts, official web scores and desktop checker outcomes. It exits nonzero for missing or invalid evidence or a missed published limit. The shell checks above verify the local revision and build separately. The metrics use the median of the recorded wall times across attempts and arithmetic means of cost, input tokens and calls. The harness stores time to one decimal place.

The acceptance limits use the exact values printed in the README. This is intentionally conservative. An average of 135,001 tokens misses the 135k limit even though both display as 135k. Such a miss alone does not establish a regression relative to the original unrounded measurements. Keep the underlying aggregates when reporting the result.

Desktop `tool_errors` counts failed calls once. `mcp_error_flags`, `structured_errors`, `policy_blocks` and `timeouts` overlap. A local policy refusal sets the MCP flag, and a timeout can arrive inside a successful transport. Do not sum these counters.
