# Answer-format assistant roadmap

Status: implemented offline in this worktree. The feature is deterministic, evidence-scoped and off by default in benchmark harnesses. It is not a row-selection binder and it never uses task ids, benchmark gold labels, product names or expected answers.

## Problem

Gate 2/3 showed that part of the oracle binder's gain came from output form rather than row meaning:

- dimensions answered with or without the requested unit,
- ratings answered as percent versus raw scale,
- exact source strings shortened into plausible but unequal strings.

Those are deterministic transformations once the goal and output schema state the requested form. Row selection by meaning remains the model's job.

## Design

The implementation is split into small modules:

- `grounder_tool/server/answer_cues.py` infers generic form cues from goal text and the caller-provided output schema.
- `grounder_tool/server/answer_units.py` recognizes units, converts within length/mass families and builds canonical quantity forms.
- `grounder_tool/server/answer_format.py` analyzes typed collection evidence and compacts the result for responses.
- `grounder_tool/server/answer_notes.py` compares terminal answers with recently read evidence and returns non-blocking notes.

Analysis uses the original collection rows, not only the agent-visible SQL representation. It is scoped to the rows and columns exposed by the read when those are known. The raw row payload is unchanged.

## Cue rules

Cue detection is intentionally generic.

### Units and dimensions

- Explicit phrases such as `in inches`, `as cm`, `using kg` select a target unit.
- Schema property names and descriptions can select a target unit (`width_inches`, a description mentioning centimeters). Snake-case unit names embedded in goal text are read the same way.
- Dimension words (`width`, `height`, `size`, `dimensions`, `length`, `depth`, `weight`) mean that a unit-bearing answer is required even when no conversion target is explicit.
- Conversion is limited to common length units (`in`, `cm`, `mm`, `ft`) and mass units (`lb`, `kg`, `oz`, `g`). Cross-family conversion is never guessed.
- Compound strings such as `16*24 in` expose width and height canonical forms. A conversion is preferred only when a cue requests it; otherwise the source-unit form is preferred for a dimension cue.
- Unitless numeric answers that match recently read unit evidence are candidates for a `done` note, but are never corrected or rejected.

### Ratings

Typed rating cells expose raw/scale and percent forms. A preference is chosen only from explicit cues:

- `percent`, `percentage` or `%` prefers percent;
- `out of 100` prefers percent; `out of N` for other N, `star(s)` or raw-scale wording prefers the scale form;
- no cue means no preference, although both forms can still be exposed.

This deliberately leaves genuinely under-specified rating tasks unresolved. The rules cannot know a hidden evaluator's preferred normalization when the goal and schema do not state it.

### Exact strings

String cells always retain the exact source text. When an exact/schema-string cue applies, exact source text is the preferred form. The standard embedded response instructions also supply a generic cue: simple `retrieved_data` values are exact strings unless the objective explicitly asks for objects/keys. The evidence flags source punctuation or likely shortened prefixes, but the feature does not invent a cleaned replacement. It reports the exact source and lets the agent choose it.

`done` notes cover two conservative cases:

- the answer is a substantial prefix or recognized shortened form of a recently read exact string;
- the answer normalizes to the same words but differs in case, punctuation or whitespace.

An answer that exactly matches another exact evidence string is not flagged merely because it is also a prefix of a longer string.

### Money and dates

Money exposes numeric, currency-code and formatted forms. Dates expose ISO form, plus an explicitly requested numeric form such as `MM/DD/YYYY`, `DD/MM/YYYY` or `YYYY/MM/DD`, or explicit ISO representation when stated. Dates and money do not get arbitrary guessed preferences.

### No cue

With no cue, output contains exact text and typed metadata where relevant, but no preferred form. This is the control condition: the assistant should expose canonical evidence without steering when the task does not state a form.

## Surfaces

### `read_rows` / query responses

When enabled, structured query responses include an `answer_format` object beside the unchanged rows. SQL query responses use the same path after mapping visible SQL output names back to source columns where possible. In serialized responses the compact binding/form metadata is ordered before the potentially large row payload; row order and row values are unchanged.

The object is compact:

- global non-sensitive cues (`unit`, `unit_required`, `rating`, `exact_strings`, `date_format`);
- up to eight relevant columns;
- at most two example cells per column, with `example_count` when more evidence exists;
- per-cell `exact`, typed value metadata, canonical forms and any deterministic preferred form. When a typed cell has one deterministic preferred form, that form is also available as the cell's top-level `preferred` value so agents do not need to rediscover it inside type-specific nested metadata.

The cap prevents the assistant from becoming a hidden second copy of large result sets.

### `done`

For answered submissions, the server compares flattened scalar answer values with analyses retained from the last four reads. It may add `answer_format_notes` to the acknowledged receipt. Notes are informational only:

- no valid schema answer is rejected because of a note;
- no answer is rewritten;
- at most six notes are returned;
- notes are keyed by answer path and kind to avoid repeated noise.

## Flags and defaults

- `grounder-mcp --answer-format on|off`; if omitted it follows `--goal-context` (`on` when goal context is on, otherwise off). This makes the product default useful while retaining an independent A/B control.
- `demo/cli_bench.py --grounder-answer-format on|off`, default `off`.
- `runs/webarena/teacher/run.sh`: `ANSWER_FORMAT` passthrough, default `off`.
- `runs/webarena/gate2/run.sh`: `ANSWER_FORMAT` passthrough, default `off`.

Benchmark defaults preserve existing behavior. Any measurement must opt in explicitly.

## Tests

`tests/test_answer_format.py` covers:

- inches requested from centimeter source evidence;
- unconverted and converted unitless dimension answers in `done`;
- rating percent versus raw-scale cues;
- exact strings with punctuation and duplication preserved (`Slate 12*18`, doubled-token-like strings);
- punctuation/case-normalized exact-string notes;
- exact match to one row not being flagged as a prefix of another row;
- money forms;
- no-cue behavior with no preference;
- explicit date formats and ISO fallback;
- SQL response surfacing;
- backward compatibility when the flag is off or context is absent.

Run:

```bash
uv run --extra train --extra tool pytest -q tests/test_answer_format.py
```

The broader offline check is:

```bash
uv run --extra train --extra tool --extra datasets-convert pytest -q -k 'not live'
```

Tests with `live` in their node id are excluded because they require the local WebArena sites. Any additional live-site-dependent tests not named that way should be reported rather than run in a shared benchmarking environment.

## Known boundaries

- The analyzer is heuristic. It favors precision over recall and returns no preference when cues conflict or are absent.
- Width/height ordering for a two-dimensional string follows the source order. It does not infer physical orientation.
- SQL aliases that cannot be mapped back to a source column conservatively widen analysis rather than guessing.
- The feature does not decide which row is semantically correct. Aspect, paraphrase and product-type boundaries remain model/binder work.
- Percent cues written only in evaluator gold, not in the task or schema, are intentionally invisible.

## Proposed Gate 4 measurement

Purpose: separate deterministic output-form gains from semantic row-selection gains.

Use the same task set as Gate 2 plus held-out tasks, fresh Docker state per attempt, matched repeats and interleaved arm order. Keep model, harness, max calls and scoring fixed.

Arms:

| Arm | Goal context | Answer-format rules | Oracle binder | Meaning |
| --- | --- | --- | --- | --- |
| A1 | on | off | off | context-only baseline |
| R | on | on | off | deterministic form assistance |
| RO | on | on | oracle | form assistance plus oracle row selection |

Primary outcomes:

1. strict task success;
2. form-only failures among otherwise correct rows, classified offline;
3. answer edit distance/normalization mismatches for string answers;
4. token, wall-time and tool-call cost.

Decision rules:

- `R - A1` estimates how much oracle gain deterministic form rules capture.
- `RO - R` estimates the residual gain attributable to oracle row selection.
- If `R` captures most of the prior `A3 - A1` gain on unit/exact-format tasks but little on aspect/product-boundary tasks, the product split is validated.
- If `RO` is not additive or regresses, inspect interference before increasing either component's strength.

Pre-register excluded attempts in the same way as Gate 2: MCP-not-ready and agent rate-limit infrastructure failures are not model outcomes. Do not use gold answer text to tune cue rules; tune only from generic error classes.
