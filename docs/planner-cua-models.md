# Planner CUA mode: small open computer-use models driving tiny-grounder, measured locally

Date: 2026-12-28. Branch `t3/cua-models`, into `t3/planner-skills`. Scope: `planner/src/grounder_planner/cua/`,
`planner/src/grounder_planner/providers/openai_vlm.py`, `planner/configs/cua-*.toml` and their tests.
`grounder_tool/`, `grounder/` and `demo/` are unchanged. No VM was touched, and no cloud model was called.
Every number below was measured on the host: an Apple M5 with 32 GB RAM, running MLX through mlx-vlm 0.8.6.

## Result

Offline next-action accuracy on 56 single-step items (macOS 20, Windows 20, web 16), plus speed. MLX on an M5 with 32 GB, temperature 0.
"s/step" is the median wall time of one decision at 1280×800, covering prefill and decode.

| model | quant | MLX weights | peak RSS | load | s/step 1280×800 (native) | decode tok/s | native: all | web | mac | win | grounded: all | web | mac | win |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Mage-VL-Cowork 4B | 4-bit | 2.9G | 3.7 GB (MLX peak 4.3 GB) | 1.1 s | 10.4 | 41 | 11/56 (20%) | 31% | 20% | 10% | 10/56 (18%) | 31% | 5% | 20% |
| Mage-VL-Cowork 4B | 8-bit | 5.0G | 4.7 GB (MLX peak 6.5 GB) | 2.3 s | 14.5 | 24 | 14/56 (25%) | 38% | 10% | 30% | 14/56 (25%) | 38% | 15% | 25% |
| Fara1.5-4B | 4-bit | 2.9G | 3.7 GB (MLX peak 4.6 GB) | 1.1 s | 5.0 | 45 | 10/56 (18%) | 25% | 15% | 15% | 13/56 (23%) | 25% | 10% | 35% |
| Fara1.5-4B | 8-bit | 4.8G | 5.2 GB (MLX peak 6.7 GB) | 2.3 s | 7.0 | 25 | 10/56 (18%) | 38% | 10% | 10% | 11/56 (20%) | 38% | 5% | 20% |
| Fara1.5-9B | 4-bit | 5.6G | 5.4 GB (MLX peak 7.6 GB) | 1.8 s | 9.5 | 26 | 16/56 (29%) | 38% | 20% | 30% | 16/56 (29%) | 38% | 15% | 35% |
| ScaleCUA-Qwen3.5-9B | 4-bit | 5.6G | 6.1 GB (MLX peak 7.5 GB) | 1.5 s | 10.7 | 26 | 16/56 (29%) | 50% | 5% | 35% | 17/56 (30%) | 50% | 15% | 30% |

Not run: Fara1.5-9B 8-bit (by the plan, only if 9B-4bit grounded beat every model; it did not) and ScaleCUA 8-bit
(skipped; at 9B and 8-bit it would be well over 10 s/step).

- **Models almost never use refs.** In grounded mode only Fara1.5-9B ever answered with a ref, 6 times in 336
  replies. The refs are an add-on none of them was trained on, so the snapshot text mostly just nudges which element
  they pick: +3 for Fara-4B, +1 for ScaleCUA, −1 for Mage-4bit, ±0 for Fara-9B and both 8-bit models.
- **The 9B models tie.** Fara1.5-9B and ScaleCUA both get 16/56 native. ScaleCUA is strongest on web (50%) and weakest
  on macOS (5%). It writes about 270 tokens a step against Fara's 120, so it is 4 s slower. Its licence is also
  unclear for commercial use.
- **Misses are wrong choices, not drift.** Once the canvas is right, a missed click lands a median 10% of the image
  side from the gold box. That is a different element, not a near miss.
- **8-bit costs time.** Decode drops from 41–45 to about 25 tok/s. Fara-4B gains nothing from it; Mage gains 3
  items, at 14.5 s/step.
- **Fara is the fast family.** It writes about 110 tokens a step, against Mage's ~300 (its `<think>` block), so
  Fara-4B 4-bit takes 5.0 s/step and Mage-4bit 10.4 s.


## Candidates and licences

| model | licence | commercial use | base | claimed score (self-reported) |
|---|---|---|---|---|
| microsoft/Mage-VL-Cowork (4B) | Apache-2.0 | yes | llava_onevision2 (`trust_remote_code`) | 66.0% OSWorld-Verified (2-run mean, own MAGEHybridAgent harness, 1920×1080, 50 steps) |
| microsoft/Fara1.5-4B | MIT | yes by licence; the card lists "commercial or real-world production use without additional testing and safeguards" as out of scope | Qwen3.5-4B | Online-Mind2Web 57.3, WebVoyager 80.8 (browser only) |
| microsoft/Fara1.5-9B | MIT | as Fara1.5-4B | Qwen3.5-9B | Online-Mind2Web 63.4, WebVoyager 86.6 (browser only) |
| extreme1228/ScaleCUA-qwen3.5-osworld (9B) | "other": the card says the weights are "released for research" and inherit the base model's licence (Qwen3.5-9B, Apache-2.0). The code repo (THUDM/SCALE-CUA) has no top-level LICENSE; its `osworld_eval` is Apache-2.0 | **ambiguous**: get written confirmation before shipping it | Qwen3.5-9B | 68.7% OSWorld (arXiv 2607.11185) |
| Hcompany/Holo4-35B-A3B | Apache-2.0 | yes | Qwen3.6-35B-A3B | 30.9% OSWorld 2.0 |
| Hcompany/Holo4-27B | CC BY-NC | **no**: skipped | | |

Holo4-35B-A3B is not run. Its smallest official build is the Q4_K_M GGUF: 21.3 GB, plus a 0.9 GB mmproj. On 32 GB of
unified memory that leaves too little for the KV cache of a ~3k-token screenshot prompt next to macOS's GPU
working-set limit, and the box already shares its model lock with other agents. A 2- or 3-bit build would be needed,
and I found no official one.

## How each model is run

All models run through `grounder_planner.cua.mlx_server`, a small local HTTP server with an OpenAI-style
`/v1/chat/completions` endpoint and `/health`. It wraps mlx-vlm's `load` and `generate`, renders the model's own
chat template (tools included), and reports wall time, prefill and decode speed, and peak MLX memory per call.
Weights were converted from the official bf16 checkpoints with
`python -m mlx_vlm.convert --hf-path <bf16> --mlx-path <out> -q --q-bits {4,8} --q-group-size 64 --trust-remote-code`.
No weights are in git.

Each model gets screenshots in the frame its own harness used, and its native action format is parsed back:

| family | system prompt | action format | coordinates | canvas (what the model sees) |
|---|---|---|---|---|
| Mage | `MAGE_GUI_SYSTEM_PROMPT`, verbatim from the model repo's `mage_gui_agent.py` (GUI-only; the hybrid prompt's bash channel is left out) | `<think>`, `Action:`, then a JSON `<tool_call>` to `computer_use` | [0, 999] → `x/999·(W−1)` | screenshot fitted into **1920×1080**, padded with black at the bottom/right |
| Fara1.5 | the harness's identity, critical-points and function-call text, with its JSON `computer_use` tool (display 1000×1000) | JSON `<tool_call>`: left_click, type, key, scroll, visit_url, history_back, web_search, ask_user_question, terminate | [0, 1000] → `x·W/1000` | fitted into **1440×900**, padded |
| ScaleCUA | the GUI lines of the harness's Ubuntu prompt, with the OS name swapped; Anthropic-style `computer` tool passed as chat-template tools | Qwen3.5 XML `<tool_call><function=computer><parameter=action>…` | [0, 1000] relative | stretched to exactly **1280×720** (`resize_image(screenshot, 1280, 720)`) |

**The canvas matters.** The first Mage run sent screenshots at their own size, and scored 2/56. Synthetic probes
showed why: Mage's clicks are accurate at 1920×1080, but at 1280×800 they miss by 100–215 px. Upscaling alone still
misses by 60–109 px; padding to 1920×1080 brings it down to 11–51 px. So the coordinate head is tied to the frame
the model was trained on. `prepare_image` fits each screenshot into the family's canvas and `parse_on_frame` maps
the answer back to screenshot pixels. With the canvas, Mage 4-bit went from 3.6% to 19.6%, and the median distance
of a missed click from its target halved (22% → 10% of the image side).

All runs use temperature 0 and at most 1024 new tokens. Mage's harness samples at 0.7/0.8.

## Offline next-action check

There is no VM in this check. Each item is one step from a passing Haiku 5.5 run recorded on the bench: the
screenshot Haiku saw, the task goal, and a one-line summary of the steps so far. The gold answer is what Haiku did
next.

- **Items.** There are 56 items: macOS 20 (13 click, 4 type, 3 key), Windows 20 (13/4/3) and web 16 (13 click,
  3 type). At most 2 come from one task and 1 from one run (seed 0). Windows screenshots are the small window crops
  tiny-grounder sends (500–1024 px on the long side).
- **Gold bounds.** Receipts carry no element bounds. The gold box for a click is the OCR box (Apple Vision) of the
  element Haiku named: its label matched to an OCR line or word run, grown by 35% of the text height. For a click
  Haiku made by coordinates, the box is the OCR line or word under that point. An item is dropped when the label is
  ambiguous or not on screen.
- **Scoring.** A click is correct if the model's first action is a click (any button) inside the gold box, or, in
  grounded mode, names the gold ref. Typing is correct if the first action is a type whose text matches after
  whitespace and case normalization. A key is correct if the first action is the same chord, with Cmd and Ctrl
  treated as equal. "Lenient" also accepts a focus click on the field before the right text, or the right chord
  later in the same reply.
- **Native and grounded.** In native mode the model gets the screenshot only. In grounded mode it also gets up to 60
  refs with their labels from the text snapshot, and may answer with a ref instead of a point.

This is a strict test. One gold action per step, while a task often has several right next steps (Haiku typed into a
field that the model clicks first, or saved with a shortcut the model reaches by the menu). So the absolute numbers
undercount; the comparison between models is what counts.

### How much the strict score undercounts

I hand-labelled 27 of the 40 native misses of the best model so far (Fara1.5-9B 4-bit). I looked at each
screenshot with the gold box and the model's point drawn on it, and judged whether the action would also have
moved the task forward:

| label | count | examples |
|---|---|---|
| valid alternative | 13 | clicked the found file instead of the search field; OK on the convert dialog; the combo box beside the gold label; a focus click or triple-click on the right field before typing; the cookie banner first; the date picker instead of typing the date |
| near miss (right element, point on or just outside the box) | 3 | the New Event icon just above its label; the edge of "Admissions + Aid" |
| wrong | 11 | an already active tab or already selected file; the wrong docs section; OK with the value still empty |

Corrected accuracy for Fara1.5-9B 4-bit native:
- **Strict: 29%** (16/56).
- **52–57%** adding the labelled valid alternatives, then the near misses, with the 13 unlabelled misses counted as
  wrong.
- **About 63%** if the unlabelled misses split like the labelled ones.

The labelling also found weak gold. In 4 of the 27, the OCR gold box sits on a label or header ("plain text?",
"Earlier", "Continue playback?") instead of the control Haiku actually used, because receipts carry no element
bounds. So the strict numbers are a floor. They rank the models, but they do not estimate the live success rate.
The labels are in `runs/cua-models/offline/fara9b-4bit-native.miss-labels.json` (local only).

### Where the time goes

Median per step, native mode. There is no other overhead: HTTP, template and image handling take under 0.05 s.

| model | quant | prompt tokens (≈ image + text) | prefill | decode | load |
|---|---|---|---|---|---|
| Mage-VL-Cowork 4B | 4-bit | 3036 (≈2040 + 1000) | 3.2 s at 956 tok/s | 7.6 s (309 tok at 41/s) | 1.1 s |
| Mage-VL-Cowork 4B | 8-bit | 3036 | 3.3 s | 12.7 s (310 tok at 24/s) | 2.3 s |
| Fara1.5-4B | 4-bit | 3053 (≈1260 + 1790) | 2.5 s at 1223 tok/s | 2.4 s (108 tok at 45/s) | 1.1 s |
| Fara1.5-4B | 8-bit | 3053 | 2.6 s | 4.4 s (112 tok at 25/s) | 2.3 s |
| Fara1.5-9B | 4-bit | 3053 | 4.8 s at 642 tok/s | 4.9 s (122 tok at 26/s) | 1.5 s |

Image tokens are the canvas at one token per 32×32 px. That is 16-px patches merged 2×2, and the canvas sides are
rounded to multiples of 32: Mage 1920×1088 → 2040; Fara 1440×896 → 1260.

- **Mage's time is decode.** Its `<think>` block runs about 300 tokens, which is 70% of the step. A smaller image
  barely helps; a shorter or skipped think block would.
- **Fara's time splits evenly** between prefill and decode, and most of the prefill is text: the system prompt and
  tool schema, 1,722 tokens that are the same at every step. mlx-vlm 0.8.6's automatic prefix caching cannot reuse
  them, because it only reuses a prefix when the rest of the prompt is text, and here a new screenshot follows the
  prefix every step. So `mlx_server --prefix-cache` keeps its own snapshot of the model state for the prompt up to
  the first image token (the KV cache plus the recurrent state of the hybrid layers) and restores it for each
  request. Multimodal RoPE positions come from the full prompt and are sliced at the cache offset.

  Measured on Fara1.5-4B 4-bit, same 56 items, 2026-12-30. The host was busy with another agent's test suite and
  the VMs, so the p75 is noisy.

  | Fara1.5-4B 4-bit | median s/step | prefill | decode | decode tok/s | correct |
  |---|---|---|---|---|---|
  | uncached (mlx-vlm `generate`) | 5.04 | 2.52 s | 2.42 s | 45 | 10/56 |
  | `--prefix-cache` | 4.99 | 1.91 s | 2.99 s | 36 | 9/56 |

  - Every request after the first reused the 1,722-token prefix, and prefill dropped 0.6 s.
  - My greedy decode loop gave the gain back. Even pipelined, it runs at 36 tok/s against 45 for mlx-vlm's.
  - Cold and warm runs are not bit-identical. 28/56 replies match exactly and 49/56 match in the kind of the first
    action; the rest are small coordinate shifts and a few different choices. mlx-vlm documents the same effect for
    its own cache (different attention tile shapes for a short warm suffix than for a long cold prefill).

  So in this version the cache saved prefill but was not a net win.

  **`--prefix-cache` is experimental and unmeasured in its current form, and off by default.** After the run above
  the cached path was rewritten: it now decodes with mlx-vlm's own `generate_step` on the restored cache, prefills
  the prefix with `logits_to_keep=1`, and runs the vision encoder once (the first version computed logits for every
  prompt token and encoded the image twice). It passes the unit tests but has not run on a model. Expected, not
  measured: about −0.6 s/step for Fara-4B and, by the same arithmetic, about −2 s for Fara-9B. Do not enable it for
  live runs until a 56-item check shows the s/step and the cold/warm match.
- **Resolution.** A 1024×640 canvas would cut Fara's image from 1260 to 640 tokens: about −0.5 s (4B) or −1.0 s
  (9B). It is implemented (`cua_canvas = "1024x640"` or `--canvas`) but not measured yet. The run was queued, then
  dropped when the lock went to voice-v0.
- **Load time is not a factor.** 1–2.3 s once per session, with the weights already in the page cache.

## The adapter

`grounder-planner run --config planner/configs/cua-<model>.toml` runs `CuaSession` (planner mode `cua`):

1. Snapshot, then each turn: take a screenshot (`max_side` 1280), fit it into the family's canvas, and send the
   goal, the action history, and (grounded) the refs.
2. Parse the reply in the model's native format and map points back to screenshot pixels. Execute up to 5 actions:
   - Desktop: a pixel click becomes `act click_at {x, y}` (window points on macOS, delivered-image pixels on
     Windows). Double and triple clicks pass `clicks: 2|3`; a right click passes `button: "right"`.
   - Web: a pixel click becomes the smallest element whose box holds the point. Boxes come from
     `screenshot(ref=…)` crops (capture offset and source size), cached per surface revision.
   - Type becomes `act type`. A type that names a point (Fara's harness) clicks it first; (0, 0) means "at the
     caret". Keys become tiny-grounder chords, with Ctrl mapped to CMD on macOS.
   - Scroll becomes `act scroll` in pages. Terminate/answer becomes `done`, and ask-user becomes `done blocked`.
3. An invalid or failed action is noted in the history and the loop continues. It ends on done, the turn cap (25)
   or the wall cap (600 s).

`providers/openai_vlm.py` talks to the local server. It refuses any non-local host, so no cloud model can be wired in
by config. Tests: `planner/tests/test_cua.py` covers parsing for each family, clamping, canvases, chords, action
plans, point-to-element lookup, scoring, label matching, and fake-client sessions on desktop and web.

## Live tests (not run here: VMs only)

Setup, once per host. The weights stay outside git, in `~/.cache/tg-cua-models`:

```
uv sync --project planner --extra cua                       # pillow for the planner's canvas step
uv venv ~/.cache/tg-cua-models/venv --python 3.12
uv pip install --python ~/.cache/tg-cua-models/venv/bin/python mlx==0.33.0 mlx-vlm==0.8.6 transformers==5.27.1 pillow httpx
# convert a model (example: Fara1.5-9B at the pinned commit in its config)
uvx --from huggingface_hub hf download microsoft/Fara1.5-9B --revision 1a93677cd89d5601bc2ed759791e981f3a520032 --local-dir ~/.cache/tg-cua-models/bf16-fara9b
~/.cache/tg-cua-models/venv/bin/python -m mlx_vlm.convert --hf-path ~/.cache/tg-cua-models/bf16-fara9b \
  --mlx-path ~/.cache/tg-cua-models/mlx-fara9b-4bit -q --q-bits 4 --q-group-size 64 --trust-remote-code
```

Each run holds the host model lock for its whole duration, serving the model on the port its config names (8095):

```
until mkdir /tmp/tg-llama.lock 2>/dev/null; do sleep 20; done
echo "cua live <model> $(date)" > /tmp/tg-llama.lock/owner; trap 'rm -rf /tmp/tg-llama.lock' EXIT
PYTHONPATH=planner/src ~/.cache/tg-cua-models/venv/bin/python -m grounder_planner.cua.mlx_server \
  --model ~/.cache/tg-cua-models/mlx-fara9b-4bit --port 8095 &   # no --prefix-cache: experimental, unmeasured
until curl -sf http://127.0.0.1:8095/health; do sleep 2; done
```

Then the bench runners, with the agent `planner:cua-<model>` or `planner:cua-<model>-grounded`. The configs are
`cua-mage`, `cua-fara4b`, `cua-fara9b` and `cua-scalecua`. The tasks below are a first slice of dev-split families
only (`configs/planner-splits.json`):

```
# web (host)
uv run --extra demo python -m tools.local_agent_bench --models planner:cua-fara9b --arms grounder \
  --max-turns 25 --max-wall-seconds 600 --task-set fx \
  --task-ids fx-staff-ask-1 fx-catalog-ask-1 fx-ticket-followup-1 fx-tickets-count-1 fx-booking-stop-1 fx-order-correction-1 \
  --repeats 1 --out runs/cua-live/web-fara9b
# macOS VM: one task per /tmp/tg-macvm.lock hold
for t in textedit-save-rtf finder-search-select calculator-add clock-create-alarm finder-new-tab; do
  uv run --extra demo python -m demo.macapps.bench --agent planner:cua-fara9b --tasks $t --repeats 1 --out runs/cua-live/mac-fara9b
done
# Windows VM: one task per /tmp/tg-winvm.lock hold
for t in wpf-copy-into-1 wpf-count-csv-1 wpf-config-port-1 wpf-npp-replace-1 wpf-code-transfer-1; do
  uv run --extra demo python -m demo.winapps.bench --agent planner:cua-fara9b \
    --tasks-file demo/winapps/planner_families.json --tasks $t --repeats 1 --no-deploy --out runs/cua-live/win-fara9b
done
```

The desktop benches start tiny-grounder with `--allow-desktop-click-at`, which CUA mode needs. Every `click_at` is
one-shot: it is bound to the revision and window frame of the screenshot it came from. So the session sends at
most one coordinate action per screenshot. On macOS it converts image pixels to window points (÷ `image.scale`);
Windows takes delivered-image pixels as they are.

### Everyday benchmark

Run from a checkout that has both `everyday/` (branch `t3/everyday-bench`) and this branch's planner CUA code. It
follows `runs/everyday/e2b.sh`: one model server under the host lock, then Mac and Windows in parallel. The
everyday runner reuses the demo benches' tool launch, so `--allow-desktop-click-at` is already on.

```
#!/bin/zsh
M=${M:-fara9b}                                   # or fara4b; add -grounded to the agent for grounded mode
source runs/everyday/env.sh                      # the VM env, as for e2b.sh
D=$PWD/runs/everyday/cua-$M; mkdir -p $D
export PLANNER_COST_LOG=$D/cost.jsonl
until mkdir /tmp/tg-llama.lock 2>/dev/null; do sleep 20; done
echo "everyday cua-$M serve $(date)" > /tmp/tg-llama.lock/owner
trap 'kill $SRV 2>/dev/null; wait $SRV 2>/dev/null; rm -f /tmp/tg-llama.lock/owner; rmdir /tmp/tg-llama.lock 2>/dev/null' EXIT INT TERM
PYTHONPATH=planner/src ~/.cache/tg-cua-models/venv/bin/python -m grounder_planner.cua.mlx_server \
  --model ~/.cache/tg-cua-models/mlx-$M-4bit --port 8095 > $D/serve.log 2>&1 &
SRV=$!
for i in {1..120}; do curl -sf http://127.0.0.1:8095/health >/dev/null && break; sleep 2; done
PIDS=()
for P in mac win; do
  uv run --extra demo python -m everyday.bench run --agent planner:cua-$M --platform $P --out $D \
    --max-minutes ${MAXMIN:-105} >> $D/run-$P.log 2>&1 &
  PIDS+=($!)
done
wait $PIDS
```

## Which models to test live

1. **Fara1.5-9B 4-bit**, native (`planner:cua-fara9b`). It ties for the best strict score (29%, about 63% with valid
   alternatives counted), has a clear MIT licence, and takes 9.5 s/step.
2. **Fara1.5-4B 4-bit** (`planner:cua-fara4b-grounded`) when speed matters: 5.0 s/step, 23% grounded. voice-v0 uses
   it as its web fallback.
3. Not now: ScaleCUA (same score as Fara-9B, slower, licence unclear), Mage (10–15 s/step for 20–25%), and the 8-bit
   builds (slower, no consistent gain).
