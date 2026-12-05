# qwen3:8b on 12 WebArena dev tasks — grounder vs Playwright MCP 0.0.84

Setup: `runs/local-agent/run_webarena_dev.sh` (state reset before every attempt, `--think`, 25 turns, 600 s wall, 300 s per model request, 1 repeat). Official WebArena evaluator on HAR + parsed answer.

| arm | official wins | calls | error calls | tokens | wall s |
|---|---:|---:|---:|---:|---:|
| grounder | **1/12** (wa-273) | 74 | 30 | 404k | 3476 |
| pw-mcp | 0/12 | 79 | 16 | 425k | 3130 |

Per-tool error rates across all local runs to date (fixture matrix + this run): grounder `read_rows` 49/63, `run` 20/20, while `open` 1/31, `snapshot` 0/11, `act` 0/10. Playwright MCP errors are locator misses (`browser_fill_form` 40/40, `browser_click` 14/15) and empty `browser_find` results; it never errors on argument shape because every argument is a string.

Conclusion: navigation/actions are solved for small models; the structured query DSL (`read_rows`) and code mode (`run`) are where the grounder arm loses turns. Round 5d targets SQL-over-extracted-rows, a `find(text)` tool, smaller action receipts, hiding `run` in the small-model profile, and a lenient `done`.
