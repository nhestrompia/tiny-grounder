# Gate 4 preregistration: how much of the binder gain do deterministic rules capture?

Date: 2026-12-07. Status: registered before any Gate-4 agent run.

## Question

Gate 3 (Luna-low) showed +33 pts from a perfect evidence binder. Part of that gain is output form (units, percent vs
raw scale, exact source strings), which the deterministic answer-format rules (`runs/roadmap/answer-format.md`) target;
the rest is semantic row selection, the learned model's intended job. Gate 4 decomposes the gain so the model is trained
only for what rules cannot do.

## Setup

- Agent: `codex:gpt-5.6-luna`, reasoning effort `low` (same as Gate 3).
- Current tool (after the token, latency, hard-task and population-budget changes; full suite 1391 passed).
- Arms (all with goal context on): **A1** no rules, no binder; **R** answer-format rules on; **RO** rules + oracle binder.
- Tasks: the 12 Gate-2/3 positive tasks (wa-21, wa-23, wa-25, wa-26, wa-279, wa-280, wa-281, wa-282, wa-146, wa-148,
  wa-149, wa-386) plus the 3 unlabeled controls (wa-274, wa-231, wa-298). Same-task reuse is deliberate: this gate
  decomposes an effect already measured on these tasks; it is not a generalisation test. The rules were designed from
  failure analyses that included wa-146/wa-148/wa-386, so R's gain on those is in-sample for the rules.
- 3 repeats per task per arm = 135 attempts; arm order rotated each repeat; state reset before every attempt; run in
  task chunks (2-hour job limit) with `runs/webarena/gate2/run.sh`, `ARMS_LIST="A1 R RO"`, `OUT_ROOT=runs/webarena/gate4`.
- Infrastructure failures (server never ready, provider rate limits) are archived and rerun, never scored.

## Metrics

Task-level mean official success on the 12 positive tasks per arm; per-family means (reviews, catalog, order variants,
rating); control success; input tokens and calls.

- Rules gain: R − A1. Model headroom: RO − R. Share captured by rules: (R − A1) / (RO − A1).

## Decision (scope of the learned model)

- If **RO − R ≥ +15 pts** on positives with a gain in ≥ 2 families: train the learned binder, scoped to row selection
  (inclusion/exclusion, aspect and product-type boundaries); output form stays with rules.
- If **RO − R < +8 pts**: rules capture most of the value; do not train the binder now; ship the rules and move model
  effort to the next candidate (desktop structure recovery).
- In between: train only if the residual concentrates in a family where rules clearly cannot help (e.g. review aspect
  or catalog boundaries), otherwise defer.
- Harm guard: if R or RO reduce control success by more than 5 pts vs A1, the rules/binder surface must be fixed before
  any shipping or training decision.

## Amendment 1 (2026-12-07, after the first Gate-4 run, before Gate 4b)

The first run triggered the harm guard (controls 100% → 88.9% in R and RO; one wa-274 failure each). Diagnosis
(`gate4-diagnosis.md`): the control failures did not involve any read/rules/binder surface (navigation-settle and
premature-done variance), and the rules underperformed partly because their output was serialized after large row
payloads. Fix `1f8eb85` moves coverage/binding/answer_format ahead of rows and exposes direct preferred forms; it changes
responses in all arms (coverage ordering affects A1 too).

**Gate 4b:** rerun all three arms (A1, R, RO) on the same 15 tasks × 3 repeats = 135 attempts with the post-fix tool,
`OUT_ROOT=runs/webarena/gate4b`, same agent, driver, chunking and infrastructure rules. The decision rules above apply
to Gate 4b unchanged and Gate 4b is final for this gate; the first Gate-4 run is kept as a recorded pre-fix result.
