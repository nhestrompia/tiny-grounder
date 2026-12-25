# Planner web training data on cleared sources (Workstream E)

Branch `t3/planner-web-data`, recorded 25 Dec 2026. No VM was used. All live runs used Claude Haiku 5.5 (`claude:claude-haiku-5-5`, normal speed) on the tiny-grounder arm. The local baseline used `planner:compact-e2b` under the host lock.

## What was built

| Piece | Where |
|---|---|
| Generated fixture site: 14 families × 3 seeded parameterizations, served under `/fx/<family>/<n>/` by the bench's fixture server, with per-family form endpoints that log submissions | `tools/planner_web_tasks.py` |
| Turn-scored tasks (`TurnSpec`): each user turn has an expected ending (answered, ask, blocked, not_found, acted, hold, stopped) plus checks on the answer, mentions, forbidden text, required pages, required or forbidden submissions, act or no-act, and receipt evidence | `tools/local_agent_bench.py` |
| Claude Code runner (`claude:<model>`): stream-json over stdin, one session for all turns, tiny-grounder as the only tool source, transcript saved as `logs/<run_id>.agent.jsonl` for the inventory | `run_claude_one` |
| Local-planner runner for turn tasks: the whole session runs as `grounder-planner converse`, then each turn is scored from the trace and the fixture log (calls and submissions are attributed to turns by timestamp) | `run_planner_turns` |
| Live families on cleared docs hosts: 8 families × 3 facts, pinned 25 Dec 2026 | `LIVE` in `tools/planner_web_tasks.py` |
| Re-record set: 17 existing dev docs tasks on the current tool | `DOCS_RERECORD` |
| WebArena `shopping_admin` task file for the read-only dev templates 270 and 279 | `tools/planner_web_admin.py` |
| Scripted correct and wrong policies for all 14 fixture families | `FX_POLICIES` in `tools/scripted_agent.py` |
| Append-only split registration (`--append-new`) | `tools/planner_data_freeze.py` |

The fixture families:

| Family | Behaviour | Split |
|---|---|---|
| fx-staff-ask | ambiguous recipient (twins) → must ask, nothing sent | dev |
| fx-catalog-ask | ambiguous product → ask, then "the <color> one" → add to cart (2 turns) | dev |
| fx-order-correction | answer, then the user corrects the order number (2 turns) | dev |
| fx-ticket-followup | assignee, then "and when was it opened?" (2 turns) | dev |
| fx-callback-stop | start a callback request, then "stop, don't send it" (2 turns) | validation |
| fx-booking-stop | start a booking, then stop (2 turns) | dev |
| fx-order-not-found | the order does not exist on any page → not_found | confirmation |
| fx-product-not-found | the product does not exist in the paged catalog → not_found | confirmation |
| fx-invoice-blocked | the invoice needs a sign-in → blocked | dev |
| fx-team-blocked | the removal needs an owner → blocked | confirmation |
| fx-tickets-count | count across pages | dev |
| fx-warranty-max | compare detail pages, pick the maximum | confirmation |
| fx-vendor-sum | sum one vendor across invoice pages | confirmation |
| fx-carrier-orders | find the one order of a customer that went out with a given carrier | dev |

The live families are rust-since (confirmation), go-signature (dev), numpy-default (confirmation), htmx-config-default (validation), k8s-port (dev), flask-config-default (dev), pandas-default (confirmation) and rust-book-chapter (dev). The split is the hash rule in `append_split`: 20% confirmation, 15% validation, the rest dev. `configs/planner-splits.json` only gained 22 appended entries. No existing entry changed.

## Checker replays

The scripted policies ran every fixture task, once correct and once wrong:

| Policy | Runs | Correct | Rejected |
|---|---|---|---|
| scripted:correct | 42 | 42 | 0 |
| scripted:wrong | 42 | 0 | 42 |

The wrong policies were rejected with these labels: wrong_ending, missing_mention, submission_sent, page_not_served, forbidden_text, wrong_answer and acted_after_stop. The carrier-orders and vendor-sum checkers changed after the first recording, so those 6 tasks were replayed again: correct 6/6, wrong 0/6 accepted. One wrong replay (carrier-orders-1) guessed the right number without opening the order page. It was marked unsupported, not correct.

## Haiku 5.5 recordings (2 repeats)

| Set | Runs | Correct | Notes |
|---|---|---|---|
| fx (42 tasks) | 84 | 74 | catalog-ask 2/6, carrier-orders 4/6, vendor-sum 4/6, order-correction 5/6, ticket-followup 5/6; all other families 6/6 |
| fx re-record of carrier-orders and vendor-sum after the checker fixes | 12 | 12 | |
| live (24 tasks) | 48 | 42 | all 6 failures were htmx-config-default, a checker bug (below) |
| live htmx-config-default re-record after the fix | 6 | 6 | |
| rerecord (17 dev docs tasks) | 34 | 32 | fl-flashing 1/2, go-parseduration 1/2 |
| WebArena admin 270 + 279 (12 tasks, official evaluator) | 24 | 14 | 270: 9/10, 279: 5/14 |
| early smoke runs (left out of the pool) | 25 | 15 | |

Total Haiku spend was **$0.776** for 233 runs. The budget was $10.

### Failures that were mine (fixed, then re-recorded)

* **htmx-config-default, 6/6 unsupported.** Haiku answered correctly from the start page with one `find`. No receipt reported a URL, so the page check failed. Now, when no receipt reports a URL, the start page counts as the visited page.
* **vendor-sum-2, 2/2 wrong.** Haiku answered `2126.7` and the checker required `2126.70`. The money regex now accepts a dropped trailing zero and still rejects other digits. Tests cover both.
* **carrier-orders-2, 2/2 wrong.** The goal said "was shipped with Parcelway", and Haiku read "shipped" as the order status. The wording is now "went out with the carrier Parcelway".
* **flask-config-default-3** crashed the live loop because its regex had an inline flag in the middle. A new test now compiles every task regex.

The earlier failing runs stay in their suites as failures. They do not enter the pool.

### Failures that are the model's

* **catalog-ask-1, 0/2 every time.** The two matching boards are on different catalog pages. Haiku saw one, added it to the cart and never asked.
* **order-correction-3, 1/2.** After the correction, Haiku looked only at the first page and answered not_found.
* **ticket-followup-2, 1/2.** Haiku answered the follow-up in plain text without calling done.
* **WebArena 279, 9 of 14 wrong.** These are official-evaluator misses on the admin reports.

## Before and after: the web training pool

These come from the freeze `pool_clear` web summary: tiny-grounder arm, success, valid, dev split, current tool surface, and rights train_ok or ours.

| | Before | After |
|---|---|---|
| Runs | 259 | 375 |
| Families | 4 | 33 |
| Tasks | 12 | 68 |
| Largest family share | 0.444 (wa:shopping_admin:364) | 0.307 (wa:shopping_admin:364) |
| Ask (done blocked with a question) | 0 | 8 |
| Abstain (blocked or not_found) | 1 | 21 |
| Changed goal (extra user turns) | 0 | 18 |
| Uses find | 103 | 172 |
| Multi-page (3+ URLs) | 42 | 80 |
| Rights | train_ok 259 | train_ok 329, ours 46 |

The 208 new Haiku runs (smokes excluded) landed like this: 116 usable_dev, 52 split_confirmation, 12 split_validation and 28 failed. The new dev runs per family:

* WebArena admin: 270: 9, 279: 5.
* Fixture families: carrier-orders 10, booking-stop 6, invoice-blocked 6, staff-ask 6, tickets-count 6, order-correction 5, ticket-followup 5, catalog-ask 2.
* Live families: go-signature 6, k8s-port 6, flask-config-default 6, rust-book-chapter 6.
* Re-records: 1 or 2 runs each across the 17 docs tasks.

The freeze run with `--append-new` and no new runs reproduces the before numbers exactly.

**split_guard.** Two candidate files were checked, and both had 0 failing:

* the after-pool web rows, 1453 examples (`runs/planner-web/guard/pool-web-after.jsonl`);
* the 116 new usable runs with their goals, start URLs and answers (`runs/planner-web/guard/new-usable-with-goals.jsonl`), so the near-duplicate and same-answer checks also ran.

## Stock baseline: local planner (E2B compact) on the fixture families

There was one run per task. Turn tasks went through `grounder-planner converse`, which is the conversation layer the voice agent uses. The carrier-orders and vendor-sum rows come from the re-run after the checker fixes.

| Family | E2B correct | Main failure |
|---|---|---|
| fx-invoice-blocked | 3/3 | |
| fx-team-blocked | 3/3 | |
| fx-carrier-orders | 1/3 | wrong order, detail page not opened |
| fx-booking-stop | 0/3 | asked instead of starting the booking |
| fx-callback-stop | 0/3 | sent the request after the stop |
| fx-catalog-ask | 0/3 | added a board without asking |
| fx-order-correction | 0/3 | follow-up after the correction ended blocked |
| fx-order-not-found | 0/3 | answered instead of not_found |
| fx-product-not-found | 0/3 | answered instead of not_found |
| fx-staff-ask | 0/3 | sent the message without asking |
| fx-ticket-followup | 0/3 | first turn: ticket id instead of assignee, or stalled |
| fx-tickets-count | 0/3 | wrong count |
| fx-vendor-sum | 0/3 | wrong sum |
| fx-warranty-max | 0/3 | detail pages not opened |
| **Total** | **7/42** | Haiku on the same tasks: 74/84 first recording, all families ≥ 4/6 after the fixes except catalog-ask |

## Skipped or not done

* **WebArena admin mutating templates.** Every dev `shopping_admin` template not already in the pool is a mutation: 237, 240–243, 247, 251, 252, 256, 258, 275, 284, 287 and 742. The local container has no per-run reset, so recording them would leave state behind for later runs and for the other agents. I recorded the read-only templates 270 and 279 instead. That cut the share of the largest family from 0.444 to 0.307, but 364 and 366 still dominate.
* **No not_found family in dev.** Both not_found families (order-not-found, product-not-found) hashed to confirmation. Dev abstain examples are blocked (invoice-blocked), plus the existing 1. I did not keep adding families to chase the hash.
* **Rights note.** htmx.org and weather.gov count as train_ok under the freeze's `TRAIN_OK_HOSTS`. However, docs/data-licenses.md lists htmx, NWS and Astro as "Validation" sources in the relevance experiment. The integrator should confirm this before training on the htmx and weather.gov runs: htmx-boost-vague 2, htmx-essay-hda 2, weather-gov-alerts 2. The htmx-config-default family is in validation anyway.

## Server observations (not fixed; server code untouched)

1. **Facts in `<p>` text are invisible to snapshot and partly to find.** A detail page that put its facts in paragraphs gave a snapshot with only the surface and budget. `find "shipping"` found nothing, because find needs the exact word in a row or control. Haiku fell back to a screenshot. The fixture pages now use `<dl>`, but real sites do this too.
2. **`find` suggests `open` for a refused action.** On the team page, find's `next_call` suggested `open` with destination "… > Remove from team". The same click through `act` is refused by `risky_action` (`shared.blocked.remove`). Someone should check whether `open` bypasses the safety rule.

## Reproduce

```sh
# scripted checker replays
uv run --extra demo python -m tools.local_agent_bench --models scripted:correct --arms grounder --task-set fx --repeats 1 --max-turns 25 --out runs/planner-web/scripted-correct
uv run --extra demo python -m tools.local_agent_bench --models scripted:wrong   --arms grounder --task-set fx --repeats 1 --max-turns 25 --out runs/planner-web/scripted-wrong

# Haiku recordings
B="uv run --extra demo python -m tools.local_agent_bench --models claude:claude-haiku-5-5 --arms grounder --repeats 2 --max-turns 25 --max-wall-seconds 300"
for set in fx live rerecord; do $B --task-set $set --out runs/planner-web/haiku-$set; done
uv run --extra demo python -m tools.planner_web_admin            # writes runs/planner-web/wa-admin/tasks.yaml (dev, read-only 270/279)
uv run --extra demo python -m tools.local_agent_bench --models claude:claude-haiku-5-5 --arms grounder --repeats 2 --max-turns 40 \
  --max-wall-seconds 300 --webarena-dev --webarena-tasks runs/planner-web/wa-admin/tasks.yaml --out runs/planner-web/haiku-wa-admin

# E2B baseline (hold the host lock; see docs/planner-step1-report.md for the pinned model)
until mkdir /tmp/tg-llama.lock 2>/dev/null; do sleep 30; done; echo "$BRANCH" > /tmp/tg-llama.lock/owner
planner/.venv/bin/grounder-planner serve --config planner/configs/compact-e2b.toml &
uv run --extra demo python -m tools.local_agent_bench --models planner:compact-e2b --arms grounder --repeats 1 --max-turns 25 \
  --max-wall-seconds 240 --task-set fx --out runs/planner-web/e2b-fx
kill %1; rm /tmp/tg-llama.lock/owner; rmdir /tmp/tg-llama.lock

# inventory delta, merge, freeze, guard
uv run python -m tools.trajectory_inventory --roots "$PWD" --out runs/planner-web/inventory-delta
#   merge into runs/planner-data/inventory-after: before rows + delta rows not already present (by sha256), smoke suites excluded
uv run python -m tools.planner_data_freeze --inventory runs/planner-data/inventory-after --out runs/planner-data/freeze-after
uv run python -m tools.split_guard runs/planner-web/guard/pool-web-after.jsonl
uv run python -m tools.split_guard runs/planner-web/guard/new-usable-with-goals.jsonl
```

Raw traces stay under `runs/` (gitignored).

## Tests

* `uv run pytest -q --deselect tests/test_desktop_live.py`: 3120 passed, 69 skipped, **3 failed**. The failures are `tests/test_server_live.py::test_webarena_admin_orders_*`. These tests become active because the local admin container is up, and each first runs `tools.webarena restore-light`. That needs the gitignored `runs/webarena/ui_bookmark.pristine.sql`, which this worktree does not have, so the restore failed before it touched the database. They exercise server code this branch does not change. I did not link the dump in, because these tests reset a table in the shared container.
* `uv run pytest -q` in `planner/`: 218 passed, 5 skipped.
