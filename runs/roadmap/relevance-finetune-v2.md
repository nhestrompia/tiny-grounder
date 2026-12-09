# Ettin relevance fusion and retraining

**V1 fusion: FAIL. Keep the deterministic ranker as the default.** Neither
fusion method met the quality gate at any call site. `open` met the latency
and literal limits, but its paraphrase recall gain was less than 8 points.

## V1 fusion without retraining

The run uses the same int8 Ettin-17M checkpoint and 580 held-out items as
[V1](relevance-finetune.md). It pins exact labels after Unicode, punctuation,
and case normalization. It scores the BM25 top K and every candidate that
BM25 scores at zero. Below the model threshold, lexical candidates still
rank and candidates with no lexical score do not receive a model promotion.

Only the 282 Django and Sphinx validation queries choose the method, weight,
K, and cosine threshold. The search tests K = 32 and 64 and both reciprocal
rank fusion (RRF, constant 60) and a linear blend. The linear blend scales
BM25 by `score / (1 + score)` and cosine by its distance above the threshold.
The selection favors at least 20% nonliteral model coverage, then no more
than 0.5 points of validation literal loss. It maximizes the mean of
nonliteral recall and absent-query model abstention. Validation reuses
pre-encoded vectors. Held-out rankings use the uncached runtime encoder.

| Method | K | Model weight | Cosine threshold | Validation R@5 / R@10, nonliteral | Validation model abstentions, absent |
|---|---:|---:|---:|---:|---:|
| RRF, selected | 32 | 0.50 | 0.65 | 40.34 / 55.68 | 15 / 18 |
| Linear | 32 | 0.90 | 0.65 | 39.77 / 56.25 | 15 / 18 |

### Held-out quality

Cells show **recall@5 / recall@10 / MRR / abstention AUC** on a 0 to 100 scale.
The table includes web and fixture items. A dash means there is no comparable
target-present and absent pair. `open` scores edge suggestions, not navigation
success. The snapshot and row pools can be larger than the runtime output.

| Call and slice | Target / absent | Exact + BM25 | RRF | Linear |
|---|---:|---:|---:|---:|
| All items | 486 / 94 | 75.87 / 81.58 / 69.21 / 81.75 | 76.15 / 81.40 / 69.65 / 73.58 | 75.94 / 81.40 / 69.26 / 73.58 |
| Literal | 237 / 40 | 98.97 / 100.00 / 98.38 / 99.92 | 98.97 / 99.58 / 98.36 / 91.32 | 98.97 / 99.58 / 97.71 / 91.32 |
| Paraphrase | 238 / 47 | 51.75 / 62.39 / 39.85 / 67.28 | 52.32 / 62.43 / 41.43 / 60.31 | 51.90 / 62.43 / 41.21 / 60.31 |
| Icon | 11 / 7 | 100.00 / 100.00 / 75.76 / 66.07 | 100.00 / 100.00 / 61.67 / 53.57 | 100.00 / 100.00 / 63.18 / 53.57 |
| `snapshot`, literal | 31 / 3 | 100 / 100 / 100 / 100 | 100 / 100 / 100 / 100 | 100 / 100 / 100 / 100 |
| `snapshot`, paraphrase | 31 / 4 | 45.70 / 50.00 / 43.12 / 83.47 | 42.47 / 46.77 / 42.67 / 31.45 | 42.47 / 46.77 / 41.70 / 31.45 |
| `find`, literal | 55 / 13 | 99.19 / 100.00 / 100.00 / 100.00 | 99.19 / 100.00 / 100.00 / 99.44 | 99.19 / 100.00 / 100.00 / 99.44 |
| `find`, paraphrase | 55 / 16 | 45.45 / 54.55 / 33.60 / 60.40 | 47.93 / 55.61 / 36.70 / 50.11 | 47.93 / 55.61 / 37.00 / 50.11 |
| `find`, icon | 4 / 7 | 100.00 / 100.00 / 87.50 / 66.07 | 100.00 / 100.00 / 70.83 / 53.57 | 100.00 / 100.00 / 87.50 / 53.57 |
| `open`, literal | 80 / 9 | 100.00 / 100.00 / 100.00 / 100.00 | 100.00 / 100.00 / 100.00 / 99.86 | 100.00 / 100.00 / 100.00 / 99.86 |
| `open`, paraphrase | 81 / 10 | 32.10 / 50.62 / 26.58 / 73.02 | 35.80 / 52.47 / 30.55 / 70.00 | 35.80 / 53.70 / 29.97 / 70.00 |
| `open`, icon | 7 / 0 | 100.00 / 100.00 / 69.05 / - | 100.00 / 100.00 / 56.43 / - | 100.00 / 100.00 / 49.29 / - |
| Rows, literal | 71 / 15 | 97.18 / 100.00 / 94.61 / 99.81 | 97.18 / 98.59 / 94.53 / 79.34 | 97.18 / 98.59 / 92.36 / 79.34 |
| Rows, paraphrase | 71 / 17 | 81.69 / 87.32 / 58.43 / 66.78 | 78.87 / 85.92 / 56.97 / 64.21 | 77.46 / 84.51 / 57.07 / 64.21 |

### Gate and latency

The gate uses held-out web items. Each delta uses the best fixed deterministic
method for that cohort and cutoff, not always Exact + BM25. Timing uses all
items and includes BM25, tokenization, candidate encoding, and ranking with
the ONNX session already loaded. It excludes page extraction and response
construction. Both methods abstain from model promotion on 72 of 94 absent
items. The int8 graph is **17.08 MB**, and the runtime bundle is **19.21 MB**.

| Call | Paraphrase delta, RRF R@5 / R@10 | Paraphrase delta, linear R@5 / R@10 | Literal delta, both R@5 / R@10 | Uncached p95, RRF / linear | Verdict |
|---|---:|---:|---:|---:|---|
| All | 0.00 / -0.28 | -0.56 / -0.28 | -0.43 / -0.57 | 492.53 / 481.77 ms | FAIL |
| `snapshot` | -4.55 / -4.55 | -4.55 / -4.55 | 0.00 / 0.00 | 2397.88 / 2406.59 ms | FAIL |
| `find` | 0.00 / -0.89 | 0.00 / -0.89 | 0.00 / 0.00 | 465.80 / 413.17 ms | FAIL |
| `open` | +4.35 / +2.17 | +4.35 / +3.62 | 0.00 / 0.00 | 41.56 / 40.99 ms | FAIL |
| Rows | -3.28 / -1.64 | -4.92 / -3.28 | -1.64 / -1.64 | 427.21 / 432.04 ms | FAIL |

Neither method retrieves a target on the five actionable `find` misses.
Both lose 2.27 points at both cutoffs on the 44 over-budget snapshot items.
Full zero-score candidate encoding is expensive when a snapshot has hundreds
or thousands of candidates. The small `open` pools avoid that cost, but the
gain in ranking is still below the gate. The V1 fusion run uses no query
generation and costs $0 in model API spend.

## V2 data and results

**V2 fusion: FAIL at all four call sites.** The new checkpoint preserves
literal recall, but fusion does not improve held-out paraphrase or miss recall.
Warm `open` and row ranking meet the latency limit. `snapshot` and `find` do not.

### Data card

| Split | Web sites | Web pages | Desktop captures | Candidate entries | Queries |
|---|---:|---:|---:|---:|---:|
| Train | 20 | 154 | 7 | 48,868 | 8,048 |
| Validation | 3 | 17 | 1 | 2,166 | 955 |
| Held-out evaluation | 5 | 28 | 2 | 10,487 | 68 |
| Total | 28 | 199 | 10 | 61,521 | 9,071 |

The page and candidate counts cover all captures. Queries cover 150 train
captures, all 18 validation captures, and 17 held-out captures. Training includes
technical docs, government portals, Bootstrap and U.S. Web Design System
form examples, CodeMirror examples, and saved macOS AX and Windows UIA
records. Mermaid Live produced three captures but no accepted training queries.
The held-out set includes Wikipedia, GitHub issue, pull request, and release
lists, Data.gov, OpenStreetMap, and MDN including its playground. Font Book
and Windows Explorer are held out by app. The
[source licenses](../../docs/data-licenses.md) distinguish training sources from
evaluation-only sources. The manifest and capture summary list the sources and
their fixed splits.

Playwright Chromium loaded each URL at most once and spaced top-level
navigations at each host by at least three seconds. The collector checked
`robots.txt`, blocked redirects and third-party requests, and did not follow links
or submit forms. It allowed same-origin scripts and styles on selected app
pages. That still limits what the capture can show from a SPA. It did not
open live desktop apps or use shopping, WebArena, or Magento data.

Claude Sonnet 5.5 wrote 3,138 train queries. Gemini 4 Neon Medium wrote 4,910.
Both used isolated CLI sessions without user MCP servers or tool calls. The set
has 2,152 literal, 2,065 paraphrase, 2,000 goal, and 1,831 terse agent queries.
Each train query has two distinct same-page hard negatives. Validation
includes 54 absent-target queries. The label spend is **$7.25** at recorded
CLI rates: $1.94 Claude and $5.31 Gemini, including unsuccessful paid attempts.

A GPT-family author wrote the 68 evaluation queries from held-out captures
before scoring. They include 25 literal, 32 answerable paraphrase, and 11
absent-target queries. There are no icon items in this new set. The V2
evaluation does not reuse the V1 test set because V2 reassigns some V1 test
sites to training. No site or app crosses V2 splits. Across 8,392 distinct
train and validation phrasings, no nonliteral evaluation query has an exact
match or reaches 0.90 normalized character-sequence similarity. Two of 67
distinct evaluation phrasings match exactly. Both are literal labels. The
check does not cover Ettin's pretraining data.

### Training and tuning

Ettin-17M starts from the same pinned pretrained revision as V1.
Three InfoNCE epochs on Apple MPS produce held-out validation MRR of
54.94, 54.85, and 53.37. The validation score selects epoch 1.
The int8 ONNX graph is **17.08 MB**, and the fusion bundle is **19.21 MB**.

Both validation-selected methods use a BM25 K of 64 and a cosine
threshold of 0.65. RRF uses a model weight of 0.50. The linear search
selects a weight of 1.00, the model-only endpoint after pinning and
shortlist selection. Both score 64.97 / 78.86 on validation nonliteral
R@5 / R@10, with no literal loss. They abstain on 51 of 54 validation
absent queries and promote model results on 26.85% of answerable nonliteral
validation queries. RRF is the selected method on the validation tie.

### Held-out quality

Quality cells use the same metrics as the V1 table. The V2 methods have the
same held-out metrics, so the table gives a single fusion column. Higher
abstention AUC does not imply better retrieval.

| Call and slice | Target / absent | Exact + BM25 | RRF and linear |
|---|---:|---:|---:|
| All items | 57 / 11 | 66.67 / 73.68 / 57.29 / 83.65 | 66.67 / 73.68 / 57.29 / 89.74 |
| Literal | 25 / 0 | 100.00 / 100.00 / 100.00 / - | 100.00 / 100.00 / 100.00 / - |
| Paraphrase | 32 / 11 | 40.62 / 53.12 / 23.92 / 71.35 | 40.62 / 53.12 / 23.92 / 82.02 |
| `snapshot`, literal | 7 / 0 | 100.00 / 100.00 / 100.00 / - | 100.00 / 100.00 / 100.00 / - |
| `snapshot`, paraphrase | 7 / 1 | 14.29 / 14.29 / 6.32 / 78.57 | 14.29 / 14.29 / 6.32 / 57.14 |
| `find`, literal | 7 / 0 | 100.00 / 100.00 / 100.00 / - | 100.00 / 100.00 / 100.00 / - |
| `find`, paraphrase | 7 / 4 | 14.29 / 14.29 / 6.71 / 71.43 | 14.29 / 14.29 / 6.71 / 78.57 |
| `open`, literal | 6 / 0 | 100.00 / 100.00 / 100.00 / - | 100.00 / 100.00 / 100.00 / - |
| `open`, paraphrase | 9 / 2 | 33.33 / 66.67 / 24.60 / 77.78 | 33.33 / 66.67 / 24.60 / 88.89 |
| Rows, literal | 5 / 0 | 100.00 / 100.00 / 100.00 / - | 100.00 / 100.00 / 100.00 / - |
| Rows, paraphrase | 9 / 4 | 88.89 / 100.00 / 50.31 / 66.67 | 88.89 / 100.00 / 50.31 / 86.11 |

### Gate and latency

Both methods abstain on all 11 absent queries and lose no literal recall.
Both fail the +8-point gate at both cutoffs. Timings are in milliseconds on
Apple M5 and macOS 26.6. ONNX runs on one CPU thread. These are warm requests
with uncached candidate encoding, as in the V1 fusion replay.

| Call | Web paraphrase targets | Best deterministic R@5 / R@10 | RRF and linear R@5 / R@10 | Uncached p95, RRF / linear | Verdict |
|---|---:|---:|---:|---:|---|
| All | 27 | 29.63 / 44.44 | 29.63 / 44.44 | 549.44 / 542.01 | FAIL |
| `snapshot` | 6 | 0.00 / 0.00 | 0.00 / 0.00 | 1935.23 / 1637.64 | FAIL |
| `find` | 6 | 0.00 / 0.00 | 0.00 / 0.00 | 950.42 / 950.99 | FAIL |
| `open` | 8 | 25.00 / 62.50 | 25.00 / 62.50 | 35.15 / 32.62 | FAIL |
| Rows | 7 | 100.00 / 100.00 | 85.71 / 100.00 | 32.67 / 26.32 | FAIL |

The one actionable `find` miss remains a miss. The 12 over-budget snapshot
targets stay at 50.00 recall at both cutoffs. Row source order reaches 100
on this small slice, so a gain of 8 points is impossible there. V2 covers
more UI types, but it is not a matched test against V1. The small holdout
and low miss count do not support a broad claim about paraphrase quality.
They are enough to say this run does not pass. Full zero-score candidate
encoding also rules out enabling this mode for wide pools.

## Reproduce

With the original ignored V1 run and probe directories in place:

```sh
uv run python -m tools.eval_relevance_fusion
```

For V2, keep captures, the annotations, and generated labels under the
ignored V2 run directory:

```sh
uv run python -m tools.relevance_data_v2 capture
uv run python -m tools.label_relevance_v2 --pilot-only
uv run python -m tools.label_relevance_v2 --workers 8
uv run --extra train python -m tools.train_relevance --protocol v2 --work runs/relevance-finetune-v2
uv run python -m tools.eval_relevance_fusion --protocol v2 --work runs/relevance-finetune-v2 --out runs/relevance-finetune-v2/fusion
```

The held-out annotation file is `fresh-annotations.json`, SHA-256
`a4ec1bb2cf1b409a4fe6c6c01863c64b8120e0426e997409daca934c97bc53b0`.
The local outputs include the capture summary, label counts, spend records,
leakage checks, validation grid, and all per-slice metrics. Data and weights
are not part of the commit.

The runtime reads the `fusion` settings only when
`TINY_GROUNDER_RELEVANCE_MODEL` points to the new `model` bundle. With no flag,
the tools use deterministic ranking. A V1 bundle without fusion settings
keeps the original gate. Fusion does not let model-only `find(text=...)`
results supply a `next_call`, and it does not change which `open` edges can
dispatch.
