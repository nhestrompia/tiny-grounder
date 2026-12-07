# Binder training data: leakage-safe dataset and label pipeline

Date: 2026-12-07. Branch: `exp/model-uniqueness`.

## Delivered artifacts

Tracked implementation:

- `tools/binder_dataset.py`: frozen split construction, fail-closed leakage checker, teacher-trace harvester, record validation, encoder input renderer, dataset statistics, JSONL writer.
- `tools/binder_synth.py`: seeded synthetic generator for catalog, review, order-item, settings-list, and file-list collections.
- `tools/binder_url_fence.py`: recorded-evaluation URL/query/entity fence builder and typed row matcher. It reads recorded evaluation artifacts only and never decodes the locked WebArena test split.
- `tools/binder_crawl.py`: bounded scripted WebArena collection crawler using `GrounderCore.read_rows`, row caps, near-duplicate removal, static-population reads where traverse scope is selected, and fail-closed fence filtering.
- `tools/binder_llm_label.py`: extraction CLI, strict multi-goal prompt writer, response parser, fake dry-run responder, and token estimator. It contains no API client and calls no paid model.
- `tools/binder_llm_run.sh`: operator-run resumable batch labelling driver for Claude or Codex CLIs, with strict JSON and exact row-coverage retries.
- `grounder_tool/server/static_population.py`: static indexing now avoids fetching pages beyond the requested row bound when a direct row bound is supplied.
- Tests: `tests/test_binder_dataset.py`, `tests/test_binder_synth.py`, `tests/test_binder_llm_label.py`, `tests/test_binder_url_fence.py`, `tests/test_binder_crawl.py`, static-population regressions, plus reviewer-normalization regressions in `tests/test_gate2_binder.py`.

Ignored local artifacts:

- `runs/binder/split.json`
- `runs/binder/dataset.jsonl`
- `runs/binder/stats.json`
- `runs/binder/teacher-harvest-audit.json`
- `runs/binder/eval-url-fence.json`
- `runs/binder/collections.jsonl`
- `runs/binder/extract-stats.json`
- `runs/binder/llm-prompts.jsonl`
- `runs/binder/llm-response-schema.json`

## Design

The training unit is one row in one collection, conditioned on the session goal, optional subgoal, optional output schema, collection schema, coverage summary, and that row. Each JSONL record has:

```text
id, source, family, task, goal, subgoal, output_schema,
collection {label, kind, columns}, coverage, row {key, key_quality, fields},
label {include, abstain, reason_code}, group_id
```

Teacher rows also carry `teacher_match` provenance. Synthetic near-miss rows carry `near_miss_type`.

The renderer is not an agent prompt; it is the encoder input:

```text
goal: ... [SEP] subgoal: ... [SEP] schema: ... [SEP]
collection <label> (<kind>); columns: ... [SEP] coverage: ... [SEP]
row key: ... | column: value | column: value | ...
```

The row shape mirrors `BindingRequest` in `grounder_tool/server/binder.py`: row key, key quality, and per-column `text`/`value`/`unit`/`state` fields. Inference batches remain bounded by `BINDER_ROW_BATCH = 256`; training records stay one row per example so row batches can be rebatched by sequence length. Renderer limits are deterministic: at most 24 columns, 256 characters per field, 160 characters for the compacted coverage summary, 384 for the goal, 192 each for subgoal/compacted output schema, 256 for collection schema, and 2048 characters total. Output schemas are rendered as compact type summaries rather than raw JSON. The binder protocol itself does not truncate field text, so these caps are part of the training/inference encoder adapter and must be kept together. Encoder token types mark the row payload as segment 1 and all goal/schema/collection/coverage context as segment 0, matching the cross-encoder's query-passage pretraining format.

The intended model output is row selection and evidence sufficiency, not final answer formatting:

- include/exclude;
- abstain when required evidence is absent or ambiguous;
- a compact reason code;
- calibrated confidence.

`group_id` identifies one collection read or synthetic collection. Group-wise training/validation splitting is mandatory so near-duplicate rows from one collection cannot appear on both sides.

## Leakage fence

The frozen split is built programmatically from WebArena dev/pilot metadata through `intent_template_id`; the locked test split member is never decoded. Evaluation families are:

```text
1355, 1356, 138, 139, 147, 155, 169, 172,
204, 207, 222, 248, 270, 279, 285, 366
```

The frozen split currently has 70 held-out evaluation tasks in those families and 57 train-eligible dev/pilot tasks outside those families. The family/task fence remains fail-closed: a non-synthetic record must either be a train-eligible `wa-*` task or use the explicit crawl namespace (`crawl-shopping` / `crawl-shopping_admin`).

In addition to the family/task fence, `tools/binder_url_fence.py` scans already-recorded artifacts for all 70 held-out family-instance task ids (which include the 30 recorded gate evaluation task ids) and the 12 default local evaluation task ids. Sources are `runs/webarena/gate2`, `gate2-followup`, `gate3`, `gate4`, `gate4b`, `compare`, `compare-r7`, `explore128`, and `runs/local-agent/*/logs`; task-specific network/transcript artifacts and aggregate run/score artifacts are included, while locked test data is never opened. Rebuild it with:

```bash
uv run python tools/binder_url_fence.py \
  --out runs/binder/eval-url-fence.json
```

Current fence contents:

| fence entry | count |
|---|---:|
| canonical document URLs | 11,015 |
| exact normalized search queries | 92 |
| product ids | 10,818 |
| order ids | 308 |
| category ids | 0 |
| typed entity ids total | 11,096 |
| artifact files scanned | 3,074 |

Fence semantics are deliberately typed:

1. A target is refused before opening when its canonical URL exactly matches a recorded evaluation URL, when its search query exactly matches a recorded evaluation query, or when a product/order/category id in the target URL is fenced.
2. Listing pages do not have one product or order identity of their own. For those pages, rows whose typed row key or explicit id field matches the evaluation entity fence are removed; a collection is kept only if at least two unfenced rows remain. Product, order, and category ids do not block one another across types.
3. Parse-time dataset validation checks both the final crawl URL and every final row again. A residual fenced row is a hard error, not a warning.
4. The final artifact audit after extraction found 0 fenced URLs and 0 fenced rows. Re-auditing the same artifact after the aggregate-artifact fence expansion also found 0 fenced URLs and 0 fenced rows. A passive audit of all 19 extracted product pages found a parseable, unfenced product id for every page.

The family/task checker still runs automatically during dataset construction and can be run independently:

```bash
uv run python tools/binder_dataset.py check
```

Current result before optional LLM labels: `{"ok": true, "records": 1526}`.

## Dataset sources and current statistics

Built with:

```bash
uv run python tools/binder_dataset.py split
uv run python tools/binder_dataset.py build --synth-count 1200 --seed 20261207
```

Current totals: **21,551 records**, **985 split-level collection groups**.

| source | include | exclude | abstain | total | groups |
|---|---:|---:|---:|---:|---:|
| teacher/compare traces | 50 | 272 | 0 | 322 | 45 |
| synthetic | 427 | 1,037 | 38 | 1,502 | 324 |
| LLM-labelled crawl | 3,533 | 12,404 | 3,790 | 19,727 | 616 |

Teacher family balance is intentionally reported rather than smoothed away:

| family | include | exclude |
|---|---:|---:|
| 160 | 1 | 0 |
| 213 | 6 | 0 |
| 234 | 10 | 0 |
| 244 | 2 | 0 |
| 249 | 15 | 11 |
| 250 | 11 | 8 |
| 364 | 5 | 253 |

The family-364 skew comes from real customer-table negatives. Do not let it dominate optimization; use group-aware weighting or per-family caps in the trainer.

Synthetic near-miss counts:

| near miss | count |
|---|---:|
| genuine brand vs compatible-only or off-brand product | 122 |
| product-type boundary in catalog and order rows | 122 |
| product vs accessory | 61 |
| bundle vs single | 61 |
| price threshold | 61 |
| rating threshold | 61 |
| review negation | 61 |
| duplicate review row | 61 |
| file type near miss | 61 |
| size threshold | 61 |
| date threshold | 61 |
| settings name near miss | 61 |
| settings scope | 61 |
| boolean state | 61 |

Approximate encoder-input token lengths, using the dataset's regex token approximation rather than a model-specific tokenizer:

| min | p50 | p90 | p99 | max |
|---:|---:|---:|---:|---:|
| 81 | 101 | 197 | 240 | 304 |

## Teacher harvest heuristic and precision

Only attempts with official score `1.0` are harvested. Sources currently scanned are `runs/webarena/teacher`, `runs/webarena/teacher-r6`, `runs/webarena/compare`, and `runs/webarena/compare-r7`; eval-family attempts are discarded before log parsing.

The harvester prefers full `read_rows` payloads from Claude/Codex agent logs. Server logs are a fallback because they truncate large tool results at about 4,000 characters. For each successful `read_rows` call:

1. flatten scalar leaves in the final answer's `retrieved_data`;
2. compare them with each row cell's text and typed value;
3. accept exact normalized equality, numeric equality, or bidirectional normalized substring overlap when the shorter side is at least 8 characters;
4. mark a row positive only when the matched answer value is unique among rows and is either numeric or an exact/long normalized string match;
5. drop rows whose only overlaps are shared or weakly identifying values;
6. mark remaining read rows negative as `read_but_not_used_in_final_answer`, but only when row provenance is meaningful;
7. cap negatives at 64 sibling rows per collection read;
8. dedupe identical task/collection/row examples across runs and drop conflicting duplicates.

Two conservative provenance rules are important:

- If the final answer has no scalar `retrieved_data`, the whole read is dropped. Otherwise action/navigation tasks would generate false negatives for rows that were used but never surfaced in a final answer.
- For aggregate/ranking/superlative goals (`how much`, `total`, `count`, `most`, `recent`, and similar), overlap cannot establish which input rows contributed. The harvester keeps only unique-overlap positive rows and drops uncertain sibling negatives; if there is no positive overlap it drops the whole read.

Current audit:

| measure | count |
|---|---:|
| winning attempts scanned | 128 |
| read groups scanned | 129 |
| rows dropped: no answer scalars | 734 |
| rows dropped: uncertain aggregate/ranking provenance | 1002 |
| weak/ambiguous rows dropped | 21 |
| duplicate records dropped | 152 |
| conflicting duplicate rows | 0 |
| missing logs | 0 |

Positive records carry `teacher_match` provenance (`columns`, `kinds`, `answer_paths`). The 50 final positives use exact normalized, numeric, and long-substring matches; a row can carry more than one match kind. Manual inspection of all 50 positive teacher rows found no clear false positive. The numeric matches include direct rating/detail rows and direct subtotal rows, not merely incidental numbers.

This is a high-precision, low-recall teacher harvest. It does not prove negative-row correctness even after the conservative drops: a row can influence filtering or be a valid alternative without literally overlapping the final answer. Teacher negatives should therefore remain weaker than synthetic labels. A practical initial weighting is synthetic 1.0, teacher positives 0.5, teacher negatives 0.25, with additional down-weighting for the customer-table negative cluster; tune only on group-wise train validation, never on held-out benchmark families.

## Synthetic generator

`tools/binder_synth.py` is seeded and reproducible. Labels are exact by construction. Covered cases:

- genuine brand vs compatible-only product;
- product vs accessory/part;
- bundle vs single item;
- price and rating thresholds expressed in words;
- review aspects with paraphrase, negation, unrelated evidence, and duplicates;
- purchased order item vs wrong variant/product;
- desktop-like settings rows with similar names, wrong scope, and disabled state;
- file rows with extension, size, and date near-misses;
- missing-column abstention cases.

## Scripted crawl extraction and LLM labelling

### Extraction design

The crawler uses passive local-site HTML only for discovery: category links, product markers in listing HTML, review endpoint ids, and customer order links. It never reads benchmark test rows or evaluation task metadata as crawl input. Rows are obtained through `GrounderCore.read_rows`, the same extraction path used at inference time. Traverse-capable targets use static population with `--population-time-budget 1.0`; most listing variants use visible scope to keep the crawl bounded.

Planned target types:

- shop category listings at all discovered depths;
- sampled price-sort and price-filter variants;
- search result pages for up to 320 category/vocabulary-derived queries whose exact normalized strings are outside the query fence;
- product pages and product review AJAX endpoints whose product ids are outside the URL fence;
- customer order history and order detail targets;
- admin order/customer/product/review grids and filter variants;
- admin sales/refunded/tax reports over three non-overlapping date ranges.

Rows are capped at 60 per collection. Oversized reads prefer boundary/near-miss vocabulary (`compatible`, `bundle`, negation/status terms) and otherwise use deterministic striding. Near-identical collections are deduplicated at 92% row-overlap within the same column shape. Extraction chunks are small and dynamically scheduled; admin extraction is serialized because concurrent admin browser sessions can invalidate one another.

Commands used for the completed local artifact:

```bash
uv run --extra demo python tools/binder_llm_label.py extract \
  --workers 3 --row-cap 60 --population-time-budget 1.0 \
  --target-limit 1000 \
  --out runs/binder/collections.jsonl \
  --stats runs/binder/extract-stats.json

# supplemental isolated pass used after the first pass exposed admin-session contention
uv run --extra demo python tools/binder_llm_label.py extract \
  --workers 1 --row-cap 60 --population-time-budget 1.0 \
  --target-limit 1000 \
  --areas admin_report_sales,admin_report_refunded,admin_report_tax \
  --append \
  --out runs/binder/collections.jsonl \
  --stats runs/binder/extract-stats.json
```

The current implementation serializes admin targets inside one extraction run, so a fresh run should not need the separate supplement; the commands above are the exact historical provenance of this artifact.

### Extraction statistics

Final artifact: **616 collections**, **7,124 rows**; rows per collection min 2, mean 11.56, max 60.

| measure | count |
|---|---:|
| planned crawl targets across both passes | 804 |
| raw extracted collections | 618 |
| near-identical collections dropped | 2 |
| final collections | 616 |
| exact canonical URL refusals | 139 |
| product-id-in-URL refusals | 13 |
| fenced rows removed | 780 |
| collections dropped below the two-row minimum after filtering | 0 |
| empty or read-error targets | 8 |
| open errors in the initial concurrent-admin pass | 12 |

Collections by site area:

| area | collections |
|---|---:|
| shop search | 320 |
| shop category | 176 |
| product review endpoints | 64 |
| shop category sort variants | 24 |
| product pages | 19 |
| shop category filter variants | 11 |
| admin sales reports | 2 |

Collections by shape: 595 cards, 18 key-value, 2 grids, 1 table. Sites: 614 shopping and 2 shopping-admin.

The order/customer-grid portion is intentionally small rather than silently broadened: customer order history URLs, paginated history URLs, all discovered order-detail ids, and the base admin grid URLs were present in the evaluation fence. Filtered admin report URLs are distinct encoded URLs and therefore legal when their exact canonical form is unfenced. Only two quarterly sales-report targets produced rows; refunded/tax report targets were empty. Do not weaken the fence merely to increase admin coverage.

### Multi-goal prompts

Generate prompts and the JSON schema with:

```bash
uv run python tools/binder_llm_label.py prompts \
  --collections runs/binder/collections.jsonl \
  --out runs/binder/llm-prompts.jsonl \
  --schema runs/binder/llm-response-schema.json
```

Each prompt asks for 2-3 realistic constrained user goals of different kinds answerable from that collection. The instructions require product type/brand boundaries including compatible-with traps, aspect-bearing review selection with paraphrase/negation where reviews exist, numeric/date thresholds in words, status constraints, and bundle-vs-single constraints when supported. Every row must be labelled exactly once per goal with `include`, `abstain`, and a fixed `reason_code`; abstentions require `include: null`.

The response top level contains only `goals`. Goal ids are stable `g1`, `g2`, optional `g3`. Two synthetic few-shot examples from `binder_synth`-shaped rows are embedded; they never come from real evaluation pages. The strict parser rejects markdown, extra keys, malformed abstentions, wrong types, unknown/repeated/omitted row keys, invalid reason codes, and crawl rows or URLs that hit the leakage fence.

Final prompt artifact: **616 prompts**. Regex-based approximate token counts:

| measure | tokens |
|---|---:|
| input | 1,658,518 |
| output estimate, two goals per collection | 475,544 |
| output upper estimate, three goals per collection | 639,396 |
| total estimate | 2,134,062 |
| total upper estimate | 2,297,914 |
| largest single prompt input | 6,680 |
| median single prompt input | 2,621 |

All prompts are far below 100,000 input tokens. At the published Claude Haiku 5.5 standard price for prompts up to 100k (`$0.10`/MTok input, `$0.50`/MTok output), the rough list-price estimate is **$0.17 input + $0.24-$0.32 output = $0.41-$0.49 total**. This is approximate because the token counter is regex-based, the labeller chooses two or three goals, CLI billing may differ from API billing, and retries add tokens. A true Batch API flow would be cheaper, but the operator runner is a CLI loop, not Batch API.

Estimate the current artifact with:

```bash
uv run python tools/binder_llm_label.py estimate \
  --prompts runs/binder/llm-prompts.jsonl
```

A no-API plumbing dry run should use temporary files so fake prompt ids do not make the real runner skip work:

```bash
uv run python tools/binder_llm_label.py fake \
  --prompts runs/binder/llm-prompts.jsonl \
  --out /tmp/binder-fake-responses.jsonl
uv run python tools/binder_llm_label.py parse \
  --prompts runs/binder/llm-prompts.jsonl \
  --responses /tmp/binder-fake-responses.jsonl \
  --out /tmp/binder-fake-records.jsonl
```

The completed fake dry run produced **14,248 row records** (two fake goals for each of 7,124 rows) and passed the strict parser plus leakage checker.

### Operator labelling run

Do not run the paid labelling pass as part of extraction. After inspecting the prompts, the operator can run:

```bash
bash tools/binder_llm_run.sh
# or
BINDER_LLM_ENGINE=codex bash tools/binder_llm_run.sh
```

Defaults are Claude `claude-haiku-5-5` and Codex `gpt-5.6-luna`; override with `BINDER_CLAUDE_MODEL` or `BINDER_CODEX_MODEL`. The script:

- sends only the compact prompt body, not the duplicated wrapper rows;
- uses a fixed strict-JSON system instruction;
- validates schema shape, fixed reason codes, abstention consistency, exact input-row coverage, and duplicate/unknown row keys;
- retries malformed or incomplete responses up to `BINDER_MAX_ATTEMPTS` (default 3);
- resumes from prompt ids already present in `runs/binder/llm-responses.jsonl`;
- records persistent failures in `runs/binder/llm-run-tmp/failed.ids`.

After a real run, parse and rebuild:

```bash
uv run python tools/binder_llm_label.py parse \
  --prompts runs/binder/llm-prompts.jsonl \
  --responses runs/binder/llm-responses.jsonl \
  --out runs/binder/llm-records.jsonl
uv run python tools/binder_dataset.py build --synth-count 1200 --seed 20261207
```

`response` may be an object or a JSON string containing the same object. `binder_dataset.py build` automatically includes `runs/binder/llm-records.jsonl` when it exists. `--synth-count` is a minimum target rather than a hard row count: generation never truncates a collection group, so the current synthetic build has 1,502 synthetic rows.

## wa-26 Gate-4b check

Finding: the oracle labels did mislead the RO arm through inconsistent author normalization; this was not mere variance in row selection.

Evidence:

- Gate-4b wa-26 official scores were A1 3/3, R 3/3, RO 1/3.
- All three RO attempts made a binder-bearing `Customer Reviews` read. The oracle correctly included the same two review rows and marked population sufficient.
- In the two failed RO attempts, the agent submitted the deduplicated normalized author form. In the passing attempt, it submitted the exact source spelling.
- The binding exposed both forms but chose the deduplicated form as `normalized` even though the exact source spelling was accepted for this task, while `output_shape` still said exact raw source author strings. That contradiction made the wrong form look like the preferred normalized value.

Generic fix in `tools/build_gate2_labels.py`:

- `preferred_author_normalization` chooses an accepted reviewer spelling and prefers exact source text whenever exact text is accepted;
- duplicate-display cleanup is used only when the exact source spelling is not accepted;
- review output shape is changed dynamically when cleanup is the accepted form, so the shape no longer claims exact raw source text while `normalized` means something else.

The oracle labels were rebuilt locally after the fix. The wa-26 rows now expose identical exact and normalized author values, consistent with the exact-source output shape.

Conclusion: review-aspect **row inclusion/exclusion** labels are safe to use for training after this fix. The failure was in exact/normalized answer metadata, not aspect inclusion. Output formatting remains outside the learned binder scope, so those normalized author strings should not become a formatting training target.

## Proposed training protocol

### Model candidates

| candidate | size | license | role |
|---|---:|---|---|
| `microsoft/MiniLM-L12-H384-uncased` | 33M | MIT | primary accuracy/latency balance |
| `google/bert_uncased_L-4_H-512_A-8` | 29M | Apache-2.0 | simple robust baseline; benefits from distillation |
| `distilbert/distilbert-base-uncased` | 66-67M | Apache-2.0 | stronger mid-size comparison |
| `answerdotai/ModernBERT-base` | 149M | Apache-2.0 | upper-end quality ceiling; probably too slow for routine CPU binding |

Start with MiniLM-L12 and BERT-Small. Export both to ONNX and measure quantized and unquantized CPU latency before deciding whether DistilBERT or ModernBERT is justified.

### Heads and losses

Use one shared encoder with:

1. row inclusion logits (`include` vs `exclude`);
2. abstain logit or a three-way row state;
3. reason-code classifier over the closed synthetic/teacher/LLM ontology;
4. confidence calibration through temperature scaling or isotonic regression on group-wise validation;
5. optional group-level auxiliary loss for expected positive cardinality/sufficiency, using coverage plus row-level logits.

Do not train final answer strings or output normalization as targets.

### Validation

- Split train/validation by `group_id`, never row-wise.
- Keep synthetic template families stratified across folds so every near-miss type is measured.
- Report row include/exclude F1, positive precision at high confidence, abstention selective risk, reason-code accuracy, calibration error, and group cardinality error.
- Separately report hard-near-miss slices: compatible-only, accessory/part, bundle, threshold, negation, duplicates, settings scope/name, file type/date/size.
- Use teacher positives as a small real-world validation slice; do not tune on held-out eval families.

### CPU latency target

Target the interactive budget already implied by the tool design: **at most 100-300 ms added per ordinary read**. Measure batch sizes 1, 8, 32, 128, and 256 rows at sequence lengths 192/256/384 on CPU, with ONNX Runtime. A realistic acceptance gate is:

- p50 added latency ≤ 150 ms for reads up to 32 rows;
- p90 added latency ≤ 300 ms for reads up to 32 rows;
- bounded large-population policy for 128/256-row batches, with an explicit measured budget rather than unbounded blocking.

If 256 rows cannot meet the budget, use a cascade: cheap lexical/constraint prefilter inside the binder adapter, then cross-encode only the highest-risk boundary rows while preserving honest coverage insufficiency. Do not silently drop rows from the raw extraction contract.

### In-tool evaluation

1. Implement the trained model behind the existing `Binder` protocol; no change to raw rows, ordering, coverage, or answer-format rules.
2. Compare three arms on held-out families: rules-only, rules + trained binder, and (for dev diagnosis only) rules + oracle binder.
3. Use the frozen held-out families above; do not train or early-stop on them. Model selection uses group-wise train validation only.
4. Primary in-tool metrics: official task success, control harm, added latency, token/call overhead, hallucinated inclusions, false exclusions, coverage-sufficiency calibration, and abstention rate.
5. The trained binder ships only if it improves row-selection families without control harm and without hiding raw evidence or weakening the deterministic answer-format path.

## Verification

Focused suites:

```bash
uv run pytest -q tests/test_binder_dataset.py tests/test_binder_synth.py \
  tests/test_binder_llm_label.py tests/test_binder_url_fence.py \
  tests/test_binder_crawl.py tests/test_gate2_binder.py
```

Full suite:

```bash
uv run pytest -q
```

Final completed result: **1444 passed, 2 skipped in 465.79s**.
