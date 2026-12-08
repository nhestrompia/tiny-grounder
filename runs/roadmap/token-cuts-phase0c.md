# Token cuts phase 0c — review round 3

Offline measurements only. No live/shared-shop benchmark or WebArena TEST data was used. `scripts/measure_token_cuts.py` extracts the real recorded fixtures (`collection_products.html`, `collection_admin_grid.html`, `collection_multipage_page1..3.html`, `agent_form.html`, `desktop/font_book_window.json`, and `uia/explorer_details.json`) and reports exact `tiktoken` counts. The tables below use `cl100k`; the harness also emits `o200k`. “Before” is the archived base commit `7e485c6`; “after” is this working branch. Both sides ran the same harness copy, so changed measurement scenarios are directly comparable.

## Real-fixture token measurements

### Snapshot, complete fit (cl100k tokens)

| fixture | base 7e485c6 | after | reduction |
| --- | ---: | ---: | ---: |
| agent_form.html | 422 | 360 | 14.7% |
| collection_admin_grid.html | 808 | 573 | 29.1% |
| collection_multipage_page1.html | 841 | 540 | 35.8% |
| collection_multipage_page2.html | 846 | 545 | 35.6% |
| collection_multipage_page3.html | 767 | 498 | 35.1% |
| collection_products.html | 780 | 500 | 35.9% |
| explorer_details.json | 324 | 233 | 28.1% |
| font_book_window.json | 335 | 225 | 32.8% |

`o200k` complete-fit counts moved in the same direction (agent_form.html: 432→367; collection_admin_grid.html: 848→599; collection_multipage_page1.html: 907→576; collection_multipage_page2.html: 912→581; collection_multipage_page3.html: 825→530; collection_products.html: 825→522; explorer_details.json: 326→235; font_book_window.json: 345→231).

### Snapshot items packed in a 500-token budget

| fixture | base tokens/items | after tokens/items |
| --- | ---: | ---: |
| agent_form.html | 420 / 5 | 358 / 5 |
| collection_admin_grid.html | 388 / 3 | 439 / 6 |
| collection_multipage_page1.html | 431 / 3 | 454 / 7 |
| collection_multipage_page2.html | 431 / 3 | 458 / 7 |
| collection_multipage_page3.html | 420 / 3 | 447 / 7 |
| collection_products.html | 409 / 3 | 458 / 8 |
| explorer_details.json | 322 / 1 | 231 / 1 |
| font_book_window.json | 333 / 4 | 223 / 4 |

The item count is navigation + controls + collections + metadata rows. Field/sample detail is accounted in packing but is nested inside its collection, so it is not double-counted.

### Other outputs

| output | base cl100k | after cl100k | delta |
| --- | ---: | ---: | --- |
| `read_rows`, real three-page collection fixture | 893 | 545 | -348 tokens |
| `find`, real form fixture with empty parent context | 111 | 109 | -2 tokens |
| `find`, first collection page with real `Alpha` match | 215 | 215 | unchanged |
| populated compact `act` receipt | 86 | 80 | -6 tokens |
| populated compact `open` receipt | 144 | 145 | +1 tokens |

### Snapshot packing time, median ms at budget 500

| fixture | base | after |
| --- | ---: | ---: |
| agent_form.html | 0.070 | 0.078 |
| collection_admin_grid.html | 0.843 | 0.440 |
| collection_multipage_page1.html | 0.810 | 0.456 |
| collection_multipage_page2.html | 0.778 | 0.478 |
| collection_multipage_page3.html | 0.754 | 0.423 |
| collection_products.html | 0.795 | 0.586 |
| explorer_details.json | 0.085 | 0.066 |
| font_book_window.json | 0.084 | 0.067 |

Timing medians are five-run local measurements and are secondary to the exact-output correctness tests; incremental and legacy packing are byte-for-byte equivalent on the real fixtures at budgets 200, 300, 500, and 800.

## Review-round implementation notes

- Incremental snapshot packing now materializes accepted collection `fields` and `sample_rows` candidates during final output reconstruction while retaining exact estimates.
- Receipt collection slimming falls back to coverage-carried `state`, `visible`, `total`, and `complete` values.
- `truncated` is set only when a row/group limit actually removed rows or groups; unlimited grouped and aggregate reads do not report false truncation.
- Static cursors resume by attempted position (`next_url_index + 1`) rather than successful page count, so failed page fetches do not stall or rewind continuation. Cache reuse and page-bound classification use the same attempted position.
- Open guidance now uses collection `visible`/`coverage.seen` rather than a non-existent embedded row list when deciding whether `read_rows` needs `scope="traverse"`.
- `read_rows` distinguishes omitted `max_pages` from an explicit bound. Omitted uses full static indexing; explicit values, including values above the legacy 20-page default, are honored within the server safety cap. Continuation guidance omits `max_pages` when the caller did not supply one.
- `scripts/replay_relevance.py` tolerates omitted sparse snapshot sections and missing `budget.exceeded`.
- Compact query tests now exercise real row links, boundary ties, null counts, unvisited/collapsed rows, source sort/filter, error counts, SQL, aggregates, limits, and code-mode cursor resume.
- Internal diagnostic tools request `detail="full"` when they consume verbose diagnostics.
- Compact static error counts use the total number of errors, not only the five-error display cap.
- Code-mode `rows()` now passes omitted/null `max_pages` through as omitted and lets core validation reject booleans.
- Compact binder verdicts carry projected row positions, so compact consumers can join verdicts without verbose `row_keys`.
- Direct `query()`/`sql_query()` compatibility calls restore static indexing by default for default-sized traversals; `read_rows` continues to opt in explicitly.

## MCP follow-up

`grounder_tool/server/mcp_app.py` remains untouched. To expose full diagnostics, add `detail: str = "compact"` to its `read_rows` wrapper signature, include `"detail": detail` in the argument echo, pass `detail` as the final positional argument after `population_time_budget_seconds` in the `invoke(..., core.read_rows, ...)` call, and change the wrapper default to `max_pages: int | None = None` so omitted means full static indexing. Also add this instruction sentence: “Control refs are clickable by default even when `operations` is omitted; `operations` lists only additional or non-default actions. `read_rows` is compact by default; pass `detail="full"` for diagnostic metadata.”

## Verification

Directly affected regression modules for round 3: **65 passed**. Full train-extra suite: `uv run --extra train python -m pytest -q` — **1605 passed, 59 skipped, 1 warning in 398.71s**.
