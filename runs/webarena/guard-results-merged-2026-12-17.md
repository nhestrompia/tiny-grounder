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

## Confirmation re-run (same day, head b87da4e)

wa-148, wa-332, wa-336, wa-109 x3 rounds each (12 attempts, same harness/headless rules, official scorer):

| task | result | rounds |
|---|---|---|
| wa-332 | **3/3 pass** | r1:1 r2:1 r3:1 |
| wa-336 | **3/3 pass** | r1:1 r2:1 r3:1 |
| wa-109 | **2/3 pass** | r1:1 r2:1 r3:0 |
| wa-148 | **0/3 pass** | r1:0 r2:0 r3:0 |

wa-332/wa-336/wa-109 meet the 2-of-3 bar — the guard2 heldout flips on those tasks are confirmed single-shot variance. wa-148 does not; investigation below.

### wa-148 root cause: model-side answer truncation on byte-identical input — not a tool regression

Task: "Get the color of the picture frame I bought Sep 2022." The webarena-verified v1.2.3 dataset (what the official scorer evaluates) expects `retrieved_data: ["Mist 16*24"]` — the full option string exactly as it appears in Magento's Color column (revision 2 of the verified task corrected the upstream legacy gold "Mist" to the full configuration string).

Evidence chain:

1. Every post-merge attempt (guard2 heldout + 3 confirmation rounds = 4/4) answered `"Mist"`; guard1 answered `"Mist 16*24"` and passed. The scorer behavior is consistent: exact full-string match required.
2. The agent-visible tool output is the same in both eras: transcript comparison shows the identical `Items Ordered` row data `["...Size16\"x24\" Color Mist 16*24","Mist 16*24",...]` in both the passing (guard1) and failing (confirm) runs. The full string is present in the model's input in every era.
3. Controlled A/B probe on the exact task page (`/sales/order/view/order_id/175/`), current origin/main server vs merged-head server, same call sequence: **`read_rows` byte-identical modulo revision counters** (1,651 chars), both containing the full `"Mist 16*24"` value.
4. The snapshot probe showed a one-node numbering offset in an elided header region (n9 vs n10 on the first menu item). Proven environmental: re-probing the SAME binary (maincurrent) produced n9 on the second run — identical to branch — after producing n10 on the first. Session-dependent transient header node (cart/welcome region), not a serialization difference. Structure otherwise identical (same omitted counts: navigation 322, other_controls 18, collections 4, fields 14).
5. Zero tool errors in all wa-148 attempts, all eras.

Conclusion: the merged head emits byte-identical output to current main on this task's data path; the failure is claude-haiku-5-5's current tendency to truncate the option string to just the color word when answering — input-identical model variance, not a merge regression. Because output is byte-identical to current main, current main would produce the same answer distribution on this task. Note the published 27/33 baseline predates #20/#23; current main has never itself been measured on heldout33, so the byte-identity proof is the operative apples-to-apples comparison.

All WebArena runs stopped after the 12 confirmation attempts as instructed (no active harness processes; remaining tiny-grounder processes on the host are the T3 session's own MCP server and the Windows agent's slice runner, neither touched).

### wa-148 decisive experiment: pure origin/main fails identically

wa-148 x3 against a pure checkout of current origin/main (15c553e, separate worktree, editable install verified resolving to the main checkout), same harness/Haiku/headless/quota rules:

| round | answer | score |
|---|---|---|
| 1 | "Mist" | 0.0 |
| 2 | "Mist" | 0.0 |
| 3 | "Mist" | 0.0 |

Pure main reproduces the exact failure 3/3 — same truncated answer, same score. This closes the question: the merged head behaves identically to current main on wa-148; the failure is the model's current truncation tendency on the verified dataset's full-string gold ("Mist 16*24"), present equally in main. It is not a merge regression, and the merged head's heldout result is not below what current main would score. Zero quota/limit text in all three attempts; all rate-limit telemetry `status: allowed`.
