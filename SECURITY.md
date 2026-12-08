# Security policy

## Scope

`tiny-grounder` gives an MCP client controlled access to a local Chromium browser, extracted page structure, typed table reads, bounded actions and a sandboxed JavaScript helper. It is a local tool server: it does not authenticate users or expose a network service.

## Browser and action safety

Web automation runs in Playwright Chromium. Navigation is limited to the schemes configured by `--allow-schemes` (`http,https` by default), and `--allow-origins` can further scope web surfaces.

Conservative action-refusal rules are enabled by default. They reject controls or menu labels associated with destructive, purchase, account, credential or otherwise irreversible actions, including form-submitting controls in risky contexts. Rule identifiers are returned in refusals. A JSON policy passed with `--safety-policy` can disable named rules or add rules globally, per surface kind (`web`/`desktop`), or per application. `--allow-actions` disables the conservative default rule set and is intended only for disposable benchmark surfaces.

Password values present in DOM attributes are never extracted. Exact secret values typed through the server are redacted from later tool output unless `--no-redact-passwords` is explicitly passed.

## `run` sandbox

The `run` tool executes JavaScript in QuickJS, not in the browser page and not in Node.js. The interpreter has no host filesystem, process, network or module access. Memory is capped at 32 MiB, stack at 1 MiB, scripts at 20,000 characters, host operations at 100 per invocation, serialized output at 64,000 characters, and wall-clock time by `--run-timeout-seconds` (default 100 seconds).

Only whitelisted host operations cross the boundary: bounded `open`, `snapshot`, `rows`, same-origin `fetchRows`, `checkpoint`, `timeLeft`, fill-only `act`, and read-only `page.evaluate`. The page-evaluation bridge rejects network primitives, storage access, navigation, DOM mutation and event-submitting constructs. Clicking and other mutation operations are not exposed through `run`; batch form filling is the only write-like operation and still passes through server-side validation and receipts.

## Same-origin static fetching

`fetchRows` and large static population reads may fetch HTML outside the browser renderer. These requests:

- are restricted to the exact scheme, host and port of the active page;
- do not follow redirects automatically; every redirect target is checked again and cross-origin redirects fail;
- accept only HTML/XML content;
- cap each response body (1 MiB in sandboxed `fetchRows`), request time (20 seconds), URL count, row count and concurrency;
- disable environment proxy trust in the httpx client; and
- construct Cookie headers from browser cookies using normal domain, path and Secure matching, so cookies are not sent to a different origin.

Static fetching does not execute page JavaScript.

## Data leaving the machine

The MCP server sends no telemetry, analytics, crash reports or remote diagnostics. A grep of the runtime server tree finds outbound HTTP code only for the browser/session itself and the same-origin static fetching described above. Other outbound traffic depends on where the user or agent navigates the browser and on the sites' own subresources.

Research dataset/download modules in the source repository can access their respective public datasets when explicitly run, but they are not invoked by the MCP server.

## Screenshots, OCR and coordinate input

Web visual reads capture the active viewport; desktop visual reads capture only the one registered window the caller asked for — never the whole desktop — but an image can still contain secrets even when the accessibility tree omits them, and no redaction is applied to pixels. Captures are written to private per-session temporary files (at most 16 retained, removed when the session closes). Screenshot and OCR output can reach a remote MCP client or model whenever the client chooses to send it, and `--log` or client-side logs can contain that output if enabled. Do not capture windows of sensitive applications.

Coordinate `click_at` is desktop-only. Web screenshots are visual reads only and web actions must use DOM refs from snapshot/find. Desktop coordinate input is off by default and is enabled only by `--allow-desktop-click-at` or `allow_desktop_click_at: true` in a safety policy file; `--allow-actions` alone never enables it. Every desktop coordinate click requires a fresh full-window screenshot or full-window OCR read at the current surface revision, and each image authorizes only one click attempt. Desktop clicks are refused when the window's pid, identity or bounds changed, when the target pixel is covered by another window or the window is not focused/frontmost, and when a known blocked label sits under the target pixel. Any dispatched action invalidates prior coordinate authority. Unlabeled pixels cannot be checked, so use coordinate input only on scoped test targets you control.

## Reporting a vulnerability

Please do not open a public issue for a vulnerability. Contact the maintainers privately through the repository owner's security contact or GitHub private vulnerability reporting when enabled. Include the affected version, platform, client, a minimal HTML fixture or reproducing steps, and whether any safety policy or `--allow-actions` setting was active.

## Operational recommendations

- Keep `--allow-actions` off outside disposable test environments.
- Use `--allow-origins` when a task should stay on one site.
- Treat `--storage-state` files as secrets; they can contain authenticated cookies.
- Prefer `--no-desktop` when native accessibility access is unnecessary.
- Review custom safety-policy files before use; they can weaken default protections.
