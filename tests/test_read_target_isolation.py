"""Read routing must not redirect a mutation, even across rejected MCP calls."""

import asyncio
import json

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import build_mcp
from grounder_tool.server.refs import ref_for_element
from tests.test_platform_routing import FakeWebAdapter, mixed_core, open_both
from tests.test_server_action_batch import BatchDesktopAdapter, _uia_batch_core, base_elements, make_page


def _background_windows(adapter):
    adapter.list_surfaces = lambda: [
        {"id": sid, "kind": "test", "title": sid, "active": False} for sid in adapter.pages
    ]


@pytest.mark.parametrize("pinned", [None, "uia-1"])
@pytest.mark.parametrize("bad_crop", [False, True])
def test_mcp_read_preflight_cannot_redirect_a_keypress(pinned, bad_crop):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    _background_windows(adapter)
    core._sync_surfaces()
    state = core.states["uia-1"]
    ref = ref_for_element(state, state.page.elements[0])
    server, pool = build_mcp(core, profile="full")

    async def exercise():
        async with create_connected_server_and_client_session(server) as session:
            async def act(actions):
                result = await session.call_tool("act", {"actions": actions})
                assert not result.isError
                return json.loads(result.content[0].text)

            core._last_resolved_surface_id = pinned
            key = {"op": "key", "chord": "DELETE"}
            if bad_crop:
                failure = await act([dict(key, surface="uia-1"), {"op": "ocr", "surface": "uia-2", "ref": ref}])
                assert failure["error"]["code"] == "invalid_argument"
                assert not adapter.dispatched
                assert core._last_resolved_surface_id == pinned
                result = await act([key])
            else:
                result = await act([key, {"op": "snapshot", "surface": "uia-2"}])
            if pinned is None:
                assert not adapter.dispatched
                assert result["data"]["steps"][0]["error"]["code"] == "ambiguous_surface"
            else:
                assert [call["surface"] for call in adapter.dispatched] == [pinned]
                if not bad_crop:
                    assert result["data"]["then"]["surface"] == "uia-2"

    try:
        asyncio.run(exercise())
    finally:
        pool.shutdown(wait=True)
        core.close()


@pytest.mark.parametrize("form", ["scalar", "nested", "current", "active"])
@pytest.mark.parametrize("platform", [None, "desktop"])
def test_mixed_mcp_preflight_follows_the_write_ref_over_active_web(form, platform):
    if form in {"scalar", "nested"}:
        calls = []
        core, web, _, _ = mixed_core(desktop_actions=calls)
        open_both(core)
        state = core.states["ax-finder"]
        ref = f"{state.id}:r{state.revision}:ax1"
        action = {"click": ref if form == "scalar" else {"ref": ref}}
    else:
        adapter = BatchDesktopAdapter({"uia-1": make_page(base_elements())})
        adapter.name = "uia"
        _background_windows(adapter)
        calls = adapter.dispatched
        web = FakeWebAdapter()
        core = GrounderCore([web, adapter], default_platform="web")
        state = core._state("uia-1")
        core._extract(state)
        ref = ref_for_element(state, state.page.elements[0])
        action = {"op": "click", "ref": ref, "surface": form}
    server, pool = build_mcp(core, profile="full")
    try:
        act = server._tool_manager.get_tool("act").fn
        core.snapshot("web-1")
        rejected = act(actions=[action, {"op": "snapshot", "budget": 79}], platform=platform)
        assert not calls and not web.actions
        assert json.loads(rejected)["error"]["code"] == "invalid_argument"
        accepted = act(actions=[action, {"op": "snapshot"}], platform=platform)
        assert len(calls) == 1 and not web.actions
        receipt = json.loads(accepted[0].text if isinstance(accepted, list) else accepted)
        assert receipt["data"]["then"]["kind"] == "snapshot"
    finally:
        pool.shutdown(wait=True)
        core.close()


def test_mixed_batch_rejects_desktop_read_before_web_mutation():
    calls = []
    core, web, _, _ = mixed_core(desktop_actions=calls)
    try:
        open_both(core)
        key = {"op": "key", "chord": "DELETE", "surface": "web-1"}
        out = core.act([key, {"op": "snapshot", "surface": "ax-finder"}])
        assert out["error"]["code"] == "invalid_argument"
        assert out["error"]["recovery"]["dispatched"] is False
        assert not calls and not web.actions
    finally:
        core.close()


@pytest.mark.parametrize("pinned", [None, "uia-1"])
@pytest.mark.parametrize("failure", ["wrong_crop", "unsupported_ocr", "invalid_snapshot"])
@pytest.mark.parametrize("shape", ["single", "batch", "standalone"])
def test_failed_read_cannot_supply_a_target_for_the_next_keypress(pinned, failure, shape):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    _background_windows(adapter)
    core._sync_surfaces()
    state = core.states["uia-1"]
    read = {"op": "ocr", "surface": "uia-2"}
    if failure == "wrong_crop":
        read["ref"] = ref_for_element(state, state.page.elements[0])
    elif failure == "invalid_snapshot":
        read.update(op="snapshot", budget=79)
    server, pool = build_mcp(core, profile="full")
    try:
        act = server._tool_manager.get_tool("act").fn
        core._last_resolved_surface_id = pinned
        if shape == "standalone":
            result = getattr(core, read["op"])(**{k: v for k, v in read.items() if k != "op"})
            expected = {"wrong_crop": "wrong_surface", "unsupported_ocr": "unsupported",
                        "invalid_snapshot": "invalid_argument"}
            assert result["error"]["code"] == expected[failure]
        else:
            result = act(action=read) if shape == "single" else act(actions=[read])
            receipt = json.loads(result)
            if failure == "unsupported_ocr":
                assert receipt["data"]["then"]["error"]["code"] == "unsupported"
            else:
                assert receipt["error"]["code"] == "invalid_argument"
        assert not adapter.dispatched
        assert core._last_resolved_surface_id == pinned
        key = act(action={"op": "key", "chord": "DELETE"})
        if pinned:
            assert [call["surface"] for call in adapter.dispatched] == [pinned]
        else:
            assert json.loads(key)["error"]["code"] == "ambiguous_surface"
            assert not adapter.dispatched
    finally:
        pool.shutdown(wait=True)
        core.close()


@pytest.mark.parametrize("alias", ["current", "active"])
@pytest.mark.parametrize("short", [True, False])
def test_qualified_crop_ref_takes_precedence_over_active_window(alias, short):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    adapter.list_surfaces = lambda: [
        {"id": sid, "kind": "test", "title": sid, "active": sid == "uia-2"} for sid in adapter.pages
    ]
    adapter.capabilities = dict(adapter.capabilities, ocr=True)
    observed = []

    def ocr(surface, node):
        observed.append((surface, node))
        return {"text": "OK"}

    adapter.ocr = ocr
    try:
        state = core._state("uia-1")
        ref = ref_for_element(state, state.page.elements[0]) if short else f"uia-1:r{state.revision}:n1"
        key = {"op": "key", "chord": "RETURN", "surface": state.id}
        out = core.act([key, {"op": "ocr", "surface": alias, "ref": ref}])
        assert out["data"]["then"]["surface"] == state.id
        assert observed == [(state.id, "n1")]
        assert [call["surface"] for call in adapter.dispatched] == [state.id]
    finally:
        core.close()


@pytest.mark.parametrize("outcome", ["success", "closed", "migrated", "replaced"])
def test_read_selection_tracks_only_a_surviving_window(outcome):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    _background_windows(adapter)
    core._last_resolved_surface_id = core._last_ref_surface = "uia-1"
    original = adapter.extract

    def extract(surface):
        if outcome == "success":
            return original(surface)
        if outcome == "migrated":
            adapter.pages["uia-3"] = adapter.pages.pop("uia-1")
            adapter.canonical_surface = lambda sid: "uia-3" if sid == "uia-1" else sid
        else:
            del adapter.pages["uia-1"]
        adapter.surface_alive = lambda sid: sid in adapter.pages
        core._sync_surfaces()
        if outcome == "replaced":
            adapter.pages["uia-1"] = make_page(base_elements())
            core._sync_surfaces()
        raise AdapterError("unavailable", "window read failed")

    adapter.extract = extract
    try:
        out = core.snapshot("uia-2")
        assert ("error" in out) == (outcome != "success")
        if outcome != "success":
            assert out["error"]["code"] == "unavailable"
        expected = {"success": "uia-2", "migrated": "uia-3"}.get(outcome)
        assert core._last_resolved_surface_id == expected
        assert core._last_ref_surface == ("uia-1" if outcome == "success" else expected)
    finally:
        core.close()


@pytest.mark.parametrize("read", ["find", "find_text", "read_rows", "screenshot_image"])
def test_provider_failure_on_active_window_does_not_redirect_a_later_key(read):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    adapter.list_surfaces = lambda: [
        {"id": sid, "kind": "test", "title": sid, "active": sid == "uia-2"} for sid in adapter.pages
    ]
    core._last_resolved_surface_id = "uia-1"
    original = adapter.extract

    def fail(surface, node_id=None):
        assert surface == "uia-2"
        raise AdapterError("unavailable", "provider failed")

    adapter.extract = fail
    adapter.capabilities = dict(adapter.capabilities, screenshot=True)
    adapter.screenshot = fail
    try:
        if read == "find":
            out = core.find("active", "Name")
        elif read == "find_text":
            out = core.find_text("Name", "active")
        elif read == "read_rows":
            out = core.read_rows("items", surface="active")
        else:
            out = core.screenshot_image("active")
        assert out["error"]["code"] == "unavailable", out
        adapter.extract = original
        _background_windows(adapter)
        assert "error" not in core.act({"op": "key", "chord": "DELETE"})
        assert [call["surface"] for call in adapter.dispatched] == ["uia-1"]
    finally:
        core.close()


def test_failed_cross_window_read_keeps_the_completed_write_target():
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    _background_windows(adapter)
    try:
        key = {"op": "key", "chord": "RETURN"}
        result = core.act([dict(key, surface="uia-1"), {"op": "ocr", "surface": "uia-2"}])
        assert result["data"]["status"] == "completed"
        assert result["data"]["then"]["error"]["code"] == "unsupported"
        assert [call["surface"] for call in adapter.dispatched] == ["uia-1"]
        assert "error" not in core.act(key)
        assert [call["surface"] for call in adapter.dispatched] == ["uia-1", "uia-1"]
    finally:
        core.close()


@pytest.mark.parametrize("surface", ["current", "active", None])
def test_single_crop_uses_short_ref_owner_with_active_web(surface):
    adapter = BatchDesktopAdapter({"uia-1": make_page(base_elements())})
    adapter.name = "uia"
    _background_windows(adapter)
    adapter.capabilities = dict(adapter.capabilities, ocr=True)
    adapter.ocr = lambda sid, node: {"text": f"{sid}/{node}"}
    web = FakeWebAdapter()
    core = GrounderCore([web, adapter], default_platform="web")
    try:
        state = core._state("uia-1")
        core._extract(state)
        ref = ref_for_element(state, state.page.elements[0])
        core.snapshot("web-1")
        result = core.act({"op": "ocr", "ref": ref, "surface": surface})
        read = result["data"]["then"]
        assert read["surface"] == state.id
        assert read["data"]["text"] == "uia-1/n1"
        assert not web.actions and not adapter.dispatched
    finally:
        core.close()


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("action,code", [
    ({"op": "read_text"}, "unsupported"),
    ({"op": "READ_TEXT"}, "invalid_argument"),
    ({"type": "read_text"}, "unsupported"),
    ({"read_text": {}}, "unsupported"),
    ({"op": "wait", "ms": -1}, "invalid_argument"),
    ({"op": "wait", "text": "Loading"}, "unavailable"),
])
def test_failed_inline_observation_preserves_the_previous_key_target(action, code, batch):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    _background_windows(adapter)
    core._last_resolved_surface_id = core._recent_surface = "uia-1"
    original = adapter.extract

    def extract(surface):
        if surface == "uia-2" and "text" in action:
            raise AdapterError("unavailable", "provider failed")
        return original(surface)

    adapter.extract = extract
    try:
        read = dict(action, surface="uia-2")
        result = core.act([read] if batch else read)
        if batch or action.get("op") == "wait":
            assert result["data"]["steps"][0]["error"]["code"] == code
        else:
            assert result["error"]["code"] == code
        assert core._last_resolved_surface_id == core._recent_surface == "uia-1"
        assert not adapter.dispatched
        assert "error" not in core.act({"op": "key", "chord": "DELETE"})
        assert [call["surface"] for call in adapter.dispatched] == ["uia-1"]
    finally:
        core.close()


@pytest.mark.parametrize("read,code", [
    ({"op": "read_text"}, "unsupported"),
    ({"op": "read_text", "surface": "uia-2"}, "wrong_surface"),
    ({"op": "wait", "timeout_ms": -1}, "invalid_argument"),
])
def test_inline_read_failure_keeps_the_preceding_successful_write(read, code):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    _background_windows(adapter)
    core._last_resolved_surface_id = "uia-2"
    try:
        key = {"op": "key", "chord": "RETURN"}
        result = core.act([dict(key, surface="uia-1"), read, {"op": "snapshot"}])
        assert result["data"]["status"] == "stopped"
        assert result["data"]["steps"][1]["error"]["code"] == code
        assert result["data"]["then"] == {"skipped": "batch stopped"}
        assert [call["surface"] for call in adapter.dispatched] == ["uia-1"]
        assert "error" not in core.act(key)
        assert [call["surface"] for call in adapter.dispatched] == ["uia-1", "uia-1"]
    finally:
        core.close()


@pytest.mark.parametrize("batch", [False, True])
def test_failed_text_ref_cannot_retarget_shell_fallback(batch):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    adapter.pages["uia-shell"] = make_page(base_elements())
    adapter.list_surfaces = lambda: [
        {"id": sid, "kind": "test", "title": "Program Manager" if sid == "uia-shell" else sid,
         "active": sid == "uia-shell"} for sid in adapter.pages
    ]
    try:
        state = core._state("uia-2")
        core._extract(state)
        core._last_ref_surface = "uia-1"
        read = {"op": "read_text", "ref": ref_for_element(state, state.page.elements[0])}
        result = core.act([read] if batch else read)
        error = result["data"]["steps"][0]["error"] if batch else result["error"]
        assert error["code"] == "unsupported"
        assert "error" not in core.act({"op": "key", "chord": "DELETE"})
        assert [call["surface"] for call in adapter.dispatched] == ["uia-1"]
    finally:
        core.close()


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("failure", [None, {"op": "read_text"}, {"op": "wait", "ms": -1}])
def test_successful_ref_write_replaces_an_older_background_pin(batch, failure):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    _background_windows(adapter)
    core._last_resolved_surface_id = "uia-2"
    try:
        state = core.states["uia-1"]
        click = {"op": "click", "ref": ref_for_element(state, state.page.elements[0])}
        if batch:
            result = core.act([click, failure] if failure else [click])
        else:
            assert "error" not in core.act(click)
            result = core.act(dict(failure, surface="uia-1")) if failure else None
        if failure:
            error = (result.get("error") or result["data"]["steps"][-1]["error"])
            assert error["code"] == ("invalid_argument" if failure["op"] == "wait" else "unsupported")
        assert "error" not in core.act({"op": "key", "chord": "DELETE"})
        assert [call["surface"] for call in adapter.dispatched] == ["uia-1", "uia-1"]
    finally:
        core.close()


@pytest.mark.parametrize("batch", [False, True])
def test_failed_ref_dispatch_does_not_replace_an_established_window(batch):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    _background_windows(adapter)
    core._sync_surfaces()
    core._last_resolved_surface_id = core._last_ref_surface = "uia-2"
    adapter.dispatch_error = AdapterError("unavailable", "dispatch refused", {"pre_dispatch": True})
    try:
        state = core.states["uia-1"]
        click = {"op": "click", "ref": ref_for_element(state, state.page.elements[0])}
        result = core.act([click] if batch else click)
        error = result["data"]["steps"][0]["error"] if batch else result["error"]
        assert error["code"] == "unavailable"
        assert core._last_resolved_surface_id == core._last_ref_surface == "uia-2"
    finally:
        core.close()


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("outcome", ["closed", "pending", "foreground"])
def test_ref_dispatch_respects_observation_and_real_foreground(batch, outcome):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    _background_windows(adapter)
    core._sync_surfaces()
    core._last_resolved_surface_id = core._last_ref_surface = "uia-2"
    original = adapter.extract

    def extract(surface):
        if adapter.dispatched and outcome != "foreground":
            raise AdapterError("unavailable" if outcome == "closed" else "timeout", "post-dispatch read failed")
        return original(surface)

    adapter.extract = extract
    try:
        state = core.states["uia-1"]
        click = {"op": "click", "ref": ref_for_element(state, state.page.elements[0])}
        data = core.act([click] if batch else click)["data"]
        result = data["steps"][0] if batch else data
        assert [call["surface"] for call in adapter.dispatched] == ["uia-1"]
        if outcome == "foreground":
            assert core._last_resolved_surface_id == core._last_ref_surface == "uia-1"
            adapter.list_surfaces = lambda: [
                {"id": sid, "kind": "test", "title": sid, "active": sid == "uia-2"} for sid in adapter.pages
            ]
            assert "error" not in core.act({"op": "key", "chord": "RETURN"})
            assert [call["surface"] for call in adapter.dispatched] == ["uia-1", "uia-2"]
        else:
            if outcome == "closed":
                assert result["surface_closed"] is True
            else:
                assert result["status"] == "sent_result_pending"
            assert core._last_resolved_surface_id == core._last_ref_surface == "uia-2"
    finally:
        core.close()


@pytest.mark.parametrize("observation,code", [
    ({"op": "wait", "ms": -1}, "invalid_argument"),
    ({"op": "read_text"}, "unsupported"),
])
def test_inline_observation_failure_after_ref_click_over_mcp(observation, code):
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = make_page(base_elements())
    _background_windows(adapter)
    core._sync_surfaces()
    state = core.states["uia-1"]
    click = {"op": "click", "ref": ref_for_element(state, state.page.elements[0])}
    server, pool = build_mcp(core, profile="full")

    async def exercise():
        async with create_connected_server_and_client_session(server) as session:
            core._last_resolved_surface_id = "uia-2"
            result = await session.call_tool("act", {"actions": [click, observation, {"op": "snapshot"}]})
            assert not result.isError
            receipt = json.loads(result.content[0].text)["data"]
            assert receipt["steps"][1]["error"]["code"] == code
            assert receipt["then"] == {"skipped": "batch stopped"}
            assert [call["surface"] for call in adapter.dispatched] == ["uia-1"]
            key = await session.call_tool("act", {"action": {"op": "key", "chord": "RETURN"}})
            assert not key.isError
            assert [call["surface"] for call in adapter.dispatched] == ["uia-1", "uia-1"]

    try:
        asyncio.run(exercise())
    finally:
        pool.shutdown(wait=True)
        core.close()
