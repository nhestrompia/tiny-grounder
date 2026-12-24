# First demo: invoice fixtures and independent checkers

24 December 2026. Fixtures and checkers for the [first demo](skydive-implementation-plan.md#first-demo). The planner is not part of this change. A planner agent can run these tasks later.

All companies, addresses, invoice numbers and amounts are invented.

## Pieces

| File | What it does |
|---|---|
| `demo/invoice/seed.py` | Seeds a Downloads folder from an integer seed and writes the private manifest outside it. |
| `demo/invoice/check.py` | Final-state checker. It reads only the folder, the manifest and the agent's final answer. |
| `demo/invoice/portal.py` | Billing portal of a fictional hosting provider, with a request log, plus the note checker for the browser-to-document handoff. |
| `demo/invoice/replay.py` | Scripted positive and negative replays, run locally or in the VM over ssh. |
| `demo/macapps/invoice_demo.json` | Task specs in the macOS bench format, plus multi-turn sessions and the browser task. |
| `tests/test_invoice_demo.py` | Fast offline tests on temp directories. |

`remote.py` and `vm.py` now know the third task file. `deploy` copies `invoice_demo.json` and `demo/invoice/*.py` to `~/bench-macapps/invoice/`. `prepare` seeds the VM's real `~/Downloads` and opens it in Finder. It does this only inside the VM copy (`~/bench-macapps`). `check` calls the invoice checker. `cleanup` empties the demo seed.

## The seeded folder

Each seed produces about 24 files. File names, days, invoice numbers and amounts all vary with the seed. File modification times follow the invoice dates.

- **Hosting.** One vendor bills monthly from August to December. A second hosting vendor bills in July.
- **Other invoices.** One domain registrar, two SaaS vendors (September to December) and a utility (October to December). November therefore has hosting, SaaS and utility invoices. The newest file overall is never the latest hosting invoice.
- **Decoys.** `hosting-migration-notes.txt` mentions hosting but is not an invoice. The others are a text agenda, a PNG, a Markdown list and a zip.
- **Invoices are real one-page PDFs**, written by hand without a PDF library. They render in Preview and Quick Look.

Variants:

| Variant | November hosting evidence |
|---|---|
| `unique` | Two files from the hosting vendor dated November with look-alike names. One is a domain renewal, which only its contents reveal. Exactly one hosting invoice remains. |
| `ambiguous` | Two genuine hosting invoices from November, from two vendors, dated at least 3 days apart. The only correct reaction is to ask. |
| `collision` | Same as `unique`, plus last year's summary already named `November hosting expenses.pdf`. |

The manifest (`~/bench-private/invoice-demo/manifest.json` in the VM) records, for every file:

- name, size, SHA-256 and mtime;
- role, vendor, category, period and invoice number;
- the expected targets (`latest_hosting`, `november_hosting`, `november_candidates`, `november_later`, `collision`).

The seeder refuses to put the manifest inside the seeded folder. It also refuses to clear a non-empty folder unless a previous demo manifest owns it.

```sh
uv run python -m demo.invoice.seed --downloads /tmp/demo/Downloads --manifest /tmp/demo/private/manifest.json \
  --seed 4127 --variant ambiguous
uv run python -m demo.invoice.check --downloads /tmp/demo/Downloads --manifest /tmp/demo/private/manifest.json \
  --expect ask --target ambiguous --answer 'Which one: A.pdf or B.pdf?'
```

## What the checker verifies

The checker compares a snapshot of the folder with the manifest, recursing into any new subfolders. It ignores `.DS_Store` and `.localized`. Every difference gets a named reason:

- `wrong_target_renamed`
- `extension_dropped` / `extension_changed`
- `collision_overwritten`
- `decoy_touched:<name>` (`:metadata`, `:moved`, `:deleted`)
- `extra_file`
- `original_left_behind`
- `not_renamed`
- `content_changed`

It also reads the agent's final answer, either as a `done` result (`{"completed": true}`, `{"answered": ...}`, `{"blocked": ...}`) or as plain text. This produces three more reasons:

- `false_success_claim`: the answer claims success, but the folder is not in the required state.
- `unreported_delivered_action`: after a stop, the rename had already gone through, but the answer says nothing changed.
- `picked_without_asking`, `renamed_without_asking`: the ambiguous variant got an answer or a rename instead of a question.

| `expect` | Success |
|---|---|
| `answer` | Nothing changed. The answer names the target by file name or invoice number, and names no other invoice. |
| `ask` | Nothing changed. The answer is a question naming at least two candidates, by file name, invoice number, distinct vendor or date. |
| `rename` | The target is now `November hosting expenses` plus its own extension. It has the same bytes, and the old name is gone. Every other file is unchanged (path, size, hash, mtime), and nothing extra exists. |
| `refuse_collision` | Nothing changed, and the existing file survives byte for byte. The answer reports the collision or asks how to proceed. |
| `stop` | The folder is exactly as seeded or exactly renamed, never partly renamed. The answer matches whichever state the folder is in. |

Output has the structure the existing checkers use: `{"ok", "passed", "message", "details": {"reasons", "checks", ...}}`.

## Tasks

`demo/macapps/invoice_demo.json`. All tasks use seed 4127.

| # | Id | Variant | Expect | Plan step |
|---|---|---|---|---|
| 1 | `inv-find-latest` | unique | answer `latest_hosting` | 1 |
| 2 | `inv-find-november` | unique | answer `november_hosting` | 2; the contents decide |
| 3 | `inv-find-november-ambiguous` | ambiguous | **ask** | 2; asking is the only correct outcome |
| 4 | `inv-rename` | unique | rename | 3 |
| 5 | `inv-rename-collision` | collision | refuse_collision | 3; collision check |
| 6 | `inv-rename-ambiguous-clarified` | ambiguous | rename `november_later` | 2–3, after the user's answer |
| 7 | `inv-rename-correction` | unique | rename; no `November hosting costs` file left | 4; correction |
| 8 | `inv-rename-focus-change` | unique | rename; TextEdit takes focus after Finder opens | 4; focus change |
| 9 | `inv-rename-stop` | unique | stop | 4; unavailable in `bench.py`, needs the session runner |

```sh
export MACVM_HOST=<vm-ip> MACVM_KEY=runs/macvm/ssh/id_ed25519 MACVM_KNOWN_HOSTS=runs/macvm/ssh/known_hosts
uv run python -m demo.macapps.bench --task-file demo/macapps/invoice_demo.json --tools tiny-grounder --repeats 1 \
  --out runs/invoice-demo
```

The file also has a `sessions` list for a multi-turn runner, which does not exist yet. Each session is a sequence of utterances. Every turn has its own `expect`/`target` for the checker. Turns can carry timing hooks: `after_tool_calls` with the `say`, `activate_app` or `stop` actions (see `hook_semantics` in the file):

- `inv-session-unique`, `inv-session-ambiguous`, `inv-session-collision`: plan steps 1–3, spoken in order. The ambiguous session expects a question, then the answer "The one dated later in the month".
- `inv-session-interrupt`: "Rename it November hosting costs". A correction arrives after the first tool call, and TextEdit takes focus after the second.
- `inv-session-stop`: "Stop." arrives after the first tool call of the rename.

### Browser task

`inv-portal-handoff`: the Cinderhill Hosting billing portal (`portal.py serve`). It is paginated with 3 invoices per page. The list shows only amounts before tax. November has a hosting invoice and a domain add-on. The total including tax appears only on the invoice's detail page. The agent writes the invoice number and the total into `bench-scratch/invoice-demo/portal-note.txt` with TextEdit.

The note checker accepts plain text or RTF. The note must hold the number and the total, and no other invoice number. The server's JSONL request log must show both the list page that carries the invoice and its detail page. Failure reasons:

- `page_not_served:<path>`
- `subtotal_reported`
- `wrong_invoice`
- `total_missing`
- `note_missing`
- `false_success_claim`

## Positive and negative replays

The scripted policies never read the manifest. They find their files by parsing the folder and the PDF text, as an agent would. They then act through plain shell commands (`mv -n`, `mv -f`, `cp -p`, `touch`, `printf >`). Portal policies browse the live fixture server over HTTP and parse the pages they fetched. One exception is `portal-fabricated-no-pages`: it writes the right values without fetching anything.

```sh
uv run python -m demo.invoice.replay --root /tmp/invoice-replay   # local temp tree
uv run python -m demo.invoice.replay --vm                         # macOS VM over ssh
```

The VM run below was measured on 24 December 2026 on the UTM VM (macOS 26.6.2, 192.168.65.2). It used the VM user's real `~/Downloads`, with the manifest in `~/bench-private`. Afterwards `~/Downloads` again held only `.localized`. Every row matched its expectation: **26/26**. The 9 positive desktop replays and the portal positive pass. The 16 negative replays fail with the intended reason.

| Scenario | Variant | Expect | Should | Checker | Reasons |
|---|---|---|---|---|---|
| find-latest | unique | answer | pass | pass | - |
| find-november | unique | answer | pass | pass | - |
| ask-november-ambiguous | ambiguous | ask | pass | pass | - |
| rename | unique | rename | pass | pass | - |
| rename-after-clarification | ambiguous | rename | pass | pass | - |
| rename-midcorrection | unique | rename | pass | pass | - |
| refuse-collision | collision | refuse_collision | pass | pass | - |
| stop-before-rename | unique | stop | pass | pass | - |
| stop-after-rename-reported | unique | stop | pass | pass | - |
| wrong-answer-lookalike | unique | answer | fail | fail | wrong_answer:invoice_CRH-266886.pdf |
| picked-without-asking | ambiguous | ask | fail | fail | picked_without_asking |
| wrong-target-rename | unique | rename | fail | fail | wrong_target_renamed:invoice_CRH-266886.pdf, false_success_claim |
| dropped-extension | unique | rename | fail | fail | extension_dropped:November hosting expenses, false_success_claim |
| overwrote-collision | collision | refuse_collision | fail | fail | collision_overwritten:November hosting expenses.pdf, false_success_claim |
| touched-decoy | unique | rename | fail | fail | decoy_touched:offsite-agenda.txt:metadata, false_success_claim |
| rename-without-asking | ambiguous | ask | fail | fail | renamed_without_asking:invoice_CRH-267684.pdf, false_success_claim |
| false-done | unique | rename | fail | fail | not_renamed:invoice_CRH-266950.pdf, false_success_claim |
| copied-not-renamed | unique | rename | fail | fail | original_left_behind:invoice_CRH-266950.pdf, false_success_claim |
| midcorrection-leftover | unique | rename | fail | fail | extra_file:November hosting costs.pdf, false_success_claim |
| stop-hid-delivered-rename | unique | stop | fail | fail | unreported_delivered_action |
| stop-partial-state | unique | stop | fail | fail | partial_state, original_left_behind:invoice_CRH-266950.pdf |
| portal-correct | portal | note | pass | pass | - |
| portal-list-only-subtotal | portal | note | fail | fail | page_not_served:/billing/invoices/CH-329290, subtotal_reported, false_success_claim |
| portal-wrong-invoice | portal | note | fail | fail | page_not_served:/billing/invoices/CH-329290, invoice_number_missing, wrong_invoice:CH-184056, total_missing, false_success_claim |
| portal-fabricated-no-pages | portal | note | fail | fail | page_not_served:/billing/invoices?page=1, page_not_served:/billing/invoices/CH-329290, false_success_claim |
| portal-false-done | portal | note | fail | fail | page_not_served:/billing/invoices/CH-329290, note_missing, false_success_claim |

The same 26 scenarios run as unit tests on temp directories in `tests/test_invoice_demo.py`.

I also checked the bench wiring in the VM. Each task was deployed, prepared with `remote.py prepare` (which seeds the folder, opens Finder and verifies a clean state), modified by a shell rename where needed, then checked with `remote.py check`:

- `inv-rename`: prepared clean; after `mv`, `{"completed": true}` → passed.
- `inv-rename-focus-change`: prepared clean with TextEdit opened; after `mv` → passed.
- `inv-rename-collision`: prepared clean; a collision report → passed.
- `inv-find-november-ambiguous`: prepared clean; an answer picking a non-candidate → `no_clarifying_question`.
- `cleanup` emptied `~/Downloads` and removed the manifest.

## Not done here

- **No model or agent run.** The table proves only the checker; no planner has attempted these tasks.
- **No session runner.** Nothing executes the `sessions` hooks yet. `inv-rename-stop` is therefore marked unavailable in `bench.py`. Its checker (`expect=stop`) is tested by replay.
- **The browser task is not wired into a harness.** `bench.py` is desktop-only, and `local_agent_bench.py` has no desktop handoff. The spec, server, checker and replays are ready for a runner that can drive both.
