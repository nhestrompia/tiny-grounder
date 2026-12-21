# r74/r75 act receipt replay

## Changes

UIA act post-state collection row arrays are now summarized as `name`, `row_count`,
`rows: "changed"`, and a `read_rows` next call using the collection name. Collections
already represented as `rows: "unchanged"` stay as-is; they contain no row list to
remove. Exact duplicate state facts are kept once: when `state_changes` contains the
same label, role, field, and after-value as a `post_state.controls` entry, the richer
transition remains and the duplicate current-state control is omitted. No control
refs from `state_changes` are removed.

The recorded-receipt replay is implemented in
[`replay_r76_middle_content.py`](../tools/winapps/replay_r76_middle_content.py).
It replays only the 35th–65th cost-percentile attempts and checks removed row refs
against all later tool inputs and final-answer text.

## Replay results

| Run | Selected attempts | Median chars saved / attempt | Mean saved | Median among attempts with savings | Turn 1–5 median saved | Removed row refs | Later-used refs lost | Duplicate controls removed |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| r74 | 13 | 0 | 129 | 378 (4 attempts) | 0 | 20 | 0 | 2 committed fields, 4 post-state controls |
| r75 | 13 | 78 | 156 | 274 (8 attempts) | 0 | 92 | 0 | 2 committed fields, 4 post-state controls |

The median is zero for r74 because only four of thirteen selected attempts had a
row-bearing act receipt. For r75, eight attempts were affected. No removed row ref
appeared in a later tool call or final answer. The saved row text occurred after
turn 5 in both selected sets, so this change does not reduce the early-turn cache
read burden in this replay.

`state_changes` refs were used later in 10/101 r74 and 11/98 r75 cases. Those refs
remain intact. Two committed readbacks per run repeated a state-change field; the
matching `changes` field is omitted while its ref and identity stay in `state_changes`
and the evidence-graded `committed` line remains. Four exact duplicate current-state
controls per run were removed from `post_state.controls`. The selected receipts had no
matching `confirmed` facts that also repeated a state-change field/value.

## Tool-use inputs

The selected attempts' act tool-use arguments were short: median 68 chars (mean 86)
in r74 and median 67 (mean 94) in r75. The v2 act arguments contain no full surface
or revision fields. Counts of explicit operation fields were:

| Field | r74 | r75 | Treatment |
|---|---:|---:|---|
| `wait.ms` | 31 | 29 | Keep: it specifies the wait duration. |
| `type.replace` | 8 | 4 | Keep when supplied: overwrite vs insert is meaningful, especially for multiline text. |
| `type.submit` | 9 | 5 | Keep: it explicitly commits an inline edit. |
| `replace_text.replace` | 7 | 6 | Redundant; `replace_text` already rewrites exact text. |

The Windows action description now says to omit `replace` on `replace_text`, replacing
its prior wording with four fewer characters. If the 13 recorded redundant flags were
omitted, tool-use JSON would shrink by about 195 chars total (roughly 7.5 chars per
selected attempt). The action examples already use the shortest useful click/key
forms; wait duration, multiline overwrite mode, and submit are not safe defaults to
remove.

## Checks

- 67 relevant tests passed; the two socket-bound stdio tests were deselected because
  this sandbox denies local socket binding.
- The targeted suite includes UIA serialization, UIA text-block serialization, server
  action batch/schema checks, and token-efficiency fixtures. Web and AX byte-identity
  fixtures passed.
- No Windows VM or benchmark run was used.
