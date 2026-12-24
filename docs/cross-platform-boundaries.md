# Cross-platform access boundaries

- **Chrome tab access.** A user invocation grants `activeTab` temporary host access to that tab’s main-frame origin. Same-origin navigation preserves access. Cross-origin navigation or closing the tab revokes it. Programmatic script injection also requires `scripting`. The grant alone does not cover cross-origin frames. [Chrome activeTab](https://developer.chrome.com/docs/extensions/develop/concepts/activeTab)
- **Native messaging.** An extension page or service worker needs `nativeMessaging` and a separately installed, registered host whose `allowed_origins` lists the exact extension origin. Content scripts must relay requests through the extension. Validate the sender and request before forwarding. The host allowlist identifies the extension and does not enforce the tab grant’s lifetime. [Chrome native messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging)
- **Windows UI Automation.** A control’s provider determines which actions are available, and support can change with control state. Check the required pattern at action time. [Microsoft control patterns](https://learn.microsoft.com/en-us/dotnet/framework/ui-automation/ui-automation-control-patterns-overview)
- **Windows privileges.** Treat elevated windows and protected system prompts as outside an ordinary desktop client’s scope. Cross-privilege access requires special trust. Declaring `uiAccess` alone is insufficient. [Microsoft UI Automation security](https://learn.microsoft.com/en-us/dotnet/framework/ui-automation/ui-automation-security-overview)

## Tiny Grounder product recommendation

Research snapshot on 2026-12-23 at 5388784. Build a local command bar over the [shared adapter](../grounder_tool/server/adapter.py). Start with a short catalog of parameterized commands. Offer preview when the target is ambiguous. Keep the existing MCP interface available for open-ended requests. Treat the [security policy](../SECURITY.md) as the execution boundary.

### What the evidence supports

- [Web](../README.md#benchmarks) scored 10/12 with Haiku on selected shopping tasks. Timing excludes one universally unsolved task.
- Mac development logs [one](../runs/macab/main-1/results.jsonl) and [two](../runs/macab/main-2/results.jsonl) each show 28/30 with Haiku. Median wall times were 13.1 and 12.1 seconds. Different tasks failed across repetitions.
- [Windows v6](../runs/windows/heldout-v6-matrix/results.jsonl) contains 60 valid Tiny Grounder attempts across 20 held-out tasks with Haiku. 48 succeeded. Median wall time was 28.65 seconds. Writer note and VLC preferences failed on all three attempts each.
- [Local Qwen experiment](../runs/local-agent/m3-sft1-results.md) scored 1/12 with rules and 0/12 after fine-tuning. The latter repeated 78 calls. Different serving settings and quantization limit causal conclusions.
- [Learned relevance](../runs/roadmap/relevance-finetune-v2.md) missed its deployment gate. Keep exact and lexical ranking. Test a small classifier for command selection only once paraphrase failures justify it.

The runs directory contains local experiments and may be absent from a fresh clone. These suites differ in task mix and revision. They do not measure offline product performance or establish platform parity.

### First experiment

Use the [existing internal proposal](../runs/roadmap/skydive/converged.md) and [Stanford JIT work](https://agent-jit-compilation.github.io/) as hypotheses. Compare an explicit command program with a planner making tool calls each turn. [Skyfall](https://github.com/PycKamil/skyfall) provides a useful preview interaction. Its [speed benchmark](https://github.com/PycKamil/skyfall/blob/main/bench/results/RESULTS.md) ends at a proposed action.

1. Choose five commands per platform, including find, read selection, and a reversible edit. Test three phrasings and two starting states each. Reserve unseen phrasings for evaluation.
2. Resolve a fresh target by role, name and context. Check permissions and preconditions, execute, then verify the effect independently. Store command parameters and checks only. Discard element references after a state change. Stop on focus changes, ambiguous matches and uncertain writes.
3. Compare identical initial states and final-state checkers. Report cold and warm p50/p95 for preview and verified completion, wrong-target actions, abstentions, model calls and network use. Test offline with local fixtures and inference downloads already complete.
4. Proposed pilot gate per platform is at least 27/30 correct outcomes, zero wrong-target writes, and safe stops on separate duplicate-label, stale-window and cancellation cases. Expand the test set before release.
