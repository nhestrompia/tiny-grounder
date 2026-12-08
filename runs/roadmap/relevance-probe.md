# Offline relevance probe

**Keep the deterministic rules. Neither model passes the offline gate.** Gated MiniLM improves paraphrase recall
and preserves literal recall, but it misses the gain on over-budget snapshots and exceeds the CPU latency limit.
Ettin stays under the latency limit only after the candidate vectors are cached. It does not improve paraphrase
or over-budget recall against the best deterministic method.

2026-12-08. Tool revision: `fb5e78b`. No model training, new relevance head, or production changes.

## Results by slice

Each cell lists **recall@5 / recall@10 / MRR / abstention AUC**. All metrics use a 0 to 100 scale. Counts include
fixtures and public pages.

| Method | Literal: 220 with target, 40 null | Paraphrase: 220 with target, 41 null | Icon: 11 with target, 7 null |
|---|---:|---:|---:|
| Native relevance rules | 99.3 / 99.5 / 98.4 / 99.4 | 28.0 / 29.4 / 22.9 / 57.5 | 45.5 / 54.5 / 46.8 / 60.7 |
| Discovered paths or row order | 88.4 / 91.4 / 81.3 / 79.5 | 23.9 / 26.7 / 16.6 / 52.8 | 27.3 / 36.4 / 28.6 / 60.7 |
| BM25 | 97.0 / 99.6 / 93.7 / 82.0 | 50.9 / 59.0 / 39.0 / 63.5 | 100.0 / 100.0 / 71.2 / 64.3 |
| Exact + BM25 | 98.9 / 100.0 / 98.0 / 98.9 | 50.3 / 58.6 / 38.4 / 63.4 | 100.0 / 100.0 / 71.2 / 64.3 |
| Ettin | 50.0 / 59.1 / 36.2 / 44.1 | 45.1 / 55.4 / 33.1 / 44.2 | 54.5 / 72.7 / 45.0 / 75.0 |
| Gated Ettin | 99.8 / 100.0 / 98.6 / 99.1 | 43.0 / 52.2 / 32.4 / 48.5 | 54.5 / 72.7 / 49.5 / 73.2 |
| MiniLM | 97.4 / 99.1 / 95.4 / 97.1 | 61.1 / 69.5 / 53.0 / 69.5 | 63.6 / 90.9 / 67.6 / 67.9 |
| Gated MiniLM | 99.8 / 100.0 / 98.9 / 99.96 | 58.7 / 66.4 / 51.2 / 67.6 | 63.6 / 90.9 / 67.6 / 66.1 |

The icon AUC uses just 28 comparable pairs, all in `find`. The strong BM25 icon recall does not imply good
abstention or that text ranking can recover a label that the extractor never saw. On the actual `find` status
policy, 19 of 34 null queries had no actionable result. The tool also gave no actionable result on 32 of
106 answerable queries. Of the 74 answerable queries with a strong result, 19 had no relevant ID in the top ten.

## Results by call site

Cells list **recall@5 / recall@10**. The best deterministic column takes the best fixed method at each cutoff.

| Call site | With target | Native relevance rules | Best deterministic | Gated Ettin | Gated MiniLM |
|---|---:|---:|---:|---:|---:|
| `snapshot` | 54 | 64.2 / 64.2 | 67.9 / 68.5 | 62.0 / 62.7 | 72.5 / 76.2 |
| `find` | 106 | 53.4 / 54.7 | 75.1 / 80.2 | 75.1 / 77.4 | 76.0 / 78.3 |
| `open` | 159 | 54.7 / 56.0 | 67.3 / 72.3 | 67.9 / 78.6 | 69.8 / 78.6 |
| Rows | 132 | 81.1 / 81.8 | 88.6 / 93.2 | 75.0 / 77.3 | 94.7 / 96.2 |

- `snapshot` at 500 tokens kept 100% of the annotated literal IDs by mean per query, but 28.4% on paraphrases.
  That check uses the actual packed reply and does not estimate what a model-packed reply would contain.
- Across all 32 answerable `find` misses, MiniLM reached 81.3% and 87.5%, compared with BM25 at 71.9% and 81.3%.
  The gains were 9.4 and 6.3 points. On the five public misses, MiniLM retrieved one more target at both cutoffs.
- `open` paraphrases are the strongest case for a narrow model job. Gated MiniLM reached 42.1% and 56.6%,
  versus BM25 at 31.6% and 42.1%. Those are edge rank gains, not observed navigation success.
- On row paraphrases, gated MiniLM gained 9.1 points at five and 6.1 points at ten over BM25. Both rank only rows
  the extractor already found. Neither repairs missing rows or incorrect column labels.

## Offline gate on public pages

Cells show **Recall@5 / Recall@10** for the best deterministic baseline and the **change in percentage points**
for each model. A single model variant must meet the gate. Bold marks the cases where gated MiniLM falls short.

| Cohort | With target | Best baseline | Ettin | Gated Ettin | MiniLM | Gated MiniLM |
|---|---:|---:|---:|---:|---:|---:|
| `find` misses | 5 | 0.00 / 0.00 | +0.00 / +0.00 | +0.00 / +0.00 | +20.00 / +20.00 | +20.00 / +20.00 |
| Paraphrases | 159 | 37.75 / 45.79 | -9.35 / -4.39 | -9.77 / -6.27 | +9.75 / +11.98 | +8.89 / +10.29 |
| Over-budget `snapshot` | 36 | 60.19 / 61.11 | -37.04 / -37.04 | -3.24 / -3.24 | -1.39 / +3.24 | **-1.39 / +3.24** |
| Literal | 159 | 99.09 / 100.00 | -64.54 / -52.80 | +0.63 / +0.00 | -0.76 / -1.26 | +0.63 / +0.00 |

### CPU cost

Warm tests used an Apple M5, macOS 26.6, and ONNX Runtime 1.32.0 with one CPU inference thread. Each measured
call includes tokenization and ranking. It excludes session start, page capture, and tool response construction.
The 91 candidate pools had a median of 27 IDs and a p95 of 549. The largest contained 3,471 IDs.

| Method | Int8 ONNX, MB | Reused candidates, p50 / p95 ms | Fresh candidates, p50 / p95 ms |
|---|---:|---:|---:|
| Ettin | 17.08 | 0.50 / 2.39 | 37.37 / 1,183.25 |
| Gated Ettin | 17.08 | 0.53 / 2.29 | 34.61 / 1,183.01 |
| MiniLM | 23.02 | 58.52 / 3,013.05 | 58.52 / 3,013.13 |
| Gated MiniLM | 23.02 | 45.94 / 3,061.17 | 45.94 / 3,061.25 |

Gated times cover the 277 requests that ran a model. They exclude the cost of the gate itself. The fresh-candidate
time adds one measured pool preparation to each query for that pool. The reused time skips that step. Only Ettin
can reuse vectors. MiniLM still scores each query and candidate together. On all 539 requests, including rule-only
requests at zero incremental model cost, warm p95 was 1.55 ms for gated Ettin with cached vectors and 1,800.46 ms
for gated MiniLM. Both ONNX files fit within 25 MB, even with their tokenizers. Neither meets the 50 ms p95
limit on fresh candidates. A cache does not change Ettin's recall result.

The results do not support a single scorer across the four call sites. Public misses are small, and fixture windows
often supply fewer than ten candidates. The public pages were not used for task training, but they may appear in
pretraining. No native application was driven for this probe. The results cannot substitute for the roadmap's
oracle and live gates.

## What the probe measures

| Call site | Candidate pool | Deterministic comparison |
|---|---|---|
| `snapshot(text=...)` | Extracted node and row IDs, before pruning | Actual `snapshot_data` priority tuples for node and row projections. A separate check records what the tool kept at its default 500-token budget. |
| `find(text=...)` | Searchable nodes, including the backing nodes for navigation edges, and collection rows | Actual `find_text_data` at both cutoffs. `near_matches` can contribute to recall but do not count as an actionable result. |
| `open` | Extracted visible navigation edges on one captured page or window | `RulesEdgeRanker` and, separately, the discovered-path matcher. Neither run dispatches an edge or verifies arrival. |
| Proposed `read_rows(query=...)` | All extracted rows in the selected collection | The tool has no `query` parameter at this revision. `row_score` from `find` is the relevance rules proxy. Unsorted row order is the no-query control. |

BM25 uses the repo tokenizer and label plus context. Exact + BM25 adds the repo's exact-label tiers. Both retain
source-order ties, including when no term matches. All methods use the same IDs. Snapshot metadata and collection
summaries can consume the real budget, but they are not ranking targets in this probe. Recall at a fixed number of IDs
does not prove that the same targets fit in a 500-token reply.

Ettin starts from [`jhu-clsp/ettin-encoder-17m`](https://huggingface.co/jhu-clsp/ettin-encoder-17m) at
`987607455c61e7a5bbc85f7758e0512ea6d0ae4c`. The repo's existing Ettin path uses a fine-tuned cross-encoder.
This probe does not load its task checkpoint or invent a randomly initialized classifier. It mean-pools the pretrained
encoder, normalizes the vectors, and ranks by cosine similarity. The alternative is the off-the-shelf
[`cross-encoder/ms-marco-MiniLM-L6-v2`](https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2) at
`233902d25c440f23af6f7d6e94d2946bac0bee0a`. It already has a search relevance head trained on MS MARCO. There is no
additional training on this task. Both see the query and `role | label | context`, with up to 64 tokens per input.
Neither receives hrefs, pixels, hidden DOM attributes, or gold labels.

The hybrids keep the deterministic ranking when the native rule is confident. Otherwise, they use the model ranking
for the whole pool. Confidence means a phrase or exact label for `snapshot`, `ok` for `find`, a decisive path or
strong edge match for `open`, and full token overlap for the row proxy. The edge gate keeps exact ties in the
deterministic path rather than asking the model to break them.

## Metric definitions

Recall@K is the mean fraction of relevant IDs in the first K results. Mean reciprocal rank (MRR) uses the first
relevant ID in the full returned ranking. Both exclude null queries. Abstention AUC measures whether the top score
is higher for a query with a target than for a null query. It compares queries within the same call site and gives
half credit for ties. A hybrid treats a confident rule match as more confident than a model result.
No model threshold was fit on this set.

A `find` miss is a query for which `find_text_data` returns `absent` or `near_matches`, with no actionable result.
An incorrect strong match can also miss the target. The operational gate does not route that case to the model.
The gate compares each model variant with the best fixed deterministic method for each public-page cohort and
cutoff. It checks `find` misses and paraphrases, plus over-budget `snapshot` items as specified in the
[roadmap](roadmap-2026-12-cross-surface.md#kill-criteria-per-model-job). The gain must be at least eight percentage
points. The loss on literal items must be at most 0.5 points. The size and warm p95 limits are 25 MB and 50 ms.

## Provenance

| Surface | Literal | Paraphrase or synonym | Icon or unnamed | Total |
|---|---:|---:|---:|---:|
| Web | 217 | 217 | 15 | 449 |
| macOS | 27 | 27 | 2 | 56 |
| Windows | 16 | 17 | 1 | 34 |
| **Total** | **260** | **261** | **18** | **539** |
| With a target | 220 | 220 | 11 | 451 |
| Without a target | 40 | 41 | 7 | 88 |

- 379 items come from 28 public pages: seven English Wikipedia articles, seven Python 3.13 documentation pages,
  four SQLite documentation pages, and ten MDN pages. All returned HTTP 200. A fresh Playwright Chromium context
  opened each URL once and waited at least three seconds between public navigations. The collector checked each host's
  `robots.txt`. It did not sign in, follow candidate links, or visit shopping sites. No Google Chrome was used.
- The first 20 captures blocked external stylesheets. The last eight allowed them. Both groups blocked external scripts,
  media, and fonts. Treat viewport and visibility signals as approximations, especially in the first group.
- 160 items come from 24 fixture sources. Web fixtures cover forms, icon buttons, shadow DOM, navigation, and an ARIA
  grid. macOS uses saved AX cases, Font Book, and Script Editor. Windows uses saved UIA Settings, Explorer, and a tree.
  The three saved snapshot test factories in `tests/test_snapshot_budget.py` share a synthetic stress layout.
- The labels specify exact normalized node names, a DOM-backed icon identity, or a row identified by one or more cells
  in a named collection. The generator resolves these selectors before any model runs. It checks literal containment,
  paraphrase non-containment, and row uniqueness. Equivalent node matches can have more than one relevant ID. Null
  items request a control, destination, or row that is absent from the capture or collection. An icon null represents
  an absent icon rather than an unnamed control.
- The set has 60 `snapshot`, 140 `find`, 177 `open`, and 162 row items. None uses WebArena test-split data or shopping
  gold values. All 11 positive icon cases are on web pages and have some extracted text. This probe does not establish
  performance on controls with no usable accessibility evidence.

Queries, annotations, candidate pools, source URLs, and captured evidence stay in the ignored `runs/relevance-probe/`
directory. `items.jsonl` holds candidate and relevant IDs, annotation selectors, and source keys. `pools.json` joins those
IDs to labels, context, and source evidence. Item SHA-256:
`ecce86724568087828625c8f5f2ee6f356123f57b052b8540295f4717a8f7696`.
Pool SHA-256: `c6c932c0cc7b5d12e3bfbd1dc0d20c671f9dcd6f0611c2a52226f348b8be062f`.

From the worktree with the captures and ONNX files, run the offline commands below. None makes a network request.

```sh
uv run python runs/relevance-probe/build_set.py --score-rules
uv run python runs/relevance-probe/measure.py lexical
uv run python runs/relevance-probe/measure.py ettin
uv run python runs/relevance-probe/measure.py minilm
uv run python runs/relevance-probe/summarize.py
```
