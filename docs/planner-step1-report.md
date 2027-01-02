# Local agent Step 1: stock local baseline

24–25 December 2026. Step 1 of [the local agent plan](skydive-implementation-plan.md), after [Step 0](planner-step0-report.md).

## Result

**No stock local model is close to the Haiku reference on the Mac tasks.** On the same 30 Mac dev tasks, the same tiny-grounder build and the same proxy, Haiku 5.5 completed 29. The best local model, Qwen3 8B, completed 7. Gemma 4 E2B and E4B each scored 0 of the first 10, so their Mac runs were stopped there. On the four web fixtures, E4B and Qwen3 8B each scored 4/8 and E2B scored 2/8.

| Agent | Mac dev tasks | Web fixtures | Median Mac wall | First dispatch, median (Mac) | llama-server peak RSS |
|---|---:|---:|---:|---:|---:|
| Haiku 5.5 (reference) | **29/30** | – | 13.9 s | – | – |
| Qwen3 8B Q4_K_M (diagnostic) | 7/30 | 4/8 | 49.8 s | 4.3 s | 9.95 GB |
| Gemma 4 E4B QAT Q4_0 | 0/10, stopped | 4/8 | 28.8 s | 3.1 s | 5.75 GB |
| Gemma 4 E2B Q4_0 | 0/10, stopped | 2/8 | 12.2 s | 0.52 s | 3.19 GB |

Prompt caching works as intended. After the first step, 96–97% of each prompt comes from the cache (per-step median), and a median step prefills only 150–230 new tokens. Only E2B meets the 1.5 s first-dispatch target. The obstacle is task success, not latency.

## What was built

- **`planner/`**: the `grounder-planner` package with its own `pyproject.toml` and `uv.lock`, Python 3.12. It depends on `mcp`, `httpx` and `psutil` and does not import tiny-grounder.
  - `client.py` keeps one MCP stdio session to the installed `tiny-grounder`, run with the small profile, or to whatever server command a bench supplies. It discovers tools, schemas and server instructions. Each receipt becomes a typed result: ok/error, error code, refs, readback, coverage/partial flags, failed batch steps and done result. Errors raise `StaleRefError`, `PartialCoverageError` or `ServerError`.
  - `providers/llamacpp.py` calls llama-server's `/v1/chat/completions` with `tools`, `--jinja` (the GGUF's own template), `cache_prompt: true` and a single slot (`-np 1`). It records per-step prompt, cached, prefill and generated tokens, plus prefill and decode milliseconds. Thinking is off (`chat_template_kwargs.enable_thinking=false`); `planner.thinking = true` or `--thinking` turns it on. I chose this endpoint over `/completion` because the planner only appends messages, so llama-server's prefix match reuses the whole stable prefix: system prompt, server instructions, tool schemas and goal.
  - `session.py` runs the plain-MCP loop with turn and wall caps, a JSONL trace and peak-RSS sampling. Repeat detection: if the model repeats a call in the same (surface, revision) state, the call is not dispatched. The model gets the previous receipt back and is asked for a different action. A second such stall stops the run as `stalled`. (Review change after these runs: the stall count now resets when a dispatched call changes the state, so only two stalls with no progress between them stop a run. The measured runs used the stricter rule; E2B and E4B stalled with no progress in between, so their results are unaffected; some of Qwen3 8B's 14 stalls may have continued.)
  - `cli.py` has `grounder-planner run --goal … --platform web|desktop --config cfg.toml` and `grounder-planner serve --config cfg.toml`. The second starts the pinned llama-server under `/usr/bin/time -l` and records its peak memory.
  - `configs/stock-e2b.toml`, `stock-e4b.toml` and `qwen3-8b.toml` pin the model repo, revision, file and quant, the llama.cpp build, chat template, context, sampling, hardware string and tool commit. The resolved config, the server's `/props` and the chat-template SHA-256 are written into every trace.
- **Bench wiring.** `tools/local_agent_bench.py --models planner:<config>` (web fixtures) and `demo/macapps/bench.py --agent planner:<config>` (macOS VM). The planner gets exactly what the other agents get: the same MCP server command (on Mac, the logging proxy that runs tiny-grounder in the VM over SSH), prompt, call budget and timeout. `tools/planner_agent.py` turns the planner's result line and trace into bench fields. `demo/macapps/bench.py --sample-vm-rss` samples the VM-side tiny-grounder RSS over SSH. `tools/planner_step1_report.py` generates the tables below.
- **Tests.** `planner/tests`: unit tests with a fake provider and a fake FastMCP server covering discovery, the happy path, prefix stability, stale refs, repeats, caps, nudges and invalid calls. Contract tests run the real tiny-grounder over stdio against the Step 0 fixture server and check receipt fields, the error envelope, invalid arguments, stale refs, partial coverage, batch readback and done. In the root suite, `tests/test_wheel_excludes_planner.py` builds the wheel and checks that it contains no `planner/` or `grounder_planner` files and no weights. `tests/test_planner_agent.py` covers the bench glue.

### Where the planner runs on Mac

The Haiku agent runs on the host, and the proxy starts tiny-grounder inside the VM over SSH. The planner does the same: the planner and llama-server run on the host, and tiny-grounder runs in the VM. The VM sees the host at 192.168.65.1. llama-server was not moved into the VM, because the VM has 8 GB and 4 vCPUs and the host-side arrangement is the one that matches the reference. A VM-local llama-server is a separate measurement for the 8 GB question; it was not made here.

## Mac scorecard

30 dev tasks from `demo/macapps/tasks.json`, one attempt each. A VM-side checker inspects the final state, and every attempt starts with a verified reset. Columns: `c` = tool calls. The failure label is assigned by a rule in `tools/planner_step1_report.py` and was checked against the traces quoted below. *translation* means at least half the calls were refused for their arguments before dispatch (invented surfaces, malformed refs, ops the target does not support). *model* means the calls were valid but the plan was wrong.

| Task | Haiku 5.5 | Qwen3 8B | E4B | E2B |
|---|---|---|---|---|
| finder-rename-file | pass 14c 26.9s | **pass** 5c 28.1s | model 11c | model 8c |
| textedit-save-rtf | pass 5c 8.8s | **pass** 4c 13.1s | model 5c | model 7c |
| calculator-add | pass 5c 12.7s | translation 11c | translation 17c | translation 6c |
| notes-append-line | pass 5c 9.8s | translation 2c | model 11c | model 6c |
| reminders-add-dated | pass 11c 14.7s | translation 15c | model 11c | model 8c |
| calendar-create-event | pass 19c 28.0s | model 14c | model 10c | model 12c |
| finder-icon-view | pass 8c 14.0s | model 5c | model 9c | model 13c |
| preview-arrow-markup | pass 8c 13.4s | model 50c (turn cap) | model 15c | model 24c |
| settings-read-version | pass 4c 10.9s | model 16c | model 17c | model 2c |
| textedit-nondefault-font | pass 18c 20.4s | model 5c | model 8c | model 5c |
| textedit-line-to-note | pass 8c 16.4s | **pass** 10c 57.0s | – | – |
| finder-context-duplicate | pass 6c 10.4s | model 30c | – | – |
| finder-search-select | pass 7c 11.6s | **pass** 5c 19.8s | – | – |
| textedit-preferences-plain | pass 7c 10.3s | model 50c (turn cap) | – | – |
| clock-create-alarm | pass 6c 13.8s | translation 14c | – | – |
| fontbook-create-collection | pass 12c 28.0s | model 39c (wall cap) | – | – |
| reminder-priority-note | pass 9c 14.3s | **pass** 10c 60.3s | – | – |
| calendar-event-location | pass 40c 63.6s | model 17c | – | – |
| libreoffice-writer-save-odt | pass 3c 9.5s | **pass** 5c 22.7s | – | – |
| systemsettings-key-repeat | model 2c | model 5c | – | – |
| shortcuts-create-empty | pass 5c 24.7s | model 11c | – | – |
| finder-copy-three-windows | pass 11c 15.3s | translation 7c | – | – |
| preview-flip-horizontal | pass 9c 13.9s | model 7c | – | – |
| textedit-open-read | pass 11c 18.5s | model 9c | – | – |
| stickies-replace-note | pass 3c 5.9s | translation 12c | – | – |
| vlc-open-nested-pause | pass 12c 22.1s | model 10c | – | – |
| notes-copy-to-stickies | pass 8c 15.5s | translation 29c | – | – |
| preview-export-replica | pass 5c 11.6s | model 3c | – | – |
| textedit-plain-replica | pass 9c 21.4s | model 8c | – | – |
| notes-copy-stickies-dup | pass 6c 10.4s | **pass** 10c 54.0s | – | – |
| **Total** | **29/30** | **7/30** | **0/10** | **0/10** |

**Why the runs ended:**

- Qwen3 8B: 13 called `done` (7 passed), 14 stalled, 2 hit the 50-call budget and 1 the wall cap.
- E4B: all 10 stalled.
- E2B: 8 stalled and 2 called `done` before reaching the goal.

In 5 runs the checker passes the final state, but the model never called `done`, so the bench counts a failure: E2B and E4B on `preview-arrow-markup`, E2B on `textedit-save-rtf`, and Qwen3 8B on `finder-context-duplicate` and `preview-arrow-markup`. Even with these counted as passes, the ranking would not change.

No failure was labelled scorer or observation. Haiku passes 29 of the same tasks through the same receipts, and its one failure is its own: on `systemsettings-key-repeat` it called `done` straight after `open`, without moving the slider.

## Failures with evidence

Traces are in `runs/planner-step1/<model>/mac/logs/*.planner.jsonl`, which is not committed.

- **Repeats a no-op action after being told it was a no-op** (E2B, `settings-read-version`). It opened System Settings and clicked `ax-system-settings:r2:ax62`. The receipt said `same revision content; no record changes observed`. It sent the identical click twice more, received the repeat notice with the previous receipt both times, and stalled after 2 dispatched calls. The same pattern ends 8 of the 10 E2B runs and all 10 E4B runs.
- **Wrong operation for the control** (E4B, `calculator-add`). It sent `type` with text `1`, `2`, `8`, … to nine Calculator buttons in a row. Each was refused with `unsupported: type on AX targets a text field, text area, search field or combo box`. It never clicked a digit. 11 of its 17 calls were refused this way.
- **Invented `surface` values** (Qwen3 8B; 68 of its 140 errors). In `reminders-add-dated` it called `find(text="Reminders", surface=…)` with `app`, `window`, `desktop`, `process`, `menu`, `control`, … and got 14 `unknown_surface` errors. It never called `open`. `notes-copy-to-stickies` (27 errors) and `stickies-replace-note` (11) fail the same way.
- **Goal reached, then no finish** (E2B, `textedit-save-rtf`). It typed the sentence correctly and then clicked the `close window` button (`ax18`). It sent the stale r1 ref twice (`stale_revision`), then the fresh r3 ref, and the window closed with the document saved; the checker finds the sentence in the RTF. It went on clicking the closed window (`unavailable: pid … has no accessible window`) and stalled without `done`. In `preview-arrow-markup`, E2B and E4B both clicked *Line with Arrow*, which inserts Preview's default red arrow, then kept looking for a colour control until they stalled.
- **Wrong answer from real evidence** (Qwen3 8B, `settings-read-version`). It answered `macOS Tahoe` where the checker expected `26.6.2`.

## Web fixtures

Four Step 0 fixture tasks × 2 repeats through `tools/local_agent_bench.py`, with Step 0's evidence checks (served pages, form submission, answer in a receipt). Default caps: 12 turns and 90 s. Sampling is temperature 0 with seed 0, so the two repeats came out identical for every model and task.

| Task | E2B | E4B | Qwen3 8B |
|---|---|---|---|
| form confirmation | stalled ×2 | **correct ×2** | wrong ×2 ("Confirmation code not found."; submission missing) |
| reviews, lowest author | **correct ×2** | **correct ×2** | **correct ×2** |
| table grand total | wrong ×2 ($1000.00) | wrong ×2 (a sum expression, not a total) | wrong ×2 ($1230.00) |
| products, final page 80% | stalled ×2 | stalled ×2 | **correct ×2** |
| **Total** | **2/8** | **4/8** | **4/8** |

In Step 0, the same tasks under Ollama scored 0/8 for both qwen3 8B and llama3.2 3B. Qwen3 8B now scores 4/8 through this planner. The form failures share one cause: E2B and Qwen3 8B both tried `select_option` on the Express radio button (E4B clicked it). The server replied `wrong_role`, followed by a list of all 24 operations, where naming `set_checked` would have pointed at the fix. The table answers are arithmetic errors made after all three pages were read.

## Latency and caching

Mac runs, per model step. The KV cache stays warm across tasks, because every task shares the system prompt and tool schemas.

| Model | First dispatch, median / p95 | Prefill tokens per step, median / p95 | Cache hit after step 1 (median) | Prefill ms/token | Decode ms/token |
|---|---:|---:|---:|---:|---:|
| E2B | 0.52 s / 0.99 s | 168 / 1159 | 96.6% | 0.38 | 21.1 |
| E4B | 3.1 s / 4.2 s | 154 / 1116 | 96.5% | 1.02 | 43.7 |
| Qwen3 8B | 4.3 s / 8.1 s | 227 / 900 | 95.9% | 2.39 | 60.5 |

"First dispatch" runs from MCP ready to the first tool call sent. Most of it is the first decision's ~30–45 generated tokens, not prefill. The p95 prefill comes from the first step of each task, which carries a full `open` or snapshot receipt. Haiku's median wall time is 13.9 s; E2B's is 12.2 s, because its runs stall early.

## Peak memory

All figures are measured. llama-server values come from `/usr/bin/time -l` over the server's whole session (context 32,768, one slot, all layers on Metal) and agree with psutil sampling every 0.25 s. Planner values come from psutil sampling of the planner and its children. VM values come from `ps` over SSH every 2 s.

| | E2B | E4B | Qwen3 8B | Haiku arm |
|---|---:|---:|---:|---:|
| GGUF file | 2.84 GB | 5.15 GB | 5.03 GB | – |
| llama-server max RSS | 3,190 MB | 5,753 MB | 9,953 MB | – |
| llama-server peak footprint | 2,131 MB | 5,960 MB | 12,891 MB | – |
| planner process | 64 MB | 64 MB | 63 MB | – |
| planner + tiny-grounder + Chromium (web) | 600 MB | 553 MB | 535 MB | – |
| planner + proxy + SSH (Mac, host) | 125 MB | 125 MB | 125 MB | – |
| tiny-grounder in the VM (Mac) | 77 MB | 106 MB | 89 MB | 133 MB |

Only E2B fits the plan's 4 GB budget: about 3.4 GB on desktop and 3.8 GB on web, with Chromium. The Google QAT E4B file is 5.15 GB, which is over the 3 GB download target. Footprint counts memory the process dirtied (Metal buffers included). RSS also counts the memory-mapped weights, so neither number alone is the whole cost.

## Exact configuration

| | |
|---|---|
| Hardware | Apple M5, 32 GB, macOS 26.6 (Metal); VM: macOS 26.6.2, 8 GB, 4 vCPU (UTM) |
| llama.cpp | Homebrew `llama.cpp` 1.2.0, build 13368, commit 7b923e60a |
| llama-server | `-c 32768 -ngl 99 -np 1 --jinja --no-webui`, `/v1/chat/completions` with `cache_prompt` |
| Chat template | embedded GGUF template (Gemma 4 SHA-256 prefix `603a42db292c2527`, Qwen3 `57f1fd00f0013a2b`) |
| Sampling | temperature 0, top_p 1, top_k 0, seed 0, max_tokens 1024, thinking off |
| E2B | `ggml-org/gemma-4-E2B-it-GGUF` @ `2a8538c2e2d4687953a86c422c7c623cfd022880`, `gemma-4-E2B-it-Q4_0.gguf`, no mmproj |
| E4B | `google/gemma-4-E4B-it-qat-q4_0-gguf` @ `4b4a2c1d584be7264f87aac328a1bc739ce81b6c`, `gemma-4-E4B_q4_0-it.gguf` |
| Qwen3 8B | `Qwen/Qwen3-8B-GGUF` @ `7c41481f57cb95916b40956ab2f0b139b296d974`, `Qwen3-8B-Q4_K_M.gguf` |
| Haiku | `claude:claude-haiku-5-5`, Claude Code 2.1.346, tiny-grounder arm, $0.137 for 30 tasks |
| Tool | tiny-grounder `grounder_tool/` identical to `086bd19` (origin/main); bench and planner at `9bcd0d3` |
| Caps | Mac: 50-call proxy budget, 300 s task timeout (planner wall cap 285 s), 50 turns. Web: 12 turns, 90 s |

Run commands:

```text
grounder-planner serve --config planner/configs/<model>.toml --memory-out runs/planner-step1/<model>/llama-memory.json
uv run python -m tools.local_agent_bench --models planner:<model> --arms grounder --repeats 2 --out runs/planner-step1/<model>/web
uv run python -m demo.macapps.bench --agent planner:<model> --split dev --repeats 1 --sample-vm-rss --out runs/planner-step1/<model>/mac
uv run python -m demo.macapps.bench --agent claude:claude-haiku-5-5 --split dev --repeats 1 --sample-vm-rss --out runs/planner-step1/haiku/mac
uv run python -m tools.planner_step1_report runs/planner-step1
```

## Run integrity

- **A Haiku run was discarded.** While my first Haiku reference was running (00:43–00:57), another session (worktree `tiny-grounder-fix4`) was running its own Haiku probes in the same VM GUI session. That run scored 19/30, and its failures included windows vanishing mid-task. It is kept in `runs/planner-step1-excluded/` and appears in no table. The reported Haiku run (01:04–01:17) was preceded by a check that no other bench process was running. Afterwards I checked that the other session's last Mac run ended before it started. The local-model Mac runs (23:31–00:42) do not overlap any other session's Mac runs. That session's Windows-VM runs did share the host during them.
- **The VM rebooted once** for an unknown reason, during setup of Qwen3 8B's 11th task (around 00:00). The GUI session came back by itself. Qwen3 8B's remaining 20 tasks were resumed afterwards. The task that was being set up when the VM went down did not run in the first pass; it was attempted after the reboot.
- **Setup failures were re-run.** One E4B attempt (`preview-arrow-markup`) failed setup (`defaults read` timed out after 4 s) and was re-run once. The invalid record is kept in `stock-e4b/mac/invalid/`.
- **Early stops.** E2B and E4B were stopped after 0/10 on the first 10 Mac tasks, as the plan allows. Their remaining 20 tasks were not run.
- **Mac planner traces record `tool_commit: "unknown"`**, because the planner ran from a temporary directory. This is fixed: the commit is now read from the config file's checkout. The tool code those runs used is identified above.

## Server findings (not fixed here)

1. **Error envelopes drop the state.** `read_rows`/`find`/`snapshot` errors report `"surface":"","revision":0` even when a surface is open. Repro: on `collection_multipage_page1.html`, `snapshot` then `read_rows {"collection":"nope"}` returns `{"surface":"","revision":0,"error":{"code":"unknown_collection",…}}`. A client cannot tie the error to a state, so the planner ignores error envelopes when tracking state.
2. **The `wrong_role` recovery for `select_option` on a radio button does not point to `set_checked`.** It lists all 24 operations instead. E2B and Qwen3 8B hit this on the form fixture. Repro: snapshot `agent_form.html`, then `act {"actions":[{"op":"select_option","ref":"<Express radio>","values":["Express"]}]}`.
3. **`unsupported` for `type` on an AX button does not suggest `click`.** E4B sent 11 of these in a row on Calculator.

All three were found through small models. None of them affects Haiku's result.

## Tests

- `cd planner && uv run pytest`: 93 passed, 5 skipped after merging the speech branch. This branch's 23 tests (unit tests and 4 contract tests against the real tiny-grounder) all pass. The 5 skips are speech tests that need the `speech` extra.
- Root `uv run pytest -q --deselect tests/test_desktop_live.py`, before the merge: 2,803 passed, 78 skipped, 0 failed. After merging `t3/local-agent-mvp`: 3,053 passed, 78 skipped, 1 failed. The failure is `tests/test_relevance_latency.py::test_cold_ranker_cpu_p95_stays_below_seven_ms_for_2000_documents` (p95 10.8 ms against a 7 ms limit). It also fails 4 times out of 4 on an unmodified checkout of `t3/local-agent-mvp`, with the host load average around 11 from other sessions, and this branch does not change `grounder/` or `grounder_tool/`.

## Next

Step 2 should start from the failure modes above: repeating after a no-op, the wrong operation for the role, invented arguments, and not calling `done` once the goal is reached. They argue for compact decisions with validated targets and operations before dispatch. That should help E2B, the only model inside the memory and latency budget, the most. Qwen3 8B's 7/30 at 10 GB is the capacity reference to beat.
