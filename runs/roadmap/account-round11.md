# Account order reads, round 11

## What changed

- Order-history extraction now understands range totals such as `1 to 4 of 9`, records the current page size, and exposes a per-page limiter control when one is present.
- Paginated order rows keep typed date/currency values through `read_rows`. Detail links prefer action cells and compact `row_links` now carry the row key, label, absolute href, a live ref when the row is on the visible page, and an `open` `next_call`.
- Order detail extraction now exposes labeled detail blocks as `key_value` collections: shipping/billing addresses, shipping/payment methods, totals, plus compact page facts for status/date/heading when those facts are outside row collections.
- `open` receipts include up to three compact key-value blocks beside the main line-item collection.
- Code mode now has `lookupRows(parentCollection, parentOptions, detailCollection, detailOptions, lookupOptions)`. It reads the sorted/filtered parent rows, statically fetches linked detail pages in small batches, applies the detail query, stops at a detail-page budget, and reports `partial`, `stop_reason`, candidate counts, and bounded errors.
- MCP instructions and tool descriptions document the bounded lookup pattern. Instruction text is 1,098 characters, below the 1,140 budget.

## Local verification

- Added `tests/test_round11_account.py` plus account dashboard, three-page order-history, and three order-detail HTML fixtures.
- The tests cover pager totals/limiter extraction, typed detail rows/options/totals, detail fields, sorted traversal across pagination, date-period filtering, status filtering, visible-row refs, compact open receipts, successful cross-page item lookup, and partial reporting at the detail budget.
- Extraction comparison against the pre-change `dom.js` on the 25 existing `collection_*.html` fixtures found no added collections. The only differences were pager `page_size` fields of about 10-16 bytes per already-paginated fixture.
- `uv run pytest -q -k "not live"`: 1,698 passed, 72 skipped, 20 deselected in 4m49s.
- Read-only localhost:7770 check used `ensure_webarena_auth`; no orders or account fields were mutated. Order history traversal read all 37 rows across 4 pages, row detail links were present, the first order detail exposed Items Ordered Totals, Order Information, and Page details in its open receipt, and authenticated `lookupRows` found the probe item with no fetch errors. The lookup reported partial after scanning its bounded first batch, as intended.

## Remaining risks

- Detail-block detection is heuristic. It uses generic labels, aria text, and common detail/address/summary container semantics rather than site-specific strings, but unusual markup can still be missed or grouped conservatively.
- `lookupRows` depends on detail pages being available as same-origin static HTML. Dynamically rendered detail collections can produce bounded fetch/query errors; those are reported in the result instead of being silently treated as absence.
- Rows collected from earlier pagination pages cannot safely expose live click refs after the pager advances, so their portable action is the `open` `next_call`; live refs are emitted for rows visible on the current page.
