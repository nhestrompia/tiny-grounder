# Public UI-grounding data for the local planner

Question: the small local planners (Gemma 4 E2B; Qwen3-4B-Instruct-2507 as a candidate) pick the right element
only about a third of the time on held-out decisions. Does public element-grounding data, converted into
tiny-grounder's own receipt format, improve that element choice when mixed into the native-call fine-tune?

tiny-grounder (`grounder_tool/`, `grounder/`, `demo/`) is unchanged. The data is adapted to how tiny-grounder
presents elements, by running tiny-grounder on it.

**Status: done (offline).** Mixing 30% public grounding rows into the E2B fine-tune lifts element choice on the 79
held-out native act decisions from 38.0% (native-only LoRA) to 51.9% with the licence-clean sources (Screen2AX +
DeskForge, p = 0.04) and to 57.0% with Mind2Web as well (p = 0.001). See [Results](#results).

## Licences

Checked on 2026-12-27 from the primary sources (Hugging Face card and licence tag, paper, code repository). The
full table, with the source of the screens and any terms on training, is in
[data-licenses.md](data-licenses.md#planner-public-grounding-study).

| Dataset | Licence | Decision |
|---|---|---|
| Mind2Web (train split) | CC-BY-4.0 (code MIT) | **research_only**: used in this offline study, never in a promoted model (web) |
| Screen2AX-Tree + our Gemma 4 teacher queries | Apache-2.0 (code MIT) | **used** (macOS) |
| DeskForge-1M (train split) | MIT | **used** (rendered as Windows UIA) |
| Screen2AX-Task | Apache-2.0 | cleared, not convertible: no tree |
| UiPad | MIT | cleared, not converted: 122 coordinate questions only |
| GroundCUA | MIT | cleared, not convertible: boxes and labels, no tree or state |
| AgentNet | MIT (research, educational and commercial use) | cleared, not convertible: screenshots only |
| OS-Atlas data | card Apache-2.0, upstream sources under their own terms | unclear, excluded |
| GUIrilla-Task | CC-BY-NC-4.0 | evaluation only, excluded |

No share-alike, non-commercial or no-derivatives clause applies to the three sets used. Two decisions:

* **Mind2Web is `research_only`.** CC-BY-4.0 allows commercial use, but the card says the data was "released
  solely for research purposes", and the page text belongs to the sites. Under the rule that anything unclear stays
  out of shipped weights, Mind2Web may be used in this offline study but never in a promoted or shipped model.
  * `tools/planner_data_freeze.py` now has the rights value `research_only`: `RIGHTS_VALUES`, `PROMOTABLE_RIGHTS` =
    {ours, train_ok}, `PUBLIC_DATASET_RIGHTS` and `promotable()`. The ledger reason is `data_rights_research_only`.
  * `--check-promotable TRAIN_JSONL` exits 1 when a training file holds research_only, eval_only or unclear rows.
  * The converter tags every row with its rights and the mix card states `promotable`. The study therefore reports
    the 30% arm both with Mind2Web and without it (`--exclude-sources mind2web`: Screen2AX + DeskForge, the
    licence-clean subset).
  * The freeze's per-host `eval_only` list (Wikipedia, MDN, GitHub, Data.gov, OpenStreetMap) still applies per
    example; no Mind2Web train example hit it.
* **DeskForge on Windows.** DeskForge's 19 applications are Linux (GTK and Electron) programs captured through the
  accessibility tree. They are rendered as Windows UIA windows because UIA is how the planner sees Windows, the
  platform with most native decisions. Their labels and roles are close to UIA's; their look is not Windows.

## How the data is converted

`tools/public_grounding_convert.py build` reads the public pages and instruction labels already converted under the
main checkout's gitignored `data/` (by `grounder/data/mind2web.py`, `tools/screen2ax.py` plus the Gemma 4 teacher,
and `tools/deskforge.py`). Nothing new is downloaded except the Mind2Web operation per action, which is read from the
raw train files already in `data/mind2web_raw` (cached as `runs/planner-sft/public-grounding/cache/`).

Each public example (a tree plus an instruction naming one target) becomes one plain-arm turn with the exact shape
of `runs/planner-sft/native-v1`:

* **System prompt and tools:** the planner's plain-arm system prompt and tool schemas per platform, from a plain-arm
  trace's `session_start` (the native-v1 `schemas.json`).
* **User message:** the bench's own goal message for the platform: `demo.macapps.bench.build_prompt`,
  `demo.winapps.bench.build_prompt`, or `local_agent_bench.task_user_message` on the web.
* **Receipts:** made by tiny-grounder, not imitated. The tree is handed to a `GrounderCore` and the MCP tools are
  called:
  * on macOS, through the real `AXAdapter` with an injected dumper (as `tools/ax_replay_parity.py` does);
  * on the web, through a static tab adapter named `web` (`web-1`, node ids `n<k>`);
  * on Windows, through a static `DesktopAdapter` named `uia`, with `uia-h<digest>` node ids. Being a
    `DesktopAdapter` matters: the core then ranks controls by the session goal and uses the 600-token UIA budget,
    as on a live Windows run.

  So roles, labels, values, the ref syntax (`ax-<app>:r1:ax7`, `web-1:r2:n5`, the short UIA form `u00:00s` in text
  blocks), budgets, omission and `find`'s `next_call` are the current server's.
* **History:** `snapshot`; when the target is not in it, `find` on the target's label, but only if the goal shares a
  content word with that label (otherwise the example is dropped, so nothing the agent could not know enters the
  history). Mind2Web tasks are replayed step by step: the act is dispatched, the adapter moves to the next step's
  page, and the act receipt the core returns is what the next step sees, windowed like inference (last 3 receipts
  in full, older ones cut to 120-character stubs).
* **Target:** `act` on the target's ref with the dataset's op: click; type with the text, plus `replace` when the
  receipt's own example for that ref has it; or `select_option`. Each target is checked against the act schema and
  dispatched: a target the server refuses (its safety policy refuses irreversible clicks) is dropped, as native-v1
  keeps no failed call as a target.

### Filters, caps and guards

* **Unidentifiable targets are dropped.** A target is dropped when it is missing, has no label, is disabled, or
  shares its role and label with another element that the dataset does not mark as an equivalent positive. It is
  also dropped when it does not appear in any receipt the agent got.
* **Page cleanup.**
  * Mind2Web pages lose their title, which is the task text (it would leak the goal). The site name and URL are
    used instead.
  * DeskForge scenes hold several apps' windows. Only the target's owning window is kept (a UIA surface is one
    window) and it is titled by that window.
* **Caps.** At most 60 examples per app or site. Duplicate goals on the same app are dropped.
* **Blocked scopes.** The apps and sites of native-v1's validation families, plus Finder, Preview, System Settings,
  VLC, Notepad, File Explorer and Calculator, are excluded.
* **Public eval slice.** A held-out slice of whole apps or sites, 12% by hash, is never trained on.
* **`tools/split_guard.py` against `configs/planner-splits.json`.** It checks for eval or held-out families, near
  duplicates of non-dev goals, and the same answer on the same site. It flagged none of the rendered rows.
* **The freeze's rights rule** is applied per example, as above.

The output stays under `runs/planner-sft/public-grounding/`, which is gitignored.

### Counts

Rendered from 3,000 sampled Screen2AX queries, 3,000 DeskForge instructions and all 1,009 Mind2Web train tasks.

| | Mind2Web | Screen2AX | DeskForge |
|---|---:|---:|---:|
| instruction rows read (allowed kinds) | 7,362 steps | 26,389 | 21,870 |
| tasks sampled | 813 with a first step | 3,000 | 3,000 |
| dropped: unlabeled target | 189 | 1,109 | 165 |
| dropped: ambiguous target | 475 | — | — |
| dropped: target in no receipt | 331 | 286 | 143 |
| dropped: server refused the act (safety policy) | 0 | 121 | 0 |
| dropped: duplicate goal on the same app | — | 139 | 228 |
| kept steps before caps | 1,816 | 2,454 | 2,629 |
| dropped by the 60-per-app cap | 13 | 582 | 1,658 |
| `find` used before the act | 424 | 1 | 85 |
| split guard drops | 0 | 0 | 0 |
| **train rows** | **1,569** (56 sites) | **1,574** (127 window titles) | **913** (17 apps) |
| **public eval rows** (held-out apps/sites) | 234 (14 sites) | 298 (23 titles) | 58 (`eog`) |

Mind2Web: 1,175 rows are later steps of a task, with real act receipts in the history. Ops: 1,412 click, 344 type,
47 select_option. The Screen2AX and DeskForge rows are clicks. Median length with the Gemma 4 chat template:
2,979, 3,071 and 2,706 tokens, against 3,757 for native-v1 train.

Limitations:

* Screen2AX names no applications, so its "app" is a guess from the window title (`Untitled.pages` gives Pages,
  otherwise the title's first words). The per-app cap and the eval split are therefore per window title.
* Screen2AX queries were written by a teacher model looking at the tree (kinds `goal` and `paraphrase`; the literal
  `click <label>` kind is left out).
* DeskForge's held-out slice is a single app.

## Offline test

No VMs and no paid calls. All MLX work ran under the shared host lock.

* **Eval (a):** 178 public eval rows, about 60 per source, all from held-out apps or sites.
* **Eval (b), the main one:** the 79 act-with-ref decisions in native-v1 valid (58 Windows, 15 mac, 6 web; from 10
  validation families never trained on).
* **Full native accuracy:** all 323 native-v1 valid decisions (op plus arguments), to check that nothing else gets
  worse.
* **Scoring** (`tools/public_grounding_eval.py`): greedy decoding, thinking off, the model's own chat template.
  * The reply is parsed from Gemma 4's `<|tool_call>call:act{...}<tool_call|>` form.
  * `ref_acc` means the same refs in the same order. Refs are read structurally from the act arguments, so the
    short UIA refs (`u00:00s`) count. A regex for `surface:rN:node` would miss them, and an act with no refs on
    either side would score as correct.
  * `exact` means the same tool and the same arguments after normalization.

**Training.** MLX QLoRA, run by the round-2 trainer (`planner/finetune/train_mlx.py` on `t3/planner-finetune`)
through `tools/public_grounding_run.sh`. The only change from `e2b-n1` (rank 16, all attention and MLP projections,
LR 1e-4, batch 1 x 4 accumulation) is the step budget, the same for every arm: 480 iterations, 6,144-token cap,
chunks of 240. The mixes keep all 1,550 native-v1 train rows and add public rows at 30% of the total (664: 221 or 222 per source, or 332 each for Screen2AX and DeskForge in the arm without Mind2Web), balanced across the three sources. With equal steps, a share is the fraction of public examples the arm
sees. Each arm is scored with its final adapter, not the checkpoint with the lowest native validation loss, so that
the selection does not favour the native-only arm.

## Results

Arms: stock E2B (no adapter); `pg00` = 0% public (native-v1 train only, the control); `pg30` = 30% public from all
three sources (**not promotable**: holds research_only Mind2Web rows); `pg30c` = 30% from Screen2AX and DeskForge
only (promotable). Peak training memory 14.3 GB, pressure normal throughout; about 48 min per 240-iteration chunk.

**Headline: the 79 native act-with-ref decisions** (`ref_acc` = right element; `tool` = called `act` at all):

| Arm | ref_acc | mac (15) | web (6) | windows (58) | tool | op | exact |
|---|---|---|---|---|---|---|---|
| stock | 39.2% (31) | 80.0% | 16.7% | 31.0% | 70.9% | 53.2% | 30.4% |
| pg00 | 38.0% (30) | 46.7% | 0.0% | 39.7% | 65.8% | 44.3% | 34.2% |
| pg30c | 51.9% (41) | 93.3% | 50.0% | 41.4% | 74.7% | 64.6% | 43.0% |
| **pg30** | **57.0% (45)** | 100% | 66.7% | 44.8% | 97.5% | 83.5% | 46.8% |

Paired (exact McNemar, per decision) on ref_acc:

| Comparison | only first right | only second right | p |
|---|---|---|---|
| pg30c vs pg00 | 18 | 7 | 0.043 |
| pg30c vs stock | 15 | 5 | 0.041 |
| pg30 vs pg00 | 18 | 3 | 0.001 |
| pg30 vs pg30c | 9 | 5 | 0.42 |
| pg00 vs stock | 9 | 10 | 1.0 |

**Public eval (178 rows from held-out apps and sites):**

| Arm | all | Screen2AX (mac) | Mind2Web (web) | DeskForge (windows) | no call |
|---|---|---|---|---|---|
| stock | 43.8% | 26.7% | 33.3% | 72.4% | 23 |
| pg00 | 53.9% | 46.7% | 23.3% | 93.1% | 1 |
| pg30c | 55.1% | 68.3% | 8.3% | 89.7% | 0 |
| pg30 | 69.7% | 61.7% | 65.0% | 82.8% | 0 |

**No-regression check: all 323 native-v1 valid decisions** (every tool, not only acts; `op` over the 93 act
decisions):

| Arm | tool | exact | op (93 acts) | no call |
|---|---|---|---|---|
| stock | 46.7% | 14.6% | 45.2% | 9 |
| pg00 | 44.0% | 20.1% | 37.6% | 0 |
| pg30c | 48.3% | 21.4% | 54.8% | 0 |
| pg30 | 46.1% | 21.1% | 71.0% | 0 |

Neither public arm is worse than the native-only control on the full set; `pg30c` is slightly better on tool and
exact. Full-set tool accuracy stays below 50% for every arm: the non-act decisions (when to snapshot, find, open or
finish) are the larger remaining problem and public grounding data does not address them.

What the numbers say:

* **The native-only LoRA does not improve element choice** (38.0% vs 39.2% stock, 9 vs 10 discordant). Its
  main failure is the wrong tool: on 20 of 58 Windows decisions it calls `snapshot` again instead of acting on a
  ref that is already in the receipt. Stock instead calls `find` or `open`.
* **Public grounding fixes most of that.** With Mind2Web the model calls `act` on 77 of 79 decisions (97.5%). The
  licence-clean arm still re-snapshots on 14 Windows decisions (74.7% right tool), which is most of its gap to
  `pg30`. The difference between the two 30% arms is not significant (p = 0.42).
* **Given the right tool, Windows element choice is still the weak spot**: about 46% for `pg30`, against 100% on
  mac (15 decisions) and 67% on web (6). The mac and web slices are small; treat their per-platform numbers as
  direction only.
* On public data each source mostly helps its own platform: `pg30c` (no Mind2Web) falls to 8% on Mind2Web web
  rows. DeskForge in-domain accuracy dips slightly as the mix spreads across sources (93% → 83–90%).

## Recommendation

1. **Use public grounding data in the planner fine-tune, licence-clean only: Screen2AX + DeskForge at 30%**
   (`pg30c`). It is the only promotable arm and beats both stock and the native-only LoRA on held-out native
   element choice (+13.9 points vs `pg00`, p = 0.04).
2. **Do not ship Mind2Web.** It is research_only; `pg30` is evidence, not a candidate. Its extra gain comes mainly
   from tool choice (acting instead of re-snapshotting), and a train_ok source of multi-step web *act* examples
   should close that gap: worth looking for (for example converted WebArena-style train-host traces we own, per
   `TRAIN_OK_HOSTS`).
3. **Next experiments, in order:** a 40% licence-clean arm (`SHARES=40c`); native examples that act on a ref
   already in the receipt (to remove the re-snapshot habit directly); Windows-specific grounding volume. Confirm
   any promoted mix in the live gate, since these are offline single-decision scores.

## Reproduce

```bash
uv run --extra datasets-convert python -m tools.public_grounding_convert build \
    --data-root ~/Projects/tiny-grounder/data --schemas runs/planner-ft/native/schemas.json
uv run python -m tools.public_grounding_convert act-ref          # eval files
until mkdir /tmp/tg-llama.lock 2>/dev/null; do sleep 60; done    # shared host lock, then write an owner file
MLX_PY=<mlx venv>/bin/python TRAINER=<t3/planner-finetune>/planner/finetune/train_mlx.py \
    tools/public_grounding_run.sh                                # repeat until it prints "all done"
```
