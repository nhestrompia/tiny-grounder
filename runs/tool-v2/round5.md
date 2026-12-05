# Round 5: forgiving tools, no-dead-end errors, and sandboxed code mode

## Outcome

Round 5 makes the snapshot-first MCP surface accept the reasonable shapes agents already guess, while keeping ambiguous or destructive semantics fail-closed. It adds a sixth tool, `run`, for multi-page/per-item workflows in one sandboxed JavaScript call.

Headline verification:

- explore128 replay: **141 logged error rows replayed, 0 still-dead-end** (the logs contain 141 error rows, not the 140 stated in the census).
- naive Playwright-style caller: **19/19 positive variants accepted or explicitly interpreted**; **3/3 semantic negatives helpfully rejected**; **0 dead ends**.
- tool schema first-prompt cost: **4,596 chars / ≈1,149 tokens before → 3,489 chars / ≈873 tokens after** despite adding `run` (**-1,107 chars / ≈-276 tokens, -24.1%**).
- focused round-5 suites pass. Final full-suite result is recorded at the end of this report.

## What changed

### 1. Forgiving input resolution

`read_rows` now accepts and echoes interpretations for:

- operator spellings such as `>=`, `gte`, `at_least`, `≤`, `lte`, `less_than`, and the analogous canonical forms for equality, inequality, containment and ranges;
- measure spellings `fn`/`measure`/`op`, `count` → `count_rows`, `field`/`column`, and `as`/`alias`; when a column is supplied to `count_rows`, it still counts rows (what the agent named) and the note says the column was ignored and that `count_nonnull` counts non-empty values (review fix: the original round-5 switch to `count_nonnull` silently changed the measure);
- collection references by extractor id, snapshot handle, visible title/heading, composite visible name such as `Men / Products`, or unique kind;
- column references by visible header text and unique partial/title spelling;
- (review fix) collection title matching uses whole-token subsets in either direction, not raw substrings, so a short request such as `item` cannot bind `Items Ordered`; replay and naive-caller results were rerun after the change and are unchanged (141 rows, 0 dead ends; 19/19, 3/3);
- scope aliases such as `all` → `traverse`;
- out-of-range traversal intent such as `max_pages: 200`, clamped to the explicit safety bound of 100 with an `interpreted_as` note;
- harmless annotation keys (`note`, `comment`, `rationale`, etc.), ignored with an `interpreted_as` note.

`open` view filters now pass through the same operator alias layer before visible-control validation. Snapshot expansion roots accept visible collection titles/composite titles, visible section labels, refs, node suffixes such as `n43`, row keys, and pager names such as `pagination`.

The strict legacy `query` API remains strict. Forgiveness lives at the v2 `read_rows` boundary, which canonicalizes inputs before the shared query engine. This prevents a legacy compatibility regression while giving the advertised tool the forgiving behavior.

### 2. No-dead-end error envelopes

Primary tool errors now include structured `reason`, plus `corrected_call` when the correction is mechanically inferable and `valid_options`/candidates otherwise. Examples:

- unknown/mistyped collection or column: candidates with handle, visible title, row count, and a high-confidence corrected call only when unique;
- ambiguous collection: candidates with handle, visible title and row count; never a guessed target;
- unexpected query key: a complete corrected `read_rows` call with only that key removed;
- row-projection-plus-ungrouped-measure conflict: explicit aggregate-only and rows-only alternatives rather than an arbitrary choice;
- unsupported action shape: supported operations and the minimal corrected action shape when the extra/missing field is mechanical;
- coordinate clicks: structured preference for a ref-based click and the valid operation set;
- invalid typed answer: exact field path, expected/actual value, and a corrected example constructed from the caller's own answer.

`done` interprets common answer envelopes, including WebArena `task_type/status/retrieved_data` shapes and the legacy MCP `answer` wrapper, without discarding the agent's answer object. Schema-safe coercions already present (for example numeric `3` to string `"3"` when the schema requires a string) are reported through validation; semantic schema failures remain errors with exact correction payloads.

### 3. Post-state receipts

`open` and `act` receipts retain the round-4/5 post-state contract: compact view text, changed URL/title/focus/dialog markers, readback, selected elements, relevant changed collections, and bounded `post_state` with newly visible collections. The original explore128 motivation remains **79 snapshots immediately after `act` and 59 immediately after `open`**. No paid or agent-CLI quota was used, so this round does not claim a prospective reduction in agent calls; it verifies that the needed state is present in the receipts.

### 4. `run`: sandboxed JavaScript code mode

The new `run` tool accepts an async JavaScript function body. Inside the script:

- `await open(destination, options?)`
- `await snapshot(options?)`
- `await rows(collection, options?)`
- `await act(action)` — first release restricted to verified batch form fills (`{'op':'fill','fields':[...]}`)
- `await page.evaluate(js)` — web-only, read-only by static capability denial
- `mapSeries`/`helpers.mapSeries` for serial per-item loops

The script returns one small JSON value. The server adds a receipt containing per-operation outcomes, surfaces/collections covered, effect counts, errors, and limits.

#### Sandbox choice and justification

The interpreter is the `quickjs` Python binding, already pinned as `quickjs==1.19.4` in the `tool` extra. QuickJS is appropriate here because:

- it is an embeddable ECMAScript interpreter rather than a host Node.js process;
- it exposes no filesystem, network, subprocess, module-import or package-loading capability unless the host explicitly adds one;
- the Python binding supports memory and stack limits;
- it is small, maintained, and distributed through the official Python package index with prebuilt macOS/Linux/Windows wheels.

The server does **not** expose a general object bridge. It adds exactly one string-valued host callback and validates every operation in Python. Interpreter execution additionally runs in a short-lived spawned process. This is not because JavaScript needs Python object access—it does not—but because the Python QuickJS binding cannot enforce a CPU time limit once host callbacks exist. The parent pipes whitelisted operations back into the server and can terminate a pure-JS infinite loop. Spawn rather than fork is used because browser/native adapters own threads and locks.

Security and resource limits:

- no JavaScript filesystem, network, subprocess or import capability;
- no Python object exposure; operation arguments and results cross as JSON strings;
- maximum script size: 20,000 chars;
- maximum server operations per script: 100;
- maximum wall-clock runtime: 90 seconds, sized for wa-335-style 37-detail serial loops;
- QuickJS memory limit: 32 MiB;
- QuickJS stack limit: 1 MiB;
- maximum returned JSON size: 64,000 chars;
- write operations from scripts: verified batch form fills only;
- `page.evaluate` is web-only and statically rejects common network, storage, navigation and DOM-mutation capabilities.

The static `page.evaluate` denial is a conservative convenience guard, not a proof that arbitrary browser JavaScript is side-effect free. It is therefore read-only by policy in this first release and intentionally narrow.

#### Desktop serialization

The same `run` API is adapter-neutral. Before every scripted operation on a native adapter the host verifies that:

1. the target surface still exists;
2. no new native window/modal appeared unexpectedly;
3. native focus did not move to another existing window.

Any violation stops the script before dispatch with `unexpected_surface`, `unexpected_modal` or `unexpected_focus`. Serialized fixtures cover macOS AX (`tests/fixtures/ax`) and Windows UIA (`tests/fixtures/uia`); the Windows path is fixture-level because the Windows VM was not bootstrapped. No live macOS application other than the existing fixture-oriented adapter tests was driven.

### 5. Tool descriptions

Descriptions are now short, flat and Playwright-familiar, with one example each. The schema measurement serializes the exact FastMCP tool name/description/input-schema payload as compact JSON and uses the repository estimator of four chars per token. The artifact is `runs/tool-v2/round5-tool-schema-cost.json`.

| payload | before | after | delta |
|---|---:|---:|---:|
| six-tool `tools/list` JSON | 4,596 chars / ≈1,149 tokens | 3,489 chars / ≈873 tokens | **-1,107 chars / ≈-276 tokens (-24.1%)** |

The comparison is same-method before/after within round 5. It is not directly comparable with round 4's five-tool serialization because round 4 used a slightly different exact-schema extraction method.

## Replay of every logged explore128 error

The replay implementation is `tools/replay_explore128_actions.py`; the detailed artifact is `runs/tool-v2/explore128-error-replay.md`.

Method:

- all 141 logged error rows in `runs/webarena/explore128/logs/*__grounder__*.server.jsonl` were replayed;
- `act` rows use the controlled same-identity replacement adapter from round 4, so replay proves exact-target rebinding and dispatch counts rather than guessing entities;
- other rows use a static broad-column fixture because historical DOMs were not persisted; these rows prove normalization and envelope shape, not historical page-data correctness;
- `open` rows are counted as interpreted once view parsing succeeds, because the fixture has no real deep destination;
- `done` replay reconstructs only schema constraints visible in historical field errors; original schemas were startup flags and were not logged.

Totals:

| classification | rows |
|---|---:|
| now-interpreted | 125 |
| now-succeeds | 6 |
| helpful-error-with-copyable-fix | 6 |
| helpful-error-with-options | 4 |
| still-dead-end | **0** |

Per original error code:

| original error | now-succeeds | now-interpreted | helpful-copyable | helpful-options | still-dead-end |
|---|---:|---:|---:|---:|---:|
| act browser_error | 0 | 6 | 0 | 0 | 0 |
| act call_budget_exceeded | 0 | 0 | 0 | 1 | 0 |
| act invalid_argument | 0 | 30 | 0 | 0 | 0 |
| act modal_blocked | 0 | 1 | 0 | 0 | 0 |
| act stale_ref | 0 | 1 | 0 | 0 | 0 |
| act stale_revision | 2 | 31 | 0 | 0 | 0 |
| act unsupported | 0 | 5 | 0 | 1 | 0 |
| act wrong_role | 0 | 3 | 0 | 0 | 0 |
| done invalid_result | 0 | 4 | 6 | 0 | 0 |
| open invalid_argument | 0 | 3 | 0 | 0 | 0 |
| read_rows invalid_argument | 0 | 3 | 0 | 0 | 0 |
| read_rows invalid_query | 0 | 3 | 0 | 2 | 0 |
| read_rows not_actionable | 0 | 3 | 0 | 0 | 0 |
| read_rows unknown_collection | 0 | 18 | 0 | 0 | 0 |
| read_rows unknown_column | 1 | 14 | 0 | 0 | 0 |
| snapshot unknown_root | 3 | 0 | 0 | 0 | 0 |

The two mixed-projection `invalid_query` rows remain semantic rejections, but they are not dead ends: the envelope supplies aggregate-only and rows-only alternatives. The six invalid `done` rows that remain errors are semantic schema failures (for example `NAVIGATE` with non-null `retrieved_data`); they now carry exact field errors and a corrected answer example.

## Weak-agent onboarding evidence

No local open-weight runtime was available: neither Ollama nor llama.cpp nor a local OpenAI-compatible model server was installed/running. Installing and validating a multi-GB model was not feasible in the available verification window, so the required fallback was implemented instead.

`tools/naive_caller_check.py` sends Playwright-style first-guess variants through the real server against the local web fixture. Artifact: `runs/tool-v2/naive-caller.json`.

| check | result |
|---|---:|
| positive Playwright-style variants | 19 |
| positive accepted or interpreted | **19 (100%)** |
| semantic negative variants | 3 |
| negatives helpfully rejected | **3 (100%)** |
| dead-end responses | **0** |

Positive coverage includes visible/composite collection names, kind matching, `>=`/`gte`/`at_least`/`lte`, `fn`/`field`/`as` measure spelling, scope aliases, max-page clamping, harmless annotations, visible expansion roots, view filters, fill/input/press aliases, submit flags, and WebArena-shaped done values. Negative coverage includes conflicting operators, meaningful unknown keys, and coordinate clicks.

## wa-335-style acceptance check

`tools/verify_wa335_code_mode.py` implements the required one-`run`-call acceptance script. It:

1. opens each of the four order-history pages;
2. reads order numbers/dates and extracts detail hrefs read-only;
3. opens each detail page serially;
4. reads `Items Ordered`;
5. returns the most recent ISO date whose product name matches `body butter`;
6. expects `2023-01-16` and 37 checked orders.

It could not be executed live in the original round-5 environment because the shopping dev site was not listening on `127.0.0.1:7770` and the Docker CLI/backend was hung. **Superseded by Round 5b below** (even `docker ps` did not return). The check writes `runs/tool-v2/wa335-code-mode.json` with `status: skipped` and the exact reason. No containers, images or volumes were removed or mutated. This is the main outstanding live verification item.

Fixture-level evidence does prove the same mechanics: `tests/test_server_code_mode.py` runs multi-operation scripts, serial loops, read-only page evaluation, batch fill restrictions, operation/error receipts, timeouts and output limits. Serialized AX/UIA tests prove adapter-neutral reads and verified fill dispatch.

## Negative safety tests

New and existing negative coverage verifies that forgiveness does not change semantics:

- conflicting operator spellings are rejected;
- meaningful unknown query keys are rejected;
- harmless annotations are ignored only with explicit notes;
- ambiguous collections return candidates and are never guessed;
- coordinate clicks remain fail-closed without the required image revision;
- destructive/risky desktop labels remain covered by the pre-existing safety tests;
- script `act` cannot click or otherwise mutate except through verified batch fill;
- `page.evaluate` write/network/storage patterns are rejected;
- stale-ref replay rows preserve exact replacement identity and dispatch count.

## Tests

Round-5 focused suites run during development:

- `tests/test_server_code_mode.py`: **7 passed**
- `tests/test_server_forgiveness.py`: **5 passed**
- `tests/test_naive_caller_check.py` plus replay tests: **4 passed**
- `tests/test_server_query_traversal.py`: **68 passed** in the focused round-5 verification

Full suite:

- final full-suite result: **1170 passed, 9 skipped in 395.6s** (`uv run pytest -q`)

Skip breakdown: 5 WebArena live tests (local dev sites/storage unavailable), 2 privacy-scoped live macOS tests (console locked), and 2 pre-existing missing benchmark-data tests (`data/bench_v4`, `data/bench_v5`). No test was skipped because of the round-5 implementation.

## Remaining risks

1. **Live wa-335 acceptance is unrun** until Docker/shopping dev is healthy. This is the largest gap.
2. Historical non-`act` replay uses broad fixtures, not original DOMs; it proves API behavior rather than exact historical extraction success.
3. `page.evaluate` read-only enforcement is a static guard, not a browser-level capability proof.
4. The process-isolated QuickJS design bounds capabilities and time but is not a hardened OS sandbox against a native-code exploit in QuickJS.
5. QuickJS exposes line numbers but generally not precise runtime columns; error payloads always include both keys, with `column` populated when it can be inferred from the engine message and `null` otherwise.
6. Post-state receipts are verified structurally, but no agent-quota-free method can prove how often a real frontier agent will actually omit the follow-up snapshot.
7. The desktop modal/focus rule is conservative. It can stop a legitimate script if a user or application intentionally changes focus mid-run; stopping is deliberate because the write boundary is more safety-critical than convenience.

---

# Round 5b: live hardening, partial results and fast read-only collection fetches

Round 5b closes the live gaps found when the round-5 verifier was actually run. It keeps the round-5 sandbox model, adds continuation-safe partial results, replaces serial navigate/extract loops with a constrained static table reader for read-only fan-out, and runs both required live checks.

## Live results

### wa-335-style shopping check

Artifact: `runs/tool-v2/wa335-code-mode.json`; verifier: `tools/verify_wa335_code_mode.py`.

| measure | result |
|---|---:|
| client-visible `run` calls | **1** |
| wall-clock elapsed | **38.256 s** |
| sandbox-reported elapsed | 38.106 s |
| target wall-clock budget | ≤ 60 s |
| answer | **2023-01-16** |
| `orders_checked` | **37** |
| detail pages actually read | 16 |
| acceptance | **passed** |

The script reads all four order-list pages and all 37 order rows. It then reads print-format detail pages in newest-first chunks. The hit is order 163 on 2023-01-16, inside the second chunk of eight. The script verifies that the list is date-descending (`sorted_descending: true`) before stopping; if that invariant is absent it continues through every detail page. Thus `orders_checked: 37` retains the original verifier meaning of “37 orders enumerated,” while the new `details_checked: 16` makes the early exit explicit instead of hiding it.

Per-operation receipt for the final live run:

| operation | content | duration |
|---|---|---:|
| `open` | same-origin static SVG bootstrap | 543 ms |
| `fetchRows` | 4 order-list pages, concurrency 4 | 11,803 ms (≈2.95 s/page amortized) |
| `fetchRows` | first 8 print detail pages, concurrency 8 | 13,165 ms (≈1.65 s/page amortized) |
| `fetchRows` | next 8 print detail pages, concurrency 8 | 12,591 ms (≈1.57 s/page amortized) |

Effects: 1 navigation, 3 `fetchRows` operations, 3 checkpoints, 0 fills and 0 caller-supplied `page.evaluate` calls.

### wa-109-style admin aggregation

Artifact: `runs/tool-v2/wa109-admin-code-mode.json`; verifier: `tools/verify_wa109_code_mode.py`.

The dev-only check groups 2022 `Complete` orders by month over Sales → Orders. Live result: **passed in 9.411 s in one client-visible `run` call**, scanning all **308/308 rows** with complete traversal coverage. Monthly counts exactly matched the successful dev-log answer:

`Jan 11, Feb 16, Mar 14, Apr 7, May 8, Jun 13, Jul 9, Aug 8, Sep 10, Oct 4, Nov 5, Dec 10`.

Comparison with successful wa-109 explore128 logs:

| agent/arm | logged total tool calls |
|---|---:|
| claude-haiku + grounder | 4 |
| codex-gpt-5.6 + grounder | 32 |
| claude-haiku + playwright-mcp | 17 |
| codex-gpt-5.6 + playwright-mcp | 26 |
| Round-5b code mode | **1 client-visible `run` call** |

For honesty, the single `run` contained 11 whitelisted internal operations because the Magento admin grid is AJAX-populated: one open, six read probes/final reads, and four read-only 500 ms timer evaluations while waiting for the grid. It does not beat the best four-call grounder agent on primitive operation count; it does collapse the workflow into one MCP round trip with one receipt and one typed return value. No writes were dispatched.

## Latency profile: before and after

Controlled tool-overhead measurements are in `runs/tool-v2/round5b-latency.json` (local fixture, `settle_ms=100`). They separate server-side work from Magento network time:

| component | mean |
|---|---:|
| explicit open, standard stability | 651 ms |
| explicit open, quick stability | **227 ms** |
| DOM extraction from an already loaded page | **3.7 ms** |
| visible one-column `read_rows` including extraction/query | **9.3 ms** |
| one spawned `run` process plus one local static `fetchRows` | 137.5 ms |

Interpretation:

- Extraction and typed-query execution were never the bottleneck. Even allowing for Magento's much larger DOM, prior direct extraction samples were tens of milliseconds, not seconds.
- The fixed `settle_ms=100` is visible but small. Quick stability saves about **424 ms/open** on a simple static fixture and can save up to roughly 2.5 s when the standard three-second stability cap is exercised.
- The round-5 serial script timed out after **48 operations in 90 s (~1.9 s/operation)**. Its full traversal shape needed about 82 `open`/`rows` operations (41 pages × open+read), projecting to roughly **156 s** and losing all work at timeout.
- In the final Round-5b run the print-detail amortized cost is ≈1.6 s/page and list-page amortized cost ≈3.0 s/page. The x86-emulated Magento container, not extraction or receipt construction, remains the floor. Parallelism saturates the container rather than scaling linearly.
- The largest speedups came from avoiding browser navigation/rendering for detail fan-out, using smaller print HTML, bounding concurrency, and making a logically valid newest-first early exit. `fetchRows` is also the targeted-extraction path: it parses only table/grid structures from inert HTML rather than running the full interactive-element DOM extractor. The sandbox process itself costs only ≈130–150 ms once per `run`, negligible for multi-second web work.

## Partial-result design

Scripts now have:

- `timeLeft()` — milliseconds remaining in the configured wall-clock budget;
- `checkpoint(value, continuation?)` — a bounded JSON snapshot of useful work plus an optional machine-readable continuation hint.

The receipt always carries the latest checkpoint (`value`, `continuation`, `after_operations`). On timeout, operation/output limit, or script error the top-level result includes:

```json
{
  "data": {
    "partial": true,
    "checkpoint": {"done": ["a"]},
    "continuation": {"remaining": ["b", "c"]}
  },
  "receipt": {"operations": [], "checkpoint": {}}
}
```

If the script did not supply a continuation, the server supplies only a generic “inspect remaining items/cursor” hint; it does not invent task-specific state. If no checkpoint exists, no synthetic partial value is fabricated. Checkpoint values are limited to the same 64,000-character output budget and continuation hints to 8,000 characters.

The default runtime budget is now **100 s**, below the 120 s harness client timeout, and the MCP server exposes `--run-timeout-seconds` (valid range 1–115). The wa-335 script checkpoints the complete order list before detail reads and checkpoints remaining detail URLs after every chunk, so even a timeout preserves resumable state.

The expanded `run` description costs little schema budget: `runs/tool-v2/round5b-tool-schema-cost.json` serializes the six-tool payload at **3,534 chars / ≈884 tokens**, only +45 chars over the round-5 compact schema and still ≈1,062 chars below the pre-round-5 payload.

## `fetchRows` safety argument

`fetchRows(urlOrUrls, collection, options?)` is intentionally narrower than browser `fetch`:

- Python validates every URL before dispatch: non-empty string or at most 50 strings, explicit/relative URL resolution against the current surface, configured scheme allowlist, and exact same scheme/host/port origin.
- The host-authored browser routine hardcodes `method: "GET"`; there is no option for a request body or any other method.
- `credentials: "same-origin"` uses the authenticated browser context for the already-open origin. Redirects are followed only while the final URL remains same-origin.
- Only HTML/XML content is accepted. Responses are capped at 1 MiB, URLs at 50 per call, concurrency at 8, and extracted rows at 500 per table.
- HTML is parsed with `DOMParser` into an inert document. It is never inserted into the live DOM, so page scripts/images/styles do not execute or load as part of parsing.
- Browser state is not navigated or mutated; the receipt records the read in `effects.fetch_rows`.
- Caller-supplied `page.evaluate` still rejects `fetch` and other network/mutation primitives. The fixed internal routine is not caller-supplied JavaScript and accepts only validated URLs and numeric caps.

This does grant the agent read access to authenticated same-origin data—the intended feature. It does not provide arbitrary cross-origin network access, request bodies, method selection, or a new exfiltration primitive beyond the agent's ability to browse/read the same authenticated surface. Because the fetches execute in the same-origin page context, a hostile page already possesses equivalent same-origin GET capability; the helper does not increase the page's authority. It is therefore appropriate for read-only fan-out, but not as a general-purpose HTTP API.

## Contextual errors

Round-5b removes the generic corrected example from timeout/runtime/output-limit paths. Error behavior is now:

- runtime/syntax errors: message, line, nullable column, and the exact failing source line;
- errors thrown by a host operation: nested `operation_error` plus the relevant API signature, such as `rows(collection, options?)`;
- corrected examples only for a real wrong API name, and the correction rewrites the caller's failing line (for example `return await read_rows('Products')` → `return await rows('Products')`);
- output limit: exact size guidance, with no fake task-specific correction;
- timeout/operation/output-limit/script-error paths preserve the checkpoint contract above.

## Tests and local-model check

Focused Round-5b suite: `tests/test_server_code_mode.py` now has **14 passed**, covering checkpoints on timeout/error/output-limit/operation-limit, contextual errors, same-origin and cross-origin `fetchRows`, URL arrays, receipts, desktop fixtures, write restrictions and read-only evaluation.

Full suite: **1200 passed, 7 skipped in 424.84 s** (`uv run pytest -q`; log: `runs/tool-v2/round5b-pytest.log`).

The task brief said Ollama/local models were absent and instructed that the local-model check be skipped without installing anything. No Ollama binary/API/model was used or installed by this round. Environmental note: during final checks `/usr/local/bin/ollama`, `/Applications/Ollama.app`, `~/.ollama` and port 11434 were present, contradicting the brief. Nothing was installed by this round; Round 5b neither relied on nor queried the local runtime.

## Remaining Round-5b risks

1. The Magento container is the hard latency ceiling. Parallel reads saturate CPU on the x86-emulated service, so the 38.3 s result is not a guarantee under a colder or busier container.
2. The newest-first early exit is valid only because the script verifies descending date order. It deliberately falls back to scanning every detail page when that invariant is absent; scanning all 37 detail pages may exceed 60 s on this container.
3. Static `fetchRows` reads server-rendered HTML only. It is not a replacement for live `rows()` traversal on AJAX grids such as Magento admin.
4. The run wall-clock budget reliably terminates pure QuickJS execution, but a single already-dispatched browser operation can still block inside Playwright beyond the deadline (for example hostile JavaScript passed to read-only `page.evaluate`). Normal browser operations have their own timeouts; making every host operation hard-preemptible would require a larger adapter redesign.
5. `page.evaluate` read-only enforcement remains a conservative static guard, not a formal browser capability proof.
6. Late in verification the host disk filled (926 GiB volume had ≈107 MiB free before temporary files from this session were removed) and Docker Desktop subsequently reported “unable to start.” The recorded live artifacts were completed before that environment regression. Disk pressure later cleared enough for the full suite to finish, but the Docker daemon remained unavailable, so the five live WebArena tests were skipped in that final run because ports 7770/7780 were unavailable. No container, image or volume was removed.

# Round 5c — natural inputs, partial destinations, and no dead ends

Round 5c fixes the wa-273 onboarding failures exposed by qwen3:8b. The original natural first call is now accepted end-to-end, destination recovery is based on the discovered navigation tree rather than unrelated menu wandering, and unsupported visible facets degrade into an arrived-at-destination result plus a copyable row query.

## Natural filter input

`open(..., view=...)` and `read_rows(..., where=...)` now share the same forgiving input normalizer. Accepted natural forms include:

- singular `filter` as well as `filters`;
- field/value dictionaries such as `{"price": "<199"}`;
- nested operator dictionaries such as `{"price": {"lte": 199}}` and `{"price": {"less than": 199}}`;
- symbolic embedded operators such as `<199`, `<= 199`, `>=50`, and `!=0`;
- natural operators such as `under 199`, `less than $199`, and `between 50 and 100`;
- numeric/currency strings coerced to numbers when the operator is numeric.

Every accepted natural shape is reported in `interpreted_as` with the original value and interpreted value. Conflicting operators are still rejected: for example `{field:"price", operator:"lt", value:">199"}` is invalid rather than silently choosing one meaning. The wa-273 failure mode `{field:"Price", value:"<199"}` is no longer normalized to equality with the literal string `"<199"`; it becomes `price lt 199`.

`sort` received the same treatment across the row tools: strings, `[field, direction]` pairs, single-key objects, and natural column/direction objects normalize to typed sort clauses. Bare three-item `where` rows normalize to typed filter dictionaries. The public `read_rows` MCP schema now advertises those accepted shapes (`object` as well as `array` for `where`; object/string forms for `sort`; single-string forms for list-like fields), so harness-side schema validation cannot reject a natural call before the server's forgiveness layer sees it. These changes remove dead ends reachable by plausible first guesses without weakening validation for contradictory input. The expanded six-tool schema cost is **3,750 chars / ≈937 tokens**, +216 chars over Round 5b (`runs/tool-v2/round5c-tool-schema-cost.json`).

## Partial destination recovery

Navigation now builds a discovered destination tree from observed URL lineage plus menu/context paths. A partial, suffix, or fuzzy request is resolved against that tree:

- unique match: navigate there and add a destination `interpreted_as` note;
- ambiguous match: do not guess; return at most three full candidate destination paths while retaining actionable `ref`/`parent` data;
- no match: return nearest full openable destination paths and a copyable corrected `open()` call.

The live wa-273 partial destination `Furniture > Accent` uniquely resolves to `Home & Kitchen > Furniture > Accent Furniture`. The receipt's `path_taken` contains only the three useful hops (`Home & Kitchen`, `Furniture`, `Accent Furniture`) instead of exploratory visits to unrelated menus. Exploratory hover wandering is omitted or compacted, while correction candidates use complete openable paths.

## Arrival even when a facet is unavailable

When the destination predicate is verified but a requested visible facet cannot be applied, `open()` now returns status `partial` rather than bare `unsupported`. The destination predicate remains satisfied, the filter predicate is false with a concrete failure reason, and `suggested_action`, `view_alternatives`, and `next_call` all carry the same copyable `read_rows` query against the arrived collection.

Live example artifact: `runs/tool-v2/wa273-round5c-after.json`. A request for `color eq blue` on the Accent Furniture destination arrives at `/home-kitchen/furniture/accent-furniture.html`, reports `partial`, and suggests:

```json
{
  "tool": "read_rows",
  "arguments": {
    "surface": "web-1",
    "collection": "Accent Furniture / Products",
    "where": [{"column": "color", "op": "eq", "value": "blue"}],
    "limit": 20
  }
}
```

This preserves the important distinction between “the UI cannot encode this view” and “the destination is unreachable”: the model can continue with rows instead of abandoning the task.

## wa-273 before/after receipts

Before artifact: `runs/tool-v2/wa273-round5c-before.json`, replayed from `runs/local-agent/webarena-dev-qwen3-aborted/logs/qwen3-8b__grounder__wa-273__0.transcript.jsonl`.

1. `open(destination="Furniture > Accent", view={"filter":{"price":"<199"}})` failed as `invalid_argument` with `view.filters[0].field is required`.
2. `view.filters=[{field:"Price", value:"<199"}]` normalized to `Price eq "<199"` and ended `unsupported` at `http://localhost:7770/`.
3. Even an explicit `price lt 199` filter ended `unsupported` after loop protection; the destination had not been reached and the response did not provide useful nearest paths.

After artifact: `runs/tool-v2/wa273-round5c-after.json` on shopping port 7770.

- The exact original natural call no longer errors. It arrives at `http://localhost:7770/home-kitchen/furniture/accent-furniture.html?price=0-199` in 7.826 s.
- `normalized_view` is `price lt 199`.
- Destination and filter predicates are both satisfied.
- Visible row verification checked 12 rows, with zero outside the requested bound; observed minimum/maximum prices were 36.19/174.22.
- `interpreted_as` records all three interpretations: natural field/value object, embedded `<` operator, and unique fuzzy destination match.
- `matched_destination` is `Home & Kitchen > Furniture > Accent Furniture`.
- The typed second-guess `{field:"Price", value:"<199"}` also arrives at the same filtered URL in 5.746 s.
- The intentionally unapplyable color-filter control case reaches the destination in 3.747 s and returns the copyable `read_rows` fallback described above.

## Regression audits

Final `tools/naive_caller_check.py`:

```json
{
  "dead_end_count": 0,
  "positive_acceptance_rate": 1.0,
  "positive_accepted_or_interpreted": 24,
  "positive_variants": 24,
  "negative_helpful_rejections": 4,
  "negative_variants": 4
}
```

Final `tools/replay_explore128_actions.py`: 141 replayed error rows, 0 dead ends; 125 are now interpreted, 6 now succeed, 6 return a helpful error with a copyable fix, and 4 return a helpful error with options. Full machine-readable output is in `runs/tool-v2/explore128-error-replay.md`.

## qwen3:8b wa-273 spot check

Command used after `ensure-state`:

```bash
uv run python tools/local_agent_bench.py --webarena-dev --task-ids wa-273 --models qwen3:8b --arms grounder --max-turns 25 --max-wall-seconds 600 --think --out runs/local-agent/spot-5c
```

Results are in `runs/local-agent/spot-5c`. Both repeats used the exact natural first call:

```json
{
  "destination": "Furniture > Accent",
  "view": {"filter": {"price": "<199"}}
}
```

Both first calls were schema-valid and both tool calls succeeded without error. The resulting receipts arrived at the filtered Accent Furniture URL and recorded the natural-input interpretations. First-call validity was 1.00, error calls were 0, and mean calls were 2.00.

The scorer artifacts in `scores.jsonl` report `score: 1.0` / `status: success` for both repeats: the browser state reached the target. The harness summary labels both runs `wrong_answer` because qwen3 finished with `done` whose answer was a JSON object (`{"task_type":"NAVIGATE","status":"SUCCESS",...}`) rather than the answer shape expected by the harness. This is now a task-completion formatting/model-behavior issue, not a tool dead end: the original blocker—natural input rejection followed by navigation failure—is gone.

## Tests

New focused coverage includes:

- natural filter dictionaries, nested operator dictionaries, symbolic operators, natural-language operators, currency/number coercion, singular `filter`, and conflicting-operator rejection;
- embedded operators in both `open(view=...)` and `read_rows(where=...)`;
- sort and bare `where` triple normalization;
- exact, suffix, fuzzy, ambiguous, unknown, and nearest-path destination matching;
- compact useful `path_taken` behavior;
- partial status and copyable `read_rows` fallback when a visible facet cannot be applied;
- preservation of actionable edge refs/parents in ambiguity candidates.

The focused forgiveness/snapshot-first/destination-matching suites reached **51 passed** after the final ambiguity-identity and symbolic-operator regression tests. After the final ambiguity-candidate shape fix, the scoped integration regressions for ambiguous and unknown destinations both pass. Full final suite: **1232 passed, 2 skipped in 493.15 s** (`uv run pytest -q`; log: `runs/tool-v2/round5c-pytest.log`).

## Remaining Round-5c risks

1. Destination recovery depends on lineage discovered in the current browser session. A cold session still has enough menu context for wa-273, but deep destinations outside the currently discoverable menu tree may need one snapshot/open step before a unique match exists.
2. Fuzzy matching is deliberately conservative. It handles the observed abbreviations (`Accent` → `Accent Furniture`) but does not attempt semantic synonyms such as “seating” → “chairs”.
3. `partial` is truthful but still requires the model to notice and use the copyable `read_rows` fallback. qwen3:8b's final answer-format failure shows that small models can complete browser state without packaging the result in the harness's expected shape.
4. Live timings on Magento remain environment-dependent; the 3.7–7.8 s receipts were recorded with warm local containers and are not latency guarantees.

## Round 5c review fixes

- Fuzzy (edit-distance) leaf matches auto-resolve only for dropped-letter typos (`Accnt` → `Accent`). Letter substitutions such as `Shorts` vs `Shirts` can name a different real category, so they now return candidates instead of silently navigating (`_AUTO_LEAF_SCORE` gate + regression test). Naive caller (24/24, 0 dead ends) and replay (141 rows, 0 dead ends) unchanged.
- `tools/local_agent_bench.py`: the official WebArena evaluator is now authoritative for `success`/`outcome` in `summary.md` (`apply_official_scores`), and the summary covers every run in the output directory. This fixes wa-273 spot runs scored 1.0 officially but shown as `wrong_answer`.
- Full suite after review fixes: **1233 passed, 2 skipped in 484.6 s**.

## Round 5d: SQL over rows, grep-find, compact receipts, and the small-model profile

### What changed

1. **Read-only SQL over extracted rows.** `read_rows` now accepts `sql` as a string. The server first populates the same collection population that structured reads would use (including bounded pager traversal), copies it into an immutable in-memory SQLite table, and executes exactly one read-only `SELECT`. The handle and normalized collection title are both valid table names; column names are normalized snake_case keys backed by typed date/number values. SQLite `strftime`, `SUM`/`COUNT`/`AVG`, `ORDER BY`, and `LIMIT` therefore work on Magento-style dates and currency cells. Safety is enforced before execution with SQLite's authorizer (writes, schema mutation, `ATTACH`, transactions, and extension loading are denied), plus a single-statement check, a 1,000-row output cap, a 200,000-step/2-second progress limit, and 500-character cell truncation. SQL errors include SQLite's message, the actual tables and typed columns, and a copyable corrected example.
2. **Mongo/SQL-shaped structured input is interpreted instead of rejected.** `$gte`/`$lte` operator dictionaries collapse to ranges, `$between` and `$date_in_period` spellings are accepted, `{sum: "Order Total"}`/`{total: "sum"}` measure objects normalize, Mongo-style `-1`/`1` sort directions normalize, and common sort object shapes are accepted. SQL-like grouping such as `month(Date)` or `strftime('%m', Date)` is translated into the same read-only SQL path. A grouped query that also projects non-grouped columns drops those columns with an `interpreted_as` note instead of hard-failing. A page-level report filter such as `where={"year": 2023}` now returns an `unknown_column` recovery that identifies the report's Period/From/To controls and, when possible, supplies a copyable fill call for the requested year.
3. **`find(text)`** greps the current page's controls, discovered navigation paths, and visible collection rows. Matches are compact (`type`, text, parent/path, ref or collection handle, score, and a copyable `open`/`act`/`read_rows` call). Strong matches produce `status="ok"` plus `next_call`; context-only or fuzzy evidence is marked `near_matches` without pretending that there is one authoritative next action. Parent-context evidence is capped so footer/page ancestry cannot drown out direct label matches.
4. **Compact action receipts by default.** Successful `open` and `act` calls now default to `detail="compact"`: status, URL/title, what changed, a slim collection descriptor, the first relevant row when available, copyable next calls/errors, and bounded handles. The handles now include up to four input-ish controls as well as collections and navigation, so a compact login or report-filter receipt still contains executable refs. `detail="full"` preserves the old diagnostic payload. Fill receipts redact registered secret values.
5. **Small-model profile.** The server accepts `--profile small`; this profile advertises `snapshot`, `open`, `find`, `act`, `read_rows`, and `done`, and hides the JavaScript `run` tool. `tools/local_agent_bench.py` has `--grounder-profile` and defaults the local grounder arm to `small`. In the full profile, sandbox errors caused by `document`/`window` now state plainly that there is no page DOM in the sandbox and show the `rows()`/`fetchRows()` equivalents.
6. **Lenient `done`.** Terminal answers accept stringified JSON objects, case-insensitive `task_type`/`status` spellings, plain-string retrieved items where the schema expects an array, and null/empty-array coercion appropriate to the task type. Every coercion is surfaced in `interpreted_as`; contradictory schemas and values still fail with corrected examples.

### Focused and regression verification

Round-5d focused tests cover SQL aggregation/date typing/output caps, non-SELECT/multiple-statement/ATTACH/PRAGMA rejection, schema-bearing SQL errors, Mongo operators and measures, SQL-like month grouping, page-level report date filters, lenient done coercions, end-to-end SQL execution, find matches and weak-context behavior, compact/full receipts, control handles, secret redaction, DOM-less `run` errors, literal escaping, and profile tool exposure: **15 passed in 18.56 s** (`runs/tool-v2/round5d-targeted-pytest.log`).

Final full suite: **1,248 passed, 4 skipped in 511.74 s** (`uv run pytest -q`; log `runs/tool-v2/round5d-pytest.log`). The previous round's baseline was 1,233 passed / 2 skipped.

Final naive-caller audit (`runs/tool-v2/naive-caller.json`):

```json
{
  "dead_end_count": 0,
  "positive_acceptance_rate": 1.0,
  "positive_accepted_or_interpreted": 29,
  "positive_variants": 29,
  "negative_helpful_rejections": 5,
  "negative_variants": 5
}
```

The 29 positive variants now include direct SQL aggregation, Mongo-style ranges and measures, SQL-like month grouping, and `find`. Final explore128 replay (`runs/tool-v2/explore128-error-replay.md`): **141 rows, 0 dead ends** — 125 now interpreted, 6 now succeed, 6 return helpful errors with copyable fixes, and 4 return helpful errors with options.

### Receipt-size measurements

Measured live on the wa-273 shop path and wa-335 login/orders path (`runs/tool-v2/receipt-size-5d.json`):

| path/receipt | compact chars | full chars | reduction |
|---|---:|---:|---:|
| wa-273 filtered open | 2,393 | 5,940 | 59.7% |
| wa-335 orders open | 1,634 | 3,837 | 57.4% |
| wa-335 compact path median | 1,333.5 | — | — |

A simple click receipt in the live qwen run was 358 chars. Compact receipts are still richer than Playwright MCP's ~230-char URL/title response because they retain executable handles, collection state, interpretation notes, and failure evidence. The six-tool small-profile schema in the bench transcripts is 4,378 chars / ≈1,094 tokens; SQL examples and `find` increased the first-prompt cost relative to Round 5c even though `run` is hidden, so further schema compression remains desirable.

### Live WebArena SQL checks

State was reset with `uv run python -m tools.webarena_smoke16 ensure-state` before live checks.

- **wa-332-style shop orders** (`runs/tool-v2/wa332-round5d-sql-success.json`): after login and opening My Orders, SQL aggregated the complete extracted population (37 rows across 4 pages, `complete=true`) into `[('01', 572.88, 2), ('02', 1354.03, 4), ('03', 83.31, 2)]` for month/total/order-count.
- **wa-6-style admin bestsellers** (`runs/tool-v2/wa6-round5d-receipts.json`): opened REPORTS > Bestsellers, applied Period=Year and the 2023 From/To report controls, clicked Show Report, and executed SQL over the extracted report. The direct `where={"year": 2023}` probe correctly returned `unknown_column` plus Period/From/To refs and a copyable date-fill recovery. SQL returned typed rows headed by `Sprite Yoga Strap 6 foot` (order quantity 4) and `Ida Workout Parachute Pant-29-Purple` (3).
- **wa-345 reviews traversal probe** (`runs/tool-v2/wa345-round5d-receipts.json`): MARKETING > User Content > Reviews is reachable after hover discovery, but traversal is not yet complete. The April count query returned 341 rows while explicitly reporting `complete=false`, `stop_reason=lost_next`, and 341/351 advertised rows after page 18. The official count is 351; the important part is that the SQL layer did not present partial evidence as definitive. This is a traversal coverage bug, not a SQLite/type bug.

### qwen3:8b spot check

Commands used the local bench with `--webarena-dev --models qwen3:8b --arms grounder --max-turns 25 --max-wall-seconds 600 --request-timeout 300 --think --out runs/local-agent/spot-5d`; state was reset before each task invocation. Because the first wa-332/wa-345 repeats started while the final compact-receipt/find hardening was still being landed, one additional final-code repeat (`__2`) was run for those two tasks. The pre-hardening repeats remain in the same output directory but are not the basis for the conclusions below.

| final run | official score/status | harness outcome | calls | error calls | total tokens | wall s | terminal behavior |
|---|---|---|---:|---|---:|---:|---|
| wa-332 `__2` | 0.0 / failure | wrong_answer | 6 | 1 (`unknown_collection`) | 20,612 | 160.7 | `done` |
| wa-345 `__2` | 0.0 / failure | wrong_answer | 6 | 0 | 22,321 | 174.6 | `done` |
| wa-6 `__0` | 0.0 / failure | wrong_answer | 4 | 1 (`unknown_column`) | 13,348 | 123.5 | `done` |
| wa-6 `__1` | 0.0 / failure | textual_final | 7 | 3 (`unknown_column`) | 55,048 | 275.6 | text-only final, no `done` |

Important observations:

- The small profile was active: both `tools_offered` and `server_tools` were exactly `snapshot`, `open`, `find`, `act`, `read_rows`, `done`; `run` was absent.
- qwen's wa-332 SQL had the intended SQLite shape on the first attempt: `strftime('%m', order_date)`, `SUM(total_amount - shipping_cost)`, a date range, and `GROUP BY month`. It failed with `unknown_collection` only because the browser was on Magento's guest “Orders and Returns” form, not the authenticated My Orders collection. The live receipt had no collections to offer, so this was a navigation/authentication failure rather than a SQL-shape rejection.
- The wa-332 final run also exercised lenient done: qwen supplied `retrieved_data: null` for a RETRIEVE answer, and the server accepted it as `[]` with an explicit `interpreted_as` note instead of `invalid_result`.
- wa-345 failures were menu-discovery failures. qwen asked for `Reviews`, received only weak/near matches because the review entries are hidden inside the hover-dependent MARKETING menu, wandered SALES/ORDERS/CUSTOMERS, and stopped. It made zero tool-shape errors.
- wa-6 failures were wrong-location reads. qwen followed weak “By Products”/dashboard-widget candidates, then requested Product/Sales or Product/Quantity columns from dashboard tables whose actual columns were Customer/Items/Total or Title/Price. The `unknown_column` recoveries were correct, but the model treated them as terminal instead of continuing to REPORTS > Bestsellers.
- Official WebArena scores remained **0.0/failure** for these final qwen runs. The useful conclusion is narrower but important: the large class of Round-5d input-shape failures is gone or recoverable in the paths exercised; qwen's remaining failures are primarily navigation, authentication, and stopping behavior.

### Remaining Round-5d risks

1. **Hidden-menu/semantic navigation is still the dominant small-model blocker.** “Reviews” does not lexically map to MARKETING before hover discovery, and “Top Selling Products” does not lexically map to Bestsellers. Low-score nearest candidates can still be distracting (for example zero-score unrelated menu items); suppressing or replacing those suggestions with safer exploration actions is a follow-up.
2. **Authentication state complicates shop tasks.** `ensure-state` invalidates the server-side shopping session even though the storage-state file contains cookies. The task text gives re-authentication credentials, but qwen did not use them reliably. A scripted login fixture would make future shop spot checks measure retrieval rather than re-login behavior.
3. **Traversal completeness is not guaranteed on all Magento grids.** wa-345 loses the next control at page 18 (341/351 rows). SQL correctly marks such results partial/non-definitive, but complete answers need a more robust pager strategy.
4. **Compact receipts are a trade-off.** They are much smaller and retain the most useful handles, but immediate post-action control extraction can occasionally be empty after a navigation; `snapshot`/`find` remains the recovery. Full detail is still available with `detail="full"`.
5. **SQL is only as complete as extraction.** SQL itself is deterministic and read-only, but aggregation correctness depends on the collection population traversal and type inference. First-prompt schema cost also increased; concise small-profile schemas are a worthwhile next optimization.

## Round 5d review fixes

- `read_rows` split into `_read_rows_sql` / `_read_rows_structured`; `open` shares `_open_envelope`; inline `import time` statements hoisted.
- SQL sandbox reviewed: in-memory DB, authorizer allows only SELECT/READ/FUNCTION (denies PRAGMA, ATTACH, writes, recursive CTEs, `load_extension`), single statement, step/time limits, truncation flag.
- Known debt: several pre-existing functions still exceed ~40 lines and grew slightly this round (`inputs._normalize_column_references` 55, `inputs._normalize_one_measure` 50, `core.done` 48, `mcp_app.build_mcp` 165).
- After review: full suite **1248 passed, 4 skipped**; naive caller 29/29, 5/5, 0 dead ends; replay 141 rows, 0 dead ends.

## Round 5e: forgiving SQL, row actions, stale-ref identity, and terminal answers

### What changed

1. **Forgiving SQL identifier resolution.** `read_rows(sql=...)` now treats the query as belonging to one extracted collection. A single unknown `FROM`/`JOIN` spelling such as `Products`, `product_showcases`, `customer_orders`, or `Orders` is rewritten to the real SQLite table with an `sql.table` note. When the supplied `collection` itself is invented, the server first tries the SQL table as a collection name and then scores visible collections by title plus column evidence; unique matches are interpreted with notes, ties return candidates with copyable `read_rows` calls, and no-match cases return available collections plus copyable `open`/`read_rows` calls. Missing SQL columns are corrected only when one clearly unique fuzzy match exists (`date` → `order_date` with an `sql.column` note). Otherwise the error contains the SQLite message, typed schema, nearest columns, and a copyable corrected/example SQL call. Names defined by SQL CTEs remain local tables and are never mistaken for invented collection spellings.
2. **Structured unknown-column recovery.** `where`/`sort`/`columns` references that are not row fields now report nearest available columns, matching collections that do have the field, a fallback `read_rows` call without the unknown constraint, and explicit evidence about whether a same-named visible page filter exists. When a visible facet exists, the recovery includes its control refs/copyable act calls and an `open(view=...)` call. When it does not, the receipt now says so explicitly instead of implying one.
3. **Row-scoped and verb-shaped actions.** Refs such as `C1_row_1:btn_add_to_cart` and `C1_row1`, `product_ref`/`row_ref` forms, and `{row: n, collection: C1, label/op: ...}` resolve to a control inside that visible row. Unknown verb ops such as `add_to_cart`, `remove`, and `clear` map to the best matching control with an interpretation note. Ambiguous or absent controls return the row/page's real controls with copyable `act` calls; nothing is dispatched on those errors.
4. **Recorded reference identity.** Every ref handed out now records stable visible identity: role, label, context, tag, href, group, and row membership when known. A stale ref first requires exact role/label/context/tag/href/group identity; if extraction context changed, it can still rebind through the recorded identity only when the current page has one clearly best candidate (for example the same exact label plus href, or row membership evidence). Gone or ambiguous targets fail with fresh candidate controls and copyable calls. Compact action receipts retain `target_ref` and re-resolution metadata.
5. **More lenient terminal answers.** `done` now parses stringified JSON answer objects, uppercases enum spellings, coerces a contradictory `task_type` to the host schema's single enum when status/data are otherwise consistent, drops forbidden non-null `retrieved_data` for null schemas with a note, converts `[null]` to `[]`, wraps one plain string as one retrieved item, and lets schema validation stringify numeric retrieved items. Truly contradictory answers still return `invalid_result` with field errors and a copyable corrected `done` call.

### Focused and offline verification

- Round-5e/5d focused tests on final code: **26 passed in 17.40 s**; the full-suite result below is authoritative for all regression coverage.
- Final naive-caller audit (`runs/tool-v2/naive-caller-5e.json`): **39/39 positive variants accepted or interpreted, 7/7 negative variants helpful, 0 dead ends**.
- Final explore128 replay (`runs/tool-v2/explore128-error-replay.md`): **141 rows, 0 dead ends** — 130 now interpreted, 6 now succeed, 4 helpful errors with options, and 1 helpful error with a copyable fix.
- The exact 24 qwen3 Round-5d error calls were extracted from `runs/local-agent/webarena-dev-qwen3-5d` and replayed through current offline surrogates using the real dev-task answer schemas (`runs/tool-v2/round5d-qwen-error-replay-5e.json`). Result: **14 interpreted, 10 helpful errors, 0 dead ends**.

Before/after for those 24 calls:

| original class | count | Round-5e result |
|---|---:|---|
| `read_rows unknown_collection` | 4 | 1 interpreted; 1 truthful absent-`Cart` helpful error; 2 reach a more precise `invalid_sql` recovery for the absent `total_amount` column |
| `read_rows invalid_sql` | 3 | all interpreted (invented table and fuzzy `date` correction) |
| `read_rows unknown_column` | 4 | all remain helpful `unknown_column` errors with nearest columns/fallbacks; these are absent semantic fields (`capacity`, `results`, `uses`, `frequency`), not spelling mistakes the server should invent |
| `act invalid_argument` / `act invalid_ref` | 5 | all interpreted as row-scoped or verb-shaped control clicks |
| `act stale_ref` | 3 | helpful errors with fresh alternatives; these are legacy refs whose identities were never recorded before Round 5e |
| `done invalid_result` | 5 | all interpreted through task-type, null-row, forbidden-data, or stringified-answer coercion |

The 10 remaining helpful errors are intentional rather than dead ends: the surrogate `capacity` case points at a visible Capacity filter; absent columns list nearest columns and a fallback; absent `Cart` explains that no such collection is visible; `total_amount` is not a safe unique correction for `Order`/`Order Total`; and the three pre-Round-5e stale refs have no recorded original identity to rebind safely.

### Live WebArena checks

State was reset with `uv run python -m tools.webarena_smoke16 ensure-state` before the final live run. Receipts are in `runs/tool-v2/round5e-live-checks.json`.

- On the shop Men category, `act({"op":"click","ref":"C1_row_1:btn_add_to_cart"})` was interpreted as clicking the live `Add to Cart` ref `web-1:r1:n29` in row 1 (`row_key=30532`) and dispatched successfully.
- On My Orders, `read_rows("Orders", sql="SELECT MAX(date) AS latest_date FROM customer_orders", scope="traverse")` rewrote the invented `customer_orders` table to `c1` with an `sql.table` note and returned `2023-05-17` over 37 extracted source rows.

### qwen3:8b spot checks

State was reset before each task invocation. wa-202/wa-284 used `runs/local-agent/spot-5e`; their observed paths do not exercise the later orthogonal hardening for absent-filter wording, SQL CTE names, href-based stale tie-breaks, or internal refactors. The first wa-793 run in that directory predated the final compact `C1_row1` spelling fix, so wa-793 was rerun with final code in `runs/local-agent/spot-5e-final`; the table uses that final rerun. Official WebArena scoring remained 0.0/failure for every repeat.

| run | official score/status | harness outcome | calls | error calls | total tokens | wall s | terminal |
|---|---|---|---:|---|---:|---:|---|
| wa-793 `__0` | 0.0 / failure | wrong_answer | 6 | 2 (`unknown_collection`, `unknown_control`) | 4,937 | 148.7 | `done` |
| wa-793 `__1` | 0.0 / failure | wrong_answer | 6 | 2 (`unknown_collection`, `unknown_control`) | 4,937 | 139.9 | `done` |
| wa-202 `__0` | 0.0 / failure | wrong_answer | 4 | 2 (`unknown_collection`, `invalid_sql`) | 18,654 | 166.6 | `done` |
| wa-202 `__1` | 0.0 / failure | textual_final | 3 | 2 (`unknown_collection`, `invalid_sql`) | 18,423 | 152.0 | text-only final |
| wa-284 `__0` | 0.0 / failure | wrong_answer | 6 | 1 (`unknown_column`) | 34,230 | 282.8 | `done` |
| wa-284 `__1` | 0.0 / failure | wrong_answer | 4 | 0 | 15,471 | 183.1 | `done` |

Important observations:

- **wa-793:** `FROM Products` now succeeds with an `sql.table` note, both `C1_row1` and `C1_row_1` spellings dispatch the row's Add to Cart control, and `done` accepts/coerces qwen's `MUTATE` answer to the host schema's single `RETRIEVE` enum with a note. The remaining `Cart` and `clear` errors are truthful: no cart collection/clear control was visible. They carry candidates/copyable controls rather than dead-ending.
- **wa-202:** qwen issued dependent `open` and `read_rows` calls in parallel, then queried the dashboard because the hover/menu-driven admin Orders page was never reached. The resulting `unknown_collection`/`invalid_sql` errors contain the intended `open` recovery or real dashboard schema. This is still navigation failure, not SQL syntax rejection. One repeat ended as text-only final despite the server accepting lenient `done` shapes.
- **wa-284:** qwen followed the recovery from the wrong `Shoes > Storage` destination to `Home & Kitchen > Storage & Organization`. In one repeat the absent `Capacity` column produced a helpful recovery and qwen copied the fallback title/price read, but then chose the cheapest visible item without proving the 12-pair constraint; in the other it made zero tool errors and incorrectly concluded `NOT_FOUND_ERROR`. Product capacity is semantic detail text, not currently an extracted row column or visible filter.
- Across all final spot repeats, first-call validity stayed 1.00, invalid JSON/hallucinated/schema-invalid/textual tool calls stayed 0, and there were no malformed-action dead ends.

### Full suite

`uv run pytest -q`: **1259 passed, 4 skipped in 476.68 s (0:07:56)**. The log is `runs/tool-v2/round5e-pytest.log`. Baseline was 1248 passed/4 skipped; the net +11 passes come from the new Round-5e coverage and updated replay coverage.

### Remaining Round-5e risks

1. **Hidden-menu/semantic navigation is still the primary blocker.** Admin Orders/Reviews-style destinations behind hover menus and semantically mismatched labels are not solved by input forgiveness. Dependent parallel calls can also race navigation with reads; models still need to sequence open → observe/read.
2. **SQL results are not row-action identity.** SQL over visible rows returns values, not source row keys/refs. A model can infer `row_1` incorrectly when SQL ordering differs from visible row order. Carrying source row identity through SQL output is a useful follow-up.
3. **Semantic product attributes are outside the row schema.** Capacity, use count, and similar facts may live in product detail text rather than collection columns or visible facets. Recovery now tells the truth, but cannot manufacture the constraint.
4. **Legacy stale refs cannot always be saved.** Refs issued before identity recording have no trustworthy original identity; the server correctly returns fresh nearby controls instead of guessing. Newly issued refs carry identity metadata.
5. **Fuzzy correction is deliberately conservative.** It rewrites only unique high-confidence table/column/control matches. Ambiguous semantic cases still require the model to copy one of the supplied candidates.
6. **Extraction completeness still bounds SQL correctness.** The SQL engine is deterministic, but aggregates over partial traversal remain partial and are marked as such; complete pager coverage remains separate work.

## Round 5e review fixes

- Stale-ref rebinding: a ref recorded inside a collection row (row key/text) never rebinds to a control in a different row or outside any row; regression test fails without the guard (wrong item would be added to cart) and passes with it.
- Bench: `--grounder-rules FILE` appends task-agnostic behavior rules to the grounder arm's system prompt only (`runs/local-agent/prompts/m2-rules.txt`); driver passes `EXTRA_ARGS`.
- After review: full suite **1260 passed, 4 skipped**; naive caller 39/39, 7/7, 0 dead ends; replay 141 rows, 0 dead ends.
