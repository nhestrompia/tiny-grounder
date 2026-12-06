# M1 SFT data: teacher replay on the current grounder tool

Date: 2026-12-06. Data files are local-only under `runs/local-agent/sft/`; that directory is ignored by git. No eval-task goals, answers, HARs, storage state, or task-specific eval content are in this report.

## Leakage-safe pool verification

`tools/build_sft_from_teachers.py` reconstructs the pool programmatically instead of trusting the hand-written list:

1. Parse the 12 eval task IDs from `runs/local-agent/run_webarena_dev.sh`.
2. Load task families from the explore128 task metadata.
3. Select only grounder-arm explore128 wins with score 1.0.
4. Require both teachers (`haiku` and `luna`) for the task.
5. Exclude any task whose family equals an eval-task family.
6. Require the result to be exactly the expected 10 tasks / 20 trajectories; otherwise the build fails closed.

Verified pool tasks: wa-24, wa-120, wa-210, wa-213, wa-243, wa-275, wa-290, wa-300, wa-323, wa-387.

Verified pool families: 160, 180, 212, 222, 234, 244, 249, 250, 364, 1356. They are disjoint from the eval-task families. The machine-checkable record is `runs/local-agent/sft/pool.json`.

## Replay method

For every pool trajectory the builder:

- resets the WebArena state with `tools.webarena_smoke16 ensure-state`;
- starts the current grounder MCP server through the same `arm_session(..., profile="small")` path used by `tools/local_agent_bench.py`;
- translates old teacher calls to current arguments:
  - null-valued arguments are omitted;
  - `input`/`fill` actions canonicalize to `type`, `press` to `key`, and Enter chords to `ENTER`;
  - redundant consecutive duplicate calls are dropped;
  - stale refs are rebound only when the teacher observation identity matches exactly one current ref with a confident label/role/parent/href score;
  - legacy terminal `answer` values canonicalize to the tagged current `result` contract;
  - failed calls are dropped after trying a same-tool server `corrected_call` when one is present;
- captures the real current-tool JSON observations;
- extracts the final answer from the terminal server receipt and writes a score-compatible replay record plus browser HAR;
- scores the replay with the same official WebArena evaluator path used by the benchmark;
- keeps only official score 1.0 replays for SFT.

The terminal canonicalization is semantics-preserving: the server itself interprets a legacy `answer` object as `result={"answered": ...}` and returns that normalized result in the receipt. Because terminal calls end the trajectory, canonicalizing their recorded training target cannot alter any later observation.

## Replay results

20 trajectories replayed. 19 scored 1.0 and were kept; 1 scored 0.0 and was excluded entirely.

| teacher | trajectories | official 1.0 | effective steps | dropped calls |
|---|---:|---:|---:|---:|
| haiku | 10 | 9 | 89 | 14 |
| luna | 10 | 10 | 99 | 34 |
| total | 20 | 19 | 188 | 48 |

The single losing replay was the haiku wa-275 trajectory. One stale-ref search step did not transfer, the replayed search flow did not recover, and the official evaluator scored the terminal answer 0.0. Its nine effective steps were not used.

Across all replays there were 236 teacher calls: 188 effective current-tool steps and 48 dropped calls. No server `corrected_call` retry succeeded in this pool. Drop reasons:

| reason | count |
|---|---:|
| unknown_collection | 23 |
| stale_revision | 15 |
| stale_ref | 4 |
| redundant | 2 |
| not_actionable | 2 |
| type_mismatch | 1 |
| ambiguous_root | 1 |

Total replay time inside the per-trajectory loops was 394.1 s. The longest single replay was 44.0 s.

## Step-level dataset

The split holds out two whole pool tasks, wa-120 and wa-300, including both teachers for each task. The remaining eight pool tasks form the training split. This prevents same-task trajectory leakage between train and validation.

| split | kept source trajectories | records | act | done | open | read_rows | snapshot |
|---|---:|---:|---:|---:|---:|---:|---:|
| train | 15 | 136 | 21 | 15 | 27 | 17 | 56 |
| validation | 4 | 43 | 4 | 4 | 15 | 4 | 16 |
| total | 19 | 179 | 25 | 19 | 42 | 21 | 72 |

The numbers sum to the 179 effective steps in official-winning trajectories. There are no `find` targets because the teacher trajectories predate the current `find` tool; `find` is present in the offered schema but was never a teacher action.

Every record uses:

- system prompt: `tools/local_agent_bench.py` `SYSTEM_PROMPT` plus `runs/local-agent/prompts/m2-rules.txt`;
- tools: the exact Ollama/Qwen3 function schemas captured from the current grounder small profile;
- user message: the exact bench construction, with the pool task start URL and goal;
- history: prior structured assistant tool calls plus tool observations truncated by the benchmark's `MAX_RESULT_CHARS` rule;
- target: the next structured assistant tool call;
- `reasoning_content`: a short target-only rationale, matching the Qwen3 thinking format while keeping prior assistant history in the same public shape the bench sends to Ollama.

Legacy terminal targets are canonical tagged current calls, for example `done(result={"answered": ...})` rather than legacy `done(answer=...)`. Action targets use re-resolved current refs when the server receipt reports a canonicalized/re-resolved action.

## Token lengths

Lengths were measured with the actual `mlx-community/Qwen3-8B-4bit` tokenizer and Qwen3 chat template, including tools.

| split | records | min | p50 | p90 | p95 | max |
|---|---:|---:|---:|---:|---:|---:|
| train | 136 | 2,443 | 5,951 | 10,856 | 12,582 | 18,063 |
| validation | 43 | 2,457 | 6,420 | 13,273 | 16,139 | 19,102 |

For the first QLoRA run the training copy is filtered to records fitting `--max-seq-length 12288`. This avoids silent right-truncation of the final target in `mlx-lm`. The filtered copy is `runs/local-agent/sft/mlx-12288/`:

| split | input | kept | dropped | kept mean tokens | kept max |
|---|---:|---:|---:|---:|---:|
| train | 136 | 128 | 8 | 5,969.9 | 12,250 |
| validation | 43 | 38 | 5 | 6,212.7 | 12,011 |

Dropped long train targets: 3 `done`, 2 `open`, 2 `snapshot`, 1 `read_rows`. All 21 `act` train examples fit. The cap keeps 94.1% of train records and 88.4% of validation records.

## Limitations

- `find` has no positive target examples. If the eval shows unused or malformed `find` behavior, the next data round needs current-tool teacher collection or synthetic teacher-approved `find` steps.
- The training data is strongly biased toward `snapshot` and navigation/read flows. Only 25 official-winning `act` steps exist across the full pool.
- Eight very long train records are excluded at the initial 12,288-token cap. They are mostly late-trajectory records; raising memory-efficient sequence length or summarizing without changing the bench format is future work.
- Teacher error recovery is underrepresented because failed teacher calls are intentionally dropped. The data teaches successful evidence-grounded paths, not how to escape every error state.

## Direct-format derivative used for `sft1`

After the first training run, the dataset was copied to `runs/local-agent/sft/mlx-12288-direct/` with `reasoning_content` removed from target assistant messages. This derivative has identical leakage filtering, task splits, tools, user messages, prior history, truncation, and structured tool-call targets. It contains the same 128 train and 38 validation records that fit the 12,288-token cap:

| split | records | act | done | open | read_rows | snapshot |
|---|---:|---:|---:|---:|---:|---:|
| train | 128 | 21 | 12 | 25 | 16 | 54 |
| validation | 38 | 4 | 3 | 13 | 4 | 14 |

The derivative was built to test runtime-format sensitivity: the benchmark sends prior assistant messages without hidden reasoning text, while the serving renderer/parser can serialize target reasoning differently from the training-time chat template. Training on direct structured targets removes that hidden-field dependency. The original reasoning-bearing copy remains in `runs/local-agent/sft/mlx-12288/`; no additional tasks, teachers, eval content, or actions were added for the derivative.
