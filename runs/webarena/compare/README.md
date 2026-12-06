# WebArena DEV compare: six arms, one agent

A small, broad head-to-head on frozen WebArena DEV tasks. One CLI agent runs every
arm against the same benchmark-owned Chromium (attached over CDP), so per-attempt
state reset, HAR capture for the official scorer, and storage-state login are
identical across arms.

## Arms

| Arm | Server | Pin |
|---|---|---|
| `grounder` | grounder-mcp, small profile, goal context off, binder none | repo |
| `pw-mcp` | `@playwright/mcp` stock | 0.0.86 |
| `pw-mcp-compact` | `@playwright/mcp --snapshot-mode none` | 0.0.86 |
| `agent-browser` | agent-browser's own MCP server | 0.45.0 |
| `wdio-mcp` | `@wdio/mcp` via pinned ChromeDriver 159.0.8154.6 attach | 4.3.0 |
| `cdt-mcp` | `chrome-devtools-mcp --browserUrl` | 1.15.0 |

Versions, flags, attach details and caveats: `docs/competitors.md` (compare section).
Pin exceptions to the two-week gate are documented there and in
`demo/competitor_specs.py`.

## Tasks

12 tasks from `runs/webarena/explore128/tasks.yaml` (dev-only frozen split; the TEST
split is never touched), seeded with **seed 20261206** — see `selection.json` for the
exact algorithm and per-task stratum:

- shopping retrieve (4): wa-387, wa-149, wa-282, wa-793
- shopping navigate (3): wa-300, wa-273, wa-284
- shopping_admin retrieve (3): wa-210, wa-213, wa-202
- shopping_admin navigate (2): wa-704, wa-705

`tasks.yaml` holds the frozen task definitions used by the driver.

## Run

```sh
AGENT=claude:claude-haiku-5-5 bash runs/webarena/compare/run.sh
```

Expected attempts: **12 tasks x 6 arms = 72** (plus retries after rate-limit hits).
Per attempt: state reset (`tools.webarena_smoke16 ensure-state`), one cli_bench run
with `--timeout 900 --max-calls 80 --parallel 1 --live`, arms interleaved per task
with the arm order rotated per task so no arm always pays first/reset cost. The
driver aborts loudly if the MCP server never becomes ready (infrastructure failure,
not an agent result), archives and retries rate-limited attempts after 30 minutes
(same narrow check as `runs/webarena/teacher/run.sh`), is resumable (existing run
records are skipped), and regenerates official WebArena scores into `scores.jsonl`
at the end. Prompts are the neutral per-arm cli_bench prompts with exact tool names.

## Verification (no agent CLI)

`uv run --extra demo python -m tools.verify_compare_arms` starts exactly the stdio
server argv cli_bench hands the agent, lists tools, performs 2-3 scripted
navigate/snapshot/read calls per arm on the live reset shopping site, terminates
through `done`, converts the incremental network traces to HAR and runs the official
WebArena scorer over them. Receipts: `verify.json` (all six arms pass; the scorer
"failure" status there is the expected task score for the intentionally empty probe
answer, not a scorer error — `scorer_accepted` is what matters).

## Caveats

- wdio-mcp's first BiDi context binds to `about:blank`; the first `navigate` rebinds
  to the real page, so agents that snapshot before navigating see an empty document.
- agent-browser daemon processes can outlive attempts; each attempt uses a unique
  short session name/socket dir (AF_UNIX path length limit).
- Stock surfaces: each competitor keeps its in-page JavaScript evaluate tool and grounder
  runs its default `full` profile (sandboxed `run`); only host-level/harness tools are
  hidden. See `docs/competitors.md` for the escape-hatch matrix.
- `@wdio/mcp@4.3.0` and `chrome-devtools-mcp@1.15.0` were published 2026-12-02,
  inside the normal two-week supply-chain gate; they are explicit exceptions because
  the comparison brief requested these exact versions.
