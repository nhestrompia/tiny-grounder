# File Explorer card
- The file list is a collection. Counts: read_rows_answer(collection, count=true, where=<filter>) instead of counting.
- Rename: rename_item(ref=<row>, name). If no file matches, change nothing and done {"not_found": "<why>"}; if several
  could match, change nothing and done {"blocked": "<question>"}.
- Copy into a nested folder: copy_into_folder(ref=<file row>, folders=[...]); copy_files takes one level only.
- Open a folder: click its row, then ENTER. Up one level: ALT+UP.
- New folder: act new_folder with the name. Several files: select_files with their names.
- Traps: a listing bumps the revision, so re-read refs after it; a snapshot that reports omitted rows needs read_rows.
- Check: find(text=<name>) has an exact match where the file should be, and the old name is gone.
