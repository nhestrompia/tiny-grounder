# macOS GUI-control benchmark results — held-out v2

## Bottom line

The full 240-attempt held-out matrix completed with 240 valid scored attempts: 5 GUI-tool arms × 16 frozen tasks × 3 repeats. 98 cells were rerun after a mid-matrix account quota exhaustion invalidated their first executions; see "Quota invalidation and rerun disclosure".

**tiny-grounder did not meet the pass-rate target and did not meet the every-metric 25% target.** Its pass rate was 64.6% (31/48), below cua-driver's 72.9% and computer-use-mcp's 68.8%. Its median wall time beat the best competitor by 21.5% — short of the 25% gate — and its median cost beat the best competitor by 46.0%, passing that gate. No timeouts, no foreign-tool use, no policy violations, and no MCP cold-start failures occurred in any valid attempt.

## Arm-level results

| arm | valid attempts | passes | pass rate | median wall | mean wall | median cost | mean cost | median tool calls | timeouts | foreign/policy |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| tiny-grounder | 48 | 31 | 64.58% | 15.3s | 22.1s | $0.00315 | $0.00568 | 7 | 0 | 0/0 |
| agent-desktop | 48 | 29 | 60.42% | 26.2s | 38.6s | $0.01015 | $0.01991 | 14 | 0 | 0/0 |
| computer-use-mcp | 48 | 33 | 68.75% | 19.5s | 27.6s | $0.00583 | $0.00782 | 11 | 0 | 0/0 |
| cua-driver | 48 | 35 | 72.92% | 21.8s | 29.3s | $0.00970 | $0.01420 | 12 | 0 | 0/0 |
| peekaboo | 48 | 29 | 60.42% | 23.1s | 37.9s | $0.01467 | $0.03536 | 14 | 0 | 0/0 |

## 25% gate

Pass rate uses a relative multiplicative threshold (`tiny >= 1.25 × best competitor`). For wall time and cost, lower is better (`tiny <= 0.75 × best competitor`).

| metric | best competitor | best competitor value | tiny-grounder | required threshold | result |
|---|---|---:|---:|---:|---|
| pass rate | cua-driver | 72.92% | 64.58% | ≥ 91.15% | **FAIL** — tiny was below the best competitor even before the multiplier |
| median wall time | computer-use-mcp | 19.5s | 15.3s | ≤ 14.6s | **FAIL** (only 21.3% lower) |
| median cost | computer-use-mcp | $0.00583 | $0.00315 | ≤ $0.00437 | **PASS** (46.0% lower) |

## Pass matrix by task

Each cell is passes out of 3 scored repeats.

| task | tiny-grounder | agent-desktop | computer-use-mcp | cua-driver | peekaboo |
|---|---:|---:|---:|---:|---:|
| calendar-delete-event | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| finder-move-to-trash | 3/3 | 3/3 | 3/3 | 2/3 | 3/3 |
| finder-move-two-files | 2/3 | 2/3 | 3/3 | 3/3 | 2/3 |
| finder-rename-special | 3/3 | 2/3 | 3/3 | 3/3 | 0/3 |
| finder-tag-file | 3/3 | 3/3 | 2/3 | 3/3 | 3/3 |
| libreoffice-open-replace | 3/3 | 2/3 | 1/3 | 3/3 | 1/3 |
| notes-replace-exact | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 |
| preview-export-copy | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 |
| preview-flip-vertical | 2/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| reminders-complete-reminder | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| stickies-copy-to-notes | 0/3 | 1/3 | 3/3 | 3/3 | 2/3 |
| stickies-multiline-exact | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| systemsettings-accent-color | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| textedit-make-plain | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 |
| vlc-open-occluded-pause | 3/3 | 1/3 | 3/3 | 3/3 | 3/3 |
| vscode-color-theme | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 |

## Task-level medians

Pass count is out of 3. Best competitor is recomputed separately for each column and task.

| task | tiny pass | best comp pass | tiny wall | best comp wall | tiny cost | best comp cost |
|---|---:|---:|---:|---:|---:|---:|
| calendar-delete-event | 3/3 | 3/3 | 17.8s | 12.7s | $0.00602 | $0.00492 |
| finder-move-to-trash | 3/3 | 3/3 | 9.4s | 13.2s | $0.00239 | $0.00430 |
| finder-move-two-files | 2/3 | 3/3 | 87.1s | 26.2s | $0.02705 | $0.00773 |
| finder-rename-special | 3/3 | 3/3 | 10.8s | 10.3s | $0.00279 | $0.00434 |
| finder-tag-file | 3/3 | 3/3 | 13.0s | 20.9s | $0.00375 | $0.00884 |
| libreoffice-open-replace | 3/3 | 3/3 | 35.1s | 31.5s | $0.00615 | $0.01834 |
| notes-replace-exact | 0/3 | 0/3 | 8.4s | 12.1s | $0.00209 | $0.00337 |
| preview-export-copy | 0/3 | 0/3 | 34.7s | 25.1s | $0.00707 | $0.01027 |
| preview-flip-vertical | 2/3 | 3/3 | 10.2s | 11.7s | $0.00289 | $0.00551 |
| reminders-complete-reminder | 3/3 | 3/3 | 7.2s | 8.1s | $0.00213 | $0.00319 |
| stickies-copy-to-notes | 0/3 | 3/3 | 25.8s | 23.7s | $0.00818 | $0.00597 |
| stickies-multiline-exact | 3/3 | 3/3 | 7.1s | 8.3s | $0.00162 | $0.00277 |
| systemsettings-accent-color | 3/3 | 3/3 | 10.5s | 8.3s | $0.00311 | $0.00339 |
| textedit-make-plain | 0/3 | 0/3 | 9.5s | 16.7s | $0.00232 | $0.00710 |
| vlc-open-occluded-pause | 3/3 | 3/3 | 29.0s | 57.1s | $0.00658 | $0.01489 |
| vscode-color-theme | 0/3 | 0/3 | 24.8s | 63.8s | $0.00758 | $0.01274 |

## What failed, and why

### tiny-grounder's decisive deficit: cross-application clipboard transfer

**stickies-copy-to-notes** was the clearest arm-discriminating task in v2: computer-use-mcp and cua-driver passed 3/3, peekaboo 2/3, agent-desktop 1/3 — tiny-grounder 0/3. Log analysis shows tiny-grounder's surface model exposed only the frontmost application's window; the Stickies window was invisible to the agent, so its select-all/copy keystrokes never acted on the sticky note's content and the pasted note never matched. Competitors won with an enumerate-apps → activate-window → CMD+A/CMD+C → activate-target → CMD+V flow. This is fixed in the current dev round (running-apps enumeration in open receipts plus cross-app instructions) and is covered by a new dev task in the reverse direction.

### Universally failed tasks (0/15 across all arms)

- **notes-replace-exact** — checker evidence `matching_notes: 0, total_notes: 13`. tiny-grounder is the only arm whose readback ever showed the exact correct replacement text — in 2 tool calls, a model example of efficiency — yet no note in the scanned folder held the exact text afterwards. The VM's Notes app carries leftover notes/folders from the v1 matrix ("Orbit Ledger" family), and the checker scans only the default "Notes" folder. The strongest hypothesis is that agents edited a same-looking note inside leftover folder clutter rather than the freshly seeded note. Uniform environmental clutter, disclosed here; it affects all arms equally and is a target of the dev round's Notes-clutter robustness work.
- **preview-export-copy** — `exported_exists: False` in every attempt. tiny-grounder reached the Export dialog and typed the filename but the Save button stayed disabled through multiple strategies; no arm completed the flow. Under live investigation in the dev round.
- **textedit-make-plain** — `file_exists: False` in every attempt. All arms performed Format → Make Plain Text, confirmed the conversion dialog, and saved. The leading hypothesis is macOS document behavior: saving after converting to plain text changes the extension to .txt (or moves the document), so the original .rtf path no longer exists. Whether the task is even achievable as designed — saving plain text at the same .rtf path through the GUI — is being verified by live reproduction in the dev round. If it is achievable (e.g. an explicit keep-extension choice), the task stands as genuinely hard; if not, it will be disclosed as a flawed task and excluded from future held-out design.
- **vscode-color-theme** — every arm wrote `Light Modern` where the task asked for `Default Light Modern`. VS Code's current theme picker labels the theme "Light Modern". Classified as a flawed task prompt: it discriminates against no arm and all arms made the same reasonable choice.

### Other observations

- **vlc-open-occluded-pause**: tiny-grounder 3/3 — the generic occlusion recovery shipped this round is fully validated (in v1, the VLC occlusion family was tiny-grounder's largest pass-rate loss).
- **libreoffice-open-replace**: tiny-grounder 3/3, ahead of agent-desktop (2/3), computer-use-mcp (1/3) and peekaboo (1/3).
- **finder-move-two-files**: tiny-grounder 2/3 vs computer-use-mcp/cua-driver 3/3 — a minor residual multi-window drag/drop gap.
- **preview-flip-vertical**: tiny-grounder 2/3 vs 3/3 for all competitors — small gap.
- Easier tasks (calendar, reminders, Finder tag/trash/rename, stickies-multiline, accent color, stickies exact) saturated at or near 3/3 for tiny-grounder.

## Quota invalidation and rerun disclosure

The original matrix execution was interrupted by an external account-level API quota exhaustion. 98 of the 240 scheduled attempts — clustered in the second half of repeat 1 and nearly all of repeat 2, evenly spread across arms (19–20 each) — never ran: the agent processes exited in under 2 seconds with zero API tokens, zero tool calls and zero cost. A direct CLI probe confirmed the cause verbatim: `You've hit your weekly limit`. Because those attempts never ran, counting them as failures would have been wrong; because the invalidity is evenly distributed, no arm was advantaged.

Following the v1 precedent: the 98 original records are preserved unmodified in `runs/macapps/heldout-v2-matrix-d3c26c9/invalid-original/` (alongside their agent/server logs), and the same cells were rerun after the quota reset with the identical frozen harness — same tasks, prompts, checkers, tool arms and VM-deployed code. The only harness change made in between is bookkeeping-only and uniform across arms (documented in commit `2979716`): quota-exhausted attempts are now marked `valid=False` with reason `quota_exhausted`, re-executed automatically on resume with provenance preserved, and the matrix aborts on the first new quota failure. In the rerun, no quota-exhausted record occurred; all 240 final records are genuine executions. Rerun cells are identifiable by their later launch timestamps in the run directory.

## Environmental disclosure

- All GUI control occurred inside the UTM macOS VM as the standard test user; no host GUI automation was used.
- The VM's Notes app carries leftover notes/folders from the v1 matrix (see notes-replace-exact above). Prepare routines reset only task-relevant state.
- No credentials or secrets are present in the repository, run artifacts, or this report.
- The agent prompt was byte-identical across arms; desktop instructions are the only arm-specific text and were unchanged throughout the frozen matrix.

## Integrity

- Frozen at commit `d3c26c9`. No task, checker, prompt or tool-arm changes were made between the freeze and the end of the matrix, and the rerun deployed the same frozen content into the VM. Verified post-run against the freeze commit: `demo/macapps/tasks.json` sha256 prefix `ae34416e`, `demo/macapps/remote.py` `934ecab6`, `demo/macapps/bench.py` `4eb8fb41` at `d3c26c9`. The only deviation: rerun cells executed with the bookkeeping-patched bench.py (commit `2979716`, disclosed above), which affects only validity accounting, not prompts, scoring or tool behavior. The working tree now contains newer dev-round changes (cross-app receipt enumeration, a new dev task); none of them existed while the matrix ran.
- Cost data is present and nonzero for every valid attempt.
- The raw run directory `runs/macapps/heldout-v2-matrix-d3c26c9/` preserves all 240 final records, the 98 quota-invalid originals, and all agent/server logs.

## Attempt-level data

All 240 records with per-attempt wall time, cost, tool calls and checker messages are in `runs/macapps/heldout-v2-matrix-d3c26c9/results.jsonl` and the per-attempt JSON files under `runs/macapps/heldout-v2-matrix-d3c26c9/logs/`.
