# Competitor landscape: browser and desktop computer-use tools

Date: 2026-12-06  
Branch context: `exp/model-uniqueness`  
Scope: tools an existing agent can use to operate a browser or desktop through MCP, a CLI tool surface, or a first-party model tool. Paid model APIs were not called. No benchmark runs were executed for this note.

## Executive summary

The market has moved quickly since the repository pinned `@playwright/mcp@0.0.84` and `agent-browser@0.41.2`:

1. **Playwright MCP is still the default structural browser arm**, now `0.0.86`. It remains an accessibility-snapshot/ref tool, but current snapshots can be depth-limited, subtree-scoped, saved to files, include bounding boxes, and be searched with `browser_find`. Releases since `0.0.84` mostly improved extension-session operation, visibility, snapshot naming, and robustness rather than changing the basic model.
2. **The token-efficiency frontier is moving toward small facades and batched code.** Stagehand v4's experimental agent adapter exposes only `run`, `snapshot`, and `screenshot`; Browser Use 1.x exposes a persistent Python REPL as `browser_exec`; Kitsune exposes Python plus a few recovery tools; our `run` is conceptually in this cohort, but is deliberately more constrained.
3. **agent-browser is no longer just a minimal CLI.** At `0.45.0` it is a Rust CLI/daemon plus an MCP server, persistent refs, Firefox/WebDriver BiDi support, network/state/debugging commands, plugins, skills, and cloud-provider support. The current local benchmark wrapper exposes only a small 0.41.2-era subset, so it no longer measures the product agents actually adopt today.
4. **Chrome DevTools MCP is broad but expensive as a general browser interface.** It is excellent for debugging/performance and now has input, navigation, network, memory, extension, WebMCP, PWA, and WebAuthn groups. Its tool schema is large; independent small-fixture measurements report more tool-definition characters and more model turns than Playwright MCP.
5. **Desktop computer-use is converging on the same architecture as grounder:** compact accessibility trees, stable/fail-closed refs, batched actions, post-action diffs, and screenshots only as fallback. Microsoft's Hybrid Computer Use (HCU) is the clearest direct desktop comparator and has published controlled OSWorld/Windows Agent Arena/MacAgentBench comparisons. Windows-MCP is much more mature by adoption, but its action model is lower-level.
6. **First-party model tools are not MCP competitors, but they set user expectations.** Anthropic browser/computer toolsets, OpenAI's `computer` tool, and Gemini `computer_use` all keep execution client-side. Anthropic's browser toolset is structurally closest to grounder because it reads page structure and element references; OpenAI and Gemini remain primarily screenshot/coordinate loops.
7. **Grounder's clearest differentiator is structured evidence, not generic browsing.** No mainstream competitor offers a comparable first-class `read_rows` contract: typed cells, full lossless text, stable collection identity, coverage metadata, grouping/aggregation, SQL, and completion-aware paginated population reads. Grounder's main gaps are breadth of browser operations, unproven live desktop input, lack of vision fallback, lack of network/debugging tools, security hardening/documentation, and independent benchmark evidence.

## Method and confidence

Sources are first-party repositories, package registries, official documentation, release notes, benchmark repositories/papers, and clearly marked vendor benchmark pages. Versions were checked against npm/PyPI/GitHub on 2026-12-06. Adoption numbers are volatile point-in-time signals, not quality measurements.

Terms used below:

- **Structural**: the agent reads a DOM/accessibility-tree-like text tree and acts by element reference.
- **Visual**: the agent reads screenshots and acts by coordinates.
- **Code facade**: the agent writes JS/Python/Playwright-like code in one persistent execution surface.
- **Extraction**: whether the tool has a native way to read tables/rows/structured records, rather than requiring the agent to write DOM/JS extraction itself.

## 1. Main browser tools

### Playwright MCP — current default structural baseline

- **Current version:** `0.0.86` (npm `latest`, published 2026-11-18); Apache-2.0; Node.js 20+.
- **Install:** `npx @playwright/mcp@0.0.86` or MCP config with `@playwright/mcp@latest`.
- **Tool surface:** about 25 core tools in the default surface, with opt-in capability groups. Core includes click, drag/drop, evaluate, fill form, find, dialogs, hover, navigate/back, network request inspection, press key, resize, unsafe Playwright code, snapshot, screenshot, tabs, type, upload, wait, and storage/cookie/history utilities depending on capabilities.
- **Page representation:** Playwright accessibility tree with refs. Screenshots are optional; coordinate mouse tools are opt-in with vision capability.
- **Snapshot/token behavior:** `--snapshot-mode` remains `full` by default and can be `none`; action responses therefore include a page snapshot by default. `browser_snapshot` can now be subtree-targeted, depth-limited, saved to a file, and include bounding boxes. `browser_find` searches text/regex and returns snippets with paths/refs, explicitly documented as cheaper than a full snapshot for location. Large outputs can be file links; that reduces immediate tokens but agents without filesystem access cannot transparently read them.
- **Changes since 0.0.84:** `0.0.85` reverted the 0.0.84 inert/modal snapshot filtering, retained identifying names on containers/table headers, added visible-only locator configuration, improved custom form-control labels, fixed settle hangs and non-JSON evaluation results, and added background/no-tab-group extension controls. `0.0.86` added resumable extension tab groups, named/colored extension sessions, Linux ARM64 Chrome install support, download filename collision handling, a 10-second CDP attach bound for busy pages, and small validation/fixes.
- **Structured extraction:** no table/row/query model. Agents use snapshots, `browser_find`, `browser_evaluate`, or `browser_run_code_unsafe`.
- **Action model:** one browser action per tool call, mostly ref/selector based; arbitrary Playwright code exists but is explicitly `unsafe`.
- **Desktop:** none.
- **Token-efficiency claims/evidence:** Stagehand's vendor analysis criticizes default compounding snapshots and measured 17,857 characters of tool definitions in an earlier version. WebdriverIO's independent benchmark reported 652k median tokens/task and 48% success for default Playwright MCP 0.0.83, versus 574k and 50% with `--snapshot-mode none --codegen none`, on 100 live Online-Mind2Web tasks. Hinaser's smaller local fixture benchmark measured 21.2k tool-definition characters for 25 tools at 0.0.86, 7.6 turns/task, and $0.047/task; all 108 easy fixture runs passed.
- **Maturity/adoption:** Microsoft project, about 40.6k GitHub stars and about 11.1M npm downloads/week at access time. Very high adoption; the exact download number is registry-reported and may include CI automation.

### Chrome DevTools MCP — debugging-first broad browser interface

- **Current version:** `1.15.0`; Apache-2.0.
- **Install:** `npx -y chrome-devtools-mcp@1.15.0`.
- **Tool surface:** 10 input tools (`click`, `drag`, `fill`, `fill_form`, `handle_dialog`, `hover`, `press_key`, `type_text`, `upload_file`, experimental `click_at`), 6 navigation tools, 2 emulation, 3 performance, 2 network, 10 debugging, 14 memory, 2 network-mock, 5 extension, 2 third-party developer-tool, 2 WebMCP, 4 PWA, and 1 WebAuthn tool. A slim reference exists, but the normal surface is broad.
- **Page representation:** accessibility-tree text snapshot with `uid`s; screenshots optional; DOM/CSS/console/network/performance internals exposed through DevTools.
- **Structured extraction:** no first-class rows/tables API. `evaluate_script` can return JSON and accepts element UIDs; agents can write extraction code.
- **Action model:** element `uid` actions, page-scoped IDs, optional post-action snapshot (`includeSnapshot`, default false). `fill_form` is explicitly preferred for batching form fields.
- **Desktop:** Chrome only, no native desktop. It can launch/install PWAs but does not operate arbitrary native applications.
- **Benchmarks/token evidence:** Hinaser's local fixture comparison measured 33.2k chars of tool definitions for 33 tools at 1.14.0, 8.3 turns/task, and $0.053/task against 7.6/$0.047 for Playwright MCP. AlohaJet's vendor page claims WebArena success of 51% for Chrome DevTools MCP versus 11% for Playwright MCP and 88% for AlohaJet, pooled across GPT-5-mini and Qwen3-30B; this is vendor-published, insufficiently documented for independent confirmation, and should not be treated as settled.
- **Maturity/adoption:** Google/ChromeDevTools project, about 61.3k GitHub stars and about 3.2M npm downloads/week. Strong adoption, especially for debugging/performance work.

### agent-browser — CLI-first, now multi-engine and MCP-capable

- **Current version:** `0.45.0`; Apache-2.0.
- **Install:** `npm install -g agent-browser` then `agent-browser install`; Homebrew is supported; `agent-browser mcp` starts a stdio MCP server.
- **Tool surface:** broad CLI command groups: navigation/read (`open`, `back`, `forward`, `reload`, `read`, `snapshot`, `get`, `is`), interaction (`click`, `fill`, `type`, `press`, `keyboard`, `hover`, `focus`, `select`, `check`, `scroll`, `drag`, `upload`, `mouse`, `find`), waiting, capture/PDF/recording/diffing, cookies/storage/network/settings/clipboard/eval, tabs/frames/dialogs, console/errors/highlight/inspect/trace/profiler/vitals/React/a11y, sessions/auth/profiles/consent, skills/MCP/WebMCP/flows/chat/batch/plugins, streaming/dashboard, install/connect/close. MCP has typed tools, paginated discovery, negotiation, and startup profiles; the default `core` profile is deliberately smaller than full CLI parity.
- **Page representation:** compact accessibility tree with `@eN` refs; interactive-only mode is common. Current releases add persistent refs for surviving DOM elements across same-document changes, while replaced documents/navigated iframes fail refs rather than recycling identifiers.
- **Structured extraction:** `read`, `get`, `eval`, storage/network/state commands. No typed table/row/query abstraction comparable to `read_rows`.
- **Action model:** one shell command per action in CLI mode, with preconditions and post-action verification for editable fields. Current versions support right/middle click and modifiers, form preconditions, stable error codes, closed/open shadow roots and iframes depending on engine, and semantic locators in addition to refs/selectors.
- **Browser support:** Chrome for Testing by default; attach over CDP; Firefox 150+ over WebDriver BiDi in 0.45.0; Safari/iOS/Ladybird paths exist with feature limitations; cloud providers include Browserbase, Browserless, Browser Use, Kernel, and AgentCore.
- **Desktop:** no native desktop, though specialized Electron skills exist.
- **Benchmarks:** WebdriverIO's October benchmark used agent-browser 0.38.2 and reported 735k median tokens/task, 50% success, 157s/task, and 36.5 calls/task. That is worse than Playwright MCP in that particular harness, but versions are old and the arm included its agent skill/CLI workflow rather than the newer MCP interface. No trustworthy WebArena/OSWorld result was found.
- **Maturity/adoption:** Vercel Labs project, about 55.7k GitHub stars and about 3.2M npm downloads/week. Very high recent adoption.

### Browser Use / Browser Harness — persistent Python/CDP facade and hosted agent sessions

There are three distinct products that should not be conflated:

1. **Open-source Browser Use 1.x library/CLI**, PyPI `browser-use==1.0.9` at access time, MIT. The agent writes Python into a persistent REPL with browser-harness helpers and raw CDP. The README on `main` already refers to `1.0.11`, but PyPI's latest release was `1.0.9`; treat `1.0.11` as unreleased or documentation drift until the registry catches up.
2. **Local stdio MCP** via `browser-use --cli-mcp` / deprecated `--mcp`: four client tools — `browser_exec(code)`, `browser_screenshot(full,max_dim)`, `browser_login(force)`, and `browser_feedback(message,category)`. The model writes Python; there is no MCP tool that runs the complete Browser Use agent.
3. **Hosted cloud MCP** at `https://api.browser-use.com/v3/mcp`: seven session-management tools (`run_session`, `get_session`, `send_task`, `stop_session`, `get_session_messages`, `list_sessions`, `list_browser_profiles`) that delegate whole tasks to Browser Use cloud agents. It is not a step-by-step browser interface and is not comparable to grounder without a task-level agent baseline.

The older standalone `browser-harness-mcp` exposes 23 helper tools (`browser_new_tab`, `browser_goto`, `browser_page_info`, click/type/fill/press/scroll/screenshot/tab/wait/JS/CDP/upload/http/captcha/recording helpers). Browser Harness is now described as the engine inside Browser Use; it remains MIT and useful as a real-Chrome comparison.

- **Page representation:** no snapshot-first contract in the 1.x MCP path. The model uses Python helpers, JavaScript, screenshots, or raw CDP including accessibility APIs. Actions are coordinate/helper/CDP based rather than stable semantic refs.
- **Structured extraction:** arbitrary Python/JS/CDP extraction; no typed table abstraction.
- **Desktop:** no arbitrary desktop.
- **Benchmarks/adoption:** Browser Use's own site claims 98% on Online-Mind2Web and 72.9 on its own BU Bench v2.1, but explicitly labels important numbers self-reported and judge-dependent. Independent WebVoyager reproductions historically diverge from vendor claims. The repository is very large/adopted (about 122.9k GitHub stars), but benchmark interpretation is difficult because model, cloud browser, stealth/CAPTCHA, and task delegation are inseparable from the interface.

### Stagehand / Browserbase — SDK, `browse` CLI, hosted MCP, experimental compact adapter

Stagehand also has several distinct surfaces:

1. **Stagehand SDK** `@browserbasehq/stagehand@4.5.0`, MIT. It provides AI-assisted `act`, `observe`, and schema-validated `extract` in TypeScript/Python/Go. This is an application SDK, not a direct MCP interface.
2. **Hosted Browserbase MCP** exposes six task/browser primitives: `start`, `end`, `navigate`, `act`, `observe`, `extract`. It uses Browserbase infrastructure and model-backed Stagehand operations.
3. **Self-host `@browserbasehq/mcp-server-browserbase@2.4.3`** mirrors those six tools but the repository was archived in July 2026 and is explicitly not representative of current production services.
4. **Stagehand v4 experimental CLI-agent MCP adapter** is source-built from the Stagehand repository, not a standalone package. It exposes only `run`, `snapshot`, and `screenshot`. `run` executes agent-authored JavaScript against `page`, `context`, and `browser`, or performs supported snapshot actions. This is the closest current competitor to grounder's small surface + `run` shape.
5. **`browse` CLI** (`browse@0.12.0`) is the recommended no-key local path for interactive coding agents: open/snapshot/get and related commands against local Chrome or Browserbase.

- **Page representation:** compact trimmed accessibility tree in the v4 adapter/CLI; SDK `observe` returns selectors; hosted `act/observe/extract` hide much of the page representation behind natural-language/model operations.
- **Structured extraction:** strongest non-grounder extraction story. SDK/hosted `extract` is schema-validated structured extraction, but it is model-mediated rather than deterministic typed rows/coverage. The compact adapter does not expose a row/query model.
- **Action model:** natural-language `act` in SDK/hosted MCP; snapshot IDs or JavaScript in compact adapter `run`; CLI actions through `browse`.
- **Desktop:** none.
- **Token/benchmark evidence:** Browserbase claims v4 is about 80% more token-efficient than Playwright. LangChain's WebTailBench/Deep Agents report says Stagehand tools passed 90% for $1.98 total versus Playwright MCP 78% for $26.71, with a median 117 characters per navigation versus about 17,000 for Browserbase hosted `navigate`; this is independent-ish but authored by a deep-agents integrator and is not WebArena. WebdriverIO's independent benchmark reports Stagehand 4.1.0 at 354k tokens/task, 56% success, 91s/task versus Playwright MCP 652k/48%/123s.
- **Maturity/adoption:** Stagehand about 26.3k GitHub stars and 2.35M npm downloads/week. Strong adoption, but the compact MCP adapter is explicitly experimental/source-built.

### WebdriverIO MCP — broad cross-platform automation, low-token surprise

- **Current version:** `@wdio/mcp@4.3.0`; MIT.
- **Install:** `npx -y @wdio/mcp@4.3.0`; HTTP transport also supported.
- **Tool surface:** session management, navigation, snapshot/screenshot, tabs/frames, script execution, element actions, batched `perform_actions`, cookies/storage/mocks/device emulation/extensions/cloud/mobile/Electron groups. Rarely used groups are hidden until `enable_tools`; platform-only tools appear only for matching sessions.
- **Page representation:** accessibility tree with refs, interactive elements by default; `full`, `viewport`, and `selectors` options. Mobile and Electron sessions expose accessibility-like screen trees.
- **Structured extraction:** no typed rows/query API; script execution and selectors can extract data.
- **Action model:** refs or selectors; `perform_actions` batches clicks/fills/selects/checks/key presses and returns what changed, often avoiding a separate observation.
- **Desktop/mobile:** browsers plus Electron and iOS/Android through Appium/WebDriver. It does not operate native macOS/Windows desktop applications generally, but it covers more application classes than pure browser MCPs.
- **Benchmarks:** WebdriverIO's own benchmark reports 340k tokens/task, 54% success, 114s/task for `@wdio/mcp@4.0.0`; `wdio-session` shell commands used only 168k tokens/task and 58% success. This is a project-run benchmark, but the repository publishes tasks/config/records and compares competitors under one harness.
- **Maturity/adoption:** small standalone repository (about 46 stars) but a mainstream WebdriverIO ecosystem; about 9.5k npm downloads/week.

### Firefox MCP and Kitsune — notable newer browser entrants

- **Mozilla Firefox MCP**, MIT/Apache-2.0 dual-looking repository language, `npx @mozilla/firefox-mcp@latest`, Firefox 153+. Uses WebDriver BiDi/Selenium. DOM snapshot with stable UIDs across snapshots until element removal/navigation; modules for pages/snapshot/input plus dev-oriented network/console/profiler. Still new and explicitly incomplete.
- **Kitsune**, MIT, MCP server + Firefox/Zen/LibreWolf extension. Six default code-first tools, centered on `browser_run_python`, plus tab handoff/user-help/recovery tools. Important because it optimizes for using the user's existing browser in background tabs rather than launching a separate test browser. Its `browser_run_python` is trusted local Python with host file/network access, so it is not a security boundary comparable to grounder's QuickJS sandbox.
- **Kitsune benchmark:** 20 WebArena-Pro tasks, one attempt each under Claude Code: Kitsune 11/20, Playwright MCP 0.0.83 10/20, Mozilla Firefox MCP 11/20, dh1011/firefox-mcp 10/20, EgoLite 12/20, Aside 9/19. Sixteen of twenty tasks had uniform pass/fail across tools, so this is suggestive rather than decisive. Kitsune had the lowest input on the nine shared passes (1.427M versus Playwright MCP 6.8M). Small sample; results published 2026-12-04 by the Kitsune project.

### mcp-browser-dev-tools and AlohaJet — batching and stable refs to watch

- **mcp-browser-dev-tools** (`0.5.9` npm at access time; MIT; one-star early project) batches branches/waits/checks through `run_steps` and parallel `run_tabs`. Its project benchmark of six local scenarios and six models reports all runs passing for mcp-browser-dev-tools 0.5.8, Playwright MCP 0.0.86, and Chrome DevTools MCP 1.14.0, but with 16.8s/5.5 turns/$0.042 versus 23.4s/7.6/$0.047 and 22.4s/8.3/$0.053 respectively. This is a small, easy, author-run fixture suite; useful as evidence that batching reduces turns, not as a success-rate comparison.
- **AlohaJet CLI/MCP**, Apache-2.0 CLI repository, macOS browser app. Its notable design is stable refs derived from authored name or frame-scoped XPath rather than per-snapshot minted refs. The vendor claims 88% WebArena success, 54% token savings, and large speedups, but public methodology details are incomplete and the browser ecosystem is new/proprietary beyond the CLI. Treat as a design signal, not a validated benchmark leader.

## 2. First-party model tools (not MCP, but important baselines)

### Anthropic browser use and computer use

- **Browser use:** stable client toolset `browser_toolset_20260801`. One tools entry expands to 27 default member tools plus 4 optional members. Examples include `navigate`, `read_page`, `left_click`, and `screenshot`. The host application executes every call. Claude works with both structure (accessibility tree/elements/forms/tabs) and screenshots/coordinates. Element references come from `read_page`/`find`; batch actions can combine multiple member calls in a turn. This is structurally close to grounder, but it is a model-provider tool contract rather than an MCP server usable by arbitrary agents.
- **Computer use:** stable client toolset `computer_toolset_20260801`, 17 member tools such as `screenshot`, `left_click`, `type`, and `zoom`. Screenshot/mouse/keyboard control of a host-controlled desktop; batch actions reduce round trips. Anthropic documentation stresses sandboxing, domain allowlists, and human confirmation for consequential actions.
- **Extraction:** browser toolset can read page structure/text; no typed row/query contract. Computer use is screenshot-first.
- **Benchmarks:** Anthropic model/system cards report strong OSWorld numbers for recent Claude models, but those measure model+harness rather than the tool contract alone. Do not compare them directly with MCP interface benchmarks.

### OpenAI computer use

- **Current shape:** Responses API `{"type":"computer"}` with supported GPT-6.x models. The legacy `computer-use-preview` model/tool was shut down on 2026-07-23. New integrations use batched `actions[]`; old one-action `computer_use_preview` integrations must migrate.
- **Execution:** client-side. The application supplies the browser/desktop, executes click/type/scroll/drag/key actions, and returns screenshots. OpenAI's current documentation increasingly emphasizes code-execution-style browser/desktop loops alongside the computer tool.
- **Representation/extraction:** visual screenshot plus coordinates; no structural rows. Any DOM/accessibility extraction is the host integration's responsibility.
- **Benchmarks:** OpenAI reports GPT-6 Astra at 72.6% OSWorld 2.0 offline partial score in a latency simulation at about 40 minutes/task. This is vendor-reported model performance, not MCP-interface evidence.

### Google Gemini computer use

- **Shape:** `computer_use` tool with target environment `browser`, `mobile`, or `desktop`; client executes actions and returns screenshots. Gemini 4/3.x responses can include an `intent` field and a safety decision; prompt-injection screenshot scanning is available as an opt-in.
- **Representation/extraction:** screenshot/coordinate-first; no structural rows.
- **Benchmarks:** Google self-reports strong OSWorld-Verified results for Gemini 3.x models (for example 83.0 for Gemini 3.6 Flash in secondary benchmark trackers). Again, these are model/harness results rather than evidence about a reusable MCP interface.

## 3. Desktop and OS accessibility tools

### Microsoft Hybrid Computer Use (HCU) — closest desktop architecture comparator

- **License/install:** MIT; build from source with Go 1.22+ and native platform providers. MCP executable `computer-use`; Linux X11, macOS 14+, Windows 10/11.
- **Tool surface:** exactly two MCP tools, `AX` and `GUI`, beside the agent's ordinary shell/file tools. `AX` reads a compact accessibility working tree with refs (`a1`, `w1`, `r12`), batches up to 64 actions with in-call waits, and returns a tree diff. `GUI` takes full screenshots/zooms and sends batched pointer/keyboard input.
- **Representation/extraction:** compact AX tree plus visual fallback. No structured table/row query model, but AX trees preserve semantic controls and diffs.
- **Safety/identity:** live target and layout guards reject stale planned actions before input. Refs stay bound to windows and fail stale rather than rebind.
- **Benchmarks:** controlled same-model/interface comparisons against CUA Driver report OSWorld 2.0 72.37% partial versus 68.82; OSWorld 1.0 70.13% versus 62.47 with 59.1% lower cost; Windows Agent Arena 80.86% versus 71.89 with 50.6% lower cost; MacAgentBench UI subset 25/28 versus 24/28; WeaveBench 53.25% versus 46.37. These are Microsoft Research results, but methodology is unusually relevant because only the computer-use interface changes.
- **Maturity:** very new and small by GitHub adoption (about 91 stars), but strategically important because Microsoft is validating grounder-like design principles at desktop scale.

### CursorTouch Windows-MCP — adopted Windows-native baseline

- **Current version:** PyPI `windows-mcp==0.9.1`; MIT; Windows 10/11, Python 3.14+; `uvx windows-mcp serve`.
- **Tool surface:** application launching/window control, state capture, mouse/keyboard input, scrolling, clipboard, shell/file utilities depending on configuration. State tool has a browser `use_dom=True` mode filtering browser chrome and exposing web content for Chrome/Edge/Firefox.
- **Representation:** UIA-based interactive element state plus screenshots; lower-level than grounder records. DOM mode is useful for web pages but not a typed collection model.
- **Extraction:** no first-class typed rows/coverage/query model.
- **Action model:** mostly direct input/UI automation, typically one operation per call; latency advertised around 0.2–0.5s/action. No evidence of a compact batch/diff contract comparable to HCU.
- **Benchmarks:** no rigorous OSWorld/Windows Agent Arena result found for Windows-MCP itself. Adoption is substantial: repository claims 2M+ users through Claude Desktop Extensions and has about 12.5k GitHub stars.

### macOS accessibility MCP ecosystem

No dominant winner yet. Notable options:

- **`macos-computer-use-kit` PyPI 0.3.3**, MIT. AX-first macOS MCP+CLI, stable refs, diffs, verified background input, Unicode typing, menus/windows/apps, screenshots/set-of-mark fallback, on-device OCR, safety policy. Early (about 10 GitHub stars) but conceptually close to grounder's macOS direction.
- **`iamngoni/mac-computer-use`**, native signed Swift app/MCP relay. AX tree plus screenshot pixels, background input, permission attribution to the app rather than every client, fail-closed identity. Open alternative positioning; maturity uncertain.
- **`tmc/axmcp`**, MIT. Three MCP servers: open macOS AX primitives, Xcode/simulator tooling, and a Codex-compatible computer-use surface. Accessibility-first with OCR fallback; small adoption.
- **`msorvig/a11y-mcp`**, macOS 13+/Swift 6, simple inspection/action tools with role-validated path addressing. No license metadata was visible in GitHub API at access time; use caution.
- **`MikkoParkkola/axterminator`** advertises 62–84 tools including UI, shell/files/HTTP/audio/camera/spaces. Capability-rich but broad attack surface; not a natural minimal-tool comparison.

### openJiuwen Computer Use

Apache-2.0, cross-platform macOS/Windows/Linux computer-use engine. Accessibility-tree first with screenshots, Python SDK and MCP. Its MCP shape is a single `computer_use(title, code)` tool running Python against a `Computer → App → Element` API with persistent variables. It is another data point favoring persistent code facades over one-action-per-call. Adoption is small and benchmark evidence was not found.

## 4. Comparison with tiny-grounder

### Current grounder surface assessed

From `grounder_tool/server/mcp_app.py`, `runs/tool-v2/round5.md`, and `runs/tool-v2/round6.md`:

- `snapshot`: compact page state, navigation, controls, named collections, one sample row, refs, budgeted output.
- `open`: direct URL/app/window or visible-navigation destination path, optional sort/filter view state, arrival receipt.
- `find`: grep controls/navigation/collection rows, compact matches, refs/handles, copyable next call.
- `act`: one ref-based action, stale-ref fail-closed validation, compact post-state receipt.
- `read_rows`: typed rows, filters, grouping, measures, sorting, visible/traversed populations, read-only SQL, full lossless authoritative cell text, typed values for currency/rating/units, coverage metadata, stable collection identity.
- `run` in full profile: sandboxed async QuickJS with `open`, `snapshot`, `rows`, static same-origin `fetchRows`, checkpoints, fill-only `act`, and read-only guarded `page.evaluate`; explicit script/time/memory/result/operation limits.
- `done`: tagged terminal result with schema validation and correction envelopes.
- Errors are structured and recovery-oriented (`reason`, `corrected_call` or valid options/candidates).
- Web adapter is real Playwright. macOS AX and Windows UIA share the records model; current capability maps expose semantic actions such as click/fill/check/scroll where validated, but no screenshots and no coordinate input. The macOS adapter is live; Windows is fixture/live-shell work that still needs real Windows validation.

### Feature matrix

Legend: **yes** = first-class/current; **partial** = possible but not first-class or constrained; **no** = absent/not found. Benchmark cells are not directly comparable across rows.

| Tool | Interface | Representation | Structured rows/extraction | Action batching | Desktop | Token/cost evidence | Published success evidence |
|---|---|---|---|---|---|---|---|
| **tiny-grounder** | MCP, 6–7 tools | compact semantic snapshot + typed collections | **yes: lossless typed rows, SQL, aggregation, coverage, stable collection identity** | partial: batch fill in `run`; most UI actions one/call | partial: macOS AX actions, Windows UIA young; no screenshots/coordinates | internal schema cost down 24.1% in round 5; no independent public benchmark yet | internal WebArena receipts/replays only; no published public benchmark yet |
| Playwright MCP 0.0.86 | MCP, ~25 core + caps | aria snapshot refs, optional screenshot | no; evaluate/code only | partial: fill form; unsafe arbitrary code | no | 652k tokens/task default in WebdriverIO benchmark; compact 574k | 48–50% Online-Mind2Web in WebdriverIO harness; author-run but comparative |
| Chrome DevTools MCP 1.15.0 | MCP, very broad | a11y snapshot uids + screenshots + DevTools data | no; JS eval only | yes: `fill_form`; limited batching otherwise | no | 33.2k tool-definition chars; $0.053/task in small fixture benchmark | no robust public WebArena evidence found |
| agent-browser 0.45.0 | CLI + MCP | compact a11y `@eN` refs, persistent where surviving | no typed rows; read/get/eval/state | partial: flows/batch, but normal use often one shell command/action | no native desktop | 735k tokens/task at 0.38.2 in WebdriverIO harness; likely stale for 0.45 | 50% Online-Mind2Web at 0.38.2 in that harness |
| Browser Use local MCP 1.x | MCP, 4 tools | no canonical snapshot; Python/helpers/CDP/screenshot | arbitrary code only | yes: arbitrary Python batch/loops | no | strong claimed efficiency, but not independently comparable | vendor/self-reported open-web results; methodology concerns |
| Stagehand v4 adapter | MCP, 3 tools | compact aria snapshot + screenshot | SDK `extract` strong/schema-validated; adapter deterministic rows absent | yes: arbitrary JS in `run` | no | 354k tokens/task, 56% success in WebdriverIO benchmark; vendor claims 80% token reduction | LangChain reports high WebTailBench/HardBench results; not WebArena |
| Hosted Browserbase MCP | hosted MCP, 6 tools | mostly hidden behind natural-language act/observe/extract | yes: schema extraction, model-mediated | partial | no | not directly comparable; includes model mediation/cloud | no like-for-like interface benchmark found |
| WebdriverIO MCP 4.3.0 | MCP, broad/gated | a11y refs, optional selectors/full/viewport | no | yes: `perform_actions` | partial: Electron/mobile, not general desktop | 340k tokens/task, 54% success at 4.0.0 | same WebdriverIO benchmark |
| Kitsune | MCP, 6 default tools | browser extension/DOM through Python facade | arbitrary Python | yes: trusted Python | no | 1.427M input on shared passes versus Playwright 6.8M in small author benchmark | 11/20 versus Playwright 10/20 on WebArena-Pro sample; author-run |
| Anthropic browser toolset | model toolset, 27+4 members | structure + refs + screenshots | no typed rows | yes: batched member calls | browser-only | n/a | model-level, not interface-level |
| Anthropic computer toolset | model toolset, 17 members | screenshots/coordinates | no | yes | yes, host-controlled desktop | n/a | strong model-level OSWorld results, not interface evidence |
| OpenAI computer | model tool | screenshots/coordinates | no | yes: batched actions | yes, host-controlled desktop | n/a | vendor OSWorld model results |
| Gemini computer_use | model tool | screenshots/coordinates | no | model-generated actions | browser/mobile/desktop host environments | n/a | vendor OSWorld model results |
| HCU | MCP, 2 tools (`AX`, `GUI`) + shell | compact AX refs/diffs + screenshot fallback | no typed rows | yes: up to 64 AX actions and batched GUI input | yes: Linux/macOS/Windows | 46–59% cost reductions reported against CUA Driver | strong controlled interface comparison across OSWorld/WAA/MacAgentBench/WeaveBench |
| Windows-MCP | MCP | UIA state + screenshots; DOM mode for browsers | no | mostly no | yes: Windows | no robust public token evidence | no rigorous public OSWorld/WAA result found |
| macos-computer-use-kit | MCP/CLI | compact AX refs/diffs + OCR/screenshot fallback | no typed rows | partial/unclear | yes: macOS | no public evidence found | no public benchmark found |

### Where grounder is genuinely differentiated

1. **Structured evidence is first-class.** Competitors either expose generic page trees/screenshots or delegate extraction to natural-language/model code. Grounder's `read_rows` is deterministic, typed, SQL-capable, coverage-aware, and identity-stable.
2. **Complete populations are explicit.** Static same-origin pagination indexing and coverage metadata are stronger than “agent scrolls/clicks next and remembers rows.” This matters for exact answers and aggregates.
3. **Post-state receipts are designed for token economy.** Playwright's full automatic snapshots are expensive; many tools now suppress them. Grounder's compact receipts preserve only relevant changed evidence.
4. **Recovery is part of the tool contract.** Corrected calls, candidates, interpreted aliases, and fail-closed refs are more agent-friendly than raw framework exceptions.
5. **Cross-web/desktop records are strategically right.** HCU's results validate the accessibility + batching + diff direction. Grounder already has a shared records core rather than separate web/desktop abstractions.
6. **A constrained `run` is a defensible middle ground.** Browser Use/Stagehand/Kitsune show demand for batching and loops. Grounder's sandbox, capability denial, operation limits, and receipts are more conservative than trusted arbitrary Python/JS.

### Honest gaps and risks

1. **No independent public benchmark evidence.** The internal rounds are strong engineering evidence, but outsiders cannot yet compare success/cost against Playwright MCP, agent-browser, Stagehand, or HCU.
2. **Generic browser breadth is narrow.** Missing or limited tabs, frames, dialogs, downloads/uploads, cookies/storage, network inspection, screenshots/vision, keyboard/mouse primitives, iframe/shadow DOM edge behavior, session persistence, and cloud browsers. Some may be deliberately out of scope, but agents expect them.
3. **Structured extraction is web/data-centric.** It is unclear how well the collection model covers canvas, rich text editors, visualizations, non-tabular cards with sparse markup, shadow DOM, and highly dynamic grid editors.
4. **Desktop remains unproven.** macOS input exists through validated AX actions, but screenshots/coordinate fallback are absent; Windows UIA needs live Windows validation. HCU already publishes cross-platform results.
5. **No visual fallback.** AX/DOM-first is cheaper and more reliable when available, but canvas, games, images, custom-drawn UI, and inaccessible Electron/Chromium content still need screenshots/OCR/vision.
6. **Action batching is narrower than the market direction.** `run` permits fill-only writes. HCU batches up to 64 actions; Stagehand/Browser Use permit arbitrary code; mcp-browser-dev-tools batches branching steps. Grounder must prove safety without losing too much efficiency.
7. **Security story needs external-facing precision.** QuickJS is sandboxed and host callbacks are constrained, but `page.evaluate` static denial is explicitly conservative rather than proof. Browser/network/page content remains adversarial. Competitors increasingly document threat models and approval boundaries.
8. **Refs and identity claims need adversarial testing.** Persistent/stable refs are now an industry race: agent-browser, Firefox MCP, AlohaJet, HCU, and grounder all attack stale identity differently. Grounder should publish replay/eviction/rebinding evidence.
9. **Small-model story is not yet comparative.** The planned in-tool CPU model may help ranking/navigation, but current competitors mostly rely on the host model. The benchmark must separate interface gain from model gain.
10. **No cloud/stealth/CAPTCHA story.** Browser Use and Browserbase solve operational problems grounder does not attempt. Benchmarks should avoid crediting stealth infrastructure as interface quality.

## 5. Recommended head-to-head arm set

### Wave 1: web, highest decision value

Use the existing `demo/cli_bench` owner-browser/HAR/single-tab/logging architecture. Keep the same agent, model, prompt, task set, repeat count, start state, owner settle rule, token estimator, and done grading. Report both interface tokens/cost and adjusted latency (`wall_seconds_without_harness`).

#### Arm A — Playwright MCP stock, upgraded

- **Version:** `@playwright/mcp@0.0.86`
- **Status:** already supported architecturally as `pw-mcp`; repository pin is stale at 0.0.84.
- **Flags:** `--cdp-endpoint ENDPOINT --timeout-settle 0`
- **Fair-use notes:** keep stock tools/schemas. Continue omitting `browser_run_code_unsafe` and unsafe arbitrary evaluation in the direct arms, because the harness cannot enforce element safety or single-tab isolation through arbitrary code. Record this clearly; it makes the arm less capable than real-world stock use but keeps browser ownership/fairness invariant.
- **Adapter work:** update `PW_VERSION`, install pin, verification expectations, and `PW_PAGE_CHANGING` for any new tools. Re-run `tools.verify_competitors`.

#### Arm B — Playwright MCP compact, upgraded

- **Version:** `@playwright/mcp@0.0.86`
- **Status:** already supported as `pw-mcp-compact`; pin stale.
- **Flags:** `--cdp-endpoint ENDPOINT --timeout-settle 0 --snapshot-mode none`
- **Prompt:** explicitly prefer `browser_snapshot(depth=3)`, subtree snapshots, and `browser_find`.
- **Why:** isolates automatic-snapshot cost from the underlying accessibility/action implementation. This is the cleanest token-efficiency baseline.

#### Arm C — agent-browser current CLI core

- **Version:** `agent-browser@0.45.0`
- **Status:** already supported architecturally as `agent-browser`; repository pin/wrapper is stale at 0.41.2 and exposes only a subset.
- **Invocation:** existing wrapper style: `--config EMPTY_JSON --session UNIQUE --cdp ENDPOINT`; keep `AGENT_BROWSER_NO_VERSION_CHECK=1`, unique namespace/socket directory.
- **Surface decision:** continue mapping a fixed core subset (`snapshot -i -c`, click/fill/select/press/open/back/get text) for comparability, but add a second experimental arm only if needed for current capabilities. Do not silently call the old subset “agent-browser 0.45” without documenting the subset.
- **Fair-use notes:** reject non-`@eN` refs in the wrapper as today unless intentionally measuring semantic locators. Take a fresh snapshot after navigation/DOM change, matching current product guidance. Verify persistent-ref behavior does not violate benchmark assumptions.
- **Adapter work:** update `AB_VERSION`, command availability, error-code parsing, Firefox irrelevant because owner browser is Chromium/CDP, and ref invalidation expectations.

#### Arm D — WebdriverIO MCP

- **Version:** `@wdio/mcp@4.3.0`
- **Status:** not currently supported.
- **Why include:** it beat Playwright MCP on tokens and success in the WebdriverIO project benchmark and supports batched `perform_actions` without arbitrary free-form code.
- **Adapter needed:** generic stdio MCP child proxy, same as Playwright, plus:
  - launch/attach configuration that connects to the harness-owned Chromium CDP endpoint or a WebDriver endpoint bridged to it;
  - tool inventory/classification into read/action/unknown;
  - single-tab restrictions and HAR compatibility tests;
  - tool prompt/hints that prefer `snapshot`, `perform_actions`, and no screenshots unless needed;
  - safety mapping for refs/selectors; conservative rejection of `execute_script` in the first fair arm.
- **Fallback if attach is impractical:** run `@wdio/mcp` as a reference arm in its own browser, without HAR exact equality, and label it non-isomorphic. Do not mix those latency/token results into the primary table without a caveat.

#### Optional challenger — Chrome DevTools MCP

- **Version:** `chrome-devtools-mcp@1.15.0`
- **Status:** not currently supported.
- **Why optional:** high adoption and broad debugging tools, but likely schema/token-heavy for task completion. It is valuable if the product claim includes “smaller tool surface,” less valuable if the main claim is task success.
- **Adapter needed:** same generic stdio proxy; identify browser attach flags/configuration; restrict to input/navigation/snapshot/evaluate subset if full 60+ tool surface makes the comparison a schema-cost triviality. Run both full-surface and slim/subset surfaces if resources permit.

#### Defer from wave 1

- **Stagehand compact adapter:** architecturally important but source-built/experimental and `run` executes arbitrary JS in a browser extension service worker. A fair harness needs browser ownership, safety, and possibly Browserbase/local attachment answers first. Benchmark in wave 2 as a “code facade” arm.
- **Browser Use `--cli-mcp`:** similarly important, but `browser_exec` is arbitrary Python/CDP and browser ownership/attach semantics differ. Include in wave 2 as an unconstrained-code baseline, not in the first controlled interface comparison.
- **Hosted Browserbase/Browser Use cloud MCP:** not interface-comparable. They include cloud infrastructure, model mediation, stealth/CAPTCHA, and task delegation.
- **Kitsune/AlohaJet/mcp-browser-dev-tools:** promising but lower maturity/author-run evidence. Re-evaluate after wave 1.

### Wave 2: code-facade comparison

Once the harness can honestly account for arbitrary-code arms:

1. `grounder-mcp` full profile with constrained `run`.
2. Stagehand v4 adapter at a pinned commit plus `@browserbasehq/stagehand@4.5.0` dependency state, `STAGEHAND_BROWSER=local`, tools `run/snapshot/screenshot`.
3. Browser Use `browser-use==1.0.9 --cli-mcp` (or the actually released exact 1.x pin at run time), tools `browser_exec/browser_screenshot`.
4. Optional Playwright MCP unsafe-code arm, clearly labeled.

Fairness requirements:

- same browser owner, HAR routes, task state, settle, and tab rules;
- static capability restrictions disclosed per arm;
- no network egress beyond the task/HAR;
- count stdout/code tokens and all returned page evidence;
- separate “interface capability” from “agent wrote good code” variance by repeating tasks and fixing the host model/prompt;
- log whether code used APIs unavailable to the other arms.

### Wave 3: desktop comparison

Do not force desktop competitors through the current web `demo/cli_bench`. Build a desktop task harness with fresh OS state, deterministic app fixtures, human-visible VM, action verification, and rollback.

Priority desktop arms:

1. **HCU pinned commit/version** — direct architecture comparator; Linux first for OSWorld reproducibility, then macOS/Windows.
2. **Windows-MCP `0.9.1`** — adoption baseline on Windows tasks.
3. **macos-computer-use-kit `0.3.3`** or `iamngoni/mac-computer-use` — macOS AX comparator; choose after a small capability smoke test.
4. **Anthropic/OpenAI/Gemini computer-use loops** — only as model-level references, not MCP-interface competitors. They require paid model APIs and separate harnesses, so they are outside the current no-paid-API constraint.

Minimum desktop adapter work for grounder before claiming parity:

- live macOS action matrix beyond fixture-oriented tests;
- real Windows VM validation of UIA adapter/open/action lifecycle;
- screenshot/OCR fallback decision;
- cross-window/modal/focus guards comparable to HCU;
- native menu/command policy;
- task reset/rollback and safety attestation.

## 6. Product implications

1. **Lead with structured evidence and completion, not “another accessibility snapshot.”** Many tools now have compact trees and refs; few can answer “all rows, exact values, complete coverage, prove it.”
2. **Adopt batching where safe.** The market is validating that model round trips dominate cost. Extend `run` carefully beyond fill-only writes only with replayable preflight, post-state verification, and per-operation rollback/stop semantics.
3. **Publish a reproducible comparison.** The strongest near-term credibility artifact is not a claim but a pinned arm set, task artifacts, logs, token accounting, and replay procedure.
4. **Treat HCU as the desktop design bar.** Two tools, compact AX, batching, diffs, stale guards, and published interface-controlled gains are exactly the evidence grounder needs to match or refute.
5. **Do not chase schema breadth blindly.** Chrome DevTools MCP shows breadth is useful for debugging but costly as a general agent interface. Grounder should add capabilities behind small composable tools or constrained `run` operations rather than expanding to dozens of schemas.
6. **Add a documented threat model.** Users will compare trusted Python in Kitsune/Browser Use, arbitrary JS in Stagehand/Playwright, browser-wide access in Chrome DevTools, and grounder's sandbox. A crisp security posture is a feature.
7. **Prioritize live desktop validation over more web extraction sophistication.** HCU and Windows-MCP make desktop the differentiating battleground; grounder's shared-records desktop story is promising but currently behind in evidence.

## 7. Source register

All URLs accessed 2026-12-06.

### Packages, repositories, and first-party docs

- Playwright MCP npm: https://www.npmjs.com/package/@playwright/mcp — accessed 2026-12-06
- Playwright MCP README/source: https://github.com/microsoft/playwright-mcp — accessed 2026-12-06
- Playwright MCP v0.0.85 release: https://github.com/microsoft/playwright-mcp/releases/tag/v0.0.85 — accessed 2026-12-06
- Playwright MCP v0.0.86 release: https://github.com/microsoft/playwright-mcp/releases/tag/v0.0.86 — accessed 2026-12-06
- Chrome DevTools MCP repository: https://github.com/ChromeDevTools/chrome-devtools-mcp/ — accessed 2026-12-06
- Chrome DevTools MCP tool reference: https://github.com/chromedevtools/chrome-devtools-mcp/blob/main/docs/tool-reference.md — accessed 2026-12-06
- agent-browser repository/README: https://github.com/vercel-labs/agent-browser — accessed 2026-12-06
- agent-browser changelog: https://github.com/vercel-labs/agent-browser/blob/main/CHANGELOG.md — accessed 2026-12-06
- agent-browser command/MCP docs: https://agent-browser.dev/commands#mcp-server — accessed 2026-12-06
- Browser Use repository: https://github.com/browser-use/browser-use — accessed 2026-12-06
- Browser Use MCP docs: https://docs.browser-use.com/open-source/mcp — accessed 2026-12-06
- Browser Use migration docs: https://docs.browser-use.com/open-source/migrating — accessed 2026-12-06
- Browser Use hosted MCP docs: https://docs.browser-use.com/cloud/guides/mcp-server — accessed 2026-12-06
- Browser Harness MCP docs: https://github.com/browser-use/browser-harness/blob/main/docs/MCP.md — accessed 2026-12-06
- Stagehand repository: https://github.com/browserbase/stagehand/ — accessed 2026-12-06
- Stagehand CLI-agent MCP docs: https://docs.stagehand.dev/v4/integrations/cli-agents/overview — accessed 2026-12-06
- Browserbase self-hosted MCP repository: https://github.com/browserbase/mcp-server-browserbase/ — accessed 2026-12-06
- Browserbase MCP introduction: https://docs.stagehand.dev/v3/integrations/mcp/introduction — accessed 2026-12-06
- WebdriverIO MCP repository: https://github.com/webdriverio/mcp — accessed 2026-12-06
- Mozilla Firefox MCP: https://github.com/mozilla/firefox-mcp — accessed 2026-12-06
- Firefox MCP tools: https://github.com/mozilla/firefox-mcp/blob/HEAD/docs/tools.md — accessed 2026-12-06
- Kitsune repository: https://github.com/junyeong-nero/kitsune — accessed 2026-12-06
- Kitsune tools: https://junyeong-nero.github.io/kitsune/docs/tools/ — accessed 2026-12-06
- AlohaJet CLI repository: https://github.com/AlohaBrowser/alohajet-cli — accessed 2026-12-06
- Anthropic browser use docs: https://platform.claude.com/docs/en/agents-and-tools/tool-use/browser-use-tool — accessed 2026-12-06
- Anthropic computer use docs: https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool — accessed 2026-12-06
- OpenAI computer use guide: https://developers.openai.com/api/docs/guides/tools-computer-use — accessed 2026-12-06
- OpenAI computer-use migration/integration: https://developers.openai.com/api/docs/guides/tools-computer-use-integration — accessed 2026-12-06
- OpenAI computer-use-preview model page: https://developers.openai.com/api/docs/models/computer-use-preview — accessed 2026-12-06
- Gemini computer use docs: https://aistudio.google.com/docs/computer-use — accessed 2026-12-06
- HCU repository: https://github.com/microsoft/Hybrid-Computer-Use — accessed 2026-12-06
- HCU project page: https://microsoft.github.io/Hybrid-Computer-Use/ — accessed 2026-12-06
- HCU MCP docs: https://github.com/microsoft/Hybrid-Computer-Use/blob/main/docs/MCP.md — accessed 2026-12-06
- Windows-MCP repository: https://github.com/CursorTouch/Windows-MCP — accessed 2026-12-06
- windows-mcp PyPI: https://pypi.org/project/windows-mcp/ — accessed 2026-12-06
- macos-computer-use-kit repository: https://github.com/Sur-Cai/macos-computer-use-kit — accessed 2026-12-06
- mac-computer-use repository: https://github.com/iamngoni/mac-computer-use — accessed 2026-12-06
- axmcp repository: https://github.com/tmc/axmcp — accessed 2026-12-06
- a11y-mcp repository: https://github.com/msorvig/a11y-mcp — accessed 2026-12-06
- openJiuwen computer-use repository: https://github.com/openJiuwen-ai/computer-use — accessed 2026-12-06

### Benchmarks and claims

- WebdriverIO browser agent benchmark: https://github.com/webdriverio/benchmark — accessed 2026-12-06
- WebdriverIO 2026-10-09 run report: https://github.com/webdriverio/benchmark/blob/main/results/2026-10-09-run-37883072636/report.md — accessed 2026-12-06
- Stagehand token-use analysis: https://www.stagehand.dev/blog/playwright-mcp-token-usage — accessed 2026-12-06
- LangChain browser-use optimization results: https://www.langchain.com/blog/how-we-optimized-browser-use-for-deep-agents — accessed 2026-12-06
- Kitsune benchmark: https://junyeong-nero.github.io/kitsune/docs/benchmark/ — accessed 2026-12-06
- mcp-browser-dev-tools comparison: https://hinaser.github.io/mcp-browser-dev-tools/comparison.html — accessed 2026-12-06
- mcp-browser-dev-tools performance history: https://github.com/Hinaser/mcp-browser-dev-tools/blob/HEAD/PERFORMANCE.md — accessed 2026-12-06
- AlohaJet benchmark claims: https://alohajet.com/benchmarks/ — accessed 2026-12-06
- Browser Use best web agents/self-reported claims: https://browser-use.com/best-web-agents — accessed 2026-12-06
- HCU paper: https://arxiv.org/abs/2610.41432 — accessed 2026-12-06
- HCU paper HTML/results context: https://arxiv.org/html/2610.41432 — accessed 2026-12-06
- OSWorld-MCP benchmark: https://osworld-mcp.github.io/ — accessed 2026-12-06
- OSWorld-MCP paper: https://arxiv.org/abs/2510.24563 — accessed 2026-12-06
- OSWorld 2.0 paper: https://arxiv.org/html/2606.29537v1 — accessed 2026-12-06
- OpenAI GPT-6 Astra launch benchmark claims: https://openai.com/index/gpt-6-astra/ — accessed 2026-12-06
- MacAgentBench paper: https://aclanthology.org/2026.emnlp-main.2451/ — accessed 2026-12-06

## 8. Explicit uncertainties

- npm/PyPI versions move quickly; exact pins above are correct at access time, but Browser Use's `main` README already references a version not visible as latest on PyPI.
- GitHub star counts and npm weekly downloads are point-in-time registry/API values and can be inflated by CI mirrors or package-install automation.
- Many benchmark numbers are vendor- or project-run. Only WebdriverIO and HCU publish enough comparative harness detail to be useful, and even they measure different task distributions.
- No public evidence was found that Chrome DevTools MCP, Windows-MCP, or the current agent-browser 0.45 MCP surface has a rigorous WebArena/OSWorld result.
- The exact runtime flags for attaching WebdriverIO MCP and Chrome DevTools MCP to the harness-owned CDP browser need implementation verification before committing to wave 1 dates.
