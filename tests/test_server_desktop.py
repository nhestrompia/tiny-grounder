from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from types import SimpleNamespace

from grounder.extract.ax import AXDUMP, AxdumpError, page_from_dump
from grounder.extract.ax_process import AXHelper
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server import compat_v1

FIXTURES = Path(__file__).parent / "fixtures" / "ax"


def fixture_page(name: str = "table_headers.json"):
    raw = json.loads((FIXTURES / name).read_text())
    return page_from_dump(raw, f"ax-{name}", "fixture")


def test_ax_act_schema_does_not_advertise_windows_rename():
    import asyncio

    from grounder_tool.server.mcp_app import ACTION_OPERATIONS, build_mcp

    adapter = AXAdapter(dumper=lambda **_kwargs: fixture_page())
    core = GrounderCore(adapter)
    mcp, pool = build_mcp(core, profile="full")
    try:
        tool = next(item for item in asyncio.run(mcp.list_tools()) if item.name == "act")
        advertised = tool.inputSchema["properties"]["action"]["properties"]["op"]["enum"]
        expected = [op for op in ACTION_OPERATIONS if adapter.capabilities.get(op)]
        assert advertised == expected
        assert "rename" not in advertised
    finally:
        pool.shutdown()
        core.close()


def test_ax_rows_use_action_label_when_cell_text_is_empty():
    raw = {
        "title": "Calendar", "viewport": [800, 600], "doc_size": [800, 600],
        "elements": [{"id": 0, "role": "text", "text": "Team review. Starts Monday", "box": [0, 0, 1, 1], "abs_box": [0, 0, 1, 1], "in_viewport": True}],
        "collections": [{
            "id": "c1", "kind": "list", "label": "Monday", "columns": [{"id": "monday", "label": "Monday"}],
            "rows": [{"key": "r1", "cells": [{"column": "monday", "text": ""}], "actions": [0]}],
            "coverage": {"seen": 1, "complete": True},
        }],
    }
    page = page_from_dump(raw, "ax-calendar", "calendar")
    assert page.collections[0].rows[0].cells[0].text == "Team review. Starts Monday"


def test_ax_adapter_opens_app_and_core_extracts_shared_records():
    opened_apps = []
    page = fixture_page()

    def fake_open(app: str) -> None:
        opened_apps.append(app)

    def fake_dump(*, app: str):
        assert app == "Finder"
        return page

    adapter = AXAdapter(opener=fake_open, dumper=fake_dump, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = compat_v1.open_target(core, {"app": "Finder"})
    assert "error" not in opened, opened
    assert opened_apps == ["Finder"]
    assert opened["data"]["destination"]["title"] == page.title
    assert opened["data"]["surface"]["kind"] == "desktop.window"
    query = core.query(opened["surface"], page.collections[0].id, columns=["name", "size"], where=[("size", "gt", 1)])
    assert "error" not in query, query
    assert query["data"]["rows"] == [["alpha.txt", {"value": 2, "unit": "MB"}], ["beta.txt", {"value": 4, "unit": "MB"}]]
    core.close()


def test_desktop_snapshot_attaches_to_frontmost_app_when_no_surface_exists():
    page = fixture_page()

    class Helper:
        def run(self, target, binary=AXDUMP, timeout=30.0):
            assert target == ["--frontmost", "--activate-only"]
            return {"name": "Finder", "pid": 4321, "frontmost": True}

        def close(self):
            pass

    def fake_dump(**kwargs):
        assert kwargs == {"pid": 4321}
        return page

    adapter = AXAdapter(dumper=fake_dump, open_timeout=0.1)
    adapter._helper = Helper()
    core = GrounderCore(adapter)

    snap = core.snapshot()

    assert "error" not in snap, snap
    assert snap["surface"].startswith("ax-finder")
    assert snap["data"]["surface"]["title"] == page.title
    core.close()


def test_ax_adapter_dispatches_native_action_with_expected_identity():
    calls = []

    def fake_action(**kwargs):
        calls.append(kwargs)
        return {"ok": True, "method": "AXPress"}

    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=lambda *, app: fixture_page(),
        action_runner=fake_action,
        open_timeout=0.1,
    )
    surface = adapter.open_target("app", "Finder")
    adapter.snapshot(surface)
    outcome = adapter.act(surface, {"op": "click"}, "ax1")
    assert outcome["method"] == "AXPress"
    assert calls[0]["app"] == "Finder"
    assert calls[0]["node_id"] == "ax1"
    assert calls[0]["expected"] == {
        "tag": "AXButton",
        "label": "Open",
        "bounds": [80.0, 90.0, 400.0, 24.0],
    }


def test_ax_adapter_refuses_risky_labels_and_undeclared_cross_app_actions():
    calls = []
    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=lambda *, app: fixture_page(),
        action_runner=lambda **kwargs: calls.append(kwargs) or {"ok": True},
        open_timeout=0.1,
    )
    surface = adapter.open_target("app", "Finder")
    adapter.snapshot(surface)

    risky = json.loads((FIXTURES / "table_headers.json").read_text())
    risky["elements"][1]["text"] = "Delete account"
    risky_page = page_from_dump(risky, "ax-risky", "fixture")
    adapter.dumper = lambda *, app: risky_page
    adapter.snapshot(surface)
    with pytest.raises(AdapterError) as err:
        adapter.act(surface, {"op": "click"}, "ax1")
    assert err.value.code == "risky_action"

    with pytest.raises(AdapterError) as err:
        adapter.act(surface, {"op": "focus", "target_app": "OtherApp"})
    assert err.value.code == "cross_app_refused"
    adapter.act(surface, {"op": "focus", "target_app": "OtherApp", "allow_cross_app": True})
    assert calls[-1]["app"] == "OtherApp"


def test_ax_crop_bounds_are_screen_coordinates_from_the_fresh_ref():
    adapter = AXAdapter(opener=lambda app: None, dumper=lambda *, app: fixture_page(), open_timeout=0.1)
    surface = adapter.open_target("app", "Finder")
    assert adapter.crop_bounds(surface, "ax1") == [80.0, 90.0, 400.0, 24.0]


def test_ax_created_document_is_unregistered_after_successful_discard():
    def delete_fixture_page():
        raw = json.loads((FIXTURES / "table_headers.json").read_text())
        raw["elements"][1]["text"] = "Delete"
        return page_from_dump(raw, "ax-delete-fixture", "fixture")

    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=lambda **kwargs: delete_fixture_page(),
        action_runner=lambda **kwargs: {"ok": True, "method": "AXPress"},
        open_timeout=0.1,
    )
    surface = adapter.open_target("window", "Finder::Untitled")
    adapter.snapshot(surface)
    adapter.register_created_document("Finder", "Untitled")
    assert adapter.created_documents.owns("Finder", "Untitled")

    adapter.act(surface, {"op": "click", "discard_created_document": True}, "ax1")

    assert not adapter.created_documents.owns("Finder", "Untitled")


def test_uia_adapter_is_windows_only_but_fails_closed_elsewhere():
    from grounder_tool.server.uia import UIAutomationAdapter

    with pytest.raises(AdapterError) as err:
        UIAutomationAdapter()
    assert err.value.code == "unsupported"


def test_ax_window_target_is_registered_and_propagated_to_snapshot_and_action():
    dumps = []
    actions = []

    def fake_dump(**kwargs):
        dumps.append(kwargs)
        return fixture_page()

    def fake_action(**kwargs):
        actions.append(kwargs)
        return {"ok": True, "method": "AXRaise window"}

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, action_runner=fake_action, open_timeout=0.1)
    surface = adapter.open_target("window", "Finder::scratch")
    assert surface == "ax-finder-scratch"
    adapter.snapshot(surface)
    adapter.act(surface, {"op": "focus"}, None)
    assert all(kwargs.get("window_title") == "scratch" for kwargs in dumps)
    assert all(kwargs.get("window_title") == "scratch" for kwargs in actions)


def test_core_reports_window_closing_action_as_terminal_success():
    closed = False

    def fake_dump(**kwargs):
        if closed:
            raise AdapterError("unavailable", "the target window closed")
        return fixture_page()

    def fake_action(**kwargs):
        nonlocal closed
        closed = True
        return {"ok": True, "method": "AXPick menu"}

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, action_runner=fake_action, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = compat_v1.open_target(core, {"app": "Finder"})
    assert "error" not in opened, opened
    surface = opened["surface"]
    revision = opened["revision"]
    acted = compat_v1.act_action(core, surface, revision, {"menu": {"path": ["File", "Close Window"]}})
    assert "error" not in acted, acted
    assert acted["data"]["dispatched"] is True
    assert acted["data"]["surface_closed"] is True
    assert acted["data"]["record_diff"]["changed"] is True
    assert acted["data"]["record_diff"]["counts"]["elements_removed"] > 0


def test_core_reports_targeted_window_closing_click_as_terminal_success():
    closed = False

    def fake_dump(**kwargs):
        if closed:
            raise AdapterError("unavailable", "the target window closed")
        return fixture_page()

    def fake_action(**kwargs):
        nonlocal closed
        closed = True
        return {"ok": True, "method": "AXPress"}

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, action_runner=fake_action, open_timeout=0.1)
    core = GrounderCore(adapter)
    opened = compat_v1.open_target(core, {"app": "Finder"})
    assert "error" not in opened, opened
    surface = opened["surface"]
    revision = opened["revision"]
    acted = compat_v1.act_action(core, surface, revision, {"click": {"ref": f"{surface}:r{revision}:ax1"}})
    assert "error" not in acted, acted
    assert acted["data"]["surface_closed"] is True
    assert acted["data"]["readback"] == {}


def test_ax_window_surface_ids_survive_slug_collisions():
    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=lambda **kwargs: fixture_page(),
        action_runner=lambda **kwargs: {"ok": True, "method": "AXRaise window"},
        open_timeout=0.1,
    )
    first = adapter.open_target("window", "My App::scratch")
    second = adapter.open_target("window", "My-App::scratch")
    assert first != second
    assert {info["id"] for info in adapter.surfaces()} == {first, second}


def _cached_ax_core(action_result=None):
    dumps = {"count": 0}
    calls = []

    def fake_dump(**kwargs):
        dumps["count"] += 1
        return fixture_page()

    def fake_action(**kwargs):
        calls.append(kwargs)
        return dict(action_result or {"ok": True, "method": "AXPress", "window_changed": False, "cache_hit": True})

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, action_runner=fake_action, open_timeout=0.1)
    surface = adapter.open_target("app", "Finder")
    adapter.snapshot(surface)
    adapter._surfaces[surface]["cache_walk"] = "walk-test"
    adapter._active_walk = "walk-test"
    core = GrounderCore(adapter)
    core._sync_surfaces()
    # Seed the core with exactly the adapter snapshot without spending another extraction.
    state = core.states[surface]
    page = adapter._last_pages[surface]
    from grounder_tool.server.refs import commit_page
    commit_page(state, page)
    return core, adapter, surface, state, dumps, calls


def test_current_revision_cached_ax_action_skips_pre_dispatch_extraction():
    core, adapter, surface, state, dumps, calls = _cached_ax_core()
    dumps["count"] = 0
    revision = state.revision

    acted = core.act({"op": "click", "ref": f"{surface}:r{revision}:ax1"})

    assert "error" not in acted, acted
    # Only the post-action extraction remains; the cached-element action path replaces the pre-dispatch dump.
    assert dumps["count"] == 1
    assert calls[0]["cache_walk"] == "walk-test"
    core.close()


def test_ax_action_without_cache_generation_keeps_conservative_pre_dispatch_extraction():
    core, adapter, surface, state, dumps, calls = _cached_ax_core()
    adapter._surfaces[surface].pop("cache_walk", None)
    dumps["count"] = 0
    revision = state.revision

    acted = core.act({"op": "click", "ref": f"{surface}:r{revision}:ax1"})

    assert "error" not in acted, acted
    assert dumps["count"] == 2
    assert "cache_walk" not in calls[0]
    core.close()


def test_ax_batch_defers_unchanged_window_extracts_and_commits_one_final_dump():
    core, adapter, surface, state, dumps, calls = _cached_ax_core()
    dumps["count"] = 0
    revision = state.revision
    ref = f"{surface}:r{revision}:ax1"

    out = core.act([{"op": "click", "ref": ref}, {"op": "click", "ref": ref}])

    assert "error" not in out, out
    assert out["data"]["status"] == "completed"
    assert dumps["count"] == 1
    assert len(calls) == 2
    assert all(call["cache_walk"] == "walk-test" for call in calls)
    core.close()


def test_ax_batch_extracts_at_step_when_native_window_changes():
    core, adapter, surface, state, dumps, calls = _cached_ax_core(
        {"ok": True, "method": "AXPress", "window_changed": True, "cache_hit": True}
    )
    dumps["count"] = 0
    revision = state.revision
    ref = f"{surface}:r{revision}:ax1"

    # The fake dumper cannot emit helper cache metadata on its post-action extraction, so keep the
    # cache availability probe pinned to model the real persistent-helper generation rotation.
    adapter.cached_action_available = lambda _surface, _node: True
    out = core.act([{"op": "click", "ref": ref}, {"op": "click", "ref": ref}])

    assert "error" not in out, out
    # Pre-dispatch extraction is cached, but every changing step still extracts immediately after dispatch.
    assert dumps["count"] == 2
    core.close()


@pytest.mark.skipif(sys.platform != "darwin", reason="the default AX action path requires macOS")
def test_default_ax_adapter_persistent_helper_threads_walk_token_into_action(tmp_path):
    import stat
    import sys

    raw = {
        "viewport": [800, 600], "doc_size": [800, 600], "title": "Fixture", "app": "Fixture",
        "origin": [0, 0], "collections": [],
        "elements": [{
            "id": 0, "role": "button", "text": "Open", "context": "Fixture", "tag": "AXButton",
            "box": [0.1, 0.1, 0.5, 0.04], "abs_box": [80.0, 60.0, 400.0, 24.0],
            "in_viewport": True, "enabled": True,
        }],
    }
    # Keep the script self-contained because it executes as the axdump binary.
    script = '''#!{python}
import json, sys
raw = {raw!r}
if "--stdio" in sys.argv:
    print(json.dumps({{"protocol": 1}}), flush=True)
    generation = 0
    for line in sys.stdin:
        args = json.loads(line)
        if "--act" in args:
            hit = "--cache-walk" in args
            result = {{"ok": True, "action": "press", "method": "AXPress", "window_open": True, "window_changed": False}}
            print(json.dumps({{"ok": True, "result": result, "cache": {{"hit": hit}}}}), flush=True)
        else:
            generation += 1
            print(json.dumps({{"ok": True, "result": raw, "cache": {{"walk": "walk-" + str(generation)}}}}), flush=True)
else:
    print(json.dumps(raw))
'''.format(python=sys.executable, raw=raw)
    fake = tmp_path / "axdump-fake"
    fake.write_text(script)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    adapter = AXAdapter(opener=lambda app: None, axdump_binary=fake, open_timeout=0.1)
    surface = adapter.open_target("app", "Fixture")
    page = adapter.snapshot(surface)
    assert page.elements[0].node_id == "ax0"
    assert adapter._surfaces[surface]["cache_walk"].startswith("walk-")

    outcome = adapter.act(surface, {"op": "click"}, "ax0")

    assert outcome["method"] == "AXPress"
    assert outcome["cache_hit"] is True
    assert outcome["window_changed"] is False
    adapter.close()


def test_ax_batch_mid_failure_after_deferred_step_still_runs_final_extraction():
    core, adapter, surface, state, dumps, calls = _cached_ax_core()
    dumps["count"] = 0
    revision = state.revision
    ref = f"{surface}:r{revision}:ax1"

    original_dispatch = adapter.dispatch

    def failing_second(surface_id, spec, node):
        if len(calls) == 1:
            raise AdapterError("action_failed", "simulated post-dispatch failure")
        return original_dispatch(surface_id, spec, node)

    adapter.dispatch = failing_second  # type: ignore[method-assign]
    out = core.act([{"op": "click", "ref": ref}, {"op": "click", "ref": ref}])

    assert out["data"]["status"] == "stopped"
    # step 1 deferred its extraction, so the batch must still commit one final extraction.
    assert dumps["count"] == 1
    core.close()


def test_ax_multi_surface_walk_eviction_disables_stale_cache():
    core, adapter, surface, state, dumps, calls = _cached_ax_core()
    # A dump for any other surface rotates the helper generation; the recorded walk no longer matches.
    adapter._active_walk = "walk-other-surface"
    dumps["count"] = 0
    revision = state.revision

    acted = core.act({"op": "click", "ref": f"{surface}:r{revision}:ax1"})

    assert "error" not in acted, acted
    # Conservative path: pre-dispatch extraction plus post-action extraction, no cache token passed.
    assert "cache_walk" not in calls[0]
    assert dumps["count"] == 2
    core.close()


def test_ax_batch_structure_mutating_ops_do_not_defer_extraction():
    core, adapter, surface, state, dumps, calls = _cached_ax_core()
    dumps["count"] = 0
    revision = state.revision
    ref = f"{surface}:r{revision}:ax1"

    out = core.act([{"op": "expand", "ref": ref}, {"op": "click", "ref": ref}])

    assert "error" not in out, out
    steps = out["data"]["steps"]
    # expand is structure-mutating: it extracts immediately and reports a real readback.
    assert "readback" in steps[0]
    assert "readback_deferred" not in steps[0]
    # the trailing click on an unchanged window defers: no extraction, no fake readback.
    assert "readback" not in steps[1]  # deferred extraction: readback presence is the verification signal
    assert "readback" not in steps[1]
    # exactly three extractions: the expand step's post-action dump, the second step's conservative
    # pre-dispatch dump (the fake dumper cannot emit a fresh helper generation, unlike the real one)
    # and the batch-end commit.
    assert dumps["count"] == 3
    core.close()


def test_cached_fast_path_pre_dispatch_error_retries_through_conservative_path():
    core, adapter, surface, state, dumps, calls = _cached_ax_core()
    revision = state.revision
    ref = f"{surface}:r{revision}:ax1"
    attempts = []
    original_dispatch = adapter.dispatch

    def fail_first(surface_id, spec, node):
        attempts.append((spec["op"], node))
        if len(attempts) == 1:
            raise AdapterError("stale_ref", "node ax1 is absent from the fresh AX traversal", pre_dispatch=True)
        return original_dispatch(surface_id, spec, node)

    adapter.dispatch = fail_first  # type: ignore[method-assign]
    dumps["count"] = 0

    acted = core.act({"op": "click", "ref": ref})

    assert "error" not in acted, acted
    # Two dispatch attempts: the failed pre-dispatch validation and the retry after refresh.
    assert len(attempts) == 2
    # The retry went through the conservative path: pre-action extraction plus post-action extraction.
    assert dumps["count"] == 2
    core.close()


def test_pre_dispatch_error_without_flag_stays_dispatched_unknown():
    core, adapter, surface, state, dumps, calls = _cached_ax_core()
    revision = state.revision
    ref = f"{surface}:r{revision}:ax1"

    def fail_mid_action(surface_id, spec, node):
        # No pre_dispatch flag: like a web fill that mutates field 0 and then hits a stale ref,
        # the outcome is genuinely unknown and must not be reported as undispatched.
        raise AdapterError("stale_ref", "node ax1 is absent from the fresh AX traversal")

    adapter.dispatch = fail_mid_action  # type: ignore[method-assign]

    acted = core.act({"op": "click", "ref": ref})

    assert "error" in acted
    assert acted["error"]["code"] == "stale_ref"
    assert acted["error"]["recovery"]["dispatched"] == "unknown"
    core.close()


def test_pre_dispatch_error_with_flag_surfaces_dispatched_false():
    core, adapter, surface, state, dumps, calls = _cached_ax_core()
    adapter._surfaces[surface].pop("cache_walk", None)
    adapter._active_walk = ""
    revision = state.revision
    ref = f"{surface}:r{revision}:ax1"

    def fail_before_mutation(surface_id, spec, node):
        raise AdapterError("stale_ref", "node ax1 is absent from the fresh AX traversal", pre_dispatch=True)

    adapter.dispatch = fail_before_mutation  # type: ignore[method-assign]

    acted = core.act({"op": "click", "ref": ref})

    assert "error" in acted
    assert acted["error"]["code"] == "stale_ref"
    assert acted["error"]["recovery"]["dispatched"] is False
    core.close()


def test_ax_adapter_exposes_native_select_option_and_capture_bounds_use_sheet_union():
    from grounder_tool.server.ax import capture_bounds

    adapter = AXAdapter(opener=lambda app: None, dumper=lambda *, app: fixture_page(), open_timeout=0.1)
    assert adapter.capabilities["select_option"] is True
    assert capture_bounds({"bounds": [100, 100, 400, 300], "surface_bounds": [50, 100, 600, 390]}) == [50.0, 100.0, 600.0, 390.0]
    assert capture_bounds({"bounds": [100, 100, 400, 300]}) == [100.0, 100.0, 400.0, 300.0]
    adapter.close()


@pytest.mark.parametrize("adapter_name", ["ax", "uia"])
@pytest.mark.parametrize("desktop_only", [True, False])
def test_desktop_screenshot_profile_by_adapter_and_launch_mode(adapter_name, desktop_only):
    import inspect

    pytest.importorskip("mcp")
    from grounder_tool.server.mcp_app import DESKTOP_SCREENSHOT_DESCRIPTION, SCREENSHOT_DESCRIPTION, build_mcp
    from grounder_tool.server.core import GrounderCore

    description = DESKTOP_SCREENSHOT_DESCRIPTION if desktop_only else SCREENSHOT_DESCRIPTION
    adapter = AXAdapter(opener=lambda app: None, dumper=lambda *, app: fixture_page(), open_timeout=0.1)
    adapter.name = adapter_name
    core = GrounderCore(adapter)
    try:
        mcp, pool = build_mcp(core, screenshot_description=description)
        tool = mcp._tool_manager.get_tool("screenshot")
        max_side = inspect.signature(tool.fn).parameters["max_side"].default

        if adapter_name == "uia":
            assert max_side == 500
            assert tool.description == DESKTOP_SCREENSHOT_DESCRIPTION + " Defaults to 500 px; use OCR for text."
        elif desktop_only:
            # b84ebc2 desktop-only AX behavior: the explicit desktop description bypasses
            # the legacy 640px wrapper and retains the 1024px screenshot function default.
            assert max_side == 1024
            assert tool.description == DESKTOP_SCREENSHOT_DESCRIPTION
        else:
            # b84ebc2 AX-only non-desktop-only behavior remains byte-identical.
            assert max_side == 640
            assert tool.description == DESKTOP_SCREENSHOT_DESCRIPTION + " Keep max_side small: 400-500 px is enough for layout orientation and costs a fraction of full resolution."
        pool.shutdown(wait=False)
    finally:
        core.close()


def test_desktop_only_server_omits_sandboxed_run_tool():
    pytest.importorskip("mcp")
    from grounder_tool.server.mcp_app import build_mcp
    from grounder_tool.server.core import GrounderCore

    core = GrounderCore([AXAdapter(opener=lambda app: None, dumper=lambda *, app: fixture_page(), open_timeout=0.1)])
    mcp, _pool = build_mcp(core)
    names = set(mcp._tool_manager._tools.keys())
    assert "run" not in names
    assert {"act", "snapshot", "find", "read_rows", "done"} <= names
    core.close()
def test_ax_context_menu_capability():
    from grounder_tool.server.ax import AXAdapter
    assert AXAdapter.capabilities["context_menu"] is True


def _receipt_page_raw(*, typed: bool) -> dict:
    return {
        "viewport": [800, 600], "doc_size": [800, 600], "title": "Receipt Fixture", "app": "FixtureApp",
        "origin": [0.0, 0.0], "collections": [],
        "elements": [
            {
                "id": 0, "role": "textbox", "text": "Name", "context": "Receipt Fixture", "tag": "AXTextField",
                "box": [0.1, 0.1, 0.5, 0.04], "abs_box": [80.0, 60.0, 400.0, 24.0],
                "in_viewport": True, "enabled": True, "value": "typed" if typed else "",
                "focused": typed,
            },
            {
                "id": 1, "role": "button", "text": "Run", "context": "Receipt Fixture", "tag": "AXButton",
                "box": [0.1, 0.2, 0.5, 0.04], "abs_box": [80.0, 120.0, 400.0, 24.0],
                "in_viewport": True, "enabled": True, "active_region": True,
            },
        ],
    }


def _mutable_receipt_core():
    dumps = {"count": 0}

    def fake_dump(**kwargs):
        dumps["count"] += 1
        return page_from_dump(_receipt_page_raw(typed=dumps["count"] > 2), "ax-receipt", "fixture")

    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=fake_dump,
        action_runner=lambda **kwargs: {"ok": True, "method": "AXPress", "window_changed": False, "cache_hit": True},
        open_timeout=0.1,
    )
    surface = adapter.open_target("app", "FixtureApp")
    adapter.snapshot(surface)
    adapter._surfaces[surface]["cache_walk"] = "walk-test"
    adapter._active_walk = "walk-test"
    core = GrounderCore(adapter)
    core._sync_surfaces()
    state = core.states[surface]
    from grounder_tool.server.refs import commit_page
    commit_page(state, adapter._last_pages[surface])
    return core, surface, state


def test_desktop_compact_act_receipt_carries_value_focus_changes_and_deduped_handles():
    core, surface, state = _mutable_receipt_core()
    ref = f"{surface}:r{state.revision}:ax0"

    out = core.act({"op": "click", "ref": ref}, detail="compact")

    assert "error" not in out, out
    data = out["data"]
    assert data["readback"] == {"value": "typed"}
    assert data["target_fresh_ref"] == f"{surface}:r{out['revision']}:ax0"
    assert data["focus"]["ref"] == f"{surface}:r{out['revision']}:ax0"
    assert data["focus"]["value"] == "typed"
    change = next(item for item in data["state_changes"] if item.get("label") == "Name")
    assert change["changes"]["value"] == {"after": "typed"}
    form_refs = {item["ref"] for item in data["form"]}
    assert f"{surface}:r{out['revision']}:ax0" in form_refs
    for control in data.get("handles", {}).get("controls", []):
        assert control["ref"] not in form_refs
    assert data["hint"]
    assert "window_changed" not in data  # false is the ordinary case and stays out of the compact receipt
    core.close()


def test_desktop_compact_batch_receipt_is_small_current_and_actionable():
    core, surface, state = _mutable_receipt_core()
    ref = f"{surface}:r{state.revision}:ax0"

    out = core.act([{"op": "click", "ref": ref}, {"op": "key", "chord": "ENTER"}], detail="compact")

    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "completed"
    assert data["steps_completed"] == 2
    assert "steps" not in data
    assert "record_diff" not in data
    assert any(item.get("label") == "Name" for item in data["state_changes"])
    assert data["focus"]["value"] == "typed"
    assert "fresh_refs" not in data
    assert data["hint"]
    assert len(json.dumps(out, separators=(",", ":"))) < 1500
    core.close()


def test_snapshot_default_budget_is_uia_only_and_explicit_budget_wins():
    from grounder.records import Element, Page
    from grounder_tool.server.adapter import DesktopAdapter

    class FakeUIA(DesktopAdapter):
        name = "uia"
        capabilities = {"extract": True, "click": True}
        capability_notes = {}

        def surfaces(self):
            return [{"id": "uia-budget", "kind": "desktop.window", "title": "Preferences", "active": True}]

        def snapshot(self, surface):
            return Page(surface, "uia://prefs", "fixture", "Preferences", [800, 600], [800, 600], [
                Element(0, "button", "Continue", node_id="continue"),
            ])

        def act(self, surface, action, node_id=None):
            return {"ok": True}

        def open_target(self, kind, target, disposition="current"):
            return "uia-budget"

        def crop_bounds(self, surface, node_id):
            return None

    uia_core = GrounderCore(FakeUIA())
    assert uia_core.snapshot("uia-budget")["data"]["budget"]["requested"] == 600
    assert uia_core.snapshot("uia-budget", budget=500)["data"]["budget"]["requested"] == 500
    assert uia_core.snapshot("uia-budget", budget=300)["data"]["budget"]["requested"] == 300
    uia_core.close()

    ax_core, _adapter, surface, *_ = _cached_ax_core()
    assert ax_core.snapshot(surface)["data"]["budget"]["requested"] == 1200
    assert ax_core.snapshot(surface, budget=300)["data"]["budget"]["requested"] == 300
    ax_core.close()


def test_act_detail_full_marks_only_uia_dispatch_for_private_diagnostics():
    from grounder.records import Element, Page
    from grounder_tool.server.adapter import DesktopAdapter

    class FakeUIA(DesktopAdapter):
        name = "uia"
        capabilities = {"select_option": True}
        capability_notes = {}

        def __init__(self):
            self.actions = []

        def surfaces(self):
            return [{"id": "uia-detail", "kind": "desktop.window", "title": "Simple Preferences", "active": True}]

        def snapshot(self, surface):
            return Page(surface, "uia://prefs", "fixture", "Simple Preferences", [800, 600], [800, 600], [
                Element(0, "combobox", "Continue playback?", value="Ask", node_id="combo"),
            ])

        def act(self, surface, action, node_id=None):
            self.actions.append(dict(action))
            return {
                "method": "fake select", "verified": True, "value": "Always",
                **({"diagnostics": {"keyboard": []}} if action.get("_include_uia_diagnostics") else {}),
            }

        def open_target(self, kind, target, disposition="current"):
            return "uia-detail"

        def crop_bounds(self, surface, node_id):
            return None

    adapter = FakeUIA()
    core = GrounderCore(adapter)
    for detail, expected in (("compact", False), ("full", True)):
        snapshot = core.snapshot("uia-detail")
        ref = None
        def walk(value):
            nonlocal ref
            if isinstance(value, dict):
                if value.get("label") == "Continue playback?" and value.get("ref"):
                    ref = value["ref"]
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)
        walk(snapshot)
        assert ref, snapshot
        out = core.act({"op": "select_option", "ref": ref, "values": ["Always"]}, detail=detail)
        assert "error" not in out, out
        assert adapter.actions[-1].get("_include_uia_diagnostics", False) is expected
        assert ("diagnostics" in out["data"]) is expected
        assert "_include_uia_diagnostics" not in json.dumps(out)
    core.close()


def test_uia_budget_truncation_keeps_focused_selected_and_dialog_controls():
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState
    from grounder_tool.server.snapshot import snapshot_data

    elements = [
        Element(0, "button", "Save", node_id="save", context="Preferences dialog"),
        Element(1, "button", "Cancel", node_id="cancel", context="Preferences dialog"),
    ]
    elements.extend(
        Element(index + 2, "button", f"Routine command {index}: " + ("x" * 90), node_id=f"button-{index}")
        for index in range(120)
    )
    elements.extend([
        Element(123, "textbox", "Focused input", node_id="focused", value="active", focused=True),
        Element(124, "tab", "Selected option", node_id="selected", selected=True),
    ])
    page = Page("budget-page", "uia://prefs", "fixture", "Preferences", [800, 600], [800, 600], elements)
    state = SurfaceState("uia-budget-large", adapter="uia", kind="desktop.window", revision=1, page=page)

    data = snapshot_data(state, page, budget=600)
    visible_controls = data.get("other_controls", []) + data.get("navigation", [])
    labels = {item.get("label") for item in visible_controls}
    assert data["budget"]["requested"] == 600
    assert data.get("omitted")
    assert "find(text=...)" in data.get("continuation", "")
    assert "snapshot(budget=...)" in data.get("continuation", "")
    assert {"Save", "Cancel", "Focused input", "Selected option"} <= labels
    assert all(item.get("ref") for item in visible_controls if item.get("label") in labels)


def test_desktop_open_receipt_carries_enough_controls_for_immediate_batching():
    raw = _receipt_page_raw(typed=False)
    raw["elements"].extend(
        {
            "id": index, "role": "button", "text": f"B{index}", "context": "Receipt Fixture", "tag": "AXButton",
            "box": [0.1, 0.2 + index * 0.01, 0.2, 0.02], "abs_box": [80.0, 120.0 + index * 8, 160.0, 12.0],
            "in_viewport": True, "enabled": True,
        }
        for index in range(2, 25)
    )

    def fake_dump(**kwargs):
        return page_from_dump(raw, "ax-many-controls", "fixture")

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, action_runner=lambda **kwargs: {"ok": True}, open_timeout=0.1)
    core = GrounderCore(adapter)
    out = core.open("FixtureApp", detail="compact")
    assert "error" not in out, out
    controls = out["data"]["handles"]["controls"]
    form = out["data"]["form"]
    assert len(controls) == 18  # the two form controls are represented once, in form
    assert len({item["ref"] for item in controls + form}) == 20
    assert controls[0]["label"] == "B2"
    assert {item["label"] for item in form} == {"Name", "Run"}
    assert any(item["label"] == "B24" for item in controls) is False
    assert out["data"]["hint"]
    core.close()


def test_desktop_open_receipt_does_not_repeat_primary_collection_or_first_row():
    adapter = AXAdapter(opener=lambda app: None, dumper=lambda **kwargs: fixture_page(), action_runner=lambda **kwargs: {"ok": True}, open_timeout=0.1)
    core = GrounderCore(adapter)
    out = core.open("Finder", detail="compact")
    assert "error" not in out, out
    data = out["data"]
    assert data["collection"]["first_rows"]
    assert "collections" not in data.get("handles", {})
    assert "first_relevant_row" not in data
    core.close()


def test_desktop_open_receipt_exposes_actionable_multiwindow_targets():
    def fake_windows(**kwargs):
        assert kwargs == {"app": "Finder", "pid": None}
        return {"windows": [
            {"title": "origin-hold", "subrole": "AXStandardWindow", "focused": True, "main": True},
            {"title": "distant-hold", "subrole": "AXStandardWindow"},
            {"title": "minimized", "subrole": "AXStandardWindow", "minimized": True},
        ]}

    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=lambda **kwargs: fixture_page(),
        action_runner=lambda **kwargs: {"ok": True},
        window_lister=fake_windows,
        open_timeout=0.1,
    )
    core = GrounderCore(adapter)
    out = core.open("Finder", detail="compact")
    assert "error" not in out, out
    assert out["data"]["windows"] == [
        {"title": "origin-hold", "target": "Finder::origin-hold", "focused": True, "main": True},
        {"title": "distant-hold", "target": "Finder::distant-hold"},
    ]
    surfaces = core.surfaces()["data"]["surfaces"]
    assert surfaces[0]["windows"][1]["target"] == "Finder::distant-hold"

    opened = core.open("Finder::distant-hold")
    assert "error" not in opened, opened
    assert opened["data"]["status"] == "arrived"
    assert opened["data"]["requested_target"] == "Finder::distant-hold"
    core.close()


def test_desktop_compact_act_error_drops_duplicate_static_valid_options():
    core, surface, state = _mutable_receipt_core()
    stale = f"{surface}:r999:ax0"

    out = core.act({"op": "click", "ref": stale}, detail="compact")

    assert "error" in out
    error = out["error"]
    assert error["code"] == "stale_revision"
    assert "valid_options" not in json.dumps(error)
    assert error["recovery"]["dispatched"] is False
    assert len(json.dumps(error, separators=(",", ":"))) < 500
    core.close()


def test_desktop_batch_allows_focus_dependent_steps_after_window_change():
    from grounder.records import Page

    changed = {"value": False}

    def dynamic_page():
        page = fixture_page()
        if changed["value"]:
            return Page(
                page_id=page.page_id, url=page.url, site=page.site, title="Event editor",
                viewport=page.viewport, doc_size=page.doc_size, elements=page.elements,
                collections=page.collections,
            )
        return page

    def fake_action(**kwargs):
        action = kwargs["action"]
        if action["op"] == "click":
            changed["value"] = True
            return {"ok": True, "method": "AXPress", "window_changed": True, "window_open": True}
        return {"ok": True, "method": "CGEvent key", "window_changed": False, "window_open": True}

    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=lambda **kwargs: dynamic_page(),
        action_runner=fake_action,
        open_timeout=0.1,
    )
    core = GrounderCore(adapter)
    opened = core.open({"app": "Finder"}, detail="compact")
    surface = opened["surface"]

    out = core.act([
        {"op": "click", "ref": f"{surface}:r{opened['revision']}:ax1"},
        {"op": "key", "chord": "ENTER"},
    ], detail="compact")

    assert "error" not in out, out
    assert out["data"]["steps_completed"] == 2
    core.close()


def test_desktop_fresh_ref_uses_unique_label_when_ax_context_changes():
    from grounder.records import Element, Page
    from grounder_tool.server.receipts import desktop_fresh_ref
    from grounder_tool.server.refs import SurfaceState, commit_page, ref_for_element

    def button(index: int, label: str, context: str) -> Element:
        return Element(
            id=index, role="button", text=label, context=context, tag="AXButton", box=[0.0, 0.0, 1.0, 1.0],
            abs_box=[0.0, 0.0, 1.0, 1.0], in_viewport=True, enabled=True, node_id=f"ax{index}",
        )

    def text(index: int, value: str) -> Element:
        return Element(
            id=index, role="text", text=value, context="", tag="AXStaticText", box=[0.0, 0.0, 1.0, 1.0],
            abs_box=[0.0, 0.0, 1.0, 1.0], in_viewport=True, enabled=True, node_id=f"ax{index}",
        )

    def page(elements):
        return Page(page_id="fixture", url="ax://fixture", site="fixture", title="Fixture", viewport=[800, 600], doc_size=[800, 600], elements=elements)

    state = SurfaceState(id="ax-fixture", adapter="ax", kind="desktop.window")
    before = page([text(0, "0"), button(1, "2", "0")])
    commit_page(state, before)
    old_ref = ref_for_element(state, before.elements[1])
    after = page([text(0, "1+1"), text(1, "2"), button(2, "2", "1+1 2")])
    commit_page(state, after)

    assert desktop_fresh_ref(state, after, "ax1", old_ref) == f"ax-fixture:r{state.revision}:ax2"


def test_desktop_strict_ref_rebinds_exact_identity_after_positional_renumbering():
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, commit_page, ref_for_element, validate_ref

    def button(node: str) -> Element:
        return Element(
            id=1, role="button", text="2", context="Calculator", tag="AXButton",
            box=[0.0, 0.0, 1.0, 1.0], abs_box=[0.0, 0.0, 1.0, 1.0], in_viewport=True,
            enabled=True, node_id=node,
        )

    def page(elements):
        return Page(page_id="fixture", url="ax://fixture", site="fixture", title="Fixture", viewport=[800, 600], doc_size=[800, 600], elements=elements)

    adapter = AXAdapter(opener=lambda app: None, dumper=lambda **kwargs: fixture_page(), open_timeout=0.1)
    state = SurfaceState(id="ax-fixture", adapter="ax", kind="desktop.window")
    before = page([button("ax1")])
    commit_page(state, before)
    old_ref = ref_for_element(state, before.elements[0])
    inserted = Element(
        id=0, role="text", text="result", context="Calculator", tag="AXStaticText",
        box=[0.0, 0.0, 1.0, 1.0], abs_box=[0.0, 0.0, 1.0, 1.0], in_viewport=True,
        enabled=True, node_id="ax0",
    )
    after = page([inserted, button("ax5")])
    commit_page(state, after)

    element, resolution, node = validate_ref(state, adapter, old_ref, lambda stale: {}, strict=True)

    assert element.text == "2"
    assert node == "ax5"
    assert resolution["re_resolved"] is True
    adapter.close()


def test_ax_open_uses_native_activation_without_osascript(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.sys.platform", "darwin")
    calls = []

    def fake_run(target, **kwargs):
        calls.append(target)
        if "--list-windows" in target:
            return {"pid": 1, "name": "FixtureApp", "windows": [{"title": "FixtureApp", "minimized": False}]}
        return {"pid": 1, "name": "FixtureApp", "frontmost": True}

    monkeypatch.setattr(AXHelper, "run", lambda self, target, **kwargs: fake_run(target, **kwargs))
    monkeypatch.setattr("grounder_tool.server.ax.subprocess.run", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("osascript/open must not run")))
    adapter = AXAdapter(opener=None, dumper=lambda **kwargs: fixture_page(), open_timeout=0.1)

    adapter._open_mac_app("FixtureApp")

    # A running app that already shows a window is only activated: no reopen event, no AppleScript.
    assert calls == [["--app", "FixtureApp", "--activate-only"], ["--pid", "1", "--list-windows"]]
    adapter.close()


def test_ax_open_reopens_running_app_that_has_no_window(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.sys.platform", "darwin")
    state = {"windows": []}
    launched = []

    def fake_helper(self, target, **kwargs):
        if "--list-windows" in target:
            return {"pid": 7, "name": "Finder", "windows": list(state["windows"])}
        return {"pid": 7, "name": "Finder", "frontmost": True}

    def fake_subprocess(args, **kwargs):
        launched.append(args)
        state["windows"] = [{"title": "Recents", "minimized": False}]
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(AXHelper, "run", fake_helper)
    monkeypatch.setattr("grounder_tool.server.ax.subprocess.run", fake_subprocess)
    adapter = AXAdapter(opener=None, dumper=lambda **kwargs: fixture_page(), open_timeout=0.1)

    adapter._open_mac_app("Finder")

    assert launched == [["/usr/bin/open", "-a", "Finder"]]
    assert "Finder" in adapter._reopened_apps
    adapter.close()


def test_ax_open_counts_only_unminimized_windows_and_never_guesses_zero(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.sys.platform", "darwin")
    adapter = AXAdapter(opener=None, dumper=lambda **kwargs: fixture_page(), open_timeout=0.1)
    monkeypatch.setattr(AXHelper, "run", lambda self, target, **kwargs: {"windows": [{"title": "A", "minimized": True}]})
    assert adapter._visible_window_count("App", 3) == 0

    def failing(self, target, **kwargs):
        raise AxdumpError("pid 3 is gone", 3)

    monkeypatch.setattr(AXHelper, "run", failing)
    assert adapter._visible_window_count("App", 3) is None
    adapter.close()


def test_ax_failed_window_open_leaves_no_dangling_active_surface():
    def dumper(**kwargs):
        if kwargs.get("window_title") == "Missing":
            raise AxdumpError("pid 9 has no accessible window titled 'Missing'", 3)
        return fixture_page()

    adapter = AXAdapter(opener=lambda app: None, dumper=dumper, open_timeout=0.05)
    first = adapter.open_target("app", "FixtureApp")
    with pytest.raises(AdapterError) as excinfo:
        adapter.open_target("window", "FixtureApp::Missing")

    assert excinfo.value.code == "open_failed"
    assert [info["id"] for info in adapter.surfaces()] == [first]
    assert adapter.surfaces()[0]["active"] is True
    # Later untargeted reads still bind to the window that exists.
    assert adapter.snapshot(first).elements
    adapter.close()


def test_ax_reopened_window_is_not_served_from_the_cached_page():
    window = {"title": "Old folder"}

    def dumper(**kwargs):
        page = fixture_page()
        page.title = window["title"]
        return page

    adapter = AXAdapter(opener=lambda app: None, dumper=dumper, open_timeout=0.1)
    core = GrounderCore(adapter)
    first = core.open({"app": "Finder"}, detail="compact")
    assert first["data"]["title"] == "Old folder"
    # An external folder change needs a fresh sample even without a reopen event.
    window["title"] = "Desktop"
    assert core.open({"app": "Finder"}, detail="compact")["data"]["title"] == "Desktop"
    # The app's last window closed; opening it again reopens a new window under the same surface id.
    window["title"] = "Recents"
    adapter._reopened_apps.add("Finder")
    again = core.open({"app": "Finder"}, detail="compact")
    assert again["surface"] == first["surface"]
    assert again["data"]["title"] == "Recents"
    core.close()


def test_bare_destination_naming_a_running_app_opens_that_app():
    opened = []
    adapter = AXAdapter(
        opener=lambda app: opened.append(app),
        dumper=lambda **kwargs: fixture_page(),
        app_lister=lambda: [{"app": "Reminders", "windows": ["Reminders"]}, {"app": "Finder", "windows": []}],
        open_timeout=0.1,
    )
    core = GrounderCore(adapter)
    assert "error" not in core.open({"app": "Reminders"}, detail="compact")

    out = core.open("finder", detail="compact")

    assert "error" not in out, out
    assert out["surface"] == "ax-finder"
    assert opened == ["Reminders", "Finder"]
    core.close()


def test_bare_destination_matching_a_place_in_the_window_stays_in_window():
    page = fixture_page()
    label = next(element.text for element in page.elements if element.text.strip() and len(element.text.split()) <= 3)
    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=lambda **kwargs: fixture_page(),
        app_lister=lambda: [{"app": "Reminders", "windows": ["Reminders"]}, {"app": label, "windows": []}],
        open_timeout=0.1,
    )
    core = GrounderCore(adapter)
    core.open({"app": "Reminders"}, detail="compact")
    state = core.states["ax-reminders"]

    assert core._exact_known_desktop_app(label, core._sync_surfaces()) == ""
    assert core._exact_known_desktop_app("Reminders", core._sync_surfaces()) == "Reminders"
    assert state.page is not None
    core.close()


def test_ax_open_launches_only_when_process_is_missing(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.sys.platform", "darwin")
    launched = []

    def missing(self, target, **kwargs):
        raise AxdumpError("no running app named 'FixtureApp'", 3)

    def fake_run(*args, **kwargs):
        launched.append(args[0])
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(AXHelper, "run", missing)
    monkeypatch.setattr("grounder_tool.server.ax.subprocess.run", fake_run)
    adapter = AXAdapter(opener=None, dumper=lambda **kwargs: fixture_page(), open_timeout=0.1)

    adapter._open_mac_app("FixtureApp")

    assert launched == [["/usr/bin/open", "-a", "FixtureApp"]]
    adapter.close()


def test_desktop_strict_ref_survives_dynamic_sibling_context_at_same_node():
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, commit_page, ref_for_element, validate_ref

    def button(context: str) -> Element:
        return Element(
            id=1, role="button", text="2", context=context, tag="AXButton",
            box=[0.0, 0.0, 1.0, 1.0], abs_box=[0.0, 0.0, 1.0, 1.0], in_viewport=True,
            enabled=True, node_id="ax14",
        )

    def page(context: str):
        return Page(page_id="fixture", url="ax://fixture", site="fixture", title="Fixture", viewport=[800, 600], doc_size=[800, 600], elements=[button(context)])

    adapter = AXAdapter(opener=lambda app: None, dumper=lambda **kwargs: fixture_page(), open_timeout=0.1)
    state = SurfaceState(id="ax-fixture", adapter="ax", kind="desktop.window")
    commit_page(state, page("Calculator · 0"))
    old_ref = ref_for_element(state, state.page.elements[0])
    commit_page(state, page("Calculator · 12"))

    element, resolution, node = validate_ref(state, adapter, old_ref, lambda stale: {}, strict=True)

    assert element.text == "2"
    assert node == "ax14"
    assert resolution["re_resolved"] is True
    adapter.close()


def test_desktop_menuitems_are_executable_compact_handles():
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, commit_page
    from grounder_tool.server.snapshot import _slim_controls

    state = SurfaceState("ax-test", "ax", "desktop.window")
    page = Page(
        "p", "ax://test", "test", "Test", [800, 600], [800, 600],
        [Element(0, "menuitem", "Priority", node_id="m1", active_region=True, submenu=True)]
        + [Element(index + 1, "menuitem", f"Command {index}", node_id=f"m{index + 1}", active_region=True) for index in range(1, 9)],
    )
    commit_page(state, page)
    controls = _slim_controls(state, page, limit=8)
    assert controls[0]["role"] == "menuitem"
    assert controls[0]["label"] == "Priority"
    assert controls[0]["ref"].startswith("ax-test:r")
    compact_controls = _slim_controls(state, page, limit=4)
    assert len(compact_controls) == 9
    assert [item["label"] for item in compact_controls][:2] == ["Priority", "Command 1"]

    from grounder_tool.server.receipts import desktop_handles
    handles = desktop_handles(state, {"controls": compact_controls}, control_limit=4)
    assert len(handles["controls"]) == 9
    assert handles["controls"][0]["operations"] == ["select_option"]
    assert handles["controls"][0]["example"]["op"] == "select_option"


def test_unfocused_collection_row_editors_are_not_primary_controls():
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, commit_page
    from grounder_tool.server.snapshot import _slim_controls

    state = SurfaceState("ax-test", "ax", "desktop.window")
    page = Page(
        "p", "ax://test", "test", "Test", [800, 600], [800, 600],
        [
            Element(0, "textbox", "Existing List", node_id="ax1", collection_row=True, value="Existing List"),
            Element(1, "button", "Add Reminder", node_id="ax2"),
            Element(2, "textbox", "New item", node_id="ax3", collection_row=True, focused=True),
        ],
    )
    commit_page(state, page)

    labels = [item["label"] for item in _slim_controls(state, page, limit=3)]
    assert labels == ["New item", "Add Reminder"]


def test_desktop_creation_button_outranks_repetitive_source_controls():
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, commit_page
    from grounder_tool.server.snapshot import _slim_controls

    state = SurfaceState("ax-test", "ax", "desktop.window")
    page = Page(
        "p", "ax://test", "test", "Test", [800, 600], [800, 600],
        [Element(index, "checkbox", "1", node_id=f"ax{index}", checked=True) for index in range(8)]
        + [Element(8, "radio", "Month", node_id="ax8"), Element(9, "button", "Add Event", node_id="ax9")],
    )
    commit_page(state, page)

    labels = [item.get("label") for item in _slim_controls(state, page, limit=4)]
    assert labels[0] == "Add Event"


    page = Page(
        "p", "ax://test", "test", "Test", [800, 600], [800, 600],
        [
            Element(0, "textbox", "Existing List", node_id="ax0", tag="AXTextArea", value=None),
            Element(1, "button", "Add Reminder", node_id="ax1"),
        ],
    )
    commit_page(state, page)
    labels = [item.get("label") for item in _slim_controls(state, page, limit=4)]
    assert labels == ["Add Reminder"]


def test_desktop_creation_receipt_suggests_multi_field_inline_batch():
    from grounder.records import Element, Page
    from grounder_tool.server.receipts import desktop_inline_creation_batch
    from grounder_tool.server.refs import SurfaceState, commit_page

    state = SurfaceState("ax-test", "ax", "desktop.window")
    page = Page(
        "p", "ax://test", "test", "Test", [800, 600], [800, 600],
        [
            Element(0, "textbox", "", node_id="ax10", collection_row=True, focused=True, value=""),
            Element(1, "textbox", "Notes", node_id="ax12", collection_row=True, value=""),
            Element(2, "textbox", "Add Date", node_id="ax13", collection_row=True, value=""),
            Element(3, "textbox", "Quickly find reminders", node_id="ax20", value=""),
        ],
    )
    commit_page(state, page)

    batch = desktop_inline_creation_batch(state, page)

    assert batch is not None
    assert [action["op"] for action in batch["actions"]] == ["type", "type", "type"]
    assert batch["actions"][0]["text"] == "<new item title>"
    assert batch["actions"][1]["text"] == "<notes>"
    assert "remove type actions" in batch["omit_unneeded_type_steps"]
    assert batch["actions"][-1]["submit"] is True
    assert "Quickly find" not in str(batch)

    due_batch = desktop_inline_creation_batch(state, page, "add a reminder named Water herbs with a due date tomorrow")
    assert [action["op"] for action in due_batch["actions"]] == ["type", "type"]
    assert [action.get("text") for action in due_batch["actions"]] == ["<new item title>", "<date>"]
    assert due_batch["actions"][-1]["submit"] is True

    from grounder_tool.server.receipts import desktop_inline_commit_batch
    page.elements[0] = Element(0, "textbox", "", node_id="ax10", collection_row=True, value="Polish the silver astrolabe")
    page.elements[1] = Element(1, "textbox", "Notes", node_id="ax12", collection_row=True, focused=True, value="Use the blue cloth.")
    commit_page(state, page)
    assert desktop_inline_commit_batch(page) == {"actions": [{"op": "key", "chord": "ENTER"}]}

    page.elements[1].tag = "AXTextArea"
    assert desktop_inline_commit_batch(page) == {"actions": [{"op": "key", "chord": "CMD+ENTER"}]}


def test_desktop_inline_finish_batch_includes_goal_relevant_details_before_enter():
    from grounder.records import Element, Page
    from grounder_tool.server.receipts import enrich_desktop_act_receipt
    from grounder_tool.server.refs import SurfaceState, commit_page

    state = SurfaceState("ax-test", "ax", "desktop.window")
    page = Page(
        "p", "ax://test", "test", "Test", [800, 600], [800, 600],
        [
            Element(0, "textbox", "Water herbs", node_id="ax10", collection_row=True, focused=True, value="Water herbs"),
            Element(1, "textbox", "Notes", node_id="ax12", collection_row=True, value=""),
            Element(2, "textbox", "Add Date", node_id="ax13", collection_row=True, value=""),
        ],
    )
    commit_page(state, page)

    out = enrich_desktop_act_receipt(
        {},
        {"status": "settled", "normalized_action": {"op": "type"}, "record_diff": None},
        state,
        page,
        "add a reminder named Water herbs with a due date tomorrow",
    )

    assert out["next_call"]["actions"] == [
        {"op": "type", "ref": out["next_call"]["actions"][0]["ref"], "text": "<date>", "replace": True},
        {"op": "key", "chord": "ENTER"},
    ]
    assert "optional_detail_steps" not in out


def test_desktop_inline_submit_is_deferred_while_goal_detail_fields_remain():
    from grounder.records import Element, Page
    from grounder_tool.server.binder import GoalContext

    page = Page(
        "ax-inline", "ax://test", "test", "Test", [800, 600], [800, 600],
        [
            Element(0, "textbox", "", node_id="ax10", collection_row=True, focused=True, value=""),
            Element(1, "textbox", "Add Date", node_id="ax11", collection_row=True, value=""),
        ],
    )
    calls = []

    def fake_action(**kwargs):
        calls.append(kwargs)
        return {"ok": True, "method": "keyboard"}

    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=lambda **kwargs: page,
        action_runner=fake_action,
        open_timeout=0.1,
    )
    core = GrounderCore(adapter, session_context=GoalContext(goal="add a reminder with a due date"))
    opened = compat_v1.open_target(core, {"app": "Test"})
    surface = opened["surface"]
    revision = opened["revision"]
    ref = f"{surface}:r{revision}:ax10"

    out = core.act({"op": "type", "ref": ref, "text": "Water herbs", "replace": True, "submit": True})

    assert calls[0]["action"].get("submit") is False
    assert "submit_deferred" in out["data"]
    core.close()


def test_reminders_inline_notes_commit_uses_command_return_and_then_row_context_menu():
    from grounder.records import Element, Page
    from grounder_tool.server.receipts import desktop_focus_and_selection, desktop_inline_commit_batch, enrich_desktop_act_receipt
    from grounder_tool.server.refs import SurfaceState, commit_page

    editing = Page(
        "p", "ax://test", "test", "Reminders", [800, 600], [800, 600],
        [
            Element(0, "textbox", "Polish the silver astrolabe", node_id="ax10", collection_row=True, value="Polish the silver astrolabe"),
            Element(1, "textbox", "Use the blue cloth", node_id="ax11", tag="AXTextField", collection_row=True, focused=True, value="Use the blue cloth", abs_box=[551.0, 214.0, 341.0, 18.0]),
        ],
    )
    assert desktop_inline_commit_batch(editing) == {"actions": [{"op": "key", "chord": "CMD+ENTER"}]}
    editing.elements[1].abs_box = [577.0, 238.5, 53.5, 17.0]
    assert desktop_inline_commit_batch(editing) == {"actions": [{"op": "key", "chord": "ENTER"}]}
    editing.elements[1].abs_box = [551.0, 214.0, 341.0, 18.0]

    state = SurfaceState("ax-test", "ax", "desktop.window")
    commit_page(state, editing)
    focus = desktop_focus_and_selection(state, editing)["focus"]
    assert focus["finish_example"] == {"op": "key", "chord": "CMD+ENTER"}
    assert "finish with CMD+ENTER" in focus["input_hint"]

    committed = Page(
        "p", "ax://test", "test", "Reminders", [800, 600], [800, 600],
        [Element(0, "other", "Incomplete, Polish the silver astrolabe", node_id="ax20", collection_row=True, selected=True)],
    )
    commit_page(state, committed)
    out = enrich_desktop_act_receipt(
        {},
        {"status": "settled", "normalized_action": {"op": "key"}, "record_diff": None},
        state,
        committed,
        "create a reminder with high priority and notes",
    )
    assert out["next_call"]["actions"] == [{"op": "context_menu", "ref": "ax-test:r2:ax20"}]


def test_desktop_row_property_goal_commits_open_inline_editor_before_context_menu():
    from grounder.records import Element, Page
    from grounder_tool.server.receipts import enrich_desktop_act_receipt
    from grounder_tool.server.refs import SurfaceState, commit_page

    state = SurfaceState("ax-test", "ax", "desktop.window")
    page = Page(
        "p", "ax://test", "test", "Test", [800, 600], [800, 600],
        [
            Element(0, "other", "", node_id="ax8", collection_row=True, selected=True, expanded=True),
            Element(1, "textbox", "Use the blue cloth", node_id="ax10", collection_row=True, focused=True, value="Use the blue cloth"),
        ],
    )
    commit_page(state, page)

    out = enrich_desktop_act_receipt(
        {},
        {"status": "settled", "normalized_action": {"op": "type"}, "record_diff": None},
        state,
        page,
        "create a reminder with high priority and notes",
    )

    assert out["next_call"]["actions"] == [{"op": "key", "chord": "ENTER"}]

    page.elements[1].tag = "AXTextArea"
    out = enrich_desktop_act_receipt(
        {},
        {"status": "settled", "normalized_action": {"op": "type"}, "record_diff": None},
        state,
        page,
        "create a reminder with high priority and notes",
    )
    assert out["next_call"]["actions"] == [{"op": "key", "chord": "CMD+ENTER"}]


def test_desktop_strict_editable_ref_survives_its_own_value_change():
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, commit_page, ref_for_element, validate_ref

    def field(node: str, text: str, context: str = "Starts: start-timepicker · Info") -> Element:
        return Element(
            id=1, role="textbox", text=text, context=context, tag="AXDateTimeArea", value=text,
            box=[0.0, 0.0, 1.0, 1.0], abs_box=[0.0, 0.0, 1.0, 1.0], in_viewport=True,
            enabled=True, node_id=node,
        )

    def page(elements):
        return Page(page_id="fixture", url="ax://fixture", site="fixture", title="Fixture", viewport=[800, 600], doc_size=[800, 600], elements=elements)

    adapter = AXAdapter(opener=lambda app: None, dumper=lambda **kwargs: fixture_page(), open_timeout=0.1)
    state = SurfaceState(id="ax-fixture", adapter="ax", kind="desktop.window")
    before = page([field("ax8", "2026-12-14 06:00:00")])
    commit_page(state, before)
    old_ref = ref_for_element(state, before.elements[0])
    after = page([field("ax9", "2026-12-14 10:00:00")])
    commit_page(state, after)

    element, resolution, node = validate_ref(state, adapter, old_ref, lambda stale: {}, strict=True)

    assert element.text == "2026-12-14 10:00:00"
    assert node == "ax9"
    assert resolution["re_resolved"] is True

    ambiguous = page([
        field("ax9", "2026-12-14 10:00:00", context="Info"),
        field("ax10", "2026-12-14 11:00:00", context="Info"),
    ])
    commit_page(state, ambiguous)
    before_ambiguous = page([field("ax8", "2026-12-14 06:00:00", context="Info")])
    state.ref_history[old_ref] = before_ambiguous.elements[0]
    state.ref_identities[old_ref] = {"role": "textbox", "label": "2026-12-14 06:00:00", "context": "Info", "tag": "AXDateTimeArea"}
    try:
        validate_ref(state, adapter, old_ref, lambda stale: {}, strict=True)
    except Exception as exc:
        assert "no longer identifies" in str(exc)
    else:
        raise AssertionError("ambiguous editable controls must not be rebound")
    adapter.close()



def test_ax_semantic_diff_ignores_positional_renumbering_but_keeps_value_changes():
    from grounder.records import Element, Page
    from grounder_tool.server.diff import diff_pages
    from grounder_tool.server.receipts import desktop_state_changes
    from grounder_tool.server.refs import SurfaceState, commit_page

    def el(index: int, role: str, text: str, value: str = "") -> Element:
        return Element(
            id=index, role=role, text=text, context="Fixture", tag="AXStaticText" if role == "text" else "AXTextField",
            box=[0.0, 0.0, 1.0, 1.0], abs_box=[0.0, 0.0, 1.0, 1.0], in_viewport=True, enabled=True,
            value=value, node_id=f"ax{index}",
        )

    def page(elements):
        return Page(page_id="fixture", url="ax://fixture", site="fixture", title="Fixture", viewport=[800, 600], doc_size=[800, 600], elements=elements)

    before = page([el(0, "text", "0"), el(1, "textbox", "Name", "old"), el(2, "textbox", "Other")])
    after = page([el(0, "text", "128+256"), el(1, "text", "384"), el(2, "textbox", "Name", "new"), el(3, "textbox", "Other")])
    positional = diff_pages(before, after)
    semantic = diff_pages(before, after, semantic_elements=True)

    assert positional["counts"]["elements_changed"] > 1
    assert semantic["counts"]["elements_added"] == 2  # the two new display texts
    assert semantic["counts"]["elements_removed"] == 1  # the old display text
    assert semantic["counts"]["elements_changed"] == 1  # only the real editable value change
    change = next(item for item in semantic["entries"] if item.get("type") == "element_changed")
    assert change["label"] == "Name"
    assert change["changes"]["value"] == {"before": "old", "after": "new"}

    state = SurfaceState(id="ax-fixture", adapter="ax", kind="desktop.window")
    commit_page(state, after)
    changes = desktop_state_changes(state, after, semantic, limit=6)
    removed = next(item for item in changes if item.get("type") == "element_removed" and item["label"] == "0")
    added = next(item for item in changes if item.get("type") == "element_added" and item["label"] == "128+256")
    assert not removed.get("ref")
    assert added.get("ref", "").endswith(":ax0")

    document_before = page([el(0, "textbox", "", "")])
    document_after = page([el(0, "textbox", "typed sentence", "typed sentence")])
    document_diff = diff_pages(document_before, document_after, semantic_elements=True)
    assert document_diff["counts"]["elements_changed"] == 1
    assert document_diff["counts"]["elements_added"] == 0
    assert document_diff["counts"]["elements_removed"] == 0


def test_mac_activation_uses_activate_not_reopen():
    from grounder_tool.server.ax import mac_activate_command

    command = mac_activate_command('LibreOffice')
    assert command[0].endswith('osascript')
    assert 'activate' in command[-1]
    assert 'reopen' not in command[-1]
    quoted = mac_activate_command('Bad " App')[-1]
    assert 'Bad \\" App' in quoted


def test_desktop_receipts_carry_backing_document():
    from grounder.records import Page
    from grounder_tool.server.receipts import enrich_desktop_act_receipt, enrich_desktop_open_receipt
    from grounder_tool.server.refs import SurfaceState, commit_page

    document = "file:///Users/testtt/bench-scratch/lantern-note.rtf"
    page = Page(page_id="fixture", url="ax://textedit", site="textedit", title="lantern-note.rtf",
                viewport=[800, 600], doc_size=[800, 600], elements=[], document=document)
    state = SurfaceState(id="ax-textedit", adapter="ax", kind="desktop.window")
    commit_page(state, page)
    data = {"post_state": {"document": document, "controls": [], "collections": [], "navigation": []}}
    assert enrich_desktop_open_receipt({}, data, state, page)["document"] == document
    assert enrich_desktop_act_receipt({}, data, state, page)["document"] == document


def test_desktop_only_presurface_act_error_is_compact():
    adapter = AXAdapter(opener=lambda app: None, dumper=lambda **kwargs: fixture_page(), open_timeout=0.1)
    core = GrounderCore(adapter)

    out = core.act([{"op": "context_menu"}], detail="compact")

    assert "error" not in out  # the batch envelope carries per-step errors rather than a top-level error
    error = out["data"]["steps"][0]["error"]
    assert error["code"] == "invalid_argument"
    assert "valid_options" not in json.dumps(error)
    assert len(json.dumps(error, separators=(",", ":"))) < 500
    core.close()


def test_receipt_value_text_preserves_document_line_boundaries():
    from grounder_tool.server.receipts import receipt_value_text

    assert receipt_value_text("first line.\u2028second line.") == "first line.\nsecond line."
    assert receipt_value_text("first\nsecond") == "first\nsecond"


def test_desktop_state_changes_coalesce_nested_native_editor_duplicates():
    from grounder.records import Element, Page
    from grounder_tool.server.receipts import desktop_state_changes
    from grounder_tool.server.refs import SurfaceState

    state = SurfaceState("ax-calendar", adapter="ax", kind="desktop.window")
    element = Element(0, "textbox", "2026-12-14 15:00:00", tag="AXDateTimeArea", node_id="ax1", source="ax")
    page = Page("p", "ax://calendar", "calendar", "Calendar", [800, 600], [800, 600], [element])
    change = {"value": {"before": "2026-12-13 08:00:00", "after": "2026-12-14 15:00:00"}}
    diff = {"entries": [
        {"type": "element_changed", "node_id": "ax1", "role": "textbox", "label": "2026-12-14 15:00:00", "changes": change},
        {"type": "element_changed", "node_id": "ax2", "role": "textbox", "label": "2026-12-14 15:00:00", "changes": change},
    ]}
    assert len(desktop_state_changes(state, page, diff)) == 1


def test_datetime_editor_prefers_explicit_save_over_escape():
    from grounder.records import Element, Page
    from grounder_tool.server.receipts import enrich_desktop_act_receipt
    from grounder_tool.server.refs import SurfaceState, commit_page

    state = SurfaceState("ax-clock", adapter="ax", kind="desktop.window")
    page = Page(
        "p", "ax://clock", "clock", "Clock", [800, 600], [800, 600],
        [
            Element(0, "textbox", "2000-01-01 06:42:00", tag="AXDateTimeArea", value="2000-01-01 06:42:00", node_id="ax1", source="ax"),
            Element(1, "button", "Save", node_id="ax2", source="ax"),
        ],
    )
    commit_page(state, page)
    diff = {"entries": [{"type": "element_changed", "node_id": "ax1", "changes": {"value": {"after": "2000-01-01 06:42:00"}}}]}

    out = enrich_desktop_act_receipt(
        {},
        {"status": "settled", "normalized_action": {"op": "type", "submit": True}, "record_diff": diff},
        state,
        page,
        "create an alarm",
    )

    assert out["next_call"]["actions"] == [{"op": "click", "ref": "ax-clock:r1:ax2"}]
    assert "click Save to commit" in out["next_call"]["reason"]


def test_calendar_apply_button_is_recommended_before_escape_for_datetime_edits():
    from grounder.records import Element, Page
    from grounder_tool.server.receipts import enrich_desktop_act_receipt
    from grounder_tool.server.refs import SurfaceState, commit_page

    state = SurfaceState("ax-calendar", adapter="ax", kind="desktop.window")
    page = Page(
        "p", "ax://calendar", "calendar", "Calendar", [800, 600], [800, 600],
        [
            Element(0, "textbox", "2026-12-14 10:00:00", tag="AXDateTimeArea", value="2026-12-14 10:00:00", node_id="ax1", source="ax"),
            Element(1, "button", "Apply", node_id="ax2", source="ax"),
        ],
    )
    commit_page(state, page)
    diff = {"entries": [{"type": "element_changed", "node_id": "ax1", "changes": {"value": {"after": "2026-12-14 10:00:00"}}}]}

    out = enrich_desktop_act_receipt(
        {},
        {"status": "settled", "normalized_action": {"op": "type", "submit": True}, "record_diff": diff},
        state,
        page,
        "create an event tomorrow at 10 AM",
    )

    assert out["next_call"]["actions"] == [{"op": "click", "ref": "ax-calendar:r1:ax2"}]
    assert "Escape can revert" in out["next_call"]["reason"]


def test_native_file_panel_goal_path_batch_and_selection_suppression():
    from grounder.records import Cell, Collection, Element, Page, Row
    from grounder_tool.server.desktop_file_panel import file_panel_next_call, goal_file_path, is_native_file_panel

    goal = "In VLC, use the graphical Open File panel to open copper-signal.wav from the nested folder ~/bench-scratch/macapps/vlc-open-pause/incoming, let playback start, and then pause it."
    assert goal_file_path(goal) == "~/bench-scratch/macapps/vlc-open-pause/incoming/copper-signal.wav"
    assert goal_file_path("open ~/bench-scratch/orbit-facts.txt in TextEdit.") == "~/bench-scratch/orbit-facts.txt"
    page = Page(
        "p", "ax://vlc", "vlc", "Open Source", [880, 448], [880, 448],
        [
            Element(0, "button", "Open", node_id="ax100", source="ax", enabled=False),
            Element(1, "button", "Cancel", node_id="ax101", source="ax"),
        ],
        collections=[
            Collection("mac-1", "list", label="sidebar"),
            Collection("mac-2", "list", rows=[Row("copper-signal.wav@1", cells=[Cell("items", "copper-signal.wav")])]),
        ],
    )
    assert is_native_file_panel(page)
    batch = file_panel_next_call(page, goal)
    assert batch is not None
    assert batch["actions"] == [
        {"op": "key", "chord": "CMD+SHIFT+G"},
        {"op": "type", "text": "~/bench-scratch/macapps/vlc-open-pause/incoming/copper-signal.wav", "replace": True, "submit": True},
    ]
    assert "ref" not in batch["actions"][1]

    page.collections[1].rows[0].selected = True
    assert file_panel_next_call(page, goal) is None


def test_windows_save_panel_next_call_selects_matching_format_before_submitting():
    from grounder.records import Element, Page
    from grounder_tool.server.desktop_file_panel import windows_file_dialog_next_call
    from grounder_tool.server.refs import SurfaceState, commit_page

    goal = r"Save the image as C:\tg-scratch\winapps-state\canvas-export.png."
    page = Page(
        "p", "uia://Save as", "windows", "Save as", [880, 600], [880, 600],
        [
            Element(0, "textbox", "File name:", node_id="filename", value="Untitled.paint"),
            Element(1, "combobox", "Save as type:", node_id="file-type", value="Paint image (*.paint)"),
            Element(2, "option", "PNG image (*.png)", context="Save as type:", node_id="png"),
            Element(3, "button", "Save", node_id="save"),
            Element(4, "button", "Cancel", node_id="cancel"),
        ],
    )
    state = SurfaceState("uia-save", adapter="uia", kind="desktop.window")
    commit_page(state, page)

    result = windows_file_dialog_next_call(state, page, goal)
    assert result is not None
    type_ref = result["file_type"]["ref"]
    assert result["file_type"]["selected"] == "Paint image (*.paint)"
    assert result["file_type"]["requested_extension"] == ".png"
    assert result["arguments"]["actions"] == [
        {"op": "select_option", "ref": type_ref, "values": ["PNG image (*.png)"]},
        {"op": "replace_text", "ref": result["arguments"]["actions"][1]["ref"], "text": r"C:\tg-scratch\winapps-state\canvas-export.png", "replace": True},
        {"op": "key", "chord": "ENTER"},
    ]


@pytest.mark.parametrize(("extension", "labels", "expected"), [
    (".ods", ["Cancel", "Use Microsoft Excel 2007–365 Format", "Use ODF Format!"], "Use ODF Format!"),
    (".csv", ["Keep current format", "Use Text CSV Format!"], "Use Text CSV Format!"),
])
def test_windows_save_format_confirmation_offers_matching_button_first(extension, labels, expected):
    from grounder_tool.server.desktop_file_panel import windows_save_format_buttons

    buttons = [{"ref": f"u00:{index:03d}", "role": "button", "label": label} for index, label in enumerate(labels)]
    ranked, next_call = windows_save_format_buttons(buttons, extension)
    assert ranked[0]["label"] == expected
    assert next_call == {"tool": "act", "arguments": {"action": {"op": "click", "ref": ranked[0]["ref"]}}}


def test_save_as_path_extension_is_remembered_from_filename_field():
    from grounder.records import Element, Page
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.refs import SurfaceState

    core = GrounderCore.__new__(GrounderCore)
    core._save_as_requested_extension = {}
    page = Page("p", "uia://Save as", "windows", "Save as", [800, 600], [800, 600], [
        Element(0, "textbox", "File name:", node_id="filename"),
        Element(1, "button", "Save", node_id="save"),
        Element(2, "button", "Cancel", node_id="cancel"),
    ])
    core._remember_save_as_extension(SurfaceState("uia-save", "uia", "desktop.window"), page, "filename", {
        "op": "replace_text", "text": r"C:\bench\result.ods",
    })
    assert core._save_as_requested_extension == {"uia-save": ".ods"}


def test_save_panel_document_folder_derivation():
    from grounder.records import Cell, Collection, Element, Page, Row
    from grounder_tool.server.desktop_file_panel import file_panel_next_call, save_panel_document_folder

    goal = "In Preview, use the graphical File > Export dialog to export the open image as a PNG named orbit-copy.png into the same bench scratch folder."
    page = Page(
        "p", "ax://preview", "preview", "Export", [880, 448], [880, 448],
        [
            Element(0, "button", "Save", node_id="ax100", source="ax"),
            Element(1, "button", "Cancel", node_id="ax101", source="ax"),
        ],
        collections=[
            Collection("mac-1", "list", label="sidebar"),
            Collection("mac-2", "list", rows=[Row("macapps@1", cells=[Cell("items", "macapps")])]),
        ],
        document="file:///Users/testtt/bench-scratch/macapps/preview-export/orbit-master.png",
    )
    assert save_panel_document_folder(page, goal) == "/Users/testtt/bench-scratch/macapps/preview-export"
    batch = file_panel_next_call(page, goal)
    assert batch is not None
    assert batch["actions"][1]["text"] == "/Users/testtt/bench-scratch/macapps/preview-export"
    assert "same-folder" in batch["reason"]

    # No derivation without same-folder phrasing, without a save/export commit, or for explicit paths.
    assert save_panel_document_folder(page, "export the image as orbit-copy.png into ~/bench-scratch/macapps/preview-export.") == ""
    open_page = Page(
        "p", "ax://vlc", "vlc", "Open", [880, 448], [880, 448],
        [
            Element(0, "button", "Open", node_id="ax100", source="ax"),
            Element(1, "button", "Cancel", node_id="ax101", source="ax"),
        ],
        collections=[Collection("mac-1", "list", label="sidebar"), Collection("mac-2", "list")],
        document="file:///Users/testtt/bench-scratch/macapps/preview-export/orbit-master.png",
    )
    assert save_panel_document_folder(open_page, goal) == ""
    no_doc = Page(
        "p", "ax://preview", "preview", "Export", [880, 448], [880, 448],
        [
            Element(0, "button", "Save", node_id="ax100", source="ax"),
            Element(1, "button", "Cancel", node_id="ax101", source="ax"),
        ],
        collections=[Collection("mac-1", "list", label="sidebar"), Collection("mac-2", "list")],
    )
    assert save_panel_document_folder(no_doc, goal) == ""
    # Explicit goal paths still win over derivation.
    explicit = "export the image as orbit-copy.png into the same folder ~/bench-scratch/macapps/preview-export/orbit-copy.png"
    batch2 = file_panel_next_call(page, explicit)
    assert batch2 is not None and "bench-scratch" in batch2["actions"][1]["text"]


def test_save_panel_rename_state_detection():
    from grounder.records import Cell, Collection, Element, Page, Row
    from grounder_tool.server.desktop_file_panel import save_panel_rename_state

    def panel(name_value, document):
        return Page(
            "p", "ax://textedit", "textedit", "Save As", [880, 448], [880, 448],
            [
                Element(0, "button", "Save", node_id="ax100", source="ax"),
                Element(1, "button", "Cancel", node_id="ax101", source="ax"),
                Element(2, "textbox", "Name:", node_id="ax102", value=name_value, source="ax"),
            ],
            collections=[
                Collection("mac-1", "list", label="sidebar"),
                Collection("mac-2", "list", rows=[Row("macapps@1", cells=[Cell("items", "macapps")])]),
            ],
            document=document,
        )

    document = "file:///Users/testtt/bench-scratch/macapps/textedit-plain/cedar-memo.txt"
    # Extension-changing rename fires.
    state = save_panel_rename_state(panel("cedar-memo.rtf", document))
    assert state is not None and state[0].text == "Save"
    # Stem-changing rename fires.
    assert save_panel_rename_state(panel("walnut-memo", document)) is not None
    # Untouched document name does not fire, whether the panel shows the full name or only the stem.
    assert save_panel_rename_state(panel("cedar-memo.txt", document)) is None
    assert save_panel_rename_state(panel("cedar-memo", document)) is None
    # Bare stems never fire even when the panel hides the extension.
    assert save_panel_rename_state(panel("cedar-memo ", document)) is None
    # Open panels (no save commit) and missing documents never fire.
    open_document = ""
    assert save_panel_rename_state(panel("anything", open_document)) is None


def test_desktop_file_panel_receipt_overrides_unactionable_row_readback():
    from grounder.records import Cell, Collection, Element, Page, Row
    from grounder_tool.server.receipts import enrich_desktop_act_receipt
    from grounder_tool.server.refs import SurfaceState, commit_page

    state = SurfaceState("ax-vlc", adapter="ax", kind="desktop.window")
    page = Page(
        "p", "ax://vlc", "vlc", "Open Source", [880, 448], [880, 448],
        [
            Element(0, "button", "Open", node_id="ax100", source="ax", enabled=False),
            Element(1, "button", "Cancel", node_id="ax101", source="ax"),
        ],
        collections=[
            Collection("mac-1", "list", label="sidebar"),
            Collection("mac-2", "list", rows=[Row("copper-signal.wav@1", cells=[Cell("items", "copper-signal.wav")])]),
        ],
    )
    commit_page(state, page)
    out = enrich_desktop_act_receipt(
        {},
        {"status": "settled", "normalized_action": {"op": "click"}, "record_diff": None},
        state,
        page,
        "open copper-signal.wav from ~/bench-scratch/macapps/vlc-open-pause/incoming",
    )
    assert out["next_call"]["actions"][0] == {"op": "key", "chord": "CMD+SHIFT+G"}
    assert out["next_call"]["actions"][1]["text"] == "~/bench-scratch/macapps/vlc-open-pause/incoming/copper-signal.wav"


def test_new_modal_window_receipt_includes_ranked_actionable_controls():
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, commit_page

    parent = SurfaceState("uia-parent", adapter="uia", kind="desktop.window")
    dialog_page = Page(
        "dialog", "uia://Edit String", "windows", "Edit String", [420, 260], [420, 260],
        [
            Element(0, "button", "Close", node_id="close", chrome=True),
            Element(1, "textbox", "Value data:", node_id="data", value="", focused=True),
            Element(2, "button", "Cancel", node_id="cancel"),
            Element(3, "button", "OK", node_id="ok"),
        ],
    )
    dialog = SurfaceState("uia-dialog", adapter="uia", kind="desktop.window")
    commit_page(dialog, dialog_page)
    adapter = SimpleNamespace(
        _surfaces={
            "uia-parent": {"app": "regedit.exe", "handle": 101},
            "uia-dialog": {"app": "regedit.exe", "owner_handle": 101},
        },
        extract=lambda _sid: dialog_page,
    )
    core = object.__new__(GrounderCore)
    core.states = {"uia-parent": parent, "uia-dialog": dialog}
    core.adapters = {"uia": adapter}
    core._sync_surfaces = lambda: [{
        "id": "uia-dialog", "title": "Edit String", "app": "regedit.exe", "owner_handle": 101,
        "rect": [10, 10, 430, 270], "class_name": "#32770",
    }]

    opened = core.windows_opened_since({"uia-parent"}, parent_surface="uia-parent")
    assert len(opened) == 1
    assert [button["label"] for button in opened[0]["buttons"]] == ["OK", "Cancel", "Close"]
    # Buttons keep their own ranked list; controls carry only the non-button fields, without chrome.
    assert [control["label"] for control in opened[0]["controls"]] == ["Value data:"]
    assert opened[0]["controls"][0]["role"] == "textbox"
    assert "value" not in opened[0]["controls"][0]
    assert "enabled" not in opened[0]["controls"][0]
    assert all(control["ref"] for control in opened[0]["controls"])


def test_desktop_open_receipt_lists_other_running_apps():
    def fake_windows(**kwargs):
        return {"windows": [{"title": "scratch", "subrole": "AXStandardWindow", "focused": True, "main": True}]}

    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=lambda **kwargs: fixture_page(),
        action_runner=lambda **kwargs: {"ok": True},
        window_lister=fake_windows,
        app_lister=lambda: [
            {"app": "Stickies", "windows": ["Brass comets tick behind the violet curtain."]},
            {"app": "Notes", "windows": ["All on My Mac"]},
        ],
        open_timeout=0.1,
    )
    core = GrounderCore(adapter)
    out = core.open("Notes", detail="compact")
    assert "error" not in out, out
    apps = out["data"].get("apps")
    assert apps is not None, out["data"].keys()
    assert [entry["app"] for entry in apps] == ["Stickies", "Notes"]
    assert apps[0]["target"] == "Stickies"
    assert apps[0]["windows"] == ["Brass comets tick behind the violet curtain."]
    core.close()


def test_desktop_apps_cache_and_error_fallback():
    calls = []

    def lister():
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("enumeration failed")
        return [{"app": "Stickies", "windows": ["note"]}]

    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=lambda **kwargs: fixture_page(),
        app_lister=lister,
        open_timeout=0.1,
    )
    first = adapter.desktop_apps()
    assert first == [{"app": "Stickies", "target": "Stickies", "windows": ["note"]}]
    # Within the TTL the cached copy is served without re-calling the lister.
    assert adapter.desktop_apps() == first
    assert len(calls) == 1
    # After the TTL a failing enumeration falls back to the last good cache rather than erroring.
    adapter._desktop_apps_cache = (adapter._desktop_apps_cache[0] - 10.0, adapter._desktop_apps_cache[1])
    assert adapter.desktop_apps() == first
    core = GrounderCore(adapter)
    core.close()


def test_desktop_apps_empty_for_fixture_without_lister():
    adapter = AXAdapter(
        opener=lambda app: None,
        dumper=lambda **kwargs: fixture_page(),
        open_timeout=0.1,
    )
    # A fixture adapter must never enumerate real host applications.
    assert adapter.desktop_apps() == []
    core = GrounderCore(adapter)
    core.close()


def test_list_running_gui_apps_parses_system_events_output(monkeypatch):
    from grounder_tool.server import ax as ax_module

    sample = ("Contacts\x1e\x1fContacts\x1dMaps\x1e\x1fMaps\x1d"
              "Notes\x1e\x1fAll on My Mac – 39 notes\x1d"
              "Stickies\x1e\x1fBrass comets tick behind the violet curtain.\x1d"
              "Finder\x1e\x1d")

    class FakeProc:
        returncode = 0
        stdout = sample
        stderr = ""

    monkeypatch.setattr(ax_module.subprocess, "run", lambda *args, **kwargs: FakeProc())
    apps = ax_module.list_running_gui_apps()
    assert [entry["app"] for entry in apps] == ["Contacts", "Maps", "Notes", "Stickies", "Finder"]
    assert apps[2]["windows"] == ["All on My Mac – 39 notes"]
    assert apps[3]["windows"] == ["Brass comets tick behind the violet curtain."]
    assert apps[4]["windows"] == []


def test_list_running_gui_apps_fails_soft(monkeypatch):
    from grounder_tool.server import ax as ax_module

    class FakeProc:
        returncode = 1
        stdout = ""
        stderr = "not authorized"

    monkeypatch.setattr(ax_module.subprocess, "run", lambda *args, **kwargs: FakeProc())
    assert ax_module.list_running_gui_apps() == []


def _uia_state_and_page(checked=False, value=""):
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, commit_page, ref_for_element

    state = SurfaceState("uia-test", adapter="uia", kind="desktop.window")
    checkbox = Element(0, "checkbox", "Show playlist tree", node_id="n1", source="uia", checked=checked)
    combo = Element(1, "combobox", "Continue playback", node_id="n2", source="uia", value=value)
    page = Page("p", "uia://prefs", "prefs", "Simple Preferences", [800, 600], [800, 600], [checkbox, combo])
    commit_page(state, page)
    return state, page, ref_for_element(state, checkbox), ref_for_element(state, combo)


def test_committed_lines_committed_when_readback_confirms():
    from grounder_tool.server.receipts import uia_committed_lines

    state, _before, cb_ref, combo_ref = _uia_state_and_page(checked=False, value="Ask")
    # Post-act extraction: the toggle and the combo both adopted the new values.
    from grounder.records import Element, Page
    from grounder_tool.server.refs import commit_page

    after = Page("p2", "uia://prefs", "prefs", "Simple Preferences", [800, 600], [800, 600], [
        Element(0, "checkbox", "Show playlist tree", node_id="n1", source="uia", checked=True),
        Element(1, "combobox", "Continue playback", node_id="n2", source="uia", value="Always"),
    ])
    commit_page(state, after)
    steps = [{"status": "settled"}, {"status": "settled"}]
    actions = [
        {"op": "set_checked", "ref": cb_ref, "checked": True},
        {"op": "select_option", "ref": combo_ref, "values": ["Always"]},
    ]
    lines = uia_committed_lines(state, after, steps, actions)
    assert any('(committed)' in line and 'on' in line for line in lines), lines
    assert any('(committed)' in line and 'Always' in line for line in lines), lines


def test_committed_lines_not_applied_when_readback_shows_old_value():
    from grounder_tool.server.receipts import uia_committed_lines
    from grounder.records import Element, Page
    from grounder_tool.server.refs import commit_page

    state, _before, cb_ref, combo_ref = _uia_state_and_page(checked=False, value="Ask")
    # Silent discard: the post-act extraction still shows the old state.
    after = Page("p2", "uia://prefs", "prefs", "Simple Preferences", [800, 600], [800, 600], [
        Element(0, "checkbox", "Show playlist tree", node_id="n1", source="uia", checked=False),
        Element(1, "combobox", "Continue playback", node_id="n2", source="uia", value="Ask"),
    ])
    commit_page(state, after)
    steps = [{"status": "settled"}, {"status": "settled"}]
    actions = [
        {"op": "set_checked", "ref": cb_ref, "checked": True},
        {"op": "select_option", "ref": combo_ref, "values": ["Always"]},
    ]
    lines = uia_committed_lines(state, after, steps, actions)
    assert any('(not applied: still off)' in line for line in lines), lines
    assert any('(not applied: still "Ask")' in line for line in lines), lines
    assert not any('(committed)' in line for line in lines), lines


def test_committed_lines_dispatched_when_no_readback():
    from grounder_tool.server.receipts import uia_committed_lines
    from grounder.records import Page
    from grounder_tool.server.refs import commit_page

    state, _before, cb_ref, combo_ref = _uia_state_and_page(checked=False, value="Ask")
    # Window recreation / element vanished: post-act extraction has no matching elements.
    after = Page("p2", "uia://prefs", "prefs", "Simple Preferences", [800, 600], [800, 600], [])
    commit_page(state, after)
    steps = [{"status": "settled"}, {"status": "settled"}]
    actions = [
        {"op": "set_checked", "ref": cb_ref, "checked": True},
        {"op": "select_option", "ref": combo_ref, "values": ["Always"]},
    ]
    lines = uia_committed_lines(state, after, steps, actions)
    assert len(lines) == 2, lines
    assert all('(dispatched, not read back)' in line for line in lines), lines


def test_uia_ocr_result_shape_and_single_line_unwrap() -> None:
    # The PowerShell ConvertTo-Json output unwraps a single-element lines array into a bare object;
    # the adapter must re-wrap it and convert boxes into click-ready frame units.
    from grounder_tool.server.visual import ocr_lines_in_frame_units

    frame = {"backing_scale": [2.0, 2.0], "capture_offset": [100.0, 50.0]}
    raw = [{"text": "Hello", "box": [20, 40, 60, 10]}]
    lines = ocr_lines_in_frame_units(raw, frame)
    assert len(lines) == 1
    assert lines[0]["text"] == "Hello"
    # x: 100 + 20/2 = 110, y: 50 + 40/2 = 70, w: 30, h: 5
    assert lines[0]["box"] == [110.0, 70.0, 30.0, 5.0]
    assert lines[0]["center"] == [125.0, 72.5]


def test_uia_adapter_declares_ocr_capability() -> None:
    import grounder_tool.server.uia as uia_mod

    assert uia_mod.UIA_CAPABILITIES.get("ocr") is True
    assert "OcrEngine" in uia_mod.UIA_OCR_POWERSHELL


def test_uia_ocr_blank_capture_detection() -> None:
    import io

    from grounder_tool.server.uia import _capture_is_uniform, _upscale_png
    from PIL import Image

    black = Image.new("RGB", (200, 100), (0, 0, 0))
    buf = io.BytesIO()
    black.save(buf, "PNG")
    assert _capture_is_uniform(buf.getvalue()) is True

    noisy = Image.new("RGB", (200, 100), (255, 255, 255))
    for x in range(50, 150):
        noisy.putpixel((x, 50), (0, 0, 0))
    buf2 = io.BytesIO()
    noisy.save(buf2, "PNG")
    assert _capture_is_uniform(buf2.getvalue()) is False

    scaled = _upscale_png(buf2.getvalue(), 2.0)
    assert scaled is not None
    with Image.open(io.BytesIO(scaled)) as image:
        assert image.size == (400, 200)


def test_ax_act_receipt_survives_unchanged_controls_sentinel():
    """r86 Mac A/B: the uia delta-slimmer's "unchanged" controls string reached the ax receipt and
    crashed 55 act calls with 'str' object has no attribute 'get' in desktop_handles."""
    from grounder.records import Element, Page
    from grounder_tool.server.receipts import enrich_desktop_act_receipt
    from grounder_tool.server.refs import SurfaceState, commit_page

    state = SurfaceState("ax-test", "ax", "desktop.window")
    page = Page("p", "ax://test", "test", "Test", [800, 600], [800, 600], [Element(0, "pushbutton", "OK", node_id="ax1")])
    commit_page(state, page)
    out = enrich_desktop_act_receipt(
        {},
        {"status": "settled", "normalized_action": {"op": "click"}, "post_state": {"title": "Test", "controls": "unchanged"}},
        state,
        page,
    )
    assert isinstance(out, dict)


def test_ax_act_post_state_is_not_delta_slimmed():
    """The consecutive-duplicate post_state slimming was measured on uia only; ax keeps main's full post_state."""
    import inspect
    from grounder_tool.server.core import GrounderCore

    source = inspect.getsource(GrounderCore)
    assert 'if state.adapter == "uia":\n                data["post_state"] = self._desktop_post_state_deduped(state, page)' in source
    assert 'data["post_state"] = compact_post_state(' in source
