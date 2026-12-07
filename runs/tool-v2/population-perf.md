# Complete-population read performance report

Date: 2026-12-07
Branch: `exp/model-uniqueness` (working tree only; no commit created)

## Result

The price-filtered WebArena Men catalog (`price=50-130`, 1,751 rows, 146 pages) now completes a full static population read in **52.838 s end to end** on this machine. The default 45 s population budget intentionally splits that into:

- first `read_rows`: **46.085 s**, 132/146 pages, 1,596/1,751 rows, `complete=false`, `stop_reason=time_budget`, with a copyable continuation call;
- continuation: **6.753 s**, resumes at static URL index 131 (page 133) and completes all 146 pages / 1,751 rows;
- identical repeat after completion: **0.310 s**, complete from the session population cache with zero pages fetched;
- sandboxed `run` script calling `rows()` after completion: **0.467 s**, complete and cache-backed.

The 1,325-row `sony` search catalog (37 pages at 36 rows/page) completes in **37.039 s** on first read and repeats in **0.249 s** from cache. All live checks passed; receipts are in `runs/tool-v2/population-perf.json`.

The same filtered-Men population read measured **122.824 s** before the change, so the full logical read is **2.32x faster**. More importantly, callers are no longer blocked for an unbounded multi-minute read: the default budget caps the first call at about 45 s and returns honest partial coverage instead of silently truncating.

## Profile breakdown

Baseline profile, same filtered Men population:

| phase | before |
|---|---:|
| population `read_rows` wall clock | 122.824 s |
| browser-context static fetch/extraction batches | 122.543 s |
| initial page extraction | 0.090 s |
| SQLite load + SQL execution | 0.240 s |
| binder / answer-format | 0 s |

Final profile, full 146-page population (first read plus continuation):

| phase | after |
|---|---:|
| first read + continuation wall clock | 52.838 s |
| bounded same-origin network fetching | 50.140 s |
| batched browser parsing + call overhead | 2.139 s |
| initial page extraction | 0.141 s |
| SQLite load + SQL execution | 0.743 s across three SQL reads (about 0.25 s/read) |
| structured `rows()` query after cache hit | 0.242 s |
| binder / answer-format | 0 s in this workload |

Binder and answer-format work were genuinely zero in the reproduced wa-793 configuration: the run config records `grounder_binder='none'`, `grounder_answer_format='off'`, and `grounder_context='off'`. They were not the cause of the multi-minute reads.

The dominant cost before and after is page retrieval from Magento, not SQL, typing, answer-format, or binder work. Before the change, fetching ran inside the browser context in large serial batches: three batches of 50/50/45 URLs took 43.810 s, 40.805 s, and 37.928 s. After the change, bounded server-side HTTP fetching and batched parsing retrieve all 145 following pages in 50.140 s of network time and 2.139 s of parse/call overhead.

A separate 24-page concurrency probe on distinct Men catalog pages showed that raising fan-out beyond 12 does not speed this local Magento instance:

| concurrency | seconds for 24 pages | pages/s |
|---:|---:|---:|
| 8 | 17.714 | 1.35 |
| 12 | 16.955 | 1.42 |
| 16 | 18.042 | 1.33 |
| 20 | 17.069 | 1.41 |

The implementation therefore uses a bounded fan-out of 12 rather than hammering the site with concurrency that does not help.

## What changed

### 1. Bounded direct static fetching

- New `grounder_tool/server/static_http.py` fetches same-origin HTML with `httpx` outside the browser.
- Fetching is bounded by concurrency, byte count, scheme/origin checks, and a per-request timeout.
- Redirects are followed manually only while they remain same-origin, so cookies are never forwarded to a cross-origin redirect target.
- Browser cookies and the browser user-agent are copied into same-origin request headers for authenticated/catalog-compatible pages.
- `WebAdapter.fetch_static_collections` now uses this transport and parses successful documents through the unchanged inert collection extractor in one batched browser evaluation. Failed fetches never enter parsing.
- Static fan-out is 12. Population indexing probes with 8 pages, then adapts batches up to 36 pages using measured pages/s and remaining budget.

### 2. Wall-clock population budget

- New `population_time_budget_seconds` option, default **45.0 s**, validated in the range 1–300 s.
- Threaded through MCP `read_rows`, structured reads, SQL reads, continuation calls, and sandboxed `run`/`rows()`.
- When the budget expires, coverage reports `complete=false`, `pages_seen`, `pages_expected`, rows seen/total, `stop_reason='time_budget'`, and evidence stating that the budget stopped the read.
- The implementation checks the budget between batches; it never discards rows already gathered and never marks partial data complete.

### 3. Resumable static-index continuation

- Static continuation state carries the population cache key, next URL index, pages seen, errors, and serialized rows as a cache-eviction backstop.
- Continuation resumes at the population URL position, not by clicking the browser pager.
- Continuation guidance is copyable and now includes the surface id, cursor, SQL text when present, max-pages setting, and population budget.
- SQL cursors are canonicalized with their SQL text, so a cursor created by one SQL query cannot be replayed against another.
- Fixed the SQL `read_rows` path to actually pass cursors into `sql_query`; previously a SQL continuation could only make progress accidentally through the cache.

### 4. Per-session population cache

- New `StaticPopulationCache` (LRU, 8 entries) lives on `GrounderCore`.
- Keys include extractor version, canonical surface URL without the page parameter, collection id/kind/label/columns, active filter/sort, total, and a visible-content fingerprint.
- Repeated structured reads, SQL reads, and sandboxed `rows()` calls reuse gathered pages. Once complete they fetch zero pages and return in about a quarter of a second on the live catalog.
- Population-affecting navigation changes naturally miss the key because URL/filter/sort/total/visible rows are part of it. Unrelated surface revisions do not invalidate the immutable captured population.

### 5. Honest coverage and no silent truncation

- `row_bound` is explicitly incomplete when the traverse row cap truncates a larger population.
- Fetch/extraction failures are counted in coverage evidence and prevent `complete=true`.
- `static_fetch_incomplete` remains distinct from `time_budget` and `row_bound`.
- Global structured sort/extremum protection still rejects incomplete non-SQL coverage; SQL responses carry `winner_definitive=false` plus partial-coverage evidence rather than presenting partial rows as complete.

## Regression check on recent merges

- The latency branch (`4dd91f1`) did not touch the static population transport or static extractor. It reduced repeated extraction in open/traversal paths, so it was not the source of the slow population reads.
- The hard-task branch added review-count extraction and stronger row links. Those additions add some per-page parse work, but the final profile shows parse/call overhead is only **2.139 s across 146 pages**, versus **50.140 s of network time**. They are not the primary cost.
- The original wa-793 logs confirm the real failure mode: unfiltered Men catalog reads stopped at the 250-page static cap after roughly 3000/7648 rows and took **211.933 s**, **211.665 s**, and **210.849 s**; the sandboxed `rows()` call took **77.186 s**. Binder and answer-format were off in that run.

## Verification

### Unit tests

`uv run pytest -q tests/test_round6_static_population.py`:

```text
11 passed
```

Coverage includes:

- numeric pagination URL inference and canonical `/index/` paths;
- rejection of changed non-numeric query parameters and AJAX endpoints;
- complete static indexing without pager clicks;
- time-budget partial coverage with copyable continuation;
- resume at the correct static page after cache eviction;
- SQL cursor binding and rejection of a cursor replayed with different SQL;
- population-cache hit and invalidation on changed visible content;
- explicit `row_bound` incomplete coverage;
- sandbox `rows()` cache reuse;
- sandbox `rows()` honoring `population_time_budget_seconds`.

`uv run pytest -q tests/test_round6_static_population.py tests/test_round6_extraction.py`:

```text
16 passed
```

`uv run pytest -q tests/test_static_http.py`:

```text
2 passed
```

### Live WebArena receipts

`uv run python tools/check_population_perf.py` writes `runs/tool-v2/population-perf.json`. Final checks:

```text
men_first_has_honest_coverage: true
men_time_budget_stop: true
men_continuation_or_repeat_complete: true
men_repeat_complete_from_cache: true
men_repeat_fast: true
run_rows_uses_cache: true
sony_first_has_honest_coverage: true
sony_continuation_or_first_complete: true
sony_repeat_cache_hit: true
all_checks_passed: true
```

### Caller/replay checks

```text
uv run python tools/naive_caller_check.py
dead_end_count: 0
positive_accepted_or_interpreted: 39/39
negative_helpful_rejections: 7/7
```

```text
uv run python tools/replay_explore128_actions.py
rows: 141
now-succeeds: 6
now-interpreted: 130
helpful-error-with-options/copyable-fix: 5
dead ends: 0
```

### Full suite

```text
uv run pytest -q
1390 passed, 4 skipped in 435.15s
```

## Files

- `grounder_tool/server/static_http.py` — bounded same-origin HTTP transport.
- `grounder_tool/server/population_cache.py` — per-session resumable population cache.
- `grounder_tool/server/static_population.py` — budgeted/adaptive static indexing, coverage, cache and cursor state.
- `grounder_tool/server/query_api.py`, `snapshot_first.py`, `mcp_app.py`, `code_mode.py` — budget/cursor plumbing through reads and sandbox rows.
- `grounder_tool/server/web.py`, `web_js.py` — direct fetch plus batched inert parsing.
- `tests/test_round6_static_population.py` — synthetic regression coverage.
- `tests/test_static_http.py` — transport ordering, cookie/user-agent parity, and cross-origin redirect refusal.
- `tools/check_population_perf.py` and `runs/tool-v2/population-perf.json` — live verification harness and receipts.

## Remaining boundaries

- Static indexing requires an inferrable same-origin numeric pager. Other populations still use the click-based traversal path.
- The pre-existing static planner safety cap is 250 pages. Very large populations beyond that cap remain explicitly `static_fetch_incomplete`; the new budget/cursor path does not silently extend the cap.
- A fetch batch cannot be cancelled mid-batch, so the wall-clock budget is enforced at batch boundaries and can overrun slightly on a slow server.
- The cache key can detect population changes visible in URL/filter/sort/total/first-page content. A backend change deeper in the population that leaves all of those unchanged is not knowable without refetching; this is the deliberate immutable-population tradeoff.

## Review fix

- Server-side fetches now choose cookies per request with browser rules: domain match, path prefix, and `Secure`
  cookies only over https (previously all host cookies were sent on every request regardless of path/Secure).
  Covered by `tests/test_static_http.py`; live `tools/check_population_perf.py` still passes all checks.
