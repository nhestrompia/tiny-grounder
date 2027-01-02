"""Contract tests: the real tiny-grounder over stdio, against the Step 0 fixture server."""
import pytest

from planner_fakes import tiny_grounder_executable
from grounder_planner.client import GrounderClient, PartialCoverageError, StaleRefError

pytestmark = pytest.mark.contract


def command(start_url, *extra):
    return [tiny_grounder_executable(), "--profile", "small", "--no-desktop", "--settle-ms", "20",
            "--start-url", start_url, *extra]


async def test_small_profile_tools_and_schemas(fixture_base_url):
    async with GrounderClient(command(f"{fixture_base_url}/collection_reviews.html")) as c:
        assert {"snapshot", "find", "act", "read_rows", "done"} <= set(c.tools)
        assert "run" not in c.tools
        assert c.tools["read_rows"].schema["type"] == "object"
        assert c.instructions


async def test_snapshot_fields_partial_coverage_and_stale_ref(fixture_base_url):
    async with GrounderClient(command(f"{fixture_base_url}/collection_multipage_page1.html")) as c:
        snap = await c.call("snapshot", {})
        assert snap.ok and snap.kind == "snapshot" and snap.surface == "web-1" and snap.revision == 1
        assert any(ref.startswith("web-1:r1:") for ref in snap.refs)
        assert snap.partial and snap.coverage[0]["complete"] is False
        with pytest.raises(PartialCoverageError):
            snap.require_complete()
        next_ref = next(ctrl["ref"] for ctrl in snap.data["other_controls"] if ctrl.get("label") == "Next")
        moved = await c.call("act", {"actions": [{"op": "click", "ref": next_ref}]})
        assert moved.ok and moved.revision == 2 and moved.readback
        old = next(r for r in snap.refs if r != next_ref)
        stale = await c.call("act", {"actions": [{"op": "click", "ref": old}]})
        assert not stale.ok and stale.stale_ref
        with pytest.raises(StaleRefError):
            stale.raise_for_error()


async def test_error_envelope_and_invalid_arguments(fixture_base_url):
    async with GrounderClient(command(f"{fixture_base_url}/collection_reviews.html")) as c:
        bad = await c.call("read_rows", {"collection": "no such collection"})
        assert not bad.ok and bad.error_code
        invalid = await c.call("read_rows", {"bogus": 1})
        assert not invalid.ok and invalid.error_code == "invalid_arguments"


async def test_form_batch_readback_and_done(fixture_base_url):
    async with GrounderClient(command(f"{fixture_base_url}/agent_form.html", "--allow-actions")) as c:
        snap = await c.call("snapshot", {})
        ctrl = {x["label"]: x["ref"] for x in snap.data["other_controls"]}
        act = await c.call("act", {"actions": [
            {"op": "type", "ref": ctrl["Email address"], "text": "ada@example.com", "replace": True},
            {"op": "type", "ref": ctrl["Full name"], "text": "Ada Lovelace", "replace": True},
            {"op": "set_checked", "ref": ctrl["Express"], "checked": True},
            {"op": "click", "ref": ctrl["Create account"]}]})
        assert act.ok and {"checked": True, "value": "express", "enabled": True} in act.readback
        found = await c.call("find", {"text": "Confirmation code"})
        assert found.ok and "FORM-8842" in found.text
        done = await c.call("done", {"result": {"answered": "FORM-8842"}})
        assert done.done and done.done_result == {"type": "answered", "value": "FORM-8842"}
