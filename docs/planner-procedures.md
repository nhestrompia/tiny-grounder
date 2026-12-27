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
| `read_rows_answer` | collection, where?, count? | read_rows (measures="count" when counting), plus a note to finish with done | Mac, Windows, web |
| `find_replace_all` | find, replace, save? | CTRL+H, snapshot, type both fields, click Replace All, ESCAPE, CTRL+S | Windows |
| `replace_in_text` | text, find?, ref?, save? | the `replace_text` op (then CTRL+S) | Windows |
| `copy_into_folder` | ref, folders | click + CTRL+C, then click + ENTER on each folder level, CTRL+V (copy_files takes one level only) | Windows |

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
| Mac | Finder, TextEdit, Preview, Notes, Stickies, Reminders, Calendar, Font Book, Shortcuts, System Settings, Calculator, plus Clock, VLC and LibreOffice (in the Mac dev set) |
| Windows | File Explorer, Notepad, Notepad++, 7-Zip, VLC, LibreOffice, Calculator |
| web | generic |

The cards are original text, written from the Haiku traces above and from what Apple's and Microsoft's help pages
describe for each app, restated. No Haiku drafting was used, so none of the $2 drafting budget was spent.

**Leakage.** Cards and macros are generic. `tests/test_planner_procedures_leakage.py` pulls the distinctive strings
out of every task goal in a validation, confirmation or held-out family of `configs/planner-splits.json` (file names,
quoted strings, the values after named/titled/called/exactly, numbers of three or more digits, known answers, and
every run of six goal words: 3454 strings) and fails if any appears in a card or in the macro source.

## Gate

RESULTS_PLACEHOLDER

## VM table

| VM | address | lock | notes |
|---|---|---|---|
| macOS | 192.168.65.2 | `/tmp/tg-macvm.lock` | one task per lock hold, owner file names the branch, config and task; released by a trap, then 30 s pause; the bench deploys the helper and tiny-grounder source each task |
| Windows | 192.168.64.2 | `/tmp/tg-winvm.lock` | same pattern; key and known_hosts paths from the environment (WINVM_KEY, WINVM_KNOWN_HOSTS); never printed or committed |
| model host | 127.0.0.1:8091 | `/tmp/tg-llama.lock` | llama-server for stock Gemma 4 E2B Q4_0 (`ggml-org/gemma-4-E2B-it-GGUF`), one server for both arms |

## Reproduce

```
cd planner && uv run pytest -q tests/test_procedures.py && cd ..
uv run pytest -q tests/test_planner_procedures_leakage.py
# one task under the VM lock; matrix.sh interleaves two configs task by task (same window)
runs/planner-procedures/matrix.sh mac OUT plain-e2b-w3 plain-e2b-w3-proc -- TASK...
runs/planner-procedures/matrix.sh win OUT plain-e2b-w3 plain-e2b-w3-proc -- TASK...
uv run python -m tools.planner_procedures_report OUT
```

The run scripts live under `runs/` (not committed); `one.sh` is the lock pattern above around one
`demo.macapps.bench` or `demo.winapps.bench` call with `--agent planner:<config> --tasks <task> --repeats 1`.
