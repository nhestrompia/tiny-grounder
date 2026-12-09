# Account order reads, round 11

## What changed

- Order-history extraction now understands range totals such as `1 to 4 of 9`, records the current page size, and exposes a per-page limiter control when one is present.
- Paginated order rows keep typed date/currency values through `read_rows`. Compact results expose `links` as one row-aligned relative href or null per row, plus one shared `link_call` template. Labels, keys, live refs, and per-row `next_call` objects are diagnostic evidence in `detail="full"` rather than compact output.
- Order detail extraction now exposes labeled detail blocks as `key_value` collections: shipping/billing addresses, shipping/payment methods, totals, plus a compact `Summary` collection for status/date/heading when those facts are outside row collections. Payment methods use their title text and omit supplemental card details.
- `open` receipts include up to three compact key-value blocks beside the main line-item collection. Handles for those inlined blocks keep only handle/name/kind/total rather than repeating their rows.
- Code mode now has `lookupRows(parentCollection, parentOptions, detailCollection, detailOptions, lookupOptions)`. It reads the sorted/filtered parent rows, statically fetches linked detail pages in small batches, applies the detail query, stops at a detail-page budget, and reports `partial`, `stop_reason`, candidate counts, and bounded errors.
- The original MCP `INSTRUCTIONS` text is unchanged from the base branch. The bounded lookup pattern is documented only in the `run` tool description.

## Local verification

- Added `tests/test_round11_account.py` plus account dashboard, three-page order-history, and three order-detail HTML fixtures.
- The tests cover pager totals/limiter extraction, typed detail rows/options/totals, detail fields, payment-title extraction, sorted traversal across pagination, date-period filtering, status filtering, row-aligned compact links, full-detail refs, compact open receipts without duplicated key-value rows, successful cross-page item lookup, and partial reporting at the detail budget.
- The traverse fixture includes a serialized-size regression check: compact link output must remain within 25% of the same envelope with the link affordance removed.
- Deep extraction comparison against the pre-review `dom.js` on the 25 existing `collection_*.html` fixtures found no collection content changes.
- `uv run pytest -q -k "not live"`: 1,698 passed, 72 skipped, 20 deselected in 4m53s.
- Read-only localhost:7770 check used `ensure_webarena_auth` with a fresh shopping storage state in a temporary path; no orders or account fields were mutated. Order history traversal read all 37 rows across 4 pages with 37 row-aligned relative links. The first order detail exposed Items Ordered Totals, Order Information including Payment Method, and Summary. Inlined key-value handles contained only handle/name/kind/total. Authenticated `lookupRows` found the probe item after scanning 4 detail pages, reported partial coverage with stop reason `match_limit`, and had no fetch errors.

## Compact receipt sizes on localhost:7770

Sizes are characters in the compact JSON envelope (`ensure_ascii=False`, compact separators):

- history `open`: 1,671
- order history `read_rows(scope="traverse")`: 5,610
- order detail `open`: 2,563

## Remaining risks

- Detail-block detection is heuristic. It uses generic labels, aria text, and common detail/address/summary container semantics rather than site-specific strings, but unusual markup can still be missed or grouped conservatively.
- `lookupRows` depends on detail pages being available as same-origin static HTML. Dynamically rendered detail collections can produce bounded fetch/query errors; those are reported in the result instead of being silently treated as absence.
- Rows collected from earlier pagination pages cannot safely expose live click refs after the pager advances, so their portable compact action is the shared `open` link template; live refs are diagnostic evidence in full-detail reads.
