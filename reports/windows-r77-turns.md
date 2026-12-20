# Windows r77 act-to-snapshot turn analysis

## Replay method

I paired each `act` tool call with the immediately following `snapshot` or
`screenshot` in the r74/r75 N agent transcripts. Classification uses the act
receipt and the controls/refs used in later tool calls before the next
snapshot. A ref counts as newly exposed only if it had not appeared in an
earlier tool result in the same attempt. This avoids crediting a follow-up
snapshot for a ref the agent already had.

The classification is evidence based but heuristic: `a` means the act receipt
reported a new window, surface rebind, dialog close, or page replacement; `b`
means later-used ref evidence was absent from the act receipt, or `changed` had
no actionable readback; `c` means the receipt already contained confirmation,
commit, readback, focus readback, or state-change evidence; `other` has no such
marker. One pair is assigned to its first matching class.

## Census

| Immediate next tool | a: surface transition | b: missing detail | c: receipt already had evidence | other | Total |
| --- | ---: | ---: | ---: | ---: | ---: |
| snapshot | 38 | 44 | 116 | 38 | 236 |
| screenshot | 13 | 6 | 92 | 24 | 135 |

The screenshot pairs in class `c` are distrust or visual verification loops:
the act receipt already carried confirmation/readback/state-change evidence.
The screenshot pairs in `a` followed a surface transition, but no later UIA
refs were used from the image. A text preview can help identify the new
surface, but the replay does not establish that it can replace these images.
Across all 135 act→screenshot pairs, the next tool was coordinate `click_at`
41 times, another act 60 times, `find` 21 times, `done` 9 times, `ocr` twice,
and `snapshot` twice. So most screenshot loops led to a new act or find, while
the 41 coordinate clicks remain visual-coordinate work that a text preview
does not safely replace.

Across the 236 act→snapshot pairs, the next tool was another act 168 times,
`find` 22, `done` 22, `ocr` 10, `screenshot` 11, and another `snapshot` 3.
This next-call census supports the turn count above: the useful preview is the
control list for the following action, not an instruction to re-check state.

For snapshot pairs, 31 later-used refs followed a class `a` transition (16 in
r74, 15 in r75). A conservative 400-token decoded prefix of the observed
snapshot text contained 21 of them and contained every later-used ref for 15
pairs (8 in r74, 7 in r75). Thus at most 15 of the 236 snapshot turns are
directly supported as removable by the ref audit: 15 / 84 attempts = **0.18
turns per attempt**.
Other snapshot turns in class `a` may still be useful for state fields that
this ref-based audit cannot observe.

Class `b` covers 44 snapshot pairs. The missing evidence includes fresh refs
after a structural change (for example Paint/Task Manager controls after a
click) and `changed` receipts without actionable readback (including
coordinate-only Notepad actions). The receipt now attaches the same compact
preview when it sees a surface switch or newly added actionable UIA controls
in the raw diff. Class `c` covers 116 snapshot pairs and 92 screenshot pairs;
their act receipts already had a readback, confirmation, commit, or state
change. Those checks are not addressed by adding more words to the receipt.

The top transition-heavy examples were VLC two-prefs (7 snapshot pairs across
r74/r75), Notepad merge-lines (5), LibreOffice Calc sum (4), 7-Zip extract
(5), Regedit create-value (3), and Event Viewer (0 snapshot / 4 screenshot
pairs). This grouping is by transition marker, not a claim that every pair in
those tasks was waste.

## Change

For UIA act receipts, a compact `transition_snapshot` is attached when the
action replaces the page, closes a dialog back onto its parent, or rebinds the
act to a replacement surface. A newly opened UIA window carries the same
snapshot under its `window_open` entry. The preview calls the existing
`snapshot_data` prioritizer with a 400-token budget and uses the already
extracted page; it does not walk the UIA tree again. Focused/current controls
and actionable navigation keep the existing snapshot ranking. If the preview
omits a target, the existing `find(text=...)` and larger-budget snapshot paths
remain available.

The preview uses the existing JSON envelope plus the same plain-text control
block grammar and short refs as a normal snapshot. No new UIA control
representation or description text was added. A closed surface by itself does
not produce an empty preview; the parent dialog-close receipt does.

I did not add a separate `verified:` line. The measured `c` receipts already
contain the concrete evidence (`confirmed`, `committed`, `readback`,
`focus_readback`, or `state_changes`), and the Windows description already
says act receipts confirm state. Another boolean would repeat that evidence
without showing that it prevents the observed verification loops.

## Replay estimate

Across all class `a` act→snapshot pairs, the first-400-token proxy prefix was
13,218 cl100k tokens / 47,145 chars. The recorded full follow-up snapshots for
those pairs totalled 56,012 chars. Only the 15 fully covered pairs support
removing a call: their recorded snapshots total 15,956 chars and the embedded
prefixes total 14,236 chars, a **1,720-char reduction over 84 attempts** (about
20 chars per attempt) before JSON pointer/envelope overhead. The gross preview
is about 561 chars per attempt across all 38 class `a` snapshots; previews on
the other 23 class `a` pairs may remain in context alongside a later snapshot.
This is a conservative prefix proxy over existing 600-budget snapshots, not a
rerun of the server's 400-budget candidate selection. The expected turn
reduction is an upper bound from refs, not a measured benchmark result.

## Compatibility and tests

No action-description text changed (0-char growth). Web and AX remain outside
the UIA-only text-block path; the existing byte-for-byte fixtures still pass.
Transition snapshots and nested new-window snapshots are parsed with the same
control-list grammar, and the budget test verifies short refs still resolve to
the original element without dispatching an action.

Targeted host-relevant tests: `test_server_action_batch.py`,
`test_uia_text_blocks.py`, `test_uia_serialization.py`,
`test_token_efficiency.py`, `test_r62_receipts.py`, and
`test_server_desktop.py` — **180 passed, 2 local-stdio tests deselected**.
The final host suite (excluding `test_desktop_live.py`, which needs live GUI
access) had **2,441 passed, 78 skipped, and one timing-threshold failure**:
`test_start_url_preload_does_not_block_mcp_initialize` took 0.848 s against
0.800 s while the suite was loaded. It passed alone (1 passed). The benchmark
replay is in `tools/winapps/replay_r77_act_snapshot_turns.py`.

## Risks

- A 400-token preview may omit a needed control; normal `find`/`snapshot`
  recovery still works, but the model may still take the follow-up turn.
- A preview can duplicate details in another act field or in a later snapshot.
- The 0.24-turn estimate observes ref use only and does not prove that the
  agent will skip the snapshot on a VM run.
- No Windows VM measurement was run for this change.
