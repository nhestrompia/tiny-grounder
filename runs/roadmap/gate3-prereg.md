# Gate 3 preregistration: binder oracle with a weaker, cheaper agent

Date: 2026-12-06. Status: registered before any Gate-3 agent run.

## Question

Gate 2 (Haiku) was inconclusive: the oracle binder helped most where the agent struggled (order variants +45 pts,
rating +67 pts) and little where the agent was already strong. The product targets existing agents, including cheaper
ones. Gate 3 asks: **with a weaker, cheaper agent configuration, does perfect schema/evidence binding raise official
success enough to justify training the small in-tool binder?**

## Agent

`codex:gpt-5.6-luna` with reasoning effort `low` (cli_bench `--effort low`, i.e. Codex `model_reasoning_effort="low"`).
It is a realistic cheap configuration and was weaker than Haiku on the hardest teacher tasks (Luna at default effort
won 5/26 of the tasks Haiku had failed). Whether it is actually weaker here is measured, not assumed (see validity check).

## Arms, tasks, execution

- Arms: **A1** (goal context on, no binder) and **A3** (goal context on, oracle binder), exactly as Gate 2, using the
  current tool (including the post-Gate-2 binder row-batching fix).
- Tasks: the same 18 Gate-2 dev tasks — positives wa-21, wa-23, wa-25, wa-26 (reviews), wa-279, wa-280, wa-281, wa-282
  (catalog), wa-146, wa-148, wa-149 (order variants), wa-386 (rating); negatives/abstention wa-22, wa-24, wa-147;
  unlabeled controls wa-274, wa-231, wa-298. Reusing them is deliberate: the question is the agent, not the tasks, and
  this keeps Gate 2 (Haiku) and Gate 3 directly comparable. Labels: `runs/gate2/oracle-labels.json` (unchanged).
- 3 repeats per task per arm (108 attempts), arms interleaved per task/repeat with alternating order, state reset before
  every attempt, MCP-ready guard, narrow rate-limit archive/retry — `runs/webarena/gate2/run.sh` with
  `OUT_ROOT=runs/webarena/gate3 AGENT=codex:gpt-5.6-luna EFFORT=low`.
- Infrastructure failures (server never ready, provider rate limit) are archived and rerun, never scored.

## Metrics

Primary: A3 − A1 task-level mean official success (each task weighted equally) on the 12 positive tasks.
Secondary: per-family deltas; negative/abstention and control success; input tokens, calls, wall time; whether the
agent used included rows / normalized fields (trace check).

## Validity check (reported first)

Gate 3 answers the "weaker agent" question only if Luna-low's A1 positive task-level mean is below Haiku's Gate-2 A1
value (44.4%). If it is not, the result is still recorded, but labelled as "a different agent of similar strength",
not as evidence about weaker agents.

## Decision thresholds (same as Gate 2)

**Train the binder model** if all hold: A3 − A1 ≥ **+25 pts** on positives; gain present (family delta > 0) in ≥ 2 of
reviews / catalog / order variants / rating; control-set (negatives + unlabeled) harm ≤ **5 pts**; control token and
call overhead ≤ 25% or clearly offset by the gain.

**Stop** if A3 − A1 < **+10 pts**, or control harm > **10 pts**, or systematic hallucinated rows on wa-22/wa-24.

**Otherwise inconclusive.** Combined with Gate 2's inconclusive result, an inconclusive Gate 3 means the binder is not
trained now; model effort moves to the next candidate (desktop structure recovery) unless a new question is registered.

## Interpretation constraints

Oracle success is an upper bound. A trained binder must be trained on families disjoint from its evaluation families
and evaluated by swapping it into the binder slot against A1 on held-out families/sites.
