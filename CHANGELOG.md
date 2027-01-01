# Changelog

## Unreleased

- Mac opens count the first fresh accessibility walk toward settling time. The walker skips redundant role and action queries and reports explicit menu checkmarks separately from highlights.
- Finder checks selected items and destination conflicts before pasting. An unverified transfer stops dependent steps, including moves where only arrival is observed.
- An expired Claude login stops a benchmark sweep. Resume can replace a refusal only with confirmed zero usage.

- Windows checks the foreground window once per inventory. When Windows reports no foreground window, unrelated windows no longer all appear active.
- Mac search keeps disabled controls visible without suggesting a click. After a full timeout, one identical retry within two seconds can skip another wait if a fresh check confirms the same disabled control and unchanged page. An explicit wait resets this behavior.
- Linked row reads use completion spacing to recognize queued requests even when the first two timings are inconclusive. Failed or incomplete batches do not establish that pattern.
- A misspelled action can no longer match an unlabeled button. Explicit refs still work for those controls.
- On macOS, standalone waits, screenshots and OCR now use the desktop read path. A wait could previously click an unlabeled control.
- Desktop clicks can target a unique visible control by exact label, including controls that appear midway through a batch. Ambiguous labels and known incomplete trees require a ref.
- Explorer checks for new destination paths after paste and source disappearance after moves. Unverified transfers stop dependent batch steps and list the unresolved files.
- Broad sorted searches can suggest a text predicate when a single suitable column is available. The caller chooses whether to apply it.
- macOS provides observation steps for blocked sheet controls and missing screenshot coordinates.
- Adding a final desktop read no longer redirects earlier keyboard input. Failed waits retain completed steps, and compact macOS batches no longer hide the first full state receipt.
- Explorer checks live filename collisions without indexing unrelated files for every selected row.
- A text wait that times out now stops the batch before dependent input. The first poll reads the target once, including on a cold start.
- The web `run` tool can open a known URL and read a table in one call with [`openRows`](docs/batch-efficiency.md). The read stays on the returned tab and requires a successful arrival.
- Explorer checks filenames against shell identities and skips scrolling when every target is already identified. Windows batches avoid repeated window discovery for keys on a pinned window.
- Compact macOS receipts share duplicate control details while retaining changes, current refs and distinct state.
- Web actions avoid unused browser handles and record input timing alongside the initial page state. Broad ranked searches distinguish site search terms from explicit row filters.
- Windows avoids repeated activation and focus work when the foreground window and target are confirmed. macOS action receipts expose operations for newly visible controls.
- Finder can extend a partial file selection and rechecks the group before a transfer. Interactive macOS OCR labels fast results when accurate recognition stalls.
- Windows snapshots prioritize the editable filename in crowded file dialogs. Text reads retain empty documents, line counts and final newline state.
- Opening a macOS app by name can reopen its closed window when the titles match. Explicit window and process targets stay pinned.
- Row queries report missing columns together and identify constraints omitted from a suggested discovery read.
- Desktop action batches can end with a snapshot, text search, screenshot or OCR read. Invalid read arguments stop the batch before any action runs. A failed read leaves completed action receipts intact.
- macOS receipts repeat fewer instructions and suggest how to inspect a control covered by another window. Windows distinguishes observed state from verified effects, identifies read-only fields and stops incomplete document searches without choosing a partial match.
- Web snapshots prioritize a visible search input on crowded pages. Paginated reads preserve completed pages across timeouts and report gaps that prevent a definitive ranking.
- Benchmark runners preserve interrupted launch evidence and reject incomplete official score sets.
- Benchmarks: a 30-task macOSWorld port (`demo/macapps/macosworld.json`, 29 runnable) on a generic `shell_grade` checker, with `--task-file` in the macOS bench, and its five-tool results in the README.
- Web: `done` blocks a SUCCESS answer with empty data or an absence sentence once when NOT_FOUND fits, flags finishing on a listing after opening one of its items, asks for a missing typed answer or a wrong-shape answer with a blocked receipt and a corrected example instead of ending the session, and no longer asks to confirm the final page. Navigating batches return a short arrival receipt, a ref-less first click attaches a snapshot, `read_rows` waits briefly for a collection that loads after a click, reports overlapping pages only when a page-size control exists, and date columns accept month/year text filters.
- macOS: open apps that have no window, type newlines and tabs as real keys, re-read pages that change while loading, read and set slider values with named ends, name SwiftUI switches by their row, select off-screen rows by key, report windows an action opens and pastes that change nothing, and add Finder select/move/copy/new-folder operations.
- Windows: Win-key chords and the Taskbar surface, shell `open` targets (Settings, File Explorer, known folders), context menus through "Show more options", multi-stroke key chords, keyboard menu walks for self-drawn menubars, modal dialog reporting and routing, several `click_at` steps per screenshot, pixel-change progress, and a one-time hold at `done` when a document shows unsaved changes.

## 0.2.0 - 2026-12-21

- Windows UIA: smaller per-turn output (post-state deltas, deduplicated control examples, compact receipts and errors, a 600-element snapshot budget) and live-tested app workflows in Explorer, Notepad, Paint, Registry Editor, Services, Event Viewer, 7-Zip, VLC and LibreOffice. On the 21-task Windows benchmark it matches Windows-MCP on success with 27% less time and 11% lower cost.
- macOS AX and web output are unchanged by the Windows work; UIA-only compaction is gated to UIA surfaces.
- README: macOS and Windows app benchmark results against popular desktop MCP servers.
- Windows UIA: bulk-cached extraction, stable window/control resolution, native state exposure and modal-safe actions make Notepad, Explorer, Settings and WinForms automation pass live checks with sub-second typical latency.
- Expose web and native desktop control through one default server. Refs infer their platform, ambiguous calls accept `platform: "web"|"desktop"`, `--default-platform` sets the startup tie-breaker after active and recent surfaces, and `context` can change the session tie-breaker. `--no-desktop` remains the byte-identical web-only benchmark mode; `--desktop-only` remains benchmark-only, and `--desktop` is a compatibility no-op. Desktop calls report a concrete permission/dependency remedy when AX or UIA is unavailable.
- Simplify `tiny-grounder setup` to installation guidance, a read-only desktop permission probe, and one MCP command with client snippets.
- Clicking a link or submitting a form on a slow site now waits up to 20 seconds for the new page instead of returning a blank or old one after 3.
- Make linked detail-page checks resumable and honest: row links prefer detail targets over action columns, matched rows carry their source values, partial coverage names unchecked rows, and partial catalog reads give copyable continuation guidance.
- Keep linked scans retryable on session-serialized sites by bounding fetches to the remaining read budget, pipelining serialized sessions, preserving cursor row identity across live and static extraction, estimating continuation reads, and reporting capped read budgets.

## 0.1.0b2 - 2026-12-11

- Chromium downloads itself on first use, so adding the MCP server is the only install step. A slow download returns a retryable `browser_downloading` error; `TINY_GROUNDER_SKIP_BROWSER_DOWNLOAD=1` turns it off.
- `act` takes `action` (one op object) or `actions` (an ordered batch of 1 to 16); passing both or neither returns a no-dispatch error with copyable retry calls. Tool schemas are flattened so OpenAPI-style clients (Gemini) accept them.
- `done` requires a tagged `result` (`answered`, `completed`, `blocked` or `not_found`); the legacy `answer` argument remains only in the v1 compatibility profile.
- `screenshot` returns MCP image content (resized and compressed, `max_side` default 1280) for web viewports and desktop windows. Web screenshots are visual reads only: coordinate `click_at` is removed on web and stays desktop-only, policy-gated and one-shot per full-window capture.
- Snapshots are 15-36% smaller on recorded fixtures: controls omit `operations` when click is the only default action, and empty sections are dropped. Packing is incremental and byte-identical to the previous packer.
- `read_rows` returns a compact result by default (`detail="full"` keeps diagnostics); omitting `max_pages` now uses full static indexing within the time budget.
- macOS: batched attribute reads and a validated element cache make snapshots about 2.8x faster (52 ms vs 146 ms p50 on the fixture) and one full action about 2.5x faster (162 ms vs 409 ms); dumps stay byte-identical to the previous `axdump`.
- macOS: `AXManualAccessibility` is enabled once per process launch by default so Electron and Chromium apps expose their accessibility trees (`--no-manual-accessibility` opts out).
- Serve macOS accessibility extraction and actions through one persistent `axdump` helper process; transport failures never replay an action whose outcome is uncertain.
- Accept an ordered list of 1 to 16 actions per `act` call on one surface, with strict ref identity, per-step receipts and one final record diff.
- Add desktop window and element-crop screenshot reads on macOS AX and Windows UIA surfaces, scoped to one already-identified window.
- Add macOS OCR reads of captured windows through the bundled Vision `ocrlines` helper.
- Add policy-gated coordinate clicks (`--allow-desktop-click-at`) bound to a fresh full-window capture, with covered-pixel, focus and blocked-label refusals.
- Add Windows UIA keyboard input with validated key chords and focus-theft protection.

## 0.1.0b1 - 2026-12-07

First public beta of `tiny-grounder`.

- Package the MCP server as the slim `tiny-grounder` distribution with only runtime dependencies in the default install.
- Add the snapshot-first MCP tool surface: `snapshot`, `context`, `open`, `find`, `act`, `read_rows`, `run` and `done`.
- Enable goal context and deterministic answer-format hints by default; keep the evidence binder off by default.
- Add the `tiny-grounder install-browser` helper for first-run Playwright Chromium installation.
- Document client setup, tool contracts, defaults, limitations and the security model.
- Add offline continuous integration for the test suite.
