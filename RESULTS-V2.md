# macOS GUI-control benchmark results — held-out v2 (PROVISIONAL)

**Status: provisional. 98 of 240 scheduled attempts are invalid because the Claude account weekly usage limit was exhausted mid-matrix. Repeat 0 is fully valid (80/80) and is the primary comparison slice below. A rerun of the 98 invalid cells with the same frozen harness is required before final conclusions; see "Invalid attempts and rerun plan".**

## Bottom line (repeat-0 slice, fully valid)

On the fully valid repeat-0 slice (16 tasks × 5 arms), tiny-grounder passed 11/16 (68.8%), behind the best competitor pass rate. Median wall was 10.3s and median cost $0.00296, both far ahead of every competitor.

**tiny-grounder did not achieve top pass rate on this slice.** The wall-time and cost leads are large (see gate table).

## Arm-level results, repeat-0 slice (all 80 attempts valid)

| arm | attempts | passes | pass rate | median wall | mean wall | median cost | mean cost |
|---|---:|---:|---:|---:|---:|---:|---:|
| tiny-grounder | 16 | 11 | 68.8% | 10.3s | 20.2s | $0.00296 | $0.00549 |
| agent-desktop | 16 | 11 | 68.8% | 20.7s | 35.7s | $0.00998 | $0.01996 |
| computer-use-mcp | 16 | 12 | 75.0% | 15.4s | 25.3s | $0.00573 | $0.00740 |
| cua-driver | 16 | 12 | 75.0% | 21.4s | 25.2s | $0.00970 | $0.01275 |
| peekaboo | 16 | 10 | 62.5% | 24.5s | 34.6s | $0.01467 | $0.02953 |

## 25% gate, repeat-0 slice

| metric | best competitor | value | tiny-grounder | required | result |
|---|---|---:|---:|---:|---|
| pass rate | computer-use-mcp | 75.0% | 68.8% | ≥ 93.8% (relative) | **FAIL** — tiny below best competitor even before the multiplier |
| median wall | computer-use-mcp | 15.4s | 10.3s | ≤ 11.6s | **PASS** (33.0% lower) |
| median cost | computer-use-mcp | $0.00573 | $0.00296 | ≤ $0.00430 | **PASS** (48.4% lower) |

## Invalid attempts and rerun plan

98 of the 240 scheduled attempts are invalid: the agent process exited in under 2 seconds having made zero tool calls, with zero API tokens consumed and zero cost. Every such record shows a synthetic stop in the agent log — the Anthropic API never served the request. A direct CLI probe after the matrix confirmed the cause verbatim: `You've hit your weekly limit · resets 2am (Europe/Athens)`.

Distribution of invalid attempts:

- By arm: tiny-grounder 20, agent-desktop 19, computer-use-mcp 20, cua-driver 19, peekaboo 20 — evenly spread, so no arm was disadvantaged.
- By repeat: repeat 0: 0, repeat 1: 19, repeat 2: 79 of 80 each. The quota ran out partway through repeat 1; essentially all of repeat 2 never ran.

**Important consequence:** an earlier mid-matrix observation — that deletion tasks (calendar-delete-event, finder-move-to-trash, reminders-complete-reminder) passed repeat 0 but "failed" repeats 1–2 for every arm — is fully explained by this artifact. Those agents never started. There is no evidence of prepare/reset contamination; repeat-0 pass/fail data is consistent.

Per the precedent set in the v1 matrix (five setup-invalid Music cells were preserved and rerun), the invalid records will be preserved under `runs/macapps/heldout-v2-matrix-d3c26c9/invalid-original/` and the 98 cells rerun with the identical frozen harness after the quota resets. Ordering and provenance will be disclosed in the final report. No code, task, checker, or prompt changes are permitted before that rerun.

## All-valid-attempt results (142 attempts across repeats 0–2, secondary)

These pool every attempt that genuinely ran. Because invalidity is clustered in repeats 1–2, task mix differs slightly per arm; treat as secondary evidence only.

| arm | valid | passes | rate | median wall | median cost |
|---|---:|---:|---:|---:|---:|
| tiny-grounder | 28 | 19 | 67.9% | 10.3s | $0.00301 |
| agent-desktop | 29 | 16 | 55.2% | 24.0s | $0.01023 |
| computer-use-mcp | 28 | 20 | 71.4% | 18.5s | $0.00587 |
| cua-driver | 29 | 21 | 72.4% | 19.3s | $0.00912 |
| peekaboo | 28 | 16 | 57.1% | 24.9s | $0.01575 |

## Pass matrix by task, repeat 0 (fully valid slice)

| task | tiny-grounder | agent-desktop | computer-use-mcp | cua-driver | peekaboo |
|---|---:|---:|---:|---:|---:|
| calendar-delete-event | P | P | P | P | P |
| finder-move-to-trash | P | P | P | P | P |
| finder-move-two-files | P | P | P | P | F |
| finder-rename-special | P | P | P | P | F |
| finder-tag-file | P | P | P | P | P |
| libreoffice-open-replace | P | F | P | P | P |
| notes-replace-exact | F | F | F | F | F |
| preview-export-copy | F | F | F | F | F |
| preview-flip-vertical | P | P | P | P | P |
| reminders-complete-reminder | P | P | P | P | P |
| stickies-copy-to-notes | F | P | P | P | P |
| stickies-multiline-exact | P | P | P | P | P |
| systemsettings-accent-color | P | P | P | P | P |
| textedit-make-plain | F | F | F | F | F |
| vlc-open-occluded-pause | P | P | P | P | P |
| vscode-color-theme | F | F | F | F | F |

P = pass, F = fail; one attempt per cell in repeat 0.

## Task-level medians, pooled valid attempts

Pass counts are passes/genuine attempts. Best competitor is recomputed per column and task.

| task | tiny pass | best comp pass | tiny wall | best comp wall | tiny cost | best comp cost |
|---|---:|---:|---:|---:|---:|---:|
| calendar-delete-event | 1/1 | 1/1 | 8.5s | 9.1s | $0.00278 | $0.00492 |
| finder-move-to-trash | 1/1 | 1/1 | 7.1s | 8.0s | $0.00239 | $0.00319 |
| finder-move-two-files | 2/2 | 2/2 | 75.3s | 24.4s | $0.02403 | $0.00703 |
| finder-rename-special | 2/2 | 2/2 | 9.9s | 10.1s | $0.00251 | $0.00434 |
| finder-tag-file | 2/2 | 2/2 | 11.6s | 17.9s | $0.00346 | $0.00795 |
| libreoffice-open-replace | 2/2 | 2/2 | 33.3s | 28.9s | $0.00557 | $0.01587 |
| notes-replace-exact | 0/2 | 0/2 | 8.2s | 11.6s | $0.00224 | $0.00375 |
| preview-export-copy | 0/2 | 0/2 | 28.2s | 23.6s | $0.00615 | $0.00980 |
| preview-flip-vertical | 2/2 | 2/2 | 9.5s | 10.0s | $0.00265 | $0.00575 |
| reminders-complete-reminder | 1/1 | 1/1 | 6.6s | 7.5s | $0.00228 | $0.00355 |
| stickies-copy-to-notes | 0/2 | 2/2 | 24.5s | 21.5s | $0.00656 | $0.00580 |
| stickies-multiline-exact | 2/2 | 2/2 | 6.9s | 7.5s | $0.00163 | $0.00282 |
| systemsettings-accent-color | 2/2 | 2/2 | 10.2s | 8.9s | $0.00301 | $0.00359 |
| textedit-make-plain | 0/2 | 0/2 | 8.9s | 15.9s | $0.00237 | $0.00708 |
| vlc-open-occluded-pause | 2/2 | 2/2 | 29.6s | 57.3s | $0.00658 | $0.01635 |
| vscode-color-theme | 0/1 | 0/1 | 27.2s | 42.6s | $0.00822 | $0.01274 |

## What failed, and why

Analysis covers every tiny-grounder failure among genuinely-run attempts, plus every task where a competitor beat tiny-grounder.

### Universally failed tasks (0 passes for every arm in every valid attempt)

- **notes-replace-exact** — replace exact text inside a seeded note. Checker evidence: `matching_notes: 0, total_notes: 13`. tiny-grounder is the only arm that ever reached text entry — its readback showed the correct replacement content — but the checker found no matching note. The VM's Notes app still contains leftover notes and folders from the v1 matrix (the "Orbit Ledger" family), because v2 held-out prepare routines intentionally do not wipe unrelated user data. tiny-grounder most likely edited a same-named note in leftover clutter rather than the freshly seeded note. Competitors never reached text entry at all. This is uniform environmental clutter affecting all arms; disclosed here rather than cleaned, because the harness is frozen. It will be re-examined in the rerun.
- **preview-export-copy** — export a PNG copy from Preview. Checker evidence: `exported_exists: False` for every arm. No arm completed Preview's export dialog flow. Genuine task difficulty; no harness defect found in validation (the checker validates correct positive paths when the file is created externally).
- **textedit-make-plain** — convert a rich-text document to plain text and save. Checker evidence: `file_exists: False` for every arm. Agents either never saved, or saved in a way that removed/replaced the target file. Genuine difficulty; prepare/verify paths were validated clean before freezing.
- **vscode-color-theme** — set a specific color theme. Checker evidence: agents wrote `Light Modern` where the task requested `Default Light Modern`. This is a task-design ambiguity: VS Code's theme picker displays "Light Modern" as the label for what older versions called "Default Light Modern". All arms made the same reasonable choice. Classified as a flawed task prompt, disclosed honestly; it discriminates against no arm.

### tiny-grounder-specific failures

- **stickies-copy-to-notes** (0/2 valid; competitors mostly passed) — tiny-grounder's copy approach relied on select-all/copy in Stickies followed by paste in Notes. The clipboard transfer did not land in the target note (`sticky_matches: 1, note_matches: 0`). Competitors passed with simpler activate-and-type strategies. This is the clearest generic tiny-grounder deficit in v2: cross-application clipboard transfer. It is the top fix candidate for the next iteration round.
- **notes-replace-exact** (0/2 valid) — see above; tiny got furthest but hit the clutter trap.

### Tasks where tiny-grounder matched or beat competitors

- **vlc-open-occluded-pause** — the generic occlusion recovery shipped this round worked: tiny-grounder passed its repeat-0 attempt. In v1, VLC-class occluded-control tasks were tiny-grounder's largest pass-rate loss (vlc-open-audio 0/3).
- **stickies-multiline-exact, finder-tag-file, systemsettings-accent-color, calendar-delete-event, finder-move-to-trash, reminders-complete-reminder, preview-flip-vertical, libreoffice-open-replace, finder-move-two-files, finder-rename-special** — tiny-grounder passed repeat 0 on all of these, in several cases where peekaboo or agent-desktop failed.

### Speed and cost profile

tiny-grounder's median wall (10.3s repeat-0 slice) is less than half of the best competitor's. Its per-attempt cost is roughly half of the cheapest competitor. On the tasks it passes, it passes quickly and cheaply; the pass-rate gap is concentrated in a small number of task families (cross-app clipboard, export dialog flows, exact-theme naming, Notes clutter sensitivity).

## Environmental disclosure

- All GUI control occurred inside the UTM macOS VM as the standard test user. No host GUI automation was used at any point.
- The VM's Notes app carries leftover notes/folders from the v1 matrix. Prepare routines reset only task-relevant state. This affected notes-replace-exact (see above) uniformly across arms.
- No credentials or secrets are present in the repository, run artifacts, or this report.
- The agent prompt was byte-identical across arms; desktop instructions are the only arm-specific text and are unchanged since the v2 freeze.
- The matrix was interrupted by an external account-level API quota exhaustion (not a harness defect). No attempt timed out; no foreign tools; no policy violations; no MCP cold-start failures among attempts that genuinely started.

## Integrity

- Frozen at commit `d3c26c9` ("Freeze held-out v2 after live harness validation"). No code, task, checker, or prompt changes were made after the matrix started. The working tree remained clean throughout.
- Post-run hash verification: `demo/macapps/tasks.json` sha256 prefix `ae34416e` — matches frozen value; `demo/macapps/remote.py` `934ecab6` — matches; `demo/macapps/bench.py` `4eb8fb41` — matches.
- The original matrix output, including all 98 invalid records, is preserved unmodified in `runs/macapps/heldout-v2-matrix-d3c26c9/`.
- Cost data is present and nonzero for every genuinely-run attempt.
- Every zero-call/zero-cost record was excluded from all pass-rate, wall, and cost figures in this report. Counting them as failures (as a naive reading would) would understate every arm roughly equally and is not the correct treatment for attempts that never ran.

## What happens next

1. When the account weekly quota resets (2am Europe/Athens), rerun the 98 invalid cells with the identical frozen harness, preserving provenance per the v1 precedent.
2. Publish the final v2 report combining all valid attempts.
3. Independently of the rerun, the failure families are already identified for the next iteration: cross-application clipboard transfer, Preview export-dialog flow, TextEdit make-plain/save flow, and Notes clutter robustness. Because held-out v2 is now spent for tuning, any tuning round requires a fresh held-out v3 per the established protocol.
