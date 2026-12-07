# Binder v2/v3 catalog-selection iteration

Date: 2026-12-07
Branch: `exp/model-uniqueness`
Status: **not ready for Gate 5**. The best validated arm is close, but held-out catalog F1 remains **0.391 vs the 0.40 bar**, and exact-set behavior is still weak.

## Gate-5 readiness bar

Target: catalog F1 > 0.40, overall F1 > 0.40, include precision >= 0.5, and 256-row CPU p90 latency <= about 300 ms.

Best operational arm: `runs/binder/models/binder-v2-precision-hybrid` (a calibration probe on the best v2 checkpoint)

| Measure | Held-out result | Bar | Status |
|---|---:|---:|---|
| Overall include precision | 0.621 | >= 0.5 | pass |
| Overall include recall | 0.316 | - | - |
| Overall include F1 | 0.419 | > 0.40 | pass |
| Catalog include precision | 0.600 | - | - |
| Catalog include recall | 0.290 | - | weak |
| Catalog include F1 | 0.391 | > 0.40 | **fail narrowly** |
| Exact-set tasks | 4 / 17 | - | weak |
| 256-row CPU p90 | 254 ms | <= ~300 ms | pass |
| ONNX size | 17.5 MB fp32 / 4.48 MB int8 | small arm | pass |

The BM25 and no-selection baselines both have overall F1 about **0.152** (recall near 1.0, precision about 0.082), so the model is well above the trivial baselines but not yet reliable enough for catalog binding.

## What changed

### Data and fencing

- Added catalog-shaped synthetic groups in `tools/binder_synth.py`:
  - 50-300 rows per collection.
  - Product-type, brand+type, genuine-vs-compatible, single-unit, price+attribute, and missing-attribute shapes.
  - Marketplace-style long titles, varied brand casing/punctuation, type-before-brand titles, typed price/rating/review fields, query-shaped collection labels, and complete/incomplete coverage metadata.
  - Hard negatives for accessories, parts, refills, compatible/for-use-with listings, bundles, near-name brands, wrong types, device distractors, sponsored noise, and price failures.
  - Exact labels by construction; negative reason codes are consistent with the failure type.
- Fixed a generator variable collision that accidentally used the collection kind (`cards`/`catalog`) as the goal kind during labeling. This had made pack/bundle and attribute constraints inconsistent in one intermediate dataset.
- Removed incoherent broad hypernym goal surfaces after testing. For example, bare `headphones` goals conflicted with wired-headphone negatives when the underlying positive type was Bluetooth headphones.
- Kept fence checks active. Synthetic rows are checked against `runs/binder/eval-url-fence.json`; crawl rows are checked by URL and entity id. Dataset construction fails closed on held-out families/tasks.
- Label-consistency filtering currently drops 154 LLM rows: 148 exclude rows with positive/abstain reason codes and 6 include rows with negative reason codes.
- Fixed `binder_family` in `grounder_tool/server/binder_render.py`: catalog collections containing a `review_count` column are no longer misclassified as review collections. This changed validation threshold calibration materially.

### Real train-safe catalog extraction and LLM v2 prompts

- Dynamic collections: 133 collections, 4,528 rows, 46 collections with at least 20 rows.
- Static catalog extraction: 199 collections after resumable offsets; useful because dynamic extraction timed out on many targets.
- Combined canonical input collections: **238 collections, 12,812 rows** in `runs/binder/llm-collections-v2-combined.jsonl`. Canonicalizing listing-view URLs and dropping high-containment subsets removed redundant crawls.
- Final prompts: **213 usable prompts** in `runs/binder/llm-prompts-v2.jsonl`, sha256 `841b10ec845f580d63da4a9bec30a6aa783f04c40312c0dd7e9663e766f27cf3`; maximum prompt size is 108 rows and validation found no fenced product hits.
- Estimated labeling cost:
  - about **1.225M input tokens**,
  - about **0.641M-0.935M output tokens**,
  - about **1.866M-2.160M total tokens**.
- `tools/binder_llm_run.sh` now uses `runs/binder/llm-prompts-v2.jsonl` and `runs/binder/llm-responses-v2.jsonl` by default.

Run labeling with:

```bash
bash tools/binder_llm_run.sh
```

After responses exist, the one-command rebuild/retrain path is:

```bash
bash tools/binder_v2_pipeline.sh
```

The pipeline parses `runs/binder/llm-responses-v2.jsonl`, rebuilds the dataset, trains scratch and TinyBERT-L2 arms, retunes both on validation through the quantized ONNX path, and evaluates them without overwriting the earlier v2 artifacts. `BINDER_V2_INCLUDE_LOSS` defaults to 0 because the strongest empirical tiny arm used ranking loss plus source weighting without the extra binary include loss.

### Experimental weak real-row labels

A train-safe heuristic silver-label pass over real collections was implemented and tested as a possible bridge before LLM v2 labels. It emitted **451 rows** (250 include / 201 exclude) across exact product-type and brand+type goals. The audit caught and fixed obvious false positives, but manual inspection still found debatable boundary labels, especially broad `usb charger` cases such as power strips, wall outlets, alarm-clock/sofa features, car chargers, and charger-plus-battery bundles.

The resulting v8 experiment failed badly: validation ONNX tuning selected catalog threshold 0.76, held-out catalog recall/F1 fell to **0.000**, and even a diagnostic probe at the earlier 0.69 catalog threshold produced no catalog inclusions. This is evidence that weak heuristic real-row labels are not high-quality enough and can reinforce exactly the wrong type-boundary behavior. Silver generation is therefore **opt-in only** (`BINDER_V2_SILVER=1` / `--silver`) and is not part of the default pipeline.

### Objective, calibration, and inference

- Added group-aware ranking loss with margin alongside the three-way row-state head.
- Added optional binary include loss; experiments did not show it helping held-out precision.
- Added source weighting: catalog-shaped synthetic rows upweighted, noisy shop crawl/LLM rows downweighted, and synthetic near-miss negatives weighted strongly.
- Validation splitting is collection-grouped and stratified; the whole `shop_category_filter` area plus hash-held search-query families are forced into validation.
- Added validation-only family threshold selection with a minimum include-precision constraint. Thresholds are stored in `binder-config.json` and used by `grounder_tool/server/model_binder.py`.
- Corrected threshold tuning to measure validation scores through the quantized ONNX inference path rather than the PyTorch training path. This removes train/serve skew in future calibrations; on current v2 data it also exposes how differently the validation and held-out catalog distributions behave.
- Raised maximum input length to 384 tokens. The current clean v2 dataset remains below that: p99 about 235 approximate tokens, max about 336.
- Training and inference share the same bounded renderer. A renderer parity test covers family classification and inference input shape.
- 256-row CPU latency is within budget for the main tiny arms: best v2 p90 **254 ms**, v5 **269 ms**, v6 **281 ms**.

## Held-out results

All rows below use the same fenced 17-task held-out evaluation. P/R/F1 are include metrics.

| Arm | Overall P | Overall R | Overall F1 | Catalog P | Catalog R | Catalog F1 | Exact sets | Notes |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| v2 fixed weighted TinyBERT-L2, legacy pre-fix calibration artifact | 0.524 | 0.386 | **0.444** | 0.600 | 0.290 | **0.391** | 3/17 | same checkpoint family; not the preferred current calibration |
| v2 precision-hybrid calibration probe | **0.621** | 0.316 | 0.419 | 0.600 | 0.290 | **0.391** | **4/17** | tighter reviews/order thresholds; useful diagnostic, not the primary validated calibration |
| v2 catfix validation retune | 0.395 | **0.561** | **0.464** | 0.600 | 0.290 | **0.391** | 2/17 | better overall F1, but overall precision below bar |
| v2 control TinyBERT-L2, v1 data only | **1.000** | 0.035 | 0.068 | 0.000 | 0.000 | 0.000 | 4/17 | exact-set count is deceptive: almost no positive selections |
| v2 control scratch, v1 data only | 0.153 | 0.333 | 0.210 | 0.085 | 0.161 | 0.111 | 0/17 | grouped-split control with new objective but no catalog v2 data |
| v2 initial TinyBERT-L2, v1 + catalog synth | 0.280 | 0.123 | 0.171 | 0.000 | 0.000 | 0.000 | 2/17 | pre-renderer/pre-include-score calibration arm |
| v2 initial scratch, v1 + catalog synth | 0.246 | 0.281 | 0.262 | 0.000 | 0.000 | 0.000 | 0/17 | pre-renderer/pre-include-score calibration arm |
| v2 fixed unweighted tiny | 0.531 | 0.298 | 0.382 | **0.833** | 0.161 | 0.270 | 2/17 | too little catalog recall |
| v3 tiny realweight | 0.442 | 0.333 | 0.380 | 0.571 | 0.129 | 0.211 | 2/17 | high precision, poor recall |
| v3 tiny synthweight | 0.300 | 0.421 | 0.350 | 0.206 | 0.226 | 0.215 | 2/17 | false positives increase |
| v3 tiny catalog-weighted | 0.347 | 0.456 | 0.394 | 0.304 | 0.226 | 0.259 | 2/17 | extra weighting did not fix type boundaries |
| v4 realistic/hypernym probe | 0.303 | 0.474 | 0.370 | 0.205 | 0.258 | 0.229 | 2/17 | exposed label inconsistency in broad hypernyms |
| v5 typed/realistic rows | 0.136 | 0.561 | 0.219 | 0.074 | 0.452 | 0.128 | 2/17 | recall rises, precision collapses |
| v6 corrected non-broadening realism | 0.134 | 0.614 | 0.220 | 0.080 | 0.548 | 0.140 | 1/17 | still poor score ordering |
| v6 precision-weighted | 0.139 | **0.719** | 0.233 | 0.095 | **0.742** | 0.168 | 2/17 | proves recall is available but wrong-type negatives score too high |
| v7 sparse hard-negative tiny | 0.471 | 0.140 | 0.216 | 0.000 | 0.000 | 0.000 | 2/17 | validation threshold too high; diagnostic score sweep is more informative |
| v8 silver real-row tiny | 0.583 | 0.123 | 0.203 | 0.000 | 0.000 | 0.000 | 2/17 | validation ONNX tuning selected 0.76 catalog threshold; weak labels over-suppressed real positives |
| v2 fp32 ONNX calibrated probe | 0.358 | 0.421 | 0.387 | 0.556 | 0.161 | 0.250 | 1/17 | fp32 p90 277 ms; quantization changes operating behavior |
| v1 scratch L2/H128 baseline | 0.200 | 0.632 | 0.304 | 0.155 | 0.484 | 0.234 | 2/17 | scratch arm remains inferior |
| BM25 baseline | 0.082 | 0.982 | 0.152 | - | - | - | - | near-trivial include-everything behavior |
| no-selection baseline | 0.082 | 1.000 | 0.152 | - | - | - | - | same ordering as BM25 at row level |

Direct data controls are not a simple “synthetic data alone fixed it” story. The v1-only TinyBERT control selects almost nothing; the first v1+synthetic arms also select nothing in catalog because they predate the renderer/include-score correction. The useful comparison is therefore the full corrected stack: catalog-shaped data, renderer parity, include-score decisioning, source weighting, ranking loss, and validation calibration together. Within that stack, the weighted TinyBERT arm is the only one approaching the catalog bar.

## Failure analysis

1. **The blocker is score ordering, not simply threshold choice.**
   On the best v2 arm, catalog threshold sweeps show F1 about 0.333 at 0.65, 0.391 at 0.69, and 0.171 at 0.75. Lower thresholds add many wrong-type rows before recovering enough positives; higher thresholds lose almost all recall.

2. **Wrong-type real titles score like positives.**
   Sony receivers, Blu-ray players, speakers, cameras, Nike running shoes, socks, and non-slide footwear receive include scores around 0.68-0.84. Correct positives often score only about 0.48-0.70. The model recognizes brand and broad electronics/footwear similarity but does not reliably enforce the requested product type.

3. **Recall can be increased easily, but precision collapses.**
   The v6 precision-weighted arm reaches catalog recall 0.742, yet catalog precision is only 0.095. This means the training data does teach broad marketplace inclusion patterns, but it does not teach the fine type boundary needed on real titles.

4. **Template-only hard negatives do not transfer far enough.**
   Synthetic wrong-type/device negatives are numerous and strongly weighted, and validation performance on synthetic rows is good. The errors appear on messier real titles with product-line names, compatibility phrases, interrupted type phrases, marketplace punctuation, and mixed device vocabulary.

5. **The first broad-hypernym attempt was label-inconsistent.**
   A goal such as bare `headphones` can semantically include wired headphones even when the underlying case was generated for Bluetooth headphones. That experiment was corrected. The corrected non-broadening v6 data still fails, so broad hypernyms are not the main remaining problem.

6. **Sparse hard-negative balancing works on negatives but suppresses positives.**
   v7 lowered the synthetic positive rate to about 8% and emphasized wrong-type/device/accessory/compatible negatives. Held-out wrong-type maximum scores fell to about 0.53 (from about 0.84), so the negative-side intervention works. However most correct charger and headphone positives also fell below 0.35. The failure is now asymmetric coverage of real positive surface forms rather than negative density alone.

7. **Existing v1 LLM labels are useful but not sufficient.**
   They contain many rating, numeric-threshold, single-item, brand-only, and broad-product goals, but not enough exact brand+type goals with realistic hard negatives. Validation metrics by source remain weak: tiny arms typically have LLM-source include precision around 0.315 despite high recall.

8. **The evaluation labels contain some noisy or debatable rows.**
   In the Anker charger collection, a third-party charger cord is marked positive while some plausible Anker wall/wireless charger rows are marked negative. This lowers the achievable ceiling, but it does not explain the systematic high scores for obvious wrong-type Sony electronics and Nike footwear.

9. **Quantization is not a free accuracy change.**
   fp32 ONNX latency still passes (256-row p90 about 277 ms), but the fp32-calibrated probe reaches only catalog F1 0.250. The int8 artifact has better held-out recall, partly because quantization shifts scores upward. That is useful operationally but not a stable basis for Gate 5.

10. **Family and ONNX calibration are now correct but cannot overcome overlap.**
   Before the renderer fix, catalog validation rows were calibrated under the review-family threshold. After the fix, the catalog threshold is selected properly. ONNX-path validation tuning is stricter still (catalog threshold about 0.73) and reduces held-out catalog recall, confirming that the validation distribution is easier or differently biased than the fenced catalog rows. Threshold movement cannot fix the underlying positive/negative score overlap.

11. **Heuristic silver labels are not a substitute for high-quality supervision.**
   The v8 silver arm collapsed catalog recall to zero. The real-row heuristic had residual type-boundary noise: feature-bearing products (for example a sofa or alarm clock with a USB charging port) could be positive, while legitimate car/wall charger forms could be negative or ambiguous. Training on that signal made real positive score ordering worse rather than better.

12. **The negative-side lesson remains useful, but only when paired with correct positives.**
   Sparse hard negatives and silver negatives both reduce wrong-type scores. Without accurate positive examples for real marketplace title variants, the same signal suppresses correct products. This strengthens the case for LLM v2 labels rather than more hand-written type rules.

## Recommendation

Do **not** proceed to Gate 5 yet. The model is close numerically, but the catalog failure is structural rather than a 0.009 calibration gap.

Next highest-value step:

1. Run the prepared LLM v2 labeling command above.
2. Rebuild with `bash tools/binder_v2_pipeline.sh`.
3. Evaluate the tiny arm with `tools/binder_eval.py` on the same fenced evaluation.
4. Prefer the tiny arm only if it beats catalog F1 0.40 with overall precision at least 0.5; otherwise do not add larger models. Instead inspect the new LLM labels for consistency and add a small, manually reviewed real-row regression set. Do not use the experimental silver labels by default; v8 shows they are too noisy.

The synthetic generator and extraction/prompt infrastructure are now in place. The missing ingredient is high-quality real-row supervision for exact brand+type and type-boundary decisions. v7 shows that negative density alone is insufficient, and v8 shows that noisy heuristic positives are actively harmful; the LLM v2 labels must cover real positive surface variation while preserving hard negatives.

## Verification

- Focused coverage includes 21 synthetic-generator tests, 18 dataset/consistency tests, 18 training objective/calibration tests, 9 silver-label tests, 2 renderer-family tests, and 2 static-catalog parser tests.
- Pipeline dry run: `BINDER_V2_SKIP_TRAIN=1 bash tools/binder_v2_pipeline.sh` passed dataset construction and leakage checks. The default clean dataset now has **29,295 rows** (19,402 LLM / 9,571 synthetic / 322 teacher; no silver rows) and 154 contradictory LLM labels dropped.
- Shell syntax checks passed for `tools/binder_v2_pipeline.sh` and `tools/binder_llm_run.sh`; `git diff --check` is clean.
- Final full suite: **1507 passed, 4 skipped, 1 warning** in 435.94 seconds (`runs/binder/pytest-final.log`).
