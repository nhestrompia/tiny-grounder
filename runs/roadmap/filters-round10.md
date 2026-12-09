# Filter failure analysis, round 10

Source: live Haiku canaries `run-yeq02600`, `run-a02zdfgh`, and `run-0ynwzpo5`. This report paraphrases and aggregates behavior only; trace text, page content, evaluator data, and local paths are not copied.

## Result matrix

| task | tiny-grounder outcomes across the three canaries | filter involvement | primary classification |
|---|---|---|---|
| wa-269 | 0/3 in each run (9/9 failed) | direct | wrong result set after manual facet manipulation and unverified hand-written range URL |
| wa-238 | mixed: failures in every run, but some passes in two runs | partial | manual category/filter sequencing; remaining variance includes wrong category or sort choice |
| wa-204 | mixed, mostly failed in two runs and mostly passed in one | not primary | order-grid sorting/loading and retrieval fidelity, not filter-control application |
| wa-25 | mostly passed | none found | review/page interaction variance, not filtering |
| wa-43 | passed | no blocking filter failure found | occasional avoidable repeated exploration only |

## wa-269 aggregate failure shape

All nine tiny-grounder wa-269 repeats ended in a manually constructed category-plus-price URL. None used `open(view={filters: ...})`. The common trajectory was:

1. Open the broad catalog section.
2. Use `find` and direct `act` clicks to choose a parent category facet and then a narrower category facet.
3. Let each click navigate or re-render the facet list, using refreshed refs exposed in act receipts.
4. Click a broad price bucket when no exact requested bound existed as a first-class control.
5. Hand-write a final continuous price range in the URL, then declare success from the resulting page without a structured verification step.

The important point is that the individual clicks usually dispatched. The failure happened after dispatch: the agent had no trustworthy per-filter answer about what was active, which bound was actually represented, or whether visible rows were consistent with the requested bound.

## Recurring wa-269 root causes

| root cause | observed shape | consequence |
|---|---|---|
| Filter semantics were split across row actions and link text | category and price facets appeared as row actions or count-bearing links rather than as one field/options model | `find` could rank product or navigation text competitively with the actual facet; agents had to infer meaning from counts and labels |
| Multi-filter re-rendering was left to the agent | the first category click replaced or reordered later category/price controls | agents depended on whatever refs happened to appear in compact receipts; one repeat reused a logical control again after re-render |
| No exact requested price value was visible initially | the page exposed broad buckets first and narrower buckets only after another selection | agents either chose a too-broad bucket or guessed that the URL accepted a continuous range |
| URL construction replaced evidence | every failed repeat ended with a hand-written range query rather than a verified visible control sequence | the final state looked plausible, but the tool never proved that the query parameter was the site's encoding or that rows obeyed the requested bound |
| Active filter state was not operationalized | remove/active rows and collection totals appeared only as incidental receipt data | the agent could not distinguish "applied", "not applied", and "ambiguous", so it treated a plausible page as success |
| Compact act receipts hid causality | target verification and post-state detail were compressed away | the next click was chosen from partial evidence, often only a URL and a few row previews |

A particularly important extraction/semantic issue: price-facet rows can look like product-card rows because their text starts with currency amounts. That makes the facet population compete semantically with the product collection even when the links themselves are visible.

## Other filter-related failures

### wa-238

wa-238 shows the same manual-filter shape, but filtering is not the only cause of failure. Failed repeats commonly combine:

- direct clicks on category facets,
- a manually reconstructed category query,
- a separate sort request,
- little or no verification that the selected category is the intended leaf rather than a parent or sibling.

One failed repeat repeated the same logical control node after re-rendering. Successful repeats prove that the visible controls can work; the variance comes from semantic selection and absent per-filter verification rather than a total inability to dispatch clicks.

### wa-204

wa-204 failures are not primarily filter-application failures. The runs use a sort request over an orders grid and then retrieve order detail. Their dominant problems remain grid loading/sorting evidence and typed row fidelity. They should not be counted as evidence against the filter-control path, though they share the broader need for verified post-action collection state.

### wa-25 and wa-43

No blocking filter-control failure was found in these tasks. wa-43 includes one long successful run with repeated exploration, but repetition was not caused by an already-active filter being toggled off.

## Cross-run behavioral invariants

Across the filter-heavy failures, the unsafe invariant is:

> dispatch success is treated as filter success.

That invariant is false for three independent reasons:

1. A click can activate a broader or different bucket than requested.
2. A URL can be accepted by the site without proving that the parameter encoding or range semantics are correct.
3. Applying one filter can replace the control needed for the next filter, making stale or repeated references likely.

The inverse invariant is also needed:

> if the control is already in the requested state, another click is not a neutral retry.

For binary controls, another click can remove the filter. For links, it can stack a duplicate parameter or change additive facet state. Idempotence must be expressed as desired state (`checked=true`, selected option, observed active filter), not as repeated clicking.

## Design implications implemented in this round

1. Filter application must be control-first: facet links, checkboxes/radio controls, selects, text inputs, and apply buttons.
2. URL rewriting is allowed only when visible facet hrefs demonstrate the query encoding; a field name alone is not evidence.
3. Verification must combine active-filter state, control readback, collection row/count evidence, and URL evidence only when URL is the mechanism.
4. Multi-filter application must re-extract after each mutation and use refreshed refs.
5. Duplicate or already-active requests must be reported without another toggling click.
6. Unavailable values must return a compact list of visible alternatives in one response.
7. `find` should emit state-targeted calls for binary controls (`set_checked true`) rather than a click that can toggle an active filter off.

## Sonnet corroboration and live verification

A later Sonnet canary showed the same wa-269 shape: two failed repeats reached a category-query URL after sidebar clicks and then hand-wrote the narrow price query; the passing repeat instead reached the hierarchical women/shoes path before adding the same price query. This separates two issues that look identical at the final answer step:

1. filter application and verification, which the new view path can perform from either representation;
2. canonical hierarchical navigation discovery, which still determines whether the final URL is the path form expected by navigation tasks.

Read-only live verification on the shopping site confirmed the filter path in both representations:

- Starting at the broad clothing category, sequenced `Category=Women`, `Category=Shoes`, and `Price < 25` requests were each reported `applied`; the price step used the demonstrated `price` facet encoding, reduced the visible total from the shoes population to the under-25 population, and all visible prices were inside the requested bound.
- Starting from the hierarchical women/shoes path, the same price request produced the canonical path with `price=0-25` and the same verified row evidence.
- Reopening the resulting filtered URL did not re-click the active shoes or price filters. Their active-filter labels were reported as applied with zero actions.
- The broader `Women` request was not falsely reported active on that final URL: the leaf category parameter replaces the broader parent in this site's single-value category encoding. This is hierarchical replacement semantics, not a duplicate-filter toggle.
- Remove/clear controls are no longer returned as closest available filter values.

The remaining wa-269 exposure is therefore navigation discovery rather than filter verification: hidden hover-menu hierarchy can be traversed when the full semantic path is supplied, but a terse query such as the task words does not yet expose that whole path through `find` or partial destination search.

## Remaining risks

- Sites that expose no row column and no active-filter label may remain `ambiguous` even when the control state changed; this is preferable to false confirmation.
- Continuous numeric bounds cannot always be represented exactly by discrete facet buckets. The tool should report the closest buckets rather than pretending exact semantics.
- Additive multi-select range encodings are site-specific. They should be learned only from observed hrefs and still need row-level verification.
- Extraction can still confuse currency-bearing facet rows with product cards in some layouts; field/row schema inference reduces but does not eliminate this ambiguity.
