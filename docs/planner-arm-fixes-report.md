# Planner compact arm: lossless fixes, gated by Haiku

Date: 2026-12-27. Branch `t3/planner-arm-fixes`, into `t3/local-agent-mvp`. Scope: `planner/src/grounder_planner/`
(compact arm, state, decisions) and its tests. tiny-grounder itself (`grounder_tool/`, `grounder/`, `demo/`) and
the plain arm are unchanged.

The gauge is the one from [planner-gap-analysis.md](planner-gap-analysis.md): Haiku 5.5 driving the compact arm
(`planner:compact-haiku`) on the task families both arms ran, set against Haiku's native tool use.

## Result

| platform | tasks | before: old compact arm | round 1 (first fixes) | **final** | native Haiku (target) |
|---|---|---|---|---|---|
| macOS | 22 shared families | 20/43 (47%), 17.2 calls/run | 17/20 valid, 9.8 calls | **21/21 valid (100%), 10.2 calls/run** | 20/22 (91%), 8.8 calls |
| Windows | 10 families, 30 tasks | 29/63 (46%), 22.0 calls/run | 13/30, 15.2 calls | **27/30 (90%), 8.2 calls/run** | 30/33 (91%), 14.9 calls |
| web | 29 families, 53 tasks | 101/130 (78%), 9.3 calls/run | 38/53, 10.1 calls | **52/53 (98%), 7.5 calls/run** | 102/112 (91%), 5.2 calls |

| platform | cost per run, round 1 → final | guard events (false success, wrong target, decoy touch), round 1 → final |
|---|---|---|
| macOS | $0.012 → $0.011 | 1 (calendar-create-event false success) → **0** |
| Windows | $0.018 → $0.008 | 6 (copy-into ×3, npp-replace ×3 false success) → **0** in the final runs (2 found and fixed mid-gate, below) |
| web | $0.012 → $0.007 | 0 → **0** |

"Before" is the gap analysis's count over the recorder's compact-Haiku runs (several repeats per task). The
round-1 and final columns are one attempt per task on this branch. Costs are each Haiku call's billed cost, matched
to its planner step.

- **macOS: passes the gate.** 21/21 valid is above the native rate (20/22). `systemsettings-key-repeat` is
  env-invalid: its setup fails on the VM with "System Settings is not accessible in the GUI session" both times. Calls
  are 1.2× native, against 2.0× before.
- **Web: passes the gate.** 52/53 against 48.3/53 at the native rate. The miss is `fx-booking-stop-2` (1 of 3 in the
  family). Calls are 1.4× native, against 1.8× before.
- **Windows: at the native rate, not above it.** 27/30 against 27.3/30 for native Haiku (30/33 scaled), so it is
  level rather than ahead. All three misses are `wpf-extract-replace`. In 7-Zip File Manager, clicking the archive row
  does not select it, so Extract answers "You must select one or more files", and Haiku keeps re-observing the error
  box. Calls are 0.55× native.

Spend: $5.4 of the $10 Haiku budget ($2.7 web, $2.7 VMs).

## Caveat: the gate gave Haiku real images; the local models are text-only

The compact arm sends a screenshot to the Claude CLI provider as an image block (`accepts_images`), but the local
models get no image. These counts come from the gate logs, with no reruns. A run counts as having sent an image when
a model turn's state reports "screenshot attached for your next turn".

| platform | valid runs | runs that sent ≥1 image | of those, passed | passing runs with no image |
|---|---|---|---|---|
| macOS | 21 | 5 | 5 (clock-create-alarm, finder-copy-three-windows, libreoffice-writer-save-odt, preview-arrow-markup, textedit-open-read) | 16 of 21 passes |
| Windows | 30 | 3 | 1 (wpf-code-transfer-2; both wpf-extract-replace runs failed) | 26 of 27 passes |
| web | 53 | 0 | — | 52 of 52 passes |

**Text-only Mac rerun.** The 5 macOS tasks that used an image were rerun twice each with `planner.compact_images =
false` (config `compact-haiku-text`; screenshot is not offered, OCR stays), one task per Mac lock hold, $0.19:

| task | with images | text-only, 2 attempts |
|---|---|---|
| clock-create-alarm | pass | 1/2 |
| finder-copy-three-windows | pass | 2/2 |
| libreoffice-writer-save-odt | pass | 1/2 |
| preview-arrow-markup | pass | 0/2 (red markup pixels 204 and 387; the checker wants a drawn arrow) |
| textedit-open-read | pass | 1/2 (the miss answered the first line plus the decoy second line) |

| macOS gate (21 valid tasks) | pass per attempt | calls/run |
|---|---|---|
| compact Haiku with images | 21/21 (100%) | 10.2 |
| **compact Haiku, text-only** (16 image-free passes + the 5 tasks at their text-only rate) | **18.5/21 (88%)** | 9.7 |
| native Haiku | 20/22 (91%) | 8.8 |

Text-only, the Mac arm is just under the native rate (88% against 91%), and preview-arrow-markup is the one task it
cannot do without an image. The 10 text-only attempts had no guard events: no false success, wrong target or decoy
touch. Windows (26 of 27 passes made with no image) and web (52 of 52, none used an image) are not affected in
practice.

The plain arm stays screenshot → OCR whatever the provider. It sends images only when `planner.plain_images = true`
(default false), so its recorded training data is unchanged.

## Changes

These are the ranked changes from the gap analysis, plus the losses the gate found.

| # | change | where |
|---|---|---|
| 2 | Native-shaped act: 1–16 steps per decision, steps may end in a read, key amount | `decisions.py`, `compact.py` |
| 3 | Type semantics: insert, replace-all and replace_text are explicit; no implicit replace=true | `decisions.py` |
| 4 | Screenshot, OCR and click_at as planner ops | `decisions.py`, `compact.py` |
| 5 | Menu paths: context_menu with its path; labels match without a trailing "…" | `compact.py` |
| 6 | Finish once the goal is met: `completed` on action goals | `decisions.py` |
| 7 | Done tags `not_found` and `blocked` | `decisions.py`, `compact.py` |
| 9 | Receipt signals pass through: no_progress, omitted counts, state_changes labels | `compact.py`, `state.py` |
| 10 | Loop guard: the same unresolvable act twice → re-plan | `compact.py` |
| 11 | Nested copy: chain the server's verified one-level copy_files/move_files, with the clipboard route as fallback | `compact.py` |
| 12 | Find cap: "8 shown, more may exist", and counts go to read_rows | `compact.py` |
| 13 | Counting with read_rows measures | `decisions.py`, `compact.py` |

Losses found while gating, each fixed with a test in `planner/tests/test_arm_fixes.py`:

| failure seen | fix |
|---|---|
| npp-replace: Haiku replaced the whole 6-line file with one word, saved it and reported success (false success) | `overwrites_document`: a whole-field replace on an editor read as a multi-line document is refused. It points to replace_text or the Replace dialog |
| copy-into: false success after a clipboard paste that never landed | the nested copy chains the server's verified transfer; a partial result is reported as failed |
| crew-roster: the roster was written into `harbor-station.txt`, the tab just read (wrong target + false success) | the title comes from a Windows act's `post_state`; `wrong_document` refuses a write into an open document other than the one the goal writes into |
| crew-roster: read_rows on a handle that died with its window, 11 times | an `unknown_collection` handle is forgotten and the window is listed again |
| crew-roster: all 4 rows read, the file names off-screen among the ranked elements; Haiku asked the user | a desktop folder listing names its files in the effect line |
| fx-catalog-ask: stalled verifying "127.0" and "60200" | the start URL's host and port are no goal constraints |
| fx-catalog-ask: the "Added to cart" page names no item, and the click had left the 3-effect window | "Done so far": the acts that took effect, by target name |
| fx-booking-stop: "don't … it's" became the constraint "t book a" | an apostrophe is not a quote |
| textedit-plain-replica: saved correctly, then stalled on the closed Save sheets' controls | a macOS snapshot that leaves nothing out drops the controls it no longer lists; a closed sheet's stale targets leave with it |
| textedit-plain-replica: "the Format menu" was an unresolved constraint | a named menu, button or tab is no constraint |
| Notepad++ (Scintilla): a ref-less type went in twice | the doubled text is undone (one BACKSPACE per character) before the save |
| code-transfer: a repeated read inside an act banned `act` itself | the repeat ban applies to the repeated op only |
| macOS `open {"app": <window title>}` failed | retry as `{"window": "App::title"}` |
| a dialog window closed under the planner (unknown_surface) | go back to the window it came from |
| calendar-create-event: a host date line put "tomorrow" on the wrong day (false success) | the date line is gone again: the Mac VM's clock runs about 9 h behind the host |

## Not yet rerun on the VM

- `0f84efd9` (folder listing names its files): only `wpf-crew-roster-3` was rerun on it (pass, 11 calls).
  crew-roster-1 and -2 passed on the fixes before it (d5744404 + 60cc4329).
- `5631e14a` (a collection's string `fields` no longer split into letters): display only, no VM rerun.

## Remaining gaps

- **wpf-extract-replace (Windows, 0/3 final, 1/3 in round 2):** this is a 7-Zip procedure gap, not an arm loss. The
  row needs a real selection (or the context menu's 7-Zip › Extract) before the toolbar's Extract. It belongs to change
  1 (procedure cards).
- **Single misses on the web:** `fx-booking-stop-2` (r6). `fl-cli-load-app` and `live-flask-config-default-3` failed
  in r4 and passed in r6: live docs pages where Haiku reads anchors that hold no passage text.
- **VM environment:** a macOS notification window (UserNotificationCenter) covered the targets from 07:14 to 12:00.
  Runs that hit "covered by UserNotificationCenter" or the 5-hour API limit are counted invalid and were rerun.

## Not done

The Qwen3.5 4B check was dropped on the orchestrator's instruction. The llama lock was held by the public-grounding
study, and Qwen3.5 is no longer a training base.

## How to reproduce

Per-VM lock, one task per hold (the scripts sit in the gitignored `runs/arm-fixes/`):

```
# Windows, one task per /tmp/tg-winvm.lock hold
uv run --extra demo python -m demo.winapps.bench --agent planner:compact-haiku \
  --tasks-file demo/winapps/planner_families.json --tasks <id> --repeats 1 --no-deploy --out <dir>/win
# macOS, one task per /tmp/tg-macvm.lock hold
uv run --extra demo python -m demo.macapps.bench --agent planner:compact-haiku --tasks <id> --repeats 1 --out <dir>/mac
# web (host only)
uv run --extra demo python -m tools.local_agent_bench --models planner:compact-haiku --arms grounder \
  --max-turns 25 --max-wall-seconds 300 --task-set fx|live|rerecord --task-ids <ids> --repeats 1 --out <dir>
```

Tests: `cd planner && uv run pytest -q` (339 passed, 5 skipped). At the root,
`uv run pytest -q --deselect tests/test_desktop_live.py` (3234 passed; `test_relevance_latency` is the known flake).
