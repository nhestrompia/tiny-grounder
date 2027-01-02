"""Measure redundant enumeration while exercising the actual dispatch guard."""
from unittest.mock import patch

from grounder_tool.server.refs import ref_for_element
from tests.test_server_action_batch import _uia_batch_core, base_elements, make_page


def test_pinned_keys_refresh_before_input_without_repeating_target_discovery():
    core, adapter = _uia_batch_core()
    try:
        state = core.states["uia-1"]
        click = {"op": "click", "ref": ref_for_element(state, state.page.elements[0])}
        key = {"op": "key", "chord": "CTRL+S"}
        with patch.object(adapter, "list_surfaces", wraps=adapter.list_surfaces) as inventory:
            at_dispatch = []
            adapter.effect = lambda *args: at_dispatch.append(inventory.call_count)
            data = core.act([click, key, key], detail="compact")["data"]
        assert data["status"] == "completed"
        assert [x["surface"] for x in adapter.dispatched] == ["uia-1"] * 3
        assert inventory.call_count <= 9
        assert 0 < at_dispatch[0] < at_dispatch[1] < at_dispatch[2]
    finally:
        core.close()


def test_closed_pin_blocks_key_even_when_a_different_window_has_focus(monkeypatch):
    core, adapter = _uia_batch_core()
    try:
        state = core.states["uia-1"]
        click = {"op": "click", "ref": ref_for_element(state, state.page.elements[0])}
        prepare = core._prepare_action

        def close_before_key(surface, revision, action, **kwargs):
            if action["op"] == "key":
                adapter.pages = {"uia-2": make_page(base_elements())}
            return prepare(surface, revision, action, **kwargs)

        monkeypatch.setattr(core, "_prepare_action", close_before_key)
        monkeypatch.setattr(adapter, "surface_alive", lambda sid: sid in adapter.pages, raising=False)
        out = core.act([click, {"op": "key", "chord": "ENTER"}])
        assert out["data"]["steps"][1]["error"]["code"] == "unknown_surface"
        assert [x["surface"] for x in adapter.dispatched] == ["uia-1"]
    finally:
        core.close()


def test_key_follows_only_adapter_certified_migration_of_the_same_state(monkeypatch):
    core, adapter = _uia_batch_core()
    try:
        state = core.states["uia-1"]
        click = {"op": "click", "ref": ref_for_element(state, state.page.elements[0])}
        prepare = core._prepare_action

        def migrate(surface, revision, action, **kwargs):
            if action["op"] == "key":
                adapter.pages = {"uia-2": adapter.pages.pop("uia-1")}
                monkeypatch.setattr(adapter, "canonical_surface", lambda sid: "uia-2", raising=False)
            return prepare(surface, revision, action, **kwargs)

        monkeypatch.setattr(core, "_prepare_action", migrate)
        out = core.act([click, {"op": "key", "chord": "ENTER"}])
        assert core.states["uia-2"] is state
        assert out["data"]["status"] == "completed"
        assert [x["surface"] for x in adapter.dispatched] == ["uia-1", "uia-2"]
    finally:
        core.close()
