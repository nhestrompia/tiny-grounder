# Roadmap and results review, 30 November 2026

This review is a joint one: Claude (Opus 5.5) and GPT-6.2 Astra each wrote a review independently, and this document merges them. Astra's full review, with bootstrap intervals and competitor sources, is in `runs/roadmap/astra-review.md`. Where the two reviews disagree, this document says so.

**Goal.** A small model that people can run reliably on their own CPU. It sits behind MCP and helps existing frontier or open computer-use agents act on web and desktop UIs. It should let them do this with fewer tokens, in less time and without losing task success.

## Verdict

1. **The approach is viable for one job: resolving a described control to a few current, actionable references.** It is not yet proven to improve a frontier agent's results.
   - Pretraining is what made the difference. Ettin-17M, a pretrained text encoder, fixed what broke the from-scratch 14M model: queries that share no words with their target.
   - No run so far shows that a *learned* ranking beats an equally compact keyword tool on agent success, tokens or wall time.
2. **Training from scratch, the 30M UI-native pretraining stage and the five decision heads are not prerequisites for a useful product.** Stop investing in them until a cheaper path fails for a diagnosed reason.
3. **Goal mode on desktop (predicting the NEXT action from a high-level goal) is not ready.** The test data cannot measure it yet. Hand the planner's immediate subgoal to the grounder instead, and keep NEXT in shadow mode.
4. **The next thing to fund is the oracle-shortlist agent experiment** (Phase 0), not another training run. It can tell us that better ranking is worth nothing, and it costs about a week.

## What the latest runs show

All results below are top-1 accuracy on apps or sites that were never seen in training, except the old web test. The confidence intervals are Astra's paired bootstrap, clustered by site or by walk.

| Test | Size | Ettin-17M (pretrained) | v3 14M (from scratch) | Old 4M |
|---|---|---|---|---|
| GUIrilla unseen macOS apps | 1,448 | **0.673** (top-5 0.848) | 0.653 (top-5 **0.865**) | 0.567 |
| Held-out websites | 304 | **0.493** | 0.451 | 0.484 |
| Old web test (familiar sites) | 5,000 | **0.852** | 0.639 | 0.831 |
| Unseen Mac apps, goal mode | 127 | 0.087 | 0.063 | 0.087 |
| *No shared words:* GUIrilla / held-out / web | 434 / 107 / 1,596 | 0.364 / **0.234** / **0.707** | 0.293 / 0.084 / 0.189 | 0.366 / 0.206 / 0.646 |

How to read this:

- **The semantic gain is real.** On held-out sites, for queries with no shared words, Ettin found 25 targets and v3 found 9.
- **Ettin's overall lead is small.**
  - Over v3 on held-out sites: +4.3 points, with a 95% interval of [−0.4, +9.1].
  - Over the old 4M model on held-out sites: three hits.
  - At top-5 on GUIrilla, v3 is slightly ahead of Ettin. A product that returns a shortlist cares about top-k more than top-1.
- **The held-out site queries were written by Claude and GPT, not by humans.** A separate 173-item set of user-written confirmations exists, but earlier models have already been judged on it. A fresh human-written test is needed before anything is released.
- **Goal mode on Mac cannot be measured with this test.**
  - Logic Pro accounts for 94 of the 127 steps. Both models got 7 of those right and 0 of 26 Chess steps.
  - The goals were written by a model *after* the walks, and only 33 of 150 walks survived filtering.
  - A goal like "move pieces on the board" doesn't single out the one pawn that was actually moved.
  - Picking a candidate at random would score 5.7%. Both models are barely above that.
- **There are process fixes to make.**
  - Ettin's training run overwrote its checkpoint, so the halfway checkpoint (0.530 on held-out sites) is gone. Future runs should keep the checkpoint chosen on the dev set.
  - Ettin never learned to abstain, because null examples were skipped and its "no match" probability is hard-coded to zero.
  - v3's abstain F1 is below 0.12.
  - Right now neither model can be trusted to act on its own answer.
- **Agent benchmark so far (v3, 1,608 runs).**
  - Keyword middleware cut tool output per success to 0.145× and total input to 0.72×. The success change was −1.3 points, with a 95% interval of [−5.9, +3.0].
  - Mean wall time per success **rose** to 1.16×.
  - Swapping keywords for the neural ranker lost 2.1 points of success and saved no tokens.
  - Configured compact Playwright already produces a 359-token first view; ours is 583 tokens.

## Competitive landscape

There are three groups of competitors.

**Screenshot grounding VLMs** answer an instruction about a screenshot with click coordinates or boxes. They are 2–8B parameters and need a GPU or a strong NPU to be fast; none has a CPU p95 under 50 ms.
- **The models:** UGround, OS-Atlas, ShowUI-2B, UI-TARS-1.5-7B, GUI-Actor-3B/7B, Aguvis, Jedi-3B/7B, OpenCUA, Holo2/3/4, Phi-Ground-4B, GTA1-7B/32B, UI-Venus, Fara-7B, and Apple's on-device Ferret-UI Lite 3B.
- **Accuracy:** ScreenSpot-Pro is in the 40–55% range for 3–7B models.
- **Relationship to us:** they compete on visual find. They are the natural *fallback* when the accessibility tree misses a target, not something we replace.

**Structure and middleware tools** cover the browser and the desktop.
- **Browser:** Playwright MCP (compact mode and `browser_find`), Vercel agent-browser, browser-use, Stagehand and Skyvern.
- **macOS:** Peekaboo, macos-mcp, mac-cua and others.
- **Screen2AX:** builds an accessibility tree from pixels using YOLO and BLIP.
- **Relationship to us:** most use no learned ranking and dump a tree or a compact snapshot. They are the real baseline the agent already has.

**Direct competitors: small local rankers and deciders.**
- **Folate:** an ELECTRA-base cross-encoder, 107 MB as INT8 ONNX, CPU only. It reports 93% top-1 on Mind2Web with 50 pre-filtered candidates.
- **laya-browser-mcp:** a Playwright MCP superset with a local mmBERT decision model of about 0.3B parameters and an LLM fallback.
- **Research:**
  - FocusAgent: a small LLM retrieves lines from the accessibility tree.
  - A DeBERTa filter that keeps the top half of tree elements.
  - A11y-Compressor: OSWorld tokens cut to 22% with +5.1 points of success.
  - "Revisiting observation reduction": BM25 is roughly as good as a dense retriever on WebLinx.
  - **The opposing view:** "Read More, Think More" finds that strong models with large thinking budgets do *better* with full observations.

**What this means for positioning:**
- **What we can't claim:** "first local UI grounder" and "small model for web element ranking". Folate and laya already occupy both, and compact Playwright covers the token story for literal web tasks.
- **Where a gap remains, as a hypothesis to test:**
  1. **Native desktop apps on CPU.** Frontier agents there use screenshots, which cost about 1–2k tokens each plus vision latency, or verbose accessibility dumps. A millisecond text ranker over the accessibility tree that returns a few current handles, plus a pixel fallback through our detector, has no direct small-model competitor.
  2. **Cross-surface: one tool for web and desktop**, with the same reference format and abstention.
  3. **Trustworthy abstention**, so the agent knows when to ask for a screenshot instead of acting on a wrong guess.
- **Being honest about privacy:** the ranker runs locally, but the frontier service still sees whatever the MCP server returns.

## Where the two reviews disagree

| Question | Astra | Claude | Resolution |
|---|---|---|---|
| What to ship first | Keyword middleware as a web preview | The web is crowded; on literal queries compact Playwright and Folate are as good. Lead with desktop plus web. | Ship the keyword web preview only as a vehicle for measurement. Choose the headline surface from the Phase 0 oracle results on desktop *and* web. |
| Is goal-mode NEXT worth pursuing? | Shadow mode only, with a high bar for promotion | Agree | Subgoal grounding becomes the main interface: the planner says "click Export", and we resolve it. |
| Folate | Listed as a competitor | It's the most important comparison we haven't run | Run it head-to-head on our tests with identical candidate pools in Phase 0. It needs only a CPU and costs about a day. |

## Roadmap

Each phase ends with a decision, so the work can stop at any gate. Register the margins and test sets *before* looking at the results.

### Phase 0: cheap truths (week 1)
1. **Baselines on the existing tests.** Run uniform random, role frequency, last-action, BM25 and **Folate**, with the same candidate pools as Ettin and v3. Check what Folate's 93% looks like with full candidate pools and our extraction.
2. **Oracle-shortlist agent pilot.** Give the same agent and tools three digest orderings: keyword, placebo-shuffled, and an oracle that puts a valid target in the top 3.
   - Cover both web and macOS. The web tasks should be hard: long flows, forms, grids and duplicate labels.
   - Include at least two frontier families.
   - **This uses your Claude, Codex and Devin quota, so ask before running it.**
3. **A fresh, human-written test set.**
   - Instructions on new sites and apps, with goals written *before* each walk and alternative valid steps accepted.
   - Freeze it; it becomes the release test.

**Gate:**
- If the oracle can't improve success or cut calls on the hard slice even after one interface fix, stop improving rankings for that workflow and fix the interface.
- If Folate matches Ettin on web with full candidate pools, our web model offers nothing new. Narrow to desktop.

### Phase 1: semantics at CPU cost (weeks 1–3)
Two options compete under the same extraction, candidates and seeds.
- **(A) Cascade:** exact match, BM25 and role matching plus a small dense retriever produce a top-K shortlist. One batched Ettin rerank in INT8 ONNX follows, with element encodings cached per page version.
- **(B) Pretrained listwise model:**
  - Ettin's tokenizer and encoder produce pooled element vectors, and a shallow page-level attention head with NULL and layout features ranks them.
  - Cache the element vectors before the query arrives.
  - Include a randomly initialized copy of the same architecture to measure how much pretraining transfers.
  - Loading Ettin weights into v3 by name is *not* a warm start: the widths, tokenizer and attention differ.

Next:
- Retrain Ettin *with* null examples and keep the checkpoint chosen on the dev set.
- Distil from Ettin into the student only where Ettin is competent, comparing the same student with and without distillation at the same compute.

**Gate:**
- **Recall:** the retriever finds ≥95% of targets at a K that fits the budget.
- **Ranking quality:**
  - top-3 ≥ exact match + 10 points, with a positive paired lower bound;
  - no more than 1 point lost on literal queries;
  - within 2 points of full-Ettin top-5 on the fresh test.
- **Speed:** ≤50 ms p95 for the warm, full step on each advertised CPU, reported separately for 25, 100, 500 and 2,000 candidates.
- **Choice:** pick the simplest option that passes.

### Phase 2: desktop data and the action contract (weeks 1–4, in parallel)
- **Collection target:** 200 training workflows on 20 apps, and 100 evaluation workflows on at least 10 *other* apps.
  - Goals are written before each walk.
  - Every step is recorded with its pre-action accessibility tree, screenshot, focus, modal state and the post-action outcome.
  - Valid alternative actions are labelled, along with "absent" and "ambiguous" steps.
  - Have a second annotator judge ambiguous steps blind.
- **Measure three ceilings:**
  1. Is the target in the raw candidates?
  2. Is it still there after filtering?
  3. Can a human pick it from the exact inputs the model sees?
- **Compare four inputs:** goal only, goal plus history, the planner's subgoal, and a human subgoal.

**Gate:** desktop suggestions need ≥95% raw target coverage and must pass the top-3 gate on app-held-out data. NEXT stays in shadow mode until accepted action precision has a 95% lower bound ≥95% at ≥30% coverage, starting with reversible navigation only.

### Phase 3: abstention that can be used (weeks 2–4)
- **Three outcomes to separate:** "no match on this screen", "several plausible matches" and "this extractor can't see it, so take a screenshot".
- **Training data:** real absent queries, changed dialogs and wrong tabs.
- **Calibration:** done after INT8 export on an untouched calibration split. Report the curve of error against how often the model answers.
- **Scope:**
  - Conformal sets guarantee coverage, not precision on single answers.
  - Keep ENOUGH, WORKED and DONE out of production. WORKED is already 98.8% precise from URL change alone.

**Gate:** at a declared 5% error point, the upper bound on single-answer error is ≤5% at ≥30% coverage in each claimed domain. A cheap fallback must work end to end.

### Phase 4: the agent trial that decides (weeks 4–6)
- **Baselines:** each agent's native setup and the tuned compact competitors (compact Playwright and agent-browser on web; screenshots and accessibility dumps on desktop).
- **Arms:**
  - Run the same middleware with keyword, learned and placebo ordering.
  - Keep an oracle arm on a small diagnostic sample.
  - Use at least two frontier families plus one open local planner.
- **Fairness and counting:**
  - Randomize, blind the grading and size the trial from the pilot.
  - Count retries, failed runs and automatic snapshots, which can erase the saving.
  - Report per agent and per domain.

**Claim gates:**
- **"Same reliability, fewer tokens":**
  - success lower bound > −5 points;
  - upper bound on input tokens per success ≤0.80×;
  - median wall-time ratio ≤1.00.
- **"Faster":** the upper bound on wall time is below 1.00, with no tail regression.
- **"Learned ranking matters":** beat keyword and placebo by ≥10% cost per success, or by ≥5 points of success.

A win on web alone means a web-only launch.

### Phase 5: package and measure on real hardware
- **Install:** one versioned install command, a copyable stdio MCP entry, a `doctor` command that runs a local fixture, bundled and checksummed weights, and no network download on the first query.
- **macOS:** a signed native accessibility helper with a clear message when permission is denied.
- **Export:** INT8 ONNX first. Use Core ML only if it measurably helps.
- **Measure:** download size, installed size, peak RAM, cold start, and each stage separately (extraction, OCR/detection, ranking, formatting and the MCP round trip).

**Gate:** ≥9 of 10 clean installs work unaided on each supported OS: macOS on Apple Silicon, Linux x64 and Windows x64. Windows and Linux promise browser support first.

## Stop doing
- Pretraining from scratch and bespoke tokenizers. Re-open them only after a pretrained control fails for a diagnosed reason, and as one bounded ablation.
- The five decision heads as a goal. SHOW is the only head with an immediate user.
- Treating UI-Vision as an unseen-apps test; it overlaps GroundCUA. Judging releases on the Claude/GPT-written held-out queries.
- Training runs that overwrite the best checkpoint.

## Top risks and kill criteria
| Risk | Kill or narrow if… |
|---|---|
| Keywords or the agent's built-in tools match our outcome | Even the oracle can't improve agent economics after one interface fix. Then stop learned ranking for that workflow, and stop the standalone product if keywords also lose to the compact incumbents. |
| A goal doesn't determine the next action | NEXT misses its precision gate with prospective labels. Then drop autonomous next steps and keep find/SHOW only. |
| The target is missing, stale or can't be resolved | An adapter misses 95% coverage, or the screenshot fallback eats the savings everywhere. |
| Confidence and latency can't coexist on ordinary CPUs | Neither the cascade nor the listwise student passes both gates after one revision. Then ship exact match and drop the learned fast-path claim. |
| Gains don't transfer | They vanish on prospective tasks, or two agent families can't realize the savings. |

## What I need from you
1. Permission to spend agent quota on the Phase 0 oracle pilot. It should be small: about 30 tasks × 3 arms × 2 agents.
2. About 2 hours of your time to write goals *before* walks on about 10 Mac apps for the fresh desktop test.
3. A decision on the headline surface (desktop plus web, or web first) after Phase 0.

## Phase 0 results (30 November 2026)

### Baselines (`runs/roadmap/`)
Top-1 on each test. Folate's model was scored on our extracted elements rendered in its input format; we don't store the HTML attributes it was trained on, so its scores may be understated.

| Test | Ettin | Old 4M | v3 | Folate | BM25 |
|---|---|---|---|---|---|
| GUIrilla unseen Mac apps (1,448) | **0.673** | 0.567 | 0.653 | 0.645 | 0.607 |
| Held-out websites (304) | **0.493** | 0.484 | 0.451 | 0.395 | 0.375 |
| Web test, first 1,000 | **0.847** | 0.843 | 0.639 | 0.583 | 0.505 |
| Mac goal mode (127; random 0.057) | 0.087 | 0.087 | 0.063 | 0.055 | 0.063 |

- Folate takes about 0.85 s per query on all cores, and its own card reports 2.3–4.3 s per step on 2 vCPUs. It is not a CPU-latency competitor.
- On Mac goal mode every ranker, including keyword matching, is near random. That confirms the test cannot measure goal mode.

### Oracle-shortlist agent pilot (`runs/oracle-pilot/`)
- **Setup:** v5's 30 frozen shop and app tasks, run with the same find+observe tools under three orderings: keyword, placebo (shuffled within each role), and oracle (the scripted path's targets placed in the top 3).
- **Agents:** Claude Haiku 5.5 completed all 90 runs. GPT-6.1 Terra completed only 64 valid runs. In 26 of its runs, Codex CLI 0.172 reported that the tools were unavailable even though the MCP server started, and setting `startup_timeout_sec=60`, disabling lazy MCP startup, and re-running one at a time did not fix it.
- **Statistics:** paired by task, with a 10k task bootstrap.

| Pooled | Δ success | Δ tool calls | Input-token ratio | Wall-time ratio |
|---|---|---|---|---|
| oracle − keyword (44 pairs) | +4.5 pp [−4.5, +13.6] | +0.2 [−0.9, +1.2] | 1.02 [0.94, 1.10] | 1.03 [0.98, 1.09] |
| keyword − placebo (45 pairs) | −6.7 pp [−17.8, +2.2] | −0.4 [−1.6, +1.1] | 0.96 [0.89, 1.05] | 0.97 [0.91, 1.03] |

**Reading.**
- On these pages a perfect shortlist saves no calls, tokens or time, and any effect on success is small and inside the noise.
- The reason is page size. The median page has **9 elements**, and **60% of digests already showed every element**, so the order can't change what the agent sees.
- So this pilot says ordering doesn't matter on small app pages. It does not answer whether ordering matters on large real pages, where the digest has to cut most elements.

**Decision under the Phase 0 gate.**
1. Don't spend more training effort for small-page app flows.
2. Repeat the oracle pilot on a **large-page slice**: real shops, documentation and listings with 200+ elements, where the 600-token digest drops most elements.
   - Use the v3 documentation tasks, plus new frozen pages from big sites.
   - Keep Haiku and use a second family whose CLI starts tools reliably.
3. Only if the oracle helps there do Phases 1–4 have a product case on web.
4. The desktop oracle pilot is still owed; its accessibility trees are typically larger than these demo pages.

### Large-page oracle pilot (`runs/oracle-large/`, `demo/tasks_v6.yaml`)

**Setup.**
- 24 frozen tasks on large pages (49–1,625 extracted elements, mostly 110–700):
  - webscraper.io test shop (117 laptops, names truncated);
  - books.toscrape (50-category sidebar);
  - automationexercise (dozens of identical "Add to cart" buttons);
  - pkg.go.dev package pages;
  - the Hackage package table.
- Same three orderings and tools as the small-page pilot.
- Agents: Haiku 5.5 and Codex `gpt-5.6-luna`.
  - 5.6-luna loaded the MCP tools in every run.
  - In a 4-run smoke test, `gpt-6-luna` failed to load them once, like Terra did.
- All 144 runs are valid. The oracle resolved the scripted target on every page of every path.
- Three Rosetta Code tasks were dropped because the recorder is served a Cloudflare challenge there.

**Results.** Paired by task. Bracketed ranges are task-bootstrap 95% CIs.

| pooled (48 pairs) | Δ success | Δ tool calls | input-token ratio | wall ratio |
|---|---|---|---|---|
| oracle − keyword | +8.3 pp [+2.1, +16.7] | −3.6 [−6.2, −1.5] | 0.64 [0.48, 0.84] | 0.75 [0.64, 0.87] |
| keyword − placebo | +10.4 pp [0.0, +22.9] | −14.7 [−25.2, −7.0] | 0.55 [0.37, 0.78] | 0.61 [0.46, 0.81] |

| agent | ordering | success | mean calls | median input tokens | median wall s |
|---|---|---|---|---|---|
| Haiku 5.5 | placebo / keyword / oracle | 87.5 / 87.5 / 95.8% | 19.7 / 11.2 / 8.3 | 235k / 78k / 50k | 32 / 19 / 15 |
| gpt-5.6-luna | placebo / keyword / oracle | 70.8 / 91.7 / 100% | 32.2 / 11.3 / 7.0 | 387k / 174k / 145k | 54 / 27 / 25 |

**Reading.**
- On large pages the ordering matters, for both agent families.
- A perfect shortlist over the keyword ranker cuts input tokens by about a third, takes about 4 fewer tool calls and a quarter of the wall time, and adds about 8 points of success.
- A worse ordering roughly doubles tokens and calls, and for Codex it drops success by 21 points.
- Together with the small-page null, this places the product: the grounder earns its keep on large pages (long listings, dense tables, big docs), not on small app forms.

**Decision.**
- The Phase 0 gate passes for web. The keyword-to-oracle gap is real headroom for a learned ranker.
- Proceed to Phase 1. Measure every candidate model as an arm in this harness: it must recover a meaningful share of the 0.64 token ratio.
- The desktop oracle pilot is still owed.

### Offline check: our models on the large pages (`runs/oracle-large/offline_rank.py`)
Script: replay each v6 path from its frozen copy. At each of the 43 decision points (median page 125 elements), rank the page with the task goal and history, then ask whether the scripted target is in the digest the agent would see.

| ranker | top-1 | top-5 | median rank | in observe digest (600) | in action digest (400) |
|---|---|---|---|---|---|
| placebo | 2% | 9% | 70 | 44% | 33% |
| keyword (shipped) | 42% | 51% | 4 | 74% | 72% |
| old 4M | 35% | 56% | 4 | 72% | 70% |
| Ettin-17M | 19% | 44% | 9 | 77% | 70% |

**Reading.**
- Neither trained model beats keyword matching here.
- The oracle's gain comes from the roughly 1 in 4 decision points where keyword ranking drops the target from the digest.
- Those points are goal-mode cases that need reasoning: "cheapest", "the red one", "Baudelaire", or a method on a type. Both models were trained mostly on literal instructions, and goal mode was already near random on the Mac test.

### Package v2: extractor and digest fixes (`39a7b7f`, `runs/oracle-large-v2/`)

**What changed.** Replaying the pilot logs (Astra review 2, step 1) showed the tool, not the ranker, hiding targets:
- a cookie bar made the extractor drop a link;
- 34 "Add to cart" buttons collapsed into one digest line;
- truncated names left out the full title;
- generic aria-labels replaced the visible name;
- row context dropped the item's own name.

All of these were fixed with the keyword ranker unchanged.

**Results.** Keyword arm, same 24 tasks, Haiku 5.5 and gpt-5.6-luna, 48 runs, paired against the earlier runs. Bracketed ranges are 95% CIs.

| pooled (48 pairs) | Δ success | Δ calls | input-token ratio | wall ratio |
|---|---|---|---|---|
| v2 keyword − v1 keyword | 0.0 pp [−10.4, +10.4] | −2.8 [−5.6, −0.3] | 0.71 [0.60, 0.87] | 0.80 [0.70, 0.91] |
| v2 keyword − v1 oracle | −8.3 pp [−18.8, 0.0] | +0.8 [−1.3, +3.5] | 1.10 [0.86, 1.42] | 1.07 [0.88, 1.32] |

**Reading.**
- The fixes recover most of the oracle's token and time savings: input tokens fall by 29% against v1 keyword, statistically indistinguishable from the v1 oracle.
- They do not recover its success gain: the v1 oracle is still 8 points higher.
- Caveats:
  - the fixes were found on these same tasks, so the result is optimistic;
  - the v2 runs are a later session than v1.
- The fresh held-out test set (Astra step 2) is now the gate for any further claim.
- The remaining success gap is where a learned ranker still has room.
