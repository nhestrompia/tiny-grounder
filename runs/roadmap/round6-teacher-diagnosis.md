# Round-6 teacher diagnosis: Haiku on WebArena dev

Date: 2026-12-06  
Branch: `exp/model-uniqueness`  
Evidence: offline comparison of `runs/webarena/teacher/` (baseline) and `runs/webarena/teacher-r6/` (post-Round-6), plus `runs/roadmap/residual-gap-ledger.md` and `runs/tool-v2/round6.md`. The WebArena test split was not inspected. No Docker site, live agent, benchmark driver, raw HAR body, storage state, or dataset answer file was used.

## 1. Executive summary

Haiku's official score on the same 75 dev teacher tasks moved from **55 to 56 passes**.

- Fail → pass: `wa-149`, `wa-281`, `wa-323`
- Pass → fail: `wa-387`, `wa-708`
- Still failing Round-6 target tasks: `wa-146`, `wa-147`, `wa-148`, `wa-21`, `wa-24`, `wa-26`, `wa-279`, `wa-280`, `wa-282`, `wa-386`

Round 6 did what it was supposed to do at the evidence boundary:

1. **Order options and long titles are now present.** `wa-149` passes because the exact option `Green-vines` survives. `wa-146`/`wa-148` now expose the full forest-canvas row and the exact option `Mist 16*24`.
2. **Order totals are now structured.** `wa-323` passes because `Items Ordered Totals` exposes subtotal, shipping, and grand total for both canceled orders.
3. **Review bodies are now lossless and small review collections exist.** The decisive text for `wa-21` and `wa-26`, and the negative evidence for `wa-24`, is now present in `read_rows` results.
4. **Catalog titles are full length and static population indexing works**, but very broad Magento searches can still be partial because of the 250-page static-index bound and noisy query construction.

The remaining failures are therefore mostly **not extraction failures**. They are exact-output normalization, semantic row inclusion/exclusion, negative-status choice, source-data duplication, or known navigation-scorer artifacts.

The most important new facts are:

- `wa-26` is no longer primarily an aspect-matching failure. The agent selected the right two reviews. It returned `RemyR` while the source row and scorer-visible expected form are the duplicated source string `RemyRRemyR`.
- `wa-147` is ambiguous in a way extraction cannot fix. The agent explicitly found both the forest-canvas 16×24 candidate and a literal DAX poster-frame 18×24 product in 2022, then chose the literal poster frame. The prior scorer-visible diagnosis expects 16×24. This is benchmark referent ambiguity, not missing evidence.
- `wa-387` is not a Round-6 regression in the evidence. Baseline and Round 6 both exposed two duplicate Bethany Robertson rows; baseline deduplicated them in the answer, while the Round-6 agent did not.
- `wa-708` is not the old admin-base-path scorer artifact. Both runs navigated under the admin report path. The agent explicitly typed different end dates: baseline `03/15/2023`, Round 6 `12/31/2023`.

Recommendation: **run the Gate-2 schema/evidence binder oracle now**, after only a small set of bounded rule prerequisites. Do not train a binder yet. Round 6 was the required lossless-extraction baseline, and the clearest remaining genuine catalog/review failures are exactly the binding failures Gate 2 was designed to measure. The required interface is session-level goal/output-schema context plus per-call goal/subgoal overrides on `read_rows`/`find` or an equivalent `bind(collection, goal)` helper.

## 2. Score and failure inventory

Haiku-only official rows:

| run | passes | failures |
|---|---:|---:|
| baseline `runs/webarena/teacher` | 55/75 | 20 |
| Round 6 `runs/webarena/teacher-r6` | 56/75 | 19 |

Round-6 failures:

```text
wa-146 wa-147 wa-148 wa-21 wa-24 wa-26 wa-279 wa-280 wa-282
wa-301 wa-302 wa-319 wa-324 wa-325 wa-327 wa-328 wa-386 wa-387 wa-708
```

Known scorer/benchmark artifact families from the ledger still account for much of the tail:

- `wa-301`/`wa-302`: order-history pagination changes the final navigation event after the agent already arrived at the base history page.
- `wa-324`/`wa-325`/`wa-327`: functional catalog search URLs do not match the strict `/catalogsearch/result/index/` route, and two expected queries contain stray whitespace.
- `wa-328` was in that family in the baseline, but its Round-6 mechanism is different; see section 6.

## 3. What Round 6 fixed: the three conversions

### `wa-149`: exact configured option now survives

Task: color of artificial plants bought in February 2023.

Baseline answered `Green`; the ledger's scorer-visible comparison showed the exact expected variant was `Green-vines`. The baseline row text was truncated around the option suffix.

In Round 6, `read_rows` on `Items Ordered` returned:

```text
Artificial Plants Boston Fern Fake Greenery ... (Pack of 2) Color Green-vines
Color = Green-vines
```

The agent checked all four February orders and answered exactly:

```json
{"retrieved_data": ["Green-vines"]}
```

This is a direct extraction win. Cost also fell from **394,598 to 177,804 input tokens** and from 19 to 11 calls.

### `wa-323`: order totals are now queryable structured evidence

Task: refund for canceled orders in March 2022, including shipping.

Baseline had order-level grand totals but not the subtotal/shipping breakdown and answered `77.9`.

Round 6 exposed `Items Ordered Totals` key-value rows on both relevant order details:

```text
order 160: Subtotal 95.18 USD | Shipping & Handling 20 USD | Grand Total 115.18 USD
order 173: Subtotal 186.59 USD | Shipping & Handling 20 USD | Grand Total 206.59 USD
```

The agent answered `264.49` and passed. Cost fell from **430,225 to 170,650 input tokens**. This is the clearest example of detail-structure extraction both fixing a task and reducing exploration.

### `wa-281`: correct exclusion happened, but this is partly agent variance

Task: full names and price range of Oral-B brush heads designed for children.

Both runs exposed the two genuine Oral-B kids rows and the generic compatible 16-pack. Baseline included the generic row:

```text
Oral-B Kids Extra Soft Replacement Brush Heads featuring STAR WARS, 2 count | 12.99
Kids By Oral-b Stages Power Star Wars Replacement Heads 4 Pack | 14.98
Kids Toothbrush Replacement Heads for Oral B Kids ... 16 Pack | 18.99
```

and returned max `18.99`.

Round 6 read large partial populations through static indexing, for example 2,999 rows over 250 pages with `complete:false`. The same three decisive rows were in the first 100 returned rows. This time the agent excluded the generic compatible multipack and returned exactly the two genuine rows with min `12.99`, max `14.98`.

This is a pass, but not proof that the binding problem is solved. The tool did not mark the generic row as incompatible; the agent simply made the correct semantic exclusion in this run. Cost rose from **126,528 to 180,623 input tokens** because the catalog payload was larger.

## 4. The ten still-failing Round-6 targets

### Summary table

| task | decisive evidence in a tool response? | immediate cause of failure | primary classification |
|---|---|---|---|
| `wa-146` | yes | dimensions returned without inch units | small-model other: answer normalization |
| `wa-147` | yes, including both plausible candidates | wrong referent chosen in an ambiguous task; units also missing | scorer/benchmark artifact / ambiguity |
| `wa-148` | yes | exact option `Mist 16*24` over-normalized to `Mist` | small-model other: answer normalization |
| `wa-21` | yes | semantic aspect/paraphrase row inclusion failure | small-model schema/evidence binding |
| `wa-24` | yes | correct negative evidence but wrong terminal status | agent reasoning |
| `wa-26` | yes | correct rows selected; exact duplicated source author normalized away | scorer/source-data artifact |
| `wa-279` | no, not guaranteed | static population incomplete and lexical query is not the semantic category | tool gap: coverage; secondary binding |
| `wa-280` | yes | charger product-type boundary wrong despite complete exact rows | small-model schema/evidence binding |
| `wa-282` | yes | gold-plausible slide row omitted; lexical slide row substituted | small-model schema/evidence binding |
| `wa-386` | yes | typed rating exposed both forms; agent chose raw scale instead of percent | small-model other: answer normalization |

### Baseline-to-Round-6 evidence comparison

| task | baseline evidence state | Round-6 evidence state |
|---|---|---|
| `wa-146` | long order-row/product text truncated; size suffix hard to preserve | full forest-canvas row with `Size16"x24"` and option `Mist 16*24` |
| `wa-147` | repeated order-detail reads; long titles/variant suffixes truncated | full rows for both the 16×24 forest-canvas candidate and the 18×24 DAX poster-frame candidate |
| `wa-148` | configured color missing/truncated; agent answered not-found | exact option `Mist 16*24` present in `Items Ordered` |
| `wa-21` | review bodies capped around 500 characters; some decisive text absent or diffuse | all 12 rows complete, including Catso, Dibbins, Anglebert, and Michelle Davis evidence |
| `wa-24` | no usable `Customer Reviews` collection for the two reviews | complete two-row review collection |
| `wa-26` | review bodies capped around 500 characters before customer-service evidence | full multi-thousand-character bodies, including explicit customer-service passages |
| `wa-279` | noisy incomplete population and truncated titles | lossless titles and 3,000 rows indexed, but still only 250/257 pages and `complete:false` |
| `wa-280` | exact titles cut at 160 characters; broad/narrow populations noisy | complete 36/36 `anker` population with full titles |
| `wa-282` | exact-population construction manual/incomplete; short titles mostly visible | decisive Benassi and Owaysis rows both visible in lossless reads, though the agent did not need/prove complete total-population coverage |
| `wa-386` | rating exposed as raw scale only (`3.25`) | typed rating exposes both `value:3.25, scale:5` and `percent:65` |

No remaining target failure is primarily a collection-identity or `find`-noise failure. Round-6 identity recovery and noise suppression did not block these traces; the decisive calls generally returned rows. The exceptions are coverage (`wa-279`) and exact-output/semantic use of those rows.

### `wa-146`: extraction is fixed; units are still missing

Round-6 order-history traversal returned all 37 orders. The agent opened the two September 2022 orders. In order 175, `read_rows` returned the full row:

```text
Forest Canvas Wall Art Print ... Size16"x24" Color Mist 16*24
option-color = Mist 16*24
```

It also verified that order 179 had no frame candidate. This is the decisive evidence.

The final answer was still:

```json
[{"width": "16", "height": "24"}]
```

The prior scorer-visible diagnosis says the expected representation requires unit-bearing inch strings. Thus the remaining failure is answer normalization, not extraction. A dimension parser could expose width/height as typed unit values, but the final choice of representation is an output-binding problem.

### `wa-147`: decisive evidence exists, but the task has two plausible frame referents

Round 6 traversed all 37 orders and then inspected many 2022 order details. Two important rows were exposed losslessly:

```text
order 175: Forest Canvas Wall Art Print ... Size16"x24" Color Mist 16*24
order 181: DAX 2863W2X Black Solid Wood Poster Frames w/Plastic Window, Wide Profile, 18 x 24
```

The agent explicitly noticed the forest-canvas candidate, wrote that it would keep looking for something “more clearly a picture frame,” found the DAX poster-frame row, and answered width `18`, height `24` without units.

The prior scorer-visible diagnosis expects unit-bearing 16/24. Therefore there are two separate problems:

1. the units are absent; and
2. even with units, the agent chose the literal poster-frame product rather than the intended forest-canvas referent.

Because both products are plausible “picture frame” purchases in 2022, this is not a clean small-model binding example. It is benchmark referent ambiguity. A binder trained on this row would learn answer-key preference, not a general product truth.

Round-6 cost increased from **666,187 to 866,765 input tokens** even though calls fell from 55 to 38 and tool characters fell from 118,592 to 89,536. The agent opened many order details one at a time. This is the clearest case for the still-unimplemented bounded compound detail read.

### `wa-148`: exact option is present but the agent shortened it

The same order-175 row exposed:

```text
Product Name ... Size16"x24" Color Mist 16*24
option-color = Mist 16*24
```

Baseline answered `NOT_FOUND_ERROR` because the configured option was truncated away. Round 6 answered:

```json
["Mist"]
```

The ledger's scorer-visible expected exact form is `Mist 16*24`. The failure is therefore over-normalization of an exact variant string. The tool did its job; the answer layer discarded part of the evidence.

Cost fell sharply from **680,731 to 137,061 input tokens** and from 20 to 9 calls because the agent no longer had to explore product-page option radios.

### `wa-21`: all needed review evidence is present; aspect binding still fails

Round 6 read all 12 review rows completely. Relevant rows included:

```text
Catso: "Also they really are for people with very small ears"
Dibbins: "The ear cups ... for adult sized ears they are way too small"
Anglebert Dinkherhump: "These are NOT over the ear cups. I got about half my ear into it ..."
Michelle Davis: "For small ears the padding goes over their ears. It won't go over mine ..."
```

The agent nevertheless returned only:

```json
["Dibbins"]
```

This is now a genuine semantic aspect/paraphrase inclusion problem. The ledger's scorer-visible comparison required Catso, Anglebert Dinkherhump, and Michelle Davis in addition to Dibbins. The agent used the explicit phrase “ear cups” too narrowly and did not map small-ear fit and partial ear coverage onto the same aspect. This is exactly the review-aspect arm of the schema/evidence binder job.

One complication: the source population contains duplicate review rows and duplicated author rendering such as `Michelle DavisMichelle Davis` in one row and `Michelle Davis` in another. That does not explain the miss because a clean `Michelle Davis` row was present, but it makes exact output construction harder.

### `wa-24`: extraction is fixed; the agent chose the wrong negative status

Round 6 now exposes a two-row `Customer Reviews` collection:

```text
Jay | Wonderful! | "Nothing.....everyday use."
Josef Bürger | Joe | "Die Haflinger sind wie beschrieben und erwartet sehr gut"
```

Neither review mentions unfair price. The agent reached the correct negative evidentiary conclusion, but its `done` call used `SUCCESS` with an empty list. The tool corrected the empty list to `null` for the task schema, producing:

```json
{"task_type":"RETRIEVE","status":"SUCCESS","retrieved_data":null}
```

The expected negative outcome is `NOT_FOUND_ERROR`. This is evidence-sufficiency/status arbitration. It is an agent reasoning error, although a small answer verifier could catch the inconsistency. A rule-side coherence check should also reject or question `SUCCESS + null` for a retrieval task that asked for names.

Cost fell from **427,709 to 146,138 input tokens** because the old unknown-collection/find loop disappeared.

### `wa-26`: correct semantic rows; exact duplicated author string was cleaned away

Round 6 read full review bodies. The decisive evidence is plainly present:

- Bob in Vegas describes calling customer service, broken English, and concludes: “Their poor excuse for customer service ...”.
- The Remy row describes contacting Epson support, being transferred/insulted, and a warranty dispute.

The agent selected the correct two rows and answered:

```json
["RemyR", "Bob in Vegas"]
```

However the raw source row author is exactly:

```text
RemyRRemyR
```

and the ledger's scorer-visible expected form is that duplicated source string. Thus the remaining failure is not aspect recognition. It is exact-source preservation versus human-readable normalization. Round 6 correctly preserves the source weirdness; the agent cleaned it.

This should not become a general rule “never normalize names,” because `wa-387` shows the opposite duplicate-row problem. The tool needs to expose raw value, normalized display value, and occurrence/provenance separately so the binder/answer layer can choose deliberately.

### `wa-279`: coverage is still incomplete; semantic category construction also fails

The Round-6 agent first opened the broad Sony Bluetooth search, then narrowed to `sony headphones`. Its key `read_rows` result was:

```text
coverage: seen 3000 / total 3082, complete=false
static index: indexed 250/257 paginated URLs
stop_reason: static_fetch_incomplete
```

A SQL filter for titles containing `sony`, `headphone`, and `bluetooth` returned only 10 lexical matches. Some were obvious non-products for the requested category, including Walkman power adapters, a PS5 Bluetooth dongle, and a charging cable. The agent manually excluded accessories and returned six Sony headphone names, min `33.39`, max `247.99`.

The decisive evidence cannot be certified present because the population itself was incomplete. The answer remained far from the scorer-visible shape documented in the ledger: 12 names, min `18.99`, max `406`, versus the agent's 6 names, min `33.39`, max `247.99`. In addition, requiring the literal token `bluetooth` is not the same as identifying Bluetooth headphones: some valid models may not say Bluetooth in the title, while accessories can say it. This remains a mixed problem:

1. **tool coverage gap**: 250/257 pages indexed, `complete:false`; and
2. **schema/evidence binding gap**: lexical tokens do not encode the product-type/capability boundary.

The agent also answered `SUCCESS` despite explicit partial coverage. That is a separate evidence-sufficiency failure.

### `wa-280`: exact full titles and complete evidence; product-type binding is the residual

Round 6 read the complete `anker` population:

```text
coverage: seen 36 / total 36, complete=true
static index: indexed 3/3 paginated URLs
```

Rows were full-length, including charger titles well over the old 160-character cap. The agent returned 12 full-length charger names, min `8.99`, max `35.99`.

The failure is therefore not truncation or missing rows. It is the semantic boundary of “chargers”:

- included wall chargers, wireless charging pads/stands, and multi-port chargers;
- excluded or included boundary products such as power banks, charging cables, power strips, and wireless charger objects according to the agent's own implicit product-category judgment.

The exact mismatch cannot be inferred from the score alone, but because all candidate rows and exact titles were present, the only remaining failure locus is row inclusion/exclusion. This is a clean binder-oracle case.

Cost fell from **219,874 to 71,293 input tokens** because one complete static read replaced manual exploration.

### `wa-282`: decisive row is visible; semantic inclusion/exclusion is unchanged

Round-6 rows include both of the important examples:

```text
Nike womens Benassi Just Do It | 27.60 USD
Nike Owaysis Mens Slide Casual Sandal Ct5545-002 Size 6 Black/Black-Black | 73.99 USD
```

The agent omitted the Benassi row and included the Owaysis row, returning min `36.86` rather than the scorer-visible min `27.60` implied by the Benassi row. The ledger documents the same substitution; max `90.65` and the count of nine names were already right. This is not a coverage or truncation failure.

The agent over-weighted the literal word “slide” in the title and under-weighted the product type of Benassi sandals/slippers. Exact titles and prices are short and fully visible. This is one of the clearest remaining schema/evidence-binding failures.

### `wa-386`: typed rating evidence is present; representation choice is wrong

Round 6 exposes the UGREEN row as typed data:

```json
{"value": 3.25, "scale": 5, "percent": 65}
```

The agent still answered:

```json
[3.25]
```

The ledger's scorer-visible expected representation is percent `65`. Round 6 has therefore removed the tool-type gap. The residual is output-schema/evidence binding: which representation of a rating does this task expect? This is small and rule-like, but it belongs with answer normalization rather than extraction.

## 5. Regression diagnosis

### `wa-387`: run-to-run duplicate-handling variance, not a Round-6 evidence regression

Task: reviewers who gave 4 or 5 stars for EYZUTAK phone cases.

Baseline path:

- initial `find EYZUTAK` returned noisy `near_matches`;
- the agent eventually opened the product and read 12 complete reviews;
- the rows contained two identical Bethany Robertson review rows;
- the agent deduplicated them and answered six distinct names;
- official score: pass.

Round-6 path:

- initial `find EYZUTAK` returned `absent`, so the route through search differed;
- the agent eventually opened the product and read the same 12 complete reviews;
- the same two identical Bethany Robertson rows were present;
- the agent returned `Bethany Robertson` twice;
- official score: fail.

The decisive response did not materially change: both runs showed the duplicated rows. The regression is the agent's choice about whether the answer should contain distinct reviewer names or row occurrences. Round 6's explicit policy of not silently deduplicating source data makes the duplication visible, but Round 6 did not create it. The correct product fix is not silent deletion. It is provenance-aware representation: stable row key, occurrence index, exact raw author, normalized display author, and duplicate-group metadata.

### `wa-708`: date-interpretation variance, not the admin navigation scorer artifact

Task: show the tax report “for this year,” with the prompt stating that today is March 15, 2023.

Baseline:

```text
From = 01/01/2023
To   = 03/15/2023
final report URL contains to=03/15/2023
```

It passed.

Round 6:

```text
From = 01/01/2023
To   = 12/31/2023
final report URL contains to=12/31/2023
```

The Round-6 agent explicitly typed `12/31/2023`; this was not a control targeting or extraction failure. Both runs were under the admin report path, and the current evaluator configuration includes the admin base path; the baseline pass confirms that the old admin-base-path mismatch does not explain this regression. The regression is ordinary agent variance in interpreting “this year”: year-to-date versus calendar year. The prompt's explicit current date makes year-to-date the benchmark-consistent reading.

## 6. Notes on the remaining navigation artifacts

### `wa-301` and `wa-302`

In both baseline and Round 6 the network sequence is the same shape:

```text
/sales/order/history/
/sales/order/history/?p=2
/sales/order/history/?p=3
/sales/order/history/?p=4
```

The final URL is page 4 because traversal moves the browser. The ledger's counterfactual already showed that duplicating the base history event at the end flips both tasks to pass. Round 6 did not address this because static population indexing is not applied to this order-history traversal path. This remains a scorer/event-selection artifact, with a tool-side scorer-compat mitigation available: non-mutating traversal or restore/reissue the base page after complete traversal.

### `wa-324`, `wa-325`, `wa-327`

Round-6 final URLs remain the functional route form, for example:

```text
/catalogsearch/result/?q=chairs&product_list_order=price&product_list_dir=asc
```

rather than the strict `/catalogsearch/result/index/` form. These remain the catalog-route artifact family documented in the ledger.

### `wa-319`: negative evidence mishandled as a zero-valued successful refund

This is not a navigation artifact. Round-6 order-history traversal returned all 37 orders with complete coverage. No canceled April 2022 order was present, so the evidence supported a negative outcome. The agent instead returned `SUCCESS` with `[0]`. As in the baseline, the failure is evidence-sufficiency/status arbitration: zero is a calculable refund only if a qualifying canceled order exists; it is not the correct terminal status when the population is empty.

### `wa-328`: no longer the same simple route artifact

The Round-6 network trace ends with the strict route form:

```text
/catalogsearch/result/index/?q=iphone%2012%20phone%20case&product_list_order=price
```

Unlike the baseline URL, it does not include `product_list_dir=asc`; the agent also declared `NOT_FOUND_ERROR` because the visible results were unrelated high-priced items and did not appear correctly sorted. Therefore the original “wrong route only” explanation is insufficient in Round 6.

This is best treated as a mixed benchmark/agent failure:

- benchmark strictness/ambiguity: the scorer cares about a exact search URL even when Magento's result contents are semantically broken;
- agent reasoning: the agent omitted the ascending-direction parameter and then declared not-found despite having produced a close or possibly matching navigation state.

It should not be used as clean evidence for either extraction or binding headroom.

## 7. Token and size impact

### Aggregate

Across all 75 Haiku tasks:

| metric | baseline | Round 6 | delta |
|---|---:|---:|---:|
| reported input tokens | 15,643,425 | 15,102,718 | **-540,707 (-3.46%)** |
| cache-read tokens | 13,771,107 | 13,341,970 | -429,137 |
| cache-creation tokens | 1,870,798 | 1,759,256 | -111,542 |
| output tokens | 174,299 | 156,200 | **-18,099 (-10.38%)** |
| tool calls | 830 | 786 | **-44 (-5.30%)** |
| tool-output characters | 2,040,993 | 2,018,092 | **-22,901 (-1.12%)** |
| model-visible characters | 2,347,710 | 2,194,546 | **-153,164 (-6.52%)** |

Lossless reads did **not** make the benchmark broadly more expensive. Payloads are larger for the same row, but fewer dead-end extraction loops usually offset that. Input tokens are cumulative conversational exposure, not just response size: a large read early or in the middle of a trace is re-carried through subsequent model calls. Consequently token movement is often path-dominated rather than payload-dominated.

### Largest increases

| task | input-token delta | calls | tool chars | cause |
|---|---:|---:|---:|---|
| `wa-243` | **+702,833** | 22→32 | 40,925→122,587 | More admin-review grid querying and filtering. The grid still ends in partial/lost-next states; the agent tried SQL, visible reads, keyword filtering, page-size changes, and customer lookup. Not caused by long review bodies: row lengths here are short. |
| `wa-328` | **+362,044** | 8→22 | 19,092→50,134 | Failed navigation verification loop. The agent distrusted noisy search results, re-entered queries, manipulated sorting, and reread rows. Longer lossless titles add some cost, but path length dominates. |
| `wa-214` | **+330,136** | 11→23 | 21,614→45,445 | Extra product-grid detour and repeated review/customer navigation before reaching the same correct answer. |
| `wa-244` | **+212,736** | 32→39 | 61,346→62,280 | Similar total payload but more customer/review identity-resolution steps. This illustrates that input tokens can rise without tool-character growth. |
| `wa-147` | **+200,578** | 55→38 | 118,592→89,536 | Fewer and smaller outputs, but many full order-detail reads are re-carried through a long iterative trace. Compound detail reads remain missing. |
| `wa-281` | **+54,095** | 8→8 | 32,296→55,598 | Large catalog populations/full titles. This is the clearest direct lossless-payload increase among the target tasks. |

### Largest decreases

| task | input-token delta | calls | explanation |
|---|---:|---:|---|
| `wa-148` | **-543,670** | 20→9 | Exact order-item option extraction ended the old product-page/radio exploration loop. |
| `wa-24` | **-281,571** | 20→10 | Two-review collection exists; no repeated unknown-collection/find probing. |
| `wa-323` | **-259,575** | 16→11 | Structured order totals replaced searches for shipping/grand total. |
| `wa-291` | **-242,457** | 20→14 | Fewer snapshots/actions and less repeated verification, even though raw tool characters rose. |
| `wa-288` | **-217,917** | 14→7 | Fewer admin grid reads and less manual navigation. |
| `wa-149` | **-216,794** | 19→11 | Exact variant evidence available directly in order rows. |
| `wa-280` | **-148,581** | 10→5 | One complete static catalog read replaced broad manual exploration. |
| `wa-146` | **-133,609** | 18→10 | Less product-page hunting after order-item extraction. |

The size impact is therefore favorable overall, but two targeted improvements remain important: compound detail reads for order exploration and aggregate/server-side querying for very large catalog populations.

## 8. Updated failure classification

Primary classification of the 19 Round-6 Haiku failures:

| category | count | tasks | notes |
|---|---:|---|---|
| tool gap, rule-fixable | **1** | `wa-279` | Static population incomplete; exact-population access still insufficient for this broad query. Secondary binding issue. |
| small-model job | **6** | `wa-21`, `wa-280`, `wa-282`; `wa-146`, `wa-148`, `wa-386` | First three are core schema/evidence binding. Last three are smaller answer-normalization/output-shape jobs. No remaining pure structure-recovery failure. |
| agent reasoning | **5** | `wa-24`, `wa-319`, `wa-328`, `wa-387`, `wa-708` | Negative-status choice, duplicate-row answer construction, date interpretation, and navigation confidence. `wa-328` is mixed with scorer strictness. |
| scorer/benchmark artifact | **7** | `wa-147`, `wa-26`, `wa-301`, `wa-302`, `wa-324`, `wa-325`, `wa-327` | Catalog/order navigation artifacts plus two newly clarified exactness/ambiguity artifacts: duplicated source author in `wa-26` and ambiguous frame referent in `wa-147`. |

Sensitivity:

- If `wa-328` is kept in the original catalog-artifact bucket, scorer/benchmark artifacts become 8 and agent reasoning becomes 4.
- If exact duplicated-source cleanup in `wa-26` is treated purely as agent over-normalization rather than benchmark exactness noise, agent reasoning becomes 6 and artifacts become 6.
- The robust conclusion does not depend on those boundary choices: extraction/structure recovery is no longer the dominant residual.

Change versus the ledger:

| measure | ledger baseline, Haiku | Round 6, primary classification |
|---|---:|---:|
| official failures | 20 | 19 |
| scorer/benchmark artifacts | 6 (`wa-301`, `wa-302`, `wa-324`, `wa-325`, `wa-327`, `wa-328`) | 7 (`wa-147`, `wa-26`, `wa-301`, `wa-302`, `wa-324`, `wa-325`, `wa-327`) |
| non-artifact failures | 14 | 12 |

The artifact count does not mean the benchmark tail became worse. It reflects re-diagnosis after lossless extraction: `wa-147` and `wa-26` moved out of the supposed model-headroom bucket because the traces now expose referent ambiguity/source-exactness noise, while `wa-328` moved partly out of the pure route-artifact bucket because the strict route did appear in the Round-6 network tail.

1. The ledger treated `wa-146`–`wa-149`, `wa-24`, `wa-26`, and `wa-323` as heavily extraction-confounded. Round 6 removed that confound. `wa-149` and `wa-323` now pass; `wa-24` and `wa-26` fail for status/exactness reasons rather than absent text.
2. The ledger estimated up to 12 genuine failed attempts potentially preventable by schema/evidence binding. After Round 6, the clean Haiku core is much smaller: `wa-21`, `wa-280`, and `wa-282`, with `wa-279` still confounded by coverage and `wa-281` already passing. This is exactly why an oracle gate is needed before committing to a model.
3. Structure recovery has no clean remaining target in the Haiku r6 failures. The still-failing order tasks are output normalization or ambiguity, not missing DOM structure.
4. The old admin-navigation artifact is no longer part of the Haiku baseline comparison after the evaluator configuration correction. `wa-708` is now a genuine agent date-choice failure, while `wa-704`–`wa-706` pass in the current official baseline.

## 9. Recommended next step

### Decision

**Proceed to the Gate-2 schema/evidence binder oracle. Do not train a learned binder yet.**

Round 6 has now supplied most of the rule-only pre-baseline required by the ledger: lossless rows, detail structures, stable identity, typed values, cleaner find, and substantial population access. The cleanest remaining genuine failures are not solved by more extraction:

- `wa-21`: review aspect paraphrase and polarity;
- `wa-280`: charger product-type inclusion/exclusion;
- `wa-282`: slide-slipper product-type inclusion/exclusion;
- `wa-279`: product capability/category binding once coverage is made complete.

These are precisely the measurements Gate 2 was designed to make. Continuing to add site-specific extraction rules now would have diminishing returns and would further confound whether a model job exists.

### Bounded rule prerequisites before the oracle

Only these rule fixes should precede or accompany the oracle, because they remove remaining measurement confounds rather than substituting for binding:

1. **Exact-population completion / query pushdown for catalog reads.** Raise or work around the 250-page static-index ceiling for gate tasks, or provide server-side filtering over the complete indexed population. Report `complete:false` as a hard insufficiency signal for exact-population questions unless the caller explicitly overrides.
2. **Structured dimension and variant preservation.** Parse simple dimensions such as `16"x24"` into width/height/unit values while preserving the exact source variant string. Do not collapse `Mist 16*24` to `Mist`.
3. **Duplicate provenance without silent dedupe.** For repeated rows/authors expose `raw`, normalized display form, occurrence count/index, duplicate-group id, and stable row key. This supports both `wa-26` exact-source fidelity and `wa-387` distinct-reviewer reasoning.
4. **Terminal status/data coherence checks.** A retrieval `SUCCESS` with null/empty retrieved data should be rejected, corrected, or at least surfaced as inconsistent before `done` is accepted. This directly targets `wa-24` and `wa-319`.
5. **Compound detail read.** Implement the deferred rank-7 bounded helper: open N detail links and read a specified collection from each in one call. This is primarily a cost/latency fix for `wa-147`-style order exploration, not a correctness prerequisite.
6. **Scorer-compat navigation handling, tracked separately.** Non-mutating order-history traversal or restoration of the base page would address `wa-301`/`wa-302`; canonical catalog-route handling would address the remaining strict-route artifacts. Treat these as benchmark-compatibility work, not model headroom.

### Required binder interface

A binder inside the tool cannot infer the user's goal from a collection name and row batch alone. Add both levels of context:

1. **Session context** at open/session creation:

```json
{
  "goal": "full natural-language task objective",
  "output_schema": "required JSON keys/types/units/status conventions",
  "current_date": "task-supplied date, when present"
}
```

2. **Per-call local intent** on `read_rows` and `find`, or a separate helper:

```json
bind({
  "collection": "C1",
  "goal": "Oral-B brush heads designed for children",
  "subgoal": "select exact rows for names/min/max",
  "output_schema": {"names": "full exact titles", "min": "number", "max": "number"},
  "rows": "batch or ref range"
})
```

`session_context` alone is insufficient because one session may contain several subgoals. Per-call `goal` alone is easy for the host agent to omit or phrase inconsistently. The recommended product interface is therefore session context plus optional per-call override.

The binder output must be evidence operations, never the final answer:

```json
{
  "required_columns": ["Title", "Price"],
  "include": [{"row_key": "...", "reason": "genuine Oral-B kids replacement head"}],
  "exclude": [{"row_key": "...", "reason": "generic compatible replacement, not Oral-B"}],
  "population": {"complete": false, "required": true, "sufficient": false},
  "output_shape": {"names": "exact full source titles", "min": "number", "max": "number"},
  "confidence": 0.0,
  "abstain": true
}
```

For reviews, use row-level aspect verdicts:

```json
{
  "row_key": "review_...",
  "aspect": "ear cups small",
  "relevant": true,
  "polarity": "affirmed",
  "evidence_span": "for adult sized ears they are way too small",
  "author_raw": "Michelle DavisMichelle Davis",
  "author_display": "Michelle Davis",
  "confidence": 1.0
}
```

### Gate design and criteria

Use the existing ledger split, updated for Round-6 findings:

- catalog smoke: `wa-279`;
- catalog held-out: `wa-280`, `wa-281`, `wa-282`;
- review smoke: `wa-21`;
- review positive held-out: `wa-26`;
- review negative/control: `wa-24` plus passing siblings `wa-22`, `wa-23`, `wa-25`;
- negative controls outside the family where the binder should abstain.

The manually correct oracle may filter/rank rows and expose evidence spans, but must not emit final names, prices, or statuses. For `wa-26`, the oracle must be tested for exact-source author fidelity, because aspect recognition is no longer the failing part. For `wa-147`, do not include it as a positive binder headroom example; it is an ambiguity control.

Pass criteria from the ledger remain appropriate, with Round 6 as the new baseline:

- 3/3 held-out catalog tasks `wa-280`–`wa-282` pass with exact full titles and no extra/missing rows;
- `wa-26` passes while `wa-24` remains correctly negative and `wa-22`/`wa-23`/`wa-25` do not regress;
- median calls fall at least 30% versus the Round-6 baseline on affected tasks;
- median tool-output tokens fall at least 25%;
- negative controls show abstention/no regression.

If the oracle does not meet those criteria, a learned binder is not justified. If it does meet them, the next investment should be synthetic row-relevance/aspect data and an encoder-scale binder, not more site-specific extraction patches.

## 10. Bottom line

Round 6 successfully converted the dominant residual from “the evidence is missing or truncated” to “the agent must bind, normalize, and arbitrate evidence exactly.” That is progress. It also means the next high-level decision is no longer speculative: run the binder oracle gate. The strongest immediate engineering work is narrow and interfaces-oriented: complete exact-population access, preserve exact/provenance-aware values, enforce terminal-status coherence, and pass goal/output-schema context into evidence operations.
