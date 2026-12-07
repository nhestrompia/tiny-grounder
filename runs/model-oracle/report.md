# Model-oracle analysis for explore128

## Verdict

Against the pre-set exclusion rule, the inclusive perfect-oracle upper bound is **not small enough to report “no model job on web”**:

- **128/871 Grounder calls (14.7%)** and **3,810,943/34,013,481 input tokens (11.2%)** are labelled `MODEL_SAVABLE` after round-4 deterministic repairs are credited first.
- Excluding wa-793, the share is higher: **125/718 calls (17.4%)** and **3,608,130/22,890,101 input tokens (15.8%)**, because wa-793 is dominated by deterministic tool failures.

The aggregate is misleading if read as one product feature. **No individual model job reaches 10% of calls or tokens.** The bound is the sum of four different capabilities: destination/menu priors, exact next-step memory, answer aggregation, and a small amount of collection/schema binding.

Important decompositions:

- `destination_resolution + collection_column_binding`: **64 calls (7.3%)** and **2,335,302 tokens (6.9%)**.
- Adding the whole `next_step_navigator` job: **89 calls (10.2%)** but only **3,037,661 tokens (8.9%)**.
- If learned destination/menu priors are disallowed entirely and every `destination_resolution` label is removed, the remainder is **72 calls (8.3%)** and **1,805,373 tokens (5.3%)**. Some destination labels do use visible menu text, so this is a lower bound rather than an exact strict-visibility estimate.
- There were **zero** incremental option-widget or visual-reading jobs after round 4; the size/radio case is now handled deterministically.

**Recommendation:** do not package a narrow CPU “which collection/control?” model on the strength of these traces. The literal oracle exclusion rule is not triggered only because several broad capabilities are summed. The clearest savings are trained destination/menu priors and stateful answer/memory behavior, closer to a policy/navigator layer than to a small binding model. A prospective benchmark would be needed before claiming that a small CPU model can actually do those broader jobs.

## Method and accounting

- Unit: every MCP call in the 50 Grounder attempts, plus a lighter pass over the 50 pw-mcp attempts.
- Classes are mutually exclusive. Round-4 `TOOL_FIXED` is credited before any model job. When a wrong decision and a repaired tool error overlap, the sequence is assigned to the root cause rather than double-counted.
- `MODEL_SAVABLE` means the goal plus then-visible records, together with general platform/synonym priors, were enough in principle; no trace-specific hindsight was required.
- Claude token attribution uses exact per-message input usage, deduplicating streamed message fragments and splitting batched tool calls. Codex transcripts expose only the final run total, so per-call values are a monotonic transcript-size allocation normalized to that total.
- Percentages use official run input as denominator. Attributed Grounder input is 32,683,346 of 34,013,481, so unattributed non-call turns remain in the denominator and make the oracle percentages conservative.
- These are replay/log projections, not a prospective post-round-4 benchmark.

## Headline label totals

| arm | class | calls | % arm calls | attributed input tokens | % official input |
|---|---|---:|---:|---:|---:|
| grounder | NECESSARY | 468 | 53.7% | 15,805,516 | 46.5% |
| grounder | TOOL_FIXED | 272 | 31.2% | 12,889,830 | 37.9% |
| grounder | MODEL_SAVABLE | 128 | 14.7% | 3,810,943 | 11.2% |
| grounder | OTHER_WASTE | 3 | 0.3% | 177,057 | 0.5% |
| pw-mcp | NECESSARY | 702 | 95.6% | 21,507,565 | 89.5% |
| pw-mcp | MODEL_SAVABLE | 10 | 1.4% | 294,237 | 1.2% |
| pw-mcp | OTHER_WASTE | 22 | 3.0% | 879,892 | 3.7% |

The pw-mcp arm has little generic-model headroom under the conservative labelling: only exact repeated navigation/read decisions were counted. A generic layer therefore does not appear to be a major competitive equalizer.

## Per-job table

| model job | calls saved | % Grounder calls | input tokens saved | % Grounder input | attempts / tasks | agents | observability and difficulty |
|---|---:|---:|---:|---:|---:|---|---|
| destination_resolution | 56 | 6.4% | 2,005,570 | 5.9% | 12 / 10 | both | Requires semantic/menu priors such as “reviews” → Marketing > User Content > Reviews and PS4 → PlayStation 4. Some leaf labels are hidden before expansion, so this is not simple string matching. Medium-high difficulty for a small model; deterministic `open` already handles an explicitly supplied nested path. |
| answer_extraction | 39 | 4.5% | 773,282 | 2.3% | 6 / 5 | both | Rows or ratings were already returned. Low difficulty for extraction, but the large wa-109 case is arithmetic/memory over 308 rows; a cache-aware deterministic reducer or better agent memory is more appropriate than a neural model. |
| next_step_navigator | 25 | 2.9% | 702,359 | 2.1% | 10 / 7 | both | Counted for exact same-state repeats, premature reads before the needed control/collection existed, or receipts that already exposed the next target. As a general job this is a policy model, high difficulty for small CPU deployment. |
| collection_column_binding | 8 | 0.9% | 329,732 | 1.0% | 8 / 7 | both | Mostly invented columns, wrong home-page collections, or invalid aggregate shapes where schema/platform priors could choose the valid form. Medium difficulty as a constrained schema classifier; better receipts/query validation may cover part of it without a neural model. |
| option_widget_binding | 0 | 0.0% | 0 | 0.0% | 0 / 0 | — | No incremental oracle job remained. Round-4 individual option exposure and `set_checked` cover the observed size/radio failure. |
| visual_value_reading | 0 | 0.0% | 0 | 0.0% | 0 / 0 | — | No observed case where the answer required pixels rather than structured page records. |

## Projected calls and input tokens

“After tool” subtracts only calls/tokens labelled `TOOL_FIXED`. “After tool + oracle” additionally subtracts the inclusive oracle upper bound. pw-mcp has no round-4 subtraction because those deterministic improvements belong to the Grounder tool; its oracle row is shown only as a generic-layer sensitivity.

| scenario | arm | actual calls / input | after round-4 tool fixes | after tool + oracle |
|---|---|---:|---:|---:|
| all tasks | grounder | 871 / 34,013,481 | **599 / 21,123,651** | **471 / 17,312,708** |
| all tasks | pw-mcp | 734 / 24,023,105 | 734 / 24,023,105 | 724 / 23,728,868 |
| without wa-793 | grounder | 718 / 22,890,101 | **550 / 16,984,205** | **425 / 13,376,075** |
| without wa-793 | pw-mcp | 672 / 21,121,761 | 672 / 21,121,761 | 666 / 20,969,040 |

Thus the deterministic repairs alone project Grounder below pw-mcp by **18.4% calls and 12.1% input** on all tasks, or **18.2% calls and 19.6% input** without wa-793. The inclusive oracle would widen those gaps substantially, but the incremental gap is spread across broad policy/memory/semantic jobs rather than one narrow binding feature.

## Top five concrete oracle opportunities

1. **PS4 accessories category resolution, wa-238.** Grounder search-first detours cost 13 calls / 291,747 attributed tokens in `claude-claude-haiku-5-5__grounder__wa-238__0` calls 3–15 and 9 calls / 343,302 tokens in `codex-gpt-5.6-luna__grounder__wa-238__0` calls 2–10. A destination oracle must know or infer PS4 → PlayStation 4 and choose the category path rather than global search.
2. **Reviews destination in Magento admin, Luna wa-213.** Calls 2–7 and 9–11 cost 9 calls / 516,921 tokens. The agent explored Catalog/products before reaching Marketing > User Content > Reviews; the goal only asked for Antonia Racer Tank reviews rated ≤3.
3. **Aggregate already captured orders, Luna wa-109.** Calls 7–31 cost 25 calls / 414,300 tokens. After a complete 308-row capture at call 6, the agent issued monthly filtered queries one at a time even though later receipts explicitly reported immutable cache reuse. This is answer extraction/memory, not page understanding.
4. **Use review evidence already exposed, Luna wa-120.** Calls 2–5 and 17–19 cost 7 calls / 292,854 tokens across destination and answer extraction. Detail/open receipts and visible review rows already contained the ratings needed for the final count.
5. **Capture order-detail evidence on the first visit, wa-332.** Repeated detail-page opens cost 5 calls / 157,596 tokens in `claude-claude-haiku-5-5__grounder__wa-332__0` calls 11, 13, 15, 17 and 19, plus 7 calls / 110,824 tokens in `codex-gpt-5.6-luna__grounder__wa-332__0` calls 7, 19, 21, 23, 25, 27 and 29. A next-step oracle would read the needed shipping/subtotal evidence before leaving each detail page.

## Validation

Fixed-seed random sample (`seed=20260308`) of ten Grounder labels, checked against raw server logs:

| sample | label before audit | verdict |
|---|---|---|
| Haiku wa-332 call 14 `snapshot` | NECESSARY | agree — this is a new order page; the same arguments on other order pages are not duplicates. |
| Haiku wa-793 call 22 `act` | TOOL_FIXED | agree — exact stale cart-control retry after revision 35. |
| Luna wa-148 call 6 `read_rows` | NECESSARY | agree — first Items Ordered read on order 179. |
| Luna wa-387 call 15 `act` | NECESSARY | agree — expands/opens review detail not already read. |
| Haiku wa-275 call 9 `act` | NECESSARY | agree — required search submit click after query entry. |
| Luna wa-793 call 13 `act` | NECESSARY | agree — disambiguates/open cart after an ambiguous `open My Cart`. |
| Luna wa-109 call 32 `done` | NECESSARY | agree — terminal answer remains required. |
| Luna wa-238 call 14 `open` | TOOL_FIXED | **disagree; corrected to NECESSARY** — this exact category+sort open is the retained post-fix navigation operation. |
| Luna wa-290 call 12 `done` | NECESSARY | agree — terminal answer remains required. |
| Luna wa-109 call 25 `read_rows` | MODEL_SAVABLE:answer_extraction | agree — receipt says the complete immutable 308-row capture was reused; another month slice added no page evidence. |

Initial random-sample agreement was 9/10; after the wa-238 correction the sampled final labels are 10/10. The simple heuristic was also compared with hand-adjudicated labels over nine complete attempts (wa-109, wa-238 both agents, wa-213, wa-284, wa-6, Luna wa-793, wa-332, wa-120). Raw heuristic agreement was only **145/276 calls (52.5%)**, mainly because semantic destination choice and post-fix minimal paths require sequence-level judgement. Consequently the heuristic is a draft classifier only; `tools/model_oracle.py` freezes the hand-audited sequence overrides in `MANUAL_GROUNDER` so the final `labels.jsonl` is reproducible.

## Limitations

- The largest destination labels assume general learned priors about Magento/store structure. If “observable” is interpreted as literally visible text only, with no learned platform knowledge, much of `destination_resolution` disappears; the all-destination-removed sensitivity above is 8.3% calls and 5.3% tokens.
- Historical DOMs were not archived. Some counterfactuals rely on truncated snapshots, receipts and visible labels rather than a complete page reconstruction.
- Manual minimal-path judgements are subjective, especially where a correct logical operation first appeared with wrong arguments. The audit corrected one such case in wa-238; similar boundary cases remain possible.
- Some wrong-decision sequences also contain round-4-repaired action errors. Those sequences were assigned to the root wrong decision rather than double-counted; the exact split inside a sequence is therefore uncertain.
- Codex per-turn usage is estimated because transcripts expose only total usage. Claude usage is exact.
- Token subtraction is an upper-bound marginal-turn accounting exercise. It does not model changed downstream reasoning, cache behaviour, or the possibility that removing one bad call changes the cost of later necessary calls.
- No prospective post-round-4 agent run was performed. Success-rate effects are unknown.
- wa-793 is a purchase/mutate-like outlier despite the dev-set filter; hence the sensitivity table excludes it.
- The oracle upper bound does not establish that a small CPU model can learn these jobs, nor that it generalizes beyond Magento/WebArena.

## Artifacts

- Per-call auditable labels: `runs/model-oracle/labels.jsonl`
- Machine-readable aggregates and projections: `runs/model-oracle/summary.json`
- Reproducible labeller/accounting code: `tools/model_oracle.py`
- Unit tests: `tests/test_model_oracle.py` (`6 passed`)
