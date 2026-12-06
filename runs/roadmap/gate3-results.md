# Gate 3 results: binder oracle with Luna (low effort)

Date: 2026-12-07. Agent `codex:gpt-5.6-luna`, reasoning effort `low`. 18 Gate-2 tasks × 3 repeats × A1/A3 = 108
attempts, arms interleaved, state reset per attempt, run in three task chunks (2-hour job limit) with the resumable
driver. No rate-limit, MCP-not-ready or reset failures. Current tool includes the post-Gate-2 binder row-batching fix.

## Validity check

Luna-low A1 positive task-level mean 41.7% < Haiku Gate-2 A1 44.4%: counts as (slightly) weaker-agent evidence.

## Outcome

| set | A1 | A3 | Δ |
|---|---:|---:|---:|
| positive task-level mean | 41.7% | 75.0% | **+33.3 pts** |
| negatives + unlabeled controls | 66.7% | 66.7% | 0 |
| positive input tokens / calls per attempt | 391k / 10.9 | 373k / 11.0 | −5% / +1% |
| control input tokens / calls per attempt | 266k / 18.0 | 273k / 13.7 | +3% / −24% |

| family | A1 | A3 |
|---|---:|---:|
| reviews | 75% | 92% |
| catalog | 0% | 42% |
| order variants | 67% | 100% |
| rating | 0% | 67% |

Per task (wins of 3, A1 → A3): wa-21 1→2, wa-25 2→3, wa-280 0→3, wa-281 0→1, wa-282 0→1, wa-146 0→3, wa-386 0→2,
wa-22 0→1, wa-24 3→2; unchanged: wa-23, wa-26, wa-148, wa-149 (3/3), wa-279, wa-147 (0/3), controls wa-274, wa-231,
wa-298 (3/3).

## Decision under the preregistered rules

All "train" conditions hold: Δ = +33.3 ≥ 25; gains in all four families; control harm 0 ≤ 5; control overhead +3%
tokens, −24% calls. No stop rule triggered (wa-22/wa-24 net unchanged, no systematic hallucinated rows).
**Verdict: train the binder model.**

## Scope implications

Gate 3 reuses Gate-2 tasks (same-task, different-agent replication), so it does not show generalisation to new tasks;
a trained binder must be evaluated on held-out families/sites. Part of the oracle gain is output form (units, percent,
exact strings), which deterministic answer-format rules may capture; Gate 4 (A1 / rules / rules + oracle) will measure
how much of the gain remains for the learned row-selection model, which sets the model's training scope.
