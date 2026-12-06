# Gate 2 follow-up preregistration: schema/evidence binder oracle

Date: 2026-12-06. Status: registered before any Gate-2 follow-up agent run. This is the **one allowed follow-up** under the inconclusive rule in `gate2-prereg.md`. Its result is final for this gate: no second oracle follow-up will be run, regardless of whether the outcome is train, stop, or inconclusive.

## Trigger and repaired defect

Gate 2 gave +22.2 points task-level mean for A3 minus A1 on positive tasks, inside the preregistered 10–25 point inconclusive band. Part A found and fixed one real plumbing defect: binder requests were truncated to the first 256 extracted rows. The repair and diagnosis are documented in `gate2-catalog-diagnosis.md`. The binder remains evidence-only: row inclusion/exclusion, exact/normalized row fields, coverage sufficiency, or abstention; never the final answer.

## Frozen artifacts

- Oracle labels: `runs/gate2/oracle-labels.json`, SHA-256 `3cc8c0cc43e6e102d0c71a218738f616b7bdf6e819d19a371c64b52d10e180e8`
- Teacher task file: `runs/webarena/teacher/tasks.yaml`, SHA-256 `49cc88a5b95b83aa2a7b677927cfdbca1808d1ea27dcd197394920010e3eb0e5`
- Gate driver: `runs/webarena/gate2/run.sh`, SHA-256 `6c0f5f4cfb8fae1214b308709c61020b3ca5655c72f3ab78230ac002b2f66d0e`
- Label builder used before registration: `tools/build_gate2_labels.py`, SHA-256 `44e0350759653bb7bc9a9bc10fde911e3e4912f8bea34d1689b201fc60ca5db6`

The labels are dev-only, gold-derived oracle evidence in gitignored `runs/`; they must not be committed. The label builder reads only dev-split task objects through the split-aware iterator. No WebArena TEST split artifact may be inspected or used. After registration, labels must not be rebuilt or edited for this measurement.

## Task set

All tasks are WebArena-verified dev tasks already present in `runs/webarena/teacher/tasks.yaml`, were not used in Gate 2, and belong to families disjoint from the local eval set in `runs/local-agent/run_webarena_dev.sh`.

### Positive/decisive labeled tasks

1. **Order variant / output normalization, family 155:** `wa-150` — 1 task. This is the only family-155 sibling unused in Gate 2.
2. **Review rating threshold / reviewer normalization, family 1356:** `wa-387`, `wa-388` — 2 tasks. These are all family-1356 siblings and neither was used in Gate 2.

Positive total: **3 tasks in 2 independent families**.

Family shortfalls are explicit:

- Catalog family 204 contributes **0 tasks** because its only members are wa-279/280/281/282, all already used in Gate 2. The batching repair therefore cannot be remeasured under the new-task rule.
- Review aspect/paraphrase family 222 contributes **0 tasks** because all its dev siblings were used in Gate 2 or otherwise unavailable as unused dev siblings.
- Single-product rating normalization family 1355 contributes **0 tasks** because wa-386 is its only member.
- Review-title candidates wa-163 through wa-167 and wa-225 are not in the dev split and are ineligible.

`wa-150` and `wa-388` are marked pilot-exposed in split metadata, but they are dev tasks, were not Gate-2 measurement tasks, are already in the teacher task file, and are the only eligible positive siblings in their families. This limitation is registered rather than treated as clean random holdout. Prior non-Gate teacher traces also exist for these tasks under different tool/context conditions; those traces were not used to select among eligible siblings (all eligible positive siblings are included), are not A1 measurements, and create a registered ceiling-risk limitation rather than a randomized holdout guarantee.

### Unlabeled harm controls

- `wa-275` — search navigation, family 212, sibling of Gate-2 control wa-274.
- `wa-233` — order-number retrieval, family 213, sibling of Gate-2 control wa-231.
- `wa-300` — order-details navigation, family 180, sibling of Gate-2 control wa-298.

These controls are not in the oracle labels. They measure harm from context/binder surface overhead and irrelevant abstentions. Unlike Gate 2, there is no unused dev negative/abstention label control available in the relevant families, so the control set consists only of these three unlabeled controls.

## Oracle labels for positive tasks

Labels were built before this registration:

- `wa-150`: joins the requested purchased item to its source order-item row and exposes the typed numeric price already present in that row.
- `wa-387` / `wa-388`: parse live review rows, including stable review source keys, typed star percentages, author strings, and normalized duplicate-display authors. Rows are included when their typed rating satisfies the task-stated star boundary. A normalized dedupe key is exposed so duplicate rows by one reviewer do not become duplicate final names.
- Label derivation validated that the unique normalized values cover the official expected cardinality without unexpected values. The exact expected values are not repeated here.

## Arms

Only the primary contrast is run:

1. **A1-on-none:** `--goal-context on --grounder-binder none`
2. **A3-on-oracle:** `--goal-context on --grounder-binder oracle:runs/gate2/oracle-labels.json`

Both arms use `grounder-mcp`, the `small` profile, the same teacher task file, the same reset procedure, `claude:claude-haiku-5-5`, and the same max-call and timeout limits.

## Repetitions and execution

- 3 repeats per task per arm.
- 6 tasks × 3 repeats × 2 arms = **36 attempts**.
- Arms are interleaved within each task/repeat by `runs/webarena/gate2/run.sh`, alternating which arm goes first.
- Output root: `runs/webarena/gate2-followup`; arm directories `runs/webarena/gate2-followup/A1` and `runs/webarena/gate2-followup/A3`. This directory did not exist at registration.
- Local WebArena state is reset before every attempt by the existing teacher runner.
- Attempts whose own agent events show provider rate limiting are archived and retried under the existing runner rule. Attempts whose MCP server never becomes ready are infrastructure failures, archived, and not scored.
- If more than 10% of scheduled attempts are affected by rate limiting/reset/infrastructure failure, the result is inconclusive under the original gate rule, but no further follow-up is authorized.

## Primary metric

Official WebArena-verified score from `tools.webarena score`. A repeat is successful only when its official score is `1.0`.

Positive task-level mean:

1. For each positive task, compute successful repeats / 3 for each arm.
2. Average the three task means without family weighting.
3. Primary contrast: A3 mean minus A1 mean.

Family means are the unweighted mean of their member task means. Control mean is the unweighted mean of the three control task means. With only three positive tasks, the positive task-level mean is coarse: one repeat moving from failure to success in one task changes the primary contrast by 11.1 percentage points. This granularity is registered rather than corrected post hoc.

## Decision thresholds

**Train the binder model** if all are true:

1. A3 improves task-level mean official success over A1 by at least **25 percentage points** on the positive tasks.
2. Improvement is present in both independent positive families: family 155 and family 1356. “Present” means the family mean delta is greater than zero.
3. A3 does not reduce task-level mean success by more than **5 percentage points** on the unlabeled control set relative to A1.
4. Control input-token overhead and control MCP-call overhead each do not rise by more than **25%**, or any larger overhead is clearly offset by the primary gain. Overhead is the ratio of pooled mean per-attempt input tokens (and separately tool calls) in A3 versus A1 across the three control tasks.

**Stop / do not train** if either is true:

1. A3 improves positive task-level mean success by less than **10 percentage points** over A1.
2. A3 causes more than **10 percentage points** harm on controls. Systematic negative-task hallucination would also trigger stop, but no unused dev negative control is available in the eligible families, so that clause is not operative in this follow-up.

**Otherwise the gate remains inconclusive.** Because this is the single allowed follow-up, an inconclusive result ends Gate 2 as inconclusive; it does not authorize another oracle measurement.

## Secondary metrics

- Input tokens, cache tokens, output tokens, and total tokens reported by the agent CLI.
- MCP calls, wall time, tool errors, dead ends, and done-schema validation failures.
- Binding-surface overhead on controls.
- Whether agents use included row keys and normalized fields, ignore population insufficiency, add excluded rows, or duplicate normalized reviewer names.
- For wa-387/wa-388, whether duplicate raw review rows collapse to unique normalized reviewers in the final answer.

## Exact commands

Run from the repository root. Do not rebuild labels after registration.

```bash
# 1. Verify frozen input hashes.
test "$(shasum -a 256 runs/gate2/oracle-labels.json | awk '{print $1}')" = "3cc8c0cc43e6e102d0c71a218738f616b7bdf6e819d19a371c64b52d10e180e8"
test "$(shasum -a 256 runs/webarena/teacher/tasks.yaml | awk '{print $1}')" = "49cc88a5b95b83aa2a7b677927cfdbca1808d1ea27dcd197394920010e3eb0e5"
test ! -e runs/webarena/gate2-followup

# 2. Optional preflight, already run once before registration: reset state and verify oracle surfacing without an agent CLI.
uv run --extra demo python -m tools.webarena_smoke16 ensure-state
uv run python tools/check_gate2_live.py

# 3. Run the preregistered 36 attempts.
OUT_ROOT=runs/webarena/gate2-followup \
TASKS="wa-150 wa-387 wa-388 wa-275 wa-233 wa-300" \
AGENT=claude:claude-haiku-5-5 \
LABELS="$PWD/runs/gate2/oracle-labels.json" \
bash runs/webarena/gate2/run.sh

# 4. Refresh official scores for each arm.
uv run --extra demo python -m tools.webarena score runs/webarena/gate2-followup/A1
uv run --extra demo python -m tools.webarena score runs/webarena/gate2-followup/A3

# 5. Compute the preregistered metrics.
python3 - <<'PY'
import json
from pathlib import Path

positive = ["wa-150", "wa-387", "wa-388"]
controls = ["wa-275", "wa-233", "wa-300"]
families = {"155": ["wa-150"], "1356": ["wa-387", "wa-388"]}

def rows_for(arm):
    return [json.loads(line) for line in open(Path("runs/webarena/gate2-followup") / arm / "scores.jsonl")]

def scores(rows):
    by_task = {task: [] for task in positive + controls}
    for row in rows:
        if row.get("task") in by_task:
            by_task[row["task"]].append(float(row.get("score") or 0.0))
    return {task: (sum(vals) / len(vals) if vals else None, len(vals)) for task, vals in by_task.items()}

def control_usage(rows):
    selected = [row for row in rows if row.get("task") in controls]
    return {
        "input_tokens": sum(float(row.get("input_tokens") or 0.0) for row in selected) / len(selected),
        "tool_calls": sum(float(row.get("tool_calls") or 0.0) for row in selected) / len(selected),
    }

rows_a1, rows_a3 = rows_for("A1"), rows_for("A3")
a1, a3 = scores(rows_a1), scores(rows_a3)
usage_a1, usage_a3 = control_usage(rows_a1), control_usage(rows_a3)
overhead = {key: (usage_a3[key] / usage_a1[key] - 1.0) * 100.0 for key in usage_a1}
def mean(tasks, arm):
    vals = [arm[task][0] for task in tasks]
    return sum(vals) / len(vals)
def delta(tasks):
    return (mean(tasks, a3) - mean(tasks, a1)) * 100

family_delta = {
    family: (sum(a3[t][0] for t in tasks) / len(tasks) - sum(a1[t][0] for t in tasks) / len(tasks)) * 100
    for family, tasks in families.items()
}
result = {
    "positive_task_level_delta_pts": delta(positive),
    "family_delta_pts": family_delta,
    "control_delta_pts": delta(controls),
    "control_harm_pts": -delta(controls),
    "control_overhead_pct": overhead,
    "control_usage": {"A1": usage_a1, "A3": usage_a3},
    "task_means": {"A1": a1, "A3": a3},
    "missing_counts": {arm: {task: 3 - data[task][1] for task in data} for arm, data in (("A1", a1), ("A3", a3))},
}
print(json.dumps(result, indent=2, sort_keys=True))
PY
```

## Interpretation constraints

- Oracle success remains an upper bound on binder value, not evidence that a learned binder will reach it.
- Oracle tasks may motivate model design but must not be reused as the sole validation set for a trained binder.
- A later trained binder must be trained only after freezing a disjoint training family set and evaluated on different families from the families supplying training labels.
- The catalog batching repair may be carried forward as a bug fix regardless of the gate outcome because it corrects incomplete evidence presentation; the gate decision concerns whether oracle binding justifies training a learned binder.
