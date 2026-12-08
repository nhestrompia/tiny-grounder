# Changelog

## Unreleased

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
