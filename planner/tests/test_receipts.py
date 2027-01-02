import json

import pytest

from grounder_planner.client import PartialCoverageError, ServerError, StaleRefError, parse_receipt


def env(kind, data, rev=3):
    return json.dumps({"surface": "web-1", "revision": rev, "kind": kind, "data": data})


def test_snapshot_refs_and_partial_coverage():
    r = parse_receipt("snapshot", env("snapshot", {"other_controls": [{"ref": "web-1:r3:n1"}, {"ref": "web-1:r3:n2"}],
                                                   "collections": [{"coverage": {"complete": False, "seen": 3}}]}))
    assert r.ok and r.kind == "snapshot" and r.surface == "web-1" and r.revision == 3
    assert r.refs == ("web-1:r3:n1", "web-1:r3:n2")
    assert r.partial
    with pytest.raises(PartialCoverageError):
        r.require_complete()


def test_error_envelope_is_typed():
    text = json.dumps({"surface": "web-1", "revision": 2, "error": {"code": "unknown_collection", "detail": "nope"}})
    r = parse_receipt("read_rows", text)
    assert not r.ok and r.error_code == "unknown_collection" and r.error_detail == "nope"
    with pytest.raises(ServerError):
        r.raise_for_error()


def test_stopped_batch_surfaces_step_error_as_stale_ref():
    r = parse_receipt("act", env("act", {"status": "stopped", "steps": [
        {"index": 0, "status": "failed", "error": {"code": "stale_ref", "detail": "gone"}}]}))
    assert not r.ok and r.stale_ref and r.step_errors[0]["index"] == 0
    with pytest.raises(StaleRefError):
        r.raise_for_error()


def test_readback_collected():
    r = parse_receipt("act", env("act", {"status": "completed", "steps": [
        {"index": 0, "status": "settled", "readback": {"checked": True, "value": "express"}}]}))
    assert r.ok and r.readback == ({"checked": True, "value": "express"},)


def test_done_variants():
    server = parse_receipt("done", env("done", {"acknowledged": True, "result": {"type": "answered", "value": "B. Kim"}}))
    assert server.done and server.done_result == {"type": "answered", "value": "B. Kim"}
    refused = parse_receipt("done", env("done", {"acknowledged": False, "check": {"status": "blocked"}}))
    assert not refused.done
    proxy = parse_receipt("done", json.dumps({"done": True}))
    assert proxy.done


def test_validation_error_text_and_non_json():
    r = parse_receipt("read_rows", "Error executing tool read_rows: 1 validation error for read_rowsArguments", is_error=True)
    assert not r.ok and r.error_code == "invalid_arguments"
    plain = parse_receipt("find", "plain text result web-1:r1:n4")
    assert plain.ok and plain.refs == ("web-1:r1:n4",)


def test_desktop_refs():
    r = parse_receipt("snapshot", json.dumps({"surface": "ax-TextEdit", "revision": 4, "kind": "snapshot",
                                               "data": {"controls": [{"ref": "ax-TextEdit:r4:12"}]}}))
    assert r.refs == ("ax-TextEdit:r4:12",)
