# tiny-grounder

An MCP server that lets AI agents use a web browser and the native apps on macOS and Windows. It works with Claude Code,
Codex, Cursor and any other MCP client, and runs locally with no account, API key or telemetry.

Your agent decides what to do; `tiny-grounder` does it: opening pages and apps, clicking, typing and reading data.
Instead of the whole page or window, the agent gets a short list of what's on screen, so tasks take fewer steps and cost
less. It can also filter tables and collect rows across many pages in one call.

## Quick start

**1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/)** if you don't have it.

macOS or Linux:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

On Windows on ARM, also install the [Visual C++ Build Tools](https://visualstudio.microsoft.com/visual-cpp-build-tools/)
(the "Desktop development with C++" workload). The `quickjs` dependency has no ARM64 wheel and is built during install.

**2. Run the setup helper.**

```bash
uvx tiny-grounder@latest setup
```

Setup prints installation guidance, performs a read-only desktop permission probe, and prints the single MCP command plus
client snippets. It does not open apps, windows or browser tabs. On macOS it checks Accessibility permission and the
`axdump` helper; on Windows it checks UI Automation. The Windows command is `uvx --from "tiny-grounder[windows]" tiny-grounder` when the UIA dependency is needed.

The default server exposes web plus this machine's native desktop in one session. Desktop access still depends on the OS
permission or dependency check; when unavailable, desktop calls return the remedy instead of failing silently. Add
`--no-desktop` if you want browser control only. `--desktop-only` is reserved for benchmarks.

macOS desktop support is still a preview and uses the Swift `axdump` helper. If setup says the helper is missing, run the
exact build command it prints. In a source checkout the equivalent is `cd grounder/extract/macos && swift build -c release`.
Then grant Accessibility to the terminal app that runs your agent. Grant Screen Recording too if you want desktop screenshots
or OCR. Windows desktop support is experimental.

**3. Add `tiny-grounder` to your agent** with the command printed by setup. For the normal non-Windows command, the snippets are:

### Claude Code

```bash
claude mcp add --scope user grounder -- uvx tiny-grounder@latest
```

### Codex

```bash
codex mcp add grounder -- uvx tiny-grounder@latest
```

### Cursor, Claude Desktop and other MCP clients

```json
{
  "mcpServers": {
    "grounder": {
      "command": "uvx",
      "args": ["tiny-grounder@latest"]
    }
  }
}
```

On Windows, use the exact `uvx --from "tiny-grounder[windows]" tiny-grounder` command printed by setup.

**4. Restart your agent and try it:** "Use grounder to open news.ycombinator.com and list the top five stories."

The first page can take up to a minute while Chromium (Playwright's build, not Google Chrome) downloads. This happens
once.

<details>
<summary>Other ways to install, and troubleshooting</summary>

Install a persistent command with `uv tool install tiny-grounder` (upgrade with `uv tool upgrade tiny-grounder`), or with
`pip install tiny-grounder` in a Python 3.12 virtual environment. Then use `tiny-grounder` as the command, with no
arguments.

- **The client cannot find `uvx`:** use the absolute path printed by `which uvx`.
- **Download Chromium ahead of time:** `uvx tiny-grounder@latest install-browser`.
- **Never download Chromium automatically:** set `TINY_GROUNDER_SKIP_BROWSER_DOWNLOAD=1`.
- **Linux says system libraries are missing:** `sudo uvx playwright install-deps chromium`.

</details>

## Benchmarks

See [Reproducing the README benchmarks](docs/readme-benchmarks.md) for the frozen task lists, scoring rules and comparison command.

### Web

WebArena-Verified tasks with Claude Haiku 5.5.

| tool | success | median time | cost per task | input tokens | tool calls |
|---|---:|---:|---:|---:|---:|
| **tiny-grounder** | **82%** (27/33) | **22.7 s** | **$0.0060** | **135k** | **8.7** |
| Playwright MCP 0.0.86 (`--snapshot-mode none`) | 67% (22/33) | 32.1 s | $0.0076 | 234k | 14.8 |
| agent-browser 0.45.0 (MCP) | 67% (22/33) | 26.8 s | $0.0108 | 358k | 13.0 |
| Playwright MCP 0.0.86 | 64% (21/33) | 31.1 s | $0.0109 | 325k | 13.0 |
| WebdriverIO MCP 4.3.0 | 64% (21/33) | 40.5 s | $0.0087 | 272k | 14.6 |
| Chrome DevTools MCP 1.16.0 | 61% (20/33) | 23.6 s | $0.0096 | 297k | 11.7 |

Compared with Playwright MCP: 29% higher task success, 27% less time, 45% lower cost, 58% fewer input tokens and 33%
fewer tool calls.

11 shopping and shopping-admin tasks from a development set, three runs each, official scorer. Time is the median; cost,
tokens and calls are averages. The task list is in `runs/webarena/compare/`.

### macOS apps

26 tasks in Finder, TextEdit, Preview, Calendar, Notes, Reminders, System Settings, Font Book, Stickies, Shortcuts, Clock,
Calculator, LibreOffice and VLC, three runs each, with Claude Haiku 5.5 in a macOS VM.

| tool | success | median time | cost per task | input tokens | tool calls |
|---|---:|---:|---:|---:|---:|
| **tiny-grounder** | **100%** (78/78) | **11.9 s** | **$0.0042** | **101k** | **8.4** |
| computer-use-mcp 7.8.0 | 86% (67/78) | 22.8 s | $0.0084 | 382k | 20.3 |
| Cua Driver 0.73.0 | 77% (60/78) | 25.8 s | $0.0158 | 738k | 17.7 |
| Peekaboo 4.9.10 | 74% (58/78) | 22.4 s | $0.0285 | 917k | 18.9 |
| agent-desktop 1.4.0 | 72% (56/78) | 23.8 s | $0.0189 | 607k | 22.1 |

Compared with computer-use-mcp: 16% higher task success, 48% less time, 50% lower cost, 74% fewer input tokens and 59%
fewer tool calls. Rerun with this release on the same tasks (two runs each), tiny-grounder scored 94% (49/52) at 11.6 s,
$0.0043, 117k input tokens and 8.8 tool calls.

### macOSWorld port

29 tasks ported from [macOSWorld](https://github.com/showlab/macosworld) across System Settings, Finder, Notes,
Reminders, TextEdit, Preview, Calculator and other built-in apps, two runs each, with Claude Haiku 5.5 in a macOS VM.
Each task uses macOSWorld's English instruction and its full-score grading command.

| tool | success | median time | cost per task | input tokens | tool calls |
|---|---:|---:|---:|---:|---:|
| **tiny-grounder** | **97%** (56/58) | **10.5 s** | **$0.0054** | **167k** | **11.0** |
| Cua Driver 0.73.0 | 91% (53/58) | 17.6 s | $0.0228 | 754k | 16.2 |
| computer-use-mcp 7.8.0 | 88% (51/58) | 21.6 s | $0.0089 | 404k | 21.3 |
| agent-desktop 1.4.0 | 86% (49/57) | 24.3 s | $0.0249 | 713k | 24.1 |
| Peekaboo 4.9.10 | 81% (47/58) | 23.7 s | $0.0485 | 1067k | 21.6 |

Compared with computer-use-mcp: 10% higher task success, 52% less time, 39% lower cost, 59% fewer input tokens and
48% fewer tool calls. This is our port, not the official macOSWorld harness: we use our own reset in place of its
snapshot restore, and tiny-grounder was developed against these tasks after a first run, so they are not held out for
it. One agent-desktop attempt whose reset timed out is excluded. Tasks, deviations and dropped candidates are in
`demo/macapps/MACOSWORLD.md`.

### Windows apps

21 tasks in Explorer, Notepad, Paint, Calculator, Task Manager, Registry Editor, Event Viewer, Services, 7-Zip, VLC and
LibreOffice, two runs each, with Claude Haiku 5.5 in a Windows 11 VM.

| tool | success | median time | cost per task | input tokens | tool calls |
|---|---:|---:|---:|---:|---:|
| **tiny-grounder** | **98%** (41/42) | **25.8 s** | **$0.0062** | **209k** | **16.6** |
| Windows-MCP 0.9.1 | 98% (41/42) | 35.5 s | $0.0070 | 221k | 23.2 |
| Cua Driver 0.73.1 | 83% (35/42) | 34.4 s | $0.0194 | 987k | 25.8 |
| Terminator 0.24.28 | 62% (26/42) | 76.8 s | $0.0338 | 1605k | 32.5 |
| agent-desktop 1.4.0 | 43% (18/42) | 50.8 s | $0.0184 | 827k | 33.0 |

Compared with Windows-MCP: the same task success, 27% less time, 11% lower cost, 5% fewer input tokens and 28% fewer
tool calls. Three agent-desktop runs hit the 300 s limit without a cost report; its cost is the average of the other 39.

Every tool gets the same neutral prompt, and tool order rotates per task. Time is the median; cost, tokens and calls are
averages. These are development tasks: the macOS ones are in the dev split of `demo/macapps/tasks.json`, the Windows ones in
`demo/winapps/devset.json`.

## Platform surfaces

One server can use web and desktop surfaces in the same session. Refs choose their platform: web refs look like
`web-1:r2:n5`, macOS desktop refs like `ax-<app>:r<revision>:<node>`, and Windows desktop refs like
`uia-h<handle>:r<revision>:<node>`. Calls without a decisive ref accept `platform: "web"` or `platform: "desktop"` on
`open`, `snapshot`, `find`, `act`, `read_rows`, `screenshot` and `ocr`. Without that argument, a single active surface wins, then the
surface of the most recent `open`, `act` or `snapshot`; `--default-platform web|desktop` (default `web`) breaks remaining ties, and
`context` can change the session default. A platform argument that contradicts a ref or explicit target returns `platform_mismatch` before dispatch.

- **Web:** `open` accepts URLs and visible page paths; `view` sort/filter state, linked-row reads and the JavaScript `run` tool are web-only.
- **macOS desktop:** `open` uses explicit targets such as `{"app":"TextEdit"}` or `App::window title`, never URLs. Shortcuts use `CMD`. macOS exposes AX-specific `context_menu`, `adjust` and OCR where available.
- **Windows desktop:** `open` uses explicit application, listed window/surface, or document targets, never URLs. Shortcuts use `CTRL`/`ALT`, not `CMD`. UIA currently has no OCR, `context_menu`, `adjust` or combo-box `select_option`; use `select` for SelectionItem controls.
- **Restricted modes:** `--no-desktop` is the web-only kill switch and keeps the web schema byte-identical for benchmarks. `--desktop-only` hides `run`, web `view` state and web linked-row arguments for native-app benchmarks.

## Tool reference

Every successful call returns one compact JSON envelope with `surface`, `revision`, `kind` and `data`. Errors return a machine-readable `error` object, often with a copyable recovery call. Refs embed their surface and revision; after a stale-ref error, call `snapshot` again.

### `snapshot`

Capture the active page or desktop window: visible navigation, controls, collection summaries, sample rows and fresh refs. Pass `platform` when the target is ambiguous.

```json
{"text": "orders", "budget": 500}
```

`text` prioritizes matching content. `budget` bounds the approximate output size. Every control ref is clickable by default; `operations` lists only non-default or parameterized actions.

### `context`

Set session intent once. The answer-format analyzer uses the goal, output schema and current date; no model or network service is involved. In a combined web+desktop session, `default_platform` can also set the session default for ambiguous calls.

```json
{"goal": "Find the exact release date", "output_schema": {"date": "exact source date"}, "current_date": "2026-12-07"}
```

Pass `{"clear": true}` to clear the context.

### `open`

On web surfaces, open a URL or navigate visible UI paths. Destination paths use `A > B`; optional view state can request sort or filters and is web-only. On desktop surfaces, open an exact native application or window target; URLs are refused there. Pass `platform` when a bare destination is ambiguous.

```json
{"destination": "Beauty & Personal Care > Skin Care", "view": {"sort": {"field": "Price", "direction": "desc"}}}
```

A URL can be supplied directly:

```json
{"destination": "https://example.org/orders"}
```

### `find`

Grep controls, navigation and rows on the current page. Results include refs or row handles and a suggested next call.

```json
{"text": "export csv", "k": 8}
```

### `act`

Run one typed action with `action` or pass 1 to 16 actions with `actions` on one surface.

```json
{"actions": [{"op": "click", "ref": "web-1:r3:n12"}, {"op": "click", "ref": "web-1:r3:n15"}]}
```

A batch returns per-step receipts in `steps` plus one final `record_diff`; it stops at the first failure or target change, does not roll back completed steps, and requires a fresh ref from a new snapshot before continuing. Every entry still goes through the individual action safety checks.

On macOS and Windows, the last step can request one `snapshot`, `find`, `screenshot` or `ocr` read. For example, to open a file dialog and inspect it in one call on Windows, use

```json
{"actions": [{"op": "key", "chord": "CTRL+O"}, {"op": "snapshot", "budget": 1200}]}
```

Inspect `data.then` for the read result. A stopped batch skips the read. If the read alone fails, keep the completed action receipts and retry just the read. A screenshot arrives as a separate MCP image block.

On Windows, `read_text` without a ref searches for the main editor. If the search hits its 600-node or three-second budget, pass an explicit editor ref. The time limit is checked between provider calls, so a blocked call can take longer.

Other operations include `type`, batch `fill`, `select_option`, `set_checked`, `select`, `expand`, `key`, `back`, `scroll`, `hover` and, on desktop surfaces, scoped `menu` dispatch. Potentially destructive or account-changing actions are refused by default; see [SECURITY.md](https://github.com/nhestrompia/tiny-grounder/blob/main/SECURITY.md).

### `screenshot` / `ocr`

`screenshot` captures the active web viewport, one registered desktop window or the element behind a ref. It returns a JPEG or PNG image. The MCP default for `max_side` is 1024 pixels. Web actions use DOM refs from snapshot or find. On desktop, `click_at` uses unscaled screen points.

`ocr` reads visible text in a desktop window using Vision on macOS or native OCR on Windows. OCR boxes and centers use the same screen-point coordinates as `click_at`. Only a full-window screenshot or OCR read at the current revision can authorize a policy-gated `click_at`.

### `read_rows`

Read typed rows from a collection. Use columns, filters, sort, grouping/measures, limits, visible or traverse scope, and continuation cursors for large populations.

```json
{"collection": "Orders", "columns": ["Order", "Total", "Date"], "where": {"Total": ">100"}, "sort": "Date desc", "limit": 20}
```

It also accepts one read-only SQL `SELECT`. Collection handles (for example `C1`) and normalized titles are table names; normalized snake-case column names are SQL columns.

```json
{"collection": "Orders", "sql": "SELECT strftime('%m', date) AS month, SUM(total) AS total FROM orders GROUP BY month", "scope": "traverse"}
```

Static multi-page reads fetch same-origin pages with byte, time, concurrency and row caps. When coverage is partial, resume with the returned cursor and the same query. Completed pages beyond a gap are retained and merged in order. If three consecutive fetch attempts make no progress, coverage stays incomplete. Narrow the query or restart the read before relying on counts or rankings.

### `run`

Run sandboxed async JavaScript for multi-step reads. The QuickJS sandbox has no filesystem, network, process or direct DOM mutation access. It exposes whitelisted `open()`, `snapshot()`, `rows()`, same-origin `fetchRows()`, `checkpoint()`, `timeLeft()`, fill-only `act()` and read-only `page.evaluate()`.

```json
{"script": "const r = await rows('Orders', {columns:['Order','Total'], limit:5}); return r.rows;"}
```

`run` is present in the default `full` profile and hidden in the `small` profile.

### `done`

Finish the host task exactly once with a tagged result.

```json
{"result": {"answered": 308}}
```

When an output schema is configured, `done` validates the shape and reports answer-format notes. Pass optional `"check": true` to compare the result once with already returned evidence, active navigation state and row coverage; a mismatch returns correction guidance instead of acknowledging completion, and a later `done` always finishes.

```json
{"result": {"answered": 308}, "check": true}
```

## Defaults and configuration

User-facing defaults are intentionally conservative and low-cost:

| Setting | Default | Meaning |
| --- | --- | --- |
| `--profile full|small` | `full` | `full` includes sandboxed `run`; `small` hides it for small local models. |
| `--goal-context on|off` | `on` | Exposes `context` and seeds goal/schema context supplied by a harness. |
| `--answer-format on|off` | `on` | Emits deterministic exact-value, unit and shape hints. This is local and free. |
| `--binder none|oracle:<file>` | `none` | Evidence binder plug-in; off until the learned binder ships. |
| `--allow-actions` | off | Disables default action-refusal rules. Only use for disposable benchmark surfaces. |
| `--allow-desktop-click-at` | off | Enables desktop coordinate `click_at` for fresh full-window desktop screenshots/OCR reads. Independent of `--allow-actions`. |
| `--safety-policy <json>` | unset | Loads a policy that disables or extends named rules globally, per surface kind or per app. |
| `--allow-schemes` | `http,https` | URL schemes `open` and clicks may navigate to. |
| `--allow-origins` | empty | Optional comma-separated web origins scope; empty allows every enabled http(s) origin. |
| `--no-redact-passwords` | off | Disables exact-value redaction for secrets typed through the server. DOM password values are never extracted. |
| `--storage-state <json>` | unset | Loads a Playwright storage state into the browser context. |
| `--default-platform web|desktop` | `web` | Platform used for ambiguous calls without refs. |
| `--desktop-only` | off | Exposes only native desktop surfaces; never installs or starts Chromium. |
| `--no-desktop` | off | Web-only kill switch; keeps native AX/UIA control off and preserves the benchmark web surface exactly. |
| `--headed` | off | Shows the Chromium window. |
| `--settle-ms` | `150` | Maximum post-navigation/input DOM-quiescence budget; quiet pages return sooner. Input-started fetch/XHR completion uses a separate 2 s network cap. |
| `--run-timeout-seconds` | `100` | Wall-clock cap for one `run` script. |

Benchmark-only flags such as `--start-url`, `--goal`, `--check`, `--task-id`, `--log`, `--max-calls`, `--answer-regex`, `--answer-schema` and `--net-log` remain accepted for harness compatibility. Harnesses should pass explicit profile/context/answer-format flags rather than relying on defaults.

## Platform support

- Web/Chromium: supported on macOS, Linux and Windows.
- macOS accessibility surfaces: preview, including scoped window capture, OCR and policy-gated coordinate input. Requires the `axdump` helper build and Accessibility permission; Screen Recording is also required for capture/OCR.
- Windows UI Automation surfaces: experimental; requires the `windows` extra on Windows. Tested on Windows 11 (ARM64) with the apps in the benchmarks above.

## Security model

The browser is the execution boundary for web pages. `run` is a QuickJS sandbox with memory, stack, operation, output and wall-clock limits. Static row fetching is same-origin only, manually checks redirects, caps response size/time/concurrency, and sends only browser-cookie values that match the target domain, path and Secure rule. Conservative click/form rules are on unless `--allow-actions` is explicitly passed. There is no telemetry. See [SECURITY.md](https://github.com/nhestrompia/tiny-grounder/blob/main/SECURITY.md) for the full model and reporting instructions.

## Limitations

- Extraction is accessibility/DOM based; heavily canvas-rendered interfaces may expose little structure.
- Same-origin iframes are extracted; cross-origin iframe detail is limited.
- Desktop accessibility support is platform-dependent and currently less mature than web support.
- SQL is deliberately read-only and is translated to the local collection query engine, not a general database.
- The learned evidence binder and learned ranker weights are not part of the package.

## Development

See [CONTRIBUTING.md](https://github.com/nhestrompia/tiny-grounder/blob/main/CONTRIBUTING.md).

```bash
uv sync
uv run playwright install chromium
uv run pytest -q -k "not live"
uv build
```

Research, training, conversion and benchmark dependencies live in optional extras (`model`, `train`, `datasets-convert`, `baselines`, `demo`) or development dependency groups; they are not installed by `pip install tiny-grounder`.
