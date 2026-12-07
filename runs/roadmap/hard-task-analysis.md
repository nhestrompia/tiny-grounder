# Hard WebArena task analysis: wa-793 and wa-282

Date: 2026-12-07. Evidence: the in-progress six-arm compare run under `runs/webarena/compare`, the prior gate-2 catalog diagnosis, and read-only trajectory inspection. The TEST split was not read. `scores.jsonl` did not exist yet when this was written, so no final official WebArena reward scores were available. The outcome statements below therefore distinguish the harness/schema outcome from evidence observed in the trajectory; they do not treat a schema-valid answer as proof that the correct product or answer set was chosen.

## Corrected premise

The compare run does **not** show wa-282 failing in every arm. All six completed wa-282 attempts were marked successful by the harness. The earlier wa-282 failures were gate-2 failures, already analyzed in `runs/roadmap/gate2-catalog-diagnosis.md`; their main causes were answer assembly exactness and agents treating partial catalog coverage as definitive.

wa-793 really was the outlier: all six attempts were large token sinks, all five browser-competitor attempts were marked unsuccessful, and only the grounder attempt was marked successful. Four competitors reached the order-success page; the fifth added an item but stopped at the cart. Every competitor submitted the semantically natural task type (`MUTATE`) into a harness schema that incorrectly required `RETRIEVE` for a purchase task.

## Compare-run outcomes

| task | arm | harness success | calls | input tokens | tool output chars | trajectory end state |
|---|---:|---:|---:|---:|---:|---|
| wa-793 | grounder | yes | 66 | 2,872,019 | 100,274 | checkout shipping step; item in cart, order not placed |
| wa-793 | pw-mcp | no | 45 | 2,251,342 | 139,692 | order success page |
| wa-793 | agent-browser | no | 58 | 2,875,013 | 223,459 | order success page |
| wa-793 | wdio-mcp | no | 61 | 2,166,846 | 61,375 | order success page |
| wa-793 | cdt-mcp | no | 41 | 2,012,364 | 133,258 | order success page |
| wa-793 | pw-mcp-compact | no | 42 | 1,050,098 | 55,802 | cart page; item added, checkout not started |
| wa-282 | grounder | yes | 10 | 168,010 | 34,560 | search results |
| wa-282 | pw-mcp | yes | 10 | 298,598 | 87,463 | search results |
| wa-282 | pw-mcp-compact | yes | 8 | 97,622 | 9,682 | search results |
| wa-282 | agent-browser | yes | 11 | 298,349 | 56,703 | search results |
| wa-282 | wdio-mcp | yes | 21 | 478,020 | 55,459 | search results |
| wa-282 | cdt-mcp | yes | 10 | 277,076 | 50,888 | search results |

## wa-793: per-arm failure path

### grounder

Path:

1. Cleared the three pre-existing cart rows with repeated snapshot/find/click cycles.
2. First guessed a short Men-category URL and received a 404, then entered the broad clothing catalog.
3. Applied the Men category and price filter through a URL. This produced a population of 1,751 rows, but it was the broad Men department filter, not clearly the narrower Men clothing subcategory.
4. Issued one SQL `read_rows` over `scope=traverse`. Static population indexing expanded the numeric pager across 146 pages and returned complete coverage (`1751/1751`) in one tool call. This part of the tool worked well.
5. The SQL result exposed title, price and rating only. Many products tied at the maximum rating. The agent needed review count as a tie-breaker, but the card extraction did not expose review count even though the visible card text contained it.
6. The agent then spent many calls searching individual tied product names with `find`. This could only inspect cards on the currently rendered page, so it could not definitively break the tie. One `find` call with `k=30` was rejected because the implementation caps `k` at 20.
7. It selected a tied item from incomplete evidence, added it to the cart, and entered checkout.
8. Checkout clicks repeatedly failed with `modal_blocked`. The error said only that a modal owned input; it did not say whether to wait, what the blocker was, or that retrying the same action was looping. The agent tried snapshots, Escape, reload, and repeated clicks. It never reached payment.
9. It finished with `task_type: MUTATE` and `status: UNKNOWN_ERROR`. Grounder's lenient done-shape coercion corrected the single allowed task-type enum to `RETRIEVE`, so the harness accepted the answer. That made the harness outcome successful even though the trajectory itself says the purchase was not completed and the product choice was not definitively established.

Root causes:

- Extraction lost the review-count field needed to make the complete population read actionable.
- SQL rows were not directly actionable: the result had no product URL or row-level link payload, so the agent had to rediscover a product in the live UI after ranking it.
- The broad/narrow category distinction was easy to miss. The tool exposed the collection and active filters, but did not provide a decisive category-resolution path.
- The modal-blocked error had no useful recovery contract and no repeated-failure signal.
- Schema leniency masked a task-definition defect. It improved harness validity but can hide the difference between a completed purchase and an honestly blocked mutation.

### pw-mcp

Path:

1. Went to the broad Men filter (`cat=26`) rather than the narrower clothing subcategory.
2. Used page JavaScript to fetch hundreds of catalog pages and scrape names, prices, ratings and review counts. One crawl timed out or produced inconsistent filtering; a second crawl completed enough evidence for a tie-break.
3. Cleared the cart. Two remove clicks timed out even though the state changed, causing reload/find/retry loops.
4. Chose a highest-review-count tied product from the broad population, selected required options, added it, and completed checkout.
5. Submitted `MUTATE`; the harness rejected it because the schema enum contained only `RETRIEVE`. A retry with `RETRIEVE` occurred after the terminal answer had already been rejected/closed and did not make the run valid.

Root causes:

- The token sink was manual evidence assembly: large Playwright snapshots plus repeated JavaScript crawls and checkout polling.
- The agent had a powerful evaluate escape hatch but no compact typed population read, so it paid both DOM-crawl complexity and large output cost.
- The final failure was almost purely the benchmark schema mismatch.

### agent-browser

Path:

1. Cleared the cart with snapshot/click loops.
2. Initially used the broad Men filter, then inspected links and found the narrower Men-clothing URL.
3. Ran several JavaScript crawl passes over the narrower population. It encountered one daemon/read failure and repeated work. It extracted rating and review count, found tied items, checked product pages, and chose a tie-breaker.
4. Completed checkout successfully after explicit waits and screenshots.
5. Submitted `MUTATE`; rejected by the `RETRIEVE`-only schema. Its retry with `RETRIEVE` happened after terminal handling and did not count.

Root causes:

- It eventually reached a plausible purchase, but evidence assembly required hand-written crawl code and many large eval/snapshot outputs.
- Checkout required manual polling.
- The recorded failure was caused by schema rejection after successful mutation.

### wdio-mcp

Path:

1. Cleared the cart with click/snapshot loops.
2. Entered the broad Men department filter rather than the narrower clothing subcategory.
3. Found there was no rating sort option. It crawled pages with JavaScript in batches because one full crawl hit the 30-second script timeout.
4. Its scrape counted many maximum-rating ties and used review count to choose one. Because the population and scrape semantics differed from the narrower catalog interpretation, the candidate set was not comparable to the agent-browser/cdt path.
5. Completed checkout. It hit the same kind of loading-overlay interception at Place Order, waited, retried, and eventually reached the success page.
6. Submitted `MUTATE`; rejected by the `RETRIEVE`-only schema.

Root causes:

- Broad population selection plus manual batch crawling.
- Snapshot verbosity and screenshot/check loops.
- Overlay recovery was possible only because the agent wrote JavaScript polling; the browser tool itself gave no wait-for-overlay-clear operation.
- Terminal failure was schema mismatch.

### pw-mcp-compact

Path:

1. Made the same short Men URL guess as grounder and hit a 404, then used the broad Men department filter.
2. Tried a large page-size parameter; Magento ignored it. It crawled 146 pages with JavaScript, hit one parsing pass that found no perfect-rated rows, corrected the parser, and used rating plus review count to choose a tied product from the broad population.
3. Cart removal clicks repeatedly timed out even though the cart state changed behind the timeout. The agent reloaded and re-searched remove controls several times.
4. It selected required product options and added the item, verified the cart, then stopped there and reported `SUCCESS` even though “buy” required checkout.
5. It submitted `MUTATE`; the harness rejected it because the schema enum contained only `RETRIEVE`.

Root causes:

- Compact output reduced input tokens substantially compared with the other browser arms, but the task still cost about 1.05M input tokens because evidence assembly and cart-state recovery were long-running.
- This arm shows that cheaper snapshots alone do not solve population evidence or mutation-completion semantics.
- The failure was both semantic (no checkout) and structural (`MUTATE` rejected).

### cdt-mcp

Path:

1. Cleared the cart.
2. Found the narrower Men-clothing category URL, applied the price filter, and used one larger asynchronous JavaScript scan to collect rated products and review counts.
3. Chose a high-review-count maximum-rating item, added it, and completed checkout.
4. Submitted `MUTATE`; rejected by the `RETRIEVE`-only schema.

Root causes:

- This was the most direct competitor trajectory, but it still depended on hand-written DOM scraping and manual asynchronous checkout polling.
- The recorded failure was schema mismatch, not failure to mutate the site.

### Cross-arm diagnosis

wa-793 combined four independent hard properties:

1. **Population definition is ambiguous in the UI.** “Men clothing” can mean the broad Men department facet (`cat=26`, thousands of rows) or the narrower Men → Clothing subcategory (hundreds of rows). Arms split on this choice.
2. **The objective needs complete population evidence plus tie metadata.** Maximum rating alone is insufficient. Review count is the natural tie-breaker, but it is easy to omit during extraction.
3. **The final mutation is asynchronous and overlay-heavy.** Magento checkout loading masks intercept clicks; success requires waiting for overlay/state transitions, not blind retry.
4. **The harness schema contradicts the task.** The objective is a mutation, while the schema allows only `RETRIEVE` and `retrieved_data: null`. Every competitor that behaved semantically and reported `MUTATE` was marked invalid. Grounder's coercion is why the grounder arm did not fail in the same way.

## wa-282: why it was expensive despite succeeding

The compare-run wa-282 attempts all succeeded. The task is a catalog retrieval task: return exact product names and min/max prices. The main cost driver was Magento search noise. Queries such as “nike slide”, “nike slides”, and “nike slide slippers” returned tens of thousands of loosely matched rows, while the useful Nike-slide subset was small and concentrated in early pages.

Per arm:

- **grounder (10 calls, 168k input):** refined the search three times and used `read_rows` traverses. The reads were explicitly partial (`24/27666`, `36/28669`, `48/27666` style coverage), yet the agent answered `SUCCESS` without stating non-definitive coverage. It happened to produce the accepted answer, but the behavior is unsafe: complete population traversal would be huge, while stopping early is only valid if the agent can justify the subset semantically.
- **pw-mcp-compact (8 calls, 98k input, 9.7k tool chars):** the cheapest arm. Compact/no-snapshot output reduced context cost. This is evidence that response shape dominates cost for simple retrieval.
- **pw-mcp (10 calls, 299k input):** same basic search path but ordinary snapshots cost much more.
- **agent-browser (11 calls, 298k input):** manually opened query variants and result pages, then read body text. It succeeded but paid for noisy pages and one wrong done-tool name.
- **cdt-mcp (10 calls, 277k input):** snapshot-heavy search refinement plus one eval; one done call included an extra `pageId` argument and was rejected before a corrected call.
- **wdio-mcp (21 calls, 478k input):** most expensive because of repeated snapshots, find calls and page reads, but still succeeded.

The key wa-282 lesson is not that the task is impossible. It is that **partial evidence needs an explicit decision contract**: either narrow the population semantically, continue the cursor because exact completeness matters, or stop with an honest non-definitive/blocked status. Agents currently tend to treat any rows as enough when they look plausible.

## Ranked tool fixes

Implemented in this branch:

1. **Expose product review counts as typed card fields.** Live extraction and static catalog extraction now emit a `review_count` column with numeric value and `reviews` unit from Magento `.reviews-actions` markup. This makes the wa-793 tie-break expressible directly in SQL, e.g. order by rating descending and review count descending, instead of requiring noisy per-product `find` calls. Regression coverage uses a synthetic product-card fixture and checks both live extraction, static extraction, and SQL tie-breaking.
2. **Make structured query rows actionable.** Structured `read_rows` results now include a compact capped `links` map keyed by returned row key, resolved against the page URL. An agent can rank/filter rows and then open the winning product directly instead of rediscovering it through `find`. This does not yet provide provenance for arbitrary SQL projections.
3. **Make continuation/coverage decisions copyable and explicit.** Incomplete traverse results now include `coverage_guidance` with the exact next `read_rows` call (including cursor and SQL) plus a decision hint: narrow broad populations before continuing unless exhaustive coverage is required, or continue only when complete coverage is required. This attacks both wa-793 cost and wa-282 false-confidence behavior without changing existing result rows.
4. **Give modal-blocked errors an actionable recovery contract.** `modal_blocked` now explicitly says the click was not dispatched and tells the agent to inspect the dialog, act inside it, wait for it to close, or report blocked instead of retrying the same ref.
5. **Detect repeated pre-dispatch validation failures.** Repeating the same validated action in the same revision now adds `repeated_failure` and `failure_count` to the recovery payload and tells the agent to change strategy or stop. This is a narrow loop detector; it does not yet detect semantic retries with fresh refs.

High priority, not yet implemented:

5. **Carry row provenance through SQL.** Arbitrary SQL projections currently lose source row identity, so the new `links` map is available only for structured reads. A conservative provenance mechanism is needed for simple non-aggregate SELECTs without corrupting aggregates, duplicates or `SELECT *` output. Until then, agents that need to act on a winner should use structured `read_rows` rather than SQL.
6. **Overlay-aware action recovery.** The web adapter should detect Magento-style loading masks separately from true modal ownership, wait briefly and re-probe once, then return the blocker text/state if still covered. `wait_for` should also expose a first-class “overlay/dialog gone” predicate or the snapshot should surface blocker metadata. This is more invasive than the message-only fix implemented here.
7. **Category/population resolution help.** Collection/open output should make active filter semantics and category breadcrumbs harder to miss, and facet/category links should be consumable without guessing URLs. This would reduce the broad-Men versus Men-clothing split.
8. **Stronger loop/budget detection.** Track repeated semantic failures across fresh refs and repeated no-progress tool sequences, then emit an explicit budget/loop warning with a copyable `done` blocked shape. This should be advisory and honest, not an automatic task termination.
9. **Answer-shape separation for mutations.** Grounder already records schema coercion in `interpreted_as`, but the corrected terminal value still becomes the harness-required `RETRIEVE`. When a mutation objective is coerced this way, the done receipt should make the original type and coercion impossible to miss in compact output. The benchmark task schema itself should also be fixed outside the tool.
10. **`find` limit ergonomics.** `k=30` currently fails validation. Either support a larger bounded `k` or return a corrected call at `k=20`; the current hard error costs one turn but is minor compared with the evidence problems above.

## Validation performed here

Focused offline tests pass for the implemented changes:

- product review-count extraction and SQL tie-break;
- static product extraction preserving `review_count`;
- modal-blocked recovery guidance;
- repeated modal-blocked loop marking;
- copyable SQL continuation guidance;
- structured row links resolved against the source page.

Final offline validation on the impacted modules passes: 80 extraction/static-population tests, 31 action/traversal tests, and 19 MCP integration tests. A broader relevant-module run during implementation also passed 243 tests with 2 deselected. A full `uv run pytest -q -k "not live"` was attempted in this clean worktree. Collection first failed in dataset-dependent tests because large untracked local benchmark datasets are not present in the worktree; after installing all extras, a five-minute foreground run still timed out and showed additional dataset/environment failures before reaching completion. The failure pattern begins in tests that require absent local benchmark data, not in the modules changed here.
