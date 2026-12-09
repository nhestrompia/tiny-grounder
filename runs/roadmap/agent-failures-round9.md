# Agent failure analysis, round 9

Source: live Haiku canary `run-0ynwzpo5`, 3 repeats per task. This file aggregates behavior only; page content and trace text are not copied.

## Failure matrix

| task | result | calls per repeat | first wrong point | classification |
|---|---:|---:|---|---|
| wa-204 | 0/3 | 9, 15, 10 | open of the orders grid returned while the AJAX grid was not populated; the receipt could look empty and the following sorted read had no typed date values | tool: premature/ambiguous loading-grid receipt |
| wa-269 | 0/3 | 9, 7, 14 | a root-relative category href shown by the tool was passed back to `open`, but `open` interpreted it as a semantic destination instead of resolving it against the current URL | tool: valid tool-emitted href was not an open target |
| wa-238 | 2/3 | 9, 9, 9 | no dominant tool failure in the successful runs; the remaining failure is not a shared wa-204/wa-269 root cause | mostly agent/task variance |
| wa-25 | 2/3 | 5-6 | successful runs already use short direct paths; no shared tool defect found | mostly agent/task variance |
| wa-43 | 2/3 or 3/3 depending on scoring inventory | 5, 5, 13 | the long run repeats a table read after open even though the table is small and fully loaded | avoidable-call pattern |

## wa-204 detailed root causes

| repeat | trajectory after the first defect | root cause | evidence class |
|---|---|---|---|
| 1 | retried or re-read the grid, then traversed rows and eventually opened the target order | premature extraction of a network-backed grid; empty/loading state was not preserved long enough for rows to arrive | wrong/missing receipt data |
| 2 | attempted SQL using the exact hyphenated collection id exposed in receipts; SQLite parsed the hyphen as an operator | collection ids were not SQL-safe even though agents naturally copied them into SQL | misleading interface/identifier |
| 3 | recovered enough rows but answered with merged product/configuration text or treated row-total-like values as the requested price field | product cells concatenated title, SKU and options; separate typed fields were not exposed | lossy typed extraction |

The first damaging event is the grid receipt, not the final answer. The final answer also shows a second independent data-fidelity problem: the product column mixed several logical fields, while prices and totals were easy to confuse because the product metadata occupied the same text.

## wa-269 detailed root causes

| repeat | trajectory after the first defect | root cause | evidence class |
|---|---|---|---|
| 1 | stayed on the parent category and then manually clicked facets | root-relative canonical href was not resolved as a URL | tool could not follow its own emitted target |
| 2 | reached a parent URL containing the leaf token and was reported closer to arrival than warranted | slug substring matching treated `shoes` inside `clothing-shoes-jewelry` as evidence for `Women > Shoes` | false-positive destination verification |
| 3 | applied a price bucket but receipts did not expose the active filter as structured state | active filter rows with remove controls were not folded into the collection view state | missing receipt state |

Comparison with successful runs of other tasks: direct explicit URLs and visible edge routes verify correctly. The failure is not semantic category walking itself; it is the combination of unresolved root-relative hrefs and weak bare-slug evidence.

## Dominant avoidable call pattern

Across all 15 tiny-grounder runs, the repeated avoidable shape is `open -> read_rows` for a collection whose rows are already small and completely loaded. It appears in wa-204 order detail, wa-43 search-term tables, and review-like small collections. Counts from the aggregate sequences:

| pattern | count |
|---|---:|
| `find -> act` | 11 |
| `snapshot -> find` | 11 |
| `find -> open` | 10 |
| `open -> read_rows` | 8 |
| `read_rows -> done` | 8 |

`open` receipts already contained row previews, but previews were capped at two rows and warned that sample text was abbreviated. Agents therefore made the suggested `read_rows` call even when all rows would fit in the receipt.

## Implemented generic fixes

1. Browser opening now associates post-open XHR/fetch activity with the open input and waits for relevant network completion.
2. Loading placeholder rows are classified as `loading`; explicit open extraction retries briefly while a collection remains loading instead of returning an empty receipt.
3. Root-relative strings are resolved against the current page before target classification.
4. Bare destination-slug verification requires the immediate parent and leaf tokens in order, preventing leaf-in-parent false positives.
5. Product cells split title, SKU and option key/value fields when recognizable product structure exists.
6. SQL exposes a safe view for the collection id and rewrites an exact hyphenated collection identifier to that view, with an `interpreted_as` note.
7. Active filter rows carrying remove controls are surfaced as active filter labels.
8. Small complete collections include up to six full preview rows in open receipts; when every row is included and no sort was requested, `next` no longer asks for `read_rows`.

## Expected call effect

The dominant saving is one `read_rows` call for each small complete collection open. In the canary distribution this pattern occurs in at least 8 of 15 runs, so the expected mean reduction is approximately 0.5 calls/run before accounting for fewer recovery calls. The wa-204 loading and wa-269 href fixes should remove additional retry/recovery calls, but those savings depend on agent behavior and are not guaranteed.

## Remaining risks

- Loading detection depends on observable masks/placeholders or network activity; a grid that silently swaps rows without either can still be sampled early.
- Product structure extraction intentionally only splits recognizable product columns; unusual markup can remain concatenated.
- The richer preview is bounded to small complete collections to control tokens. Sorted or incomplete collections still require `read_rows`.
