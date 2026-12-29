"""Desktop trailing reads share public tools without replaying successful actions."""

import asyncio
import base64
import json

import pytest
from jsonschema import validate
from mcp.shared.memory import create_connected_server_and_client_session

from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.mcp_app import build_mcp
from grounder_tool.server.refs import ref_for_element
from tests.test_server_action_batch import _uia_batch_core
from tests.test_server_desktop import _cached_ax_core


@pytest.fixture
def ax_batch():
    core, adapter, surface, state, dumps, calls = _cached_ax_core()
    dumps["count"] = 0
    try:
        yield core, adapter, surface, state, dumps, calls
    finally:
        core.close()


def click(surface, state):
    return {"op": "click", "ref": f"{surface}:r{state.revision}:ax1"}


@pytest.mark.parametrize("backend", ["ax", "uia"])
@pytest.mark.parametrize("capture_fails", [False, True])
def test_batch_screenshot_over_mcp(backend, capture_fails, monkeypatch):
    """Exercise schema, tool dispatch and wire encoding through an actual MCP client."""
    if backend == "ax":
        core, _, surface, state, _, calls = _cached_ax_core()
        action = click(surface, state)
    else:
        core, adapter = _uia_batch_core()
        calls = adapter.dispatched
        surface = "uia-1"
        state = core._state(surface)
        action = {"op": "click", "ref": ref_for_element(state, state.page.elements[0])}

    def capture(target, ref, max_side):
        assert (target, ref, max_side) == (surface, None, 800)
        if capture_fails:
            raise AdapterError("unavailable", "capture unavailable")
        return ({"kind": "screenshot", "surface": target, "revision": state.revision, "data": {}},
                b"image bytes", "image/png")

    monkeypatch.setattr(core, "screenshot_image", capture)
    server, pool = build_mcp(core, profile="full")

    async def request():
        async with create_connected_server_and_client_session(server) as session:
            tools = await session.list_tools()
            schema = next(tool.inputSchema for tool in tools.tools if tool.name == "act")
            args = {"actions": [action, {"op": "screenshot", "surface": surface, "max_side": 800}]}
            validate(args, schema)
            return await session.call_tool("act", args)

    try:
        result = asyncio.run(request())
        assert not result.isError and len(calls) == 1
        receipt = json.loads(result.content[0].text)
        assert receipt["kind"] == "act" and "_then_image_payload" not in receipt
        if backend == "uia":
            # The compact Windows receipt moves the confirmation to a second text block.
            assert receipt["data"]["steps"][0]["op"] == "click"
            assert result.content[1].text.startswith("result: done")
        else:
            assert receipt["data"]["status"] == "completed"
        read = receipt["data"]["then"]
        assert read["kind"] == "screenshot"
        images = [block for block in result.content if block.type == "image"]
        if capture_fails:
            assert read["error"]["code"] == "unavailable"
            assert not images
        else:
            assert read["surface"] == surface
            image, = images
            assert image.mimeType == "image/png"
            assert base64.b64decode(image.data) == b"image bytes"
    finally:
        pool.shutdown(wait=True)
        core.close()


def test_ax_separate_action_and_read_are_dispatched_once(ax_batch):
    core, _, surface, state, _, calls = ax_batch
    server, pool = build_mcp(core, profile="full")
    try:
        tool = server._tool_manager.get_tool("act").fn
        action = click(surface, state)
        for invalid in ([{"op": "screenshot", "max_side": 8193}], [{"op": "find"}],
                        [action], [action, {"op": "snapshot"}], [{"op": "key", "chord": "RETURN"}]):
            assert json.loads(tool(action=action, actions=invalid))["error"]["code"] == "invalid_argument"
            assert not calls
        result = json.loads(tool(action=action, actions=[{"op": "snapshot"}]))
        assert result["data"]["then"]["kind"] == "snapshot"
        assert len(calls) == 1
    finally:
        pool.shutdown(wait=True)


def test_ax_trailing_snapshot_has_current_refs(ax_batch):
    core, adapter, surface, state, dumps, calls = ax_batch
    out = core.act([click(surface, state), {"op": "snapshot", "budget": 1200}])
    assert "error" not in out, out
    read = out["data"]["then"]
    assert read["kind"] == "snapshot"
    assert read["data"]["budget"]["requested"] == 1200
    assert read["revision"] == state.revision == out["revision"]
    assert len(calls) == 1
    assert dumps["count"] == 2  # an immediate post-dispatch AX page is still inside the settling window
    ref = read["data"]["other_controls"][0]["ref"]
    assert "error" not in core.act({"op": "click", "ref": ref})


@pytest.mark.parametrize("same_tick", [False, True])
def test_ax_trailing_snapshot_reuses_only_settled_same_batch_dump(ax_batch, monkeypatch, same_tick):
    core, adapter, surface, state, dumps, calls = ax_batch
    original_extract = core._extract
    if same_tick:
        # A coarse monotonic clock can return one value throughout a fast batch.
        monkeypatch.setattr("time.monotonic", lambda: 100.0)

    def settled_extract(target, **kwargs):
        page = original_extract(target, **kwargs)
        # Model a native dump that completed after the settling interval without a wall-clock sleep.
        target.last_dispatch_at = target.extracted_at - 10
        return page

    monkeypatch.setattr(core, "_extract", settled_extract)
    out = core.act([click(surface, state), {"op": "snapshot"}])
    assert out["data"]["then"]["kind"] == "snapshot"
    assert len(calls) == 1
    assert dumps["count"] == 1
    # A standalone snapshot must still walk for asynchronous native changes.
    core.snapshot(surface)
    assert dumps["count"] == 2


@pytest.mark.parametrize("wait", [None, {"op": "wait", "ms": 0}])
def test_ax_read_only_or_wait_batch_never_reuses_previous_call_page(ax_batch, wait):
    core, adapter, surface, state, dumps, calls = ax_batch
    core.snapshot(surface)
    dumps["count"] = 0
    actions = [wait] if wait else []
    out = core.act([*actions, {"op": "snapshot", "surface": surface}])
    assert out["data"]["then"]["kind"] == "snapshot"
    assert dumps["count"] == 1
    assert calls == []


@pytest.mark.parametrize("read", [
    {"op": "snapshot", "budget": True},
    {"op": "snapshot", "budget": -1},
    {"op": "snapshot", "text": "Open"},
    {"op": "find", "text": " "},
    {"op": "find", "text": "Open", "k": 2},
    {"op": "screenshot", "max_side": False},
    {"op": "screenshot", "max_side": 0},
    {"op": "screenshot", "max_side": 8193},
    {"op": "screenshot", "ref": 1},
    {"op": "ocr", "extra": True},
    {"op": "ocr", "surface": []},
])
def test_ax_invalid_read_rejected_before_action(ax_batch, read):
    core, adapter, surface, state, dumps, calls = ax_batch
    out = core.act([click(surface, state), read])
    assert out["error"]["code"] == "invalid_argument", out
    assert calls == []
    assert dumps["count"] == 0


@pytest.mark.parametrize("reads", [[{"op": "snapshot"}, {"op": "wait", "ms": 0}], [{"op": "find", "text": "Open"}, {"op": "snapshot"}]])
def test_ax_read_order_rejected_before_action(ax_batch, reads):
    core, adapter, surface, state, dumps, calls = ax_batch
    out = core.act([click(surface, state), *reads])
    assert out["error"]["code"] == "invalid_argument"
    assert calls == []


def test_ax_find_matches_public_find_text(ax_batch):
    core, adapter, surface, state, dumps, calls = ax_batch
    out = core.act([click(surface, state), {"op": "find", "query": "Open"}])
    public = core.find_text(text="Open", surface=surface)
    assert out["data"]["then"]["kind"] == "find"
    assert out["data"]["then"]["data"] == public["data"]
    assert out["data"]["then"]["data"]["matches"]
    assert "next_call" in out["data"]["then"]["data"]
    assert len(calls) == 1


@pytest.mark.parametrize("op,method", [("snapshot", "snapshot"), ("find", "find_text"), ("screenshot", "screenshot_image"), ("ocr", "ocr")])
def test_ax_read_failure_does_not_fail_or_replay_action(ax_batch, monkeypatch, op, method):
    core, adapter, surface, state, dumps, calls = ax_batch
    def fail(*args, **kwargs):
        raise AdapterError("unavailable", "read failed")
    monkeypatch.setattr(core, method, fail)
    read = {"op": op, **({"text": "Open"} if op == "find" else {})}
    out = core.act([click(surface, state), read])
    assert "error" not in out, out
    assert out["data"]["status"] == "completed"
    assert out["data"]["then"]["error"]["code"] == "unavailable"
    assert len(calls) == 1


def test_ax_failed_action_skips_read(ax_batch, monkeypatch):
    core, adapter, surface, state, dumps, calls = ax_batch
    def fail(*args, **kwargs):
        raise AdapterError("action_failed", "dispatch failed")
    monkeypatch.setattr(adapter, "dispatch", fail)
    monkeypatch.setattr(core, "snapshot", lambda **kwargs: pytest.fail("stopped batch must skip read"))
    out = core.act([click(surface, state), {"op": "snapshot"}])
    assert out["data"]["status"] == "stopped"
    assert out["data"]["then"] == {"skipped": "batch stopped"}


@pytest.mark.parametrize("explicit", [True, False])
def test_ax_read_surface_precedence_preserves_opened_evidence(ax_batch, monkeypatch, explicit):
    core, adapter, surface, state, dumps, calls = ax_batch
    new_surface = adapter.open_target("app", "Other")
    core._sync_surfaces()
    opened = [{"surface": new_surface, "title": "New", "active": True}]
    monkeypatch.setattr(core, "windows_opened_since", lambda *args, **kwargs: opened)
    seen = []
    def snapshot(**kwargs):
        seen.append(kwargs["surface"])
        return {"kind": "snapshot", "surface": kwargs["surface"], "revision": 9, "data": {}}
    monkeypatch.setattr(core, "snapshot", snapshot)
    out = core.act([click(surface, state), {"op": "snapshot", **({"surface": surface} if explicit else {})}])
    assert seen == [surface if explicit else new_surface]
    assert out["data"]["windows_opened"] == opened
    assert out["surface"] == seen[0]


def test_ax_trailing_screenshot_ref_routes_before_opened_window(ax_batch, monkeypatch):
    core, adapter, surface, state, dumps, calls = ax_batch
    ref = click(surface, state)["ref"]
    monkeypatch.setattr(core, "windows_opened_since", lambda *args, **kwargs: [{"surface": "ax-new", "title": "New", "active": True}])
    seen = []
    def screenshot(sid, target, max_side):
        seen.append((sid, target, max_side))
        return ({"kind": "screenshot", "surface": sid, "revision": state.revision, "data": {}}, b"png", "image/png")
    monkeypatch.setattr(core, "screenshot_image", screenshot)
    out = core.act([click(surface, state), {"op": "screenshot", "ref": ref, "max_side": 800}])
    assert seen == [(surface, ref, 800)]
    assert out["_then_image_payload"] == {"data": b"png", "mime_type": "image/png"}
    assert len(calls) == 1


def test_ax_mismatched_read_ref_surface_rejected_before_dispatch(ax_batch):
    core, adapter, surface, state, dumps, calls = ax_batch
    other = adapter.open_target("app", "Other")
    core._sync_surfaces()
    ref = click(surface, state)["ref"]
    out = core.act([click(surface, state), {"op": "ocr", "surface": other, "ref": ref}])
    assert out["error"]["code"] == "invalid_argument", out
    assert calls == []


def test_ax_wait_after_action_requires_new_trailing_dump(ax_batch, monkeypatch):
    core, adapter, surface, state, dumps, calls = ax_batch
    original_extract = core._extract
    def settled_extract(target, **kwargs):
        page = original_extract(target, **kwargs)
        target.last_dispatch_at = target.extracted_at - 10
        return page
    monkeypatch.setattr(core, "_extract", settled_extract)
    out = core.act([click(surface, state), {"op": "wait", "ms": 0}, {"op": "snapshot"}])
    assert out["data"]["then"]["kind"] == "snapshot"
    assert dumps["count"] == 2
    assert len(calls) == 1


def test_ax_failing_final_dump_and_read_are_separate_from_action(ax_batch):
    core, adapter, surface, state, dumps, calls = ax_batch
    def fail_dump(**kwargs):
        dumps["count"] += 1
        raise AdapterError("unavailable", "tree unavailable")
    adapter.dumper = fail_dump
    out = core.act([click(surface, state), {"op": "snapshot"}])
    assert "error" not in out, out
    assert out["data"]["status"] == "completed"
    assert out["data"]["then"]["error"]["code"] == "unavailable"
    assert len(calls) == 1
    assert dumps["count"] == 2


def test_batch_read_adapter_respects_explicit_surface_and_platform():
    from tests.test_platform_routing import mixed_core, open_both
    core, web, desktop, opened = mixed_core()
    try:
        open_both(core)
        surface = next(sid for sid, state in core.states.items() if state.adapter == "ax")
        ref = f"{surface}:r{core.states[surface].revision}:ax1"
        assert core._batch_read_adapter([{"op": "click", "surface": "web-1", "ref": ref}]) == "web"
        assert core._batch_read_adapter([{"op": "key", "chord": "CMD+S"}], platform="desktop") == "ax"
    finally:
        core.close()


def test_implicit_ax_read_ignores_new_web_window():
    from tests.test_platform_routing import mixed_core, open_both
    core, web, desktop, opened = mixed_core()
    try:
        open_both(core)
        surface = next(sid for sid, state in core.states.items() if state.adapter == "ax")
        core.windows_opened_since = lambda *args, **kwargs: [{"surface": "web-1", "title": "Web", "active": True}]
        state = core.states[surface]
        out = core.act([click(surface, state), {"op": "snapshot"}])
        assert "error" not in out, out
        assert out["data"]["then"]["surface"] == surface
        assert out["data"]["windows_opened"][0]["surface"] == "web-1"
        assert web.actions == []
    finally:
        core.close()


@pytest.mark.parametrize("op", ["ocr", "screenshot"])
@pytest.mark.parametrize("stale", [True, False])
def test_bad_crop_ref_stops_batch_before_dispatch(ax_batch, op, stale):
    core, adapter, surface, state, dumps, calls = ax_batch
    ref = f"{surface}:r{state.revision + 1}:ax1" if stale else f"{surface}:r{state.revision}:bogus"
    out = core.act([click(surface, state), {"op": op, "ref": ref}])
    assert out["error"]["code"] == "stale_ref"
    assert out["error"]["recovery"]["dispatched"] is False
    assert not calls and not dumps["count"]


@pytest.mark.parametrize("op", ["snapshot", "find", "screenshot", "ocr"])
def test_read_only_desktop_batch_honors_platform_over_active_web(op, monkeypatch):
    from tests.test_platform_routing import mixed_core, open_both

    core, web, desktop, opened = mixed_core()
    try:
        open_both(core)
        surface = next(sid for sid, state in core.states.items() if state.adapter == "ax")
        original = desktop.list_surfaces
        monkeypatch.setattr(desktop, "list_surfaces", lambda: [dict(info, active=False) for info in original()])
        core._recent_surface = "web-1"
        method = {"screenshot": "screenshot_image", "find": "find_text"}.get(op, op)
        def read(surface, *args, **kwargs):
            return {"surface": surface, "revision": 1, "kind": op, "data": {}}
        monkeypatch.setattr(core, method, read)
        step = {"op": op, **({"text": "Open"} if op == "find" else {})}
        out = core.act([step], platform="desktop")
        assert out["data"]["then"]["surface"] == surface
        assert web.actions == []
    finally:
        core.close()


@pytest.mark.parametrize(("blocker", "hint"), [
    ("a modal or overlay in the same window; next: inspect", "overlay"),
    ("application modal window 'Save'; next: inspect", "modal dialog"),
    ("application window 'Document'; next: inspect", "application's windows"),
    ("Other window 'Do not use as a call'; next: inspect", "which window"),
])
@pytest.mark.parametrize("pre_dispatch", [False, True])
def test_ax_occlusion_suggests_only_observation(ax_batch, monkeypatch, blocker, hint, pre_dispatch):
    core, adapter, surface, state, _, _ = ax_batch
    adapter._active_walk = ""
    attempts = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise AdapterError("invalid_bounds", "the referenced element is covered by " + blocker,
                           pre_dispatch=pre_dispatch)

    monkeypatch.setattr(adapter, "_run_action", refuse)
    result = core.act([click(surface, state), {"op": "key", "chord": "RETURN"}])
    assert len(attempts) == 1
    assert result["data"]["status"] == "stopped"
    recovery = result["data"]["steps"][0]["error"]["recovery"]
    assert recovery["dispatched"] == (False if pre_dispatch else "unknown")
    assert hint in recovery["action"]
    assert recovery["next_call"] == {"tool": "snapshot", "arguments": {"surface": surface}}


def test_ax_row_selection_fallback_preserves_occlusion_recovery(ax_batch, monkeypatch):
    core, adapter, surface, state, _, _ = ax_batch
    adapter._active_walk = ""
    attempts = []

    def refuse(app, action, *args):
        attempts.append(action["op"])
        if action["op"] == "click":
            raise AdapterError("not_actionable", "the row label has no AXPress")
        raise AdapterError("invalid_bounds", "the referenced element is covered by "
                           "a modal or overlay in the same window; next: inspect", pre_dispatch=True)

    monkeypatch.setattr(adapter, "_run_action", refuse)
    monkeypatch.setattr(adapter, "_row_backing_element", lambda *_: state.page.elements[-1])
    result = core.act([click(surface, state), {"op": "key", "chord": "RETURN"}])
    assert attempts == ["click", "select"]
    recovery = result["data"]["steps"][0]["error"]["recovery"]
    assert recovery["dispatched"] is False
    assert recovery["next_call"] == {"tool": "snapshot", "arguments": {"surface": surface}}


@pytest.mark.parametrize("backend", ["ax", "uia"])
def test_too_small_snapshot_budget_is_rejected_before_write(backend):
    if backend == "ax":
        core, _, surface, state, _, calls = _cached_ax_core()
        action = click(surface, state)
    else:
        core, adapter = _uia_batch_core()
        calls = adapter.dispatched
        surface = "uia-1"
        state = core._state(surface)
        action = {"op": "click", "ref": ref_for_element(state, state.page.elements[0])}
    try:
        standalone = core.snapshot(surface, budget=79)
        assert standalone["error"]["code"] == "invalid_argument"
        out = core.act([action, {"op": "snapshot", "budget": 79}])
        assert calls == []
        assert out["error"]["detail"] == standalone["error"]["detail"]
        assert out["error"]["recovery"]["dispatched"] is False
        accepted = core.act([action, {"op": "snapshot", "budget": 80}])
        assert accepted["data"]["then"]["data"]["budget"]["requested"] == 80
        assert len(calls) == 1
    finally:
        core.close()


@pytest.mark.parametrize("text", ["", "one", "one\r\ntwo", "one\r\ntwo\r\n"])
@pytest.mark.parametrize("batch", [False, True])
def test_uia_document_evidence_survives_compaction(text, batch):
    core, adapter = _uia_batch_core()
    adapter.capabilities = dict(adapter.capabilities, read_text=True)
    evidence = {"text": text, "line_count": len(text.splitlines()), "ends_with_newline": text.endswith("\n")}
    adapter.dispatch = lambda *args: {"method": "UIA text read", **evidence}
    try:
        state = core._state("uia-1")
        action = {"op": "read_text", "ref": ref_for_element(state, state.page.elements[1])}
        data = core.act([action] if batch else action, detail="compact")["data"]
        receipt = data["steps"][0] if batch else data
        assert {k: receipt.get(k) for k in evidence} == evidence
    finally:
        core.close()


def test_uia_batch_preserves_negative_selection_evidence_in_result_line():
    from grounder_tool.server.uia_text_blocks import compact_uia_text_blocks

    core, adapter = _uia_batch_core()
    adapter.capabilities = dict(adapter.capabilities, select=True)
    adapter.dispatch = lambda *args: {"method": "UIA", "verified": False, "selected": False}
    try:
        state = core._state("uia-1")
        action = {"op": "select", "ref": ref_for_element(state, state.page.elements[0])}
        result = core.act([action], detail="compact")
        step = result["data"]["steps"][0]
        assert step["selected"] is False and step["verified"] is False
        _, block = compact_uia_text_blocks(result)
        assert block.startswith("result: unverified")
    finally:
        core.close()


def test_ax_trailing_snapshot_checks_mutations_after_resolving_its_surface(ax_batch, monkeypatch):
    core, _, surface, state, dumps, calls = ax_batch
    original_resolve = core._resolve_surface
    original_extract = core._extract
    changed = False

    def settled_extract(target, **kwargs):
        page = original_extract(target, **kwargs)
        target.last_dispatch_at = target.extracted_at - 10
        return page

    def resolve(*args, **kwargs):
        nonlocal changed
        result = original_resolve(*args, **kwargs)
        if not changed and calls and dumps["count"] and kwargs.get("read_only"):
            changed = True
            result.mutations += 1
        return result

    monkeypatch.setattr(core, "_extract", settled_extract)
    monkeypatch.setattr(core, "_resolve_surface", resolve)
    out = core.act([click(surface, state), {"op": "snapshot"}])
    assert changed
    assert out["data"]["then"]["kind"] == "snapshot"
    assert dumps["count"] == 2
    assert state.extracted_at_mutation == state.mutations
    assert len(calls) == 1


@pytest.mark.parametrize("actions,generation,error", [
    ([], 11, None),
    ([{"type": "WAIT"}], 11, None),
    ([{"op": "click"}], 9, None),
    ([{"op": "click"}], 10, None),
    ([{"op": "click"}], 11, {"code": "unavailable"}),
])
def test_batch_snapshot_requires_successful_observation_after_start(ax_batch, actions, generation, error):
    from grounder_tool.server.desktop_batch_reads import BatchSnapshot

    _, _, _, state, _, _ = ax_batch
    state.extracted_at_mutation = state.mutations
    state.ax_walk_generation = generation
    assert BatchSnapshot.capture(state, state.page, 10, actions, error) is None


@pytest.mark.parametrize("event", ["committed", "uncommitted", "direct", "failed", "recommit", "cache_hit"])
def test_intervening_ax_walk_invalidates_batch_reuse_even_on_one_clock_tick(ax_batch, monkeypatch, event):
    from grounder_tool.server.refs import commit_page

    core, adapter, surface, state, dumps, calls = ax_batch
    other = adapter.open_target("app", "Other")
    core._sync_surfaces()
    dumps["count"] = 0
    monkeypatch.setattr("time.monotonic", lambda: 100.0)

    def discover(*args, **kwargs):
        state.last_dispatch_at = state.extracted_at - 10
        if event == "direct":
            adapter.snapshot(other)
        elif event == "failed":
            def unavailable(**kwargs):
                raise AdapterError("unavailable", "no tree")

            with monkeypatch.context() as patch:
                patch.setattr(adapter, "dumper", unavailable)
                with pytest.raises(AdapterError, match="no tree"):
                    adapter.snapshot(other)
        elif event == "recommit":
            commit_page(state, state.page)
        elif event == "cache_hit":
            assert core._extract(state) is state.page
        else:
            core._extract(core.states[other], allow_cache=False, commit=event == "committed")
        return []

    monkeypatch.setattr(core, "windows_opened_since", discover)
    result = core.act([click(surface, state), {"op": "snapshot"}])
    assert result["data"]["then"]["surface"] == surface
    assert len(calls) == 1
    expected = {"failed": 2, "recommit": 2, "cache_hit": 1}
    assert dumps["count"] == expected.get(event, 3)
    assert state.ax_walk_generation == adapter.walk_generation
    assert state.ax_walk_generation > core.states[other].ax_walk_generation


@pytest.mark.parametrize("change", ["unchanged", "state", "page", "revision", "mutations", "extraction", "invalidated"])
def test_window_discovery_rechecks_snapshot_evidence_before_reuse(ax_batch, monkeypatch, change):
    from copy import copy

    core, _, surface, state, dumps, calls = ax_batch
    original = core.windows_opened_since

    def refresh(*args, **kwargs):
        opened = original(*args, **kwargs)
        state.last_dispatch_at = state.extracted_at - 10
        if change == "state":
            core.states[surface] = copy(state)
        elif change == "page":
            state.page = copy(state.page)
        elif change == "revision":
            state.revision += 1
        elif change == "mutations":
            state.mutations += 1
            state.extracted_at_mutation = state.mutations
        elif change == "extraction":
            state.extracted_at += 1
        elif change == "invalidated":
            state.extracted_at_mutation = -1
        return opened

    with monkeypatch.context() as patch:
        patch.setattr(core, "windows_opened_since", refresh)
        result = core.act([click(surface, state), {"op": "snapshot"}])
    read = result["data"]["then"]
    assert read["kind"] == "snapshot"
    assert read["revision"] == core.states[surface].revision
    assert dumps["count"] == (1 if change == "unchanged" else 2)
    assert len(calls) == 1
    ref = read["data"]["other_controls"][0]["ref"]
    assert "error" not in core.act({"op": "click", "ref": ref})
    assert len(calls) == 2


@pytest.mark.parametrize("foreground", [("uia-1",), (), ("uia-2",), ("uia-2", "uia-3")])
def test_trailing_read_only_follows_an_unambiguous_active_arrival(foreground):
    from tests.test_server_action_batch import base_elements, make_page

    core, adapter = _uia_batch_core()
    adapter._surfaces = {"uia-1": {"pid": 42}}
    adapter.list_surfaces = lambda: [
        {"id": sid, "kind": "desktop.window", "title": sid, "pid": 42,
         "active": sid in (foreground if adapter.dispatched else ("uia-1",))}
        for sid in adapter.pages
    ]

    def open_windows(*_args):
        adapter.pages.update({"uia-2": make_page(base_elements()), "uia-3": make_page(base_elements())})

    adapter.effect = open_windows
    try:
        state = core.states["uia-1"]
        action = {"op": "click", "ref": ref_for_element(state, state.page.elements[0])}
        data = core.act([action, {"op": "snapshot"}])["data"]
        assert [item["surface"] for item in data["windows_opened"]] == ["uia-2", "uia-3"]
        assert data["then"]["surface"] == ("uia-2" if foreground == ("uia-2",) else "uia-1")
        assert [call["surface"] for call in adapter.dispatched] == ["uia-1"]
    finally:
        core.close()


def test_ax_occlusion_recovery_is_callable_in_default_mcp_profile(ax_batch, monkeypatch):
    core, adapter, surface, state, _, _ = ax_batch
    adapter._active_walk = ""
    attempts = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise AdapterError("invalid_bounds", "the referenced element is covered by application window 'Other'")

    monkeypatch.setattr(adapter, "_run_action", refuse)
    server, pool = build_mcp(core)

    async def exercise():
        async with create_connected_server_and_client_session(server) as session:
            response = await session.call_tool("act", {"actions": [click(surface, state)]})
            step = json.loads(response.content[0].text)["data"]["steps"][0]
            assert step["error"]["code"] == "invalid_bounds"
            call = step["error"]["recovery"]["next_call"]
            tools = {t.name: t for t in (await session.list_tools()).tools}
            validate(call["arguments"], tools[call["tool"]].inputSchema)
            observed = await session.call_tool(call["tool"], call["arguments"])
            assert not observed.isError
            receipt = json.loads(observed.content[0].text)
            assert receipt["kind"] == "snapshot" and receipt["surface"] == surface
            assert len(attempts) == 1

    try:
        asyncio.run(exercise())
    finally:
        pool.shutdown()
