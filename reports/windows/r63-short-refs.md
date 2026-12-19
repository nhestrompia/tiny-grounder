# r63 short UIA references

## Decision

Use one fixed 12-character format for every emitted Windows UIA element reference:

```text
uSS:NNNNNNNN
```

`SS` is a two-character lowercase base36 alias for the UIA surface. `NNNNNNNN` is an eight-character lowercase base36 alias for a node on that surface. The colon and `u` marker are always present. References never include the surface id or revision, and single-window and multi-window sessions use the same shape.

## Alias allocation and collisions

One registry belongs to each `GrounderCore` session. Surface aliases are allocated monotonically from `00` through `zz`; node aliases are allocated per surface from a deterministic hash of the internal node id, with linear probing when a code is occupied by a different node id. Once allocated, mappings are retained for the session, including after a control or surface disappears. Therefore a collision changes only the alias mapping, never the printed form. If either fixed-width space is exhausted, fail closed with an error; do not emit a longer or alternate reference.

The surface part routes an unpinned action to the intended UIA surface and distinguishes identical node ids on different windows. The node part names an internal UIA node within that surface. Alias lookup is performed by the same registry used to emit refs, so serialized and accepted refs share one mapping.

## Resolution and compatibility

For UIA input, resolve the surface alias first, then the node alias against the latest committed page. If the internal node id is present, use that current control. If it is gone, use the saved identity for that alias and the existing exact `role + label + context` unique rebind. A missing or ambiguous match returns `stale_ref` with `snapshot(surface=<resolved surface>)` as `next_call`. Never guess among duplicates.

Continue accepting revisioned canonical refs (`surface:rN:node`) and the existing compact legacy form (`rN:node`) for act, find and read_rows inputs. Legacy inputs are resolved through the existing validation path. Every UIA response emits only the fixed short form, including when a legacy ref was supplied. Web and AX refs keep their existing parser, serializer and representation.

## Surface and revision contracts

The envelope's full `surface` id and integer `revision` remain unchanged. Revision remains required for snapshot/find freshness, legacy ref validation, coordinate frame authority, and action-level stale-revision checks. Only the UIA element ref drops its embedded revision; this avoids multiplying ref length by revision digits and uses the identity catalog for stale behavior.

## Serialization coverage

`ref_for_element` is the output boundary for UIA refs. All snapshot, find, act, state_changes, post_state, window_open, read_rows, error candidate, and next_call references must pass through it or the common UIA ref normalizer. A generic receipt walker will reject any UIA ref outside `^u[0-9a-z]{2}:[0-9a-z]{8}$`. It will also assert that refs across those receipt kinds use the same representation.

## Regression protection and measurement

- Confirm cross-revision resolution while a node remains present.
- Confirm a missing node rebinds only to one exact identity; ambiguous matches fail with snapshot recovery.
- Confirm the same node hash on two surfaces produces different refs and routes correctly.
- Confirm old long-ref input still works.
- Assert Web schemas and output fixtures are byte-identical and the macOS AX receipt remains unchanged.
- Re-serialize the r61 N transcripts and report chars plus cl100k token estimates by tool. `tiktoken` is a proxy for Haiku tokenization, not a billing estimate.
- Audit every later-used ref against prior tool output after normalizing to the proposed short form.

No tool description change is needed: refs are opaque identifiers and the current instructions already tell the agent to copy refs from receipts.
