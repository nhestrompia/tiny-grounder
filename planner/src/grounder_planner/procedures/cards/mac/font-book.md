# Font Book card
- New collection: menu_path(["File", "New Collection"]); the new sidebar row starts in edit mode, so batch a ref-less
  type of the name with submit=true straight after it.
- If the edit was lost: find(text=<current row label>) and rename_item(ref=<that row's ax ref>, name).
- Refs shaped like "Label@14" from find are not actionable; use the ax- row ref.
- Add fonts to a collection: select the font row and drag it onto the collection row, or use the row context menu.
- Collections are saved as soon as they are named.
- Check: find(text=<collection name>) has an exact match in the sidebar.
