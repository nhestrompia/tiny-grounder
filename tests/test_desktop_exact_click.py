"""One-turn conditional desktop actions must never guess a target."""
import asyncio
import json
from dataclasses import replace

import pytest
from jsonschema import validate
from mcp.shared.memory import create_connected_server_and_client_session

from grounder.records import Element
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.mcp_app import build_mcp
from tests.test_platform_routing import mixed_core, open_both
from tests.test_server_action_batch import _uia_batch_core, make_page
from tests.test_server_desktop import _cached_ax_core


def click(label="Save draft", **more):
    return {"op": "click", "exact_label": label, **more}


@pytest.fixture
def windows():
    core, adapter = _uia_batch_core()
    try:
        yield core, adapter
    finally:
        core.close()


@pytest.mark.parametrize("backend", ["ax", "uia"])
@pytest.mark.parametrize("batch", [True, False])
def test_exact_click_on_mcp_wire(backend, batch):
    if backend == "ax":
        core, adapter, _, _, dumps, calls = _cached_ax_core()
        dumps["count"] = 0
        label = "Open"
    else:
        core, adapter = _uia_batch_core()
        calls = adapter.dispatched
        label = "Save draft"
    server, pool = build_mcp(core, profile="full")

    async def request():
        async with create_connected_server_and_client_session(server) as session:
            schema = next(tool.inputSchema for tool in (await session.list_tools()).tools if tool.name == "act")
            prop = schema["properties"]
            assert "exact_label" in prop["action"]["properties"]
            assert "exact_label" in prop["actions"]["items"]["properties"]
            args = {"actions": [click(label), {"op": "snapshot"}]} if batch else {"action": click(label)}
            validate(args, schema)
            result = await session.call_tool("act", args)
            assert not result.isError
            return json.loads(result.content[0].text)

    try:
        result = asyncio.run(request())
        assert "error" not in result and len(calls) == 1
        if batch:
            assert result["data"]["then"]["kind"] == "snapshot"
        elif backend == "ax":
            assert dumps["count"] == 2  # one fresh lookup and one normal post-action walk
        if backend == "uia":
            assert calls[0]["node_id"] == "n1"
            assert "exact_label" not in calls[0]["action"]
    finally:
        pool.shutdown()
        core.close()


def test_click_wait_click_uses_newly_arrived_control_with_one_request(windows):
    core, adapter = windows

    def change(surface, action, node):
        if node == "n1":
            adapter.pages[surface] = make_page([Element(4, "button", "Continue", node_id="new", source="uia")])

    adapter.effect = change
    result = core.act([click(), {"op": "wait", "text": "Continue", "timeout_ms": 0}, click("Continue")])
    assert result["data"]["status"] == "completed", result
    assert [item["node_id"] for item in adapter.dispatched] == ["n1", "new"]


@pytest.mark.parametrize("reason,code", [
    ("gone", "unknown_control"), ("case", "unknown_control"), ("duplicate", "ambiguous_control"),
    ("partial", "unavailable"), ("hidden", "not_actionable"), ("disabled", "not_actionable"),
    ("row", "not_actionable"), ("chrome", "not_actionable"), ("editor", "not_actionable"),
    ("same_node", "not_actionable"),
])
def test_current_label_evidence_required_before_click_and_followup(windows, reason, code):
    core, adapter = windows
    button = adapter.pages["uia-1"].elements[0]
    changes = {
        "gone": {"text": "Save draft now"}, "case": {"text": "SAVE DRAFT"}, "hidden": {"in_viewport": False},
        "disabled": {"enabled": False}, "row": {"collection_row": True}, "chrome": {"chrome": True},
        "editor": {"role": "textbox"},
    }
    elements = [replace(button, **changes.get(reason, {}))]
    if reason == "duplicate":
        elements.append(replace(button, id=1, node_id="n2", enabled=False))
    if reason == "same_node":
        elements.append(replace(button, id=1, text="Different"))
    page = make_page(elements)
    if reason == "partial":
        page._grounder_partial_tree = True
    adapter.pages["uia-1"] = page
    result = core.act([click(), {"op": "key", "chord": "ENTER"}])
    assert result["data"]["steps"][0]["error"]["code"] == code
    assert not adapter.dispatched


@pytest.mark.parametrize("invalid", [
    click(""), click("  "), click("x"*80), click(3), click(ref="n1"), click(revision=1),
    click(surface=""), click(button="right"), click(op="type", text="xyz"), click(op="snapshot"),
])
def test_malformed_label_rejected_before_first_write(windows, invalid):
    core, adapter = windows
    result = core.act([{"op": "key", "chord": "ENTER"}, invalid])
    assert result["error"]["code"] == "invalid_argument"
    assert not adapter.dispatched


def test_label_does_not_weaken_batch_pin(windows):
    core, adapter = windows
    adapter.pages["uia-2"] = adapter.pages["uia-1"]
    result = core.act([click(surface="uia-1"), click(surface="uia-2")])
    assert result["data"]["steps"][1]["error"]["code"] == "wrong_surface"
    assert [x["surface"] for x in adapter.dispatched] == ["uia-1"]


def test_label_respects_web_platform():
    core, web, desktop, _ = mixed_core()
    try:
        open_both(core)
        result = core.act(click("Open"), platform="web")
        assert result["error"]["code"] == "wrong_surface"
    finally:
        core.close()


def test_failed_dispatch_cannot_replay_or_send_next_key(windows):
    core, adapter = windows
    adapter.dispatch_error = AdapterError("unavailable", "unknown outcome")
    result = core.act([click(), {"op": "key", "chord": "ENTER"}])
    assert result["data"]["steps"][0]["error"]["code"] == "unavailable"
    assert len(adapter.dispatched) == 1


def test_label_does_not_bypass_destructive_action_policy():
    from tests.test_ax_round2_speed import World, el, make, raw_page

    app = World("Fixture", raw_page("Fixture", [
        el(1, "button", "Delete account", "AXButton", [0.1, 0.1, 0.1, 0.05]),
    ]))
    core, _, _ = make(app)
    try:
        result = core.act(click("Delete account"))
        assert result["error"]["code"] == "risky_action"
        assert not app.actions
    finally:
        core.close()


def test_label_cannot_follow_rebinding_during_validation(windows, monkeypatch):
    core, adapter = windows
    original = core._resolve_action_target

    def replace_observation(state, *args, **kwargs):
        spec, node, resolution = original(state, *args, **kwargs)
        state.page = make_page([Element(4, "button", "Other", node_id="n1", source="uia")])
        return spec, node, resolution

    monkeypatch.setattr(core, "_resolve_action_target", replace_observation)
    assert core.act(click())["error"]["code"] == "stale_ref"
    assert not adapter.dispatched


def test_rejected_label_cannot_select_a_background_window(windows, monkeypatch):
    core, adapter = windows
    adapter.pages["uia-2"] = adapter.pages["uia-1"]
    original = adapter.list_surfaces
    monkeypatch.setattr(adapter, "list_surfaces", lambda: [dict(info, active=False) for info in original()])
    core._last_resolved_surface_id = "uia-1"
    result = core.act(click("Not present", surface="uia-2"))
    assert result["error"]["code"] == "unknown_control"
    core.act({"op": "key", "chord": "ENTER"})
    assert [item["surface"] for item in adapter.dispatched] == ["uia-1"]
