# Step-split pilot: can a small LoRA turn spoken requests into voice-v0 steps?

A go/no-go pilot. It asks one question: does a LoRA fine-tune of a small local Gemma turn arbitrary spoken requests
into voice-v0's typed steps well enough to replace or back up the rule grammar? Everything ran offline on the M5
host: no VM, no GUI, no integration. Claude models were used only as offline teachers that write the data; nothing at
runtime calls the cloud.

**Verdict: NO-GO for the fine-tune.** It misses every gate except latency. The surprise is the baseline:
**E4B zero-shot**, with the step conventions in the prompt and decoding constrained by a grammar, is the best splitter
measured. It gets 93.6% exact on the wild set with 6.4% confident-wrong at 0.68 s, and 84.0% on the held-out
families. See "What this means" at the end.

## Setup

- **Branch:** `t3/step-split-pilot`, based on `origin/t3/voice-v0` at 7b5f9a4b.
- **Code:** `tools/step_split/`.
- **Generated data, adapters, GGUFs and logs:** `runs/step-split-pilot/`, which is gitignored. None of it is
  committed.

### Step schema (`tools/step_split/schema.py`)

The schema is the compiler's output (`planner/src/grounder_planner/assistant/steps.py`) in "slot form": every step
type with exactly the arguments its meaning depends on.

- **What is dropped:** `source` (the clause text) and the arguments the executor derives. A web intent's `open` keeps
  `intent` and `query` (the subject: "lisbon", "120 EUR to CHF", "jazz piano"); `address`, `url`, `expect` and
  `strict` come from the URL templates. `read` keeps no argument.
- **Shape:** each of the 31 variants (30 step types, with `open` split into app and web) has a fixed key set, and
  every key is required, null when unused.
- **Abstention:** `{"steps": []}` means "can't do this".
- **Validation:** `canonical()` maps compiler records to slot form, `validate()` checks model output, and `compare()`
  scores it.
- **Comparison:** strings are casefolded, punctuation and a leading article are dropped, and a web query is compared
  as a bag of content words.
- **Two folded conventions**, applied to every model alike. Neither changes what the executor does:
  - a YouTube play counts as `music` whether it was labelled music or video;
  - a `read` right after a web `open` is ignored. The compiler adds it by a question-form heuristic, and teachers
    disagree on it.

**Constrained decoding.** `schema.gbnf()` is a GBNF grammar equivalent to the JSON schema: compact JSON, keys in
schema order, enums for intents, settings and user folders. Every model was evaluated under it.

**Why GBNF rather than llama-server's own json_schema path.** With this llama.cpp build (7b923e60a, the pinned
voice-v0 build), passing `response_format: json_schema`, `json_schema` or `json_object` with Gemma 4 does this:

- the server's chat parser opens a `<|channel>thought` section;
- the JSON lands in `reasoning_content`, so `content` comes back empty;
- decoding then runs to `max_tokens` (300 tokens, ~8 s).

A raw `grammar` with the same constraint returns the right 16-token answer. **voice-v0's `model_split` uses
`response_format: json_schema` on E2B with the same build, so it probably hits this.** I checked the behaviour on the
E4B fine-tune's server, not on voice-v0's E2B server (port 8091 was not touched). It is worth a one-line check there.

### Seeds (`tools/step_split/seeds.json`)

- **What they are:** 66 canonical requests in 27 families (one per step kind or intent), 39 macOS and 27 Windows. They
  cover apps, quit, folders, open/find file, new folder, rename, move, copy, duplicate, notes, reminders, text files,
  settings (toggle, choice and slider entries from `skills/library/settings.json`), dark mode, settings panes, volume,
  weather, convert, translate, define, directions, YouTube play, site, and "open an app and type".
- **Gold steps:** all 66 come from the compiler on the canonical text. None needed hand-written steps, and all
  validate against the schema.
- **Held out:** 25% of the families entirely (7 of 27, fixed seed): `copy`, `move`, `open_app`, `setting_slider`,
  `web_convert`, `web_site`, `web_weather`.

### Teachers and spend

| teacher | job | calls | spend |
|---|---|---|---|
| claude-haiku-5-5 | training paraphrases: 8 casual + 8 "hard" per seed | 12 | $0.033 |
| claude-haiku-5-5 | first wild set (`C_haiku`): written and labelled (superseded, kept as a second wild set) | 9 | $0.016 |
| claude-sonnet-5-5 | wild set C: requests written from a plain-English capability list only | 2 | $0.043 |
| claude-opus-5-5 | wild set C: step labels (with the conventions text, no seeds) | 7 | $0.248 |
| claude-opus-5-5 | ablation: paraphrases of 10 training seeds | 2 | $0.080 |
| **total** | | 32 | **$0.42** (budget $8) |

Logged per call in `runs/step-split-pilot/spend.jsonl`.

### Paraphrases

Each seed got two rounds of 8:

- **Casual:** fillers, polite or indirect forms, ASR-style lowercase, split app names ("text edit").
- **Hard:** not the seed's verb or sentence shape. Need statements ("I'm done with textedit, get rid of it"),
  questions, reordered names ("desktop, resume, go"), false starts, "gonna/wanna".

The gold stays the seed's.

**Slot check.** Every slot value the seed says in its own words must appear in the paraphrase. Spacing and hyphens
are ignored, so "text edit" matches TextEdit. It dropped 1 of 1056 paraphrases.

### Leakage check (in code; only counts were printed)

- **The repo's guard:** the logic of `test_no_benchmark_leakage_in_intent_code`. No everyday task id or normalised
  request phrase may appear in a text.
- **Word Jaccard ≥ 0.5** against 356 request and goal texts from:
  - `everyday/tasks.json` (all tasks);
  - `demo/macapps/tasks.json`;
  - `demo/winapps/tasks.json`;
  - `demo/winapps/heldout_v*.json`.
- **It applied to everything generated:** seeds, paraphrases and both wild sets. A seed hit it too:
  - In my first seed list, 11 of 66 hand-written seeds hit it, 3 of them through the guard itself. Short generic
    requests ("mute ...", "open my ... folder", currency conversions) collide with benchmark phrasings.
  - I rephrased those 11 seeds without looking at the benchmark texts. The final seeds have 0 hits.
- **Paraphrases:** 3 dropped by the guard and 13 by Jaccard. The highest Jaccard kept is 0.46.
- **Wild sets:** C lost 21 of 104 written requests to the check and `C_haiku` lost 22 of 104.
- **Eval text never reaches training:** training rows equal to any A, B or `C_haiku` request were dropped (6 rows), and
  C rows equal to a training row were dropped from C (5 rows). The first fine-tune's training file was verified
  byte-identical after C was rebuilt.

### Data counts

| set | n | what |
|---|---|---|
| train | 750 (464 macOS / 286 Windows) | seeds + paraphrases of the 20 training families |
| valid | 54 | 8% of the training-family paraphrases (early stopping only) |
| **A** | 225 | paraphrases of the 7 held-out families (never trained on) |
| **B** | 56 | voice-v0's own dev requests: the 40 of `tools/voice_dev_tasks.json` plus the 16 of `tools/voice_settings_dev.json`; gold = the compiler, which passes them |
| **C** | 78 | wild: requests written by Sonnet from the capability list, labelled by Opus |
| C_haiku | 82 | the first wild set, written and labelled by Haiku the same way (kept: it is the harder one) |

**Hand check.** I read every label of C (78) and of `C_haiku` (82), well over the 20 asked for.

- **Slot errors:** 3 in all. C: a dropped "nearest". `C_haiku`: "Displays" for "display", and "video" kept in a query.
  They were fixed in a run-local file.
- **Other differences:** the rest were convention differences (music vs video, a `read` or not), which the comparison
  folds.
- **Sonnet's set is the easier one:** its requests are more textbook than Haiku's. The rules get 75.6% exact on C but
  51.2% on `C_haiku`.

### Models and training

- **Zero-shot.** The conventions text (`tools/step_split/prompts.py`) plus 8 few-shot turns, all written for this
  pilot and none a seed. Models:
  - E2B: `ggml-org/gemma-4-E2B-it-GGUF` Q4_0, voice-v0's model;
  - E4B: `unsloth/gemma-4-E4B-it-GGUF` Q4_K_M.
- **Fine-tune.** QLoRA through `planner/finetune/train_mlx.py`:
  - **base:** mlx-community `gemma-4-e4b-it-4bit` / `gemma-4-e2b-it-4bit`, a new download;
  - **LoRA:** rank 16, scale 2, all layers, attention and MLP projections;
  - **schedule:** LR 2e-4 with cosine decay, 300 iterations at batch 4 (1.6 epochs);
  - **prompt:** a one-line system prompt (`FT_SYSTEM`) plus the platform and request; the supervised target is the
    compact JSON;
  - **cost:** about 6 min for E4B (5.95 GB peak) and 3.5 min for E2B (4.1 GB peak);
  - **export:** fused dequantized, then GGUF q8_0, then Q4_K_M (E4B) or Q4_0 (E2B), served by the same llama-server.
- **License.** Gemma terms: google/gemma-4-*-it; the HF card lists apache-2.0. The weights are not redistributed.
- **Runtime.** All model runs went through my own llama-server on port 8097, under `/tmp/tg-llama.lock`
  (`tools/step_split/with_lock.sh`). Sampling was temperature 0, one request at a time, with the prompt cache on.
  Latency is wall time per request on the M5.

## Results

Per-slot accuracy counts each gold step's type as a slot. "Abstain/invalid" means the rules declined, or a model
replied `[]`. Confident-wrong is a valid, non-empty output with wrong steps; those are the steps that would act.

| model | set | n | exact % | slot acc % | schema-valid % | confident-wrong % | abstain/invalid % | median latency s |
|---|---|---|---|---|---|---|---|---|
| rules (cleanup + compiler) | A | 225 | 35.6 | 44.2 | 57.8 | 22.2 | 42.2 | <0.001 |
| rules | B | 56 | 100.0 | 100.0 | 100.0 | 0.0 | 0.0 | <0.001 |
| rules | C | 78 | 75.6 | 81.3 | 88.5 | 12.8 | 11.5 | <0.001 |
| rules | C_haiku | 82 | 51.2 | 57.9 | 80.5 | 29.3 | 19.5 | <0.001 |
| E2B zero-shot | A | 225 | 53.8 | 78.0 | 100.0 | 41.3 | 4.9 | 0.396 |
| E2B zero-shot | B | 56 | 75.0 | 89.0 | 100.0 | 23.2 | 1.8 | 0.352 |
| E2B zero-shot | C | 78 | 76.9 | 94.8 | 100.0 | 23.1 | 0.0 | 0.391 |
| E2B zero-shot | C_haiku | 82 | 58.5 | 89.7 | 100.0 | 41.5 | 0.0 | 0.457 |
| **E4B zero-shot** | A | 225 | **84.0** | 86.5 | 100.0 | 13.8 | 2.2 | 0.602 |
| **E4B zero-shot** | B | 56 | **92.9** | 96.3 | 100.0 | 7.1 | 0.0 | 0.636 |
| **E4B zero-shot** | C | 78 | **93.6** | 95.5 | 100.0 | **6.4** | 0.0 | 0.680 |
| **E4B zero-shot** | C_haiku | 82 | **84.1** | 93.0 | 100.0 | 15.9 | 0.0 | 0.672 |
| E2B LoRA (Haiku data) | A | 225 | 29.8 | 58.9 | 100.0 | 70.2 | 0.0 | 0.329 |
| E2B LoRA | B | 56 | 69.6 | 79.1 | 100.0 | 30.4 | 0.0 | 0.328 |
| E2B LoRA | C | 78 | 75.6 | 87.3 | 100.0 | 24.4 | 0.0 | 0.345 |
| E2B LoRA | C_haiku | 82 | 67.1 | 81.0 | 100.0 | 32.9 | 0.0 | 0.347 |
| E4B LoRA (Haiku data) | A | 225 | 26.2 | 52.0 | 100.0 | 73.8 | 0.0 | 0.630 |
| E4B LoRA | B | 56 | 73.2 | 82.2 | 100.0 | 26.8 | 0.0 | 0.653 |
| E4B LoRA | C | 78 | 73.1 | 83.9 | 100.0 | 26.9 | 0.0 | 0.687 |
| E4B LoRA | C_haiku | 82 | 69.5 | 82.8 | 100.0 | 30.5 | 0.0 | 0.687 |
| E4B LoRA (10 seeds' paraphrases from Opus) | A | 225 | 33.3 | 61.3 | 100.0 | 66.7 | 0.0 | 0.626 |
| E4B LoRA (Opus-10) | B | 56 | 80.4 | 88.3 | 100.0 | 19.6 | 0.0 | 0.611 |
| E4B LoRA (Opus-10) | C | 78 | 76.9 | 88.0 | 100.0 | 23.1 | 0.0 | 0.686 |
| E4B LoRA (Opus-10) | C_haiku | 82 | 73.2 | 83.9 | 100.0 | 26.8 | 0.0 | 0.683 |
| E4B LoRA, conventions as system prompt (`e4b-ss1-conv`) | A | 225 | 35.1 | 59.5 | 100.0 | 64.9 | 0.0 | 0.577 |
| E4B LoRA, conventions prompt | B | 56 | 76.8 | 87.1 | 100.0 | 23.2 | 0.0 | 0.593 |
| E4B LoRA, conventions prompt | C | 78 | 61.5 | 79.8 | 100.0 | 38.5 | 0.0 | 0.669 |
| E4B LoRA, conventions prompt | C_haiku | 82 | 65.9 | 79.9 | 100.0 | 34.1 | 0.0 | 0.650 |

**The conventions-prompt variant** is the same data trained with the full conventions text as the system prompt
instead of the one-liner (200 iterations; 912-token examples; 47 min at 0.07 it/s). The question was whether a
described but unseen kind survives fine-tuning. It doesn't. The LoRA pulls E4B well *below* its own zero-shot:

- **C:** 61.5% against 93.6% zero-shot;
- **A:** 35.1% against 84.0%;
- **confident-wrong on C:** 38.5% against 6.4%.

On ~750 rows from 20 families, fine-tuning overwrites the instruction following that makes the zero-shot model work,
and it does not add to it.

Rules latency is the Python compiler alone. Model latency includes the HTTP round trip, and the prompt prefix is
cached.

### Teacher ablation

Ten training seeds, one per training family, got their 16 paraphrases from Opus instead of Haiku, and E4B was
retrained with nothing else changed.

| | Haiku data | Opus-10 data | Δ |
|---|---|---|---|
| C | 73.1% (57/78) | 76.9% (60/78) | +3.8 pt (3 requests) |
| C_haiku | 69.5% | 73.2% | +3.7 pt |
| A | 26.2% | 33.3% | +7.1 pt |
| confident-wrong on C | 26.9% | 23.1% | −3.8 pt |

The Opus paraphrases help a little everywhere. On C the difference is 3 requests of 78, which is inside the noise of a
set this size: the 95% interval of a ~75% rate on n=78 is about ±10 points. The teacher does not move the fine-tune
anywhere near the gates. Neither does what limits it, which the next section shows.

### 10 example misses per model on C

**rules** (19 misses)

| request | gold | predicted | kind |
|---|---|---|---|
| um, quit Spotify please | quit(app='Spotify') | (none) | declined |
| find the file vacation budget | find_file(name='vacation budget') | (none) | declined |
| rename the file notes draft to meeting notes | rename(item='notes draft', …) | rename(item='file notes draft', …) | confident-wrong |
| copy the folder Photos 2024 to the desktop | copy(item='Photos 2024', destination='Desktop') | copy(item='folder Photos 2024', …) | confident-wrong |
| duplicate the file budget | duplicate(item='budget') | duplicate(item='file budget') | confident-wrong |
| make a text file called shopping list with eggs, bread and coffee in it | new_text_file(…) | (none) | declined |
| create a text file named ideas that says build a treehouse | new_text_file(name='ideas', text='build a treehouse') | (none) | declined |
| make the key repeat faster | setting(name='key repeat', value='max') | (none) | declined |
| hey can you pop open Calculator for me | open(app='Calculator') | (none) | declined |
| um switch over to Paint please | open(app='Paint') | select(control='over', option='Paint') | confident-wrong |

**E2B zero-shot** (18): it adds steps nobody asked for.

| request | gold | predicted |
|---|---|---|
| hey can you open notepad for me | open(Notepad) | open(Notepad); type(text='hello') |
| switch to Safari | open(Safari) | open(Safari); go_to(place='tab') |
| open file explorer | open(File Explorer) | open(File Explorer); go_to(place='Desktop') |
| open the Movies folder | open_folder(Movies) | open_folder(Movies); open(Finder); open_item(Movies) |
| open my pictures | open_folder(Pictures) | open_folder(Pictures); open(app='Photos') |
| open resume final in Word | open_item(resume final, Word) | … ; open(Word); type(field='resume final') |
| make a text file called shopping list with eggs, bread and coffee in it | text='eggs, bread and coffee' | text='eggs\nbread\ncoffee' |
| create a text file named ideas that says build a treehouse | new_text_file(…) | new_text_file(…); type(text='build a treehouse', …) |
| open the sound settings | go_to(place='Sound') | go_to(place='sound settings') |
| convert 50 pounds to Japanese yen | query='50 GBP to JPY' | query='50 pounds to Japanese yen' |

All 10 are confident-wrong.

**E4B zero-shot** (5 misses; all shown)

| request | gold | predicted |
|---|---|---|
| open the sound settings (macOS) | open(System Settings); go_to(Sound) | open(System Settings) |
| open the sound settings (macOS, second phrasing) | open(System Settings); go_to(sound) | open(System Settings) |
| play Bohemian Rhapsody on YouTube | open(music, Bohemian Rhapsody); click(first result) | open(music, Bohemian Rhapsody) |
| play Bohemian Rhapsody on YouTube (Windows) | same | same miss |
| turn on dock auto hide and make the magnification on | …; setting(dock magnification, on=True) | …; setting(dock magnification, value='Scale Effect') |

All 5 are confident-wrong.

**E2B LoRA** (19)

| request | gold | predicted |
|---|---|---|
| open file explorer | open(File Explorer) | open_folder(Desktop) |
| copy the folder Photos 2024 to the desktop | copy(…) | new_folder(name='Photos 2024', place='Desktop') |
| add a reminder to pay rent on Friday | text='pay rent on Friday' | text='pay rent' |
| make a text file called shopping list with … in it | place=null | place='Desktop' |
| create a text file named ideas that says build a treehouse | place=null | place='Desktop' |
| set the time automatically | setting(set time automatically) | setting(clock seconds) |
| make the key repeat faster | value='max' | value='fast' |
| turn the volume up | delta=25 | delta=100 |
| convert 50 pounds to Japanese yen | query='50 GBP to JPY' | query='50 pounds to Japanese yen' |
| play Bohemian Rhapsody on YouTube | …; click(first result) | open(music, …) with no click |

All 10 are confident-wrong.

**E4B LoRA** (21)

| request | gold | predicted |
|---|---|---|
| open file explorer | open(File Explorer) | open_folder(Documents) |
| open resume final in Word | app='Word' | app=null |
| copy the folder Photos 2024 to the desktop | copy(…) | duplicate(item='Photos 2024') |
| create a text file named ideas that says build a treehouse | place=null | place='Desktop' |
| turn on dock magnification | on=True | value='2.0' |
| set the time automatically | setting(set time automatically) | setting(24-hour time) |
| make the key repeat faster | value='max' | on=True |
| turn the volume up | delta=25 | value=100 |
| how's the weather in London today | query='london' | query='London today' |
| convert 50 pounds to Japanese yen | open(convert, 50 GBP to JPY) | open(translate, …) |

All 10 are confident-wrong.

**E4B LoRA, Opus-10** (18)

| request | gold | predicted |
|---|---|---|
| open file explorer | open(File Explorer) | open_folder(Desktop) |
| copy the folder Photos 2024 to the desktop | copy(…) | duplicate(…) |
| remind me to call mom at 6 pm | text='call mom at 6 pm' | text='call mom' |
| make a text file called shopping list with … in it | place=null | place='Desktop' |
| create a text file named ideas that says build a treehouse | place=null | place='Desktop' |
| set the time automatically | setting(set time automatically) | setting(clock seconds) |
| make the key repeat faster | value='max' | value=null |
| turn the volume up | delta=25 | delta=null |
| what's the weather in Chicago | query='chicago' | query="what's the weather in Chicago" |
| convert 50 pounds to Japanese yen | query='50 GBP to JPY' | query='50 pounds to Japanese yen' |

All 10 are confident-wrong.

### What the fine-tune's misses look like

- **Unseen step kinds are unreachable.** On A, by held-out family (E4B LoRA, Opus-10):
  - **0% on families whose kind or convention never appeared in training:** copy (0/32), site (0/32), key-repeat
    value (0/30), ISO currency codes (0/28).
  - **Partly right on the rest:** weather 8/27, move 22/30, open app 45/46.
  - **What it does instead:** it maps the new request onto the nearest trained kind, with full confidence. Copy
    becomes `duplicate`; "go to wikipedia org" becomes `directions` or `define`. A one-line prompt can't describe a
    kind the model never saw.
- **It never abstains.** No training row is an abstention, so every miss is confident-wrong: 23–27% on C and 67–74%
  on A. That is the failure that matters most, because wrong steps act.
- **Conventions carried by few examples break:**
  - `place` for a text file gets defaulted to Desktop;
  - deltas and values get swapped;
  - "on" vs "value" are confused;
  - query subjects are left whole ("what's the weather in Chicago");
  - trailing time phrases are dropped from reminder text.
- **On B it is worse than the rules:** 70–80% against 100%. The rules are tuned to those 56 phrasings, so a learned
  splitter could only ever sit behind them.

## Go/no-go

The gates were stated before any run:

| gate | needed | best fine-tune (E4B, Opus-10) | met |
|---|---|---|---|
| exact on C (wild) | ≥ 75% | 76.9% | yes, barely (E4B Haiku-data 73.1%: no) |
| exact on A (held-out families) | ≥ 75% | 33.3% | **no** |
| over the best zero-shot on C | ≥ +20 pt | −16.7 pt (E4B zero-shot 93.6%) | **no** |
| confident-wrong on C | ≤ 10% | 23.1% | **no** |
| median latency | ≤ 1.5 s | 0.69 s | yes |

**NO-GO.** With a zero-shot baseline at 93.6% on C, no fine-tune can clear "+20 over the best zero-shot", so this gate
would fail for any training budget. The others fail on their own as well.

## What this means

- **The useful finding is the zero-shot E4B splitter under the step grammar.** On the requests that voice-v0's rules
  miss, it is much better than both the rules and the E2B split voice-v0 calls today:
  - **C:** 93.6% exact against 75.6% for the rules;
  - **`C_haiku`:** 84.1% against 51.2%;
  - **A:** 84.0% against 35.6%;
  - **confident-wrong on C:** 6.4%, within the ≤10% gate;
  - **latency:** 0.68 s with a cached ~1.1k-token prompt.

  Its weak spots are the held-out families (13.8% confident-wrong) and `C_haiku` (15.9%). A cheap next step: keep the
  rules first, call E4B zero-shot under `schema.gbnf()` only when they decline, and add a few abstention examples to
  the prompt.
- **E2B zero-shot is not enough** (23–41% confident-wrong). It pads plans with extra steps.
- **A fine-tune worth trying later** would differ from this pilot in two ways. The conventions-prompt variant above
  shows that a small LoRA on this data costs more than it gains, so a full version would need much broader data
  first:
  - every step kind in training, so no held-out kinds, plus explicit abstention rows;
  - the conventions kept in the prompt, so new kinds can still be described.

  Held-out-family generalisation is exactly what a short-prompt LoRA can't do.
- **The json_schema path bug** (above) probably affects voice-v0's current `model_split` and should be checked there.

## Reproduce

```sh
P=planner/.venv/bin/python
$P -m tools.step_split.build_data seeds
$P -m tools.step_split.build_data paraphrase && $P -m tools.step_split.build_data paraphrase-hard
$P -m tools.step_split.build_data wild && $P -m tools.step_split.build_data wild-more
$P -m tools.step_split.build_data paraphrase-opus10
$P -m tools.step_split.build_data assemble && $P -m tools.step_split.build_data assemble-opus10
# hand check: runs/step-split-pilot/data/wild_hand_check.json ({id: corrected steps}), then assemble again
$P -m tools.step_split.evaluate sft && $P -m tools.step_split.evaluate sft --variant opus10
$P -m tools.step_split.evaluate rules
tools/step_split/with_lock.sh "<what>" tools/step_split/gpu.sh baselines            # E2B and E4B zero-shot
tools/step_split/with_lock.sh "<what>" zsh -c 'G=tools/step_split/gpu.sh; $G train e4b-ss1; $G export e4b-ss1; $G ft-eval e4b-ss1'
$P -m tools.step_split.evaluate table && $P -m tools.step_split.evaluate misses
```

Wall time was about 3 h:

- ~45 min waiting for the shared GPU lock;
- ~50 min for the conventions-prompt fine-tune;
- the rest building data, training and evaluating.

Teacher spend was $0.42.
