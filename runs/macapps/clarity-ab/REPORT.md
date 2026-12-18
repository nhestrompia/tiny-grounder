# A/B validation: `t3/mcp-platform-clarity` vs main on the macOS GUI dev benchmark

Date: 2026-12-18. Author: measurement agent (validation job for the clarity branch).
Verdict: **no pass-rate regression — the branch is safe to merge on this evidence.**

## Setup

| | main | clarity |
|---|---|---|
| commit | `35dc931` (merged main, includes the v4 benchmark work) | `9b84987` (`origin/t3/mcp-platform-clarity`) |
| checkout | clean worktree `/tmp/ab-main` | clean worktree `/tmp/ab-clarity` |
| harness | `demo/macapps/bench.py`, byte-identical across versions (verified: bench.py, vm.py, remote.py, model.py, proxy.py, tasks.json all identical) | same |
| agent | claude-haiku-5-5, neutral identical prompt, `--tools tiny-grounder` | same |
| tasks | `--split dev`, all 30 available dev tasks (`numbers-table-csv` excluded: Numbers not installed in the VM) | same |
| reps | 3 per task, interleaved as 6 alternating blocks (main-r1, clarity-r1, main-r2, clarity-r2, main-r3, clarity-r3) | same |
| environment | macOS VM 192.168.65.2, fresh snapshot per attempt, quota guard active throughout | same |

180 attempts total (2 versions x 30 tasks x 3 reps), executed serially in ~72 minutes same-day,
so model drift and VM state affect both versions symmetrically. The interleaving order
alternated version-first across repetitions. Offered-tool sets were constant within each
version across all 90 attempts (verified in run records) — a clean A/B.

## Advertised surface (what the model is offered)

Measured offline by constructing the server exactly as the bench does in `--desktop-only` mode:

| | main | clarity | delta |
|---|---|---|---|
| instructions | 3307 chars | 1980 chars | **-40%** |
| tools offered | 10 (incl. `run`) | 9 (`run` hidden) | -1 tool |
| total advertised surface (instructions + tool names/descriptions/schemas) | ~7100-7600 chars (~1900 tok) | ~5400-5800 chars (~1450 tok) | **~-24%** |

(range reflects schema-serialization choice; either way ~24%.)

Condensed-or-removed guidance in clarity, verified against the actual strings:

- **Truly removed**: the explicit file-panel fallback recipe details (the panel being hosted in a remote
  process, `CMD+A` in the name field, "click the panel's Open/Save button if it remains",
  "join the goal's folder and filename"), "do not send CMD+A first" as explicit wording,
  "never press Enter just to exit" as explicit wording, "do not batch extra Enter after Cmd+S".
- **Condensed but retained**: CMD+SHIFT+G Go-to-panel concept ("use the receipt's next_call: normally
  CMD+SHIFT+G, then ref-less type the complete path with submit=true"), replace=true pre-selection
  ("do not pre-click/select-all"), the .rtf/.txt rename dance, cross-app copy/paste, exact menu paths,
  inline rename, never click blank space.
- **Surface removals**: `run` hidden; `open.view` and `read_rows.linked` removed; `open`/`read_rows`
  descriptions shortened.

## Headline result

| | main | clarity |
|---|---|---|
| **pass** | **89/90** | **89/90** |
| median wall | 14.5s | 13.9s |
| median cost | $0.0034 | $0.0034 |
| median tool calls | 7 | 7 |
| total cost | $0.44 | $0.45 |

**Zero tasks regress. Zero tasks improve. The pass-rate distributions are identical.**

The only non-perfect task is `calendar-event-location` (2/3 both versions), and it is a symmetric
flake: each version failed exactly one rep with the identical checker error
`calendar event state: wrong-start` and the same signature (52 tool calls, 76-78s wall — the agent
fighting the date/time UI). Both versions succeed at the same rate; the difficulty is inherent to
the task, not the instructions.

## Per-task results

| task | main pass | clarity pass | main wall | clarity wall | main cost | clarity cost | main calls | clarity calls |
|---|---|---|---|---|---|---|---|---|---|
| calculator-add | 3/3 | 3/3 | 11s | 12s | $0.002 | $0.003 | 4 | 5 |
| calendar-create-event | 3/3 | 3/3 | 27s | 56s | $0.009 | $0.020 | 20 | 42 |
| calendar-event-location | 2/3 | 2/3 | 58s | 43s | $0.024 | $0.013 | 46 | 27 |
| clock-create-alarm | 3/3 | 3/3 | 14s | 14s | $0.004 | $0.004 | 7 | 9 |
| finder-context-duplicate | 3/3 | 3/3 | 9s | 9s | $0.003 | $0.003 | 5 | 5 |
| finder-copy-three-windows | 3/3 | 3/3 | 28s | 15s | $0.009 | $0.005 | 27 | 10 |
| finder-icon-view | 3/3 | 3/3 | 17s | 14s | $0.005 | $0.004 | 12 | 9 |
| finder-rename-file | 3/3 | 3/3 | 7s | 8s | $0.003 | $0.002 | 6 | 4 |
| finder-search-select | 3/3 | 3/3 | 11s | 11s | $0.003 | $0.004 | 5 | 7 |
| fontbook-create-collection | 3/3 | 3/3 | 16s | 12s | $0.004 | $0.003 | 7 | 7 |
| libreoffice-writer-save-odt | 3/3 | 3/3 | 13s | 10s | $0.003 | $0.002 | 8 | 4 |
| notes-append-line | 3/3 | 3/3 | 15s | 10s | $0.004 | $0.003 | 8 | 4 |
| notes-copy-stickies-dup | 3/3 | 3/3 | 16s | 17s | $0.003 | $0.003 | 7 | 7 |
| notes-copy-to-stickies | 3/3 | 3/3 | 16s | 13s | $0.004 | $0.003 | 11 | 7 |
| preview-arrow-markup | 3/3 | 3/3 | 10s | 8s | $0.003 | $0.003 | 8 | 8 |
| preview-export-replica | 3/3 | 3/3 | 18s | 23s | $0.004 | $0.005 | 8 | 10 |
| preview-flip-horizontal | 3/3 | 3/3 | 10s | 10s | $0.003 | $0.003 | 6 | 6 |
| reminder-priority-note | 3/3 | 3/3 | 26s | 32s | $0.011 | $0.015 | 25 | 33 |
| reminders-add-dated | 3/3 | 3/3 | 9s | 12s | $0.003 | $0.004 | 5 | 9 |
| settings-read-version | 3/3 | 3/3 | 15s | 11s | $0.003 | $0.002 | 6 | 4 |
| shortcuts-create-empty | 3/3 | 3/3 | 29s | 26s | $0.003 | $0.003 | 6 | 6 |
| stickies-replace-note | 3/3 | 3/3 | 6s | 5s | $0.002 | $0.002 | 3 | 3 |
| systemsettings-key-repeat | 3/3 | 3/3 | 9s | 15s | $0.002 | $0.003 | 4 | 7 |
| textedit-line-to-note | 3/3 | 3/3 | 14s | 14s | $0.004 | $0.004 | 8 | 6 |
| textedit-nondefault-font | 3/3 | 3/3 | 13s | 27s | $0.005 | $0.010 | 11 | 24 |
| textedit-open-read | 3/3 | 3/3 | 20s | 18s | $0.005 | $0.005 | 11 | 13 |
| textedit-plain-replica | 3/3 | 3/3 | 21s | 20s | $0.004 | $0.004 | 8 | 8 |
| textedit-preferences-plain | 3/3 | 3/3 | 8s | 10s | $0.002 | $0.003 | 5 | 6 |
| textedit-save-rtf | 3/3 | 3/3 | 8s | 10s | $0.003 | $0.003 | 5 | 5 |
| vlc-open-nested-pause | 3/3 | 3/3 | 29s | 28s | $0.007 | $0.007 | 14 | 17 |
## Evidence on the specific removals

### `run` tool: zero cost on this benchmark
In 90 main attempts the `run` tool was advertised every time and **called zero times**. In 90
clarity attempts no agent ever attempted to call it (zero rejected-tool-call events). Hiding it
in desktop-only mode costs nothing on the dev set.

### `open.view` / `read_rows.linked`: never missed
No rejected tool calls of any kind in clarity's 90 attempts; nothing in the transcripts shows an
agent reaching for a removed parameter.

### Latency: condensed guidance costs worst-case exploration on 3 tasks, never the pass
Three tasks show median wall-time increases above 1.5x on clarity, all still passing 3/3:

| task | main med wall | clarity med wall | main med calls | clarity med calls |
|---|---|---|---|---|
| calendar-create-event | 27s | 56s | 20 | 42 |
| systemsettings-key-repeat | 9s | 15s | 4 | 7 |
| textedit-nondefault-font | 13s | 27s | 11 | 24 |

Transcript vignette (`textedit-nondefault-font`): the fast main run drives the font panel directly
by ref — `select_option` on `ax-textedit:r1:ax8` with values, 11 calls, 5 screenshots. The slow
clarity rep instead explores visually: `click_at` coordinates, menu walks (`Format > Font > Show Fonts`,
`Format > Font`), `find` probes, a `CMD+Z` undo — 24 calls, 8 screenshots — before converging to the
same correct end state. Best-case clarity reps match main exactly (9-11 calls), so the capability is
intact; the condensed instructions merely widen the variance on tasks where the direct path is not
obvious. Median cost stays flat because extra steps are cheap AX reads.

Net: ~24% smaller advertised surface, **identical pass rate**, identical median cost, slightly
fatter tail latency on 3 of 30 tasks.

## Regression analysis (step 4 of the brief): vacuous

No task regressed, so there is no missing instruction to name and no restoration to propose.
If the branch owner wants to claw back the tail latency, the cheapest candidate restoration —
judging from where the slow reps wander — is a short sentence pointing at ref-driven interaction
with panel controls over coordinate clicking; but with 89/90 = 89/90 there is no evidence
requiring it.

## Artifacts

Raw results: `runs/macapps/clarity-ab/{main,clarity}-r{1,2,3}/results.jsonl` + `logs/` per block.
Driver: interleaved alternating blocks, same-day execution 04:37-05:49 EET.

## Caveats

- 3 reps per task gives limited statistical power for per-task pass rates near 1.0; a task passing
  3/3 on both versions could still differ in the fourth decimal. The aggregate 89=89 over 180
  matched attempts is the stronger evidence.
- The dev set is the benchmark's tuning set by construction. This measurement answers
  "does clarity regress what main can do" — it does not measure generalization to held-out tasks.
- `numbers-table-csv` (dev) is excluded because Numbers is not installed in the VM;
  it was unavailable to both versions identically.
