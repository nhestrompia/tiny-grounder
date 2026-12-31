"""Foreground inventory is sampled once and drives safe implicit action routing."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from grounder_tool.server import uia
from tests.test_server_action_batch import _uia_batch_core


def inventory(monkeypatch, infos, foreground):
    adapter = object.__new__(uia.UIAutomationAdapter)
    adapter._surfaces = {}
    adapter._last_pages = {}
    adapter._last_uia_elements = {}
    adapter.declared_apps = set()
    adapter._scan_surface_infos = lambda: infos
    monkeypatch.setattr(uia, "shell_folder_paths_by_hwnd", lambda: {})
    get_foreground = Mock(side_effect=foreground) if isinstance(foreground, (list, Exception)) else Mock(return_value=foreground)
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(GetForegroundWindow=get_foreground))
    return adapter, get_foreground


def active(surfaces):
    return [surface["id"] for surface in surfaces if surface["active"]]


def test_empty_inventory_skips_foreground_lookup(monkeypatch):
    adapter, foreground = inventory(monkeypatch, [], 0)
    assert adapter.surfaces() == []
    foreground.assert_not_called()


def test_foreground_is_sampled_once_for_whole_inventory(monkeypatch):
    adapter, foreground = inventory(monkeypatch, [{"handle": 1}, {"handle": 2}], [1, 2])
    assert active(adapter.surfaces()) == ["uia-1"]
    assert foreground.call_count == 1
    assert active(adapter.surfaces()) == ["uia-2"]
    assert foreground.call_count == 2


@pytest.mark.parametrize("foreground", [0, RuntimeError("unavailable")])
def test_missing_foreground_never_activates_unpaired_window(monkeypatch, foreground):
    adapter, query = inventory(monkeypatch, [{"handle": 1}, {"handle": 2}], foreground)
    assert active(adapter.surfaces()) == []
    assert query.call_count == 1


@pytest.mark.parametrize("foreground,expected", [(0, []), (10, ["uia-11"]), (11, ["uia-11"]), (20, ["uia-20"])])
def test_hosted_windows_and_taskbar(monkeypatch, foreground, expected):
    infos = [
        {"handle": 10, "paired_core_handle": 11},
        {"handle": 11, "paired_frame_handle": 10},
        {"handle": 20, "auxiliary": "taskbar"},
    ]
    adapter, query = inventory(monkeypatch, infos, foreground)
    surfaces = adapter.surfaces()
    assert active(surfaces) == expected
    assert next(item for item in surfaces if item["id"] == "uia-20")["auxiliary"] == "taskbar"
    assert query.call_count == 1


def test_implicit_key_uses_pin_when_foreground_unknown_then_follows_switch(monkeypatch):
    inventory_adapter, query = inventory(monkeypatch, [{"handle": 1}, {"handle": 2}], 0)
    core, adapter = _uia_batch_core()
    adapter.pages["uia-2"] = adapter.pages["uia-1"]
    adapter.list_surfaces = inventory_adapter.surfaces
    try:
        result = core.act({"op": "key", "chord": "TAB"})
        assert result["error"]["code"] == "ambiguous_surface", result
        assert adapter.dispatched == []

        core._last_resolved_surface_id = "uia-1"
        result = core.act({"op": "key", "chord": "TAB"})
        assert "error" not in result, result
        assert adapter.dispatched[-1]["surface"] == "uia-1"

        query.return_value = 2
        result = core.act({"op": "key", "chord": "TAB"})
        assert "error" not in result, result
        assert [event["surface"] for event in adapter.dispatched] == ["uia-1", "uia-2"]
    finally:
        core.close()
