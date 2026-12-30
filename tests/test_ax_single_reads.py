"""Public MCP regressions for standalone and batch AX observations."""
import asyncio
import base64
import json
from io import BytesIO

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from grounder_tool.server.mcp_app import build_mcp
from grounder_tool.server.visual import window_png
from tests import test_server_desktop
from tests.test_server_desktop import _cached_ax_core


@pytest.fixture
def ax(monkeypatch):
    original = test_server_desktop.fixture_page

    def unlabeled():
        page = original()
        element = page.elements[0]
        element.text, element.role, element.tag = "", "button", "AXButton"
        element.enabled = element.in_viewport = True
        page.elements, page.collections = [element], []
        return page

    monkeypatch.setattr(test_server_desktop, "fixture_page", unlabeled)
    core, adapter, surface, state, _, calls = _cached_ax_core()
    server, pool = build_mcp(core, profile="full")
    yield core, surface, state, calls, server
    pool.shutdown(wait=True)
    core.close()


def request(server, **kwargs):
    async def run():
        async with create_connected_server_and_client_session(server) as session:
            return await session.call_tool("act", kwargs)
    return asyncio.run(run())


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("key,verb", [("op", "wait"), ("op", "WAIT"), ("op", " wait "), ("type", " WAIT ")])
@pytest.mark.parametrize("wait", [{"ms": 1}, {"text": "Done", "timeout_ms": 10}])
def test_wait_never_clicks_unlabeled_control(ax, batch, key, verb, wait):
    core, surface, state, calls, server = ax
    action = {key: verb, **wait}
    result = request(server, **({"actions": [action]} if batch else {"action": action}))
    receipt = json.loads(result.content[0].text)
    assert not result.isError and not calls
    step = receipt["data"]["steps"][0]
    assert (step.get("action") or step.get("op")) == "wait", receipt
    assert step["status"] == ("failed" if "text" in wait else "settled")
    if "text" in wait:
        assert step["error"]["code"] == "timeout"


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("key,verb", [("op", " screenshot "), ("type", "SCREENSHOT")])
def test_screenshot_returns_image_without_input(ax, monkeypatch, batch, key, verb):
    core, surface, state, calls, server = ax
    image = pytest.importorskip("PIL.Image")

    def capture(target, node=None):
        assert target == surface and node is None
        return window_png(
            image.new("RGB", (200, 150)), [100, 100, 200, 150], None,
            units="screen_points", pid=42, window_id=7,
        )

    monkeypatch.setattr(core.adapters["ax"], "screenshot", capture)
    action = {key: verb, "surface": surface}
    result = request(server, **({"actions": [action]} if batch else {"action": action}))
    receipt = json.loads(result.content[0].text)["data"]["then"]
    assert receipt["kind"] == "screenshot" and receipt["surface"] == surface
    assert "disabled by policy" in receipt["data"]["coordinate_use"]
    block, = [item for item in result.content if item.type == "image"]
    with image.open(BytesIO(base64.b64decode(block.data))) as decoded:
        assert decoded.size == (200, 150)

    click = {"op": "click_at", "surface": surface, "revision": receipt["revision"], "x": 10, "y": 10}
    error = json.loads(request(server, action=click).content[0].text)["error"]
    assert error["code"] == "risky_action" and error["recovery"]["dispatched"] is False
    assert not calls


@pytest.mark.parametrize("op,code", [("screenshot", "invalid_argument"), ("ocr", "stale_ref")])
def test_preflight_rejects_bad_visual_arguments_before_capture(ax, monkeypatch, op, code):
    core, surface, state, calls, server = ax
    attempted = []
    method = "ocr" if op == "ocr" else "screenshot_image"
    monkeypatch.setattr(core, method, lambda *args, **kwargs: attempted.append(args))
    options = {"max_side": 8193} if op == "screenshot" else {"ref": f"{surface}:r{state.revision + 1}:ax0"}
    result = request(server, action={"op": op, "surface": surface, **options})
    error = json.loads(result.content[0].text)["error"]
    assert error["code"] == code and error["recovery"]["dispatched"] is False
    assert not attempted and not calls


@pytest.mark.parametrize("batch", [False, True])
def test_invalid_target_cannot_dispatch_or_change_selection(ax, batch):
    core, surface, state, calls, server = ax
    core._last_resolved_surface_id = surface
    action = {"type": " WAIT ", "surface": "ax-missing", "ms": 1}
    result = request(server, **({"actions": [action]} if batch else {"action": action}))
    receipt = json.loads(result.content[0].text)
    error = receipt["data"]["steps"][0]["error"] if batch else receipt["error"]
    assert error["code"] == "unknown_surface"
    assert core._last_resolved_surface_id == surface and not calls


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("key,verb", [("op", " ocr "), ("type", "OCR")])
def test_ocr_uses_read_path(ax, monkeypatch, batch, key, verb):
    core, surface, state, calls, server = ax
    monkeypatch.setattr(core, "ocr", lambda target, ref: {
        "kind": "ocr", "surface": target, "revision": state.revision, "data": {"text": "observed"}})
    action = {key: verb, "surface": surface}
    result = request(server, **({"actions": [action]} if batch else {"action": action}))
    receipt = json.loads(result.content[0].text)
    observed = receipt["data"]["then"]
    assert observed["kind"] == "ocr" and observed["surface"] == surface
    assert observed["data"]["text"] == "observed"
    assert not calls


def test_crop_mismatch_fails_before_capture_and_preserves_selection(ax, monkeypatch):
    core, surface, state, calls, server = ax
    core._last_resolved_surface_id = surface
    captured = []
    monkeypatch.setattr(core, "screenshot_image", lambda *args: captured.append(args))
    action = {"op": "screenshot", "surface": "ax-missing", "ref": f"{surface}:r{state.revision}:ax1"}
    receipt = json.loads(request(server, action=action).content[0].text)
    assert receipt["error"]["code"] == "unknown_surface"
    assert core._last_resolved_surface_id == surface and not calls and not captured


@pytest.mark.parametrize("key,verb", [("op", "snapshot"), ("op", " SNAPSHOT "), ("type", " find "), ("op", "find")])
def test_legacy_single_reads_keep_their_receipt(ax, key, verb):
    core, surface, state, calls, server = ax
    kind = verb.strip().lower()
    options = {"budget": 300} if kind == "snapshot" else {"k": 3}
    action = {key: verb, "text": "missing", **options}
    receipt = json.loads(request(server, action=action).content[0].text)
    assert receipt["kind"] == kind and receipt["surface"] == surface and not calls
    data = receipt["data"]
    if kind == "snapshot":
        assert data["find"]["text"] == "missing"
    else:
        assert data["query"] == "missing" and data["matches"] == []


@pytest.mark.parametrize("platform,verb,expected", [
    ("web", "snapshot", "web-1"),
    ("desktop", " SNAPSHOT ", "ax-finder"),
    ("desktop", " FIND ", "ax-finder"),
    ("desktop", " WAIT ", "ax-finder"),
    ("web", " WAIT ", None),
])
def test_mixed_single_read_honors_platform(platform, verb, expected):
    from tests.test_platform_routing import mixed_core, open_both

    desktop_calls = []
    core, web, _, _ = mixed_core(desktop_actions=desktop_calls)
    open_both(core)
    server, pool = build_mcp(core, profile="full")
    try:
        core.snapshot("web-1")
        kind = verb.strip().lower()
        options = {"ms": 1} if kind == "wait" else {"text": "missing"}
        result = request(server, action={"op": verb, **options}, platform=platform)
        receipt = json.loads(result.content[0].text)
        if expected is None:
            assert receipt["error"]["code"] == "invalid_argument"
        else:
            assert receipt["surface"] == expected
            if kind == "wait":
                assert receipt["data"]["steps"][0]["status"] == "settled"
            else:
                assert receipt["kind"] == kind
        assert not desktop_calls and not web.actions
    finally:
        pool.shutdown(wait=True)
        core.close()


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("verb,code", [("waait", "unknown_control"), (" WAIT_FOR ", "invalid_argument")])
def test_unrecognized_observation_cannot_click_or_continue(ax, batch, verb, code):
    _, _, _, calls, server = ax
    step = {"op": verb, "text": "Done"}
    args = {"actions": [step, {"op": "key", "chord": "ENTER"}]} if batch else {"action": step}
    receipt = json.loads(request(server, **args).content[0].text)
    assert not calls
    if batch:
        assert receipt["data"]["stopped_at"] == 0
        assert len(receipt["data"]["steps"]) == 1
        error = receipt["data"]["steps"][0]["error"]
    else:
        error = receipt["error"]
    assert error["code"] == code
    recovery = error["recovery"]
    assert recovery["dispatched"] is False
    assert not recovery.get("corrected_call")
    if code == "unknown_control":
        assert "snapshot ref" in recovery["action"]


def test_unlabeled_button_remains_clickable_by_explicit_ref(ax):
    _, surface, state, calls, server = ax
    ref = f"{surface}:r{state.revision}:ax0"
    result = request(server, action={"op": "click", "ref": ref})
    assert json.loads(result.content[0].text)["data"]["status"] == "settled"
    assert [call["action"]["op"] for call in calls] == ["click"]
