# Stickies card
- Each note is a window with one text area ref.
- Replace a note's text: replace_all_text(ref=<text area>, text). Add to it: append_text.
- New note: CMD+N (File > New Note), then ref-less type or paste.
- Paste text copied from another app: copy_paste(source_ref=<source>, target_app="Stickies", new_item=true).
- Stickies saves by itself: no save step. Never ask for text the goal already states.
- Check: the text area's readback.value equals the requested text.
