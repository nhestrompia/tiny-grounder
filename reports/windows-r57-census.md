# r57 post-act screenshot census and fix proposal

Source: 42 r57 agent transcripts in `runs/windows/dev-r57-full/logs`. Included each screenshot call whose immediately preceding tool was `act` (76 total). Classification is a manual review of the receipt and following call: (a) missing evidence, (b) no usable UIA target, (c) screenshot despite sufficient evidence. It describes the turn, not certainty about internal model reasoning.

## Counts by task

| Task | (a) missing fact | (b) no UIA target | (c) receipt sufficient | Total |
|---|---:|---:|---:|---:|
| dev-regedit-create-dword | 0 | 0 | 3 | 3 |
| dev-services-status-report | 1 | 0 | 0 | 1 |
| v2-eventviewer-event-id | 4 | 1 | 2 | 7 |
| v2-explorer-deep-rename | 0 | 0 | 2 | 2 |
| v2-libreoffice-calc-sum | 22 | 4 | 8 | 34 |
| v2-notepad-merge-lines | 4 | 0 | 3 | 7 |
| v2-notepad-saveas-nested | 0 | 0 | 2 | 2 |
| v2-paint-resize-canvas | 2 | 0 | 5 | 7 |
| v2-regedit-create-value | 3 | 0 | 6 | 9 |
| v2-taskmgr-end-worker | 0 | 1 | 3 | 4 |
| **Total** | **36** | **6** | **34** | **76** |

## Ranked fixes by likely turns removed

| Rank | Cause | Evidence | Fix |
|---:|---|---|---|
| 1 | UIA batch has no readback for its last explicit target | Calc receipts commonly say completed with `post_state` unchanged but no current cell/editor value. Another path exposes a concatenated name-box string only in the action label. | Add the existing bounded `_action_readback` to UIA batch receipts for the last explicit target. |
| 2 | Screenshot default is too large | 92 image payloads; at the common 1024×725 capture, estimates are 990 tokens at 1024, 387 at 640, 236 at 500, and 151 at 400. Total estimates across 92 captures: 69,365 at 1024 vs 21,086 at 500 (−69.6%). | Windows UIA only: default to 500 px; retain explicit override and OCR guidance. |
| 3 | Completed receipts are second-guessed | 34 class-(c) rows. | State plainly that completed act receipts include the resulting state and use screenshots only when a target has no UIA ref. |

Class (b) is only six rows. Existing OCR centers and keyboard operations already offer cheaper routes where supported; no new grid-specific op is justified.

## Image-token estimates

Formula: `ceil(width * height / 750)` after resize; estimates omit text and encoding overhead.

| max_side | Total / 92 | Per image | Saved vs 1024 |
|---:|---:|---:|---:|
| 1024 | 69,365 | 754.0 | — |
| 640 | 34,314 | 373.0 | 50.5% |
| 500 | 21,086 | 229.2 | 69.6% |
| 400 | 13,602 | 147.8 | 80.4% |

For the common 1024×725 frame, the estimate falls from 990 tokens at 1024 to 236 at 500. Explicit `max_side` remains available for cases needing more detail.

## LibreOffice r56 → r57

- r56: repeats took 22 and 40 turns (median 31), with 15 screenshots (11 post-act).
- r57: repeats took 55 and 53 turns (median 54), with 39 screenshots (34 post-act).
- r57 showed name-box focus and a concatenated input string (`A11285473690=SUM(A1:A3)`) in the action label; recovery then used coordinate clicks, repeated cell/key input, select/delete loops, and later Save As retries. Receipts mostly showed `post_state` unchanged and omitted final target readback, consistent with a feedback-driven retry spiral. Both runs also had first-run welcome dialogs. The transcript does not prove that accepting scaled/cropped frames caused the regression; this change leaves that behavior alone.

## Row-level census

`Act` lists operation and target mode; `Receipt` shows relevant evidence; `Next` is the next call after the screenshot.

| # | Task | Repeat | Act before screenshot | Receipt evidence | Next call | Class | Missing fact / reason |
|---:|---|---:|---|---|---|:---:|---|
| 1 | dev-regedit-create-dword | 0 | click:ref | no state/readback fields | done | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 2 | dev-regedit-create-dword | 1 | click:ref | readback {'selected': False, 'enabled': True} | act click_at:coords,key: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 3 | dev-regedit-create-dword | 1 | click:ref | no state/readback fields | done | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 4 | dev-services-status-report | 0 | scroll | no state/readback fields | done | a | The target service status after scrolling, including whether the requested state was reached. |
| 5 | v2-eventviewer-event-id | 0 | click:ref | no state/readback fields | act click_at:coords | a | Which log/record was selected and the matching event details/ID. |
| 6 | v2-eventviewer-event-id | 0 | click_at:coords | no state/readback fields | snapshot | b | The event row has no usable UIA ref; screenshot coordinates locate the record. |
| 7 | v2-eventviewer-event-id | 0 | click_at:coords | no state/readback fields | done | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 8 | v2-eventviewer-event-id | 1 | click:ref+wait | status completed; changes Refresh, Windows Logs, Open Saved Log..., Help; title Event Viewer | act click:ref,wait: | a | Which log/record was selected and the matching event details/ID. |
| 9 | v2-eventviewer-event-id | 1 | click:ref+wait | status stopped; post unchanged; diff False | act click_at:coords,wait: | a | Which log/record was selected and the matching event details/ID. |
| 10 | v2-eventviewer-event-id | 1 | click_at:coords+wait | status completed; changes Event Viewer; title Event Viewer; diff None | act click_at:coords,wait: | a | Which log/record was selected and the matching event details/ID. |
| 11 | v2-eventviewer-event-id | 1 | click_at:coords+wait | status completed; changes Save All Events As..., Help, Application, Event Properties; title Event Viewer; focused Information | done | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 12 | v2-explorer-deep-rename | 0 | click:ref+key | status completed; changes capture-from-pythonw (pinned), Videos (pinned), capture-diagnosis-server (pinned), check-notepad-edit-save (pinned); title v2-deep-rename - File Explorer; focused cartographer-target.txt | act key:,type:,key:,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 13 | v2-explorer-deep-rename | 0 | key+type+key+wait | status completed; changes Type, Date modified, Name, Size; title v2-deep-rename - File Explorer; focused cartographer-final.txt | done | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 14 | v2-libreoffice-calc-sum | 0 | key+click_at:coords+type+key+type+key+type+key+type+key | status stopped; changes Customization, Undock Ctrl+Shift+F10, Close Sidebar; post unchanged | act click:ref | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 15 | v2-libreoffice-calc-sum | 0 | click:ref | status completed; post unchanged; diff True | act type:,key:,type:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 16 | v2-libreoffice-calc-sum | 0 | type+key+type+key+type+key+type+key | status completed; post unchanged; diff True | act click: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 17 | v2-libreoffice-calc-sum | 0 | key | status completed; post unchanged; diff False | act click_at:coords | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 18 | v2-libreoffice-calc-sum | 0 | click_at:coords | status completed; post unchanged; diff True | act type:,key: | b | The clicked spreadsheet cell has no UIA ref; screenshot coordinates locate the grid cell. |
| 19 | v2-libreoffice-calc-sum | 0 | type+key | status completed; changes A2, A2, A1, A1; title Untitled 1 — LibreOffice Calc; focused Cancel | act click_at:coords,type:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 20 | v2-libreoffice-calc-sum | 0 | click_at:coords+type+key | status completed; post unchanged; diff False | act key:,type:,key: | b | The clicked spreadsheet cell has no UIA ref; screenshot coordinates locate the grid cell. |
| 21 | v2-libreoffice-calc-sum | 0 | key+type+key | status completed; post unchanged; diff True | find | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 22 | v2-libreoffice-calc-sum | 0 | key+key+key+key+key | status completed; changes A1, A1, A2, A2; post unchanged | act type:,key:,type:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 23 | v2-libreoffice-calc-sum | 0 | type+key+type+key+type+key+type+key | status completed; changes A5, A5, A1, A1; post unchanged | act key:,key:,key:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 24 | v2-libreoffice-calc-sum | 0 | key+key+key+key+key+key | status completed; changes A2, A2, A5, A5; post unchanged | act key:,key:,key:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 25 | v2-libreoffice-calc-sum | 0 | key+key+key+key+key+key+key+key | status completed; changes A4, A4, A2, A2; post unchanged | act key:,key:,key:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 26 | v2-libreoffice-calc-sum | 0 | key+key+key+key+key+key+key+key+key+key+key+key+key | status completed; changes SUM, SUM, A4, A4; post unchanged | act key:,key:,type: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 27 | v2-libreoffice-calc-sum | 0 | key+key+key+key+key+key+key+key+key+key+key | status completed; post unchanged; diff True | act key:,key:,wait: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 28 | v2-libreoffice-calc-sum | 0 | key+key+wait | status completed; changes Untitled 1 — LibreOffice Calc; title Untitled 1 — LibreOffice Calc; focused File name:; diff None | snapshot | a | Whether the Save As dialog accepted the destination filename and completed the save. |
| 29 | v2-libreoffice-calc-sum | 0 | click:ref+wait | status completed; title Save As; focused File name:; diff False | act key:,key:,key:,key: | a | Whether the Save As dialog accepted the destination filename and completed the save. |
| 30 | v2-libreoffice-calc-sum | 0 | key+key+key+key+key+key+key+key+key+key+key+key+key+key | status completed; changes Untitled 1 — LibreOffice Calc; title Untitled 1 — LibreOffice Calc; focused Cancel; diff None | act key:,wait: | a | Whether the Save As dialog accepted the destination filename and completed the save. |
| 31 | v2-libreoffice-calc-sum | 0 | replace_text:ref+key+wait | status stopped; changes page_replaced; diff None | done | a | Whether the Save As dialog accepted the destination filename and completed the save. |
| 32 | v2-libreoffice-calc-sum | 1 | key+key | status completed; changes A1, A1, A11285473690=SUM(A1:A3), A11285473690=SUM(A1:A3); title Untitled 1 — LibreOffice Calc | act click_at:coords,type:,wait: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 33 | v2-libreoffice-calc-sum | 1 | click_at:coords+type+wait | status completed; changes Cancel, A9, Accept, A9; post unchanged | act click_at:coords,type:,key:,wait: | b | The clicked spreadsheet cell has no UIA ref; screenshot coordinates locate the grid cell. |
| 34 | v2-libreoffice-calc-sum | 1 | click_at:coords+type+key+wait+click_at:coords+type+wait+type+wait | status stopped; changes A1:A20, A1:A20, A9, A9; title Untitled 1 — LibreOffice Calc; focused A1:A20 | act key:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 35 | v2-libreoffice-calc-sum | 1 | key+key | status completed; changes A9, A9, A1:A20, A1:A20; title Untitled 1 — LibreOffice Calc | act key:,key:,key:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 36 | v2-libreoffice-calc-sum | 1 | key+key+key+key+key+key+key+key+key+key+type+wait | status completed; post unchanged; diff False | act click_at:coords,wait:,key:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 37 | v2-libreoffice-calc-sum | 1 | click_at:coords+wait+type+wait | status stopped; post unchanged; diff False | act click_at:coords,type:,wait: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 38 | v2-libreoffice-calc-sum | 1 | click_at:coords+type+wait | status completed; changes A9, A9, A1:A10, A1:A10; post unchanged | act key:,key:,key:,key: | b | The clicked spreadsheet cell has no UIA ref; screenshot coordinates locate the grid cell. |
| 39 | v2-libreoffice-calc-sum | 1 | key+key+key+key+key+key+key+key+key+key+type+key+type+key+type+key+type+key+wait | no state/readback fields | act key:,key:,key:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 40 | v2-libreoffice-calc-sum | 1 | key+key+key+key+key+key+key+key+key+key | status completed; changes A1, A1, A9, A9; post unchanged | act type:,key:,type:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 41 | v2-libreoffice-calc-sum | 1 | type+key+type+key+type+key+type+key+wait | status completed; changes A5, A5, A1, A1; post unchanged | act key:,key:,key:,key: | a | The active input (name box vs grid), selected cell, and readback of the entered value/formula. |
| 42 | v2-libreoffice-calc-sum | 1 | key+key+key+key+key+key+key+type+wait | status completed; changes A1, A1, A5, A5; post unchanged | act key:,key:,key:,key: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 43 | v2-libreoffice-calc-sum | 1 | key+key+key+key+key+key+key+key+key+key+key+key+key+wait | status completed; post unchanged; diff True | act key:,key:,key:,key: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 44 | v2-libreoffice-calc-sum | 1 | key+key+key+key+key+key+key+key+key+key+key+key+key+key+key+key+key+key+key+key+wait | no state/readback fields | act key:,key:,key:,key: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 45 | v2-libreoffice-calc-sum | 1 | key+key+key+key+key+key+key+key+key+key+key+wait | status completed; changes SUM, SUM, A4, A4; post unchanged | act key:,key:,key:,key: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 46 | v2-libreoffice-calc-sum | 1 | key+key+key+key+key+key+key+key+key+key+key+key+key+key | status completed; changes A4, A4, SUM, SUM; post unchanged | act key:,key:,key:,key: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 47 | v2-libreoffice-calc-sum | 1 | key+key+key+key+wait | status completed; changes A5, A5, SUM, SUM; post unchanged | act key:,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 48 | v2-notepad-merge-lines | 1 | click_at:coords+wait+click_at:coords+wait | status stopped; changes Name, Search, Line down, Page down; title Open; focused Search Box | act click_at:coords,wait: | a | The current folder/search results, selected source file, or resulting document contents/line state. |
| 49 | v2-notepad-merge-lines | 1 | click_at:coords+wait | status completed; changes Desktop, No preview available., changed; title Open; focused Desktop | act key:,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 50 | v2-notepad-merge-lines | 1 | key+wait | status completed; changes Date modified, Name, Type, Column left; title Open; focused New folder (86) | act click_at:coords,type:,wait: | a | The current folder/search results, selected source file, or resulting document contents/line state. |
| 51 | v2-notepad-merge-lines | 1 | click_at:coords+type+wait | status completed; changes Libraries, This PC, Clear, Custom...; title Open; focused Search Box | act click:ref,key:,wait: | a | The current folder/search results, selected source file, or resulting document contents/line state. |
| 52 | v2-notepad-merge-lines | 1 | click:ref+wait | status completed; changes beta-report.txt - Notepad; title beta-report.txt - Notepad; focused New tab; diff None | find | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 53 | v2-notepad-merge-lines | 1 | click:ref+wait | status completed; changes beta-report.txt - Notepad; title beta-report.txt - Notepad; focused File name:; diff None | act click_at:coords,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 54 | v2-notepad-merge-lines | 1 | click_at:coords+wait | status completed; changes Save as; title Save as; focused Home; diff None | act click_at:coords,wait:,key:,wait: | a | The Save As destination/name and whether the file save completed. |
| 55 | v2-notepad-saveas-nested | 0 | click:ref+key+wait | status completed; changes Filter dropdown, Date modified, ‎final, Name; title Save as; focused No items match your search. | act replace_text:ref,key:,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 56 | v2-notepad-saveas-nested | 1 | key+wait | status completed; changes waybill.txt - Notepad; title waybill.txt - Notepad; focused File name:; diff None | act click:ref,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 57 | v2-paint-resize-canvas | 1 | click:ref+wait+click:ref+wait+click:ref+wait | status completed; changes Horizontal, Maintain aspect ratio, Vertical, Horizontal Minimum-89 Maximum89; title Untitled - Paint; focused Percentage | act click:ref,click:ref,type:ref,type:ref | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 58 | v2-paint-resize-canvas | 1 | click:ref+click:ref+type:ref+type:ref+wait | status completed; changes Horizontal value=89.0, Maintain aspect ratio, Horizontal value=640, Vertical value=360; title Untitled - Paint; focused Vertical Minimum-89 Maximum89 | act click_at:coords,key:,type:,click_at:coords | a | The actual horizontal/vertical resize values and resulting canvas dimensions; receipts reported constrained values. |
| 59 | v2-paint-resize-canvas | 1 | click_at:coords+key+type+click_at:coords+key+type+click_at:coords+wait | status stopped; changes Vertical value=89.0, Horizontal Minimum-89 Maximum89 value=0, Vertical Minimum-89 Maximum89 value=89°; title Untitled - Paint; focused Horizontal Minimum-89 Maximum89 | act type:ref,wait: | a | The actual horizontal/vertical resize values and resulting canvas dimensions; receipts reported constrained values. |
| 60 | v2-paint-resize-canvas | 1 | type:ref+wait | status completed; changes Horizontal value=0.0, Horizontal Minimum-89 Maximum89 value=0°, Vertical Minimum-89 Maximum89 value=0; title Untitled - Paint; focused Vertical Minimum-89 Maximum89 | act click_at:coords,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 61 | v2-paint-resize-canvas | 1 | click_at:coords+wait | status completed; changes 250, 319px, Horizontal, Horizontal, Vertical; title Untitled - Paint; focused File | snapshot | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 62 | v2-paint-resize-canvas | 1 | key+wait | status completed; changes Untitled - Paint; title Untitled - Paint; focused File name:; diff None | snapshot | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 63 | v2-paint-resize-canvas | 1 | key+wait | status completed; changes canvas-export.png - Paint; title canvas-export.png - Paint; focused File; diff None | done | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 64 | v2-regedit-create-value | 0 | click:ref+key | no state/readback fields | done | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 65 | v2-regedit-create-value | 1 | key+type+key+wait | status completed; changes Close, Value data:, OK, Value name:; post unchanged | act click_at:coords,key:,type:,click_at:coords | a | Which registry key/value was selected and the current value-name/data text after editing. |
| 66 | v2-regedit-create-value | 1 | click_at:coords+key+type+click_at:coords+wait | status stopped; title Edit String; focused Value name:; diff False | act key:,type: | a | Which registry key/value was selected and the current value-name/data text after editing. |
| 67 | v2-regedit-create-value | 1 | key+type | status completed; post unchanged; diff False | act type:ref | a | Which registry key/value was selected and the current value-name/data text after editing. |
| 68 | v2-regedit-create-value | 1 | click:ref+wait | status completed; title Registry Editor; focused New Value #1; diff True | act type:,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 69 | v2-regedit-create-value | 1 | type+wait | status completed; post unchanged; diff False | find | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 70 | v2-regedit-create-value | 1 | key+wait | status completed; title Registry Editor; focused Computer\HKEY_CURRENT_USER\Software\KestrelBench\config; diff False | act click:ref,key:,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 71 | v2-regedit-create-value | 1 | click:ref+key+wait | status completed; changes New Value #1; title Registry Editor; focused New Value #1 | act replace_text:ref,key:,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 72 | v2-regedit-create-value | 1 | replace_text:ref+key+wait | status completed; changes mode, mode, changed, New Value #1; title Registry Editor; focused mode | done | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 73 | v2-taskmgr-end-worker | 0 | key+wait | status completed; changes Memory 40%. Press Enter to change sorting., 40%, Type a name, publisher, or PID to search; post unchanged | act click:ref,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 74 | v2-taskmgr-end-worker | 0 | click:ref+wait | status completed; changes Memory (active private working set), Status, PID, Name; title Task Manager; focused Details | act click_at:coords,wait: | b | The process row has no usable UIA ref; screenshot coordinates locate it. |
| 75 | v2-taskmgr-end-worker | 0 | click:ref+wait | status completed; changes End process, Cancel, If an open program is associated with this process, it will close and..., Do you want to end bench-worker.exe?; title Task Manager; focused End process | act click:ref,wait: | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
| 76 | v2-taskmgr-end-worker | 0 | click:ref+wait | status completed; changes Try typing in a different name, publisher, or PID to filter., Open Navigation, No filter results, Reset filter. No filter results. Try typing in a different name, publ...; title Task Manager; focused Open Navigation | done | c | None identified: receipt already showed completion/state or no actionable visual fact was missing. |
