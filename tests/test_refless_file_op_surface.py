"""Ref-less File Explorer composites go to the Explorer window, not the desktop shell holding foreground."""

from __future__ import annotations

from grounder_tool.server.core import GrounderCore


def _core(monkeypatch, infos, pinned=""):
    core = GrounderCore.__new__(GrounderCore)
    core._last_resolved_surface_id = pinned
    monkeypatch.setattr(GrounderCore, "_sync_surfaces", lambda self: infos)
    return core


def _info(sid, cls, active=False):
    return {"id": sid, "adapter": "uia", "class_name": cls, "active": active}


def test_desktop_foreground_routes_to_the_only_explorer(monkeypatch):
    core = _core(monkeypatch, [_info("uia-1", "Progman", active=True), _info("uia-2", "CabinetWClass")])
    assert core._refless_file_op_surface() == "uia-2"


def test_desktop_foreground_prefers_the_pinned_explorer(monkeypatch):
    infos = [_info("uia-1", "WorkerW", active=True), _info("uia-2", "CabinetWClass"), _info("uia-3", "CabinetWClass")]
    assert _core(monkeypatch, infos, pinned="uia-3")._refless_file_op_surface() == "uia-3"
    assert _core(monkeypatch, infos, pinned="uia-9")._refless_file_op_surface() is None


def test_explorer_or_app_foreground_is_left_alone(monkeypatch):
    explorer_active = [_info("uia-2", "CabinetWClass", active=True), _info("uia-3", "CabinetWClass")]
    assert _core(monkeypatch, explorer_active)._refless_file_op_surface() is None
    app_active = [_info("uia-4", "Notepad", active=True), _info("uia-2", "CabinetWClass")]
    assert _core(monkeypatch, app_active)._refless_file_op_surface() is None


def test_no_explorer_window_means_no_rerouting(monkeypatch):
    assert _core(monkeypatch, [_info("uia-1", "Progman", active=True)])._refless_file_op_surface() is None
