# Finder card
- Files are rows; click a row ref to select it. Keep the extension in every name you type.
- Rename: rename_item(ref=<row>, name=<new name>). Never click the row and press Enter first.
- Duplicate or other row commands: context_menu_pick(ref=<row>, item="Duplicate"); the copy is named "<stem> copy".
- Copy a file into another window: copy_paste(source_ref=<row>, select_all=false, target_app="Finder::<window title>").
- Switch windows: open the exact `Finder::<title>` target the receipt lists (Window > Bring All to Front shows all).
- View mode: menu_path(["View", "as Icons"]) (as List / as Columns / as Gallery), or CMD+1 to CMD+4.
- Search: type the query into the toolbar search field ref with submit=true; press ENTER if the receipt says it is
  still editing; then click the matching row so it is the only selection.
- New folder: CMD+SHIFT+N, then ref-less type the name with submit=true. Move to Trash: CMD+DELETE on the row.
- Traps: two windows can share a title, so use the exact listed target; double-clicking opens the file.
- Finish with done {"completed": true} once the receipt shows the change.
- Check: find(text=<new name>) has an exact match and the old name is gone; copies show in the target window.
