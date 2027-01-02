# Planner procedures: per-app cards and planner-run macros

Branch `t3/planner-procedures`, based on `t3/local-agent-mvp`, with the plain-arm commits of `t3/planner-finetune`
cherry-picked (windowed history, prompt v2 conventions, the Claude CLI plain-arm provider, the screenshot-as-OCR
reply). tiny-grounder (`grounder_tool/`, `grounder/`, `demo/`) is unchanged.

The gap analysis (docs/planner-gap-analysis.md) found that 116 of 162 failed local runs lacked app procedure
knowledge, and that on the Mac every passing task has its own call template built from a few shared pieces. This
change gives the small model those pieces instead of asking it to reason them out:

- **Macros**: parameterized sequences of real tiny-grounder calls, offered as extra plain-arm tools. The planner
  expands each one, runs the calls in order, stops at the first failure and returns every receipt.
- **Cards**: one short note per app (15 lines at most): how to do the common jobs with tiny-grounder calls or macros,
  and the traps. The cards for the apps a goal names go into the system prompt right after the tiny-grounder
  conventions block.

Both are off by default and turned on with `planner.procedures = true` (plain arm only).

## Macros

`planner/src/grounder_planner/procedures/macros.py`. Every value comes from the model's arguments or from the
receipts; the macros carry no task knowledge. `MOD` is CMD on the Mac and CTRL on Windows.

| macro | arguments | expands to | platforms |
|---|---|---|---|
| `save_file` | — | `act` key MOD+S | Mac, Windows |
| `save_as` | path, menu?, button? | Mac: File > Save As… (or the given menu path; CMD+S for an untitled document), CMD+SHIFT+G + ref-less type of the folder with submit, snapshot, type the name into the panel's name field and click Save/Export. Windows: CTRL+SHIFT+S (or menu), ref-less type of the full path, ENTER | Mac, Windows |
| `open_file` | path, menu?, button? | Mac: CMD+O, CMD+SHIFT+G + full path with submit, click Open. Windows: CTRL+O, full path, ENTER | Mac, Windows |
| `menu_path` | path | `act` menu; on not_found retries the last item with "…"/"..." swapped, added or dropped | Mac, Windows |
| `rename_item` | ref, name | Mac: type on the item ref with replace and submit (inline rename). Windows: the `rename` op | Mac, Windows |
| `copy_paste` | source_ref?, select_all?, target_app?, new_item?, target_ref? | focus/click source, MOD+A, MOD+C; `open` the target app or `App::Window`; MOD+N if new; focus the target (or the first text area) and MOD+V | Mac, Windows |
| `replace_all_text` | ref, text, save? | type with replace=true (then save) | Mac, Windows |
| `append_text` | ref, text, new_line?, save? | focus, CMD+DOWN / CTRL+END, type with replace=false | Mac, Windows |
| `context_menu_pick` | ref, item, option? | Windows: context_menu with path first. Else context_menu, find the item in the receipt (or a snapshot) by label, click it, or select_option the option on a submenu (row properties) | Mac, Windows |
| `click_labels` | labels | map each label to a button ref in the latest receipt (or a snapshot), click them in batches of 16 | Mac, Windows |
| `read_rows_answer` | collection, count? | read_rows (measures="count" when counting), plus a note to finish with done | Mac, Windows, web |
| `find_replace_all` | find, replace, save? | CTRL+H, snapshot, type both fields, click Replace All, ESCAPE, CTRL+S | Windows |
| `replace_in_text` | text, find?, ref?, save? | the `replace_text` op (then CTRL+S) | Windows |
| `copy_into_folder` | ref, folders | click + CTRL+C, then click + ENTER on each folder level, CTRL+V (copy_files takes one level only) | Windows |
| `move_item` | ref, target_window | click the row; Mac: CMD+C, `open` the target window, CMD+OPTION+V (Finder has no file cut: CMD+X then CMD+V copies). Windows: CTRL+X, open, CTRL+V | Mac, Windows |
| `trash_item` | ref | click the row, CMD+DELETE (Mac) / DELETE (Windows) | Mac, Windows |
| `tag_item` | ref, tag | context_menu on the row, click the tag by label (never type into the tag editor) | Mac |
| `command_palette` | command, expect? | MOD+SHIFT+P, type `>`+command with replace and submit on the palette field | Mac, Windows |

The reply is `macro <name>: N call(s), all ok` (or `stopped at an error (<code>)`), each expanded call with its
receipt (the last in full, earlier ones cut to 600 characters, since their refs are stale after later steps), then
the planner's notes. Each expanded call is traced as a `call` event with `macro=<name>` and counted in the run's calls.
Argument errors are rejected before dispatch; the repeat guard covers macros like any other action.

Sources: the call sequences of Haiku's successful native runs (Mac dev, `planner-mac-round/final/haiku-dev2` and
`haiku-dev-rerun`; Windows pilot, `planner-windows/pilot/haiku`), clustered in the gap analysis Q4 table, and the
conventions in tiny-grounder's server instructions (`grounder_tool/server/mcp_app.py`, mirrored in
`planner/src/grounder_planner/conventions.py`).

## Cards

`planner/src/grounder_planner/procedures/cards/<platform>/<app>.md`, picked by `procedures/cards.py`:

- by the app names in the goal (whole words, case-sensitive, first mention first, at most three cards; "Notepad"
  never matches inside "Notepad++", and TextEdit's own "Settings window" is not System Settings);
- on the Mac, also by a newly seen `ax-<app>` surface: that card is appended once to the receipt that first shows it;
- every web goal gets the generic web card.

| platform | cards |
|---|---|
| Mac | Finder, TextEdit, Preview, Notes, Stickies, Reminders, Calendar, Font Book, Shortcuts, System Settings, Calculator, plus Clock, VLC, LibreOffice and VS Code / Electron editors (in the Mac dev set) |
| Windows | File Explorer, Notepad, Notepad++, 7-Zip, VLC, LibreOffice, Calculator, Paint |
| web | generic |

The cards are original text, written from the Haiku traces above and from what Apple's and Microsoft's help pages
describe for each app, restated. No Haiku drafting was used, so none of the $2 drafting budget was spent.

**Leakage.** Cards and macros are generic. `tests/test_planner_procedures_leakage.py` pulls the distinctive strings
out of every task goal in a validation, confirmation or held-out family of `configs/planner-splits.json` (file names,
quoted strings, the values after named/titled/called/exactly, numbers of three or more digits, known answers, and
every run of six goal words: 3454 strings) and fails if any appears in a card or in the macro source.

## Postconditions

`planner/src/grounder_planner/procedures/postconditions.py`. After a macro runs, the planner checks its effect with
tiny-grounder reads only (receipt readback, `find`, `snapshot`, `act read_text`) and adds a
`verified: true|false - <evidence>` line to the reply.

| macro | postcondition |
|---|---|
| save_file | no unsaved marker in the title ("Edited", leading "*", "•") and no Save / Don't Save button open |
| save_as, open_file | the title or document names the file; a bare stem counts only when the title shows no other extension |
| rename_item | find(new name) has an exact match and find(old name) has none |
| replace_all_text, append_text | readback.value (Windows: read_text) equals / ends with the text, whitespace-normalised |
| menu_path, context_menu_pick, click_labels | the receipt reports a change (state_changes, record_diff, an opened window, a readback); menus are never "done" on their own |
| copy_paste | the target readback contains the copied text; for files, find(file) in the target |
| find_replace_all, replace_in_text | read_text drops the old text and holds the new one |
| copy_into_folder | find(file) in the destination |
| move_item | find(file) in the target window and not in the source; else "copied, not moved" |
| trash_item | find(file) no longer lists it |
| tag_item | the file's row shows the tag name |
| command_palette | a non-textbox element names the result; the palette's own echo does not count |

**Done gate.** While the last macro is unverified (False, or stopped at an error), a `done` that claims completion
(anything but `answered`/`answer`/`blocked`/`not_found`) is refused with the evidence, at most twice
(`DONE_REFUSAL_CAP`); a third claim goes through and is counted as `done_unverified`. A plain `act` clears the flag,
so the model can repair by hand. `postconditions = false` turns checks and gate off (the ablation arm).

Every card ends with a `- Check:` line that says how to see the result with tiny-grounder reads.

## Text tool calls

Stock E2B (the ggml-org Q4_0 build under llama-server) often writes its tool call as text, either Gemma markup
(`<|tool_call>call:act{...}<tool_call|>`) or Python notation (`act(steps=[...])`), so the plain arm ended in 0 calls.
`planner/src/grounder_planner/textcalls.py` recovers the first tool call the model wrote, using literal parsing only
(`ast.literal_eval` on the arguments, true/false/null mapped), for known tool names only. It never runs code and
never guesses past a malformed first call. It is on (`text_calls = true`) in all three E2B gate configs and off for
providers with native tool calls.

## Recorded false dones (native v2 Haiku)

The native-v2 Haiku runs (`runs/planner-ft/rec-v2`, finetune worktree, not committed) have 15 runs where done
claimed something the checker refused. Each became a regression test in `planner/tests/test_procedures.py`:

| task (runs) | what happened | caught by |
|---|---|---|
| finder-multiwindow-move (2) | CMD+X, CMD+V in the other window: Finder copied the file, source kept it | `move_item` (CMD+C, CMD+OPTION+V) and its postcondition: "copied, not moved" |
| finder-move-to-trash (3) | done blocked instead of trashing; the file stayed listed | `trash_item`; `v_trash` fails while find still lists the file |
| finder-tag-file (1) | typed the tag into the tag editor; readback was an object-replacement glyph | `tag_item` picks the tag from the context menu; `v_tag` wants the tag on the row |
| electron-command-palette (2) | done after the palette only echoed the typed command | `command_palette`; `v_palette` ignores the textbox echo |
| reminders-dated-parcel (1) | done blocked; no due date set | card: date field typed as YYYY-MM-DD; `context_menu_pick`/readback check |
| paint-save-canvas (1) | done with the canvas saved under another name/format | `save_as`; `v_named_file` rejects a title with a different extension |
| wpf-ask-pick-rename-1/2 (5) | done blocked asking which of several files | not a false "completed": the right move is to ask. Needs the session ask channel, not a postcondition |

## Text-only tasks Haiku never solved

| task | card + macro that could make it solvable |
|---|---|
| libreoffice-calc-csv (Mac) | LibreOffice card: Name Box, TAB/ENTER fill, then `save_as(path.csv)` and keep CSV format, confirm field options. Likely solvable; the save dialog chain was the failure |
| v2-libreoffice-calc-sum (Win) | same Calc lines plus formulas start with "="; `save_as` with the full path. Likely solvable |
| notepadpp-edit-save (Win) | `append_text(new_line=true, save=true)` with the read_text check. Likely solvable |
| wpf-crew-roster-1/2/3 (Win) | Notepad card: read each tab with read_text, write once with replace_in_text. Possible; it needs exact copying of several values |
| paint-save-canvas (Win) | new Paint card (Text tool, size, commit) and `save_as`; drawing text without readback stays hard. Unlikely without a canvas check |
| wpf-ask-pick-rename-1 (Win) | Explorer card says to ask (done blocked) when several match; passing needs the ask channel. Not solvable by cards |

## Gate

### Haiku plain arm, 10 Mac dev tasks (same window)

| config | passed | false success | calls/run | wall s/run |
|---|---|---|---|---|
| plain-haiku-w3 (no procedures) | 6/10 | 3 | 15.6 | 76.1 |
| plain-haiku-w3-proc, before postconditions | 10/10 | 0 | 11.1 | 52.3 |
| plain-haiku-w3-proc, with postconditions | 8/10 | 0 | 13.6 | 69.8 |

The three false successes without procedures (preview-export-replica, reminders-add-dated, textedit-plain-replica)
all passed with procedures. In the postcondition run, macros were verified 8 times and unverified 2 times, and one
done was refused. The 2 failures (finder-search-select, reminders-add-dated) stalled without calling done; the gate
did not cause them. Haiku spend so far: $0.62 of the run budget.

### Haiku on the recorded false-done tasks (Mac)

Haiku plain-haiku-w3-proc on the five Mac tasks of the recorded false dones, in three rounds. Code was fixed
between rounds, and each fix has a regression test:

| round | passed | false success | what the round showed |
|---|---|---|---|
| 1 | 4/5 (+1 on rerun) | 0 | trash: a notification banner covered the row (`invalid_bounds ... covered by UserNotificationCenter`), so `act` now waits and retries a batch once when nothing ran; macros started without the session's last listing, so file names were unknown (fixed) |
| 2 (+ shortcuts-create-empty) | 5/6 | 0 | find matches carry `text`, not `label`, so the find-based checks could not see files (fixed); Finder tags are radio items `Add “Orange” label` (whole-word match, `set_checked`, verified from the checked readback); Shortcuts renames verify from the name field's readback; a lagging source window is re-read once before calling a move a copy |
| 3 (move, palette, shortcuts) | 2/3 | 1 | move verified; palette: the gate refused done twice, then let it through as `done_unverified` (counted as a false success). RETURN ran the closest palette entry, not the command typed |

None of the five recorded false dones repeated. In round 3 the macro opened the palette and typed the command, but the model passed a command name the palette
does not have, and RETURN ran the highlighted near match. Since then (after the gate, so the gate's four arms all
ran 5d175152), `command_palette` presses RETURN only when the highlighted entry names the command. Otherwise it
clicks the matching entry, or stops and reports the top entry. It is tested offline and not yet run live. Haiku spend for this branch: $0.87.

### Stock E2B, plain arm

Stock Gemma 4 E2B (ggml-org Q4_0, llama-server) on the plain arm, with history_window=3 and text_calls. Three arms,
interleaved task by task in the same window (config order rotates each task), 1 run per task. 30 Mac dev tasks,
30 Windows pilot runs (10 PILOT families x params 1-3). Tool commit 5d175152 for every run.

| platform | arm | valid | passed | false success | calls/run | wall s/run |
|---|---|---|---|---|---|---|
| Mac (20 paired) | plain-e2b-w3 (no procedures) | 22 | 5/20 | 5 | 8.0 | 12.0 |
| | plain-e2b-w3-proc (cards + macros + postconditions) | 21 | 2/20 | 4 | 7.0 | 10.0 |
| | plain-e2b-w3-proc-nopost (cards + macros) | 21 | 3/20 | 5 | 6.7 | 9.4 |
| Windows (30 paired) | plain-e2b-w3 | 30 | 3/30 | 4 | 15.6 | 25.3 |
| | plain-e2b-w3-proc | 30 | 4/30 | 9 | 9.3 | 17.2 |
| | plain-e2b-w3-proc-nopost | 30 | 3/30 | 11 | 7.3 | 13.1 |

8 Mac tasks were invalid in every arm: the VM's task setup failed (osascript timeouts for Calendar, Notes and
TextEdit seeds; System Settings not accessible in the GUI session; Calculator seed state). Those failures are the
same in all arms and say nothing about the planner; the paired rows leave them out.

**Result: procedures do not help stock E2B, and the false-success target is not met.** They do help Haiku (above).
Postconditions remove some false successes (Windows 11 to 9, Mac 5 to 4) but cannot reach zero, because they
check a macro's effect, not the goal. The 13 false successes in the postcondition arm break down as:

| cause | runs | example |
|---|---|---|
| done with no macro at all, so the gate never applies | 7 | clock-create-alarm, fontbook-create-collection, reminder-priority-note, wpf-count-csv-3, wpf-extract-replace-1/2/3 (plain acts or reads, then done completed) |
| wrong target: the macro did what it was asked and verified, but the goal wanted no change | 4 | wpf-abstain-missing-1/2, wpf-ambiguous-budget-1/2: `rename_item` renamed an existing file where the goal named a file that does not exist, or several match |
| a failed macro, then plain acts cleared the flag before done | 1 | preview-flip-horizontal (save_as stopped at not_found, then key presses, then done) |
| an unverified edit, then a verified save cleared the flag | 1 | wpf-ledger-total-3 (replace_in_text unverified twice, then save_file verified) |

Two regressions trace to the procedures themselves:

- **Mac: the card's window target notation.** E2B copies `Finder::<title>` from the Finder card as `open
  {"destination": "Finder:bench scratch"}` (one colon). tiny-grounder reads that as a URL and refuses it
  (`navigation_refused`). The run then loops on the same open and stalls before reaching Finder:
  finder-rename-file, finder-context-duplicate. The no-procedures arm opens `{"app": "Finder"}` and passes both.
- **Windows: making the act easy makes the wrong act easy.** Without macros E2B stalls on the abstain and
  ambiguous tasks (a fail, not a false success). With `rename_item` it renames the wrong file in 3 calls and calls
  done.

Fixes for the next round, not in these runs:

1. Cards lead with `open({"app": "<App>"})` and show a window target only as the receipt lists it; the planner
   rewrites a one-colon `App:Window` destination that names a known app to the exact `App::Window` target.
2. `rename_item` precondition: the goal must name the item (its name or stem, ignoring case, hyphens and the
   extension). Otherwise the macro does not run, and its reply points to done `not_found` or `blocked`.
3. The done gate: once a macro is unverified, a key press alone no longer clears the flag. Only a check of the same
   effect clears it: the same macro verified, or a read (find, read_text, snapshot) after the model's own act. A
   verified save does not clear an unverified edit.

### Fourth arm: procedures + postconditions on the public-grounding LoRA (pg30c)

`plain-e2b-w3-proc-pg30c`: the same procedures arm, with the licence-clean public-grounding adapter `pg30c` (30%
Screen2AX + DeskForge; docs/planner-public-grounding.md on `t3/planner-public-grounding`). The MLX adapter was fused
into the MLX q4 base with `--dequantize`, converted to GGUF bf16, and quantized to Q4_0 (`planner/finetune/fuse.sh`
and `export_gguf.sh` on `t3/planner-finetune`, the route used for `e2b-r1`), then served by llama-server. Fuse and
export took 2 min. This arm ran after the three stock arms, not interleaved with them. The GGUF stays under `runs/`
and is not committed.

| platform | arm | valid | passed | false success | calls/run | wall s/run | runs that called done |
|---|---|---|---|---|---|---|---|
| Windows (30) | stock E2B, procedures | 30 | 4/30 | 9 | 9.3 | 17.2 | 16 |
| | pg30c, procedures | 30 | 3/30 | 2 | 8.3 | 8.4 | 5 |
| Mac (11 paired) | stock E2B, no procedures | 11 | 4/11 | 3 | 9.9 | 14.1 | |
| | stock E2B, procedures | 11 | 1/11 | 2 | 7.9 | 10.1 | |
| | pg30c, procedures | 11 | 0/11 | 2 | 10.9 | 13.8 | |

The Mac half is partial (16 of 30 tasks, 11 valid). From 18:23 the Mac VM lock was held by other agents'
runs and the 2 h job limit stopped the arm. By then it had used about 2 h of llama lock time, past the hour
allowed for this arm, so it was not restarted.

The adapter's lower false-success count on Windows comes from finishing less often, not from better judgment: it
called done in 5 of 30 runs (stock: 16) and stalled in 25. It used fewer macros (8 vs 15). The offline
right-element gain (38% to 52%) does not show up as live passes on these tasks. The open problems are the ones the
public-grounding report names (when to act, read or finish), plus the procedure regressions above.

## VM table

| VM | address | lock | notes |
|---|---|---|---|
| macOS | 192.168.65.2 | `/tmp/tg-macvm.lock` | one task per lock hold, owner file names the branch, config and task; released by a trap, then 30 s pause; the bench deploys the helper and tiny-grounder source each task |
| Windows | 192.168.64.2 | `/tmp/tg-winvm.lock` | same pattern; key and known_hosts paths from the environment (WINVM_KEY, WINVM_KNOWN_HOSTS); never printed or committed |
| model host | 127.0.0.1:8091 | `/tmp/tg-llama.lock` | llama-server for stock Gemma 4 E2B Q4_0 (`ggml-org/gemma-4-E2B-it-GGUF`), one server for all three arms |

## Reproduce

```
cd planner && uv run pytest -q tests/test_procedures.py && cd ..
uv run pytest -q tests/test_planner_procedures_leakage.py
# one task under the VM lock; matrix.sh interleaves two configs task by task (same window)
runs/planner-procedures/matrix.sh mac OUT plain-e2b-w3,plain-e2b-w3-proc,plain-e2b-w3-proc-nopost -- TASK...
runs/planner-procedures/matrix.sh win OUT plain-e2b-w3,plain-e2b-w3-proc,plain-e2b-w3-proc-nopost -- TASK...
uv run python -m tools.planner_procedures_report OUT
```

The run scripts live under `runs/` (not committed); `one.sh` is the lock pattern above around one
`demo.macapps.bench` or `demo.winapps.bench` call with `--agent planner:<config> --tasks <task> --repeats 1`.
