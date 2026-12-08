# macOS AX latency — Phase 0C

Date: 2026-12-08
Branch: `t3/macos-ax-latency`

## Measurement tool

`tools/latency_ax_bench.py` is the runnable harness for this table: it checks the console lock state
(and exits cleanly with a message while locked), launches the fixture, warms both binaries, measures
snapshot / single-act / 5-action batch latency with raw samples, cache-hit rate, binary SHA-256 and
p50/p95, and verifies byte-identical dump JSON between the before and after binaries on the same
static state.

```bash
uv run python tools/latency_ax_bench.py \
  --before-binary <base-7e485c6-axdump> --after-binary grounder/extract/macos/.build/release/axdump \
  --samples 20 --mode both --out runs/roadmap/latency-phase0c.json
```

The tool launches the built fixture binary (`grounder/extract/macos/Fixtures/GrounderFixture/.build/release/GrounderFixture`,
build it with `swift build -c release` in that package) and runs two modes: `raw` times the axdump
binaries directly — every action sample re-snapshots first so the cache token is current, then presses
the "Enable fixture mode" checkbox with full `--node/--expected-tag/--expected-label/--expected-bounds`
validation on both arms — while `e2e` times GrounderCore/AXAdapter act calls with a pre-extract /
dispatch / post-extract phase split. `AXDUMP_COUNT_IPC=1` makes axdump print its per-run AX round-trip
tally to stderr for offline IPC verification. The console-lock check fails closed: any uncertainty
exits before measuring.

## Status

Live timing is **pending**. The macOS console was locked during implementation (`IOConsoleLocked` was true). Both live probes failed closed as expected: the fixture process started, but `axdump` could not see its window while the console was locked, and Finder likewise exposed no accessible window. Per the task instructions, no live action timing was collected in that state.

## Implemented latency changes

1. `axdump` now fetches the walker hot attribute set with `AXUIElementCopyMultipleAttributeValues`. Unsupported attributes are treated exactly like failed single-attribute reads; if the batched call itself fails, the walker falls back to the old per-attribute path.
2. `axdump --stdio` retains the elements from the latest completed full walk under a generation token. Element actions can pass `--cache-walk`; the helper validates the retained element in one batched read covering role, subrole, title, description, value/help/placeholder inputs, frame, enabled state and backing window. Any absent or mismatched identity data falls back to the existing fresh re-walk resolution. A newer full walk replaces the generation, so old tokens cannot resolve.
3. The Python core skips the pre-dispatch full extraction only for one explicit ref at the exact currently committed revision when the adapter has the matching helper generation. Stale refs, fills, missing cache metadata and non-AX adapters keep the conservative full extraction path.
4. Batched actions use the native target/window validation at every step. When the helper reports that the bound window did not change, intermediate post-action full dumps are deferred and one authoritative extraction is committed at batch end. If the native window state changes, that step extracts immediately.
5. `AXManualAccessibility` is set on application elements by default and rejection is ignored. `--no-manual-accessibility` disables the opt-in.
6. The desktop canary's scoped AX adapter now uses the same persistent `AXHelper` transport as the production adapter. The scoped UIA guard no longer performs a convenience-only snapshot before delegating to the base action path.

## Measurement method for the unlocked follow-up

Measure before and after in the same unlocked console session, with the same fixture build and a warm helper. Use base commit `7e485c6` for the **before** arm and this branch for the **after** arm. Do not mix the old one-shot transport numbers with the new persistent-helper arm.

Suggested protocol:

1. Build both binaries with `swift build -c release`.
2. Build and launch only the repository-owned `GrounderFixture.app`.
3. Warm each arm with one snapshot and one harmless focus action; discard those samples.
4. Collect at least 20 samples each for:
   - snapshot: one full `adapter.snapshot(surface)` / core extraction;
   - single act: end-to-end `core.act` for a current-revision harmless fixture ref;
   - 5-action batch: end-to-end `core.act([...])` with five harmless current-revision fixture actions.
5. Report p50 and p95 milliseconds. Also record helper cache-hit counts where available.
6. Repeat the same measurements against a TextEdit throwaway document if the console and permissions allow it. Do not use or inspect user documents.
7. Include the exact fixture commit, binary SHAs or build hashes, sample counts, raw arrays, and whether the screen recording/accessibility permissions were already warm.

Result table to fill in:

| target | operation | before p50 ms | before p95 ms | after p50 ms | after p95 ms | samples |
|---|---|---:|---:|---:|---:|---:|
| GrounderFixture | snapshot | pending | pending | pending | pending | pending |
| GrounderFixture | single act | pending | pending | pending | pending | pending |
| GrounderFixture | 5-action batch | pending | pending | pending | pending | pending |
| TextEdit | snapshot | pending | pending | pending | pending | pending |
| TextEdit | single act | pending | pending | pending | pending | pending |
| TextEdit | 5-action batch | pending | pending | pending | pending | pending |

## Correctness guardrails that timing must not bypass

- A cache miss or identity mismatch is never acted on directly; it falls back to the fresh re-walk validator.
- A disabled target still fails as disabled.
- A changed frame, role, label-bearing attribute, enabled state or backing window invalidates the direct dispatch.
- Every new full walk rotates the cache generation.
- Batch re-resolution remains strict: no lookalike rebinding inside a batch.
- Transport failure after any byte of an action request is outcome-unknown and is never replayed.
