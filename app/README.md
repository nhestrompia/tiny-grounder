# Grounder Voice app

The desktop shell for the local voice computer-use agent, for macOS and Windows (Tauri v2). It owns the tray
icon, the global hotkey, the island panel at the top of the screen, Settings, the first-run window, and the
engine sidecar's lifecycle. All speech, planning and acting happen in the engine (`grounder-voice serve`,
branch `t3/voice-engine`); the app talks to it over a local WebSocket (protocol v1).

```
app/
  panel.html settings.html setup.html   three pages (Vite multi-page build → dist/)
  src/lib/protocol.ts   protocol v1 types and a strict parser
  src/lib/client.ts     WebSocket client: hello handshake, reconnect with backoff, offline queue
  src/lib/store.ts      island state reducer (pure; unit-tested)
  src/lib/source.ts     who owns the connection (panel) and how other windows mirror it
  src/panel/            the island
  mock-engine/          replay.mjs (mock engine core), server.mjs (WebSocket mock), sessions/demo.jsonl
  src-tauri/            Rust: tray, hotkey, NSPanel / no-activate window, engine sidecar, settings
  tests/                node:test unit tests (protocol, client vs mock engine, store, keys)
  e2e/                  headless WebKit + Chromium checks and screenshots (own package, no network)
  scripts/              macOS dev and signed DMG builds, Windows signing helper, icon generator
```

## Use

- **Hotkey**: ⌥Space on macOS, Ctrl+Alt+Space on Windows (change it in Settings). Tap to start or stop
  hands-free listening; hold for push-to-talk. **Esc Esc** (within 1 s) stops the running task. Esc is
  grabbed globally only while a task runs (thinking, acting, asking, speaking), so during a task a single Esc does
  not reach the front app.
- **Tray / menu bar**: Listen, Settings…, Quit.
- **Island**: a pill with a state dot and a live waveform while listening. It expands, with a short morph, for
  the live transcript, the plan checklist with the current step, a question with option buttons, and Stop.
  After `done` it shows the result (and the answer) for 4 s, then collapses. Errors show with Retry and Dismiss.
  When idle it is hidden or a small pill (Settings → When idle). Reduced motion turns the morph into a fade and
  stops looping animations. Light and dark follow the OS.
- The island never takes focus: on macOS it is a non-activating `NSPanel` at status-window level that joins all
  Spaces and full-screen apps; on Windows it has `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` (not in Alt-Tab or the
  taskbar) and is shown with `SW_SHOWNOACTIVATE`. It is click-through except over the island (a 40 ms cursor
  poll toggles "ignore cursor events" against the rect the page reports). It is excluded from screen capture on
  both OSes, so the agent's own screen reads never see it.

## Develop

```bash
cd app
npm ci
npm test                      # protocol client against the mock engine, store, keys (22 tests)
(cd src-tauri && cargo test)  # engine.json, sidecar spawn/stop, settings, RAM, pane allowlist (9 tests)
npm run dev                   # open http://127.0.0.1:1420/panel.html?mock=1 in a browser
```

Browser URLs (no Tauri needed):

| URL | What it shows |
|---|---|
| `panel.html?mock=1` | island with the in-page mock engine; `window.__island.send({type:"listen",on:true})` starts the demo task |
| `panel.html?mock=1&seek=task:ask` | jump to a recorded point: `boot:setup`, `boot:idle`, `task:collapsed`, `task:hearing`, `task:acting`, `task:ask`, `task:done`, `error:error` |
| `panel.html?engine=ws://127.0.0.1:PORT/&token=T` | connect to a running engine or `npm run mock-engine` |
| `setup.html?mock=1&seek=boot:setup&os=windows&ram=8` | first-run, as Windows with 8 GB |
| `settings.html?mock=1` | Settings |

**Mock engine.** `npm run mock-engine -- --port 8765 --speed 1 [--engine-json path]` serves the recorded
session over WebSocket and writes an engine.json. The app itself takes `--mock-engine` (or
`GROUNDER_VOICE_MOCK=1`): it starts no sidecar and the panel replays the same session in-page, so the UI can be
demoed without models: `"/Applications/Grounder Voice.app/Contents/MacOS/grounder-voice-app" --mock-engine`.
The session is `mock-engine/sessions/demo.jsonl`, one `{"t": ms, "ev": event}` per line; a capture from the
real engine can replace it line for line.

**Browser checks and screenshots.** `npm run build && (cd e2e && npm ci && npm test)` renders every island
state, First-run and Settings in headless WebKit (the macOS webview) and Chromium (stands in for WebView2),
light and dark, plus reduced motion, a click-through task flow, Stop, Retry, and a real WebSocket session
against the Node mock. All other network requests are aborted. Screenshots land in `e2e/screenshots/`.

## Engine protocol v1 and lifecycle

Coded against the brief's v1; where docs/voice-engine-protocol.md (engine branch) differs, that doc wins.

- Engine → app: `hello{protocol, engine_version}`, `state{phase, detail}`, `partial{text}`, `turn{text}`,
  `plan{steps:[{id,label}]}`, `step{id,status,label,evidence}`, `ask{id,question,options}`,
  `done{summary,verified,answer?}`, `error{code,message}`, `level{rms}`, `setup{item,status,progress}`; and, as
  the reply to `settings`, `settings{values}` (assumed, not in the brief).
- App → engine: `listen{on}`, `ptt{down}`, `text{request}`, `answer{id, option|text}`, `stop{}`, `undo{}`,
  `settings{get|set}`, `shutdown{}`.
- The client ignores unknown or malformed frames, waits 3 s for `hello`, refuses a protocol other than 1, and
  reconnects with 250 ms → 5 s backoff, re-reading engine.json each time. While offline it keeps only the latest
  `listen` and any `settings`; a late `stop` or `answer` is never replayed.
- Assumed layout, to check against the engine doc:
  - sidecar `grounder-voice[.exe]` next to the app binary (Tauri externalBin), started as `grounder-voice serve`;
    `GROUNDER_VOICE_ENGINE` overrides the path;
  - engine.json in `$GROUNDER_VOICE_HOME`, else `~/Library/Application Support/grounder-voice/` (macOS) or
    `%LOCALAPPDATA%\grounder-voice\` (Windows), with `port`, `token`, optional `pid`, `protocol`, `url`
    (loopback URLs only);
  - the token goes in the WebSocket URL as `?token=`.
- On launch the app reuses a live engine (engine.json's port accepts TCP), else deletes a stale engine.json and
  starts the sidecar. A sidecar that dies is restarted up to 3 times. On Quit the panel sends `shutdown{}`; the
  app waits 1.5 s, then kills the sidecar it started. It never kills an engine it did not start.
- Setup items the first-run window knows: `microphone`, `accessibility`, `screen_recording` (with buttons that
  open the matching System Settings or Windows privacy pane), and `model:*` download progress. Other items are
  listed as they come. It warns when the machine has less than 16 GB of RAM.

## Build

**Engine sidecar.** Put the engine binary at `src-tauri/binaries/grounder-voice-<target-triple>[.exe]` (for
example `grounder-voice-aarch64-apple-darwin`). The build scripts then add `src-tauri/tauri.engine.conf.json`
(`externalBin`). Without it the app builds and runs, and shows "Engine offline".

**macOS, unsigned (dev).** `scripts/build-macos-dev.sh` → `src-tauri/target/aarch64-apple-darwin/release/bundle/`
`macos/Grounder Voice.app` and `dmg/Grounder-Voice_<v>_aarch64_unsigned.dmg`. `cargo tauri build --target
aarch64-apple-darwin` also works (set `CI=true` so Tauri's DMG step does not script Finder).

**macOS, signed and notarized.** Needs an Apple Developer ID. Credentials stay in your keychain:

```bash
# once: store notary credentials in the keychain (prompts for an app-specific password)
xcrun notarytool store-credentials grounder-notary --apple-id you@example.com --team-id TEAMID1234

# each release
export APPLE_SIGNING_IDENTITY="Developer ID Application: Your Name (TEAMID1234)"
export NOTARY_PROFILE=grounder-notary
app/scripts/build-macos-signed.sh
```

The script signs the app and sidecar with the hardened runtime (`src-tauri/Entitlements.plist`: microphone,
Apple events, and library-validation/unsigned-memory exceptions for a Python/onnxruntime engine), notarizes and
staples the app, then builds, signs, notarizes and staples the DMG, and runs `spctl`. It prints submission ids
and statuses only. Drop the two `cs.*` entitlements if the engine build does not need them.

**Windows.** `.github/workflows/voice-app-windows.yml` (windows-latest) runs the unit and Rust tests and builds
the NSIS installer (per-user install, no admin). It is unsigned unless the repository has these secrets:

- `WINDOWS_CERTIFICATE`: a code-signing certificate (.pfx) as base64;
- `WINDOWS_CERTIFICATE_PASSWORD`: its password.

With them, Tauri signs the app exe, the sidecar and the installer through `scripts/sign-windows.ps1` (signtool,
SHA-256, RFC 3161 timestamp). Signing needs a code-signing certificate from a CA (OV or EV; Azure Trusted Signing
also works but needs a different sign command).

**The MVP ships unsigned on Windows.** Unsigned installers trigger Microsoft Defender SmartScreen. What users see
and how they get past it:

1. The browser may flag the download as "not commonly downloaded". In Edge: **…** → **Keep** → **Show more** →
   **Keep anyway**. Chrome: **Keep**.
2. Running the installer shows a blue **"Windows protected your PC"** dialog. Click **More info**, check that the
   app is "Grounder Voice" (publisher "Unknown publisher"), then **Run anyway**.
3. The installer is per-user, so there is no admin (UAC) prompt.

If **Run anyway** is missing, the PC's policy blocks unrecognized apps (Smart App Control, or a managed work PC);
the user needs a signed build or their IT admin. Tell users to download only from the project's GitHub Releases
and, if you publish them, to compare the SHA-256 (`Get-FileHash .\Grounder*.exe`). A signed build clears step 2
once the certificate has reputation (OV: after enough installs; EV or Trusted Signing: right away).

## Not tested yet

The real windows have not been opened on any machine: no GUI was driven on the host, and nothing was installed
in the VMs. A real-window check needs, per OS:

- **macOS VM**: copy the unsigned .app in, run it with `--mock-engine`, then check that the island stays on top
  of a full-screen app and on every Space, that clicking an option does not take focus from the front app (the
  front-app receipt stays the same), that clicks pass through outside the island, that ⌥Space and Esc Esc work
  while another app is focused, that screenshots leave the island out (run with `GROUNDER_VOICE_ALLOW_CAPTURE=1` to see it in VM screenshots), and that the tray menu works. Then with
  the real engine: the permission buttons open the right panes, and Quit leaves no `grounder-voice` process.
- **Windows VM**: install the CI installer, then the same checks, plus: not in Alt-Tab or the taskbar, WebView2
  does not grab focus on click, Ctrl+Alt+Space does not clash with an IME, and the mic privacy button opens
  Settings → Privacy → Microphone.
