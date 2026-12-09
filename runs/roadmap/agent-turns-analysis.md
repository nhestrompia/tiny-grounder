# Agent-turn analysis: Haiku WebArena canary

Trace comparison for five shopping/shopping-admin attempts. Counts are tool calls in the recorded server traces; notes are short paraphrases only.

| task | tiny-grounder calls | pw-mcp calls | tiny outcome | main avoidable tiny-grounder calls |
|---|---:|---:|---|---|
| wa-25 | 8 | 6 | passed | two full snapshots after open/click; one visible `read_rows` immediately superseded by a traverse read |
| wa-43 | 4 | 2 (failed) | passed | none material; this is already close to the minimal open/read/done path |
| wa-204 | 19 | 9 (invalid harness run) | failed | early empty read, three screenshots, filter exploration, two scrolls, reads of anonymous/wrong detail tables, repeated finds for headings that should have named collections |
| wa-238 | 15 | 8 | failed | dead-end category find/open/snapshot cycle, manual sort-select/direction clicks, visible-only row read after sorting |
| wa-269 | 12 | 11 (failed) | failed | six non-converging finds, one exploratory snapshot, and a final click on the category control rather than the intended price facet |

## Task-specific diagnosis

### wa-25 — product reviews

Recorded sequence: open product, snapshot, find reviews, click tab, snapshot, read visible reviews, read all reviews, done.

The open and click receipts did not carry enough collection state to make either follow-up snapshot unnecessary. The visible `read_rows` returned a large row payload and was then repeated with `scope='traverse'`; the second call was the only retrieval call needed. A minimal path is open product, activate reviews, one population-scoped `read_rows`, done; if the open receipt exposes the reviews tab directly, the find step can also disappear.

### wa-43 — search terms report

Recorded sequence: snapshot, open report, read rows, done. This is already the desired shape. The only possible saving is the initial snapshot when the destination is already known, but that is agent policy rather than a tool-response gap.

### wa-204 — latest complete order line items

Recorded sequence included 19 calls: one snapshot, two opens, six row reads, three screenshots, three finds, three acts, done.

The first orders-grid extraction/receipt showed an empty grid, so the agent read rows, took a screenshot, opened filters and clicked before retrying. Once data was loaded, `read_rows` with status filtering, descending purchase-date sort and traversal did find the latest complete order in one call. On the order-detail page, however, collections were exposed as anonymous `#order · key_value/table N` names. The agent read the items table correctly once, then kept searching for order totals and metadata with screenshots, scrolls and extra table reads even though the task only needed the line items it had already seen.

A minimal path is: open orders; one `read_rows` filtered to complete status and sorted by descending purchase date; open the returned order link; read or inspect the named `Items Ordered` collection; done. Better detail-page collection names and first-row previews in the order-open receipt remove the screenshots, scrolls and anonymous-table probes.

### wa-238 — priciest item in nested category

Recorded sequence included three snapshots, four finds, four opens, two acts, one visible-only row read and done.

The agent first followed a weak `PS4 Accessories` lexical match toward the wrong top-level category, then recovered through the video-games category. It selected Price sorting manually, searched for a direction control, and used `open` on a generated sort-direction destination. Although the UI eventually reached descending order, the row read had no explicit sort and visible-only scope, so the answer depended on incidental UI state rather than a typed population query.

A minimal path is: open the nested category with `view.sort={field: Price, direction: desc}` or call `read_rows(..., sort='-price', limit=1)` after arrival; open the returned product link; done. Sorted/limited row reads must cover the population by default, and receipts must expose the current direction control so agents do not navigate it as a destination.

### wa-269 — women shoes plus price filter

Recorded sequence included six finds, two snapshots, one category open, two clicks and a failed done.

`find` returned relevant facet controls with counts, but tied them with generic navigation and product rows. Its suggested next call often chose the lower-value navigation/product match rather than the exact facet control. The agent searched for Women, Shoes and Price before acting, clicked Women, then searched again; after seeing the price facet it clicked the stale/previous Shoes control rather than the price control and concluded the combination was impossible.

A minimal path is: open the category; apply Women; apply Shoes; apply the price bucket; done. Facet controls with counts need to outrank generic navigation and product rows in `find`, and each act receipt needs enough updated collection/filter state to make another exploratory snapshot unnecessary.

## Cross-cutting causes

1. **Population semantics are surprising.** Plain sorted/limited reads default to visible rows unless the caller knows to ask for traversal. SQL already defaults to traversal, but structured reads do not.
2. **Receipts stop one step short.** Open/act receipts name collections and totals, but usually omit row previews, machine-readable view state and sort-direction refs.
3. **Detail-page identity is weak.** Key-value and item tables fall back to page-title or positional names instead of section headings such as Items Ordered and Order Totals.
4. **Find ranks lexical evidence before action value.** Generic navigation and product rows can outrank exact facet controls with counts; view controls can be mislabeled as navigation destinations.
5. **Instructions do not teach the short path.** The schema exposes `open(view=...)` and `read_rows(sort=...)`, but the guidance does not make descending sort or population-wide ranked retrieval obvious.

## Offline replay and token impact

Baseline output tokens below are exact `cl100k_base` counts of the recorded tiny-grounder tool results. Replay tokens are exact counts of the offline fixture responses produced after these changes. Fixture corpora are smaller than the live shops, so token figures are directional; call counts are the primary comparison.

| task | traced calls / output tokens | enabled path after changes | replay result |
|---|---:|---|---|
| wa-25 | 8 / 3,969 | open product, click Reviews from the open receipt, one population-scoped `read_rows`, done | 4 calls / 447 tokens on the review fixture (was not dependent on the two follow-up snapshots or the duplicate visible read) |
| wa-43 | 4 / 1,297 | unchanged: open report, read rows, done | already minimal; no regression expected |
| wa-204 | 19 / 6,249 | open orders, one typed status/date-ranked `read_rows`, open the order, read the named Items Ordered collection, done | estimated 5 calls / about 1,691 tokens from the admin-grid plus order-detail fixture replays; the static admin fixture cannot complete its non-navigating pager, so its typed row read was measured with explicit visible scope |
| wa-238 | 15 / 6,276 | open the category with descending Price view state, one `read_rows(sort='-price', limit=1)`, open the product link, done | retrieval replay was 3 calls / 728 tokens on the sortable category fixture (excluding the harness-priming URL open and product-detail navigation, which the small fixture does not model); expected live path is 4 calls. The sorted read traversed the population and echoed `population_scope='traverse'` |
| wa-269 | 12 / 7,149 | open the category, apply Women/Shoes/price facets directly from `find`/`act` receipts, done | estimated 5-8 calls depending on whether the category path is already known; no offline fixture contains the full Women+Shoes facet tree. Counted facet controls now return copyable `act` calls instead of open/navigation dead ends |


Live-trace-derived output-token estimates sum only the traced calls that remain necessary, so they are more comparable than the small-fixture replay sizes: wa-25 about 1,814 tokens (-54%), wa-204 about 2,521 (-60%), wa-238 about 1,657 (-74%), and wa-269 about 2,166 (-70%) for the optimistic five-call facet path. These are estimates, not a new live benchmark; new receipt previews add some tokens back, while removed snapshots/finds dominate the reduction.

Additional fixture checks:

- `open(collection_order_detail)` now names `Items Ordered` and includes first-row cells in declared column order (`Product Name`, `SKU`, `Price`, `Qty`), removing screenshots/scrolls needed only to identify anonymous tables.
- `open(category, view={'sort': {'field': 'Price', 'direction': 'desc'}})` returns machine-readable `view_state.sort`, the direction-toggle ref, the first two rows and a `read_rows` next call carrying the same descending sort.
- `read_rows(collection='Products', sort='-price', limit=1)` against a two-page products fixture returned the global maximum after static population traversal: coverage `seen=6`, `pages=2`, `complete=true`, `population_scope='traverse'`.
- MCP guidance/schema measurement uses the prior compact-object method: instructions 246 tokens (was 252), schema 996 tokens (was 1,005), total 1,242 tokens (was 1,257).

## Compact receipt token impact (review verification)

Exact `cl100k_base` counts of normalized compact JSON envelopes. Open receipts are real fixture opens. Act receipts use the same extracted fixture page shaped as a same-page changed-collection action, so the first-row-bearing path is measured rather than a static fixture no-op. `without first_rows` removes only the new row-preview array from the after receipt; it isolates the non-row overhead.

| fixture | receipt | before | after | growth | after without first_rows |
|---|---:|---:|---:|---:|---:|
| collection_products | open | 207 | 352 | +145 (70.0%) | 208 |
| collection_products | act | 226 | 365 | +139 (61.5%) | 221 |
| collection_admin_grid | open | 238 | 407 | +169 (71.0%) | 240 |
| collection_admin_grid | act | 224 | 384 | +160 (71.4%) | 217 |
| order_detail_admin_sections | open | 204 | 236 | +32 (15.7%) | 184 |
| order_detail_admin_sections | act | 260 | 299 | +39 (15.0%) | 220 |

Every measured after receipt carries `first_rows` for the opened or changed collection—the rows the agent would otherwise inspect with another read/snapshot. Nearly all growth is attributable to those rows: with only that array removed, products and admin-grid act receipts are below their parent-revision counts, while the corresponding opens are within 1-2 tokens because `first_relevant_row` now preserves displayed currency text. The order-detail fixture remains below 25% growth even with previews. Generated previews preserve displayed currency text (for example `$45.00`) while retaining typed values in the full receipt.
