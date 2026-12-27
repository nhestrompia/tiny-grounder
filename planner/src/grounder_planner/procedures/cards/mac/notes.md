# Notes card
- Open a note: find(text=<title>) and click the row ref it suggests; the receipt then gives the editor text area ref.
- Add a line at the end: append_text(ref=<editor>, text, new_line=true); replace_all_text only to replace it all.
- New note: CMD+N, then ref-less type the content; its first line becomes the title.
- Copy a whole note: copy_paste(source_ref=<editor>, target_app=<app>, new_item=true when a new item is needed).
- With similar notes, open the one whose title the goal names and check the readback before copying.
- Traps: Enter does not leave the editor and clicking blank space does nothing; Notes saves by itself.
- Check: the editor's readback.value ends with the added line (or equals the replaced text).
