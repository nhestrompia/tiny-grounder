# Cascade planner, part 1: goal-met verifier and next-tool router

Date: 2026-12-27. Branch `t3/planner-cascade`, into `t3/local-agent-mvp`. tiny-grounder (`grounder_tool/`,
`grounder/`, `demo/`) is unchanged. No paid calls. Labels, weights and run logs stay under `runs/` (gitignored).

## Summary

1. **The cascade loop is built.** It runs behind `planner.mode = "cascade"` (`planner/configs/cascade-e2b.toml`).
   - Each turn goes rules → goal-met verifier → router → argument filler.
   - The model never chooses `done`; the planner builds it from a verifier yes.
   - Unit tests: 29 (`planner/tests/test_cascade.py`).
2. **The router beats the E2B numbers, but those were measured on a different label set** (below).
   - The ettin-encoder-17m router (CPU, ONNX, 22 ms a state) gets **0.62** top-1, family-macro, on held-out
     families. That is 0.61 on the 10 native-v1 valid families.
   - The E2B reference numbers are 0.51 for stock E2B and 0.53 for fine-tuned E2B round 2, step 580. They come
     from the native-v1 offline eval, which has a different label set: done counts as a tool there and nothing is
     collapsed.
   - On the same labels, always predicting act scores 0.50 macro.
3. **The verifier fails its gate by a wide margin.**
   - The gate is precision ≥ 0.98 on "goal met" with recall ≥ 0.7, on held-out families. The best model gets
     recall **0.008** at precision 0.98: 4 of 521 positives.
   - Average precision is 0.29, against a 9% base rate.
   - The highest precision any threshold reaches is about 0.70, at 6% recall.
   - The hand-written feature trees and the stacked model do worse.
   - The cause is in the task, not the packing. Inside one run, the state before the final done and the states
     before it look alike to these models. Even the cleanest rule, "the goal says save and the last act was a save
     chord", is right only 57% of the time, because runs save more than once.
4. **The E2B scorer comparison and the VM gate were not run.**
   - Another agent's E2B training held `/tmp/tg-llama.lock` all session. Its start time was 04:34. A waiter will
     score a stratified sample with stock E2B if the lock frees within 90 minutes (see "E2B as a scorer").
   - The VM gate needs a verifier that can call done. With this one, a cascade run can only (a) almost never call
     done, at precision ≥ 0.98, and fail the bench's done requirement, or (b) call done falsely about half the
     time, at threshold 0.9 (precision 0.49).
   - Under "offline first" and the stop-when-the-gap-is-clear rule, I did not spend about 4 VM-hours confirming
     that. The commands are ready (end of this doc).

**Recommendation:** keep the router and the loop. Don't put a learned state-level verifier in charge of done.
Next steps:
- Make done a narrower decision: a rule-verified checklist of the goal's parts, plus a final confirm read.
- Let the model fill done's value while the planner keeps the decision.
- Retest the verifier with E2B as a scorer once the lock frees.

Details at the end.

## Architecture

`planner/src/grounder_planner/cascade.py`, `CascadeSession` (a subclass of the plain arm's `PlannerSession`). It uses
the same trace, repeat guard, limits and result record. Each turn:

| stage | what decides | implementation |
|---|---|---|
| (a) rules | deterministic moves | the first call is `snapshot`. On the desktop, an `unknown_surface`, `ambiguous_surface` or `no_surface` error opens the app the goal names ("In Calculator, …", "In the open Notepad++ document …"). A receipt's `next_call` for the tool the router chose supplies that tool's arguments |
| (b) verifier | after every successful act, find, snapshot, read_rows, ocr or open: is the goal satisfied by the evidence shown? | a `Scorer` returns p(yes). At or above the threshold, the planner builds `done`: `{"completed": true}` for an action goal, or `{"answered": v}` for a value goal. v is the receipt's `readback.value`, else a JSON-schema-constrained model reply containing only the value. A yes on an action goal needs at least one successful act. Action and value goals have separate thresholds (`verifier_threshold`, `value_threshold`) |
| (c) router | next tool from act, find, snapshot, read_rows, open, ocr, ask | a `Scorer` over those labels, masked to the tools the server offers. `ask` hands back, and the CLI reports it as `done{blocked: question}`. With no router configured, the model picks any tool except done and screenshot |
| (d) argument filler | arguments | `act`: the plain arm's model turn with **only the act tool offered** (`ModelActFiller`; next_call shown as a hint). `find`: the query from the goal, in order: quoted spans, file names, Title Case runs, then the model. `read_rows`: next_call, else the receipt's first collection handle, else the model. `open`: the app named in the goal. Others: the model with only that tool offered |

`ActFiller` is the interface for the element-scoring PR: `async fill_act(session, hint) -> ToolCall | None`.

The scorers are in `cascade_models.py` and `cascade_features.py`:
- `OnnxClassifier`: an exported encoder, run on the CPU with onnxruntime and tokenizers. It needs the planner
  `cascade` extra.
- `FoldedOnnx`: a trainer directory. Its `bind(goal)` picks the fold model that held out that goal's family, so a
  run on a training-pool task is still scored out of fold.
- `LlamaLabelScorer`: a llama-server model used as a scorer. One forward pass with `max_tokens=1` and
  `top_logprobs`. Each label's first-token probability is normalised over the labels; there is no free text.
- `FeatureVerifier`: gradient-boosted trees over hand-written features, optionally stacked on an encoder score. The
  trees are evaluated in pure Python from JSON.

Config spec for `verifier` and `router`:
- a model directory;
- `llama:<base_url>`;
- `trees:<dir>[+<encoder dir>]`;
- `""` (off).

Relative paths resolve from the repo root.

**State text** (`cascade_labels.render_state`), shared by training and inference:

```
GOAL: <task sentence(s), bench boilerplate stripped>
NOW: [k] <tool> <arguments without refs>
[k-2] <tool> <args>\n<receipt clipped to 300 chars>
[k-1] ...
=== latest ===
[k] <tool> <args>\n<receipt, as much of the 2400-character budget as is left>
```

- Receipts are compressed: refs, coordinate frames, per-row action lists and URLs are dropped.
- Token packing (`pack_ids`) is `[CLS] head≤160 [SEP] older-tail latest-head [SEP]` at 512 tokens. Older receipts
  lose their start first, then the latest receipt loses its end. The latest call and the start of its receipt
  always survive.
- The first version tail-truncated, which often cut the latest call's arguments. On fold 0 it reached precision
  0.35 and recall 0.18 at 0.5. The restructured packing, with the relabelling below, reached AP 0.40 on the same
  fold (precision 0.52, recall 0.24 at 0.5).

## Data

The source is native Haiku runs in the fine-tune worktree, read only. Passed runs come from the freeze pool
(`runs/planner-data/freeze/pool.jsonl`). Failed runs come from the ledger (`reason = failed`), restricted to:
- Haiku 5.5;
- dev families of `configs/planner-splits.json`;
- rights `ours` or `train_ok`. Web rights come from the family's pool entry.

There is no new spend. Builder: `grounder_planner.cascade_labels`, run through `planner/cascade/build_labels.sh`.

| step | count |
|---|---|
| passed episodes (≤12 per task) / failed episodes (≤6 per task) | 578 / 166 |
| capped away / no goal text / missing transcript / multi-turn | 1726 / 58 / 47 / 2 |
| screenshots removed from histories (the cascade is text only) | 1829 |
| verifier states after the split guard | 5796 (521 positive, 9.0%) |
| router states after the split guard | 3484 |
| families (dev, in 5 deterministic family folds) | 79 verifier / 72 router |
| split guard: goals flagged `near_duplicate:held_out`, all labels of those goals dropped | 27 goals, 21 tasks (983 verifier, 486 router states) |

Verifier labels:

| kind | label | n | definition |
|---|---|---|---|
| pre_done | yes | 412 | the state right before a checker-passed done tagged completed or answered |
| after_last_effect | yes | 67 | action goals: states from the last successful act up to done (the reads after it only confirmed) |
| act_was_enough | yes | 42 | value goals: the act before a redundant snapshot that came right before done (the rebalance rule) |
| earlier | no | 2859 | every earlier state of a passed run |
| failed_run | no | 2327 | every state of a checker-failed run (training capped at 1200 of them) |
| false_success | no | 89 | the state right before a done whose checker failed |

States after a failed call are left out: the cascade only asks after a successful call. States before blocked or
not_found dones are also left out (29). By platform the positives and negatives are mac 194 / 706, web 108 / 464 and
windows 219 / 4105.

Router labels: Haiku's next tool. A snapshot right after an act whose receipt already carried the outcome is
collapsed into the call after it (329 times). Done, screenshot and context targets are not router examples. The
counts are act 2254, find 548, snapshot 302, read_rows 192, ocr 98 and open 90. ask has 0: native Haiku has no ask
tool, so the router never predicts it.

## Offline results (out of fold: every score comes from a model that never saw that family)

Models:
- ettin-encoder-17m, 3 epochs at 512 tokens, trained on MPS. Each fold took 4–11 minutes.
- The exported ONNX matches torch to within 6e-7.
- Inference is 22 ms a state on the CPU.

### Verifier

| model | AP | recall @ P≥0.98 | recall @ P≥0.90 | P / R @ 0.5 | P / R @ 0.9 | P / R @ 0.99 | false-success states accepted @ 0.5 |
|---|---|---|---|---|---|---|---|
| ettin-17m encoder | **0.29** | **0.008** | 0.008 | 0.34 / 0.31 | 0.49 / 0.17 | 0.70 / 0.06 | — (1 of 89 @ 0.99) |
| feature trees (300 trees, depth 3) | 0.24 | 0 | 0 | 0.35 / 0.24 | 0.21 / 0.01 | — | 18 of 89 |
| trees stacked on the encoder | 0.27 | 0 | 0 | 0.37 / 0.23 | 0.56 / 0.03 | — | 17 of 89 |
| **gate** | | **≥ 0.7 recall at ≥ 0.98 precision** | | | | | |

By goal type (encoder):

| goal type | states | positives | AP | recall @ 0.98 |
|---|---|---|---|---|
| action goals | 4536 | 376 | 0.30 | 0.011 |
| value goals | 1260 | 145 | 0.29 | 0 |

By platform at threshold 0.99 (encoder):

| platform | precision | recall |
|---|---|---|
| mac | 0.87 | 0.14 |
| web | — | 0 (no yes) |
| windows | 0.33 | 0.02 |

**False yes at threshold 0.99** (encoder, 14 states):

| task | count | kinds |
|---|---|---|
| v2-libreoffice-calc-sum | 6 | 4 earlier, 2 failed_run |
| wpf-ledger-total-2 / -3 | 2 | earlier |
| dev-vlc-playlist-tree | 1 | failed_run |
| v5-eventviewer-event-id | 1 | failed_run |
| preview-flip-horizontal | 1 | false_success: Haiku's own false done, accepted at 0.9997 |
| textedit-nondefault-font | 1 | earlier |
| clock-create-alarm | 1 | earlier |
| textedit-plain-replica | 1 | earlier |

The highest-scoring negatives are value goals answered with read_rows, where the receipt has rows but not the
asked-for aggregate: wa-109 monthly counts, Event Viewer ids. They are also multi-step edits where the latest act
looks final (a save after an intermediate step).

Why the gap is large:
- **The evidence in one state does not settle completion.** "Goal says save, last act is a save chord" has precision
  0.57 (134 states, 76 positive). "Value goal, last call a complete read" has 0.37. "Readback contains the goal's
  string" has 0.21. Runs save, type and read more than once before the last step.
- **Held-out families are new apps and new procedures.** 79 families give little to learn "what finished looks like"
  in an app the model has never seen. Fold 0 reached AP 0.40; across all folds it is 0.29.
- **Label noise is real, but it is not the main cause.** Moving the action-goal positives back to the last effect
  (after_last_effect) changed AP by less than 0.01.

### Router

| model | top-1 macro over families | micro | mac | web | windows |
|---|---|---|---|---|---|
| ettin-17m encoder (held-out families, n=3484) | **0.621** | 0.633 | 0.684 | 0.587 | 0.622 |
| … on the 10 native-v1 valid families only (n=637) | 0.610 | | | | |
| always act (same labels) | 0.499 | 0.647 | | | |
| stock E2B, whole native call (native-v1 valid, its own labels) | ~0.51 | | | | |
| fine-tuned E2B round 2, step 580 (same) | 0.53 | | | | |

Per-label recall: act 0.80, snapshot 0.51, read_rows 0.47, find 0.25, open 0.14, ocr 0.03. The router mostly
separates act from reads. find against act is the main confusion: 346 of 548 finds go to act. Rules carry open and
the first snapshot, so open's low recall costs little in the loop.

### E2B as a scorer

Status: **not run in this session**.
- A local waiter waits up to 90 minutes for the llama lock. It then serves stock E2B and scores a stratified sample
  with `planner/cascade/eval_llama_scorer.py` (log-probability of yes/no or of each router label, one forward pass).
  The command is `planner/cascade/with_llama.sh planner/configs/stock-e2b.toml -- planner/.venv/bin/python
  planner/cascade/eval_llama_scorer.py --task verifier --data runs/planner-cascade/labels-e2b-sample --out …`, then the
  same with `--task router`.
- The sample is 1310 verifier states (all 521 positives, all 89 false-success states, 700 other negatives) and 800
  router states.
- If it finished, its tables are in `runs/planner-cascade/models/{verifier,router}-e2b-stock/`. Read them with
  `python -m grounder_planner.cascade_eval`; the verifier needs `--labels runs/planner-cascade/labels-e2b-sample/verifier.jsonl`.

### Model choice per job

| job | pick | why |
|---|---|---|
| router | ettin-encoder-17m (ONNX, CPU) | 0.62 family-macro top-1 on held-out families, 22 ms a state, 65 MB |
| verifier | none passes; ettin-17m is the best tried | done precision is the first criterion and no threshold reaches 0.98 with usable recall |

ettin-68m and ettin-150m are downloaded but not trained. An encoder at 4–9× the size will not move AP from 0.29 to
the roughly 0.95 the gate implies. MPS time is also shared with the other agent's MLX training, which slowed while
these folds ran.

## VM gate

**Not run.** The offline verifier gate failed by a wide margin, and E2B could not be served: the lock was held all
session. Expected outcomes:
- At threshold 0.99, the cascade almost never calls done. The bench counts a run without done as failed.
- At threshold 0.9, about half its dones would be false.

Neither tells us more than the offline table. When the lock is free, the gate is two commands. Each task takes the
VM lock, writes an owner file, runs one task, releases the lock and sleeps 30 s. The two arms are interleaved per
task:

```
planner/cascade/with_llama.sh planner/configs/stock-e2b.toml -- zsh -c '
  source <fine-tune worktree>/runs/planner-ft/macenv.sh
  planner/cascade/vm_gate.sh mac runs/planner-cascade/vm cascade-e2b stock-e2b &
  source <fine-tune worktree>/runs/planner-ft/winenv.sh
  planner/cascade/vm_gate.sh windows runs/planner-cascade/vm cascade-e2b stock-e2b; wait'
python planner/cascade/gate_table.py runs/planner-cascade/vm   # pass, false success, calls, wall per arm
```

`vm_gate.sh` is resumable (`done.txt`) and stops itself before the 2-hour job limit. For a training-pool task, the
`cascade-e2b` config scores with the fold model that held out that family (`FoldedOnnx`). Set `verifier_threshold`
first: 0.99 is the precision end of the curve; there is no setting that meets the gate.

## Recommendation

1. **Keep the loop, the rules and the router.**
   - The router is small, fast and above the E2B reference.
   - The rules (observe first, open the named app, follow next_call) remove decisions the small models got wrong.
2. **Do not hand done to a learned state classifier.**
   - It can't reach the precision floor on new families.
   - It would also re-create Haiku's false-success problem in a smaller model.
3. **Next: make done a narrower, checkable decision.**
   - Split the goal into its parts: the strings to type, the name to set, save or no save, the value to report.
   - Check each part with rules against the receipts. For example: typed text equals the goal's exact span, the
     title or readback shows the new name, a save chord succeeded after the last edit, a read's rows contain the
     asked-for column.
   - Ask a yes/no scorer (encoder or E2B log-probability) only for what is left, and add a final confirming read
     before done.
   - The per-state labels built here can measure each part. The router labels and the `ActFiller` interface carry
     over to the element-scoring PR.
4. **Measure E2B as a yes/no scorer** when the lock is free. A 2B model may handle the goal-to-receipt alignment
   better than a 17M encoder, at about 0.3–0.5 s a call.

## Reproduce

```
# labels (reads the fine-tune worktree's runs/ read-only), then the split guard
CASCADE_SOURCE=<fine-tune worktree> planner/cascade/build_labels.sh
# encoders: 5 family folds + final, ONNX export
planner/cascade/train.sh verifier jhu-clsp/ettin-encoder-17m ettin17m --folds all --final --epochs 3 \
    --max-len 512 --train-cap failed_run:1200 --device mps
planner/cascade/train.sh router jhu-clsp/ettin-encoder-17m ettin17m --folds all --final --epochs 3 \
    --max-len 512 --device mps
# feature trees (optionally --stack the encoder's oof.jsonl)
uv run --no-project --with scikit-learn --with numpy python planner/cascade/train_trees.py \
    --out runs/planner-cascade/models/verifier-trees
# tables
cd planner && uv run python -m grounder_planner.cascade_eval verifier \
    --oof ../runs/planner-cascade/models/verifier-ettin17m/oof.jsonl --labels ../runs/planner-cascade/labels/verifier.jsonl
uv run python -m grounder_planner.cascade_eval router --oof ../runs/planner-cascade/models/router-ettin17m/oof.jsonl
```

`planner/cascade/train.sh` wraps `uv run --no-project --with torch --with transformers --with onnx --with
onnxscript --with 'tokenizers<1' python planner/cascade/train_encoder.py --task … --model … --out …`. The planner side
needs `uv sync --extra cascade` in `planner/`. `tokenizers` is pinned below 1.0, whose new API (released 2026-12-24)
dropped `Tokenizer.encode`.
