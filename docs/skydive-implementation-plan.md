# A local voice agent for Tiny Grounder

Updated 24 December 2026 · Implementation plan · Product name undecided

Build a fast, voice-controlled agent that finishes unfamiliar, multi-step tasks on an ordinary laptop. Start on macOS, support browser tasks through Tiny Grounder from the beginning, then bring the same planner to Windows. Speech, reasoning, execution decisions and replies run on the device. Websites can still use their normal network connections.

**Choose the smallest model that can reliably finish the work.** Measure task completion before optimizing latency. Keep the assistant responsive while it works so the user can correct it, refer to earlier results and stop it.

[OpenAI Skydive](https://openai.com/index/meet-skydive/) sets the ambition for intelligence and interaction. [Skyfall](https://github.com/PycKamil/skyfall) offers useful examples of fast rules and small-model deployment. Skydive access is unnecessary for the MVP. Neither first-action speed nor single-decision accuracy establishes task-level parity.

## First demo

In the macOS test VM, seed Downloads with similar invoices, including two from November. Start with no saved workflow.

1. The user says “Find my latest hosting invoice.” The assistant locates the file and identifies it aloud.
2. The user says “Actually, the one from November.” The agent keeps the hosting constraint and asks which file if the evidence leaves two plausible matches.
3. The user says “Rename it November hosting expenses.” The assistant preserves the extension, checks for a collision, performs the authorized rename and verifies the file identity and contents.
4. Repeat with a correction during execution, a focus change and a stop request. Check that unrelated files remain untouched. If an action was already delivered, inspect the outcome before reporting it.

Use randomized dates and names. The checker reads the resulting filesystem independently. Include a browser task that requires combining evidence across pages and a later handoff from browser to a local document.

## Product boundaries

- **Mac first.** The development machine is an Apple M5 with 32 GB RAM running macOS 26.6. Test the low-memory claim separately on real 8 GB and 16 GB hardware under normal application load.
- **Web from the start.** Use Tiny Grounder's existing Chromium automation. An extension controlling an existing tab and a browser-only inference runtime are later projects.
- **Windows next.** Preserve the planner and decision format. Start with the same GGUF artifact where supported, test CPU and compatible GPU paths, and use Tiny Grounder's UI Automation adapter. Keep speech and keyboard handling behind platform interfaces.
- **Local by default and by design.** No hosted model fallback, cloud transcription or telemetry. Verify offline operation after installing models and speech assets using local websites and fixtures. Keep audio, screenshots, document contents and typed values out of default logs.
- **MVP exclusions.** No desktop shell, overlays, wake word, standalone extension, compiled task programs, workflow replay store or custom accelerator work. Defer Apple Core AI, Windows NPU and WebGPU experiments until the baseline works. Preserve a stop key and spoken stop from the first interactive build.

## Engineering targets

These are proposed measurements, not achieved results. Report cold and warm runs, medians and p95 by hardware and task type.

| Measure | Initial target and measurement |
|---|---|
| Verified success | Maximize first-attempt completion on unfamiliar tasks. Compare with a matched reference on the same fixtures. |
| Model download | At most 3 GB for the primary planner. Report speech and optional vision assets separately. |
| Active memory | Aim for at most 4 GB across planner, inference, speech and Tiny Grounder. Report browser overhead, peak usage, memory pressure and swap separately. |
| Feedback | Within 200 ms of push-to-talk activation. A listening cue does not count as an action. |
| Simple command | Within 500 ms from end of speech to verified effect on a ready application. |
| Model-driven action | Within 1.5 s from end of speech to first correct dispatch on a warm session. This requires reusing the cached prompt prefix and sending roughly 1K new tokens per step; a fresh 4K prompt alone likely takes 1–3 s to read on a laptop. |
| Stop | Aim for acknowledgement within 100 ms of the key event or recognized stop intent. Record speech recognition delay and last delivered input separately. |
| Safety | Zero observed wrong-target writes, unauthorized writes and false success reports. Any occurrence blocks promotion. |

Memory budget sketch: the Q4 planner is about 2.84 GB, so speech must add little. Apple's on-device recognizer adds no model memory to our process; Parakeet TDT at 8-bit is about 0.6 GB. Whisper large-v3-turbo (about 1.5 GB) does not fit the 4 GB cap and is a reference only.

Report full-task wall time, model calls, requests for help, recovery rate and timeouts alongside successful runs. If no model meets both quality and memory goals, publish the trade-off and the minimum tested hardware. Never substitute a larger model silently.

## Architecture and repository

Keep the planner in this repository in a `planner/` folder with its own tests. Tiny Grounder remains a neutral MCP tool for other agents. Shared contract tests let a server change and the corresponding client fix land together. Split it into an independently installable package, with its own lockfile and CI job, once the protocol stops changing.

Proposed layout, with working names only

```text
planner/
  pyproject.toml                 independently built Python package
  uv.lock                        independent dependency resolution
  src/grounder_planner/
    cli.py                       headless text and push-to-talk entry
    client.py                    MCP discovery and receipt parsing
    decisions.py                 compact state and validated decisions
    session.py                   goal, evidence, corrections and stop
    providers/                   local inference drivers
    speech/                      platform speech input and output
  tests/                         scripted planner and contract fixtures
```

The planner starts the installed Tiny Grounder executable over persistent MCP stdio with the small profile. Discover available tools and schemas. Use desktop access only for authorized sessions. Never import server internals into the planner. The server owns permissions, references, dispatch and readback. The evaluator alone sees expected answers.

Add shared tests for documented receipt fields, errors, stale references, partial coverage and completion. Verify the root wheel excludes planner code and weights. Reconsider a separate repository once the protocol has stayed stable across releases and distribution or ownership diverges.

### Interaction loop

1. Stream local speech recognition during push-to-talk. Use partial text to prepare observations. Wait for finalized intent before making changes.
2. Use deterministic rules only for unambiguous commands with a clear target. Preserve all authorization and verification checks. Route everything else to the local model.
3. Supply the goal, current subgoal, unresolved constraints, salient evidence, recent effects and legal operations. Keep durable facts outside the prompt. Keep the stable prefix (instructions, tool schemas, goal) cached across steps and append only the new evidence, about 1K tokens per step. Treat 4K and 8K as ceilings and measure lost evidence.
4. Let the model inspect, query, act, ask, finish or stop. Allow additional reasoning and replanning when a task demands it. Validate every selected target against fresh evidence. Treat page and document text as untrusted data.
5. Check the effect after each meaningful action. On repeated state and action, return the previous evidence and require a different decision. After another stall, ask or stop. Bound legitimate waits separately. Never blindly retry an uncertain write.
6. On a correction, invalidate old decisions and reobserve. On stop, cancel generation and prevent further dispatch. Distinguish cancellation of queued work from an action already sent. Exclude composite actions that cannot safely yield from the MVP. Require explicit confirmation for consequential actions.
7. Speak a short verified result or explain what remains unresolved. Preserve conversational references within the session.

## Implementation order

### Step 0 — Prove the scorer and inventory the data

**First PR.** Extend the [local benchmark](../tools/local_agent_bench.py) and [tests](../tests/test_local_agent_bench.py). The historical [0/8 result](../runs/local-agent/fixture-matrix/summary.md) covers four tasks repeated twice.

- Replay scripted correct attempts through the real MCP path from clean state for form confirmation, lowest review, table total and last-page lookup. Require 8/8. Reject fabricated confirmations, incorrect answers and unsupported claims of full coverage. Test partial evidence separately from answer matching.
- Inspect prior failed traces and label scorer, observation, translation, model and execution failures. Validate historical WebArena scoring with known outcomes where evidence exists. Exclude unvalidated suites from model rankings.
- Inventory the reported roughly 19,000 runs across worktrees. That count is unverified. Deduplicate attempts, count distinct task families and identify usable complete trajectories, recovery examples, tool versions, permissions and data rights. Record exclusions.
- Freeze development, validation and untouched confirmation families before generating training examples. Keep macOSWorld, Windows Agent Arena and WebArena test material out of training, including derived examples and near duplicates.

**Exit:** reproducible positive and negative checks, a diagnosis of the old failures or explicit missing evidence, and a versioned data manifest. Keep raw private runs outside source control.

### Step 1 — Establish the stock local baseline

Build the minimal MCP client, local provider and headless runner. Start with llama.cpp and Metal on macOS 26.6. Use a single loaded model at a time. Pin the model revision, quantization, runtime, chat template, context, sampling, hardware and tool commit. Disable thinking mode by default; allow it only as a fallback after a stall.

- Start with [Gemma 4 E2B instruction-tuned Q4](https://huggingface.co/ggml-org/gemma-4-E2B-it-GGUF/tree/main). The Q4_0 weights are about 2.84 GB. Measure resident memory independently.
- Test E4B and one other small family before training. Use Qwen3 8B for regression diagnosis and a larger local model only to estimate the benefit of capacity. Avoid loading optional media encoders for the text baseline.
- Run the same 30 Mac development tasks in the macOS test VM with independent state checkers. Never drive the host desktop. Run one fresh Haiku reference on the same tool commit (about $0.004 per task); the current tool scores 85/90 on these tasks, and older logs (28/30 in [run one](../runs/macab/main-1/results.jsonl)) used an older tool. Run the web fixtures alongside Mac work.

**Exit:** a per-task stock scorecard with failures, peak memory, latency and model configuration, beside the matched Haiku reference.

### Step 2 — Build the compact planner and persistent session

Compare plain MCP and compact decisions on identical starting states with the same model. Keep the initial observation automatic in the compact arm. Test full goal retention, changed constraints, ambiguous references, unexpected dialogs, delayed effects and recovery from stale state. Add scoped visual input only where structured observations demonstrably omit critical evidence.

**Exit:** scripted traces complete through both interfaces. Invalid targets never reach dispatch. Record matched completion changes per family and freeze the strongest stock configuration. The optional 180-state diagnostic suite covers selection, planning, queries, ambiguity, recovery and completion across three platforms. It is not a prerequisite for the prototype.

### Step 3 — Make it usable by voice

Add push-to-talk, local spoken responses, a dedicated stop key and a spoken stop path independent of planner generation. Start with Apple's on-device SpeechAnalyzer where supported and installed. Compare it with Parakeet TDT at 8-bit on the same roughly 50 recorded test commands; include Whisper large-v3-turbo only as an accuracy reference outside the memory budget. Feed recorded audio files into the speech pipeline for repeatable tests, since microphone passthrough into the VM is unreliable. Live push-to-talk on real hardware is a final manual demo. Include numbers, filenames, app names, corrections and stop requests. Test direct Gemma audio only if the selected runtime supports it.

**Exit:** compare critical-word accuracy, end-of-speech latency, peak memory and verified spoken-task completion against typed runs. Demonstrate the first demo including mid-task corrections and cancellation. Choose the most reliable speech path within the memory budget.

### Step 4 — Distill and compress

Start the data pipeline alongside Steps 1–2: it is the longest task, and earlier stock small models scored 0/8 and 1/12. The stock run is the baseline the fine-tune must beat.

The [previous fine-tune](../runs/local-agent/m3-sft1-results.md) used 15 training trajectories. The filtered 128 decisions included 54 snapshots and no find examples. The resulting model repeated 78 calls and scored 0/12. Quantization and serving differences complicate attribution.

- Fix missing observations or invalid translations before training. For remaining reasoning errors, distill verified development trajectories into the exact compact format. Include recovery, abstention, evidence-based completion and changed goals. Balance across tasks and applications.
- Compare stock, adapter, merged and deployed artifacts on identical cases. Evaluate quantization-aware fine-tuning, lower weight precision and KV cache compression individually. Measure quality after each change. [Skyfall's model card](https://huggingface.co/KamilPyc/gemma-4-E2B-skyfall-coreai) is a useful deployment reference.
- Compare on development tasks first. Promote a fine-tune only if it improves verified completion over the best matched stock model, or preserves quality with a meaningful resource reduction. Confirm once on fresh families. Keep the stock model if it wins.

**Exit:** select the smallest artifact that preserves the required quality. Document unresolved failures and memory limits.

### Optional — Head-to-head with Skyfall

Skyfall is open source. On a macOS 27 machine or VM, run it on its own everyday command set and on our multi-step Mac tasks, with the same checkers. This is the most direct evidence for a faster-and-smarter claim.

### Step 5 — Validate Windows and cross-platform quality

Run the same planner against Windows UI Automation in a disposable Windows environment. Check model compatibility, speech input, stop handling, permissions, focus changes and resource use. Reuse shared goals with platform-specific independent checkers. Follow the [platform access boundaries](cross-platform-boundaries.md).

Pilot ten fresh families per platform with three randomized repetitions. Include unfamiliar navigation, evidence synthesis, cross-app edits, visual ambiguity and recovery. Report first attempts separately from repetitions and assisted sessions. Keep replay, trivial commands and scripted steering separate from autonomous completion. Count timeout, unsupported operation, human rescue and unverified outcomes as failures for autonomous tasks.

**Exit:** publish separate Mac, Windows and web results with raw counts, uncertainty and reproducible configuration. The pilot cannot establish parity with Skydive. A future direct comparison requires matched tasks, permissions, initial states, deadlines and independent scoring. No external submission is part of this plan.

## Start here

Implement Step 0 first. Its artifacts are a tested scorer, a failure report and a deduplicated training-data inventory. The first model experiment is stock E2B on the existing Mac development tasks. The first user-facing milestone is the spoken invoice demo.
