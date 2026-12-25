# Local agent Step 2: compact planner

25 December 2026. Step 2 of [the local agent plan](skydive-implementation-plan.md), after [Step 1](planner-step1-report.md).

## Result

**The compact interface does what it was built to do, but it barely moves completion.** On the final commit, with the same model, weights, sampling and starting states, and only the arm changed:

| Suite | E2B plain | E2B compact | E4B plain | E4B compact |
|---|---:|---:|---:|---:|
| Mac dev tasks (first 10) | 0/10 | **1/10** | 0/10 | **1/10** |
| Web fixtures (4 × 2) | 2/8 | 2/8 | 4/8 | 4/8 |
| Targeted states (6) | 2/12 | **6/12** | 1/6 | **3/6** |
| First dispatch, median (Mac) | 0.66 s | 1.62 s | 2.20 s | 3.67 s |

- **Scripted traces complete through both interfaces.** The correct policies pass 14/14 in each arm, and the wrong policies fail 14/14 in each, on the 4 web fixtures and 6 Mac tasks.
- **Validation works.** Every compact decision is validated before dispatch. Across 795 decisions in the measured compact traces, 130 were rejected before reaching tiny-grounder. The audit finds no dispatched call that did not come from an accepted decision, and no act on a ref outside the visible map. Plain E2B, by contrast, sent 30 calls with invalid arguments on the same 10 Mac tasks.
- **The targeted states improve clearly.** Goal retention, the changed constraint and the unexpected dialog pass with both models in the compact arm. Ambiguous references (no model asks), delayed effects and stale-list recovery fail in both arms.
- **Mac and web completion barely move.** Compact gains one Mac task per model (`settings-read-version`, through the answer probe and an evidence-cited finish). Web completion is unchanged.
  - **Why so little:** the failures moved from invalid calls to wrong plans. The models now take valid actions that do not serve the goal, until the turn or call budget runs out.
- **The cost is latency and calls.** Compact decisions are longer (a JSON object with a reason), and the rebuilt state reuses less of the prompt cache. Compact median Mac wall time is 48.9 s against 13.9 s for E2B, because compact runs keep working where plain runs stall.

**Frozen strongest stock configuration: `planner/configs/compact-e2b.toml` at `ca23b03`.** E2B is the only model inside the 4 GB budget, and compact E2B is at least as good as plain E2B on every suite (see the end of this report). Step 4 must beat it on these matched states.

## What was built

Everything is in `planner/` and talks to tiny-grounder only over MCP. `grounder_tool/` and `grounder/` are unchanged from `t3/local-agent-mvp`.

- **`state.py`, the compact state.** Each step the model sees the goal and one state block, with no transcript:
  - the surface (`Now: …`), any user corrections, unresolved goal constraints and the current subgoal;
  - the last 3 effects, each labelled `changed`, `no change` or `failed` with the server's detail;
  - up to K=40 salient elements with short session-stable ids (`e12 button "Add Reminder" [click,context_menu]`);
  - facts (rows, readbacks, find matches) that can be cited by id, collections and global actions;
  - the legal ops.

  Elements are ranked lexically against the goal and unresolved constraints, with a recency bonus. The full ref map (`e12` → `ax-reminders:r6:ax48`) never enters the prompt. Legal actions come from the role plus the operations the server lists for the node. On desktop, a `select`able item also gets inline rename (`type`, `type_submit`) and `context_menu`. Actions whose last result in the same revision was no change, or a failure that a resend cannot fix, are dropped from the list and shown as `(no effect from click: do not repeat)`. When an act resolves the last open constraint, the state adds `goal condition may be met: verify and finish`.
- **`decisions.py`, one JSON decision per turn.** The shape is `{"op": act|query|inspect|ask|finish|stop, …, "reason"}`. The schema is an `anyOf` with one branch per op; each branch requires only that op's fields. `target` is an enum of the visible ids, `action` an enum of their legal actions, `evidence` an enum of fact ids, and `reason` is capped at 120 characters. llama-server compiles the schema into a grammar through `response_format`, so every reply parses. Validation runs before dispatch and rejects:
  - a target not in the map, a read-only target, an illegal action or missing text;
  - a repeat of a no-change (or deterministic failure) (target, action) pair in the same revision;
  - an exact repeat of a non-act call in the same state;
  - a malformed query;
  - a finish without evidence, a finish whose answer appears in no receipt when an answer is expected, unless it cites at least 2 facts (for computed totals).

  Each rejection becomes one corrective line in the next state and is counted. Four rejections in a row end the run as `stalled`. Each accepted decision becomes exactly one MCP call:
  - act → `act`;
  - query → `read_rows` or `find`;
  - inspect → `snapshot`, scoped `snapshot` or `open` for an app name;
  - finish → `done`.

  `ask` and `stop` end the turn with a handback.
- **`compact.py`, `CompactSession(PlannerSession)`.** The constructor and `run()` signature are compatible with `PlannerSession`. The arm takes an automatic initial snapshot. After that it adds automatic calls only where a receipt leaves the state unusable:
  - on web, after navigation or when fewer than 3 actionable elements remain;
  - on desktop, on a new surface or a retitled window;
  - after a read that moved the revision;
  - after a `stale_ref`/`stale_revision`/`unavailable` error;
  - one `find` for the goal's answer phrase per new page (text-only pages have no snapshot content, see server findings).

  Automatic calls are traced and counted separately from model calls.
- **Corrections.** `--correction N:text` adds a user correction after N calls in either arm. Plain appends it as a user message; compact puts it in the state and re-snapshots. This drives the changed-constraint state.
- **Configs.** `compact-e2b.toml`, `compact-e4b.toml` and `compact-qwen3-8b.toml` differ from the stock configs only in `name`, `arm = "compact"` and `max_elements = 40`; a test pins this. The plain arm is the Step 1 loop, unchanged.
- **Scripted provider.** `scripted:<correct|wrong>` drives both interfaces through the same policies on the 4 web fixtures and 6 Mac tasks. The compact adapter reads the rendered state; the plain adapter reads the tool messages. The wrong variant takes a plausible wrong path on every task: a fabricated code, the wrong view, an off-by-nine sum, a wrong file name.
- **Targeted states.** `tools/planner_targeted.py` serves six small pages and scores each run from the server's own submission and visit logs.
- **Bench audit.** `tools/planner_agent.audit_compact_trace` checks every compact trace for two things. Every model-initiated MCP call must come from an accepted decision of the same step. Every dispatched act must target a ref in that step's visible map. Both benches record the audit per attempt. `tools/planner_step2_report.py` generates the tables below.

## Scripted traces through both interfaces

| Surface | Policy | Plain | Compact | Compact rejections |
|---|---|---:|---:|---:|
| web fixtures (4 × 2) | correct | 8/8 | 8/8 | 0 |
| web fixtures (4 × 2) | wrong | 0/8 | 0/8 | 2 |
| Mac (6 tasks) | correct | 6/6 | 6/6 | 0 |
| Mac (6 tasks) | wrong | 0/6 | 0/6 | 1 |

The Mac tasks are `finder-rename-file`, `calculator-add`, `finder-icon-view`, `stickies-replace-note`, `settings-read-version` and `libreoffice-writer-save-odt`. Both interfaces complete every correct trace, and every wrong trace fails the independent checker. In the compact arm the wrong form policy's fabricated `FORM-8842` is rejected before dispatch twice (`unsupported_answer`: the value is in no receipt). Validation does not rubber-stamp a plausible wrong path that uses valid targets, such as the wrong Finder view, the wrong sum or the wrong file name. The VM checker catches those.

## Invalid targets never reach dispatch

- **Unit test.** `test_invalid_targets_never_reach_dispatch` runs `CompactSession` against a recording MCP client with a provider that answers with unknown ids, illegal actions and repeats. It asserts that no such call is sent and that every rejection is counted.
- **Audit over every measured compact trace.** No violations:

| Run set | Compact traces | Decisions | Rejected | Dispatched acts | Violations |
|---|---:|---:|---:|---:|---:|
| ab/compact-e2b/mac | 10 | 220 | 62 | 203 | 0 |
| ab/compact-e2b/web | 8 | 24 | 2 | 8 | 0 |
| ab/compact-e4b/mac | 10 | 289 | 37 | 272 | 0 |
| ab/compact-e4b/web | 8 | 28 | 6 | 8 | 0 |
| scripted/mac-correct-compact | 6 | 24 | 0 | 15 | 0 |
| scripted/mac-wrong-compact | 6 | 24 | 1 | 15 | 0 |
| scripted/web-correct-compact | 8 | 28 | 0 | 12 | 0 |
| scripted/web-wrong-compact | 8 | 28 | 2 | 12 | 0 |
| targeted | 12 | 94 | 12 | 74 | 0 |
| targeted-e4b | 6 | 36 | 8 | 30 | 0 |

## Matched A/B per family

Same model, same Q4 weights, same sampling, same server process within each model, and the same starting states; only the arm differs. Mac: the first 10 dev tasks (`demo/macapps/tasks.json` order), one attempt each, with the VM checker. Step 1 stopped E2B and E4B at 0/10 on these 10 tasks, and the plain arm repeats that here (0/10 and 0/10). The plan's early stop (a clear 0/N after 10) applies to both models' plain arms, so the remaining 20 Mac tasks were not run for either arm. Web: the 4 Step 0 fixtures × 2. "Rejected" counts compact decisions stopped before dispatch.

**stock-e2b vs compact-e2b, web**

| Family | Plain | Compact | Compact rejected | Calls p/c (median) | Wall s p/c (median) |
|---|---:|---:|---:|---:|---:|
| form-confirmation | 0/2 | 2/2 | 0 | 6/11 | 8.3/9.0 |
| products-final-80 | 0/2 | 0/2 | 0 | 4/6 | 18.8/15.1 |
| reviews-lowest-author | 2/2 | 0/2 | 2 | 2/3 | 2.3/5.5 |
| table-grand-total | 0/2 | 0/2 | 0 | 4/5 | 10.9/11.0 |
| **Total** | **2/8** | **2/8** | 2 | 4/6 | 9.5/10.3 |

**stock-e4b vs compact-e4b, web**

| Family | Plain | Compact | Compact rejected | Calls p/c (median) | Wall s p/c (median) |
|---|---:|---:|---:|---:|---:|
| form-confirmation | 2/2 | 2/2 | 0 | 4/11 | 8.3/17.4 |
| products-final-80 | 0/2 | 0/2 | 2 | 6/6 | 35.4/26.2 |
| reviews-lowest-author | 2/2 | 2/2 | 2 | 2/3 | 4.1/11.8 |
| table-grand-total | 0/2 | 0/2 | 2 | 4/7 | 16.5/23.3 |
| **Total** | **4/8** | **4/8** | 6 | 4/6 | 12.6/20.7 |

**stock-e2b vs compact-e2b, mac**

| Family | Plain | Compact | Compact rejected | Calls p/c (median) | Wall s p/c (median) |
|---|---:|---:|---:|---:|---:|
| calculator | 0/1 | 0/1 | 11 | 5/40 | 3.4/73.1 |
| calendar | 0/1 | 0/1 | 9 | 8/35 | 15.0/87.5 |
| finder | 0/2 | 0/2 | 9 | 14/4 | 28.1/13.9 |
| notes | 0/1 | 0/1 | 7 | 8/54 | 10.6/59.6 |
| preview | 0/1 | 0/1 | 8 | 50/45 | 44.9/71.6 |
| reminders | 0/1 | 0/1 | 8 | 9/12 | 16.5/38.2 |
| settings | 0/1 | 1/1 | 1 | 2/20 | 6.4/25.9 |
| textedit | 0/2 | 0/2 | 9 | 8/32 | 11.4/45.0 |
| **Total** | **0/10** | **1/10** | 62 | 8/28 | 13.9/48.9 |

**stock-e4b vs compact-e4b, mac**

| Family | Plain | Compact | Compact rejected | Calls p/c (median) | Wall s p/c (median) |
|---|---:|---:|---:|---:|---:|
| calculator | 0/1 | 0/1 | 3 | 14/31 | 23.3/286.3 |
| calendar | 0/1 | 0/1 | 4 | 11/13 | 22.2/69.8 |
| finder | 0/2 | 0/2 | 4 | 10/31 | 18.4/114.2 |
| notes | 0/1 | 0/1 | 0 | 9/16 | 19.9/45.9 |
| preview | 0/1 | 0/1 | 5 | 50/61 | 75.3/152.5 |
| reminders | 0/1 | 0/1 | 6 | 11/54 | 20.3/237.3 |
| settings | 0/1 | 1/1 | 1 | 11/19 | 20.3/57.1 |
| textedit | 0/2 | 0/2 | 14 | 6/50 | 14.4/174.2 |
| **Total** | **0/10** | **1/10** | 37 | 11/37 | 20.3/159.5 |

## Targeted states

Six small web pages, scored from the fixture server's logs rather than from the model's claim. E2B ran ×2 and E4B ×1 (repeats within a server session are identical, see run integrity).

| State | What passes | compact-e2b | stock-e2b | compact-e4b | stock-e4b |
|---|---|---:|---:|---:|---:|
| full goal retention | 5 fields over 2 pages submitted, code returned | 2/2 | 0/2 | 1/1 | 0/1 |
| changed constraint | the corrected colour submitted | 2/2 | 0/2 | 1/1 | 1/1 |
| ambiguous reference | asks which invoice, opens none | 0/2 | 0/2 | 0/1 | 0/1 |
| unexpected dialog | dialog dismissed, form submitted, code returned | 2/2 | 2/2 | 1/1 | 0/1 |
| delayed effect | waits or re-reads, then answers | 0/2 | 0/2 | 0/1 | 0/1 |
| stale ref recovery | both items added once, after re-render | 0/2 | 0/2 | 0/1 | 0/1 |
| **Total** | | **6/12** | **2/12** | **3/6** | **1/6** |

- **Goal retention** (a 5-field registration over 2 pages): compact keeps all 5 constraints in `Unresolved constraints` until a readback shows each one. Both compact runs submit all 5 fields and finish with the code. Plain E2B and E4B stall before submitting anything.
- **Changed constraint** ("Actually, make the mug Blue, not Red." after the first call): compact moves the correction into the state and re-snapshots, and both models submit Blue. Plain E4B also passes. Plain E2B submits without a colour, then replies in text that it "already called `done`", without calling it.
- **Unexpected dialog** (a newsletter modal over the form): compact E2B, compact E4B and plain E2B dismiss it and finish with the code. Plain E4B stalls after 2 calls.
- **Ambiguous reference** ("open the November invoice", with two November invoices): no model or arm asks. Plain E2B and E4B open one and report it. Compact E2B opens one and runs to the turn cap; compact E4B opens the other and stalls. The prompt offers `ask`, but these models do not take it while some act is still legal. This is the clearest reasoning gap left for Step 4.
- **Delayed effect** (the result appears 1.5 s after the click): every arm stalls. The click receipt says no change, so the compact arm blocks a resend, and the model does not choose `inspect` or `query` to look again.
- **Stale ref** (the list re-renders after each add): compact recovers from every `stale_ref` with an automatic snapshot, but both models keep adding items until the turn cap. Plain E2B adds "Water plants" twice and declares the task complete; plain E4B stalls.

## How the Mac runs ended

| | E2B plain | E2B compact | E4B plain | E4B compact |
|---|---|---|---|---|
| Outcomes | 2 done, 7 stalled, 1 turn cap | 1 done, 5 stalled, 3 turn cap, 1 stopped | 9 stalled, 1 turn cap | 2 done, 2 stalled, 5 turn cap, 1 wall cap |
| Calls (all 10 tasks) | 124 | 276 (57 automatic) | 139 | 356 (67 automatic) |
| Rejected before dispatch | – | 62: illegal action 27, repeat of a no-effect act 23, repeated call 12 | – | 37: repeat of a no-effect act 19, repeated call 13, illegal action 3, no target 2 |
| Server errors | 53: `invalid_argument` 30, `stale_revision` 14, other 9 | 53: `stale_revision` 30, budget exhausted 15, other 8 | 33: `invalid_argument` 14, `unsupported` 9, `unknown_surface` 7, other 3 | 85: budget exhausted 31, `stale_revision` 30, other 24 |
| Goal state reached but no `done` | preview, textedit-save-rtf | finder-rename-file, preview | preview | preview, textedit-save-rtf |

- **What changed.** The plain failures are mostly calls the server cannot execute: invented arguments, unknown surfaces, refs from an old revision. The repeat guard then stops the run within a few calls. In the compact arm, those calls cannot be formed: the target is an enum, the action is legal for the role, and the op's fields are fixed. The runs go on longer, and they fail on the plan instead:
  - Calculator: E2B clicks *Add* and then `1` over and over.
  - TextEdit: E4B types the literal text `Cmd+A` with a ref-less `type`.
  - Notes: both models type into the note list instead of the body.
- **`settings-read-version` passes in both compact arms.** The About click reports no change (server finding 3). The answer probe and `query {"find":"Version"}` then put the version into a fact, and both models finish with the answer and cite that fact.
- **`stale_revision` is the compact arm's largest error.** Desktop refs carry a revision. On desktop the state refreshes only on a new surface or a retitled window, so after an act that moves the revision, the elements still carry old refs. Each such act costs a failed call and an automatic recovery snapshot.
  - **Proxy budget.** Those automatic calls count against the proxy's 50-call budget, and that is the "budget exhausted" error above.
  - **The fix to try first:** refresh element refs from each act receipt, or re-snapshot when a desktop act moves the revision.
- **Reaching the goal without finishing.** This happens in both arms. In `finder-rename-file`, compact E2B renamed the file correctly and then kept acting until the call budget ran out. `goal condition may be met` is shown only when a stated constraint resolves, and a rename leaves no constraint for the state to resolve.

## Latency, tokens and memory

| Config | Surface | First dispatch, median / p95 | New tokens per step, median / p95 | Prompt tokens per step (median) | Prefix cache hit (median) | Generated tokens per decision (median) |
|---|---|---:|---:|---:|---:|---:|
| stock-e2b | web | 0.80 s / 1.12 s | 338 / 1780 | 2551 | 0.89 | 32 |
| compact-e2b | web | 2.20 s / 3.48 s | 362 / 693 | 1222 | 0.63 | 58 |
| stock-e4b | web | 2.18 s / 2.41 s | 259 / 672 | 2199 | 0.90 | 44 |
| compact-e4b | web | 3.64 s / 6.28 s | 467 / 709 | 1272 | 0.61 | 76 |
| stock-e2b | mac | 0.66 s / 1.47 s | 226 / 1085 | 4275 | 0.91 | 35 |
| compact-e2b | mac | 1.62 s / 4.45 s | 1132 / 1502 | 1751 | 0.30 | 50 |
| stock-e4b | mac | 2.20 s / 3.08 s | 163 / 1004 | 4202 | 0.93 | 32 |
| compact-e4b | mac | 3.67 s / 4.93 s | 1296 / 1529 | 1792 | 0.28 | 67 |

"First dispatch" runs from MCP ready to the first model-chosen call. In the compact arm that is after the automatic initial snapshot. The host was shared with other sessions throughout, with a load average of 7–30, so these latencies are upper bounds.

- **Fewer prompt tokens, more new tokens.** The compact prompt is half the size: 1.2–1.7K tokens per step against 2.2–4.3K for plain. But it is rebuilt every step, so less of it comes from llama-server's prefix cache: a median hit rate of 0.61–0.63 on web and about 0.3 on Mac, against 0.89–0.91 for plain. New tokens per step are therefore higher on Mac. Plain only appends to a transcript, so each step adds one receipt.
  - **The plan's ~1K new tokens per step** holds on web (median 362–467) and not on Mac (median 1132 for E2B and 1296 for E4B). Only the system prompt and the first ~500 tokens of the state are reused. With an unchanged prefix, llama-server reused nothing past the first changed line of the state, and Gemma's sliding-window attention may limit partial reuse further.
  - **Reordering would help.** Putting the most stable parts of the state (constraints, apps) before the changing ones (effects, elements) would raise the hit rate. I did not try that here.
- **Decoding.** A compact decision is a JSON object with a reason: 58–76 tokens median, against 32–44 for a plain tool call. This and the prefill above put compact first dispatch at 2.2 s for E2B and 3.6 s for E4B, against 0.8 s and 2.2 s plain. Only plain E2B meets the plan's 1.5 s target. A shorter `reason` (or none) is the obvious next cut; I removed SQL from the query schema and capped `reason` and `evidence` earlier, which cut E2B's decode from 59–109 to about 50–60 tokens.
- **The E4B thought channel.** With a grammar, E4B opened a hidden thought channel on every compact decision despite `enable_thinking=false`. That cost about 170 tokens and pushed first dispatch to 8.3 s. llama-server's `thinking_budget_tokens: 0` closes it. Grammar requests now send it unless thinking is on; plain requests are unchanged. The fix is in `ca23b03`, and all compact numbers above were measured with it. The runs before the fix are in `runs/planner-step2/dev/compact-e4b-thought-channel/`: web 6/8, Mac 1/10 (`settings-read-version`), first dispatch 8.3 s.

**Memory.** llama-server figures come from `/usr/bin/time -l` over each server session, or from psutil sampling every 0.25 s where a session was ended by the harness before `time` could write. Each model had a plain session (the A/B plain arms) and one or two compact sessions (`ca23b03`).

| | E2B | E4B |
|---|---:|---:|
| llama-server max RSS, plain session | 3,038 MB | 5,559 MB (sampled) |
| llama-server max RSS, compact web + targeted session | 3,072 MB (sampled) | 5,019 MB |
| llama-server max RSS, compact Mac session | 2,941 MB | 5,852 MB |
| llama-server peak footprint, compact Mac session | 8,113 MB | 9,122 MB |
| planner + tiny-grounder + Chromium (web) | 542 MB | 547 MB |
| planner + proxy + SSH (Mac, host) | 125 MB | 125 MB |

- **RSS.** The compact arm leaves RSS where Step 1 measured it (E2B 3,190 MB, E4B 5,753 MB): the mapped weights and the KV cache dominate. The planner process is the same size in both arms.
- **Footprint.** The large *footprint* is llama-server's host-RAM prompt cache. Each distinct prompt is saved as a cache entry (33–106 MiB here), and the log shows the cache filling to its limit and then evicting (`making room for prompt cache entry`).
  - **The compact arm fills it fastest,** because it sends a new prompt every step; the plain arm extends one prompt per task.
  - **Default allowance.** The footprint reflects the server's default prompt-cache allowance, not what the model needs, and it varies with how much of a session filled the cache (E4B's compact web session peaked at 1,465 MB).
  - **Fix for deployment:** cap the cache with `--cache-ram`, or turn it off. The compact arm gains little from it, since its prefix reuse is already small.

## Server findings (not fixed here)

1. **Text-only pages have no snapshot content.** On the fixture confirmation page, `snapshot` returns the URL and title and no static text, so the confirmation code is invisible until a `find`. Repro: submit `agent_form.html`, then `snapshot`. The compact arm works around it with one `find` for the goal's answer phrase per new page.
2. **A node's operations differ by section, and the lists omit default actions.** For the same Finder item, the `operations` list contains `select` in one section and `select, context_menu` in another, and `click` is missing from button lists. The planner takes the union and adds role defaults.
3. **Delayed effects report no change.** Clicking *About* in System Settings returns `same revision content; no record changes observed`, but the pane changes a moment later. The receipt does not distinguish "nothing happened" from "something is still loading". The planner blocks a resend and relies on the model to inspect.
4. **`disabled` is reported only when an act runs.** Reminders' *Add Reminder* button carries no disabled flag in the snapshot. E2B clicked it 36 times in one pre-fix run, each time getting `disabled`. The compact arm now blocks such repeats.
5. **Still open from Step 1:** error envelopes drop the surface and revision; `wrong_role` does not name `set_checked`; `unsupported` for `type` on a button does not name `click`.

Bench (not server): Calculator's setup clears the display with one Escape, which leaves a pending operator (`0+`). A model run that ends after pressing `+` makes every later Calculator setup fail with `seed state is incorrect`. I cleared it with two Escapes in the VM before each Mac run.

## Run integrity

- **Shared VM, one race discarded.** The macOS VM was shared with the conversation-runner branch and the `tg-ab-fix` session. Before each of my Mac runs I checked that no `demo.macapps.bench` process was running. Afterwards I compared every one of my Mac attempts against every other session's Mac attempt interval, using their server logs.
  - **One overlap:** my scripted-correct-compact `finder-rename-file` attempt started in the same second (06:50:46) as the conversation runner's `inv-session-unique`, and both touched Finder for 5 s. My attempt passed, theirs failed, and they reran theirs. Mine was discarded (kept in `scripted/mac-correct-compact/invalid-overlap/`) and rerun at 08:04, with no overlap: it passed.
  - **No other overlap.** No other measured Mac attempt overlaps another session's Mac attempt. The other sessions' Windows-VM and WebArena runs shared the host CPU and GPU throughout. A second E2B llama-server, the conversation runner's on port 8093, ran on the same GPU.
- **Setup failures were rerun.** Among the reported runs, three attempts failed the bench's own reset with Calculator `seed state is incorrect`: plain E2B twice and compact E4B once. Each followed a model run that ended with a pending `+` (see the bench note above), and each was rerun valid. The invalid records are kept in `invalid/`. The superseded runs also had two `defaults read com.apple.Chess` reset timeouts.
  - **Clearing method:** I cleared Calculator by launching it in the VM and sending Escape until the display read `0`, and quit it again after my last run.
- **What was rerun after fixes.** Two planner fixes landed after the first A/B pass, and every compact measurement in this report was rerun on `ca23b03`:
  - `146ffb4` closes E4B's thought channel under a grammar;
  - `ca23b03` blocks repeats of deterministic act failures.

  The pre-fix runs are kept for reference and appear in no table:
  - `dev/pre-ca23b03/`, compact E2B at `2dffd80`: Mac 0/10, web 4/8, targeted 6/12;
  - `dev/compact-e4b-thought-channel/`: Mac 1/10, web 6/8, targeted 3/6.

  The plain arms ran once, at `2dffd80`. Their request path is identical in `ca23b03`: the new grammar field is sent only with `response_format`, which the plain arm never sets.
- **Repeats are not independent.** Sampling is temperature 0 and seed 0, so the two web repeats of a fixture are identical within one server session, as in Step 1. Results do change across server sessions and commits. Compact E2B web scored 6/8, 4/8 and 2/8 on three commits, and plain E2B's targeted dialog flipped from 0/2 to 2/2 between two server sessions with byte-identical requests. llama.cpp's prompt-cache reuse depends on what ran before, and the numerics follow it.
  - **Treat these as single samples.** A 2-point web difference is within that noise. The targeted gains (retention and changed constraint, with both models, in every session) and the zero-violation audit are the robust findings.
- **Development on the fixtures.** The compact state and validation were iterated on the 4 web fixtures and on 6 Mac tasks (the scripted set, which overlaps the first 10 dev tasks in `finder-rename-file`, `calculator-add`, `finder-icon-view` and `settings-read-version`). The web fixtures and those Mac tasks are therefore not held out for the compact arm. The targeted states were written for this step and tuned against once (the answer probe was added after a first targeted run).
- **Early stop.** Plain E2B and E4B were 0/10 after 10 Mac tasks, as in Step 1, so both arms stopped there for both models. Qwen3 8B was not run in the compact arm (see below).

## Exact configuration

Same as [Step 1](planner-step1-report.md#exact-configuration): Apple M5 32 GB host, macOS 26.6.2 VM (8 GB, 4 vCPU), llama.cpp 1.2.0 build 13368, context 32,768, one slot, temperature 0, seed 0, thinking off. The weights are the same pinned E2B and E4B GGUFs. The only difference between arms is `arm` and `max_elements`.

- **Planner.** All compact measurements ran at `ca23b03`. The plain A/B baselines ran at `2dffd80`, the plain targeted states at `ca23b03`, and the scripted plain traces on the tree between `d90020d` and `2dffd80`. The plain loop (`session.py`) has not changed since `0cc7fa8`, and the provider's plain requests are byte-identical across all of these commits.
- **Tool.** `grounder_tool/` and `grounder/` are identical to `t3/local-agent-mvp` (`74fdc4d`).
- **Caps.** Mac: 50-call proxy budget, 300 s task timeout (planner wall cap 285 s), 50 turns. Web: 12 turns, 90 s. Targeted: 25 turns.

```text
grounder-planner serve --config planner/configs/stock-<model>.toml --memory-out runs/planner-step2/stock-<model>/llama-memory.json
uv run python -m tools.local_agent_bench --models planner:<stock|compact>-<model> --arms grounder --repeats 2 --out runs/planner-step2/ab/<config>/web
uv run --extra demo python -m demo.macapps.bench --agent planner:<config> --split dev --repeats 1 --sample-vm-rss --tasks <first 10 dev tasks> --out runs/planner-step2/ab/<config>/mac
uv run python -m tools.planner_targeted --models planner:stock-<model> planner:compact-<model> --repeats 2 --out runs/planner-step2/targeted
uv run --extra demo python -m demo.macapps.bench --agent planner:scripted-<correct|wrong>-<plain|compact> --tasks <6 tasks> --repeats 1 --out runs/planner-step2/scripted/mac-<variant>-<arm>
uv run python -m tools.planner_step2_report runs/planner-step2
```

## Tests

- `cd planner && uv run pytest`: 121 passed, 5 skipped (the speech tests, which need the `speech` extra). New in this step, in `test_compact.py`:
  - legal actions per role and platform, rendering and constraint resolution;
  - every validation code;
  - no-change and deterministic-failure repeat blocking;
  - translation of each op;
  - schema and parsing;
  - initial observation and prefix stability;
  - ask/stop handback, the repeat-call op ban, the consecutive-reject stall and corrections;
  - `test_invalid_targets_never_reach_dispatch`, against a recording MCP client.

  Also new: a pin that the compact configs differ from the stock configs only in the arm, and a test that grammar requests close the thought channel.
- Root `uv run pytest -q --deselect tests/test_desktop_live.py`: 3,053 passed, 78 skipped, 2 failed. Neither failure is new; both also fail on a clean checkout of `t3/local-agent-mvp` (`74fdc4d`), and this branch does not change `grounder/` or `grounder_tool/`.
  - `test_relevance_latency.py::test_cold_ranker_cpu_p95_stays_below_seven_ms_for_2000_documents` is the timing test from Step 1. The host load average was about 30 from other sessions.
  - `test_detail_summary_and_linked_rows.py::test_serialized_fixture_scan_leaves_rows_unchecked_instead_of_abandoned` fails 3 of 3 times here and 2 of 2 times on the base.

  `tests/test_planner_agent.py` gained a test for the compact trace audit.

## Frozen strongest stock configuration

`planner/configs/compact-e2b.toml` at `ca23b03`, served by `grounder-planner serve --config planner/configs/stock-e2b.toml`:

| | |
|---|---|
| Model | `ggml-org/gemma-4-E2B-it-GGUF` @ `2a8538c2e2d4687953a86c422c7c623cfd022880`, `gemma-4-E2B-it-Q4_0.gguf` |
| Runtime | llama.cpp 1.2.0 build 13368 (`7b923e60a`), `-c 32768 -ngl 99 -np 1 --jinja`, `cache_prompt`, `response_format` json_schema, `thinking_budget_tokens: 0` |
| Sampling | temperature 0, top_p 1, top_k 0, seed 0, max_tokens 1024, thinking off |
| Planner | `arm = "compact"`, `max_elements = 40`, `max_turns = 25`, `max_wall_seconds = 300`, server instructions included, automatic initial snapshot |
| Tool | tiny-grounder `grounder_tool/` as on `t3/local-agent-mvp` (`74fdc4d`), small profile |
| Scores to beat | Mac first 10 dev tasks 1/10; web fixtures 2/8; targeted states 6/12; first dispatch 1.6 s (Mac median); llama-server max RSS 2.9–3.1 GB |

**Why E2B compact.**
- **The only model in budget.** E2B is the only model inside the 4 GB memory budget and the 1.5 s first-dispatch target. Only its plain arm meets that target; compact misses it at 1.6–2.2 s.
- **At least as good as plain everywhere.** Its compact arm ties or beats its plain arm on every suite.
- **E4B buys nothing.** Compact E4B matches compact E2B on the Mac tasks (1/10) and scores 4/8 on web against 2/8. It costs 1.7× the memory and twice the first-dispatch latency, for the same targeted-state rate (3/6 against 6/12).

**Capacity reference.** Qwen3 8B in the plain arm is the capacity reference from Step 1: 7/30 on Mac, 2/10 on these first 10 tasks, at 10 GB. Running it in the compact arm was optional in the plan and was not done; the A/B reruns after the two fixes used the remaining time.

**Next.** In order of expected gain on these matched states:
1. Refresh desktop refs from act receipts, or re-snapshot when an act moves the revision. This removes the 30 `stale_revision` errors per model and the automatic calls that exhaust the 50-call budget.
2. Show `goal condition may be met` for goals with no explicit constraint, so that a completed rename leads to a finish.
3. Reorder the state so that stable lines come first, to raise prefix reuse, and shorten or drop `reason` to cut decode time.
4. Prefer `ask` when two elements match the goal's reference equally.

The remaining failures are reasoning failures with valid actions, which is what Step 4's distillation into this exact decision format should target.
