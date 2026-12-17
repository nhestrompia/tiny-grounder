# WebArena no-regression guard — merged head (round 2)

Date: 2026-12-17. Head: merge of origin/main (PR #20 blank-page settle, PR #23 read_rows linked scans) into t3/mac-app-benchmark-expand, plus the schema-fixture refresh. Same harness, agent (claude-haiku-5-5), settings, scoring, and headless rules as the published main results and guard round 1 (f3828bf).

## Headline

| set | published baseline | guard round 1 (pre-merge) | guard round 2 (merged head) |
|---|---|---|---|
| compare 11x3 | 27/33 (82%) @22.7s/$0.0060 | 27/33 (82%) @22.4s/$0.0049 | **29/33 (88%) @20.6s/$0.0048** |
| heldout33 x1 | 27/33 (82%) @25.9s/$0.0055 | 28/33 (85%) @26.9s/$0.0055 | **26/33 (79%) @31.7s/$0.0050** |

66/66 valid attempts. Zero timeouts, zero MCP-startup failures, zero foreign-tool use. No limit text anywhere; all 108 rate-limit telemetry events read `status: allowed` (five-hour utilization peaked at 0.44, seven-day 0.21) — the stop-and-report rule never triggered.

Verdict: NO REGRESSION. Compare improved beyond both baselines; heldout movement is within the single-shot agent variance characterized in round 1, and every flip is shown below to be extraction/reasoning variance with byte-identical tool output.

## Per-task diffs

### Compare set (passes/3): guard1 -> guard2

- wa-284: 0/3 -> 2/3 (improvement on the set's hardest task; baseline was 1/3). All other tasks identical, including wa-282 0/3 (fails in baseline too).
- Rounds: 10/11, 9/11, 10/11 — every round at or above the baseline pattern.

### Heldout (single-shot): guard1 -> guard2

Three P->F flips, one F->P (wa-109, the round-1 counting-variance task, now passes):

- **wa-148** (P->F): both runs completed cleanly and named the same product; guard1 extracted the full title "Mist 16*24", guard2 extracted the truncated "Mist". Extraction-granularity variance, zero tool errors.
- **wa-332** (P->F): both runs produced the same month/total table shape; guard1 summed January to 542.88, guard2 to 572.88 against identical underlying data (per-attempt DB reset). Arithmetic variance, zero tool errors — same failure family as wa-109 in round 1.
- **wa-336** (P->F): guard1 extracted the date "2023-01-16"; guard2 answered null after 14 turns. Transcript shows clean tool operation throughout (zero tool errors) — including correct use of the new #23 linked-scan (`read_rows linked` + traverse cursors); the agent simply failed to read the field off the final order page. Reasoning variance.

No flip shows any tool malfunction: zero tool errors, zero timeouts, correct data present in agent-visible output.

## Byte-identity evidence (current origin/main vs merged head)

Controlled A/B probe against the live admin orders grid, same call sequence, current origin/main (15c553e) server vs merged-head server:

- `snapshot` (budget 500): **byte-identical** modulo the session revision counter (1,848 chars raw).
- `read_rows` (Orders, 3 columns): **byte-identical** modulo the revision counter (13,557 chars raw), including #23's `link_hint` block.
- One apparent diff region in the verbatim filter-bar echo ("Purchase Date from undefined to undefined") was proven environmental: re-probing the SAME binary produced different echo text across runs (server-side session residue), and once states aligned the outputs matched exactly.
- MCP tool schema dump of the merged head is byte-identical to current origin/main (verified directly; the stale branch fixture was refreshed to main's post-#23 text, which is the only schema change and it is main's own).
- Harness files (cli_bench.py, webarena.py, webarena_smoke16.py) remain byte-identical to origin/main per git.

## Offline suite

2071 passed, 73 skipped on the merged head (includes the #20/#23 tests and the refreshed schema byte-identity test). No live desktop tests run on the host, per the safety rules.

## Notes

- Heldout median wall rose 26.9s -> 31.7s while median cost fell $0.0055 -> $0.0050. The wall shift is consistent with #20's deliberate blank-page settle (median settle 2.34s -> 2.52s per attempt in compare) and #23's deeper traverse behavior (agents scanning more completely); both are main's own intentional changes, present in current main, not merge artifacts. Compare-set wall actually improved (22.4s -> 20.6s).
- Everything ran headless in benchmark-owned Chromium. No host Chrome, no visible windows, no VM contact, no session MCP tools.
