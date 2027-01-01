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

- **Shortcut**: ⌥Space on macOS, Ctrl+Alt+Space on Windows. Settings has a key recorder that refuses system
  shortcuts (Spotlight, input switching, screenshots, Alt+Tab, …) and shows why, plus Reset. **When pressed**:
  Toggle (acts on key-down) or Hold to talk. **Esc Esc** (within 1 s) stops the running task. Esc is grabbed
  globally only while a task runs (thinking, acting, asking, speaking), so during a task a single Esc does not
  reach the front app.
- **Tray / menu bar**: Listen, Settings…, Quit.
- **Island**: a pure-black shape attached to the top edge. The design record is `DESIGN.md`.
  - On a notched MacBook the window is centred on the notch. The shell measures the notch from
    `NSScreen.safeAreaInsets` and `auxiliaryTopLeftArea`/`auxiliaryTopRightArea`; the maths is in
    `src-tauri/src/notch.rs` and is unit-tested. At rest the shape is exactly the notch.
  - Listening widens it beside the camera: a waveform on the left, an orange mic dot on the right.
  - A request drops it into a 380-wide card: your words, the current step, a 2 px progress line, Stop. Questions
    show as pills; the result shows as one line for 3 s with a green (verified) or red dot, then the shape draws
    back into the notch.
  - Without a notch (external displays, the Mac VM) it is hidden at rest and hangs from the menu bar. On Windows
    it is a plain pill on the primary monitor's top edge. The shell re-measures every 2 s and on each hotkey
    press, so plugging in a display moves it.
  - Motion is a critically damped spring (response 0.34 s) that retargets from the live size, so it can be
    interrupted. Reduced motion changes the shape in place and cross-fades the contents.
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
(cd src-tauri && cargo test)  # engine.json, sidecar spawn/stop, settings, RAM, pane allowlist, notch maths (18 tests)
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
state in light and dark: in headless WebKit (the macOS webview) on a notched and a non-notched screen, and in
Chromium (standing in for WebView2) on the Windows top edge. The preview draws a fake menu bar and notch
(`panel.html?mock=1&geo=notch|menubar|edge`). It checks that idle matches the notch exactly, the widths, the hit
rects, reduced motion, spring interruption, the task flow, Stop and Retry. It also covers First-run step by step,
Settings (recorder, conflicts, Reset, mode, Advanced), and a real WebSocket session against the Node mock. All other network requests are aborted. Screenshots land in `e2e/screenshots/`.

## Engine protocol v1 and lifecycle

Follows `docs/voice-engine-protocol.md` (branch `t3/voice-engine`, PR #63). The protocol tests include frames
copied from that doc, and the packaged engine was smoke-tested against this app's client (see below).

- Engine → app: `hello{protocol, engine_version, settings, model}`, `state{phase, detail}`, `partial{text}`,
  `turn{text}`, `plan{steps:[{id,label,status}]}`, `step{id,status,label,evidence}`, `ask{id,question,options}`,
  `done{summary,verified,answer?,outcome}`, `error{code,message,command?}`, `level{rms}`,
  `setup{item,status,progress,detail?,guide?}`, `settings{values,options}`. Extra fields (`rid`, `ms`, `paths`, ...) are ignored.
- App → engine: `listen{on}`, `ptt{down}`, `text{request}`, `answer{id, option|text}`, `stop{}`, `undo{}`,
  `settings{get|set}`, `shutdown{}`.
- The client ignores unknown or malformed frames, waits 3 s for `hello`, refuses a protocol other than 1, and
  reconnects with 250 ms → 5 s backoff, re-reading engine.json each time. While offline it keeps only the latest
  `listen` and any `settings`; a late `stop` or `answer` is never replayed. The token goes in the URL as
  `?token=` (a webview can't set headers); the webview's origin `tauri://localhost` is on the engine's allowlist.
- engine.json is read from the engine's state dir: `$GROUNDER_VOICE_STATE_DIR`, else
  `~/Library/Application Support/GrounderVoice/` (macOS) or `%APPDATA%\GrounderVoice\` (Windows).
- On launch the app reuses a live engine (engine.json's port accepts TCP), else deletes a stale engine.json and
  starts `<resources>/engine/grounder-engine serve --parent-pid <app pid>`. The engine's output goes to
  `<state dir>/logs/engine.log`. On macOS the app adds `~/.local/bin`, `/opt/homebrew/bin` and `/usr/local/bin` to
  the engine's PATH, because apps opened from the Finder get a bare PATH and the local target runs `uvx tiny-grounder`.
  An engine that dies is restarted up to 3 times. On Quit the panel sends `shutdown{}`; the app waits 1.5 s, then
  kills the engine it started. It never kills an engine it did not start.
- First-run shows the engine's `setup` items:
  - `permission.*`, with the engine's `guide` and buttons that open the matching pane;
  - `model.*` checks and downloads;
  - `ram`, `llm`, `speech` and `target`.
  It also warns when the machine has less than 16 GB of RAM.
- Settings uses the engine's keys: `target` (`local`, `mac-vm`, `win-vm`), `mic_device` (null = system default;
  options come as `{index, name, default}`), `voice_replies` (off by default until echo cancellation lands) and `learn`.

### Developer builds

A developer build drives a VM and refuses this computer until the user confirms. Two things make a build a
developer build, and either is enough:
- `GROUNDER_VOICE_DEV_TARGET=win-vm` (or `mac-vm`) at build time, baked into the binary;
- `app-dev.json` in the engine's state dir, written by `scripts/dev-config.sh <checkout> [win-vm|mac-vm]`: the
  default target, the engine's environment for the VM relay (`GROUNDER_VOICE_REPO`, `WINVM_*`, `MACVM_*`; paths and
  hosts only), extra engine args, or another engine argv (e.g. a venv's `grounder-voice`).

In a developer build:
- The engine starts with `--target <vm> --no-local`.
- Picking "This computer" in Settings shows a warning. Only **Use this computer** saves the confirmation. The
  app then restarts the engine with `--target local`, and after that without `--no-local`.
- Picking a VM again clears the confirmation.
- The island's step line adds "· on the Windows VM" while a request runs.

`grounder-voice-app --print-engine-command` prints the resolved engine command and exits without opening a window.
How to try the app: `docs/voice-app-try-it.md`.

## Build

**Engine.** Build it on the engine branch (`planner/packaging/build_engine.py` → `planner/dist/tauri/`), then
`scripts/fetch-engine.sh <that folder>`. This copies `llama-server-<triple>` and `tinyasr-helper-<triple>` to
`src-tauri/binaries/` and the `grounder-engine` onedir to `src-tauri/resources/engine/`; both are gitignored. The
build scripts then add `src-tauri/tauri.engine.conf.json` (`externalBin` + `resources`). Without the engine the app
builds and runs, and shows "Engine offline". The macOS arm64 bundle with the engine is about 160 MB (71 MB DMG).

**macOS, unsigned (dev).** `scripts/build-macos-dev.sh` → `src-tauri/target/aarch64-apple-darwin/release/bundle/`
`macos/Grounder Voice.app` and `dmg/Grounder-Voice_<v>_aarch64_unsigned.dmg`
(`GROUNDER_VOICE_DEV_TARGET=win-vm` → `..._dev-win-vm.dmg`, a developer build). `cargo tauri build --target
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

## Real-window checks in the VMs

Our own builds were installed and checked in the benchmark VMs with the mock engine: a macOS 26.6 VM (8 GB,
unsigned .app) and a Windows 11 ARM64 VM (the CI x64 installer). Input went only through tiny-grounder inside
the VM. The scripts are in `e2e/vm/` and the results in `e2e/vm/RESULTS.md`. Both VMs were cleaned up afterwards.
These checks found one real bug, now fixed: Esc Esc never armed during a task.

## Not tested yet

- **Raw mouse clicks on the island.** tiny-grounder won't click a pixel that another window covers, and its
  Accessibility press first activates the target app. So neither tool shows whether a real click on an ask
  option leaves the front app focused. Click-through outside the island is also untested.
- **A real notched screen.** The VMs have no notch, so the notch path was checked only by the inset unit tests
  and the headless screenshots against a drawn notch. How the shape lines up with a real MacBook notch (pixel
  alignment, whether the 10 pt corner radius matches the hardware) still needs a look on the device.
- **Tray menus.** The macOS menu-bar item is present and visible (as a template icon; macOS 26 hosts it in
  Control Center). The Windows icon sits in the notification-area overflow. Neither menu was opened.
- **Full-screen apps and other Spaces.** Also: an IME clash with Ctrl+Alt+Space, and capture exclusion on macOS.
  On Windows, display affinity 17 (excluded) was confirmed.
- **The real engine inside the running app.** The packaged engine was checked headless, as the app starts it:
  - the same command, args, env and origin;
  - protocol events, refusing `local` under `--no-local`, and a clean shutdown;
  - a typed "open notepad" on the Windows VM, done-verified.
  The app windows were never opened with the real engine on any machine: the restart after confirming "This
  computer", Quit, and the microphone prompt are unchecked.
- **Signed and notarized builds.** No signing identity was available; only the unsigned dev DMG was built.
