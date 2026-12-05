# Local-agent benchmark: weak local models vs MCP tool surfaces

A zero-quota benchmark that measures how easy two browser MCP servers are to use for
**weak agents**: small local models served by Ollama. It compares

- **grounder** — this repo's MCP server (`grounder_tool.server.mcp_app`, v2 snapshot-first
  tools `snapshot` / `open` / `act` / `read_rows` / `run` / `done`), and
- **pw-mcp** — upstream Playwright MCP `0.0.84` (pinned in `.cache/competitors`, launched the
  same way `demo/competitors.py` launches it) with its **complete default tool list**, including
  `browser_evaluate` and `browser_run_code_unsafe`. Nothing is filtered out.

No cloud APIs, no agent CLIs, no quota. Headless Chromium from Playwright's bundled browser.

## How to run

```bash
# full fixture matrix: both models x both arms x 4 tasks x 2 repeats
uv run python -m tools.local_agent_bench

# development smoke: one task, one model, one arm, one repeat
uv run python -m tools.local_agent_bench \
  --models qwen3:8b --arms grounder --repeats 1 \
  --task-ids fixture-reviews-lowest-author --out runs/local-agent/smoke

# WebArena dev split (dev tasks only; requires the WebArena containers on their usual ports)
uv run python -m tools.local_agent_bench --webarena-dev --limit 4 \
  --models qwen3:8b --arms grounder --repeats 1
```

Requirements: Ollama serving on `localhost:11434` with the models pulled
(`ollama pull qwen3:8b`, `ollama pull llama3.2:3b`). Re-running with the same `--out`
directory skips runs already present in `results.jsonl` (resume support).

Output per run directory: `results.jsonl` (one row per run), `summary.md` (per arm/model
aggregates), `config.json`, `logs/<run-id>.transcript.jsonl` (full message-level transcript
including the exact tool schemas offered), `logs/<run-id>.json` (run record), and HAR network
traces in WebArena mode.

## What is measured

Per run: outcome (`correct` / `wrong_answer` / `no_done` / `turn_cap` / `wall_cap` /
`model_error` / `harness_error`), tool calls, first-call validity (schema-valid, known tool,
not an error), error calls and errors by code, invalid-JSON / hallucinated-tool /
schema-invalid / textual-tool-call counts, turns, prompt+completion tokens as reported by
Ollama (`prompt_eval_count` / `eval_count`), wall seconds, final answer, done-called.

Fairness properties:

- **Identical system prompt and task text for both arms.** No arm-specific hints beyond each
  server's own tool descriptions. The prompt states the browser is already open at the start
  page and to call `done` with the answer.
- **Native Ollama tool calling** (`/api/chat` with `tools=`), temperature 0, thinking off.
  Models that emit tool calls as text are counted (`textual_tool_calls`) and nudged, not
  silently corrected.
- **Playwright MCP exposes its normal default tool list** — 25 server tools including the
  code-execution tools (`browser_evaluate`, `browser_run_code_unsafe`). A harness-provided
  terminal `done` tool is added because upstream has none; grounder has a native server-side
  `done`, so no synthetic tool is added there. Both facts are recorded per run
  (`synthetic_done`, `tools_offered`, `server_tools`).
- Tool results are truncated at 12k characters for both arms (recorded in the transcript).
- Turn cap (default 12) and wall cap (default 90 s) count as failures.
- Wall time measures the agent loop after the MCP server is up; server startup is excluded.
  Token counts are cumulative across all turns, so they include re-evaluation of the growing
  context — exactly what a small-model user pays.

## Fixture tasks

Four programmatically-checked tasks built from `tests/fixtures/*.html`, served by a local
throwaway HTTP server (no ports 7770/7780, no WebArena containers):

| task | what it tests | answer check |
|---|---|---|
| `fixture-form-confirmation` | fill email/name/radio form, submit, read confirmation code | exact `FORM-8842` |
| `fixture-reviews-lowest-author` | scan review list, find lowest rating's author | exact `B. Kim` |
| `fixture-table-grand-total` | paginate a 3-page table, sum 9 totals | regex `$1,008` variants |
| `fixture-products-final-80` | paginate product list, identify product with 80% on final page | exact `Iota Headset` |

The form fixture is deliberately realistic: the shipping method is a **radio group**, so an
agent that guesses selectors without looking at the page fails — that failure is the
measurement, not a fixture bug. Incorrect form submissions render an error page without the
confirmation code, so guessing is not rewarded.

## Results (fixture matrix, 2026-12-05)

Run directory: `runs/local-agent/fixture-matrix/` — 32 rows (2 models × 2 arms × 4 tasks × 2
repeats), sequential, temperature 0, 12-turn cap, 90 s wall cap. Full per-run data in
`results.jsonl`, aggregate table in `summary.md`, transcripts in `logs/`.

### Headline numbers

| model | arm | success | tokens/run | calls/run | errors/run | first-call validity | outcomes (8 runs) |
|---|---|---|---|---|---|---|---|
| qwen3:8b | grounder | 0/8 | 27,273 | 8.5 | 3.0 | 8/8 | 4 wrong_answer, 3 turn_cap, 1 wall_cap |
| qwen3:8b | pw-mcp | 0/8 | 42,767 | 9.6 | 2.9 | 8/8 | 2 wrong_answer, 5 turn_cap, 1 wall_cap |
| llama3.2:3b | grounder | 0/8 | 12,513 | 3.8 | 3.2 | 2/8 | 2 wrong_answer, 6 turn_cap |
| llama3.2:3b | pw-mcp | 0/8 | 17,761 | 6.6 | 6.0 | 0/8 | 3 wrong_answer, 4 turn_cap, 1 wall_cap |

Per-task outcomes:

| task | qwen grounder | qwen pw-mcp | llama grounder | llama pw-mcp |
|---|---|---|---|---|
| form-confirmation | turn_cap ×2 | wall_cap, turn_cap | turn_cap ×2 | wall_cap, wrong_answer |
| reviews-lowest-author | wall_cap, turn_cap | turn_cap ×2 | turn_cap ×2 | turn_cap ×2 |
| table-grand-total | wrong_answer ×2 | turn_cap ×2 | wrong_answer ×2 | turn_cap ×2 |
| products-final-80 | wrong_answer ×2 | wrong_answer ×2 | turn_cap ×2 | wrong_answer ×2 |

### What the data does and does not show

**No cell produced a single correct answer.** At this difficulty level, with these two weak
models and a 12-turn cap, neither MCP surface yields task success. That is an honest result,
not a bug in the harness: measurement integrity was verified per-run (below). The benchmark's
discriminating power is in the *shape* of the failures:

1. **qwen3:8b operates both surfaces competently at the syntax level** (first-call validity
   8/8 on both arms, zero schema-invalid calls on grounder) but fails semantically. Its
   failures on the two surfaces differ in kind:
   - On **grounder**, qwen usually completes a full correct *retrieval* trajectory and then
     fails on reasoning: on the table task it correctly paginated, read all nine rows
     ([100,103,106]+[109,112,115]+[118,121,124]) and still answered `930` instead of
     `$1,008` — pure arithmetic failure with perfect data. On the products task it saw
     `Iota Headset, rating 4/5` and answered `Theta Earbuds` (2.65/5) — the stars→percent
     conversion defeated it. On the form task it filled and submitted the form flawlessly in
     **5 calls** (type, type, set_checked, click — no errors), then could not extract the
     static confirmation text: it tried `read_rows` on a non-collection page and raw
     `document.querySelector` inside `run` (the sandbox has no `document`; the documented
     escape hatch `page.evaluate()` was never discovered). 4/8 runs ended in a definitive
     (wrong) answer — the loop converged.
   - On **pw-mcp**, qwen's dominant failure is *flailing without converging* (5/8 turn_cap).
     The signature pattern: treating `browser_find` as a semantic query engine — searching
     page text for phrases like `"customer review list"`, `"lowest rating"`, or regexes like
     `Total\s*[$\d,]+` (11 near-identical calls in one run), and never reading the actual
     rows. On the form task it looped `browser_fill_form` with guessed selectors
     (`select[id="shipping-method"]` — the fixture uses radio buttons) without ever taking a
     snapshot to look at the page first.

2. **llama3.2:3b can barely operate either surface at the syntax level.** First-call validity
   2/8 (grounder) and 0/8 (pw-mcp). It emits `"columns": "['Author']"` — a string containing
   a Python-repr list instead of a JSON array — writes tool calls as plain text
   (`textual_tool_calls`: 48 events on grounder, 9 on pw-mcp), and produces malformed answers
   like `"{'$': 123.00}"`. Notably, schema-invalid calls were almost twice as frequent on
   pw-mcp (45 vs 26 across 8 runs): Playwright's larger, more deeply-nested schemas (e.g.
   `browser_fill_form`'s array-of-objects argument) are harder for the weakest model to
   instantiate correctly. That is a surface-usability difference, measured honestly.

3. **Token cost differs substantially even in failure.** For qwen3:8b the pw-mcp arm consumed
   57% more tokens per run than the grounder arm (42.8k vs 27.3k) for comparable call counts —
   Playwright's responses echo large accessibility trees and generated Playwright code, while
   grounder's envelopes are compact. For a local-model user, tokens are time: at local
   inference speeds that difference is the difference between a 30-second and a 50-second task.

4. **first-call validity is the cleanest surface-usability metric here** because it is
   independent of task difficulty: both models × both arms × the very first tool call. qwen:
   8/8 vs 8/8 (tie). llama: 2/8 vs 0/8 — the only cell-level validity difference observed, in
   grounder's favor, though the sample is small.

### Error codes observed

- grounder: `script_error` ×16 (sandbox API misuse — raw `document`/`window` access),
  `schema_validation` ×26 (llama's malformed arguments), `invalid_query` ×6 (read_rows sort
  syntax), `unknown_collection` ×2.
- pw-mcp: `schema_validation` ×47 (45 llama, 2 qwen), `error` ×24 (Playwright action
  failures — mostly guessed selectors not matching elements).

### Verification of measurement integrity

- Every produced row was traced. No harness artifacts: llama's first-call-invalid events are
  genuine malformed arguments (string-typed arrays), not validator bugs.
- qwen's `wrong_answer` rows were checked against the data the model actually received: in the
  table and products tasks the correct answer was present in the tool results in context; the
  model's extraction/reasoning failed, not the retrieval.
- One `harness_error` row (a transient anyio ExceptionGroup during MCP server startup, machine
  under memory pressure) was deleted and re-run cleanly; the re-run completed as `turn_cap`.
- Repeats at temperature 0 are often bit-identical in call sequence (e.g. both form repeats
  consumed exactly 40,553 tokens) — see limitations.

## WebArena dev mode

`--webarena-dev` reads the frozen dev-split task list `runs/webarena/explore128/tasks.yaml`
(32 dev tasks, shopping + shopping_admin). The file's SHA-256 is pinned in the harness
(`01e0181c…93cc62`); a mismatch aborts rather than guessing provenance. Test-split tasks are
never read. Answers are scored with the **official WebArena evaluator** through the same
`tools.webarena score` path (`SCORER`), using per-run HAR traces: grounder records via
`--net-log` converted to HAR, Playwright MCP via the browser context's native HAR recording.
State management of the WebArena containers is deliberately **out of scope** for this harness —
reset/ensure-state before scoring runs the same way the reviewer does for other evaluations.

This mode is implemented and validated up to task loading and scorer wiring, but was **not
executed** as part of the fixture benchmark run reported above.

## Limitations

- **Small samples and near-deterministic repeats.** 2 repeats per cell at temperature 0;
  repeats of the same cell often produce identical call sequences, so they mostly measure
  serving nondeterminism rather than model variance. Treat differences of one run as noise.
- **Wall times are noise; wall_cap outcomes are lower-confidence.** The matrix was measured
  sequentially, but on a loaded machine (full-disk episodes during measurement caused severe
  memory/swap thrashing). Success, error, token, and first-call-validity metrics are
  speed-independent and unaffected; `wall_cap` is the one outcome class that depends on speed,
  so rows ending in `wall_cap` should be read as "unresolved", not as model failures.
- **Two models only**, both small (3B/8B). They frequently fail in ways a frontier model
  would not; that is the point of the benchmark, but it means results say nothing about
  strong agents.
- **Terminal-tool asymmetry is inherent**: grounder's server-native `done` validates the
  answer envelope server-side; Playwright's synthetic `done` is a harness no-op. The benchmark
  records rather than hides this difference.
- **Fixture tasks reward different things** — the form task requires write actions
  (`--allow-actions` on grounder), the read tasks reward pagination discipline. A single
  aggregate success rate across tasks hides this; read the per-task table.
- Tool-result truncation at 12k characters can hide page content from both arms equally.
- Ollama token counting includes full-context re-evaluation each turn; `prompt_eval_count`
  growth across turns reflects Ollama's caching behavior and is reported as-is.
