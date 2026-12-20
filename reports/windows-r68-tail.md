# r68 losing-tail trace review

This analysis uses only the completed r68 records in `runs/windows/ab-r68` and an offline replay of its N snapshots. No VM was accessed.

## Trace summary

| Task | N turns, pass | W turns, pass | N result chars (repeat 0 / 1) | Main evidence |
|---|---:|---:|---:|---|
| VLC two prefs | 42, 46; 2/2 | 27, 22; 2/2 | 35,838 / 41,139 | N made 32 `find`, 15 snapshots and 36 acts across the pair. Repeat 1 has four `find("Continue playback")` calls with zero matches while on other/advanced pages, then a `select_option` stop, followed by another combo search/select path. |
| LibreOffice calc sum | 26, 28; 2/2 | 13, 13; 2/2 | 15,495 / 16,161 | N made 18 screenshots, 22 acts and 7 snapshots. The r68 act receipts have no `focus_readback`; ref-less cell typing is followed by screenshots and retries. |
| Event Viewer event ID | 12, 34; 2/2 | 14, 7; 2/2 | 88,098 / 25,929 | Repeat 1 begins with `expand` lacking a latest-snapshot ref (`invalid_argument`), later `click Filter Current Log` returns `not_actionable`, then screenshot/click_at/OCR/type loops. It used 20 acts and 9 screenshots. |
| Regedit create value | 53, 53; 0/2 | 53, 36; 2/2 | 31,415 / 63,502 | N made 43 snapshots and 22 finds across the pair. Both checker results say `lattice` was not committed. Repeat 0 ended with the Edit String dialog open; the agent explicitly said it never clicked OK. It did not call `rename`; it typed into the already-focused inline name editor. |
| 7-Zip extract nested | 25, 28; 2/2 | 18, 17; 2/2 | 20,334 / 16,862 | Repeat 0 used 7 snapshots and 4 OCR calls; repeat 1 used 12 screenshots and repeated click_at calls. Both passed, with no server errors. |
| VLC playlist tree | 14, 19; 2/2 | 14, 13; 2/2 | 10,207 / 17,002 | N used 8 snapshots, 7 finds and 14 acts. Repeat 1 starts with `read_text`, then repeats find/snapshot checks after checked-state actions. Receipts already say `committed` and include the checked readback. |
| Notepad Save As nested | 22, 19; 2/2 | 14, 13; 2/2 | 18,440 / 15,651 | N used 10 snapshots and 7 OCR calls across the pair while navigating the nested save dialog. Both passed; no new failure or stale-ref error appears in these records. |

## General levers and estimates

The strongest measurable shared lever is lowering the default UIA snapshot budget from 1,000 to 600. The production replay on r68 N records reports 78,786 logged snapshot-result proxy tokens; the synthetic replay estimates 74,014 at 1,000 and 61,897 at 600. The 600 replay saves **12,117 cl100k proxy tokens** against the current 1,000 setting, about **6.0% of all 200,664 logged tool-result proxy tokens**. Across the seven tasks above it saves 5,148 proxy tokens:

| Task | Snapshot proxy tokens saved at 600 vs 1,000 | Share of that task's logged result tokens |
|---|---:|---:|
| VLC two prefs | 1,681 | 7.9% |
| LibreOffice calc sum | 120 | 1.4% |
| Event Viewer event ID | 299 | 2.3% |
| Regedit create value | 2,165 | 7.9% |
| 7-Zip extract nested | 399 | 3.5% |
| VLC playlist tree | 474 | 6.1% |
| Notepad Save As nested | 10 | 0.1% |

The lost-ref replay found **zero later-used refs cut at 600** in the r68 logs. This is a replay over emitted snapshots, not the complete pre-packing UIA tree, so it cannot prove that newly hidden controls are always findable. Focused, selected and dialog controls remain protected by the existing priority logic and are covered by the large-tree test.

The shared system-focus helper in commit `327d3b5` is already active in r69 and directly targets Calc's repeated screenshot/typing loop and focused-editor readbacks. No additional action batching change is proposed: the receipts already advertise batches of 1–16 and the remaining extra turns are mostly repeated navigation, retries, or agent-selected verification.

| Task | Expected effect from this change set | Risk |
|---|---|---|
| VLC two prefs | About 1,681 proxy tokens saved; no reliable turn estimate until the separately running r69 result and the corrected combo probe. | A previously omitted control may require `find`; r68 replay found no later-used ref loss. |
| Calc sum | About 120 proxy tokens saved; corrected focus readback in r69 may also remove screenshot retries. | The name box and sheet cell can still have different focus/readback behavior. |
| Event Viewer | About 299 proxy tokens saved; the 34-turn repeat still needs follow-up if it recurs. | No direct fix for the initial ref-less expand or non-actionable filter click. |
| Regedit create value | About 2,165 proxy tokens saved, mostly from repeated snapshots; this does not itself commit the open Edit String dialog. | The failed attempts remain a pass-rate risk until the agent commits dialog data. |
| 7-Zip extract nested | About 399 proxy tokens saved; no action change because both attempts passed. | Slightly more `find` use if a needed control is omitted. |
| VLC playlist tree | About 474 proxy tokens saved; repeated verification remains agent-side. | No direct change to agent distrust of committed receipts. |
| Notepad Save As nested | About 10 proxy tokens saved; the shared focus fix may help filename entry but r68 passed both attempts. | Minimal savings expected. |

The overall cost estimate from the snapshot lever alone is near, but not guaranteed to meet, the roughly 7% remaining gap. Cost and turns must be judged from the interleaved r69 result; the replay is a cl100k proxy, not billed-token accounting.
