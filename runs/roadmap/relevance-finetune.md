# Ettin relevance fine-tune

**FAIL. Keep the deterministic ranker as the default.** Fine-tuning improves the standalone encoder, but the rules-first int8 hybrid gains no recall on actionable `find` misses. It also falls short on paraphrases and over-budget snapshots. It passes the literal, CPU latency, and size limits.

## Data card

| Split and source | Pages or captures | Candidate pool entries | Queries |
|---|---:|---:|---:|
| Train: Rust Book and Cargo Book | 5 | 436 | 228 |
| Train: Go documentation | 5 | 735 | 237 |
| Train: PostgreSQL documentation | 5 | 474 | 234 |
| Train: Kubernetes documentation | 5 | 9,742 | 237 |
| Validation: Django documentation | 3 | 1,715 | 144 |
| Validation: Sphinx documentation | 3 | 1,735 | 138 |
| Test: frozen Wikipedia, Python, SQLite, and MDN | 28 | Frozen probe pools | 379 |
| Test: frozen web, macOS AX, and Windows UIA fixtures | 24 | Frozen probe pools | 160 |
| Test: fresh Flask and pandas documentation | 6 | Six captures | 41 |

The 936 training queries cover 312 sampled candidates, with one literal query, one paraphrase, and one goal per candidate. Each query has two same-page hard negatives. The 282 validation queries include 18 absent-target queries. Claude Sonnet 5.5 wrote the training and validation queries from public candidate text. The CLI ran in a temporary directory with tools and MCP disabled. A separate GPT-family author wrote the fresh evaluation set before model scoring: 17 literal and 24 paraphrase queries, including six absent targets. The icon items all come from the frozen probe.

The collector used Playwright Chromium. It checked `robots.txt`, spaced page navigations by at least three seconds, loaded each URL once, and blocked scripts, stylesheets, and other subresources. It did not sign in or follow candidate links. Five captured Git manual pages used GPL text, so they and their generated queries were excluded from every split. See the [source licences](../../docs/data-licenses.md). The run did not use WebArena, Magento, Mind2Web, ESCI, new native captures, or user documents.

The site fence includes redirect checks and keeps all probe sites and fixtures out of training and validation. Both frozen input checksums match the [probe report](relevance-probe.md). Normalization leaves 904 unique training phrasings and 561 unique evaluation phrasings. Seven of the evaluation phrasings also occur in training. All seven are literal. No other evaluation phrasing reaches 0.90 normalized character-sequence similarity to a training query. This checks fine-tuning data only. Pretraining overlap is unknown.

## Training

The shared encoder starts from pretrained Ettin-17M at `987607455c61e7a5bbc85f7758e0512ea6d0ae4c`. It uses masked mean pooling and cosine similarity. InfoNCE uses in-batch negatives plus same-page hard negatives. It masks equal-label alternatives rather than using them as negatives. Training reshuffles batches each epoch, with seed 41, on Apple MPS.

| Epoch | InfoNCE loss | Validation nonliteral MRR |
|---|---:|---:|
| 1 | 3.735 | 21.78 |
| 2, selected | 2.146 | 26.43 |
| 3 | 1.203 | 25.58 |

The fp32 and int8 exports set separate abstention thresholds from validation only. The int8 threshold was 0.7291. It rejected all 18 validation nulls but kept a correct result in the top five on only 10.2% of the 176 answerable nonliteral validation queries. The fp32 export also rejected all 18 nulls and kept a correct result on 18.8%. The small null sample limits this calibration.

## Quality

Each metric cell shows **recall@5 / recall@10 / MRR / abstention AUC**, on a 0 to 100 scale. The main table includes all 580 queries. A dash means there are no comparable positive and absent-query pairs within the same call site.

| Ranker | All items | Literal | Paraphrase | Icon |
|---|---:|---:|---:|---:|
| Exact + BM25 | 75.9 / 81.6 / 69.2 / 81.7 | 99.0 / 100.0 / 98.4 / 99.9 | 51.8 / 62.4 / 39.9 / 67.3 | 100.0 / 100.0 / 75.8 / 66.1 |
| Zero-shot Ettin int8 | 53.1 / 63.8 / 40.2 / 43.6 | 55.4 / 66.2 / 40.9 / 44.4 | 50.8 / 61.0 / 39.3 / 45.3 | 54.5 / 72.7 / 45.0 / 75.0 |
| Fine-tuned Ettin int8 | 73.1 / 81.6 / 61.1 / 64.8 | 85.3 / 93.1 / 75.7 / 72.8 | 61.0 / 70.1 / 46.6 / 61.5 | 72.7 / 81.8 / 58.9 / 53.6 |
| Gated zero-shot int8 | 75.9 / 81.6 / 69.2 / 79.9 | 99.0 / 100.0 / 98.4 / 99.2 | 51.8 / 62.4 / 39.9 / 57.0 | 100.0 / 100.0 / 75.8 / 82.1 |
| Gated fine-tuned int8 | 75.5 / 81.4 / 69.2 / 78.6 | 99.0 / 100.0 / 98.4 / 99.4 | 50.9 / 62.0 / 39.9 / 63.9 | 100.0 / 100.0 / 71.2 / 67.9 |

| Call and slice | Target / absent | Exact + BM25 | Zero-shot int8 | Fine-tuned int8 | Gated zero-shot int8 | Gated fine-tuned int8 |
|---|---:|---:|---:|---:|---:|---:|
| `snapshot`, literal | 31 / 3 | 100.0 / 100.0 / 100.0 / 100.0 | 36.6 / 41.4 / 34.1 / 25.8 | 88.2 / 96.8 / 68.1 / 71.0 | 100.0 / 100.0 / 100.0 / 100.0 | 100.0 / 100.0 / 100.0 / 100.0 |
| `snapshot`, paraphrase | 31 / 4 | 45.7 / 50.0 / 43.1 / 83.5 | 34.9 / 36.0 / 35.4 / 66.9 | 50.5 / 58.1 / 46.5 / 31.5 | 45.7 / 50.0 / 43.1 / 66.9 | 42.5 / 50.0 / 43.0 / 31.5 |
| `find`, literal | 55 / 13 | 99.2 / 100.0 / 100.0 / 100.0 | 65.4 / 65.6 / 47.9 / 43.6 | 79.7 / 88.3 / 74.0 / 76.8 | 99.2 / 100.0 / 100.0 / 100.0 | 99.2 / 100.0 / 100.0 / 100.0 |
| `find`, paraphrase | 55 / 16 | 45.5 / 54.5 / 33.6 / 60.4 | 54.7 / 58.4 / 41.8 / 35.7 | 57.4 / 61.7 / 44.1 / 55.8 | 45.5 / 54.5 / 33.6 / 51.8 | 45.5 / 54.5 / 33.6 / 58.4 |
| `find`, icon | 4 / 7 | 100.0 / 100.0 / 87.5 / 66.1 | 100.0 / 100.0 / 62.5 / 75.0 | 100.0 / 100.0 / 70.8 / 53.6 | 100.0 / 100.0 / 87.5 / 82.1 | 100.0 / 100.0 / 87.5 / 67.9 |
| `open`, literal | 80 / 9 | 100.0 / 100.0 / 100.0 / 100.0 | 51.2 / 71.2 / 37.0 / 45.6 | 97.5 / 97.5 / 90.1 / 87.9 | 100.0 / 100.0 / 100.0 / 100.0 | 100.0 / 100.0 / 100.0 / 100.0 |
| `open`, paraphrase | 81 / 10 | 32.1 / 50.6 / 26.6 / 73.0 | 44.4 / 65.4 / 34.5 / 43.0 | 58.0 / 74.1 / 43.2 / 70.0 | 32.1 / 50.6 / 26.6 / 67.3 | 32.1 / 50.6 / 27.2 / 75.7 |
| `open`, icon | 7 / 0 | 100.0 / 100.0 / 69.0 / - | 28.6 / 57.1 / 35.0 / - | 57.1 / 71.4 / 52.1 / - | 100.0 / 100.0 / 69.0 / - | 100.0 / 100.0 / 61.9 / - |
| Rows, literal | 71 / 15 | 97.2 / 100.0 / 94.6 / 99.8 | 60.6 / 71.8 / 42.8 / 45.8 | 74.6 / 90.1 / 64.1 / 60.0 | 97.2 / 100.0 / 94.6 / 98.1 | 97.2 / 100.0 / 94.6 / 98.6 |
| Rows, paraphrase | 71 / 17 | 81.7 / 87.3 / 58.4 / 66.8 | 62.0 / 69.0 / 44.6 / 51.7 | 71.8 / 77.5 / 52.4 / 63.1 | 81.7 / 87.3 / 58.4 / 52.8 | 80.3 / 85.9 / 58.1 / 63.4 |

The evaluator replays current deterministic call sites on the saved pages. Each model reranks up to 32 candidates from Exact + BM25, with the lexical tail retained. The hybrid keeps Exact + BM25 when a call's rule is confident. Otherwise it promotes only candidates above the validation threshold. It computes recall as the mean fraction of annotated targets retrieved. AUC ranks target-present against absent queries within each call site. It does not measure how often the chosen threshold answers correctly.

The model scores the same frozen candidate pools, which can be broader than the actual snapshot projections. `open` scores measure edge suggestions, not navigation success. Row scores use a selected collection, not SQL. The offline replay does not prove that a candidate fits in the packed reply or that ranking alone can fix extraction. On the 18 fresh answerable paraphrases, standalone fine-tuned int8 reaches 63.9 / 63.9 recall, compared with 36.1 / 58.3 for Exact + BM25. The gated int8 run returns to 36.1 / 58.3.

| Int8 minus fp32, all items | Recall@5 | Recall@10 | MRR | AUC |
|---|---:|---:|---:|---:|
| Zero-shot | -0.05 | -0.74 | -0.18 | -0.38 |
| Gated zero-shot | 0.00 | 0.00 | 0.00 | -0.14 |
| Fine-tuned | +0.92 | +0.55 | +0.92 | +0.23 |
| Gated fine-tuned | -0.21 | +0.31 | -0.21 | -0.27 |

## CPU latency and size

Times are p50 / p95 in milliseconds on Apple M5, macOS 26.6, with ONNX Runtime using one CPU thread. The timed rank request includes lexical scoring, shortlist selection, tokenization, candidate encoding on cache misses, and model ranking. It excludes page capture and response construction. The last column includes session and tokenizer setup but excludes Python imports and process start. A same-revision request can still encode new shortlist candidates. A fresh-revision request has no cached candidate vectors. The bundle size includes the tokenizer and, for the fine-tuned int8 bundle, the threshold metadata.

| Variant | Bundle, decimal MB | Same revision | Fresh revision | Gated warm, routed fresh revision | First request with lazy load |
|---|---:|---:|---:|---:|---:|
| Zero-shot fp32 | 69.49 | 1.45 / 27.71 | 22.10 / 30.76 | 20.41 / 31.83 | 77.58 / 85.23 |
| Zero-shot int8 | 19.21 | 1.43 / 29.30 | 23.78 / 33.00 | 22.00 / 33.20 | 82.20 / 84.27 |
| Fine-tuned fp32 | 69.49 | 1.46 / 27.61 | 22.12 / 30.70 | 20.40 / 30.79 | 79.34 / 81.79 |
| Fine-tuned int8 | 19.21 | 1.43 / 29.59 | 23.72 / 33.24 | 21.94 / 33.97 | 83.46 / 85.57 |

The gated fine-tuned int8 path reaches 0.39 / 8.18 ms on same-revision requests and 0.39 / 32.30 ms on fresh-revision requests when rule-only queries count. The warm gate uses the stricter p95 of the 246 model-routed requests with no cached candidate vectors: 33.97 ms. The int8 ONNX file is 17.08 MB. The bundle is 19.21 MB.

## Offline gate

The gate uses held-out public pages only, which include both the frozen and the fresh web pages. It takes the best fixed deterministic method for each cohort and cutoff. It requires gains of 8 points at both cutoffs on misses, paraphrases, and over-budget snapshots. It permits at most 0.5 points of literal loss and requires a 25 MB bundle and a 50 ms warm p95.

| Cohort | With target | Best deterministic R@5 / R@10 | Gated tuned int8 R@5 / R@10 | Change in points | Result |
|---|---:|---:|---:|---:|---|
| `find` misses without an actionable result | 5 | 0.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | Fail |
| Paraphrase | 177 | 38.72 / 50.33 | 37.38 / 49.44 | -1.33 / -0.89 | Fail |
| Over-budget `snapshot` | 44 | 61.74 / 64.77 | 59.47 / 64.77 | -2.27 / 0.00 | Fail |
| Literal | 176 | 99.04 / 100.00 | 98.61 / 100.00 | -0.43 / 0.00 | Pass |

The model learned a better ranking than zero-shot Ettin, but that improvement did not survive the rules-first gate. Do not turn on the model by default. This run did not try a cross-encoder or run agent benchmarks.

## Reproduction

The `tools/relevance_data.py`, `tools/train_relevance.py`, and `tools/eval_relevance.py` modules accept `--help`. The default paths are `runs/relevance-finetune` for private artifacts and `runs/relevance-probe` for the original captures and zero-shot ONNX exports. Training needs a local copy of the pinned pretrained checkpoint in the Hugging Face cache or at `--checkpoint`. The evaluator writes `results.json` with the fp32 and int8 results for every call, slice, and origin. The hand-authored fresh annotations stay in the ignored run directory. Their SHA-256 is `48257bc351ba8cd9acc6a6b0a788e54c8bf9f41824e8fd9368231b5941836729`.

```sh
uv run --extra train python -m tools.relevance_data capture
uv run --extra train python -m tools.relevance_data label
uv run --extra train python -m tools.train_relevance
uv run --extra train python -m tools.eval_relevance
```

The experimental server flag is `TINY_GROUNDER_RELEVANCE_MODEL=runs/relevance-finetune/model`. The loader reads the local int8 graph, tokenizer, and validation threshold only at the first eligible request. It scores at most 32 candidates per request, with at most 32 tokens each and a revision-local cache. Model output from `find(text=...)` stays a near match. `open` uses it only for suggestions that cannot dispatch. The row hook ranks supplemental rows in the expanded `find(subgoal=...)` path. It does not change `read_rows`, SQL, or binder results.
