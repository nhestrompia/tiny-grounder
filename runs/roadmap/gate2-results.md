# Gate 2 results: schema/evidence binder oracle (primary contrast A1 vs A3)

Date: 2026-12-06. Agent: claude-haiku-5-5. 18 dev tasks × 3 repeats × 2 arms = 108 attempts, arms interleaved per task/repeat, state reset before every attempt (see `gate2-prereg.md`, amendments 1–2). Official WebArena-verified scorer. No rate-limit or MCP failures after amendment 2.

## Primary outcome

| set | A1 (context, no binder) | A3 (context + oracle) | Δ |
|---|---:|---:|---:|
| positive/decisive, task-level mean | 44.4% | 66.7% | **+22.2 pts** |
| positive, pooled runs | 16/36 | 24/36 | +8 runs |
| negative + unlabeled controls, task-level mean | 66.7% | 72.2% | +5.6 pts (no harm) |

| family | A1 | A3 |
|---|---:|---:|
| reviews (wa-21/23/25/26) | 75% | 92% |
| catalog (wa-279/280/281/282) | 25% | 25% |
| order variants (wa-146/148/149) | 44% | 89% |
| rating normalization (wa-386) | 0% | 67% |

Per task (wins out of 3, A1 → A3): wa-21 0→2, wa-146 0→3, wa-148 1→2, wa-386 0→2, wa-24 1→2; all others unchanged (wa-23/25/26/281/149 3→3; wa-279/280/282 0→0; wa-22 2→2; wa-147 0→0; controls wa-274/231/298 3→3).

Cost: positive tasks 150k → 154k input tokens and 8.7 → 8.5 calls per attempt; controls 217k → 238k tokens (+10%) and 12.0 → 13.3 calls.

## Decision under the preregistered rules

- Rule 1 (≥ +25 pts on positive tasks): **not met** (+22.2).
- Rule 2 (gain in ≥ 2 families): met (reviews, order variants, rating).
- Rule 3 (≤ 5 pts control harm): met (controls +5.6).
- Rule 4 (≤ 25% control overhead): met (+10% tokens).
- Stop rules (< +10 pts, or > 10 pts harm / negative-task hallucination): not triggered; `wa-22`/`wa-24` did not regress.

**Verdict: inconclusive (10–25 pt band).** Per the preregistration: inspect traces and repair plumbing before at most one preregistered follow-up.

## Trace inspection so far

- The oracle fired in every catalog A3 attempt (multiple `oracle_labels`, `product_type_boundary`, `requested_product_type` verdicts) yet catalog tasks wa-279/280/282 failed in both arms. Perfect row marking did not convert them; the limit is elsewhere (population size vs the binder's bounded row batch, incomplete coverage on wa-279, or answer assembly over many rows). This needs diagnosis before any follow-up.
- Outside catalog, the oracle effect is large where binding was the diagnosed residual: order variants +45 pts, rating +67 pts, reviews +17 pts (ceiling-limited: three review tasks were already 3/3).

## Final: preregistered follow-up (gate2-followup-prereg.md)

36 attempts (wa-150, wa-387, wa-388 + controls wa-275, wa-233, wa-300; A1 vs A3 ×3), binder row batching fixed.

| set | A1 | A3 | Δ |
|---|---:|---:|---:|
| positive task-level mean | 88.9% | 100% | +11.1 pts |
| family 155 (wa-150) | 100% | 100% | 0 |
| family 1356 (wa-387/388) | 83.3% | 100% | +16.7 |
| controls | 100% | 100% | 0 |
| positive input tokens / calls per attempt | 387k / 17.0 | 302k / 14.6 | −22% / −14% |
| control input tokens / calls per attempt | 84k / 5.1 | 72k / 5.0 | −14% / −2% |

Decision: not "train" (Δ < 25 pts; family 155 Δ = 0), not "stop" (Δ ≥ 10 pts). **Gate 2 closes as inconclusive**, as preregistered; no further oracle measurement under this gate.

Interpretation limits (not used to change the verdict): the follow-up was ceiling-limited (A1 already 8/9 on positives), so it had little room to show success gains; token savings were consistent. Gate 2's own large effects were where Haiku was weak (order variants +45, rating +67 pts). Any further claim needs a new, separately preregistered question.
