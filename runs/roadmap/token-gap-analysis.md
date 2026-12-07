# Token-gap analysis: grounder vs Playwright MCP compact

Date: 2026-12-07
Evidence: read-only benchmark artifacts under `runs/webarena/compare/logs` for the three shared WebArena tasks wa-149, wa-387 and wa-282.

## Answer in one paragraph

The 135k input-token gap is not caused by tool-schema overhead. The grounder arm already advertises less fixed tool text than the 24-tool Playwright MCP surface. The gap comes from successful tool responses that stay in model history: verbose `open` receipts, verbose `read_rows` metadata around the rows, and duplicated executable hints. Playwright MCP compact benefits from very small navigation receipts and from `--snapshot-mode none`, so actions do not automatically add a large page snapshot. The rows themselves are often necessary evidence; the removable part is the repeated envelope around them.

## Benchmark totals

Input tokens below are the benchmark's reported input-token accounting, including cache reads. `Weighted estimated tokens` means approximate response tokens multiplied by the number of later model turns that carried the response. It is an attribution heuristic, not a billing exact measurement.

| task | grounder input / calls | pw-mcp-compact input / calls | grounder excess |
|---|---:|---:|---:|
| wa-149 | 180,516 / 13 | 158,092 / 16 | +22,424 |
| wa-387 | 255,099 / 16 | 212,487 / 16 | +42,612 |
| wa-282 | 168,010 / 10 | 97,622 / 8 | +70,388 |
| total | 603,625 / 39 | 468,201 / 40 | +135,424 |

Success was equal at 2/3, so the target is to remove tokens without removing evidence needed for those successes.

## Fixed tool-definition overhead

Measured pre-change benchmark surface:

| arm | visible tools | names+description+schemas | instructions | total bytes | approx tokens/turn |
|---|---:|---:|---:|---:|---:|
| grounder, before this work | 7 | 5,452 | 956 | 6,408 | ~1,602 |
| pw-mcp-compact | 24 | 16,614 | 0 | 16,614 | ~4,154 |

Grounder was already about 10.2k bytes per turn cheaper in fixed surface. Therefore schema size explains none of the observed gap. It still matters absolutely because the fixed surface is present on every model turn.

After this worktree's schema changes, the measured grounder surface is:

| component | bytes before | bytes after |
|---|---:|---:|
| names + descriptions + input schemas + output schemas | 5,452 | 3,084 |
| server instructions | 956 | 956 |
| total fixed surface | 6,408 | 4,040 |

That is a 2,368 byte reduction, about 592 tokens per uncached turn, or up to about 18k input-token accounting across the 31 measured grounder model turns. Cache pricing can make the real cost smaller than the token-accounting number.

## Where carried response tokens went

Aggregate weighted estimates across the three tasks:

| arm/tool | weighted est tokens | raw once chars | calls |
|---|---:|---:|---:|
| grounder `read_rows` | 63,063 | 63,935 | 11 |
| grounder `open` | 52,563 | 36,363 | 18 |
| grounder `snapshot` | 16,044 | 6,876 | 3 |
| grounder `find` | 3,276 | 2,339 | 3 |
| grounder `act` | 1,531 | 1,531 | 1 |
| grounder `done` | 616 | 2,465 | 3 |
| compact `browser_snapshot` | 30,828 | 22,852 | 6 |
| compact `browser_evaluate` | 27,204 | 25,194 | 12 |
| compact `browser_navigate` | 4,238 | 4,039 | 16 |
| compact `browser_find` | 786 | 707 | 3 |
| compact `done` | 2 | 6 | 3 |

The clearest structural difference is navigation: 18 grounder `open` calls carried about 52.6k weighted tokens, while 16 compact `browser_navigate` calls carried about 4.2k. Compact navigation receipts in the transcripts are tiny `### Ran Playwright code` receipts, commonly only 150-280 chars. Compact does emit large snapshots and evaluations, but those are explicit model choices rather than automatic decorations on every navigation/action.

## Largest repeated grounder fields

Bytes are the sum of first occurrences; weighted tokens account for carrying in later turns.

| field | occurrences | raw bytes | weighted est tokens | assessment |
|---|---:|---:|---:|---|
| `read_rows.data.rows` | 10 | 27,003 | 27,324 | mostly necessary evidence |
| `open.data.handles` | 18 | 12,979 | 18,616 | useful, but over-broad and repetitive |
| `open.data.handles.controls` | 18 | 4,616 | 6,755 | useful subset |
| `open.data.handles.navigation` | 18 | 4,240 | 6,228 | useful subset |
| `open.data.first_relevant_row` | 16 | 3,765 | 5,405 | partly duplicates what `read_rows` should fetch |
| `read_rows.data.population` | 9 | 5,572 | 5,339 | mixed: some answerability evidence, some repeated schema |
| `read_rows.normalized_plan` | 10 | 5,513 | 5,151 | pure success echo |
| `open.data.handles.collections` | 16 | 3,367 | 4,520 | partly duplicates primary collection |
| `read_rows.data.coverage` | 10 | 3,365 | 2,976 | mixed: completeness matters, provenance is verbose |
| `read_rows.data.row_keys` | 9 | 2,589 | 2,971 | provenance cost, limited model use |
| `open collection read_rows example` | 16 | 1,980 | 2,910 | duplicate 1 of copyable hint |
| `open.data.next_call` | 16 | 1,980 | 2,910 | duplicate 2 of same hint |
| top-level `open.next` | 16 | 1,980 | 2,910 | canonical copy of same hint |
| `read_rows.data.scope` | 10 | 2,794 | 2,705 | mostly normalized-request echo |
| `read_rows.data.population.fields` | 9 | 2,487 | 2,331 | repeated collection schema |
| `read_rows.data.interpreted_as` | 8 | 2,296 | 2,146 | useful forgiveness evidence, can be capped |
| `read_rows.data.answerability` | 10 | 1,148 | 1,086 | important final-answer signal |
| `read_rows.data.coverage.ui` | 6 | 991 | 811 | mostly internal provenance |
| currency symbols inside rows | 5 | 633 | 636 | visible but not a major gap in this sample |

The same `read_rows` example appeared three times in compact `open` responses: `data.collection.read_rows_example`, `data.next_call`, and top-level `next`. Removing two copies is a pure deduplication saving of 3,960 raw bytes and about 5,820 weighted tokens in this benchmark.

Large responses are costly because they are early and persist. Examples from the transcripts:

| arm/task | tool | raw chars once | carried turns | weighted est tokens |
|---|---|---:|---:|---:|
| grounder wa-387 | `read_rows` | 6,633 | 8 | 13,266 |
| grounder wa-149 | `read_rows` | 8,570 | 6 | 12,855 |
| grounder wa-282 | `read_rows` | 11,036 | 4 | 11,036 |
| grounder wa-387 | `open` | 2,143 | 11 | 5,893 |
| grounder wa-387 | `open` | 2,239 | 10 | 5,598 |
| compact wa-149 | `browser_snapshot` | 17,388 | 5 | 21,735 |
| compact wa-387 | `browser_evaluate` | 6,771 | 7 | 11,849 |

Compact is not magically small everywhere. Its advantage is that large payloads are usually deliberate snapshots/evaluations, while grounder attaches medium-sized receipt machinery to almost every `open` and `read_rows` call.

## Implemented in this worktree

These are the low-risk reductions now implemented on branch `t3/analyze-token-gap`:

| reduction | benchmark estimate | status and risk |
|---|---:|---|
| Remove MCP output schemas (`structured_output=False`) | included in fixed-surface saving; output schemas were 876 bytes | Low. Responses remain one compact JSON text envelope; no duplicate structured/prose representation. |
| Compact generated input schemas | fixed surface 6,408 -> 4,040 bytes/turn combined with the item above | Low. Removes titles, null-only union branches and redundant null defaults. Small compatibility risk if a host explicitly sends `null` for omitted optional fields; the inspected benchmark calls never did so. |
| Keep only one executable `open` hint | up to ~5,820 weighted tokens | Low. Canonical hint remains top-level `next`; full detail still exposes verbose receipt data. |
| Drop `normalized_plan` on successful `read_rows` | ~5,151 weighted tokens | Low/medium. Public contract change, but normalized outcomes remain in `data.filters`, `data.sort`, `data.measures`, `data.scope`, and notes remain in `data.interpreted_as`. Errors keep `normalized_plan` for diagnosis. |
| Slim compact `first_relevant_row` | part of up to ~5,405 weighted tokens | Low/medium. Keeps key and first cell evidence; drops duplicated row/action refs. Full detail and `read_rows` preserve lossless access. |
| Remove duplicate current collection from compact `handles.collections` | part of ~4,520 weighted tokens | Low. Primary collection already has its own detailed compact block. |

A small offline fixture comparison of the same logical open payload shows the isolated compact open receipt falling from 1,175 bytes to 844 bytes (-28%). The benchmark saving should be larger on pages whose duplicated `read_rows` example includes long collection labels and traverse arguments. On the offline navigation fixture, the whole compact `open` envelope is 991 bytes versus 3,047 bytes for full detail.

Combined, the implemented items plausibly remove about 20k-32k carried input-token accounting over this three-task shape, with an upper bound around one quarter of the 135k gap. They do not close the whole gap because much of the remaining difference is genuine row evidence plus metadata that current correctness contracts use.

## Ranked remaining reductions

| rank | candidate | estimated weighted saving | risk to success |
|---:|---|---:|---|
| 1 | Split `read_rows` into default/compact and diagnostic detail: omit `scope` echo, coverage UI/cache provenance, and repeated `population.fields` by default | ~7,000 combined (2,705 + 1,975 + 2,331) | Medium. These fields are partly contractual today; tests and tools inspect them. A detail flag can make this safe. |
| 2 | Bound handles harder and compress repeated ref prefixes | perhaps 6k-10k of the 18.6k handle upper bound | Medium. Handles are executable state. Dropping all handles is unsafe; better caps and shorter refs are safer. |
| 3 | Omit or cap `row_keys` unless a binder/subgoal explicitly needs row provenance | up to ~2,971 | Medium. Useful for exact evidence binding, less useful for ordinary visual answering. |
| 4 | Cap `interpreted_as` notes and emit only non-obvious interpretations | perhaps 1k-2k | Low/medium. Notes explain forgiveness and prevent silent misreads, so do not remove them entirely. |
| 5 | Compact typed money cells in rows while preserving a machine-readable numeric form | only ~636 measured here, higher on price-dense pages | Medium/high. Typed currencies are semantically important; a raw-string-only representation can hurt comparison and answer formatting. |
| 6 | Terser `done` payloads | negligible carried tokens because `done` is terminal | Low value for input history despite large raw echoes. |
| 7 | Reduce initial snapshot size | part of 16k weighted snapshot tokens | High. The first snapshot is how the model obtains navigation, collection names and refs. Aggressive trimming can cost extra turns and success. |

## Interpretation for the next experiment

1. Run the same three tasks before changing deeper `read_rows` semantics. The implemented changes are intentionally receipt/schema-level and should not alter navigation or query behavior.
2. Compare both input tokens and success. If success stays 2/3 but the gap only falls by ~20k-30k, implement reduction 1 behind a `detail` contract rather than deleting population/coverage information outright.
3. Do not judge by raw response size alone. A 1k byte response made at turn 2 can cost more than a 5k byte response made at the final turn.
4. The MCP server cannot retract old messages; the host carries them. Every successful response therefore needs to be small at first emission, not merely small in a final answer.

## Test evidence added

`tests/test_token_efficiency.py` now proves that:

- all seven full-profile MCP tools advertise no `outputSchema`;
- advertised tool text is below 3,300 bytes and the generated `read_rows` input schema is below 850 bytes;
- noisy schema titles are removed;
- compact `open` keeps the executable hint only at envelope level;
- `read_rows_example` and duplicated current-collection handle entries are absent;
- compact first-row evidence is scalar and bounded.

Existing offline tests were updated to assert the new successful `read_rows` contract through `data.filters`, `data.sort`, `data.measures`, `data.scope`, and `data.interpreted_as` instead of the removed success-path `normalized_plan` echo.
