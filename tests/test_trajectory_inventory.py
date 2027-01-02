"""tools.trajectory_inventory: dedupe, held-out exclusion and the usable-run rule."""
from __future__ import annotations

import json
from pathlib import Path

from tools.trajectory_inventory import inventory


def write_run(base: Path, run_id: str, transcript: str, **record) -> None:
    logs = base / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / f"{run_id}.agent.jsonl").write_text(transcript)
    row = {"run_id": run_id, "agent_log": f"{run_id}.agent.jsonl", **record}
    with (base / "results.jsonl").open("a") as fh:
        fh.write(json.dumps(row) + "\n")


def test_inventory_dedupes_and_excludes_held_out(tmp_path):
    one, two = tmp_path / "wt1", tmp_path / "wt2"
    split = one / "runs/webarena/split"
    split.mkdir(parents=True)
    (split / "split.json").write_text(json.dumps({"dev": [1], "test": [7]}))
    dev = {"task_id": "wa-1", "arm": "tiny-grounder", "success": True, "agent": "claude:claude-haiku-5-5"}
    write_run(one / "runs/webarena/compare-1", "a", '{"type":"system"}\n', **dev)
    write_run(two / "runs/webarena/compare-1", "a", '{"type":"system"}\n', **dev)  # same transcript
    write_run(one / "runs/webarena/compare-1", "b", '{"type":"x"}\n', task_id="wa-7", arm="tiny-grounder", success=True)
    write_run(one / "runs/windows/waa", "c", '{"type":"y"}\n', task_id="waa-notepad", arm="tiny-grounder", success=True)
    write_run(one / "runs/macapps", "d", '{"type":"z"}\n', task_id="mac-1", arm="peekaboo", success=True)
    write_run(one / "runs/macapps", "e", '{"type":"w"}\n', task_id="mac-2", arm="tiny-grounder", success=False)

    rows, manifest = inventory([one, two])

    assert manifest["distinct_runs"] == 5
    assert manifest["dropped"] == {"duplicate_transcript": 1}
    by_id = {r["task_id"]: r for r in rows}
    assert by_id["wa-7"]["held_out"] and by_id["waa-notepad"]["held_out"]
    assert not by_id["mac-1"]["tiny_grounder"]
    assert by_id["waa-notepad"]["platform"] == "windows" and by_id["mac-2"]["platform"] == "mac"
    assert manifest["usable"]["runs"] == 1
    assert manifest["usable"]["distinct_tasks_by_platform"] == {"web": 1}


def test_inventory_records_dropped_rows_answers_and_commit_stamps(tmp_path):
    root = tmp_path / "wt"
    suite = root / "runs/macab-0f91155"
    write_run(suite, "a", '{"type":"system"}\n', task_id="mac-1", arm="tiny-grounder", success=True,
              answer={"answered": "B. Kim"}, split="dev")
    write_run(suite, "b", '{"type":"system"}\n', task_id="mac-1", arm="tiny-grounder", success=True)  # duplicate
    with (suite / "results.jsonl").open("a") as fh:  # a record whose transcript is missing
        fh.write(json.dumps({"run_id": "c", "task_id": "mac-2", "arm": "tiny-grounder", "success": True}) + "\n")

    dropped: list = []
    rows, manifest = inventory([root], dropped)

    assert manifest["inventory_version"] == 2
    assert len(rows) == 1 and rows[0]["answer"] == '{"answered": "B. Kim"}'
    assert rows[0]["tool_commit"] == "0f91155" and rows[0]["record_split"] == "dev"
    reasons = sorted((d["task_id"], d["reason"]) for d in dropped)
    assert reasons == [("mac-1", "duplicate_transcript"), ("mac-2", "no_transcript")]
    assert next(d for d in dropped if d["reason"] == "duplicate_transcript")["duplicate_of"] == rows[0]["sha256"]
