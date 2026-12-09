# Live agent-turn analysis: branch Haiku WebArena run

Source traces: branch canary `run-u5ernbxj`, compared where useful with prior main canary `run-d9ivvv12`. Counts are MCP tool calls in the server traces. Notes are aggregate statistics and short paraphrases; no page content is copied here.

Classification key: **N** necessary, **D** redundant/avoidable, **R** recovery after an error or ambiguous receipt, **V** verification-only. A call can be useful in isolation and still be avoidable; the label describes whether the task needed that extra round trip.

## Aggregate

| task | tiny-grounder result | calls | N | D | R | V | pw-mcp calls/result | main avoidable cost |
|---|---|---:|---:|---:|---:|---:|---|---|
| wa-25 | passed | 12 | 7 | 3 | 2 | 0 | 14 / passed | post-open/post-click snapshots and visible-read recovery |
| wa-43 | passed | 16 | 7 | 2 | 4 | 3 | 2 / failed | two guessed URLs, two screenshots, menu-submenu discovery, wrong-column retry |
| wa-204 | failed | 7 | 6 | 0 | 1 | 0 | 16 / failed | already close to minimal; failure was answer reasoning, not tool-call waste |
| wa-238 | failed | 14 | 8 | 1 | 5 | 0 | 16 / failed | facet/category discovery was not executable from receipts; one redundant re-open for sorting |
| wa-269 | failed | 11 | 8 | 1 | 2 | 0 | 14 / failed | one re-snapshot plus recovery around filter semantics and an invalid fallback suggestion |
| **mean** | 2/5 passed | **12.0** | **7.2** | **1.4** | **2.8** | **0.6** | 12.4 mean, 1/5 passed | about **4.8 avoidable calls/task** by this strict classification |

The prior main tiny-grounder counts for the same tasks were 8, 4, 19, 15 and 12 (mean 11.6). The branch therefore did not regress the mean, but the distribution changed: the previously worst order-admin task became efficient, while direct navigation/facet tasks remained verbose. Live Haiku did not yet exploit the new receipts.

## Per-call classification

### wa-25 — passed, 12 calls

| # | call | class | why |
|---:|---|---|---|
| 1 | open product URL | N | direct start; receipt arrived with product collections |
| 2 | snapshot | D | open was current; the snapshot repeated state rather than answering the missing review-tab question |
| 3 | find reviews | N | review content was behind a tab and not in the first open collection |
| 4 | act click reviews | N | exposed the reviews collection |
| 5 | read visible review metadata | N/R boundary, counted N | first real retrieval, but visible-only and missing the content column needed later |
| 6 | find “show more” | R | incomplete coverage gave only a generic continuation warning, not an executable next read |
| 7 | scoped snapshot | D | inspection of state already represented by collection/pager metadata |
| 8 | large text snapshot | D | broader duplicate of the same review state; very large response |
| 9 | read rows with content | R | recovery for the first read's wrong columns/scope; should have been the first read |
| 10 | act pagination/show-more | N | advanced the population |
| 11 | read rows | N | final retrieval |
| 12 | done | N | terminal |

Ignored or unused receipt evidence: open/act collection handles, first-row previews, coverage totals and view state. Missing evidence: reviews were not visible before the tab click; after the click the receipt named the collection but did not provide an executable “read the rest” call. The generic continuation language did not tell Haiku to rerun with `scope='traverse'`.

Minimal plausible path: open, find/click reviews, one traversal-scoped review read, done = **4-5 calls**. Expected saving: **7-8 calls** in the best case; conservatively **4-5** because some tab discovery may remain.

### wa-43 — passed, 16 calls

| # | call | class | why |
|---:|---|---|---|
| 1 | snapshot | N | initial admin orientation |
| 2 | open guessed report URL | D | URL invention; not a visible destination or known URL |
| 3 | snapshot | R | recover/understand the missing page |
| 4 | screenshot | V | visual confirmation after textual state did not make the HTTP failure obvious |
| 5 | find report name | R | search attempted while still on the error page |
| 6 | open second guessed URL | D | second invented URL |
| 7 | screenshot | V | repeated visual confirmation |
| 8 | open dashboard | R | reset to a known-good page |
| 9 | find REPORTS | N | discovered the real menu |
| 10 | open REPORTS path | N | correct navigation, but the receipt did not expose expanded submenu destinations |
| 11 | find report name | N | necessary because the submenu was absent from the open receipt |
| 12 | scoped snapshot | V | extra verification before using an already returned ref |
| 13 | act report link | N | reached report |
| 14 | read rows with guessed columns | N | retrieval attempt; errored because one guessed column did not exist |
| 15 | read rows with returned columns | R | successful recovery using exact columns from the error |
| 16 | done | N | terminal |

Ignored or unused receipt evidence: open/act receipts already carried current state, collection handles and some exact collection metadata. Missing evidence: HTTP error status for guessed URLs, expanded menu items after opening a menu, and exact report column labels in the act receipt. The unknown-column error was good recovery output, but it cost a full call.

Minimal plausible path: snapshot/open dashboard, open menu path, act report link, read rows with exact fields, done = **5-6 calls**. Expected saving: **8-10 calls** if URL guessing and verification disappear; conservatively **5-7** because submenu interaction may still need one find.

### wa-204 — failed, 7 calls

| # | call | class | why |
|---:|---|---|---|
| 1 | snapshot | N | initial admin orientation |
| 2 | open orders with date sort | N | correct target, though the visible-control sort did not apply |
| 3 | snapshot | R | justified: the open receipt was partial and its grid collection was empty |
| 4 | read rows | N | obtained the order population |
| 5 | open selected order | N | reached detail page |
| 6 | read items collection | N | retrieved line items |
| 7 | done | N | terminal |

This was the efficient branch case. The failure was not a tool-call-volume problem: the final answer ordered or selected items incorrectly. That is agent reasoning over data it had already retrieved. No receipt evidence suggests an extra tool call would have fixed it. Expected saving: **0-1 call** only.

### wa-238 — failed, 14 calls

| # | call | class | why |
|---:|---|---|---|
| 1 | snapshot | N | initial storefront orientation |
| 2 | find target category phrase | N | reasonable first discovery, although the fuzzy match was misleading |
| 3 | open top-level category | N | correct recovery toward the category tree |
| 4 | find console term | R | open receipt named Shop By but did not preview its few facet rows |
| 5 | find accessory term | R | repeated facet discovery |
| 6 | scoped snapshot | R | manual inspection of the category/facet tree |
| 7 | read Shop By rows | R | the answer was only two rows; it should already have been in the open receipt |
| 8 | find fuller console label | R | more recovery for the same facet tree |
| 9 | act console facet | N | correct category refinement |
| 10 | re-open same category with sort view | D | repeated the current location only to apply ordering; receipt/view controls or typed rows should have been used |
| 11 | act accessory facet | N | correct refinement |
| 12 | read sorted product rows | N | correct population-ranked retrieval |
| 13 | open selected product | N | navigation target |
| 14 | done | N | terminal |

Ignored or unused receipt evidence: `first_rows`, collection totals and parts of `next`/view state were present in some receipts, but Haiku still preferred text search and snapshots. Missing evidence: small facet collections such as Shop By were handles without row previews, so the category tree required several probes. Fuzzy `find` also produced a misleading cross-category next call; the agent was right to distrust it, but paid calls to do so.

The final task failure is mixed but mostly agent reasoning/ambiguous task interpretation. The tool did reach a sorted, filtered product population and returned row evidence. There is no clear tool malfunction in the final retrieval. Expected saving: **4-6 calls** by previewing small facet rows and trusting open/act receipts.

### wa-269 — failed, 11 calls

| # | call | class | why |
|---:|---|---|---|
| 1 | snapshot | N | initial storefront orientation |
| 2 | find women shoes | N | initial discovery |
| 3 | open top-level clothing category | N | correct high-level navigation |
| 4 | snapshot | D | repeated current state already returned by open |
| 5 | find Women | N | facet discovery |
| 6 | find Shoes | N | facet discovery |
| 7 | act Women facet | N | correct refinement |
| 8 | act Shoes facet | N | correct refinement attempt, though the site replaced rather than intersected the category filter |
| 9 | open with duplicate category filters | R | recovery attempt; invalid as typed |
| 10 | open with Shoes plus price text equality | R | recovery attempt; equality semantics and missing facets could not satisfy the intent |
| 11 | done failure | N | terminal |

Failure cause: mixed. The site's layered navigation is genuinely awkward: selecting a subcategory replaced the broader gender/category constraint instead of intersecting it. The agent also used equality text for an under-price intent instead of an upper-bound operator. The tool then made things worse by suggesting a copyable `read_rows` fallback on a `Category` column that the products collection did not have. Haiku correctly distrusted or could not use that impossible fallback and gave up. pw-mcp also failed this task, so this is not solely a tiny-grounder defect.

Expected saving: only **1-3 calls** unless the agent uses the correct bounded price filter; the bigger benefit is removing misleading recovery guidance.

## Cross-cutting causes and fixes implemented

1. **Agents did not trust receipts as current state.** They re-snapshotted after successful open/act calls even when receipts already had rows, refs and view state. Fixed in instructions and tool descriptions: receipts are current; snapshot is for initial, stale or missing state.
2. **Small facet collections were handles without answers.** A two-row Shop By facet still required `find`, scoped snapshots and `read_rows`. Fixed: open post-state now includes up to two preview rows for collections with at most three rows, so small facet groups answer the next likely question directly.
3. **Changed-collection receipts omitted exact column labels.** Agents guessed plural/visible column names and retried after errors. Fixed: act collection summaries now carry exact `fields` labels when row previews do not already expose the same keys.
4. **Incomplete visible reads did not say what to do.** Fixed: compact read receipts now say to rerun the same read with `scope='traverse'` when complete coverage is required and no cursor exists.
5. **Fallback suggestions could be impossible.** Fixed: filter fallbacks choose a data-shaped collection only when the requested field really exists in its columns/rows, use the exact extracted label, and are omitted otherwise.
6. **HTTP errors looked like ordinary partial arrivals.** Guessed missing URLs cost snapshots and screenshots because the receipt did not say “HTTP 404”. Fixed: opens now return `status="http_error"`, `http_status` and a failed destination predicate rather than a snapshot hint. Main-frame document status is tracked for both goto and click-driven navigation and only when its URL matches the current document, ignoring fragments.
7. **Act receipts duplicated collections.** Changed collections appeared both in the main collection list and again under handles. Fixed: handles omit collections already reported, reducing receipt size.
8. **Instructions invited inefficient paths.** Fixed: instructions now prefer visible links or destination paths over guessed URLs, say when to use traversal, and describe the receipt-first policy while staying below the prior token budget.

## Receipt token impact

Exact `cl100k_base` counts of compact JSON receipts for the same synthetic product/facet page before and after the change. This fixture has a two-row facet collection and a four-row product collection. It isolates receipt shape, not live page size.

| receipt | before chars/tokens | after chars/tokens | delta | reason |
|---|---:|---:|---:|---|
| open handles with small facet collection | 363 / 95 | 425 / 112 | **+62 chars / +17 tokens** | two small facet row previews, partially offset by slimmer handles |
| act changed collections + handles | 874 / 240 | 586 / 165 | **-288 chars / -75 tokens** | duplicate changed collections removed from handles; redundant fields omitted when first-row cells already carry the same keys |
| one open + one act combined | 1,237 / 335 | 1,011 / 277 | **-226 chars / -58 tokens** | net reduction while carrying more actionable state |

Model-facing guidance also stayed below baseline. Exact `cl100k_base` measurements: instructions 245 tokens (was 246); tool descriptions 222 (was 229); instructions + descriptions 467 (was 475); compact instruction+schema measurement 925 (was 926); advertised byte surface 3,858 (was 3,892).

## Expected live call savings

These are projections from replaying the traced decision points, not a new live benchmark.

| task | traced calls | expected after fixes | saving | confidence |
|---|---:|---:|---:|---|
| wa-25 | 12 | 7-8 | 4-5 | medium-high: receipt-first guidance plus explicit traverse retry remove snapshots/visible-read recovery |
| wa-43 | 16 | 9-11 | 5-7 | medium-high: HTTP-error receipts, URL-guess guidance and exact fields help; submenu exposure remains a separate limitation |
| wa-204 | 7 | 6-7 | 0-1 | high: already efficient |
| wa-238 | 14 | 8-10 | 4-6 | medium-high: small facet previews remove several probes; agent must still choose correct category semantics |
| wa-269 | 11 | 8-10 | 1-3 | low-medium: invalid fallback is removed, but site faceting and operator choice remain hard |
| **mean** | **12.0** | **7.6-9.2** | **2.8-4.4/task** | projection only |

## Remaining risks

- Small-row previews add tokens to open receipts even when the facet is irrelevant. The cap is intentionally narrow (collections of at most three rows, at most two preview rows).
- `scope='traverse'` can be expensive on large populations. The guidance is conditional on the task needing all rows; ranked/limited population retrieval remains the preferred path for extrema.
- Omitting an impossible fallback is safer than suggesting invalid columns, but it can leave the agent with no recovery path on genuinely impossible filter combinations.
- Menu expansion is still not fully represented in open receipts; wa-43 may continue to need one `find` or scoped snapshot.
- No live rerun was performed here, per the offline-only constraint.
