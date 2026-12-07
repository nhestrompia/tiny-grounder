from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from tools.webarena_explore128 import (
    AGENTS,
    ARM_PW,
    ARM_GROUNDER,
    SEED,
    allocated_counts,
    official_response_schema,
    plan_rows,
    select_explore_tasks,
)
from tools import webarena_explore128_analysis as analysis


def synth_task(task_id: int, family: int, site: str, task_type: str) -> dict:
    return {"task_id": task_id, "family": str(family), "site": site, "task_type": task_type}


def test_official_response_schema_embeds_results_schema_without_expected_answers() -> None:
    results_schema = {"type": "array", "items": {"type": "object", "properties": {"title": {"type": "string"}}}}
    schema = official_response_schema(results_schema, "retrieve")
    assert schema["properties"]["retrieved_data"] == results_schema
    assert schema["properties"]["task_type"]["enum"] == ["RETRIEVE"]
    assert "NOT_FOUND_ERROR" in schema["properties"]["status"]["enum"]
    assert schema["additionalProperties"] is False
    assert "Catso" not in json.dumps(schema)


def test_allocated_counts_is_proportional_with_one_per_nonempty_stratum() -> None:
    weights = {"a": 10, "b": 9, "c": 6, "d": 1}
    assert allocated_counts(weights, 6, seed=SEED) == {"a": 2, "b": 2, "c": 1, "d": 1}
    assert allocated_counts(weights, 0, seed=SEED) == {"a": 0, "b": 0, "c": 0, "d": 0}


def test_selection_uses_every_family_then_one_stratified_second_sibling() -> None:
    tasks = [
        synth_task(1, 1, "shopping", "retrieve"), synth_task(2, 1, "shopping", "retrieve"),
        synth_task(3, 2, "shopping", "retrieve"), synth_task(4, 2, "shopping", "retrieve"),
        synth_task(5, 2, "shopping", "retrieve"),
        synth_task(6, 3, "shopping", "navigate"), synth_task(7, 3, "shopping", "navigate"),
    ]
    selected = select_explore_tasks(tasks, target=5, seed=SEED)
    assert len(selected) == 5
    assert sum(row["sibling_index"] == 1 for row in selected) == 3
    assert sum(row["sibling_index"] == 2 for row in selected) == 2
    assert max((row["sibling_index"] for row in selected)) == 2
    assert {row["family"] for row in selected} == {"1", "2", "3"}
    assert all(row["selection_seed"] == SEED for row in selected)
    # Within the retrieve stratum the largest family is first in line for a second sibling.
    seconds = {row["family"] for row in selected if row["sibling_index"] == 2}
    assert "2" in seconds


def test_selection_rejects_noncanonical_input() -> None:
    with pytest.raises(ValueError, match="duplicate task_id"):
        select_explore_tasks([synth_task(1, 1, "shopping", "retrieve"), synth_task(1, 2, "shopping", "retrieve")], target=1)


def test_plan_rows_pairs_adjacent_randomized_arms_deterministically() -> None:
    rows = plan_rows(["wa-1", "wa-2"], list(AGENTS), [ARM_GROUNDER, ARM_PW], seed=SEED)
    assert len(rows) == 8
    assert rows == plan_rows(["wa-1", "wa-2"], list(AGENTS), [ARM_GROUNDER, ARM_PW], seed=SEED)
    grouped = {}
    for row in rows:
        grouped.setdefault((row.task, row.agent), []).append(row.arm)
    assert len(grouped) == 4
    assert all(sorted(arms) == [ARM_GROUNDER, ARM_PW] for arms in grouped.values())
    # Adjacent rows form a matched pair; this property is what makes the 64-attempt look exactly paired.
    for task in ("wa-1", "wa-2"):
        indices = [i for i, row in enumerate(rows) if row.task == task]
        assert indices == list(range(min(indices), max(indices) + 1))


def score_row(run: str, task: str, family: str, agent: str, arm: str, score: float, tokens: int, calls: int = 1,
              errors: int = 0, wall: float = 1.0) -> dict:
    return {
        "run": run, "task": task, "family": family, "agent": agent, "arm": arm, "score": score,
        "status": "OK", "input_tokens": tokens, "uncached_input_tokens": tokens // 2,
        "cache_read_tokens": tokens // 2, "cache_creation_tokens": 0, "output_tokens": 1,
        "tool_calls": calls, "tool_errors": errors, "wall_seconds": wall,
    }


def paired_fixture() -> list[dict]:
    rows = []
    for task, family in (("wa-1", "f1"), ("wa-2", "f2")):
        for agent in AGENTS:
            rows.append(score_row(f"{agent}-{task}-g", task, family, agent, ARM_GROUNDER, 1.0, 100))
            rows.append(score_row(f"{agent}-{task}-p", task, family, agent, ARM_PW, 0.0, 50))
    return rows


def test_analysis_uses_official_scores_and_computes_preregistered_estimates() -> None:
    result = analysis.analyze_rows(paired_fixture(), bootstrap=200, seed=SEED)
    assert result["complete_cells"] == 4
    assert result["primary"]["success_difference"]["estimate"] == pytest.approx(1.0)
    # grounder: 400 input / 4 wins = 100; pw: 200 input / 0 wins is infinite cost, so the ratio is zero.
    assert result["primary"]["token_ratio"]["estimate"] == 0.0
    assert result["secondary"]["calls"]["arms"][ARM_GROUNDER]["total"] == 4


def test_analysis_rejects_success_fields_not_in_official_score_rows() -> None:
    rows = paired_fixture()
    rows[0]["success"] = False  # harness-shaped field: analysis must not silently mix outcome sources
    with pytest.raises(ValueError, match="harness success field"):
        analysis.analyze_rows(rows, bootstrap=10, seed=SEED)


def test_analysis_rejects_incomplete_pairs_and_missing_metrics() -> None:
    rows = paired_fixture()[:-1]
    with pytest.raises(ValueError, match="incomplete"):
        analysis.analyze_rows(rows, bootstrap=10, seed=SEED)
    rows = paired_fixture()
    del rows[0]["input_tokens"]
    with pytest.raises(ValueError, match="input_tokens"):
        analysis.analyze_rows(rows, bootstrap=10, seed=SEED)


def test_futility_rule_requires_both_success_gap_and_token_ratio() -> None:
    rows = paired_fixture()
    for row in rows:
        if row["arm"] == ARM_GROUNDER:
            row["score"] = 0.0
            row["input_tokens"] = 1000
        else:
            row["score"] = 1.0
            row["input_tokens"] = 10
    futility = analysis.futility_decision(rows, bootstrap=100, seed=SEED)
    assert futility["success_difference"] == pytest.approx(-1.0)
    assert futility["token_ratio"] > 1.5
    assert futility["stop"] is True


def test_analyze_script_is_importable_and_uses_repo_imports() -> None:
    path = Path("runs/webarena/explore128/analyze.py")
    if not path.exists():
        pytest.skip("requires ignored runs/webarena/explore128 artifacts")
    assert path.exists()
    compile(path.read_text(encoding="utf-8"), str(path), "exec")


def test_official_score_rows_carry_analysis_metrics_and_family() -> None:
    from tools.webarena import attempt_score_metadata

    rec = {
        "family": "279", "site": "shopping_admin", "tags": ["shopping_admin", "retrieve"],
        "input_tokens": 12, "uncached_input_tokens": 3, "cache_read_tokens": 7, "cache_creation_tokens": 2,
        "output_tokens": 4, "tool_calls": 5, "tool_errors": 1, "wall_seconds": 9.5, "tool_chars": 100,
    }
    got = attempt_score_metadata(rec)
    assert got["family"] == "279"
    assert got["task_type"] == "retrieve"
    assert got["input_tokens"] == 12
    assert got["tool_calls"] == 5
    assert got["wall_seconds"] == 9.5


def test_frozen_tasks_yaml_matches_preregistered_design() -> None:
    import yaml

    if not Path("runs/webarena/explore128/tasks.yaml").exists():
        pytest.skip("requires ignored runs/webarena/explore128 artifacts")
    rows = yaml.safe_load(Path("runs/webarena/explore128/tasks.yaml").read_text(encoding="utf-8"))
    assert len(rows) == 32
    assert len({row["id"] for row in rows}) == 32
    assert len({row["family"] for row in rows}) == 26
    assert sum(row["sibling_index"] == 1 for row in rows) == 26
    assert sum(row["sibling_index"] == 2 for row in rows) == 6
    counts = {}
    for row in rows:
        counts[row["stratum"]] = counts.get(row["stratum"], 0) + 1
    assert counts == {
        "shopping_admin:retrieve": 12,
        "shopping:retrieve": 11,
        "shopping:navigate": 7,
        "shopping_admin:navigate": 2,
    }
    assert all(row["id"] not in {"wa-25", "wa-121", "wa-289", "wa-241"} for row in rows)
    assert all(row["selection_seed"] == SEED for row in rows)
    assert all("retrieved_data" in row["answer_schema"]["properties"] for row in rows)
    # Schemas carry shape only: no evaluator expected-answer objects are copied into the frozen task file.
    assert not any(key in row for row in rows for key in ("expected_answer", "eval", "results"))


def test_split_loader_decodes_only_requested_members(tmp_path: Path) -> None:
    from tools.webarena_explore128 import load_dev_split

    path = tmp_path / "split.json"
    # A malformed locked member would fail a whole-file json.loads; the dev-only loader must not decode it.
    path.write_text('{"dev": [1, 2], "pilot_exposed": [2], "test": [3, }', encoding="utf-8")
    assert load_dev_split(path) == ({1, 2}, {2})


def test_dataset_streamer_materializes_only_allowed_tasks(tmp_path: Path) -> None:
    from tools.webarena_explore128 import iter_allowed_tasks

    path = tmp_path / "tasks.json"
    path.write_text('[{"task_id": 1, "sites": ["shopping"]}, {"task_id": 999, "secret": "locked"}]', encoding="utf-8")
    rows = list(iter_allowed_tasks(path, {1}))
    assert rows == [{"task_id": 1, "sites": ["shopping"]}]


def test_frozen_tasks_are_unexposed_dev_members() -> None:
    import yaml

    from tools.webarena_explore128 import load_dev_split

    if not Path("runs/webarena/explore128/tasks.yaml").exists() or not Path("runs/webarena/split/split.json").exists():
        pytest.skip("requires ignored runs/webarena split and explore128 artifacts")
    dev, pilot = load_dev_split()
    rows = yaml.safe_load(Path("runs/webarena/explore128/tasks.yaml").read_text(encoding="utf-8"))
    numeric = {int(row["id"][3:]) for row in rows}
    assert numeric <= dev
    assert not numeric & pilot


def test_explore128_dryrun_script_is_importable_and_targets_only_the_five_tool_surface() -> None:
    import tools.webarena_explore128_dryrun as dryrun

    assert dryrun.EXPECTED_TOOLS == {"snapshot", "open", "act", "read_rows", "done"}
    assert "wa-23" in dryrun.CORRECT_RID


def test_analysis_rejects_unexpected_agent_and_inconsistent_family_metadata() -> None:
    rows = paired_fixture()
    rows[0]["agent"] = "other:model"
    with pytest.raises(ValueError, match="unexpected agent"):
        analysis.analyze_rows(rows, bootstrap=10, seed=SEED)
    rows = paired_fixture()
    rows[1]["family"] = "wrong-family"
    with pytest.raises(ValueError, match="inconsistent family"):
        analysis.analyze_rows(rows, bootstrap=10, seed=SEED)


def test_navigate_answer_schema_accepts_null_retrieved_data() -> None:
    from grounder_tool.server.completion import validate_answer_schema

    schema = official_response_schema({"type": "null"}, "navigate")
    value = {"task_type": "NAVIGATE", "status": "SUCCESS", "retrieved_data": None, "error_details": None}
    _corrected, errors, _changed = validate_answer_schema(value, schema)
    assert errors == []


def test_run_sh_freezes_required_harness_policies() -> None:
    import hashlib

    if not Path("runs/webarena/explore128/run.sh").exists() or not Path("runs/webarena/explore128/tasks.yaml").exists():
        pytest.skip("requires ignored runs/webarena/explore128 artifacts")
    text = Path("runs/webarena/explore128/run.sh").read_text(encoding="utf-8")
    digest = hashlib.sha256(Path("runs/webarena/explore128/tasks.yaml").read_bytes()).hexdigest()
    assert f"TASKS_SHA256={digest}" in text
    assert 'ARMS="grounder pw-mcp"' in text
    assert "grounder=grounder-mcp" in text and "pw-mcp" in text
    assert "ensure-state" in text
    assert '"$1" -lt 64' in text and ".futility-checked" in text
    assert "sleep 1800" in text and "seq 1 24" in text
    assert "audit-run" in text and "official scorer failed" in text
    assert "EXPLORE128_ENABLE_ETTIN" in text and "grounder+ettin" in text


def test_scorer_builds_the_har_from_the_launch_id_network_log(tmp_path, monkeypatch) -> None:
    import argparse
    import json as _json
    from types import SimpleNamespace

    import tools.webarena as webarena

    logs = tmp_path / "logs"
    logs.mkdir()
    rid, launch = "a__grounder__wa-7__0", "a__grounder__wa-7__0__20261206T000000Zabc"
    (logs / f"{rid}.json").write_text(_json.dumps({"task": "wa-7", "launch_id": launch, "answer": ""}))
    (logs / f"{launch}.net.jsonl").write_text(_json.dumps({"request": {"url": "http://x"}}) + "\n")
    monkeypatch.setattr(webarena.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    webarena.cmd_score(argparse.Namespace(out=str(tmp_path)))
    har = _json.loads((logs / f"{rid}.har").read_text())
    assert har["log"]["entries"] == [{"request": {"url": "http://x"}}]


def test_evaluator_admin_placeholder_keeps_the_admin_base_path() -> None:
    from tools.local_agent_bench import webarena_env_config
    from tools.webarena import evaluator_config

    cfg = evaluator_config()
    assert cfg["__SHOPPING_ADMIN__"]["urls"] == ["http://localhost:7780/admin"]
    assert cfg["__SHOPPING__"]["urls"] == ["http://localhost:7770"]
    assert webarena_env_config() == cfg
