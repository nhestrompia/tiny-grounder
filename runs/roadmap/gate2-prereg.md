# Gate 2 preregistration: schema/evidence binder oracle

Date: 2026-12-06. Status: registered before any Gate-2 agent run. This document covers oracle measurement only; it does not authorize training a binder.

## Question

When extraction and population coverage are already correct, does perfect schema/evidence binding causally improve official task success enough to justify training the small in-tool binder?

The oracle is evidence-only. It marks rows as included/excluded, exposes exact and normalized field values already present in rows, states whether population coverage is sufficient, and abstains when labels do not apply. It never emits the final answer.

## Arms

All arms use `grounder-mcp`, the `small` profile, the same teacher task file, the same reset procedure, the same agent/model, and the same max-call and timeout limits.

1. **A0-off-none**: `--goal-context off --grounder-binder none`
2. **A1-on-none**: `--goal-context on --grounder-binder none`
3. **A2-off-oracle**: `--goal-context off --grounder-binder oracle:runs/gate2/oracle-labels.json`
4. **A3-on-oracle**: `--goal-context on --grounder-binder oracle:runs/gate2/oracle-labels.json`

A1 is the feature-cost baseline for A3. A0 separates the cost/benefit of merely exposing/seeding context. A2 tests whether unseeded per-call subgoals accidentally activate the oracle and whether the oracle is harmless without session context.

## Task set

All tasks are WebArena-verified **dev** tasks already present in `runs/webarena/teacher/tasks.yaml`; their families are disjoint from the local eval set. No TEST split artifact may be inspected or used.

### Positive/decisive labeled tasks

- Review aspect/paraphrase binding: `wa-21`, `wa-23`, `wa-25`, `wa-26`
- Catalog product-boundary and population binding: `wa-279`, `wa-280`, `wa-281`, `wa-282`
- Order variant binding / output normalization: `wa-146`, `wa-148`, `wa-149`
- Rating output normalization: `wa-386`

### Negative or abstention labeled tasks

- Review negative controls: `wa-22`, `wa-24` (gold is `NOT_FOUND_ERROR`; oracle should not manufacture rows)
- Ambiguous order referent: `wa-147` (oracle intentionally abstains because Round-6 traces showed benchmark referent ambiguity)

### Unlabeled harm controls

- `wa-274` (simple search navigation)
- `wa-231` (most recent cancelled order number)
- `wa-298` (most recent completed order details navigation)

The unlabeled controls detect harm from the extra context tool, prompt/schema surface, response fields, or irrelevant binder output. They are not expected to improve.

## Repetitions and execution

- 3 repeats per task per arm.
- Run order must interleave or randomize arms within a task where practical, rather than running all repeats of one arm first, to reduce time/rate-limit confounding.
- Reset local WebArena state before every attempt with `uv run --extra demo python -m tools.webarena_smoke16 ensure-state`.
- Archive and retry attempts whose own agent events show provider rate limiting, using the existing teacher runner rule. Do not score infrastructure failures as model failures.
- No agent CLI run has been performed for this gate at the time of registration.

## Primary metric

Official WebArena-verified score produced by:

```bash
uv run --extra demo python -m tools.webarena score <run-output-dir>
```

A repeat is successful only when its official score is `1.0`.

Primary contrast: **A3 minus A1** pooled over the positive/decisive tasks. Report both run-level pooled success and task-level mean success (each task weighted equally); the task-level mean is primary because sibling families contribute different numbers of tasks.

## Secondary metrics

- Input tokens and total tokens reported by the agent CLI.
- Number of MCP calls and wall time.
- Tool error count, dead ends, and `done` schema validation failures.
- Binding-surface overhead on A1/A3 control tasks.
- Negative-task correctness (`NOT_FOUND_ERROR` on `wa-22`/`wa-24`) and abstention behavior on `wa-147`.
- Coverage sufficiency surfaced by the oracle versus the agent's final answer behavior.

## Decision thresholds

**Train the binder model** if all are true:

1. A3 improves task-level mean official success over A1 by at least **25 percentage points** on positive/decisive tasks.
2. The improvement is present in at least two independent families among reviews, catalog population, order variants, and rating normalization.
3. A3 does not reduce task-level mean success by more than **5 percentage points** on the combined negative/abstention/unlabeled control set relative to A1.
4. Token/call overhead does not rise by more than **25%** on controls, or any larger overhead is clearly offset by the primary gain.

**Stop / do not train** if either is true:

1. A3 improves positive/decisive success by less than **10 percentage points** over A1.
2. A3 causes more than **10 percentage points** harm on the control set or causes systematic negative-task hallucination.

**Inconclusive / redesign** if the gain is 10–25 points, if families conflict, or if rate limiting/reset failures affect more than 10% of scheduled attempts. In that case inspect traces, repair plumbing, and only then consider one preregistered follow-up measurement.

## Interpretation constraints

- Oracle labels are dev-only, gold-derived evidence kept under gitignored `runs/`; they must never be committed.
- Labels document the source row keys used by the current extractor. A later trained binder must be trained only after freezing a disjoint training family set.
- A later trained binder must be evaluated on different families from the families supplying its training labels. This gate's oracle tasks may motivate model design but must not be reused as the sole validation set for a trained binder.
- Oracle success is an upper bound on value, not evidence that the learned model will reach the same success.

## Amendment 1 (2026-12-06, before any Gate-2 agent run)

- Execution order: run the primary contrast first — **A1 vs A3**, 18 tasks × 3 repeats × 2 arms = 108 attempts — via `runs/webarena/gate2/run.sh`, interleaving arms within each task/repeat and alternating which arm goes first. A0 and A2 are deferred; they are secondary diagnostics and the decision rule uses only A3 − A1. They will be run only if the primary result is inconclusive or shows harm.
- Harness correction: `runs/webarena/teacher/run.sh` now runs one repeat index per invocation (`REPEAT=0|1|2`) so every attempt gets its own state reset; the original `--repeats 3` path would have run repeats 2 and 3 without a reset.
- Thresholds, tasks, metrics and interpretation constraints are unchanged.

## Amendment 2 (2026-12-06, infrastructure fix during the first minutes of execution)

- The first four A3 attempts (wa-21 ×3, wa-23 ×1) never started the MCP server: the oracle labels path was relative and the agent CLI launches the server from a temporary directory. They made 0 tool calls (`mcp_ready: false`) and are infrastructure failures, archived under `runs/webarena/gate2/A3/infra-failed/` and not scored, per the execution rules above. cli_bench now resolves the labels path to an absolute path, and the driver aborts on any attempt whose server never became ready.
- The four A1 attempts already completed are valid and kept. Design, tasks, thresholds unchanged.
