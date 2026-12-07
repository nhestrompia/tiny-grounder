# qwen3:8b on 12 WebArena dev tasks — grounder vs Playwright MCP 0.0.84

Setup: `runs/local-agent/run_webarena_dev.sh` (state reset before every attempt, `--think`, 25 turns, 600 s wall, 300 s per model request, 1 repeat). Official WebArena evaluator on HAR + parsed answer.

| arm | official wins | calls | error calls | tokens | wall s |
|---|---:|---:|---:|---:|---:|
| grounder | **1/12** (wa-273) | 74 | 30 | 404k | 3476 |
| pw-mcp | 0/12 | 79 | 16 | 425k | 3130 |

Per-tool error rates across all local runs to date (fixture matrix + this run): grounder `read_rows` 49/63, `run` 20/20, while `open` 1/31, `snapshot` 0/11, `act` 0/10. Playwright MCP errors are locator misses (`browser_fill_form` 40/40, `browser_click` 14/15) and empty `browser_find` results; it never errors on argument shape because every argument is a string.

Conclusion: navigation/actions are solved for small models; the structured query DSL (`read_rows`) and code mode (`run`) are where the grounder arm loses turns. Round 5d targets SQL-over-extracted-rows, a `find(text)` tool, smaller action receipts, hiding `run` in the small-model profile, and a lenient `done`.

## Rerun after Round 5d (grounder only, same settings; pw-mcp numbers reused)

| arm | official wins | calls | error calls | tokens | wall s |
|---|---:|---:|---:|---:|---:|
| grounder 5d | 1/12 (wa-273) | 88 | 24 | 394k | 3260 |
| grounder 5c | 1/12 | 74 | 30 | 404k | 3471 |
| pw-mcp | 0/12 | 79 | 16 | 425k | 3123 |

Per tool (5d): open 28/0 errors, find 12/0, snapshot 1/0, read_rows 19/11, act 16/8, done 12/5. wa-793 alone produced 15 errors (invented row refs such as `C1_row_1:btn_add_to_cart`, stale refs, invented ops `add_to_cart`/`clear`). Remaining read_rows errors are mostly SQL `FROM <invented table name>` and unknown collection names; remaining done errors are task_type/retrieved_data shape mismatches the lenient path does not yet coerce.

## Rerun after Round 5e, with and without behavior rules (grounder only; pw-mcp reused)

| arm | official wins | calls | error calls | tokens | wall s | ended without `done` |
|---|---:|---:|---:|---:|---:|---:|
| grounder 5e | 1/12 (wa-273) | 55 | 12 | 273k | 2450 | 8 |
| grounder 5e + m2 rules | 1/12 (wa-273) | 70 | 11 | 340k | 3489 | 0 |
| grounder 5d | 1/12 | 88 | 24 | 394k | 3264 | 4 |
| pw-mcp | 0/12 | 79 | 16 | 425k | 3130 | 1 |

Tool-side: 5e has fewer error calls than pw-mcp (12 vs 16) at 36% fewer tokens. The task-agnostic rules (`prompts/m2-rules.txt`) made qwen always finish with `done` but did not change wins. Remaining failures are judgment (destination choice, early or wrong answers), which motivates M1/M3 (teacher trajectories + LoRA). Single repeat per task, so per-task differences are noisy.
