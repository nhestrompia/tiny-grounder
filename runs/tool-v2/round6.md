# Round 6: lossless structured evidence, stable collection identity, and complete populations

## Outcome

Round 6 removes the main evidence-loss boundaries in the records/extraction core. Authoritative `read_rows` results now retain full product names, order-item configuration, review bodies, typed totals, ratings, prices, and unit-bearing text instead of silently truncating them at compact-view boundaries. Paginated catalog populations can be indexed through same-origin static GETs without moving the user's browser, while coverage remains explicit when indexing is partial or impossible.

Headline verification:

- focused Round-6 regression tests: **18 passed**;
- traversal/identity/find integration subset: **21 passed**;
- naive Playwright-style caller: **39/39 positive variants accepted or interpreted**, **7/7 negative variants helpfully rejected**, **0 dead ends**;
- explore128 replay: **141 rows, 0 dead ends** — 130 now interpreted, 6 now succeed, 4 helpful errors with options, and 1 helpful error with a copyable fix;
- live WebArena receipts: `runs/tool-v2/round6-live-checks.json` (123,638 bytes), with successful reads for wa-146–wa-149, wa-21/wa-24/wa-26, wa-323, wa-279–wa-282, and wa-386;
- final full-suite result is recorded at the end of this report.

## What changed

### 1. Lossless authoritative reads

The authoritative row path no longer applies the old 160-UTF-16 cell cap or the roughly 500-character card/review body cap. This applies to structured rows and SQL row materialization. Static-fetch extraction uses the same lossless cell text rather than its own shorter copy.

Compact snapshots still abbreviate long cells. Compact text collection headers now say `cells clipped: use read_rows Cn`, and structured sample rows carry an explicit abbreviation note pointing to `read_rows`. This keeps the first-orientation view small without making the abbreviated value look authoritative.

Regression coverage is in `tests/test_round6_extraction.py`, `tests/test_views.py`, and updated SQL/query tests.

### 2. Detail-page substructures as typed collections

Generic extraction now recognizes three additional detail-page structures:

- order item option lists become typed columns such as `option-color`, `option-size`, and `option-fit-type`, with option metadata retained on cells;
- table footer totals become a key-value collection (`Items Ordered Totals` on Magento order details) instead of disappearing inside the items table;
- small card/review lists, including a two-review list, become a usable `Customer Reviews` collection with title, rating, author, date, and full content fields.

`key_value` is now a first-class collection kind in the shared records model and traversal/query path. Fixture coverage is in `tests/fixtures/collection_order_detail.html` and `tests/fixtures/collection_reviews_small.html`.

### 3. Stable collection identity and useful recovery

Snapshot collection handles are rebound to the immutable logical collection when positional extractor ids change across revisions or navigation. The rebinding uses structural evidence (kind, labels, columns, coverage/pager shape) and refuses weak or ambiguous matches; row payloads are not retained in alias history. Semantic names and handles therefore survive ordinary re-extraction when the collection is the same.

`unknown_collection` recovery payloads now suggest valid replacement calls. In particular, they do not re-embed the failing SQL or collection spelling unchanged. Regression coverage is in `tests/test_round6_identity.py`.

### 4. More precise `find`

`find` now suppresses zero-similarity and generic navigation/footer noise that previously looked like near matches. Exact row/control evidence ranks above menus; an honest empty result remains `no_matches`/`absent` rather than a list of weak lexical distractions. Regression coverage is in `tests/test_round6_find.py`.

### 5. Complete-population catalog access

`grounder_tool/server/static_population.py` adds generic same-origin pagination indexing. When the visible next-page control exposes a numeric page query parameter, the server:

1. infers that parameter from the first/next URL pair;
2. generates the remaining paginated URLs, bounded at 250 pages;
3. fetches them statically in bounded batches without moving the browser surface;
4. matches the same collection structurally on each fetched page;
5. merges rows by stable row identity; and
6. reports pages, errors, row bounds, completeness, and the browser's unchanged UI location.

This is not a Magento URL hack. The only contract is a same-origin numeric pagination parameter visible in the existing next link. One generic canonical-route tolerance is included for sites whose first page is `/result/` while later pages are `/result/index/`; unlike arbitrary endpoint guessing, this is the same route with the platform's conventional trailing `index` segment.

The default traversal row bound is now 10,000 rows, so a complete population is not silently cut off at the old 2,000-row boundary. Explicit bounds still produce honest partial coverage.

### 6. Canonical typed values

`display_value` now returns structured typed values where the type is known:

- rating: `{"value": 3.25, "scale": 5, "percent": 65}`;
- currency with a known code: `{"value": 12.74, "currency": "USD", "currency_symbol": "$"}`;
- currency with only a symbol: `{"value": 9.99, "currency_symbol": "$"}`;
- unit values such as dimensions/memory: `{"value": 16, "unit": "in"}` or `{"value": 2, "unit": "MB"}`.

This is an intentional output-shape change at the authoritative read boundary. SQL, grouping, ordering, and key canonicalization continue to use scalar semantic values internally; display serialization carries the type metadata. Tests were updated across query, desktop, code-mode, binding-oracle, and live-server suites.

Static web extraction now also infers card titles, prices, ratings, authors, dates, content, href-backed row keys, hidden elements, pagination metadata, and currency from document locale where possible. Currency inference is conservative: for example an `en-US` document can infer USD, while an ambiguous symbol alone does not invent a currency code.

## Live WebArena before/after evidence

State was reset with `uv run python -m tools.webarena_smoke16 ensure-state` before the final live run. The final receipt artifact is `runs/tool-v2/round6-live-checks.json`. The review-tab activation in the final script is server-driven: `find_text("Reviews")` locates the tab control, `act` clicks its ref, and `wait_for` waits for the AJAX-backed `Customer Reviews` text. No direct Playwright locator click is used.

### wa-146–wa-149: order item names, dimensions, and options

Before: order item text stopped at the 160-character cap; wa-149 exposed only `Color G` rather than `Green-vines`.

After: order rows are full-length and expose separate option cells. Examples from the final receipt:

- order 175 includes the full 200-character forest-canvas title ending `Size16"x24" Color Mist 16*24`; its typed option cell is `Mist 16*24`;
- order 157 includes `Artificial Plants Boston Fern ... (Pack of 2) Color Green-vines`; its color option is exactly `Green-vines`;
- order 157 also exposes `5x3ft(150X100CM)` as the size option, preserving the dimensions and units;
- order 173 exposes `Weiß` and `13.5 Women/12 Men` as distinct color/size options.

Maximum product-name lengths in the three inspected order details are now 200, 198, and 179 characters. The old path would have cut each at 160.

### wa-323: order totals

Before: `Order Totals` was an unknown collection; subtotal, shipping, and grand total were unavailable as structured evidence.

After: Magento order details expose `Items Ordered Totals` as a key-value collection. Order 173 returns:

```text
Subtotal              {"value": 186.59, "currency": "USD", "currency_symbol": "$"}
Shipping & Handling   {"value": 20, "currency": "USD", "currency_symbol": "$"}
Grand Total           {"value": 206.59, "currency": "USD", "currency_symbol": "$"}
```

The exposed label is `Items Ordered Totals`, not the exact ledger spelling `Order Totals`. Recovery and collection candidates therefore use the real visible collection name rather than inventing a stable alias the extraction does not support.

### wa-21, wa-24, and wa-26: reviews

Before:

- wa-21 review bodies were cut at about 500 characters;
- wa-24's two reviews did not form a usable collection;
- wa-26's decisive customer-service evidence could lie beyond the 500-character prefix.

After:

- wa-21 reads 12 review rows; content lengths include 571, 660, 1,112, and 906 characters;
- wa-24 reads a two-row `Customer Reviews` collection (content lengths 25 and 56) with author/date/rating fields;
- wa-26 reads 12 rows; content lengths include 3,433, 1,878, 2,606, 1,787, and 1,366 characters.

The final live run clicked the server-extracted `Reviews 12` or `Reviews 2` tab ref and then waited for `Customer Reviews`; every wait matched. This wait is necessary because Magento initially renders an empty `#product-review-container` and fills it asynchronously.

Some source review text itself is unusual. For example the live Magento markup literally contains the author string `GoldfishGoldfish`; extraction is not concatenating two separate author nodes in that case. Some long reviews also appear duplicated in the source population. These are source-data quirks to preserve, not evidence to clean away silently.

### wa-279–wa-282: complete catalog populations

Before: catalog traversal was slow or incomplete (the ledger example had only 240/5,578 rows after 20 UI pages), and exact titles were truncated.

After the final live run:

| task/query | rows in population | pages | complete | browser left at | examples of lossless titles |
|---|---:|---:|---|---|---:|
| wa-279 `sony` | 1,325/1,325 | 37/37 | yes | page 1 | 19 titles over 160 chars, longest 255 |
| wa-280 `anker` | 36 seen; no numeric total exposed | 1/1 | yes | page 1 | 29 titles over 160 chars, longest 210 |
| wa-281 `"oral b kids"` | 7 seen; no numeric total exposed | 1/1 | yes | page 1 | 2 titles over 160 chars, longest 189 |
| wa-282 `nike` | 193/193 | 6/6 | yes | page 1 | 33 titles over 160 chars, longest 206 |

For multi-page populations, coverage evidence explicitly says, for example, `indexed 37/37 paginated URLs by expanding the numeric 'p' parameter; 1325 unique rows`. The browser remains on the first result page. Aggregates are population-level: `sony` returned min price `$0.01`, max price `$21,999.99`, and count `1,325` while the row payload itself was limited to the requested first 250 rows.

This is server-side static indexing, not magic pushdown. It avoids manually clicking through the UI and mutating the browser surface, but it still performs bounded same-origin page fetches. Very large populations can therefore be network-bound; coverage reports expose failures rather than pretending completeness.

### wa-386: canonical rating percent

Before: the UGREEN row exposed only the raw-scale rating `3.25` (or equivalent text), so callers had to infer the scale and compute percent.

After the final live row is:

```text
title   UGREEN Lightning to 3.5mm Adapter Apple MFi Certified Headphone Adapter ... (full title)
price   {"value": 12.74, "currency": "USD", "currency_symbol": "$"}
rating  {"value": 3.25, "scale": 5, "percent": 65}
```

The full title is 177 characters in the receipt and is no longer clipped at 160.

## Size and token impact

The impact is intentionally asymmetric: compact views stay small, while authoritative reads now carry all evidence requested.

Measured final artifacts/payloads:

| payload | size | interpretation |
|---|---:|---|
| complete live receipt artifact | 123,638 bytes | includes several full review bodies and representative catalog rows, not just compact views |
| wa-26 review read | 22,857 chars | 12 rows with full bodies; longest body 3,433 chars |
| wa-21 review read | 11,158 chars | 12 rows with full bodies |
| wa-24 review read | 2,858 chars | complete two-row collection |
| first 250 `sony` title/price rows | 42,892 chars | row payload bounded by caller's `limit=250`; population coverage is separate |
| first 193 `nike` title/price rows | 32,281 chars | complete row population at requested limit |
| UGREEN visible five-row read | 3,967 chars | lossless title plus typed price/rating |
| order detail item read | about 3.7–4.2k chars | full product names plus separated option columns |

The increase is expected rather than accidental: the old caps saved characters by deleting exactly the evidence Round 6 needs. Review bodies are the largest growth because the old cap was approximately 500 characters and real bodies are often 1–3.5k characters.

Typed-value objects also increase per-cell size. A currency cell changes from `41.99` to roughly `{"value":41.99,"currency":"USD","currency_symbol":"$"}`. This is larger but removes ambiguous units/currencies and prevents callers from treating display text as a scalar.

The quantified same-response estimate is `runs/tool-v2/round6-size-impact.json`. It reapplies the old 160/500-character text caps and flattens typed objects in the saved Round-6 rows. Row-payload growth is approximately **55–60%** for the inspected order-item reads, **43%** for wa-21 reviews, **179%** for wa-26 reviews (whose full bodies are much longer than 500 characters), and **43–102%** for the five-row catalog samples. wa-24 is not a like-for-like increase because the two-review collection was not previously extractable at all.

Mitigations retained:

- snapshots and compact post-action receipts still abbreviate and now label the abbreviation;
- row reads remain caller-bounded through `limit` and column projection;
- aggregate calls do not need to return every row even when they use the complete population;
- static population indexing avoids the large cumulative cost of repeated UI snapshots/clicks and leaves the browser on page 1.

## Offline verification

- Round-6 focused files (`tests/test_round6_extraction.py`, `test_round6_static_population.py`, `test_round6_typed_values.py`, `test_round6_find.py`, `test_round6_identity.py`): **18 passed in 0.47 s**.
- `tests/test_server_query_traversal.py` plus identity/find tests: **21 passed in 65.46 s**.
- `tests/test_query.py`: **38 passed** during regression fixing.
- `tests/test_server_forgiveness.py`: **20 passed** during regression fixing.
- focused desktop/code-mode files: **24 passed** after updating typed unit expectations.
- final `tools/naive_caller_check.py`: `{"dead_end_count": 0, "positive_accepted_or_interpreted": 39/39, "negative_helpful_rejections": 7/7}`.
- final `tools/replay_explore128_actions.py`: **141 rows, 0 dead ends**; detailed artifact `runs/tool-v2/explore128-error-replay.md`.

## Remaining risks and known debt

1. **Asynchronous review loading is real.** Callers must wait for `Customer Reviews` or equivalent text after clicking a lazy tab. Immediate extraction can honestly see an empty container.
2. **Static indexing still uses network requests.** It avoids UI crawling and browser mutation, but a 37-page population is still 37 bounded static page fetches. Sites without numeric GET pagination, with POST-only paging, or with anti-static rendering may remain partial; coverage must be believed.
3. **`Items Ordered Totals` naming is literal.** It is not the exact ledger spelling `Order Totals`. The name reflects the visible section and avoids inventing an alias; semantic binding/recovery can still guide callers to it.
4. **Typed values are a breaking output-shape change.** Downstream callers that assumed display scalars must handle objects. The query engine's internal semantics remain scalar, but external receipts are typed.
5. **Source-data duplication is preserved.** Some Magento reviews and author strings are duplicated in the source itself. The extraction should not silently dedupe or clean evidence when duplication may be meaningful.
6. **Long-function debt remains.** Round 6 refactored the new static-population implementation into helpers, but several pre-existing functions still exceed the nominal ~40-line target (`scoped_page`, `observe_data`, `parse_cell`, `coerce_literal`, `render`, and parts of traversal). They should be split in a focused refactor rather than mixed into evidence extraction changes.
7. **Optional rank 7 was not implemented.** There is no bounded compound read that opens N detail links and reads one collection from each in one call.

## Final full-suite result

`uv run pytest -q` on the final tree: **1300 passed, 4 skipped in 472.17 s (0:07:52)**.

The first full Round-6 run exposed one remaining scalar-size expectation in `tests/test_uia.py`; it was updated to the canonical `{"value": 4, "unit": "MB"}` shape before the authoritative passing run. The passing run also includes the compact-view clipping notice and the additional text-only currency-symbol regression.


## Review fixes

- `static_catalog_population` split: `_population_plan` builds the same-origin page plan (function lengths back under ~40 lines). Fetching reviewed: same-origin only, page cap 250, row limits, bounded concurrency, honest partial coverage.
- Known debt: `records_view.row_record` (pre-existing, 90 → 94 lines).
- After review: full suite 1299 passed, 4 skipped, plus 1 timing-sensitive browser test in test_cli_bench that failed once and passed on rerun.
- Teacher driver: `OUT` and `TASKS_FILE` overridable so the post-round-6 rerun keeps the first teacher run as baseline.
