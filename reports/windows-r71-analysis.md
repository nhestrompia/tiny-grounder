# r71 combo and Calc findings

## VLC combo probe

`probe_combo7.json` confirms that keyboard-first selection was unsafe on the VLC preference surface. After `set_focus`, system focus remained on the “Simple” radio button. A subsequent Alt+Down opened the Language combo's 53-item list instead of the “Continue playback?” combo. The combo's ExpandCollapse pattern was unavailable and the probe recorded an AttributeError when inspecting it.

The selection path now verifies focused UIA identity before every keyboard step. Focus matches by runtime ID, or by same-window combo identity/edit-child rectangle. If focus belongs elsewhere, it sends no keys and uses physical clicks: combo center, same-process popup item matching the requested label, then that item's center. It reports `verified=true` only when the combo's own value readback equals the requested option; unreadable values stay unverified and suggest `read_text`. ExpandCollapse is optional and handled through a guarded pattern lookup, so an unavailable provider pattern falls through safely.

## Calc in r71

Calc was 0/2, but the two repeats failed differently:

- Repeat 0 showed the Welcome dialog, then the agent formed an invalid surface-qualified ref and retried with a valid short ref to close Welcome. There was no snapshot of the hidden document while Welcome remained active, so `blocked_by` would not have fired. The next multiline type opened the Text Import dialog; the agent canceled it, then spent the remaining turns in screenshot/key/OCR loops. The checker reported the ODS file missing.
- Repeat 1 began in Calc without the Welcome dialog. The agent typed values and saved, but the checker reported the formula result `office:value="2448"` missing.

These are grid-entry and formula failures, not a missing startup-dialog handoff. The modal hint would not have addressed either recorded path.

## Tests

The complete `test_uia.py` and `test_uia_focus.py` files pass (85 tests). New fakes cover focus on a different control (no key events, pointer path used and value verified), exact runtime identity, an edit child inside the target combo, and an unavailable ExpandCollapse pattern.
