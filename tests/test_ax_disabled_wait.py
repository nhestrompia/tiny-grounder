import pytest

from grounder_tool.server import core as core_module
from test_ax_round2_speed import World, dispatched_ops, el, make, raw_page, ref


@pytest.fixture
def setup(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(core_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(core_module.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(core_module, "AX_DISABLED_WAIT_SECONDS", 1.0)
    monkeypatch.setattr(core_module, "AX_DISABLED_POLL_SECONDS", 0.25)
    page = raw_page("Progress", [el(0, "button", "Done", "AXButton", [0.5, 0.5, 0.1, 0.05], active_region=True, enabled=False)])
    world = World("Disk Utility", page)
    core, _, surface = make(world)
    core.snapshot(surface)
    yield core, world, surface, clock
    core.close()


def click(core, surface, target):
    return core.act({"op": "click", "ref": target}, detail="compact")


def test_timeout_then_immediate_retry_observes_and_returns_without_wait(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    assert click(core, surface, target)["error"]["code"] == "disabled"
    assert clock[0] == 101
    before = world.dumps
    out = click(core, surface, target)
    assert out["error"]["code"] == "disabled"
    assert world.dumps > before and clock[0] == 101
    assert not dispatched_ops(world)


def test_expiry_and_changed_state_require_full_wait(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    click(core, surface, target)
    clock[0] += 3
    click(core, surface, target)
    assert clock[0] == 105
    world.state["title"] = "Changed"
    click(core, surface, target)
    assert clock[0] == 106


def test_eventual_enable_dispatches(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    original = world.dump

    def dump(**kwargs):
        if clock[0] >= 100.5:
            world.state["elements"][0]["enabled"] = True
        return original(**kwargs)

    core._adapter(core.states[surface]).dumper = dump
    assert "error" not in click(core, surface, target)
    assert "click" in dispatched_ops(world)


def test_replacement_during_poll_fails_closed(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    original = world.dump

    def dump(**kwargs):
        if clock[0] >= 100.25:
            world.state["elements"][0]["text"] = "Different"
            world.state["elements"][0]["enabled"] = True
        return original(**kwargs)

    core._adapter(core.states[surface]).dumper = dump
    assert click(core, surface, target)["error"]["code"] == "stale_ref"
    assert not dispatched_ops(world)


def test_explicit_wait_invalidates_timeout(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    click(core, surface, target)
    result = core.wait_for(surface, {"text_present": "Done"}, timeout_ms=0)
    assert "error" not in result
    click(core, surface, target)
    assert clock[0] == 102


def test_intervening_action_invalidates_timeout(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    click(core, surface, target)
    core.act({"op": "key", "chord": "Escape"}, detail="compact")
    click(core, surface, target)
    assert clock[0] >= 102
    assert "key" in dispatched_ops(world)


def test_strict_batch_rejects_rebinding_during_poll(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    original = world.dump

    def dump(**kwargs):
        if clock[0] >= 100.25:
            world.state["elements"][0]["id"] = 1
            world.state["elements"][0]["enabled"] = True
        return original(**kwargs)

    core._adapter(core.states[surface]).dumper = dump
    out = core.act([{"op": "click", "ref": target}], detail="compact")
    assert out["data"]["steps"][0]["error"]["code"] == "stale_ref"
    assert not dispatched_ops(world)


def test_ambiguous_target_during_poll_fails_closed(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    original = world.dump

    def dump(**kwargs):
        if clock[0] >= 100.25 and len(world.state["elements"]) == 1:
            duplicate = dict(world.state["elements"][0], id=1)
            world.state["elements"].append(duplicate)
        return original(**kwargs)

    core._adapter(core.states[surface]).dumper = dump
    assert click(core, surface, target)["error"]["code"] == "stale_ref"
    assert not dispatched_ops(world)


def test_retry_after_enable_does_not_use_timeout_as_authority(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    click(core, surface, target)
    world.state["elements"][0]["enabled"] = True
    out = click(core, surface, target)
    assert "error" not in out
    assert "click" in dispatched_ops(world)


def test_failure_during_recheck_cannot_suppress_a_later_wait(setup, monkeypatch):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    assert click(core, surface, target)["error"]["code"] == "disabled"

    def fail(**kwargs):
        raise core_module.AdapterError("unavailable", "observation failed")

    with monkeypatch.context() as m:
        m.setattr(core._adapter(core.states[surface]), "dumper", fail)
        assert click(core, surface, target)["error"]["code"] == "unavailable"
    assert click(core, surface, target)["error"]["code"] == "disabled"
    assert clock[0] == 102 and not dispatched_ops(world)


def test_progress_during_first_wait_keeps_second_wait_available(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    original = world.dump

    def dump(**kwargs):
        if clock[0] >= 100.5:
            world.state["title"] = "Next step"
        return original(**kwargs)

    core._adapter(core.states[surface]).dumper = dump
    assert click(core, surface, target)["error"]["code"] == "disabled"
    assert click(core, surface, target)["error"]["code"] == "disabled"
    assert clock[0] == 102 and not dispatched_ops(world)


def test_explicit_timed_pause_allows_new_wait(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    assert click(core, surface, target)["error"]["code"] == "disabled"
    pause = core.act({"op": "wait", "surface": surface, "ms": 100})
    assert "error" not in pause
    assert click(core, surface, target)["error"]["code"] == "disabled"
    assert clock[0] == pytest.approx(102.1)
    assert not dispatched_ops(world)


def test_unknown_dispatch_clears_previous_timeout(setup):
    core, world, surface, clock = setup
    target = ref(core, surface, "ax0")
    assert click(core, surface, target)["error"]["code"] == "disabled"

    def fail_after_input(*args):
        raise core_module.AdapterError("unavailable", "helper disconnected")

    world.on_action = fail_after_input
    assert core.act({"op": "key", "chord": "Escape"})["error"]["code"] == "unavailable"
    assert click(core, surface, target)["error"]["code"] == "disabled"
    assert clock[0] >= 102 and dispatched_ops(world) == ["key"]
