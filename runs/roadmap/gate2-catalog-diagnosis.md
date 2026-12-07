# Gate 2 catalog diagnosis and repair

Date: 2026-12-06. Scope: offline analysis of the completed Gate-2 A1/A3 traces, plus scripted live checks without an agent CLI. This document is the Part-A diagnosis required before the single follow-up measurement.

## Verdict

The catalog family did not have one single cause.

1. A real binder plumbing defect existed: `GrounderCore._binding_for_collection` presented only the first `BINDER_ROW_BATCH = 256` rows to the binder, even when traversal extracted many more rows. Oracle verdicts for matching rows after row 256 were never emitted. This defect is fixed.
2. That defect does not explain most catalog failures by itself. In several attempts the agent received include verdicts for every gold row and still omitted included rows or added excluded rows. The official answer comparison treats extra names as failure, and the min/max fields must describe the exact requested set.
3. Broad catalog traversals were often population-incomplete. The oracle correctly reported `population.sufficient: false` unless all expected positive row keys had already been observed. Some agents nevertheless answered as if the population were complete.
4. Some SQL-shaped reads projected only a small row sample and did not surface source row keys in `row_keys`. The binder still classified the underlying source rows and exposed exact title/price fields, so this was not the main cause, but it made key-based alignment harder for the agent.
5. The catalog oracle labels themselves were complete: wa-279, wa-280, wa-281 and wa-282 each joined every expected product title to a live Magento source row, with no unmatched labels. Minor whitespace/punctuation differences are handled by normalized comparison and are not a label defect.

## Repair made

`grounder_tool/server/core.py` now splits extracted rows into consecutive `BINDER_ROW_BATCH` chunks and binds every chunk. `grounder_tool/server/binder.py` merges the chunk verdicts without changing the binder's bounded-row request contract or its evidence-only role. Population sufficiency can also be marked sufficient when the oracle has observed the preregistered expected number of distinct included units (row keys, or normalized dedupe keys when supplied), even if total population traversal is partial; the coverage object still reports `complete: false` in that case.

Regression coverage added in `tests/test_gate2_binder.py`:

- a matching row at position 299 is included after batching;
- row 299 is not dropped and exclusions are counted across batches;
- expected-cardinality sufficiency is explicit on partial coverage;
- typed review ratings, duplicate-reviewer normalization, and typed order prices used by the follow-up labels are covered.

Scripted live verification, with no agent CLI, passed after state reset. During the repair check, a full large Sony catalog traversal emitted all 12 include verdicts and marked sufficiency through expected cardinality; before the repair only the positives inside the first 256-row batch could appear. The persisted repeat of that check is `runs/gate2/large-catalog-check.json` (1325/1325 rows, complete coverage, 12/12 matches). The persistent preflight receipt in `runs/gate2/live-checks.json` additionally verifies:

- wa-150 emits exactly one order-row verdict with a typed numeric price;
- wa-387 emits 7 review-row verdicts covering 6 unique normalized reviewers;
- wa-388 emits 3 review-row verdicts covering 2 unique normalized reviewers;
- raw rows remain unchanged when binding is added.

Labels and derivation remain in gitignored `runs/gate2/oracle-labels.json` and `runs/gate2/label-derivation.json`.

## Attempt classification

Terminology: `correct/missing/extra` compares final answer names against the normalized gold set. It does not print gold values here. “All verdicts” means every oracle-labelled positive row appeared as an include verdict in at least one read.

| attempt | oracle/coverage observation | final answer overlap | classification |
|---|---|---:|---|
| wa-279 rep 0 | Broad traversal incomplete; a later complete narrower traversal surfaced only 8 of 12 positives because matches after row 256 were truncated. | 7 correct / 5 missing / 0 extra | plumbing defect plus incomplete coverage |
| wa-279 rep 1 | Broad traversals stayed incomplete (`population.sufficient: false`); verdicts appeared, but the agent still treated a partial population as enough. SQL-shaped output lacked usable row keys. | 7 / 5 / 0 | coverage/plumbing limit; answer also incomplete |
| wa-279 rep 2 | A small filtered window surfaced all 12 positives. | 12 / 0 / 1 | answer assembly: one excluded row added; extras fail the official comparison |
| wa-280 rep 0 | Complete 36-row traversal; all 12 positives received include verdicts. | 10 / 2 / 2 | answer assembly/boundary adherence, not oracle plumbing |
| wa-280 rep 1 | Complete 36-row traversal; all 12 positives received include verdicts. | 11 / 1 / 2 | answer assembly/boundary adherence |
| wa-280 rep 2 | Complete 36-row traversal; all 12 positives received include verdicts. | 9 / 3 / 4 | answer assembly/boundary adherence |
| wa-282 rep 0 | Partial broad traversals surfaced all 9 positives, while population coverage remained incomplete. | 8 / 1 / 1 | mixed: incomplete coverage plus one omitted/one extra row |
| wa-282 rep 1 | SQL-shaped partial read surfaced no positive verdicts in the bounded batch and no usable output row keys. | 8 / 1 / 1 | extraction/plumbing limit plus assembly error |
| wa-282 rep 2 | A partial traversal eventually surfaced all 9 positives, still with incomplete population coverage. | 8 / 1 / 1 | mixed: coverage warning ignored plus assembly error |

### Consequences by category

- **Fixed plumbing defect:** batch truncation beyond 256 rows. This was real and is now repaired.
- **Not a label defect:** all catalog gold rows were represented in labels with live source row keys.
- **Agent/output-schema issue:** even with all include verdicts present, the agent often re-derived its own semantic boundary, omitted included rows, or added excluded rows. The binder is evidence-only; it cannot force final assembly.
- **Outside the binder's strongest job:** completing very broad catalog populations. The oracle can say whether coverage is sufficient, but it cannot make an incomplete traversal complete.

## Positive-family confirmation

The positive-family gains were oracle-driven rather than unexplained variance:

- **wa-21:** A3 reads emitted four include verdicts with exact/normalized reviewer fields; successful final answers used those normalized reviewer strings. The one unsuccessful repeat omitted one included reviewer.
- **wa-146:** every A3 repeat emitted one order-row verdict carrying exact and normalized width/height fields; all three final answers used the normalized numeric-plus-unit shape and passed.
- **wa-386:** every A3 repeat emitted one typed rating verdict whose normalized percent field matched the requested output type. Two repeats returned the numeric value and passed; one returned a percent-formatted string and failed, confirming that binding was present even when final type assembly failed.

## Follow-up task eligibility notes

- The catalog family has no unused dev siblings: family 204 consists only of wa-279, wa-280, wa-281 and wa-282, all already used in Gate 2. Therefore the fixed catalog defect cannot be measured under the “new held-out tasks only” rule.
- Review-title candidates wa-163 through wa-167 and wa-225 were checked for split eligibility before registration and are not in the dev split. They are ineligible and are not used.
- Family 222 (review aspect/paraphrase) has no unused dev siblings. Family 1355 (the single-product rating normalization task) also has no unused sibling.
- Eligible unused positive dev tasks are wa-150 from order family 155, and wa-387/wa-388 from review-rating family 1356. These are the only positive tasks in the follow-up preregistration.
