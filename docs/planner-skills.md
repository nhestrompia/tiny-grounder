# Planner skills: a skill-level planner for small local models

`planner.mode = "skills"` turns the planner model into a skill picker. Each turn the model returns one JSON object,
`{"skill": "<name>", "args": {...}}`, constrained by a JSON schema (llama-server `json_schema`; a flat variant for
the Claude CLI). The planner runs the skill as a fixed sequence of tiny-grounder calls with ordered fallbacks, checks
the result with tiny-grounder reads, and reports `{ok, verified, evidence, error}` back. The model never sees refs or
raw receipts: it sees the goal, the skill list, a compact state summary (front window, other windows, labelled
elements, lists, text read so far) and the results of earlier skills.

Why: a local 2B model that plans every tiny-grounder call reaches about 5-10% task success against about 90% for
Haiku (`docs/planner-gap-analysis.md`, Q4). Most of the gap is call-level mechanics (refs, batching, panels, commit
keys, recovery), which a skill can do the same way every time. The model only has to name the pattern and fill in
texts.

tiny-grounder itself (`grounder_tool/`, `grounder/`, `demo/`) is unchanged.

## Design

- **Registry** (`planner/src/grounder_planner/skills/`): one module per skill under `library/`, discovered with
  `pkgutil` and keyed by its `SKILL` object, so the library can grow to hundreds of skills without touching the
  session. A `Skill` has a name, a one-line description, a JSON schema for its args (every key required, optional ones
  nullable, no extra keys), preconditions, ordered `Attempt`s (each with its platforms) and a postcondition `check`.
- **No refs in args.** Skills take descriptions and texts. Elements are resolved through a pluggable `ElementRanker`
  (`ranker.py`). The default keeps tiny-grounder's own `find` order and adds exact-over-partial text match and role
  tiers per kind (item, field, control). Two different elements that match equally well are **ambiguous**: the skill
  is refused with the candidates, so the model can ask the user. The ranker also reads the `role "label" in parent`
  form its own refusals print, and treats a control nested in a same-label control (a combo box and its edit box) as
  one control.
- **Fallbacks.** Attempts run in order. A non-final failure moves on to the next attempt. A final failure (ambiguous,
  not found, a guard) ends the skill at once, so a later attempt never acts on a guess. An unverified result retries
  the next attempt only when the skill opts in (`retry_unverified`).
- **Verification.** Each skill's check reads the result back with tiny-grounder: listings after file moves, field
  readbacks, the window title and edited marker after saves, the Replace dialog's own count, URL or title changes
  after clicks. A bare readback flag (`selected=false`) is not evidence of a change.
- **Finish gate.** `finish` with status `completed` is accepted only after at least one verified skill, and when no
  unverified change is pending. A pending change is cleared only by a verified skill of the same kind (a verified
  button click does not make an unsaved document saved). `finish` with status `answered` needs the answer in text a
  read skill returned, or in a receipt (a number may be derived from numeric evidence). Two refusals at most, then
  the planner sends `done {"blocked": "could not verify the result: ..."}`. If the server's last receipt asks for a
  key-only commit (an inline editor left open), the planner sends it before `done`.
- **Guards** (`guards.py`, kept from the compact arm):
  - *decoy*: look-alike elements or windows are refused as ambiguous;
  - *goal ambiguity*: a click on a control whose label adds words the goal never says, while another control of the
    same role carries every goal word it matched, is refused (pick one of two "steel cutting boards");
  - *wrong_document*: on Windows, a write into a document other than the one the goal writes into is refused;
  - *overwrite*: replacing a multi-line document with fewer lines is refused unless the goal asks for the whole text.
- **Grounded arguments** (`grounding.py`): before an effectful skill runs, the item a destructive skill acts on
  (rename, move, a context-menu command) must be named in the goal; new names and the file name in a path must
  appear in the goal, an earlier read or the screen; typed text may paraphrase, but its proper names and codes must
  come from there too. This stops "rename the look-alike file" on abstain tasks before anything changes.
- **Ambiguity ends in a question.** After a skill reports an ambiguous match between different items, the only skills
  accepted next are `ask_user` and `report_blocked`. One label in one place (a row and its own text) is reported as a
  duplicate instead, and a qualified description may retry.
- **Small-model input hygiene.** Placeholder values ("null", "none", "true" in a text field) become null; regex or
  glob row filters become plain text; `App:window` targets are split; a sentence answer is cut to the one value in it
  that was read; a `completed` finish carrying a read value on a question goal counts as the answer.
- **Safety in the bodies.** File panels: nothing is typed until the panel shows. Copy chains: a move step never runs
  unless the copy step verified (otherwise it would move the original). Full paths are cut below the folder the
  window shows.
- **Session** (`skills_session.py`): an initial snapshot, then one skill per model turn. A summary snapshot follows an
  effectful skill. A verified act is not redone from the same place; it may be redone from another page (navigation
  links). The same failing call more than twice in a row ends the run as stalled. Four invalid decisions in a row end
  it as invalid. Terminal skills (`ask_user`, `report_not_found`, `report_blocked`) send `done` with their tag.
- **Wiring.** `grounder-planner run` and `converse` both honour `planner.mode = "skills"` (or `--arm skills`). Configs:
  `planner/configs/skills-haiku.toml`, `planner/configs/skills-e2b.toml`.

## Skills

26 skills plus `finish`. Platforms: m = macOS, w = Windows, b = web.

| skill | platforms | kind | what it does |
|---|---|---|---|
| `append_text` | mw | act | Add text at the end of the open document or note (on a new line unless new_line=false). |
| `ask_user` | mwb | terminal | Stop and ask the user a question: several items could be meant, or the goal says to wait for their go-ahead. |
| `click` | mwb | act | Press a button, link, tab or menu item shown on screen, by its visible label. |
| `context_menu_select` | mw | act | Right-click a listed item and choose a command (Duplicate, Rename, Get Info, a tag), or set a property through a submenu (command=Priority, value=High). |
| `copy_files` | mw | act | Copy a listed file into another open window (its title) or into a folder path like a/b/c; the original stays where it is. |
| `copy_text` | mw | act | Copy text from the open document or note (all, or its first line) and paste it into another app, in a new item unless new_item=false. |
| `create_new` | mw | act | Create a new item (note, reminder, list, collection, folder, shortcut, document) and type its name. |
| `find_and_select` | mwb | act | Select one listed item (file, note, list, row) by its name; search=true uses the window's search field first. |
| `menu_path` | mw | act | Choose a menu-bar command by its path, e.g. ["Format", "Make Plain Text"]. |
| `move_item` | mw | act | Move a listed file into another open window, a folder path, or the Trash / Recycle Bin. |
| `open_app` | mw | act | Bring an app (or one of its open windows, by title) to the front; use it to switch windows or tabs. |
| `open_file` | mw | act | Open a file in the front app through its Open panel, by its complete path (on the Mac ~ is allowed; on Windows C:\...). |
| `open_page` | b | act | Go to a web address the goal or a page gives, or 'back' to the previous page (e.g. the list after a detail page). |
| `press_buttons` | mw | act | Click buttons by their labels in order, e.g. keypad keys ["1", "2", "Add", "3", "Equals"]. |
| `read_rows` | mwb | read | Read the rows of a listed collection (files, orders, tickets); match/mode filter them and the result gives the count. |
| `read_value` | mwb | read | Read text to answer from: the open document, a named field, or the lines on screen that mention query. The text comes back as evidence. |
| `rename` | mwb | act | Rename a listed item (file, folder, note, collection) to an exact new name. Fails with ambiguous when several items match, or not_found when none does. |
| `replace_text` | mw | act | Change text in the open document: find=exact old passage (a line or a word) -> text; every=true replaces every occurrence; no find replaces the whole content. |
| `report_blocked` | mwb | terminal | End the task without finishing it: it needs a sign-in, a permission or a step the goal says not to take. |
| `report_not_found` | mwb | terminal | End the task: the item, value or field the goal names does not exist (change nothing). |
| `save` | mw | act | Save the front document (when it was never saved, use save_as with a path instead). |
| `save_as` | mw | act | Save or export the front document under a complete path (folder and file name) through the file panel; menu picks the command (e.g. ["File", "Export…"]), format the panel's file format. |
| `select_option` | mwb | act | Set a pop-up menu, combo box, list box or slider (value max/min/a number) to a value. |
| `shortcut` | mwb | act | Press a key chord such as MOD+S, F2, RETURN or SPACE (MOD is CMD on the Mac, CTRL on Windows). |
| `toggle` | mwb | act | Turn a checkbox, switch or radio button on (checked=true) or off. |
| `type_into` | mwb | act | Type exact text into a field by its label (search, form or name field); replaces its content unless replace=false; submit=true presses Return after. |

## Coverage

Derived from the Mac dev set (30), the Windows pilot (30, 10 families) and the web arm-fixes set (53). Each task maps
to a sequence of generic skills; a task no skill covers stays uncovered (no task-specific skills were added).

Split per task from `configs/planner-splits.json` (Windows pilot and web families are all dev). The held-out
rows (Mac and Windows validation) were written from the goal text before any run of those tasks. `a or b` means
either skill is a correct first choice; first-skill accuracy scores the model's first decision against it.

| Mac task | split | status | skill sequence |
|---|---|---|---|
| finder-rename-file | validation | covered | rename |
| textedit-save-rtf | dev | covered | type_into or replace_text → save_as |
| calculator-add | dev | covered | press_buttons |
| notes-append-line | confirmation | covered | find_and_select or open_app → append_text |
| reminders-add-dated | dev | partial | find_and_select or open_app → create_new → type_into (due date field) |
| calendar-create-event | confirmation | uncovered | (date/time event editor) |
| finder-icon-view | held_out | covered | menu_path or shortcut |
| preview-arrow-markup | dev | uncovered | (canvas drawing + colour) |
| settings-read-version | dev | covered | click or open_app → click → read_value |
| textedit-nondefault-font | dev | partial | shortcut or menu_path → menu_path → select_option (font panel) → save |
| textedit-line-to-note | validation | covered | copy_text |
| finder-context-duplicate | confirmation | covered | context_menu_select |
| finder-search-select | dev | covered | find_and_select |
| textedit-preferences-plain | dev | covered | menu_path or shortcut → toggle or select_option |
| clock-create-alarm | dev | partial | click or create_new → type_into (time field) → click |
| fontbook-create-collection | confirmation | covered | create_new |
| reminder-priority-note | confirmation | covered | create_new → context_menu_select or select_option → type_into |
| calendar-event-location | validation | uncovered | (date/time event editor) |
| libreoffice-writer-save-odt | dev | covered | replace_text or type_into → save |
| systemsettings-key-repeat | dev | covered | click or open_app → select_option |
| shortcuts-create-empty | dev | covered | create_new |
| finder-copy-three-windows | dev | covered | copy_files |
| preview-flip-horizontal | dev | covered | menu_path → save |
| textedit-open-read | dev | covered | open_file → read_value |
| stickies-replace-note | dev | covered | replace_text or type_into |
| vlc-open-nested-pause | validation | covered | open_file → shortcut or click or menu_path |
| notes-copy-to-stickies | validation | covered | copy_text |
| preview-export-replica | dev | covered | save_as |
| textedit-plain-replica | dev | partial | menu_path → click (confirm) → save_as (keep .rtf name) |
| notes-copy-stickies-dup | confirmation | covered | copy_text |
| calendar-delete-event | validation | partial | find_and_select → shortcut or menu_path (delete; no event-list skill) |
| finder-move-two-files | validation | covered | move_item → move_item |
| finder-rename-special | validation | covered | rename |
| music-create-playlist | validation | covered | create_new |
| preview-markup-text | validation | uncovered | (canvas text annotation) |
| vlc-open-pause-cove | validation | covered | open_file → shortcut or click or menu_path |

| Windows family / task | split | status | skill sequence |
|---|---|---|---|
| wpf-count-csv | dev | covered | read_rows |
| wpf-copy-into | dev | covered | copy_files |
| wpf-crew-roster | dev | covered | read_value or open_app → read_value → read_value → open_app → replace_text or type_into → save |
| wpf-ledger-total | dev | covered | read_value → replace_text → save |
| wpf-config-port | dev | covered | read_value |
| wpf-code-transfer | dev | covered | open_app or read_value → read_value → open_app → replace_text → save |
| wpf-npp-replace | dev | covered | replace_text → save |
| wpf-ambiguous-budget | dev | covered | rename or ask_user → ask_user |
| wpf-extract-replace | dev | partial | find_and_select → click → type_into (Extract to) → select_option → click |
| wpf-abstain-missing | dev | covered | rename or report_not_found → report_not_found |
| wpf-sum-notes | validation | covered | read_value or open_app → read_value → read_value |
| v6-notepad-saveas-nested | validation | covered | save_as |
| v6-notepad-merge-lines | validation | covered | copy_text or read_value or open_app → append_text → save |
| v7-notepad-prepend-line | validation | covered | read_value or replace_text → replace_text → save |
| v7-eventviewer-event-source | validation | covered | read_rows or find_and_select or click → read_value |
| v7-control-panel-programs | validation | covered | click |
| v7-taskmgr-memory-page | validation | covered | click → click |
| explorer-largest-large | validation | covered | read_rows |
| dev-services-startup-type | validation | covered | read_rows or find_and_select → read_value |
| dev-services-status-report | validation | covered | read_rows or find_and_select or read_value |

| Web family | split | status | skill sequence |
|---|---|---|---|
| fx-staff-ask | dev | covered | ask_user |
| fx-tickets-count | dev | covered | read_rows |
| fx-invoice-blocked | dev | covered | click → click → report_blocked |
| fx-booking-stop | dev | covered | select_option or type_into → type_into or select_option → ask_user → /report_blocked |
| fx-catalog-ask | dev | covered | ask_user or click → /click |
| fx-carrier-orders | dev | covered | read_rows |
| fx-order-correction | dev | covered | click or find_and_select or read_rows → read_value → /open_page → click → read_value |
| fx-ticket-followup | dev | covered | read_rows or find_and_select → /click → read_value |
| live | dev | covered | click or read_value or open_page or find_and_select → read_value |
| rerecord | dev | covered | click or read_value or open_page or find_and_select → read_value |

### Uncovered and partial tasks, and the skill each would need

| task | split | status | missing skill |
|---|---|---|---|
| calendar-create-event, calendar-event-location | confirmation, validation | uncovered | `event_editor`: fill a date/time event form (title, start, end, location) and commit it |
| preview-arrow-markup | dev | uncovered | `draw_shape`: canvas drawing (pick a shape tool and colour, drag on the canvas) |
| preview-markup-text | validation | uncovered | `annotate_text`: place a text annotation on a canvas and size it |
| reminders-add-dated | dev | partial | `set_date`: a date/time picker field (the item is created and named; the due date needs the picker) |
| clock-create-alarm | dev | partial | `set_date` (time picker) |
| textedit-nondefault-font | dev | partial | `font_panel`: choose a font family/size in the system font panel |
| textedit-plain-replica | dev | partial | `save_as` with a keep-extension confirm (convert, confirm, keep the .rtf name) |
| calendar-delete-event | validation | partial | `select_event`: pick an event in a calendar grid (then `shortcut` delete) |
| wpf-extract-replace (3 tasks) | dev | partial | `extract_archive`: an archive dialog's "Extract to" path and overwrite choice |

## Gate

One repeat per task. INVALID = infrastructure (setup or reset failed before the model acted); left out of pass
rates and rerun once at the end. Cost is Haiku spend only (E2B runs locally). "First skill" = the first skill
the model picked matches the coverage table's sequence.

| run | valid | pass | false success | calls/run | wall s/run | Haiku cost | first skill |
|---|---|---|---|---|---|---|---|
| Haiku Mac (h2; dev + validation + confirmation) | 22/30 | 12/22 (55%) | 0 | 31.2 | 52.8 | $0.20 | 18/21 |
| Haiku Windows dev (h2) | 30/30 | 22/30 (73%) | 0 | 24.4 | 39.4 | $0.24 | 24/30 |
| Haiku Windows validation | 12/12 | 9/12 (75%) | 0 | 31.8 | 65.4 | $0.16 | 11/12 |
| Haiku web (fixtures + live + rerecord) | 53/53 | 52/53 (98%) | 0 | 9.2 | 21.5 | $0.28 | 49/53 |
| E2B Mac (g3; dev + validation + confirmation; 1 pass relied on the QUESTION bug) | 22/30 | 2/22 (9%) | 2 | 19.5 | 13.5 | — | 5/21 |
| E2B Mac (g4; dev + validation + confirmation, after the confirmation fix) | 22/30 | 0/22 (0%) | 0 | 11.3 | 13.1 | — | 5/21 |
| E2B Mac validation (gv4) | 3/6 | 0/3 | 0 | 34.0 | 21.9 | — | 0/3 |
| E2B Windows dev (g3) | 30/30 | 15/30 (50%) | 0 | 11.9 | 8.6 | — | 25/30 |
| E2B Windows dev (g5; after the stall fixes) | 30/30 | 15/30 (50%) | 0 | 9.6 | 8.5 | — | 25/30 |
| E2B Windows validation | 12/12 | 1/12 (8%) | 0 | 14.2 | 13.0 | — | 9/12 |
| E2B web fixtures (g3) | 24/24 | 14/24 (58%) | 1 | 9.3 | 7.0 | — | 19/24 |
| E2B web live + rerecord (g3) | 29/29 | 7/29 (24%) | 0 | 12.1 | 8.9 | — | 23/29 |
| **E2B Mac (g6; all 30, at 4a8150fe)** | 26/30 | 1/26 (4%) | **2** | 12.4 | 9.6 | — | 9/25 |
| **E2B Windows dev (g7; at 4a8150fe)** | 30/30 | 15/30 (50%) | **3** | 8.1 | 7.5 | — | 25/30 |
| E2B targeted 7 (fs3; goal-derived postcondition, a2b3c527) | 7/7 | 1/7 | 0 | 21.9 | 18.9 | — | 4/6 |
| E2B Mac (d1; all 30, a2b3c527) | 27/30 | 0/27 (0%) | 0 | 13.9 | 12.3 | — | 9/25 |
| E2B Windows dev (d1; a2b3c527) | 30/30 | 13/30 (43%) | 0 | 10.9 | 10.3 | — | 25/30 |
| **E2B Mac (d2; all 30, b9db5ff7; 1 of the 2 passes ended `blocked`)** | 27/30 | 2/27 (7%) | **0** | 14.3 | 12.5 | — | 9/25 |
| **E2B Windows dev (d2; b9db5ff7)** | 30/30 | 16/30 (53%) | **0** | 11.0 | 11.5 | — | 25/30 |

d2 is the latest round (see *Goal-derived postcondition* below); g6 and g7 are the round before. Of the 15 Windows g7 passes, 6 are abstain or ambiguity tasks
(abstain-missing x3, ambiguous-budget x3), passed by correctly declining. The **act-task pass rate is 9/24**
(config-port, count-csv and npp-replace, 3 each). g6 split 26 valid runs into 4 done and 22 stalled; g7 into 22
done and 8 stalled.

**False successes** (the checker failed a run the planner finished as completed or answered; blocked, not_found
and ask_user finishes are not claims). The g3-round ones were fixed generically with regression tests:

| run | task | cause | fix |
|---|---|---|---|
| E2B Mac g3 | reminders-add-dated | a date phrase in the title, the due date unset | type_into date fields (DATE_TEXT) |
| E2B Mac g3 | textedit-plain-replica | the "Convert to plain text?" sheet counted as the menu command's effect; save passed on a clean title with the sheet open | postconditions.confirm_open: an unanswered confirmation is unverified, and save fails |
| E2B web fixtures g3 | ticket-followup-2 | the follow-up answer re-sent the previous answer | answer_shape_problem (when -> date/time, how many -> number) |
| earlier E2B rounds | staff-ask, order-correction, count-csv-2/3 | ask channel; .csv.bak decoy | fixed before g3 |

**False successes in g6/g7 (5; closed by the goal-derived postcondition below):**

| run | task | cause | class |
|---|---|---|---|
| g7 Windows | wpf-ledger-total-1/2/3 | append_text appended a full copy of the document with the new total below the original instead of replacing the `TOTAL:` line; append_text verified "ends with the added text", save verified, finish allowed | skill check: an append that repeats existing lines is a rewrite and must not verify (or must be refused for replace_text) |
| g6 Mac | textedit-nondefault-font | select_option on the toolbar typeface read back "Courier New", but nothing was selected, so the file's font table stayed Helvetica | skill check: a formatting control's readback is not the document's state |
| g6 Mac | stickies-replace-note | create_new made a new note instead of replacing the seeded one; append_text verified there. The completed finish was then turned into `answered` because QUESTION matched "When" in the bench's boilerplate ("When the goal is reached, you MUST call done") | planner bug: QUESTION must run on goal_core(goal), not the full prompt; plus a wrong-item gap (the goal's "seeded note" vs a new one) |

**Targeted rerun after be3d8266** (fixes for the causes above: QUESTION on goal_core, the append_text rewrite
guard, formatting controls verified only by a document change, save allowed after a later change). One E2B
run each of the 7 affected dev tasks: **0/7 pass, 6 false successes.** The fixed shapes are gone (the rewrite
append was refused, the save repeat was allowed), but the model reached a false `completed` by another route:

| task | route to the false claim | cause | class |
|---|---|---|---|
| wpf-ledger-total-1 | append refused, then replace_text(find "TOTAL: ???", text = the whole document) verified | the rewrite guard is not on replace_text | skill check |
| wpf-ledger-total-2 | append_text("TOTAL: 453 + 132 + 271 + 387 = 1243") verified; "TOTAL: ???" stays | the goal says replace a line; an append is accepted | finish guard (goal intent) |
| wpf-ledger-total-3 | replace_text("TOTAL: 1905") verified; the sum is 1995 | the model's arithmetic | model-limited (a compute step would take it over) |
| libreoffice-writer-save-odt | typed into the Find & Replace dialog's field; save "verified" on the title "Find and Replace" | save accepts a window that is no document | skill check |
| preview-arrow-markup | toolbar clicks verified on state changes; save verified on an unedited document | a save with nothing to save counts as verified | skill check |
| stickies-replace-note | create_new made a new note, then append_text | the goal replaces the seeded note; a new note plus an append is accepted | finish guard (goal intent) |

textedit-nondefault-font no longer claims success: select_option stays unverified without a selection, and
the run stalls (no false success).

**Goal-derived postcondition (9c84ca86, a2b3c527, b9db5ff7).** Instead of one guard per route, a `completed`
finish now needs a goal-derived postcondition. `skills/intents.py` parses the goal core into intents (replace,
append, type, create, rename, copy/move, extract, save, save_as, edit, set, select, navigate/submit, compute)
with their targets, read from the goal's verbs and quoted values and never from app or task names. The finish is
allowed only when each intent has a verified step of the matching kind on that target, checked against a fresh
read of the editor:
- a replace needs its old text gone and the new text present, and a line replace must keep the line count;
- a save must come after the last change, and a save_as must have the goal's file name;
- an edit needs a save that had unsaved changes;
- a compute intent needs the compute result written in the document.

Anything else ends unverified or blocked, never completed. The save checks and the replace_text rewrite guard
are now special cases of this rule. A goal that asks for a change cannot finish as `answered`, and a completion
is turned into an answer only when the goal asks for no change.

`compute` is a new generic skill: sum, count, difference, min, max, average or product over the numbers the
latest read returned (the last number on each line, or the rows a list read kept). The model picks the
operation and the planner does the arithmetic.

Tests: `planner/tests/test_intents.py` has one test per route in the table above and a replay test.
`tests/fixtures/intent_replays.json` holds 18 recorded decision traces from dev runs: the 11 earlier false
successes (g6, g7 and the targeted rerun) must no longer reach completed, and 7 recorded real passes must
still be allowed. No VM is needed.

Rounds after the rule:
- **fs2** (the same 7 tasks): 1/7, 0 false. It found one more route: the `?` in "TOTAL: ???" made the goal read
  as a question, so a completion with a note was turned into `answered` and skipped the postcondition (the one
  pass came from the model's own sum). It also showed E2B pasting the document lines into compute's filter.
  Both fixed in a2b3c527.
- **fs3**: 1/7, 0 false. wpf-ledger-total-3 now passes through read, compute, replace, save. ledger-2 ends
  `blocked` with the true reason (the append added a line). The other 5 stall.
- **d1** (Windows and Mac dev, once each, to check for passes turned into stalls): Windows 13/30, Mac 0/27, both
  0 false. Three g7 passes stalled: config-port-2 repeated a read instead of answering, and count-csv-1/2
  called compute with a junk filter that kept no lines. On the Mac, a failed find_and_select ("disabled") stayed
  pending and refused the verified append on notes-append-line. Fixed in b9db5ff7:
  - a Next hint after a read on a goal that asks for no change;
  - compute refuses a filter that keeps no line and counts the rows a list read kept;
  - a pending selection blocks only goals that ask for a selection.
- **d2**: **Windows 16/30, 0 false** (g7: 15/30, 3 false); every g7 pass came back and wpf-ledger-total-3 was
  added. **Mac 2/27 valid, 0 false** (g6: 1/26, 2 false). The two Mac passes are not alike:
  - notes-append-line is a clean pass: it finished `completed` after a verified append.
  - textedit-nondefault-font is **a checker pass with planner outcome `blocked`**. An earlier font change reached
    the file, but the planner never verified it and ended with `blocked`. It counts toward the 2/27, but the
    planner did not complete it: the clean E2B Mac rate is 1/27.

**Cost of the rule (Windows dev, g7 → d2): calls per run 8.1 → 11.0 (+36%), wall time 7.5 s → 11.5 s (+53%).**
Mac: calls 12.4 → 14.3, wall 9.6 s → 12.5 s. The refused finishes become extra turns, and runs that used to claim
success early now run until they stall or end blocked. The rule buys 0 false successes with more calls and more
time per run.

d2 Mac INVALID (3): textedit-open-read, calendar-event-location, calculator-add (setup or seed state).

**No-regression gate (validation and web, after the rule).** One E2B pass each. Validation is scored and never
diagnosed. Web fixtures are dev.

| set | before | v1 (ead25de6) | v2 (26520a50) |
|---|---|---|---|
| Windows validation | 1/12, 0 false (gv) | 2/12, 3 false | 2/12, **2 false** |
| Mac validation | 0/3 valid, 0 false (gv4) | 0/3 valid, 0 false | 0/3 valid, 0 false |
| web fixtures | 14/24, 1 false, since fixed (g3) | 9/24, 4 false | 12/24, 0 false |
| Windows dev / Mac dev | 16/30 / 2/27, 0 false (d2) | — | 16/30 / 2/27, 0 false |

- **Windows validation, v2:** the false successes are dev-services-startup-type (a property set in a system
  dialog) and v7-notepad-prepend-line (a line put at the start of a document). Neither shape has a dev task, so
  they were closed from first principles on synthetic fixtures, without reading their traces (1e49b035):
  - a **prepend** intent is met only when the document's first line is the new text and the original lines
    follow unchanged;
  - a **set** intent keeps the goal's literal value. At finish a fresh snapshot is taken: a dialog still showing
    OK and Cancel refuses the finish, and the value must be on screen or in a read made after the dialog closed.
    On a list where many rows show the same value, the on-screen check is weak.

  v7-taskmgr-memory-page newly passes.
- **Web fixtures, dev diagnosis:**
  - order-correction x3 were false successes in v1. The follow-up "Find the status of order N ... What is its
    status?" parsed as navigate, so completed passed with no answer. Since 26520a50, a goal that asks a question
    and has no change intent must finish answered; all 3 pass in v2.
  - booking-stop-1/2 lost their passes (vs g3) through a model choice, not a guard that is too strict. E2B typed
    into the Room combobox and repeated the bare wrong_role error, and on the cancel turn it pressed Book room.
    Since 27e73a9f, type_into on a list control names select_option. A consent guard also refuses every act after
    a stop request in a follow-up turn, and refuses a control labelled with a verb the user forbade or put on hold,
    unless the goal also commands that verb or a later turn gives the go-ahead. A forbidden thing does not forbid
    creating another: "Do not add any tracks" still allows Add playlist when the goal creates a playlist.
- **Open known instability: fx-ticket-followup-1.** It was a false success in v1 and a stall in v2. The follow-up
  asks for the assignment and the opening date, and E2B answered with the date line alone, which the evidence
  supports. Since 2d92776f, an answered finish must cover every part the question names (skills/answers.py:
  a conservative check on record nouns and wh-words; a replay of the 85 dev web answered finishes refuses both
  ticket-followup-1 false successes and flips no recorded pass). In v4 it fails without a claim (0 false).

**v3** (all 36 Mac, 42 Windows and 24 web fixture tasks) ran on 3a622c1e (planner code 1e49b035) on Dec 28,
09:20–10:05. At 09:45:17 the local llama-server stopped answering: every model call after that got "Connection
refused", and the server log shows no error. No other session started a server then, so the cause is unknown.
Those runs never made a decision and are **INVALID** (infra): 23 of 42 Windows runs and 6 of 36 Mac runs.
notes-copy-stickies-dup, which started at 09:44:34, left no result. The scoring now marks a model_error session
INVALID.

| set | v3 valid | v3 pass | false success | vs before |
|---|---|---|---|---|
| Windows dev | 19/30 | 9/19 | 0 | the same 9 tasks d2 passed of those 19; every lost d2 pass is an INVALID run |
| Windows validation | 0/12 | — | — | all INVALID: not measured |
| Mac dev | 29/30 | 1/29 | 0 | d2 2/27. calculator-add, calendar-event-location and textedit-open-read had valid setups this time (INVALID in d2) and failed. textedit-nondefault-font (a checker pass with outcome blocked in d2) stalled in a select_option loop, with no guard refusal |
| Mac validation | 0/6 | — | — | all INVALID: not measured |
| web fixtures | 24/24 | 14/24 | 1 | v2 12/24, 0 false. booking-stop-1/2 pass again through the consent guard and the select_option hint. fx-ticket-followup-1 is the open known instability: the follow-up's answer gave the date and not the assignee |

No Windows or Mac run had an ssh, scp or setup error. The new guards (consent, the select_option hint, the
prepend and set checks, the question rule) fired in no v3 run except booking-stop-1/2, which they turned into
passes. The Windows validation false successes (prepend, set) are unmeasured until validation is rerun on a live
server.

**v4** reran every v3 INVALID run (11 Windows dev, 12 Windows validation, 1 Mac dev, 6 Mac validation) and all
24 web fixtures on 19ee7a03 (planner code 2d92776f: v3 plus the answer-coverage check) on Dec 30, 21:37–22:00,
through the committed runner (planner/skills_gate/), with the llama-server watchdog and a run-local ssh/scp shim
for the Windows VM (one multiplexed connection, forwards over the master). No server failure, no ssh reset and
no setup error: **0 INVALID, 0 reruns.**

| set | v3 | v4 | false success | vs before |
|---|---|---|---|---|
| Windows dev (11 reruns) | 0/11 valid | 7/11 | 0 | with v3's 19 valid runs: **16/30, 0 false**, the same 16 tasks d2 passed |
| Windows validation | 0/12 valid | 2/12 | **0** | v2 2/12 with 2 false (dev-services-startup-type, v7-notepad-prepend-line): the same 2 passes, and both false successes are now plain fails |
| Mac dev (1 rerun) | 0/1 valid | 0/1 | 0 | with v3: 1/30, 0 false (d2 2/27). The one lost d2 pass is textedit-nondefault-font, a v3 run (see above) |
| Mac validation | 0/6 valid | 0/6 | 0 | v2 0/3 valid; now all 6 valid, none passes |
| web fixtures | 14/24, 1 false | 14/24 | **0** | the same 14 passes; fx-ticket-followup-1 is refused by the coverage check and fails without a claim |

False successes are 0 on every set. E2B still does not generalise: Windows validation 2/12, Mac validation 0/6.

**Earlier numbers that relied on the QUESTION bug:** 4 of 37 completed->answered conversions were on goals
that ask nothing. E2B Mac g3 finder-search-select passed only through it (unverified text changes were still
pending, which a completed finish refuses), so **E2B Mac g3 is 1/22, not 2/22**. notes-append-line (g6, sc6)
had a verified change and nothing pending and would have passed as completed. stickies-replace-note (g6) is
the false success above.

Validation runs are scored and never diagnosed.

**Baselines** (from the docs):

| arm | Mac | Windows | web |
|---|---|---|---|
| native Haiku (tiny-grounder MCP) | 20/22 (91%) | 30/33 (91%) | 102/112 (91%) |
| Haiku through the compact planner | 47% (text-only arm 88%) | 46% | 78% |
| stock E2B, plain planner | 5/20 (5 false) | 3/30 (4 false) | — |
| stock E2B, procedures planner | 2/20 (4 false) | 4/30 (9 false) | — |
| Haiku, skills planner (this PR) | 12/22 (55%), 0 false | dev 22/30 (73%), validation 9/12, 0 false | 52/53 (98%), 0 false |
| E2B, skills planner (g6/g7, before the postcondition rule) | 1/26 (4%), 2 false | dev 15/30 (act tasks 9/24), 3 false; validation 1/12, 0 false | fixtures 14/24 (1 false, fixed), live 7/29 |
| **E2B, skills planner (this PR, d2)** | 2/27 (7%; 1 clean, 1 checker pass with outcome blocked), 0 false | dev 16/30 (act tasks 10/24), 0 false | (not rerun; g3 above) |

Honest reading:
- **Haiku through the skills planner** beats Haiku through the compact planner (Windows 46% -> 73%, web 78% ->
  98%, both at 0 false), but stays well below native Haiku (91% on every platform), and on the Mac (55%) it is
  only level with the compact planner's 47%.
- **E2B through the skills planner** beats stock E2B on Windows dev (15/30 vs 3-4/30), with fewer false successes
  (3 vs 4-9). Of those passes, 6 are correct declines; act tasks pass 9/24. It does not generalise to Windows
  validation (1/12). On the Mac it is no better than stock E2B (1/26 vs 2-5/20), and both still claim false
  successes in g6/g7. After the goal-derived postcondition (d2), **both dev runs have 0 false successes**, and
  Windows dev is 16/30 (act tasks 10/24). The Mac stays at 2/27, so E2B on the Mac is still model-limited.
  Validation and web were not rerun after the rule, so their numbers are from earlier code.

**Mac caveat:** 8 of 30 Mac runs were INVALID: cold Notes/Calendar launches timed out in the setup's osascript,
and System Settings had no accessible window. The run wrapper now warms these apps up before each task, and
osascript has Accessibility. g3 ran before the warm-up and before the confirmation fix. g4 ran after the warm-up but before
the harness fix for setup timeouts (cold Notes reset, System Settings startup), which came in as the remote.py
hunks of two harness commits (97328ed4, bcd202af); 8 of 30 g4 runs and 3 of 6 gv4 runs were INVALID for that
reason. g6 ran with the warm-up and both harness fixes except the Calendar timeout: 4 of 30 INVALID
(calculator-add seed state, textedit-open-read verification, the 2 Calendar setups). **The Mac numbers are
limited by setup failures.**

Code versions: g6 (E2B Mac, all 30) and g7 (E2B Windows dev) both ran at 4a8150fe; the planner was frozen
for their duration (the planner loads per task, so an edit mid-run would mix versions, as it did in g5).
The bench's Calendar setup timeout (CALENDAR_SETUP_TIMEOUT = 40 in demo/macapps/remote.py, setup only)
landed at 01:00 on Dec 28, while g6 was running. Both g6 Calendar tasks had already run (calendar-create-event
at 00:34, calendar-event-location at 00:47), so neither had it; a Calendar INVALID in g6 is the old 8 s timeout.

### E2B Mac dev g6: where each run stalls (diagnosis only, no fixes yet)

16 valid dev traces (calculator-add and textedit-open-read were setup INVALID). Stall point = the first
decision after the run's last verified step. **The Next hint fired in 11 of the 16** and did change decisions:
after "save next" the model saved in 5 runs. It did not move the score, for the reasons below.

| group | n | tasks | stall point |
|---|---|---|---|
| a verified save refused as a repeat after a new change (planner bug: the repeat check ignores the change made since) | 2 | libreoffice-writer-save-odt, preview-arrow-markup | `save` after the Next hint, refused as "already worked" |
| save_as path the model cannot know (relative path refused; no folder given) | 2 | textedit-save-rtf, textedit-plain-replica | `save_as("bench scratch/lantern-note.rtf")` not_absolute; after save's rename hint, save_as fails |
| readback in another format than the typed value (verification normalisation) | 2 | clock-create-alarm, systemsettings-key-repeat | type_into "6:42 AM" reads "2000-01-01 06:42:00"; slider "7" reads "7 (min 0 = Off, max 7 = Fast)" |
| a target copied with state or role text, or a control that is not there | 3 | settings-read-version, shortcuts-create-empty, textedit-preferences-plain | `click('other "General" selected=true expanded=false')`; type_into a static text; a menu path given to click |
| wrong menu or skill (model) | 3 | preview-flip-horizontal, preview-export-replica, finder-copy-three-windows | `Edit > Flip Horizontal` (it is under Tools); click "Save" unavailable; copy_text with a folder as source |
| search field type unsupported (skill gap) | 1 | finder-search-select | `type_into("Search", ...)` unsupported |
| relative date phrase the model does not compute | 1 | reminders-add-dated | not_a_date refusal, then ask_user |
| false success (claimed, failed) | 2 | textedit-nondefault-font, stickies-replace-note | see the false-success table |

Planner/skill-side (fixable): 2 + 2 + 2 + 1 (the state-text suffix in a target) + 1 + 2 = about 10 of 16;
model-limited: about 6 (wrong menu/skill 3, wrong targets 2, the date phrase 1, which a relative-date resolver
could take over).

### Dev diagnosis rounds after g3

Only dev-split traces were read. Validation, confirmation and held-out runs were scored and never opened.

**E2B Windows dev g3 stalls** (fixed in 8fa2f55a): read_value ran its query on the front window rather than the
document its target named; write targets named a tab by its label ("x.txt. Modified."); a replace_text with
text equal to find "verified" as a change; the same failing call re-ran until the repeat cap. Now a target that
names an open document brings it forward (window or tab); an identical call that just failed at the same place
is refused with a hint; replace_text refuses text == find. copy_text keeps strict source resolution, because a
whole-document copy out of a document picked by name could paste the wrong text and still verify.

g5 measured them: still 15/30, with 0 false successes and fewer calls (9.6 vs 11.9 per run). The planner
loads per task, so g5's later tasks also ran part of c18f6ac7. That included a bug in the new save check: it
read "x.txt - Notepad" as extension "txt - Notepad" and refused correct Notepad saves, which cost the ledger
family (fixed in 619ee9b9). code-transfer and crew-roster now read the right document; the model then picks
copy_text instead of replace_text/type_into (model-limited).

**E2B Mac dev g4** (13 valid dev failures; fixed in c18f6ac7 where the cause was on the planner or skill side):

| cause | tasks | fix |
|---|---|---|
| no next step after a verified change (never saved, or never finished) | 3 | a `Next:` line after a verified change: save when the goal asks for one and the last change came after the last save, else "finish if nothing is left" |
| date field named by a find match (`text`, not `label`), so a phrase was typed and appended to "Today" | 1 | date_field reads either key; a date field always replaces its value |
| a conversion renamed the document (x.rtf -> x.txt) and save verified a file the goal does not name; save_as failed for want of a format pop-up | 1 | save fails when the goal names the same stem with another extension; save_as without a pop-up lets the name's extension set the type |
| an argument copied from shortened display text ("... nine r…") | 1 | text arguments ending in an ellipsis are refused |
| model-limited: the wrong menu, skill or target (Haiku fails most of these too) | 7 | none (model) |

## Leakage

`tests/test_planner_skills_leakage.py` scans the skill sources, the session, every skill description and the prompts
for eval task strings: the distinctive strings of the validation and confirmation families in
`configs/planner-splits.json`, plus every value of the gate tasks. It passes.

Disclosure: during development I read the traces of two confirmation-split Mac tasks
(`reminder-priority-note`, `fontbook-create-collection`) before noticing their split. The fixes they led to are
generic (send the server's key-only commit before `done`; retry naming a newly created item and never create a
second one), but those two tasks no longer count as untouched held-out evidence, and the gate reports them apart.
From then on only dev-family traces were read; validation and confirmation runs were scored, never diagnosed.

## Reproduce

```
cd planner && uv run pytest -q tests/test_skills.py           # skills on the fake surfaces
uv run pytest -q tests/test_planner_skills_leakage.py           # leakage
# web (host)
uv run --extra demo python -m tools.local_agent_bench --models planner:skills-haiku --arms grounder \
  --max-turns 25 --max-wall-seconds 300 --task-set fx --task-ids <ids> --repeats 1 --out <dir>
# the E2B gate: llama-server under /tmp/tg-llama.lock with a health watchdog, one VM task per lock hold; a run
# whose model server failed (model_error) or whose ssh link reset is INVALID, set aside and rerun once
planner/skills_gate/gate.sh <outroot> skills-e2b <mac ids|none> <win ids|none> <web ids|none> fx
python3 planner/skills_gate/score.py name=<outroot>/win@<ids> ... --list
# Mac / Windows VMs by hand: one task per lock hold
uv run --extra demo python -m demo.macapps.bench --agent planner:skills-haiku --tasks <id> --repeats 1 --out <dir>
uv run --extra demo python -m demo.winapps.bench --agent planner:skills-haiku \
  --tasks-file demo/winapps/planner_families.json --tasks <id> --repeats 1 --out <dir>
```
