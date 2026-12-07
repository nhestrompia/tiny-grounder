# Binder v1: learned row/evidence binding

Date: 2026-12-07. Branch: `exp/model-uniqueness`. Status: **trained and integrated, but no compared arm is ready to ship or justify a full agent gate**.

## Verdict

Binder v1 preserves the evidence-only binder contract and is borderline inside the CPU latency envelope. The held-out result is not good enough for production use:

- overall include precision/recall/F1 vs oracle: **0.481 / 0.228 / 0.310**;
- catalog, the largest Gate-4 headroom family: **0 true positives, 31 false negatives**;
- exact included-set match: **4/17 tasks** (two meaningful order-variant exact matches, plus two empty-oracle matches);
- abstention is selective rather than random, but review/order/rating abstention remains high;
- the from-scratch control reaches almost the same overall F1 and nonzero catalog recall, but with much lower precision;
- a 22.7M-parameter MiniLM-L6 arm improves overall F1 only to 0.337, remains near zero on catalog recall, and is far over the CPU latency budget.

The model is therefore a useful negative result and a working integration fixture, not a successful semantic catalog binder. The comparison points to data/objective mismatch as the primary bottleneck. The recommended next step is data/model iteration, not immediate adoption.

## Model choice

Final artifact: `runs/binder/models/binder-v1/` (gitignored).

| choice | value |
|---|---|
| base encoder | `cross-encoder/ms-marco-TinyBERT-L2-v2` |
| license | Apache-2.0 |
| architecture | 2-layer BERT/TinyBERT, hidden 128, about 4.4M parameters plus heads |
| heads | 3-way row state (`exclude`, `include`, `abstain`) + auxiliary reason-code classifier |
| runtime | ONNX Runtime CPU, dynamic-int8 quantized `model-int8.onnx` |
| sequence limit | 320 tokens |
| confidence threshold | 0.55, selected on group-wise validation only |
| calibration | temperature 1.3, fit on validation |

The MS MARCO TinyBERT initialization was chosen because it has the same latency envelope as BERT-Tiny but starts from query-passage relevance training rather than only masked-language-model pretraining. The input renderer marks the row payload as token-type segment 1 and the goal/schema/collection/coverage context as segment 0, matching that cross-encoder prior.

### Why not the larger first candidates?

Architecture-only export probes (untrained heads are sufficient because weight values do not affect latency) rule out both initially suggested accuracy candidates under the 256-row CPU budget:

| candidate | int8 size | 256-row p50 |
|---|---:|---:|
| final TinyBERT L2/H128 | 4.47 MB | 266.5 ms |
| `google/bert_uncased_L-4_H-512_A-8` | 28.7 MB | 2185.0 ms |
| `microsoft/MiniLM-L12-H384-uncased` | 33.8 MB | 5650.5 ms |

The larger models might be much better semantically, but they are 7-19x over the 300 ms target before accounting for application overhead. They should only re-enter if the row batch is reduced, rows are prefiltered, or the latency requirement changes.

## Fine-tuned vs from-scratch

Comparison artifact: `runs/binder/arm-comparison.json`. Evaluation artifacts: `runs/binder/eval-results-scratch.json` and `runs/binder/eval-results-minilm-l6.json`.

All three arms use the same 21,551-record dataset, renderer, output heads, seed, collection-group split, and validation rows. The validation-group hash is `e7b5631dd95e3c20` in all three artifacts. I did not enlarge the synthetic portion. The existing 21,551 rows already gave a minutes-scale comparison, and keeping the data fixed preserves a clean arm comparison.

The scratch arm uses no pretrained weights. Its tokenizer is a lowercase WordPiece tokenizer with a 16,000-token vocabulary. It was fit only on the 17,109 train-split records after the split. It never saw validation rows or fenced evaluation rows. The encoder is random-initialized BERT with 2 layers, hidden size 128, 2 attention heads, and feedforward width 512. Because the vocabulary is capped at 16,000 rather than BERT's 30,522 tokens, the model has 2.51M parameters rather than the fine-tuned model's 4.39M. The transformer body shape is the same; the difference is mostly embedding size. Random initialization needed a higher learning rate (5e-4) and more epochs (8) than the pretrained arms; training still took only about 2.5 minutes. Checkpoint selection chose epoch 2. Validation loss bottomed at epoch 3 and then rose monotonically, so the run overfit quickly.

The larger arm is `cross-encoder/ms-marco-MiniLM-L6-v2`, Apache-2.0, 22.7M parameters. TinyBERT's zero catalog recall made this test necessary. Training used 2 epochs at the same learning rate as TinyBERT (2e-5). The run took about 9 minutes on this machine. Memory-efficient SDPA attention was required because eager attention caused an approximately 11 GB memory spike on long batches.

### Side-by-side results

| arm | params | validation include F1 | selective validation | held-out P/R/F1 | held-out ECE | catalog P/R/F1 | exact sets | int8 size | 256-row p50/p90 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fine-tuned TinyBERT-L2 | 4.39M | 0.454 | 0.491 @ 0.55 | 0.481 / 0.228 / 0.310 | 0.301 | 0.000 / 0.000 / 0.000 | 4/17, 2 positive | 4.47 MB | 279 / 308 ms |
| scratch BERT-L2/H128 | 2.51M | 0.415 | 0.436 @ 0.52 | 0.200 / 0.632 / 0.304 | 0.107 | 0.155 / 0.484 / 0.234 | 2/17, 0 positive | 2.58 MB | 275 / 283 ms |
| fine-tuned MiniLM-L6 | 22.7M | 0.544 | 0.582 @ 0.63 | 0.469 / 0.263 / 0.337 | 0.158 | 0.500 / 0.032 / 0.061 | 2/17, 0 positive | 22.9 MB | 3,513 / 3,612 ms |

### Family behavior

| arm | reviews P/R/F1 | order-variant P/R/F1 | rating P/R/F1 | held-out abstain |
|---|---:|---:|---:|---:|
| fine-tuned TinyBERT-L2 | 0.435 / 0.476 / 0.455 | 1.000 / 0.500 / 0.667 | 0.500 / 1.000 / 0.667 | 0.160 |
| scratch BERT-L2/H128 | 0.295 / 0.857 / 0.439 | 0.333 / 0.500 / 0.400 | 0.063 / 1.000 / 0.118 | 0.155 |
| fine-tuned MiniLM-L6 | 0.481 / 0.619 / 0.542 | 0.000 / 0.000 / 0.000 | 0.333 / 1.000 / 0.500 | 0.157 |

The scratch result is not a ship candidate. It finds 15 of 31 extracted catalog positives, but also includes 82 catalog negatives. Its two exact-set matches are empty-oracle tasks. The useful signal is narrower: a small train-only model can learn enough catalog relevance to exceed the pretrained TinyBERT's zero recall without seeing pretrained text. Its precision failure is a data/objective problem, not evidence that random initialization alone solves the task.

MiniLM improves validation and review binding, but the improvement does not generalize to catalog or order rows. Its overall held-out gain over TinyBERT is only +0.028 F1, while inference cost rises to about 3.6 seconds for a 256-row batch. It is not CPU-shippable under the current contract and is not a quality ceiling worth invoking online.

Recommendation: iterate on catalog hard-negative data and the selective objective before buying more parameters. Treat the scratch arm as the low-cost control for future uniqueness work. Do not use any of these three arms for Gate 5.

## Data and split

Final training data: 21,551 records in 985 split-level collection groups. The raw data has 2,093 group ids before LLM goal-suffix canonicalization.

| source | include | exclude | abstain |
|---|---:|---:|---:|
| teacher | 50 | 272 | 0 |
| synthetic | 427 | 1,037 | 38 |
| LLM-labelled crawl | 3,533 | 12,404 | 3,790 |

The builder's fail-closed checks passed after the rebuild: 21,551 records, no frozen evaluation task/family or URL/entity fence violation. The separate evaluation join also verified zero overlap on both task ids and row keys.

Split: deterministic collection-group split, 17,109 train rows / 4,442 validation rows, 803 train groups / 182 validation groups. The validation split holds out the whole `shop_category_filter` area and hash-selected search query families. No validation row shares an LLM collection group with training.

Renderer/training-input changes made before final training:

- compact output schemas as type summaries rather than raw JSON;
- compact coverage to the population keys needed for sufficiency;
- cap goal/subgoal/schema/collection metadata so row evidence remains inside the 320-token budget;
- remove the synthetic catalog `type` column shortcut so the model must use product titles;
- add same-brand/different-product and different-brand/same-product synthetic hard negatives;
- upweight synthetic hard-negative near misses by 2.5x after validation showed systematic over-inclusion of those rows.

## Training configuration

Reproducible entry point: `tools/train_binder.py`.

```text
seed 20261207
batch size 64
epochs 6
learning rate 2e-5
weight decay 0.01
dropout 0.1
warmup fraction 0.06
max length 320
device auto (MPS on the training machine)
dataset sha256 9a265797b3f87a1a602c86b0a0259e8904973261724e6c4a22852a9631f2180a
```

Class balancing uses inverse-frequency state weights multiplied by source weights (synthetic 1.0, LLM 1.0, teacher positive 0.5, teacher negative 0.25, with the existing teacher-customer-negative halving), plus the 2.5x hard-negative multiplier above. The reason-code auxiliary loss weight is 0.3. Checkpoint selection uses validation include-F1.

Validation curve summary:

| epoch | include F1 | row accuracy | validation loss |
|---:|---:|---:|---:|
| 1 | 0.309 | 0.580 | 1.608 |
| 2 | 0.374 | 0.568 | 1.480 |
| 3 | 0.399 | 0.507 | 1.471 |
| 4 | 0.433 | 0.585 | 1.420 |
| 5 | 0.451 | 0.604 | 1.384 |
| 6 | 0.454 | 0.596 | 1.399 |

Final validation row-state metrics: include precision/recall/F1 **0.318 / 0.788 / 0.454**, row accuracy **0.596**, reason accuracy **0.321**, calibrated ECE **0.052**. At the selected 0.55 confidence threshold, validation selective precision/recall/F1 was **0.426 / 0.579 / 0.491** with a **62.8%** abstention rate. Validation by source: LLM F1 0.448, synthetic F1 0.500, teacher F1 0.833 (only 14 teacher rows).

## Offline held-out evaluation

Evaluation artifacts:

- captures: `runs/binder/eval-captures.json`
- joined records: `runs/binder/eval-records.jsonl`
- metrics: `runs/binder/eval-results.json`

The evaluation set has 695 row records from 17 Gate-2 oracle-labelled tasks. Fence verification: zero task overlap and zero row-key overlap with training. Extraction caveat: wa-279 is a time-budget partial crawl and misses 3 oracle-positive rows; wa-281 misses 1 oracle-positive row. Those missing rows are absent rather than labelled, so recall is measured only over extracted rows.

### Overall

| predictor | precision | recall | F1 | accuracy | abstain rate | ECE |
|---|---:|---:|---:|---:|---:|---:|
| binder v1 | **0.481** | 0.228 | **0.310** | **0.917** | 0.160 | **0.301** |
| BM25/keyword baseline | 0.082 | **0.982** | 0.152 | 0.099 | 0.000 | 0.908 |
| no row selection | 0.082 | **1.000** | 0.152 | 0.082 | 0.000 | 0.918 |

Binder v1 is much more precise and accurate than the baselines, but its recall is too low. BM25 and no-selection are effectively include-everything baselines on these collections.

### By family

| family | model P/R/F1 | model abstain | BM25 F1 |
|---|---:|---:|---:|
| catalog | 0.000 / 0.000 / 0.000 | 0.013 | 0.106 |
| order variants | 1.000 / 0.500 / 0.667 | 0.538 | 0.600 |
| rating | 0.500 / 1.000 / 0.667 | 0.944 | 0.054 |
| reviews | 0.435 / 0.476 / 0.455 | 0.733 | 0.400 |

Decision quality (oracle included-set equality): model **4/17**, BM25 **2/17**, no-selection **0/17**. Two model exact matches were wa-148/wa-149 order-variant tasks with one true positive each; wa-22/wa-24 were empty-oracle matches. No catalog task matched.

### Failure examples and modes

No gold answer strings are copied here. Representative row-level failures are in `runs/binder/eval-results.json`:

1. **Catalog false negatives dominate.** Oracle-positive rows in wa-279/wa-280/wa-281/wa-282 are usually predicted `exclude` with 0.55-0.69 confidence, or occasionally abstain just below threshold. Example pattern: wa-281 row `9755`, oracle `requested_product_type`, model `exclude`, confidence 0.637.
2. **Review aspect binding is conservative.** wa-21 has five missing positive rows and zero included rows; most rows abstain as low confidence. wa-387/wa-388 show the opposite failure, over-including review rows that do not affirm the requested aspect.
3. **Order variants are partly correct but fragile.** wa-148/wa-149 exact-match, while wa-146/wa-150 miss the target through abstention or exclusion.
4. **Reason codes are not reliable.** The reason head validation accuracy is only 0.321, and some excluded rows carry the incompatible positive-sounding code `constraint_satisfied`. Treat reason codes as diagnostics, not explanations.
5. **Coverage behavior is conservative.** In live checks, complete collections with row abstentions correctly report population `sufficient: false`; this is contract-correct but means agents receive little usable evidence when the model is uncertain.

Methodological caution: several development iterations were evaluated against the same small held-out set while debugging. The threshold itself was chosen only on validation, and the hard-negative change was motivated by validation slices, but these held-out numbers should still be treated as diagnostic rather than a clean multi-model selection estimate. The entity fence covers URLs, search queries, and numeric product/order/category ids; it does not remove common brand or product-type vocabulary. Thus the evaluation is family/row/entity-id fenced, not brand-vocabulary sterile. Gate 5 or a fresh fenced evaluation is needed for confirmation.

## Latency and size

Idle CPU benchmark of the final int8 ONNX artifact, dynamic-width batches sampled from training-rendered rows:

| rows | p50 ms | p90 ms | max ms |
|---:|---:|---:|---:|
| 1 | 1.04 | 1.05 | 1.21 |
| 8 | 9.14 | 9.18 | 9.21 |
| 32 | 32.73 | 33.84 | 37.27 |
| 128 | 124.57 | 126.36 | 139.25 |
| 256 | **266.51** | **290.50** | **297.78** |

Model size: 17.5 MB fp32 ONNX, **4.47 MB int8 ONNX**. The table above uses rows sampled from training-rendered text. A stricter comparison benchmark on held-out evaluation-shaped rows gives a 256-row mean of 287 ms and p90 of 308 ms for TinyBERT. Thus TinyBERT is inside the target by mean latency but misses a strict p90 interpretation by about 8 ms. The scratch arm is 280/283 ms mean/p90 on the same rows; MiniLM-L6 is 4,015/3,612 ms. Treat the small arms as borderline CPU-shippable, not as having large latency headroom. The latency probe command is `uv run python tools/train_binder.py benchmark --model-dir runs/binder/models/binder-v1`.

Thirty-two-row torch-vs-int8-ONNX parity checks are in `runs/binder/parity-binder-v1*.json`. State-head argmax agreement is 93.75% for TinyBERT and 96.875% for both comparison arms. Mean absolute logits differences are 0.039, 0.007, and 0.044 respectively. This is acceptable for a diagnostic int8 implementation but remains a quantization risk at decision boundaries.

## Tool integration

Implemented surface:

- `grounder_tool/server/model_binder.py`: ONNX Runtime binder implementing the existing `Binder` protocol.
- `binder_from_spec("model:<path>")` in `grounder_tool/server/binder.py`.
- `grounder-mcp --binder model:<path>` validation and server construction.
- `demo/cli_bench.py --grounder-binder model:<path>` pass-through; the teacher driver already passes `BINDER` through unchanged.
- optional dependency extra: `binder = ["onnxruntime", "tokenizers"]`; neither is a default dependency.
- canonical renderer shared by training and inference in `grounder_tool/server/binder_render.py`.
- per-row verdicts expose include/exclude/abstain, confidence, and reason code; output-form normalization remains with deterministic rules.

Scripted live checks on held-out tasks wrote `runs/binder/model-live-check.json`:

| task | rows returned | binding surface |
|---|---:|---|
| wa-281 | 7 | 0 matches, 5 excluded, 2 abstained, population insufficient |
| wa-21 | 12 | all 12 abstained, binder-level `model_abstained` |
| wa-146 | 4 | 0 matches, 1 excluded, 3 abstained, population insufficient |

The raw rows remained present in every response. These checks prove the integration path and conservative sufficiency behavior, but also show the quality problem: no held-out live check produced a positive match.

## Proposed Gate 5 (not yet worth running)

### Offline precheck

Do not spend the 135-attempt agent budget until a candidate passes all of these on the fenced offline set:

- overall include F1 at least **0.40**;
- catalog recall greater than **0** and catalog F1 at least **0.20**;
- exact-set matches at least **4/17**, with at least two non-trivial positive exact matches;
- 256-row int8 CPU p90 at most **300 ms**;
- zero fence overlap.

Binder v1 passes fence checks, is borderline on latency, and fails the quality precheck. MiniLM also fails latency. Therefore the recommendation is to iterate offline first.

### Preregistered in-tool design once the precheck passes

Question: does the learned binder capture enough of the oracle's row-selection/evidence-sufficiency headroom without harming control tasks?

Setup:

- Agent: `codex:gpt-5.6-luna`, reasoning effort low.
- Arms: **R** rules only; **RM** rules + `model:<candidate>`; **RO** rules + oracle.
- Goal context and answer-format rules on in every arm.
- Same 12 positive Gate tasks plus wa-274/wa-231/wa-298 controls, 3 repeats, 135 attempts, same rotation/reset/infrastructure rules as Gate 4b.
- The model directory, dataset hash, renderer hash, confidence threshold, and ONNX hash are frozen in the preregistration before the first agent attempt.

Primary metrics:

- positive task-level official success mean by arm;
- per-family means (catalog, reviews, order variants, rating);
- control success;
- input tokens and tool calls per attempt;
- binder-added latency and binder abstention/sufficiency rates as diagnostics.

Decision rules:

- **Ship candidate for broader evaluation** if RM − R is at least **+8 points**, RM captures at least **35%** of RO − R, gains appear in at least two families, controls drop no more than **5 points** vs R, and input tokens/calls do not increase by more than **10%**.
- **Iterate offline** if RM − R is between **+3 and +8**, if gains are confined to order variants, or if improved success comes with a large abstention-driven token/call cost.
- **Reject this model line** if RM − R is below **+3**, catalog remains at zero, or controls regress by more than 5 points.

Given Gate-4b (R 50.0%, RO 72.2%, oracle headroom +22.2), the +8-point threshold means the model must recover roughly one third of the oracle headroom in tool use, not merely improve offline row metrics.

## Reproduction commands

```sh
uv run python tools/binder_dataset.py check --dataset runs/binder/dataset.jsonl
uv run python tools/train_binder.py train \
  --model-name cross-encoder/ms-marco-TinyBERT-L2-v2 \
  --epochs 6 --learning-rate 2e-5 \
  --out runs/binder/models/binder-v1
uv run python tools/train_binder.py tune-threshold --model-dir runs/binder/models/binder-v1
uv run python tools/train_binder.py benchmark --model-dir runs/binder/models/binder-v1
uv run python tools/binder_eval.py evaluate --model runs/binder/models/binder-v1
uv run python tools/binder_eval.py live-check --model runs/binder/models/binder-v1

# comparison arms
uv run python tools/train_binder.py train \
  --scratch --model-name scratch-bert-l2-h128 --scratch-vocab-size 16000 \
  --epochs 8 --learning-rate 5e-4 \
  --out runs/binder/models/binder-v1-scratch
uv run python tools/train_binder.py train \
  --model-name cross-encoder/ms-marco-MiniLM-L6-v2 \
  --epochs 2 --learning-rate 2e-5 \
  --out runs/binder/models/binder-v1-minilm-l6
uv run python tools/binder_eval.py evaluate \
  --model runs/binder/models/binder-v1-scratch \
  --out runs/binder/eval-results-scratch.json
uv run python tools/binder_eval.py evaluate \
  --model runs/binder/models/binder-v1-minilm-l6 \
  --out runs/binder/eval-results-minilm-l6.json
```

Test coverage added for this round: scratch tokenizer training input, model config shape, scratch metadata, merge behavior with mixed abstentions, MiniLM export token-type handling, and model-binder integration. Full-suite verification is recorded in the final implementation handoff rather than repeated here.

The final training run selected the 0.55 confidence threshold through the validation-only routine and recorded it in `binder-config.json` and `training-metrics.json`.
