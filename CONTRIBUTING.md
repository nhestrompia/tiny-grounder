# Contributing

Bug reports, fixes and new test cases are welcome. For a large change, open an issue first so we can agree on the
approach.

## Set up

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and git.

```bash
git clone https://github.com/nhestrompia/tiny-grounder
cd tiny-grounder
uv sync
uv run playwright install chromium
uv run pytest -q -k "not live"
```

CI runs the same test command on Linux. Tests that need macOS accessibility, Windows or live sites skip themselves.

To try your copy in an agent, for example Claude Code:

```bash
claude mcp add grounder-dev -- uvx --from /absolute/path/to/tiny-grounder tiny-grounder
```

## Where things are

- `grounder_tool/server/`: the MCP server (`mcp_app.py` defines the tools, `web.py` drives the browser)
- `tests/`: offline tests
- `tools/` and `docs/`: benchmarks and research, not shipped in the package

## Pull requests

- Keep each one to a single change, with a test that fails without it.
- Keep fixes general. Nothing may be specific to a benchmark task or site.
- Keep tool output and tool descriptions short: every token is paid for on every agent call.
- Never print to stdout in the server; it carries the MCP protocol. Use `logging`.
- Add a line under "Unreleased" in `CHANGELOG.md` for anything a user would notice.
- Never commit credentials, cookies, storage-state files, recorded traffic or benchmark answers.

Report security problems privately, as described in [SECURITY.md](SECURITY.md). Contributions are licensed under the
project's [MIT license](LICENSE).
