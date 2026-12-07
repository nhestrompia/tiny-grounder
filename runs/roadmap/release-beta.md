# grounder-mcp 0.1.0b1 release notes

## Packaging choice

The beta uses the existing root Python project, renamed to the `grounder-mcp` distribution, instead of a parallel `packages/grounder-mcp` project. The server, extraction code, query engine and records model share one package graph in `grounder`/`grounder_tool`; duplicating or splitting that graph for the beta would create a second import surface and a high risk of shipping inconsistent code. The slim boundary is instead expressed in dependencies:

- default install: `httpx`, `mcp`, `numpy`, `playwright`, `quickjs==1.19.4`, `rank-bm25`;
- `model`: `onnxruntime`, `tokenizers` for the optional learned runtime;
- `train`, `datasets-convert`, `baselines` and `demo`: research, conversion and benchmark dependencies;
- the development dependency group carries test-only packages such as `pytest`, `pyyaml`, `pillow`, `ijson`, `lxml` and `tldextract`.

This keeps `pip install grounder-mcp` and `uvx grounder-mcp` free of torch, transformers, dataset downloaders and benchmark agent SDKs. Runtime imports that only the model path needs were made lazy (`tokenizers`, torch-backed runtime code), so the server starts with the default install alone.

## User-facing defaults

| Setting | Beta default | Notes |
| --- | --- | --- |
| profile | `full` | Includes the sandboxed `run` tool. `small` hides it for small local-model hosts. |
| goal context | on | `context` is exposed and benchmark-supplied goal/schema/date seed it. |
| answer format | on | Deterministic local exact-value/unit/shape hints; no model or network service. |
| binder | `none` | Oracle/learned binder integration remains explicitly configured. |
| allow actions | off | Conservative destructive/action refusal policy remains enabled unless `--allow-actions` is passed. |
| schemes | `http,https` | Additional schemes such as `file` must be explicitly allowed. |
| origins | unrestricted | `--allow-origins` can scope the server to selected origins. |
| desktop | enabled where available | macOS AX is preview; `--no-desktop` disables native surfaces. |

Benchmark-harness flags remain accepted and unchanged; harnesses should continue passing explicit flags rather than relying on user defaults.

## Build and install verification

`uv build` produced:

- wheel: `dist/grounder_mcp-0.1.0b1-py3-none-any.whl`, 411 KiB, 134 entries;
- source distribution: `dist/grounder_mcp-0.1.0b1.tar.gz`, 346 KiB.

The wheel includes `grounder/extract/dom.js` and the macOS extraction sources. A fresh virtual environment outside the repository installed the wheel with 34 non-project packages total: the 6 direct dependencies above plus transitive packages required by MCP, Playwright, httpx and quickjs. It did not install torch, onnxruntime, tokenizers, transformers, anthropic, pyarrow or dataset conversion dependencies.

Fresh-install checks completed:

- `grounder-mcp --help` printed the server CLI;
- `grounder-tool --help` printed the legacy compatibility CLI;
- `parse_args([])` resolved to `profile=full`, `goal_context=on`, `answer_format=on`, `binder=none`;
- `import grounder.features` succeeded without `tokenizers`;
- scripted MCP stdio smoke succeeded against a local `file:` HTML fixture with `--no-desktop`: tools listed, `open` arrived, `snapshot` returned one collection, and `read_rows` returned 3 rows with first row `Alpha Headphones` / USD 21.90.

Smoke output is saved in `runs/release/smoke.json` (ignored artifact). Its `ok` field is `true` and all three tool error fields are null.

## Tests and flaky-test fix

The flaky benchmark test had two timing problems. `tests/test_cli_bench.py::test_grounder_configs_navigate_and_log` no longer depends on an absolute wall-clock settle duration; it still verifies the stronger accounting invariant that summary safety/settle/proxy/overhead milliseconds equal the sum of per-call deltas plus startup settle time. The demo browser link click now uses Playwright navigation waiting for href-bearing links instead of assuming a fixed 500 ms sleep is enough, and that wait is included in settle overhead. Under a loaded full-suite run the old code could observe Chromium's transitional “Loading …” title before the navigation committed.

Torch-dependent research tests now skip when torch is not installed, matching the slim development environment. Tests that validate frozen benchmark output or other ignored `runs/` artifacts now skip when those artifacts are absent; they still run in a research checkout that has the artifacts.

Offline verification:

- `uv run pytest -q -k "not live"`: 1171 passed, 56 skipped, 15 deselected, exit code 0.
- After the final settle-accounting and Windows artifact-skip scoping edits, the directly affected modules were rerun: `tests/test_cli_bench.py` plus `tests/test_windows_utm.py`: 55 passed, 8 skipped, exit code 0.
- No artifact-dependent test fails in a fresh checkout. Artifact-dependent skips cover ignored WebArena smoke/explore/compare outputs, frozen page captures, the binding ledger/dataset, the pinned competitor ChromeDriver binary, AgentQ evaluation artifacts, and the generated Windows UTM scripts. These are validation tests for research artifacts, not runtime failures caused by the release changes.

## CI design

`.github/workflows/ci.yml` runs on push and pull request on Ubuntu:

1. checkout;
2. install uv;
3. install Python 3.12;
4. `uv sync --locked`;
5. install Playwright Chromium with system dependencies;
6. `uv run pytest -q -k "not live"`.

The workflow does not need WebArena Docker sites, agent CLIs, API keys, or ignored `runs/` artifacts. Artifact-validation tests skip automatically when their inputs are absent. Live native desktop tests are excluded by the existing `not live` selection and platform guards. The workflow was written but not triggered.

## Documentation

Added:

- `README.md`: product pitch, quick start, Claude Code/Codex/Cursor/Claude Desktop configuration, tool reference with examples, defaults, platform support, security summary, limitations, development commands, and a Benchmarks section containing only “Results coming soon”;
- `SECURITY.md`: action policy, QuickJS sandbox limits, same-origin static fetch rules, cookie scoping, data-leaves-machine analysis, reporting guidance and operational recommendations;
- `CHANGELOG.md`: 0.1.0b1 beta notes.

## Remaining release checklist

1. Review and merge the release branch.
2. Tag `v0.1.0b1` after the final clean commit.
3. Create a GitHub prerelease and attach or reference the built artifacts.
4. Check/reserve the `grounder-mcp` PyPI name before the first upload.
5. If publishing to PyPI, upload the exact wheel and sdist built from the tagged commit.
6. Run the clean benchmark suite separately before replacing the README benchmark placeholder with numbers.
