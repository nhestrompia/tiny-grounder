# Windows application-control benchmark results

Date: 2026-12-13  
Branch: `t3/windows-app-benchmark`  
Report generation HEAD: `812bb4f2e8`

## Method

Thirty Windows GUI tasks are split into 15 development tasks and 15 heldout tasks. Every arm used the same task prompt, task-specific call budget, one repetition, a 300 second timeout, `claude:claude-haiku-5-5`, the benchmark-owned `done` tool, and the same MCP proxy policy. The proxy hid GUI-bypass capabilities (shell/script, direct filesystem, clipboard, browser/CDP, second-model, administration, launcher/workflow escapes) while leaving native GUI batching tools visible. Session lock, sign-out, power, `Win+L`, and `Ctrl+Alt+Delete` input is refused for every arm. Checkers inspect independent final state on the VM rather than trusting the agent.

tiny-grounder was iterated only against the development split. The frozen development configuration was 15/15 before the heldout run. No tool change was motivated by a heldout failure.

Competitor versions, official sources, checksums, visible/hidden tool surfaces, installed applications, and the full task matrix are documented in [README.md](README.md).

## Development results

| Arm | Pass | Median wall (s) | Median calls | Median input tokens | Median uncached input | Median output tokens | Median est. tool tokens | Median cost |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| tiny-grounder | 15/15 | 23.3 | 17.0 | 189,088 | 24 | 1,806 | 6,999 | $0.0064 |
| agent-desktop | 6/15 | 31.1 | 17.0 | 514,981 | 30 | 3,367 | 24,354 | $0.0136 |
| cua-driver | 13/15 | 12.3 | 10.0 | 307,655 | 16 | 1,189 | 9,140 | $0.0063 |
| windows-mcp | 14/15 | 18.3 | 11.0 | 95,342 | 14 | 1,043 | 4,908 | $0.0039 |
| terminator | 10/15 | 53.5 | 18.0 | 1,026,788 | 34 | 6,264 | 9,769 | $0.0242 |

tiny-grounder passed 15/15. The best competitor arm(s) were windows-mcp at 14/15, so the pass-rate gap was 1 task(s): not a large margin. One repetition is enough for a smoke comparison but not enough to separate a one-task difference from noise.

### Development pass matrix

| Task | tiny-grounder | agent-desktop | cua-driver | windows-mcp | terminator |
|---|---:|---:|---:|---:|---:|
| `explorer-rename-file` | PASS | FAIL | PASS | PASS | FAIL |
| `notepad-edit-save` | PASS | PASS | FAIL | FAIL | FAIL |
| `calculator-add` | PASS | PASS | PASS | PASS | PASS |
| `fixture-text-checkbox` | PASS | PASS | PASS | PASS | PASS |
| `fixture-combo-radio` | PASS | FAIL | PASS | PASS | PASS |
| `fixture-row-select` | PASS | FAIL | PASS | PASS | PASS |
| `fixture-slider-set` | PASS | PASS | PASS | PASS | PASS |
| `vscode-settings-fontsize` | PASS | PASS | PASS | PASS | PASS |
| `notepadpp-edit-save` | PASS | FAIL | PASS | PASS | PASS |
| `7zip-create-archive` | PASS | FAIL | PASS | PASS | PASS |
| `edge-add-favorite` | PASS | FAIL | PASS | PASS | PASS |
| `explorer-create-folder` | PASS | FAIL | PASS | PASS | FAIL |
| `paint-save-canvas` | PASS | FAIL | PASS | PASS | PASS |
| `terminal-settings-theme` | PASS | PASS | PASS | PASS | FAIL |
| `fixture-drag-token` | PASS | FAIL | FAIL | PASS | FAIL |

## Heldout tiny-grounder results

Heldout passes: **13/15** valid attempts (15 records).

| Task | Result | Wall (s) | Calls | Output tokens | Checker |
|---|---:|---:|---:|---:|---|
| `fixture-tree-select` | PASS | 14.1 | 10 | 1,100 | fixture state matched |
| `fixture-modal-close` | FAIL | 241.5 | 2 | 0 | no remote JSON output |
| `fixture-date-set` | PASS | 9.4 | 7 | 736 | fixture state matched |
| `fixture-context-mark` | FAIL | 26.3 | 17 | 3,165 | fixture state mismatch |
| `calculator-multiply` | PASS | 10.3 | 10 | 1,267 | calculator display matched |
| `settings-bluetooth-page` | PASS | 7.0 | 5 | 515 | window state matched |
| `control-panel-programs` | PASS | 8.1 | 5 | 453 | window state matched |
| `taskmgr-memory-page` | PASS | 9.8 | 7 | 697 | window state matched |
| `regedit-productname` | PASS | 39.9 | 20 | 2,784 | registry answer matched |
| `explorer-report-count` | PASS | 10.7 | 6 | 979 | answer matched |
| `vlc-interface-pref` | PASS | 16.0 | 11 | 1,956 | VLC setting matched |
| `notepadpp-discard-unsaved` | PASS | 6.8 | 4 | 533 | file content matched |
| `7zip-extract-archive` | PASS | 27.1 | 18 | 3,364 | extracted files matched |
| `libreoffice-save-odt` | PASS | 22.4 | 16 | 1,905 | ODT text matched |
| `clock-add-alarm` | PASS | 42.7 | 34 | 6,319 | alarm visible |

## tiny-grounder fixes found from development failures

| Fix | Root cause | Representative location |
|---|---|---|
| Windows UIA extraction and action surface | UIA windows/controls were not exposed as sibling surfaces with stable refs and action metadata. | `grounder/extract/uia.py:212`, `grounder_tool/server/uia.py:922` |
| Element-framed clicking | Controls without a working UIA `Invoke` pattern could not be activated reliably. | `grounder_tool/server/uia.py:261` |
| Real desktop keyboard input | Literal text and key sequences needed foregrounded Win32 `SendInput` delivery without stealing focus from the active control. | `grounder_tool/server/uia.py:524`, `grounder_tool/server/uia.py:607`, `grounder_tool/server/uia.py:753` |
| Drag-and-drop | Desktop drags needed validated source/target geometry, cross-window support, self-target rejection, and refs for empty drop collections in compact receipts. | `grounder_tool/server/uia.py:559`, `grounder_tool/server/actions.py:306`, `grounder_tool/server/core.py:856`, `grounder_tool/server/receipts.py:43` |
| Dialog and tab visibility | Compact snapshots could omit visible file-dialog forms or active desktop tabs under budget pressure. | `grounder/extract/uia.py:212`, `grounder_tool/server/snapshot.py:590` |
| Batch continuation | A document title change after typing/saving was incorrectly treated as a reason to stop later batch actions. | `grounder_tool/server/core.py:1056` |
| Windows benchmark setup/cleanup | Interactive scheduled jobs, process cleanup, dirty Notepad++ documents, and deterministic application state reset were required for repeatable attempts. | `demo/winapps/remote.py:274`, `demo/winapps/vm.py:351` |
| Uniform proxy policy | Competitor shell/filesystem/clipboard/launcher/second-model escapes are hidden while native GUI batch tools remain visible; session-control input is blocked. | `demo/winapps/tools.py`, `demo/macapps/proxy.py` |

## Validation

- `uv run pytest -q tests/test_winapps_bench.py`: 19 passed.
- Full offline suite and final benchmark artifacts are reported in the implementation-thread finale.
- Raw run artifacts are local under the gitignored `runs/windows/` directory; this file contains the reproducible aggregate metrics.

## Notes and limitations

- One sequential interactive Windows desktop session was used; attempts were not parallelized.
- `wall_seconds` starts when the proxied MCP server reports ready and ends when the agent process exits; independent checking and cleanup are excluded.
- Token totals include Claude cache reads because they are part of model input cost/latency; uncached input is reported separately.
- Heldout `fixture-modal-close` is an agent-side stall, not a checker failure: the agent made two tool calls, never called `done`, and timed out with no result event (the same signature as the development `fixture-drag-token` stall). The modal was never opened, so the outcome is a genuine failure regardless of the checker's own remote-output error.
- Heldout `fixture-context-mark` requires opening a context menu; tiny-grounder's click surface is invoke-oriented and has no right-click action, so this failure reflects a real capability gap.
- The `clock-add-alarm` checker verifies the alarm name in the Clock window text but not the 6:30 AM time or enabled state; the UIA row does expose the time, so a stricter checker is possible future work. The run was frozen before this was known.
