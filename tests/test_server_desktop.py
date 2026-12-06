from __future__ import annotations

import json
from pathlib import Path

import pytest

from grounder.extract.ax import page_from_dump
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server import compat_v1

FIXTURES = Path(__file__).parent / "fixtures" / "ax"


def fixture_page(name: str = "table_headers.json"):
    raw = json.loads((FIXTURES / name).read_text())
    return page_from_dump(raw, f"ax-{name}", "fixture")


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
