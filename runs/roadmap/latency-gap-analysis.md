# WebArena latency gap analysis

Date: 2026-12-07
Branch: `t3/analyze-competitor-latency`

## Evidence base

The comparison uses the three shared Haiku tasks `wa-149`, `wa-282`, and `wa-387` in `runs/webarena/compare/logs`. Server times below are the sum of `ms` for call events in each `*.server.jsonl`. Non-tool time is raw wall minus those server call times, so it contains model thinking, MCP IPC, agent orchestration, and one-time startup. It is not pure model latency.

The saved HAR/net logs do not include response bodies, so the offline extraction benchmark uses `tests/fixtures/*.html`. Those pages are much smaller than the live Magento pages. Their absolute milliseconds are not representative, but their before/after ratios isolate repeated-extraction overhead.

## Headline decomposition

| arm | raw wall | server tool time | non-tool time | calls | tool chars | est. tool tokens |
|---|---:|---:|---:|---:|---:|---:|
| grounder | 160.2 s | 99.1 s | 61.1 s | 39 | 99,704 | 24,917 |
| pw-mcp-compact | 105.8 s | 60.9 s | 44.9 s | 40 | 52,798 | 13,201 |
| pw-mcp standard | 115.5 s | 51.4 s | 64.1 s | 36 | 215,664 | 53,917 |

Grounder is 54.4 s behind pw-mcp-compact. About 38.2 s of that gap is inside server tool calls. The remaining 16.2 s is non-tool time. Part of the non-tool difference is consistent with larger tool payloads: grounder returned about 1.9x compact's tool characters and estimated tokens. Answer-format and binder overhead were not enabled (`answerformat=off`, `binder=none`).

Per task:

| task | arm | wall | server tool time | non-tool time |
|---|---|---:|---:|---:|
| wa-149 | grounder | 48.8 | 35.4 | 13.4 |
| wa-149 | pw-mcp-compact | 39.6 | 27.9 | 11.7 |
| wa-282 | grounder | 52.1 | 30.0 | 22.1 |
| wa-282 | pw-mcp-compact | 26.9 | 12.3 | 14.6 |
| wa-387 | grounder | 59.3 | 33.7 | 25.6 |
| wa-387 | pw-mcp-compact | 39.3 | 20.7 | 18.6 |

## Server-side operation costs across the three shared tasks

| arm operation | calls | total | mean | max |
|---|---:|---:|---:|---:|
| grounder `open` | 18 | 56.38 s | 3.13 s | 6.33 s |
| grounder `read_rows` | 11 | 42.27 s | 3.84 s | 14.16 s |
| grounder all other tools | 8 | 0.48 s | 0.06 s | 0.23 s |
| compact `browser_navigate` | 16 | 46.98 s | 2.94 s | 4.41 s |
| compact `browser_evaluate` | 12 | 13.52 s | 1.13 s | 7.89 s |
| compact `browser_snapshot` | 6 | 0.26 s | 0.04 s | 0.08 s |

The navigation primitive itself is not the main difference: grounder `open` mean cost is close to compact `browser_navigate`. The large grounder-specific cost is typed collection traversal in `read_rows`, plus redundant extraction inside `open` stability checks.

Notable grounder calls:

| task | call | cost | observation |
|---|---|---:|---|
| wa-149 | `open My Account > My Orders` | 6.33 s | destination navigation plus stability and receipt extraction |
| wa-149 | first `read_rows Orders`, 20 pages | 8.74 s | typed traversal |
| wa-282 | `read_rows`, `max_pages=3` | 6.75 s | static indexing was not eligible at this small bound |
| wa-282 | two `read_rows`, `max_pages=2` | 3.42 + 7.30 s | repeated browser-side traversal |
| wa-387 | `read_rows`, `max_pages=5` | 14.16 s | five serial click/settle/extract transitions |
| wa-793 | one `read_rows` | 128.24 s | pathological readiness/traversal case outside the shared-task set |

Settle waits are not the shared-task hotspot. Grounder settle time totals about 5.8 s across wa-149/282/387. Safety checks are effectively zero. No SQL or code-mode `run` calls occur in these logs, so SQLite load and QuickJS spin-up do not explain this gap. Snapshot/find/done are also negligible.

The grounder server `ready` event occurs after the initial `--start-url` open and takes 2.6-2.7 s per task, versus 0.14-0.28 s for the competitor server. This is not clean evidence of process-start overhead: grounder does real navigation and stability work before ready, while competitors expose much of the equivalent work as an early `browser_navigate` call. It should not be double-counted as an independent gap.

## Root causes found

### 1. Traversal extracted the same state twice per pager transition

The first traversal page was extracted once in `_prepare_query` and again in `_initial_boundary`. After each pager click, `_wait_for_page_change` extracted a candidate page only as a boolean readiness test; `_scan_page` then extracted the same page again. A clean three-page scan therefore used six extractions when three were sufficient.

### 2. Population readiness could poll for five seconds per page

The readiness check looked specifically at `(collection.pager or {}).get("prev_ref")`. Extracted pager metadata can use normalized aliases such as `prev`, `previous`, or nested `refs`. When one of those aliases was present, the raw `prev_ref` lookup failed to recognize the control and treated a loaded page as unfinished. The loop could then poll until `POPULATION_LOAD_TIMEOUT_SECONDS` (5 s) on every transition. The same bug existed in initial pager detection.

### 3. `open` stability polling performed extractions that could never succeed

`_extract_opened_stable` started with an empty fingerprint, required two identical fingerprints, and required `elapsed >= 0.5`. The wait predicate extracted immediately on every 0.1 s poll even when the elapsed-time predicate was still false. Depending on extraction cost, explicit URL opens commonly performed several full DOM extractions. Navigation had the same shape with `elapsed >= 0.25`.

The measured settle component of explicit opens was only about 0.16-0.19 s, while total explicit URL opens were usually 2.06-3.45 s. The difference is dominated by navigation, DOM extraction, serialization, and stability polling rather than the configured settle wait.

### 4. The extraction JavaScript was recompiled for every extraction

`extract_page_sync` sent the full `dom.js` source wrapped in a new arrow function on every `page.evaluate`. The browser had to parse/compile the same extractor repeatedly even when the document had not changed.

### 5. Small `max_pages` traversals miss the static-catalog fast path

`static_catalog_population` is only attempted when `max_pages >= DEFAULT_TRAVERSE_MAX_PAGES` (20). The expensive wa-282 (`max_pages=2/3`) and wa-387 (`max_pages=5`) calls therefore used live clicks even when the pager exposed deterministic numeric page URLs.

A bounded static-index change was evaluated but not shipped in this branch: a partial static scan can create a continuation cursor while the live browser remains on page one, so resuming through the existing click-based cursor path would read the wrong population position. Making this fast path safe requires a cursor format that records the static page ordinal/URL and resumes static indexing directly.

### 6. Larger receipts increase model-side latency

Grounder's shared-task tool payloads were about 99.7 k characters versus 52.8 k for compact Playwright MCP. This does not affect server `ms`, but it plausibly contributes to the 16.2 s non-tool gap through prompt serialization, cache writes, and model decoding/attention. Standard Playwright MCP shows the same effect in the other direction: its server time is low, but its very large payloads give it grounder-like non-tool time.

## Implemented speedups

1. **Install the extractor once per document.** `WebAdapter` now adds an init script that stores the extractor as `window.__grounderExtractV1`; extraction evaluates the cached function. Non-adapter direct use bootstraps it lazily, preserving the public extraction API.
2. **Reuse the already extracted query boundary.** `read_rows` passes the initial `Page` from `_prepare_query` into traversal instead of extracting it again.
3. **Reuse successful page-change candidates.** `_wait_for_page_change` returns the accepted page and the scan consumes it instead of extracting again.
4. **Use normalized pager controls in readiness checks.** `pager_prev()` now governs initial-pager and population-readiness decisions, matching the rest of traversal.
5. **Remove impossible early stability samples.** The stability predicates do not extract before the minimum stability elapsed time. Initializing the comparison fingerprint/signature from the first extraction removes one mandatory extra comparison sample. The standard open stability floor is now 0.25 s rather than 0.5 s.
6. **Keep extraction commits coherent during traversal.** Candidate extraction goes through the core `_extract` path, so a reused accepted transition page is the same committed page/state observed by the rest of the server.

## Offline before/after benchmark

Harness: `uv run python tools/latency_microbench.py --repeat 7 --extract-cost-ms 50`.
Artifacts: `runs/roadmap/latency-microbench-before.json` and `runs/roadmap/latency-microbench-after.json`.

Synthetic orchestration uses a scripted adapter with 50 ms per extraction. This isolates extraction count and polling behavior, not real Magento DOM size:

| scenario | before | after | change |
|---|---:|---:|---:|
| explicit `open` extraction calls | 5 | 2 | -60% |
| explicit `open` wall | 596.9 ms | 434.2 ms | -27.2% |
| three-page traversal extraction calls | 6 | 3 | -50% |
| three-page traversal wall | 350.3 ms | 169.0 ms | -51.7% |

Across the small HTML fixtures, the median of per-fixture median timings changed as follows:

| stage | before | after | change |
|---|---:|---:|---:|
| browser evaluate/extraction JSON | 3.170 ms | 0.528 ms | -83.3% |
| full `extract_page_sync` | 3.225 ms | 0.523 ms | -83.8% |

The fixture pages are tiny, so most of this difference is fixed JavaScript compile/evaluate overhead. On Magento the absolute extraction cost will be higher because DOM walking scales with page size. The important production saving is therefore the combination of fewer full extractions and less repeated compile overhead, not the fixture absolute milliseconds.

cProfile on the synthetic harness shows remaining time dominated by deliberate `time.sleep` waits (the scripted extraction cost plus stability/poll deadlines), not Python record construction or query execution.

## Regression evidence

Focused offline tests:

```text
uv run pytest -q tests/test_extract.py tests/test_server_query_traversal.py tests/test_round6_static_population.py
91 passed in 31.57s
```

Full offline suite:

```text
uv run pytest -q -k 'not live'
1310 passed, 27 skipped, 18 deselected, 22 failed in 382.49s
```

The 22 failures are environmental worktree failures, not regressions in the changed paths: missing ignored `runs/` benchmark/evidence/Windows-UTM assets and the pinned competitor ChromeDriver cache. Representative missing paths are `runs/gaps/ledger.json`, `runs/webarena/compare/tasks.yaml`, `runs/evidence/pages-all/...`, `runs/windows/utm/...`, and `.cache/competitors/chromedriver/...`. The focused extraction/traversal/static-population tests all pass.

## Ranked remaining fixes

1. **Cursor-aware static indexing for small `max_pages`.** Implement static continuation state (next numeric page/URL plus row fingerprints) and resume static indexing rather than live clicking. Expected saving: roughly 3-10 s for the observed wa-282 pattern and 8-12 s for the 14.16 s wa-387 call, depending on page count and network cache. This is the largest remaining server-side win.
2. **Trim query/open receipts.** Keep machine-useful next-call and coverage data, but move verbose evidence behind explicit detail levels. Target compact-MCP payload volume. Expected saving: several seconds of non-tool/model time across three tasks; current upper bound is about 8-16 s, but attribution is indirect.
3. **Add real extraction timing fields.** `extract_ms` is currently always `0.0` in benchmark logs. Time browser evaluate, JSON parse/records construction, traversal wait, static fetch, and click dispatch separately. Expected saving: none directly, but it prevents future guesses.
4. **Adaptive stability exit.** Replace fixed floors with a network-quiet/DOM-mutation-quiet signal when available, while retaining the current bounded fallback. Expected saving: up to about 0.25 s per open plus any avoided extra extraction, but only safe after measuring Magento late-render behavior.
5. **Batch or pipeline independent explicit detail-page opens** only when the agent truly needs independent pages. This is an API/agent-shape change, not a transparent server optimization.

## Expected impact of this branch

The shipped changes should reduce every live-click traversal by one extraction per page and every standard explicit open by at least one full extraction, with additional savings when pager metadata previously triggered the 5 s readiness loop. On the shared-task mix, a conservative expectation is a meaningful fraction of the 42.3 s `read_rows` total plus several seconds from the 56.4 s `open` total. The wa-793-style pathological case can benefit much more because the pager-alias bug could impose repeated 5 s waits.
