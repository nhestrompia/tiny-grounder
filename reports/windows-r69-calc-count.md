# r69 Calc and count-note trace review

Source: `runs/windows/ab-r69`, agent transcripts and `results.jsonl`. No VM interaction was used.

## Attempt totals

| Task | Arm/repeat | Result | Tool calls | Steps | Text chars | Wall |
|---|---|---:|---:|---:|---:|---:|
| Calc sum | tiny 0 | fail, call budget exhausted | 63 | 98 | 38,439 | 115.8 s |
| Calc sum | tiny 1 | pass | 17 | 27 | 13,818 | 32.5 s |
| Calc sum | windows-mcp 0 | pass | 14 | 5 | 4,258 | 21.3 s |
| Calc sum | windows-mcp 1 | pass | 17 | 8 | 6,115 | 27.3 s |
| Count/write note | tiny 0 | pass | 8 | 3 | 12,127 | 20.3 s |
| Count/write note | tiny 1 | pass | 53 | 82 | 59,111 | 107.2 s |
| Count/write note | windows-mcp 0 | pass | 28 | 7 | 7,310 | 53.9 s |
| Count/write note | windows-mcp 1 | pass | 18 | 6 | 4,413 | 41.5 s |

The Calc cost tail is one catastrophic tiny attempt: its second attempt used the same number of tool calls as W, but 27 internal steps versus W's 8. Count/write-note is highly order-sensitive: tiny repeat 0 took 8 calls; repeat 1 took 53, while W took 28 and 18. The two-task aggregate is not a uniform two-times penalty; it is driven by those long repeats.

## Calc sum trace

**Tiny repeat 0:** T1/T3 snapshot Welcome and Calc. T5 batches a click on the Name Box, enters `A1`, then types the four cell lines without a ref. The receipt says the Name Box input verified, but focus is `Welcome` with no value. T7 screenshot; T9 tries screenshot coordinates and gets `invalid_argument` because the act surface is Welcome, not the screenshot's Calc surface. T10 screenshot; T12 closes Welcome. T13 retries the same Name Box/data batch and T14 screenshots. T16 edits `A5:A8`/deletes and tries `A4`, then T17 screenshots. T19 repeats the `A1` plus data batch; T20 OCR. T22 clicks and Ctrl+A; T23 OCR. T25/T26 clear `A1:A10`; T28/T29 repeat entry; T31/T32 clear another range. T34 selects A1 and T35 OCR; the agent then says it will enter cells one at a time. T37 types the first value, followed by OCR at T38. T40/T41 tries A2 and 473; T43/T44 clears A2; T46/T47 types 473; T49/T50 and T52/T53 repeat key entry after no useful readback. T55/T56 types 690 and the formula with Enter, then OCR. T58/T59 types A4 and OCR; T61 screenshot. T63/T64 types all three values as individual keys; T66/T67 clears and enters the formula; T69 snapshots, T70 finds, T72 reads A1, T73 screenshots. T75–T90 repeats key-based entry, clearing, formula entry, `read_text`, and screenshot/OCR checks. T95/T96 clicks; T98 calls `done` after the 60-action budget is exhausted.

**Tiny repeat 1:** T1 screenshot; T3 snapshots Welcome; T4 closes it; T5 stale ref. T7 snapshots Calc. T9 types the four lines ref-less; focus readback is only the Calc window with `value_unavailable`. T11 OCR. T13 hits stale refs in a batch; T15 recalculates/escapes; T16 OCR. T18 navigates/clears cells by keyboard; T19 OCR. T21 opens Save As; T22 snapshots it; T23 writes the destination and presses Enter. T25 OCR; T27 done. This succeeds, but still spends 27 action steps and never reads a Calc cell value in focus readback.

**Focus evidence:** In repeat 0 the first type receipt reports focus `Welcome`, `value_unavailable`; later ref-less types report a `window` or unnamed `custom`, also with `value_unavailable`. Repeat 1 T9 reports `window: Untitled 1 — LibreOffice Calc`, `value_unavailable`. The report is populated but does not confirm a cell. It is not a correct cell readback; it leaves the agent looking to screenshots/OCR. There is no GridPattern-backed cell in the r69 receipts to read instead.

## Count/write-note trace

**Tiny repeat 0:** T1 snapshot; T3/T5 read rows; T7 reports the 431-item Explorer folder and the count 192. T8 snapshots the note; T10 reads its text. T11 invokes `read_text`; T13 replaces the note; T14 saves; T15 done. Three act steps; pass.

**Tiny repeat 1:** T1 wait on an old surface; T2 OCR shows Explorer. T4 tries `click` with coordinates on a UIA surface and is rejected; T5 OCR. T7 uses `click_at` and types `*.csv`; T9 OCR. T11 finds `census-note`; T13 tries `census-note - Notepad` and T15 `census-note.txt`, both return `ambiguous` with the current Explorer page. T17 finds Notepad but the suggested destination is a different pinned check folder. T19 screenshot; T21 `ALT+TAB` is rejected; T22 screenshot. T24 tries the Explorer address bar; T25 OCR. T27/T28 and T31/T32 repeat address-bar and coordinate attempts. T34 finds `winapps-state`; T35/T38 row clicks return `ambiguous_row`; T36 searches the same folder; T39 screenshot. T41/T42 coordinate navigation hits internal error; T44/T46/T48 repeat the ambiguous row action; T50/T51 tries another coordinate path. T53–T57 searches surfaces, first using the invalid name `desktop`, then probing four UIA surfaces; one later surface is already unknown. T58 `read_text` is not actionable; T59 OCR; T61 screenshot. T63/T66 retry coordinates but the captured window is not foreground; T64 screenshot. T68 finds `CSV FILES`; T69 clicks File and waits. T71 escapes, then repeats the invalid coordinate chain and stops at T72. T74 fails to find Depot; T75 clicks a tab and sends Ctrl+End/Shift+Home. T77 finds Text editor; T78 focuses it, replaces the note, saves. T79 screenshot; T81 done. It passes, but the path contains stale app state, two ambiguous opens, UIA/coordinate confusion, ambiguous rows, and foreground retries.

W repeat 1 reaches the note with 18 calls and 6 steps; its text-only coordinate loop is shorter (18–25), then it replaces the document at 22–25 and saves. W repeat 0 uses 28 calls but only 7 steps. Tiny repeat 1's extra work is not caused by the focus helper: its focus values correctly show Explorer edits, panes, and list items, revealing that input was landing on the wrong controls.

## General fixes

1. **Bound UIA focus readback.** `GetFocusedElement()` and the subsequent Value/TextPattern reads are synchronous provider calls. They can block on MMC/UIA, even though no r69 evidence ties the 300-second Services stall to this call. Focus readback now runs as one serialized daemon worker with a 150 ms deadline and a one-entry queue. It returns plain fields from inside the COM apartment; no UIA wrapper or late page commit crosses back to the act thread. A timeout omits focus evidence and leaves the action path available. Typed-text verification is suppressed when `focus_window` identifies another window.
2. **Make ambiguous UIA open recovery actionable.** The count-note trace's two ambiguous opens gave no useful immediate way to resolve the requested filename. The UIA open receipt now offers `find(surface=<current>, subgoal=<final path segment>)`, a registered v2 call that can return a current ref for the matching item. The web/AX branch keeps its existing response.

## Checks

`tests/test_r62_receipts.py`, `tests/test_server_action_batch.py`, `tests/test_uia.py`, `tests/test_uia_focus.py`, `tests/test_uia_serialization.py`, and `tests/test_token_efficiency.py`: **164 passed, 2 socket-bound tests deselected**. The timeout test uses a blocked fake provider. The missing-focus test confirms a different-window value cannot be counted as verified.
