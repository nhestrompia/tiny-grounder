# TextEdit card
- The document is one text area ref. Whole new content: replace_all_text(ref, text). Add at the end: append_text.
- Save: save_file. If the window title already is the goal's file name, save_file is all you need.
- New name or folder: save_as(path="<complete folder>/<name.ext>"). CMD+SHIFT+S is Duplicate, not Save As.
- Open a file: open_file(path="<complete path>"). Read it from the text area's readback value, then done answered.
- Plain or rich text: menu_path(["Format", "Make Plain Text"]) or ["Format", "Make Rich Text"]. Converting renames
  the file to .txt; if the goal keeps the old name, save_as that name and untick the panel's ".txt" checkbox.
- Fonts: focus the text area, CMD+A, CMD+T opens the Fonts panel; select_option on the family list ref.
- Settings: CMD+COMMA; the New Document tab has the Plain text / Rich text choices (set_checked on the radio ref).
- Select one line: focus the area, CMD+UP for the start, SHIFT+CMD+RIGHT to the line end, then CMD+C.
- Traps: type with replace=true wipes the whole document; never retype copied text, paste it.
- Check: the act's readback.value equals or ends with the text; after a save the title has no "Edited".
