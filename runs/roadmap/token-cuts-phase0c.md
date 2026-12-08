# Token cuts phase 0c

## Scope

Offline, deterministic changes only. No live/shared-shop benchmark was run. The measurement harness is `scripts/measure_token_cuts.py`; it uses the repo's synthetic scripted pages and reports bytes/4 because `tiktoken` is not installed in this environment.

## Result

| output / operation | before bytes | after bytes | before tokens | after tokens | token reduction |
| --- | ---: | ---: | ---: | ---: | ---: |
| `read_rows` complete three-page synthetic table | 1,811 | 293 | 452.75 | 73.25 | 83.8% |
| `find` on large synthetic page | 1,206 | 1,006 | 301.50 | 251.50 | 16.6% |
| compact `open` receipt fixture | 420 | 331 | 105.00 | 82.75 | 21.2% |
| compact `act` receipt fixture | 268 | 209 | 67.00 | 52.25 | 22.0% |
| `snapshot` on large synthetic page | 7,007 | 7,007 | 1,751.75 | 1,751.75 | 0.0% |

`snapshot_data` time on the same large synthetic page, budget 2000:

| implementation | median time | min time | speedup |
| --- | ---: | ---: | ---: |
| before: repack whole envelope per candidate | 108.598 ms | 94.034 ms | 1.0x |
| after: incremental exact fragment accounting | 17.157 ms | 17.086 ms | 6.33x |

## Changes

1. `read_rows` now defaults to `detail="compact"` through the primary API and code mode. Compact output keeps coverage truth (`seen`, `total`, `complete`, `pages`, `pages_expected`, `state`, `stop_reason`), row count, rows, column names, warnings/binding/answer-format metadata when present, and the top-level continuation cursor. It omits the verbose scope echo, population provenance, answerability diagnostics, row keys, verbose coverage UI/end evidence, empty filters/measures/sort objects, null link fields, and the duplicate in-data continuation cursor. `detail="full"` retains the diagnostic shape. The legacy `query()` compatibility path remains full-detail unless a caller explicitly passes `detail="compact"`.
2. Static catalog indexing is now available to `read_rows` for small `max_pages` values and static continuation cursors. The page bound is enforced both while fetching and when a warmer cache already contains later pages. Cursor state carries per-page row counts so a smaller fresh bound does not over-report cached coverage.
3. Snapshot budget packing now measures each candidate fragment once and incrementally computes the exact compact envelope size, including omitted counts, continuation text, safety redaction, collection field/sample replacements, and the digit width of `budget.estimated_tokens`. Regression tests compare the new output with the legacy packing algorithm across budgets and assert exact final estimates.
4. Empty/null output pruning was applied where it does not remove executable references or continuation data: collection `sort`/`filter` nulls in snapshots, empty find parents/refs, duplicated single-item navigation paths, empty nested receipt handles, empty collection receipt fields. The explicit compact detail marker remains because it is part of the receipt compatibility contract.

## Correctness notes

- Compact rows still expose continuation through the envelope's top-level `next` cursor; focused tests resume that cursor and observe cumulative coverage.
- Full-detail diagnostic callers were updated explicitly. `tools/binder_crawl.py` requests `detail="full"` because row reconstruction consumes `row_keys`.
- The MCP implementation file was intentionally not edited. `read_rows` already defaults to compact there. To expose full diagnostics through MCP, the mechanical follow-up is to add `detail: str = "compact"` to the `read_rows` wrapper signature in `grounder_tool/server/mcp_app.py`, include `"detail": detail` in its `args`, and append/pass `detail` in the `invoke(..., core.read_rows, ...)` call.

## Verification

Focused regression runs before the full suite:

- `tests/test_snapshot_budget.py`, `tests/test_server_query_traversal.py`, `tests/test_round6_static_population.py`: 60 passed
- Remaining server/token modules checked during repair: 81 passed
- Replay and round-six modules checked during repair: 25 passed, 4 skipped

Full suite: `uv run python -m pytest -q` — **1452 passed, 79 skipped** in 344.40s.

Environment-dependent tests now skip cleanly when their optional inputs are absent: the generated binder URL fence and optional torch installation. The production fence loader still fails closed when used outside tests.
