# macOS GUI-control benchmark results — held-out v3

## Bottom line

The full 255-attempt held-out matrix completed in a single uninterrupted run with 255 valid scored attempts: 5 GUI-tool arms × 17 frozen tasks × 3 repeats. No quota invalidation occurred; every record is a genuine first execution. No timeouts, no foreign-tool use, no policy violations, and no MCP cold-start failures occurred in any attempt.

v3 is a fresh task set: none of the 17 tasks appeared in v2, every goal states its requirements explicitly (exact filenames, extensions and names), and the five tasks in the families fixed after v2 — cross-app clipboard transfer in both directions, Preview export, TextEdit conversion with filename preservation, Notes exact replacement — are phrased differently from the dev replicas those fixes were validated against.

**tiny-grounder leads every raw metric and meets one of three 25% gates.** Its pass rate is 92.2% (47/51) — the best of any arm, ahead of computer-use-mcp's 88.2% — but the pass-rate gate requires 1.25× the best competitor (110.3%), which is structurally unreachable once any competitor passes more than 80% of attempts. Its median wall time of 18.5s is the fastest of any arm but only 15.1% below the best competitor, short of the 25% gate. Its median cost of $0.00474 beats the best competitor by 37.4%, passing the cost gate.

## Arm-level results

| arm | valid attempts | passes | pass rate | median wall | mean wall | median cost | mean cost | median tool calls | timeouts | foreign/policy |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| tiny-grounder | 51 | 47 | 92.16% | 18.5s | 20.3s | $0.00474 | $0.00488 | 10 | 0 | 0/0 |
| agent-desktop | 51 | 42 | 82.35% | 28.3s | 36.5s | $0.01337 | $0.02091 | 22 | 0 | 0/0 |
| computer-use-mcp | 51 | 45 | 88.24% | 24.8s | 29.7s | $0.00758 | $0.00870 | 15 | 0 | 0/0 |
| cua-driver | 51 | 39 | 76.47% | 21.8s | 31.5s | $0.01256 | $0.01884 | 15 | 0 | 0/0 |
| peekaboo | 51 | 38 | 74.51% | 38.6s | 45.8s | $0.02579 | $0.04550 | 23 | 0 | 0/0 |

Task-level points (fraction of repeats passed, summed across the 17 tasks): tiny-grounder 15.67, computer-use-mcp 15.0, agent-desktop 14.0, cua-driver 13.0, peekaboo 12.67.

## 25% gate

Pass rate uses a relative multiplicative threshold (`tiny >= 1.25 × best competitor`). For wall time and cost, lower is better (`tiny <= 0.75 × best competitor`).

| metric | best competitor | best competitor value | tiny-grounder | required threshold | result |
|---|---|---:|---:|---:|---|
| pass rate | computer-use-mcp | 88.24% | 92.16% | ≥ 110.29% | **FAIL** — tiny led the field, but the multiplier is unreachable against a competitor above 80% |
| median wall time | cua-driver | 21.8s | 18.5s | ≤ 16.35s | **FAIL** (15.1% lower) |
| median cost | computer-use-mcp | $0.00758 | $0.00474 | ≤ $0.00569 | **PASS** (37.4% lower) |

On the pass-rate gate: tiny-grounder passed 4 more attempts than the best competitor (47 vs 45) and 8 more than the third (cua-driver's 39). The gate as specified compares ratios, not ranks; v3's compressed spread at the top makes the 1.25× multiplier unattainable for any leader.

## Pass matrix by task

Each cell is passes out of 3 scored repeats.

| task | tiny-grounder | agent-desktop | computer-use-mcp | cua-driver | peekaboo |
|---|---:|---:|---:|---:|---:|
| calculator-keypad-sum | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| calendar-create-timed-event | 3/3 | 0/3 | 1/3 | 0/3 | 0/3 |
| clock-enable-alarm | 3/3 | 3/3 | 3/3 | 3/3 | 2/3 |
| finder-copy-across-windows | 3/3 | 3/3 | 3/3 | 2/3 | 3/3 |
| finder-duplicate-context | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| fontbook-new-collection | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| notes-copy-stickies-exact | 3/3 | 3/3 | 3/3 | 3/3 | 2/3 |
| notes-exact-two-lines | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| preview-export-named-copy | 3/3 | 2/3 | 2/3 | 2/3 | 2/3 |
| reminders-dated-errand | 2/3 | 2/3 | 3/3 | 0/3 | 2/3 |
| shortcuts-new-empty | 3/3 | 3/3 | 2/3 | 3/3 | 1/3 |
| stickies-copy-notes-exact | 0/3 | 3/3 | 3/3 | 3/3 | 1/3 |
| stickies-replace-exact | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| systemsettings-key-repeat-fast | 3/3 | 2/3 | 1/3 | 1/3 | 3/3 |
| textedit-convert-preserve | 3/3 | 1/3 | 3/3 | 3/3 | 3/3 |
| textedit-font-panel-change | 3/3 | 3/3 | 3/3 | 2/3 | 3/3 |
| vlc-open-pause-nested | 3/3 | 2/3 | 3/3 | 2/3 | 1/3 |

## Per-task efficiency

Median wall time and cost per task for tiny-grounder vs the best competitor value on that task.

| task | tiny wall | best competitor wall | tiny cost | best competitor cost |
|---|---:|---:|---:|---:|
| calculator-keypad-sum | 11.4s | 8.9s | $0.00235 | $0.00388 |
| calendar-create-timed-event | 21.0s | 46.7s | $0.00627 | $0.01211 |
| clock-enable-alarm | 10.8s | 24.4s | $0.00347 | $0.01100 |
| finder-copy-across-windows | 20.3s | 16.3s | $0.00559 | $0.00921 |
| finder-duplicate-context | 7.8s | 12.1s | $0.00284 | $0.00718 |
| fontbook-new-collection | 19.8s | 13.7s | $0.00510 | $0.00511 |
| notes-copy-stickies-exact | 27.0s | 20.7s | $0.00465 | $0.00657 |
| notes-exact-two-lines | 8.8s | 9.2s | $0.00231 | $0.00399 |
| preview-export-named-copy | 32.0s | 20.3s | $0.00704 | $0.00663 |
| reminders-dated-errand | 10.2s | 22.5s | $0.00336 | $0.00790 |
| shortcuts-new-empty | 22.8s | 18.4s | $0.00318 | $0.01004 |
| stickies-copy-notes-exact | 30.2s | 19.0s | $0.00665 | $0.00600 |
| stickies-replace-exact | 7.6s | 7.0s | $0.00157 | $0.00234 |
| systemsettings-key-repeat-fast | 9.6s | 15.0s | $0.00249 | $0.00549 |
| textedit-convert-preserve | 61.4s | 31.1s | $0.01531 | $0.01578 |
| textedit-font-panel-change | 18.5s | 16.2s | $0.00689 | $0.00631 |
| vlc-open-pause-nested | 22.4s | 56.7s | $0.00586 | $0.01584 |

## What the fixed families show

The four families that scored 0/3 for tiny-grounder in held-out v2 were reworked after root-cause analysis on dev replicas. In v3, with fresh phrasing and fresh content:

- **Preview export (preview-export-named-copy): tiny 3/3; every competitor 2/3.** In v2 this task was 0/3 for all five arms. tiny's median 32.0s here is slower than the best competitor's 20.3s because export-panel typing verification is conservative, but it is the only arm that never missed.
- **TextEdit conversion (textedit-convert-preserve): tiny 3/3** (explicit filename-preservation phrasing; v2's implicit version was 0/3 for all arms). tiny's median wall of 61.4s is the worst efficiency mark in its table — the conversion + save-as + extension-confirmation dance is long even when it succeeds — but agent-desktop managed only 1/3.
- **Cross-app clipboard, Notes→Stickies (notes-copy-stickies-exact): tiny 3/3**, matching computer-use-mcp/cua-driver/agent-desktop. The reverse direction remains broken for tiny, see below.
- **Notes exact replacement (notes-exact-two-lines): 3/3 for every arm.** In v2 this was 0/3 for every arm, partly because the checker only scanned one folder; the harness now scans all folders, which is arm-neutral, and all arms also benefit from the explicit two-line phrasing.

## tiny-grounder's remaining failure family

**stickies-copy-notes-exact 0/3** is tiny's only systematic failure and the inverse of a task it passes 3/3. The VM's Notes app carries leftover notes from v1/v2 matrices and dev rounds (27 notes at last count, including v2-era notes whose text begins "Brass comets tick behind the violet curtain"). tiny's receipts expose that clutter as exact text content; in all three repeats the agent read the visible leftover note, treated its content as the text to transfer, and produced an exact copy of the wrong sentence. Screenshot-driven competitors face the same clutter but identify the sticky note visually rather than through content text. This is realistic environmental noise, uniform across arms — it is also a genuine robustness gap in tiny's text-first surface: the agent trusts exposed content over the task semantics of *which* note is the source.

The other two lost cells were single misses: reminders-dated-errand rep1 (the reminder never landed; nondeterministic) — every arm except computer-use-mcp also dropped at least one rep there.

## Broad differentiators

- **calendar-create-timed-event** was the hardest task in the set for everyone except tiny: 0/3, 1/3, 0/3, 0/3 for the four competitors vs tiny's 3/3. Calendar's event editor popover needs a commit step most arms never perform; tiny's receipts surface the uncommitted editor state explicitly.
- **systemsettings-key-repeat-fast**: tiny 3/3 and peekaboo 3/3; agent-desktop 2/3, computer-use-mcp and cua-driver 1/3.
- **vlc-open-pause-nested**: tiny 3/3 at a median 22.4s vs the best competitor's 56.7s — the nested file-open panel navigation is where the copyable Go-to batch pays off most.
- Saturated tasks (3/3 for all arms): calculator-keypad-sum, finder-duplicate-context, fontbook-new-collection, notes-exact-two-lines, stickies-replace-exact.

## Environmental disclosure

- All GUI control occurred inside the UTM macOS VM as the standard test user; no host GUI automation was used.
- The VM's Notes and Stickies apps carry leftover content from the v1/v2 matrices and dev rounds (see the stickies-copy-notes-exact analysis above). Prepare routines reset only task-relevant state; this clutter is intentional environmental realism and is uniform across arms.
- No credentials or secrets are present in the repository, run artifacts, or this report.
- The agent prompt was byte-identical across arms; desktop instructions are the only arm-specific text and were unchanged throughout the frozen matrix.
- Unlike v2, no quota interruption occurred: the matrix ran start to finish in one pass and the quota abort guard never fired. All 255 records are first executions.

## Integrity

- Frozen at commit `f2e1178` ("Add 17 fresh held-out v3 task definitions"). No task, checker, prompt or tool-arm changes were made between the freeze and the end of the matrix. Frozen file hashes recorded pre-run in `runs/macapps/heldout-v3-matrix-f2e1178/frozen-hashes.txt`: `demo/macapps/tasks.json` sha256 prefix `9bf95581`, `demo/macapps/remote.py` `150265dc`, `demo/macapps/bench.py` `08ddc8af`, `demo/macapps/tools.py` `ce5f1ab0`, deployed axdump `ee2e50b7`.
- Pre-freeze validation inside the VM: all 17 prepare/verify-clean paths passed twice (one transient first-pass Notes sync miss, clean on repeat). The three riskiest tasks — the previously unproven notes_exact_replacement checker path and the two reworked conversion/transfer flows — were additionally validated end-to-end with single tiny-grounder attempts before freezing (3/3 pass).
- Cost data is present and nonzero for every valid attempt.
- The raw run directory `runs/macapps/heldout-v3-matrix-f2e1178/` preserves all 255 records and all agent/server logs.

## Comparison with v2

| metric | v2 tiny | v3 tiny | v2 best competitor | v3 best competitor |
|---|---:|---:|---:|---:|
| pass rate | 64.6% | 92.2% | 72.9% (cua-driver) | 88.2% (computer-use-mcp) |
| median wall | 15.3s | 18.5s | 19.5s | 21.8s |
| median cost | $0.00315 | $0.00474 | $0.00583 | $0.00758 |

tiny's pass-rate improvement (+27.6 points) came almost entirely from the fixed families and from tasks every arm finds easier with explicit phrasing; competitor pass rates also rose (+15.3 points for the best), consistent with the explicit-requirements task design. Median walls rose slightly for all arms because v3's task mix includes more multi-step flows (conversion, export, cross-app transfer) and fewer one-action settings tasks than v2.

## Attempt-level data

All 255 records with per-attempt wall time, cost, tool calls and checker messages are in `runs/macapps/heldout-v3-matrix-f2e1178/results.jsonl` and the per-attempt JSON files under `runs/macapps/heldout-v3-matrix-f2e1178/logs/`.
