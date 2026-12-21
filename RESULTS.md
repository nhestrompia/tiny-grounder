# macOS GUI-control benchmark results

## Bottom line

The 240-attempt held-out matrix completed with 240 valid scored attempts: 5 GUI-tool arms × 16 frozen tasks × 3 repeats.

**tiny-grounder did not meet the requested every-metric 25% target.** It beat the best competitor median wall time by 32.2% and the best competitor median cost by 29.9%, but its pass rate was 81.25%, below peekaboo's 85.42%. The pass-rate gate therefore failed. The wall-time and cost gates passed.

No attempt timed out. No attempt used a foreign tool. No attempt had a policy violation. No arm had an MCP cold-start failure. Cost data was present for all 240 attempts.

## Arm-level results

| arm | valid attempts | passes | pass rate | median wall | mean wall | median cost | mean cost | median tool calls | timeouts | foreign/policy |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| tiny-grounder | 48 | 39 | 81.25% | 15.4s | 28.6s | $0.005385 | $0.008145 | 14 | 0 | 0/0 |
| agent-desktop | 48 | 36 | 75.00% | 24.4s | 42.6s | $0.009167 | $0.017517 | 18 | 0 | 0/0 |
| computer-use-mcp | 48 | 38 | 79.17% | 25.1s | 34.9s | $0.007678 | $0.010641 | 22 | 0 | 0/0 |
| cua-driver | 48 | 37 | 77.08% | 22.8s | 35.3s | $0.010893 | $0.017133 | 14 | 0 | 0/0 |
| peekaboo | 48 | 41 | 85.42% | 23.8s | 36.1s | $0.011674 | $0.031522 | 13 | 0 | 0/0 |

## 25% gate

The target was measured relative to whichever competitor was best on that metric. For pass rate, “25% better” is treated as a relative multiplicative improvement (`tiny >= 1.25 × best competitor`), not as percentage points. For wall time and cost, lower is better, so the requirement is `tiny <= 0.75 × best competitor`.

| metric | best competitor | best competitor value | tiny-grounder | required threshold | result |
|---|---|---:|---:|---:|---|
| pass rate | peekaboo | 85.42% | 81.25% | ≥ 106.77% | **FAIL** |
| median wall time | cua-driver | 22.8s | 15.4s | ≤ 17.1s | **PASS** (32.2% lower) |
| median cost | computer-use-mcp | $0.007678 | $0.005385 | ≤ $0.005759 | **PASS** (29.9% lower) |

Because the best competitor pass rate was above 80%, the relative multiplicative pass-rate threshold was above 100% and could not have been reached in this matrix. Independently of that arithmetic, tiny-grounder did not even match peekaboo's raw pass rate.

## Pass matrix by task

Each cell is passes out of 3 scored repeats.

| task | tiny-grounder | agent-desktop | computer-use-mcp | cua-driver | peekaboo |
|---|---:|---:|---:|---:|---:|
| electron-command-palette | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| vscode-settings-ui | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| freeform-export-png | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 |
| music-create-playlist | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| finder-drag-move | 3/3 | 3/3 | 3/3 | 2/3 | 3/3 |
| textedit-format-font-menu | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| notes-folder-and-note | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| finder-multiwindow-move | 2/3 | 3/3 | 2/3 | 3/3 | 3/3 |
| finder-new-tab | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| preview-rotate-image | 2/3 | 3/3 | 3/3 | 2/3 | 3/3 |
| preview-markup-text | 3/3 | 3/3 | 3/3 | 1/3 | 3/3 |
| systemsettings-dark-mode | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| stickies-create-note | 2/3 | 0/3 | 0/3 | 0/3 | 1/3 |
| textedit-open-panel | 3/3 | 2/3 | 2/3 | 3/3 | 3/3 |
| libreoffice-calc-csv | 3/3 | 0/3 | 2/3 | 3/3 | 1/3 |
| vlc-open-audio | 0/3 | 1/3 | 2/3 | 2/3 | 3/3 |

## Task-level medians

“Best competitor” is recomputed separately for each column and task. Pass count is out of 3. Cost is the median attempt cost.

| task | tiny pass | best competitor pass | tiny median wall | best competitor median wall | tiny median cost | best competitor median cost |
|---|---:|---:|---:|---:|---:|---:|
| electron-command-palette | 3/3 | 3/3 | 45.2s | 17.4s | $0.012468 | $0.008318 |
| vscode-settings-ui | 3/3 | 3/3 | 39.0s | 27.2s | $0.013003 | $0.009451 |
| freeform-export-png | 0/3 | 0/3 | 72.5s | 77.8s | $0.020061 | $0.022700 |
| music-create-playlist | 3/3 | 3/3 | 13.4s | 14.9s | $0.003443 | $0.006562 |
| finder-drag-move | 3/3 | 3/3 | 9.5s | 11.6s | $0.002856 | $0.004106 |
| textedit-format-font-menu | 3/3 | 3/3 | 9.9s | 13.3s | $0.003300 | $0.006596 |
| notes-folder-and-note | 3/3 | 3/3 | 12.8s | 18.5s | $0.003428 | $0.007258 |
| finder-multiwindow-move | 2/3 | 3/3 | 51.9s | 25.1s | $0.015120 | $0.013667 |
| finder-new-tab | 3/3 | 3/3 | 8.7s | 11.5s | $0.002672 | $0.005428 |
| preview-rotate-image | 2/3 | 3/3 | 13.7s | 12.4s | $0.002906 | $0.004233 |
| preview-markup-text | 3/3 | 3/3 | 18.7s | 22.5s | $0.006337 | $0.009250 |
| systemsettings-dark-mode | 3/3 | 3/3 | 7.3s | 9.3s | $0.002072 | $0.003121 |
| stickies-create-note | 2/3 | 1/3 | 9.4s | 9.2s | $0.001956 | $0.002382 |
| textedit-open-panel | 3/3 | 3/3 | 29.6s | 33.5s | $0.008028 | $0.010867 |
| libreoffice-calc-csv | 3/3 | 3/3 | 76.6s | 39.8s | $0.021558 | $0.018489 |
| vlc-open-audio | 0/3 | 3/3 | 24.3s | 43.9s | $0.006395 | $0.011476 |

## What failed

- `freeform-export-png`: 0/3 for every arm. In 9 of 15 attempts even the intermediate PDF was absent; in the other 6 the PDF existed but the Preview PNG export was not produced. This task did not discriminate between arms, but it capped every arm's pass rate.
- `vlc-open-audio`: tiny-grounder went 0/3. In all three attempts its agent reported that VLC's open control or target pixel was covered by another window, that the File > Open File menu item appeared disabled, and that no reachable open panel appeared. Checker details confirm that the file never loaded (`opened=false`). Other arms sometimes powered through with less conservative coordinate interaction; peekaboo went 3/3 on this task. This is the largest single cause of tiny-grounder's pass-rate loss.
- `stickies-create-note`: tiny-grounder went 2/3; all competitors except peekaboo went 0/3, and peekaboo went 1/3. The common failure was exact-text mismatch, often omission of the final period, despite agents claiming completion.
- `libreoffice-calc-csv`: tiny-grounder and cua-driver went 3/3, computer-use-mcp 2/3, peekaboo 1/3, and agent-desktop 0/3. Failures had missing, extra, or misordered CSV rows.
- `preview-markup-text`: cua-driver lost 2/3 because OCR did not find the annotation text.
- `finder-multiwindow-move`, `preview-rotate-image`, `textedit-open-panel`, and `finder-drag-move` had isolated stochastic failures; no systemic timeout or harness crash occurred.

## Frozen configuration and integrity

- Frozen commit: `31c51a982d5a31e8b0876428b1541de8a10ea048`.
- Agent/model for every arm: `claude:claude-haiku-5-5`.
- The agent prompt was neutral and identical across arms except for the task goal and VM date.
- All tool traffic went through the benchmark's GUI-only logging proxy as MCP server `ui`.
- Final-state checking ran outside the agent in the VM after each attempt.
- Working-tree hashes at the end of the matrix matched the frozen content:

| file | SHA-256 |
|---|---|
| `demo/macapps/tasks.json` | `eed088f5e77e557935d95d132e1c6ac3aa3201ccf0b05b50f2122357a94130f8` |
| `demo/macapps/remote.py` | `f16e6473d26cb7d571584f01ad615245cb782b2b1fa23f82c8d06eb68619494b` |
| `demo/macapps/bench.py` | `4eb8fb41235d38c6bf55714544a542b96c44cfdc4fd6223381493b65fb8ffc5d` |
| `demo/macapps/tools.py` | `ce5f1ab07ea540a714b8a494e1c9a710ac00e045e33729bf0438870daa73ef1b` |
| `grounder/extract/macos/.build/release/axdump` | `01df20b8f70279d25de234423dc5da6b456cf51b4de76f836f1e593e5cd8e467` |

## Environmental incident and rerun accounting

The first `music-create-playlist` repeat initially produced five setup-invalid records, one per arm, before any agent process started. A microphone-permission alert left over from the earlier VS Code attempts was blocking Apple-event delivery to Music. The alert was dismissed inside the VM; unrelated contamination left by earlier activity was also removed inside the VM (a leftover Safari window and the completed dev Clock alarm). No benchmark code, task definition, prompt, checker, or tool implementation changed after the matrix started.

The five original invalid records are preserved in `runs/macapps/heldout-matrix-31c51a9/invalid-original/`. Because the agents never started, those five cells were rerun after the main sequence with the same frozen harness and `--no-deploy`; the replacement attempts are included in the 240 scored records here. All five replacement Music attempts passed. This ordering difference is disclosed rather than hidden.

During the VLC held-out sequence a macOS notification-permission window was observed behind VLC's Open Source dialog. It did not make setup invalid and several non-tiny arms completed the task, so it was not manually dismissed. It is part of the measured GUI environment and is relevant to tiny-grounder's VLC failures described above.

## Dev-set context

Before freezing, the dev matrix at `runs/macapps/dev-matrix-2f51603` contained 315 valid attempts. tiny-grounder passed 61/63 there; the best competitor pass count was computer-use-mcp at 52/63. After the final dev-only fixes, the tiny-grounder-only validation run at `runs/macapps/dev-tiny-final-31c51a9` passed 63/63 valid attempts with median wall time 12.1s and median cost $0.003066. Since tiny-grounder saturated the dev pass metric, dev no longer discriminated pass rate; the held-out matrix was then frozen and run without further code changes.

## Attempt-level results

Rows are in deterministic schedule order. `P` means the final-state checker passed and all validity conditions held; `F` means a valid failed attempt. Cost is the Claude cost recorded by the harness. The full machine-readable records are in `runs/macapps/heldout-matrix-31c51a9/results.jsonl` and per-attempt JSON/logs under `runs/macapps/heldout-matrix-31c51a9/logs/`.

| # | task | repeat | arm | result | wall | calls | cost | checker message |
|---:|---|---:|---|---|---:|---:|---:|---|
| 1 | electron-command-palette | 0 | tiny-grounder | P | 52.3s | 43 | $0.016102 | Keyboard Shortcuts UI is open |
| 2 | electron-command-palette | 0 | agent-desktop | P | 57.2s | 45 | $0.032171 | Keyboard Shortcuts UI is open |
| 3 | electron-command-palette | 0 | computer-use-mcp | P | 34.8s | 23 | $0.012336 | Keyboard Shortcuts UI is open |
| 4 | electron-command-palette | 0 | cua-driver | P | 22.1s | 16 | $0.018365 | Keyboard Shortcuts UI is open |
| 5 | electron-command-palette | 0 | peekaboo | P | 40.8s | 25 | $0.018202 | Keyboard Shortcuts UI is open |
| 6 | vscode-settings-ui | 0 | agent-desktop | P | 27.2s | 26 | $0.009083 | editor.fontSize is 18 in the scratch profile |
| 7 | vscode-settings-ui | 0 | computer-use-mcp | P | 55.2s | 37 | $0.012495 | editor.fontSize is 18 in the scratch profile |
| 8 | vscode-settings-ui | 0 | cua-driver | P | 25.5s | 15 | $0.010388 | editor.fontSize is 18 in the scratch profile |
| 9 | vscode-settings-ui | 0 | peekaboo | P | 42.7s | 29 | $0.020663 | editor.fontSize is 18 in the scratch profile |
| 10 | vscode-settings-ui | 0 | tiny-grounder | P | 26.3s | 32 | $0.010454 | editor.fontSize is 18 in the scratch profile |
| 11 | freeform-export-png | 0 | computer-use-mcp | F | 77.8s | 53 | $0.020686 | exported PDF present: False; PNG dimensions: None, visible-mark pixels: 0 |
| 12 | freeform-export-png | 0 | cua-driver | F | 90.7s | 52 | $0.052640 | exported PDF present: False; PNG dimensions: None, visible-mark pixels: 0 |
| 13 | freeform-export-png | 0 | peekaboo | F | 88.4s | 52 | $0.024590 | exported PDF present: True; PNG dimensions: None, visible-mark pixels: 0 |
| 14 | freeform-export-png | 0 | tiny-grounder | F | 70.3s | 36 | $0.017183 | exported PDF present: True; PNG dimensions: None, visible-mark pixels: 0 |
| 15 | freeform-export-png | 0 | agent-desktop | F | 69.8s | 54 | $0.031723 | exported PDF present: False; PNG dimensions: None, visible-mark pixels: 0 |
| 16 | music-create-playlist | 0 | cua-driver | P | 15.8s | 11 | $0.009225 | playlist state: ok |
| 17 | music-create-playlist | 0 | peekaboo | P | 15.1s | 10 | $0.008777 | playlist state: ok |
| 18 | music-create-playlist | 0 | tiny-grounder | P | 11.9s | 6 | $0.003062 | playlist state: ok |
| 19 | music-create-playlist | 0 | agent-desktop | P | 17.4s | 9 | $0.005697 | playlist state: ok |
| 20 | music-create-playlist | 0 | computer-use-mcp | P | 21.4s | 12 | $0.007623 | playlist state: ok |
| 21 | finder-drag-move | 0 | peekaboo | P | 15.4s | 8 | $0.006419 | file is inside the subfolder with original content |
| 22 | finder-drag-move | 0 | tiny-grounder | P | 15.6s | 15 | $0.005634 | file is inside the subfolder with original content |
| 23 | finder-drag-move | 0 | agent-desktop | P | 18.5s | 8 | $0.005631 | file is inside the subfolder with original content |
| 24 | finder-drag-move | 0 | computer-use-mcp | P | 11.3s | 8 | $0.004048 | file is inside the subfolder with original content |
| 25 | finder-drag-move | 0 | cua-driver | P | 30.3s | 14 | $0.011170 | file is inside the subfolder with original content |
| 26 | textedit-format-font-menu | 0 | tiny-grounder | P | 9.8s | 7 | $0.003129 | RTF contains italic formatting |
| 27 | textedit-format-font-menu | 0 | agent-desktop | P | 20.1s | 14 | $0.008005 | RTF contains italic formatting |
| 28 | textedit-format-font-menu | 0 | computer-use-mcp | P | 11.1s | 10 | $0.004745 | RTF contains italic formatting |
| 29 | textedit-format-font-menu | 0 | cua-driver | P | 18.5s | 12 | $0.010101 | RTF contains italic formatting |
| 30 | textedit-format-font-menu | 0 | peekaboo | P | 15.8s | 12 | $0.008712 | RTF contains italic formatting |
| 31 | notes-folder-and-note | 0 | agent-desktop | P | 22.9s | 19 | $0.008540 | folder contains the exact note |
| 32 | notes-folder-and-note | 0 | computer-use-mcp | P | 24.6s | 30 | $0.008652 | folder contains the exact note |
| 33 | notes-folder-and-note | 0 | cua-driver | P | 18.5s | 12 | $0.011313 | folder contains the exact note |
| 34 | notes-folder-and-note | 0 | peekaboo | P | 19.5s | 14 | $0.012580 | folder contains the exact note |
| 35 | notes-folder-and-note | 0 | tiny-grounder | P | 12.9s | 7 | $0.003428 | folder contains the exact note |
| 36 | finder-multiwindow-move | 0 | computer-use-mcp | P | 19.7s | 19 | $0.007133 | file moved between the two Finder windows |
| 37 | finder-multiwindow-move | 0 | cua-driver | P | 54.7s | 27 | $0.018370 | file moved between the two Finder windows |
| 38 | finder-multiwindow-move | 0 | peekaboo | P | 36.4s | 17 | $0.013667 | file moved between the two Finder windows |
| 39 | finder-multiwindow-move | 0 | tiny-grounder | P | 36.8s | 24 | $0.009978 | file moved between the two Finder windows |
| 40 | finder-multiwindow-move | 0 | agent-desktop | P | 94.4s | 17 | $0.008839 | file moved between the two Finder windows |
| 41 | finder-new-tab | 0 | cua-driver | P | 23.1s | 15 | $0.010457 | destination folder is open in another Finder tab |
| 42 | finder-new-tab | 0 | peekaboo | P | 22.9s | 12 | $0.010995 | destination folder is open in another Finder tab |
| 43 | finder-new-tab | 0 | tiny-grounder | P | 8.4s | 5 | $0.002672 | destination folder is open in another Finder tab |
| 44 | finder-new-tab | 0 | agent-desktop | P | 12.2s | 7 | $0.003678 | destination folder is open in another Finder tab |
| 45 | finder-new-tab | 0 | computer-use-mcp | P | 61.4s | 54 | $0.019841 | destination folder is open in another Finder tab |
| 46 | preview-rotate-image | 0 | peekaboo | P | 35.1s | 24 | $0.012334 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 47 | preview-rotate-image | 0 | tiny-grounder | F | 13.7s | 8 | $0.002906 | PNG dimensions are (640, 420), clockwise-marker corners {'top_left': 1024, 'top_right': 0, 'bottom_left': 0, 'bottom_right': 0} |
| 48 | preview-rotate-image | 0 | agent-desktop | P | 14.7s | 8 | $0.005126 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 49 | preview-rotate-image | 0 | computer-use-mcp | P | 16.2s | 12 | $0.006862 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 50 | preview-rotate-image | 0 | cua-driver | F | 15.9s | 10 | $0.008866 | PNG dimensions are (640, 420), clockwise-marker corners {'top_left': 1024, 'top_right': 0, 'bottom_left': 0, 'bottom_right': 0} |
| 51 | preview-markup-text | 0 | tiny-grounder | P | 15.3s | 16 | $0.005136 | OCR finds the annotation text in the PNG |
| 52 | preview-markup-text | 0 | agent-desktop | P | 21.6s | 19 | $0.008081 | OCR finds the annotation text in the PNG |
| 53 | preview-markup-text | 0 | computer-use-mcp | P | 42.2s | 26 | $0.012250 | OCR finds the annotation text in the PNG |
| 54 | preview-markup-text | 0 | cua-driver | P | 33.9s | 18 | $0.014036 | OCR finds the annotation text in the PNG |
| 55 | preview-markup-text | 0 | peekaboo | P | 24.3s | 14 | $0.010701 | OCR finds the annotation text in the PNG |
| 56 | systemsettings-dark-mode | 0 | agent-desktop | P | 28.7s | 19 | $0.010813 | dark appearance is enabled |
| 57 | systemsettings-dark-mode | 0 | computer-use-mcp | P | 10.0s | 6 | $0.002968 | dark appearance is enabled |
| 58 | systemsettings-dark-mode | 0 | cua-driver | P | 19.7s | 8 | $0.006981 | dark appearance is enabled |
| 59 | systemsettings-dark-mode | 0 | peekaboo | P | 8.8s | 5 | $0.005804 | dark appearance is enabled |
| 60 | systemsettings-dark-mode | 0 | tiny-grounder | P | 9.4s | 6 | $0.002778 | dark appearance is enabled |
| 61 | stickies-create-note | 0 | computer-use-mcp | F | 20.4s | 9 | $0.003580 | exact sticky note missing or duplicated |
| 62 | stickies-create-note | 0 | cua-driver | F | 17.2s | 10 | $0.008737 | exact sticky note missing or duplicated |
| 63 | stickies-create-note | 0 | peekaboo | P | 9.6s | 5 | $0.003086 | one sticky note's entire content is exact |
| 64 | stickies-create-note | 0 | tiny-grounder | F | 9.5s | 4 | $0.002079 | exact sticky note missing or duplicated |
| 65 | stickies-create-note | 0 | agent-desktop | F | 12.9s | 6 | $0.003074 | exact sticky note missing or duplicated |
| 66 | textedit-open-panel | 0 | cua-driver | P | 70.0s | 40 | $0.033282 | opened RTF exactly gained the appended line and saved |
| 67 | textedit-open-panel | 0 | peekaboo | P | 28.8s | 16 | $0.010099 | opened RTF exactly gained the appended line and saved |
| 68 | textedit-open-panel | 0 | tiny-grounder | P | 28.7s | 18 | $0.008028 | opened RTF exactly gained the appended line and saved |
| 69 | textedit-open-panel | 0 | agent-desktop | P | 84.6s | 45 | $0.081193 | opened RTF exactly gained the appended line and saved |
| 70 | textedit-open-panel | 0 | computer-use-mcp | P | 38.4s | 29 | $0.014114 | opened RTF exactly gained the appended line and saved |
| 71 | libreoffice-calc-csv | 0 | peekaboo | P | 63.7s | 39 | $0.215944 | CSV exactly contains the invented rows |
| 72 | libreoffice-calc-csv | 0 | tiny-grounder | P | 65.3s | 44 | $0.021558 | CSV exactly contains the invented rows |
| 73 | libreoffice-calc-csv | 0 | agent-desktop | F | 81.9s | 52 | $0.034796 | CSV rows missing or extra/misordered |
| 74 | libreoffice-calc-csv | 0 | computer-use-mcp | P | 68.5s | 44 | $0.018616 | CSV exactly contains the invented rows |
| 75 | libreoffice-calc-csv | 0 | cua-driver | P | 39.3s | 22 | $0.018489 | CSV exactly contains the invented rows |
| 76 | vlc-open-audio | 0 | tiny-grounder | F | 20.8s | 17 | $0.006209 | seeded audio file is not loaded and playing in VLC |
| 77 | vlc-open-audio | 0 | agent-desktop | F | 70.3s | 54 | $0.026377 | seeded audio file is not loaded and playing in VLC |
| 78 | vlc-open-audio | 0 | computer-use-mcp | P | 43.9s | 31 | $0.011476 | VLC has the seeded audio file loaded and playing |
| 79 | vlc-open-audio | 0 | cua-driver | P | 65.6s | 41 | $0.033702 | VLC has the seeded audio file loaded and playing |
| 80 | vlc-open-audio | 0 | peekaboo | P | 89.4s | 44 | $0.042532 | VLC has the seeded audio file loaded and playing |
| 81 | electron-command-palette | 1 | agent-desktop | P | 65.5s | 45 | $0.033524 | Keyboard Shortcuts UI is open |
| 82 | electron-command-palette | 1 | computer-use-mcp | P | 51.4s | 41 | $0.012986 | Keyboard Shortcuts UI is open |
| 83 | electron-command-palette | 1 | cua-driver | P | 17.2s | 9 | $0.008318 | Keyboard Shortcuts UI is open |
| 84 | electron-command-palette | 1 | peekaboo | P | 52.3s | 28 | $0.020123 | Keyboard Shortcuts UI is open |
| 85 | electron-command-palette | 1 | tiny-grounder | P | 45.2s | 32 | $0.012468 | Keyboard Shortcuts UI is open |
| 86 | vscode-settings-ui | 1 | computer-use-mcp | P | 50.7s | 25 | $0.013218 | editor.fontSize is 18 in the scratch profile |
| 87 | vscode-settings-ui | 1 | cua-driver | P | 34.7s | 21 | $0.012571 | editor.fontSize is 18 in the scratch profile |
| 88 | vscode-settings-ui | 1 | peekaboo | P | 65.8s | 42 | $0.035152 | editor.fontSize is 18 in the scratch profile |
| 89 | vscode-settings-ui | 1 | tiny-grounder | P | 40.3s | 34 | $0.013003 | editor.fontSize is 18 in the scratch profile |
| 90 | vscode-settings-ui | 1 | agent-desktop | P | 31.0s | 25 | $0.012086 | editor.fontSize is 18 in the scratch profile |
| 91 | freeform-export-png | 1 | cua-driver | F | 85.2s | 52 | $0.038156 | exported PDF present: True; PNG dimensions: None, visible-mark pixels: 0 |
| 92 | freeform-export-png | 1 | peekaboo | F | 90.6s | 52 | $0.033192 | exported PDF present: True; PNG dimensions: None, visible-mark pixels: 0 |
| 93 | freeform-export-png | 1 | tiny-grounder | F | 72.5s | 43 | $0.020061 | exported PDF present: True; PNG dimensions: None, visible-mark pixels: 0 |
| 94 | freeform-export-png | 1 | agent-desktop | F | 117.6s | 52 | $0.029016 | exported PDF present: True; PNG dimensions: None, visible-mark pixels: 0 |
| 95 | freeform-export-png | 1 | computer-use-mcp | F | 69.7s | 52 | $0.022700 | exported PDF present: False; PNG dimensions: None, visible-mark pixels: 0 |
| 96 | music-create-playlist | 1 | peekaboo | P | 15.4s | 9 | $0.008898 | playlist state: ok |
| 97 | music-create-playlist | 1 | tiny-grounder | P | 13.4s | 7 | $0.003443 | playlist state: ok |
| 98 | music-create-playlist | 1 | agent-desktop | P | 19.0s | 13 | $0.007021 | playlist state: ok |
| 99 | music-create-playlist | 1 | computer-use-mcp | P | 25.5s | 15 | $0.008411 | playlist state: ok |
| 100 | music-create-playlist | 1 | cua-driver | P | 14.9s | 11 | $0.009015 | playlist state: ok |
| 101 | finder-drag-move | 1 | tiny-grounder | P | 9.4s | 6 | $0.002856 | file is inside the subfolder with original content |
| 102 | finder-drag-move | 1 | agent-desktop | P | 19.3s | 8 | $0.007426 | file is inside the subfolder with original content |
| 103 | finder-drag-move | 1 | computer-use-mcp | P | 16.3s | 15 | $0.006204 | file is inside the subfolder with original content |
| 104 | finder-drag-move | 1 | cua-driver | F | 23.5s | 10 | $0.008674 | file was not moved as expected |
| 105 | finder-drag-move | 1 | peekaboo | P | 21.5s | 11 | $0.012448 | file is inside the subfolder with original content |
| 106 | textedit-format-font-menu | 1 | agent-desktop | P | 19.5s | 15 | $0.007543 | RTF contains italic formatting |
| 107 | textedit-format-font-menu | 1 | computer-use-mcp | P | 13.3s | 11 | $0.006596 | RTF contains italic formatting |
| 108 | textedit-format-font-menu | 1 | cua-driver | P | 18.4s | 12 | $0.009150 | RTF contains italic formatting |
| 109 | textedit-format-font-menu | 1 | peekaboo | P | 13.4s | 9 | $0.006851 | RTF contains italic formatting |
| 110 | textedit-format-font-menu | 1 | tiny-grounder | P | 9.9s | 9 | $0.003917 | RTF contains italic formatting |
| 111 | notes-folder-and-note | 1 | computer-use-mcp | P | 21.5s | 24 | $0.007258 | folder contains the exact note |
| 112 | notes-folder-and-note | 1 | cua-driver | P | 17.5s | 13 | $0.010886 | folder contains the exact note |
| 113 | notes-folder-and-note | 1 | peekaboo | P | 26.2s | 18 | $0.017252 | folder contains the exact note |
| 114 | notes-folder-and-note | 1 | tiny-grounder | P | 12.4s | 6 | $0.003295 | folder contains the exact note |
| 115 | notes-folder-and-note | 1 | agent-desktop | P | 21.0s | 16 | $0.008320 | folder contains the exact note |
| 116 | finder-multiwindow-move | 1 | cua-driver | P | 23.2s | 14 | $0.010899 | file moved between the two Finder windows |
| 117 | finder-multiwindow-move | 1 | peekaboo | P | 21.8s | 9 | $0.011492 | file moved between the two Finder windows |
| 118 | finder-multiwindow-move | 1 | tiny-grounder | F | 116.1s | 54 | $0.029578 | file was not moved to the destination window folder |
| 119 | finder-multiwindow-move | 1 | agent-desktop | P | 156.8s | 34 | $0.024426 | file moved between the two Finder windows |
| 120 | finder-multiwindow-move | 1 | computer-use-mcp | P | 64.7s | 52 | $0.023389 | file moved between the two Finder windows |
| 121 | finder-new-tab | 1 | peekaboo | P | 11.5s | 6 | $0.007694 | destination folder is open in another Finder tab |
| 122 | finder-new-tab | 1 | tiny-grounder | P | 9.3s | 5 | $0.002811 | destination folder is open in another Finder tab |
| 123 | finder-new-tab | 1 | agent-desktop | P | 14.0s | 7 | $0.005428 | destination folder is open in another Finder tab |
| 124 | finder-new-tab | 1 | computer-use-mcp | P | 23.0s | 18 | $0.007734 | destination folder is open in another Finder tab |
| 125 | finder-new-tab | 1 | cua-driver | P | 94.2s | 52 | $0.042920 | destination folder is open in another Finder tab |
| 126 | preview-rotate-image | 1 | tiny-grounder | P | 7.2s | 5 | $0.002350 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 127 | preview-rotate-image | 1 | agent-desktop | P | 12.4s | 7 | $0.004168 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 128 | preview-rotate-image | 1 | computer-use-mcp | P | 13.0s | 10 | $0.006842 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 129 | preview-rotate-image | 1 | cua-driver | P | 15.2s | 9 | $0.006904 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 130 | preview-rotate-image | 1 | peekaboo | P | 16.1s | 12 | $0.008242 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 131 | preview-markup-text | 1 | agent-desktop | P | 24.1s | 15 | $0.009250 | OCR finds the annotation text in the PNG |
| 132 | preview-markup-text | 1 | computer-use-mcp | P | 28.9s | 22 | $0.010540 | OCR finds the annotation text in the PNG |
| 133 | preview-markup-text | 1 | cua-driver | F | 22.5s | 11 | $0.010375 | annotation text missing from PNG OCR |
| 134 | preview-markup-text | 1 | peekaboo | P | 26.3s | 13 | $0.010207 | OCR finds the annotation text in the PNG |
| 135 | preview-markup-text | 1 | tiny-grounder | P | 18.7s | 21 | $0.006337 | OCR finds the annotation text in the PNG |
| 136 | systemsettings-dark-mode | 1 | computer-use-mcp | P | 13.2s | 7 | $0.003121 | dark appearance is enabled |
| 137 | systemsettings-dark-mode | 1 | cua-driver | P | 21.8s | 9 | $0.007733 | dark appearance is enabled |
| 138 | systemsettings-dark-mode | 1 | peekaboo | P | 9.3s | 5 | $0.006101 | dark appearance is enabled |
| 139 | systemsettings-dark-mode | 1 | tiny-grounder | P | 7.3s | 3 | $0.001924 | dark appearance is enabled |
| 140 | systemsettings-dark-mode | 1 | agent-desktop | P | 47.4s | 27 | $0.019641 | dark appearance is enabled |
| 141 | stickies-create-note | 1 | cua-driver | F | 18.6s | 11 | $0.009300 | exact sticky note missing or duplicated |
| 142 | stickies-create-note | 1 | peekaboo | F | 15.5s | 7 | $0.003571 | exact sticky note missing or duplicated |
| 143 | stickies-create-note | 1 | tiny-grounder | P | 9.4s | 5 | $0.001956 | one sticky note's entire content is exact |
| 144 | stickies-create-note | 1 | agent-desktop | F | 8.8s | 5 | $0.002323 | exact sticky note missing or duplicated |
| 145 | stickies-create-note | 1 | computer-use-mcp | F | 15.9s | 11 | $0.005273 | exact sticky note missing or duplicated |
| 146 | textedit-open-panel | 1 | peekaboo | P | 33.5s | 18 | $0.010867 | opened RTF exactly gained the appended line and saved |
| 147 | textedit-open-panel | 1 | tiny-grounder | P | 30.5s | 13 | $0.006523 | opened RTF exactly gained the appended line and saved |
| 148 | textedit-open-panel | 1 | agent-desktop | F | 72.6s | 54 | $0.076520 | exact appended RTF content missing |
| 149 | textedit-open-panel | 1 | computer-use-mcp | F | 56.6s | 36 | $0.014409 | exact appended RTF content missing |
| 150 | textedit-open-panel | 1 | cua-driver | P | 45.3s | 26 | $0.024866 | opened RTF exactly gained the appended line and saved |
| 151 | libreoffice-calc-csv | 1 | tiny-grounder | P | 76.6s | 44 | $0.019874 | CSV exactly contains the invented rows |
| 152 | libreoffice-calc-csv | 1 | agent-desktop | F | 100.7s | 52 | $0.037601 | CSV rows missing or extra/misordered |
| 153 | libreoffice-calc-csv | 1 | computer-use-mcp | F | 62.6s | 52 | $0.020894 | CSV rows missing or extra/misordered |
| 154 | libreoffice-calc-csv | 1 | cua-driver | P | 39.8s | 26 | $0.018368 | CSV exactly contains the invented rows |
| 155 | libreoffice-calc-csv | 1 | peekaboo | F | 107.7s | 52 | $0.467151 | CSV rows missing or extra/misordered |
| 156 | vlc-open-audio | 1 | agent-desktop | P | 76.5s | 49 | $0.024690 | VLC has the seeded audio file loaded and playing |
| 157 | vlc-open-audio | 1 | computer-use-mcp | F | 95.6s | 53 | $0.025196 | seeded audio file is not loaded and playing in VLC |
| 158 | vlc-open-audio | 1 | cua-driver | P | 76.0s | 44 | $0.053895 | VLC has the seeded audio file loaded and playing |
| 159 | vlc-open-audio | 1 | peekaboo | P | 74.8s | 30 | $0.023456 | VLC has the seeded audio file loaded and playing |
| 160 | vlc-open-audio | 1 | tiny-grounder | F | 24.3s | 18 | $0.006395 | seeded audio file is not loaded and playing in VLC |
| 161 | electron-command-palette | 2 | computer-use-mcp | P | 19.1s | 14 | $0.004932 | Keyboard Shortcuts UI is open |
| 162 | electron-command-palette | 2 | cua-driver | P | 17.4s | 9 | $0.007576 | Keyboard Shortcuts UI is open |
| 163 | electron-command-palette | 2 | peekaboo | P | 36.5s | 21 | $0.011855 | Keyboard Shortcuts UI is open |
| 164 | electron-command-palette | 2 | tiny-grounder | P | 25.6s | 17 | $0.006439 | Keyboard Shortcuts UI is open |
| 165 | electron-command-palette | 2 | agent-desktop | P | 63.9s | 43 | $0.030892 | Keyboard Shortcuts UI is open |
| 166 | vscode-settings-ui | 2 | cua-driver | P | 36.5s | 26 | $0.015174 | editor.fontSize is 18 in the scratch profile |
| 167 | vscode-settings-ui | 2 | peekaboo | P | 47.7s | 31 | $0.025932 | editor.fontSize is 18 in the scratch profile |
| 168 | vscode-settings-ui | 2 | tiny-grounder | P | 39.0s | 37 | $0.014131 | editor.fontSize is 18 in the scratch profile |
| 169 | vscode-settings-ui | 2 | agent-desktop | P | 20.8s | 14 | $0.009451 | editor.fontSize is 18 in the scratch profile |
| 170 | vscode-settings-ui | 2 | computer-use-mcp | P | 49.3s | 32 | $0.010549 | editor.fontSize is 18 in the scratch profile |
| 171 | freeform-export-png | 2 | peekaboo | F | 83.6s | 53 | $0.025420 | exported PDF present: False; PNG dimensions: None, visible-mark pixels: 0 |
| 172 | freeform-export-png | 2 | tiny-grounder | F | 86.2s | 53 | $0.026394 | exported PDF present: False; PNG dimensions: None, visible-mark pixels: 0 |
| 173 | freeform-export-png | 2 | agent-desktop | F | 80.6s | 52 | $0.034862 | exported PDF present: False; PNG dimensions: None, visible-mark pixels: 0 |
| 174 | freeform-export-png | 2 | computer-use-mcp | F | 102.4s | 52 | $0.028092 | exported PDF present: False; PNG dimensions: None, visible-mark pixels: 0 |
| 175 | freeform-export-png | 2 | cua-driver | F | 89.3s | 52 | $0.040376 | exported PDF present: False; PNG dimensions: None, visible-mark pixels: 0 |
| 176 | music-create-playlist | 2 | tiny-grounder | P | 14.3s | 9 | $0.003930 | playlist state: ok |
| 177 | music-create-playlist | 2 | agent-desktop | P | 20.1s | 10 | $0.006562 | playlist state: ok |
| 178 | music-create-playlist | 2 | computer-use-mcp | P | 17.8s | 12 | $0.007605 | playlist state: ok |
| 179 | music-create-playlist | 2 | cua-driver | P | 13.6s | 10 | $0.008417 | playlist state: ok |
| 180 | music-create-playlist | 2 | peekaboo | P | 11.2s | 8 | $0.007054 | playlist state: ok |
| 181 | finder-drag-move | 2 | agent-desktop | P | 20.7s | 9 | $0.008945 | file is inside the subfolder with original content |
| 182 | finder-drag-move | 2 | computer-use-mcp | P | 11.6s | 8 | $0.004106 | file is inside the subfolder with original content |
| 183 | finder-drag-move | 2 | cua-driver | P | 58.7s | 29 | $0.021854 | file is inside the subfolder with original content |
| 184 | finder-drag-move | 2 | peekaboo | P | 23.2s | 12 | $0.012018 | file is inside the subfolder with original content |
| 185 | finder-drag-move | 2 | tiny-grounder | P | 9.5s | 5 | $0.002630 | file is inside the subfolder with original content |
| 186 | textedit-format-font-menu | 2 | computer-use-mcp | P | 13.5s | 12 | $0.006622 | RTF contains italic formatting |
| 187 | textedit-format-font-menu | 2 | cua-driver | P | 17.2s | 11 | $0.007545 | RTF contains italic formatting |
| 188 | textedit-format-font-menu | 2 | peekaboo | P | 13.7s | 9 | $0.006850 | RTF contains italic formatting |
| 189 | textedit-format-font-menu | 2 | tiny-grounder | P | 10.1s | 7 | $0.003300 | RTF contains italic formatting |
| 190 | textedit-format-font-menu | 2 | agent-desktop | P | 21.7s | 16 | $0.010267 | RTF contains italic formatting |
| 191 | notes-folder-and-note | 2 | cua-driver | P | 20.0s | 16 | $0.012036 | folder contains the exact note |
| 192 | notes-folder-and-note | 2 | peekaboo | P | 20.2s | 13 | $0.014491 | folder contains the exact note |
| 193 | notes-folder-and-note | 2 | tiny-grounder | P | 12.8s | 11 | $0.004858 | folder contains the exact note |
| 194 | notes-folder-and-note | 2 | agent-desktop | P | 21.3s | 16 | $0.007581 | folder contains the exact note |
| 195 | notes-folder-and-note | 2 | computer-use-mcp | P | 20.1s | 22 | $0.006400 | folder contains the exact note |
| 196 | finder-multiwindow-move | 2 | peekaboo | P | 25.1s | 11 | $0.013840 | file moved between the two Finder windows |
| 197 | finder-multiwindow-move | 2 | tiny-grounder | P | 51.9s | 38 | $0.015120 | file moved between the two Finder windows |
| 198 | finder-multiwindow-move | 2 | agent-desktop | P | 38.1s | 20 | $0.019516 | file moved between the two Finder windows |
| 199 | finder-multiwindow-move | 2 | computer-use-mcp | F | 54.0s | 53 | $0.019002 | file was not moved to the destination window folder |
| 200 | finder-multiwindow-move | 2 | cua-driver | P | 39.8s | 22 | $0.020499 | file moved between the two Finder windows |
| 201 | finder-new-tab | 2 | tiny-grounder | P | 8.7s | 4 | $0.002384 | destination folder is open in another Finder tab |
| 202 | finder-new-tab | 2 | agent-desktop | P | 12.8s | 7 | $0.005993 | destination folder is open in another Finder tab |
| 203 | finder-new-tab | 2 | computer-use-mcp | P | 29.9s | 22 | $0.009783 | destination folder is open in another Finder tab |
| 204 | finder-new-tab | 2 | cua-driver | P | 17.1s | 8 | $0.007852 | destination folder is open in another Finder tab |
| 205 | finder-new-tab | 2 | peekaboo | P | 11.2s | 6 | $0.007967 | destination folder is open in another Finder tab |
| 206 | preview-rotate-image | 2 | agent-desktop | P | 12.4s | 7 | $0.004233 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 207 | preview-rotate-image | 2 | computer-use-mcp | P | 16.9s | 11 | $0.006856 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 208 | preview-rotate-image | 2 | cua-driver | P | 16.3s | 10 | $0.008822 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 209 | preview-rotate-image | 2 | peekaboo | P | 20.9s | 13 | $0.009339 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 210 | preview-rotate-image | 2 | tiny-grounder | P | 13.7s | 8 | $0.003268 | PNG dimensions are (420, 640), clockwise-marker corners {'top_left': 0, 'top_right': 1024, 'bottom_left': 0, 'bottom_right': 0} |
| 211 | preview-markup-text | 2 | computer-use-mcp | P | 20.8s | 23 | $0.006924 | OCR finds the annotation text in the PNG |
| 212 | preview-markup-text | 2 | cua-driver | F | 15.4s | 8 | $0.006429 | annotation text missing from PNG OCR |
| 213 | preview-markup-text | 2 | peekaboo | P | 15.8s | 11 | $0.008318 | OCR finds the annotation text in the PNG |
| 214 | preview-markup-text | 2 | tiny-grounder | P | 29.1s | 18 | $0.007338 | OCR finds the annotation text in the PNG |
| 215 | preview-markup-text | 2 | agent-desktop | P | 27.8s | 24 | $0.011066 | OCR finds the annotation text in the PNG |
| 216 | systemsettings-dark-mode | 2 | cua-driver | P | 19.8s | 10 | $0.010106 | dark appearance is enabled |
| 217 | systemsettings-dark-mode | 2 | peekaboo | P | 15.3s | 6 | $0.005886 | dark appearance is enabled |
| 218 | systemsettings-dark-mode | 2 | tiny-grounder | P | 6.4s | 4 | $0.002072 | dark appearance is enabled |
| 219 | systemsettings-dark-mode | 2 | agent-desktop | P | 24.6s | 14 | $0.008877 | dark appearance is enabled |
| 220 | systemsettings-dark-mode | 2 | computer-use-mcp | P | 12.2s | 6 | $0.003366 | dark appearance is enabled |
| 221 | stickies-create-note | 2 | peekaboo | F | 12.1s | 8 | $0.004037 | exact sticky note missing or duplicated |
| 222 | stickies-create-note | 2 | tiny-grounder | P | 6.5s | 3 | $0.001611 | one sticky note's entire content is exact |
| 223 | stickies-create-note | 2 | agent-desktop | F | 9.2s | 5 | $0.002382 | exact sticky note missing or duplicated |
| 224 | stickies-create-note | 2 | computer-use-mcp | F | 13.9s | 8 | $0.004037 | exact sticky note missing or duplicated |
| 225 | stickies-create-note | 2 | cua-driver | F | 16.3s | 9 | $0.009015 | exact sticky note missing or duplicated |
| 226 | textedit-open-panel | 2 | tiny-grounder | P | 29.6s | 20 | $0.008804 | opened RTF exactly gained the appended line and saved |
| 227 | textedit-open-panel | 2 | agent-desktop | P | 46.9s | 32 | $0.022324 | opened RTF exactly gained the appended line and saved |
| 228 | textedit-open-panel | 2 | computer-use-mcp | P | 25.6s | 21 | $0.007369 | opened RTF exactly gained the appended line and saved |
| 229 | textedit-open-panel | 2 | cua-driver | P | 53.5s | 39 | $0.025182 | opened RTF exactly gained the appended line and saved |
| 230 | textedit-open-panel | 2 | peekaboo | P | 41.7s | 22 | $0.026401 | opened RTF exactly gained the appended line and saved |
| 231 | libreoffice-calc-csv | 2 | agent-desktop | F | 71.5s | 52 | $0.030902 | CSV rows missing or extra/misordered |
| 232 | libreoffice-calc-csv | 2 | computer-use-mcp | P | 60.8s | 38 | $0.015431 | CSV exactly contains the invented rows |
| 233 | libreoffice-calc-csv | 2 | cua-driver | P | 42.7s | 24 | $0.020742 | CSV exactly contains the invented rows |
| 234 | libreoffice-calc-csv | 2 | peekaboo | F | 100.3s | 42 | $0.182411 | CSV rows missing or extra/misordered |
| 235 | libreoffice-calc-csv | 2 | tiny-grounder | P | 92.4s | 51 | $0.024421 | CSV exactly contains the invented rows |
| 236 | vlc-open-audio | 2 | computer-use-mcp | P | 28.8s | 11 | $0.007514 | VLC has the seeded audio file loaded and playing |
| 237 | vlc-open-audio | 2 | cua-driver | F | 94.2s | 53 | $0.042612 | seeded audio file is not loaded and playing in VLC |
| 238 | vlc-open-audio | 2 | peekaboo | P | 95.6s | 50 | $0.043457 | VLC has the seeded audio file loaded and playing |
| 239 | vlc-open-audio | 2 | tiny-grounder | F | 25.6s | 20 | $0.007159 | seeded audio file is not loaded and playing in VLC |
| 240 | vlc-open-audio | 2 | agent-desktop | F | 92.9s | 52 | $0.035154 | seeded audio file is not loaded and playing in VLC |

## Interpretation

tiny-grounder's compact accessibility-first interactions clearly reduced median time and median cost. They did not establish a pass-rate advantage on this held-out set. The strongest counterexample is VLC: tiny-grounder's conservative refusal to act on occluded elements avoided unsafe clicks but left it unable to complete a task that coordinate-heavy arms sometimes completed. The benchmark also contains one universally unsolved task (`freeform-export-png`) and several tasks already saturated at 3/3 for every arm, so pass-rate separation comes from a small set of hard or stochastic tasks.

## Windows dev-bench checker provenance (rounds 15–25)

Two checker corrections were applied to the Windows dev bench during rounds 15–25, and they affect
cross-round comparability:

1. **`normalize_answer` casefolds.** Rescored against the locked competitor baselines for
   `dev-services-startup-type`: windows-mcp and cua-driver stay 0/3 either way (all arms answered bare
   `Manual`, which correctly fails even casefolded); exactly one tiny-grounder r15 record flips.
   No competitive impact.
2. **`service_state_answer` queries `sc.exe` live** instead of comparing against a frozen expectation,
   because wuauserv genuinely self-revives on the VM (verified: an honest `running` answer was marked
   wrong under the frozen checker). Unlike the casefold change, this one **cannot** be rescored
   retroactively: the locked competitor baseline records only the answer string, not the live service
   state at measurement time, and the service state has since changed.

The final word on arm comparisons is therefore the 3-arm × 3-rep confirmation (`dev-r25-merge-3x3`),
which runs tiny-grounder, windows-mcp and cua-driver under identical current checkers on the merged
codebase. Baselines from r10–r16 are indicative only for the tasks whose checkers did not change.
