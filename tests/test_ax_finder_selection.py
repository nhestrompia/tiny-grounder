"""Finder selection retries use current UI state and never replay a transfer."""
import pytest

from grounder_tool.server.adapter import AdapterError
from tests.test_ax_round2_speed import _finder_world, make


@pytest.fixture
def finder(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.time.sleep", lambda _: None)
    world = _finder_world()
    world.model["selected"] = {"a.txt"}
    world.on_action(world, {"op": "noop"}, None)
    core, adapter, surface = make(world)
    try:
        yield core, world, adapter, surface
    finally:
        core.close()


def move(core):
    return core.act({"op": "move_files", "names": ["a.txt", "b.md"], "destination": "Docs"})


def test_partial_selection_finishes_with_only_the_missing_item_and_checks_arrival(finder, monkeypatch):
    core, world, adapter, _ = finder
    original = adapter._finder_items
    destination_reads = []

    def track(page):
        if page.title == "Docs":
            destination_reads.append(page)
        return original(page)

    monkeypatch.setattr(adapter, "_finder_items", track)
    result = move(core)
    assert result["data"]["file_op"]["observed_arrivals"] == ["a.txt", "b.md"]
    assert result["data"]["file_op"]["unverified"] == ["a.txt", "b.md"]
    selected = [(node, a.get("additive")) for a, node in world.actions if a["op"] == "select"]
    assert selected == [("ax2", True), ("ax3", None)]
    assert world.model["files"]["Docs"] == ["a.txt", "b.md"]
    assert len(destination_reads) == 3  # preflight, arrival, and report


def test_partial_selection_loses_an_item_and_stops_before_copy(finder):
    core, world, _, _ = finder
    original = world.on_action

    def forget(w, action, node):
        if action.get("additive"):
            w.model["selected"].clear()
        return original(w, action, node)

    world.on_action = forget
    result = move(core)
    assert result["error"]["code"] == "action_failed"
    assert world.model["clipboard"] == []
    assert not any(a["op"] == "key" for a, _ in world.actions)


def test_disappearing_item_after_deselect_is_not_silently_removed_from_transfer(finder):
    core, world, _, _ = finder
    original = world.on_action
    world.model["selected"] = {"Docs"}
    original(world, {"op": "noop"}, None)

    def removed(w, action, node):
        if action.get("chord") == "cmd+option+a":
            w.model["files"]["Work"].remove("a.txt")
        return original(w, action, node)

    world.on_action = removed
    result = move(core)
    assert result["error"]["code"] == "action_failed"
    assert "a.txt" in result["error"]["detail"]
    assert world.model["clipboard"] == []


def test_occluded_group_exposes_inspection_only_and_cannot_replay(finder):
    core, world, _, surface = finder

    def refuse(w, action, node):
        raise AdapterError("invalid_bounds", "the referenced element is covered by another window of the same application; next: inspect", pre_dispatch=True)

    world.on_action = refuse
    error = move(core)["error"]
    assert error["code"] == "invalid_bounds"
    call = error["recovery"]["next_call"]
    assert call == {"tool": "snapshot", "arguments": {"surface": surface}}
    assert core.snapshot(**call["arguments"])["kind"] == "snapshot"
    assert error["recovery"]["dispatched"] == "unknown"
    assert len(world.actions) == 1


def test_ambiguous_folder_edit_failure_is_not_replayed(finder):
    core, world, _, _ = finder
    original = world.on_action

    def fail(w, action, node):
        if action["op"] == "type":
            raise AdapterError("action_failed", "focused editor went away")
        return original(w, action, node)

    world.on_action = fail
    error = core.act({"op": "new_folder", "name": "Folder"})["error"]
    assert error["code"] == "action_failed"
    assert [a["op"] for a, _ in world.actions] == ["key", "type"]


def test_partial_view_after_extension_stops_before_transfer(finder):
    core, world, _, _ = finder
    original = world.on_action

    def truncate(w, action, node):
        original(w, action, node)
        if action.get("additive"):
            w.state["collections"][-1]["coverage"]["complete"] = False

    world.on_action = truncate
    result = move(core)
    assert result["error"]["code"] == "action_failed"
    assert world.model["clipboard"] == []
