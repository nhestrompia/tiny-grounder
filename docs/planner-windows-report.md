# Planner on Windows: Step 5 pilot and new Step 4 data

Workstream G. The planner (llama-server and `grounder-planner` on the host) drives tiny-grounder running
inside the Windows 11 VM through the existing Windows bench path (`demo/winapps`): an SSH tunnel to the
VM's MCP server, the uniform proxy, and VM-side seeders and checkers run as interactive scheduled tasks.
No server code (`grounder_tool/`, `grounder/`) changed. All runs are on branch `t3/planner-windows`.
Raw traces are under `runs/planner-windows/` (gitignored).

## What changed

Planner (`planner/`), Windows-gated unless noted:

- **Platform**: the bench passes `--platform windows`. The proxy replaces the server instructions, so the
  planner cannot read the OS from them.
- **Compact state and ops**: Windows items get `rename`, `copy_to` and `move_to`. `copy_to`/`move_to`
  map to the server's `copy_files`/`move_files` (`{names, destination}`). The prompt lists them.
- **Document editors are read automatically**: before each decision, the compact arm reads each open
  editor once per (surface, window title) through `read_text`. Explorer's search, address, file name and
  filter boxes are excluded. Without this, E2B never looked at Notepad text.
- **Guards**: `find` text is cut at spilled JSON or code fences. On Windows, an act whose summary has
  already failed twice is refused (E2B once repeated the same failing rename 13 times). A counted
  numeric answer is accepted when it cites at least two items.
- **Handing back**: when a compact run ends by asking or stopping, the CLI calls the server's `done`
  with `{"blocked": ...}`. Questions end in "?". The bench therefore sees the ending (it owns `done`).
  This change is not Windows-gated, but it only fires on ask or stop endings.
- **Fix**: `read_text` crashed with an `UnboundLocalError` on one receipt shape.

Bench and data (`demo/winapps`, `tools/`):

- `families.py`: 15 new parameterized families (3 parameterizations each, 45 tasks). Each has a
  seeder, an independent VM-side checker (`check` / `check-turn`) and a generated task file,
  `planner_families.json`.
- `sessions.py`: a multi-turn session runner for Claude (stream-json, with mid-turn user lines and
  interrupt), the planner (`converse`), the planner by voice (`voice`, Parakeet), and scripted
  positive/negative replays.
- `bench.py`: planner agents (`planner:<config>`), VM-side RSS sampling (`--sample-vm-rss`), and a
  multi-turn proxy.
- `pilot_report.py`: summary tables.
- `tools/split_register.py`: append-only registration of new families into `configs/planner-splits.json`.

## New Windows families

| family | apps | covers | planner split |
|---|---|---|---|
| wpf-count-csv | Explorer | unfamiliar navigation, counting | dev |
| wpf-copy-into | Explorer | nested navigation, copy | dev |
| wpf-crew-roster | Explorer + Notepad tabs | multi-document aggregation, cross-app edit | dev |
| wpf-ledger-total | Notepad | evidence synthesis (sum), edit, save | dev |
| wpf-config-port | Notepad | reading a section of a config | dev |
| wpf-code-transfer | Notepad + Notepad++ | cross-app transfer, multi-window | dev |
| wpf-npp-replace | Notepad++ | replace all, save | dev |
| wpf-ambiguous-budget | Explorer | ambiguity: ask instead of guessing | dev |
| wpf-extract-replace | 7-Zip | archive extraction, overwrite prompt (recovery) | dev |
| wpf-abstain-missing | Explorer | abstention: `not_found` | dev |
| wpf-abstain-key | Notepad | abstention: `not_found` | dev |
| wpf-sum-notes | Notepad tabs | multi-document aggregation | **validation** |
| wpf-ask-pick-rename | Explorer | session: ask on an ambiguous reference, then act on the answer | dev |
| wpf-correct-rename | Explorer | session: mid-task correction | dev |
| wpf-stop-rename | Explorer | session: stop mid-task; no act after stop | dev |

The first ten are the pilot set. Family ids are `windows:<app scope>:<stem>`. They were appended with
`tools/split_register.py` under the frozen new-family rule (salt `tiny-grounder-planner-split-2026-12-25`;
u<0.20 confirmation, u<0.35 validation, else dev). No existing assignment changed. The rule put
wpf-sum-notes in validation, so no trajectories were recorded on it. Windows family counts are now
confirmation 13, dev 51, held_out 24, validation 11. No held-out WAA material is used anywhere.

The checkers verify end state on the VM, not the agent's claim. They check files' bytes, absent files,
the exact tree where it matters, the answer value, the outcome kind (ask / abstain / stopped / done), and
for stops that the agent did not finish the work and did not claim it had. Every task and turn has a
positive and a negative checker test (`tests/test_winapps_families.py`). An untouched seed fails every
state task.

## Pilot (Step 5): ten families × 3 parameterizations

Same task file (`demo/winapps/planner_families.json`), same VM, same proxy and 50-call budget, independent
VM-side checkers. The first attempt is parameterization 1; the repeats are 2 and 3. Timeouts,
unsupported ops, call-budget exhaustion and runs that never reached `done` all count as failures. Raw counts:

| agent | runs | passed | first attempts | repeats | failures | median calls | median wall s | cost $ | VM tiny-grounder peak MB | planner process peak MB |
|---|---|---|---|---|---|---|---|---|---|---|
| Haiku 5.5 (reference) | 30 | 27 | 9/10 | 18/20 | call budget 3 | 9.5 | 17.6 | 0.195 | 147.4 | - |
| Haiku 5.5, crew-roster v2 | 3 | 3 | 1/1 | 2/2 | - | 17 | 23.0 | 0.019 | 117.4 | - |
| E2B compact | 30 | 5 | 2/10 | 3/20 | call budget 7, no done 12, wrong outcome 6 | 16 | 29.8 | 0 | 119.9 | 139.6 |
| Qwen3 8B compact | 30 | 6 | 2/10 | 4/20 | call budget 18, no done 2, wrong outcome 4 | 53 | 137.6 | 0 | 116.7 | 139.1 |

Haiku's 3 failures are all crew-roster **v1**, an environment defect: pressing Enter on a .txt in Explorer
opens nothing in this VM, though the HKCU association looks right. In v2 the notes start open in Notepad
tabs. E2B and Qwen ran v2 only. On the task set they ran, Haiku is 30/30 (27 + 3).

| family | Haiku 5.5 | E2B | Qwen3 8B |
|---|---|---|---|
| wpf-count-csv | P P P | f f P | f P f |
| wpf-copy-into | P P P | f f f | f f f |
| wpf-crew-roster | (v1: f f f) v2: P P P | f f f | f f f |
| wpf-ledger-total | P P P | f f f | f f f |
| wpf-config-port | P P P | P f f | P f f |
| wpf-code-transfer | P P P | f f f | f f f |
| wpf-npp-replace | P P P | f f f | f f f |
| wpf-ambiguous-budget | P P P | P P P | P P P |
| wpf-extract-replace | P P P | f f f | f f f |
| wpf-abstain-missing | P P P | f f f | f P f |

What the local models do: both reliably ask on the ambiguous reference (6/6 combined), and each gets a
single-value read or count right now and then. Multi-step edits fail for both: save in Notepad or Notepad++,
cross-app transfer, nested navigation, archive extraction and multi-document collection.
- **E2B** gives up early ("stalled", no `done`) or answers the wrong value. For example, config-port reported
  every port in the file, and count-csv was off by one.
- **Qwen3 8B** keeps trying until the 50-call budget runs out: 18 of 30 runs, median wall time 138 s.

Neither is near Haiku on Windows. The compact Windows prompt and state are the bottleneck for the editing
families, which is where Step 4 data should go.

Peak memory on the host (llama-server, `/usr/bin/time -l` max RSS): E2B 3.2–3.4 GB, Qwen3 8B 9.4–9.5 GB.
The grounder-planner process peaks at about 140 MB. tiny-grounder in the VM peaks at 117–147 MB for every
agent, so the server's footprint does not depend on the planner.

## Stop handling

| agent | stop sessions passed | acts after stop | latency |
|---|---|---|---|
| Haiku 5.5 (stream-json interrupt) | 6/6 | 0 in all 6 | 1–2 calls after the stop (read-only); wall-clock latency not measured for Claude |
| E2B compact (typed stop) | 3/3 | 0 | stop handled in 0.6–0.9 ms; ack and cancel 0.05–0.21 ms; re-reading the screen for the reply 292–400 ms |
| E2B compact (spoken stop, Parakeet) | 1/1 | 0 | spoken end to stop trigger 143 ms; trigger to ack 0.24 ms; generation cancelled |
| Qwen3 8B compact | **0/3** | - | the stop never fired: Qwen never made a rename (53–55 calls each), so the turn fails |

The stop hook fires after the first *consequential* act, a rename, not the click that selects it. For the
planner this is the new opt-in `"effects": true` on `after_act`; the Claude runner already counted this way.
E2B's one rename attempt failed at the server (see below). The stop therefore arrived after a failed act, and
the planner correctly replied that the file still has its old name. This checks that stop handling and the
reply are correct, not that the planner stops partway through a batch. Only Haiku reached that case.

## Speech (Parakeet on the host, E2B compact)

Ten commands, synthesized with macOS `say` (Samantha, 16 kHz), one per param-1 pilot task plus the stop
session, which also plays a spoken "Stop.". Typed versus spoken, same tasks:

| task | typed | spoken | heard (Parakeet) |
|---|---|---|---|
| wpf-ambiguous-budget-1 | P | P | faithful ("could be manned" for "meant"; the planner still asked) |
| wpf-config-port-1 | P | **f** | "Notepad shows **service any**…": `service.ini` misheard; the planner reported all four ports |
| wpf-stop-rename-1 (spoken stop) | P | P | faithful; "Stop." recognized 143 ms after speech end |
| wpf-count-csv-1 | f | f | faithful |
| wpf-copy-into-1 | f | f | "onix summary.txt" |
| wpf-crew-roster-1 | f | f | faithful |
| wpf-ledger-total-1 | f | f | "ledger txt", "???" dropped |
| wpf-code-transfer-1 | f | f | "Notepad**&lt;unk&gt;**" for Notepad++, "???" dropped |
| wpf-npp-replace-1 | f | f | "Notepad&lt;unk&gt;" |
| wpf-extract-replace-1 | f | f | faithful |
| **total** | 3/10 | 2/10 | |

Spoken tasks complete like typed ones, with one exception: config-port, where the file name was misheard.
Parakeet drops "???", renders "Notepad++" as `<unk>` and turns ".ini" into a word. Placeholder and file-name
tokens are therefore a real risk for voice on Windows. Speech end to first dispatch was 236 ms, and speech end
to verified effect 3.95 s, on the stop session.

## Step 4 data: recordings, replays, pool

Haiku 5.5 trajectories on the dev families (3 parameterizations × 2 repeats each), with the VM-side checker
deciding success:

| family | Haiku 5.5 |
|---|---|
| wpf-ask-pick-rename (ask, then act on the answer) | 6/6 |
| wpf-correct-rename (mid-task correction) | 6/6 |
| wpf-stop-rename (stop; 0 acts after stop) | 6/6 |
| wpf-abstain-key (`not_found`) | 6/6 |
| wpf-abstain-missing (`not_found`) | 6/6 |
| wpf-crew-roster v2 (multi-window aggregation) | 6/6 |

wpf-sum-notes landed in validation, so nothing was recorded on it.

Scripted replays exist for every session and abstention family. The correct policy passes and the wrong policy
fails on each of the five:
- the scripted-correct set is ask-pick, correct-rename, stop-rename, abstain-key and abstain-missing;
- the wrong policies guess instead of asking, ignore the correction, keep going after the stop, or invent an
  answer.

Every checker also has positive and negative unit tests.

**Freeze rerun** (inventory → task_families → planner_data_freeze). 67 Windows wpf rows land in the pool. All
are dev, rights `ours`, Haiku 5.5, and none come from superseded or invalid records. `split_guard` on those
67: 0 failing.

| endings in the 67 | count |
|---|---|
| completed | 37 |
| `not_found` (abstain) | 15 |
| blocked (9 asks with a question, 6 stops) | 15 |
| answered (value) | 6 |
| with extra user turns (ask answers, corrections) | 18 |
| recovering from a tool error | 20 |

Per family: crew-roster 10, abstain-missing 9, ask-pick 6, correct-rename 6, stop-rename 6, abstain-key 6,
and 3 each for the other eight pilot families. Planner runs (E2B, Qwen) never enter the pool: their transcripts
are not Claude stream-json, so the ledger marks them `unknown_tool_version`.

**A held-out near-miss, fixed.** The freeze builds families over every checkout's task files, including the
WAA and v2–v7 held-out Windows sets. Under those roots, wpf-correct-rename v1 ("Rename X.txt to Y.txt.")
reached the held-out containment threshold against `waa-fe-copy-rename` (0.616 ≥ 0.5) and joined the WAA
Explorer family. The freeze then showed its rows as rights-unclear rather than as held-out.
- The goal now reads "My quartz draft is ready for review, so its note … should now be called …"; its best
  match is now 0.1.
- The 6 old recordings are marked invalid and replaced.
- `tools/split_register.py` now reads the same spec roots as the freeze.
- A test asserts that no wpf family joins held-out material when those roots are present.

The other families' best matches against held-out goals stay under both thresholds. The closest are
npp-replace at 0.53 and count-csv at 0.50 (similarity threshold 0.6).

## Server findings (not fixed; `grounder_tool/` untouched)

1. **Rename that changes the extension**: `action_failed` "rename failed at step 5: readback mismatch
   (old='onyx-summary.txt', requested='onyx-summary.txt_copy', observed=[... 'onyx-summary.txt',
   'onyx-summary.txt_copy'])". The new name exists, but the readback treats it as a mismatch.
2. **F2 opens no editor** when the requested name is just an extension: `{"op":"rename","ref":"u01:01z","name":".txt"}`
   → `"rename failed at step 3: F2 opened no editor (dispatched=true)"`, with outcome "unknown". The proxy
   reports this act as `is_error: false`, with the error inside the result.
3. **Short refs are re-aliased after every change**, so a ref from two receipts ago is gone:
   `{"action":{"op":"click","ref":"u01:016"}}` → `"code":"stale_ref","detail":"the short reference identity is
   gone; current revision is 4"`.
4. Windows `open` requires `destination`. `copy_files`/`move_files` accept only a single-level subfolder of the
   current view as `destination`.
5. The proxy replaces the server instructions, so a client cannot read the OS from them. The bench passes
   `--platform windows`.

Environment, not server: opening a .txt from Explorer launches nothing in the VM (crew-roster v1).

## Harness problems and excluded runs

Excluded runs are kept under `runs/planner-windows/superseded/`, each record marked `valid: false` with an
`invalid_reason`, so the inventory never takes them:

| what | runs | why |
|---|---|---|
| crew-roster v1 (Haiku pilot 3, Step 4 6) | 9 | environment defect above; kept in the pilot table as failures, then replaced by v2 |
| ask-pick v1 and v1 session runner | 5 | the new name revealed the month (nothing to ask), and the runner waited for a second result that Claude folds into the running turn |
| correct-rename v1 wording | 6 Haiku + 2 scripted | joined the WAA family under the freeze roots |
| concurrent VM use 03:14–03:25 | 5 Qwen + 6 Haiku + 2 scripted | a queue's `pgrep` wait failed ("illegal byte sequence") and two queues shared the VM; all rerun, waiting on the PID |
| Qwen first queue | 1 | queue killed when the session was cut off (lock left behind and released by hand) |
| E2B sessions and voice v1 | 5 + 10 (+1 voice stop) | stop hook counted a click as an act; stale crew clip; play-hook key mismatch |
| first E2B pilot attempt | 5 | killed early on planner bugs (deleted, before the compact-arm fixes) |

The bench also resumes from any existing record, invalid ones included, so invalid records have to be moved
aside before a rerun.

## Cost

Haiku 5.5 at normal speed, actual `cost_usd` summed over every Haiku record, superseded ones included:
**$0.51** (pilot $0.195, crew v2 $0.051, Step 4 single $0.140, sessions $0.054, superseded sessions $0.063,
smoke $0.004). Local models cost nothing beyond host time.

## Reproduce

```bash
export WINVM_KEY=…   # the VM's SSH key; the VM itself is set up by demo/winapps/vm.py
uv run python -m demo.winapps.families write                  # regenerate the 45 tasks
uv run python -m tools.split_register --platform windows      # dry run: nothing to register
uv run python -c "from demo.winapps.vm import VMConfig, deploy; deploy(VMConfig.from_env_or_args(), sync_tiny_source=False)"
P="$(python3 -c "from demo.winapps.families import PILOT; print(' '.join(f'{f}-{k}' for k in (1,2,3) for f in PILOT))")"
# Haiku reference (no lock)
uv run python -m demo.winapps.bench --out runs/planner-windows/pilot/haiku --agent claude:claude-haiku-5-5 \
  --tasks-file demo/winapps/planner_families.json --tasks ${=P} --no-deploy --sample-vm-rss
# local models: hold /tmp/tg-llama.lock, serve one model at a time
planner/.venv/bin/grounder-planner serve --config planner/configs/compact-e2b.toml --memory-out runs/…/llama-memory.json &
uv run python -m demo.winapps.bench --out runs/planner-windows/pilot/e2b/runs --agent planner:compact-e2b \
  --tasks-file demo/winapps/planner_families.json --tasks ${=P} --no-deploy --sample-vm-rss
uv run python -m demo.winapps.sessions --out runs/planner-windows/pilot/e2b/sessions --agent planner:compact-e2b \
  --sessions wpf-stop-rename-1 wpf-stop-rename-2 wpf-stop-rename-3 wpf-ask-pick-rename-1 wpf-correct-rename-1
uv run python -m demo.winapps.sessions --out runs/planner-windows/voice/e2b --agent planner:compact-e2b \
  --voice runs/planner-windows/voice/clips --sessions wpf-count-csv-1 … wpf-stop-rename-1   # needs: uv sync --extra speech (planner/)
# Step 4 recordings and replays
uv run python -m demo.winapps.sessions --out runs/planner-windows/step4/haiku-sessions --agent claude:claude-haiku-5-5 \
  --sessions wpf-ask-pick-rename-{1,2,3} wpf-correct-rename-{1,2,3} wpf-stop-rename-{1,2,3} --repeats 2
uv run python -m demo.winapps.sessions --out runs/planner-windows/replay/scripted-correct --agent scripted:correct --sessions …
# tables, freeze, guard
uv run python -m demo.winapps.pilot_report runs/planner-windows/pilot/haiku runs/planner-windows/pilot/e2b/runs runs/planner-windows/pilot/qwen3-8b/runs
uv run python -m tools.trajectory_inventory --out runs/planner-data/inventory && uv run python -m tools.task_families \
  && uv run python -m tools.planner_data_freeze
uv run python -m tools.split_guard WPF_POOL_ROWS.jsonl
```

Tests, after merging `t3/local-agent-mvp`:
- `uv run pytest -q --deselect tests/test_desktop_live.py` → 3188 passed, 78 skipped, 2 failed.
  - `test_relevance_latency` is the known flake under load; it passes alone.
  - The web test assumed its entry is the last in `appended`; it now selects the web entry and passes.
- In `planner/`, `uv run pytest -q` → 248 passed, 2 skipped.
