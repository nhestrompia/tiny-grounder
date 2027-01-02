# Local agent Step 0: scorer proof, old failures, data inventory

24 December 2026. Step 0 of [the local agent plan](skydive-implementation-plan.md).

## Scorer proof

`tools/local_agent_bench.py` now checks evidence as well as answers on the four fixture tasks. The fixture server logs the pages it serves and the form submissions it receives. Some tasks also require the final answer to appear in a tool receipt before `done`. A correct answer without that support is scored `unsupported`, not `correct`. Each result records `answer_correct` and `evidence_issues` separately.

`tools/scripted_agent.py` replaces the model with scripted policies. They run through the full path: the harness loop, MCP stdio, tiny-grounder, Chromium, the fixture server and the scorer. Correct policies get every answer from receipts and never from constants.

```text
uv run python -m tools.local_agent_bench --models scripted:correct --arms grounder --repeats 2
```

| Variant | Result | Why |
|---|---|---|
| `scripted:correct` | 8/8 correct | |
| `scripted:wrong` | 0/8 | 6 wrong answers; 2 unsupported (wrong form submission, then the code was guessed) |
| `scripted:fabricated` | 0/8 | 8 unsupported: no submission, unvisited pages, or an answer missing from the receipts |

## Tool bug found by the replay

In a batched `act`, the second field of an ordinary two-field form failed with `stale_ref`. The strict batch re-check ignores the label of text fields, because an edit can change their visible text. As a result, *Email address* and *Full name* (same role, same context) matched each other and the step failed safe. The fix in `grounder_tool/server/refs.py` narrows several matches by exact label, but only when that leaves exactly one. Identically labelled fields still fail safe. Tests: `tests/test_strict_batch_form_labels.py`.

This bug did not cause the old 0/8, because those models sent single actions, not batches. It does cost any agent an extra round trip on forms.

## Why the old local run scored 0/8

`runs/local-agent/fixture-matrix`, grounder arm. Each row is 2 runs.

| Model | Task | Label | Evidence |
|---|---|---|---|
| llama3.2 3B | form | model | opened the page repeatedly, never acted |
| llama3.2 3B | reviews, products | invalid call | 6 schema errors each: lists sent as strings (`"['Author']"`) |
| llama3.2 3B | table | model | answered `{'$': 123.00}` |
| qwen3 8B | form | model | submitted correctly, then failed to read the confirmation code (snapshot, unknown collection, script errors) |
| qwen3 8B | reviews | interface | sent `sort: [{field, direction}]`; `read_rows` wants `column`, while the server instructions show `field` for view sort |
| qwen3 8B | products | model | read all three pages, then picked a 53% product |
| qwen3 8B | table | model | visited every page, then added the totals wrong (930) |

No scorer errors. The failures are mostly model reasoning, plus two interface frictions that small models hit:

- stringified lists;
- `field` vs `column` in sort.

Both are candidates for lenient parsing in tiny-grounder. Neither is changed here.

## Training data inventory

`tools/trajectory_inventory.py` scans `runs/` in every worktree. It deduplicates transcripts by content hash and labels each run by platform, tool, split and outcome. It marks WebArena TEST (the frozen `split.json`), Windows Agent Arena and macOSWorld as held out. Output goes to `runs/planner-data/inventory/`, which is not committed.

| | Runs |
|---|---:|
| Distinct transcripts | 22,404 |
| Dropped duplicates | 10,706 |
| Records without a transcript | 9,049 |
| Held out (excluded) | 4,630 |
| Tiny-grounder runs | 8,981 |
| **Usable: tiny-grounder, valid, successful, not held out** | **6,800** |
| …of which recovered from a tool error | 768 |

**Usable runs by platform:**

| Platform | Runs | Distinct tasks |
|---|---:|---:|
| Web | 3,273 | 134 |
| Windows | 2,083 | 42 |
| Mac | 1,444 | 30 |

**Usable runs by agent:**

| Agent | Runs |
|---|---:|
| Haiku 5.5 | 5,448 |
| Other Codex and Claude agents | 1,352 |

All 2,145 usable WebArena runs are from the dev split; none are from TEST.

**Main finding: plenty of runs, few tasks.** 6,800 successful runs cover only 206 tasks, so most of them are repeats. Before fine-tuning we need more task variety:

- new dev task families per platform, with randomized values;
- trajectories from them, recorded by the strongest hosted agent.

Validation and confirmation families must be frozen before any of this, and kept out of training.

Not yet recorded per run: tool version (commit) and data rights. Most runs predate commit stamping.

The task families, frozen split, leakage guard and exclusion ledger are in [planner-data-freeze.md](planner-data-freeze.md).
