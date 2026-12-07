# Claude notes during explore128 (tool frozen; do not fix mid-run)

## wa-273, Claude Haiku 5.5 (first pair)
- pw-mcp: 11 calls, 193K input tokens, 0 errors. grounder: 17 calls, 412K input tokens, 3 errors. Both harness-success.
- Defect A: `open(view.filters=[price lt/lte 199])` returns invalid_argument "operator is unsupported for visible view controls".
  The agent tried a numeric range twice. Magento exposes price as layered-nav range links (`?price=0-199`); open's view should map
  numeric range predicates onto those links or URL params.
- Defect B: `open("Home & Kitchen > Furniture > Accent Furniture")` returned `partial` on the Furniture page. The third level lives in a
  hover/flyout menu or sidebar category filter that the planner didn't follow. The agent fell back to search, then hand-built the
  category URL, then the price URL. 4 opens + 6 snapshots were spent before that fallback.
- Snapshot budgets escalated 800 → 4000 as the agent searched for text; `text=` matches didn't surface the sub-category link.

## Interim at 36/128 (harness success, not the official score)
| agent | arm | n | harness succ | input tok/run | calls/run | tool errors |
|---|---|---|---|---|---|---|
| haiku | grounder | 9 | 9 | 390K | 17.3 | 25 |
| haiku | pw-mcp | 9 | 8 | 359K | 13.1 | 2 |
| luna | grounder | 9 | 9 | 868K | 22.1 | 25 |
| luna | pw-mcp | 9 | 9 | 681K | 19.8 | 8 |

Grounder tool error classes (top):
- Defect C: act-schema friction. Agents guess `fill`, `key`+ref, `select`/`select_option`+value; the union rejects them (about 13 of 50).
  Accept common aliases (fill→type, select_option→select, value→option) or make the shapes impossible to get wrong.
- Defect D: stale_revision on act (9). Refs from an older revision are rejected after any page change; consider re-resolving
  a ref by node identity when unambiguous instead of failing.
- Defect E: read_rows collection naming. 'cards-N', page titles and 'Product Showcases' are unknown; 'Bestsellers Report' is ambiguous (about 10).
  The names agents use don't match the names snapshot advertises; resolve by fuzzy/label match and list the candidates on error.
- Defect F: `adapter web does not implement select` (2): a real gap in the web adapter.
- Defect A again: numeric view filters (3).

## Deviation: timeout rerun (decided 2026-12-03 20:10, not in PREREG)
- claude-haiku pw-mcp wa-290 hit the 900 s timeout. A `browser_evaluate` call hung for >210 s, then "Connection closed".
  There was no result event, so no token accounting; the audit failed and the loop stopped.
- Policy, applied to every arm: archive a timed-out attempt to `timeouts/` and rerun it once; a second timeout stops the run.
- Sensitivity check for the final report: also score with the archived first attempts counted as failures.

## Deviation: timeout rerun (decided 2026-12-03 20:10, not in PREREG)
- claude-haiku pw-mcp wa-290 hit the 900 s timeout. A `browser_evaluate` call hung for >210 s, then "Connection closed".
  There was no result event, so no token accounting; the audit failed and the loop stopped.
- Policy, applied to every arm: archive a timed-out attempt to `timeouts/` and rerun it once; a second timeout stops the run.
- Sensitivity check for the final report: also score with the archived first attempts counted as failures.
- 20:40: codex-luna grounder wa-793: Codex never exposed the grounder MCP tools (0 calls, empty server log; the agent only saw
  `codex.list_mcp_resources` and gave up after 25 s). Same rule: archived in `timeouts/` as try1 and rerun once. The rule now also
  covers "0 calls + no server summary". Sensitivity check: count it as a grounder failure.
- 20:50: the wa-793 retry ran for real: FAIL, 81 calls (hit the 80-call cap), 7.29M input tokens, 493 s. The audit flagged only
  Codex's built-in `list_mcp_resources` (it enumerates MCP resources; ours expose none; no browser access). The audit now allows
  that listing call (and `list_mcp_resource_templates`) in both arms; every other foreign tool is still a defect (test added).
  The attempt is retained as a grounder failure. Note: my manual try1 archive of the first startup failure was overwritten by the
  script's try1; both were identical 25 s "tools unavailable" failures.
- Defect G (product): Codex sometimes starts without the grounder tools (2 of 3 tries on wa-793). Investigate server startup time
  and handshake under load.
- Defect H (product): wa-793 grounder burned 7.3M tokens / 81 calls. Look at the trace before the fix round.
- 20:59: the same 0-call "tools unavailable" startup failure hit codex-luna **pw-mcp** on wa-793 (22.8 s). So Defect G is a
  Codex/harness MCP startup issue (it hits both servers), not a grounder product defect. Archived and rerun once under the same rule.

## Stopped by the user at 100/128 (2026-12-03 ~21:20)
- 50 complete task x agent pairs (25 tasks x 2 agents); the interrupted haiku/grounder wa-233 partial logs were moved to `interrupted/`.
- Official: grounder 33/50, pw-mcp 34/50 (−2 pp, CI −14.6..+8.3). Token ratio per official success 1.46 (CI 0.87..2.25).
  Median per-pair input ratio 1.26; grounder was cheaper in 24 of 50 pairs. Tool errors 141 vs 32. Wall time +21 s per run.
- The cost loss is concentrated in long tails: wa-43 (5.9x), wa-793 (3.4–4.1x), wa-238 (3.8x), wa-6 (3.4x).
- Not a test of the plan's 128 attempts: the futility rule passed at 64, and the user chose to stop early with enough data.
