# Binder training data: leakage-safe dataset and label pipeline

Date: 2026-12-07. Branch: `exp/model-uniqueness`.

## Delivered artifacts

Tracked implementation:

- `tools/binder_dataset.py`: frozen split construction, fail-closed leakage checker, teacher-trace harvester, record validation, encoder input renderer, dataset statistics, JSONL writer.
- `tools/binder_synth.py`: seeded synthetic generator for catalog, review, order-item, settings-list, and file-list collections.
- `tools/binder_llm_label.py`: scripted live-collection extraction hook, strict JSON prompt writer, response parser, and fake dry-run responder. It contains no API client and calls no paid model.
- Tests: `tests/test_binder_dataset.py`, `tests/test_binder_synth.py`, `tests/test_binder_llm_label.py`, plus reviewer-normalization regressions in `tests/test_gate2_binder.py`.

Ignored local artifacts:

- `runs/binder/split.json`
- `runs/binder/dataset.jsonl`
- `runs/binder/stats.json`
- `runs/binder/teacher-harvest-audit.json`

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

The row shape mirrors `BindingRequest` in `grounder_tool/server/binder.py`: row key, key quality, and per-column `text`/`value`/`unit`/`state` fields. Inference batches remain bounded by `BINDER_ROW_BATCH = 256`; training records stay one row per example so row batches can be rebatched by sequence length. Renderer limits are deterministic: at most 24 columns, 256 characters per field, 384 characters for the compacted coverage summary, and 2048 characters total. The binder protocol itself does not truncate field text, so these caps are part of the training/inference encoder adapter and must be kept together.

The intended model output is row selection and evidence sufficiency, not final answer formatting:

- include/exclude;
- abstain when required evidence is absent or ambiguous;
- a compact reason code;
- calibrated confidence.

`group_id` identifies one collection read or synthetic collection. Group-wise training/validation splitting is mandatory so near-duplicate rows from one collection cannot appear on both sides.

## Leakage fence

The frozen split is built programmatically from WebArena dev/pilot metadata through `intent_template_id`; the locked test split member is never decoded. Evaluation tasks are the Gate 2/3/4 tasks plus the default local eval tasks in `runs/local-agent/run_webarena_dev.sh`. Their families are:

```text
1355, 1356, 138, 139, 147, 155, 169, 172,
204, 207, 222, 248, 270, 279, 285, 366
```

The frozen split currently has:

- 70 held-out evaluation tasks in those families;
- 57 train-eligible dev/pilot tasks outside those families.

The builder fails closed when a non-synthetic record has no dev/pilot `wa-*` task id, when the task is absent from the train-eligible split, when its family disagrees with the split, or when its family/task is held out. Synthetic records are also rejected if they use benchmark `wa-*` task identifiers or held-out family identifiers. The checker runs automatically during dataset construction and can be run independently:

```bash
uv run python tools/binder_dataset.py check
```

Current result: `{"ok": true, "records": 1526}`.

## Dataset sources and current statistics

Built with:

```bash
uv run python tools/binder_dataset.py split
uv run python tools/binder_dataset.py build --synth-count 1200 --seed 20261207
```

Current totals: **1,526 records**, **327 groups**.

| source | include | exclude | abstain | total | groups |
|---|---:|---:|---:|---:|---:|
| teacher/compare traces | 50 | 272 | 0 | 322 | 45 |
| synthetic | 372 | 800 | 32 | 1204 | 282 |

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
| genuine brand vs compatible-only | 54 |
| product vs accessory | 54 |
| bundle vs single | 54 |
| price threshold | 54 |
| rating threshold | 54 |
| review negation | 53 |
| duplicate review row | 53 |
| product boundary in orders | 53 |
| file type near miss | 53 |
| size threshold | 53 |
| date threshold | 53 |
| settings name near miss | 53 |
| settings scope | 53 |
| boolean state | 53 |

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

## LLM-labelling hook commands for the operator

The scripts never call an API. The real labelling step is deliberately external: run the prompts through whichever approved model/provider you choose, then save one JSONL response per prompt.

1. Reset local state and extract visible collections from train-eligible dev pages. Extraction is scripted browser access only, not an agent run:

```bash
uv run --extra demo python -m tools.webarena_smoke16 ensure-state
uv run --extra demo python tools/binder_llm_label.py extract \
  --task-limit 20 --row-limit 32 --max-collections 2 \
  --out runs/binder/llm-collections.jsonl
```

For one representative of every train-eligible family, pass representatives explicitly:

```bash
uv run --extra demo python tools/binder_llm_label.py extract \
  --tasks wa-319 wa-298 wa-368 wa-324 wa-274 wa-231 wa-288 wa-243 wa-213 wa-119 wa-157 wa-704 wa-208 \
  --row-limit 32 --max-collections 2 \
  --out runs/binder/llm-collections.jsonl
```

2. Generate strict JSON prompts:

```bash
uv run python tools/binder_llm_label.py prompts \
  --collections runs/binder/llm-collections.jsonl \
  --out runs/binder/llm-prompts.jsonl
```

3. Optional dry-run with the built-in fake responder; this proves the plumbing without any API:

```bash
uv run python tools/binder_llm_label.py fake \
  --prompts runs/binder/llm-prompts.jsonl \
  --out runs/binder/llm-responses.jsonl
uv run python tools/binder_llm_label.py parse \
  --prompts runs/binder/llm-prompts.jsonl \
  --responses runs/binder/llm-responses.jsonl \
  --out runs/binder/llm-records.jsonl
```

4. For the real pass, replace `runs/binder/llm-responses.jsonl` with rows of this shape:

```json
{"prompt_id":"<prompt id>","response":{"row_labels":[{"row_key":"...","include":true,"abstain":false,"reason_code":"...","confidence":0.9}]}}
```

`response` may also be a JSON string containing the same object. The parser rejects markdown, extra top-level keys, unknown or repeated row keys, omitted rows, malformed abstentions, and eval-family leakage. Then rebuild:

```bash
uv run python tools/binder_llm_label.py parse \
  --prompts runs/binder/llm-prompts.jsonl \
  --responses runs/binder/llm-responses.jsonl \
  --out runs/binder/llm-records.jsonl
uv run python tools/binder_dataset.py build --synth-count 1200 --seed 20261207
```

`--synth-count` is a minimum target rather than a hard row count: generation never truncates a collection group, so the current build has 1,204 synthetic rows. `binder_dataset.py build` automatically includes `runs/binder/llm-records.jsonl` when it exists.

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
uv run pytest -q tests/test_binder_dataset.py tests/test_binder_synth.py tests/test_binder_llm_label.py tests/test_gate2_binder.py
```

Full suite:

```bash
uv run pytest -q
```

The final full-suite result should be recorded here after the completed run.
