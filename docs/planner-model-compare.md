# Skill planner: can a bigger local model make Haiku's decisions? (offline)

Measurement only. No VM, no API call and no change to tiny-grounder or the planner. Every model below runs on this
Mac (Apple M5, 32 GB, llama.cpp 1.2.0 build 13368, Metal), with the same prompts and the same json_schema grammar as
the live `planner.mode = "skills"` and greedy decoding. The product runs fully local. Haiku appears here only as the
gold reference for scoring and is never part of the runtime.

**Result: no local model tested comes close.** The best full-decision accuracy is 31.7% on dev (gemma-4-E4B) and 23.6% on
validation (Qwen3-8B). The partial Qwen3-8B thinking run reaches 37.2% on the dev items it covered. The decision rule needs 85 on dev and 80 on validation to be a candidate, and anything under ~70 means
no-go. All five arms are well under 70, so no live config is proposed (details in [Decision](#decision)).

## Eval set

`python -m grounder_planner.skills_eval build` (in `planner/src/grounder_planner/skills_eval.py`) reads the recorded
skills-mode planner traces (`*.planner.jsonl`) of the Haiku 5.5 skills arm. The runs are the Mac h2 pass plus the
earlier Mac and Mac-val passes, the Windows dev, h2, h3, val and re-run passes, and the web fx, live and rerecord h2
passes. Each item is one planner turn: the exact system prompt and user message the planner sent, the skill list that
turn offered (it rebuilds the grammar) and Haiku's decision as gold.

A turn is gold only when all of these hold:

- the task passed its checker (and the run was valid);
- the decision was accepted: not an invalid reply, not a refused repeat, not a refused finish;
- the skill ran and verified: an act whose readback verified, a read that returned ok, the accepted final `finish`,
  or a terminal skill (`ask_user`, `report_blocked`, `report_not_found`) that ended the run;
- it was not later shown wrong: a verified act that the same run redid on the same target with other arguments is
  dropped. So is a terminal whose reason says the run gave up ("call budget", "not finished"), even when the checker
  passed on the state the run left.

Exact-duplicate turns across runs are counted once. Splits come from `configs/planner-splits.json` (task hash to
family to split). None of these tasks has `research_only` rights (Mac and Windows tasks are ours, and the web tasks
are fixtures or eval-only live pages), so none was excluded.

| split | mac | win | web | total |
|---|---|---|---|---|
| dev | 47 | 186 | 175 | 408 |
| validation | 18 | 67 | 0 | 85 |

Confirmation and held-out turns (17) were built but not scored. No Haiku skills-mode web run covered a validation
task, so web appears in dev only. Validation was scored but never used to change prompts or scoring rules. The two
scoring changes made during the work (the answer rule and the gave-up rule below) came from reading dev errors.

## Scoring

- **skill**: exact skill name.
- **args**: compared after the planner's own `Skill.clean` (placeholder strings become null), with nulls dropped and
  optional arguments set to their defaults (`type_into.replace=true`, `read_rows.mode=contains`, ...). Whitespace and
  case are normalised.
  - Target arguments (`target`, `item`, `app`, `window`, `collection`, `destination`, `command`, `labels`,
    `menu_path.path`, ...) match when they are the same label, or when both resolve to the same element of the
    prompt's state list (`button "Save"` and `Save:` are the same label; a unique substring of one listed label
    resolves to it).
  - Every other argument (text, query, match, path, keys, new_name) must match exactly after normalisation.
  - The prose of `ask_user.question` and `report_*.reason` is not compared.
  - For `finish`, the status must match, and for `answered` the answer must match. The answer follows the planner's
    own rules: a `completed` that carries the read value of a question counts as `answered` (the planner's
    completed_as_answer conversion), and a sentence around the gold value counts as that value (`answer_core`).
- **full**: skill and args both right. This is the number the decision rule uses.
- **full (lenient reads)**: like full, but a `read_value` or `read_rows` with the right skill counts whatever its
  query is. Reads change nothing, and their free-text query is the arg that matches least often (see the per-skill
  table). This column only shows how much of the gap is read phrasing. It is not used in the rule.
- **finish kind**: on gold finish turns, whether the model ended the same way (completed, answered, blocked or ask).
- **trajectories all-right**: the share of passing Haiku runs where the model got every gold turn right. This is a
  rough upper bound for passing the task the way Haiku did.

Rates are macro-averaged over platforms (mac, win and web on dev; mac and win on validation).

## Results

Decisions are greedy (`temperature 0`, `top_k 0`, seed 0) through `llama-server --jinja` with `cache_prompt`, so the
shared system prompt stays cached between turns, as it does live. "RAM needed" is the peak memory footprint of
`llama-server` from `/usr/bin/time -l` (unified memory, so Metal buffers are included), at the planner's configured
`ctx = 32768`. The eval prompts peak at about 10k tokens (median about 1.7k), so `ctx 12288` would cut the KV-cache
share. Gemma's sliding-window layers keep its KV small, while Qwen3's full attention makes its KV large at 32k.

| | gemma-4-E2B Q4_0 (current) | gemma-4-E4B Q4_K_M | Qwen3-8B Q4_K_M, no think | Qwen3-8B Q4_K_M, think <=512 | Qwen3-4B-Instruct-2507 Q4_K_M |
|---|---|---|---|---|---|
| **dev full decision** | 17.5 | **31.7** | 25.7 | 37.2¹ | 23.1 |
| **val full decision** | 8.0 | 22.3 | **23.6** | 13.6¹ | 15.0 |
| dev skill | 40.5 | 47.2 | 45.6 | 57.6¹ | 46.8 |
| val skill | 32.4 | 49.1 | 51.3 | 44.5¹ | 41.3 |
| dev args | 17.5 | 31.7 | 25.7 | 37.2¹ | 23.1 |
| val args | 8.0 | 22.3 | 23.6 | 13.6¹ | 15.0 |
| dev finish kind | 37.2 | 69.7 | 62.2 | 90.0¹ | 39.4 |
| val finish kind | 16.7 | 38.9 | 77.8 | 58.3¹ | 27.8 |
| dev full (lenient reads) | 32.3 | 41.0 | 37.9 | 45.4¹ | 40.8 |
| dev trajectories all-right | 5.8 | 9.6 | 6.4 | 10.2¹ | 5.1 |
| median latency / decision (ms) | 997 | 1387 | 1915 | 23786 | 1145 |
| p90 latency / decision (ms) | 1512 | 2196 | 3464 | 26538 | 2095 |
| decode tok/s (median) | 62.8 | 33.0 | 24.3 | 22.9 | 42.1 |
| prefill tok/s (median) | 3201 | 1184 | 518 | 527 | 894 |
| generated tokens / decision (median) | 52 | 33 | 28 | 537 (about 510 of them reasoning) | 27 |
| **RAM needed (peak footprint, GB)** | 3.2 | 7.6 | 13.0 | 13.0 (same server) | 13.0 |
| peak RSS (GB) | 3.8 | 6.3 | 10.9 | 10.9 (same server) | 9.1 |
| GGUF size (GB) | 2.8 | 5.0 | 5.0 | 5.0 | 2.5 |

¹ **Partial run.** The thinking arm decides at about 24 s per item. It finished 250 of the 493 items (dev: all 47 Mac
and 165 of 186 Windows, with web not reached; validation: 18 Mac and 20 of 67 Windows) before it was stopped to yield
the shared host lock to VM gates. Its macro is over the platforms it reached, so it is not directly comparable to the
other columns. On the same 250 items, the other arms score as follows:

| arm, same 250 items | dev full | val full |
|---|---|---|
| gemma-4-E2B | 16.5 | 5.3 |
| gemma-4-E4B | 31.4 | 13.6 |
| Qwen3-8B, no think | 26.2 | 16.4 |
| **Qwen3-8B, think <=512** | **37.2** | 13.6 |
| Qwen3-4B-Instruct-2507 | 23.2 | 13.3 |

So thinking adds about 11 points on dev over thinking off (26.2 to 37.2) and does not help on this validation subset
(13.6 vs 16.4). Resume it with the `run` command below; it skips finished items.

The Haiku 5.5 gold arm is 100 by construction. Its recorded live wall time per decision was 3.2 s median and 5.0 s
p90, over the network.

Per platform (full decision, %):

| model | dev mac | dev win | dev web | val mac | val win |
|---|---|---|---|---|---|
| gemma-4-E2B | 14.9 | 17.7 | 20.0 | 5.6 | 10.4 |
| gemma-4-E4B | 23.4 | 39.8 | 32.0 | 22.2 | 22.4 |
| Qwen3-8B, no think | 19.1 | 32.3 | 25.7 | 27.8 | 19.4 |
| Qwen3-8B, think <=512 (partial) | 31.9 | 42.4 | (not run) | 22.2 | 5.0 |
| Qwen3-4B-Instruct-2507 | 14.9 | 32.8 | 21.7 | 16.7 | 13.4 |

Full per-platform, per-skill tables come from `skills_eval report`; see [Reproduce](#reproduce). Per gold skill (dev,
full decision, %), for the skills with at least 10 dev items:

| skill (dev) | n | E2B | E4B | Q3-8B | Q3-8B think¹ | Q3-4B-2507 |
|---|---|---|---|---|---|---|
| read_value | 112 | 0.9 | 1.8 | 0.9 | 1.6 | 3.6 |
| finish | 86 | 31.4 | 70.9 | 63.9 | 95.1 | 41.9 |
| click | 44 | 43.2 | 36.4 | 56.8 | 50.0 | 56.8 |
| read_rows | 34 | 11.8 | 26.5 | 2.9 | 4.8 | 5.9 |
| save | 21 | 33.3 | 85.7 | 23.8 | 83.3 | 76.2 |
| ask_user | 19 | 68.4 | 57.9 | 52.6 | 100.0 | 68.4 |
| open_page | 19 | 10.5 | 21.1 | 5.3 | - | 0.0 |
| replace_text | 16 | 6.2 | 0.0 | 18.8 | 30.8 | 6.2 |
| open_app | 11 | 0.0 | 54.5 | 36.4 | 40.0 | 54.5 |

### Qwen3-8B with thinking

Thinking works together with the json_schema grammar on this llama.cpp build. With `enable_thinking=true` and
`thinking_budget_tokens=512`, every reply carried a reasoning block that the budget cut off at about 512 tokens,
followed by a decision that parsed (0 of 250 unparseable). The cost is latency: about 24 s per decision, roughly 12x
the thinking-off arm and 7x Haiku, because the 512 reasoning tokens are decoded at about 23 tok/s.

## Sanity check against live E2B

On the live gate, E2B passes about half of the Windows dev tasks (13 to 16 of 30 across g3, g5, g7, d1 and d2), 0 to
2 of the 22 to 27 valid Mac dev tasks, 14 of 24 web fixtures, 7 of 17 rerecord tasks and 0 of 12 live pages. Offline,
it gets 17.5% of Haiku's decisions and gets every gold turn of a run right only 12% of the time on Windows, 6% on web
and 0% on Mac.

The ordering matches: Mac is worst both ways, and Windows and web are better. The levels do not match, and they are
not expected to. Offline asks "did the model make Haiku's decision at Haiku's state". Live, the planner absorbs much
of the difference:

1. **Other routes are valid.** E2B often takes another correct route: `read_value(query="[server] port")` instead of
   Haiku's `read_value(target="Text editor")`, `type_into` for a whole-content replace, a full path where Haiku used
   a relative one. Each is a miss here but can pass live. The lenient-reads column alone moves E2B from 17.5 to 32.3.
2. **Recovery.** Live, a wrong decision fails or does not verify, the planner reports why, and the model gets another
   turn. Guards (ungrounded arguments, repeats, finish refusals with the goal-derived postcondition) turn many wrong
   decisions into a retry instead of a failure. Offline there is no second try.
3. **Off-policy states.** After its first divergence, live E2B is never in Haiku's states at all. The offline items
   come only from Haiku's states, including late recovery states after Haiku's own failures. E2B would rarely
   reach those.

So offline full-decision accuracy understates live pass rate for every model, by about the same mechanism. It ranks
models, and it bounds how close each gets to Haiku's decisions. It is not a live pass-rate predictor. The 85/80 rule is
meant as a bar for "makes Haiku's decisions", which no tested model is near.

## Error taxonomy (best model: gemma-4-E4B, dev, 408 items)

| class | n | share |
|---|---|---|
| right | 141 | 34.6% |
| wrong skill | 144 | 35.3% |
| right skill, wrong target | 59 | 14.5% |
| missed finish (gold ends the task, model acts on) | 37 | 9.1% |
| right skill, wrong text | 15 | 3.7% |
| premature finish (model ends, gold acts) | 11 | 2.7% |
| wrong finish status or answer | 1 | 0.2% |

The "right" row is 141/408 = 34.6% micro. The headline 31.7 is the platform macro.

Five examples:

1. **Wrong skill.** Mac, Stickies: "replace the entire content of the seeded sticky note with exactly *Seven copper
   raincoats...*". Gold `replace_text {text}`. E4B `type_into {target: "Draft placeholder: ...", text, replace:
   true}`. This is a plausible route, but a different skill.
2. **Wrong skill.** Mac, Reminders: "add a reminder named *Water the rooftop herbs* to the list Bench Errands". Gold
   `create_new {name, kind: "reminder"}`. E4B `click {target: "Add List"}`, which picks the wrong control family.
3. **Right skill, wrong target.** Mac, Clock: "create one enabled alarm titled Harbor inventory for 6:42 AM". Gold
   `click {target: "Save"}`. E4B `click {target: "6:42AM, Alarm, Off"}`, which clicks the existing row instead of
   committing the editor.
4. **Wrong text.** Windows, Notepad: "Report the port number set in the [metrics] section". Gold `read_value
   {target: "Text editor"}` (read the whole document). E4B `read_value {query: "port", target: "Text editor"}`,
   whose query narrows the read. This is the typical `read_value` miss, and it is often harmless live.
5. **Premature finish.** Windows, Notepad: the same task before any read. Gold `read_value {}`. E4B `finish
   {answered: "6935, 6422, 4641, 6570"}`, which lists every port in the file instead of the [metrics] one, without
   reading first.

Two patterns stand out. `read_value` (112 dev items, 27% of dev) almost never matches strictly for any model (1 to
2%), because the free-text query is chosen differently every time. `finish`, `save` and `report_not_found` are where
E4B gains most over E2B: 71 vs 31, 86 vs 33, and 75 vs 0.

Gold noise exists but is small. In one multi-turn web conversation, Haiku answered a ticket's opened date to "who is
it assigned to" on a turn that still passed.

## Decision

Haiku's decisions are gold, so Haiku scores 100 here. The rule:

- at least 85% full-decision accuracy on dev **and** at least 80% on validation: a candidate to match Haiku live;
- below about 70%: a local model of that size will not match Haiku through skills.

| model | dev | val | verdict |
|---|---|---|---|
| gemma-4-E2B Q4_0 | 17.5 | 8.0 | **no-go** (below 70) |
| gemma-4-E4B Q4_K_M | 31.7 | 22.3 | **no-go** (below 70) |
| Qwen3-8B Q4_K_M, no think | 25.7 | 23.6 | **no-go** (below 70) |
| Qwen3-8B Q4_K_M, think <=512 | 37.2¹ | 13.6¹ | **no-go** (below 70; also about 24 s per decision) |
| Qwen3-4B-Instruct-2507 Q4_K_M | 23.1 | 15.0 | **no-go** (below 70) |

No model reached 80% on validation, so no `planner/configs/skills-<model>.toml` is proposed for live runs. (The
serving configs used here are in the local run folder and are not committed.) Going from 2B to 8B parameters, or
adding 512 tokens of thinking, moves dev full-decision accuracy from 17.5 to between 23 and 37. Extrapolating, size alone will not
reach 70.

### Local options for the below-70 case

The product must run fully on the user's machine, so the options are all local:

1. **A larger quantized model that still fits a typical Mac.**
   - On a 16 GB Mac, the largest sensible choice is **Qwen3-14B Q4_K_M**: about 9 GB of weights, and about 11 to
     12 GB with a 12k context.
   - On a 32 GB Mac, **Qwen3-30B-A3B Q4_K_M** fits: about 18.6 GB of weights, with only 3B parameters active per
     token, so it decodes faster than the dense 8B.

   Neither was measured here. Given the 2B to 8B slope above, both are expected to improve the numbers but stay
   well short of 70 strict. They are worth one offline run with this harness before any VM time.
2. **Fine-tune the best local model on skill decisions.** gemma-4-E4B is the best of the cheap ones (7.6 GB peak,
   1.4 s per decision), and E2B is the floor for the RAM budget. Train on dev-split (prompt, decision) pairs only, and
   score on validation with this harness. This set is only about 400 dev items. A useful SFT set needs thousands, so
   the recorded skill traces (any model's verified decisions, not only Haiku's) and more dev tasks would have to be
   collected first. Most errors are skill choice (35%) and targets (15%). Those are what a model learns from in-domain
   pairs, and they are also where the base models are weakest.
3. **Reduce what the model has to decide.** The taxonomy points at three cuts:
   - **Reads.** Let the planner fill `read_value` and `read_rows` arguments (the front editor, the goal's key term,
     the listed collection), so the model only chooses to read. Reads are 27% of dev items, and their strict match
     rate is about 2%.
   - **Finish.** Let the planner finish when the goal-derived postcondition holds after a verified step. It already
     computes that postcondition. This removes the missed-finish (9%) and premature-finish (3%) classes.
   - **Skill choice.** Narrow the choice per state with the existing ranker (`skills/ranker.py`), and merge
     near-duplicates (`type_into` vs `replace_text` for whole-content edits, `click` vs `create_new` for "add"). That
     targets the largest class, wrong skill.

   An offline estimate of 3a and 3b: score reads leniently and drop the `finish completed` items, since the planner
   would decide those. Full-decision accuracy then becomes:

   | model | dev | val |
   |---|---|---|
   | gemma-4-E2B | 30.7 | 25.0 |
   | gemma-4-E4B | 35.4 | 35.8 |
   | Qwen3-8B, no think | 32.8 | 31.7 |
   | Qwen3-8B, think | 36.6¹ | 29.2¹ |
   | Qwen3-4B-Instruct-2507 | 41.7 | 30.9 |

   These help, but they are nowhere near 70 on their own. The remaining errors are skill choice and targets on
   acts, which is what 3c and fine-tuning (option 2) address. The realistic path is all three together: fewer
   decisions, a narrower skill list per state, and a fine-tuned E4B (or E2B), measured with this harness on validation
   before any VM run.

## Reproduce

```
# eval set (traces copied into runs/skill-model-compare/src; runs/ is gitignored)
S=runs/skill-model-compare/src
planner/.venv/bin/python -m grounder_planner.skills_eval build --out runs/skill-model-compare/set \
  --run h2:mac:$S/haiku-mac-h2 --run mac1:mac:$S/haiku-mac --run macval:mac:$S/haiku-mac-val \
  --run win1:win:$S/haiku-win --run winh2:win:$S/haiku-win-h2 --run winh3:win:$S/haiku-win-h3 \
  --run winval:win:$S/haiku-win-val --run winre:win:$S/haiku-win-re --run winre2:win:$S/haiku-win-re2 \
  --run fx:web:$S/web-fx-h2 --run live:web:$S/web-live-h2 --run rer:web:$S/web-rerecord-h2

# one model (inside the host llama lock): serve, then query every dev and validation item (resumable)
planner/.venv/bin/grounder-planner serve --config <skills-model.toml> --port 8095 --memory-out mem.json &
planner/.venv/bin/python -m grounder_planner.skills_eval run --set runs/skill-model-compare/set \
  --out pred.jsonl --base-url http://127.0.0.1:8095 [--thinking --thinking-budget 512 --max-tokens 1600]

# tables and taxonomy
planner/.venv/bin/python -m grounder_planner.skills_eval report --set runs/skill-model-compare/set \
  --model e4b=pred-e4b.jsonl,mem-e4b.json --model ...
planner/.venv/bin/python -m grounder_planner.skills_eval errors --set runs/skill-model-compare/set --pred pred-e4b.jsonl
```

Models:

| model | repo | revision | file |
|---|---|---|---|
| gemma-4-E2B | `ggml-org/gemma-4-E2B-it-GGUF` | `2a8538c2` | `gemma-4-E2B-it-Q4_0.gguf` |
| gemma-4-E4B | `unsloth/gemma-4-E4B-it-GGUF` | `bfc15c38` | `gemma-4-E4B-it-Q4_K_M.gguf` |
| Qwen3-8B | `Qwen/Qwen3-8B-GGUF` | `7c41481f` | `Qwen3-8B-Q4_K_M.gguf` |
| Qwen3-4B-Instruct-2507 | `unsloth/Qwen3-4B-Instruct-2507-GGUF` | `a06e946b` | `Qwen3-4B-Instruct-2507-Q4_K_M.gguf` |

Summary numbers are in `reports/planner-model-compare.json`.
