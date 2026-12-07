from __future__ import annotations

from pathlib import Path

from tools.replay_smoke16_step1 import action_replay, query_replay, read_calls, stale_dispatch_control


def test_logged_action_shorthand_dispatches_once_and_stale_dispatches_zero():
    valid = action_replay({"click": "web-1:r6:n10"})
    assert valid["valid"] is True
    assert valid["dispatches"] == 1
    key = action_replay({"key": "ENTER"})
    assert key["valid"] is True
    assert key["dispatches"] == 1
    invalid = action_replay({"type": "open_url", "url": "http://localhost:7780/admin/"})
    assert invalid["valid"] is False
    assert invalid["dispatches"] == 0
    stale = stale_dispatch_control()
    assert stale == {"dispatches": 0, "code": "stale_revision", "reported": False}


def test_smoke16_replay_coverage_counts_are_stable():
    import pytest

    if not Path("runs/webarena/smoke16/logs").is_dir():
        pytest.skip("requires ignored runs/webarena/smoke16 artifacts")
    calls = read_calls(Path("runs/webarena/smoke16/logs"))
    acts = [call for call in calls if call.name == "act"]
    queries = [call for call in calls if call.name == "query"]
    errors = [call for call in calls if call.is_error]
    assert len(acts) == 57
    assert len(queries) == 17
    assert len(errors) == 34
    action_results = [action_replay(call.args.get("action") or {}) for call in acts]
    query_results = [query_replay(call) for call in queries]
    assert sum(item["valid"] for item in action_results) == 54
    assert all(item["dispatches"] == 1 for item in action_results if item["valid"])
    assert all(item["dispatches"] == 0 for item in action_results if not item["valid"])
    assert sum(item["valid"] for item in query_results) == 11
