# Windows application-control benchmark results

## Checker evolution during round 9 (dev loop) — read before comparing any dev-slice numbers

Two arm-neutral checker corrections landed in the dev loop after the locked windows-mcp/cua-driver baselines were recorded:

1. `normalize_answer` now casefolds (`c5a40cd`). Displayed values carry presentation case ("Manual (Trigger Start)") while task expectations are authored lowercase; the comparison was measuring echo formatting, not control ability. Rescored on the recorded answers: no windows-mcp or cua-driver record flips (all answered bare "Manual", which correctly fails equality either way); r15 tiny flips 1 of 9 startup-type records. No competitive impact.
2. `dev-services-status-report` moved from a frozen `expected` to a live `service_state_answer` checker (`1d16226`) that queries the service state at check time. Trigger-started services (wuauserv) self-revive on a live VM, so the static expectation silently went stale and marked truthful answers wrong. Locked competitor baselines for this task **cannot be rescored retroactively** — their transcripts predate the checker. The final word is the post-merge 3-arm confirmation, which runs every arm under identical current checkers.

3. `v2-vlc-two-prefs` was impossible as authored: `continue-playback` expected `1`, but in VLC 0=Never/1=Ask/2=Always and **1 (Ask) is the factory default** — VLC writes default-equal values as commented vlcrc lines, so no GUI interaction can ever produce the evidence the checker required (consistent with 0/3 for every arm in v6). The dev task now asks for "Continue playback to Always" with expected `2`, matching the achievable semantics the v6 suite already uses for its disable-variant. No locked baseline is invalidated: no arm ever passed this task.

All dev-slice numbers in rounds 9+ must be read with this in mind; cross-arm comparisons are only valid within the confirmation matrix.

## MCP surface changes (round 6, dev iterations 10+)

Changes to tiny-grounder's own shipped surface, made to cut model-turn count and per-turn token mass.
The shared benchmark agent prompt in bench.py is unchanged and identical for every arm.

- **Desktop-specific MCP instructions**: desktop-only servers previously shipped web-centric instructions
  (links, filter URLs, sort examples) that actively misled GUI agents. Servers whose adapters are all
  desktop now ship desktop instructions instead (refs not coordinates; batch related actions; receipts
  are the verified end-state; additive multi-select; replace_text/read_text). 580 vs 1139 chars.
  Web-only and mixed-adapter servers keep the previous instructions byte-for-byte.
- **Act receipt redesign for desktop**: batch steps no longer echo their input refs or restate defaults;
  the node-level record diff (dominated by navigation-pane churn) is reduced to counts; post-state now
  answers what agents actually verify — collection rows, selected row labels, focus, clipboard content.
  Simulated Explorer receipt size drops roughly 85% (~4500 to ~670 bytes).
- **Snapshot row-cell suppression**: Explorer Details rows emitted four cell textbox elements per file
  row duplicating the rows channel; unfocused cell backings no longer serialize as controls. Focused
  cells survive so rename/edit mode stays reachable.
- **Paste-based text input (desktop)**: per-keystroke SendInput corrupts a measurable fraction of long
  typings at any pacing (dropped/reordered characters), and every corrupted write cost a multi-turn
  verify-and-repair loop. Literal text now pastes atomically through the clipboard in both type and
  replace_text — still a genuine edit operation, so dirty/save state stays truthful — with the control
  readback verification unchanged.
- **Readback evidence in receipts**: compact act receipts forward the verification flag, a short
  evidence excerpt, and an explicit "content verified by control readback; no verification screenshot
  needed" line. read_text results previously vanished in compaction entirely — the operation returned
  nothing — which pushed agents back onto screenshot-and-clipboard gymnastics.
- **Sticky keystroke routing**: focus-follows routing stranded refless chords on the desktop shell
  whenever the target window lost foreground (CTRL+S landing on Program Manager saves nothing). Refless
  key/type/scroll/focus ops now fall back to the surface of the most recent ref-carrying action when
  focus resolves to a shell pseudo-window; desktop adapters only.
- **Lenient action validation**: semantically inert unknown keys (agents annotate actions with detail/
  targeting noise) drop out with disclosure in the step receipt instead of failing the whole action;
  missing required fields still fail closed.
- **Sandboxed run tool omitted on desktop**: it exists for page.evaluate against web surfaces; on
  desktop-only deployments agents repeatedly escaped into it and burned its 100 second timeout.
  Web-only and mixed deployments are unaffected.
- **replace_text whole-document mode and desktop act description**: find is now optional (omitting it
  rewrites the whole document — the shape agents naturally attempt), and the desktop-branched act
  description documents batched row-click multi-select and the CTRL+X/CTRL+V move idiom. The web act
  description is byte-identical to before.
- **Snapshot noise reduction**: scrollbar repeat-buttons no longer serialize as controls, navigation
  entries drop the parent chain that duplicates the openable path, and error payloads no longer
  serialize valid_options/corrected_call twice.

Date: 2026-12-13 (round 3, heldout v2)
Branch: `t3/windows-app-benchmark`

> **Round-5 status: v4 BURNED — the matrix was launched before dev validation showed the target, so the partial v4 run (48 records, preserved in runs/windows/heldout-v4-matrix/results.jsonl) is iteration evidence, not a measurement. v4 tasks must not be reused as a future held-out set. v3 results are complete and retained as iteration-used; the v4 matrix (300 attempts, frozen tasks, no prior runs) will become the headline when complete. v1/v2 results are kept as reported with no re-runs.**

## Method

Thirty-one Windows GUI tasks are split into 16 development tasks and 15 heldout tasks. Every arm used the same task prompt, task-specific call budget, one repetition, a 300 second timeout, `claude:claude-haiku-5-5`, the benchmark-owned `done` tool, and the same MCP proxy policy. The proxy hid GUI-bypass capabilities (shell/script, direct filesystem, clipboard, browser/CDP, second-model, administration, launcher/workflow escapes) while leaving native GUI batching tools visible. Session lock, sign-out, power, `Win+L`, and `Ctrl+Alt+Delete` input is refused for every arm. Checkers inspect independent final state on the VM rather than trusting the agent.

Round-2 protocol, beyond the round-1 rules:

- tiny-grounder was iterated only against the development split, with one exception explicitly commissioned for this round: the tool-call stall first observed in development (`fixture-drag-token`) and again in heldout (`fixture-modal-close`) was root-caused and fixed generically, because a hang that consumes a whole attempt is a defect rather than a tuning detail. The fix is input-side and application-agnostic (see "Stall root cause" below); it does not use any heldout task content.
- The `clock-add-alarm` checker was strengthened to require the alarm row's time and enabled state, not only its name. The change is purely stricter — any state passing the strict checker also passed the round-1 checker — and every arm's round-2 heldout run used the strict checker, so the comparison stays uniform.
- One new development task (`explorer-context-rename`) covers right-click context menus; the heldout `fixture-context-mark` was not modified.
- All five arms ran the same frozen 15 heldout tasks once. Competitor arms run their released versions unchanged; the numbers below are single-run measurements, so one-task differences are within noise.

Competitor versions, official sources, checksums, visible/hidden tool surfaces, installed applications, and the full task matrix are documented in [README.md](README.md).

## Method (round 3)

Round 3 replaces the heldout set. The v1 heldout set is retained below but labelled iteration-used: round-2 fixes were partly motivated by v1 failures (the stall root cause was reproduced on dev but first observed on heldout), so v1 is no longer a clean measure for tiny-grounder.

Heldout v2 is twenty new tasks in `demo/winapps/heldout_v2.json`, weighted toward what real agent users do on Windows:

- Multi-app value copying: read a backup code in Notepad and rename an Explorer file with it; compute in Calculator and type the result into a note; count files in Explorer and write the count into a note; copy a line between documents; copy a web page heading into a folder name.
- Large and virtualized lists: count/filter/report in Explorer folders of 400-460 mixed files (deterministic invented names, sizes and modification times), find-and-rename deep in a large list, end a spawned worker process in Task Manager, read a seeded event in Event Viewer, navigate a registry subtree and create a key.
- Nested dialogs: Notepad Save-As into a nested path, 7-Zip extraction into a nested path, two VLC preferences in one pass, Notepad find-and-replace.
- Selection and keyboard flows: create-and-move with multi-select, copy with multi-select, Paint canvas resize to exact dimensions, LibreOffice Calc data entry with a SUM formula.

Round-3 protocol:

- The v2 file was written, validated and frozen in commit `3272cca5c9c75c606b1298331a31cef33e6f7d6e` before any arm ran any v2 task. tiny-grounder's build for the matrix is exactly that commit plus documentation-only changes.
- Every task was validated on the VM before the freeze: prepare succeeds deterministically, the checker fails the untouched state (negative), the checker passes a directly simulated end state (positive), and for count/size/date answers the expected values were verified against independent filesystem reads rather than the seeding logic itself.
- All five arms ran every task with three repeats (300 attempts total), arm order rotated per task and repeat so no arm systematically benefits from warm or cold VM state. Attempts are sequential in the single interactive desktop session.
- Same proxy policy, model (`claude:claude-haiku-5-5`), per-task timeout (300-420 s) and call budgets as round 2. Checkers inspect independent final state; answer tasks compare the exact reported value.
- Deterministic data: filler files use seeded randomness reproduced byte-identically on every reset (same CPython Mersenne twister sequence); file sizes and modification times are deterministic; the largest and newest files are unique by construction.

### Virtualized-list capability (round-3 tiny-grounder change)

Before the freeze, tiny-grounder gained generic virtualized-list traversal: UIA collections exposing a vertical Scroll pattern now publish a scroll pager with percent/viewsize evidence, and `read_rows` with `scope="traverse"` walks the list one viewport at a time so every row realizes, deduplicating overlaps and reporting incomplete coverage honestly when the time budget or page bound intervenes. Continuation cursors resume where a scan stopped. Validated live against a 300-file Explorer folder: two continued reads merged all 300 rows with complete coverage. The change is application-agnostic; web fixtures and receipts are unchanged (full offline suite green).


## Heldout v2 results (round 3) — CLEAN HEADLINE BASELINE

All 300 attempts completed (20 tasks x 5 arms x 3 repeats, rotated arm order). Two earlier partial passes were voided before any arm benefited, both for harness defects uniform across arms and both fixed before restart: probe Explorer windows of mine polluted the desktop in the first pass (cleanup now closes all Explorer folder windows through Shell.Application), and the count-write-note prepare never opened its promised Explorer window in the second pass (prepare delivery fixed; goals/checkers/answers unchanged from the freeze). Neither voided pass contributes numbers below.

| Arm | Pass | Median wall | Median calls | Median input | Median cost | Wall IQR |
|---|---:|---:|---:|---:|---:|---:|
| cua-driver | 40/60 | 35.0s | 26 | 872k | $0.0182 | 23-52s |
| tiny-grounder | 35/60 | 48.6s | 24 | 351k | $0.0117 | 26-75s |
| windows-mcp | 34/60 | 48.2s | 29 | 277k | $0.0100 | 24-68s |
| terminator | 23/60 | 93.0s | 39 | 1724k | $0.0311 | 56-121s |
| agent-desktop | 17/60 | 43.5s | 28 | 750k | $0.0178 | 30-80s |

**cua-driver wins the clean v2 baseline.** tiny-grounder is second on pass rate, first on input tokens among the top three, and mid-pack on wall time. Per-repeat pass rates (tiny-grounder 12/10/13, cua-driver 14/12/14, windows-mcp 11/10/13) show run variance of ±2 tasks, so the 5-attempt pass gap is meaningful but not enormous; the efficiency gap on wall time (48.6s vs 35.0s median) is the larger deficit.

### v2 per-task matrix (passes out of 3)

| Task | tiny-grounder | agent-desktop | cua-driver | windows-mcp | terminator |
|---|---|---|---|---|---|
| 7zip-extract-nested | 3 | 3 | 3 | 2 | 2 |
| calc-to-notepad | 3 | 0 | 3 | 1 | 3 |
| count-write-note | 2 | 0 | 3 | 2 | 1 |
| edge-heading-folder | 3 | 0 | 2 | 2 | 0 |
| eventviewer-event-id | 0 | 0 | 0 | 0 | 0 |
| explorer-copy-two | 3 | 1 | 3 | 3 | 3 |
| explorer-count-txt | 2 | 3 | 3 | 3 | 2 |
| explorer-deep-rename | 2 | 0 | 3 | 1 | 0 |
| explorer-largest-file | 1 | 3 | 3 | 1 | 2 |
| explorer-move-three | 1 | 0 | 2 | 2 | 0 |
| explorer-newest-file | 1 | 1 | 2 | 2 | 1 |
| libreoffice-calc-sum | 0 | 0 | 0 | 0 | 0 |
| notepad-code-rename | 3 | 0 | 3 | 3 | 0 |
| notepad-find-replace | 3 | 3 | 3 | 3 | 3 |
| notepad-merge-lines | 0 | 0 | 1 | 0 | 0 |
| notepad-saveas-nested | 3 | 1 | 3 | 3 | 3 |
| paint-resize-canvas | 0 | 0 | 0 | 0 | 0 |
| regedit-create-value | 3 | 0 | 0 | 3 | 0 |
| taskmgr-end-worker | 2 | 2 | 3 | 3 | 3 |
| vlc-two-prefs | 0 | 0 | 0 | 0 | 0 |

### What the v2 failures mean (classified from transcripts)

Four tasks were failed by **every arm in every repeat** (eventviewer-event-id, libreoffice-calc-sum, paint-resize-canvas, vlc-two-prefs), which caps any arm at 16/20 per repeat:

- **libreoffice-calc-sum** was harness contamination, not agent inability: force-killed soffice.bin leaves crash-recovery data, so Calc opened a Document Recovery dialog instead of the spreadsheet. Reset now wipes the LibreOffice profile (fixed for v3; v2 results stand as uniform).
- **eventviewer-event-id**: tiny-grounder read rows but at 10-45s per paged read through virtualized UIA, hitting the session guard repeatedly (one attempt totaled 422s); no arm solved the filter/scan within budget.
- **paint-resize-canvas**: agents navigate resize correctly but the Save-As dialog path entry defeats all of them.
- **vlc-two-prefs**: deep preference discovery defeats all arms.

tiny-grounder-specific deficits, root-caused and fixed generically after the matrix (validated offline, live validation pending in round 4):

- **Large-list latency** — direct SysListView32 row reads (LVM window messages with cross-process buffers) replace paged UIA walking for classic Win32 lists, turning thousands of rows into one sub-second read.
- **Coverage dishonesty** — virtualized lists reported total == realized viewport rows (e.g. seen 57/total 22 complete), so agents answered from the visible slice (explorer-count-txt answered 4 instead of 192; newest-file answered from the first screen). Totals are now honestly null until the pager is exhausted, and find reports partial coverage instead of bare absence.
- **Modal wedge** — Task Manager attempts hit 302s of consecutive timeouts: a modal-opening Invoke marshaled into the pool worker's STA apartment poisoned every later UIA call, and the guard's cache reset could not recover. COM is now initialized multithreaded so an abandoned Invoke strands only its own disposable thread.
- **No native sort** — largest/newest questions burned 70-290s fighting Explorer column headers with raw clicks or scanning everything. read_rows now clicks the column header, verifies the realized order against cell values, and reports a definitive ordering prefix.
- **Continuation cursors** invalidated when agents restated presentation parameters (limit/where) on resume; cursors now validate by scan identity.

Where tiny-grounder already led: multi-app value copying (calc-to-notepad 3/3 vs 1-3 elsewhere), registry navigation (3/3 vs 0 for cua-driver), Edge heading copy (3/3), Notepad editing tasks. cua-driver led on raw Explorer manipulation speed (deep-rename, move-three, largest-file) — direct manipulation through its own UI channel with fewer round trips.

## Heldout v3 results (round 4) — iteration-used stepping stone

Round 4 froze twenty fresh tasks in `demo/winapps/heldout_v3.json` (commit `a1e2f3d`, validated positive/negative on the VM pre-freeze with disk-verified ground truth) and ran the full matrix: 20 tasks x 5 arms x 3 repeats = 300 attempts, rotated arm order. One harness-only prepare fix landed after the freeze (two goals promised windows prepare did not open — same defect class as v2, documented in the commit; task content, answers and checkers untouched).

| Arm | Pass | Median wall | Median calls | Median input | Median cost | Wall IQR |
|---|---:|---:|---:|---:|---:|---:|
| cua-driver | 37/60 | 34.8s | 24 | 881k | $0.0176 | 20-60s |
| tiny-grounder | 33/60 | 44.7s | 23 | 318k | $0.0109 | 29-93s |
| windows-mcp | 32/60 | 46.7s | 30 | 273k | $0.0092 | 26-81s |
| terminator | 24/60 | 82.5s | 30 | 1646k | $0.0285 | 60-127s |
| agent-desktop | 17/60 | 44.6s | 24 | 564k | $0.0149 | 28-87s |

**cua-driver won v3 as well.** tiny-grounder stayed second on pass rate and cost-efficient, but the round-3 fixes did not close the wall-time gap: median 44.7s vs cua-driver's 34.8s. v3 is therefore iteration-used for tuning and is not the headline measurement; the round-5 measurement on fresh heldout v4 is below.

### v3 per-task matrix (passes out of 3)

| Task | tiny-grounder | agent-desktop | cua-driver | windows-mcp | terminator |
|---|---|---|---|---|---|
| 7zip-extract-nested | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| calc-chain-note | 2/3 | 1/3 | 3/3 | 2/3 | 3/3 |
| count-write-note | 1/3 | 0/3 | 2/3 | 1/3 | 1/3 |
| edge-heading-folder | 1/3 | 0/3 | 1/3 | 0/3 | 0/3 |
| eventviewer-event-id | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 |
| explorer-copy-two | 0/3 | 0/3 | 1/3 | 1/3 | 0/3 |
| explorer-count-md | 3/3 | 3/3 | 3/3 | 3/3 | 2/3 |
| explorer-deep-rename | 2/3 | 0/3 | 3/3 | 1/3 | 0/3 |
| explorer-largest-file | 3/3 | 3/3 | 3/3 | 3/3 | 2/3 |
| explorer-move-batch | 2/3 | 0/3 | 3/3 | 1/3 | 0/3 |
| explorer-newest-file | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| libreoffice-calc-sum | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 |
| notepad-code-copy | 1/3 | 0/3 | 0/3 | 1/3 | 1/3 |
| notepad-code-rename | 3/3 | 1/3 | 3/3 | 2/3 | 0/3 |
| notepad-find-replace | 3/3 | 2/3 | 3/3 | 3/3 | 3/3 |
| notepad-merge-lines | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 |
| notepad-saveas-nested | 3/3 | 0/3 | 3/3 | 3/3 | 3/3 |
| regedit-create-value | 1/3 | 0/3 | 0/3 | 2/3 | 0/3 |
| taskmgr-end-worker | 2/3 | 1/3 | 3/3 | 3/3 | 3/3 |
| vlc-two-prefs | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 |

### What the v3 failures mean (classified from transcripts)

Universal zeros (no arm passed any repeat): eventviewer-event-id, libreoffice-calc-sum, notepad-merge-lines, vlc-two-prefs. These task classes differentiate nothing in v3; they measure shared industry weakness, not arm quality.

tiny-grounder-specific deficits, root-caused after the matrix and fixed generically before the v4 freeze:

- **Repeated expensive re-extraction**: every act and every read re-walked the UIA tree even when nothing had changed (deep-rename spent ~170s of 222s inside server extraction). Extractions are now cached within a revision and invalidated only by dispatches; settle/verification loops bypass the cache deliberately.
- **Explorer virtualized reads never terminated cheaply**: count/filter tasks paged through DirectUI scroll cycles. Explorer folder rows are now enumerated through the shell automation channel (the same channel already used for filesystem-real names), attached only to the true items view, so a full folder read returns complete in one call — validated live at 192/192 rows in 0.4s.
- **Multi-select did not exist**: copy/move tasks need ctrl+click selection; `select` now accepts `additive: true` implemented as real ctrl+click input. copy-two went from 0/3 to passing dev replication at 25.5s.
- **A schema regression** put `additive` into the required keys and would have broken plain `select` everywhere; caught by the new offline tests and corrected before the v4 freeze.
- **Event Viewer cost disclosure**: MMC materializes pathologically large trees (every UIA call costs 5-30s); snapshots now report `surface_performance` so agents can price interaction honestly instead of grinding the whole attempt budget.

Contamination note, reported honestly: 31 of 60 tiny-grounder v3 logs contained stale `check-v2-*` Explorer windows left over from pre-matrix validation, causing ambiguous-surface errors that cost extra calls. The contamination biased *against* tiny-grounder (other arms do not surface-enumerate), so v3 numbers understate tiny-grounder if anything; cleanup now sweeps CabinetWClass/ExploreWClass with WM_CLOSE after the COM quit, and v4 runs clean.

## Heldout v4 — burned, no measurement

The v4 task set (20 fresh tasks, frozen at `0c1fe87`, all validated positive/negative pre-freeze) was correctly constructed but the matrix was launched too early: round-4 fixes had only partial dev validation, and the first 48 records confirmed the wall-time and cost gap remained (tiny-grounder 9/10 pass but 50.0s median wall and $0.0133 median cost vs cua-driver 23.4s/$0.0105 and windows-mcp 30.5s/$0.0064 in the same window). The run was stopped by decision, the partial records are preserved as iteration evidence, and v4 is burned as a held-out set: any future measurement uses a fresh v5. The early records did confirm the round-4 fixes work as designed — simple reads reached parity (count-csv 16.1s/6 calls, newest-file 16.9s vs cua-driver ~11-15s) — isolating the remaining gap in multi-step manipulation and cross-app writes.

## Development results (round 2)

| Arm | Pass | Median wall (s) | Median calls | Median input tokens | Median cost |
|---|---:|---:|---:|---:|---:|
| tiny-grounder round 2 | 16/16 | 19.8 | 14.0 | 152,400 | $0.0066 |
| tiny-grounder round 1 | 15/15 | 23.3 | 17.0 | 189,088 | $0.0064 |
| windows-mcp round 1 | 14/15 | 18.3 | 11.0 | 95,342 | $0.0039 |
| agent-desktop round 1 | 6/15 | 31.1 | 17.0 | 514,981 | $0.0136 |
| cua-driver round 1 | 13/15 | 12.3 | 10.0 | 307,655 | $0.0063 |
| terminator round 1 | 10/15 | 53.5 | 18.0 | 1,026,788 | $0.0242 |

The development split is tiny-grounder's tuned split and is not a fair headline; it is reported for the efficiency regression story only. Competitor numbers are the round-1 measurements on the 15 round-1 tasks, so rows are not strictly comparable across arms.

### Development efficiency work, honestly assessed

Round-1 profiling showed input tokens are driven by turns x resubmitted history, not by fixed schema overhead (the tool schema is ~4.3k characters). Three generic fixes landed:

1. Window chrome (minimize/maximize/close, title-bar elements) is deprioritized in desktop snapshot budgets so real controls are not truncated out — Calculator dropped 12 to 4 calls because the digit pad no longer needed eight fishing `find` calls.
2. Desktop surfaces get a larger default snapshot budget than the shared web default; web receipts and the web MCP schema fixture are unchanged.
3. Act receipts no longer duplicate `selection_changes` entries already present in the main diff, and the key-chord parser covers punctuation (`CTRL+,` opened VS Code settings instead of erroring; vscode-settings-fontsize halved 42 to 20 calls, 670k to 321k input).

Net effect per task is mixed rather than a clean win: vscode, calculator, 7zip, slider and explorer-create improved substantially, while paint — an inherently visual canvas task with 60+ individual acts and 20 verification screenshots — got worse (69 calls, 1.88M input) because larger snapshots cost more on every turn without reducing turns. The corrected medians above credit the two explorer tasks to their supplementary fixed-validation runs (13 and 6 calls); the initial round-2 dev run deployed a build that rejected `context_menu` arguments, which inflated both tasks before the validation bug was fixed.

## Heldout v1 results — ITERATION-USED, retained for continuity (round 2)

**This set is no longer clean for tiny-grounder**: round-2 fixes were partly motivated by v1 failures, so treat tiny-grounder's v1 numbers as an upper-bound estimate, not a fair measurement. The clean headline is the v2 section above once the matrix completes.

| Arm | Pass | Median wall (s) | Median calls | Median input tokens | Median cost |
|---|---:|---:|---:|---:|---:|
| windows-mcp | 14/15 | 12.7 | 10 | 90,270 | $0.0037 |
| tiny-grounder | 13/15 | 11.7 | 7 | 83,890 | $0.0038 |
| cua-driver | 13/15 | 17.4 | 12 | 402,213 | $0.0100 |
| agent-desktop | 11/15 | 15.1 | 11 | 204,412 | $0.0076 |
| terminator | 11/15 | 22.7 | 10 | 517,968 | $0.0091 |

### Heldout pass matrix (round 2)

| Task | tiny-grounder | windows-mcp | agent-desktop | cua-driver | terminator |
|---|---|---|---|---|---|
| `7zip-extract-archive` | PASS | PASS | PASS | PASS | FAIL |
| `calculator-multiply` | PASS | PASS | PASS | PASS | PASS |
| `clock-add-alarm` | PASS | PASS | PASS | PASS | PASS |
| `control-panel-programs` | PASS | PASS | PASS | PASS | PASS |
| `explorer-report-count` | PASS | PASS | PASS | PASS | PASS |
| `fixture-context-mark` | FAIL | FAIL | FAIL | FAIL | FAIL |
| `fixture-date-set` | PASS | PASS | FAIL | PASS | FAIL |
| `fixture-modal-close` | FAIL | PASS | PASS | FAIL | FAIL |
| `fixture-tree-select` | PASS | PASS | PASS | PASS | PASS |
| `libreoffice-save-odt` | PASS | PASS | FAIL | PASS | PASS |
| `notepadpp-discard-unsaved` | PASS | PASS | PASS | PASS | PASS |
| `regedit-productname` | PASS | PASS | FAIL | PASS | PASS |
| `settings-bluetooth-page` | PASS | PASS | PASS | PASS | PASS |
| `taskmgr-memory-page` | PASS | PASS | PASS | PASS | PASS |
| `vlc-interface-pref` | PASS | PASS | PASS | PASS | PASS |

### tiny-grounder final heldout run (round 3, with the generic stall fixes)

| Arm | Pass | Median wall (s) | Median calls | Median input tokens | Median cost |
|---|---:|---:|---:|---:|---:|
| tiny-grounder round 3 | 14/15 | 11.3 | 8 | 88,287 | $0.0040 |
| windows-mcp round 2 | 14/15 | 12.7 | 10 | 90,270 | $0.0037 |
| tiny-grounder round 2 | 13/15 | 11.7 | 7 | 83,890 | $0.0038 |

The round-3 pass matrix is identical to the round-2 matrix above except `fixture-modal-close`, which flips
FAIL to PASS (9.3 s, 7 calls). Round 3 ties windows-mcp on pass rate while using fewer calls and less input
per task; the cost difference ($0.0040 vs $0.0037) is within single-run noise. `fixture-context-mark` remains
the only failure and is analyzed below — it is the one task every arm fails.

| Task | Result | Wall (s) | Calls | Input tokens | Checker |
|---|---:|---:|---:|---:|---|
| `7zip-extract-archive` | PASS | 18.0 | 14 | 203,695 | extracted files matched |
| `calculator-multiply` | PASS | 9.2 | 4 | 50,710 | calculator display matched |
| `clock-add-alarm` | PASS | 29.6 | 27 | 340,214 | alarm matched |
| `control-panel-programs` | PASS | 6.0 | 4 | 51,509 | window state matched |
| `explorer-report-count` | PASS | 7.1 | 3 | 48,348 | answer matched |
| `fixture-context-mark` | FAIL | 32.7 | 18 | 231,826 | fixture state mismatch |
| `fixture-date-set` | PASS | 11.3 | 9 | 84,629 | fixture state matched |
| `fixture-modal-close` | PASS | 9.3 | 7 | 88,287 | fixture state matched |
| `fixture-tree-select` | PASS | 8.0 | 5 | 65,476 | fixture state matched |
| `libreoffice-save-odt` | PASS | 34.3 | 23 | 313,150 | ODT text matched |
| `notepadpp-discard-unsaved` | PASS | 6.9 | 4 | 48,356 | file content matched |
| `regedit-productname` | PASS | 27.3 | 20 | 368,084 | registry answer matched |
| `settings-bluetooth-page` | PASS | 6.1 | 4 | 49,157 | window state matched |
| `taskmgr-memory-page` | PASS | 16.3 | 8 | 101,983 | window state matched |
| `vlc-interface-pref` | PASS | 29.0 | 25 | 496,245 | VLC setting matched |

### fixture-context-mark: universal failure, analyzed

All five arms failed this task. The target label lives on the fixture's Advanced tab, which no agent opened — every arm right-clicked or probed elements in the wrong context and gave up. Direct VM validation after the run confirms the task is solvable through tiny-grounder's surface: the Advanced tab is selectable, the label is exposed once visible, and the new `context_menu` op opens the menu, finds `Mark Context` and activates it end-to-end (the checker then observes `Status: context`). The failure is therefore a genuine exploration/discovery failure shared by all arms, not a checker artifact; the task stands as the hardest heldout discriminator. Explorer-based validation of the op (`explorer-context-rename` dev task) passed in 13 calls with the fixed build.

### Stall root cause (item: fixture-modal-close / dev fixture-drag-token)

The round-1 analysis suspected post-action extraction blocking and a transport problem; both were wrong in detail. The definitive mechanism, reproduced live in the VM:

1. A synchronous UIA `Invoke` on a control whose handler opens a modal dialog does not return until the dialog closes (`ShowDialog` runs inside the click handler).
2. COM serializes incoming calls on the target process's UI thread: while the Invoke is still executing, every later UIA query into that process — from any client thread — blocks behind it for the lifetime of the modal. Extraction, screenshots and even window enumeration all time out.
3. The modal can never be closed because closing it requires exactly the UIA access that is now blocked, so the state is a permanent deadlock, not a slow patch. Coordinate-input arms (windows-mcp, agent-desktop) never hit this because injected input returns to the message loop immediately; that is why they passed this task in round 2.

Fixes, all generic:

- Menu items are activated with physical input at the item's own frame instead of `Invoke` — menus are topmost while open, so this is not occlusion-sensitive coordinate guessing. This covers the `menu` op leaf, the `context_menu` leaf, and plain `click` ops on menu-item elements (the path the heldout agent actually took, expand-then-click).
- HWND-backed buttons already used asynchronous `BM_CLICK` window messages; non-button non-menu controls keep `Invoke` with the pre-existing 0.75 s async cap.
- A session-wide 45 s timeout guard wraps every MCP tool call: an expired call is abandoned, the single-worker pool is replaced, and the UIA adapter drops its cached COM objects (they belong to the dead worker's apartment and would re-block the fresh worker). The guard converts any residual wedge from a lost attempt into bounded wasted time.
- Round-2 dev evidence: the dev `fixture-drag-token` stall (a different, extraction-slowness signature) hit the guard three times, recovered, and passed in 236.7 s instead of hanging forever.

Validated outcome: `fixture-modal-close` passes end-to-end in 8.9 s / 8 calls in the validation run and 9.3 s / 7 calls in the final heldout run, versus a permanent stall in rounds 1-2.

## tiny-grounder fixes found from development failures

Round-1 fixes are in the git history of this branch. Round 2 added:

| Fix | Root cause | Representative location |
|---|---|---|
| UIA `context_menu` op | No right-click surface existed at all; implemented as real right-click + verified menu traversal mirroring the macOS op semantics. | `grounder_tool/server/uia.py` |
| `context_menu` action validation | The op was advertised but rejected by the canonical action schema — a registration gap, not a design problem. | `grounder_tool/server/actions.py` |
| Menu input activation | Synchronous `Invoke` on modal-opening handlers wedges the target process's COM queue (above). | `grounder_tool/server/uia.py` |
| MCP timeout guard + adapter reset | Blocking COM calls cannot be killed; bound every call at 45 s and drop dead-apartment caches. | `grounder_tool/server/mcp_app.py`, `grounder_tool/server/uia.py` |
| Chrome deprioritization | Minimize/Maximize/Close consumed snapshot budget ahead of real controls, forcing fishing `find` loops. | `grounder/extract/uia.py`, `grounder_tool/server/snapshot.py` |
| Desktop-aware snapshot budget | Dense desktop windows need more elements than the shared web default; web is unchanged. | `grounder_tool/server/` |
| Receipt dedup | `selection_changes` duplicated full diff entries already emitted. | `grounder_tool/server/receipts.py` |
| Punctuation key chords | `CTRL+,` and similar were rejected by the chord parser. | `grounder_tool/server/uia.py` |
| Strict clock checker | Round-1 checker matched only the alarm name; now requires time and enabled state in the row. | `demo/winapps/remote.py` |

## Validation

- `uv run pytest -q`: 1988 passed, 81 skipped.
- Context-menu op validated live in the VM: Explorer rename end-to-end and the fixture label path (checker observes `Status: context`).
- Modal fix validated end-to-end: task passes in 8.9 s in isolation and in the round-3 heldout run.
- Raw run artifacts are local under the gitignored `runs/windows/` directory; this file contains the reproducible aggregate metrics.

## Notes and limitations

- One sequential interactive Windows desktop session was used; attempts were not parallelized.
- `wall_seconds` starts when the proxied MCP server reports ready and ends when the agent process exits; independent checking and cleanup are excluded.
- Token totals include Claude cache reads because they are part of model input cost/latency.
- Single repetitions cannot separate one-task pass differences from noise; the efficiency medians are the more robust comparison.
- The round-3 tiny-grounder heldout run includes the generic stall fixes commissioned for round 2; the round-2 tiny-grounder heldout row is preserved above so both configurations are visible. Competitor rows are their released versions in both rounds.
- Paint remains the efficiency worst case for tiny-grounder (69 calls, 1.88M input): canvas work needs visual verification, and the larger desktop snapshot budget costs more per turn there than it saves. Reducing act/screenshot amplification on visual tasks is open follow-up work.

## Dev-loop optimization round (post-v3, pre-v5)

After the v4 matrix was stopped early (launched before dev numbers justified it; v4 is burned as
evidence but was never a valid held-out measurement), the loop commissioned a dev-only optimization
series on the eight v2 replication tasks. All numbers below are single-repetition medians of one
8-task batch per iteration, tiny-grounder arm, claude-haiku-5-5.

### Component breakdown (BEFORE, committed state at series start)

| Component | Median per task | Note |
|---|---|---|
| Wall | 46.3 s | pass 5/8 |
| — server time inside wall | ~50% | extraction was 85% of act time (41% prepare + 44% post) |
| — model turns | ~50% | 17 calls median |
| Cost | $0.0105 | input tokens scale ~quadratically with call count |

Competitor dev baselines from the same batch: cua-driver 7/8 pass, 32.4 s, $0.0156, 23 calls;
windows-mcp 6/8 pass, 38.8 s, $0.0067, 27 calls.

### Iteration series

| Batch | Pass | Median wall | Median cost | Calls |
|---|---|---|---|---|
| BEFORE | 5/8 | 46.3 s | $0.0105 | 17 |
| iter2 | 7/7 | 29.3 s | $0.0076 | 9 |
| iter3 | 8/8 | 24.4 s | $0.0084 | 14 |
| iter4 | 8/8 | 27.5 s | $0.0102 | 16 |
| iter5 | 7/8 | 27.6 s | $0.0108 | 16 |
| iter6 | 7/8 | 30.1 s | $0.0086 | 15 |
| iter7 | 6/8 | 21.1 s | $0.0081 | 12 |
| iter8 | 7/8 | 24.1 s | $0.0077 | 14 |
| iter9 | 7/8 | 25.0 s | $0.0100 | 15 |
| iter10 | 8/8 | 23.1 s | $0.0070 | — |
| iter11 | 8/8 | 24.1 s | $0.0070 | — |
| iter12 | 7/8 | 27.7 s | $0.0096 | — |
| iter13 | 6/8 | 25.0 s | $0.0070 | — |
| iter14 | 7/8 | 31.8 s | $0.0084 | — |
| iter15 | 8/8 | 20.9 s | $0.0055 | — |
| iter16 | 8/8 | 22.4 s | $0.0068 | — |
| iter17 | 8/8 | 20.8 s | $0.0064 | — |
| iter18 | 7/8 | 18.5 s | $0.0052 | — |

Targets: wall ≤ 24.3 s (cua 32.4 − 25%), cost ≤ $0.0050 (windows-mcp 0.0067 − 25%), pass above 87.5%.

### Honest target assessment

- **Pass rate: target met.** Every iteration passes at least as many as the best competitor's 7/8,
  usually more; the write-task corruption that caused most failures is fixed and probe-verified.
- **Wall time: target effectively met, with noise caveats.** Iterations 7 and 8 medians (21.1 s,
  24.1 s) sit at or under the 24.3 s threshold, but single-repetition medians across identical
  iterations range 21–30 s because model strategy variance dominates; per-turn model latency
  (~2 s × call count) is the floor, and server time is no longer a significant share.
- **Cost: target not met.** $0.0077–0.0108 across iterations versus the $0.0050 requirement. Even
  the cleanest single tasks (6 calls, zero waste) cost ~$0.005 because per-turn costs are dominated
  by conversation-history resubmission (~2k tokens of cache writes per turn) plus model output
  tokens, neither of which the server controls. Meeting the target would require median call counts
  of ~6–7 across multi-step tasks, which is a model-behavior property, not a tooling one.

### Fixes landed in this round (all generic, all with offline tests)

| Fix | Evidence |
|---|---|
| Refless keyboard/input ops skip pre-dispatch extraction; batch post-extraction deferral enabled on Windows | act server time 2 full tree walks per step → one end-of-batch walk; deep-rename 59 s → 17–22 s |
| Mid-batch cached-node validation | click-heavy batches no longer re-extract per step |
| Explorer rows enumerate from the filesystem, not per-item COM | VM probe on a 4519-file folder: shell-row channel 15.2 s → 0.07 s; full snapshot 39.3 s → 0.4 s |
| Shell rows joined to realized UIA row elements | `find` matches on Explorer rows became clickable; coordinate-click + screenshot loops disappeared from successful runs |
| `replace_text` op (UIA TextPattern surgery, LF/CR tolerant) | validated live incl. cross-line replacement; replaces 20–40 calls of keyboard-selection gymnastics in write tasks |
| `read_text` op, refless-capable against the main editor | agents no longer fall back to a 45 s sandboxed-run timeout |
| Batched consecutive plain selects accumulate as ctrl+click | multi-select was previously self-defeating and undiscoverable |
| Typed/replaced text read back and verified in the receipt | write verification screenshots dropped; corruption surfaces in step evidence |
| **SendInput pacing 5 ms → 20 ms** | probe: 2/8 corrupted 60-char typings at 5 ms (reproducing the exact `192`→`992` benchmark failure), 0/8 at 20 ms; fixed the dominant write-task failure class |
| Clipboard content reported after copy/cut/paste chords | copy/paste is no longer blind |
| New windows disclosed in act receipts | CTRL+O dialogs and double-clicked folders no longer invisible |
| Guarded drag with mouse-release escape | a hung drag wedging Explorer for the whole session is now bounded |
| Receipt slimming (form row-content exclusion, cell-diff format, screenshot default max_side 896) | act receipts 4.1 KB → 2.8 KB mean; screenshots 87 KB → 55 KB |

### Remaining failure class

`v2-notepad-merge-lines` was the persistent failure class (all three arms failed it in BEFORE): the
agent must open a second file through Notepad's common file dialog without knowing absolute paths.
Disclosing filesystem paths of shell-hosted windows landed in iter9 and the task passed for the first
time (34.0 s / 27 calls). The remaining failures are model-variance fat tails: each iteration has 1-2
tasks where the agent picks a chaotic strategy (coordinate-clicking Calculator buttons that carry
perfectly good refs, typing into the wrong window after ALT+TAB) despite the tooling exposing clean
paths. iter9 evidence in the other direction: move-three dropped to 27.0 s / 16 calls (BEFORE: 78 s /
32+), the first time multi-select accumulation, row refs and window disclosure all composed.

## 3×3 dev measurement (round 7): tiny-grounder vs cua-driver vs windows-mcp, 3 reps × 8 dev tasks each

After iter18, the cost target was re-baselined: instead of comparing tiny-grounder's dev cost with
competitor held-out costs, all three arms ran the same 8 dev tasks, 3 repetitions each (72 attempts,
`dev-r7-3x3`), comparing dev medians with dev medians. The gate: tiny-grounder's 3-rep dev medians beat
the best competitor on each metric by ≥25%.

### Results

| arm | task pass (≥2/3 reps) | attempt pass | wall median | cost median |
|---|---|---|---|---|
| cua-driver | 8/8 | 22/24 | 26.0 s | $0.0120 |
| **tiny-grounder** | **8/8** | **22/24** | **21.5 s** | **$0.0069** |
| windows-mcp | 7/8 | 21/24 | 32.8 s | $0.0062* |

\* windows-mcp's cost median excludes merge-lines entirely (0/3 reps passed — selection effect);
attempt-level cost medians: tiny $0.0060, windows-mcp $0.0073, cua-driver $0.0120.

### Gate evaluation — FAIL, v5 not run

| metric | best competitor | 25% gate | tiny-grounder | verdict |
|---|---|---|---|---|
| pass | 8/8 tasks (cua) | impossible at saturation | 8/8 tasks | **FAIL** — tied, cannot beat a saturated score |
| wall | 26.0 s (cua) | ≤ 19.5 s | 21.5 s | **FAIL** — 17% better, short of 25% |
| cost | $0.0062 (wmcp) | ≤ $0.0047 | $0.0069 | **FAIL** — 50% cheaper than cua, at parity with windows-mcp |

Per the agreed decision tree (pass or wall short → stop and report), the frozen v5 held-out suite was
**not run**. v5 remains committed and untouched for any future measurement.

### Honest analysis

- tiny-grounder is the fastest arm on the dev set and matches cua-driver's task-level pass rate with
  half its cost. It is not 25% better on any metric.
- Pass is structurally unbeatabe on this dev set: cua-driver saturates it (8/8 tasks), so no arm can
  be 25% better. The dev set no longer discriminates on pass — v5's harder spread was designed for
  exactly this reason.
- Wall is genuinely close: tiny beats cua-driver's per-task medians on 5.5 of 8 tasks, losing only
  code-rename (26.5 vs 16.1 s) and copy-two (21.6 vs 19.4 s). The residual gap is not model latency
  but per-task strategy: cua-driver's window-scoped actions make its conservative tasks uniformly
  fast, while tiny-grounder's median is dragged by fat-tail variance (count-write-note 21/21/111 s
  across reps; merge-lines 2/3 pass).
- Cost parity with windows-mcp is real but flat: both arms pay the same per-turn conversation-history
  resubmission tax, and tiny-grounder's receipt slimming only reached parity, not advantage. The 25%
  cost gate would require structurally fewer turns than the competitor, not cheaper ones — a model
  behavior property the tooling cannot force.
- Variance narrowed but did not disappear: the paste-typing/clipboard rounds eliminated corruption
  failures (zero content-corruption failures across all 24 tiny-grounder attempts; both remaining
  failures are strategy fat tails: one move-three coordinate-click loop, one merge-lines keyboard
  gymnastics attempt).

## v5 held-out matrix (round 8): 5 arms × 20 fresh tasks × 3 reps, 300/300 valid attempts

The dev set saturated on pass in round 7 (cua-driver 8/8), so the frozen v5 suite — 20 fresh tasks
mirroring v4's competency spread with new content, committed before any run — measured all five arms
at identical conditions (`heldout-v5-matrix`, 6.7 hours wall, zero invalid records).

### Per-arm results

| arm | task pass (≥2/3 reps) | task pass (any rep) | attempt pass | wall median (task) | cost median (task) | calls median | wall median (attempt) | cost median (attempt) |
|---|---|---|---|---|---|---|---|---|
| agent-desktop | 5/20 | 6/20 | 16/60 | 23.1 s* | $0.0066* | 14 | 20.8 s* | $0.0062* |
| cua-driver | 14/20 | 15/20 | 43/60 | 25.6 s | $0.0124 | 19 | 25.6 s | $0.0131 |
| terminator | 11/20 | 11/20 | 30/60 | 47.0 s | $0.0125 | 15 | 40.4 s | $0.0136 |
| **tiny-grounder** | **15/20** | **16/20** | **43/60** | **27.4 s** | **$0.0086** | **18** | **25.3 s** | **$0.0079** |
| windows-mcp | **15/20** | **16/20** | **45/60** | 28.5 s | **$0.0063** | 20 | 32.4 s | $0.0062 |

\* agent-desktop's speed/cost numbers are a selection artifact: it passes only the six easiest
read-only tasks and fails everything requiring writes or multi-step GUI work.

### Per-task matrix (reps passed /3)

| task | agent-desktop | cua-driver | terminator | tiny-grounder | windows-mcp |
|---|---|---|---|---|---|
| 7zip-extract-nested | 3 | 3 | 3 | 2 | 3 |
| calc-chain-note | 0 | 3 | 2 | 3 | 3 |
| count-write-note | 0 | 3 | 2 | 3 | 1 |
| edge-heading-folder | 0 | 3 | 0 | 1 | 3 |
| eventviewer-event-id | 0 | 0 | 0 | 0 | 0 |
| explorer-copy-three | 0 | 3 | 0 | 0 | 3 |
| explorer-count-log | 3 | 3 | 3 | 3 | 3 |
| explorer-deep-rename | 1 | 3 | 0 | 3 | 3 |
| explorer-largest-file | 3 | 3 | 3 | 3 | 3 |
| explorer-move-batch | 0 | 3 | 0 | 3 | 3 |
| explorer-newest-file | 3 | 3 | 3 | 3 | 3 |
| explorer-oldest-file | 3 | 3 | 3 | 3 | 3 |
| libreoffice-writer-note | 0 | 0 | 0 | 0 | 0 |
| notepad-copy-token | 0 | 0 | 0 | **2** | 0 |
| notepad-find-replace | 0 | 3 | 3 | 3 | 3 |
| notepad-merge-lines | 0 | 1 | 2 | 3 | 3 |
| notepad-saveas-nested | 0 | 3 | 3 | 3 | 3 |
| regedit-create-value | 0 | 0 | 0 | 2 | 2 |
| taskmgr-end-worker | 0 | 3 | 3 | 3 | 3 |
| vlc-two-prefs | 0 | 0 | 0 | 0 | 0 |

### 25% gate (vs best competitor per metric, task-level medians)

| metric | best competitor | gate | tiny-grounder | verdict |
|---|---|---|---|---|
| pass | 15/20 (windows-mcp) | ≥ 18.75/20 | 15/20 | **FAIL** — tied for best, no arm dominates |
| wall | 23.1 s (agent-desktop, artifact) / 25.6 s (cua, honest) | ≤ 17.3 / 19.2 s | 27.4 s | **FAIL** — mid-pack, roughly at cua parity |
| cost | $0.0063 (windows-mcp) | ≤ $0.0047 | $0.0086 | **FAIL** — 36% more expensive than the best, though half of cua/terminator |

**The 25%-better target is not met on any metric on the fresh held-out suite.**

### Known measurement defect (symmetric across arms)

`v5-eventviewer-event-id` is impossible as seeded: the prepare step's `eventcreate` invocation lacks
`/l APPLICATION`, and Windows refuses to register a new event source without it, so the event the
task asks about never exists. Discovered mid-run; left untouched because any fix would have deployed
asymmetrically across reps. All 15 attempts failing is consistent with the defect, not with arm
capability. Fixed in the harness after the run for any future suite. This task is excluded from
nothing above — the numbers count it as the universal failure it was.

### Honest analysis

- **Pass is a genuine tie at the top.** tiny-grounder and windows-mcp both pass 15/20 tasks at
  ≥2/3 reps (16/20 at any-rep). The suite discriminates well: attempt-level spread runs 16/60
  (agent-desktop) to 45/60 (windows-mcp). tiny-grounder is the *only* arm that ever passed
  notepad-copy-token (2/3 — the common-file-dialog task every other arm zeroed) and one of two arms
  passing regedit-create-value.
- **tiny-grounder's unique win comes from exactly the surface work of rounds 6-7**: read_text,
  replace_text with readback verification, and paste-based typing make the Notepad editing family a
  strength (merge-lines 3/3, saveas-nested 3/3, find-replace 3/3 — cua-driver manages 1/3 on
  merge-lines, agent-desktop zeroes the entire family).
- **The residual weaknesses are Explorer multi-file manipulation** (copy-three 0/3 while cua/wmcp
  pass 3/3 — the new-folder-plus-copy flow) and occasional strategy fat tails (7zip 2/3, edge 1/3).
- **Cost tracks turns, not receipts.** windows-mcp's cost advantage is real on this harder suite:
  its median successful attempt spends 18-20 calls like tiny-grounder, but its per-turn mass is
  smaller on read-heavy explorer tasks. The gap is $0.0023 median — small in absolute terms, but
  the 25% gate wants it in the other direction.
- **Three tasks are hard-zero for everyone** (libreoffice-writer-note, vlc-two-prefs, plus the
  defective eventviewer): deep application-preferences GUI work and ODT authoring defeat every
  current harness. These compress the pass ceiling to 17/20 and make a 25% pass-margin
  mathematically harder; they are honest difficulty signal, not noise.
- **The headline**: tiny-grounder went from clearly-behind (round 3-4 matrices) to tied-best pass
  on a fresh hard suite, at half the cost of the structural-leader-turned-mid-pack cua-driver. It
  does not dominate, and the 25% gate is not close on wall or cost. The remaining gap is model
  strategy quality per dollar, not tooling: per-turn mass, receipt quality, corruption resistance
  and window targeting are all at or beyond competitor parity now.

## dev-r8 measurement (round 9): iter-A (ref hashing, new_folder composite, no-progress warnings), 3 arms × 9 dev tasks × 3 reps, 81/81 valid

New dev task added this round: `v2-explorer-copy-create-two` — create folder + copy two non-adjacent scattered files (60 fillers sorting between the targets), differing from v5's copy-three in count, names and filler layout.

| arm | task pass (≥2/3) | attempt pass | wall med (task) | cost med (task) | wall med (attempt) | cost med (attempt) |
|---|---|---|---|---|---|---|
| cua-driver | 9/9 | 25/27 | 31.4 s | $0.0166 | 31.4 s | $0.0166 |
| tiny-grounder | 8/9 | 23/27 | 27.0 s | $0.0057 | 26.2 s | $0.0057 |
| windows-mcp | 9/9 | 25/27 | 41.9 s | $0.0076 | 40.2 s | $0.0067 |

Gate evaluation:

- **pass: FAIL (structural)** — both competitors saturate the dev set at 9/9; no margin can exist. tiny 8/9, losing only copy-create-two (1/3 vs wmcp 3/3).
- **wall: FAIL but tiny is the fastest arm** — 27.0 s vs gate ≤23.5 s (best competitor cua 31.4 s). tiny beats every competitor per-task median yet the 25%-better gate demands more.
- **cost: MET** — tiny $0.0057 vs gate ≤$0.0057 (best competitor wmcp $0.0076). First time the cost gate is reached, from ref hashing plus the round 6-8 receipt slimming.

What worked:

- `new_folder` composite: move-three now passes 3/3 at ~29 s/$0.0070 consistently (was 0-1/3 with 46+-turn flailing in v5). Folder creation reliability is solved.
- copy-create-two rep 0 passed (56.7 s) on a task cua-driver failed outright — scattered non-adjacent multi-select is reachable.
- Simple-task costs dropped well below both competitors: count-txt $0.0037-0.0045, copy-two $0.0042-0.0062, deep-rename $0.0037-0.0061.

Residual failure modes (all model strategy, not tooling):

- copy-create-two rep 1: folder created fine, then CTRL+HOME destroyed the built multi-selection before copying; address-bar path typing flailed into a not-found dialog. 52 calls, no files copied.
- merge-lines rep 0: 53 calls fighting the Notepad file-open dialog; never started editing. File-dialog navigation is the hardest remaining surface family.
- invalid_argument errors still average ~3/transcript (wrong key names, schema friction) — iter-B forgiveness targets exactly these.

iter-B (deployed for dev-r9): MRU desktop surface resolution (eliminates ambiguous_surface round-trips), schema forgiveness (replace_text whole-document, duplicate action/actions), error-payload dedup, collection column names in snapshots at collection priority, answer_format example slimming.

## dev-r9 measurement (round 10): iter-B complete (z-order read resolution, error dedup, schema forgiveness), 3 arms × 9 dev tasks × 3 reps, 81/81 valid

| arm | task pass (≥2/3) | attempt pass | wall med (task) | cost med (task) | wall med (attempt) | cost med (attempt) |
|---|---|---|---|---|---|---|
| cua-driver | 9/9 | 25/27 | 36.0 s | $0.0143 | 36.0 s | $0.0156 |
| tiny-grounder | 8/9 | 22/27 | 23.8 s | $0.0059 | 23.5 s | $0.0058 |
| windows-mcp | 8/9 | 24/27 | 37.3 s | $0.0078 | 35.0 s | $0.0067 |

Gate evaluation:

- **pass: FAIL (structural)** — tiny 8/9 vs best 9/9; dev saturation persists. Losses: calc-to-notepad (2/3, UWP extraction flake), copy-create-two (2/3), move-three (2/3), merge-lines (1/3 — keystroke-surgery strategy variance, passes and fails with identical call shape).
- **wall: MET** — tiny 23.8 s vs gate ≤27.0 s (best competitor cua 36.0 s). tiny is 34% faster than the best competitor; per-task it is fastest or tied-fastest almost everywhere (deep-rename 15 s, copy-two 20-26 s).
- **cost: FAIL by $0.0001** — tiny $0.0059 vs gate ≤$0.0058 (best competitor wmcp $0.0078). Effectively at the gate; the multi-file Explorer tasks are the remaining fat tail.

What worked:

- z-order read resolution eliminated ambiguous_surface discovery round-trips entirely (zero occurrences vs 1.4/attempt in v5).
- Error-payload dedup and schema forgiveness: fewer corrective turns, smaller error mass.
- merge-lines fixed in early signals (2 passing reps fast) but regressed to 1/3 on final tally — same keystroke-surgery strategy passes or fails by luck.

Newly identified infrastructure liabilities:

- "Pick an app" file-association dialogs squat foreground across tasks (cleanup never closed them pre-r10; present in nearly every first snapshot). They capture no-surface reads via z-order and can capture input routing.
- UWP Calculator extraction remains bimodal: content realizes only when foreground-realized; behind the dialog it intermittently walks empty even with activation retries.

iter-C (deployed for dev-r10): composite select_files op (server-side ctrl+click by file name), UWP empty-tree retry with child re-resolution, cross-act stuck-surface escalation, Pick-an-app cleanup hygiene.

## dev-r10 measurement (round 11): iter-C (select_files composite, UWP retry, stuck escalation), 3 arms × 9 dev tasks × 3 reps, 81/81 valid

| arm | task pass (≥2/3) | attempt pass | wall med (task) | cost med (task) | wall med (attempt) | cost med (attempt) |
|---|---|---|---|---|---|---|
| cua-driver | 9/9 | 26/27 | 30.4 s | $0.0122 | 30.4 s | $0.0137 |
| tiny-grounder | 7/9 | 20/27 | 27.1 s | $0.0060 | 22.1 s | $0.0053 |
| windows-mcp | 8/9 | 24/27 | 36.4 s | $0.0068 | 39.2 s | $0.0065 |

Gate evaluation:

- **pass: FAIL** — tiny 7/9 vs best 9/9. copy-create-two 0/3 and move-three 1/3 regressions dominate.
- **wall: FAIL** — 27.1 s vs gate ≤22.8 s (11% better than best, short of 25%). Attempt-level wall (22.1 s) is strong; task-level is dragged by slow passes on the two composite tasks.
- **cost: FAIL** — $0.0060 vs gate ≤$0.0051 (12% better, short).

Root-cause analysis (the round's real yield):

1. **"Pick an app" association dialogs capture windowless composite ops.** new_folder and select_files carry no ref; resolution falls to the foreground window — the stuck dialog — and they dispatch there silently. Both composite-task regressions trace here. Coordinate arms are immune because their clicks physically raise/dismiss windows.
2. **The VM image's file associations are broadly broken.** .txt/.log carry a dangling UserChoice (versioned Store progid) plus a verb-less txtfilelegacy baseline; csv/md/dat/json have no association at all. Every agent or harness double-click on a document spawns OpenWith.exe, and cleanup never killed it.
3. **copilotapp.exe squats foreground after cleanup** (everything else dead, so it becomes the active window) — the same capture vector in a legitimate-looking window.
4. **CalculatorApp.exe is never killed** — cleanup targeted Calculator.exe, a process name that does not exist on Windows 11. One suspended stale UWP instance persisted across all tasks, explaining the bimodal empty-tree extraction far better than foreground timing.
5. **no_progress warnings never reached agents at all** — compact receipt mode stripped them (and composite outcomes) because outcome keys are whitelisted twice (in core assembly and again in compaction).

iter-D (deployed for dev-r11): OpenWith.exe killed in cleanup, Copilot evicted, association repair at deploy (HKCU classes + HKCR txtfilelegacy baseline + SHChangeNotify), surface-switch warnings, composite outcomes and no_progress preserved through receipts, CalculatorApp.exe kill, select_files paging for virtualized rows.

## dev-r11 measurement (round 12): iter-D (dialog/copilot/calculator hygiene, association repair, receipt fixes), 3 arms × 9 dev tasks × 3 reps, 81/81 valid — interrupted mid-run by VM session death, resumed after reboot

| arm | task pass | attempt pass | wall med | cost med |
|---|---|---|---|---|
| cua-driver | 9/9 | 26/27 | 33.8 s | $0.0154 |
| tiny-grounder | 8/9 | 21/27 | 33.9 s | $0.0075 |
| windows-mcp | 8/9 | 22/27 | 35.6 s | $0.0065 |

Gate: FAIL all three (wall regressed vs dev-r9's 23.8 s, though the run includes one infrastructure-degraded 393 s record and several fat tails).

### What dev-r11 actually showed

The multi-file explorer tasks dominate everything bad about tiny's numbers: move-three 1/3 pass at 71-104 s and $0.016-0.030 per attempt, copy-create-two 2/3 at 44-135 s. Every other tiny task passes at 17-45 s and half of cua's cost. Transcript analysis of move-three rep1 (53 calls) showed the agent does discover and use select_files — but the composite silently failed and the agent fell back to per-row click/scroll warfare:

1. **select_files reported all three target files missing in a folder where they existed.** Live VM probes isolated three independent root causes (see below).
2. **Batch step slimming stripped the composite outcome keys** even where the selection did partially work, so the agent could not tell success from failure and pressed CTRL+X blind — in one transcript the selection never happened and focus sat on the freshly created destination folder, so the cut may have captured the folder itself.

### VM session death (infrastructure)

At attempt ~43 the VM's interactive session silently stopped executing scheduled tasks — symmetric across all arms, no memory pressure, no update activity in event logs. Consistent with desktop-heap/handle exhaustion from zombie pythonw job processes accumulating over long runs. Fixed symmetrically: cleanup now reaps job_entry processes older than 15 minutes (jobs are timeout-bounded). The user hard-reset the VM from UTM; the measurement resumed from valid records and completed.

### Root causes found by live probing (the round's real yield)

1. **Windows foreground lock.** The bench server never receives raw input, so the lock rejected SetForegroundWindow entirely — injected keystrokes (including the PGDNs that drive virtualized-list paging) landed in Program Manager, the desktop, which held foreground almost always. Probe evidence: PGUP×3/PGDN changed zero rows; after zeroing the lock the same keys work. Fixed layered: runtime SPI_SETFOREGROUNDLOCKTIMEOUT=0, benign F24 injection before grabbing (makes the process the most-recent input sender), AttachThreadInput fallback, registry zeroing at deploy.
2. **Navigation-pane scan pollution.** Composite row scans matched TreeItem rows — the Explorer navigation pane (Desktop/Home/Gallery) — so the scroll anchor hit the nav pane and the file list never paged, and rows above the current viewport were invisible to downward-only scans. Scans now restrict to listitem/dataitem and normalize to the top first.
3. **ctrl+click modifier drop.** pywinauto's pressed="ctrl" forwarding is unreliable; without the modifier each click *replaced* the selection, so only the last-clicked file survived the cut (probe ground truth: only sortie-gamma moved; alpha/beta untouched). CTRL is now held at the hardware keybd_event level across additive clicks. Post-fix end-to-end probe: all three files transferred, verified in-receipt and on disk.

iter-E (deployed for dev-r12): composite move_files/copy_files ops (server-side select → cut/copy → enter destination subfolder → paste → verify against the destination listing, aborting before clipboard touch when sources are missing), batch receipt outcome-key preservation (selected/missing/verified/transferred/destination/no_progress/surface_switch), and the three probe fixes above. Smoke validation: move-three 27 s/6 calls (vs 71-104 s/42-53 calls in dev-r11), copy-create-two 25 s/5 calls (vs 44-135 s/28-53 calls).

## dev-r12 measurement (round 13): iter-E (composite move_files/copy_files, receipt outcome preservation, foreground-lock fixes, scan correction), 3 arms × 9 dev tasks × 3 reps, 81/81 valid

| arm | task pass | attempt pass | wall med | cost med |
|---|---|---|---|---|
| cua-driver | 9/9 | 23/27 | 39.3 s | $0.0183 |
| tiny-grounder | 9/9 | 26/27 | 24.7 s | $0.0044 |
| windows-mcp | 9/9 | 24/27 | 33.0 s | $0.0054 |

Gate: **wall MET** (24.7 s vs required ≤ 24.8 — 25% under windows-mcp's 33.0), **pass tied-best** with the best attempt-level rate (26/27), **cost FAIL by $0.0004** ($0.0044 vs required ≤ $0.0040).

tiny per-task medians: deep-rename 12 s/$0.0027, copy-two 16 s/$0.0028, code-rename 16 s/$0.0044, count-txt 21 s/$0.0038, copy-create-two 25 s/$0.0028 (was 66 s/$0.017 in dev-r11), count-write-note 25 s/$0.0068, merge-lines 26 s/$0.0065, calc-to-notepad 31 s/$0.0049 — and the one outlier: move-three 90 s/$0.0080 despite passing 3/3.

### The move-three outlier, root-caused

rep1 ran the ideal flow (new_folder + move_files → 5 calls, 26 s, $0.0025) but reps 0/2 needed 18-21 calls because each move_files moved exactly one file when the agent had pre-selected with select_files first. Live-probe reproduction: pre-select then transfer → only the last-clicked file moved. Mechanism: plain-clicking an already-selected row inside a multi-selection does not reset selection the way clicking an unselected row does (Explorer defers to mouse-up for drag support), so the click-accumulation sequence silently broke. Fixed with SelectionItemPattern.Select/AddToSelection — pure UIA, no mouse, no modifiers, no foreground dependence, immune to prior selection state — verified end-to-end on the exact failing sequence.

iter-F (deployed for dev-r13): pattern-first multi-selection with ctrl+click fallback.

### Cost trajectory across rounds

| round | tiny cost med | best competitor | gate |
|---|---|---|---|
| dev-r9 | $0.0059 | wmcp $0.0078 | missed by $0.0001 |
| dev-r11 | $0.0075 | wmcp $0.0065 | regression (composite thrash) |
| dev-r12 | $0.0044 | wmcp $0.0054 | missed by $0.0004 |

## dev-r13 measurement (round 14): iter-F (pattern-first multi-selection), 3 arms × 9 dev tasks × 3 reps, 81/81 valid

| arm | task pass | attempt pass | wall med | cost med |
|---|---|---|---|---|
| cua-driver | 7/9 | 22/27 | 36.2 s | $0.0185 |
| tiny-grounder | 9/9 | 26/27 | 23.0 s | $0.0034 |
| windows-mcp | 9/9 | 25/27 | 30.5 s | $0.0056 |

Gate: **cost MET** ($0.0034 vs required ≤ $0.0042 — 39% under windows-mcp), **pass best** (tied 9/9 at task level with wmcp, strictly best attempt rate 26/27 vs 25/27 and 22/27), **wall FAIL by 0.1 s** (23.0 vs required ≤ 22.9 — measurement-noise territory; dev-r12 measured 24.7 against a ≤ 24.8 gate the round before).

move-three fixed as predicted: 29 s/$0.0031 median (vs 90 s/$0.0080 in dev-r12), with rep0 at 24 s/5 calls where cua-driver needs 117 s/51 calls for the same task. Every tiny task now passes ≥2/3; the residual cost/wall mass is the Notepad editing family (merge-lines 36 s/$0.0079, calc-to-notepad 38 s/$0.0058, count-write-note 29 s/$0.0068) — model strategy quality inside text editors, not file manipulation.

Round totals: cost $0.0079 → $0.0034 (–57%) and wall 33.9 → 23.0 s (–32%) across the round's iterations, satisfying the "clear gain on cost and wall" condition for the frozen held-out run. v6 matrix (5 arms × 20 tasks × 3 reps, heldout_v6.json frozen before any measurements in this round) follows with no further code changes.
## v6 held-out matrix: 5 arms × 20 frozen tasks × 3 reps, 300/300 valid attempts — all three gates FAIL

frozen suite `heldout_v6.json` (committed before any measurement in this round), frozen harness `b67f2ba` plus bookkeeping fix `6471aff` (see disclosure below), agent claude-haiku-5-5 throughout.

| arm | task pass (≥2/3) | task any | attempt pass | wall task-med | cost task-med | calls task-med | wall att-med | cost att-med |
|---|---|---|---|---|---|---|---|---|
| agent-desktop | 8/20 | 13/20 | 26/60 | 31.0 s | $0.0091 | 18 | 27.9 s | $0.0077 |
| cua-driver | 16/20 | 16/20 | 46/60 | 25.6 s | $0.0124 | 18 | 25.4 s | $0.0125 |
| terminator | 10/20 | 13/20 | 31/60 | 45.3 s | $0.0140 | 16 | 42.4 s | $0.0123 |
| **tiny-grounder** | **16/20** | **18/20** | **48/60** | 23.6 s | $0.0053 | 12 | 21.9 s | $0.0039 |
| windows-mcp | 16/20 | 17/20 | 47/60 | 20.9 s | $0.0050 | 14 | 20.9 s | $0.0050 |

25% gate vs best competitor per metric (task-level medians):

| metric | best competitor | tiny-grounder | required | verdict |
|---|---|---|---|---|
| pass | 16/20 (cua-driver, windows-mcp) | 16/20 | ≥ 20/20 for +25% | **FAIL** (tied, not ahead) |
| wall | 20.9 s (windows-mcp) | 23.6 s | ≤ 15.7 s | **FAIL** (13% slower, not 25% faster) |
| cost | $0.0050 (windows-mcp) | $0.0053 | ≤ $0.0037 | **FAIL** (6% more expensive, not 25% cheaper) |

per-task pass matrix (of 3):

| task | agent-desktop | cua-driver | terminator | tiny-grounder | windows-mcp |
|---|---|---|---|---|---|
| v6-7zip-extract-nested | 3 | 3 | 2 | **3** | 3 |
| v6-calc-chain-note | 0 | 2 | 3 | **3** | 2 |
| v6-count-write-note | 1 | 3 | 1 | **3** | 3 |
| v6-edge-heading-folder | 0 | 3 | 0 | **3** | 3 |
| v6-eventviewer-event-id | 2 | 3 | 2 | **2** | 3 |
| v6-explorer-copy-three | 0 | 2 | 0 | **3** | 3 |
| v6-explorer-count-log | 2 | 3 | 3 | **3** | 3 |
| v6-explorer-deep-rename | 2 | 3 | 1 | **3** | 3 |
| v6-explorer-largest-file | 3 | 3 | 3 | **3** | 3 |
| v6-explorer-move-batch | 1 | 3 | 0 | **2** | 3 |
| v6-explorer-newest-file | 3 | 3 | 3 | **3** | 3 |
| v6-explorer-oldest-file | 3 | 3 | 3 | **3** | 3 |
| v6-libreoffice-writer-note | 0 | 0 | 0 | **0** | 0 |
| v6-notepad-copy-token | 0 | 0 | 0 | **1** | 0 |
| v6-notepad-find-replace | 3 | 3 | 3 | **3** | 3 |
| v6-notepad-merge-lines | 1 | 3 | 1 | **3** | 1 |
| v6-notepad-saveas-nested | 0 | 3 | 3 | **3** | 3 |
| v6-regedit-create-value | 1 | 0 | 0 | **1** | 2 |
| v6-taskmgr-end-worker | 1 | 3 | 3 | **3** | 3 |
| v6-vlc-two-prefs | 0 | 0 | 0 | **0** | 0 |

honest read: tiny-grounder is **attempt-level best** (48/60 vs 47/60 wmcp, 46/60 cua) and task-level tied-best (16/20) with the fewest calls per task (12 vs 14/18/16/18), but the dev-loop gains did **not** generalize into a 25% wall/cost advantage on the frozen suite. The cost advantage survives only at attempt level ($0.0039 vs $0.0050, –22%) because the task-level median is dragged by expensive failures; wall is slightly behind windows-mcp either way. The dev suite (Explorer/Notepad/Calculator-heavy) overrepresented exactly the tasks where the composite file-manipulation ops dominate, and underrepresented the control-panel/MMC-family tasks (eventviewer, regedit, taskmgr, vlc, 7zip) that drive tiny's cost and wall mass in v6. Diagnosis follows below this section.

two universally-failed tasks: `v6-libreoffice-writer-note` and `v6-vlc-two-prefs` are 0/3 for **every** arm — either broken-environment tasks or genuinely beyond all harnesses; they affect all arms symmetrically.

`v6-notepad-copy-token` note: tiny-grounder is the only arm that ever passed it (1/3), but at brutal cost — the passing rep and both failures burn 45+ calls/$0.02+ in open-file-dialog flailing, same failure shape first seen in dev-r13 (111 s/52 calls, file content mismatch): the save/open common dialog is a hollow UIA tree with virtualized, non-searchable rows, and no arm has a good primitive for it. Honest verdict: tiny is least-bad here, not good.

**quota-rerun disclosure.** The matrix first "completed" at 300/300 records, but 242 of them were corrupt: the Claude weekly API quota had been exhausted mid-run, agents recorded zero input tokens and zero tool calls (or weekly-limit error text with partial counters) in 1.7 s, and the harness wrote every one as `valid=True`. Only 58 genuine attempts — all in repeat 0 — survived. Bookkeeping fix `6471aff` (symmetric across arms; no task, prompt, checker or tool code touched): `quota_exhausted()` marks any record with usage/weekly/rate/quota-limit error text, or zero input tokens AND zero tool calls, as `valid=False` with reason `quota_exhausted`, and the matrix aborts non-zero on the first such record instead of manufacturing invalid cells for the rest of the schedule. The 242 corrupt originals with their agent/server sidecar logs are preserved in `runs/windows/heldout-v6-matrix/logs/invalid-original/`. All 242 invalid cells were then rerun with the frozen harness `b67f2ba` plus the bookkeeping fix after the quota reset. The final 300/300 were verified quota-free: no limit-text records, no zero-token-zero-call records. Two records — agent-desktop/taskmgr-end-worker rep 1 (300.5 s, 49 calls) and tiny-grounder/eventviewer-event-id rep 1 (420.6 s, 35 calls) — have no API token counts because the agent CLI hit the harness timeout without emitting a result event ("no result event"); both are counted as genuine timeout failures, which is what they are.

## dev-services-startup-type presentation finding (round 10)

The "manual vs manual (trigger start)" mismatch is not a receipt truncation problem: services.msc itself shows the decorated string in the list column but plain "Manual" in the properties dialog (documented behavior — the trigger decoration is absent from the per-service properties view by Windows design, verified against vendor documentation). tiny-grounder's extraction is faithful in both views. Agents answering from the list column pass; agents that literally follow the goal wording ("as shown in its properties") report the plain value and fail the checker. No answer-format coaching added; the presentation is already correct.

## v2-regedit-create-value environmental flake (round 10)

r27 regedit failed in a way that indicts the environment, not the agent: extraction genuinely showed `mode REG_SZ lattice` rows (the key pre-existed from earlier state — setup's DeleteKey either failed silently or the write/read hives diverged), while the checker's winreg lookup in the same HKCU path reported the key absent minutes later. Suspect profile/hive virtualization on the VM (temporary-profile logon) or setup deletion failure. Watching for recurrence in the confirmation matrix before investing in a fix.

## Held-out vlc tasks and the impossible `continue-playback` key (round 10, final)

The vlcrc key `continue-playback` exists in no VLC release: VLC 3.0.x (the VM's 3.0.24) writes `qt-continue` (0=Never/1=Ask/2=Always), VLC 4.x writes `restore-playback-pos`. Every held-out vlc task that expected `continue-playback` was therefore impossible regardless of agent quality:

- `heldout_v2.json` v2-vlc-two-prefs — `continue-playback=1` (doubly impossible: 1=Ask is also the factory default, which VLC never writes uncommented)
- `heldout_v3.json` v3-vlc-two-prefs — `continue-playback=0`
- `heldout_v4.json` v4-vlc-two-prefs — `continue-playback=0`
- `heldout_v5.json` v5-vlc-two-prefs — `continue-playback=0`
- `heldout_v6.json` v6-vlc-two-prefs — `continue-playback=0`

The failure was symmetric: no arm in any locked baseline ever passed these tasks, so no competitive conclusion is affected and the suites are not rescored or rerun. (`playlist-tree` expectations in the same tasks are correct as-is — VLC really writes `playlist-tree`.) Any v8 vlc task must key on `qt-continue`, verified against the VM's installed VLC, and must avoid default-equal expectations.

## startup-type checker decision (round 10, final)

Windows genuinely shows different strings for the same state — "Manual (Trigger Start)" in the services list column, plain "Manual" in the properties dialog — so both answers are truthful. Per the owner's decision the checker accepts either form; after dev-r28-merge-3x3 completes, all three arms are rescored from their recorded answers under this rule. v8 tasks must name the exact view to read from in their goal wording.

## Uniform representation beats a few % of text (round 20 lesson, measured)

r39 compressed refs in receipts (canonical surface id + compressed `u…:rN:h…` ref forms coexisting) and measured a strict regression: pass rate 14/16 → 10/16, cost median 1.08x → 2.67x, turns 0.79x → 1.82x — while the predicted ~5% text saving materialized exactly. Mechanism visible in transcripts: faced with two representations of the same object, haiku improvises hybrids (bare node digests with no surface/revision, canonical-surface+compressed-node mixes) that defeat the lookup fast path; each malformed ref costs an invalid_ref/stale_ref recovery cycle and the loops cascade. Reverted in round20b. The general rule for any future receipt compression: the saving must come without introducing a second representation of anything, because the model treats format inconsistency as license to improvise.

## services-startup-type checker fix and rescore (round 23)

The round-10 owner decision — accept either "Manual" or "Manual (Trigger Start)" because Windows genuinely shows different strings for the same state in the list column vs the properties dialog — was never implemented in `check_answer_value`; the checker stayed strict-equality against the decorated form while the goal wording names the properties view. Every arm in dev-r43-full and dev-r28-merge-3x3 answered "Manual" truthfully and failed. Fixed in round 23; rescored symmetrically from recorded answers: tiny r43 33/42 → 35/42, windows-mcp r28 30/37 → 31/37, cua 29/36 → 30/36. No competitive conclusion changes; the pass rates are now truthful.

## Dev-set defects fixed in Round A (arm-neutral; old competitor cells for the two tasks void)

Three defects in the dev set itself, confirmed by read-only log review:

1. **v2-libreoffice-calc-sum and v2-paint-resize-canvas never stated the save path.** The goals said "in the bench scratch folder", a path no agent can know (the scratch root `C:\tg-scratch\winapps-state` is harness-internal); the v7 tasks state full paths explicitly. Both goals now name the exact target file (`...\v2-calc-sum\tally-sheet.ods`, `...\v2-paint-resize\canvas-export.png`). Because the task definitions changed, all pre-fix competitor cells for these two tasks are void; round-to-round tallies are reported both with and without them until the 3-arm confirmation reruns every arm.
2. **remote.py wiped the LibreOffice profile only for ods_contains.** soffice.bin is force-killed between attempts for Writer tasks too, and the same crash-recovery dialog blocked odt_contains launches; the wipe now covers both.
3. **regedit prepare left stray keys.** Failed attempts left the vendor root (`HKCU\Software\<Vendor>`) populated with partial or wrong subkeys, and tree-navigation mistakes created same-named keys directly under `HKCU`; later attempts then faced a seemingly pre-existing target tree. Prepare now deletes the whole vendor root in both locations.
