# Residual gap ledger: WebArena teacher traces

Date: 2026-12-06  
Branch: `exp/model-uniqueness`  
Evidence: `runs/webarena/teacher/` dev-only traces. The WebArena test split was not inspected.

## 1. Executive summary

At the cutoff there were **91 completed attempts**: **75 Claude Haiku** (`claude-haiku-5-5`) and **16 Codex/Luna** (`gpt-5.6-luna`). The Luna driver was still active; `scores.jsonl` had been deleted for regeneration, so the 16 completed Luna attempts were scored offline with the official evaluator. One further Luna attempt was pending but had no completed trace.

Headline official scores:

| agent | completed | official pass | official fail | notes |
|---|---:|---:|---:|---|
| Haiku | 75 | 49 | 26 | `scores-haiku.jsonl` agreed with offline scoring |
| Luna | 16 | 1 | 15 | completed subset only; the only pass was `wa-323` |

The raw failure count overstates the residual product gap. **15 of the 41 failed attempts are scorer/harness artifacts**, not evidence of a missing small-model capability:

- 7 admin-navigation artifact attempts: six Haiku tasks (`wa-157`, `wa-704`–`wa-708`) plus Luna's repeat of `wa-157`. The agents used the correct application URLs, but the analysis evaluator configuration stripped the admin base path.
- 4 catalog-navigation artifact attempts, all Haiku (`wa-324`, `wa-325`, `wa-327`, `wa-328`). The agents used the functional Magento search route; the gold expects the stricter `/catalogsearch/result/index/` route. Two also contain accidental leading/trailing whitespace in the gold query parameter.
- 4 order-history navigation artifact attempts: Haiku and Luna on `wa-301`/`wa-302`. The agents reached the required base page and then paginated; the evaluator appears to test only the final matching network event, so traversal away from page 1 hides the earlier arrival.

After removing those artifacts, the real residual is **26 failed attempts across 14 unique tasks**. The dominant cause is not visual-state recognition or control ranking. It is **lossy/incomplete structured evidence extraction**:

1. order item option values and long product names are truncated at 160 characters;
2. review extraction is inconsistent: large review lists can become rows, but long review bodies are truncated at about 500 characters and the two-review list in `wa-24` never became a usable `Customer Reviews` collection;
3. order detail totals/shipping are not exposed as a queryable collection;
4. catalog populations are huge and noisy, while exact titles are truncated.

These caps are implementation artifacts, not inevitable compression: the DOM extractor clips table cells to 160 UTF-16 units and review/content-like card fields to 500 units.

The highest-impact intervention is therefore **better structured extraction**, but that is mostly a rule/tool program on this benchmark, not yet evidence for a model. The best **model-shaped** candidate is a **schema/evidence binder**: map goal constraints and aspects to the right collection, filters, row inclusion/exclusion, and exact output fields. It covers both catalog retrieval (`wa-279`–`wa-282`) and review aspect matching (`wa-21`, `wa-26`). This job is currently confounded by lossless-text and population-coverage bugs, so those rule fixes must be baselined first.

**Structure recovery** remains the second model candidate. It has larger theoretical impact because missing structure is upstream of many failures, but deterministic Magento extractors may capture most immediate value. A structure model is justified only if an oracle gate proves the value and rules do not generalize beyond site-specific markup.

There is **no positive evidence in these traces for prioritizing a visual state reader or a change summariser** as the first model. Radio checked/selected state already appears when extracted, and act receipts already contain change/readback information.

## 2. Method and scoring caveats

Evidence used:

- `runs/webarena/teacher/runs.jsonl` and per-run metadata;
- `*.server.jsonl` call/result logs;
- `*.agent.jsonl` transcripts;
- `tasks.yaml` metadata;
- official evaluator outputs recomputed offline from completed traces and network logs.

For Luna traces, some agent-side tool calls timed out before reaching the MCP server. Call evidence therefore matched server-recorded result lengths to full agent payloads rather than assuming one-to-one positional alignment; this matters for the exact call numbers quoted below.

No Docker site, benchmark driver, agent CLI, paid model API, Chrome instance, or test-split data was used for this analysis.

### Counterfactual scoring checks

These checks used temporary copies of network logs or evaluator configuration; no repository code or benchmark state was changed.

| artifact | counterfactual result | interpretation |
|---|---|---|
| Admin base path | Keeping the admin base path in evaluator config flipped `wa-157` and `wa-704` from fail to pass. | Harness/config artifact. The other four report tasks share the same `/admin/reports/...` mismatch shape. |
| Search route alias | Rewriting `/catalogsearch/result/?` to `/catalogsearch/result/index/?` in a copy of the network log flipped `wa-324` and `wa-328` to pass. | Strict route artifact. `wa-325`/`wa-327` still failed because gold query strings contain accidental trailing/leading spaces. |
| Order-history pagination | Appending a duplicate final base `/sales/order/history/` event in a copy of the network log flipped both `wa-301` and `wa-302` to pass. | Event-selection artifact; the agents did reach the required page before traversal. |

These tasks should not be counted as model headroom. If benchmark score is a product target, handle them as scorer-compatibility work, separately from user-value work.

## 3. Component labels used below

| label | meaning |
|---|---|
| `BENCH` | scorer/harness artifact, not a genuine product failure |
| `T-EXTRACT` | tool extraction/structure rule or bug |
| `T-ID` | collection identity, ref stability, or recovery rule |
| `T-FIND` | lexical find quality/ranking rule |
| `T-TYPE` | typed/normalized representation rule |
| `T-COVERAGE` | population coverage/indexing/query-access rule |
| `A-REASON` | frontier-agent reasoning, calculation, or status-choice error |
| `M-STRUCT` | candidate model job: structure recovery |
| `M-BIND` | candidate model job: schema/evidence binding |
| `M-ANSWER` | candidate model job: evidence sufficiency and answer normalization |

## 4. Failure ledger: every failed completed attempt

### 4.1 Scorer/harness artifacts

| attempt(s) | root cause | component | evidence and prevention |
|---|---|---|---|
| Haiku `wa-157`; Luna `wa-157` | Actual URL contained the admin path component; expected placeholder expansion omitted it. | `BENCH` | Network evaluator mismatch. Keeping the admin base path in config made Haiku `wa-157` pass. No tool/model change is justified by this evidence. |
| Haiku `wa-301`, `wa-302`; Luna `wa-301`, `wa-302` | Agents reached order history, then traversal moved the final network event to `?p=2`, `?p=3`, or `?p=4`. | `BENCH` | Haiku traces show base arrival before traversal. Appending a duplicate final base-history event in a copied network log made both Haiku tasks pass. Luna `wa-301` additionally made a wrong negative conclusion after seeing only recent orders, but the official failure mechanism is still the same network-event artifact. |
| Haiku `wa-324`, `wa-325`, `wa-327`, `wa-328` | Functional route `/catalogsearch/result/` did not match strict gold path `/catalogsearch/result/index/`; two gold queries also include stray whitespace. | `BENCH` | Rewriting only the path made `wa-324` and `wa-328` pass. `wa-325` and `wa-327` remained failing because gold expected `q='mouth night guard '` or `q=' iphone 12 phone case'`. |
| Haiku `wa-704`, `wa-705`, `wa-706`, `wa-707`, `wa-708` | Same admin base-path mismatch; report date/filter parameters otherwise matched after normalization in inspected examples. | `BENCH` | Keeping the admin base path in config made `wa-704` pass. These tasks also show unnecessary verification reads, but the official failure is not a model gap. |

### 4.2 Genuine residual failures

| attempt | root cause | component that would prevent it | specific evidence |
|---|---|---|---|
| Haiku `wa-146` | The agent found the correct poster size numerically but returned bare `16`/`24`; the evaluator requires unit-bearing inch strings. Long order-row/product text is truncated, making exact variant evidence harder to preserve. | Primary `T-EXTRACT` + `T-TYPE`; secondary `M-ANSWER` | Haiku C6/C8 `Items Ordered` rows are truncated at long product titles. C11 did expose radio labels such as `Mist 16*24`; final answer was `{'width':'16','height':'24'}` while gold regex requires an inch unit. |
| Luna `wa-146` | Same answer-normalization and evidence-preservation failure. | `T-EXTRACT` + `T-TYPE`; secondary `M-ANSWER` | Same official normalized mismatch: correct numeric dimensions but no units. |
| Haiku `wa-147` | Wrong width (`18` rather than `16`) plus missing units. Long titles/variant text are truncated, so the purchased variant is not reliably recoverable. | `T-EXTRACT`; partially `M-STRUCT` if generic structure inference is needed | Haiku inspected many order-detail pages in repeated open/read loops; rows such as long product names end before the decisive size/variant suffix. Final normalized answer was width `18`, height `24`; gold expects unit-bearing `16`/`24`. |
| Luna `wa-147` | Same wrong variant/value failure. | `T-EXTRACT`; partially `M-STRUCT` | Same official actual values as Haiku despite much higher token spend. |
| Haiku `wa-148` | Purchased configured option was not exposed. The order item text ended around `Color`, while product-page radios merely listed all purchasable options. Agent answered `NOT_FOUND`. | `T-EXTRACT`; `M-STRUCT` for cross-site generalization | Haiku C8 `Items Ordered` row was truncated at the decisive `Color` suffix. C11/C13 product-page controls listed variants such as `Lake view 16*24` and `Mist 16*24` with `checked=false`, but none represented the historical purchase. Gold is `Mist 16*24`. |
| Luna `wa-148` | Same missing configured purchase option; agent guessed `Colorful`. | `T-EXTRACT`; `M-STRUCT` | Luna also saw only the radio list/current unselected state, not the purchased option. Final answer `Colorful` did not match gold `Mist 16*24`. |
| Haiku `wa-149` | Exact color variant was truncated. | `T-EXTRACT` | Haiku C8 row ended with `Color G`; gold is `Green-vines`, while both agents inferred only `Green`. |
| Luna `wa-149` | Same exact-variant truncation. | `T-EXTRACT` | Same official mismatch: actual `Green`, expected `Green-vines`. |
| Haiku `wa-21` | Mixed evidence loss and semantic row filtering. The reviews did become a typed collection, but long bodies were truncated at 500 characters; at least one gold match was not visible in the exposed prefix, and the agent also applied too strict a match to visible near-matches. | `T-EXTRACT` prerequisite + `M-BIND` | C8 exposed `Customer Reviews[Title,Rating,Author,Date,Content]`; C9 read all 12 rows. Visible rows included Catso (`very small ears`) and Anglebert (`NOT over the ear cups`), but the final answer contained only `Dibbins`; gold also required `Catso`, `Anglebert Dinkherhump`, and `Michelle Davis`. Several content cells end exactly at 500 characters. |
| Luna `wa-21` | Same mixed truncation plus semantic row-filtering failure. | `T-EXTRACT` prerequisite + `M-BIND` | Luna C9 likewise read all 12 typed review rows, then C10 returned only `Dibbins`. The evidence was present for some gold reviewers but truncated/semantically diffuse for others. |
| Haiku `wa-24` | The small two-review list never became a usable typed review collection, so the agent could not prove the negative and returned `UNKNOWN_ERROR` rather than `NOT_FOUND_ERROR`. | `T-EXTRACT`/`T-ID`; `M-STRUCT` only if generic markup recovery is needed | After clicking Reviews, C9 showed `Reviews 2(selected=True,expanded=True)` but no `Customer Reviews` collection. Probes for `unfair`, `expensive`, and `Review by` mostly returned irrelevant navigation/form matches. Gold expects `NOT_FOUND_ERROR`. |
| Luna `wa-24` | Same small-list extraction/identity failure; the agent exhausted itself and produced no parseable final answer. | `T-EXTRACT`/`T-ID`; `M-STRUCT` only if generic markup recovery is needed | Luna C10 clicked Reviews; C13 snapshot confirms `Reviews 2(selected=True,expanded=True)`, yet C14–C23 searches for reviewer/price/value terms produced near-match navigation/footer noise, not review rows. C35 `read_rows(collection='Customer Reviews')` returned `unknown_collection`. It used 57 calls and about 99.6k tool-output characters. |
| Haiku `wa-26` | The reviews were visible as rows, but the exposed 500-character prefixes did not contain the decisive customer-service evidence; the agent incorrectly concluded no matching reviews. | `T-EXTRACT` prerequisite + `M-BIND` after full text is available | C7 exposed 10 rows including authors `Bob in Vegas` and `RemyRRemyR`; C9 traversed all 12. Their content cells end at about 500 characters, and the exposed prefixes contain no customer-service mention; the decisive evidence was either beyond the cap or required inference. C10 returned `NOT_FOUND_ERROR`; gold reviewers were `RemyRRemyR` and `Bob in Vegas`. |
| Luna `wa-26` | Same truncated-evidence problem plus overconfident wrong semantic selection. | `T-EXTRACT` prerequisite + `M-BIND` | Luna C5 read all 12 review rows with content cells capped at about 500 characters and no visible customer-service mention in the gold rows’ exposed prefixes, then returned `Jennifer Healy Keintz`, not either gold reviewer. |
| Haiku `wa-279` | Catalog search produced a noisy 5,578-item population; traversal was incomplete and exact inclusion/exclusion of Sony Bluetooth headphones was not solved. | `T-COVERAGE` prerequisite + `M-BIND` | C2 search collection reported total 5,578. C3 saw 60 rows in 5 pages and C4 240 rows in 20 pages, both incomplete. Gold has 12 names, min `18.99`, max `406`; Haiku returned only 6 names, min `33.39`, max `247.99`. |
| Luna `wa-279` | Closer but still not exact: over/inclusive row selection plus truncation/exact-title mismatch. | `T-EXTRACT` + `M-BIND` | Corrected trace alignment shows C12 read 12 visible rows and C21 read 36 rows after increasing page size; final answer had correct extrema `18.99`/`406` but 13 names rather than 12, including an extra WI-1000XM2 model and a truncated/mismatched long Kratos bundle title. |
| Haiku `wa-280` | Exact titles required by gold are longer than the 160-character row cap; the broad query was noisy while the narrower `anker` query mixed chargers with other Anker products. | `T-EXTRACT` prerequisite + `M-BIND` | C3 rows are visibly cut at exactly 160 characters, e.g. the first Anker charger title ends at `iPad P`; gold titles are up to about 210 characters. Even correct product choices cannot string-match when emitted from these truncated rows. C7 complete `anker` population had 36 rows but included mice, power banks, cables, and chargers. |
| Luna `wa-280` | Same exact-title truncation plus result-set failure. | `T-EXTRACT` + `M-BIND` | Corrected trace alignment shows C13 read 240 rows over 20 partial pages, with rows still capped at 160 characters. Luna returned 17 truncated names; gold has 12 full-length names. |
| Haiku `wa-281` | Brand/product/audience constraints were not bound tightly enough; a generic compatible brush-head multipack was included with the two genuine Oral-B kids products, corrupting both names and maximum price. | `M-BIND`, after coverage/text rules | C5 read 60 rows. Gold is exactly two names with min `12.99`, max `14.98`; Haiku found both gold rows but added `Kids Toothbrush Replacement Heads for Oral B Kids...16 pack`, making max `18.99`. This is the clearest semantic row-relevance exclusion case. |
| Luna `wa-281` | Same semantic inclusion/exclusion failure. | `M-BIND` | Corrected trace alignment shows Luna reached the correct Oral-B kids search collection and still returned the same two gold rows plus the same generic compatible 16-pack, max `18.99` rather than `14.98`. |
| Haiku `wa-282` | Exact-population construction failed even though titles here are short: one gold slide was missed and one non-gold slide was added. | `M-BIND`/`T-COVERAGE` | Gold has 9 names, min `27.60`, max `90.65`. Haiku returned 9 names but substituted `Nike Owaysis...` for gold `Nike womens Benassi Just Do It`, so min was `36.86`. C4 read only 12 visible rows for one query, then the agent manually refined rather than proving exact population coverage. |
| Luna `wa-282` | Same exact-population failure despite complete broad-brand coverage. | `M-BIND` | Corrected trace alignment shows C13 read all 193 Nike rows completely; the answer still made the same substitution (`Nike Owaysis...` for `Nike womens Benassi Just Do It`) and min `36.86`. This is strong evidence for semantic row inclusion/exclusion rather than truncation. |
| Haiku `wa-319` | Agent returned success with `[0]` even though no qualifying canceled April 2022 orders existed; gold expects `NOT_FOUND_ERROR`. | `A-REASON`; possibly `M-ANSWER` | C3 returned complete coverage of all 37 orders with `answerability.definitive=true`; C4 immediately answered `[0]`. Evidence access was not the bottleneck. |
| Luna `wa-319` | Same negative-status semantics error. | `A-REASON`; possibly `M-ANSWER` | C6 returned all 37 orders with complete coverage; C7 answered `[0]` rather than `NOT_FOUND_ERROR`. |
| Haiku `wa-323` | Multi-step refund calculation was wrong. Order-level totals were present in the orders table, but shipping/fee breakdown was missing from order-detail extraction; the agent then used an incorrect derivation. | Mixed `T-EXTRACT` + `A-REASON` | C3 showed complete orders coverage, including canceled March orders 173 total `206.59` and 160 total `115.18`. C7/C9/C13 searches for Shipping/Grand Total produced irrelevant near matches; C12 `Order Totals` was an unknown collection. Final answer `77.9`; gold `264.49`. |
| Haiku `wa-386` | Rating scale/unit mismatch. Tool rows expose a 3.25/5-style value, while gold expects the percent representation `65`. | `T-TYPE`; small possible `M-ANSWER` | Official actual `3.25`, expected `65`. This is canonical representation/normalization, not missing evidence. |

Luna `wa-323` is the one completed Luna pass. It is useful comparative evidence: with the same tool, Luna read the complete orders table, inspected two order detail pages, and returned `264.49` in 12 calls. Thus `wa-323` is not a pure extraction impossibility; it is a mixed evidence-plus-calculation task.

## 5. Waste ledger for winning attempts

### 5.1 Aggregate

There were 50 officially passing attempts in the completed set: 49 Haiku plus Luna `wa-323`. They made 507 tool calls and returned about **314k estimated output tokens** (server result characters divided by four; this is a rough tokenizer-independent estimate).

Two waste estimates are reported:

| estimate | calls | estimated output tokens | share of winner calls | share of winner output tokens |
|---|---:|---:|---:|---:|
| Conservative/hard waste | 84 | 32,174 | 16.6% | 10.2% |
| Heuristic upper bound | 99 | 46,739 | 19.5% | 14.9% |

The conservative count includes only tool errors, dead `find` calls with `near_matches`/`no_matches`, and exact duplicate reads. The upper bound additionally counts broad re-snapshots immediately after an open/act receipt. Those are plausible but not certain waste, because sometimes the agent genuinely needs a larger or differently scoped view.

These output-token savings are not the whole cost. Winner input tokens are large because frontier agents resubmit conversation history and tool outputs. Haiku winners had median **111k input tokens**, **8 calls**, and **20.5k tool-output characters**; Luna `wa-323` used **425k input tokens**, 12 calls, and 38.7k tool-output characters. Reducing unnecessary tool output can therefore have an amplified input-token effect, but the exact multiplier must be measured in a controlled rerun.

### 5.2 Waste classes

| waste class | count in winners | conservative token estimate included? | primary prevention | evidence |
|---|---:|---|---|---|
| Dead `find` ending in `near_matches` | 47 | yes | `T-FIND` rule first; semantic evidence ranking only if rules fail | `wa-119` C4 searched `Rating`; top near matches were an unrelated review row `4` and a `MARKETING` navigation item. Similar score-8 category/footer matches recur throughout the traces. |
| Tool errors | 31 | yes | mostly `T-ID` and contract/recovery rules | Winner error codes: `unknown_collection` 11, `invalid_argument` 8, `stale_ref` 3, `invalid_sql` 2, plus smaller numbers of type/root/collection/role errors. |
| Exact duplicate `read_rows` | 6 | yes | agent behavior plus stronger answerability/reuse receipts | `wa-150` C8 repeated essentially the same `Items Ordered` visible read. |
| Broad re-snapshot after an open/act receipt | 15 | upper-bound only | better action-effect receipts/diffs; possible change summariser later | `wa-123` C5 took a broad budget-600 snapshot immediately after a state-changing receipt. Some such calls are legitimate detailed inspections, so they are not counted as hard waste. |

Representative high-waste winners:

| task | calls | hard/upper waste calls | estimated waste tokens | interpretation |
|---|---:|---:|---:|---|
| `wa-387` | 21 | 7 | 4,864 | errors, dead finds, and re-snapshots in admin/grid work |
| `wa-290` | 14 | 5 | 4,410 | broad re-snapshots plus noisy find/error recovery |
| `wa-368` | 15 | 6 | 3,390 | five dead finds; lexical search misled exploration |
| `wa-244` | 32 | 8 | 3,264 | repeated stale/unknown collection and root errors |
| `wa-22` | 17 | 7 | 2,535 | invalid find arguments, unknown collection, repeated probes |

### 5.3 Specific tool-identity evidence

`wa-120` C11 is representative. The agent queried collection name `Reviews · grid 1`; the tool returned `unknown_collection` and recovery showed available handles `C1`, `C2`, etc. This failure mode appears even in successful tasks. It is a rule-side identity problem, not a small-model job:

- collection display names are unstable across navigation/revision;
- agents copy either semantic names or raw handles from earlier revisions;
- recovery output sometimes embeds the invalid SQL in the suggested replacement call, perpetuating the error.

### 5.4 Waste in losing attempts is much larger

The winner-waste numbers understate the cost of missing evidence. Failed tasks force exhaustive search:

- Haiku `wa-147`: 55 calls and about 118k tool-output characters opening order detail pages one by one.
- Luna `wa-24`: 57 calls and about 99.6k tool-output characters, mostly futile probes for review content.
- Haiku `wa-323`: repeated Shipping/Grand Total probes after complete rows were already available.

This is the important economic asymmetry: better extraction can both convert failures and remove the longest exploration loops. Winner-only waste analysis would miss that.

## 6. Ranked small-model job opportunities

Counts below count **failed attempts**, not unique tasks. There are 26 genuine non-artifact failed attempts. “Preventable” means plausible maximum if the job were perfect, not proven causal headroom. The ranking is for a *small-model opportunity*, not merely for the biggest bug; large rule-fixable gaps do not by themselves justify a model.

| rank | candidate job | failures potentially preventable | winner waste saveable | would rules get most of it? | encoder-scale CPU feasibility | training-label sources | verdict |
|---:|---|---:|---|---|---|---|---|
| 1 | **Schema/evidence binder**: map goal nouns, aspects, and constraints to collection, columns, filters, row inclusion/exclusion, required coverage, and output shape | **up to 12 of 26** after extraction fixes: catalog `wa-279`–`wa-282` (8 attempts) plus review aspect matching `wa-21`/`wa-26` (4 attempts) | Some dead finds, wrong collection reads, and duplicate verification reads; hard to quantify separately | **Partially.** Full text, catalog indexing, exact-token filters, and aspect keyword rules solve part. The residual is genuinely semantic: aspect polarity/paraphrase in reviews and exclusions such as genuine Oral-B vs generic compatible brush heads. | Feasible as a constraint extractor plus row cross-encoder/aspect classifier. Input: goal or subgoal + collection schema + bounded row batch. Output: constraint AST, row relevance/confidence, coverage requirement, abstain flag. Rows can be batched; target roughly 100–300 ms per read operation. | Dev gold answer sets joined to catalog/review rows; synthetic catalogs and reviews with controlled brands, compatibility, bundles, aspect polarity, and distractors; teacher traces for accepted/rejected rows. Never use eval/test rows. | **Best model-shaped candidate.** Do not train until lossless extraction and complete population baselines show what rules leave behind. |
| 2 | **Structure recovery / detail extraction**: recover rows, key-value facts, repeated review blocks, item options, totals from imperfect DOM/text | **11 direct attempts** (`wa-146`–`wa-149` both agents = 8, `wa-24` both = 2, Haiku `wa-323` = 1); also upstream of catalog/review truncation failures | High indirect savings in failing exploration loops; moderate winner savings | **Yes on this benchmark.** Deterministic Magento extractors would likely capture most immediate value. Model value is cross-site/generalization, not proven by WebArena alone. | Feasible as encoder/pointer/sequence tagger over compact DOM/accessibility nodes. Input: goal or schema + candidate subtree. Output: row boundaries, field labels, values, confidence. Latency budget roughly 100–300 ms per page/collection. | Synthetic DOM/page mutations; instrumented dev-site DOM captures; teacher traces for input/output pairs only if raw DOM is recaptured; existing HARs lack response bodies and are not sufficient. | **Run oracle gate first, but prefer rules initially.** Train only if generic structure recovery is needed beyond hand-written extraction. |
| 3 | **Evidence sufficiency / answer normalization / status arbitration**: decide whether evidence supports success vs not-found, preserve units, normalize rating scales | **3 net additional failures; up to 7 including overlaps** (`wa-319`, `wa-386`, dimension-unit portions of `wa-146`/`wa-147`) | Some duplicate verification reads | Mostly rules for units/ratings; model may help negative-status judgment but gold semantics are benchmark-specific. | Feasible as a small classifier/reranker over goal + compact evidence + draft answer. Should not freely generate answers; constrained normalization only. | Teacher gold statuses/answers on dev; synthetic unit and scale transformations; hand-built negative/positive evidence pairs. | Useful later, but smaller and riskier. Keep as verifier/calibrator, not answer generator. |
| 4 | **Semantic evidence find/ranker** inside `find` | no clear failure preventable where content was absent | 47 winner dead finds; part of 32k conservative hard-waste tokens | **Probably yes.** Suppressing generic low-score navigation/footer near matches, exposing no-match honestly, and improving lexical/token scoring are simpler. Prior control-ranking experiments also caution against a model here. | Feasible cross-encoder, but latency and corpus drift are concerns. | Teacher find queries with accepted/rejected refs; synthetic page text. | Do not prioritize. Fix lexical rules first; revisit only if dead finds remain. |
| 5 | **Change summariser / action-effect verifier** | none clearly attributable | upper-bound 15 broad re-snapshots plus some verification reads | Yes. Existing receipts already include URL/title/content/readback/change hints; improve deterministic diff salience first. | Feasible, but input state pairs are large and the benefit is uncertain. | Before/after snapshots in teacher traces; synthetic DOM mutations. | Defer. Evidence does not justify it as a top job. |
| 6 | **Visual state reader** | none clearly attributable | none measurable | Rules/accessibility extraction already expose checked/selected/expanded in inspected radio/tab cases. The decisive missing fact in `wa-148` was historical purchase configuration, not current visual checked state. | Feasible, but would need image/DOM fusion and labels. | Synthetic controls/accessibility trees; screenshot+DOM pairs. | **Do not prioritize.** Current evidence contradicts the hypothesis that this is the main residual. |

### Important interface constraint

A schema binder or evidence verifier cannot infer the user's goal from most current small-profile calls. `read_rows` sees a collection/query but not the task objective. The older `observe(surface, goal=...)` shape shows the right direction. Before training or even oracle-testing a binder, the tool needs a standard way for the host agent to provide:

- session goal or current subgoal;
- desired output schema/units when known;
- whether exact population, extrema, or a single entity is required.

Without that context, a model inside the tool can rank local text but cannot reliably know that “Oral-B kids” excludes a generic compatible brush head or that a rating should be returned as a percent.

## 7. Oracle-first gate designs

These are measurement designs, not implementation work performed here.

### Gate 1: structure-recovery oracle

#### Question

If the tool always exposes perfect structured detail evidence, how much do agent success and token use improve before any model is trained?

#### Oracle behavior to inject

Interpose at extraction/read time and provide perfect structured data for these classes:

1. order item rows:
   - full untruncated product title;
   - configured options as typed key/value pairs (`Color`, `Size`, `Fit Type`, etc.);
   - quantity, unit price, row subtotal;
2. product review tabs:
   - repeated review rows with reviewer, date, rating, title, full untruncated body, and pagination coverage;
   - correct extraction even for small two-review lists;
3. order detail pages:
   - `Order Totals` collection with merchandise subtotal, shipping, tax, discount, grand total;
4. catalog rows:
   - full untruncated title plus price/rating fields.

The oracle must not produce the final answer. It only changes the evidence exposed through `snapshot`/`read_rows`/`find`.

#### Implementation shape

- Add an opt-in oracle/extractor layer in the experimental harness, not as default product behavior.
- For the upper-bound measurement, deterministic site-specific extraction is acceptable. The point is not to ship the extractor; it is to measure the value of perfect outputs.
- Log `oracle_mode=on` and the exact injected fields so later model inputs/outputs match the oracle contract.
- Keep all other tool behavior constant.

#### Task split

Use only dev tasks. Because this ledger has already inspected the failures, the split is imperfect but still useful if frozen now:

- implementation/smoke tasks: `wa-146`, `wa-21`, `wa-323`;
- held-out affected tasks: `wa-147`, `wa-148`, `wa-149`, `wa-24`, `wa-26`;
- negative/regression controls: currently passing siblings `wa-150`, `wa-22`, `wa-23`, `wa-25`, `wa-320`, `wa-321`, `wa-322`.

Run Haiku first because it is cheaper and has a complete baseline. Luna can be a secondary robustness check, not the gate criterion.

#### Metrics and thresholds

Primary:

- official success on the five held-out affected tasks improves from baseline **0/5 to at least 4/5**;
- no regression on the seven negative/control tasks.

Secondary:

- median tool calls on affected tasks falls by at least **30%**;
- median tool-output tokens on affected tasks falls by at least **25%**;
- no more than **5%** input-token regression on negative/control tasks.

Interpretation:

- Pass: structure recovery has real headroom; compare a generic rule implementation and then consider an encoder-scale model for cross-site generalization.
- Marginal (2–3/5 conversions): inspect whether failures moved to agent reasoning/answer normalization; do not train yet.
- Fail (0–1/5 conversions): missing structure was not the true bottleneck; reprioritize.

### Gate 2: schema/evidence binder oracle

#### Question

If the tool perfectly understands catalog constraints, review aspects, and row relevance, how much retrieval failure remains after lossless extraction and population access are fixed?

#### Required pre-baseline

First implement and measure rule-only prerequisites:

1. full untruncated row titles;
2. complete catalog population access or server-side indexing/query pushdown;
3. deterministic constraint extraction for exact quoted strings, brand tokens, product-type tokens, price/rating extrema, and simple aspect keywords.

If those rules already solve the tasks, do not train a binder model.

#### Oracle behavior to inject

Given the task goal or subgoal, return a binding object alongside collection results:

```json
{
  "collection": "Search results / Products",
  "required_columns": ["Title", "Price"],
  "include": [{"field": "Title", "all_tokens": ["Oral-B", "kids", "brush heads"]}],
  "exclude": [{"field": "Title", "semantic": "generic compatible replacement"}],
  "population": {"complete": true, "expected_cardinality": 2},
  "output_shape": {"names": "full exact titles", "max_price": "number"}
}
```

For review rows, the same oracle shape should emit row-level aspect verdicts rather than final names, for example:

```json
{
  "row_ref": "web-1:r8:n101",
  "aspect": "ear cups small",
  "relevant": true,
  "polarity": "affirmed",
  "evidence_span": "the ear cups ... are way too small",
  "confidence": 1.0
}
```

For the oracle experiment, the binding can be manually correct per dev task. It may filter or rank rows and expose evidence spans, but must not directly write the final answer.

#### Interface prerequisite

Add one of:

- `session_context(goal=..., output_schema=...)`;
- a `goal` argument on `open`/`read_rows`/`find`;
- or a structured `bind(collection, goal)` helper.

Without this, the oracle measures an impossible product because the model cannot know the task.

#### Task split

Catalog arm:

- implementation/smoke: `wa-279`;
- held-out affected: `wa-280`, `wa-281`, `wa-282`;
- negative controls: exact-population winner tasks outside this family where the binder should abstain.

Review-aspect arm, run only after the structure/extraction baseline exposes full review bodies:

- implementation/smoke: `wa-21`;
- held-out positive: `wa-26`;
- held-out negative: `wa-24` (correct result is a not-found status after inspecting the reviews);
- regression controls: currently passing review siblings `wa-22`, `wa-23`, `wa-25`.

This is a very small sample. Treat it as a gate for whether further synthetic-task generation is justified, not as proof of broad generalization.

#### Metrics and thresholds

Primary:

- after the rule-only prerequisite baseline, oracle binding improves Haiku held-out catalog success to **3/3** on `wa-280`–`wa-282`;
- exact output titles are full-length and no extra/missing products appear;
- oracle aspect binding makes `wa-26` pass while preserving the correct negative outcome on `wa-24` and causing no regression on `wa-22`/`wa-23`/`wa-25`.

Secondary:

- median calls fall by at least **30%** versus the rule-only baseline;
- median tool-output tokens fall by at least **25%**;
- binder abstains or is ignored on negative controls with no success regression.

Decision rule:

- If rules alone already reach the same success, there is no model job here for WebArena.
- If rules remain at 0–1/3 on catalog and oracle reaches 3/3, or full-text reviews still fail and aspect oracle converts `wa-26` without breaking `wa-24`, training labels are justified, starting with synthetic catalog/review data.
- If even oracle fails, exact-population access, extraction, or answer formatting is still broken; do not train.

## 8. Tool-side rule fixes ranked by impact

These are separate from model work and should be implemented/baselined first.

| rank | rule fix | impact evidence | notes |
|---:|---|---|---|
| 1 | **Stop lossy truncation in authoritative row reads; preserve full cell/row text and configured options.** At minimum, `read_rows` must be exact even if compact snapshots remain truncated. | Directly implicated in `wa-146`–`wa-149` and `wa-279`–`wa-282`; examples include `Color G` for `Green-vines` and Anker titles cut mid-string. | Highest impact. Snapshot compression can remain, but authoritative reads need exactness or explicit lossless retrieval. |
| 2 | **Extract detail-page substructures as typed collections**: order item options, order totals/shipping/tax, review blocks/reviewer/date/full-body/rating, including small review lists. | `wa-24` and `wa-323` are direct extraction failures; `wa-21`/`wa-26` show that even when review rows exist, 500-character bodies can hide decisive evidence. Luna `wa-24` shows a selected Reviews tab with no usable review collection. | Generic structure recovery where possible, plus Magento-specific fallback rules if necessary. |
| 3 | **Stabilize collection identity and recovery.** Keep stable handles across revisions, bind semantic names to immutable collection IDs, and make recovery suggestions actually valid. | `unknown_collection` was the largest winner error class (11); examples include `wa-120` C11 and repeated failures in `wa-244`/`wa-245`. | Should reduce both errors and token-heavy recovery loops. |
| 4 | **Fix `find` precision/noise.** Suppress generic low-score navigation/footer near matches; distinguish `no_matches` from weak lexical noise; rank exact row/control evidence above menus. | 47 dead find calls in winners; repeated score-8 matches for category/footer links. | Rule baseline before any semantic ranker model. |
| 5 | **Complete-population catalog access.** Support server-side/static catalog indexing or query pushdown instead of crawling 20 pages of a 2,500–5,500 item noisy result set. | `wa-279` C3/C4 incomplete after 5/20 pages; `wa-280` broad search total 2,527. | This is infrastructure/rules, not a model. It is a prerequisite for a meaningful binder gate. |
| 6 | **Canonical typed values.** Expose rating both as raw scale and percent; preserve units in dimensions; expose currency numeric fields and units explicitly. | `wa-386` expected percent `65` but agent returned scale value `3.25`; `wa-146` returned unitless dimensions. | Cheap deterministic normalizations with high precision. |
| 7 | **Compound detail reads / batch open+read.** Provide a bounded way to read multiple order detail links or open+read a detail collection in one call. | Haiku `wa-147` needed 55 calls and about 118k tool-output characters in an exhaustive detail loop. | Consistent with prior roadmap reviews. Do after exact extraction, because compound reads amplify whatever extraction returns. |
| 8 | **Batch form fill/navigation receipts.** Collapse repeated date/filter form interactions and make arrival/result state decisive. | Report navigation tasks included many small find/act/read verification calls even when official navigation was correct. | Useful for cost, but lower priority than extraction because those official failures were scorer artifacts. |
| 9 | **Scorer-compatibility only, if benchmark score is a target**: correct admin placeholder configuration; decide whether to canonicalize search URLs to `/result/index/`; restore the base page after traversal or otherwise preserve the required final network event. | Counterfactuals flipped representative admin/search/order-history tasks. | Do not confuse these with user-value improvements. Keep benchmark-specific logic out of the core product unless compatibility is explicitly desired. |

## 9. Bottom line

The evidence supports this order:

1. **Fix lossless extraction and detail structure first.** This is mostly rules/tooling and explains the largest share of genuine failure.
2. **Run the structure-recovery oracle gate.** If perfect structure converts held-out failures, then decide whether a generic encoder-scale structure model is needed beyond deterministic extraction.
3. **Only then evaluate the schema/evidence binder.** It is the most plausible genuinely semantic model job, especially row inclusion/exclusion, but current text truncation and incomplete populations confound it.
4. **Do not prioritize visual state reading or change summarisation from this evidence.** They may matter on other benchmarks or desktop apps, but they are not the binding constraint in these WebArena traces.

The most important strategic caveat is that WebArena/Magento-specific rules can look like they eliminate the need for a model while not proving anything about general web/desktop use. The oracle gates should therefore measure two things separately: benchmark headroom and generality. A small model is worth training only if it matches the oracle contract across varied synthetic/dev structures at CPU latency, not merely because it helps one fixed Magento theme.
