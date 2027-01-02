"""A read must neither redirect earlier input nor hide the outcome of an earlier write."""

import json
from unittest.mock import patch

import pytest

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import build_mcp
from tests.test_server_action_batch import BatchAdapter, BatchDesktopAdapter, base_elements, make_page


@pytest.mark.parametrize("backend", ["ax", "uia"])
@pytest.mark.parametrize("tail", [
    [], [{"op": "snapshot"}], [{"op": "find", "text": "idle"}],
    [{"op": "screenshot"}], [{"op": "ocr"}],
])
def test_read_does_not_redirect_a_key_after_an_explicit_cross_window_ref(backend, tail):
    a, b = [f"{backend}-{i}" for i in (1, 2)]
    adapter = BatchDesktopAdapter({sid: make_page(base_elements()) for sid in (a, b)})
    adapter.name = backend
    core = GrounderCore(adapter)
    server, pool = build_mcp(core, profile="full")
    try:
        for sid in (a, b):
            core._extract(core._state(sid))
        clicks = [{"op": "click", "ref": f"{sid}:r1:n1"} for sid in (a, b)]
        act = server._tool_manager.get_tool("act").fn
        result = act(actions=[*clicks, {"op": "key", "chord": "ENTER"}, *tail])
        receipt = json.loads(result[0].text if isinstance(result, list) else result)
        assert [d["surface"] for d in adapter.dispatched] == [a, b, a]
        assert receipt["surface"] == a
        assert "stopped_at" not in receipt["data"]
        if tail and tail[0]["op"] in {"find", "snapshot"}:
            assert receipt["data"]["then"]["surface"] == a
    finally:
        pool.shutdown(wait=True)
        core.close()


@pytest.mark.parametrize("backend", ["ax", "uia"])
def test_final_explicit_write_still_supplies_the_default_read_surface(backend):
    a, b = [f"{backend}-{i}" for i in (1, 2)]
    adapter = BatchDesktopAdapter({sid: make_page(base_elements()) for sid in (a, b)})
    adapter.name = backend
    core = GrounderCore(adapter)
    try:
        for sid in (a, b):
            core._extract(core._state(sid))
        clicks = [{"op": "click", "ref": f"{sid}:r1:n1"} for sid in (a, b)]
        result = core.act([*clicks, {"op": "snapshot"}])
        assert [d["surface"] for d in adapter.dispatched] == [a, b]
        assert result["data"]["then"]["surface"] == b
    finally:
        core.close()


@pytest.mark.parametrize("backend", ["web", "ax", "uia"])
@pytest.mark.parametrize("detail", ["compact", "full"])
def test_unexpected_wait_exception_preserves_the_prior_step(backend, detail, monkeypatch):
    adapter = BatchAdapter() if backend == "web" else BatchDesktopAdapter()
    adapter.name = backend
    core = GrounderCore(adapter)
    original = adapter.extract
    key = {"op": "key", "chord": "ENTER"}

    def extract(surface):
        if adapter.dispatched:
            raise RuntimeError("provider disconnected")
        return original(surface)

    # Fail the wait's extraction, after the write and its post-action extraction.
    from grounder_tool.server import waitops

    def poll(predicate, timeout):
        monkeypatch.setattr(adapter, "extract", extract)
        return predicate()

    monkeypatch.setattr(waitops, "wait_until", poll)
    try:
        tail = [] if backend == "web" else [{"op": "snapshot"}]
        out = core.act([key, {"wait": "idle"}, key, *tail], detail=detail)
        assert len(adapter.dispatched) == 1
        data = out["data"]
        assert data["status"] == "stopped" and data["stopped_at"] == 1
        first, failed = data["steps"]
        assert first.get("op", first.get("action")) == "key"
        assert "error" not in first
        assert failed["status"] == "failed"
        assert data["steps"][1]["error"]["code"] == "internal_error"
        assert "provider disconnected" in data["steps"][1]["error"]["detail"]
        if tail:
            assert data["then"] == {"skipped": "batch stopped"}
    finally:
        core.close()


def test_compact_ax_does_not_suppress_first_full_inventory():
    adapter = BatchDesktopAdapter()
    adapter.name = "ax"
    core = GrounderCore(adapter)
    actions = [{"op": "key", "chord": "ENTER"}]
    try:
        with patch.object(core, "_desktop_post_state_deduped", wraps=core._desktop_post_state_deduped) as inventory:
            compact = core.act(actions, detail="compact")["data"]
            assert "post_state" not in compact
            inventory.assert_not_called()
        full = core.act(actions, detail="full")["data"]
        assert full["post_state"]["title"] == adapter.pages["s-1"].title
        assert "unchanged" in core.act(actions, detail="full")["data"]["post_state"]
    finally:
        core.close()


@pytest.mark.parametrize("backend", ["ax", "uia"])
@pytest.mark.parametrize("detail", ["compact", "full"])
@pytest.mark.parametrize("failed_wait", [False, True])
def test_failed_final_observation_never_relabels_pre_write_state(backend, detail, failed_wait):
    from grounder.records import Element

    field = Element(0, "textbox", "Name", node_id="n1", value="old", source=backend)
    adapter = BatchDesktopAdapter({"s-1": make_page([field])})
    adapter.name = backend
    core = GrounderCore(adapter)
    core._extract(core._state("s-1"))
    original = adapter.extract

    def dispatch(surface, action, node_id):
        adapter.dispatched.append(action)
        return {"window_changed": False, "structure_mutating": False}

    def read(surface):
        if adapter.dispatched:
            raise RuntimeError("no post-action tree")
        return original(surface)

    adapter.dispatch, adapter.extract = dispatch, read
    actions = [{"op": "type", "ref": "s-1:r1:n1", "text": "new", "replace": True}]
    if failed_wait:
        actions.extend([{"wait": "new"}, {"op": "key", "chord": "ENTER"}])
    try:
        data = core.act(actions, detail=detail)["data"]
        assert [action["op"] for action in adapter.dispatched] == ["type"]
        assert data["status"] == ("stopped" if failed_wait else "completed")
        assert data["diff_complete"] is False
        assert data["final_extraction_error"]["code"] == "internal_error"
        assert "no post-action tree" in data["final_extraction_error"]["detail"]
        assert not data.get("record_diff")
        assert not {"confirmed", "committed", "readback", "post_state", "pending_dialog"}.intersection(data)
        if failed_wait:
            assert data["stopped_at"] == 1
            assert data["steps"][1]["error"]["code"] == "internal_error"
    finally:
        core.close()
