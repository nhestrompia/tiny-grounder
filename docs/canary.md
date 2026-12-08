# Cross-surface canary

Use the canary before scheduling benchmark agents. `--dry-run` sets up each task, checks that the untouched state
fails, runs a scripted oracle, and checks that the result passes. It does not start an agent CLI or call a model.
`--list` needs no apps or task data.

```sh
uv run python -m tools.canary --list
```

## Tasks and verifiers

| ID | Surface | App | What the verifier checks | Initial dry run |
|---|---|---|---|---|
| `wa-25` | Web | Shopping | Complete set of reviewers who match the text and rating filter | Passed, live reviews |
| `wa-43` | Web | Shopping Admin | Top three search terms from the Uses column | Passed, live grid |
| `wa-204` | Web | Shopping Admin | Ordered product names and prices for the latest completed order | Passed, source answer |
| `wa-269` | Web | Shopping | Final category URL includes the requested price filter | Passed, live target |
| `wa-238` | Web | Shopping | Final URL is the requested product in a nested category | Passed, live target |
| `mac-fixture` | macOS | GrounderFixture | AX checkbox is enabled and the status is ready | Passed, live actions |
| `mac-document` | macOS | Finder and TextEdit | The scratch file has the exact saved edit | Passed, live actions |
| `mac-settings` | macOS | System Settings | AX window and pane markers identify General > Language & Region | Passed, live actions |
| `mac-calculator` | macOS | Calculator | AX display shows the result | Passed, live actions |
| `mac-note` | macOS | Notes | The body of the newly created local note contains the requested line | Blocked: no enabled On My Mac account |
| `win-notepad` | Windows | Notepad | The scratch file has the exact saved edit | Not live-verified |
| `win-calculator` | Windows | Calculator | UI Automation reports the expected display value | Not live-verified |
| `win-explorer` | Windows | File Explorer | UI Automation address bar shows the scratch subfolder | Not live-verified |
| `win-explorer-select` | Windows | File Explorer | UI Automation marks the named scratch file selected | Not live-verified |
| `win-settings` | Windows | Settings | UI Automation exposes both About section headings | Not live-verified |

The source-answer oracle tests the verifier against the runtime answer after opening the live start page.
It does not reproduce the order lookup. The live-target oracles visit the destination in
Chromium and check the final URL. They do not reproduce the route an agent takes through menus and filters.
The canary does not use the official WebArena network-trace score. It checks the final URL for navigation and
compares retrieval results with the development config. The comparison ignores case and whitespace in text,
preserves duplicates, and keeps row order when the config requires it.

| Pending web slot | App | Planned check |
|---|---|---|
| `web-gitlab-issues` | GitLab | Filter issues and extract multiple rows |
| `web-gitlab-project` | GitLab | Find metadata across project tabs |
| `web-reddit-posts` | Reddit | Find posts by community and sort order |
| `web-reddit-thread` | Reddit | Extract replies from a nested thread |
| `web-map-route` | Map | Read the distance and duration for a route |

Pending slots never enter setup or count as attempts. Fill them only when the matching containers are available
and the tasks pass both verifier checks.

## Run a dry run

### Web

Use the existing Shopping and Shopping Admin containers on local ports `7770` and `7780`. The canary does not
manage containers. Install the repo's Playwright Chromium if it is missing.

```sh
uv run playwright install chromium
uv run python -m tools.canary --dry-run --surface web
```

If a linked worktree has no WebArena data, pass `--webarena-root "$WEBARENA_ROOT"` with the path to a provisioned
checkout's `runs/webarena` directory. It must contain `split/split.json` and the existing WebArena-Verified dataset
under `webarena-verified/assets/dataset/`. The loader checks the selected IDs against `dev` and excludes
`pilot_exposed` before opening the dataset. It scans record boundaries and IDs in the combined file but decodes
only the selected development records. It never opens the locked test file or decodes the `test` split member.
The binder's `eval-url-fence` protects training inputs. Do not use canary tasks, answers, or traces as training
inputs. See [the leakage audit](leakage.md).

The admin setup uses the existing local WebArena login helper configuration and exports cookies into a temporary
directory. Keep browser storage, expected answers, and traces out of git.

### macOS

Use an unlocked desktop. Grant Accessibility access to the process that runs `axdump`. Close TextEdit, System
Settings, and Calculator before running their tasks so the canary does not reuse existing windows.

```sh
(cd grounder/extract/macos && swift build -c release)
(cd grounder/extract/macos/Fixtures/GrounderFixture && swift build -c release)
fixture=grounder/extract/macos/Fixtures/GrounderFixture
bundle="$fixture/.build/release/GrounderFixture.app/Contents"
mkdir -p "$bundle/MacOS"
cp "$fixture/.build/release/GrounderFixture" "$bundle/MacOS/"
cp "$fixture/Resources/Info.plist" "$bundle/"
uv run python -m tools.canary --dry-run --surface macos
```

Use `--axdump` and `--fixture` to reuse release binaries from another checkout. Pass the executable inside the
fixture app bundle to `--fixture`. The Finder and TextEdit task uses only a new temporary directory. The Notes
task requires permission for Notes automation and an enabled **On My Mac** account. It never falls back to a
synced account. It deletes only the note it creates. If the note does not open in a window with an exact title
match, the canary stops instead of exposing the main Notes window to an agent.

### Windows

Use the interactive Windows 11 desktop in the [UTM VM](windows-vm.md). Copy or check out the repo in the guest
with `tools/` present. Use an English Windows UI. Close Notepad, Calculator, and Settings before their tasks.
Run the command in the guest desktop session, not through a noninteractive SSH service.

```powershell
uv run --extra windows python -m tools.canary --dry-run --surface windows
```

The runner creates new scratch folders inside the guest. It limits each agent to its prepared UI Automation
window. The guest commands, oracles, and agent launcher still need live validation.

## Schedule a named arm

Use `--surface` to select a platform. Use repeatable `--task` options for a smaller set. Outside `--dry-run`,
the runner requires `--agent claude:<model>`, `--agent codex:<model>`, or `--agent devin:<model>`.

On Apple Silicon, the Devin arm uses the newest executable T3 Devin CLI installed under `~/.t3/tools/devin/`.
Sign in to Devin before running the canary. Each attempt uses print mode, a new workspace and home, and a copy
of the CLI sign-in file when present. The attempt loads only the selected arm's MCP server. It disables config
imports and plugin discovery, denies built-in tools, and enables the CLI's exec sandbox. Some built-in tools
still appear in the tool list. The runner marks an attempt invalid if the Agent Trajectory Interchange Format
(ATIF) export records a tool call outside the arm, even if Devin denied the call.

`tiny-grounder` is the default arm. `grounder` is an alias. The web comparator names match the existing
[competitor setup](competitors.md): `pw-mcp`, `pw-mcp-compact`, `agent-browser`, `wdio-mcp`, `cdt-mcp`, and
`pw-mcp+observe`. Prepare the pinned comparator you select before its first run. Those comparators support
web tasks only. Desktop comparators are not wired into this canary.

Each run writes a new `runs/canary/run-*/results.jsonl`. The directory is git-ignored. Attempt rows contain
verified success, input tokens, wall time in seconds, MCP tool calls, and the failure class. The summary divides
total input tokens and total wall time across successful and failed attempts by verified successes. It reports
`null` when the measurement is missing or no task passes. The wall clock covers the CLI attempt, not task setup
or teardown. Dry runs report controls separately and never contribute to arm metrics.

Devin rows also include cached input tokens, output tokens, the final answer, and the number of calls in the
CLI export. The export call count includes MCP discovery. When the export omits token counts, use the UTF-8
byte count of its MCP observations. This is an export size, not a token estimate.

### Measure the relevance ceiling

Use `--arm tiny-grounder-oracle` with the same agent, task IDs, time limit, and call limit as `tiny-grounder`.
The oracle arm defaults to the nine annotated tasks. Use `--arm tiny-grounder-oracle --list` to get their IDs,
then pass those IDs to the baseline run. For example, after the shop is free:

```sh
uv run python -m tools.canary --arm tiny-grounder-oracle --surface web \
  --agent "$CANARY_AGENT" --webarena-root "$WEBARENA_ROOT"
```

The arm passes a private, temporary match file to the same server with `--relevance-oracle`. The server is
unchanged when you omit this flag. The oracle retains matching items first in an over-budget `snapshot`,
promotes observed matches in `find`, and prefers matching edges that `open` already allows. Rows can match
in `snapshot` and `find`. The oracle does not change `read_rows` filters, sort order, or SQL results. It
does not fill extraction gaps, change budgets or safety rules, or add answer text.

Check matcher coverage separately from the verifier dry run. This command reports which targets the
extractors expose at the start and on later read-only views. It does not start an agent, edit a document,
or execute the fixture's menu command.

```sh
uv run python -m tools.canary_oracle --surface web --webarena-root "$WEBARENA_ROOT"
uv run python -m tools.canary_oracle --surface macos
```

The coverage check accepts `--task`, `--axdump`, and `--fixture`. Keep the match file, WebArena reference
values, and oracle traces out of git and out of training data. See the [leakage audit](leakage.md).

For kill gate 1, compare the same completed attempt set in both arms. Success gain is the oracle success
rate minus the baseline success rate, in percentage points. For each cost, compute
`1 - oracle_cost_per_success / baseline_cost_per_success`. The gate passes if success rises by at least
5 percentage points or if input tokens or wall time per verified success fall by at least 15%. The other
metrics must not regress. A missing cost or a zero baseline cost cannot establish a reduction. If setup
or verifier errors prevent a paired comparison, or a missing metric prevents the no-regression check,
report the gate as inconclusive rather than a pass.

For a failed attempt, inspect its local trace before assigning a root cause. The default class is provisional
`action or planning error`. The other classes are `missing structure`, `bad budget compression`, and
`paraphrase or icon miss`. An invalid Devin attempt uses `harness or isolation`. Setup and verifier errors
are separate from agent failures.

## Expand to the 57-task milestone

1. First, live-verify the Notes task in a local account and all five Windows tasks in the UTM guest.
2. Grow to 24 web tasks. Fill the five pending GitLab, Reddit, and Map slots. Add 14 development tasks across
   those sites and shopping, with coverage for grids, filters, linked views, and sparse labels.
3. Grow to 18 macOS tasks. Add 13 tasks from a MacAgentBench subset and from Electron apps. Use disposable
   data and independent start and finish checks.
4. Grow to 15 Windows tasks. Add 10 tasks in UTM with coverage for lists, dialogs, tables, and read-only settings.
5. Freeze the task list and comparator mapping before a release run. Add Microsoft Hybrid Computer Use,
   Windows-MCP, and a screenshot baseline where they can run the same task safely. Record install size and
   cold start alongside the canary metrics. Six attempts per task would be 342 attempts, so reserve the full
   run for release checkpoints.
