# r65 UIA text-block serialization

## Result shape

Windows UIA snapshot, find, act, and OCR calls now return two `TextContent` blocks when they contain moved data. The first is the compact JSON envelope; moved JSON fields contain the string `text_block`. The second block has one named section per control list or OCR list, with real newlines. Empty lists remain in JSON.

Control lines use one grammar everywhere: `ref role "JSON-escaped label"` with optional ` {json}` attributes. Empty attributes are omitted. The optional JSON carries checked/selected/expanded/focused/enabled/value state, non-default operations, and remaining control metadata. Collection sections print column names once, then one row per line with the row ref and cells in fixed column order. Cells and row actions use the same control-line grammar. OCR sections print `"text" @x,y`; `center` is preserved in the existing coordinate frame and the redundant `box` is omitted.

The Windows desktop instruction adds 56 characters: `UIA JSON then lines: ref role "label"; OCR: "text" @x,y.` Web and AX envelopes bypass the serializer unchanged. No tool schema or W-arm behavior changed.

## Accounting and transport

`demo/macapps/proxy.py` already sums the character lengths of every text block in `volume()` and joins all text blocks for its call log. `demo/cli_bench.py` concatenates every text block from Claude Code's `tool_result` transcript when it calculates `model_visible_chars`; it will count this second block. The Windows benchmark uses the same proxy, while W returns the same one-block result as before.

FastMCP's result conversion accepts a list of `TextContent` objects and emits each block separately. A local `FastMCP.call_tool()` test confirms both blocks survive; a proxy logger test confirms both are counted and logged. This also follows the Claude transcript path used by the benchmark; no Windows VM or model session was used here.

## r63 N replay

`tools/replay_uia_text_blocks.py` replays each r63 N text result through the production serializer. It joins text blocks the same way `cli_bench.py` counts model-visible chars and uses `tiktoken cl100k_base` as a token proxy. The transcript replay had 42 attempts and 690 tool calls. Before/after totals are:

| Tool | Calls | Before chars | After chars | Char change | Before cl100k | After cl100k | Token change |
|---|---:|---:|---:|---:|---:|---:|---:|
| snapshot | 163 | 664,577 | 522,488 | −21.4% | 199,578 | 161,808 | −18.9% |
| act | 321 | 251,053 | 236,745 | −5.7% | 69,984 | 66,584 | −4.9% |
| find | 64 | 61,873 | 48,932 | −20.9% | 16,545 | 13,291 | −19.7% |
| ocr | 37 | 94,855 | 41,001 | −56.8% | 42,274 | 17,299 | −59.1% |
| read_rows | 25 | 22,115 | 22,115 | 0.0% | 5,852 | 5,852 | 0.0% |
| screenshot | 34 | 16,965 | 16,965 | 0.0% | 4,546 | 4,546 | 0.0% |
| other tools | 46 | 1,070 | 1,070 | 0.0% | 346 | 346 | 0.0% |
| **Total** | **690** | **1,112,508** | **889,316** | **−20.1%** | **339,125** | **269,726** | **−20.5%** |

The broader raw total includes small `read_text` and `wait` results that the earlier r63 summary did not count. The serializer removed no ref later used by the agent. Two refs used without appearing in a prior result (`u00:019` in Paint and `u00:03d` in Regedit) were already agent-invented in r63.

## Tests and risks

Added tests cover line parsing for snapshot/find/act lists and collection rows, OCR text/center with quotes/newlines/Unicode, uniform control grammar, unchanged web/AX envelope bytes, unchanged read_rows records, FastMCP's two-block result conversion, and proxy multi-block accounting. The relevant host tests passed: 190 passed across the new test, desktop visual, server desktop, action-batch, MCP, and timeout-guard suites. (Those fixture tests required local ephemeral-port access.)

The second block is a new presentation shape for Haiku. JSON-escaped labels and one line per ref make boundaries explicit, while control metadata remains JSON inside each line. Collection headers repeat only once per collection. OCR points remain clickable because `center` and `coordinate_frame` are unchanged. Risks are Haiku treating the second block as separate evidence, and line attributes being less familiar than JSON objects. No pass-rate claim is made before VM measurement.
