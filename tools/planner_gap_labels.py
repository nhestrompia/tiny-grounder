"""Hand labels for every failed compact run, from the per-task trace review (docs/planner-gap-analysis.md).

Each failed run gets one primary cause (a-f, see tools.planner_gap_analysis.CAUSES), a one-line reason, and the
planner change that would plausibly fix it. A family default applies unless the run has its own entry.

    uv run python -m tools.planner_gap_labels MANIFEST.json tools/planner_gap_labels.json
"""
from __future__ import annotations

import json
import re
import sys

from tools.planner_gap_analysis import load_manifest

FAMILY = {
 # macOS dev tasks
 "calculator-add": ("b", "one action per decision and the effect line says only 'page content changed'; Haiku batched every keypad click in one act and read the display from state_changes"),
 "calendar-create-event": ("a", "does not know Calendar's quick-event entry (title, time, Return); Haiku also failed this task"),
 "calendar-event-location": ("a", "cannot create the event (Calendar procedure); Haiku also needed screenshots, click_at and drag here"),
 "clock-create-alarm": ("a", "does not know the alarm sheet (time field, label, Save)"),
 "finder-context-duplicate": ("a", "does not reach Duplicate in the row's context menu"),
 "finder-copy-three-windows": ("a", "does not switch Finder windows by target and copy/paste with CMD+C/CMD+V"),
 "finder-icon-view": ("a", "does not know View > as Icons or CMD+1"),
 "finder-rename-file": ("a", "rename needs Return: typed the name on the row without submit, or never opened the inline editor"),
 "finder-search-select": ("a", "does not search in the toolbar field and submit"),
 "fontbook-create-collection": ("a", "does not know File > New Collection then type the name with Return"),
 "libreoffice-writer-save-odt": ("a", "typed the text but never saved with CMD+S (retyped instead)"),
 "notes-append-line": ("b", "compact type sends replace=true, which overwrote the note instead of appending"),
 "notes-copy-stickies-dup": ("a", "retyped the note instead of CMD+A, CMD+C, then CMD+V in Stickies"),
 "notes-copy-to-stickies": ("a", "retyped (or invented) the note text instead of copy/paste across apps"),
 "preview-arrow-markup": ("a", "does not know the Markup toolbar > Shapes > arrow, then CMD+S"),
 "preview-export-replica": ("a", "does not know File > Export…, name, Save"),
 "preview-flip-horizontal": ("a", "does not know Tools > Flip Horizontal, then CMD+S"),
 "reminder-priority-note": ("a", "does not know the reminder's note field and priority menu"),
 "reminders-add-dated": ("a", "does not know how to set a reminder's date and list"),
 "settings-read-version": ("a", "never reached General > About"),
 "shortcuts-create-empty": ("a", "does not know New Shortcut then rename the title"),
 "stickies-replace-note": ("b", "the first type met the goal; the planner then rejected every retry (already_typed, missing_text) and the run never finished"),
 "systemsettings-key-repeat": ("a", "does not know the Key repeat slider value"),
 "textedit-line-to-note": ("a", "does not copy the line (CMD+HOME, SHIFT+END, CMD+C) and paste it into Notes"),
 "textedit-nondefault-font": ("a", "does not select all then pick a font in the Fonts panel (CMD+T)"),
 "textedit-open-read": ("a", "does not use CMD+O then CMD+SHIFT+G with the full path"),
 "textedit-plain-replica": ("a", "does not know Format > Make Plain Text then save"),
 "textedit-preferences-plain": ("a", "does not open Settings with CMD+, and set Plain text"),
 "textedit-save-rtf": ("a", "typed the sentence but never saved with CMD+S and the save sheet"),
 "vlc-open-nested-pause": ("a", "does not use the open panel's CMD+SHIFT+G path, then play and pause"),
 # Windows pilot families
 "wpf-abstain-missing": ("f", "should answer not_found; renamed or reported a near-match instead"),
 "wpf-code-transfer": ("c", "sent an unresolvable open ('Notepad++ to open pass.txt') and repeated it about 27 times"),
 "wpf-config-port": ("b", "facts are ranked by relevance, not document order: line 5 'port = 7602' ([client]) is listed before the [server] header and both models took it"),
 "wpf-copy-into": ("c", "copy_to with a nested destination failed (server takes one subfolder level) and was retried"),
 "wpf-count-csv": ("b", "find caps at 8 matches and the state said '8 matches (ok)'; the model reported 8"),
 "wpf-crew-roster": ("a", "does not walk the Notepad tabs reading each, then edit and save the roster"),
 "wpf-extract-replace": ("d", "7-Zip's extract and overwrite dialogs: Haiku needed screenshots and click_at; the compact state has neither"),
 "wpf-ledger-total": ("b", "the compact arm has no replace_text: type replaces the whole editor, so the TOTAL line cannot be edited alone"),
 "wpf-npp-replace": ("a", "does not open Replace (CTRL+H), fill both fields, Replace All, then CTRL+S"),
}

RUN = {
 # context_menu decisions whose text named a real menu item: the compact payload drops the path
 "e2b-mac/finder-context-duplicate": ("b", "context_menu text 'duplicate': the compact sends context_menu without path, so Duplicate is never chosen"),
 "qwen35-4b-mac/finder-context-duplicate": ("b", "context_menu text 'Duplicate': the compact sends context_menu without path"),
 "qwen35-4b-mac/fontbook-create-collection": ("b", "context_menu text 'New Collection… > Orbit…': path dropped; then finished with a false completion"),
 "qwen35-4b-mac/preview-export-replica": ("b", "context_menu text 'File > Export': path dropped, repeated"),
 "e2b-mac/preview-export-replica": ("b", "menu 'File > Export' fails because the item is 'Export…'; Haiku sent the exact label"),
 "e2b-mac/finder-search-select": ("b", "finish with an answer on an action goal was rejected four times (unsupported_answer), then the run stalled"),
 "granite42-3b-mac/notes-append-line": ("b", "the append macro worked (readback holds the line); the planner did not stop and the model appended it again"),
 "e2b-mac/stickies-replace-note": ("f", "asked for the replacement text that the goal states"),
 "qwen35-4b-mac/settings-read-version": ("f", "reached About but answered the build number (26A103) instead of the version"),
 "qwen3-8b-mac/notes-append-line": ("b", "type (replace=true) overwrote the note first; later appends could not restore it"),
 "qwen3-8b-win/wpf-count-csv-1": ("f", "read all 16 rows (read_rows) and miscounted"),
 "qwen3-8b-win/wpf-count-csv-3": ("f", "read all 13 rows (read_rows) and miscounted"),
 # Qwen3 8B on Windows: clicks one element 17-27 times from the first decision; no error precedes it
 **{f"qwen3-8b-win/{t}": ("a", "no procedure: clicks the first listed element 17-27 times from the first decision (the server's no_progress warning is dropped)")
    for t in ("wpf-abstain-missing-1", "wpf-abstain-missing-3", "wpf-code-transfer-1", "wpf-code-transfer-2", "wpf-code-transfer-3",
              "wpf-copy-into-1", "wpf-copy-into-2", "wpf-copy-into-3", "wpf-crew-roster-1", "wpf-crew-roster-2",
              "wpf-npp-replace-1", "wpf-npp-replace-2", "wpf-npp-replace-3")},
 "qwen3-8b-win/wpf-ledger-total-2": ("b", "the editor text was not read into the state this run and there is no replace_text; clicked a menu item 27 times"),
}

# The planner change each (b)-(f) reason points at; (a) goes to the procedure library when Haiku passed the task.
FIX_BY_WHY = (
    ("one action per decision", "batch"),
    ("context_menu", "menu-path"),
    ("'Export…'", "menu-path"),
    ("replace=true", "type-semantics"),
    ("no replace_text", "type-semantics"),
    ("rejected every retry", "finish-when-met"),
    ("did not stop", "finish-when-met"),
    ("finish with an answer on an action goal", "finish-when-met"),
    ("document order", "fact-order"),
    ("find caps", "find-cap"),
    ("miscounted", "count-aggregate"),
    ("unresolvable open", "loop-guard"),
    ("nested destination", "copy-destination"),
    ("screenshots and click_at", "ocr-click"),
    ("not_found", "abstain-data"),
    ("asked for the replacement", "ask-data"),
    ("build number", "answer-data"),
)


def family(task: str) -> str:
    return task if task in FAMILY else re.sub(r"-\d+$", "", task)


def fix_for(cause: str, why: str, haiku_passed: bool) -> str:
    if cause == "a":
        return "procedures" if haiku_passed else "procedures (no teacher pass)"
    return next((fix for needle, fix in FIX_BY_WHY if needle in why), "other")


def build(manifest: list[dict]) -> dict[str, dict[str, str]]:
    runs = load_manifest(manifest)
    haiku_pass = {(r.platform, r.task_id) for r in runs if not r.planner_rows and not r.arm and r.success}
    out = {}
    for r in runs:
        if not r.planner_rows or r.success or not r.valid:
            continue
        key = f"{r.label}/{r.task_id}"
        cause, why = RUN.get(key) or FAMILY[family(r.task_id)]
        out[key] = {"cause": cause, "why": why, "fix": fix_for(cause, why, (r.platform, r.task_id) in haiku_pass)}
    return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    out = build(json.loads(open(argv[0]).read()))
    with open(argv[1], "w") as fh:
        json.dump(out, fh, indent=1, sort_keys=True)
        fh.write("\n")
    print(len(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
