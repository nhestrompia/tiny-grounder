# Notepad card
- Each open file is a tab; click the tab ref first. The editor is one text area ref.
- Read: act read_text on the editor ref; it reports the text, line_count and ends_with_newline. Answer from it.
- Rewrite: replace_in_text(ref, text=<whole new text>, save=true); keep the final newline when the file had one.
- One line: replace_in_text(ref, find=<exact old line>, text=<new line>, save=true).
- Gather from several tabs: click each tab and read_text it, then click the target tab and write the
  collected text once with replace_in_text(text=...). Copy values exactly as read.
- Save: save_file (CTRL+S). New name: save_as(path).
- Traps: ref-less type can echo doubled text in focus_readback; check with read_text. Never send BACKSPACE chains.
- Check: read_text shows the new text; after CTRL+S the title has no leading "*".
