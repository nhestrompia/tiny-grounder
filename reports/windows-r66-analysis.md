# r66 trace analysis

## Regedit rename behavior

The new `rename` operation was called in three of the four N attempts. All three stopped at the same guard, before F2 was sent: `action_failed: rename failed at step 2: focus not on item (dispatched=True)`.

| Attempt | Trace turn | Requested rename | Result |
|---|---:|---|---|
| `dev-regedit-create-dword` repeat 0 | 12 | `New Key #3` → `BenchQuartz` | Failed step 2, focus was not on the item. The agent later manually selected/F2-renamed the key at turn 15 and created `audio` at turn 20. The value name was still left as `New Value #1`; the call budget then ran out after repeated selection and inline-edit attempts. |
| `dev-regedit-create-dword` repeat 1 | 37 | `New Value #1` → `SampleRate` | Failed step 2 with the same focus error. Turns 39, 42, 44 then manually sent F2/type/Enter and click-at/type sequences, but the focused element remained the `New Value #1` option or moved to `Value data:`. No rename committed; the DWORD data reached 44100, but the name remained wrong. |
| `v2-regedit-create-value` repeat 0 | — | — | No `rename` call and no F2 call. The trace created `mode` through a ref-targeted type, then spent the remaining turns on selection and Modify actions. The checker found the value data empty. `rename` was in the advertised Windows operation set, but the row did not advertise it per control; the trace gives no evidence that the agent tried and rejected the operation. |
| `v2-regedit-create-value` repeat 1 | 26 | `New Value #1` → `mode` | Failed step 2 with the same focus error. Turns 29–49 repeated manual F2, Ctrl+A, type and Enter variants; receipts continued to report the focused `New Value #1` option, not an edit control. The value remained unnamed and its data was not set. |

The common surface problem is selection without keyboard focus. `SelectionItem.Select` can leave focus in the left registry tree while the selected value is in the right pane. The rename guard correctly stopped instead of sending F2 to the wrong pane, but the fallback did not put focus on the row. The three failures are direct evidence for fixing row focus in `rename`; the unused call on repeat 0 of create-value is a separate discoverability/agent-choice gap.

## Notepad merge-lines

Two of the four attempts passed. N repeat 0 and W repeat 0 failed because the file had the right text but lacked the final newline. The checker compares the complete file content, including the trailing newline.

| Arm / repeat | Calls | Trace path and cause |
|---|---:|---|
| N / 0 | 49 | The open dialog was navigated through OCR and repeated `Alt+Up` / filename edits before the source file was opened. The agent copied the target line, switched back, pasted at the end and saved. The final `read_text` receipt at turn 46 showed the correct three lines but no trailing `\n`; turn 47 saved again without changing that. Checker details confirm `actual` equals `wanted` except for the final newline. |
| N / 1 | 16 | Opened the source, copied the line and pasted it into the target; checker passed. The flow still used OCR/screenshots and extra dialog recovery but retained the final newline. |
| W / 0 | 27 | The agent inserted a line break before pasting, then later used Home/Backspace while checking the result. Checker details show the correct text with the final newline missing. |
| W / 1 | 25 | The agent copied the source line and pasted/saved; checker passed. |

The shared cause is that “new final line” was treated as line placement, while the checker also requires a terminal newline. Receipts already exposed document content and `ends_with_newline` was added in r64; this trace shows the practical value of reading that bit and committing the final newline explicitly. The N repeat 0 path also shows a separate cost issue in open-dialog navigation, but that did not cause its checker failure.

## LibreOffice Calc sum

Yes, r65/r66 emits `focus_readback` for ref-less typing. In both Calc repeats, the value was misleading: after typing the cell entries without a ref, the focused control was reported as `{"role":"tab","label":"Welcome"}`. The Name Box type had a separate `readback.value: "A1"`; neither field confirmed the sheet cell contents. The later receipts did not provide a useful grid-cell value, so the agent took screenshots and retried.

| Arm / repeat | Calls | Turn buckets |
|---|---:|---|
| N / 0 | 20 | T1–2 surface/startup; T3 malformed call with both `action` and `actions`; T4 first entry (focus says `Welcome`, readback only says `A1`); T5–14 screenshot, welcome-window dismissal, retry, range clearing and verification; T15–19 Save As, path entry, return to document and screenshot; T20 done. |
| N / 1 | 24 | T1–3 startup and first entry (each ref-less operation reports `Welcome`); T4–10 mistaken Ctrl+S/Welcome recovery; T11–18 repeated click-at and ref-less typing, stale reference, screenshots and verification; T19–23 Save As and return/screenshot; T24 done. |
| W / 0 and 1 | 12 each | T1–5 dismiss welcome and enter the values; T6–11 Save As, filename and one final screenshot; T12 done. |

Both N attempts passed the independent ODS checker, but cost 2.50× W on this task. N used 20 and 24 tool calls against W’s 12 each. The largest removable bucket is the extra verify/recover loop after the focused-element readback says `Welcome` instead of identifying the sheet/cell. A useful general fix is for ref-less typing receipts to identify the focused grid/document and include a bounded value or cell address when the provider exposes one; otherwise state plainly that no value readback was available. The Name Box `A1` readback should not be mistaken for confirmation of the subsequent cell entries.
