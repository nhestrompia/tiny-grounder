# Planner data freeze: task families, frozen split, leakage guard

25 December 2026. Step 0 (bullets 3–4) and the start of Step 4 of [the local agent plan](skydive-implementation-plan.md). This follows the [Step 0 report](planner-step0-report.md).

Everything here is offline. No model calls, VMs or GUI were used.

## How to reproduce

```text
uv run python -m tools.trajectory_inventory --out runs/planner-data/inventory   # inventory v2
uv run python -m tools.task_families                                            # families.json
uv run python -m tools.planner_data_freeze                                      # ledger, pool, summary
uv run python -m tools.split_guard CANDIDATE.jsonl                              # exit 1 on any leak
```

The split was created once with `--write-split`. That flag refuses to overwrite `configs/planner-splits.json`.

The generated files live under `runs/planner-data/` and are not committed. They hold run paths, task text and answers:

- `inventory/`: `runs.jsonl`, `dropped.jsonl` and `manifest.json`
- `families/families.json`
- `freeze/`: `ledger.jsonl`, `pool.jsonl` and `summary.json`

The committed split file lists only family ids, splits, benchmark names and task-id hashes.

**Inventory v2.** It now writes every dropped record to `dropped.jsonl` with a reason, so the ledger covers all of them. It also adds three fields to each run: the short final answer, the record's own split and family labels, and a commit stamp when one exists. More worktrees existed than at Step 0: 67 roots against 62. The numbers below come from this run.

| | Step 0 | Now |
|---|---:|---:|
| Distinct transcripts | 22,404 | 22,685 |
| Dropped duplicates | 10,706 | 10,992 |
| Records without a transcript | 9,049 | 10,123 |
| Usable by the Step 0 rule | 6,800 | 7,005 |
| Distinct tasks among usable runs | 206 | 206 |

## 1. Task families

`tools/task_families.py` builds families from the task specs, not from run records. It reads these sources:

- the web suites: `demo/tasks*.yaml`;
- the Mac suites: `demo/macapps/tasks.json`, `macosworld.json` and `invoice_demo.json`, plus `demo/tasks_desktop.yaml`;
- the Windows suites: every `demo/winapps/*.json`, plus `waa.json`, which is read from another worktree because it has not been merged here;
- WebArena-Verified: the dataset plus the frozen `split.json`;
- the four `local_agent_bench` fixtures.

Any inventory task id that no spec lists gets its own fallback family. Only one did: a single BBC run.

A family is one platform, one site or app, and one intent template:

- **WebArena:** one family per `(site, intent_template_id)`. The dataset's template id is authoritative, so similar wording never joins two templates.
- **Our tasks:** tasks on the same platform and the same canonical app or site join when any of these holds:
  1. their ids share a stem once the version marker is removed (`v5-explorer-largest-file` and `v2-explorer-largest-file`);
  2. their goals score at least 0.6 on `similarity`. The goals are normalized first: values become placeholders (quoted text, file names, URLs, numbers, months), stopwords are dropped, and the score is the larger of the content-token Jaccard and the character 5-gram Jaccard;
  3. one of the two tasks is from a held-out benchmark and their IDF-weighted containment is at least 0.5.

  Rule 3 pulls our near copies of benchmark tasks into the held-out family. For example, `systemsettings-dark-mode` joins macOSWorld's *Change the system to dark theme*, `finder-icon-view` joins *column view*, and `v2-paint-resize-canvas` joins WAA's canvas-size task.
- **Canonical scope:** take the first app of a multi-app task and drop noise words. *VLC media player* and *VLC* are then the same app, and so are *7-Zip File Manager* and *7-Zip*.

| Platform | Families | Held out | With any run | With a usable run | Tasks | Runs | Successes | Tiny-grounder runs | Tiny successes | Usable |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Web | 591 | 30 | 433 | 67 | 1,216 | 11,861 | 10,298 | 3,623 | 3,501 | 3,268 |
| Mac | 126 | 25 | 93 | 30 | 167 | 4,126 | 3,467 | 2,283 | 2,024 | 1,595 |
| Windows | 84 | 24 | 84 | 37 | 193 | 6,698 | 5,280 | 3,356 | 2,790 | 2,142 |
| **Total** | **801** | **79** | 610 | **134** | 1,576 | 22,685 | 19,045 | 9,262 | 8,315 | 7,005 |

Of the 591 web families, 191 are WebArena templates and 400 are our own bench tasks. The 400 barely merge, because most of them are unique tasks on unique sites. Every run is counted once, under the family of its task. "Usable" is the Step 0 rule: a tiny-grounder arm, successful, valid and not held out.

<details><summary>Per-family run and success counts (families with a usable run)</summary>

Columns: family, split, tasks, runs, successes, tiny-grounder runs, tiny-grounder successes, usable.

**Mac (30)**

| Family | Split | Tasks | Runs | Succ. | Tiny | Tiny succ. | Usable |
|---|---|---:|---:|---:|---:|---:|---:|
| `mac:calculator:calculator-add` | dev | 3 | 150 | 144 | 82 | 78 | 72 |
| `mac:finder:finder-rename-file` | validation | 1 | 106 | 89 | 78 | 72 | 72 |
| `mac:textedit:textedit-save-rtf` | dev | 1 | 105 | 99 | 77 | 71 | 71 |
| `mac:notes:notes-append-line` | confirmation | 1 | 98 | 92 | 70 | 67 | 67 |
| `mac:reminders:reminders-add-dated` | dev | 1 | 106 | 83 | 78 | 66 | 66 |
| `mac:font-book:fontbook-collection-harbor` | confirmation | 3 | 122 | 118 | 70 | 68 | 62 |
| `mac:notes:textedit-line-to-note` | validation | 1 | 91 | 79 | 63 | 61 | 61 |
| `mac:preview:preview-arrow-markup` | dev | 1 | 92 | 84 | 64 | 61 | 61 |
| `mac:reminders:reminder-priority-note` | confirmation | 1 | 113 | 64 | 85 | 58 | 58 |
| `mac:clock:clock-create-alarm` | dev | 3 | 117 | 107 | 65 | 62 | 56 |
| `mac:finder:finder-context-duplicate` | confirmation | 2 | 103 | 99 | 63 | 59 | 56 |
| `mac:finder:finder-icon-view` | held_out | 2 | 108 | 105 | 68 | 65 | 56 |
| `mac:finder:finder-search-select` | dev | 1 | 84 | 83 | 56 | 56 | 56 |
| `mac:libreoffice:libreoffice-writer-save-odt` | dev | 1 | 95 | 79 | 67 | 55 | 55 |
| `mac:system-settings:systemsettings-key-repeat` | dev | 3 | 126 | 93 | 74 | 61 | 55 |
| `mac:calendar:calendar-create-event` | confirmation | 1 | 104 | 57 | 76 | 54 | 54 |
| `mac:system-settings:settings-read-version` | dev | 1 | 88 | 81 | 60 | 54 | 54 |
| `mac:textedit:textedit-font-panel-change` | dev | 3 | 117 | 110 | 65 | 60 | 54 |
| `mac:textedit:textedit-preferences-plain` | dev | 1 | 83 | 82 | 55 | 54 | 54 |
| `mac:shortcuts:shortcuts-create-empty` | dev | 1 | 87 | 75 | 59 | 52 | 52 |
| `mac:notes:notes-copy-to-stickies` | validation | 1 | 53 | 47 | 53 | 47 | 47 |
| `mac:calendar:calendar-event-location` | validation | 1 | 93 | 50 | 65 | 46 | 46 |
| `mac:textedit:textedit-convert-preserve` | dev | 4 | 102 | 66 | 66 | 50 | 43 |
| `mac:preview:preview-export-copper` | dev | 4 | 100 | 65 | 64 | 47 | 41 |
| `mac:stickies:stickies-replace-note` | dev | 1 | 53 | 47 | 41 | 40 | 40 |
| `mac:vlc:vlc-open-nested-pause` | validation | 4 | 100 | 86 | 52 | 49 | 40 |
| `mac:finder:finder-copy-three-windows` | dev | 1 | 52 | 50 | 40 | 38 | 38 |
| `mac:preview:preview-flip-horizontal` | dev | 2 | 67 | 63 | 43 | 39 | 37 |
| `mac:textedit:textedit-open-read` | dev | 1 | 52 | 49 | 40 | 37 | 37 |
| `mac:notes:notes-copy-stickies-dup` | confirmation | 1 | 34 | 34 | 34 | 34 | 34 |

**Windows (37)**

| Family | Split | Tasks | Runs | Succ. | Tiny | Tiny succ. | Usable |
|---|---|---:|---:|---:|---:|---:|---:|
| `windows:explorer:explorer-copy-create-two` | dev | 6 | 593 | 536 | 311 | 294 | 230 |
| `windows:vlc:dev-vlc-playlist-tree` | dev | 7 | 461 | 350 | 267 | 223 | 220 |
| `windows:notepad:notepad-saveas-nested` | validation | 5 | 267 | 251 | 147 | 144 | 132 |
| `windows:7-zip:7zip-extract-nested` | dev | 5 | 264 | 258 | 138 | 137 | 126 |
| `windows:notepad:notepad-code-rename` | dev | 2 | 312 | 295 | 166 | 166 | 118 |
| `windows:explorer:explorer-rename-file` | held_out | 12 | 416 | 339 | 202 | 182 | 115 |
| `windows:event-viewer:eventviewer-event-id` | dev | 5 | 246 | 197 | 126 | 115 | 113 |
| `windows:task:taskmgr-end-devworker` | confirmation | 6 | 255 | 241 | 129 | 124 | 113 |
| `windows:calculator:calc-to-notepad` | dev | 5 | 368 | 309 | 187 | 159 | 112 |
| `windows:services:dev-services-status-report` | validation | 1 | 188 | 181 | 114 | 108 | 108 |
| `windows:explorer:explorer-large-rename` | confirmation | 6 | 331 | 301 | 159 | 156 | 103 |
| `windows:explorer:count-write-note` | dev | 5 | 339 | 287 | 160 | 151 | 102 |
| `windows:explorer:explorer-count-large` | dev | 7 | 332 | 325 | 158 | 155 | 98 |
| `windows:services:dev-services-startup-type` | validation | 1 | 181 | 145 | 110 | 91 | 91 |
| `windows:libreoffice-calc:libreoffice-calc-sum` | dev | 2 | 222 | 119 | 126 | 68 | 68 |
| `windows:registry-editor:regedit-create-value` | dev | 5 | 245 | 120 | 125 | 66 | 59 |
| `windows:paint:paint-resize-canvas` | held_out | 2 | 203 | 120 | 117 | 63 | 58 |
| `windows:registry-editor:dev-regedit-create-dword` | confirmation | 1 | 168 | 90 | 98 | 58 | 58 |
| `windows:notepad:notepad-merge-lines` | validation | 9 | 371 | 162 | 164 | 93 | 57 |
| 18 small families (fixtures, v1 dev tasks) | mixed | 1–2 each | 3–21 | | | | 2–6 each |

**Web (67): the largest 20**

| Family | Split | Tasks | Runs | Succ. | Tiny | Tiny succ. | Usable |
|---|---|---:|---:|---:|---:|---:|---:|
| `wa:shopping:204` | dev | 4 | 323 | 315 | 263 | 256 | 256 |
| `wa:shopping:155` | dev | 5 | 302 | 302 | 242 | 242 | 242 |
| `wa:shopping_admin:268` | confirmation | 5 | 353 | 305 | 209 | 205 | 205 |
| `wa:shopping:222` | dev | 6 | 181 | 176 | 163 | 160 | 160 |
| `wa:shopping:180` | validation | 5 | 244 | 230 | 159 | 151 | 151 |
| `wa:shopping_admin:364` | dev | 5 | 192 | 188 | 117 | 115 | 115 |
| `wa:shopping:1356` | dev | 2 | 177 | 177 | 114 | 114 | 114 |
| `wa:shopping_admin:249` | confirmation | 5 | 174 | 170 | 115 | 113 | 113 |
| `wa:shopping:207` | validation | 3 | 184 | 166 | 110 | 109 | 109 |
| `wa:shopping:139` | dev | 5 | 171 | 169 | 98 | 97 | 97 |
| `wa:shopping_admin:366` | dev | 7 | 157 | 148 | 97 | 97 | 97 |
| `wa:shopping:212` | validation | 5 | 79 | 77 | 69 | 67 | 67 |
| `wa:shopping:213` | dev | 5 | 80 | 80 | 66 | 66 | 66 |
| `wa:shopping:169` | dev | 5 | 49 | 49 | 38 | 38 | 38 |
| `web:en.wikipedia.org:wiki-search-turing` | dev | 1 | 58 | 58 | 35 | 35 | 35 |
| `wa:shopping_admin:234` | validation | 5 | 46 | 45 | 34 | 34 | 34 |
| `wa:shopping_admin:250` | confirmation | 5 | 52 | 52 | 34 | 34 | 34 |
| `wa:shopping:160` | dev | 5 | 50 | 49 | 34 | 33 | 33 |
| `wa:shopping:208` | dev | 5 | 42 | 40 | 34 | 32 | 32 |
| `wa:shopping_admin:244` | confirmation | 5 | 42 | 42 | 32 | 32 | 32 |

The other 47 web families with usable runs are single-task docs-site families: Python, MDN, GitHub, Wikipedia, arXiv, Kubernetes, Rust and others. Each has 20 to 32 usable runs, all on the outdated tool surface (see the ledger). The full table is in `runs/planner-data/families/families.json`.

</details>

### Thresholds

**WebArena as the test bed.** The 812 WebArena tasks give ground truth for the thresholds: same template means same family. On the 1,562 same-template pairs and 60,080 different-template pairs from the same site:

| Score | Threshold | Same-template pairs caught | Different-template pairs caught |
|---|---:|---:|---:|
| similarity | 0.5 | 72.8% | 0.45% |
| similarity | **0.6** | 58.1% | **0.13%** |
| similarity | 0.7 | 41.9% | 0.05% |
| IDF containment | **0.5** | **86.0%** | 2.39% |
| IDF containment | 0.6 | 75.7% | 1.09% |

**Why recall is low.** WebArena templates swap multi-word entities ("wireless earphone" becomes "teeth grinding mouth guard"), so no surface score finds every template mate. Templates are therefore authoritative for WebArena, and similarity only governs our own tasks, which swap values (file names, numbers, quoted text) that the normalizer masks.

**The two thresholds** sit at different points on that tradeoff:

- **0.6 for joining two of our tasks.** Below 0.2% false joins, so distinct intents stay apart.
- **0.5 containment against held-out benchmark tasks.** We pay about 2% false joins per same-site pair to catch 86% of template mates. A false join here only moves one of our families out of training, while a miss leaks a benchmark.

For scale, the Windows tasks that share an id stem score a median of 0.70 on similarity, and their 10th percentile is 0.40. The id-stem rule catches the low ones.

## 2. Frozen split

**Where it lives.** The split is in `configs/planner-splits.json`. These values are recorded in the file:

| Field | Value |
|---|---|
| Salt | `tiny-grounder-planner-split-2026-12-25` |
| Inventory version | 2 |
| sha256 of `runs.jsonl` | `82e0608045dca966e2dd9ae81bdf5d2b1a606725478ad6d3fcc636fc196cc870` |
| Tool commit | `d948618` (clean) |

**The rule:**

1. A family that holds any task from WebArena TEST, Windows Agent Arena, macOSWorld or the invoice demo goes to `held_out` whole.
2. The other families are ranked by `sha256(salt:family_id)` inside each stratum, where a stratum is a platform combined with whether the family has a usable run. The first ceil(20%) of each stratum go to confirmation, the next ceil(15%) go to validation, and the rest go to dev.
3. If confirmation holds less than 15% of *all* families on a platform (held-out families included), the lowest-ranked dev families of that platform move to confirmation. This added one Windows family.

| Platform | Dev | Validation | Confirmation | Held out | Confirmation share |
|---|---:|---:|---:|---:|---:|
| Web | 362 | 86 | 113 | 30 | 19.1% (20.1% of non-held-out) |
| Mac | 64 | 16 | 21 | 25 | 16.7% (20.8%) |
| Windows | 37 | 10 | 13 | 24 | 15.5% (21.7%) |

The held-out families break down as follows:

- **Web:** the 30 WebArena TEST templates.
- **Mac:** 24 macOSWorld families, which absorbed `finder-icon-view`, `systemsettings-dark-mode`, `systemsettings-accent-color` and `reminders-complete-reminder` by containment, plus 1 invoice-demo family holding all 9 `inv-*` variants.
- **Windows:** the 30 WAA tasks, which form 24 families. One of them absorbed our Explorer move, rename and create-structure tasks through `waa-fe-archive-docx` and `waa-fe-copy-rename`, and another absorbed `v2-paint-resize-canvas`.

**Runs reaching each split** (Step 0 usable rule):

| Platform | Dev | Validation | Confirmation | Held out |
|---|---:|---:|---:|---:|
| Web | 2,145 runs / 42 families | 533 / 11 | 590 / 14 | 0 |
| Mac | 942 / 18 | 266 / 5 | 331 / 6 | 56 / 1 |
| Windows | 1,283 / 21 | 396 / 6 | 290 / 8 | 173 / 2 |

Two caveats:

- **Previously exposed tasks.** WebArena dev families and our own tool-benchmark sets (`winapps/heldout_v*`, the Mac `held-out` tasks, the bench-v* suites) were assigned by the hash. That makes some validation and confirmation families ones that earlier *tool* work iterated on. They are untouched by planner training, which is what this split protects, but they are not fresh tasks for the tool.
- **Tool-benchmark runs.** A run recorded in a tool-benchmark held-out suite (for example `windows/heldout-v5-matrix`) stays excluded even when its family is dev. These are the 678 records labelled `held_out_tool_benchmark_run` in the ledger.

## 3. Leakage guard

**Usage.** Run `uv run python -m tools.split_guard FILE` on any JSONL (or JSON list) of trajectories or decisions. It exits 1 if any example fails, and `--report` writes the failing indices.

**What an example carries.** Each example names `platform` plus either a `task_id` or a goal. The goal can be a `goal` field or the first user message. An example may also carry `scope`/`start_url` and `answer`.

**When an example fails:**

| Check | Fails when |
|---|---|
| `family:<split>` | The task-id hash belongs to a validation, confirmation or held-out family, or an unknown id has a `waa-`, `mw-` or `inv-` prefix. |
| `near_duplicate:<split>` | Same platform and scope with similarity ≥ 0.6; or containment ≥ 0.5 against a held-out benchmark task; or similarity ≥ 0.8 against any non-dev task on the platform (catches examples without a scope). An example of a known dev task fails only if it is at least as close to the non-dev goal as to its own family's goals. That keeps real dev templates from failing on a neighbour, but still catches a held-out goal relabelled with a dev id. |
| `same_answer:<split>` | Same platform and scope, and the same normalized answer as a non-dev task. The answers come from the specs (including the WebArena TEST expected data) and from the inventory's successful runs. Answers are compared only as hashes. Generic answers are ignored: yes/no, `{"completed": true}`, numbers under 1000, and single short words such as `Manual`. |
| `unidentifiable` | No platform, or neither a task id nor a goal. |

**Unit tests** (`tests/test_split_guard.py`, 10 tests, all pass) plant each case:

- exact duplicates, by id and by goal text under a new or mislabelled dev id;
- unknown benchmark prefixes;
- paraphrases of a macOSWorld, a WebArena TEST and a validation task;
- parameter swaps of a validation task and a WAA task;
- same-site same-answer collisions from the specs and from inventory runs;
- generic answers and other sites, which must pass;
- goals given in `messages` or `meta`;
- CLI exit codes.

**Results on the frozen split.** Every real non-dev task was planted three ways:

- **exact:** the goal unchanged;
- **param swap:** numbers shifted, quoted values and file names replaced;
- **paraphrase:** "Please …" plus synonym swaps such as change→switch and move→put.

Each version was checked with and without its scope.

| Planted from | Tasks | Exact | Param swap | Paraphrase, with scope | Paraphrase, no scope |
|---|---:|---:|---:|---:|---:|
| Held out, web (WebArena TEST) | 103 | 100% | 100% | 100% | 80.6% |
| Held out, Mac | 43 | 100% | 100% | 97.7% | 46.5% |
| Held out, Windows | 39 | 100% | 100% | 84.6% | 33.3% |
| Validation + confirmation, web | 412 | 100% | 100% | 99.3% | 75.0% |
| Validation + confirmation, Mac | 43 | 100% | 100% | 93.0% | 74.4% |
| Validation + confirmation, Windows | 52 | 100% | 100% | 86.5% | 61.5% |

Paraphrases without a scope are the weak case. The guard therefore rejects an example of an unknown task that carries no site, app or start URL (`missing_scope`); examples of known tasks take their scope from the task spec. The pool written by the freeze carries it.

**False positives.** The guard was also run on every dev task's own goal with its id removed, as if it were a new task:

- 0 of 263 non-WebArena web tasks failed;
- 1 of 81 Mac tasks failed;
- 0 of 102 Windows tasks failed;
- 48 of 437 WebArena dev tasks (11%) failed, because WebArena sites share wording across templates.

New synthetic tasks on a WebArena site will therefore sometimes be rejected, which is the safe direction. No known dev id fails, and the guard flags 0 of the dev runs in the inventory.

## 4. Exclusion ledger

`runs/planner-data/freeze/ledger.jsonl` has one row per inventory record: 22,685 distinct runs plus 21,115 dropped records, 43,800 in all. Each row carries a primary reason and the full reason list. Reasons are checked in this order: duplicate, no transcript, held out, not tiny-grounder, invalid, failed, tool-benchmark run, split, tool version, leakage guard, data rights.

| Primary reason | Records | Web | Mac | Windows | Records with this reason anywhere |
|---|---:|---:|---:|---:|---:|
| not a tiny-grounder arm (competitor runs) | 12,498 | 8,105 | 1,422 | 2,971 | 18,877 |
| duplicate transcript | 10,992 | 120 | 4,140 | 6,732 | 10,992 |
| no transcript | 10,123 | 849 | 46 | 9,228 | 10,123 |
| held out (benchmark family) | 1,955 | 369 | 761 | 825 | 4,435 |
| data rights: evaluation only | 1,078 | 1,078 | 0 | 0 | 3,567 |
| split: confirmation | 1,211 | 590 | 331 | 290 | 7,003 |
| split: validation | 1,195 | 533 | 266 | 396 | 6,709 |
| outdated tool surface (click/type/go_back tools) | 807 | 807 | 0 | 0 | 1,128 |
| failed | 777 | 119 | 240 | 418 | 7,345 |
| tool-benchmark held-out run, family not held out | 678 | 0 | 163 | 515 | 3,141 |
| unknown tool version (no tool list in the transcript) | 7 | 1 | 6 | 0 | 14 |
| invalid | 1 | 0 | 1 | 0 | 1 |
| leakage guard | 0 | 0 | 0 | 0 | 0 |
| **usable dev** | **2,478** | **259** | **936** | **1,283** | |

**Tool version.** Only 2,027 usable runs carry a commit stamp, either in the record or as a sha in the suite path. Rather than drop the rest, the freeze reads the tool list from each transcript. It comes from the `init` line for Claude and from the tools called for Codex. Each run's surface is then classed as one of three:

- *current*: it has `act` or `read_rows`;
- *outdated*: it has the first-version tools `click`, `type` and `go_back`;
- *unknown*: no tool list at all.

Within the current surface the receipt format still varies by commit, so compact-format distillation has to re-render observations rather than copy them.

**Data rights**, from [data-licenses.md](data-licenses.md):

| Class | Records | Sources |
|---|---:|---|
| ours | 31,130 | Mac and Windows VM tasks on seeded scratch state; repo fixtures. App labels stay their owners'. |
| train_ok | 2,193 | WebArena admin site (1,581), and htmx, Kubernetes, NumPy, weather.gov, Rust, NASA, pandas, Go, Flask docs (612). Every docs-site record is a competitor run, on the outdated surface or failed, so only admin-site runs reach the pool. |
| eval_only | 3,567 | WebArena shopping (2,653), Wikipedia, GitHub, MDN, OpenStreetMap |
| unclear | 6,797 | Every other third-party site: FastAPI, scikit-learn, Python docs, OCaml, astral, pnpm, fastify, mit.edu, esbuild, ruby-lang, saucedemo, demoblaze and others. |

WebArena is cleared per site (Dec 25 decision, recorded in data-licenses.md). The admin site serves Magento's own sample catalogue, so it may be trained on; shopping, forum, GitLab, map and Wikipedia stay evaluation only. A multi-site task takes the most restrictive of its sites. The 1,078 otherwise-usable shopping trajectories are kept in a separate evaluation-only pool and never reach training.

## 5. Training pool

The pool is the set of dev trajectories that pass every check. It is in `runs/planner-data/freeze/pool.jsonl`.

| | Mac | Windows | Web, admin site | Web, evaluation only |
|---|---:|---:|---:|---:|
| Usable dev trajectories | **936** | **1,283** | **259** | 1,078 |
| Families / tasks | 18 / 18 | 21 / 24 | 4 / 12 | 11 / 38 (shopping) |
| Largest family share | 7.5% | 17.9% | 44.4% | 23.7% |
| With a tool error | 353 | 632 | 39 | 429 |
| …recovered (a call after the last error) | 353 | 631 | 36 | 393 |
| Ask (a blocked done that asks a question) | 0 | 0 | 0 | 0 |
| Abstain (blocked or not-found done) | 1 | 3 | 1 | 18 |
| Changed goal (a user turn after the first) | 0 | 0 | 0 | 0 |
| Uses `find` | 267 | 721 | 103 | 828 |
| Uses `read_rows` | 15 | 340 | 259 | 973 |
| Visits 3+ distinct URLs (multi-page) | n/a | n/a | 42 | 790 |
| Agent | Haiku 5.5 only | Haiku 5.5 only | Haiku 5.5 254, GPT-5.6 Luna 5 | Haiku 5.5 733, GPT-5.6 Luna 345 |

The rights-clear pool is **2,478 trajectories over 54 tasks**: 2,219 desktop and 259 web (admin site). Repeats dominate: about 50 runs per task.

### Gaps a fine-tune needs new data for

1. **Asking and changed goals: zero examples on every platform.** The only tasks that exercise clarification, correction and stop are the invoice-demo variants (`inv-*-ambiguous`, `inv-rename-correction`, `inv-rename-stop`), and they are held out. We need new dev families with ambiguous references, mid-task corrections and cancellations on all three platforms.
2. **Abstention: 23 examples in total.** We need tasks whose correct ending is `not_found` or `blocked`: missing files, absent rows, impossible settings.
3. **Web with clear rights: 259 trajectories, 4 families, all on the WebArena admin site.** One family holds 44% of them. Runs on cleared docs sites (htmx, Kubernetes, Rust, NumPy, weather.gov, NASA, pandas, Go, Flask) exist only on the outdated surface. We need to re-record them on the current tool, or add new web families on cleared sites and our own fixtures.
4. **Multi-page synthesis and row reading on desktop.** `read_rows` appears in 15 of 936 Mac runs. On Mac and Windows the large-list families (`explorer-count-large`, `count-write-note`) are the only multi-item synthesis tasks. We need families that aggregate across virtualized lists, several windows or several documents.
5. **Cross-app work on Mac: zero dev families with pool runs.** The Notes, Stickies and TextEdit copy tasks all fell into validation or confirmation. Windows has 4 cross-app dev families.
6. **Breadth.** There are 18 Mac and 24 Windows tasks in dev. We need more families with randomized parameters per family, so that repeats stop dominating, and dev coverage of System Settings panes, Calendar edits and the Finder file operations that the held-out families took.
7. **`find`** is no longer a gap. The previous fine-tune had zero find examples; this pool has 1,919, counting the pending web pool.
