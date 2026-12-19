# Why r63 output stayed large, and a line-list replay

## Source and method

I compared the 42 N attempts in `runs/windows/ab-r62/N-42520f1` and `runs/windows/ab-r63/N-27d193d`, using the full agent transcripts and the `tool_result` text. The replay counts UTF-8 bytes and characters from compact JSON reserialization. Token estimates use `tiktoken` `cl100k_base`; this is a proxy, not Haiku's tokenizer. The prototype is offline and does not change server output.

Run it with:

```sh
.venv/bin/python tools/replay_uia_line_compaction.py
```

The run summary reports median text chars per turn of 1,363 in r62 and 1,476 in r63, while cache-write tokens per turn changed from 1,233 to 1,202. In the complete transcripts, r62 has 1,002,858 result-text chars over 747 turns (1,343 average); r63 has 1,112,227 over 732 turns (1,519 average). These are means over every captured result, so they differ from the run summary medians.

## Why the short refs did not lower total output

Short refs did save substantial text. Across visible results, r62 emitted 6,803 long refs consuming 200,963 chars and about 114,863 cl100k tokens. r63 emitted 10,126 short refs consuming 70,882 chars and about 47,086 cl100k tokens. That is 130,081 fewer ref chars and 67,777 fewer proxy tokens, even though r63 emitted more refs.

No UIA receipt kind skipped ref normalization in r63: I counted 8,346 short refs in snapshots, 1,496 in acts, and 284 in find results; there were zero long refs in any captured tool result. The lost-ref audit below also confirms that every ref later used by the agent remains in the compact replay.

The ref savings were outweighed by more and larger snapshot/OCR results. Snapshot calls rose from 130 to 163 and OCR calls from 25 to 37. Snapshot text per call fell slightly overall, from about 4,203 to 4,077 chars, but each call included more navigation text on average. OCR `lines` grew both in call count and average size. Act output got smaller per call; this is not evidence that new act receipt fields caused the growth.

### Tool result totals

| Tool | r62 calls | r62 chars / UTF-8 bytes | r62 cl100k | r63 calls | r63 chars / UTF-8 bytes | r63 cl100k | Change in chars |
|---|---:|---:|---:|---:|---:|---:|---:|
| snapshot | 130 | 546,446 / 547,136 | 190,343 | 163 | 664,577 / 665,565 | 199,578 | +118,131 |
| act | 308 | 252,604 / 253,473 | 77,403 | 321 | 251,053 / 252,122 | 69,984 | −1,551 |
| find | 101 | 100,571 / 100,676 | 30,431 | 64 | 61,833 / 61,901 | 16,534 | −38,738 |
| ocr | 25 | 45,802 / 45,837 | 20,192 | 37 | 94,855 / 94,884 | 42,274 | +49,053 |
| read_rows | 19 | 21,558 / 21,558 | 5,538 | 25 | 22,115 / 22,115 | 5,852 | +557 |
| screenshot | 73 | 35,038 / 35,054 | 9,314 | 34 | 16,965 / 16,973 | 4,546 | −18,073 |
| other tools | 49 | 839 / 839 | 278 | 46 | 829 / 829 | 278 | −10 |
| **Total** | **705** | **1,002,858 / 1,004,573** | **333,499** | **690** | **1,112,227 / 1,114,389** | **339,046** | **+109,369** |

### Largest top-level `data` fields

These are serialized value sizes by field, excluding the field-name and envelope punctuation.

| Field | r62 chars | r63 chars | Change |
|---|---:|---:|---:|
| navigation | 156,291 | 218,098 | +61,807 |
| OCR `lines` | 37,423 | 83,008 | +45,585 |
| other_controls | 236,900 | 259,667 | +22,767 |
| collections | 79,850 | 97,619 | +17,769 |
| steps | 30,545 | 39,036 | +8,491 |
| surface | 17,163 | 21,903 | +4,740 |
| windows | 7,330 | 10,644 | +3,314 |
| matches | 77,736 | 47,536 | −30,200 |
| state_changes | 74,195 | 64,657 | −9,538 |
| post_state | 78,467 | 74,926 | −3,541 |
| image | 8,781 | 4,172 | −4,609 |

Navigation averaged about 1,202 chars per snapshot in r62 and 1,338 in r63 (+11%). `other_controls` averaged 1,822 and 1,593 (-13%); `collections` averaged 614 and 599 (-2%). The count increase accounts for much of the total snapshot growth. OCR `lines` averaged about 1,497 chars per call in r62 and 2,243 in r63 (+50%).

The suspected new fields did not appear in these captures: `focus_readback`, `dialog_closed`, `window_open`, `last_values`, `timing_ms`, `phase_timing`, and `phase_meta` each occurred zero times. The nested `buttons` values were 2,892 chars across 9 results in r62 and 2,844 across 13 in r63, so they did not grow. The recorded `windows_opened` field grew by only 488 chars. No timing metadata leaked into the results.

## Token density estimates

For all visible r63 result text, cl100k counted 339,046 tokens for 1,112,227 chars (about 3.28 chars/token, or 0.305 tokens/char). The specific strings most relevant to UIA are denser:

| Construct | Example chars | cl100k tokens | Tokens per char |
|---|---:|---:|---:|
| JSON key plus quotes | 13 | 3 | 0.231 |
| short ref | 7 | 4 | 0.571 |
| long ref | 30 | 16 | 0.533 |
| coordinates and numbers | 22 | 14 | 0.636 |
| raw Unicode label with JSON quotes | 23 | 15 | 0.652 |
| same label escaped as `\uXXXX` | 73 | 39 | 0.534 |

Short refs save chars and tokens per reference, but their punctuation-separated tokens remain relatively expensive per character. Coordinate/numeric strings and non-ASCII labels are the densest examples in this sample. Escaping Unicode inflates character count; it did not raise this proxy's tokens per character for the sample string.

## Line-list prototype

The prototype changes only captured JSON: envelope and other fields stay JSON, while control lists become a string block with one line per control. Example:

```text
u00:004 button "Save" [checked ops=click]
```

It applies one line form to snapshot navigation and other controls, collection sample rows and rows, find matches, act state changes, post-state controls/rows, and buttons under opened-window receipts. Non-control find matches and state-change markers remain visible as `!`-prefixed JSON lines. Operations that survived r63's defaults compaction stay on the control line.

### Replay sizes on r63 N

| Tool | Before chars / UTF-8 bytes / cl100k | After chars / UTF-8 bytes / cl100k | Char change |
|---|---:|---:|---:|
| snapshot | 664,577 / 665,565 / 199,578 | 451,891 / 452,873 / 136,949 | −32.0% |
| act | 251,053 / 252,122 / 69,984 | 223,236 / 224,305 / 62,641 | −11.1% |
| find | 61,833 / 61,901 / 16,534 | 45,427 / 45,495 / 11,810 | −26.5% |
| ocr | 94,855 / 94,884 / 42,274 | unchanged | 0% |
| read_rows | 22,115 / 22,115 / 5,852 | unchanged | 0% |
| screenshot | 16,965 / 16,973 / 4,546 | unchanged | 0% |
| other tools | 829 / 829 / 278 | unchanged | 0% |
| **Total** | **1,112,227 / 1,114,389 / 339,046** | **855,318 / 857,474 / 264,350** | **−23.1%** |

The replay's lost-ref audit found **0 lost refs**. It found two refs used without appearing in any earlier raw receipt (`u00:019` in Paint and `u00:03d` in Regedit); these are agent-invented refs, not refs dropped by serialization.

### Risks and tool-text wording

The block is compact but less self-describing than JSON. Haiku must treat each line as a distinct control and parse quotes, escaped newlines, and bracket attributes consistently. Collection cells, row grouping, duplicate-label context, and accessibility details are easier to lose when flattened; the prototype preserves refs but does not prove that the agent will make equally good decisions from those lines. Newlines appear escaped inside the JSON string block, another parsing burden.

If adopted, a 64-character tool-text addition would make the grammar explicit while staying under the 80-character limit: `UIA control lists use one ref role "label" [state/ops] per line.` The replay alone is not evidence that this format preserves pass rate; it needs review before any server change or VM measurement.
