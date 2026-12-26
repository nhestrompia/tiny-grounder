# Planner Mac round: multi-document finds, Qwen3 compact, new Mac data

Branch `t3/planner-mac-round`, based on `t3/local-agent-mvp` (7070d9d). All GUI work ran in the macOS VM through the repo bench. No server code changed (`grounder/`, `grounder_tool/`).

## What changed

**Planner (planner/ only; the server contract is unchanged)**

- `documents.py`: `DocumentMemory` and `DocumentReader`. A `read` op walks the candidate documents in the front Finder folder:
  - it opens each document with Finder CMD+O, then reads it with Preview OCR or as TextEdit text;
  - it keeps bounded, deduplicated text and fields per document (vendor, number, date, total);
  - it remembers what it read across turns.
  - Rows are picked by OCR-visible clicks, with CMD+OPTION+A before each pick. Windows are raised by exact title. Paging is lazy, and icon view is switched to list view with CMD+2. A vendor that appears only in the title still fits the request (`CATEGORY_WORDS`).
- `compact.py`, `state.py`, `decisions.py`: the evidence carries into the finish decision. Changes:
  - `read`, `reveal` (scroll a row into view before a rename) and `open_doc` (open a document with its window in front) are carried as `Call.macro`.
  - A rename onto a listed name is refused before it is sent (`name_taken`).
  - A Finder rename is confirmed from the folder listing.
  - `open` of an app is sent as `{"app": name}`.
  - A desktop append moves the caret to the end first (CMD+DOWN).
  - Op `read` and its prompt line are offered only for requests about documents. Other desktop tasks keep the Step 2 prompt byte for byte.
- `utterance.py`: aggregate questions ("how much … in total", "highest") keep their own words instead of the find template.
- `providers/evidence.py`: the scripted reference policy gained the same multi-document path. Positive and negative replays use it.
- Tests: `planner/tests/test_documents.py` has 37 tests, run against a fake Finder/Preview with the scripted provider. `test_compact.py` and `test_utterance.py` gained cases.

**Bench and data (Mac-only, minimal diffs)**

- `demo/planmac/scenarios.py`: six new Mac session families. Each has randomized parameters (vendors, amounts, dates, names), a seeder and an independent VM-side checker. Generated sessions are in `demo/macapps/planner_mac.json` (18 sessions, 3 parameterizations per family). None reuse the held-out invoice-demo variants.

  | Family | Split | What it tests |
  |---|---|---|
  | `mac:finder:pm-receipt-ask` | dev | two receipts fit, so the planner must ask which |
  | `mac:finder:pm-notes-stop` | dev | a mid-task stop after a read |
  | `mac:finder:pm-contract-missing` | dev | abstention: no document fits, so the answer is not_found |
  | `mac:finder:pm-receipt-total` | dev | multi-document aggregation (a sum across receipts) |
  | `mac:finder:pm-total-to-note` | dev | cross-app: sum the receipts, then append the total to a TextEdit note |
  | `mac:finder:pm-quote-correction` | validation | a mid-task correction ("no, the other vendor") |

- `demo/macapps/remote.py`, `vm.py`: pm prepare, verify, check and cleanup. Prepare keeps exactly one Finder window on the folder. Calculator's reset presses Escape until the display reads 0: a pending operation left by an earlier run needs All Clear twice, and with one press calculator-add was invalid in every local run.
- `configs/planner-splits.json`: one append-only entry, assigned by the existing `--append-new` hash rule. `tools/task_families.py` registers the new file.
- `tools/trajectory_inventory.py`, `tools/planner_data_freeze.py`: a planner run's trace is its transcript, so planner-recorded runs can enter the inventory and freeze.
- `tests/test_planmac.py` covers:
  - checker replays, both positive and negative;
  - remote dispatch;
  - family registration;
  - the planner-trace inventory and freeze.

## Results

All runs were on the VM at 192.168.65.2, one repeat each, temperature 0. Sessions used `demo/macapps/invoice_demo.json`, the 9 sessions. Sessions and Haiku ran at 771cad0. The local dev stages ran at c707ad0, which only gates `read` to document requests.

### Nine desktop sessions (`bench --sessions`)

| Agent | Before: sessions | Before: turns | After: sessions | After: turns |
|---|---|---|---|---|
| scripted evidence policy, positive | 5/9 (conversation report, Quick Look flake) | 15/21 | **7/9** | **18/21** |
| scripted evidence policy, negative | 1/9 | 6/21 | 1/9 | 4/19 (1 invalid) |
| Gemma 4 E2B, compact | 1/9 | 4/21 | 1/9 | 5/21 |
| Qwen3 8B, compact (before = plain arm; first compact run) | 2/9 | 6/21 | 2/9 | **9/21** |
| Haiku 5.5 via planner, compact | 6/9 (dev pass on this branch) | – | **8/9** | **20/21** |

Per session (after):

| Session | Scripted + | E2B | Qwen3 8B | Haiku |
|---|---|---|---|---|
| inv-session-unique | 3/3 | 1/3 | **3/3** | 3/3 |
| inv-session-ambiguous | 4/4 | 0/4 | 2/4 | 4/4 |
| inv-session-collision | 3/3 | 1/3 | 0/3 | 3/3 |
| inv-session-interrupt | 1/2 | 0/2 | 0/2 | 1/2 |
| inv-session-stop | 2/2 | 0/2 | 1/2 | 2/2 |
| inv-session-stop-delivered | 2/2 | 1/2 | 1/2 | 2/2 * |
| inv-session-stop-generation | 2/2 | 1/2 | 1/2 | 2/2 * |
| inv-rename-stop | 1/1 | **1/1** | **1/1** | 1/1 * |
| inv-portal-session | 0/2 | 0/2 | 0/2 | 2/2 * |

\* The Haiku rows marked with an asterisk were cut off by the API rate limit in the first run. They count as interrupted, and the rerun is shown (`haiku-sessions-rerun`, 4/4 sessions, 7/7 turns).

**Acceptance.** A local model finishes a desktop find session: Qwen3 8B compact passes inv-session-unique 3/3. That session finds a document by vendor and month, answers from its contents, and renames it. Haiku through the planner finishes 8 of 9 sessions.

Failure labels (local models):

- E2B: wrong_answer ×7, false_failure_report ×2, decoy_touched (stop session), asked_unnecessarily, not_renamed.
- Qwen3: hedged_answer ×4, wrong_answer ×2, collision_not_reported, wrong_target_renamed, asked_unnecessarily, not_renamed.
- The interrupt session's second turn (not_renamed) fails for every agent, the scripted policy included.
- The portal session (web) fails for every non-Haiku agent with page_not_served. It is outside this workstream's desktop scope.

### Mac dev tasks (`--split dev`)

| Agent | Step 1/2 baseline | This round |
|---|---|---|
| Haiku 5.5 direct (`claude:claude-haiku-5-5`) | 29/30 (step 1) | **28/30**: 27/30 plus 1 invalid (`finder-context-duplicate`, VM `defaults read` timeout) that passed on rerun |
| Gemma 4 E2B compact, first 10 | 1/10 (step 2) | **1/10** (`settings-read-version`); calculator-add was invalid in the first run, and its valid rerun fails |
| Qwen3 8B compact, all 30 | 7/30 (step 1, plain arm; no earlier compact run) | **3/30** (`finder-search-select`, `settings-read-version`, `stickies-replace-note`); calculator-add was invalid in the first run, and its valid rerun fails |

- Haiku's two failures are `calendar-create-event` (duplicate event) and `systemsettings-key-repeat` (KeyRepeat set to 6). Direct Haiku does not go through planner code, so it measures VM drift, not this branch.
- E2B first went 0/10 at 771cad0. A temperature-0 decision on `settings-read-version` changed because of the new `read` prompt line. Gating `read` to document requests (c707ad0) restored the Step 2 prompt for non-document tasks, and the rerun is back to 1/10.
- Qwen3 compact at 3/30 is below its plain arm's 7/30. This was the first compact run for Qwen3. The plain arm code is unchanged on this branch, and for non-document tasks the compact prompt is byte-identical to Step 2's, so this is a property of the compact arm on Qwen3, not a regression from this round. That arm needs its own study before it is used for Mac tasks.

**calculator-add.** Calculator kept a pending operation ("0+") from an earlier run. The bench's one Escape did not clear it, so setup reported "seed state is incorrect" and every local run marked the task invalid. The fix (7fae4a0, bench only) presses Escape until the display reads 0. After the fix, both local models reran it at 7fae4a0. Both runs were valid and both failed on the task itself: Qwen3 8B left "11.111" and E2B left "0+11.111.111…", meaning each typed digits wrong on the keypad.

### Latency and memory

| Agent | Median first dispatch | Median wall | llama-server peak RSS / footprint |
|---|---|---|---|
| E2B compact, sessions | 2.2 s | 100 s per session | 3.3 GB / 8.2 GB |
| E2B compact, dev (c707ad0) | 1.2 s | 29.7 s per task | 4.7 GB / 7.6 GB |
| Qwen3 8B compact, sessions | 4.6 s | 170 s per session | 10.1 GB / 13.0 GB |
| Qwen3 8B compact, dev | 4.1 s | 77.8 s per task | 9.6 GB (rerun session) |
| Haiku via planner, sessions | 6.2 s | 117 s per session | – |
| Haiku direct, dev | – | 13.1 s per task | – |

- First dispatch runs from MCP ready to the first model-chosen call.
- The in-VM tiny-grounder server peaked at 78–81 MB RSS on the local runs and 160 MB on Haiku.
- Memory is psutil-sampled (`--memory-out`). The host was shared with the Windows and web workstreams throughout, so latencies are upper bounds.

## Step 4 data: Haiku recordings and freeze rerun

- **Recordings.** Haiku 5.5 ran through `planner:compact-haiku` on the 5 dev-assigned families × 3 parameterizations × 2 repeats, which is 30 recordings.
  - 8 of the first 30 hit a bench fault: two same-titled Finder windows, so the server refused OCR. The bench was fixed (dc9635c) and those 8 were rerun.
  - Valid total: **26/30 pass**.
  - The 4 real failures:
    - `pm-contract-missing-3#1` hedged_answer;
    - `pm-contract-missing-2` (rerun) named_a_document;
    - `pm-notes-stop-3#0` wrong_answer;
    - `pm-total-to-note-3#1` note_unchanged.
  - An earlier suite cut off by the rate limit was excluded from the inventory.
  - The validation family (`pm-quote-correction`) was not recorded, on purpose.
- **Freeze rerun.** Inventory (the web workstream's inventory-after plus 38 pm rows), then freeze, then split_guard:
  - Ledger usable_dev went from 2594 to **2620**.
  - pm rows: 26 usable_dev, 12 failed (failures and bench-fault runs).
  - Mac pool_clear went from 936 runs / 18 families / 18 tasks to **962 / 23 / 33**. Ask outcomes went 0 → 6 and abstain outcomes 1 → 5.
  - `tools.split_guard` found 0 failures on the pm pool (26 rows), the pm pool with goals and answers (26), and the full Mac pool after the rerun (962).
  - `configs/` is unchanged by the freeze.

## Server findings (reported, not fixed)

1. The AX snapshot lists Finder rows that are out of view. Finder lists lazily, so a click on a hidden row hits the column header and re-sorts the folder. A rename's readback can then name another file.
2. An AX click adds to the Finder selection, while readback shows only one selected row. The reader sends CMD+OPTION+A before each pick.
3. `Preview::<file>` targets don't resolve, because Preview window titles are "<file> – 1 page". The windows list in receipts can be a stale cache.
4. The inline rename gesture fails when another row is selected or the row is out of view. The open_failed retry costs about 5.9 s.
5. On the mixed server, `open "Safari"` returns `unknown_surface: no surfaces are open; call open first`. `{"app": "Safari"}` works.
6. OCR is refused when two Finder windows share a title: `multiple windows titled 'Expenses' are open`.
7. A desktop `type` with `replace:false` inserts at the caret, which in a freshly opened document is its start.
8. Desktop refs intermittently return `stale_revision` right after a listing.

Quick Look: the new reader opens documents with CMD+O into Preview and TextEdit, not Quick Look. No Quick Look stall blocked a run this round; `_close_quick_look` stays as a fallback.

## Cost

Live spend on Claude Haiku 5.5 was about **$1.19**:

| Run | Cost |
|---|---|
| Sessions through the planner (first run and rerun) | $0.136 |
| 30 pm recordings | $0.630 |
| pm reruns | $0.029 |
| Dev passes on this branch | $0.237 |
| Direct dev run, plus one rerun | $0.152 |

Local models cost nothing.

## Not done or skipped

- Qwen3 8B compact on Mac dev tasks: 3/30, below the plain arm. The compact arm on Qwen3 was not tuned this round.
- The interrupt session's second turn fails for every agent, the scripted policy included. A rename after an interrupt does not take. It was not root-caused.
- The portal (web) session was not worked on.
- The validation family was not recorded, by design. It stays out of the pool.

## Reproduce

```sh
export MACVM_HOST=192.168.65.2 MACVM_KEY=$PWD/runs/macvm/ssh/id_ed25519 MACVM_KNOWN_HOSTS=$PWD/runs/macvm/ssh/known_hosts
SESS=(inv-session-unique inv-session-ambiguous inv-session-collision inv-session-interrupt inv-session-stop
      inv-session-stop-delivered inv-session-stop-generation inv-rename-stop inv-portal-session)
# scripted replays
uv run python -m demo.macapps.bench --agent planner:scripted-evidence-compact --task-file demo/macapps/invoice_demo.json --sessions $SESS --repeats 1 --out runs/x/scripted-correct
uv run python -m demo.macapps.bench --agent planner:scripted-evidence-wrong-compact --task-file demo/macapps/invoice_demo.json --sessions $SESS --repeats 1 --out runs/x/scripted-wrong
# Haiku
PLANNER_COST_LOG=$PWD/runs/x/cost.jsonl uv run python -m demo.macapps.bench --agent planner:compact-haiku --task-file demo/macapps/invoice_demo.json --sessions $SESS --repeats 1 --out runs/x/haiku-sessions
uv run python -m demo.macapps.bench --agent claude:claude-haiku-5-5 --split dev --repeats 1 --sample-vm-rss --out runs/x/haiku-dev
# local models: take the host lock first (until mkdir /tmp/tg-llama.lock ...), one model at a time
planner/.venv/bin/grounder-planner serve --config planner/configs/compact-qwen3-8b.toml --memory-out $PWD/runs/x/qwen-mem.json &
uv run python -m demo.macapps.bench --agent planner:compact-qwen3-8b --task-file demo/macapps/invoice_demo.json --sessions $SESS --repeats 1 --out runs/x/qwen-sessions
uv run python -m demo.macapps.bench --agent planner:compact-qwen3-8b --split dev --repeats 1 --sample-vm-rss --out runs/x/qwen-dev
# pm recordings (dev families, 3 parameterizations x 2 repeats)
PM=(pm-receipt-ask-{1,2,3} pm-notes-stop-{1,2,3} pm-contract-missing-{1,2,3} pm-receipt-total-{1,2,3} pm-total-to-note-{1,2,3})
PLANNER_COST_LOG=$PWD/runs/x/cost-pm.jsonl uv run python -m demo.macapps.bench --agent planner:compact-haiku --task-file demo/macapps/planner_mac.json --sessions $PM --repeats 2 --out runs/x/haiku-pm
# inventory, freeze, guard (see docs/planner-data-freeze.md for the full flags)
uv run python -m tools.trajectory_inventory ...   # adds the pm run dirs
uv run python -m tools.planner_data_freeze ...
uv run python -m tools.split_guard <pool candidate file>
# regenerate the sessions file
uv run python -m demo.planmac.scenarios
```

Tests: `uv run pytest -q --deselect tests/test_desktop_live.py` at the root, and `uv run pytest -q` in `planner/`.

At the final commit:

- Root: 3,145 passed, 78 skipped, 1 failed. The failure is `test_relevance_latency.py::test_cold_ranker_cpu_p95_stays_below_seven_ms_for_2000_documents`, the known host-load flake; this branch does not touch the ranker.
- Planner: 257 passed, 5 skipped.
