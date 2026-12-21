# Windows r77 act-to-snapshot turn analysis

## Current change: leading UIA act result

The transition-preview code was reverted in commit 2522f1e. This follow-up
adds a first line to every UIA act text block. It summarizes one existing
committed/verified/not-applied fact and removes the moved status/readback fact
from its old location when that can be done without truncating information.
It also removes the duplicated state-change/post-state entries for the same
control. Act receipts with no reliable readback say `result: unverified`; a
surface change also remains unverified because its new controls are not
embedded. The Windows action description adds one sentence; Web and AX text
are unchanged.

On the r74/r75 N replay, **55 of the 208 broad class-c follow-ups** have a new
line that reads `verified` or `committed` (0.65 such pairs per attempt). The
other 153 show `unverified` or `not applied`; this guards against treating a
focus change or an unrelated confirmation as proof of the requested action.
Applying the line and removing moved/duplicate fields reduces act-result text
by **5,229 chars total**, with a median **51 fewer chars per attempt** across
84 attempts. The replay counts 658 UIA act receipts. Description growth stays
within the limit at **+24 chars**.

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

## Historical transition-preview analysis (reverted)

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
## Review of the transition-preview decision and sample

The preview implementation was removed with `git revert` in 2522f1e. The replay tool and prior report remain. The 30-pair class-c sample below uses deterministic seed 8 (15 snapshot and 15 screenshot pairs). The transcript has no separate assistant text before any of these 30 tool calls. The broad class-c heuristic is imperfect: several sampled receipts report `not_applied`/`stopped`, focus without a value, or a new set of controls that the next step needs. Those are not redundant verification, even though the receipt contains some evidence.

### 01. r75 · dev-regedit-create-dword → snapshot

Act: `{"actions": [{"op": "replace_text", "ref": "u00:02s", "text": "BenchQuartz"}, {"op": "key", "chord": "ENTER"}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-173212260","revision":10,"kind":"act","data":{"status":"completed","steps":[{"op":"replace_text","verified":true},{"op":"key","focus_readback":{"role":"treeitem","name":"BenchQuartz","value":"BenchQuartz"}}],"state_changes":"text_block","post_state":{"title":"Registry Editor","focuse
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: verified — replace_text`

### 02. r74 · v2-calc-to-notepad → snapshot

Act: `{"actions": [{"op": "replace_text", "ref": "u01:006", "text": "Harvest log for the west field.\nCrates counted in the morning.\nTOTAL: 548\nSigned off by the foreman.\n"}, {"op": "`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-23659822","revision":2,"kind":"act","data":{"status":"completed","steps":[{"op":"replace_text"},{"op":"key","focus_readback":{"role":"document","name":"Harvest log for the west field.\rCrates counted in the morning.\rTOTAL: 54","value":"Harvest log for the west field.\nCrates counted
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: unverified — readback {"value":"Harvest log for the west field.\nCrates counted in the morning.\nTOTAL: 548\nSigned off by the forem...","ena…`

### 03. r75 · dev-regedit-create-dword → snapshot

Act: `{"actions": [{"op": "click", "ref": "u00:02u"}, {"op": "click", "ref": "u00:00f"}, {"op": "click", "ref": "u00:02a"}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-173212260","revision":11,"kind":"act","data":{"status":"stopped","steps":[{"op":"click"},{"op":"click"},{"op":null,"status":"failed","error":{"code":"stale_ref","detail":"the short reference identity is ambiguous; current revision is 11","recovery":{"action":"use a fresh ref only aft
```

Why it re-checked: Receipt itself reports a failed/stopped/not-applied step; the follow-up may be justified.

New leading line: `result: unverified — "stale_ref"; readback {"expanded":true,"enabled":true}`

### 04. r75 · v2-paint-resize-canvas → snapshot

Act: `{"actions": [{"op": "click", "ref": "u00:018"}, {"op": "set_checked", "ref": "u00:014", "checked": false}, {"op": "replace_text", "ref": "u00:017", "text": "640"}, {"op": "replace_`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-176423532","revision":7,"kind":"act","data":{"status":"completed","steps":[{"op":"click"},{"op":"set_checked"},{"op":"replace_text"},{"op":"replace_text"},{"op":"wait","wait_matched":true}],"committed":["checkbox \"Maintain aspect ratio\" = off (committed)"],"state_changes":"text_blo
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: committed — checkbox "Maintain aspect ratio" = off`

### 05. r74 · v2-vlc-two-prefs → snapshot

Act: `{"action": {"op": "key", "chord": "ESC"}}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-163906156","revision":6,"kind":"act","data":{"action":{"op":"key","chord":"ESC"},"dispatched":true,"title":"VLC media player","changed":["page content changed"],"confirmed":["focus confirmed: View Alt+i (menuitem) focused"]}}
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: unverified`

### 06. r75 · dev-regedit-create-dword → snapshot

Act: `{"actions": [{"op": "click", "ref": "u00:046"}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-173212260","revision":17,"kind":"act","data":{"status":"completed","steps":[{"op":"click"}],"state_changes":"text_block","post_state":{"title":"Registry Editor","focused":"New Value #1","collections":[{"name":"Registry Editor · list 1","rows":"unchanged","more":26},{"name":"Registry
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: unverified`

### 07. r74 · v2-vlc-two-prefs → snapshot

Act: `{"action": {"op": "set_checked", "ref": "u04:01n", "checked": true}}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-159908946","revision":1,"kind":"act","data":{"status":"not_applied","action":{"op":"set_checked","ref":"u04:01n","checked":true},"dispatched":true,"title":"Simple Preferences","target_ref":"u04:01n","confirmed":["state confirmed: All (radio) checked=false"],"handles":{"collections":[
```

Why it re-checked: Receipt itself reports a failed/stopped/not-applied step; the follow-up may be justified.

New leading line: `result: not applied; readback {"checked":false,"selected":false,"enabled":true}`

### 08. r74 · v2-regedit-create-value → snapshot

Act: `{"actions": [{"op": "type", "ref": "u00:03a", "text": "mode", "replace": true, "submit": true}, {"op": "wait", "ms": 600}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-139919550","revision":13,"kind":"act","data":{"status":"completed","steps":[{"op":"type"},{"op":"wait","wait_matched":true}],"state_changes":"text_block","post_state":{"title":"Registry Editor","focused":"mode","collections":[{"name":"Registry Editor · list 1","rows":"unchanged","mor
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: unverified`

### 09. r75 · v2-libreoffice-calc-sum → snapshot

Act: `{"actions": [{"op": "focus", "ref": "u00:00l"}, {"op": "key", "chord": "CTRL+HOME"}, {"op": "type", "text": "1285\n473\n690\n=SUM(A1:A3)\n"}, {"op": "wait", "ms": 500}, {"op": "key`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-72221188","revision":4,"kind":"act","data":{"status":"completed","steps":[{"op":"focus"},{"op":"key","focus_readback":{"role":"window","name":"Untitled 1 — LibreOffice Calc","value_unavailable":true}},{"op":"type","focus_readback":{"role":"window","name":"Untitled 1 — LibreOffice Cal
```

Why it re-checked: Focus was read back without a value; that does not verify the task result.

New leading line: `result: unverified — readback {"enabled":true}`

### 10. r75 · v2-regedit-create-value → snapshot

Act: `{"actions": [{"op": "expand", "ref": "u00:03e"}, {"op": "click", "ref": "u00:03e"}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-193135226","revision":15,"kind":"act","data":{"status":"completed","steps":[{"op":"expand","status":"not_applied","readback":{"expanded":false,"enabled":true}},{"op":"click"}],"state_changes":"text_block","post_state":{"title":"Registry Editor","focused":"New","collections":[{"name":
```

Why it re-checked: Receipt itself reports a failed/stopped/not-applied step; the follow-up may be justified.

New leading line: `result: unverified — "not_applied"; readback {"expanded":true,"enabled":true}`

### 11. r75 · v2-regedit-create-value → snapshot

Act: `{"actions": [{"op": "expand", "ref": "u00:02f"}, {"op": "click", "ref": "u00:02f"}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-193135226","revision":11,"kind":"act","data":{"status":"completed","steps":[{"op":"expand","status":"not_applied","readback":{"expanded":false,"enabled":true}},{"op":"click"}],"state_changes":"text_block","post_state":{"title":"Registry Editor","focused":"New","collections":[{"name":
```

Why it re-checked: Receipt itself reports a failed/stopped/not-applied step; the follow-up may be justified.

New leading line: `result: unverified — "not_applied"; readback {"expanded":true,"enabled":true}`

### 12. r74 · dev-regedit-create-dword → snapshot

Act: `{"actions": [{"op": "click", "ref": "u00:03h"}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-76153580","revision":18,"kind":"act","data":{"status":"completed","steps":[{"op":"click"}],"state_changes":"text_block","post_state":{"title":"Registry Editor","focused":"New","collections":[{"name":"Registry Editor · list 1","rows":"unchanged","more":26},{"name":"Registry Editor · l
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: unverified — readback {"expanded":true,"enabled":true}`

### 13. r75 · v2-regedit-create-value → snapshot

Act: `{"actions": [{"op": "type", "ref": "u00:046", "text": "mode", "replace": true, "submit": true}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-193135226","revision":17,"kind":"act","data":{"status":"completed","steps":[{"op":"type"}],"state_changes":"text_block","post_state":{"title":"Registry Editor","focused":"mode","collections":[{"name":"Registry Editor · list 1","rows":"unchanged","more":26},{"name":"Registry Editor ·
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: unverified`

### 14. r75 · v2-explorer-copy-two → snapshot

Act: `{"actions": [{"op": "click", "ref": "u00:021"}, {"op": "key", "chord": "ENTER"}, {"op": "wait", "ms": 800}, {"op": "key", "chord": "CTRL+V"}, {"op": "wait", "ms": 1000}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-58852630","revision":5,"kind":"act","data":{"status":"completed","steps":[{"op":"click"},{"op":"key","focus_readback":{"role":"text","name":"This folder is empty.","value":""}},{"op":"wait","wait_matched":true},{"op":"key","focus_readback":{"role":"listitem","name":"charter-two.txt",
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: unverified`

### 15. r75 · dev-regedit-create-dword → snapshot

Act: `{"actions": [{"op": "click", "ref": "u03:005"}, {"op": "replace_text", "ref": "u03:003", "text": "44100"}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-183764074","revision":3,"kind":"act","data":{"status":"completed","steps":[{"op":"click"},{"op":"replace_text","verified":true}],"state_changes":"text_block","post_state":{"title":"Edit DWORD (32-bit) Value","focused":"Value data:","controls":"text_block"},"readback":{"value":"44100"
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: verified — replace_text`

### 16. r75 · dev-regedit-create-dword → screenshot

Act: `{"actions": [{"op": "click", "ref": "u00:04f"}, {"op": "key", "chord": "ENTER"}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-59834768","revision":20,"kind":"act","data":{"status":"completed","steps":[{"op":"click"},{"op":"key","focus_readback":{"role":"listitem","name":"SampleRate","value_unavailable":true}}],"state_changes":"text_block","post_state":{"title":"Registry Editor","focused":"SampleRate","colle
```

Why it re-checked: Focus was read back without a value; that does not verify the task result.

New leading line: `result: unverified — readback {"selected":false,"enabled":true}`

### 17. r75 · v2-eventviewer-event-id → screenshot

Act: `{"actions": [{"op": "select", "ref": "u00:009"}, {"op": "wait", "ms": 1000}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-197591808","revision":2,"kind":"act","data":{"status":"completed","steps":[{"op":"select","readback":{"selected":true,"enabled":true}},{"op":"wait","wait_matched":true}],"state_changes":"text_block","post_state":{"title":"Event Viewer","focused":"Application","collections":[{"name":"
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: unverified — readback {"selected":true,"enabled":true}`

### 18. r75 · v2-taskmgr-end-worker → screenshot

Act: `{"action": {"op": "click_at", "x": 130, "y": 190}}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-4392226","revision":16,"kind":"act","data":{"action":{"op":"click_at","x":130,"y":190},"dispatched":true,"title":"Task Manager","changed":["page content changed"],"confirmed":["state confirmed: Processes (option) selected=false","focus confirmed: CrossDeviceResume.exe (option) select
```

Why it re-checked: Coordinate action: the receipt has no named UIA target for the visual follow-up.

New leading line: `result: verified — Processes (option) selected=false`

### 19. r74 · v2-7zip-extract-nested → screenshot

Act: `{"actions": [{"op": "click", "ref": "u00:00m"}, {"op": "key", "chord": "ENTER"}, {"op": "wait", "ms": 800}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-159777380","revision":12,"kind":"act","data":{"status":"completed","steps":[{"op":"click"},{"op":"key","focus_readback":{"role":"listitem","name":"convoy-alpha.txt","value_unavailable":true}},{"op":"wait","wait_matched":true}],"state_changes":"text_block","post_state":{"title":"C:\\t
```

Why it re-checked: Focus was read back without a value; that does not verify the task result.

New leading line: `result: unverified — readback {"value":"C:\\tg-scratch\\winapps-state\\v2-7zip-nested\\unpacked\\inner\\","enabled":true}`

### 20. r74 · v2-7zip-extract-nested → screenshot

Act: `{"actions": [{"op": "click_at", "x": 200, "y": 105}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-159777380","revision":7,"kind":"act","data":{"status":"completed","steps":[{"op":"click_at"}],"state_changes":"text_block","post_state":{"title":"C:\\tg-scratch\\winapps-state\\v2-7zip-nested\\","focused":"convoy-bundle.zip","collections":[{"name":"C:\\tg-scratch\\winapps-state\\v2-7
```

Why it re-checked: Coordinate action: the receipt has no named UIA target for the visual follow-up.

New leading line: `result: unverified`

### 21. r74 · v2-notepad-saveas-nested → screenshot

Act: `{"action": {"op": "key", "chord": "CTRL+SHIFT+S"}}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-164889694","revision":2,"kind":"act","data":{"action":{"op":"key","chord":"CTRL+SHIFT+S"},"dispatched":true,"title":"Save as","changed":["page content changed"],"confirmed":["focus confirmed: File name: (textbox) value='draft-manifest.txt' focused"],"handles":{"collections":[{"name":
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: verified — focus File name: (textbox) value='draft-manifest.txt' focused`

### 22. r74 · v2-explorer-count-txt → screenshot

Act: `{"action": {"op": "type", "ref": "u00:031", "text": "name:*.txt", "replace": true, "submit": true}}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-189530886","revision":4,"kind":"act","data":{"action":{"op":"type","ref":"u00:031","text":"name:*.txt","replace":true,"submit":true},"dispatched":true,"title":"name:*.txt - v2-count-txt - File Explorer","changed":["url changed","title changed","page content changed"],"target_ref":"u0
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: verified — Search v2-count-txt (textbox) value='name:*.txt'`

### 23. r75 · v2-7zip-extract-nested → screenshot

Act: `{"actions": [{"op": "click", "ref": "u00:00m"}, {"op": "key", "chord": "ENTER"}, {"op": "wait", "ms": 800}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-186450082","revision":9,"kind":"act","data":{"status":"completed","steps":[{"op":"click"},{"op":"key","focus_readback":{"role":"listitem","name":"convoy-alpha.txt","value_unavailable":true}},{"op":"wait","wait_matched":true}],"state_changes":"text_block","post_state":{"title":"C:\\tg
```

Why it re-checked: Focus was read back without a value; that does not verify the task result.

New leading line: `result: unverified — readback {"value":"C:\\tg-scratch\\winapps-state\\v2-7zip-nested\\unpacked\\inner\\","enabled":true}`

### 24. r75 · v2-explorer-move-three → screenshot

Act: `{"actions": [{"op": "select_files", "names": ["sortie-alpha.txt", "sortie-beta.txt", "sortie-gamma.txt"]}, {"op": "wait", "ms": 500}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-183304802","revision":9,"kind":"act","data":{"status":"completed","steps":[{"op":"select_files","selected":["sortie-alpha.txt","sortie-beta.txt","sortie-gamma.txt"]},{"op":"wait","wait_matched":true}],"state_changes":"text_block","post_state":{"title":"v2-move-three - File Explorer",
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: unverified`

### 25. r74 · v2-calc-to-notepad → screenshot

Act: `{"actions": [{"op": "type", "text": "845-297"}, {"op": "key", "chord": "ENTER"}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-115802898","revision":8,"kind":"act","data":{"status":"completed","steps":[{"op":"type","focus_readback":{"role":"button","name":"Eight","value_unavailable":true}},{"op":"key","focus_readback":{"role":"button","name":"Eight","value_unavailable":true}}],"state_changes":"text_block","p
```

Why it re-checked: Focus was read back without a value; that does not verify the task result.

New leading line: `result: unverified`

### 26. r74 · v2-7zip-extract-nested → screenshot

Act: `{"action": {"op": "click_at", "x": 60, "y": 105}}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-127009344","revision":6,"kind":"act","data":{"action":{"op":"click_at","x":60,"y":105},"dispatched":true,"title":"C:\\tg-scratch\\winapps-state\\v2-7zip-nested\\","changed":["page content changed"],"confirmed":["focus confirmed: convoy-bundle.zip (option) selected=true focused"],"han
```

Why it re-checked: Coordinate action: the receipt has no named UIA target for the visual follow-up.

New leading line: `result: verified — focus convoy-bundle.zip (option) selected=true focused`

### 27. r75 · v2-explorer-copy-create-two → screenshot

Act: `{"action": {"op": "click", "ref": "u00:07j"}}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-87884250","revision":9,"kind":"act","data":{"action":{"op":"click","ref":"u00:0ba"},"dispatched":true,"title":"winapps-state - File Explorer","target_ref":"u00:0ba","resolution":{"re_resolved":true,"identity_match":"exact_role_label_context","original_ref":"u00:07j"},"confirmed":["st
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: verified — winapps-state (button) expanded=false`

### 28. r74 · v2-libreoffice-calc-sum → screenshot

Act: `{"actions": [{"op": "key", "chord": "DOWN"}, {"op": "key", "chord": "SHIFT+DOWN"}, {"op": "key", "chord": "SHIFT+DOWN"}, {"op": "key", "chord": "SHIFT+DOWN"}, {"op": "key", "chord"`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-123208850","revision":32,"kind":"act","data":{"status":"completed","steps":[{"op":"key","focus_readback":{"role":"window","name":"Untitled 1 — LibreOffice Calc","value_unavailable":true}},{"op":"key","focus_readback":{"role":"window","name":"Untitled 1 — LibreOffice Calc","value_unav
```

Why it re-checked: Focus was read back without a value; that does not verify the task result.

New leading line: `result: unverified`

### 29. r74 · v2-libreoffice-calc-sum → screenshot

Act: `{"action": {"op": "click_at", "x": 190, "y": 400}}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-123208850","revision":19,"kind":"act","data":{"action":{"op":"click_at","x":190,"y":400},"dispatched":true,"title":"Untitled 1 — LibreOffice Calc","changed":["page content changed"],"confirmed":["state confirmed: Untitled 1 - LibreOffice Spreadsheets (textbox)"]}}
```

Why it re-checked: Coordinate action: the receipt has no named UIA target for the visual follow-up.

New leading line: `result: verified — Untitled 1 - LibreOffice Spreadsheets (textbox)`

### 30. r75 · dev-regedit-create-dword → screenshot

Act: `{"actions": [{"op": "set_checked", "ref": "u03:005", "checked": true}, {"op": "replace_text", "ref": "u03:003", "text": "44100"}]}`

Receipt prefix (first 300 chars):

```text
{"surface":"uia-190317178","revision":3,"kind":"act","data":{"status":"completed","steps":[{"op":"set_checked"},{"op":"replace_text","verified":true}],"committed":["checkbox \"Decimal\" = on (committed)"],"state_changes":"text_block","post_state":{"title":"Edit DWORD (32-bit) Value","focused":"Value
```

Why it re-checked: Evidence exists but is nested among step/state fields; a leading outcome can expose it.

New leading line: `result: committed — checkbox "Decimal" = on`
