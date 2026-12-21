# r63 short UIA references

## Decision

Use one fixed 7-character format for every emitted Windows UIA element reference:

```text
uSS:NNN
```

`SS` is a two-character lowercase base36 alias for the UIA surface. `NNN` is a three-character lowercase base36 alias for one saved node identity on that surface. The colon and `u` marker are always present. References never include the surface id or revision, and single-window and multi-window sessions use the same shape.

## Alias allocation and collisions

One registry belongs to each `GrounderCore` session. Surface aliases are allocated monotonically from `00` through `zz`; node identity aliases are allocated sequentially per surface from `000` through `zzz` (46,656 identities). The registry keys them by internal node id plus the saved role, label, context, and row identity. If the identity at a reused node id changes, allocate a new alias and retain the old mapping for prior refs. Exhaustion fails closed; the server never changes the printed form to handle a collision or capacity limit.

The surface part routes an unpinned action to the intended UIA surface and distinguishes identical node ids on different windows. The node part names an internal UIA node within that surface. Alias lookup is performed by the same registry used to emit refs, so serialized and accepted refs share one mapping.

## Resolution and compatibility

For UIA input, resolve the surface alias first, then compare the saved identity with the latest committed page. A current node id is accepted only when identity and row membership still match. If it was recycled or disappeared, resolve only to one exact identity match; otherwise return `stale_ref` with `snapshot(surface=<resolved surface>)` as `next_call`. Never guess among duplicates.

Continue accepting revisioned canonical refs (`surface:rN:node`) and the existing compact legacy form (`rN:node`) wherever an existing UIA input consumes an element ref; these remain accepted by act and find. For `read_rows`, a legacy or short ref may identify a collection anchor by its exact visible label, and only a unique collection match is accepted; collection names and handles keep their established path. Every ref in a read_rows result is short. Legacy element refs use the existing validation path. Every UIA response emits only the fixed short form, including when a legacy ref was supplied. Web and AX refs keep their existing parser, serializer and representation.

## Surface and revision contracts

The envelope's full `surface` id and integer `revision` remain unchanged. Revision remains required for snapshot/find freshness, legacy ref validation, coordinate frame authority, and action-level stale-revision checks. Only the UIA element ref drops its embedded revision; this avoids multiplying ref length by revision digits and uses the identity catalog for stale behavior.

## Serialization coverage

`ref_for_element` is the output boundary for UIA refs. All snapshot, find, act, state_changes, post_state, window_open, read_rows, error candidate, and next_call references must pass through it or the common UIA ref normalizer. A generic receipt walker rejects any UIA ref outside `^u[0-9a-z]{2}:[0-9a-z]{3}$`. It also asserts that refs across those receipt kinds use the same representation.

## Regression protection and measurement

- Confirm cross-revision resolution while a node remains present.
- Confirm a missing node rebinds only to one exact identity; ambiguous matches fail with snapshot recovery.
- Confirm the same node hash on two surfaces produces different refs and routes correctly.
- Confirm old long-ref input still works for act, find and collection-anchor read_rows.
- Assert Web schemas and output fixtures are byte-identical and the macOS AX receipt remains unchanged.
- Re-serialize the r61 N transcripts and report chars plus cl100k token estimates by tool. `tiktoken` is a proxy for Haiku tokenization, not a billing estimate.
- Audit every later-used ref against prior tool output after normalizing to the proposed short form.

No tool description change is needed: refs are opaque identifiers and the current instructions already tell the agent to copy refs from receipts.

## Replay and test results

Replayed all 709 text tool results in the 42 r61 N transcripts for both widths. The script rewrites reference values only and counts compact JSON character and `cl100k_base` token deltas; token counts are a tokenizer proxy, not Haiku billing tokens.

| Tool | Calls | 12-char saved chars / tokens | 7-char saved chars / tokens |
|---|---:|---:|---:|
| snapshot | 141 | 94,226 / 46,775 | 121,081 / 65,272 |
| act | 341 | 28,560 / 14,294 | 36,695 / 19,712 |
| find | 92 | 7,452 / 3,766 | 9,582 / 5,260 |
| read_rows | 20 | 51 / 27 | 66 / 39 |
| other tools | 115 | 0 / 0 | 0 / 0 |
| **Total** | **709** | **130,289 (11.7%) / 64,862** | **167,424 (15.1%) / 90,283** |

The 7-character refs save 37,135 additional characters over the 12-character version, a 3.3 percentage-point reduction in total tool-result text. This exceeds the 2% selection threshold.

The 500-control emission microbenchmark measured 0.148 ms for the legacy path and 0.542 ms for UIA aliases, or 0.394 ms added. The test asserts the added overhead stays under 5 ms. The registry stores identity tuples rather than deep-copied `Element` objects.

The lost-ref audit found two later Notepad Save As clicks whose refs were never present in earlier results. `uia-30409490:r1:uia-cancel` was an agent fabrication (the agent guessed “Cancel”); `uia-103678960:r1:uia-h0787f5d1` was also already stale/unknown in its recorded response.

The focused suite over the touched files and UIA receipt/serialization importers passed **243 tests**; two `test_server_action_batch.py` MCP stdio tests were deselected because the sandbox cannot bind their local socket. This includes the web schema/output fixtures and macOS advertised text/AX receipt assertions. A broader importer sweep completed with **618 passed, 3 skipped, 13 failed, and 236 errors**. Those failures/errors were environmental: Chromium launch ended with `bootstrap_check_in ... Permission denied`, and local HTTP fixture servers failed with `PermissionError: Operation not permitted` on socket bind. The targeted short-ref, action-batch, and committed-lines cases all passed. The review-reported relevance-latency p95 was not rerun while the r62 host run was active.
