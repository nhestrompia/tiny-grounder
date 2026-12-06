# M3 SFT1 results: qwen3-8b-grounder-sft1

Date: 2026-12-06. Eval output: `runs/local-agent/webarena-dev-sft1/`. Baseline: `runs/local-agent/webarena-dev-qwen3-5e-rules/`.

## Training and serving recipe

- Base: `mlx-community/Qwen3-8B-4bit`; LoRA rank 8, 8 layers, scale 20, dropout 0, Adam lr `1e-5`, batch 1, max sequence 12,288, seed 17, prompt masked.
- Stage 1 used the reasoning-bearing M1 data for 80 iterations. Validation loss fell from 3.177 to 0.190 (best at the final checkpoint); train loss ended at 0.402.
- Stage 2 resumed that adapter for 20 iterations on the direct-format derivative (`mlx-12288-direct`), which removes target `reasoning_content` but keeps identical leakage filtering, histories, schemas, and tool targets. Validation loss ended at 0.153; train loss ended at 0.373. The final iter-20 adapter was used.
- Fuse/import: the adapter was fused with dequantization to fp16, imported into Ollama, and quantized by Ollama to int8. This was necessary because fusing back into 4-bit MLX weights requantizes weight plus adapter delta and destroys most of the small adapter update; the 4-bit fused artifact produced base-like or degenerate behavior in direct probes.
- Ollama metadata explicitly uses renderer `qwen3-vl-instruct` and parser `qwen3-thinking`. The final model is `qwen3-8b-grounder-sft1:latest` (9.3 GB). A `num_predict=256` parameter was added after uncapped runs showed unterminated generations consuming the full 300 s request timeout. The largest training target was about 500 characters, so 256 tokens is enough for valid calls; the cap only bounds pathological non-stop output. This serving difference is important when interpreting wall time.
- Quantization confound: baseline `qwen3:8b` is 5.2 GB 4-bit, while SFT1 is 9.3 GB int8. Because SFT1 still regressed, the precision advantage does not change the direction of the result.

## Headline comparison

| metric | base qwen3:8b + rules | SFT1 + rules |
|---|---:|---:|
| official wins | **1/12 (wa-273)** | **0/12** |
| pre-official outcome mix | 12 wrong_answer | 8 turn_cap, 3 wrong_answer, 1 model_error |
| `done` called | 12/12 | 3/12 |
| tool calls | 70 | 191 |
| error calls | 11 | 15 |
| total tokens | 340,496 | 2,183,984 |
| wall time | 3,489.3 s | 2,401.5 s |
| exact repeated tool calls | 0 | 78 |
| tasks with 3+ exact repeats | 0 | 9 |

Tool-use mix (calls/errors):

| tool | baseline | SFT1 |
|---|---:|---:|
| snapshot | 12/0 | 115/0 |
| open | 20/0 | 18/0 |
| read_rows | 19/11 | 36/7 |
| act | 2/0 | 13/2 |
| find | 5/0 | 0/0 |
| done | 12/0 | 9/6 |

SFT1 error codes: `invalid_result` 6, `unknown_column` 2, `stale_ref` 2, `internal_error` 2, `invalid_sql` 1, `invalid_query` 1, `type_mismatch` 1.

## Per-task comparison

Columns: official score, outcome, calls/errors, tokens, wall seconds.

| task | baseline | SFT1 | SFT1 failure mode |
|---|---|---|---|
| wa-6 | 0, wrong_answer, 5/1, 21,686, 112.0 | 0, turn_cap, 17/2, 199,398, 255.5 | repeated `snapshot(budget=800)` 12 times; two `unknown_column` read errors |
| wa-43 | 0, wrong_answer, 6/3, 30,400, 261.6 | 0, turn_cap, 25/0, 243,756, 124.4 | repeated snapshot 16 times; no recovery/navigation progress |
| wa-109 | 0, wrong_answer, 6/1, 32,895, 300.8 | 0, wrong_answer, 19/1, 176,948, 187.0 | reached `done`, but after 9 repeated snapshots and one invalid SQL call; answer incorrect |
| wa-202 | 0, wrong_answer, 5/0, 18,309, 138.8 | 0, turn_cap, 17/1, 198,246, 274.3 | repeated snapshot 12 times; one internal read error |
| wa-203 | 0, wrong_answer, 4/0, 14,279, 140.7 | 0, wrong_answer, 12/4, 112,142, 137.1 | reached `done`, but three terminal payloads were `invalid_result`; final answer incorrect |
| wa-238 | 0, wrong_answer, 5/2, 26,712, 554.8 | 0, model_error, 1/0, 2,482, 34.4 | after one snapshot, Ollama parser rejected malformed tool JSON (`invalid character '}' after top-level value`) twice |
| wa-273 | **1**, wrong_answer, 5/0, 25,046, 177.2 | 0, wrong_answer, 10/0, 60,138, 68.2 | reached `done` quickly but selected the wrong target; repeated malformed/mistyped read-row shape |
| wa-284 | 0, wrong_answer, 9/3, 43,124, 530.5 | 0, turn_cap, 18/0, 223,208, 236.6 | repeated `snapshot(budget=1200)` 16 times |
| wa-332 | 0, wrong_answer, 6/0, 31,710, 300.2 | 0, turn_cap, 23/3, 246,748, 208.4 | repeated snapshot 18 times; three invalid terminal payloads |
| wa-335 | 0, wrong_answer, 5/0, 26,149, 174.1 | 0, turn_cap, 12/0, 183,664, 314.1 | repeated snapshot 8 times, then stalled in long/malformed generations |
| wa-345 | 0, wrong_answer, 9/1, 49,572, 378.6 | 0, turn_cap, 17/2, 253,961, 286.4 | repeated snapshot 11 times; invalid query/type mismatch |
| wa-793 | 0, wrong_answer, 5/0, 20,614, 420.0 | 0, turn_cap, 20/2, 283,293, 275.1 | repeated snapshot; two stale refs after partial navigation |

## Failure analysis

SFT1 learned the superficial opening pattern (`snapshot` first) but not the decision policy. Nine of twelve tasks looped the exact same call at least three times, usually snapshot. The loop is not caused by missing observations: snapshots succeed and return fresh revisions. The model fails to use those observations to choose `open`, `find`, `read_rows`, or `act`, and it does not use server `corrected_call` recovery hints.

The regression versus baseline is behavioral, not only quantitative. The base model always terminated with `done` and used `find` five times. SFT1 never used `find` because the teacher-replay dataset has zero positive `find` targets. It also produced malformed terminal payloads: six server-side `invalid_result` errors and several unterminated generations. This indicates the small adapter overfit common local patterns while weakening general instruction/tool syntax robustness.

The direct-format continuation fixed the empty-think/renderer mismatch enough to produce structured calls, but it did not solve multi-turn degeneration. Quantization was an earlier real defect: 4-bit requantized fusion erased the adapter effect. The final int8 artifact does contain the trained behavior, as shown by the strong snapshot bias and changed tool distribution. Therefore the remaining failure is primarily data/objective mismatch and underrepresented recovery behavior, not the export path.

## What data would most help

1. Current-tool teacher trajectories with positive `find` examples; replayed legacy teachers never used `find`.
2. Error-recovery examples that explicitly follow `corrected_call` after `invalid_argument`, `unknown_column`, `stale_ref`, and invalid terminal payloads.
3. Anti-repetition/step-selection data: examples where a successful snapshot is followed by a non-snapshot decision, and examples covering long multi-turn histories.
4. More `act` and mutation-flow data; only 21 train `act` records fit the sequence cap.
5. More diverse terminal `done(result=...)` examples, including concise tagged retrieved-data payloads, to reduce invalid terminal schemas.
6. A larger leakage-safe pool. Fifteen train trajectories are too few for a 124-step sequence of long contexts; validation loss is not a reliable proxy for policy robustness at this scale.

## Interpretation

M3 is a negative result but a useful one: the replay/SFT/export pipeline is mechanically reproducible, leakage-safe, and measurable, yet teacher replay data in this form makes the local model worse than the base model on the eval distribution. The next iteration should fix data coverage and recovery behavior before scaling hyperparameters or model size.
