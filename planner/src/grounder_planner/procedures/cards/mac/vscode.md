# Code editor card (VS Code and other Electron editors)
- Command palette: command_palette(command="<Category: Action>") opens it with CMD+SHIFT+P and runs the command.
  Commands read like "View: Toggle Terminal" or "Preferences: Open Settings (UI)".
- The palette field echoes what you type; that echo is not proof. The command's own tab or panel must appear.
- Editor text: the editor is one text area; replace_all_text(ref, text) or append_text(ref, text), then save_file.
- New file: CMD+N; Save As goes through save_as(path). Settings and shortcuts open as editor tabs.
- Traps: ESCAPE closes the palette; a second CMD+SHIFT+P toggles it closed.
- Check: find(text=<the tab or panel name>) shows a non-textbox element after the command ran.
