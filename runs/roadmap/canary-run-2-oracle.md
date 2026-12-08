# Canary run 2: Web relevance oracle

Date: 2026-12-08. Base: `5e6f744`. **Kill gate 1: FAIL.** On 12 valid pairs, the baseline
passed 12 tasks and the oracle passed 8. All four losses came from GPT oracle `done` calls.

## Matcher coverage

| Task | At start | At start or on later views | Missing target |
|---|---:|---:|---|
| `wa-25` | 1/5 | 5/5 | None |
| `wa-43` | 1/7 | 7/7 | None |
| `wa-204` | 1/11 | 11/11 | None |
| `wa-269` | 1/5 | 4/5 | `requested-price` |
| `wa-238` | 1/7 | 7/7 | None |
| Total | 5/35 | 34/35 | 1 |

The [read-only coverage check](../../tools/canary_oracle.py) initially missed the admin submenu links and
the order detail rows. It took snapshots before the controls and rows were ready. The check now waits
for the submenu link to be actionable without clicking it. It also waits for a visible order grid header
and an order detail row before capture. No matcher definitions or arm behavior changed.

On `wa-269`, the storefront exposed price facets, but none of their URLs had the exact requested range.
The coverage check kept the exact matcher instead of treating a different price range as a match.

## Method

- Each model-task pair ran `tiny-grounder` first and `tiny-grounder-oracle` second. Only one attempt ran
  at a time. Both arms used the same code, prompt, `small` profile, verifier, and isolated Devin CLI.
- Devin CLI `3000.14.30821` ran the same three models as [run 1](canary-run-1.md). The timeout was
  360 seconds and the MCP call limit was 60 per attempt. Both are the run 1 defaults.
- The oracle flag was the only tool configuration difference. The run did not apply the `done` fix.
  It used headless Playwright Chromium and the existing storefront and admin containers.
- A pair contributes to comparisons only if both attempts are valid. A denied or unregistered
  tool call makes the attempt `INVALID` even if the terminal receipt would otherwise pass.
- Per-success costs sum across all retained attempts, including failures, and divide by verified successes.
  Non-cached input equals total prompt input minus cached input. Model Context Protocol (MCP) bytes
  count the UTF-8 content of the CLI export's MCP observations, including discovery but not system
  prompts or built-in tool responses. Server MCP calls exclude discovery. CLI calls include it.
- Wall time covers the arm invocation, not task setup or teardown. The pooled row uses pooled
  totals and successes, not an average of model ratios.
- The fixed arm order can favor the oracle on prompt-cache hits. Non-cached input reflects those hits,
  not a clean measure of the ranking effect. The non-live suite ran on the same host during part of
  the matrix, so wall time also includes any shared host load.

## Paired summary

All 30 attempts ran. Four were `INVALID`: one denied built-in call and three unregistered calls.
Those attempts and their counterparts excluded three Sonnet pairs, leaving 12 matched pairs.
Two otherwise valid Sonnet passes were excluded. No setup or verifier errors occurred.

| Agent | Arm | Verified | Input tokens per success | Non-cached input per success | MCP bytes per success | Wall seconds per success | MCP calls total |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Sonnet 5.5 | Baseline | 2/2 | 176,790 | 21,860 | 16,774 | 22.98 | 11 |
| Sonnet 5.5 | Oracle | 2/2 | 174,044 | 8,264 | 15,003 | 24.41 | 11 |
| GPT-6.2 Sol | Baseline | 5/5 | 115,008 | 22,639 | 24,774 | 26.53 | 39 |
| GPT-6.2 Sol | Oracle | 1/5 | 705,336 | 118,886 | 143,847 | 139.65 | 46 |
| Gemini 4 Neon | Baseline | 5/5 | 232,966 | 33,010 | 37,708 | 78.16 | 62 |
| Gemini 4 Neon | Oracle | 5/5 | 193,504 | 28,148 | 32,198 | 65.62 | 50 |
| Pooled | Baseline | 12/12 | 174,454 | 26,831 | 28,830 | 47.45 | 112 |
| Pooled | Oracle | 8/12 | 252,618 | 34,519 | 41,855 | 64.57 | 107 |

The success change is oracle minus baseline, in percentage points (pp). A positive reduction means
the oracle used less. Input, bytes, and time use per-success ratios. Calls use totals.

| Agent | Both pass | Oracle only | Baseline only | Both fail | Success change (pp) | Input reduction | Non-cached reduction | Byte reduction | Wall reduction | Call reduction |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Sonnet 5.5 | 2 | 0 | 0 | 0 | 0.0 | +1.6% | +62.2% | +10.6% | -6.2% | 0.0% |
| GPT-6.2 Sol | 1 | 0 | 4 | 0 | -80.0 | -513.3% | -425.1% | -480.6% | -426.3% | -17.9% |
| Gemini 4 Neon | 5 | 0 | 0 | 0 | 0.0 | +16.9% | +14.7% | +14.6% | +16.1% | +19.4% |
| Pooled | 8 | 0 | 4 | 0 | -33.3 | -44.8% | -28.7% | -45.2% | -36.1% | +4.5% |

Without MCP discovery responses, the pooled byte count per success increased from 22,337 to 32,116
bytes (+43.8%). Discovery does not explain the increase.

## Kill gate 1

**FAIL.** The [gate](../../docs/canary.md#measure-the-relevance-ceiling) requires a success gain of
at least 5 points or a reduction of at least 15% in input tokens or wall time per success. It also
requires no regression in the other gate measures. The oracle lost 33.3 points of success. It used
44.8% more input tokens and 36.1% more wall time per success.

Gemini alone kept all five successes and met both cost thresholds. That does not reverse the pooled
result. The sample is small: one flip is 6.7 points in the planned 15 pairs and 8.3 points in the
12 retained pairs. All four flips had valid answer payloads but failed at `done`. This run does not
show that relevance made the correct answers harder to find.

## Per-attempt results

`Paired` means the attempt contributes to the paired summary. Rows follow execution order.

| Agent | Task | Arm | Status | Paired | Input | Non-cached | MCP bytes | Wall (s) | MCP calls | CLI calls |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Sonnet 5.5 | `wa-269` | Baseline | passed | yes | 160,533 | 33,160 | 14,041 | 18.95 | 5 | 6 |
| Sonnet 5.5 | `wa-269` | Oracle | passed | yes | 185,269 | 8,057 | 14,582 | 26.19 | 6 | 7 |
| GPT-6.2 Sol | `wa-269` | Baseline | passed | yes | 111,612 | 21,685 | 20,512 | 21.16 | 8 | 9 |
| GPT-6.2 Sol | `wa-269` | Oracle | failed | yes | 128,777 | 22,504 | 23,321 | 23.06 | 9 | 10 |
| Gemini 4 Neon | `wa-269` | Baseline | passed | yes | 339,636 | 45,440 | 41,609 | 93.78 | 18 | 19 |
| Gemini 4 Neon | `wa-269` | Oracle | passed | yes | 168,281 | 24,762 | 30,344 | 64.42 | 10 | 11 |
| Sonnet 5.5 | `wa-238` | Baseline | passed | yes | 193,046 | 10,561 | 19,508 | 27.01 | 6 | 7 |
| Sonnet 5.5 | `wa-238` | Oracle | passed | yes | 162,820 | 8,472 | 15,424 | 22.64 | 5 | 6 |
| GPT-6.2 Sol | `wa-238` | Baseline | passed | yes | 93,254 | 20,037 | 15,420 | 25.97 | 7 | 8 |
| GPT-6.2 Sol | `wa-238` | Oracle | failed | yes | 179,582 | 23,554 | 26,585 | 36.58 | 13 | 14 |
| Gemini 4 Neon | `wa-238` | Baseline | passed | yes | 273,113 | 37,356 | 33,554 | 103.75 | 17 | 18 |
| Gemini 4 Neon | `wa-238` | Oracle | passed | yes | 250,931 | 33,192 | 34,339 | 74.67 | 15 | 16 |
| Sonnet 5.5 | `wa-43` | Baseline | INVALID | no | 110,401 | 6,349 | 11,800 | 16.69 | 3 | 5 |
| Sonnet 5.5 | `wa-43` | Oracle | passed | no | 110,119 | 6,255 | 11,800 | 15.80 | 3 | 4 |
| GPT-6.2 Sol | `wa-43` | Baseline | passed | yes | 125,228 | 23,646 | 28,811 | 27.80 | 8 | 9 |
| GPT-6.2 Sol | `wa-43` | Oracle | failed | yes | 161,339 | 25,017 | 32,788 | 24.82 | 10 | 11 |
| Gemini 4 Neon | `wa-43` | Baseline | passed | yes | 144,176 | 28,673 | 27,219 | 47.23 | 8 | 9 |
| Gemini 4 Neon | `wa-43` | Oracle | passed | yes | 213,886 | 35,291 | 34,186 | 53.66 | 10 | 11 |
| Sonnet 5.5 | `wa-25` | Baseline | passed | no | 256,942 | 19,047 | 40,359 | 25.02 | 7 | 8 |
| Sonnet 5.5 | `wa-25` | Oracle | INVALID | no | 288,709 | 18,919 | 39,845 | 27.45 | 7 | 9 |
| GPT-6.2 Sol | `wa-25` | Baseline | passed | yes | 156,150 | 26,266 | 37,950 | 25.23 | 10 | 11 |
| GPT-6.2 Sol | `wa-25` | Oracle | passed | yes | 125,880 | 24,622 | 33,985 | 20.92 | 8 | 9 |
| Gemini 4 Neon | `wa-25` | Baseline | passed | yes | 238,238 | 29,150 | 54,547 | 72.87 | 11 | 12 |
| Gemini 4 Neon | `wa-25` | Oracle | passed | yes | 168,352 | 23,973 | 32,170 | 72.47 | 7 | 8 |
| Sonnet 5.5 | `wa-204` | Baseline | INVALID | no | 246,885 | 12,362 | 24,038 | 28.36 | 7 | 9 |
| Sonnet 5.5 | `wa-204` | Oracle | INVALID | no | 200,536 | 12,964 | 25,965 | 27.96 | 5 | 7 |
| GPT-6.2 Sol | `wa-204` | Baseline | passed | yes | 88,795 | 21,563 | 21,178 | 32.51 | 6 | 7 |
| GPT-6.2 Sol | `wa-204` | Oracle | failed | yes | 109,758 | 23,189 | 27,168 | 34.27 | 6 | 8 |
| Gemini 4 Neon | `wa-204` | Baseline | passed | yes | 169,668 | 24,432 | 31,611 | 73.20 | 8 | 9 |
| Gemini 4 Neon | `wa-204` | Oracle | passed | yes | 166,069 | 23,521 | 29,949 | 62.85 | 8 | 9 |

## Failure review

- **Action or planning error (4).** GPT oracle attempts on `wa-269` and `wa-238` reached the verified
  routes, then sent both `answer` and `result`. The server recorded completion and omitted the
  verifier-ready answer. On `wa-43`, the same precedence rule recorded a bare list instead of the
  required answer object. On `wa-204`, the answer matched, but the attempt declared an array schema
  for an object. `done` rejected it with `invalid_result`.
- **Harness or isolation (4).** Sonnet called a denied built-in `exec` in the oracle arm on `wa-25`.
  Sonnet also called the unregistered `open` on `wa-43` in the baseline and the unregistered
  `read_rows` on `wa-204` in both arms. All four receipts otherwise matched the verifier.
- **Missing structure, bad budget compression, or paraphrase or icon miss (0).** The traces did not
  show any of these as the cause of a failed attempt.

## Spend

Estimated spend was **$2.70** for all 30 attempts, including the invalid attempts. The highest
projection was **$4.08**, below the $15 guard. The estimate uses the CLI's model rates for non-cached
input, cached input, and output. The forecast started with the matched run 1 baseline cells, allowed
25% extra for remaining attempts, and increased that allowance when live costs exceeded the priors.
This is a usage estimate, not an invoice.

## Verification

`uv run pytest -q -k "not live"` passed with the locked `train` extra and the local, ignored URL
fence: 1,545 passed, 50 skipped, and 19 deselected. `git diff --check` passed.
Raw attempts and receipts remain in the ignored `runs/canary/` directory.
The batch ledger and audits remain in `runs/canary-oracle-run-2/`.
