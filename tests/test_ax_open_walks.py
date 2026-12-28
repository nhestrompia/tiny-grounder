"""Readiness walks are handed off within one open call, never to a later snapshot."""

from types import SimpleNamespace

import pytest

from grounder.extract.ax import AxdumpError
from grounder.records import Element, Page
from grounder_tool.server import ax as ax_module, snapshot_first
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.core import GrounderCore


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    def wait(predicate, timeout, *, interval=0.1):
        deadline = now[0] + timeout
        while True:
            value = predicate()
            if value:
                return value
            if now[0] >= deadline:
                return None
            sleep(min(interval, deadline - now[0]))

    monkeypatch.setattr(snapshot_first, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    monkeypatch.setattr(snapshot_first, "wait_until", wait)
    monkeypatch.setattr(ax_module, "wait_until", wait)
    return now


class World:
    def __init__(self, *, title="Fixture", failures=0, metadata=True):
        self.dumps = 0
        self.title = title
        self.failures = failures
        self.metadata = metadata
        self.label = "Ready"
        self.adapter = AXAdapter(
            opener=lambda app: None, dumper=self.dump,
            action_runner=lambda **kwargs: {"ok": True}, open_timeout=0.3,
        )

    def dump(self, **kwargs):
        self.dumps += 1
        if self.dumps <= self.failures:
            raise RuntimeError("not observable yet")
        if self.metadata:
            walk = f"walk-{self.dumps}"
            self.adapter._helper_cache_local.metadata = {"walk": walk}
            self.adapter._active_walk = walk
        return Page("p", "ax://fixture", "fixture", self.title, [800, 600], [800, 600], [
            Element(1, "button", self.label, tag="AXButton", source="ax"),
        ])


@pytest.mark.parametrize("stability", ["quick", "standard"])
@pytest.mark.parametrize("title,old_count,new_count", [("Fixture", 2, 1), ("", 3, 2)])
def test_first_open_removes_one_dump_and_preserves_settling(stability, title, old_count, new_count, clock):
    observed = []
    for optimized in (False, True):
        world = World(title=title)
        if not optimized:
            world.adapter.open_app_with_snapshot = None
        core = GrounderCore(world.adapter)
        start = clock[0]
        state, reused = core._open_explicit_state({"app": "Fixture"}, "current", stability)
        observed.append((world.dumps, clock[0] - start, state.page.elements[0].node_id, state.revision))
        assert not reused
        assert state.extracted_at_mutation == state.mutations == 0
        assert world.adapter._last_pages[state.id] is state.page
        assert world.adapter.cached_action_available(state.id, "ax1")
        assert world.adapter._surfaces[state.id]["cache_walk"] == f"walk-{world.dumps}"
        core.close()
    assert [item[0] for item in observed] == [old_count, new_count]
    assert observed[0][1] == pytest.approx(observed[1][1])
    assert observed[0][2:] == observed[1][2:]


def test_direct_open_and_standalone_snapshots_still_walk():
    world = World()
    surface = world.adapter.open_target("app", "Fixture")
    assert world.dumps == 1
    assert surface not in world.adapter._last_pages
    world.adapter.snapshot(surface)
    assert world.dumps == 2
    core = GrounderCore(world.adapter)
    core.open({"app": "Fixture"})
    before = world.dumps
    assert "error" not in core.snapshot(surface)
    assert world.dumps == before + 1
    core.close()


def test_retry_success_keeps_only_the_successful_walk():
    world = World(failures=1)
    core = GrounderCore(world.adapter)
    state, _ = core._open_explicit_state({"app": "Fixture"}, "current")
    assert world.dumps == 2
    assert world.adapter._surfaces[state.id]["cache_walk"] == "walk-2"
    assert state.page.elements[0].node_id == "ax1"
    core.close()


def test_failed_open_does_not_register_or_export_a_readiness_page():
    world = World(failures=100)
    core = GrounderCore(world.adapter)
    with pytest.raises(AdapterError, match="not observable yet") as error:
        core._open_explicit_state({"app": "Fixture"}, "current")
    assert error.value.code == "open_failed"
    assert world.dumps == 3
    assert not world.adapter.surfaces()
    world.failures = 0
    core._open_explicit_state({"app": "Fixture"}, "current")
    assert world.dumps == 4
    core.close()


def test_readiness_does_not_hide_an_empty_loading_window():
    world = World()
    dump = world.dump

    def loading(**kwargs):
        page = dump(**kwargs)
        if world.dumps == 1:
            page.elements.clear()
        return page

    world.adapter.dumper = loading
    core = GrounderCore(world.adapter)
    state, _ = core._open_explicit_state({"app": "Fixture"}, "current")
    assert state.page.elements[0].text == "Ready"
    assert world.dumps == 2
    core.close()


def test_intervening_walk_does_not_revive_the_readiness_generation(monkeypatch):
    world = World()
    register = world.adapter._register
    other = register("Other")

    def with_intervening_walk(app):
        surface = register(app)
        world.adapter.snapshot(other)
        world.label = "Changed after another walk"
        return surface

    monkeypatch.setattr(world.adapter, "_register", with_intervening_walk)
    core = GrounderCore(world.adapter)
    state, _ = core._open_explicit_state({"app": "Fixture"}, "current")
    assert world.dumps == 3
    assert state.page.elements[0].text == "Changed after another walk"
    assert world.adapter._surfaces[state.id]["cache_walk"] == "walk-3"
    assert world.adapter._active_walk == "walk-3"
    core.close()


def test_first_walk_time_is_included_in_expensive_surface_estimate(monkeypatch):
    world = World()
    times = iter((1.0, 5.5))
    monkeypatch.setattr(ax_module, "time", SimpleNamespace(perf_counter=lambda: next(times)))
    core = GrounderCore(world.adapter)
    state, _ = core._open_explicit_state({"app": "Fixture"}, "current")
    assert state.extraction_ms_worst == pytest.approx(4500)
    core.close()


def test_settling_failure_keeps_normal_error_and_invalidates_generation():
    world = World(title="")
    dump = world.dump

    def fail_after_readiness(**kwargs):
        if world.dumps:
            world.dumps += 1
            raise AxdumpError("unavailable: window closed", 3)
        return dump(**kwargs)

    world.adapter.dumper = fail_after_readiness
    core = GrounderCore(world.adapter)
    with pytest.raises(AdapterError, match="window closed") as error:
        core._open_explicit_state({"app": "Fixture"}, "current")
    assert error.value.code == "unavailable"
    assert world.dumps == 2
    assert world.adapter._active_walk == ""
    core.close()


def test_invalid_stability_cannot_export_an_unused_readiness_page():
    world = World()
    core = GrounderCore(world.adapter)
    failed = core.open({"app": "Fixture"}, stability="invalid")
    assert failed["error"]["code"] == "invalid_argument"
    assert world.dumps == 1
    surface = world.adapter.surfaces()[0]["id"]
    world.adapter.snapshot(surface)
    assert world.dumps == 2
    core.close()


def test_walkless_handoff_clears_previous_generation():
    world = World(metadata=False)
    world.adapter._helper_cache_local.metadata = {"walk": "stale"}
    world.adapter._active_walk = "stale"
    surface, page, _ = world.adapter.open_app_with_snapshot("Fixture")
    assert world.dumps == 1
    assert page.elements[0].node_id == "ax1"
    assert not world.adapter.cached_action_available(surface, "ax1")
    assert world.adapter._active_walk == ""


def test_existing_app_and_exact_window_keep_their_walks():
    world = World()
    core = GrounderCore(world.adapter)
    state, _ = core._open_explicit_state({"app": "Fixture"}, "current")
    world.adapter._reopened_apps.add("Fixture")
    before = world.dumps
    reopened, _ = core._open_explicit_state({"app": "Fixture"}, "current")
    assert reopened is state
    assert state.mutations == state.extracted_at_mutation == 1
    assert world.dumps == before + 1
    before = world.dumps
    core._open_explicit_state({"window": "Fixture::Fixture"}, "current")
    assert world.dumps == before + 2
    core.close()
