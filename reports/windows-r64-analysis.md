# r64 trace analysis

Source: `runs/windows/ab-r64`, pinned trace arm `N-6f417d7` and reference arm `W-windows-mcp`. No VM probe was run for this analysis.

## LibreOffice Calc sum

The two N attempts passed the checker, but took 37 and 52 model turns. The traces show two different paths into a long recovery loop.

| Bucket | 37-turn attempt | 52-turn attempt | Evidence and effect |
|---|---|---|---|
| Startup and surface selection | Turns 1–3 | Turns 1–4 | Both first saw the LibreOffice Welcome window before using the Calc surface. In attempt 0, the first compound action clicked the Name Box and submitted `A1`; the following unreferenced typing landed on the still-active Welcome surface (`focus_readback: {role: tab, label: Welcome}`). Attempt 1 explicitly closed Welcome first. |
| Cell entry and mistaken focus | Turns 4–22 | Turns 5–30 | Attempt 0 used Name Box navigation, then typed the whole multiline payload while the Name Box remained focused. The receipt read back `A11285473690=SUM(A1:A3)` as a textbox value; subsequent screenshots confirmed the text had accumulated there. Attempt 1 used several individual key actions, but still alternated OCR/screenshots and repeated input because the sheet did not expose a useful readback. The agent observed duplicate values and corrected them. |
| Verification and correction | Turns 23–31 | Turns 31–45 | Attempt 0 clicked the sheet and accidentally entered duplicate values, then deleted the duplicate range and corrected formula syntax. Attempt 1 repeatedly checked after keystrokes, saw `TRUE`/duplicated formula text, and retried. The final formula used the locale's `;` separator in one try, producing 1975, then was corrected to the required result 2448. |
| Save As and completion | Turns 32–37 | Turns 46–52 | Both opened Save As and submitted the requested path. In attempt 0, the dialog-close receipt had `dialog_closed: {title: Save As, button: key, last_value_status: last value before close}` and `surface_closed: true`, but no resulting document title/path; the next observation was OCR. In attempt 1, the dialog closed, then a snapshot of the now-closed dialog returned `unknown_surface`; a snapshot of Calc still showed `Untitled 1 — LibreOffice Calc`. The agent nevertheless called done with a claimed saved title. The checker passed both attempts, which confirms the file was actually written despite the stale title/readback. |

### Were the r64 receipt fields present and used?

- `focus_readback` did appear. In attempt 0 it first identified the wrong focused control (`Welcome` tab), then identified the Name Box textbox containing the concatenated input. Those values were acted on: the agent cleared the Name Box, selected A1, and eventually clicked the grid. In attempt 1, most batched key/type receipts had no focus readback at all; the agent therefore used OCR/screenshots to infer cell state and repeated actions. The tool's evidence was inconsistent across the path, and it did not provide a cell address plus written value after grid entry.
- `dialog_closed` appeared for the Save As close in both attempts. It established that the dialog closed, but its `last_value_status` was generic and it did not report the parent document title after close. Attempt 0 moved to OCR; attempt 1 explicitly checked the closed dialog surface, got `unknown_surface`, and then saw the unchanged parent title. Thus the close signal was used to continue, while the missing parent-title result drove another check and left the final claimed path unsupported by the receipt.
- The reported final pass is real: the ODS checker found `office:value="2448"` in `tally-sheet.ods`. The trace still spent many turns verifying and repairing entry, and attempt 1's final title assertion conflicts with the UIA snapshot immediately before done.

## Regedit DWORD: N failed 0/2

Both N checkers returned `registry value missing` because the task's requested value name was never committed. In repeat 1 the agent's own final note says the `BenchQuartz\audio` key existed and the DWORD data was correctly `44100`, but the value remained `New Value #1`; inline rename and the value textbox did not change it, and the 50-call budget expired. Repeat 0 also ended without a completed answer and the checker could not find `SampleRate`.

This is an interaction failure in the Registry Editor inline value-name edit/rename sequence, followed by exhaustion of the call budget. It is not a mismatch in the task oracle: `devset.json` requests a DWORD named `SampleRate`, and the checker queries `HKCU\Software\BenchQuartz\audio` for that exact value name and compares its stringified data with `44100`. The Windows MCP arm passed both repeats, showing that the task is achievable in this run environment.

## Regedit create value: both arms failed 0/2

The task is not mis-specified. Its goal, `reg_path`, `value_name`, and expected data in `devset.json` agree with `check_registry_key_value`: create `HKCU\Software\KestrelBench\config`, then `mode` = `lattice`. The checker reads that exact HKCU key and value; it does not depend on window title, localization, or a guessed answer.

The r64 traces point to agent execution failures, not a shared checker flake:

- N repeat 0 created the key and a `REG_SZ` containing `lattice`, but left it named `New Value #1`. It attempted Enter/F2/edit-dialog paths; the name field was read-only and the Edit > Rename command was disabled because the value row was not selected. Repeat 1 likewise left the default name and ran out of calls while trying to rename it.
- W repeat 0 created stray/misnamed keys while navigating and exhausted its budget before creating the requested tree. W repeat 1 stopped with `New Key #2` under `HKCU\Software`, still needing the vendor key rename.
- All four checker results say the requested value is absent. This is consistent with the task attempts and does not indicate a checker defect. `RESULTS.md` documents a separate historical round-10 hive/setup anomaly where UI extraction showed a value but the checker could not read it; r64 has no such contradictory evidence, so that older incident should not be used to explain these failures.

## Diagnostic probe

Added `tools/winapps/probe_combo_keyboard.py`. It follows the benchmark setup executable from `remote.py` (`C:\bench-tools\vlc\vlc.exe`), opens Preferences with Ctrl+P as observed in the benchmark traces, identifies the combo through tiny-grounder's UIA snapshot extraction, and records the foreground window, focused UIA element, combo state/value, and same-process top-level windows around each input attempt. It restores the initial choice where readable and closes Preferences with Escape without saving. The host runner uses `run_interactive`, accepts `--vm-key`, appends `busy: probe-combo` / `idle` to `VM_BUSY.txt` in a `finally`, and compiles the embedded guest program during `--dry-run`.

Host-only check: `python3 tools/winapps/probe_combo_keyboard.py --dry-run` prints `embedded guest script compiles`. The diagnostic itself has not been run; it awaits the parent-controlled VM slot after r65.
