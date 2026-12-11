"""Forgiving detail values and sibling-tool op names in act."""

from __future__ import annotations

from grounder_tool.server.core import GrounderCore
from tests.test_server_action_batch import BatchAdapter, row_page


def core_with_page():
    adapter = BatchAdapter({"s-1": row_page("row-a")})
    adapter.capabilities = {**adapter.capabilities, "open_url": True}
    core = GrounderCore(adapter)
    core.surfaces()
    return core


def detail_note(out):
    return next((item for item in out["data"].get("interpreted_as", []) if item.get("field") == "detail"), None)


def test_prose_detail_is_compact_with_note_on_open_act_and_read_rows():
    core = core_with_page()
    try:
        opened = core.open("http://example.test/app", detail="Navigate to My Orders page")
        assert "error" not in opened
        assert opened["data"]["detail"] == "compact"
        note = detail_note(opened)
        assert note and note["given"] == "Navigate to My Orders page" and note["interpreted_as"] == "compact"

        acted = core.act({"op": "key", "chord": "ENTER"}, detail="verbose execution please")
        assert "error" not in acted
        assert acted["data"]["detail"] == "compact"
        assert detail_note(acted)["interpreted_as"] == "compact"

        rows = core.read_rows("Documents", surface="s-1", detail="everything you know")
        assert "error" not in rows
        assert detail_note(rows)["interpreted_as"] == "compact"
    finally:
        core.close()


def test_act_snapshot_op_executes_snapshot_with_note():
    core = core_with_page()
    try:
        out = core.act({"op": "snapshot"})
        assert "error" not in out
        assert out["kind"] == "snapshot"
        assert out["surface"] == "s-1"
        assert any(item.get("interpreted_as") == "snapshot" for item in out["data"].get("interpreted_as", []))
    finally:
        core.close()


def test_act_find_op_executes_find_with_note():
    core = core_with_page()
    try:
        out = core.act({"op": "find", "text": "alpha"})
        assert "error" not in out
        assert out["kind"] == "find"
        assert out["data"]["status"] == "ok"
        assert any(item.get("interpreted_as") == "find" for item in out["data"].get("interpreted_as", []))
    finally:
        core.close()


def test_act_read_rows_op_is_short_error_naming_sibling_tool():
    core = core_with_page()
    try:
        out = core.act({"op": "read_rows", "collection": "Documents"})
        assert out["surface"] == "" and out["revision"] == 0
        error = out["error"]
        assert error["code"] == "invalid_argument"
        assert "read_rows" in error["detail"]
        assert set(error) == {"code", "detail"}
    finally:
        core.close()
