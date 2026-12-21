# Windows r62 run analysis

Source records: `runs/windows/ab-r62/{N-42520f1,W-windows-mcp}` and the prior interleaved `runs/windows/ab-r61/{N-29c805a,W-windows-mcp}`. This is transcript and log analysis only; no VM or r63 benchmark files were changed.

## Run summary

| Arm | Pass | Median cost | Median wall | Median turns |
|---|---:|---:|---:|---:|
| W, windows-mcp | 38/42 | $0.006223 | 42.5 s | 19 |
| N, tiny at 42520f1 | 37/42 | $0.005438 | 30.2 s | 13 |

Wall time for W rose from about 32 s in r61, so the 0.71x wall ratio is noisy. W and N recorded 1,053 and 699 server calls, respectively. Summed logged call duration was 22.83 minutes for W (32.6 s per attempt) and 9.50 minutes for N (13.6 s per attempt). The server-side totals do not explain N's wall; model time and turn count remain the larger wall components.

## 1. VLC two preferences: the commit receipt and the agent's retries

Both r62 attempts passed, but N used 39 and 25 turns versus W's 13 and 18. N's median cost was $0.01535 versus W's $0.00469. N's r61 attempts used 27 and 20 turns at lower cost.

The first r62 attempt shows the failure chain clearly:

| N tool-call range | Evidence | Effect |
|---|---|---|
| 9 | Batched `set_checked` plus `select_option(Always)` returned `action_failed`: `combobox readback is 'Ask'; requested 'Always'; keyboard-first=display='Ask' labels=49;no-movement;final='Ask'`. The checkbox change was confirmed. | The requested combo value did not commit. |
| 11–16 | Clicking the combo and then the old option ref returned `invalid_bounds`; the receipt showed `Ask` selected. A fresh find and another combo click followed. Selecting `Always` then returned `record_diff.changed=false`, with focus still on `Ask`. | The agent repeated open/select steps without a value change. |
| 18–25 | Focus + End had no progress; the agent called OCR, screenshot, `click_at`, another screenshot, then two Down keys and a screenshot. The receipt showed `Always` selected in the popup, but not a committed combo value. | Six observation/action calls were spent on a highlighted, uncommitted option. |
| 26–28 | Clicking Save closed the preferences surface (`surface_closed:true`). The next click reused the old Preferences ref and failed `stale_revision`; the agent then used Ctrl+P. | One stale-ref retry and a manual reopen. |
| 29–33 | After reopening, the agent used screenshot + `click_at` + Down keys. The screenshot still showed `Ask`; Enter finally produced `state_changes` with the combo `value.after: "Always"`. Another screenshot followed. | Enter was the first receipt-confirmed commit. |
| 34–38 | Save closed the dialog, Ctrl+P reopened it for verification, screenshots confirmed values, and Cancel closed it. | Verification succeeded, with additional turns. |

The second repeat also returned the same `select_option` no-movement diagnostic. The agent proceeded through fresh find/click steps and eventually saved and verified.

The keyboard-first helper ran and explicitly bailed on `no-movement`; the fallback selection route also failed to change the combo value. The traces do not show `dialog_closed` or `windows_opened` on the preferences close/reopen calls: the Save receipt has only `surface_closed:true`, and the open receipt is a `page_replaced` result. Those features therefore did not directly create these loops. Also, the r61-to-r62 source diff has no combo-selection changes in `uia.py`; the restored keyboard-first and select-first ordering was already in r61. The evidence supports a provider/agent interaction problem and run-to-run path drift, rather than a new r62 combo implementation regression. The agent kept taking screenshots after `no_progress` and after receipts that already said `changed:false`.

## 2. Regedit DWORD and Calc failures

### Regedit DWORD, 0/2

Repeat 0 created the correct key and a `SampleRate` DWORD, but the checker read `0` rather than `44100`. There were three `stale_ref` failures after inline rename changed `New Key #1`, `New Value #1`, or a value label. The first appeared when the rename had succeeded but the following action reused the old ref: `fresh control label does not match the referenced element`. The agent then used repeated click/context-menu/selection attempts; it invoked Modify while the value was disabled and never got a confirmed data readback. This splits into:

- **Surface gap:** refs for an inline editor/row become stale when the displayed name changes; receipts do not provide a stable ref through that mutation. r63's revision-free aliases target this case.
- **Agent path:** the DWORD stayed at its default value; the agent repeatedly opened menus and tried Modify while the row was not selected, then spent screenshots and clicks recovering.

Repeat 1 timed out its 50-call budget before creating the DWORD. The final message says the key and `audio` subkey existed but the value was not created. Again, stale refs and menus consumed calls, but the agent also spent calls on recovery and did not verify creation before proceeding.

This task already had stale-ref and disabled-control loops in r61. r61 repeat 0 passed after two disabled-control errors; r61 repeat 1 failed with stale refs and budget exhaustion. In r62, the repeat that passed in r61 failed, but the failure mode is the same existing dynamic-label/ref problem, not a newly introduced error code.

### LibreOffice Calc sum, 1/2

Repeat 0 used 63 tool calls and failed because the requested ODS file was missing. The first data entry typed `A1` into the Name Box and then sent the values/formula without a ref. The agent saw the resulting duplicate/misaligned cells, repeatedly cleared ranges and retyped the formula, used invalid `click_at` calls without a current screenshot frame, and spent the remaining budget navigating by guesses. Its Save As action did not confirm the requested path: the receipt still showed the filename as `Untitled 1.ods`; later the agent claimed the save succeeded, but the checker found no output file.

- **Surface gap:** the sheet exposes a Name Box, but the trace has no addressable cell refs or cell readback. The ref-less typing receipt did not identify a focused grid cell/value, so the agent used repeated OCR/screenshot and keyboard recovery. The Save As path also lacked a confirmed readback / replacement-surface summary.
- **Agent path:** the agent repeated entry after misalignment, guessed coordinates, retried stale refs, and concluded saving succeeded without a receipt showing the requested path.

Repeat 1 passed in 19 turns. It still entered data through the Name Box/ref-less path, then cleared duplicate cells and saved. This repeat variance matters: r61 repeat 0 passed and repeat 1 failed, while r62 repeat 0 failed and repeat 1 passed. The failures swap repeats rather than showing a stable regression.

## 3. Failure comparison and r62 attribution

| N failure | r61 | r62 | Cause in r62 trace |
|---|---|---|---|
| `dev-regedit-create-dword`, repeat 0 | pass | fail: value remained 0 | Inline rename stale refs plus unconfirmed/non-applied data edit; stale-ref behavior was already present in r61 repeat 1. |
| `dev-regedit-create-dword`, repeat 1 | fail: value missing | fail: value missing | Existing budget/stale-ref failure persisted. |
| `v2-libreoffice-calc-sum`, repeat 0 | pass | fail: ODS file missing | Name Box/ref-less entry and unconfirmed Save As path; the other repeat passed. |
| `v2-libreoffice-calc-sum`, repeat 1 | fail: ODS file missing | pass | Existing failure moved to the other repeat. |
| `v2-notepad-merge-lines`, repeat 0 | pass | fail: final newline missing | Agent copied the source line without its line terminator. The paste/save receipt reports 94 characters; the expected file is 95 characters including the final newline. No action error occurred. |
| `v2-regedit-create-value`, repeat 1 | pass | fail: value missing | The agent created `KestrelBench\mode` instead of the requested `KestrelBench\config\mode`. It also got a stale ref after a menu change and then typed into the wrong edit-dialog target before correcting it. |

N had five failures versus W's four, but only one of N's r61 failures persisted; Calc repeat 1 passed in r62. Four failure instances were new IDs in r62. None is proven to be caused by an r62 code change: the registry failure mechanisms existed in r61, Calc outcomes swap by repeat, and the Notepad and nested-Regedit failures are agent mistakes in the observed traces. The Notepad receipt did report the resulting 94-character document, so a clearer exact-final-newline signal could help, but the transcript does not establish a regression caused by that r62 change.

## 4. Server phase timings

For N, the 42 `server.jsonl` files contain 699 calls. Percentiles below use nearest-rank p90. The phase fields are meaningfully populated only for `act`; zeros on other operations mean the current instrumentation did not record those phases, not that those operations did no work.

| Operation | Calls | Total call ms median / p90 | Dispatch ms median / p90 | Settle ms median / p90 | Extract ms median / p90 | Receipt ms median / p90 |
|---|---:|---:|---:|---:|---:|---:|
| `act` | 308 | 1,182.5 / 2,903 | 523.2 / 1,371.4 | 0 / 0 (3 nonzero) | 0 / 112.8 (54 nonzero) | 184.3 / 1,174.3 |
| `snapshot` | 130 | 52 / 477 | 0 / 0* | 0 / 0* | 0 / 0* | 0 / 0* |
| `find` | 101 | 17 / 112 | 0 / 0* | 0 / 0* | 0 / 0* | 0 / 0* |
| `ocr` | 25 | 802 / 1,299 | 0 / 0* | 0 / 0* | 0 / 0* | 0 / 0* |
| `screenshot` | 73 | 335 / 464 | 0 / 0* | 0 / 0* | 0 / 0* | 0 / 0* |
| `read_rows` | 19 | 197 / 10,267 | 0 / 0* | 0 / 0* | 0 / 0* | 0 / 0* |

`act` dispatch and receipt are the largest instrumented phases; the long tail is substantial. The logged `ms` totals are still lower for N than W (13.6 s versus 32.6 s per attempt), so N is not losing wall time to a higher total server duration. Its largest visible avoidable server call outside act is OCR (802 ms median), but repeated screenshots and model turns cost more than the call itself.

## 5. Ranked general fixes for the four largest task cost gaps

Estimates use the observed per-task median cost premium over W and the excess N turns as a rough linear budget; they are planning ranges, not measured savings.

| Rank / task | r62 N vs W evidence | General fix proposal | Estimated saving |
|---|---|---|---|
| 1. Calc sum | 41.5 vs 16.5 turns; $0.01906 vs $0.00491; 35.96k vs 4.03k tool-result chars | Surface UIA grid cells by row/column when the provider exposes them; make ref-less typing return the focused control plus bounded value/readback; confirm the Save As filename/path and replacement surface in the commit receipt. This removes blind data-entry retries and save-path rechecks. | Remove 15–20 surplus turns: ($0.01415 premium ÷ 25 surplus turns) × 15–20 ≈ **$0.0085–$0.0113 per attempt**. |
| 2. Regedit DWORD | 53.5 vs 54.5 turns; $0.02608 vs $0.01468; 73.06k vs 29.94k result chars | Keep an alias stable when an inline-edit textbox's displayed value changes (r63's current change), and return an explicit selected/value readback after inline commit. A disabled command should report which target is disabled and the current selection so recovery does not repeat the same menu path. | Turns are not the excess here. If stable refs and smaller repeated receipts remove 25–50% of the **$0.01141** premium, estimate **$0.0029–$0.0057 per attempt**; confirm from r63 before tuning further. |
| 3. VLC two prefs | 32 vs 15.5 turns; $0.01535 vs $0.00469; 45.81k vs 5.13k result chars | For combo options, report the actual post-selection combo value and one safe commit operation (open, move, Enter, read back) as a single verified outcome. Do not return an option-highlight change as if it were the combo value. The receipt should also state when Save closed the dialog and carry the last value plus replacement surface. | Remove 10–15 surplus turns: ($0.01066 premium ÷ 16.5 surplus turns) × 10–15 ≈ **$0.0065–$0.0097 per attempt**. |
| 4. 7-Zip extract nested | 23 vs 17.5 turns; $0.00970 vs $0.00530; 24.92k vs 4.43k result chars | For a modal operation, return its last committed destination and the replacement parent surface; ensure an error/confirmation dialog close makes parent refs reusable. Make the receipt distinguish the archive's internal browse path from the filesystem destination, so verification can open the destination surface once instead of repeating clicks in the archive UI. | Remove 4–6 surplus turns: ($0.00440 premium ÷ 5.5 surplus turns) × 4–6 ≈ **$0.0032–$0.0044 per attempt**. |

The VLC combo, Save As handoff, stable refs through inline rename, grid readback, and modal replacement-surface evidence are all general UIA mechanisms. No app-specific composite is proposed.
