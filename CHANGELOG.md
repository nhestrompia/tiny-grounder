# Changelog

## 0.1.0b1 - 2026-12-07

First public beta of `grounder-mcp`.

- Package the MCP server as the slim `grounder-mcp` distribution with only runtime dependencies in the default install.
- Add the snapshot-first MCP tool surface: `snapshot`, `context`, `open`, `find`, `act`, `read_rows`, `run` and `done`.
- Enable goal context and deterministic answer-format hints by default; keep the evidence binder off by default.
- Add the `grounder-mcp install-browser` helper for first-run Playwright Chromium installation.
- Document client setup, tool contracts, defaults, limitations and the security model.
- Add offline continuous integration for the test suite.
