# tiny-grounder

A fast, low-cost MCP server that lets AI agents use a web browser. It works with Claude Code, Codex, Cursor and any other
MCP client, and runs on your machine with no extra account, API key or telemetry.

Your agent decides what to do, and `tiny-grounder` does it in Chromium: opening pages, clicking, filling in forms and
reading data. Instead of sending the agent the whole page, it returns a short list of what's there. It can also filter
tables and collect rows across many pages in a single call.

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

**2. Add `tiny-grounder` to your agent.**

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

**3. Restart your agent and try it:** "Use grounder to open news.ycombinator.com and list the top five stories."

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

## Tool reference

Every successful call returns one compact JSON envelope with `surface`, `revision`, `kind` and `data`. Errors return a machine-readable `error` object, often with a copyable recovery call. Refs embed their surface and revision; after a stale-ref error, call `snapshot` again.

### `snapshot`

Capture the active page: visible navigation, controls, collection summaries, sample rows and fresh refs.

```json
{"text": "orders", "budget": 500}
```

`text` prioritizes matching content. `budget` bounds the approximate output size. Every control ref is clickable by default; `operations` lists only non-default or parameterized actions.

### `context`

Set session intent once. The answer-format analyzer uses the goal, output schema and current date; no model or network service is involved.

```json
{"goal": "Find the exact release date", "output_schema": {"date": "exact source date"}, "current_date": "2026-12-07"}
```

Pass `{"clear": true}` to clear the context.

### `open`

Open a URL or navigate visible UI paths. Destination paths use `A > B`; optional view state can request sort or filters.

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

Other operations include `type`, batch `fill`, `select_option`, `set_checked`, `select`, `expand`, `key`, `back`, `scroll`, `hover` and, on desktop surfaces, scoped `menu` dispatch. Potentially destructive or account-changing actions are refused by default; see [SECURITY.md](https://github.com/nhestrompia/tiny-grounder/blob/main/SECURITY.md).

### `screenshot` / `ocr`

`screenshot` captures the active web viewport or exactly one registered desktop window — or the element behind a ref — and returns MCP image content compressed as JPEG or PNG. The longest delivered side is 1280 pixels by default; `max_side` changes it. Web screenshots are visual reads only: web actions use DOM refs from snapshot/find. On desktop, `click_at` coordinates use unscaled screen points, not resized image pixels.

`ocr` reads text lines from a captured macOS window with the bundled Vision helper (not available on UIA). OCR boxes and centers use the same screen-point coordinates as `click_at`. On desktop surfaces, a full-window screenshot or full-window OCR read at the current revision is the coordinate token for policy-gated `click_at`; cropped reads never authorize coordinates.

### `read_rows`

Read typed rows from a collection. Use columns, filters, sort, grouping/measures, limits, visible or traverse scope, and continuation cursors for large populations.

```json
{"collection": "Orders", "columns": ["Order", "Total", "Date"], "where": {"Total": ">100"}, "sort": "Date desc", "limit": 20}
```

It also accepts one read-only SQL `SELECT`. Collection handles (for example `C1`) and normalized titles are table names; normalized snake-case column names are SQL columns.

```json
{"collection": "Orders", "sql": "SELECT strftime('%m', date) AS month, SUM(total) AS total FROM orders GROUP BY month", "scope": "traverse"}
```

Static multi-page populations are fetched same-origin with byte, time, concurrency and row caps. Incomplete results include a continuation cursor.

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
| `--no-desktop` | off | Exposes only web surfaces. |
| `--headed` | off | Shows the Chromium window. |
| `--settle-ms` | `150` | Maximum post-navigation/input DOM-quiescence budget; quiet pages return sooner. Input-started fetch/XHR completion uses a separate 2 s network cap. |
| `--run-timeout-seconds` | `100` | Wall-clock cap for one `run` script. |

Benchmark-only flags such as `--start-url`, `--goal`, `--check`, `--task-id`, `--log`, `--max-calls`, `--answer-regex`, `--answer-schema` and `--net-log` remain accepted for harness compatibility. Harnesses should pass explicit profile/context/answer-format flags rather than relying on defaults.

## Platform support

- Web/Chromium: supported on macOS, Linux and Windows.
- macOS accessibility surfaces: preview, including scoped window capture, OCR and policy-gated coordinate input.
- Windows UI Automation surfaces: experimental; requires the `windows` extra on Windows. Capture and coordinate input are implemented but so far exercised only through fakes, not on a live Windows VM.

## Security model

The browser is the execution boundary for web pages. `run` is a QuickJS sandbox with memory, stack, operation, output and wall-clock limits. Static row fetching is same-origin only, manually checks redirects, caps response size/time/concurrency, and sends only browser-cookie values that match the target domain, path and Secure rule. Conservative click/form rules are on unless `--allow-actions` is explicitly passed. There is no telemetry. See [SECURITY.md](https://github.com/nhestrompia/tiny-grounder/blob/main/SECURITY.md) for the full model and reporting instructions.

## Limitations

- Extraction is accessibility/DOM based; heavily canvas-rendered interfaces may expose little structure.
- Same-origin iframes are extracted; cross-origin iframe detail is limited.
- Desktop accessibility support is platform-dependent and currently less mature than web support.
- SQL is deliberately read-only and is translated to the local collection query engine, not a general database.
- The learned evidence binder and learned ranker weights are not part of the beta package.

## Benchmarks

12 WebArena-Verified tasks (shopping and shopping-admin, retrieve and navigate), agent Claude Haiku, official
WebArena-Verified scorer, site state reset before every attempt, each tool in its stock configuration attached to the
same browser. Tokens, time and calls are per task, averaged over the 11 tasks other than one that no tool solved.

| tool | success | input tokens | time | tool calls |
|---|---:|---:|---:|---:|
| **tiny-grounder** | **83%** (10/12) | **138k** | **37 s** | **10.0** |
| Chrome DevTools MCP 1.15.0 | 67% (8/12) | 319k | 76 s | 14.0 |
| Playwright MCP 0.0.86 | 58% (7/12) | 351k | 88 s | 12.5 |
| Playwright MCP 0.0.86 (`--snapshot-mode none`) | 58% (7/12) | 209k | 45 s | 14.5 |
| agent-browser 0.45.0 (MCP) | 58% (7/12) | 337k | 45 s | 12.9 |
| WebdriverIO MCP 4.3.0 | 50% (6/12) | 262k | 43 s | 14.9 |

Versus Playwright MCP: 61% fewer input tokens and 58% less time per task, with higher task success. One attempt per
task per tool on a development task set; harness and task list are in `runs/webarena/compare/`.

## Development

See [CONTRIBUTING.md](https://github.com/nhestrompia/tiny-grounder/blob/main/CONTRIBUTING.md).

```bash
uv sync
uv run playwright install chromium
uv run pytest -q -k "not live"
uv build
```

Research, training, conversion and benchmark dependencies live in optional extras (`model`, `train`, `datasets-convert`, `baselines`, `demo`) or development dependency groups; they are not installed by `pip install tiny-grounder`.
