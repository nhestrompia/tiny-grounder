"""A wait gates later input and cannot change its target on failure."""
import asyncio
import json

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.mcp_app import build_mcp
from tests.test_server_action_batch import BatchAdapter, BatchDesktopAdapter, GrounderCore, base_elements, make_page


@pytest.fixture(params=["web", "ax", "uia"])
def fixture(request):
    adapter = BatchAdapter() if request.param == "web" else BatchDesktopAdapter()
    adapter.name = request.param
    core = GrounderCore(adapter)
    try:
        yield core, adapter
    finally:
        core.close()


KEY = {"op": "key", "chord": "ENTER"}


@pytest.mark.parametrize("detail", ["compact", "full"])
@pytest.mark.parametrize("wait", [
    {"op": "wait", "text": "not here", "timeout_ms": 0},
    {"wait": "idle", "gone": True, "timeout_ms": 0},
    {"wait": "Publish idle", "timeout_ms": 0},  # separate controls
])
def test_unsatisfied_wait_stops_dependent_input_and_read(fixture, detail, wait):
    core, adapter = fixture
    tail = [{"op": "snapshot"}] if adapter.name != "web" else []
    data = core.act([KEY, wait, KEY, *tail], detail=detail)["data"]
    assert data["status"] == "stopped" and data["stopped_at"] == 1
    assert len(data["steps"]) == 2
    failed = data["steps"][1]
    assert failed["error"]["code"] == "timeout"
    assert failed["wait_timeout"] is True
    assert len(adapter.dispatched) == 1
    if tail:
        assert data["then"] == {"skipped": "batch stopped"}


def test_cross_window_wait_cannot_use_the_pinned_windows_text(fixture):
    core, adapter = fixture
    adapter.pages["s-2"] = make_page([])
    wait = {"op": "wait", "text": "idle", "surface": "s-2", "timeout_ms": 0}
    out = core.act([dict(KEY, surface="s-1"), wait, KEY])
    assert out["data"]["steps"][1]["error"]["code"] == "wrong_surface"
    assert [d["surface"] for d in adapter.dispatched] == ["s-1"]


def test_failed_initial_wait_neither_retargets_nor_dispatches(fixture):
    core, adapter = fixture
    adapter.pages["s-2"] = make_page([])
    core._last_resolved_surface_id = "s-1"
    result = core.act([{"wait": "idle", "surface": "s-2", "timeout_ms": 0}, KEY])
    assert result["data"]["steps"][0]["error"]["code"] == "timeout"
    assert core._last_resolved_surface_id == "s-1"
    assert not adapter.dispatched


@pytest.mark.parametrize("wait", [{"wait": "idle"}, {"wait": "missing", "gone": True}])
def test_first_matching_poll_uses_one_extraction(fixture, monkeypatch, wait):
    core, adapter = fixture
    calls = []
    original = adapter.extract

    def track(surface):
        calls.append(surface)
        return original(surface)

    monkeypatch.setattr(adapter, "extract", track)
    result = core.act([wait], detail="compact")
    assert result["data"]["steps"][0]["wait_matched"] is True
    assert calls == ["s-1"]


def test_fresh_condition_replaces_stale_page_and_unlocks_one_action(fixture, monkeypatch):
    core, adapter = fixture
    core._extract(core._state("s-1"))
    adapter.pages["s-1"] = make_page([])
    calls = []

    def advance(surface):
        calls.append(surface)
        if len(calls) == 2:
            adapter.pages[surface] = make_page(base_elements())
        return adapter.pages[surface]

    monkeypatch.setattr(adapter, "extract", advance)
    data = core.act([{"wait": "idle", "timeout_ms": 1000}, KEY])["data"]
    assert data["status"] == "completed"
    assert data["steps"][0]["wait_matched"] is True
    assert len(adapter.dispatched) == 1
    assert len(calls) >= 2


@pytest.mark.parametrize("options", [
    {"text": "idle", "gone": "false"}, {"ms": 0, "text": "idle"}, {"text": " "}, {"gone": True, "ms": 0},
])
def test_invalid_condition_does_not_authorize_an_action(fixture, options):
    core, adapter = fixture
    data = core.act([{"op": "wait", **options}, KEY])["data"]
    assert data["steps"][0]["error"]["code"] == "invalid_argument"
    assert not adapter.dispatched


def test_provider_failure_preserves_the_original_error(fixture, monkeypatch):
    core, adapter = fixture

    def fail(surface):
        raise AdapterError("unavailable", "fixture closed")

    monkeypatch.setattr(adapter, "extract", fail)
    data = core.act([{"wait": "idle"}, KEY])["data"]
    assert data["steps"][0]["error"]["code"] == "unavailable"
    assert not adapter.dispatched


def test_mcp_wait_shorthand_stops_on_timeout(fixture):
    core, adapter = fixture
    server, pool = build_mcp(core, profile="full")

    async def exercise():
        async with create_connected_server_and_client_session(server) as session:
            result = await session.call_tool("act", {"actions": [{"wait": "missing", "timeout_ms": 0}, KEY]})
            assert not result.isError
            result = json.loads(result.content[0].text)
            assert result["data"]["steps"][0]["error"]["code"] == "timeout"
            assert not adapter.dispatched

    try:
        asyncio.run(exercise())
    finally:
        pool.shutdown(wait=True)


@pytest.mark.parametrize("wait", [
    {"wait": -1}, {"wait": "idle", "timeout_ms": True}, {"wait": "idle", "timeout_ms": "no"},
    {"wait": float("nan")}, {"wait": "idle", "timeout_ms": float("inf")},
])
def test_bad_shorthand_does_not_authorize_an_action(fixture, wait):
    core, adapter = fixture
    data = core.act([wait, KEY])["data"]
    assert data["steps"][0]["error"]["code"] == "invalid_argument"
    assert not adapter.dispatched
