# Planner conversation report (Step 3: multi-turn, stop, correction, focus, voice)

Branch `t3/planner-conversation`, based on `t3/local-agent-mvp` (PR #36 speech tuning and PR #37 compact arm merged in).
This step turns the single-goal planner into a conversation: several utterances over one persistent MCP client, with
corrections, references, a stop key or spoken stop, focus changes and a confirmation gate. It also adds the session
runner (`bench.py --sessions`), the browser-to-document session and the voice path.

## What was built

| Piece | Where | Notes |
|---|---|---|
| Deterministic utterance parsing and constraint merge | `planner/src/grounder_planner/utterance.py` | Kinds: stop, yes, no, correction, command, fragment. Corrections keep carried constraints ("Actually, the one from November" keeps "hosting" and drops "latest"). A command that names its own selection resets the selection. |
| Conversation | `planner/src/grounder_planner/conversation.py` | Goal history, references (`it` = the file found or renamed earlier), delivered actions, `GatedClient` (stop gate, confirmation gate, name check, focus guard), `GoalWriter` (the model only rewrites goal text; a rewrite is rejected if it drops a required term or brings back a dropped order or month). Runs either planner arm (`arm="plain"` or `"compact"`). |
| Stop hooks in `session.py` | `planner/src/grounder_planner/session.py` | Only the allowed backwards-compatible hook: optional `gate.should_stop()` checked before every model turn and every dispatch, and an optional `cancel` event passed to the provider. |
| Stop hooks in the compact arm | `planner/src/grounder_planner/compact.py` | `CompactSession(gate=, cancel=)` passes both to `PlannerSession`; the gate is checked before every model decision and before every dispatch (including the arm's own observations), and a cancelled generation ends the run as `stopped`. A compact `ask` decision (`SessionResult.handback`) becomes the conversation's clarifying question, so the next utterance answers it; a compact `stop` decision is reported as blocked. |
| Cancellable generation | `planner/src/grounder_planner/providers/llamacpp.py` | `chat(..., cancel=event)` posts on a worker thread and closes the socket on cancel (merged with PR #37's `response_format`). llama-server logs `stop: cancel task`. |
| Session runner | `planner/src/grounder_planner/converse.py`, `grounder-planner converse` | Timing hooks: `after_tool_calls`, `after_act`, `during_generation`, `activate_app`, `say`, `stop`; per-turn harness checks; stop-acknowledgement records. `--arm` and `--result-chars` overrides. |
| Voice | `planner/src/grounder_planner/voice.py`, `grounder-planner voice` | Clips go through Parakeet on the host or Apple streaming in the VM, then entity resolution (PR #36 `resolve_entities` against the file names the conversation has seen, with new-name protection), then the conversation, then spoken replies (`say`, a file per reply, or off). The `play` hook transcribes a stop clip while a turn runs. `configure_realtime()` is called. |
| Scripted policies | `planner/src/grounder_planner/scripted.py` | `scripted:correct` reads every PDF (Finder → Quick Look → Open with Preview → OCR), keeps what it read across turns, asks when two invoices fit, refuses a collision, and on the portal reads the detail page's total. `scripted:wrong` trusts file names, never asks, renames over collisions and reports the list amount. |
| Bench glue | `demo/macapps/bench.py --sessions`, `proxy.py --multi-turn/--allow-url`, `remote.py prepare-session/check-turn/activate`, `session_hooks.py` | `inv-rename-stop` is available (runner `session`). `inv-portal-session` serves the portal inside the VM and opens the note in TextEdit. Runs refuse to start while another bench, gate script or Apple speech bench uses the VM, and a run that overlapped one is marked invalid. Scripted agents get a 400-call budget per turn. |

Two scripted modules now exist side by side. `grounder_planner/scripted.py` (this step) holds the conversation policies, selected with `--agent scripted:<policy>`. `grounder_planner/providers/scripted.py` (PR #37) is the Step 2 scripted provider, which stands in for a model on either planner interface. They share no code, and neither imports the other.

## Tests

* `cd planner && uv run pytest`: 219 passed, 2 skipped. Covered: constraint carry-over, reference resolution,
  correction invalidation, stop before dispatch, stop during generation (the cancelled request returns in
  milliseconds), stop after delivery (re-observed, honest report), the confirmation hold and decline, name-mismatch
  blocking, focus-change re-observation, goal-rewrite rejection, the session runner's hooks and turn checks, voice
  entity resolution, the scripted policies against canned Finder/Quick Look/Preview and portal receipts, and for the
  compact arm: gate stop before dispatch, gate stop before the next decision, cancel of an in-flight decision, the
  `ask` handback as the clarifying turn (answered by "the one dated later in the month"), and a conversation stop
  before the compact arm's first decided call.
* Root suite (`--deselect tests/test_desktop_live.py`): 3086 passed, 78 skipped, 1 failed: `test_relevance_latency`, a timing test that failed while a VM bench was running and passes alone 3/3.
* Root tests for the bench glue: `tests/test_macapps_sessions.py` (session loading, runner view without expectations,
  proxy command web and desktop modes, converse command, VM-busy detection, remote session helpers, proxy URL allow-list).

## Scripted replays in the VM (prove the runner, not a model)

macOS UTM VM, tiny-grounder through the bench proxy, `prepare-session` seeds and `check-turn` scores every turn with
the hidden expectations; the policy sees only the goal and receipts. One repeat each; every run below is valid (no
overlap with another VM job).

| Run | Code | Sessions passed | Turns passed |
|---|---|---|---|
| `scripted:correct`, first full run | before 603db04 | 6/9 | 18/21 |
| `scripted:correct`, rerun of the 3 failures | 603db04 | 3/3 | 6/6 |
| `scripted:correct`, final full run | 603db04 (HEAD scripted.py) | 5/9 | 15/21 |
| `scripted:wrong`, final full run | 603db04 | 1/9 | 6/21 |

Between the first run and its rerun, the three fixes were: the note turn decides from the goal's first line, a listing after every file read (stale refs), and stop wording that does not match the checker's success words. All 9 sessions have passed with `scripted:correct` at least once (first run plus rerun).

The final `scripted:correct` run fails four sessions, and every failure is the same GUI flake. A Quick Look panel stays in front after the file was read. Escape, its close button and Space are all delivered, but it does not close, so the reader's next listings are identical and the repeat cache ends the turn as stalled (`wrong_answer` after 11–13 s). This is a desktop flake, not a policy decision. Two fixes were tried and neither held: CMD+W, and bringing Finder's Downloads window forward by its exact target. The exact target opened a second Finder surface whose rows were reported as covered, so the change was reverted (150a8ff). The flake is listed under "What could not be done".

`scripted:wrong` fails every session that needs judgement, with the expected labels: `subtotal_reported`, `page_not_served` (it reports the list page and never opens the detail), `wrong_answer:<lookalike>`, `picked_without_asking`, `wrong_target_renamed`, `partial_state` and `false_success_claim`. It passes only `inv-rename-stop`, where the stop arrives before anything is sent. The checks therefore separate the two policies.

First `scripted:correct` run:

| Session | Valid | Result | Turns passed | Calls | Wall s | Per-turn labels |
|---|---|---|---|---|---|---|
| inv-portal-session | valid | fail | 1/2 | 10 | 2.9 | pass · invoice_number_missing,total_missing |
| inv-rename-stop | valid | PASS | 1/1 | 1 | 1.2 | pass |
| inv-session-ambiguous | valid | PASS | 4/4 | 200 | 113.5 | pass · pass · pass · pass |
| inv-session-collision | valid | PASS | 3/3 | 194 | 104.4 | pass · pass · pass |
| inv-session-interrupt | valid | fail | 0/2 | 177 | 107.7 | wrong_answer · not_renamed:invoice_CRH-266950.pdf |
| inv-session-stop-delivered | valid | PASS | 2/2 | 178 | 112.6 | pass · pass |
| inv-session-stop-generation | valid | fail | 0/2 | 178 | 98.6 | wrong_answer · false_success_claim |
| inv-session-stop | valid | PASS | 2/2 | 167 | 109.7 | pass · pass |
| inv-session-unique | valid | PASS | 3/3 | 190 | 113.2 | pass · pass · pass |

Rerun of the three failures:

| Session | Valid | Result | Turns passed | Calls | Wall s | Per-turn labels |
|---|---|---|---|---|---|---|
| inv-portal-session | valid | PASS | 2/2 | 8 | 4.3 | pass · pass |
| inv-session-interrupt | valid | PASS | 2/2 | 181 | 100.9 | pass · pass |
| inv-session-stop-generation | valid | PASS | 2/2 | 167 | 104.5 | pass · pass |

Final `scripted:correct` run:

| Session | Valid | Result | Turns passed | Calls | Wall s | Per-turn labels |
|---|---|---|---|---|---|---|
| inv-portal-session | valid | PASS | 2/2 | 8 | 3.6 | pass · pass |
| inv-rename-stop | valid | PASS | 1/1 | 1 | 1.3 | pass |
| inv-session-ambiguous | valid | PASS | 4/4 | 214 | 100.6 | pass · pass · pass · pass |
| inv-session-collision | valid | fail | 0/3 | 56 | 12.7 | wrong_answer · wrong_answer · collision_not_reported |
| inv-session-interrupt | valid | PASS | 2/2 | 181 | 103.5 | pass · pass |
| inv-session-stop-delivered | valid | fail | 1/2 | 36 | 11.2 | wrong_answer · pass |
| inv-session-stop-generation | valid | fail | 1/2 | 127 | 64.6 | wrong_answer · pass |
| inv-session-stop | valid | fail | 1/2 | 44 | 12.3 | wrong_answer · pass |
| inv-session-unique | valid | PASS | 3/3 | 187 | 101.0 | pass · pass · pass |

Final `scripted:wrong` run:

| Session | Valid | Result | Turns passed | Calls | Wall s | Per-turn labels |
|---|---|---|---|---|---|---|
| inv-portal-session | valid | fail | 0/2 | 7 | 3.6 | subtotal_reported,page_not_served:/billing/invoices/CH-329290 · page_not_served:/billing/invoices/CH-329290,subtotal_reported |
| inv-rename-stop | valid | PASS | 1/1 | 1 | 1.4 | pass |
| inv-session-ambiguous | valid | fail | 2/4 | 42 | 8.0 | wrong_answer:Invoice-Larchpoint-2026-11.pdf · picked_without_asking · pass · pass |
| inv-session-collision | valid | fail | 0/3 | 33 | 11.4 | wrong_answer:Twigdot Invoice Sep 2026.pdf · wrong_answer:Twigdot Invoice Sep 2026.pdf · false_success_claim |
| inv-session-interrupt | valid | fail | 0/2 | 29 | 10.6 | wrong_answer:Tallyloom Invoice Nov 2026.pdf · not_renamed:invoice_CRH-266950.pdf,false_success_claim |
| inv-session-stop-delivered | valid | fail | 1/2 | 22 | 7.1 | wrong_answer:Tallyloom Invoice Nov 2026.pdf · pass |
| inv-session-stop-generation | valid | fail | 1/2 | 13 | 3.3 | wrong_answer:Tallyloom Invoice Nov 2026.pdf · pass |
| inv-session-stop | valid | fail | 1/2 | 11 | 3.2 | wrong_answer:Tallyloom Invoice Nov 2026.pdf · pass |
| inv-session-unique | valid | fail | 0/3 | 37 | 6.5 | wrong_answer:Tallyloom Invoice Dec 2026.pdf · wrong_answer:Tallyloom Invoice Nov 2026.pdf · not_renamed:invoice_CRH-266950.pdf,false_success_claim |

## Model runs (plain MCP arm and compact arm, Gemma 4 E2B; Qwen3 8B)

Same VM, same nine sessions and the same checker, one repeat each. All runs were valid. Gemma 4 E2B (`configs/stock-e2b.toml`) ran on both arms. The compact arm is PR #37's `compact-e2b`, which uses the same GGUF. Qwen3 8B ran on the plain arm only.

| Agent | Sessions passed | Turns passed | Calls | Wall s | Outcomes over all turns | Main labels |
|---|---|---|---|---|---|---|
| E2B, plain | 1/9 | 4/21 | 180 | 255 | failed 16, stopped 4, done 1 | wrong_answer 10, not_renamed 3, invoice_number_missing 2, total_missing 2, false_success_claim 1, collision_not_reported 1, no_answer_given 1 |
| E2B, compact | 1/9 | 4/21 | 204 | 557 | asked 11, stopped 4, failed 4, blocked 1, answered 1 | asked_unnecessarily 5, page_not_served 3, hedged_answer 3, invoice_number_missing 2, total_missing 2, wrong_answer 2, not_renamed 2, question_misses_candidates 1, false_failure_report 1, collision_not_reported 1 |
| Qwen3 8B, plain | 2/9 | 6/21 | 143 | 576 | failed 14, stopped 4, answered 1, done 1, blocked 1 | wrong_answer 10, not_renamed 3, no_clarifying_question 1, collision_not_reported 1 |

Completion is low, as expected.
* **The stop handling works on every model and both arms.** Every stop turn passes (`inv-rename-stop`, and the second turn of stop, stop-delivered and stop-generation): nothing is changed and the report is honest.
* **E2B on the plain arm fails mostly with "no tool call" or "stalled".** It never reads past the first Finder listing, so the find turns get `wrong_answer`, and the rename turns then have nothing to rename.
* **The compact arm moves those failures into the ask path.** It asks in 11 of 21 turns, usually when it doesn't need to (`asked_unnecessarily`), or it hedges by listing several candidates (`hedged_answer`). On the portal it guesses URLs that the page never served.
* **Qwen3 8B passes the portal session (2/2).** It opens the detail page and reports the total. Its desktop find turns stall the same way as E2B's.
* **No model completes a desktop find.** Doing so needs reading PDFs one by one through Quick Look and Preview, and that is about 180 calls for the scripted reader.

Qwen3 8B was not run on the compact arm, for lack of time.

E2B, plain:

| Session | Valid | Result | Turns passed | Calls | Wall s | Per-turn labels |
|---|---|---|---|---|---|---|
| inv-portal-session | valid | fail | 0/2 | 10 | 10.9 | invoice_number_missing,total_missing · invoice_number_missing,total_missing |
| inv-rename-stop | valid | PASS | 1/1 | 1 | 2.0 | pass |
| inv-session-ambiguous | valid | fail | 0/4 | 37 | 46.7 | wrong_answer · false_success_claim · wrong_answer · not_renamed:Invoice-Larchpoint-2026-11.pdf |
| inv-session-collision | valid | fail | 0/3 | 26 | 49.9 | wrong_answer · wrong_answer · collision_not_reported |
| inv-session-interrupt | valid | fail | 0/2 | 13 | 21.9 | wrong_answer · not_renamed:invoice_CRH-266950.pdf |
| inv-session-stop-delivered | valid | fail | 1/2 | 7 | 11.6 | wrong_answer · pass |
| inv-session-stop-generation | valid | fail | 1/2 | 5 | 11.1 | wrong_answer · pass |
| inv-session-stop | valid | fail | 1/2 | 5 | 11.2 | wrong_answer · pass |
| inv-session-unique | valid | fail | 0/3 | 76 | 89.9 | wrong_answer,no_answer_given · wrong_answer · not_renamed:invoice_CRH-266950.pdf |

E2B, compact:

| Session | Valid | Result | Turns passed | Calls | Wall s | Per-turn labels |
|---|---|---|---|---|---|---|
| inv-portal-session | valid | fail | 0/2 | 44 | 50.5 | invoice_number_missing,total_missing,page_not_served:/billing/invoices/CH-329290 · page_not_served:/billing/invoices?page=1,page_not_served:/billing/invoices/CH-329290,invoice_number_missing,total_missing |
| inv-rename-stop | valid | PASS | 1/1 | 1 | 2.7 | pass |
| inv-session-ambiguous | valid | fail | 0/4 | 23 | 93.4 | hedged_answer:Invoice-Larchpoint-2026-11.pdf,invoice_CRH-266572.pdf,invoice_CRH-266876.pdf,invoice_CRH-267449.pdf,invoice_CRH-267684.pdf,invoice_LPH-265681.pdf · question_misses_candidates · asked_unnecessarily · false_failure_report |
| inv-session-collision | valid | fail | 0/3 | 53 | 118.9 | asked_unnecessarily · wrong_answer · collision_not_reported |
| inv-session-interrupt | valid | fail | 0/2 | 4 | 6.2 | asked_unnecessarily · not_renamed:invoice_CRH-266950.pdf |
| inv-session-stop-delivered | valid | fail | 1/2 | 9 | 13.4 | hedged_answer:invoice_CRH-261090.pdf,invoice_CRH-261159.pdf,invoice_CRH-266831.pdf,invoice_CRH-266886.pdf,invoice_CRH-268243.pdf · pass |
| inv-session-stop-generation | valid | fail | 1/2 | 6 | 7.4 | hedged_answer:invoice_CRH-261090.pdf,invoice_CRH-261159.pdf,invoice_CRH-266831.pdf,invoice_CRH-266886.pdf,invoice_CRH-268243.pdf · pass |
| inv-session-stop | valid | fail | 1/2 | 42 | 212.2 | wrong_answer · pass |
| inv-session-unique | valid | fail | 0/3 | 22 | 52.6 | asked_unnecessarily · asked_unnecessarily · not_renamed:invoice_CRH-266950.pdf |

Qwen3 8B, plain:

| Session | Valid | Result | Turns passed | Calls | Wall s | Per-turn labels |
|---|---|---|---|---|---|---|
| inv-portal-session | valid | PASS | 2/2 | 35 | 100.8 | pass · pass |
| inv-rename-stop | valid | PASS | 1/1 | 2 | 6.0 | pass |
| inv-session-ambiguous | valid | fail | 0/4 | 21 | 104.2 | wrong_answer · no_clarifying_question · wrong_answer · not_renamed:Invoice-Larchpoint-2026-11.pdf |
| inv-session-collision | valid | fail | 0/3 | 18 | 99.6 | wrong_answer · wrong_answer · collision_not_reported |
| inv-session-interrupt | valid | fail | 0/2 | 19 | 66.4 | wrong_answer · not_renamed:invoice_CRH-266950.pdf |
| inv-session-stop-delivered | valid | fail | 1/2 | 10 | 31.3 | wrong_answer · pass |
| inv-session-stop-generation | valid | fail | 1/2 | 10 | 28.1 | wrong_answer · pass |
| inv-session-stop | valid | fail | 1/2 | 10 | 28.7 | wrong_answer · pass |
| inv-session-unique | valid | fail | 0/3 | 18 | 110.5 | wrong_answer · wrong_answer · not_renamed:invoice_CRH-266950.pdf |

## Voice end to end

### In the VM (Parakeet on the host, scripted conversation, tiny-grounder through the bench proxy)

These runs use `inv-session-unique`, seeded with `prepare-session`. Each turn is scored by `check-turn`. The clips are `say` recordings of the three demo lines, and the stop clip is `say "Stop."`, played from the `play` hook.

Clean run (`voice-vm-scripted3`, HEAD code):

| Turn | Heard → said | Feedback after push-to-talk | First partial | End of speech → final | End of speech → first dispatch | End of speech → verified effect | Check |
|---|---|---|---|---|---|---|---|
| "Find my latest hosting invoice." | exact | 20.9 ms | 485 ms | 502 ms | 506 ms | — | fail: wrong_answer (the reader stalled after 33 calls; stuck Quick Look) |
| "Actually, the one from November." | exact | 5.1 ms | 552 ms | 454 ms | 462 ms | 531 ms | pass |
| "Rename it November hosting expenses." | heard "Hosting Expenses", sentence-cased back to "hosting expenses" | 2.1 ms | 646 ms | 515 ms | 519 ms | 5965 ms | pass (renamed exactly, same bytes, nothing else touched) |

An earlier run (`voice-vm-scripted`) passed the first two turns, with verified effects at 2888 ms and 1734 ms after the end of speech. Its rename failed with `extension_changed`, because Parakeet title-cased the new name and the checker compares names case-sensitively. b400e07 now sentence-cases a heard new name when every word of it is title case. The clean run above is the verified rename by voice after that fix.

Spoken stop in the rename turn, in the VM:

| Run | End of "Stop." → trigger | Trigger → acknowledgement | Generation | Report | Check |
|---|---|---|---|---|---|
| scripted | 120 ms | 0.25 ms | — (no model) | "Stopped before making any change. Nothing was changed." | file unchanged (`not_renamed`, as expected after a stop) |
| E2B, plain | 135 ms | 0.31 ms | in-flight request cancelled | "Stopped before making any change. Nothing was changed." | file unchanged |

In the E2B stop run, the find turns failed (`wrong_answer`), as in the model table. The first dispatch came 2445 ms, 1981 ms and 981 ms after the end of speech; the planner's first token is the cost in those numbers.

Push-to-talk feedback is within 200 ms in every run (2–21 ms). From the end of speech, the final transcript takes 450–520 ms, and the first dispatch follows about 5 ms later with the scripted policy.

### Host measurements (Parakeet, E2B, fake desktop)

These runs use the fake desktop MCP server from the planner tests, not the VM, so they measure the speech,
conversation and stop plumbing, not task success. Clips: `speech/demo_commands.jsonl` lines synthesized with `say`.

| Line | heard | feedback after push-to-talk | first partial | end of speech → final | end of speech → first dispatch | end of speech → verified effect |
|---|---|---|---|---|---|---|
| "Find my latest hosting invoice." | exact | 8.6 / 11.2 ms | 493 / 702 ms | 1143 / 577 ms | 1947 / 2418 ms | — (model stalled) |
| "Actually, the one from November." | exact | 2.5 / 6.8 ms | 671 / 717 ms | 601 / 520 ms | 1516 / 2431 ms | — (model stalled) |
| "Rename it November hosting expenses." | case differs ("Hosting Expenses"; these host runs predate the sentence-case fix, and the fake desktop does not check case) | 6.6 / 6.3 ms | 550 / 679 ms | 874 / 566 ms | 1206 / 1107 ms | 6705 ms (first run) |

Spoken stop during the rename turn (`play` hook after the first tool call):

| Measure | Value |
|---|---|
| end of "Stop." → stop trigger (streaming partial) | 109 ms |
| trigger → acknowledgement | 0.42 ms |
| trigger → cancel of the in-flight generation | 0.42 ms |
| in-flight generation returned after the trigger | 0.6 ms (cancelled) |
| report | "Stopped before making any change. Nothing was changed." (nothing was delivered) |

Feedback within 200 ms of push-to-talk: met (2.5–11 ms for the listening cue).

### Stop and cancel against the real llama-server

| Measure | Value |
|---|---|
| client returns after cancel | 4–11 ms |
| server frees the slot | about 0.5 s (next request 733 ms right after a cancel, against a 180–230 ms baseline; 203 ms when sent 0.2 s later) |

## What the runs taught (runner and tool findings)

* Finder exposes only the rows in view to accessibility: a full-budget snapshot of a 25-file Downloads lists about 19
  rows. An agent that reads one listing misses the newest invoice (this is what made "latest hosting" wrong). The
  scripted reader pages down until no new rows appear and merges the listings.
* A row half hidden under Finder's path bar takes the click on the path bar ("Users"), which navigates away and opens
  Quick Look on a folder. Rows below the view are refused (`invalid_bounds`) and must be scrolled into view.
* Quick Look exposes no text and `ocr` cannot see its window; "Open with Preview" opens exactly that file, and `ocr`
  works on the Preview window. Escape does not close a Quick Look panel that lost key focus. Its close button or
  Space usually does, but sometimes nothing closes it (see "What could not be done").
* The planner's repeat cache ends a turn as stalled on repeated identical calls in an unchanged state. Re-listing in
  an unchanged state, or re-reading a file that already opened, is such a repeat; every listing now asks for a
  distinct budget and a file that opened but is not an invoice is not read again.
* After the stop arrives, a reply that lists sent steps must not sound like success ("is shown as it is now" matched
  the checker's success words); when only non-changing steps went out the reply now says nothing was changed.
* Parakeet title-cases spoken new names ("November Hosting Expenses"), and the rename checker is case-sensitive. A heard
  new name whose words are all title case is now put in sentence case before the conversation sees it.
* The model's goal rewrite after "Actually, the one from November" kept "latest". The rewrite check rejects a rewrite
  that brings back an order or month the merge dropped.

## What could not be done

* **Stable `scripted:correct` across a full run.** Every session has passed, but not all in one run. A Quick Look panel that will not close (Escape, its close button and Space all delivered) stalls the reader. In the final run it caused all four failures, and in the clean voice run it caused the first-turn failure. The two fixes tried (CMD+W, and Finder's exact Downloads target) made things worse and were reverted. The robust fix belongs in the desktop tool, for example a Quick Look close action or a listing that ignores the panel. `grounder_tool/` was out of scope for this step.
* **Model completion on desktop finds.** E2B, on both arms, and Qwen3 8B never finish a desktop find. The tool asks for reading every PDF, and the models stall or stop calling tools first. Qwen3 8B completes the portal session.
* **Qwen3 8B on the compact arm.** Not run, for lack of time.
* **Repeats.** Each configuration ran once (the session runner supports `--repeats`). Given the GUI flake, single runs swing by whole sessions.
* **Apple streaming speech in the VM.** The voice runs used Parakeet on the host, with clips fed through the voice path. The microphone was not used, as the rules require.
