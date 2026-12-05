# M2 behavior diff: winning teachers vs failing qwen3:8b

Date: 2026-12-05. Offline analysis only. The locked WebArena test split was not read or decoded.

## Samples and leakage boundary

- **Teacher wins:** 33/50 grounder-arm trajectories in `runs/webarena/explore128` with `score=1.0` (16 Haiku, 17 Luna). These use the older 5-tool surface (`snapshot`, `open`, `act`, `read_rows`, `done`).
- **Primary qwen failures:** 11/12 grounder-arm trajectories in `runs/local-agent/webarena-dev-qwen3-5d` with official score 0. wa-273 is excluded because it is the one official win.
- **Replication qwen sample:** `runs/local-agent/webarena-dev-qwen3` shows the same orientation gap: among its 11 failures, 10 started with `open` and 1 started directly with `read_rows`; none started with `snapshot`.
- Task IDs are used below only as trace references. The derived rules are task-agnostic: no site URLs, menu names, product names, or answers are needed.

Counts are trajectory counts. “Follows” means the behavior is present at the decision point that matters, not that every call in the trajectory was perfect. Where a rule only applies to a subset (for example trajectories containing `act`), the denominator is shown.

## Quantitative comparison

| metric | teacher wins (n=33) | qwen 5d failures (n=11) |
|---|---:|---:|
| calls/task, mean | 15.2 | 7.7 |
| calls/task, median [range] | 11 [4–39] | 6 [2–24] |
| input tokens, mean | 476.8k | 29.9k |
| input tokens, median | 384.9k | 23.0k |
| output tokens, mean | 2.1k | 4.8k |
| output tokens, median | 1.8k | 4.2k |
| total tokens, mean / median | 478.9k / 386.4k | 34.7k / 28.8k |
| wall seconds, mean | 68.4 | 289.5 |
| wall seconds, median [range] | 57.0 [19.6–212.6] | 217.0 [66.7–609.5] |
| tool errors, mean / median | 1.8 / 0 | 2.2 / 0 |
| error-free trajectories | 17/33 | 6/11 |
| first tool = `snapshot` | 33/33 | 0/11 |
| first `open` status `arrived` | 24/29 with an `open` | 0/11 |
| first `open` status `unsupported`/`ambiguous`/`partial` | 0/1/3 | 7/2/2 |
| final `done` accepted without tool error | 27/33 | 6/11 |

Token caveat: teacher input tokens include cumulative cache-read/context tokens from the hosted-agent harness; qwen input tokens are Ollama cumulative prompt evaluations. Both measure growing-context cost, but they are not direct dollar-cost equivalents. The important contrast is behavioral: qwen uses fewer calls because it stops early or loops narrowly, not because it reaches evidence efficiently.

### Time to first evidence-bearing result

Objective proxy used here: first non-error `open` reported `arrived` at a non-generic destination, or first non-error `read_rows` with at least one row. Because the Codex teacher transcripts do not expose per-item timestamps, the cross-model timing uses cumulative tool/server execution time and excludes model thinking; it is a lower-bound comparison. qwen wall-clock time is also shown because local-model latency is operationally important.

| metric | teacher wins | qwen 5d failures |
|---|---:|---:|
| trajectories reaching the evidence proxy | 31/33 | 5/11 |
| median tool-time to first evidence | 9.0 s | 23.5 s |
| mean tool-time to first evidence | 12.3 s | — |
| median qwen wall-clock to first evidence | — | 202.0 s |

The two teacher exceptions were navigate-style wins completed through direct UI actions rather than an `open`/row evidence event. Six qwen failures never reached even this lenient evidence proxy before stopping or timing out.

## Per-trajectory step patterns

Legend: `S=snapshot`, `O=open`, `R=read_rows`, `A=act`, `F=find`, `D=done`; `!` marks one or more tool errors inside that compressed group. Repeated consecutive calls are collapsed with `×n`.

### Winning teachers

| teacher win | task | calls/errors | compressed step pattern |
|---|---|---:|---|
| haiku | wa-109 | 4/0 | `S → O → R → D` |
| haiku | wa-120 | 13/0 | `S → O → R → O×4 → S → O → S → O → R → D` |
| haiku | wa-202 | 4/0 | `S → O → R → D` |
| haiku | wa-210 | 6/0 | `S → O×2 → S → R → D` |
| haiku | wa-213 | 7/1 | `S → O → R → O×3 → !D` |
| haiku | wa-238 | 39/12 | `S → O → S → A → S → A → R → S → A → S → O/R alternating → D` |
| haiku | wa-243 | 8/0 | `S → O → R → A → O → S → R → D` |
| haiku | wa-24 | 8/3 | `S×2 → A → R → S → R×2 → !D` |
| haiku | wa-275 | 10/3 | `S → A×2 → S → A×3 → S → A → D` |
| haiku | wa-290 | 10/1 | `S → O → R×3 → S → O → S → R → D` |
| haiku | wa-300 | 7/0 | `S → O → R → O → S → A → D` |
| haiku | wa-323 | 10/1 | `S → O → R → O×2 → R → S → O → R → !D` |
| haiku | wa-332 | 21/0 | `S → O → R → repeated O/S detail verification → D` |
| haiku | wa-335 | 27/0 | `S → O → R → repeated O/R detail verification → D` |
| haiku | wa-387 | 24/8 | `S → A/S search refinement → O/R verification with retries → D` |
| haiku | wa-43 | 4/0 | `S → O → R → D` |
| luna | wa-109 | 32/2 | `S → O → S → A → S → R×26 → D` |
| luna | wa-120 | 21/0 | `S/O/A interleaved with frequent S → R → A/O detail verification → D` |
| luna | wa-202 | 7/1 | `S → O → R×4 → D` |
| luna | wa-210 | 8/0 | `S → O → S → A → S → O → R → D` |
| luna | wa-213 | 24/4 | `S×2 → O/S/A navigation → R → detail A/S verification → !D` |
| luna | wa-238 | 16/3 | `S → A×4 → S → A → O → R → S/O/A target confirmation → D` |
| luna | wa-243 | 14/0 | `S → A → repeated S/O/A navigation → R → A/O/R verification → D` |
| luna | wa-24 | 11/4 | `S → R → S/A/S refinement → R×2 → !D` |
| luna | wa-275 | 9/2 | `S → A → S → A → S → A×3 → D` |
| luna | wa-290 | 12/0 | `S → A → S → A → S → R×3 → O → S → R → D` |
| luna | wa-300 | 6/0 | `S → A → S → R → O → D` |
| luna | wa-323 | 10/0 | `S → A → R → repeated O/R detail verification → D` |
| luna | wa-332 | 37/0 | `S → A → O → R → repeated O/R/S detail verification → D` |
| luna | wa-335 | 30/0 | `S → A → R → repeated O/R detail verification → D` |
| luna | wa-387 | 18/3 | `S → R → S/A search refinement → R/A/S verification → D` |
| luna | wa-43 | 15/1 | `S → O → repeated S/A correction → R → D` |
| luna | wa-6 | 29/9 | `S → O → S → R → repeated S/A form correction → R×3 → D` |

Teacher pattern summary:

1. **First observe.** Every win starts with `snapshot`.
2. **Then choose a destination from evidence.** Short wins use an exact hierarchical destination or an observed link/path. Longer wins often expand one level, snapshot again, then click or open the child.
3. **Query only after the target is visible/ready.** Detail-oriented retrievals alternate `open` and `read_rows` deliberately: list first, detail pages second, then aggregate.
4. **Re-observe before acting.** All 22 winning trajectories containing `act` had a snapshot before the first act. Luna especially uses a tight `act → snapshot → act` loop.
5. **Errors are repaired, not baked into the answer.** Nine winning teacher runs had a `read_rows` error; all nine later produced a successful read. Teachers often burn many calls correcting form state, refs, or query shape.
6. **Stop after evidence.** Winning runs may be long, but the length is usually verification work. They do not stop after the first ambiguous/unsupported receipt.
7. **Packaging is mostly but not perfectly clean.** All 33 called `done`; 27/33 final `done` calls were tool-clean. Six official wins still had a final `done` schema/type error in the older harness, so this is a useful but not sufficient teacher behavior.

### Failing qwen runs (current 5d tool)

| qwen failure | calls/errors | outcome | compressed pattern | terminal behavior |
|---|---:|---|---|---|
| wa-109 | 5/0 | textual final | `O×3 → R×2` | accepted empty aggregate output as success; no `done` |
| wa-202 | 7/3 | textual final | `O/R batched → O → A → R×2 → invalid D` | queried before arrival, then returned a null-shaped success as text |
| wa-203 | 4/0 | wrong answer | `O×2 → R → D` | trusted one row from an incomplete/incorrectly controlled population |
| wa-238 | 2/0 | wrong answer | `O → D` | converted one ambiguous navigation result into immediate not-found |
| wa-284 | 6/1 | wrong answer | `O×2 → !R → O → R → D` | used an unsupported filter/column, read empty partial evidence, then stopped |
| wa-332 | 10/2 | wrong answer | `O×2 → S → A → F/!R repeated → D` | lost account context, entered a guest/dead-end flow, queried nonexistent collections |
| wa-335 | 11/0 | textual final | `O → A×5 → F/O/F/O → A` | attempted authentication without verifying control outcomes, then wandered; no `done` |
| wa-345 | 5/0 | wrong answer | `O → F → O → F → D` | stopped as not-found after shallow guesses rather than following the visible navigation hierarchy |
| wa-43 | 8/3 | wrong answer | `O → F → !R×2 → F → R×2 → D` | answered from a convenient but wrong/visible-scope collection after column errors |
| wa-6 | 3/0 | textual final | `O×3` | never read evidence; plain-text not-found |
| wa-793 | 24/15 | wall cap | repeated batches of `O/R/A/D`, many dependent and invalid | invented operations/refs/tables, repeated the same batch, never verified a state change |

qwen pattern summary:

1. **No orientation.** All 11 failures start with `open` (the earlier run replicates this: no failing qwen run started with `snapshot`).
2. **Destination guessing.** First opens are bare semantic guesses or invented hierarchies, often with sort/filter intent attached before the target schema is known. None of the 11 first opens reaches `arrived`.
3. **Query before verification.** qwen queries while still on a generic page, after only a partial navigation, against a convenient wrong collection, or against invented SQL tables/columns.
4. **Evidence misuse.** It accepts `rows=0`, null projections, partial coverage, wrong collections, or one row from an unverified ordering as final evidence.
5. **Authentication confusion.** In account-dependent tasks it does not preserve the distinction between signed-in account pages and guest/account-creation flows. In the longer failure it types credentials but never verifies whether submission succeeded and clicks through unrelated pages.
6. **Dependent batching.** Most failures are sequential, but the two worst batching cases issue dependent `open/read/act/done` calls in one turn. wa-793 repeats this pattern and generates 15 errors.
7. **Premature stopping.** Six failures end in a not-found style outcome after shallow search; four end as plain text without an accepted `done`; one hits the wall cap after repeated invalid batches.
8. **Lower call count is not efficiency.** qwen averages 7.7 calls because it under-explores. Winning teachers average 15.2 calls and spend the extra calls on orientation, verification, detail traversal, and recovery.

## Ranked task-agnostic behavior rules

| rank | rule | teacher-win evidence | qwen-failure counterevidence |
|---:|---|---|---|
| 1 | **Snapshot before acting.** Inspect navigation, session state, controls, collections, handles, and fields before choosing a destination or query. | 33/33 start with `snapshot` | 11/11 start with `open` instead |
| 2 | **Ground destinations in observed UI/receipts.** Prefer exact visible paths; after unsupported/ambiguous/partial navigation, re-observe and refine instead of guessing or stopping. | first open reaches `arrived` in 24/29 applicable wins; the rest recover after observation | first open reaches `arrived` in 0/11; 7 unsupported, 2 ambiguous, 2 partial |
| 3 | **Do not query before target readiness.** The receipt or snapshot must show the intended page/collection; do not use a convenient wrong collection. | 31/31 wins with reads base final evidence on a verified target collection | 4/7 failures with reads query before arrival or against the wrong/dead-end collection |
| 4 | **Copy schema exactly.** Use exact collection handles, table aliases, columns, field values, and supported operations; follow `corrected_call` after tool errors. | 31/31 wins with reads eventually use valid target schema | 6/7 failures with reads invent/misuse schema or values; 5 have explicit unknown collection/column/SQL errors |
| 5 | **Validate evidence before using it.** Empty rows, null projections, partial coverage, wrong collections, and unverified ordering are not evidence. Population questions need complete traversal or a verified aggregate. | 31/31 wins with reads have positive task-matching evidence before answer | 7/7 failures with reads violate this; the other 4 stop with no read evidence at all |
| 6 | **Treat authentication as state.** Before account queries, check signed-in state; if signed out, authenticate and verify success. Never use guest flows for account data. | 8/8 applicable account wins preserve/verify account context | 2/2 applicable account failures lose it or fail to verify login |
| 7 | **Use fresh refs and re-observe around actions.** Snapshot after navigation or before control use when the needed ref may have changed. | 22/22 applicable wins snapshot before first `act` | 3/4 applicable failures act without prior observation; the long login failure uses stale/wrong controls |
| 8 | **One dependent step per turn.** Do not batch calls whose inputs depend on pending receipts. | 33/33 wins are sequential; no parallel tool batches detected | 2/11 failures batch dependent calls; those two include the worst invalid-call loop |
| 9 | **Stop only after evidence or exhaustive search, then package through `done`.** Do not use plain-text finals; use not-found only after visible alternatives are exhausted. | 33/33 call `done`; 27/33 final done calls are tool-clean; all reach positive evidence first | 5/11 lack an accepted done; 6/11 stop as premature not-found/no-evidence outcomes; wa-793 never verifies its intended mutation |

### Draft system-prompt block (197 Qwen3 tokens)

```text
1. Snapshot first: inspect navigation, sign-in state, controls, collections, handles, fields.
2. Use only destinations observed in UI/receipts, preferably exact visible paths. If open is unsupported, ambiguous, or partial, re-observe with snapshot/find and refine; never repeat a guess.
3. Query only after the intended page or target collection is ready. Copy handles, table aliases, columns, and operations exactly; follow corrected_call after errors.
4. One dependent step per turn. After page changes, use fresh refs only.
5. Before account queries, verify sign-in. If signed out, authenticate with provided credentials; never use guest flows.
6. For population questions, traverse to completion or use a verified aggregate. Empty rows, nulls, partial coverage, and wrong collections are not evidence.
7. Answer only from positive evidence matching the objective. Use NOT_FOUND only after exhausting visible alternatives. Finish with done in the required schema, never plain text.
```

## M2 implications

1. The prompt should not merely say “use tools”; it must force an orientation step and make unsupported/ambiguous receipts a signal to re-observe.
2. The biggest expected gain is not better SQL syntax. It is evidence discipline: correct target, correct session, complete coverage, non-empty/non-null payload, then answer.
3. `find` should be a recovery/orientation tool after a snapshot, not a substitute for navigating the visible hierarchy.
4. The evaluation should separately score: first tool is `snapshot`, first open reaches a non-generic target, first read happens after target readiness, rows/coverage are positive/complete, done is accepted, and final answer correctness. These intermediate metrics will show whether M2 fixes behavior even before end-to-end accuracy moves.
