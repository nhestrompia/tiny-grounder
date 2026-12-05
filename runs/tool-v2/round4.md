# Round 4 — action contracts, population identity, navigation evidence and form/options repair

## Result

The scoped defect classes are repaired tool-side, without running an agent CLI and without using model quota:

- **Action schema friction:** all **30/30** logged explore128 `invalid_argument` act payloads are now accepted by the compatibility normaliser or fail only when truly malformed; in the controlled replay each accepted payload caused **exactly one** adapter dispatch.
- **Stale refs:** all **33/33** logged explore128 `stale_revision` act payloads now follow the exact-identity path. Ref-bearing rows re-resolved to the synthetic replacement node with `re_resolved=true`, exactly one dispatch and zero wrong-target dispatches. Ref-less key rows dispatched once and carry no target identity. The historical browser DOMs were not archived, so the replay cannot decide whether each original target was genuinely still present, gone or ambiguous; those negative branches are fixture-tested separately.
- **Collection identity across paging:** the product collection now survives full-page transitions, including extractor id changes and transient partially painted documents. Live WebArena traversal returned the same complete 228/228 population and the same top rows when started from the first, middle and last pages.
- **Incomplete global reads:** a global sort/extremum over partial coverage is refused with `incomplete_coverage`; the live page-bound case reports the seen/total counts, stop reason and remediation instead of silently sorting 12/228 rows.
- **Forms/options:** one `fill` call sets several named fields and returns per-field receipts. Size radio/custom options are exposed individually with checked state, supported operations and examples; `set_checked` on Medium read back `checked=true, value=145208`.
- **Navigation evidence:** open receipts carry hrefs, parent/openable destination strings, destination predicates and independent row evidence for numeric range filters. wa-273 and wa-793 verified the exact leaf category and price bounds against visible rows, not merely the URL string.
- **Harness:** every attempt receives an immutable launch id; server/agent logs use that id and are never overwritten by a retry. MCP readiness is recorded in the server log, agent wall time starts at readiness, and cold-start failures are separate fields and report totals.

No commits were made. No agent CLI was run. Chrome and user applications were not touched. The WebArena containers were checked with `ensure-state` after live probing (`state clean before validation`) and stopped.

## Controlled explore128 act replay

Command:

```bash
uv run python tools/replay_explore128_actions.py
```

Output:

```json
{"rows": 63, "stale_revision": 33, "invalid_argument": 30, "accepted": 63, "wrong_target": 0}
```

Full per-call table after the final identity hardening: `runs/tool-v2/explore128-action-replay.final.md`.

### What the replay proves

`tools/replay_explore128_actions.py` parses every logged `act` error with code `stale_revision` or `invalid_argument` from `runs/webarena/explore128/logs/*__grounder__*.server.jsonl` — exactly 33 and 30 rows respectively. For each row it validates the exact logged payload with the current normaliser and executes it against a controlled one-surface adapter that counts dispatches. For ref-bearing stale rows, the logged ref is seeded as a previously observed identity, its backing node is replaced, and success requires all of the following:

1. exactly one dispatch;
2. dispatch to the replacement node, not the original node;
3. `re_resolved=true`;
4. no ambiguous or wrong entity.

All 63/63 rows satisfy the applicable form of that check. The only payload shape that initially remained rejected was Luna wa-793 call 79, `{'op':'expand','ref':...}` without a boolean; adding the bare-expand canonicalisation (`expanded=true`) made it accepted with exactly one dispatch.

### What it cannot prove

The explore128 server logs truncate large snapshot results and do not contain the complete historical DOM. Therefore the replay cannot reconstruct the original role/label/context of every ref nor classify each original target as still present, replaced, gone or ambiguous. It deliberately does **not** fuzzy-bind. The exact negative branches are instead proven in fixtures: zero same-identity matches fail closed, two matches fail closed with candidates, replaced backing nodes are not reused, and post-dispatch extraction failure is reported as `sent_result_pending` after one dispatch.

## explore128 error-class disposition

The 141 Grounder tool errors in the explore128 traces decompose as follows. “After” is evidence from this round, not a prospective agent benchmark:

| before class | count | after evidence / disposition |
|---|---:|---|
| `act stale_revision` | 33 | 33/33 exact payloads replayed; exact-identity rebind or fail-closed contract, one dispatch, zero wrong targets. |
| `act invalid_argument` | 30 | 30/30 exact payloads replayed as accepted canonical shapes, one dispatch each. |
| `read_rows unknown_collection` | 18 | Root cause fixed for pager transitions. wa-238 first/middle/last all complete 228/228; wa-793 complete 498/498 over 42 pages with no rediscovery error. The 18 historical page states were not all reconstructable. |
| `read_rows unknown_column` | 15 | wa-6 header extraction now yields `Interval/Product/Price/Order Quantity`; unknown-column errors remain correct when an agent invents a column. |
| `done invalid_result` | 10 | Agent answer-shape/schema issue, not one of the tool-side defect classes changed here. |
| `act browser_error` | 6 | Uppercase/common chords such as ENTER/SPACE are canonicalised; post-dispatch extraction failures now return `sent_result_pending` rather than a retryable pre-dispatch-looking error. |
| `act unsupported` | 6 | Web `select`, `select_option` and `set_checked` are implemented where applicable; repeated unchanged failures become explicit unsupported receipts with alternatives. |
| `read_rows invalid_query` | 5 | Mostly unsupported query operator spellings (for example `gte`); left as precise validation rather than silently changing query semantics. |
| `snapshot unknown_root` | 3 | Root naming remains explicit; errors name the accepted root kinds. |
| `open invalid_argument` | 3 | wa-273 proves `lt` range filters are now accepted and verified. |
| `act wrong_role` | 3 | The wa-793 size loop is fixed by exposing radios/options; typing into a non-editable control still correctly fails. |
| `read_rows not_actionable` | 3 | Covered-target clicking remains a genuine browser hit-target failure unless the visible-label proxy applies. |
| `read_rows invalid_argument` | 3 | wa-6 semantic collection precedence removes the Bestsellers grid/cards ambiguity. |
| `act call_budget_exceeded` | 1 | Harness/runaway symptom, not a repairable action shape. |
| `act modal_blocked` | 1 | Correct safety outcome. |
| `act stale_ref` | 1 | Correct fail-closed outcome when neither live nor historical identity is known. |

## Changes by defect class

### 1. Action aliases, validation and alternatives

Files/functions:

- `grounder_tool/server/actions.py` — `normalise_action`, `action_alternatives`
- `grounder_tool/server/web.py` — `_normalise_chord`, web `select`, `select_option`, `set_checked`, batch `_fill_fields`
- `grounder_tool/server/core.py` — `_prepare_action`, repeated-failure accounting in `_act_target`

Implemented shapes include:

- `fill`/`input` with one ref → `type`;
- canonical batch `fill(fields)`;
- `select` with `value`/`option` → `select_option(values)`;
- `press` and key aliases → `key(chord)`;
- `key+ref` means focus that ref then press the key in the same web dispatch;
- bare `expand(ref)` → `expanded=true`;
- ref-only `click_at` → `click`;
- uppercase/common chords such as `ENTER`, `SPACE`, `END`, `ARROWDOWN` and bare space are canonicalised by the web adapter;
- `type(submit=true)` is explicit and supported;
- per-control `operations` plus one valid payload `example` in snapshots and errors.

Validation remains typed and pre-dispatch. Unknown operations, missing fields and unexpected keys produce operation-specific examples. Validation failures return `dispatched=false`; post-dispatch extraction failure returns `dispatched=true, status=sent_result_pending` because the side effect may already have happened.

Regression tests:

- `tests/test_replay_explore128_actions.py`
- `tests/test_server_actions.py`
- `tests/test_replay_smoke16_step1.py`

### 2. Exact stale-ref recovery

Files/functions:

- `grounder_tool/server/refs.py` — `same_element_identity`, `identity_candidates`, `validate_ref`
- `grounder_tool/server/core.py` — `_refresh_action_page`, `_prepare_action`

The server now keeps bounded historical ref identity. An old ref may act only when the current page has exactly one element with the same role, label, context, tag, href and exposed group. Dynamic state (`checked`, `selected`, `value`, `expanded`) is excluded because it is interaction result, not identity.

Outcomes:

- exactly one exact match → re-resolve, dispatch once, mark `re_resolved`, `identity_match`, `original_ref`;
- zero matches → fail closed as target gone;
- multiple matches → fail closed as ambiguous with fresh candidates;
- a future uncommitted revision → fail before dispatch.

There is intentionally no fuzzy rebinding.

Regression tests:

- `test_stale_revision_rebinds_exact_same_entity_and_dispatches_once_more`
- `test_stale_revision_fails_closed_when_original_entity_is_gone_or_ambiguous`
- `test_post_dispatch_extraction_failure_is_sent_result_pending_with_one_dispatch`
- `test_radio_group_asymmetry_is_not_exact_identity`

### 3. Batch form fill

Files/functions:

- `grounder_tool/server/form_fill.py` — `resolve_fill_fields`
- `grounder_tool/server/web.py` — `_fill_fields`

All named/refed fields resolve before any browser mutation. Named fields match exact labels or complete context segments only; resolution errors return candidates and dispatch nothing. The web adapter then fills all fields in one browser operation and returns per-field operation/value/checked/selected receipts.

Live wa-6 receipt:

```json
[
  {"name":"Period","op":"select_option","value":"year"},
  {"name":"From","op":"type","value":"1/1/2023"},
  {"name":"To","op":"type","value":"12/31/2023"}
]
```

Regression test: `test_batch_fill_custom_option_and_operation_examples_have_verified_receipts`.

### 4. Custom/native option widgets

Files/functions:

- `grounder/extract/dom.js` — nested focus-container handling, `visibleChoiceLabel`, state extraction
- `grounder_tool/server/web_js.py` — click probe retargeting for visually hidden native choices
- `tests/fixtures/form.html`, `tests/test_extract.py`

Two extraction defects were fixed:

1. a `tabindex=0` form grouping container was treated as the outermost interactive element and swallowed the real controls inside it;
2. visually hidden native radio/checkbox inputs were either invisible to extraction or had zero-size click geometry even though their labels were the visible hit targets.

The extractor now exposes the nested controls and measures the visible label proxy while preserving the input's semantic identity. Snapshot entries expose each size separately, for example Medium:

```json
{"role":"radio","label":"Medium","group":"options[22657]","checked":false,"operations":["set_checked","click","hover","focus"],"example":{"op":"set_checked","checked":true}}
```

The live dispatch changed `checked` false→true and read back `{"checked":true,"value":"145208","enabled":true}`.

### 5. Collection identity, traversal and incomplete coverage

Files/functions:

- `grounder_tool/server/traverse.py` — `rediscover_collection`, `_wait_for_page_change`, `traverse_collection`
- `grounder_tool/server/query_api.py` — immutable capture reuse and `incomplete_coverage` refusal
- `grounder_tool/server/inputs.py` — `resolve_collection_name`

The pager-transition failure was a race and an identity problem:

- a committed URL change was treated as collection readiness, so traversal sometimes rediscovered collections while the next document had not repainted them;
- re-rendered collections could receive fresh positional extractor ids.

`_wait_for_page_change` now requires the logically rediscovered collection to be populated. Rediscovery uses conservative structural identity: semantic name, label, kind, column overlap and advertised total; exact id is only one positive signal. Ambiguity fails with the available named collections.

Public semantic names now win before raw extractor labels. This keeps `Bestsellers Report` bound to the grid while the card projection remains available as `Bestsellers Report / Products`, instead of making the plain name unusable because both projections share a heading.

Regression tests:

- `test_full_population_traversal_repeats_from_first_middle_and_last_after_ids_change`
- `test_page_change_wait_tolerates_transient_document_before_collection_repaint`
- `test_positional_collection_id_alone_does_not_rebind_to_a_different_entity`
- `test_global_sort_on_incomplete_coverage_is_refused`
- `test_semantic_collection_name_wins_over_shared_raw_labels`

A second pager defect appeared during the long Men Clothing scan: one product title contained “Previous Season Style”. Broad substring matching treated that product link as a pager Previous control inside the narrow product-list scope, stopped the ancestor search before the real toolbar, and page 18 falsely appeared to have no Next control. Pager controls now require an exact navigation label, explicit `rel`, or pager/action class; regression fixture `tests/fixtures/collection_pager_false_positive.html` covers product titles containing both “Previous” and “Next”. After the fix, live page 18 exposes `next_ref=Page Next`, `total=503` and the correct current-page label.

Live evidence files are in `runs/tool-v2/round4-evidence/`.

### 6. Open navigation, leaf verification and range filters

Files/functions:

- `grounder_tool/server/navigation.py` — nested path following, `_apply_sort`, `_apply_filter`, `_range_row_evidence`
- `grounder_tool/server/semantic.py` — `edge_public`

Nested category paths follow links anywhere visible on an intermediate page, including flyouts and sidebar/filter navigation. Public navigation edges carry `href`, `parent`, `openable`, supported operations and one valid action example. Open receipts include the path actually taken, destination predicate, active sort/filter state, collection readiness, first row and the next recommended call.

Sort verification no longer uses a pre-dispatch select node after a document reload. It reacquires the current sort control and verifies field plus the inverse direction label or collection sort marker.

Range filtering is generic: exact visible range facets or an observed range-valued URL parameter pattern. It is not keyed to Magento text or WebArena task ids. The implementation infers endpoint precision and upper-endpoint semantics from visible labels plus their hrefs. For example, a label `$0.00-$99.99` pointing at `price=0-100` proves cent precision and an exclusive encoded upper endpoint. Strict operators therefore keep exact semantics: `gt 50` becomes a lower endpoint of `50.01`, while `lt 129.99` keeps an encoded upper endpoint of `129.99` (meaning a maximum displayed price of 129.98). Inclusive `between [50, 129.99]` instead encodes `50-130`. Composed lower/upper filters preserve the existing lower endpoint rather than overwriting it.

Visible facets are selected only when they denote the same bounded set; a `$100-$199` facet is no longer accepted as proof of `gt 50` merely because it overlaps the predicate. Generated range URLs are not treated as proof by themselves either: `_range_row_evidence` independently checks numeric visible rows in the best matching collection column using the original strict/inclusive operator. wa-273 evidence: 12 rows checked, 0 outside range, min 36.19, max 174.22 for `lt 199`.

Regression test: `test_open_numeric_range_uses_visible_facet_or_discovered_url_parameter`, including inclusive, strict upper, fractional, composed strict lower+upper and exclusive-endpoint visible-facet cases.

### 7. Repeated same-state action failures

`grounder_tool/server/core.py` keys adapter dispatch failures by surface, revision, operation, target and normalized payload. A repeated identical failure in unchanged state becomes an explicit `unsupported` error with `repeated_failure`, count, a do-not-retry instruction and operation-specific alternatives. Regression test: `test_repeated_same_state_failure_becomes_unsupported_with_alternative`.

### 8. Harness readiness and immutable launches

Files/functions:

- `demo/cli_bench.py` — `new_launch_id`, `server_ready_at`, `execute`
- `demo/cli_report.py` — cold-start summary
- `grounder_tool/server/bench.py` / `demo/mcp_server.py` — ready event emission

Each launch receives `<logical-run-id>__<utc timestamp>Z<random token>`. Server and agent logs use the immutable launch id, while the logical run id remains the resume key. The server writes a `ready` event only after startup/tool registration. `wall_seconds` is measured from that event, not package invocation. Records include `mcp_ready` and `cold_start_failure`; reports print readiness and cold-start totals separately.

Regression tests:

- `test_launch_ids_are_immutable_per_attempt_and_keep_logical_run_id`
- `test_server_ready_at_distinguishes_ready_from_cold_start`
- `test_results_report_accounts_cold_start_failures_separately`

## Scripted live scenario checks (zero model quota)

### wa-238 — most expensive PS4 accessories

Evidence: `wa238-first.jsonl`, `wa238-middle.jsonl`, `wa238-last.jsonl`.

- `open('Accessories', view={sort Price desc})` arrived at `.../video-games/playstation-4/accessories.html?product_list_order=price&product_list_dir=desc`.
- Full traversal saw **228/228 rows over 19 pages**, complete, `stop_reason=no_next`.
- Top row: `ASTRO Gaming A50 Wireless Headset + Base Station Gen 4 ...`, price **253.99**.
- Starting in the middle (`p=10`) walked 9 boundary steps then produced the same complete population and same top row.
- Starting at the end (`p=19`) walked 18 boundary steps then produced the same complete population and same top row.
- Earlier partial traversal correctly refuses a global sort with `incomplete_coverage` rather than sorting a visible prefix.

### wa-273 — Accent Furniture under $199

Evidence: `wa273.json`.

- Exact destination: `Home & Kitchen > Furniture > Accent Furniture`.
- Final URL: `/home-kitchen/furniture/accent-furniture.html?price=0-199`.
- Destination predicate satisfied through the ready `Accent Furniture / Products` collection.
- Independent row evidence: **12 checked, 0 outside, min 36.19, max 174.22**.
- Independent extraction comparison showed unfiltered Accent Furniture had 806 advertised rows while `price=0-199` had 571.

### wa-6 — top-2 bestselling products in 2023

Evidence: `wa6.json`.

- One batch `fill` set Period=Year, From=`1/1/2023`, To=`12/31/2023` with three per-field receipts.
- `Show Report` navigated to the same filtered Magento report URL shape as the successful trace.
- `read_rows('Bestsellers Report', columns=['Interval','Product','Order Quantity'])` now reads the grid, not the card projection.
- Independent headers: `Interval`, `Product`, `Price`, `Order Quantity` — the old wrong header extraction (`total/product/129/14`) is fixed.
- First rows: `Sprite Yoga Strap 6 foot` quantity 4; `Ida Workout Parachute Pant-29-Purple` quantity 3; `Overnight Duffle` quantity 3 (the quantity-3 tie order matches the independent grid extraction).

### wa-793 — Men Clothing strict price range and required size option

Evidence: `wa793.json`, `wa793-ranking-strict.json` and `wa793-ranking-inclusive.json`.

- Exact destination: `Clothing, Shoes & Jewelry > Men > Clothing`; an intermediate `/men.html` result is not accepted as the Clothing leaf.
- The task's strict bounds (`above 50 but under 129.99`) are represented as two filters: `gt 50`, then `lt 129.99`.
- Final URL: `/clothing-shoes-jewelry/men/clothing.html?price=50.01-129.99`. The lower endpoint is exact at the observed cent precision for strict `gt 50`; the upper endpoint is exact for a strict upper bound in the observed exclusive-endpoint URL syntax. Magento's active-filter label confirms `$50.01 - $129.98`.
- First-page independent row evidence: 12 checked, 0 outside, min 59.99, max 110.00.
- Full-population independent evidence: **498/498 rows over 42 pages, complete=true**, with **498 checked, 0 outside, min 50.01, max 129.95**. This is stronger than the earlier visible-prefix check and proves traversal survives the long pager sequence.
- Boundary sensitivity is visible in the totals: the inclusive/coarse `50-130` population is 503 rows, while the exact strict population is 498 rows. The implementation does not conflate those endpoints; when an inclusive `between [50,129.99]` is requested it encodes `50-130`, and when strict `gt/lt` is requested it encodes `50.01-129.99`.
- Size options are individually visible: 3X-Large, 4X-Large, Large, Medium, Small, X-Large, X-Small, XX-Large.
- Medium exposes `set_checked` and a valid example. Dispatch produced a selection diff false→true and read back `checked=true, value=145208`.

## Runaway-run analysis

### Luna wa-43 — 15 Grounder calls vs 2 Playwright calls

This was not a simple tool-caused failure loop. Grounder won; Playwright submitted the wrong list after two calls. The Grounder agent first guessed report URLs (`report/search_term/`, then `index/`), took several orientation snapshots, clicked through admin navigation, hit one stale revision, recovered with a fresh click and then read `Search Terms Report`. Misleading tool behavior was the unhelpful stale failure and weak destination receipts. Exact stale recovery and richer open evidence address those parts, but the remaining successful navigation/orientation calls should not be counted as defects. A cap or “optimization” that copied Playwright's two-call path would reward a wrong answer.

### Claude wa-238 — 39 Grounder calls vs 17 Playwright calls

The loop had five separate tool causes:

1. `type(submit=true)` was schema-rejected even though it is a natural typed-submit shape; now accepted.
2. A global `key Enter` after typing hit stale revision before dispatch; the current pre-dispatch refresh no longer treats dynamic revision movement itself as proof that a ref-less key should never fire, and ref-bearing actions use exact identity.
3. `hover` was unsupported/invalid; now canonical and implemented where the adapter supports it.
4. `open('Video Games > PS4 > Accessories')` and even the spelled-out path initially stopped partial because flyout/sidebar links were not followed generally; nested visible-edge following now reaches the leaf.
5. After the agent found `cards-1`, traversal lost collection identity across the pager and also allowed a global sort over 12/228 visible rows. Rediscovery now survives transitions and incomplete global reads are refused.

The remaining snapshots were recovery-oriented because errors did not name the next successful collection/action. Errors now list collection names with row counts and controls carry operations/examples.

### Claude wa-6 — 24 Grounder calls vs 9 Playwright calls

Thirteen calls were spent on one report form:

- `select(value='Year')` was invalid instead of normalising to `select_option`;
- typing one date made the other date ref stale;
- native select was not implemented in the web adapter;
- keyboard workarounds (`ArrowDown`, Enter) followed;
- after report generation the table headers were wrong, so the agent used apparent data values as column names.

Batch fill removes the inter-field stale cascade; select aliases and web select support remove the keyboard workaround; multi-row/colspan-aware table extraction now returns `Interval/Product/Price/Order Quantity`; semantic collection precedence prevents the grid/cards ambiguity. This path is verified end-to-end above.

### Luna wa-793 — 81 Grounder calls vs 28 Playwright calls

There were three loops:

1. **Cart removal stale loop, calls 15–19 and 45–48.** Remove/cart controls were re-rendered; old refs failed stale. Exact same-identity re-resolution now acts only when the same entity is unambiguous, otherwise fails with candidates.
2. **Category/filter/read loop, calls 24–40.** `Men / Products` was lost across page/render transitions; rating/price traversal was partial; a limit-select attempt was schema/adapter friction. Nested category navigation and range URL/filter verification now reach `/men/clothing.html?price=50.01-129.99` directly.
3. **Size widget loop, calls 53–80.** The size group appeared as one opaque non-editable control. The agent tried typing, select, keyboard, Space/ENTER variants, click_at, focus and expand until budget exhaustion. Extraction now exposes each native radio option through its visible label, with group, checked state, operations and a valid `set_checked` example. The live Medium dispatch is verified.

The repeated same-state failure detector additionally converts repeated identical adapter failures into explicit unsupported receipts instead of retryable ambiguity.

## Remaining limitations

1. **Historical exact-target classification is not fully recoverable.** The controlled replay proves the current dispatch/rebinding contract for every logged payload, but complete historical DOMs were not archived. It cannot truthfully label each original stale target as present versus gone/ambiguous.
2. **wa-793 “highest rated” is not a unique semantic key.** The exact strict population contains 39 rows with rating 5/5. The target product from the traces, Reindeer Ring Toss 3D Ugly Christmas Sweater, is independently present at price 68.95 with rating 5/5, but the tool correctly does not invent a task-specific tie-breaker. This is benchmark ambiguity, not a collection-coverage defect.
3. **Range verification is strongest when traversal is feasible.** Open receipts always check visible rows; wa-793 additionally checks all 498 rows. On very large populations a visible-prefix check remains a strong regression signal but is not a server-side proof for unseen pages unless the caller traverses the population.
4. **No prospective benchmark conclusion.** No agent CLI was run, so this round gives tool/replay evidence only. It does not estimate benchmark success or token ratio.

## Final pytest

`1157 passed, 2 skipped in 454.06s (0:07:34)`

Post-run state: `tools.webarena_smoke16 ensure-state` reported `state restored with restore-light`; `wa-shopping` and `wa-shopping-admin` were then stopped. No Docker containers, images or volumes were removed.

## Round-4 code-quality refactor addendum

The review refactor changed structure only; no product behavior or task-specific logic was added. `query_api.py` was in scope because incomplete-coverage refusal and continuation handling were added in this round.

### Function-length before/after

Counts are full source spans (`end_lineno - lineno`) including multiline public signatures and docstrings.

| file | public/large function | before | after | decomposition |
|---|---|---:|---:|---|
| `grounder_tool/server/traverse.py` | `traverse_collection` | 230 lines | 45 lines | `TraversalProgress` plus boundary initialisation/rewind, page scan, row merge, stop decision and result assembly helpers (largest helper 46 lines) |
| `grounder_tool/server/navigation.py` | `navigate` | 145 | 14 | menu-first decision, hop planning/execution, effect recording, bounded walk, menu fallback and result assembly helpers (largest 36) |
| `grounder_tool/server/navigation.py` | `_apply_filter` | 103 | 9 | range-edge discovery, exact facet selection, URL opening, row/route verification and equality-facet helpers (largest 46) |
| `grounder_tool/server/core.py` | `_act_target` | 106 | 15 | preparation, failure accounting, post-dispatch extraction, readback, receipt assembly and change metadata helpers (largest 32) |
| `grounder_tool/server/core.py` | `_prepare_action` | 74 | 14 | revision validation, target resolution, coordinate/scheme validation and secret redaction helpers (largest 32) |
| `grounder_tool/server/query_api.py` | `query` + nested `impl` | 153 + 136 | 19 + `_query_impl` 8 | `QueryRequest` plus validation, population/cache selection, coverage check, query-data assembly and continuation helpers (largest 34) |

### Dead-code check

`ruff` is not installed in this project environment, so `uv run ruff check --select F,ARG ...` could not run. A repository-local AST scan of the six touched server modules checked unused imports, unused internal parameters and assigned-but-unread locals. It found and removed:

- dead `re_resolved = False` in `refs.py::validate_ref`;
- unused `math`, `collection_summaries` and `infer_breadcrumb` imports in `navigation.py`;
- unused `AdapterError` import in `query_api.py`;
- unused `state` parameters in the new navigation/query helpers;
- dead `capabilities` in `refs.py::stale_recovery` and dead `destination` in `navigation.py::apply_view` (with both internal call sites updated);
- unused `ref_for_element`, `collection_ready` and `edge_public` imports in `snapshot_first.py`, which required a one-call update for the `apply_view` signature.

The final scan reports no remaining findings in `traverse.py`, `navigation.py`, `core.py`, `query_api.py`, `refs.py` or `snapshot_first.py`.

### Payload budget before/after

`tools/list` was measured by serialising the exact FastMCP tool schemas as compact JSON. The before schema came from the pre-round checkpoint `1c83ffc` extracted read-only to `/tmp`; no stash, reset or commit was used. Estimated tokens use the repo's rough chars/4 convention.

| payload | before | after | delta |
|---|---:|---:|---:|
| `tools/list` JSON | 4,852 chars / ≈1,213 tokens | 4,872 chars / ≈1,218 tokens | +20 chars / +0.4% |

Successful reply sizes are pooled over wa-238, wa-273, wa-6 and wa-793. Before sizes are the `chars` values already present in the explore128 server logs; after sizes are live scripted MCP replays written under `runs/tool-v2/round4-payload-after/`. The statistical summary artifact is `runs/tool-v2/round4-payload-comparison.json`. Both before and after server logs use the benchmark harness's 4,000-character `result` preview, while `chars` is recorded from the full untruncated reply before preview truncation. Errors are excluded from this table because validation errors are intentionally small and would otherwise make the before distribution look artificially cheap; p95 uses the nearest-rank value.

| tool reply | before n / median / p95 | after n / median / p95 | median delta | p95 delta |
|---|---:|---:|---:|---:|
| `snapshot` | 83 / 2,895 / 5,644 chars | 12 / 2,458 / 5,120 chars | **-15.1%** | **-9.3%** |
| `act` | 57 / 1,566 / 17,761 chars | 5 / 2,470 / 11,752 chars | **+57.7%** | **-33.8%** |
| `read_rows` | 24 / 5,483 / 6,249 chars | 4 / 2,512.5 / 2,725 chars | **-54.2%** | **-56.4%** |

The pooled `act` median is an operation-mix comparison, not evidence of per-action regression: the before set contains many small key/type receipts, while the after set contains navigations and one batch form fill. Like-for-like successful `click` receipts went **down**: before 35 clicks had median/p95 **3,843/18,033** chars; after four live clicks had **1,770.5/11,752** chars (**-53.9%** median, **-34.8%** p95). The 11,752-char wa-6 Show Report receipt replaces a full admin report page and is smaller than the equivalent before receipts (11,466 and 16,601 chars). The 2,564-char batch fill replaces three separate field actions and their per-call receipts. Because no like-for-like payload class grew by more than 10%, no operation/example payload was removed; examples remain part of the control contract required for wa-793-style custom widgets.

The artifact also contains `all_replies_uncontrolled_workload` for transparency. It is not used as the budget gate because the before logs include the agents' historical error loops while the after replay is a scripted successful path; error-class elimination is measured directly by the 63/63 action replay rather than by comparing those unlike workloads.

Targeted post-refactor regressions before the full suite: 115 traversal/query/action/replay/MCP/view tests passed, including a new regression test pinning rejection of a non-integer revision before the pre-action refresh. That test preserves the exact pre-refactor validation ordering; production behavior is unchanged.

## Final pytest after quality refactor

Post-quality state: `tools.webarena_smoke16 ensure-state` reported `state restored with restore-light`; `wa-shopping` and `wa-shopping-admin` were then stopped. No Docker containers, images or volumes were removed.

`1158 passed, 2 skipped in 464.93s (0:07:44)`

