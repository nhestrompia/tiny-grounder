# WebArena no-regression guard, 2026-12-17 — branch t3/mac-app-benchmark-expand

Guard run of the macOS-benchmark branch's shared grounder changes against the published web baselines,
ahead of the branch PR. Same harness, agent (`claude:claude-haiku-5-5`), settings (grounder-mcp, full
profile, binder none, goal context off, answer format off), per-attempt state reset and official
WebArena-Verified scorer as the published main results. Headless only; no host GUI. Server executable
verified to be the branch worktree's editable install (`.venv/bin/tiny-grounder` → branch code).

## Headline: no regression

| set | baseline pass | guard pass | baseline median wall | guard median wall | baseline cost | guard cost |
|---|---:|---:|---:|---:|---:|---:|
| compare (11 tasks × 3 reps, official scorer) | 27/33 (82%) | **27/33 (82%)** | 22.7 s | 22.4 s | $0.0060 mean | $0.0060 mean |
| heldout33 (33 tasks × 1 rep, official scorer) | 27/33 (82%) | **28/33 (85%)** | 25.9 s | 26.9 s | $0.0055 median | $0.0055 median |

66 attempts, 0 timed out, 0 MCP-not-ready, 0 quota-invalidated. Claude Code informational
`rate_limit_event` telemetry showed `status: allowed` at ~37% of the five-hour window throughout —
no rejection text appeared in any attempt, so the stop-and-report quota rule never triggered.

Baselines: compare = `compare-v4-1/2/3` in the main checkout (the published README numbers: 82%, 22.7 s,
$0.0060). heldout33 = `held33-1` (27/33, 25.9 s, $0.0055; failing wa-146, wa-274, wa-279, wa-3, wa-301, wa-319).

## Per-task diffs — compare set (official scorer, passes out of 3)

| task | baseline | guard | baseline med wall | guard med wall | verdict |
|---|---|---|---|---|---|
| wa-149 | 3/3 | 3/3 | 33.7 | 42.0 | same |
| wa-202 | 3/3 | 3/3 | 22.8 | 16.6 | same |
| wa-210 | 3/3 | 3/3 | 12.0 | 12.3 | same |
| wa-213 | 3/3 | 3/3 | 22.1 | 33.6 | same |
| wa-273 | 3/3 | 3/3 | 14.6 | 21.6 | same |
| wa-282 | 0/3 | 0/3 | 35.7 | 41.4 | same (hard task) |
| wa-284 | 1/3 | 0/3 | 91.4 | 80.7 | flagged — analysis below |
| wa-300 | 3/3 | 3/3 | 22.0 | 17.9 | same |
| wa-387 | 3/3 | 3/3 | 27.8 | 28.5 | same |
| wa-704 | 3/3 | 3/3 | 15.7 | 17.1 | same |
| wa-705 | 2/3 | 3/3 | 17.3 | 15.3 | improved |

## Per-task diffs — heldout33 (pass = P)

| task | baseline | guard | verdict |
|---|---|---|---|
| wa-109 | P | F | flagged — analysis below |
| wa-274 | F | P | improved |
| wa-301 | F | P | improved |
| all other 30 tasks | same | same | wa-146, wa-279, wa-3, wa-319 stay failing in both |

## Regression analysis — both flags are agent variance, not tool changes

**wa-109** (admin monthly order-count aggregation; baseline P → guard F). Both runs used the identical
strategy: open the orders grid, one `read_rows` of all 308 orders with columns ID/Purchase Date/Status,
count per month. The tool outputs in the two eras are **byte-identical** after normalizing only the
revision counter (18,880 chars baseline vs 18,879 guard — same rows, same order, same bytes). The ground
truth from the database is 16 completed orders in February 2022; the baseline agent counted 16 (pass),
the guard agent counted 15 (fail) — a manual-counting off-by-one over 308 rows by the same model. Cause
is not in the shared grounder changes.

**wa-284** (least expensive shoe storage ≥ 12 pairs; baseline 1/3 → guard 0/3). The scorer's gold URL is
the Onlyeasy over-the-door product at $11.97. In all three guard repeats the Onlyeasy row **was present
in the agent-visible tool output with its $11.97 price** (verified in the transcripts), and the agent
rejected it because its title states "24 Large Fabric Pockets" rather than an explicit capacity in pairs,
then chose the Aeitc 72-pair rack at $16.36 whose title states capacity explicitly. The agent's own
final message confirms the reasoning. This is an interpretive choice by the model on the hardest task in
the set — the baseline itself failed it 2/3 with three different wrong products across repeats. The data
the agent needed was served; cause is not in the shared grounder changes.

## Byte-identity evidence (web instructions/schema/output vs main)

1. wa-109 real-run outputs byte-identical across eras (above).
2. Controlled A/B probe, same live orders page, same scripted MCP calls, merge-base server
   (`mainbase` worktree at `a0d794c`) vs branch server: `snapshot` output **byte-identical raw**
   (1,742 chars), `read_rows` output **byte-identical raw** (13,531 chars).
3. Harness files (`demo/cli_bench.py`, `tools/webarena.py`, `tools/webarena_smoke16.py`) are
   byte-identical to `origin/main` per git diff.

Note: the branch is 3 commits behind current `origin/main` (`42a67d0` navigation-wait, `860163f` merge,
`15c553e` linked-scan search). Both fixes landed *after* the published baseline measurement (Dec 11
evening / Dec 13), so the branch actually matches the published measurement conditions more closely than
current main does. The large shared-file diffs (`receipts.py`, `core.py`, `snapshot.py`) are dominated by
desktop-scoped additions; the web-path outputs above are unchanged.

## Mac held-out v4 confirmation

No fix was needed and no code changed since the frozen v4 matrix (commit `6403b1c`/`4d49a39`), so Mac
held-out v4 behaviour is trivially unaffected. Offline test suite re-run on the guard commit: **2024 passed, 73 skipped** (`pytest -q -k "not live"`, desktop live tests excluded per host-safety rule).

## Run artifacts

`runs/webarena/guard-compare-{1,2,3}/` and `runs/webarena/guard-held33-1/` in the branch worktree:
per-attempt records, agent/server logs, HARs, official `scores.jsonl`. Driver: `/tmp/guard_run.sh`
(same mechanics as `runs/webarena/compare/run.sh`, grounder arm only, stop-on-quota policy).
