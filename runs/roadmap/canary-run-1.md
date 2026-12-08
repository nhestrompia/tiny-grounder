# Canary run 1: Devin on the shopping tasks

Date: 2026-12-08. Driver: `47066ed`. The web batch finished with 22 verified successes in 30 attempts.
The macOS smoke and 12 macOS attempts are **pending: console locked**. No model was called for macOS.
This is the tool-only baseline, not a test of the roadmap's model gate.

## Method and isolation

- The web matrix has five development tasks on each of two arms for each of three model families. The models are `claude-sonnet-5-5-medium`, `gpt-6-2-sol-medium`, and `gemini-4-neon-medium`. The arms are tiny-grounder with `--profile small` and the pinned Playwright MCP `0.0.86`.
- Attempts run one at a time. The canary creates a fresh Chromium context and exports temporary admin storage state when needed. It uses the existing verifier for the answer and, on navigation tasks, the final URL. No container changes or Google Chrome.
- Devin `3000.14.30821` runs in print mode with `--process-model in-process`, `--sandbox`, and a fresh workspace and home. The temporary CLI config disables all documented imports, and its separate MCP config defines only `ui`. The launcher copies only the sign-in file. It disables plugin discovery and blocks the attempt's plugin cache so the account bundle cannot load.
- The installed CLI does not accept `--disable-tools`. The driver denies known built-ins and audits their attempted use in the ATIF export. The export must advertise exactly the arm's MCP server and no non-bundled skills. The CLI's bundled skill descriptions and built-in tool definitions still appear. `INVALID` includes denied and unregistered calls, even if the final MCP receipt would pass.
- The first web smoke exposed a parser bug: it rejected discovery scoped to `ui`. Its retry exposed an account bundle that still loaded after the documented cloud import switch. After blocking the cache, a local MCP probe and a fresh Sonnet shop smoke confirmed isolation. The shop smoke passed in 30.7 seconds with five server calls and no foreign calls. None of the smoke or diagnostic runs count in the matrix.

Input is the ATIF prompt-token total, including cached input. Median input uses verified successes only. The aggregate ratios divide the totals across all attempts by the number of verified successes. Median wall time includes all attempts but excludes setup and teardown. MCP calls come from the server receipt. CLI calls include discovery and attempted foreign calls.

## Web summary

Tiny-grounder passed 12 of 15 tasks, versus 10 of 15 for Playwright MCP. It used fewer total input tokens per
verified success for all three models. GPT passed one fewer task with tiny-grounder. With one run per cell,
the results show where to investigate, not the size of a reliable performance difference.

| Agent | Arm | Verified | Median input on success | Input per success | Median wall (s) | Wall per success (s) |
|---|---|---:|---:|---:|---:|---:|
| Sonnet 5.5 | `tiny-grounder` | 4/5 | 151,992 | 238,015 | 26.0 | 32.8 |
| Sonnet 5.5 | `pw-mcp` | 2/5 | 179,739 | 509,290 | 33.4 | 74.7 |
| GPT-6.2 Sol | `tiny-grounder` | 3/5 | 110,475 | 172,175 | 24.2 | 42.3 |
| GPT-6.2 Sol | `pw-mcp` | 4/5 | 286,696 | 396,034 | 30.9 | 49.6 |
| Gemini 4 Neon | `tiny-grounder` | 5/5 | 221,182 | 200,676 | 64.4 | 66.0 |
| Gemini 4 Neon | `pw-mcp` | 4/5 | 337,378 | 359,530 | 68.2 | 86.7 |

## Per-attempt results

| Agent | Arm | Task | Status | Input | Cached | Output | Input on success | Wall (s) | MCP / CLI calls | Failure class |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---|
| Sonnet 5.5 | `tiny-grounder` | `wa-269` | passed | 160,549 | 152,894 | 929 | 160,549 | 18.6 | 5 / 6 | — |
| Sonnet 5.5 | `pw-mcp` | `wa-269` | invalid | 148,605 | 131,976 | 778 | — | 15.8 | 3 / 5 | harness or isolation |
| GPT-6.2 Sol | `tiny-grounder` | `wa-269` | failed | 88,931 | 67,594 | 297 | — | 19.3 | 6 / 7 | action or planning error |
| GPT-6.2 Sol | `pw-mcp` | `wa-269` | passed | 229,981 | 198,050 | 453 | 229,981 | 30.9 | 11 / 12 | — |
| Gemini 4 Neon | `tiny-grounder` | `wa-269` | passed | 221,182 | 153,308 | 2,573 | 221,182 | 72.8 | 13 / 14 | — |
| Gemini 4 Neon | `pw-mcp` | `wa-269` | passed | 339,374 | 282,243 | 2,888 | 339,374 | 78.4 | 11 / 12 | — |
| Sonnet 5.5 | `tiny-grounder` | `wa-238` | passed | 195,030 | 184,298 | 1,141 | 195,030 | 26.0 | 6 / 7 | — |
| Sonnet 5.5 | `pw-mcp` | `wa-238` | invalid | 208,316 | 196,513 | 1,451 | — | 35.4 | 6 / 8 | harness or isolation |
| GPT-6.2 Sol | `tiny-grounder` | `wa-238` | passed | 96,264 | 76,216 | 365 | 96,264 | 24.1 | 7 / 8 | — |
| GPT-6.2 Sol | `pw-mcp` | `wa-238` | passed | 343,410 | 302,442 | 631 | 343,410 | 38.3 | 14 / 15 | — |
| Gemini 4 Neon | `tiny-grounder` | `wa-238` | passed | 257,934 | 213,129 | 2,482 | 257,934 | 84.1 | 18 / 19 | — |
| Gemini 4 Neon | `pw-mcp` | `wa-238` | passed | 386,989 | 302,926 | 2,540 | 386,989 | 80.8 | 12 / 13 | — |
| Sonnet 5.5 | `tiny-grounder` | `wa-43` | passed | 110,165 | 103,895 | 619 | 110,165 | 21.2 | 3 / 4 | — |
| Sonnet 5.5 | `pw-mcp` | `wa-43` | passed | 110,269 | 104,422 | 748 | 110,269 | 18.8 | 3 / 4 | — |
| GPT-6.2 Sol | `tiny-grounder` | `wa-43` | passed | 110,475 | 87,057 | 364 | 110,475 | 26.8 | 7 / 8 | — |
| GPT-6.2 Sol | `pw-mcp` | `wa-43` | failed | 55,855 | 35,213 | 212 | — | 13.8 | 3 / 4 | action or planning error |
| Gemini 4 Neon | `tiny-grounder` | `wa-43` | passed | 143,616 | 122,296 | 1,630 | 143,616 | 51.9 | 8 / 9 | — |
| Gemini 4 Neon | `pw-mcp` | `wa-43` | failed | 177,338 | 147,259 | 3,665 | — | 68.2 | 7 / 8 | action or planning error |
| Sonnet 5.5 | `tiny-grounder` | `wa-25` | invalid | 342,881 | 320,992 | 1,893 | — | 31.8 | 8 / 10 | harness or isolation |
| Sonnet 5.5 | `pw-mcp` | `wa-25` | passed | 249,209 | 233,955 | 2,787 | 249,209 | 45.9 | 7 / 8 | — |
| GPT-6.2 Sol | `tiny-grounder` | `wa-25` | passed | 131,215 | 106,698 | 542 | 131,215 | 24.2 | 8 / 9 | — |
| GPT-6.2 Sol | `pw-mcp` | `wa-25` | passed | 206,895 | 175,551 | 611 | 206,895 | 28.5 | 10 / 11 | — |
| Gemini 4 Neon | `tiny-grounder` | `wa-25` | passed | 241,293 | 189,587 | 2,806 | 241,293 | 64.4 | 12 / 13 | — |
| Gemini 4 Neon | `pw-mcp` | `wa-25` | passed | 199,037 | 150,540 | 3,351 | 199,037 | 61.5 | 7 / 8 | — |
| Sonnet 5.5 | `tiny-grounder` | `wa-204` | passed | 143,434 | 132,752 | 1,009 | 143,434 | 33.8 | 5 / 6 | — |
| Sonnet 5.5 | `pw-mcp` | `wa-204` | invalid | 302,182 | 288,419 | 1,831 | — | 33.4 | 9 / 11 | harness or isolation |
| GPT-6.2 Sol | `tiny-grounder` | `wa-204` | failed | 89,641 | 67,817 | 344 | — | 32.6 | 6 / 7 | action or planning error |
| GPT-6.2 Sol | `pw-mcp` | `wa-204` | passed | 747,996 | 709,320 | 1,246 | 747,996 | 86.7 | 30 / 31 | — |
| Gemini 4 Neon | `tiny-grounder` | `wa-204` | passed | 139,353 | 118,496 | 2,136 | 139,353 | 57.1 | 7 / 8 | — |
| Gemini 4 Neon | `pw-mcp` | `wa-204` | passed | 335,383 | 285,520 | 2,442 | 335,383 | 57.8 | 11 / 12 | — |

## Gap ledger

- **Missing structure (0).** None observed.
- **Bad budget compression (0).** None observed.
- **Paraphrase or icon miss (0).** None observed.
- **Action or planning error (4).**
  - GPT-6.2 Sol, `tiny-grounder`, `wa-269`: Reached the verified route, then sent both `answer` and `result`. The tool accepted `completed` and dropped the answer.
  - GPT-6.2 Sol, `pw-mcp`, `wa-43`: Read the dashboard's Top Search Terms widget instead of the separate grid with a Uses column.
  - Gemini 4 Neon, `pw-mcp`, `wa-43`: Opened the search report grid. Its columns included Hits but not Uses, and the submitted set did not match.
  - GPT-6.2 Sol, `tiny-grounder`, `wa-204`: The `answer` argument would pass, but a second `result` argument took priority and recorded a Boolean instead.
- **Harness or isolation (4).**
  - Sonnet 5.5, `pw-mcp`, `wa-269`: Reached the verified route, then attempted an unqualified `done` call. The MCP server received no terminal receipt.
  - Sonnet 5.5, `pw-mcp`, `wa-238`: The terminal receipt matched, but the export recorded a denied built-in `exec` call.
  - Sonnet 5.5, `tiny-grounder`, `wa-25`: The MCP answer matched, but the export recorded a denied built-in `exec` call.
  - Sonnet 5.5, `pw-mcp`, `wa-204`: The MCP answer matched, but the export recorded a denied built-in `exec` call.

No matrix attempt needed a harness retry. An invalid attempt counts in the denominator. The unqualified
`done` call and the denied `exec` calls were agent tool choices, not missing log records.

## First three fixes

1. Make `done` accept exactly one terminal payload. Reject a call that supplies both `answer` and `result`
   without closing the session. Return a copyable retry for the active contract. Two GPT attempts lost their
   valid state or answer when `result` took priority.
2. Show an exact MCP terminal call when the task starts. Include the server name, tool name, and argument
   shape. If Devin adds a supported tool allowlist, remove the built-ins at registration time and keep the
   audit. Sonnet reached the correct state or answer in all four invalid attempts.
3. Add column and destination checks to navigation and table discovery. Return a short breadcrumb and the
   actual headers in the arrival receipt. Report a missing requested header rather than implying a match.
   Two Playwright agents took different paths to views that did not contain the requested Uses column.

## Spend and verification

Estimated spend: **$3.65**, including $3.46 for the matrix and $0.19 for the paid diagnostics. The estimate uses
ATIF prompt, cached, and output tokens with the rates from `devin models`. It is not an invoice. The budget
guard used a conservative projection that charged every prompt token at the full input rate and added cache
and output charges. On that basis the completed work cost at most $17.97 in the model, below the $35 guard.
Every matrix attempt reported all three token counts.

The non-live suite passed: 1,523 passed, 48 skipped, and 19 deselected. The test environment needed the
locked `train` extra and the existing ignored URL fence. `git diff --check` passed. Raw exports, receipts,
and batch JSONL remain under the ignored `runs/canary/` directory.
