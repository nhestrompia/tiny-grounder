# Step 4: planner fine-tune (distill checked trajectories, compress)

Branch `t3/planner-finetune`, host Apple M5 32 GB, December 25–27 2026. MLX QLoRA on Gemma 4 E2B,
GGUF via llama.cpp 1.2.0 (build 13368). No weights or data are committed or uploaded; every number
below comes from files under `runs/planner-ft/` (git-ignored).

## Outcome in one paragraph

No fine-tuned checkpoint passes the promotion rule, so **no fine-tuned planner is promoted for full
next-call planning**. Round 1 (compact arm) gave a small VM gain on Mac (3/23 in both arms, but
false-success dones fell from 7 to 3). Round 2 on native tool calls learnt tool choice and
`snapshot` well, but it lost `done` almost completely (1/42 versus stock 22/42). Round 2b's rebalance
brought `done` and `find` back but broke `act`. The plan moved to a cascade (rules, a goal-met
verifier, a next-tool router, argument filling, element scoring, procedure cards). In the forced-act
test, the round-2 step-580 adapter is narrowly the best **act-argument filler**: 32/93 exact versus
30/93 for stock E2B. That is the recommended artifact for the cascade's act filler, with stock E2B as
a close fallback.

## Data

All data comes from the rights-clear dev pool. Only verified successful episodes are used, and Sonnet and Opus archive traces are
excluded. `split_guard` drops near-duplicates of held-out tasks, and its final failing count is 0 on
every split.

| set | format | train | valid | families (train) | largest family share | split_guard dropped (train) |
|---|---|---|---|---|---|---|
| v1 | compact arm decisions | 1377 | 154 | 72 | 5.9% | 88 |
| native-v1 | plain-arm native tool calls, 3-receipt window, 120-char stubs | 1550 | 323 | 71 | **10.7%** | 274 |
| native-v1b | native-v1 rebalanced | 1611 | 323 | 71 | 10.7% | (as native-v1) |

- **Missed brief target:** native-v1's largest family is 10.7%, over the "each under 10%" target. I didn't re-cut it
  before round 2, and v1b keeps it. This is a known deviation.
- **native-v1 platforms:** train web 439 / mac 454 / windows 931; valid web 64 / mac 45 / windows 214.
- **Validation skew:** valid has 10 families, and one (`windows:vlc:dev-vlc-playlist-tree`) holds
  214 of the 323 examples. Round 2b therefore scores a capped valid (`cap_valid.py cap`: ≤25 per family,
  stratified by tool, 134 examples) and reports macro over families as the headline.
- **native-v1 tool mix:** train act 706, snapshot 370, find 267, done 259, read_rows 117, ocr 56,
  open 45, context 4. Valid act 93, find 91, snapshot 73, done 42, read_rows 12, open 9, ocr 3.
- **v1b rebalance (`rebalance.py`, seed 17):**
  - keeps 10% of redundant post-act snapshots (113 of 126 dropped). These are cases where the act receipt already has readback,
    state_changes, record_diff or rows.
  - repeats done-after-read once (110);
  - oversamples find to an 18% share (64).
  - Share before → after: act 0.378→0.364, done 0.137→0.200, find 0.146→0.180, snapshot 0.206→~0.13.
- **Loss masking:** only the final assistant call is supervised (mlx_lm `default_loss` masks the prompt
  offset). I checked this by hand.
- **Builders committed:** `tools/planner_data_freeze.py`, `tools/split_register.py`,
  `planner/finetune/guard_filter.py`, `cap_valid.py` and `rebalance.py`, plus the native SFT builder. The data cards are
  `card.json` next to each set (local).

## Training

| round | base | data | config | steps | val loss | peak memory |
|---|---|---|---|---|---|---|
| 1 | gemma-4-E2B-it 4-bit (MLX) | v1 | e2b-r1 | full run | – | – |
| 2 | same | native-v1, prompt v1 | e2b-n1, lr 1e-4, 1 epoch | 580 of 760 (chunk 2 cut at local ~360 by the 2 h limit) | 2.055 (0) → 0.269 (199) → 0.353 (379) → 0.317 (380) → 0.312 (579) | 17.9 GB |
| 2b | same, from base | native-v1b, prompt v1 | e2b-n1b, lr 5e-5, cap25 val | 200 of planned 400 (chunk cut at ~290 by the 2 h limit, nothing saved after 200) | 2.316 (0) | 17.6 GB |

- **Seeds and lock:** seeds are pinned (`seed` in each config, reshuffled `seed+chunk` per chunk), and `/tmp/tg-llama.lock` was held for
  all training and evals.
- **Chunked trainer (`train_mlx.py --chunk N`):** each chunk saves `progress.json`. The next chunk reloads the
  last adapters and offsets the LR schedule. **The optimizer state resets per chunk.** This was accepted as a
  trade-off for the 2 h background limit; it is not identical to one continuous run.
- **Val noise:** with `val_batches=64`, mlx_lm samples a random subset each time, so round-2 val losses
  aren't comparable across evals. Round 2b uses a fixed `val_file`, scored in full.
- **Qwen3.5-4B was dropped as a training base.** In MLX, `qwen3_5` runs `gated_delta_update` without the kernel when
  training. That is a per-token Python loop.
  - At 8K context: `[metal::malloc] Resource limit (499000) exceeded` after a 1728 s val (iteration 0 val 1.017).
  - Smoke run at 6144 tokens, last 16 layers: `Insufficient Memory (kIOGPUCommandBufferCallbackErrorOutOfMemory)`.
- **Qwen3-4B-Instruct-2507** was screened stock only (see below). It lost to stock E2B, so it wasn't trained.
- **Not run:** bf16 LoRA (non-quantized) was not run on this host.

## Offline evaluation (next call, native-v1 valid)

The ref scorer was fixed in a6b9ddd9. The old regex didn't see short UIA refs (`u00:005`), so any
tool match counted as ref-correct. Every MLX result was re-scored from its stored replies; the pre-fix copies are kept
locally. Round-2 checkpoints were evaluated with **prompt v1**, the prompt they were trained on.

Micro over n=323 (call / tool / refs / exact), macro over the 10 families, plus done and find recall:

| model | call | tool | refs | exact | macro tool | macro refs | macro exact | done | find |
|---|---|---|---|---|---|---|---|---|---|
| stock E2B (MLX 4-bit) | 316 | 151 | 116 | 47 | 0.511 | 0.456 | 0.181 | 22/42 | 46/91 |
| round 2 step 200 | 316 | 129 | 99 | 38 | 0.329 | – | 0.117 | 0/42 | – |
| round 2 step 380 | 322 | 152 | 111 | 56 | 0.410 | 0.350 | 0.218 | 2/42 | 14/91 |
| round 2 step 580 | 323 | 170 | 128 | 61 | 0.529 | 0.482 | 0.274 | 1/42 | 20/91 |
| round 2b step 200 | 317 | 142 | 117 | 43 | 0.542 | 0.486 | 0.222 | 17/42 | 65/91 |

Per tool for stock, round 2 step 580 and round 2b step 200 (tool / exact):

| tool (n) | stock | r2-580 | r2b-200 |
|---|---|---|---|
| act (93) | 66 / 24 | 76 / 26 | 39 / 8 |
| find (91) | 46 / 11 | 20 / 0 | 65 / 15 |
| snapshot (73) | 4 / 2 | 57 / 33 | 21 / 18 |
| done (42) | 22 / 7 | 1 / 0 | 17 / 2 |
| read_rows (12) | 9 / 0 | 12 / 0 | 0 / 0 |
| open (9) | 4 / 3 | 4 / 2 | 0 / 0 |
| ocr (3) | 0 / 0 | 0 / 0 | 0 / 0 |

**Promotion rule:** macro exact above stock, done recall at least stock, and no family losing more than 2
exact. Every checkpoint fails. Round 2 fails on done recall. Round 2b step 200 fails on done (17 < 22)
and on family regressions: preview-arrow-markup −6, vlc −7. So no round-2 checkpoint went to the VMs.

**Stock screen through llama-server (GGUF):**

| model | call | tool | refs | exact | wall |
|---|---|---|---|---|---|
| stock E2B Q4_0 | 316 | 137 | 121 | 43 | 334 s |
| Qwen3-4B-Instruct-2507 Q4_K_M | 264 | 102 | 92 | 43 | 984 s |

Qwen3-4B never chose `done` (0/42). It stays as a stock reference config only (`plain-qwen3-4b-2507-w3`).

**Round 1 (compact format, v1 valid n=154, json / op / target / exact):**

| model | json | op | target | exact |
|---|---|---|---|---|
| stock E2B GGUF Q4_0 | 154 | 50 | 28 | 6 |
| stock E2B MLX 4-bit | 154 | 53 | 28 | 11 |
| r1 adapter on MLX 4-bit | 154 | 75 | 53 | 27 |
| r1 merged bf16 (MLX) | 154 | 75 | 53 | 25 |
| r1 GGUF Q4_0 (ft1) | 153 | 69 | 43 | 17 |

The jump from adapter to GGUF (27 → 17 exact) is the cost of the merged → Q8_0 → Q4_0 path. The
Q8_0 intermediate exists only because the host disk was short (`export_gguf.sh`).

## Forced-act test: the act filler for the cascade

Setup: the 93 rows whose gold call is `act`. The reply is prefilled up to `<|tool_call>call:act{` and the model writes only the arguments
(`offline_eval_native.py --force-act`, per-op split by `forced_act_ops.py`).

| model | refs | exact | op sequence | click ref ok (63) | key chord ok (14) | set_checked ok (13) |
|---|---|---|---|---|---|---|
| stock E2B | 43 | 30 | 62 | 34 | 0 | 3 |
| **round 2 step 580** | 41 | **32** | **69** | 31 | 0 | 3 |
| round 2b step 200 | 37 | 20 | 45 | 21 | 0 | 3 |

- **Gold op mix:** click 63, key 14, set_checked 13, select_option 2, select 2, expand 1.
  There are **no `type` ops in the valid acts**, so type-text accuracy can't be measured on this set.
- **Key ops:** no model ever writes a `key` op. Gold shortcuts such as CTRL+P come back as clicks.
- **Recommendation:** round 2 step 580 as the act filler. It gets 2 more exact and 7 more op sequences than stock, but 2 fewer refs.
  The margin is small, and its weak spots are key chords and multi-step batches.
- **Cascade follow-up:** before relying on it, the cascade should get a gold set that includes typing.

## VM evaluation (round 1, compact arm, dev families)

The VM runs used a real atomic lock per VM, holding one task per lock. They ran at temperature 0 with one repeat. FS means a false-success `done`.

| run | pass | false success | first dispatch median / p95 |
|---|---|---|---|
| stock E2B, Mac tasks | 3/23 | 7 | 1453 / 3396 ms |
| e2b-ft1, Mac tasks | 3/23 | 3 | 1035 / 1240 ms |
| stock E2B, Mac invoice sessions | 3/18 | – | – |
| e2b-ft1, Mac invoice sessions | 4/18 | – | – |
| stock E2B, Windows tasks | 5/36 | 9 | 1854 / 2963 ms |
| stock E2B, Windows sessions | 3/9 | – | – |

- **Coverage gaps:** the e2b-ft1 Windows rows and web rows weren't run. The VMs were down about 00:29–03:35 for Windows and from about 04:47 for Mac, and then the
  direction changed. Wrong-target writes and decoy touches were not separately tallied for these runs.
- **Confirmation families:** these were not run, because no checkpoint passed validation.

Haiku 5.5 diagnostic on the same 30-task sets (plain arm versus compact arm):

| arm | Mac | Windows |
|---|---|---|
| plain | 23/30 (FS 5) | 30/30 |
| compact | 18/30 (FS 7) | 12/30 (FS 12) |

This is why round 2 moved to the plain arm's native tool calls.

## Memory and latency (8K context, `--cache-ram 0`)

Method: one native prompt of 6.0–7.1K tokens, sent twice (`planner/finetune/mem8k.sh`). The second call reuses the slot's prefix KV;
`--cache-ram 0` disables only the host-RAM prompt cache.

| GGUF | peak RSS MB | footprint MB | first / second call |
|---|---|---|---|
| stock E2B Q4_0 | 3056 | 308 | 1.23 / 0.14 s |
| E2B ft1 Q4_0 | 3530 | 307 | 1.32 / 0.25 s |
| E2B ft1 Q4_K_M | 3609 | 306 | 1.38 / 0.25 s |
| Qwen3.5-4B Q4_K_M (plain-w3) | 3550 | 649 | 7.70 / 0.87 s |
| Qwen3-4B-2507 Q4_K_M | 3488 | 1297 | 8.97 / 1.27 s |

For comparison at 32K context, the RSS figures were: stock E2B 4981, ft1 3550, ft1 Q4_K_M 4425, Qwen3-4B 11322 MB.

The round-2 adapters were not exported to GGUF, because they failed promotion. If the act-filler role is
adopted, export step 580 with `fuse.sh` + `export_gguf.sh` and pin its sha256 the way the ft1 configs are.

## Configs (sha256-pinned)

- **`planner/configs/compact-e2b-ft1.toml` / `compact-e2b-ft1-q4km.toml`:** round-1 local GGUFs.
- **`planner/configs/plain-qwen3-4b-2507-w3.toml`:** stock reference, unsloth revision a06e946b, Q4_K_M
  sha256 3605803b…7e597.
- **`planner/configs/plain-haiku-w3.toml`:** the recording arm.
- **Prompt v2:** the plain-arm system prompt carries tiny-grounder's platform conventions verbatim
  (`conventions.py`). A root test checks it against the server text.

## Recording for native-v2 (prompt v2, plain-haiku-w3)

Recording covers train families only and keeps successful runs only, with zero false-success. It runs on both VMs, using one atomic lock per task
(`/tmp/tg-winvm.lock`, `/tmp/tg-macvm.lock`) and a 30 s gap between tasks. Windows was redeployed once at 74241d5c, after
another agent had used it. Result records as of 06:45 on Dec 27; the recorder is still running:

| platform | passes / records | tasks fully covered (3/3) |
|---|---|---|
| Mac | 23 / 34 | rotate, flip-h, export-named-copy, clock-enable-alarm, shortcuts-empty-rook; calendar 2/2 |
| Windows | 12 / 22 | wpf-config-port-2, wpf-config-port-3, wpf-copy-into-2, wpf-extract-replace-1 |

- **Unsolved tasks:** Mac reminders-dated-parcel (0/3) and clock-enable-alarm-dawn (0/2, infra failures);
  Windows wpf-code-transfer-2/3 (stalled loops). `v2-libreoffice-calc-sum` is logged `text_only_unsolved`
  (0/3, the ODS file was missing).
- **False-success dones:** 0.
- **native-v2 status:** built (below), not trained. Round 3 isn't started without a go.

### native-v2 (built Dec 27, not trained)

Recording ended at $7.22 of the $8 cap. Windows ran out of tasks: every one was covered or skipped. Mac was stopped
at 20:07 to give the skills agent's Mac gate the VM.

The final yield was **Mac 89 and Windows 77 successful prompt-v2 runs that pass selection, over 33 and 36 tasks**.
- **Excluded:** 114 records that weren't successful, and 3 explorer-count-large runs that have no family in the
  data freeze.
- **Skipped as unavailable on the VM:** numbers-table-csv (Numbers isn't installed) and
  systemsettings-key-repeat-fast (System Settings setup fails). These are logged `skipped_infra`.

| | native-v1 | native-v2 |
|---|---|---|
| train examples (after split_guard) | 1550 | 2171 (1467 pool episodes + 704 from 135 prompt-v2 recordings) |
| train families | 71 | 84 |
| largest family share | 10.7% | **6.4%** (now under the 10% target) |
| split_guard dropped (train) / final failing | 274 / 0 | 427 / 0 |
| valid | 323 | the same 323 examples; only the system prompt changes, to v2 |
| prompt | v1 | v2 everywhere |

How it was built (`grounder_planner.distill.native`):

1. **Prompt and schemas.** `schemas-v2` takes the current tool schemas and prompt from the prompt-v2 traces.
   Web has no prompt-v2 trace, so `to_prompt_v2` inserts the conventions block into the v1 prompt. On Mac and
   Windows that insertion reproduces the recorded v2 prompt exactly, which checks it. The tool schemas are
   unchanged from native-v1.
2. **Recordings.** `--runs` reads the planner trace's `transcript` event. Parallel calls are split in order, and
   the same screenshot cut, failed-call and schema rules apply as for v1. A run is kept only if:
   - it succeeded, was valid, called done and had no nudge;
   - it is prompt v2;
   - every ledger row of its task says split dev, and its rights are clear. Desktop tasks are "ours".
3. **Valid set.** `--valid-from` reuses native-v1's valid set verbatim, so v1 and v2 checkpoints are scored on the
   same examples.

**Relabelling manifest:** `runs/planner-ft/rec-v2/manifest.json` (local, written by
`planner/finetune/v2_manifest.py` with the builder's own selection). For each platform and task it gives the family
and every successful run. For each run:
- the run directory;
- the planner trace: `transcript` holds the full conversation, `session_start` the prompt and tool schemas;
- the bench result and the server log;
- launch id, call count, wall time and the checker message.


## Cost

Haiku 5.5 at normal speed through the Claude CLI. Total at the Step 4 report: $9.59 of the $20 budget. The
native-v2 recording later reached **$7.22 of its $8 cap**, which brings the total to **$14.91**.

| item | spend |
|---|---|
| diagnostic | $3.07 |
| Mac recording v1 | $1.82 |
| Windows recording v1 | $1.72 |
| web | $1.08 |
| native-v2 recording, Mac | $1.16 |
| native-v2 recording, Windows | $0.75 |

The v2 recording total is $1.90 of its $8 cap. Local training and evals cost nothing extra.

## Incidents

- **VM clash at 00:22:** an unlocked run from another agent and mine overlapped on a VM and killed a run. This led to the
  atomic per-VM locks and a stale-lock rule: an owner older than 30 min with no live bench gets moved and
  released, and the release is reported.
- **VM outages:** both VMs went unreachable for hours. I didn't restart them; the recorder backs off.
- **2 h background limit:** it killed round-2 chunk 2, the round-2b chunk and the recorder twice. Handled by the
  chunked trainer and recorder relaunches; there is no nohup.
- **pgrep:** without `LC_ALL=C`, pgrep failed with "illegal byte sequence", which hid overlap checks for a while.
- **Disk:** low disk space forced the Q8_0 intermediate in the GGUF export.
- **Overcounting, since corrected:** infra failures had been counted as recording attempts, and the spend was
  double-counted at one point.

## Reproduce

```sh
# data (local): see planner/finetune and tools/planner_data_freeze.py; then
uv run --project planner python planner/finetune/rebalance.py --help
uv run --project planner python planner/finetune/cap_valid.py cap --help
# train one resumable chunk (holds /tmp/tg-llama.lock)
planner/finetune/train_chunk.sh planner/finetune/configs/e2b-n1.json e2b-n1 380
# next-call eval, promotion check, forced act
.venv-mlx/bin/python planner/finetune/offline_eval_native.py --data runs/planner-sft/native-v1/valid.jsonl \
  --mlx runs/planner-ft/base/e2b-q4 --adapter runs/planner-ft/train/e2b-n1/ckpt-0580 --out OUT.json
uv run --project planner python planner/finetune/cap_valid.py promote --help
.venv-mlx/bin/python planner/finetune/offline_eval_native.py ... --force-act --out FA.json
python3 planner/finetune/forced_act_ops.py FA.json
# memory at 8K
planner/finetune/mem8k.sh
```
