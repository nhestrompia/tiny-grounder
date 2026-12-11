# Cross-surface canary

Use the canary before scheduling benchmark agents. `--dry-run` sets up each task, checks that the untouched state
fails, runs a scripted oracle, and checks that the result passes. It does not start an agent CLI or call a model.
`--list` needs no apps or task data.

```sh
uv run python -m tools.canary --list
```

## WebArena tune and held-out groups

The WebArena tasks have three named groups. `tune` is the existing five-task development set (`wa-25`, `wa-43`,
`wa-204`, `wa-238`, `wa-269`). `heldout` contains the first 20 sibling development tasks for regression checks, and
`heldout2` contains a second fresh set of 20 development task instantiations. Neither held-out group may be tuned
directly. Repeat `--task-group` to combine groups; omit it to keep the cross-surface registry behavior.

```sh
uv run python -m tools.canary --list --task-group heldout2
uv run python -m tools.canary --dry-run --surface web --task-group heldout2 --webarena-root "$WEBARENA_ROOT"
uv run python -m tools.canary --surface web --task-group tune --task-group heldout --task-group heldout2 \
  --repeats 3 --arm tiny-grounder --agent "$CANARY_AGENT" --webarena-root "$WEBARENA_ROOT"
```

The split source is the frozen `split/split.json` produced by `runs/webarena/split/make_split.py` in the provisioned
WebArena checkout. The split is family-disjoint by `intent_template_id`: all families touched by the 40 pilot tasks
are development families, further whole families are stratified into development, and the remaining families are locked
for test. The canary loader accepts only IDs in `dev` minus `pilot_exposed` and decodes only those selected records
from the combined development distribution. It never uses the locked test task records. Membership tests decode only
`dev` and `pilot_exposed` integer ID arrays; they do not use the locked test split, task text, URLs, evaluators, or answers.

The first held-out set uses one task from each non-mutating non-pilot intent family outside the tuning families. The
second uses unused sibling instantiations from those families where they exist, plus one extra customer-account lookup
for string-answer balance. Both groups have 8 shopping-admin retrieval, 7 storefront retrieval, 4 storefront navigation,
and 1 shopping-admin navigation task, close to the eligible development distribution. `wa-793` is excluded despite
development membership because its cart objective changes shared site state. Every selected task is either retrieval-only
or has a read-only GET navigation target; setup also rejects mutation evaluators, non-GET navigation targets, POST bodies,
and modification events. Semantic categories overlap in the source benchmark, so each row records its primary category.
Selection reasons do not contain gold answers.

First held-out set:

| ID | Primary type | Site | Selection reason (no gold answer) |
|---|---|---|---|
| `wa-4` | admin-grid | shopping-admin | admin top-N sales aggregation; independent intent family; retrieval-only evaluator |
| `wa-109` | aggregation-sort | shopping-admin | admin monthly order-count aggregation over a date range; independent intent family; retrieval-only evaluator |
| `wa-120` | filter-heavy | shopping-admin | admin review-grid rating filter; independent intent family; retrieval-only evaluator |
| `wa-148` | string-answer | shopping | storefront purchase-attribute lookup with a string answer; independent intent family; retrieval-only evaluator |
| `wa-209` | admin-grid | shopping-admin | admin customer-grid exact filter; independent intent family; retrieval-only evaluator |
| `wa-213` | filter-heavy | shopping-admin | admin low-rating review-grid filter; independent intent family; retrieval-only evaluator |
| `wa-231` | string-answer | shopping | storefront order-status lookup with a string answer; independent intent family; retrieval-only evaluator |
| `wa-245` | admin-grid | shopping-admin | admin review aggregation for the most dissatisfied customer; independent intent family; retrieval-only evaluator |
| `wa-274` | navigation-url | shopping | storefront search-results URL navigation; independent intent family; read-only GET target |
| `wa-279` | aggregation-sort | shopping | storefront product-name and price-range aggregation; independent intent family; retrieval-only evaluator |
| `wa-284` | filter-heavy | shopping | storefront price/capacity-filtered product navigation; independent intent family; read-only GET target |
| `wa-288` | aggregation-sort | shopping-admin | admin cancellation-history customer lookup; independent intent family; retrieval-only evaluator; avoids the smoke-exposed sibling |
| `wa-300` | navigation-url | shopping | storefront status-filtered order-detail navigation; independent intent family; read-only GET target |
| `wa-320` | aggregation-sort | shopping | storefront monthly refund aggregation; independent intent family; retrieval-only evaluator |
| `wa-325` | navigation-url | shopping | storefront descending-price sorted listing URL; independent intent family; read-only GET target |
| `wa-331` | aggregation-sort | shopping | storefront monthly spend aggregation excluding shipping; independent intent family; retrieval-only evaluator |
| `wa-334` | string-answer | shopping | storefront last-order date lookup with a string answer; independent intent family; retrieval-only evaluator |
| `wa-345` | admin-grid | shopping-admin | admin review-count aggregation over a date filter; independent intent family; retrieval-only evaluator |
| `wa-387` | filter-heavy | shopping | storefront reviewer retrieval with brand and rating filters; independent intent family; retrieval-only evaluator |
| `wa-704` | navigation-url | shopping-admin | admin sales-report navigation over a relative date range; independent intent family; read-only GET target |

Second held-out set:

| ID | Primary type | Site | Selection reason (no gold answer) |
|---|---|---|---|
| `wa-3` | admin-grid | shopping-admin | admin top-N sales aggregation; fresh sibling instantiation; retrieval-only evaluator |
| `wa-107` | aggregation-sort | shopping-admin | admin monthly order-count aggregation over a date range; fresh sibling instantiation; retrieval-only evaluator |
| `wa-123` | filter-heavy | shopping-admin | admin review-grid rating filter; fresh sibling instantiation; retrieval-only evaluator; avoids the smoke-exposed sibling |
| `wa-146` | string-answer | shopping | storefront purchase-attribute lookup for the customer's own order; fresh sibling instantiation; retrieval-only evaluator |
| `wa-210` | admin-grid | shopping-admin | admin customer-grid exact filter; fresh sibling instantiation; retrieval-only evaluator |
| `wa-215` | filter-heavy | shopping-admin | admin low-rating review-grid filter; fresh sibling instantiation; retrieval-only evaluator |
| `wa-233` | string-answer | shopping | storefront order-status lookup for the customer's own order; fresh sibling instantiation; retrieval-only evaluator |
| `wa-246` | admin-grid | shopping-admin | admin review aggregation for the most dissatisfied customer; fresh sibling instantiation; retrieval-only evaluator |
| `wa-275` | navigation-url | shopping | storefront search-results URL navigation; fresh sibling instantiation; read-only GET target |
| `wa-281` | aggregation-sort | shopping | storefront product-name and price-range aggregation; fresh sibling instantiation; retrieval-only evaluator |
| `wa-285` | filter-heavy | shopping | storefront capacity-filtered product navigation; fresh sibling instantiation; read-only GET target |
| `wa-290` | aggregation-sort | shopping-admin | admin cancellation-history retrieval; fresh sibling instantiation; retrieval-only evaluator; avoids the smoke-exposed sibling |
| `wa-301` | navigation-url | shopping | storefront status-filtered order-detail navigation; fresh sibling instantiation; read-only GET target |
| `wa-319` | aggregation-sort | shopping | storefront monthly refund aggregation; fresh sibling instantiation; retrieval-only evaluator |
| `wa-326` | navigation-url | shopping | storefront relevance-sorted listing URL navigation; fresh sibling instantiation; read-only GET target |
| `wa-332` | aggregation-sort | shopping | storefront monthly spend aggregation excluding shipping; fresh sibling instantiation; retrieval-only evaluator |
| `wa-335` | string-answer | shopping | storefront last-order date lookup for the customer's own order; fresh sibling instantiation; retrieval-only evaluator |
| `wa-336` | string-answer | shopping | storefront last-order date lookup for the customer's own order; second fresh sibling instantiation; retrieval-only evaluator |
| `wa-344` | admin-grid | shopping-admin | admin review-count retrieval; fresh sibling instantiation; retrieval-only evaluator |
| `wa-705` | navigation-url | shopping-admin | admin sales-report navigation over a relative date range; fresh sibling instantiation; read-only GET target |

## Tasks and verifiers

| ID | Surface | App | Gap type | What the verifier checks | Verification status |
|---|---|---|---|---|---|
| `wa-25` | Web | Shopping | — | Complete set of reviewers who match the text and rating filter | Passed, live reviews |
| `wa-43` | Web | Shopping Admin | — | Top three search terms from the Uses column | Passed, live grid |
| `wa-204` | Web | Shopping Admin | — | Ordered product names and prices for the latest completed order | Passed, source answer |
| `wa-269` | Web | Shopping | — | Final category URL includes the requested price filter | Passed, live target |
| `wa-238` | Web | Shopping | — | Final URL is the requested product in a nested category | Passed, live target |
| `wa-4` | Web | Shopping Admin | — | Extract top-N bestselling product names for a fixed month | Offline verifier controls pass; live dry-run pending |
| `wa-109` | Web | Shopping Admin | — | Extract monthly completed-order counts over a date range | Offline verifier controls pass; live dry-run pending |
| `wa-120` | Web | Shopping Admin | — | Extract review title and rating rows above a rating threshold | Offline verifier controls pass; live dry-run pending |
| `wa-148` | Web | Shopping | — | Look up a purchased item attribute as a string | Offline verifier controls pass; live dry-run pending |
| `wa-209` | Web | Shopping Admin | — | Look up customer identity fields through an exact phone filter | Offline verifier controls pass; live dry-run pending |
| `wa-213` | Web | Shopping Admin | — | Extract low-rated review title and rating rows | Offline verifier controls pass; live dry-run pending |
| `wa-231` | Web | Shopping | — | Look up the latest order number matching an order status | Offline verifier controls pass; live dry-run pending |
| `wa-245` | Web | Shopping Admin | — | Identify the most dissatisfied customer for a product line | Offline verifier controls pass; live dry-run pending |
| `wa-274` | Web | Shopping | — | Open a storefront search-results URL | Offline verifier controls pass; live dry-run pending |
| `wa-279` | Web | Shopping | — | Extract product names and a price range for a brand/category query | Offline verifier controls pass; live dry-run pending |
| `wa-284` | Web | Shopping | — | Open the least expensive product matching capacity and price constraints | Offline verifier controls pass; live dry-run pending |
| `wa-288` | Web | Shopping Admin | — | Look up the customer email associated with the most cancellations | Offline verifier controls pass; live dry-run pending |
| `wa-300` | Web | Shopping | — | Open the latest order-details page matching an order status | Offline verifier controls pass; live dry-run pending |
| `wa-320` | Web | Shopping | — | Calculate a monthly refund total including shipping | Offline verifier controls pass; live dry-run pending |
| `wa-325` | Web | Shopping | — | Open a search-results URL sorted by descending price | Offline verifier controls pass; live dry-run pending |
| `wa-331` | Web | Shopping | — | Calculate a monthly spend total excluding shipping | Offline verifier controls pass; live dry-run pending |
| `wa-334` | Web | Shopping | — | Look up the most recent purchase date for a product as a string | Offline verifier controls pass; live dry-run pending |
| `wa-345` | Web | Shopping Admin | — | Count reviews inside a calendar-month filter | Offline verifier controls pass; live dry-run pending |
| `wa-387` | Web | Shopping | — | Extract reviewers matching brand and rating filters | Offline verifier controls pass; live dry-run pending |
| `wa-704` | Web | Shopping Admin | — | Open an admin sales-report URL for a relative date range | Offline verifier controls pass; live dry-run pending |
| `wa-3` | Web | Shopping Admin | — | Extract top-two bestselling product names for a calendar year | Registry verifier wired; live dry-run pending |
| `wa-107` | Web | Shopping Admin | — | Extract monthly completed-order counts over a date range | Registry verifier wired; live dry-run pending |
| `wa-123` | Web | Shopping Admin | — | Extract review title and rating rows above a rating threshold | Registry verifier wired; live dry-run pending |
| `wa-146` | Web | Shopping | — | Look up the dimensions of a purchased item | Registry verifier wired; live dry-run pending |
| `wa-210` | Web | Shopping Admin | — | Look up customer identity fields through an exact phone filter | Registry verifier wired; live dry-run pending |
| `wa-215` | Web | Shopping Admin | — | Extract low-rated review title and rating rows | Registry verifier wired; live dry-run pending |
| `wa-233` | Web | Shopping | — | Look up the latest order number matching an order status | Registry verifier wired; live dry-run pending |
| `wa-246` | Web | Shopping Admin | — | Identify the most dissatisfied customer for a product line | Registry verifier wired; live dry-run pending |
| `wa-275` | Web | Shopping | — | Open a storefront search-results URL | Registry verifier wired; live dry-run pending |
| `wa-281` | Web | Shopping | — | Extract product names and a price range for a product query | Registry verifier wired; live dry-run pending |
| `wa-285` | Web | Shopping | — | Open the least expensive product matching storage-capacity constraints | Registry verifier wired; live dry-run pending |
| `wa-290` | Web | Shopping Admin | — | Extract SKUs from cancellations by the customer with the most cancellations | Registry verifier wired; live dry-run pending |
| `wa-301` | Web | Shopping | — | Open the latest order-details page matching an order status | Registry verifier wired; live dry-run pending |
| `wa-319` | Web | Shopping | — | Calculate a monthly refund total including shipping | Registry verifier wired; live dry-run pending |
| `wa-326` | Web | Shopping | — | Open a search-results URL sorted by relevance | Registry verifier wired; live dry-run pending |
| `wa-332` | Web | Shopping | — | Calculate monthly spend totals excluding shipping | Registry verifier wired; live dry-run pending |
| `wa-335` | Web | Shopping | — | Look up the most recent purchase date for a product | Registry verifier wired; live dry-run pending |
| `wa-336` | Web | Shopping | — | Look up the most recent purchase date for another product | Registry verifier wired; live dry-run pending |
| `wa-344` | Web | Shopping Admin | — | Count all reviews received by the shop | Registry verifier wired; live dry-run pending |
| `wa-705` | Web | Shopping Admin | — | Open an admin sales-report URL for a relative date range | Registry verifier wired; live dry-run pending |
| `web-gitlab-issues` | Web | GitLab | — | Project path/title and exactly the first three newest issue titles | Not live-verified: container absent |
| `web-gitlab-project` | Web | GitLab | — | Project path/title and default branch in the first Explore project row | Not live-verified: container absent |
| `web-reddit-posts` | Web | Reddit (Postmill) | — | First forum directory row, New sort, and exactly three post titles/authors | Not live-verified: container absent |
| `web-reddit-thread` | Web | Reddit (Postmill) | — | First forum/post and exactly three comment author/body prefixes | Not live-verified: container absent |
| `web-map-route` | Web | Map | — | Numeric pinned-route distance and duration within tolerance | Not live-verified: container absent |
| `mac-fixture` | macOS | GrounderFixture | — | AX checkbox is enabled and the status is ready | Passed in the current live verifier dry run |
| `mac-document` | macOS | Finder and TextEdit | — | The scratch file has the exact saved edit | Passed in the current live verifier dry run |
| `mac-settings` | macOS | System Settings | — | AX window and pane markers identify General > Language & Region | Passed in the current live verifier dry run |
| `mac-calculator` | macOS | Calculator | — | AX display shows the result | Passed in the current live verifier dry run |
| `mac-note` | macOS | Notes | — | The body of the newly created local note contains the requested line | Not live-verified in the current Notes account/console state |
| `mac-finder-icon-view` | macOS | Finder | — | AppleScript reports the uniquely named scratch window in icon view | Passed in the current live verifier dry run; ordinary task, not an AX-gap claim |
| `mac-preview-markup` | macOS | Preview | — | View menu state changes to Hide Markup Toolbar and setup restores its initial state | Unavailable in the current dry run because Preview was already open; ordinary task, not an AX-gap claim |
| `mac-fixture-icon-bold` | macOS | GrounderFixture | unnamed | Status is `bold-done` | Passed in the current live verifier dry run |
| `mac-fixture-icon-brush` | macOS | GrounderFixture | unnamed | Status is `brush-done` | Passed in the current live verifier dry run |
| `mac-fixture-icon-star` | macOS | GrounderFixture | unnamed | Status is `star-done` | Passed in the current live verifier dry run |
| `mac-fixture-icon-tag` | macOS | GrounderFixture | unnamed | Status is `tag-done` | Passed in the current live verifier dry run |
| `mac-fixture-icon-share` | macOS | GrounderFixture | unnamed | Status is `share-done`; the button has no AX label, description, value, or AXHelp | Passed in the current live verifier dry run |
| `mac-fixture-icon-archive` | macOS | GrounderFixture | unnamed | Status is `archive-done`; the archive action uses a safe non-destructive control with no AX label, description, value, or AXHelp | Passed in the current live verifier dry run |
| `mac-fixture-icon-grid` | macOS | GrounderFixture | absent | Status is `grid-done` for a hit region drawn inside one custom view | Passed in the current live verifier dry run |
| `mac-fixture-icon-pulse` | macOS | GrounderFixture | absent | Status is `pulse-done` for a hit region drawn inside one custom view | Passed in the current live verifier dry run |
| `win-notepad` | Windows | Notepad | — | The scratch file has the exact saved edit | Not live-verified |
| `win-calculator` | Windows | Calculator | — | UI Automation reports the expected display value | Not live-verified |
| `win-explorer` | Windows | File Explorer | — | UI Automation address bar shows the scratch subfolder | Not live-verified |
| `win-explorer-select` | Windows | File Explorer | — | UI Automation marks the named scratch file selected | Not live-verified |
| `win-settings` | Windows | Settings | — | UI Automation exposes both About section headings | Not live-verified |

There are 70 tasks: 50 web, 15 macOS, and 5 Windows. Forty-five web tasks are WebArena development tasks
(5 `tune`, 20 `heldout`, and 20 `heldout2`); five are custom read-only tasks. Eight macOS tasks form the controlled AX-gap slice.
The real-user Safari bookmarks task, the unverified Finder gallery task, and the VS Code activity-bar task were
removed: they either risked user data or were not verifiable icon gaps. Finder icon view and Preview markup
remain ordinary scratch tasks and are deliberately outside `ax_gap_slice` until raw axdump evidence proves a gap.

The source-answer oracle tests the verifier against the runtime answer after opening the live start page. It
does not reproduce the order lookup. The live-target oracles visit the destination in Chromium and check the
final URL. They do not reproduce the route an agent takes through menus and filters. The canary does not use
the official WebArena network-trace score. It checks the final URL for navigation and compares retrieval
results with the development config. The comparison ignores case and whitespace in text, preserves duplicates,
and keeps row order when the config requires it. `task_type` and `status` matching is case-insensitive.

## Custom web extraction contract

The five GitLab, Reddit, and Map tasks are custom read-only tasks. They are not WebArena TEST items: the
available development split has no development tasks for those sites, so using split tasks would require reading
locked data. Their extraction oracles derive the expected value from the local site immediately before the
control checks, then return the browser to the start page. They remain `not-live-verified` until the matching
local containers exist and both verifier controls pass. Defaults are GitLab `http://localhost:8023`, Reddit
`http://localhost:9999`, and Map `http://localhost:3000`; override them with `CANARY_GITLAB_URL`,
`CANARY_REDDIT_URL`, and `CANARY_MAP_URL` when a local deployment uses different ports. URLs are resolved when a
run starts, not when the module is imported.

Each custom prompt embeds an explicit JSON Schema through `terminal_prompts`. The schemas declare every property,
`required`, `additionalProperties: false`, and exact array lengths where the task asks for three rows. Reddit
thread bodies are normalized whitespace prefixes of at most 200 characters. Scrapers scope extraction to the main
content/list containers: GitLab project links must be two-segment rows in the projects list, issue links must end
in `/-/issues/<n>` and exclude `#notes`, Postmill forums must be directory rows and exclude `/f/all`, and the map
scraper waits for the directions result container. The map task pins coordinates and `fossgis_osrm_car`, accepts
`H:MM` or hour/minute text, and compares numeric distance within 0.2 in the source unit and duration within one
minute.

## Run a dry run

### Web

Use the existing Shopping and Shopping Admin containers on local ports `7770` and `7780`. The canary does not
manage containers. Install the repo's Playwright Chromium if it is missing.

```sh
uv run playwright install chromium
uv run python -m tools.canary --dry-run --surface web
```

If a linked worktree has no WebArena data, pass `--webarena-root "$WEBARENA_ROOT"` with the path to a provisioned
checkout's `runs/webarena` directory. It must contain `split/split.json` and the existing WebArena-Verified dataset
under `webarena-verified/assets/dataset/`. The loader checks the selected IDs against `dev` and excludes
`pilot_exposed` before opening the dataset. It scans record boundaries and IDs in the combined file but decodes
only the selected development records. It never reads locked test task records. The separate membership test extracts
only integer test-split IDs for disjointness checking. The binder's `eval-url-fence` protects training inputs. Do not use canary tasks, answers, or traces as training
inputs. See [the leakage audit](leakage.md).

The WebArena setup uses the existing local login helper configuration for both the storefront and admin. Each
task repeat creates one fresh temporary storage state, validates it in a clean browser context, and shares that exact
artifact across arms. If validation fails, the affected attempts are `invalid` rather than scored failures. Keep browser
storage, expected answers, and traces out of git.

### macOS

Use an unlocked desktop with an **English macOS UI**. Menu names, System Settings pane names, and Preview/Finder
menu-state checks are English literals. Grant Accessibility access to the process that runs `axdump`. Close
TextEdit, System Settings, Calculator, and Preview before running their tasks so the canary does not reuse
existing windows. Finder stays running, but Finder automation is scoped to `first window whose name is
<scratch-name>`; the scratch sidebar is hidden and the agent adapter permits only clicks/selection in that window.
The Preview task records the initial markup-toolbar state, starts from hidden, restores the initial state during
teardown, and blocks the Share button in the scoped adapter.

```sh
(cd grounder/extract/macos && swift build -c release)
(cd grounder/extract/macos/Fixtures/GrounderFixture && swift build -c release)
fixture=grounder/extract/macos/Fixtures/GrounderFixture
bundle="$fixture/.build/release/GrounderFixture.app/Contents"
mkdir -p "$bundle/MacOS"
cp "$fixture/.build/release/GrounderFixture" "$bundle/MacOS/"
cp "$fixture/Resources/Info.plist" "$bundle/"
uv run python -m tools.canary --dry-run --surface macos
```

Use `--axdump` and `--fixture` to reuse release binaries from another checkout. Pass the executable inside the
fixture app bundle to `--fixture`. The Finder and TextEdit task uses only a new temporary directory. The Notes
task requires permission for Notes automation and an enabled **On My Mac** account. It never falls back to a
synced account. It deletes only the note it creates. If the note does not open in a window with an exact title
match, the canary stops instead of exposing the main Notes window to an agent.

The fixture icon window is deterministic and contains no user data. It does not overlap the main fixture window.
Six image-only `NSButton`s have no accessibility label and no AXHelp fallback; `axdump pickText` therefore leaves
them unnamed. The former destructive trash action was replaced with a safe archive action. Two circular hit
regions are drawn inside one custom `NSView`, so the individual grid/pulse controls are absent from AX by
construction. Agent prompts name only semantic visual properties such as the star or blue grid icon, never
ordinal positions, and forbid the Fixture menu; the programmatic oracle uses the menu only as an independent
control.

### Windows

Use the interactive Windows 11 desktop in the [UTM VM](windows-vm.md). Copy or check out the repo in the guest
with `tools/` present. Use an English Windows UI. Close Notepad, Calculator, and Settings before their tasks.
Run the command in the guest desktop session, not through a noninteractive SSH service.

```powershell
uv run --extra windows python -m tools.canary --dry-run --surface windows
```

The runner creates new scratch folders inside the guest. It limits each agent to its prepared UI Automation
window. The guest commands, oracles, and agent launcher still need live validation.

## Arms and visual boundaries

Use `--surface` to select a platform. Use repeatable `--task` options for individual tasks or repeatable
`--task-group` options for named groups such as `tune`, `heldout`, and `heldout2`. Outside `--dry-run`, the runner requires
`--agent claude:<model>`, `--agent codex:<model>`, or `--agent devin:<model>`.

`tiny-grounder` is the default structured arm; `grounder` is an alias. In the plain arm the canary disables the
native adapter's screenshot, OCR, and coordinate-click capabilities before building the MCP server. The agent has
structured observation/actions only.

`tiny-grounder-visual` is a native-only structured-first arm with visual fallback. Its prompt documents the exact
fallback call:

```text
act(action={"op":"click_at","x":X,"y":Y,"surface":S,"revision":R})
```

Use a fresh revision. The fallback capture path does not shrink screenshots to a fixed byte budget. It normalizes
Retina pixels to the logical viewport, so `coordinate_frame.image_size == coordinate_frame.viewport`, then reads
the PNG bytes without inline transport. `click_at` is enabled in both the core safety policy and adapter policy,
and read-only prepared windows still reject coordinate clicks.

`screenshot-only` is the minimal vision baseline. It deliberately exposes no accessibility tree, refs, find,
rows, OCR, scroll, or navigation tools. Exact tool signatures are documented in the server instructions:

```text
screenshot(surface=None)
focus(surface)
click_at(x, y, surface, revision)
key(chord, surface, revision)
type_text(text, surface, revision, press_enter=False)
done(result={"completed": true})
```

`screenshot` focuses the target surface and returns the logical-viewport PNG plus the prepared `{surface,title}`
list. `click_at` returns only `{surface, revision, clicked: true}` or an error, where `revision` is the new
post-click payload revision; it never returns an AX action receipt. `key` sends one chord through the same
ScopedAX/ScopedUIA chord allowlists as the structured native arms. `type_text` requires the target surface and
current revision, rejects read-only windows, focuses the prepared window, uses the scoped AX/UIA text path rather
than unscoped keyboard scripting, treats CRLF as one Enter, and fails if no focused editable text control exists.
`mac-fixture` is excluded from this arm in code because its terminal state is menu-only and a window-scoped
screenshot baseline cannot faithfully operate the menu bar.

`tiny-grounder-label-oracle` is a fixture-mechanism arm, not the relevance oracle. It injects true short labels
only onto unnamed `AXButton` nodes in the `GrounderFixture Icons` window. Injection is keyed by node identity and
bounds order, preserves the real empty AX label for action verification, and never creates nodes for the absent
grid/pulse hit regions. The arm is applicable only to macOS `ax_gap_slice` tasks.

Web comparator arms are `pw-mcp`, `pw-mcp-compact`, `agent-browser`, `pw-mcp+observe`, `wdio-mcp`, and `cdt-mcp`.
They are web-only. Comparator `BrowserTask.goal` uses the legacy answer-oriented prompt text; the grounder MCP
uses `done(result={"answered": ...})`, while comparators keep their own `done(answer=...)` contract.

## Repeats, ordering, power, and cost

Use `--repeats R` for repeated measurements. Arm order is counterbalanced per `(agent, surface slice)` where the
slice is `general` or `ax-gap`: the offset is `(seed key + task index in slice + repeat index) modulo arm count`.
There is no reverse pass, so two- and three-arm schedules do not cancel positionally. Over `R=len(arms)` repeats
each arm occupies each position exactly once for a task, while the task-index term varies schedules across tasks.
Rows record `arm_order`, `arm_order_seed`, `arm_order_index`, and `repeat_index`. Run the baseline, visual arm,
and label-oracle in one invocation for the fixture mechanism gate; run the relevance oracle in the same
invocation when measuring the relevance ceiling, subject to its annotated-task coverage.

```sh
uv run python -m tools.canary --surface web --repeats 3 \
  --arm tiny-grounder --arm tiny-grounder-oracle --agent "$CANARY_AGENT" \
  --webarena-root "$WEBARENA_ROOT"
```

A multi-arm invocation that includes the oracle remains limited to the nine annotated tasks so rows are paired.

Power guidance: the current 50-task registry is directional only for small model differences, even though the
20-task WebArena held-out group gives a useful regression signal. Use `R=3` for release decisions. The registry is
now inside the approximate 50–65 total-task range for a powered 10-point success comparison, but 15–20 AX-gap
tasks repeated three times are still needed for the model gate. Do not expand with locked WebArena TEST data or
real-user application state.

Arm-applicability-aware attempt counts per repeat and model are:

- core cross-surface matrix: `50 + 9 relevance-oracle + 20 native visual + 49 screenshot-only + 8 label-oracle = 136 attempts`
- full matrix including six web comparators: `136 + 6×30 = 316 attempts`
- `R=3`: 408 core attempts or 948 full attempts per model

Prior measured paid-model matrices cost about `$0.09–$0.12` per attempt, but visual and screenshot-only arms are
expected to cost more because they send image tokens. Until those arms have measured cost history, budget roughly
`$35–$60` per model per repeat for the full matrix (`$105–$180` for `R=3`), with the upper end reserved for
image-heavy runs. Current free or rate-limited model pricing is not comparable with the earlier paid-model
measurements.

## Results, failure classes, and AX diagnostics

Each run writes a new `runs/canary/run-*/results.jsonl`. The directory is git-ignored. Native setup and native
valid-failure diagnostics write unbudgeted raw scoped axdump snapshots as `axdiag-*.json` in the same run
directory. They are diagnostics, never agent input and never counted in tool-response bytes.

Attempt rows contain verified success, input tokens, wall time in seconds, MCP tool calls, failure class,
screenshot call count, image bytes, and estimated screenshot tokens. `BenchRecorder` derives width and height
from the actual PNG bytes (using the recorded image size as a fallback), not the viewport. The image-token
estimate uses width × height / 750, the same rule as the existing benchmark log. Every attempt with
`attempt.valid == false` has row status `invalid` for every agent kind, including a missing MCP server summary.
Task verifiers must be read-only because they can run after harness-invalid attempts. Invalid rows still run the
verifier as a diagnostic when the arm produced an attempt, so `verified_success` can be true while the row remains
excluded from every success denominator; `input_tokens_per_success` stays valid-only,
and `verification_error` records the exception type if that diagnostic cannot run. Host-rejected nonexistent tool
calls are recorded as `rejected_tool_names` rather than foreign tools, while executed non-canary tools remain
`foreign_tools` and make the row invalid. Summaries count only valid attempts in attempts, valid failures,
success rate, token denominators, wall-time denominators, and screenshot accounting. They report
`invalid_attempts` separately and report failure classes per `(surface, ax_gap_slice)` stratum with keys such as
`macos:ax-gap` and `web:general`. Attempt rows carry
`task_group` and `category`. Each summary carries overall `wilson95` plus `by_task_group`; every group reports
valid attempts, verified successes, valid failures, success rate, and a Wilson 95% score interval. For example,
3 successes in 5 valid attempts is `0.6` with an interval of roughly `[0.231, 0.882]`, so small repeat counts
should be read as ranges rather than point rankings. Each summary also exposes `gate_inputs`: success rate,
input tokens per verified success, wall seconds per verified success, the valid-only comparison unit, and
stratified failure attribution.

The bare class `missing structure` is retired. Use this decision tree:

1. If the attempt is invalid for any agent kind, classify it as `harness or isolation` and exclude it from the
   AX-gap denominator.
2. If setup, task availability, verifier control failure, or missing metrics prevent a valid paired attempt,
   report it separately; do not count it as an agent failure.
3. For a valid failed attempt on an `ax_gap_slice` task in an AX-only arm (`tiny-grounder`, `grounder`,
   `tiny-grounder-oracle`, or `tiny-grounder-label-oracle`), inspect the deterministic raw-AX pre-tag only when
   the expected terminal state was not reached and the log contains no `risky_action` refusal:
   - if the target hit region/control has no corresponding AX node, classify `missing structure (absent from AX)`;
   - if the target control is present as an AX control but its label is empty or generic, classify
     `unnamed control`;
   - otherwise leave the provisional default `action or planning error` until trace review assigns
     `bad budget compression` or `paraphrase or icon miss`.

The exact model-gate denominator is **valid failures on `ax_gap_slice` attempts, stratified per surface**.
Invalid attempts, unavailable tasks, setup/verifier errors, and non-AX-gap tasks are excluded. In the current
macOS fixture slice, the absent cases are the custom-canvas grid/pulse hit regions; the unnamed cases are the six
image-only buttons, with no AXHelp fallback.

Devin rows also include cached input tokens, output tokens, the final answer, and the number of calls in the CLI
export. The export call count includes MCP discovery. When the export omits token counts, use the UTF-8 byte count
of its MCP observations. This is an export size, not a token estimate.

## Devin isolation

On Apple Silicon, the Devin arm uses the newest executable T3 Devin CLI installed under `~/.t3/tools/devin/`.
Sign in to Devin before running the canary. Each attempt uses print mode, a new workspace and home, and a copy
of the CLI sign-in file when present. The attempt loads only the selected arm's MCP server. It disables config
imports and plugin discovery, denies built-in tools, and enables the CLI's exec sandbox. Some built-in tools
still appear in the tool list or remain reachable through undocumented host integrations; the CLI does not expose
a switch that removes every non-MCP built-in. The deny list covers shell, filesystem, web, browser, computer-use,
subagent, preview, and MCP resource-read names known to the pinned CLI. Bare `screenshot`, `click`, and `type`
denials do not include `mcp_call_tool`, so the arm's screenshot-only MCP remains reachable through
`mcp__<server>__*`; regression coverage keeps this boundary explicit.

The ATIF audit is the hard isolation boundary. It scans both system and user steps for `<available_skills>` and
`## Available MCP Servers` anywhere in the message, requires exactly the selected server, rejects non-bundled
skills or user-step context leaks, and marks an attempt invalid if the export records a tool call outside the arm,
even if Devin denied the call.

## Icon-labeller decision gate

The icon-labeller gate is deliberately not circular. Fixture success alone cannot justify a model, and an
`absent from AX` control never justifies a labeller: a labeller cannot name a node that does not exist. Evaluate
three sub-gates independently and build the icon model only when both empirical sub-gates hold.

### Sub-gate 1: real-app prevalence and attribution

Run the read-only prevalence audit before looking at fixture outcomes:

```sh
uv run python -m tools.ax_gap_audit --corpus runs/roadmap/preregistered-ax-corpus.json
```

The corpus must be pre-registered before measurement. `tools/ax_gap_audit.py` reports `p_unnamed_real` after the
same `pickText` fallback order as axdump (title, description, non-secret value, help, placeholder), so an
AXHelp-only control is not counted as unnamed. It reports `p_absent_real` separately, and only for visible
controls declared as probes in the pre-registered corpus. Saved dumps can be evaluated with `--dump` for
reviewable fixtures. The audit never clicks, types, uses a model, or reads user documents.

The prevalence sub-gate additionally requires real-app failure attribution on non-fixture tasks. Use the
stratified `failure_classes` in arm summaries: count only valid failures, keep `(surface, ax_gap_slice)` strata
separate, and do not convert harness/isolation rows into AX evidence. The sub-gate passes only when the measured
real-app unnamed-control prevalence is materially nonzero and valid real-app failures are actually attributable
to unnamed controls rather than merely correlated with icon use. Absent-from-AX prevalence is reported as a
separate mechanism and can motivate structure extraction research, never the labeller.

### Sub-gate 2: fixture mechanism and ceiling

Run `tiny-grounder`, `tiny-grounder-visual`, and `tiny-grounder-label-oracle` on the same fixture AX-gap tasks,
agent, repeats, time limit, and call limit:

```sh
uv run python -m tools.canary --surface macos --repeats 3 \
  --task mac-fixture-icon-bold --task mac-fixture-icon-brush --task mac-fixture-icon-star \
  --task mac-fixture-icon-tag --task mac-fixture-icon-share --task mac-fixture-icon-archive \
  --task mac-fixture-icon-grid --task mac-fixture-icon-pulse \
  --arm tiny-grounder --arm tiny-grounder-visual --arm tiny-grounder-label-oracle \
  --agent "$CANARY_AGENT"
```

Use valid paired attempts only: same task and repeat, with invalid attempts excluded and reported. The mechanism
sub-gate passes only when the label oracle both:

1. beats plain `tiny-grounder` substantially on the controlled unnamed-button tasks; and
2. beats `tiny-grounder-visual` on verified success or on input tokens/time per verified success.

Exactly what "substantially" means must be pre-registered with the powered expansion. Until then, report the
comparison as directional rather than passing the gate. Label-oracle gains on the absent grid/pulse tasks are
impossible by construction and must not be interpreted as labeller evidence.

### Combined decision

Build the icon-labelling model only if sub-gates 1 and 2 both pass. If prevalence is real but the label oracle
does not beat the visual arm, coordinate vision is already the cheaper sufficient mechanism. If the fixture oracle
wins but real-app prevalence or valid failure attribution is absent, the fixture result is a ceiling artifact.
If either side lacks paired valid attempts or cost data, the combined gate is inconclusive, not a pass.

Arm summaries expose the inputs needed for this decision: `success_rate`, `input_tokens_per_success`,
`wall_seconds_per_success`, `invalid_attempts`, valid-only stratum counts, and `failure_classes` per
`(surface, ax_gap_slice)`. The prevalence audit supplies the real-app numerator and denominator. Do not combine
those denominators.

## Measure the relevance ceiling

Use `--arm tiny-grounder-oracle` with the same agent, task IDs, time limit, and call limit as `tiny-grounder` in
one invocation. The oracle arm passes a private, temporary match file to the same server with
`--relevance-oracle`. The server is unchanged when you omit this flag. The oracle retains matching items first in
an over-budget `snapshot`, promotes observed matches in `find`, and prefers matching edges that `open` already
allows. Rows can match in `snapshot` and `find`. The oracle does not change `read_rows` filters, sort order, or
SQL results. It does not fill extraction gaps, change budgets or safety rules, or add answer text.

Check matcher coverage separately from the verifier dry run:

```sh
uv run python -m tools.canary_oracle --surface web --webarena-root "$WEBARENA_ROOT"
uv run python -m tools.canary_oracle --surface macos
```

The coverage check accepts `--task`, `--axdump`, and `--fixture`. Keep the match file, WebArena reference values,
and oracle traces out of git and out of training data.

For kill gate 1, compare the same completed attempt set in both arms. Success gain is the oracle success rate
minus the baseline success rate, in percentage points. For each cost, compute
`1 - oracle_cost_per_success / baseline_cost_per_success`. The gate passes if success rises by at least 5
percentage points or if input tokens or wall time per verified success fall by at least 15%. The other metrics
must not regress. A missing cost or a zero baseline cost cannot establish a reduction. If setup or verifier
errors prevent a paired comparison, or a missing metric prevents the no-regression check, report the gate as
inconclusive rather than a pass.

## Expansion plan

1. Live-verify the eight fixture AX-gap tasks, the ordinary Finder/Preview tasks, the Notes task, and all five
   Windows tasks in their unlocked interactive environments.
2. Grow toward approximately 50–65 total tasks for a powered 10-point success comparison. Live-verify the five
   custom GitLab, Reddit, and Map tasks once their containers are provisioned. Add shopping/shopping-admin
   development tasks with coverage for grids, filters, linked views, and sparse labels. Do not use locked WebArena
   split data to fill site gaps.
3. Grow the controlled AX-gap slice to 15–20 tasks and use `R=3` for the model gate. Prefer deterministic fixture
   windows or isolated-profile fixture applications. Never use real-user browser profiles, bookmarks, sync data,
   or documents.
4. Grow to 15 Windows tasks. Add tasks in UTM with coverage for lists, dialogs, tables, and read-only settings.
5. Freeze the task list and comparator mapping before a release run. Add Microsoft Hybrid Computer Use and
   Windows-MCP where they can run the same task safely. Record install size and cold start alongside canary
   metrics. Reserve full multi-arm matrices for release checkpoints and use the recorded arm-order seed in the
   release note.
