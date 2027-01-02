"""Transfers require unambiguous identity and observed selection."""
import pytest
from tests.test_ax_round2_speed import _finder_world, make

@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.time.sleep", lambda _: None)
    world = _finder_world()
    core, adapter, surface = make(world)
    yield core, world, adapter, surface
    core.close()

def act(core, names, destination="Docs", op="copy_files"):
    return core.act({"op": op, "names": names, "destination": destination})

def test_mismatched_extension_does_not_copy(setup):
    core, world, _, _ = setup
    world.model["files"]["Work"] = ["a.log", "Docs"]
    world.on_action(world, {"op": "noop"}, None)
    assert "error" in act(core, ["a.txt"])
    assert not world.model["clipboard"]

def test_duplicate_aliases_do_not_copy(setup):
    core, world, _, _ = setup
    assert "error" in act(core, ["b", "b.md"])
    assert not world.model["clipboard"]

def test_missing_destination_preflight(setup):
    core, world, _, _ = setup
    assert "error" in act(core, ["a.txt"], "missing")
    assert "error" in act(core, ["a.txt"], "..")
    assert not world.model["clipboard"]

def test_existing_destination_stops_before_paste(setup):
    core, world, _, _ = setup
    world.model["files"]["Docs"] = ["a.txt"]
    assert "error" in act(core, ["a.txt"])
    assert not any(a.get("chord") in {"cmd+v", "cmd+option+v"} for a, _ in world.actions)

def test_unknown_selection_stops_copy(setup, monkeypatch):
    core, world, adapter, _ = setup
    original = adapter._finder_items
    def unknown(page):
        result = original(page)
        for item in result.values():
            if item is not None and item.text == "a.txt":
                item.selected = None
        return result
    monkeypatch.setattr(adapter, "_finder_items", unknown)
    assert "error" in act(core, ["a.txt"])
    assert not world.model["clipboard"]

def test_valid_copy_reports_arrival(setup):
    core, world, _, _ = setup
    report = act(core, ["a.txt"])["data"]["file_op"]
    assert report["transferred"] == ["a.txt"]
    assert world.model["files"]["Docs"] == ["a.txt"]


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_observed_move_halts_dependent_steps_without_replaying(setup, detail):
    core, world, _, _ = setup
    result = core.act([
        {"op": "move_files", "names": ["a.txt"], "destination": "Docs"},
        {"op": "key", "chord": "escape"},
        {"op": "snapshot"},
    ], detail=detail)
    data = result["data"]
    assert data["status"] == "stopped" and data["stopped_at"] == 0
    assert data["then"] == {"skipped": "batch stopped"}
    report = data["steps"][0]["file_op"]
    assert report["observed_arrivals"] == report["unverified"] == ["a.txt"]
    assert not report["transferred"]
    assert [a["chord"] for a, _ in world.actions if a["op"] == "key"] == [
        "cmd+c", "cmd+down", "cmd+option+v"
    ]


def test_transfer_does_not_infer_an_explicit_extension_from_a_bare_stem(setup):
    core, world, _, _ = setup
    world.model["files"]["Work"] = ["a", "Docs"]
    world.on_action(world, {"op": "noop"}, None)
    assert act(core, ["a.txt"])["error"]["code"] == "action_failed"
    assert not world.model["clipboard"]


@pytest.mark.parametrize("defect", ["truncated", "no_listing", "sidebar_only"])
def test_unknown_destination_listing_cannot_establish_absence(setup, defect):
    core, world, _, _ = setup
    original = world.on_action

    def incomplete(w, action, node):
        original(w, action, node)
        if action.get("chord") == "cmd+down":
            if defect == "truncated":
                w.state["_grounder_partial_tree"] = True
            else:
                w.state["collections"] = w.state["collections"][:int(defect == "sidebar_only")]

    world.on_action = incomplete
    assert act(core, ["a.txt"])["error"]["code"] == "action_failed"
    assert not any(action.get("chord") == "cmd+v" for action, _ in world.actions)


def test_same_observations_cover_preflight_and_arrival(setup):
    core, world, _, _ = setup
    before = world.dumps
    receipt = act(core, ["a.txt"])["data"]["file_op"]
    assert receipt["transferred"] == ["a.txt"]
    # Two core walks and five composite walks (source, selection, child,
    # destination before paste, destination after paste).
    assert world.dumps - before == 7


@pytest.mark.parametrize("folder", ["Work", "Docs"])
def test_unaddressable_listing_row_blocks_transfer(setup, folder):
    core, world, _, _ = setup
    original = world.on_action
    world.model["files"]["Docs"] = ["a.txt"]

    def omit_action(w, action, node):
        original(w, action, node)
        if w.model["folder"] == folder:
            w.state["collections"][-1]["rows"][0]["actions"] = []

    world.on_action = omit_action
    omit_action(world, {"op": "noop"}, None)
    assert act(core, ["a.txt"])["error"]["code"] == "action_failed"
    assert not any(action.get("chord") == "cmd+v" for action, _ in world.actions)
    if folder == "Work":
        assert not world.actions
