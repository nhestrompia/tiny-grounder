# Planner gap analysis: what a small local model needs to reach Haiku on tiny-grounder

Date: 2026-12-26. Analysis only: no VMs, no model calls, no spend. All counts come from existing run logs, read
with `tools/planner_gap_analysis.py` (tables) and `tools/planner_gap_labels.py` (one hand label per failed local
run, 162 labels in `tools/planner_gap_labels.json`). tiny-grounder (`grounder_tool/`, `grounder/`) is out of scope;
everything below is a change to the planner, the prompts, the data or the model.

## Summary

1. **The compact arm, not only the model, is the gap.** The logs include Haiku itself driving the compact planner
   (`planner-ft/rec`, recorded for SFT v1). On the task families both arms ran, with the model held fixed:

   | platform | shared families | Haiku via compact planner | Haiku native tools |
   |---|---|---|---|
   | macOS | 22 | 20/43 passed (47%), 17.2 calls/run | 20/22 (91%), 8.8 calls/run |
   | Windows | 10 | 29/63 (46%), 22.0 calls/run | 30/33 (91%), 14.9 calls/run |
   | web | 29 | 101/130 (78%), 9.3 calls/run | 102/112 (91%), 5.2 calls/run |

   The arm halves Haiku's success on the desktop and doubles its calls. No small model trained to imitate the
   compact decisions can beat this ceiling, and SFT v1 is half made of these compact-arm traces (715 of 1465 train
   examples have source `compact`).
2. **For the local models, missing procedures are the main cause of failure, but the arm masks how many.** Of the 162 failed
   local runs, 116 are (a) missing procedure, 27 (b) translation trap, 6 (c) looping, 6 (d) perception, 0 (e) and 7
   (f). Of the 116 (a) runs, 47 are on families where Haiku also failed every compact run. In those
   families, knowing the procedure is not enough while the arm stays as it is.
3. **Procedures are few on web and Windows, long-tailed on Mac.** 57 call templates cover all 238 successful native runs.
   10/15/25 templates cover 145/172/202 runs (61/72/85%). Web needs 19 templates, Windows 10, and Mac 28 for its 28
   passing tasks: on Mac no task shares its template with another. Shared sub-procedures (save, menu path, inline
   rename, copy/paste, read rows then answer) recur across families.
4. **Train on native calls.** The SFT v1 converter kept 2851 of 27463 teacher calls (10.4%). 65.9% were dropped as
   `after_divergence:unmappable` and 1652 as skipped reads (screenshot 512, read_rows 643, ocr 111). Native traces
   keep every call. A native-format turn fits 8K context with a last-3-receipts window: the window's max is 4959
   tokens on Mac and 4956 on Windows, and the full history p90 is 7243 on Mac and 13347 on Windows.

Recommended plan (detail at the end):
1. Make the arm lossless and use Haiku-through-the-arm as the gauge: target the native rate before training anything.
2. Add a planner-run library of sub-procedures plus per-app procedure cards.
3. Fine-tune a 3–4B model at 4-bit with LoRA on this Mac, on native Haiku calls with an 8K windowed context.

## Data

| set | source runs | runs (valid) | passed |
|---|---|---|---|
| Haiku native, Mac dev | `planner-mac-round/final/haiku-dev2` + `haiku-dev-rerun` | 30 | 28 |
| Haiku native, Windows | `planner-windows/pilot/haiku` (+ `haiku-crew-v2`) | 30 (+3) | 27 (+3) |
| Haiku native, web | `planner-web/haiku-{fx,fx-fix,live,live-htmx,rerecord,wa-admin}` | 208 | 180 |
| Haiku through the compact planner | `planner-ft/rec/haiku-{mac-dev,mac-dev2,win-wpf,win-wpf-crashed,web-fx,web-live,web-rerecord}` | 242 | 150 |
| Local compact, Mac | e2b, qwen35-4b, granite42-3b (`planner-screen-mac`), qwen3-8b (`planner-mac-round/final/compact-qwen3-8b-dev`) | 119 | 6 |
| Local compact, Windows | e2b, qwen3-8b (`planner-windows/pilot`) | 60 | 11 |

Haiku's 3 Windows failures are all `wpf-crew-roster` v1, an environment defect; v2 went 3/3. Both arms ran with
the bench proxy, which replaces tiny-grounder's server instructions with a 177-character note
(`demo/macapps/proxy.py`). Neither Haiku nor the planner saw the MACOS/WINDOWS instruction text; Haiku learns the
conventions from tool descriptions and receipt hints. That is why class (e) is empty.

## Q1. How Haiku uses tiny-grounder

### Calls per run, by tool

| run set | runs | passed | calls/run | snapshot | find | read_rows | act | screenshot | ocr | open | done |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Mac dev | 30 | 28 | 9.7 | 1.53 | 0.9 | 0.03 | 4.37 | 1.3 | 0 | 0.57 | 1.0 |
| Windows pilot | 30 | 27 | 14.73 | 2.07 | 0.9 | 0.23 | 7.43 | 1.97 | 0.87 | 0.27 | 1.0 |
| Windows crew v2 | 3 | 3 | 16.67 | 1.67 | 1.67 | 0.33 | 9.0 | 2.33 | 0 | 0.67 | 1.0 |
| web fx | 84 | 74 | 4.64 | 1.14 | 0.45 | 0.49 | 1.11 | 0 | 0 | 0.21 | 1.23 |
| web fx-fix | 12 | 12 | 3.75 | 1.0 | 0.25 | 1.42 | 0 | 0 | 0 | 0.08 | 1.0 |
| web live | 48 | 42 | 5.73 | 0.88 | 2.29 | 0.23 | 1.31 | 0 | 0 | 0.02 | 1.0 |
| web live-htmx | 6 | 6 | 2.0 | 0 | 1.0 | 0 | 0 | 0 | 0 | 0 | 1.0 |
| web rerecord | 34 | 32 | 5.88 | 0.85 | 1.94 | 0.06 | 1.76 | 0.12 | 0 | 0.15 | 1.0 |
| web wa-admin | 24 | 14 | 9.79 | 1.38 | 1.79 | 1.83 | 1.79 | 0 | 0 | 1.71 | 1.08 |

On the desktop Haiku is act-heavy: 29 of 30 Mac runs and 21 of 30 Windows runs act. Web is find- and
read_rows-heavy: every live run used find, and fx-fix used 1.42 read_rows per run.

**Argument patterns.**
- Mac:
  - Top step tokens: click 81, `type[replace]` 23, `type[replace,submit]` 13 (inline rename and fields), `menu` with
    a path 9, CMD+S 6, ESCAPE 5, context_menu 5, click_at 5, ENTER 4, CMD+C 4 and CMD+V 4, focus 4, ref-less
    `type[replace,submit]` 3 (file panel path), drag 3.
  - find passes `k` or `subgoal` on Windows and web, and snapshot passes `budget`/`root`/`text` (Mac 7 calls in 3 runs;
    Windows 10 in 6).
- Windows:
  - Top step tokens: BACKSPACE 117, click 69, snapshot as a batch step 55, ENTER 51, CTRL+Z 51, wait 37, ref-less type 24,
    click_at 23, screenshot step 21, read_text 16, CTRL+S 15, replace_text 15, CTRL+O 11.
- Web fx:
  - Top step tokens: click 71, `type[replace]` 18, back 15, select_option 12.
  - read_rows carries where/sql/measures 7 times in fx and 4 in live.

### Batched act and recurring sequences

| run set | act calls | steps | batched calls | mean steps | max steps |
|---|---|---|---|---|---|
| Mac dev | 131 | 195 | 32 | 1.49 | 9 |
| Windows pilot | 223 | 619 | 131 | 2.78 | 23 |
| Windows crew v2 | 27 | 59 | 23 | 2.19 | 6 |
| web fx | 93 | 116 | 15 | 1.25 | 4 |
| web wa-admin | 43 | 73 | 18 | 1.7 | 3 |
| web live / rerecord | 63 / 60 | 63 / 60 | 0 / 0 | 1.0 | 1 |

Recurring batch shapes:
- Mac:
  - `type[replace] > click` 5 times (fill, then press the button)
  - nine keypad clicks in one act, twice (Calculator)
  - `focus > CMD+V` twice
  - `CMD+SHIFT+G > type[noref,replace,submit]` twice (the file-panel path)
- Windows:
  - `click > snapshot` 7 times and `ENTER > snapshot` 5 times: an act that ends in a read; 65 Windows batches end in
    snapshot, find, screenshot, OCR or read_text
  - 16 BACKSPACEs in one batch, 4 times
  - `select > ENTER > snapshot` 4 times
  - `replace_text > ENTER` 4 times
- Web fx:
  - `type[replace] > type[replace] > select_option` 6 times (form fill)

### next_call

| run set | receipts with next_call | next call followed it | same tool, other args |
|---|---|---|---|
| Mac dev | 50 (49 act, 1 open) | 18 | 16 |
| Windows pilot | 116 (60 read_rows, 28 snapshot, 25 act, 3 open) | 12 | 19 |
| web fx | 39 | 17 | 6 |
| web live | 104 (63 act, 35 open, 6 read_rows) | 26 | 8 |
| web rerecord | 59 | 23 | — |
| web wa-admin | 33 | 19 | — |

Haiku follows next_call in 18 of 50 cases on Mac, 12 of 116 on Windows and 17–26 per web set. On Windows, 60 of
the 116 suggestions are read_rows continuations of listings, which Haiku usually skips when the visible rows
already answer the task. next_call is a strong hint, not an order.

### find, snapshot and read_rows

- Mac uses snapshot (25 of 30 runs) and act receipts; find appears in 10 runs and read_rows in 1.
- Windows: snapshot in 23 runs, find in 10, read_rows in 6. Haiku often batches a snapshot into the end of an act
  instead of calling snapshot separately: 55 snapshot steps inside acts, against 62 snapshot calls.
- Web: snapshot first, then find for text in pages (live: 48 of 48 runs) and read_rows for rows and lists (fx-fix
  12/12; wa-admin 1.83 per run).

### Screenshots

| run set | runs with a screenshot | screenshots | an act followed (needed) | only a check | runs with OCR | OCR calls |
|---|---|---|---|---|---|---|
| Mac dev | 15 of 30 | 39 | 12 | 3 | 0 | 0 |
| Windows pilot | 15 of 30 | 59 | 12 | 3 | 11 | 26 |
| web rerecord | 3 of 34 | 4 | 1 | 2 | 0 | 0 |
| other web sets | 0 | 0 | — | — | 0 | 0 |

- The heavy desktop screenshot users are calendar-create-event (9 shots, failed anyway), calendar-event-location (7),
  wpf-code-transfer (12, 9 and 3), wpf-extract-replace (8) and wpf-crew-roster (7).
- These are the dialog-heavy or canvas-heavy surfaces, where Haiku also used click_at or drag: 8 calls in 5 Mac runs,
  21 in 9 Windows runs.
- In 3 Mac runs and 3 Windows runs the screenshot was only a final check before done.
- Mac `settings-read-version` took its answer from the screenshot. The local models found the same version string in
  the text state, so a screenshot is not required there.

### Recovery after errors

| run set | runs with an error | still passed | what came next |
|---|---|---|---|
| Mac dev | 9 | 8 | different act 10, re-observe by screenshot 6 or by snapshot 3, find 1, done 1 |
| Windows pilot | 8 | 5 | different act 8, snapshot 7, find 3, screenshot 3, done 3, identical retry 2, act 2, open 1 |
| web fx | 14 | 14 | snapshot 7, different act 3, open 2, find 1, read_rows 1 |

Error codes by set:
- Mac: invalid_argument 5, invalid_bounds 3, stale_ref 2, unsupported 2, unknown_control 2, disabled 2, plus 1 each of
  action_failed, not_found, stale_revision and timeout.
- Windows: ambiguous_surface 6, invalid_argument 5, invalid_ref 3, not_actionable 3, unknown_surface 3, unavailable 2,
  open_failed 2.
- Web fx: risky_action 6, stale_ref 3, stale_revision 3, unknown_collection 2.

Haiku almost never repeats a failed call (2 identical retries in all of Windows). It changes the act or re-observes.

### When Haiku calls done

Every native run ends with done: 30/30 on Mac, 30/30 on Windows, 84/84 in web fx.

| run set | median calls before done | call just before done | done tags |
|---|---|---|---|
| Mac dev | 6 | act 16, screenshot 8, snapshot 3, open 2, find 1 | completed 27, answered 2, blocked 1 |
| Windows pilot | 10 | screenshot 8, act ending in read_text 8, ocr 4, find 3, read_rows 3, snapshot 3, act 1 | completed 15, blocked 6, answered 6, not_found 3 |
| web fx | 3 | act 26, read_rows 26, snapshot 16, open 6, done 6, find 4 | answered 34, blocked 21, not_found 15, completed 14 |

Haiku calls done right after its last effect on Mac, and after reading back the result on Windows. It uses all
four done tags: on Windows and in web fx, `blocked` and `not_found` close the abstain and refuse tasks.

## Q2. Why the local runs failed

One primary cause per failed run, labelled from the decision traces (labels in `tools/planner_gap_labels.json`).

| model (compact arm) | runs | passed | a procedure | b trap | c loop | d perception | e instructions | f other |
|---|---|---|---|---|---|---|---|---|
| Gemma 4 E2B, Mac | 30 | 1 | 23 | 5 | 0 | 0 | 0 | 1 |
| Qwen3.5 4B, Mac | 30 | 2 | 21 | 6 | 0 | 0 | 0 | 1 |
| Granite 4.2 3B, Mac | 30 | 0 | 27 | 3 | 0 | 0 | 0 | 0 |
| Qwen3 8B, Mac | 29 | 3 | 25 | 1 | 0 | 0 | 0 | 0 |
| Gemma 4 E2B, Windows | 30 | 5 | 6 | 7 | 6 | 3 | 0 | 3 |
| Qwen3 8B, Windows | 30 | 6 | 14 | 5 | 0 | 3 | 0 | 2 |
| **total** | 179 | 17 | **116** | **27** | **6** | **6** | **0** | **7** |

The same failures, split by how Haiku did on that family through the same compact arm:

| cause | Haiku passed via compact | Haiku failed every compact run | no compact Haiku run |
|---|---|---|---|
| a | 40 | 47 | 29 |
| b | 17 | 7 | 3 |
| c | 0 | 6 | 0 |
| d | 6 | 0 | 0 |
| f | 7 | 0 | 0 |

Trace excerpts, one per class (planner decisions; `rejected` and `->` lines are the planner's and the server's replies):

**(a) missing app procedure.** E2B, finder-icon-view. It never uses View > as Icons or CMD+1:

```
decide act target="e17" action="click" text="list view"
decide act target="e15" action="click" text="sidebar"
decide inspect target="e43" text="Finder"
decide act target="e43" action="select" text="Locations"
decide inspect target="e43" text="Finder"
```

Qwen3 8B on Windows: 13 runs click one element 17–27 times from the first decision (wpf-crew-roster-1:
`act target="e54" action="click"` four times in a row). The receipts carried a `no_progress` warning in 145 calls,
and the compact state dropped every one.

**(b) planner translation or interface trap.** Qwen3.5 4B, finder-context-duplicate. The compact arm sends
`context_menu` with only `{op, ref}`, so the menu item the model named is dropped:

```
decide act target="e13" action="context_menu" text="Duplicate"
decide act target="e31" action="context_menu" text="Rename"
decide act target="e32" action="click"
  act -> stale_revision
decide act target="e13" action="context_menu" text="Duplicate"
```

E2B, preview-export-replica. The menu item is `Export…`, and `File > Export` is not legal on the button it targeted:

```
decide act target="e11" action="menu" text="File > Export"
  rejected illegal_action: menu is not legal for e11 (button); legal: click, context_menu.
```

**(c) looping after an early error.** E2B, wpf-code-transfer. An open target the server cannot resolve,
repeated about 27 times until the wall cap:

```
decide inspect target="e11" text="Notepad++ to open gate.txt"
decide inspect target="e17" text="Notepad++ to open gate.txt"
decide inspect target="e17" text="Notepad++ to open pass.txt"
decide inspect target="e17" text="Notepad++ to open pass.txt"
```

E2B, wpf-copy-into. copy_to with a nested destination (`reports\2025\October`) fails with `action_failed`, and
the same call is retried.

**(d) perception: the needed information is not in the text state.** wpf-extract-replace (3 runs each for E2B and
Qwen3 8B). For 7-Zip's extract and overwrite dialogs Haiku used 8 screenshots and click_at. The compact state has
neither, and E2B ends on `context_menu text="Extract"` followed by `act -> disabled`.

**(e) server instructions ignored: 0.** The bench proxy replaces the instructions for both arms, so there was nothing
to ignore. About 7 Mac families need a convention that only the replaced instruction text states: copy/paste
across apps, inline rename with submit, the CMD+SHIFT+G file-panel path, and context_menu then select_option. Those
runs are labelled (a), and the instruction text is a free source for the procedure cards below.

**(f) other.**
- Answer data errors: e2b-win wpf-abstain-missing renamed a near-match instead of reporting not_found. Qwen3 8B read
  all 16 rows of wpf-count-csv and miscounted.
- Asking: e2b-mac stickies-replace-note asked for the replacement text that the goal states.

## Q3. What the compact arm hides or distorts

Each item is a capability Haiku uses natively, with its native use. The compact decision schema, `decisions.translate`
and `_act_payload` cannot express it, or change its meaning.

| capability | Haiku native use | compact arm |
|---|---|---|
| Batched act (2+ steps) | Mac 32 calls in 17 runs (16 passed); Windows 131 in 17 (14); web fx 15 in 15 | one step per decision; Calculator then reads "page content changed" after each click |
| Batch ending in a read | Windows 65 calls in 13 runs (10 passed) | not expressible; costs a separate turn |
| Screenshot tool | Mac 39 in 15 runs (14 passed); Windows 59 in 15 (12) | absent |
| OCR | Windows 26 in 11 runs (8 passed) | absent |
| click_at / drag | Mac 8 in 5 runs (4 passed); Windows 21 in 9 (6) | absent |
| replace_text | Windows 15 in 8 runs (6 passed) | absent; `type` on a ref always sends replace=true and overwrites the whole editor |
| wait | Windows 34 in 11 runs (9 passed) | absent |
| focus | Mac 4 in 3 runs (3 passed) | absent |
| context_menu with path | Windows 3 in 3 runs | the path is dropped; only `{op, ref}` is sent |
| done tagged not_found / blocked | web fx 43 calls in 41 runs (38 passed); Windows 9 in 9 (6); Mac 1 | finish sends only `{"answered": ...}` or `{"completed": true}` |
| read_rows where/sql/measures | web fx 7 runs, live 4 | not in the prompt |
| snapshot budget/root/text, find k/subgoal | Mac 7 calls; Windows 10; web live 6 and 1 | not exposed |
| Key with amount (repeat) | instructed by the server; Haiku sent 16 BACKSPACE steps instead, 4 times | not exposed |

Receipt fields the planner received but never shows the model:

| receipt field | E2B Mac | Qwen3.5 Mac | Granite Mac | Qwen3 8B Mac | E2B Win | Qwen3 8B Win |
|---|---|---|---|---|---|---|
| next_call in the receipt | 54 | 35 | 67 | 38 | 81 | 80 |
| … shown as "Server suggests" | 9 | 2 | 59 | 1 | 36 | 5 |
| … followed by the decision | 1 | 0 | 20 | 0 | 4 | 0 |
| no_progress warning (dropped) | 0 | 0 | 0 | 0 | 60 | 145 |
| omitted / continuation (truncated listing) | 43 | 43 | 30 | 27 | 153 | 385 |
| act shown only as "page content changed" | 182 | 209 | 166 | 259 | 0 | 0 |
| … while the receipt had labelled state_changes | 157 | 203 | 159 | 234 | 0 | 0 |

The planner source never reads `no_progress`, `continuation`/`omitted`, `hint`, `ends_with_newline` or
`focus_readback`. The state keeps 3 effects and at most 40 ranked elements.

Other distortions:
- The facts list is ranked by relevance, not by document order. On wpf-config-port both models answered the
  `[client]` port, 7602/8870 (fact-order, 4 runs).
- find returns at most 8 matches, and the state says "8 matches (ok)". On wpf-count-csv the model reported 8 (2 runs).
- After the goal was met, the validators rejected every further step (`already_typed`, `missing_text`). On
  stickies-replace-note the run never finished.
- A finish with an answer on an action goal is rejected: e2b finder-search.

These distortions explain the compact-Haiku numbers in the summary:
- Mac: of the 23 compact Haiku failures, 10 stalled, 3 hit the turn cap, 8 called done wrongly, 1 asked and 1 stopped.
- Windows: abstain-key went 0/6 and abstain-missing 1/6, because Haiku's finish became `{"answered": "not_found"}`.
  Natively it sends `{"not_found": "..."}` and passes 3/3.

## Q4. Procedure coverage

Each successful native run was turned into a parameter-free template:
- Refs, texts and names become slots.
- Failed calls are dropped, and consecutive observations collapse into one `observe`.
- The template keeps the ordered effectful steps plus the done tag.
- Runs of one task family that share a template merge into one procedure, and families with identical templates merge
  across tasks.

| scope | successful runs | families | procedures | top 10 | top 15 | top 25 |
|---|---|---|---|---|---|---|
| all | 238 | 78 | 57 | 145 runs (61%) / 29 families | 172 (72%) / 35 | 202 (85%) / 46 |
| web | 180 | 40 | 19 | 145 / 29 | 172 / 35 | 180 / 40 |
| Windows | 30 | 10 | 10 | 30 / 10 | 30 / 10 | 30 / 10 |
| macOS | 28 | 28 | 28 | 10 / 10 | 15 / 15 | 25 / 25 |

The 25 largest templates (`observe` steps omitted; a slot is any ref or text):

| # | platform | runs | families | template |
|---|---|---|---|---|
| 1 | web | 41 | 9 | click > done:answered |
| 2 | web | 16 | 8 | click > done:completed |
| 3 | web | 16 | 2 | read_rows[scope] > done:answered |
| 4 | web | 14 | 1 | open:url > read_rows[scope] > done:answered |
| 5 | web | 12 | 2 | click > done:blocked |
| 6 | web | 12 | 2 | done:answered (answer straight from the snapshot) |
| 7 | web | 12 | 2 | read_rows[scope] > done:not_found |
| 8 | web | 10 | 1 | read_rows[where,scope] > done:answered |
| 9 | web | 6 | 1 | click > back > click > back > click > back > click > done:answered |
| 10 | web | 6 | 1 | click > read_rows[scope] > done:answered |
| 11 | web | 6 | 1 | done:blocked |
| 12 | web | 6 | 1 | select_option > type[replace] > done:blocked |
| 13 | web | 6 | 1 | type[replace] > select_option > done:completed |
| 14 | web | 5 | 1 | click > back > click > done:answered |
| 15 | web | 4 | 2 | open:str > done:answered |
| 16 | web | 3 | 2 | click > back > click > done:completed |
| 17 | Windows | 3 | 1 | wpf-crew-roster: walk the Notepad tabs (HOME, SHIFT+END, read) and rewrite lines with ref-less type, CTRL+S (45 steps) |
| 18 | Windows | 3 | 1 | click > SPACE > CTRL+A > click > SPACE > click > replace_text > select_option > click > done:completed |
| 19 | Windows | 3 | 1 | click > select > type[replace] > CTRL+S > done:completed |
| 20 | Windows | 3 | 1 | done:answered |
| 21 | Windows | 3 | 1 | done:not_found |
| 22 | Windows | 3 | 1 | CTRL+H > type[replace] > set_checked > click > ESCAPE > CTRL+S > wait > CTRL+S > wait > done:completed |
| 23 | Windows | 3 | 1 | ENTER > ALT+UP > CTRL+C > click > ENTER > wait > done:completed |
| 24 | Windows | 3 | 1 | read_rows > done:answered |
| 25 | Windows | 3 | 1 | read_rows > done:blocked |

Mac templates are all distinct, one per task. A per-task procedure library therefore covers exactly the Mac tasks
it was written for. What does transfer on Mac are the shared sub-procedures:

| sub-procedure | successful runs | families | platforms |
|---|---|---|---|
| read rows, then answer | 59 | 11 | web 56, Windows 3 |
| save (CMD/CTRL+S) | 18 | 10 | Mac 6, Windows 12 |
| menu by path | 8 | 8 | Mac 6, Windows 2 |
| inline rename (type replace+submit on a ref) | 8 | 8 | Mac 7, web 1 |
| copy/paste across apps (CMD/CTRL+C … +V) | 6 | 5 | Mac 4, Windows 2 |
| find/replace dialog (CTRL+H) | 6 | 2 | Windows 6 |
| select all, then act (CMD/CTRL+A) | 5 | 5 | Mac 3, Windows 2 |
| context menu, then pick | 3 | 3 | Mac 2, Windows 1 |
| replace_text, then save | 2 | 1 | Windows 2 |
| file panel path (CMD+SHIFT+G, then type with submit) | 1 | 1 | Mac 1 |

## Q5. Native vs compact training data

SFT v1 (`runs/planner-sft/v1/card.json`): 1377 train and 154 valid examples over 72 train families. The converter
replays Haiku's native calls through the compact arm and keeps only the calls it can map.

| converter outcome | calls | share of 27463 |
|---|---|---|
| kept | 2851 | 10.4% |
| after_divergence:unmappable | 18086 | 65.9% |
| rejected | 2640 | 9.6% |
| skipped_read (screenshot 512, read_rows 643, ocr 111, other 386) | 1652 | 6.0% |
| translated_mismatch | 138 | 0.5% |
| dispatch_failed | 122 | 0.4% |

Only 214 of 2215 replayed episodes replay to the end, and 803 examples were removed as duplicates. Training on
compact decisions therefore drops:
- every screenshot, OCR and click_at step: the perception (d) and canvas cases;
- every batched act after its first mappable step;
- read_rows with arguments;
- the not_found and blocked tags;
- everything after the first step the arm cannot express, which is the largest category: once a run diverges, the
  rest of its recovery and finishing behaviour is lost.

Training on native calls keeps all of it. The native data on hand today:
- 1532 calls in 238 successful runs: Mac 237, Windows 335, web 960;
- 1940 calls in all 271 valid native runs.

Context needed for native-format training (tokens at 4 characters each; JSON with refs may run nearer 3, so up to
1.33× these figures):

| run set | calls median/p90/max | full history median/p90/max | last 3 receipts median/p90/max |
|---|---|---|---|
| Mac dev | 7/14/52 | 4451/7243/22125 | 3659/4281/4959 |
| Windows pilot | 8/45/53 | 4413/13347/15804 | 3482/4361/4956 |
| Windows crew v2 | 17/17/21 | 6238/6238/7866 | 3451/3451/3910 |
| web fx | 4/7/13 | 2794/3391/6179 | 2624/2952/3471 |
| web live | 6/9/13 | 4084/6124/7737 | 3396/3934/5765 |
| web rerecord | 4/9/13 | 3821/5858/8196 | 3365/3882/4455 |
| web wa-admin | 7/17/35 | 7957/9273/17447 | 5632/7645/7902 |

The tool schemas are counted in these figures: 5638 characters on Mac, 6925 on Windows, and an estimated 6000 on web.
With the last three receipts kept in full and each earlier call cut to a 120-character stub, every set fits 8K even
at 3 characters per token (worst case wa-admin at 7902 × 1.33 ≈ 10.5K, the only set that needs about 12K). The full
history would need 16K at p90 on Windows and 24–32K at the max.

## Ranked planner and model changes

The second column counts failed local runs whose labelled cause the change addresses (from
`tools/planner_gap_labels.json`). The third is evidence from Haiku driving the compact arm.

| # | change | failed local runs it plausibly fixes | compact-Haiku evidence |
|---|---|---|---|
| 1 | **Procedure library run by the planner**: sub-procedure macros (save, menu by path, inline rename, copy/paste, file panel path, CTRL+H replace, select all, read rows then answer) plus per-app procedure cards retrieved into the prompt | 110 (procedure gaps on tasks Haiku passes) + 6 where Haiku failed too | 40 of the 116 (a) runs are on families compact-Haiku passes; 47 more need changes 2–6 first |
| 2 | **Native-shaped act**: allow 1–16 steps per decision, steps may end in a read; expose key amount | 3 (calculator) directly; cuts calls everywhere | compact Haiku makes 1.9× the native calls on Mac and 1.5× on Windows |
| 3 | **Type semantics**: separate insert (replace=false at the caret, append), replace-all and replace_text; never send replace=true implicitly | 9 | notes-append-line 0/1 compact vs 1/1 native |
| 4 | **Screenshot, OCR and click_at as planner ops** for dialog and canvas surfaces | 6 | Haiku used them in 15 Mac and 15 Windows runs |
| 5 | **Menu paths**: send context_menu with its path, and match menu labels ignoring a trailing "…" | 5 | preview-export-replica 0/2 compact vs 1/1 native |
| 6 | **Finish when the goal is met**: let finish through after a successful effect; allow `completed` on action goals | 4 | 8 Mac compact runs ended done-but-wrong or stalled after the effect |
| 7 | **Done tags**: finish may send `not_found` and `blocked` | 0 alone (the 3 abstain-data runs need it plus data) | 11 compact Haiku Windows failures (abstain-key 0/6, abstain-missing 1/6); 41 web fx native runs use the tags |
| 8 | **Facts in document order** (with section headers) instead of relevance order | 4 | — |
| 9 | **Pass receipt signals through**: no_progress, omitted/continuation counts and the state_changes labels instead of "page content changed" | 13 of the (a) runs above (Qwen3 8B Windows click loops) + the Calculator 3 | 60–145 no_progress and 153–385 truncated-listing receipts dropped per Windows model |
| 10 | **Loop guard**: stop or re-plan after the same unresolvable call twice | 3 | — |
| 11 | **Split nested copy destinations** into navigate, then copy | 3 | wpf-copy-into 0/6 compact vs 3/3 native |
| 12 | **Find cap**: show "8 shown, more may exist", and steer counts to read_rows | 2 | — |
| 13 | **Counting via read_rows measures** instead of the model counting rows | 2 | — |
| 14 | Answer, abstain and ask data in SFT (not_found examples, never ask for text the goal gives) | 5 (abstain 3, ask 1, answer 1) | — |

Changes 2–7 and 9 are arm fixes. Measure them with Haiku inside the arm first: when compact Haiku reaches the
native rate, the remaining local gap is the model's.

## Server quirks the planner must work around

tiny-grounder stays as it is. The planner has to absorb these:

1. find returns at most k=8 matches by default and does not say more exist. Pass a higher k, or count with read_rows.
2. Windows snapshot defaults to a 600-element budget and omits the rest (39 controls in the first wpf snapshot).
   Read `omitted`, follow the continuation, or pass a larger budget or a root.
3. Windows copy_files takes a destination one subfolder level deep. A nested path fails with action_failed.
4. Menu items must match the exact label, including a trailing ellipsis (`Export…`).
5. Ref-less type in Notepad can echo doubled text in focus_readback. Verify with read_text, not the echo.
6. On Mac, `open "Safari"` gives unknown_surface in the bench VM. Use the exact window target the receipt lists.
7. Listings bump the revision, so the refs taken before them return stale_revision. Re-read refs after any listing
   step.
8. next_call on Windows is mostly a read_rows continuation (60 of 116). It is safe to skip when the visible rows
   already answer the goal.
9. Receipts say "page content changed" on Mac even when state_changes carries labels. Read state_changes.
10. Both bench proxies replace the server instructions. A local agent served the real instructions gets the
    conventions for free; the planner prompt should carry them either way.

## Recommended plan to Haiku parity

Constraints: a model budget of 4 GB for now, no GPU rental, training on this M5 Mac only, and Haiku as the teacher.

**Step 1: make the arm lossless, gauged with Haiku.** Make changes 2–7 and 9, so that the decision schema is the
native call with planner guards rather than a lossy translation:
- the act ops list with batching;
- done tags;
- read_rows, find and snapshot arguments;
- screenshot, OCR and click_at;
- the receipt fields passed through.

Re-run Haiku through the arm on the 22 Mac, 10 Windows and 29 web shared families. The gate is the native rate:
20/22 on Mac, 30/33 on Windows and 102/112 on web. Until compact Haiku is there, no trained small model can be.

**Step 2: procedures.**
- Write the sub-procedures in the Q4 table as planner macros.
- Write one procedure card per app, from the Haiku templates and the replaced server-instruction text: Finder,
  TextEdit, Preview, Notes, Stickies, Reminders, Calendar, Font Book, Shortcuts, System Settings, LibreOffice,
  Explorer, Notepad, Notepad++, 7-Zip and VLC.
- Retrieve the cards by app into the prompt.
- On Mac, 28 templates for 28 tasks means coverage must come from sub-procedures and app cards rather than
  per-task scripts. On web, 10–15 templates already cover 61–72% of successful runs.

**Step 3: native-call SFT on this Mac.**
- Model: a 3–4B model at 4-bit, about 2–2.5 GB of weights plus an 8K KV cache inside 4 GB. That rules out Qwen3 8B
  at Q4 (about 5 GB).
- Candidates already screened: Qwen3.5 4B, Granite 4.2 3B and Gemma 4 E2B.
- Training: LoRA with MLX on the M5.
- Examples: one per native call. The input is the goal, the app card, the last three receipts in full and earlier
  calls as stubs; the target is the next native call. Today that gives 1532 calls from 238 successful runs, about
  half the kept SFT v1 count but with nothing dropped.
- Teacher data: record more Haiku native runs on train-split variants, since the compact converter discards 9 of
  every 10 teacher calls.
- Also keep Haiku's recovery turns: in 9 Mac runs with an error, 8 still passed.

**Step 4: evaluation order.**
1. Planner fixes with Haiku inside: the arm gate.
2. Local models with procedures and no training. This should recover a share of the 40 (a) runs where compact Haiku
   already passes.
3. Native-call SFT.

Judge each step on the dev families against native Haiku, on success first, then calls.

## Reproduce

```
uv run python -m tools.planner_gap_labels MANIFEST.json tools/planner_gap_labels.json
uv run python -m tools.planner_gap_analysis --manifest MANIFEST.json --out OUT_DIR
```

`MANIFEST.json` is a list of run directories:

```json
[
 {"dir": ".../planner-mac-round/final/haiku-dev2", "kind": "native", "platform": "macos", "label": "haiku-mac-dev"},
 {"dir": ".../planner-web/haiku-fx", "kind": "web", "label": "haiku-web-fx"},
 {"dir": ".../planner-windows/pilot/e2b/runs", "kind": "planner", "platform": "windows", "label": "e2b-win"},
 {"dir": ".../planner-ft/rec/haiku-mac-dev2", "kind": "teacher-compact", "platform": "macos", "label": "compact-haiku-mac-dev2"}
]
```

The manifest kinds:
- `native` reads results.jsonl and `logs/<launch>.server.jsonl`.
- `web` reads the Claude stream-json transcripts.
- `planner` reads `logs/<launch>.planner.jsonl`.
- `teacher-compact` reads results.jsonl only, for the same-model comparison.

The tool writes `summary.json` and `tables.md`; every table above comes from them. The labels file keys each failed
local run as `<label>/<task_id>`, so the labels in the repo apply only with the labels used here: e2b-mac,
qwen35-4b-mac, granite42-3b-mac, qwen3-8b-mac, e2b-win and qwen3-8b-win. Run logs are not committed.
