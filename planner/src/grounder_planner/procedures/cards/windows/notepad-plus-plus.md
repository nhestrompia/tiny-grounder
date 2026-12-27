# Notepad++ card
- Every occurrence of a word: find_replace_all(find, replace) (CTRL+H dialog, Replace All, close, CTRL+S).
- One line: replace_in_text(find=<exact old line>, text=<new line>, save=true), or read_text first to see it.
- Add a line at the end: append_text(ref, text=<line>, new_line=true, save=true).
- Read: act read_text on the editor ref. Tabs hold the open files; click the right tab first.
- Save: save_file; a modified tab shows a marker until saved.
- Traps: "Match whole word only" is a checkbox: click it if set_checked fails. Close the dialog before saving.
- Check: read_text no longer holds the old word and holds the new one; the tab shows no modified marker.
