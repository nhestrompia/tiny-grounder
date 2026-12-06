# Model side: making qwen3:8b good at the grounder tool

> **Retired 2026-12-06.** The product's model is our own small task-specific model (encoder/ranker scale, CPU) inside
> the tool, used by the user's existing agent — not a fine-tuned billion-parameter LLM acting as the agent. The qwen3:8b
> bench stays only as a stress test of tool robustness. M1/M3 below are kept as a record (SFT1 was a negative result).
> The teacher trajectories (runs/webarena/teacher: frontier agents on the current tool) are reused as the residual-gap
> evidence for choosing the small model's job.


Status 2026-12-05. Tool-side errors are mostly gone (round 5d/5e); qwen3:8b still fails 11/12 dev tasks on judgment (wrong page, querying before sign-in/arrival, stopping early). Large models with the same tool win ~50% (explore128: Haiku 5.5 16/32, GPT-5.6 Luna 17/32).

## Leakage rules

- Evaluation set: the 12 dev tasks in `run_webarena_dev.sh` (families of wa-793, 238, 6, 332, 335, 273, 284, 43, 202, 203, 345, 109).
- Training data may only come from dev tasks whose `intent_template_id` family is **not** in the evaluation set. The test split stays locked.
- Leakage-safe teacher pool today: 10 tasks with grounder-arm wins by both teachers (wa-387, 300, 120, 275, 323, 24, 210, 213, 290, 243) = 20 trajectories, from 17 eligible explore128 tasks.

## Phases

1. **M1: teacher trajectories on the current tool.** Replay each leakage-safe teacher trajectory against the current server (state reset per task), translating old calls to the current API, keeping only replays that the official evaluator still scores 1.0. Output step-level SFT records (system prompt, tool schemas, history, next tool call) in the Qwen3 chat/tool format.
2. **M2: generic behavior prompt.** Diff teacher vs qwen trajectories into task-agnostic rules (e.g. arrive before querying, confirm the collection is the one the goal names, sign-in awareness, when to stop). Evaluate on the 12 eval tasks; no site- or task-specific hints.
3. **M3: LoRA SFT.** mlx-lm QLoRA on qwen3:8b (32 GB RAM fits 4-bit 8B), thinking on, step-level examples from M1; export adapter to Ollama; re-run the 12-task eval.
4. **M4: more teacher data (needs approval: uses Claude/Codex usage).** Run teachers on the remaining eligible dev tasks (non-eval families, retrieve/navigate, single site) to grow the pool.

Success metric: official WebArena score on the 12 eval tasks vs Playwright MCP 0/12 and grounder 1/12, plus tokens and error calls.
