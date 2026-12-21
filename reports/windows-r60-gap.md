# Windows r60 gap analysis

## Decision target

Same-window r60 has 42 valid attempts per arm. Windows-MCP (W) passed 39/42 at median **$0.005762** and **29.35 s**. Tiny pinned at addc845 (T) passed 41/42 at median **$0.005920** and **33.95 s**. The requested 0.75x targets are therefore **$0.004321** and **22.01 s**. T needs to save $0.001598 (27.0%) and 11.94 s (35.2%) per median attempt.

For the seven cost-losing tasks, the per-task paired medians show $0.03052 of excess cost across the 21-task set, or about **$0.001453 per attempt** if those seven task medians were brought to W parity. That projects to roughly $0.00447 and leaves another $0.00015 to reach the cost target. Their wall-time excess sums to 162.6 s, or **7.74 s per attempt** over 21 tasks. Equalizing those seven task medians projects to 26.21 s and leaves about **4.20 s** to cut. These are additive projections from task medians, not a reconstruction of the suite median.

## Ranked levers

| Rank | General lever | Measured opportunity per attempt | Estimate and risk |
|---|---|---:|---|
| 1 | Return useful focused-control and row readback after ref-less typing and selection; preserve it in the act receipt so the agent does not need OCR/screenshot verification. | Calc alone has 15 more T turns than W; Task Manager has 9.5 more. Combined task-median excess is **$0.000828 and 3.52 s** averaged over 21 tasks. | Use the receipt savings shown below; highest-confidence cost lever. Risk: reporting focus as a written value or a row as selected without readback could reduce pass rate. Only mark verified when the control itself reads back the result. |
| 2 | Preserve surface handoff and dialog outcome through Save As / modal transitions. Include the replacement surface and the post-save title/path in the receipt, then accept the current replacement ref for subsequent actions. | Notepad Save As: **+$0.00303** and **+28.7 s** on that task; averaged over 21, **$0.000145 and 1.36 s**. Calc also has stale surface/ref errors in its Save As tail. | The task median parity estimate above. Risk: a dialog can close without saving, or a filename can update before the destination is correct; distinguish “dialog closed”, “document renamed”, and “saved to path”. |
| 3 | Verify combo selection by the combo display; avoid popup-click, screenshot, retry loops. | VLC two-prefs: **+$0.00362 and +16.9 s**; **$0.000173 and 0.80 s** averaged over 21. | R60 T is old addc845; r61 includes the restored keyboard-first and selected-option/readback behavior. Re-measure before adding more combo logic. Risk: popup/Enter false positives can dismiss Preferences or save defaults. |
| 4 | Make confirmation dialogs and changed list rows visible in receipts/find results, so the agent can confirm one row once and act on the resulting dialog without searching the same surface again. | Task Manager: **+$0.00835 and +38.1 s** on that task; **$0.000398 and 1.81 s** per suite attempt. | Task-median parity estimate. Risk: virtualized lists can retain stale rows; require current revision and unique row identity before offering an action. |
| 5 | Reduce repeated state checks after Save only when the Save action receipt carries the setting’s committed state. | VLC playlist-tree: **+$0.00264 and +15.8 s**; **$0.000126 and 0.75 s** averaged over 21. | Small turn delta (+0.5) but high elapsed time. Risk: a checked box before Save is not evidence that the setting persisted. |
| 6 | Return table-row cell values from the existing read_rows/find path so Event Viewer and similar grids do not need OCR. | Event Viewer: same median turns and calls as W, but **+$0.00176 and +5.2 s** on that task; **$0.000084 and 0.25 s** suite-wide. | Lower priority; no proven turn saving in r60. Risk: virtualized or sorted rows need visible row order and cell names in the receipt. |
| 7 | Return selected-state and final destination readback for file selection/extraction, so repeated clicks and destination checks can stop. | 7-Zip: T uses 0.5 fewer turns, but 21.5 more counted action steps; **+$0.00206 and +22.3 s** on that task, or **$0.000098 and 1.06 s** averaged over 21. | Risk: selected means highlighted, not necessarily accepted by the file operation; keep a separate transferred/extracted result. |
| 8 | Instrument latency spans, then reduce fixed waits only where the state is already observable. | To cover the residual wall gap after the seven task parity projection, saving **0.32 s × 13 median T calls = 4.16 s** would be enough arithmetically. It is not yet a measured saving. | Do not remove delays by guesswork. Risk is early actions racing UIA or a save dialog that has not settled. |

## Server-side latency

I parsed every `call` event in the r60 `server.jsonl` files: **710 T calls and 953 W calls**. `ms` equals `proxy_ms` in these records. The logged `extract_ms`, `rank_ms`, `safety_ms`, and `settle_ms` are zero, so these files do not split adapter time into snapshot walking versus act settling/readback. The figures below are measured call durations, not inferred time saved.

| Tool / operation | T count | T median / mean / p90 | W count | W median / mean / p90 |
|---|---:|---:|---:|---:|
| snapshot / Snapshot | 116 / 26 | 44 / 168 / 402 ms | 26 | 509 / 1,399 / 2,251 ms |
| act / Click | 336 / 231 | 1,161 / 1,375 / 2,526 ms | 231 | 595 / 633 / 900 ms |
| T act click | 138 | 1,570 / 1,561 / 2,233 ms | — | — |
| T act type | 31 | 841 / 1,307 / 2,844 ms | — | — |
| T act replace_text | 15 | 1,462 / 1,475 / 2,862 ms | — | — |
| T act key | 52 | 936 / 1,002 / 2,167 ms | — | — |
| T act copy_files / select_files | 4 / 4 | 7,214 / 5,984 / 9,382 ms; 4,565 / 4,300 / 5,040 ms | — | — |
| find | 96 | 26 / 158 / 312 ms | — | — |
| OCR / Screenshot | 34 / 68 | 732 / 741 / 878 ms; 339 / 351 / 406 ms | 313 screenshots | 181 / 691 / 2,118 ms |
| W Scroll / Wait / Type | — | — | 39 / 146 / 58 | 5,610 / 8,745 / 17,056 ms; 1,026 / 1,483 / 2,028 ms; 1,976 / 2,073 / 2,852 ms |

Across attempts, median server-log call time averaged within each run is 0.759 s for T and 0.963 s for W. This differs from the reported wall-per-call ratios: median `wall_seconds / tool_calls` is **2.551 s for T** and **1.552 s for W**. Thus the measured server spans do not explain T’s wall-time gap by themselves; the extra 1.59 s per T call is in model/bridge/turn wall time or uninstrumented waits. T’s slow server-side actions are ordinary clicks and text/readback operations, plus rare composite `copy_files`/`select_files`; snapshots and find are not the top server-time sinks. Reduce explicit re-snapshots when the act receipt already gives current state, and consider event-driven readiness instead of the repeated fixed sleeps in UIA actions. Add phase timing before changing the sleeps: r60 cannot tell which wait accounts for the excess.

## Task traces

The paired table uses task medians from the two repetitions. “Steps” is the harness count of action-like steps inside the calls, not assistant turns.

| Task | Cost T/W | Wall T/W | Turns T/W | Calls T/W | Steps T/W | Trace evidence and surface gap |
|---|---:|---:|---:|---:|---:|---|
| Calc sum | 2.85x | 62.75 / 26.95 s | 30 / 15 | 29 / 14 | 44.5 / 5.5 | T repeat 0 typed `A1` in the Name Box and then typed values with no ref, followed by OCR and a screenshot; repeat 1 repeated the ref-less entry, selected/cleared stray cells, and took repeated screenshots. One Save As action used the surface id as a ref (`invalid_ref`); later refs hit `stale_revision` and `stale_ref` as the Save As / Keep Format surfaces changed. The receipt lacked a cell-value readback and a durable dialog-to-document handoff. The transcript never needed GridPattern; the separate probe reported both Calc and VLC windows missing, so it supplied no pattern evidence either. |
| Task Manager | 2.22x | 69.05 / 31.00 s | 29.5 / 20 | 28.5 / 19 | 25 / 10 | T repeat 0 spent many calls filtering and scrolling, then OCR’d repeatedly; after selecting the process it hit `stale_ref`, an unknown `wait`, and `invalid_argument` for click_at without a current frame. The confirmation button was absent from the UIA tree, so it switched to screenshot/click_at and re-verified conflicting text. W also inspected the list, but used a shorter Details/confirmation path. General gap: refreshed selected-row identity and a surfaced dialog candidate/readback. |
| VLC two prefs | 1.70x | 35.85 / 19.00 s | 25.5 / 18 | 24.5 / 17 | 12.5 / 7 | T repeat 1’s `select_option(Always)` returned `action_failed` while the combo still read `Ask`; it then refreshed, re-opened, screenshot-checked and navigated with keys, dismissing Preferences and reopening it to restore/check the playlist checkbox. Across both attempts there were three such action failures, plus screenshot/find retries. General gap: combo commit must be verified by the combo’s own value. |
| VLC playlist tree | 1.60x | 36.15 / 20.40 s | 18 / 17.5 | 17 / 16.5 | 8.5 / 4 | Both T traces saved, then reopened Preferences because the main-window snapshot showed the old unchecked value after the dialog closed. This is persistence uncertainty, not a failed in-dialog checkbox action. A post-save receipt needs to carry the checked value through the surface transition before this extra open is safe to remove. |
| Notepad Save As nested | 1.50x | 52.70 / 24.05 s | 18.5 / 15.5 | 17.5 / 14.5 | 21.5 / 3.5 | T navigated into `outgoing/final`, saved, then reopened Save As because the document title still showed the old name. The second trace then encountered ambiguous Escape/current-folder evidence and additional opens. General gap: the Save As receipt needs final path and replacement surface/readback, not a later title check alone. One transcript’s final answer remained uncertain even though the independent checker passed both repetitions. |
| Event Viewer event id | 1.38x | 28.65 / 23.45 s | 13.5 / 13.5 | 12.5 / 12.5 | 8.5 / 5 | Turns and calls are equal, so this is not a turn-loop case. T had three invalid-argument errors (stale/missing refs or conflicting action/actions shape) and OCR after navigating the event list; one attempt used read_rows. General gap: keep refs fresh after tree changes and expose visible event-row cells through the existing table read path. W also misclicked after maximizing in one repeat. |
| 7-Zip extract nested | 1.32x | 49.05 / 26.75 s | 19.5 / 20 | 18.5 / 19 | 29 / 7.5 | T repeated row selection after “0 of 1 selected,” checked destination before and after Extract, and then used screenshots/path navigation when the receipt still showed the old default destination. Logs include invalid action-shape, disabled, unknown-surface and stale-revision failures. W also misidentified Copy as Extract in one repeat. General gap: selection and final transfer destination/result must be read back separately. |

The remaining three tasks in the agent’s seven-task list are true turn losses; Event Viewer and 7-Zip cost more without using more turns. Do not rank all seven as one generic turn-count fix.

## Multiple calls per turn

Across all 84 agent transcripts, there were **zero assistant messages with more than one tool-use call** in either arm. Each tool-use message had one call. The median result records show T at 13 calls/14 turns and W at 17.5 calls/18.5 turns, so r60 does not show a W advantage from issuing several tools inside one assistant message. The “7 vs 9.5 steps” metric means W used fewer action-like steps, not fewer calls or model turns; it points to shorter action paths in some tasks.

Tiny’s act description explicitly allows a batch of 1–16 actions and says batches stop at first failure, so it does not forbid batching. The emitted `next_call` examples are singular and pair one tool/action, which might nudge the model toward another individual call, but the transcript evidence does not establish that as the source of the W gap. The safer target is richer current receipts and task-specific path evidence; measure any batching-description change separately.

## r61 measurement driver

`tools/run_windows_ab_r61.py` is derived from r60 and retains its PowerShell 5.1 SHA-256 implementation and CRLF-tolerant digest regex. It uses W=`windows-mcp` and N=`tiny-grounder` pinned at `29c805a2c07ea1561eb356c165ed556f4e666a5b` in `/Users/nhestrompia/Projects/tiny-grounder-ab-r61`, with an independent `uv sync` environment. The dry run succeeded with seed 61, 21 tasks and 84 attempts; the import guard verifies `grounder_tool.__file__` is inside that pinned checkout. Both launcher lock updates append `busy: ab-r61` and `idle`, preserving prior VM_BUSY history.

No VM command was run and no r60 driver or r60 records were changed.
