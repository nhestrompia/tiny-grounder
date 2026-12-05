from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from tools.webarena_smoke16 import audit_run, cmd_report, review_collection_id


def write_attempt(out: Path, rid: str, *, agent_kind: str = "script") -> None:
    logs = out / "logs"
    logs.mkdir(parents=True)
    (logs / f"{rid}.json").write_text(json.dumps({"agent_kind": agent_kind, "foreign_tools": [], "input_tokens": 1, "wall_seconds": 1.0}), encoding="utf-8")
    (logs / f"{rid}.server.jsonl").write_text(json.dumps({"type": "summary"}) + "\n", encoding="utf-8")
    (logs / f"{rid}.net.jsonl").write_text('{"request":{"url":"http://example.test/"}}\n', encoding="utf-8")


def test_audit_run_accepts_complete_scripted_attempt(tmp_path: Path) -> None:
    write_attempt(tmp_path, "rid")
    assert audit_run(tmp_path, "rid") == []


def test_audit_run_flags_missing_artifacts_and_foreign_tools(tmp_path: Path) -> None:
    write_attempt(tmp_path, "rid", agent_kind="claude")
    record = json.loads((tmp_path / "logs/rid.json").read_text())
    record["foreign_tools"] = ["Bash"]
    (tmp_path / "logs/rid.json").write_text(json.dumps(record), encoding="utf-8")
    defects = audit_run(tmp_path, "rid")
    assert "missing agent transcript" in defects
    assert any("foreign tools" in defect for defect in defects)
    (tmp_path / "logs/rid.net.jsonl").write_text("", encoding="utf-8")
    assert "missing or empty network trace" in audit_run(tmp_path, "rid")
    record["input_tokens"] = 0
    (tmp_path / "logs/rid.json").write_text(json.dumps(record), encoding="utf-8")
    assert "missing positive model input-token accounting" in audit_run(tmp_path, "rid")


def test_audit_run_allows_only_codex_resource_listing_as_foreign(tmp_path: Path) -> None:
    write_attempt(tmp_path, "rid")
    record = json.loads((tmp_path / "logs/rid.json").read_text())
    record["foreign_tools"] = ["mcp:codex.list_mcp_resources"]
    (tmp_path / "logs/rid.json").write_text(json.dumps(record), encoding="utf-8")
    assert audit_run(tmp_path, "rid") == []
    record["foreign_tools"] = ["mcp:codex.list_mcp_resources", "mcp:codex.read_mcp_resource"]
    (tmp_path / "logs/rid.json").write_text(json.dumps(record), encoding="utf-8")
    assert audit_run(tmp_path, "rid") == ["foreign tools used: ['mcp:codex.read_mcp_resource']"]


def test_review_collection_id_selects_review_cards() -> None:
    observed = {"data": {"collections": [
        {"id": "cards-1", "kind": "cards", "row_count": 1, "columns": [{"id": "title"}]},
        {"id": "cards-2", "kind": "cards", "row_count": 12, "columns": [{"id": "author"}, {"id": "content"}]},
    ]}}
    assert review_collection_id(observed) == "cards-2"
    assert review_collection_id({"data": {"collections": []}}) is None


def test_smoke16_report_requires_official_scores_file(tmp_path: Path):
    args = argparse.Namespace(out=str(tmp_path), verify_frozen=False)
    with pytest.raises(RuntimeError, match="missing official score file"):
        cmd_report(args)


def test_audit_run_flags_legacy_grounder_tool_surface_use(tmp_path: Path) -> None:
    write_attempt(tmp_path, "rid")
    record = json.loads((tmp_path / "logs/rid.json").read_text())
    record["arm"] = "grounder"
    (tmp_path / "logs/rid.json").write_text(json.dumps(record), encoding="utf-8")
    (tmp_path / "logs/rid.server.jsonl").write_text(
        json.dumps({"type": "call", "name": "query"}) + "\n" + json.dumps({"type": "summary"}) + "\n",
        encoding="utf-8",
    )
    assert any("five-tool surface" in defect for defect in audit_run(tmp_path, "rid"))
