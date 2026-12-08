# Token cuts phase 0c — review round 1

Offline measurements only. No live/shared-shop benchmark or WebArena TEST data was used. `scripts/measure_token_cuts.py` now extracts the real recorded fixtures (`collection_products.html`, `collection_admin_grid.html`, `collection_multipage_page1..3.html`, `agent_form.html`, `desktop/font_book_window.json`, and `uia/explorer_details.json`) and reports exact `tiktoken` counts (`cl100k`, with `o200k` also emitted by the harness). “Before” is commit `5cc4cb9`; “after” is this working branch.

## Real-fixture token measurements

### Snapshot, complete fit (cl100k tokens)

| fixture | before | after | reduction |
| --- | ---: | ---: | ---: |
| agent_form.html | 416 | 360 | 13.5% |
| collection_admin_grid.html | 794 | 573 | 27.8% |
| collection_multipage_page1.html | 827 | 540 | 34.7% |
| collection_multipage_page2.html | 832 | 545 | 34.5% |
| collection_multipage_page3.html | 753 | 498 | 33.9% |
| collection_products.html | 766 | 500 | 34.7% |
| explorer_details.json | 315 | 233 | 26.0% |
| font_book_window.json | 335 | 225 | 32.8% |

### Snapshot items packed in a 500-token budget

| fixture | before tokens/items | after tokens/items |
| --- | ---: | ---: |
| agent_form.html | 414 / 5 | 358 / 5 |
| collection_admin_grid.html | 374 / 3 | 439 / 6 |
| collection_multipage_page1.html | 417 / 3 | 449 / 7 |
| collection_multipage_page2.html | 417 / 3 | 453 / 7 |
| collection_multipage_page3.html | 406 / 3 | 442 / 7 |
| collection_products.html | 435 / 4 | 453 / 8 |
| explorer_details.json | 313 / 1 | 231 / 1 |
| font_book_window.json | 333 / 4 | 223 / 4 |

The item count is navigation + controls + collections + metadata rows. Field/sample detail is accounted in packing but is nested inside its collection, so it is not double-counted.

### Other outputs

| output | before cl100k | after cl100k | note |
| --- | ---: | ---: | --- |
| `read_rows`, real three-page collection fixture | 507 | 545 | +38 tokens; the increase is the intentionally restored conditional trust evidence (`end_evidence`/continuation diagnostics). It remains far below the pre-phase-0c verbose shape. |
| `find`, real collection fixture | 30 | 30 | unchanged on this small exact fixture |
| populated compact `open` receipt | 118 | 129 | +11 tokens; conditional trust metadata now survives compaction |
| populated compact `act` receipt | 61 | 61 | unchanged |

### Snapshot packing time, median ms at budget 500

| fixture | before | after |
| --- | ---: | ---: |
| collection_admin_grid.html | 0.587 | 0.425 |
| collection_multipage_page1.html | 0.585 | 0.476 |
| collection_multipage_page2.html | 0.618 | 0.452 |
| collection_multipage_page3.html | 0.569 | 0.403 |
| collection_products.html | 0.681 | 0.471 |

The larger synthetic-page regression still compares legacy and incremental outputs byte-for-byte across budgets. A direct operation-count test asserts that incremental packing uses fewer than one tenth as many exact envelope serializations; this avoids timing-only flakes.

## Review-round implementation notes

- Code mode now attaches envelope `next` to object data returned by `rows()` and has a cursor-resume regression.
- Static indexing distinguishes an explicit small `max_pages` from the default. Defaults retain full static indexing; explicit small bounds slice warm cache entries without refetching. Attempted and successful page counts are separate.
- `page_bound` no longer overwrites `time_budget` or fetch-incomplete stop reasons.
- Compact `read_rows` conditionally preserves matched/truncated, unvisited/collapsed rows, source filter/sort, SQL partial warnings, end evidence, error counts, and a short continuation action. Zero-cost fields stay absent on ordinary complete reads.
- `sql_query()` is full-detail by default, matching `query()`; `read_rows` remains compact by default.
- Snapshot output drops duplicate/default metadata: enabled true, empty parents, redundant kind/openable/label/id/state/visible/total/ready values, `read_rows_example`, universal hover/focus/click operation noise, empty top-level sections, and `budget.exceeded:false`. Parameterized operation examples remain.
- Collection fields are plain strings when id and label are equivalent. Consumers in open receipts accept either form.
- Grouped/aggregate rows no longer receive ambiguous single-row links.

## MCP follow-up

`grounder_tool/server/mcp_app.py` remains untouched. To expose full diagnostics, add `detail: str = "compact"` to its `read_rows` wrapper signature, include `"detail": detail` in the argument echo, and pass `detail` as the final positional argument after `population_time_budget_seconds` in the `invoke(..., core.read_rows, ...)` call.

## Verification

Primary regression suites: **106 passed** (`test_snapshot_budget.py`, `test_round6_static_population.py`, `test_server_query_traversal.py`, `test_server_code_mode.py`, `test_server_snapshot_first.py`).

Full train-extra suite: `uv run --extra train python -m pytest -q` — **1593 passed, 59 skipped** in 398.93s. After two small post-suite documentation/accounting cleanups, the directly affected regression modules were rerun: **87 passed**.
