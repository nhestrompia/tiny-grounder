# Gate 4 diagnosis: control regression, rules misses, and oracle residual

Date: 2026-12-07. Branch: `exp/model-uniqueness`. Evidence is limited to the official scorer outcomes and the Gate-4 traces; dataset gold was not used to judge correctness or tune the fix.

## Artifacts inspected

- Preregistration/results/design: `runs/roadmap/gate4-prereg.md`, `runs/roadmap/gate4-results.md`, `runs/roadmap/answer-format.md`
- Implementation: `grounder_tool/server/answer_cues.py`, `answer_format.py`, `answer_notes.py`, `answer_units.py`, `binder.py`, `query_api.py`
- Gate-4 traces: `runs/webarena/gate4/{A1,R,RO}/logs/`
- Official scores: `runs/webarena/gate4/{A1,R,RO}/scores.jsonl`
- Dev-only oracle label structure: `runs/gate2/oracle-labels.json` (used to classify binder signals, not to tune rules)

## 1. wa-274 control regression

### Official outcomes

- A1: 3/3 pass.
- R: pass, fail, pass.
- RO: pass, fail, pass.

### Failing-versus-passing difference

The failure signature is a navigation/network race, not an answer-surface effect.

In both failing attempts the agent eventually saw a tool response whose URL was the search-results URL and immediately called `done`, but the network trace contains **no captured `catalogsearch/result` HTML request** for that attempt. Passing attempts in the same arms do contain that request.

| attempt | official | action path | terminal page evidence | network evidence |
| --- | --- | --- | --- | --- |
| R repeat 0 | pass | unsupported key operation, recovery snapshot, autocomplete click | act result has the results title | results HTML request captured |
| R repeat 1 | fail | same broad recovery path | act result has the results URL but an empty title | **no results HTML request captured** |
| R repeat 2 | pass | direct successful Enter key | act result has the results title | results HTML request captured |
| RO repeat 0 | pass | stale ref, successful retry | act result has the results title | results HTML request captured |
| RO repeat 1 | fail | stale ref, retry, immediate done | act result has the results URL but no settled results title | **no results HTML request captured** |
| RO repeat 2 | pass | recovery from an unsupported input operation, successful Enter key | act result has the results title | results HTML request captured |

Representative traces:

- R pass: `runs/webarena/gate4/R/logs/codex-gpt-5.6-luna__grounder__wa-274__0__20261207T055950Z92639161.agent.jsonl` and `.net.jsonl`
- R fail: `runs/webarena/gate4/R/logs/codex-gpt-5.6-luna__grounder__wa-274__1__20261207T060048Za4f8f912.agent.jsonl` and `.net.jsonl`
- RO pass: `runs/webarena/gate4/RO/logs/codex-gpt-5.6-luna__grounder__wa-274__0__20261207T060022Z6808be10.agent.jsonl` and `.net.jsonl`
- RO fail: `runs/webarena/gate4/RO/logs/codex-gpt-5.6-luna__grounder__wa-274__1__20261207T060121Z890bdb99.agent.jsonl` and `.net.jsonl`

The official evaluator consumes the answer plus the recorded network trace (`tools/webarena.py`); therefore “URL text in an act response” is not equivalent to a captured completed navigation.

### Were answer-format hints, done notes, or binder output involved?

No.

- None of the nine wa-274 attempts called `read_rows`.
- `answer_format` is attached only to collection reads, so no answer-format hint was present.
- The terminal answer had `retrieved_data: null`; no `answer_format_notes` were emitted.
- No collection binding was produced in RO because there was no collection read.
- Thus there was no preferred form, extra field, required-column list, coverage signal, or done note that could have misled the agent.

The variance came from action naming/recovery and navigation settling: unsupported `keypress`/`input` variants, stale refs while the autocomplete DOM refreshed, and whether the agent waited long enough for the results HTML request to complete. This is a tool/agent navigation race. It is not evidence of harm from the rules or binder surface.

## 2. Rules misses on wa-146 and wa-386

### wa-146: dimensions with units

Official outcomes: A1 0/3, R 0/3, RO 3/3.

#### R attempts

All three R attempts found the correct order-item evidence and answered the correct two numeric dimension values, but submitted them without units. The official scorer failed all three.

For each R attempt:

1. `answer_format` was present on the final `Items Ordered` read.
2. The global cue included `unit_required`.
3. The relevant column was `product-name`, because the dimension evidence is embedded in the product string; the separate size/option columns did not carry the usable dimension pair.
4. The column advertised `preferred_form: "dimension.preferred"`.
5. The target row's example contained a structured `dimension` object whose preferred width/height forms carried the source unit.
6. The agent nevertheless submitted unitless numeric width/height values. The action sequence gives no evidence that the agent used the nested preferred metadata before answering.
7. The `done` note fired in all three attempts with `kind: "missing_unit"`.

Representative traces:

- `runs/webarena/gate4/R/logs/codex-gpt-5.6-luna__grounder__wa-146__0__20261207T051308Z64354d56.agent.jsonl`
- `runs/webarena/gate4/R/logs/codex-gpt-5.6-luna__grounder__wa-146__1__20261207T051452Zd89fe2a8.agent.jsonl`
- `runs/webarena/gate4/R/logs/codex-gpt-5.6-luna__grounder__wa-146__2__20261207T051910Z69e86e0c.agent.jsonl`

Important evidence about the terminal notes: in R repeat 1 the agent's final chat message used the unit-bearing forms after receiving the notes, but the scored answer remained the first `done` payload without units. The benchmark instruction says to call `done` exactly once, so a note first revealed in the `done` acknowledgement is not a reliable correction surface even when the model notices it.

The hints were not wrong. The defect was presentation/actionability:

- the compact form metadata appeared after the rows and other metadata;
- the preferred dimension was nested inside type-specific example metadata rather than exposed as a direct preferred value;
- the only explicit correction signal arrived at terminal time, when the harness contract made it effectively too late.

The metadata was not as deeply buried as in wa-386 (it began roughly halfway through a small read response), but it was still behind the raw rows the agent had already parsed.

#### RO comparison

In every RO attempt the oracle binding on the final item read:

- marked exactly one item row as included;
- exposed width and height fields with exact and normalized unit-bearing forms;
- stated an output shape requiring unit-bearing width/height values;
- marked population coverage sufficient.

R had already selected the correct row, so row selection was not the difference. Coverage was also not the difference: the small item collection was complete in both arms. The decisive difference was normalized field exposure plus explicit output-shape/assembly guidance. `required_columns` was not the main effect for this task.

### wa-386: rating percent versus raw scale

Official outcomes: A1 0/3, R 0/3, RO 1/3.

#### R attempts

- R repeat 0 read only the home-page showcase before searching; that read had no rating column. After the search the agent answered in raw-scale form without a rating-bearing `read_rows` call.
- R repeat 1 made no rating-bearing collection read at all before answering in raw-scale form.
- R repeat 2 did read the search-results collection with the rating column. `answer_format` was present and exposed the exact displayed percent form plus both raw-scale and percent numeric forms. It did **not** state a preferred rating form because neither the goal nor schema contains a percent/raw-scale cue. The agent answered the raw-scale form; the trace shows use of the row value, not use of the trailing compact forms metadata.

The repeat-2 response was the clearest surface defect: the read returned hundreds of rows in a partial traversal, and `answer_format` began only near the end of a very large serialized payload (after the row payload), effectively burying the forms. The measured pre-fix positions were approximately character 165k of 169k. No done note fired because the cue detector correctly had no rating preference to enforce.

This under-specification is intentional in the design: `runs/roadmap/answer-format.md` says percent cues present only in evaluator gold are invisible. The rules must not infer a hidden evaluator normalization merely because this task's official scorer prefers one form.

#### RO comparison

The only RO success was repeat 0. In that attempt the agent read only the visible search-results page, and the oracle binding:

- marked the requested product row as included;
- exposed the rating field with exact raw/scale/percent structure and a normalized percent value;
- explicitly stated the output shape as a percent integer rather than the raw scale;
- reported the partial population sufficient because the expected cardinality had been observed.

The successful agent then answered the percent form. In RO repeats 1 and 2 the agent searched but never made a binding-bearing read of the search-results collection, so the oracle had no effect and the attempts failed in the same raw-scale mode as R.

The difference in the one success was therefore normalized fields plus explicit output shape. It was not primarily row selection: R repeat 2 also had the requested row at the front of the search results. It was not `required_columns`: the agent had already requested the rating column before seeing the binding. Coverage/sufficiency was a supporting confidence signal, not the decisive form information.

## 3. Classification of the oracle's remaining advantage over R

| family | official mean R → RO | dominant advantage | evidence | secondary effects |
| --- | ---: | --- | --- | --- |
| reviews | 92% → 92% | none in aggregate | wa-21 improved with oracle row inclusion and complete-population sufficiency, while one wa-26 RO attempt regressed without a binder-bearing read; these cancel | exact author strings are already largely handled by the exact-string rules; aspect inclusion remains the learned-model-shaped part |
| catalog | 0% → 58% | row selection plus coverage/sufficiency | R repeatedly assembled wrong cardinalities or product-boundary sets even after large traversals. RO successes used include/exclude verdicts and expected-cardinality sufficiency, sometimes with incomplete extraction | full-title answer assembly remains a secondary failure: some RO attempts with sufficient bindings still altered whitespace or dropped a trailing character while copying long names |
| order variants | 56% → 100% | output form and answer assembly | wa-146 row selection was already correct in R; unit normalization was decisive. wa-148's remaining R failure omitted the configured-option column from the final read, while the oracle exposed the exact configured field | required-column/field sufficiency helps when agents under-request columns; semantic order-row selection is comparatively small |
| rating | 0% → 33% | output form | the only conversion occurred when oracle output shape/normalized fields explicitly chose the percent form; R had the right row but no legitimate visible cue to choose percent | coverage sufficiency only supported stopping; the hidden normalization is not knowable to generic rules |

### Interpretation

The oracle residual is not one phenomenon.

- **Catalog** is real binder/model work: product-type inclusion/exclusion and population sufficiency.
- **wa-146** is deterministic output form made ineffective by presentation; it is rule-fixable.
- **wa-386** is an under-specified output normalization. The oracle knows the evaluator-preferred form only because its dev labels encode it. Generic rules must not learn that from gold.
- **Long exact catalog titles** are answer assembly/copy fidelity. They are not row meaning, but they also are not fully solved merely by exposing a binding.

## 4. Generic rules-surface fix implemented

Two generic presentation defects were fixed. No task ids, product names, benchmark answers, or gold values were added.

1. **Evidence metadata now precedes row bulk.** `binding` and `answer_format` are ordered before `rows` in serialized query responses, while row order and row values are unchanged. This addresses the observed large-payload burial without changing the binder's evidence-only contract.
2. **Deterministic preferred forms are promoted within each evidence example.** When a dimension, rating, quantity, or date cell already has a deterministic preferred form, the same form is also available as that example's top-level `preferred` value. This is duplication of existing evidence metadata, not row selection, answer invention, rewriting, or rejection. No preference is created when cues are absent; in particular, wa-386 still has no preferred rating form.

Changed files:

- `grounder_tool/server/query_api.py`
- `grounder_tool/server/answer_format.py`
- `tests/test_answer_format.py`
- `runs/roadmap/answer-format.md`

The binder implementation and its evidence-only contract were not changed.

### Unit tests

Targeted run before the full suite:

```text
uv run pytest -q tests/test_answer_format.py tests/test_gate2_binder.py tests/test_server_query_traversal.py
62 passed in 30.67s
```

Full suite after the fix:

```text
uv run pytest -q
1392 passed, 4 skipped in 431.60s (0:07:11)
```

The count is one higher than the pre-fix 1391-test baseline because this change adds one serialization-order regression test.

New coverage asserts that:

- dimension and rating preferred forms are visible at the evidence-example top level;
- `answer_format` precedes `rows` in both dictionary order and serialized response order;
- existing row payloads remain unchanged;
- no-cue cells still have no preference.

### Scripted live checks

The local WebArena state was clean (`uv run --extra demo python -m tools.webarena_smoke16 ensure-state`). A scripted non-agent check wrote `runs/tool-v2/gate4-answer-format-live.json` (ignored artifact).

Results:

- wa-146 order page: `answer_format` now starts before the rows (position 424 versus 3608 in the serialized response); the dimension-bearing example exposes a direct unit-bearing `preferred` object; raw rows still contain the source text.
- wa-386 search-results page: even with 100 returned rows, `answer_format` starts before the rows (position 1116 versus 3479); raw rows still carry typed rating values; the rating examples expose exact percent text plus raw-scale and percent forms, with **no preferred form** because the task/schema has no cue.
- wa-274 home/navigation path: no collection read is involved; a null navigate answer produces no answer-format notes.

## 5. Recommended model scope

Recommended scope: **row selection plus evidence sufficiency, not output form**.

Concretely, the learned binder should focus on:

- row inclusion/exclusion;
- aspect and product-type boundaries;
- required evidence columns;
- population cardinality/sufficiency and when partial extraction is enough.

Keep output form deterministic where the goal/schema states it. The wa-146 failure was a presentation defect in those rules, not evidence that units need a learned model. Exact-source string copying should also remain rules/evidence assembly, though the catalog traces show copying fidelity is still an agent weakness.

Do not expand the learned model to hidden rating normalization as a primary objective. wa-386 supplies no visible percent cue; using oracle-derived output shape as the justification would bake evaluator preference into the model rather than learn a general evidence-binding capability. If benchmark policy explicitly accepts learning output conventions from training tasks, that can be a separate experiment, but it is outside the preregistered “output form stays with rules” split.

## 6. Is a preregistered control rerun needed?

Yes.

The wa-274 failures were not caused by rules or binder output, so the patch is not expected to change that failure mode. Nevertheless, the rules surface has changed, and the preregistered harm guard was triggered. A fresh preregistered control run is therefore required before shipping or training decisions. It should be interpreted as a measurement of navigation race variance as well as surface harm, not assumed a priori to be a rules regression.

A control-only rerun is enough for the harm guard, but not enough to revise the Gate-4 decomposition. If the post-fix R arm is used for the model-scope decision, the positive tasks also need a rerun under the same preregistered protocol; otherwise R − A1 and RO − R still describe the pre-fix surface.

## 7. Bottom line

- The control regression is a false positive for “rules/binder surface harm”: it is a premature-done/navigation-capture race with no answer surface involved.
- wa-146 was rule-targeted correctly but the useful form was nested, late, and only explicitly corrected at terminal time. The implemented generic surface fix addresses that.
- wa-386 exposes both large-payload burial and an intentional boundary: no visible cue means no legitimate deterministic percent preference.
- Oracle residual is dominated by catalog row selection/coverage sufficiency, with output assembly as a secondary effect. Train for row/evidence binding, not hidden answer normalization.
