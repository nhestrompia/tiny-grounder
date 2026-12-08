# Roadmap 2026-12: cross-surface tool first, one gated model bet

Date: 2026-12-08. It replaces the binder track (binder-v1.md, binder-v2.md) as the plan of record.

## Goal (owner)

"Build the best, cheapest and fastest tool for any agent to use computers, desktop apps and browsers." Tool and model
ship together because targeted offline small models can be powerful. That bet must be proven on web, macOS and Windows,
not on WebArena shopping alone.

## How we got here

This plan came out of a three-round critical review with Gemini 4 Neon. Its claims were spot-checked against the code
before acceptance.

- **The exact-set row binder is dropped as the model job.**
  - v2 reached held-out catalog F1 0.39. Calibrated on validation and quantized, it falls to about 0.22.
  - The held-out catalog set has 31 positives and has been used for model selection, so it is exhausted.
  - The oracle's `expected_cardinality` sufficiency (`grounder_tool/server/binder.py`) is information no learned model
    has, so Gate 4b's headroom is an upper bound.
  - A 0.40 F1 bar is meaningless for an exact-set consumer.
- **Training bugs found** in `tools/train_binder.py`. They are kept for reference and fixed before any reuse:
  - the ranking loss uses the raw include logit instead of include minus exclude;
  - batches are built once and reused every epoch;
  - the input render departs from the `[CLS] q [SEP] p [SEP]` pretraining shape.
- **The BM25 baseline in `tools/binder_eval.py`** counts every row with a positive score as an include. Top-K recall
  was never measured.
- **The current tool gaps matter more than any model:**
  - macOS and Windows adapters have no screenshot or click-at fallback (`ax.py`, `uia.py`);
  - every macOS action spawns `axdump` (about 0.9 s per action);
  - Windows UIA has no live receipts;
  - `snapshot` over budget trims by position, not relevance (`snapshot.py`).

## Phases

### Phase 0: tool fundamentals (no training, no agent quota)

1. Persistent macOS AX helper instead of an `axdump` spawn per call, plus bounded action batching that fails closed
   on drift. Target: macOS single action p50 under 120 ms.
2. Live Windows UIA verification in the UTM VM (`docs/windows-vm.md`), plus `key` support.
3. On-demand visual fallback, with no ML yet:
   - window and element-crop screenshots;
   - OS-native OCR;
   - opt-in `click_at` under the safety policy when the AX tree exposes nothing.
4. `snapshot` budget trimming by relevance: lexical and structural priority for the focused subtree, interactive
   controls, `text=` matches and the active view, not preorder tail chopping.
5. Non-Magento web extraction audit (half a day): GitLab, Reddit, Map and a few SPAs. Measure segmentation, and
   dropped or unnamed query-critical columns.

**Exit:**
- live macOS, Windows and non-Magento web checks are green;
- macOS action p50 is under 120 ms;
- `snapshot(text=..., budget=...)` never drops exact lexical matches.

### Phase 1: cross-surface benchmark and tool-only baseline

- **15-task canary** (5 web, 5 macOS, 5 Windows), then a **57-task milestone**:
  - web: WebArena-Verified GitLab, Reddit and Map, plus some shopping;
  - macOS: a MacAgentBench subset plus Electron apps;
  - Windows: apps in the UTM VM.
- **Comparators:**
  - stock Playwright MCP, agent-browser or Chrome DevTools MCP;
  - Microsoft Hybrid Computer Use;
  - Windows-MCP;
  - a screenshot computer-use baseline.
- **Metrics:** verified success, input tokens per success, wall time per success, install size and cold start.
- A cross-surface gap ledger classifies each failure as:
  - missing structure;
  - bad budget compression;
  - paraphrase or icon miss;
  - action or planning error.
- Start with the canary. The milestone costs about 340 attempts, so run it only at release points.

### Phase 2: the model bet, one rules-gated relevance scorer

- **Design:**
  - one single-head `(query, candidate) -> relevance + abstain` scorer;
  - 17M–35M pretrained encoder, int8 ONNX up to 25 MB, lazy-loaded, warm p95 at most 50 ms;
  - shared by four call sites: `snapshot` over-budget pruning, `find` lexical misses, `open` edges and
    `read_rows(query=...)`;
  - it runs only when the surface overflows the budget or lexical confidence is low.
- **Order:**
  1. Oracle ceiling on the canary.
  2. A probe of the existing Ettin-17M with no new data.
  3. Train only if headroom remains. Training uses the bug fixes, GUIrilla and desktop walks, Mind2Web and ESCI.

### Phase 3 (conditional)

- **Visual AX-gap detector:** the existing `tools/ui_detector.py` plus OCR. Only if missing structure accounts for at
  least 15% of desktop failures or at least 25% of tokens.
- **Packaging:**
  - Python 3.13+;
  - a prebuilt `axdump`;
  - lazy model download;
  - a `doctor` command.

## Kill criteria per model job

1. **Oracle gate:** an oracle must add at least +5 pts success, or cut tokens or time per success by at least 15%,
   without regressing the others. Otherwise the tool alone is enough for that job.
2. **Offline gate:** on unseen apps and sites, the model must beat the best lexical or structural baseline by at least
   +8 pts recall@K on miss and over-budget items. It may lose at most 0.5 pts on literal items, and must meet the
   latency and size limits. Otherwise ship rules only.
3. **Live gate:** tool plus model must beat the tool alone by at least +5 pts success, or by at least 10%
   tokens per success, on at least two agent families. Wall time may rise at most 5%, with no regression for either
   family. If it helps only small local agents, it ships opt-in under `--profile small`.

## Stopped or parked

- **Binder v2+, Gate 5 and exact-set binding: stopped.** Reusable pieces:
  - the ONNX wrapper (`model_binder.py`);
  - quantized-ONNX calibration;
  - the leakage fence tooling.
- **Catalog LLM labelling: paused** at 52 of 213 prompts. The completed responses are frozen as a future evaluation
  slice. ESCI covers e-commerce supervision if needed.
- **Multi-head model suites, from-scratch pretraining, and Magento-specific heuristics: stopped.**

## Decision log

### 2026-12-08: text relevance scorer stopped for web (kill gates 1 and 2)

- **Offline gate (gate 2): FAIL three times.**
  - Zero-shot Ettin and MiniLM (`relevance-probe.md`).
  - Fine-tuned Ettin v1 with a rules-first gate (`relevance-finetune.md`).
  - Score fusion on v1 and a retrained v2 on 8,048 two-family queries (`relevance-finetune-v2.md`). No call site reached +8 pts. `open` came closest at +4.4.
- **Oracle gate (gate 1): FAIL** on the 5-task web canary (`canary-run-2-oracle.md`).
  - A perfect relevance scorer gave Sonnet no change and Gemini 17% fewer tokens and less time.
  - GPT oracle attempts lost on the `done` answer/result bug, which confounds that family.
  - Canary run 1 had zero failures from missing structure, budget compression or paraphrase misses.
- **Shipped instead:** deterministic Exact + BM25 ranking (paraphrase recall@5 28% → 51% on the probe). The model code stays opt-in behind `TINY_GROUNDER_RELEVANCE_MODEL` and is off by default.
- **Next model bet:** the Phase 3 visual AX-gap detector. It is gated on the macOS and Windows canary failure mix: missing structure must account for at least 15% of desktop failures.
