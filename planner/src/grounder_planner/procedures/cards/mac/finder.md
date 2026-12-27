# Finder card
- Files are rows; click a row ref to select it. Keep the extension in every name you type.
- Rename: rename_item(ref=<row>, name=<new name>). Never click the row and press Enter first.
- Duplicate or other row commands: context_menu_pick(ref=<row>, item="Duplicate"); the copy is named "<stem> copy".
- Copy into another window: copy_paste(source_ref=<row>, select_all=false, target_app="Finder::<window title>").
- Move into another window: move_item(ref=<row>, target_window="Finder::<title>"). CMD+X does not cut files here;
  a move is CMD+C then CMD+OPTION+V in the target. Move to Trash: trash_item(ref=<row>).
- Colour tag: tag_item(ref=<row>, tag="Orange") picks the tag from the row's context menu; never type into tags.
- Switch windows: open the exact `Finder::<title>` target the receipt lists. Two windows can share a title.
- View mode: menu_path(["View", "as Icons"]) (as List / as Columns / as Gallery), or CMD+1 to CMD+4.
- Search: type the query into the toolbar search field ref with submit=true; then click the matching row.
- New folder: CMD+SHIFT+N, then ref-less type the name with submit=true. Double-clicking opens a file.
- Finish with done {"completed": true} only once the macro says verified: true.
- Check: find(text=<name>) matches where the file should be and not where it was; a tag shows on the file's row.
