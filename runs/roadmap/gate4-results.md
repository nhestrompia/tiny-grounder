# Gate 4 results: rules vs learned-binder headroom (Luna-low)

Date: 2026-12-07. 15 tasks × 3 arms × 3 repeats = 135 attempts (one wa-298 A1 attempt had its MCP server never
connect in the Codex session; archived per the infrastructure rule and rerun). Arms: A1 context only; R + answer-format
rules; RO + rules + oracle binder.

| | A1 | R | RO |
|---|---:|---:|---:|
| positive task-level mean | 38.9% | 44.4% | 77.8% |
| controls | 100% | 88.9% | 88.9% |
| positive input tokens / calls per attempt | 291k / 10.6 | 294k / 10.5 | 273k / 9.9 |

| family | A1 | R | RO |
|---|---:|---:|---:|
| reviews | 75 | 92 | 92 |
| catalog | 0 | 0 | 58 |
| order variants | 56 | 56 | 100 |
| rating | 0 | 0 | 33 |

Decomposition: rules gain R − A1 = **+5.6 pts** (wa-21 only); model headroom RO − R = **+33.3 pts** (catalog, order
variants, rating); rules capture ~14% of the oracle gain. Notably the rules did **not** fix the output-form tasks they
targeted (wa-146 0/3 → 0/3, wa-386 0/3 → 0/3), while the oracle did (3/3, 1/3).

## Decision under the preregistered rules

- Headroom rule: RO − R = +33.3 ≥ 15 with gains in 3 families → would indicate "train the learned binder".
- **Harm guard triggered:** R and RO controls 88.9% vs A1 100% (−11.1 pts > 5; one wa-274 failure out of 9 in each
  arm). Per the preregistration, the rules/binder surface must be fixed before any shipping or training decision.

**Verdict: headroom confirmed, decision on hold until the control regression on wa-274 is explained/fixed.** Also open:
why the answer-format rules did not convert wa-146/wa-386, which affects whether output form belongs to the rules or to
the learned model's scope.

## Gate 4b (final, post-fix rerun per amendment 1)

135 attempts, no rate-limit, MCP or reset failures. Tool includes `1f8eb85` (evidence surfaces before rows).

| | A1 | R | RO |
|---|---:|---:|---:|
| positive task-level mean | 38.9% | 50.0% | 72.2% |
| controls | 88.9% | 100% | 88.9% |
| positive input tokens / calls | 289k / 10.8 | 311k / 11.4 | 286k / 10.1 |

| family | A1 | R | RO | RO − R |
|---|---:|---:|---:|---:|
| catalog | 0 | 0 | 67 | **+67** |
| order variants | 56 | 89 | 100 | +11 |
| reviews | 75 | 83 | 75 | −8 |
| rating | 0 | 0 | 0 | 0 |

Rules gain R − A1 = **+11.1** (order variants 56 → 89; wa-146 0 → 2/3 after the serialization fix). Model headroom
RO − R = **+22.2**, with gains in catalog and order variants. Harm guard: R controls 100%, RO 88.9% = A1 → no harm.

**Verdict (final): train the learned binder, scoped to row selection and evidence sufficiency (catalog-style
inclusion/exclusion, product-type boundaries, population completeness). Output form stays with the deterministic
rules, which now deliver the order-variant gains.** Open items: oracle reviews regression (wa-26 3 → 1/3 in RO) must be
explained before review-aspect labels enter training; rating (wa-386) depends on a hidden scorer normalization and is out
of scope for both rules and model.
