# Windows pass-rate failure analysis and r75 changes

## Scope and evidence

This is an offline analysis of the pooled same-window runs r67–r71, r70b and r74. The pool has 294 attempts per arm: tiny-grounder (N) passed 87.8% (36 failures) and windows-mcp (W) passed 92.5% (22 failures). Per-task counts below are from that pool. Detailed call evidence is cited from r74, which has full agent and server transcripts in `runs/windows/ab-r74/`.

| Task | N pass | W pass | Main observed failure pattern |
|---|---:|---:|---|
| Regedit create value | 4/14 | 12/14 | 7 failures reported empty value data; 3 reported missing key/file. Refs, selection and parent-path churn often consumed the 50-call budget. |
| Paint resize canvas | 9/14 | 14/14 | All 5 N failures were “file is not a PNG”; N submitted the Save As dialog with Paint's native format still selected. |
| LibreOffice Calc sum | 11/14 | 14/14 | 3 failures: two missing ODS files and one file with incorrect content. In r69/r71 traces the agent typed into cells without durable cell readback; Calc value/formula entry and Save As then needed retries. |
| VLC two prefs | 11/14 | 14/14 | Combo selection/persistence is the identified surface issue; it is being handled by the separate combo work and is not changed here. |

## What differed from successful W traces

### Regedit create value

N frequently spent calls searching and reopening the context menu, then used stale menu refs or acted on an unselected value. In the r74 repeat 0 trace, a context-menu item ref went stale immediately; a later selection read back `selected:false`; `Modify...` was consequently disabled. The agent tried to repair this with more snapshots, `find`, and menu clicks. Later it did select the value, open Modify, type `lattice`, and click `u03:000`. The Edit String dialog snapshot orders that ref as **OK** (`u03:000`), with Cancel `u03:001` and title-bar Close `u03:002`; the title-bar-order theory is disproved for this trace. The attempt still failed because the new key was created under `Software`, not the required `Software\KestrelBench\config`; after noticing the wrong parent, it spent the remaining budget repairing the path. Do not attribute this repeat to clicking Close or to an empty data write.

W's successful r74 attempts used more screenshots and calls, but followed the hierarchy and selected the target row before Modify. The general opportunity is to make the just-opened dialog immediately actionable, and make row selection/context-menu access reliable so the agent does not have to rediscover those steps. The new receipt orders confirmation controls before chrome and includes all small-dialog actionable controls. UIA `select` now reports selected-state readback and, after a click that demonstrably leaves a row unselected, tries `SelectionItem.Select`. Context menus with no visible target frame can use Shift+F10 only when system focus is verified on the target.

### Paint resize canvas

All five pooled N failures have the same checker outcome: the file exists in the wrong format (`file is not a PNG`). In the r74 trace, N typed the requested `.png` filename and submitted Save As without selecting the “Save as type” combo. It then used title/OCR checks and declared completion even though the output was not a PNG. The successful W r74 trace explicitly recognized that Paint defaults to its native format, chose PNG in “Save as type”, then saved. This is a general filename-extension/type mismatch, so the Windows file-dialog next call now detects a Save As type combo, matches an available option by extension, and selects it before typing/submitting the path.

### LibreOffice Calc sum

The pooled failures divide into missing save output (two) and wrong file content (one). The r69/r71 traces show the repeated surface gap: typing into the sheet was not tied to a cell identity and the receipt did not establish the resulting cell content, which drove screenshots and correction loops; Save As then remained a separate multi-step tail. W's successful paths used extra calls too, but eventually saved and verified the expected result. The current r75 changes do not claim a Calc pass-rate gain: GridPattern was not present in the recorded Calc surface, and the recent failure evidence does not establish a safe general correction to formula/value entry. The existing bounded focus readback remains the relevant evidence mechanism.

### VLC two prefs

N is three passes behind W in the pooled set. Prior VM probe evidence shows Qt's UIA `SetFocus` leaves focus on a different control, while a real click opens the correct popup and changes focus. The current combo implementation addresses that with popup ownership, focused-keyboard selection, and a popup-relative pointer fallback. This r75 change does not alter it; no claim is made here about the pending combo measurement.

## General fixes and estimated pass gain

| Change | Failure pattern addressed | Expected gain (upper bound from observed failures) | Risk |
|---|---|---:|---|
| Put OK/Save/Apply first and expose all actionable controls for small newly opened dialogs | Follow-up snapshot and wrong control selection after modal arrival; supports Regedit Modify dialog and file-type selection | Up to 2–3 of 10 pooled Regedit failures and some Paint/Calc save-tail failures; overlap with the other fixes means do not add these maxima | Receipt grows for modal windows; only small owned dialogs and at most 100 extracted elements are included. |
| Select matching Save As type when filename extension disagrees | Paint wrong-format saves | Up to 5/14 Paint attempts (all five observed failures) | Depends on UIA exposing the combo and matching option. If it does not, return a `find` recovery instead of submitting the known-mismatched type. |
| Verify row selection and repair a failed click with SelectionItem.Select | Regedit Edit > Modify is disabled because value row was not selected | Up to 2–4/10 Regedit failures; overlaps with dialog completeness and context-menu fix | Provider selection can be unavailable; in that case the receipt says selection did not verify and does not claim success. |
| Use verified keyboard context-menu invocation when the target has no usable frame | Regedit's `invalid_bounds`/menu recovery churn | Included in the same 2–4/10 Regedit estimate; no additional additive gain claimed | Only sends Shift+F10 after verified focus and foreground ownership. |

These are projected opportunities, not a forecast. The overlapping Regedit changes target the same failures; the conservative combined estimate is **2–4 additional Regedit passes out of 14**, plus **up to 5 Paint passes out of 14** if the UIA type combo/options are present. Calc and VLC are not counted as r75 gains.

## Tests

- `tests/test_server_desktop.py`: modal action controls and confirmation ordering; Save As PNG selection before submit.
- `tests/test_uia.py`: verified keyboard context menu with no bounds; row selection readback and SelectionItem fallback.
- No VM or GUI process was used.
