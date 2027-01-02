"""Deterministic public-open coverage for AX post-readiness settling."""
import copy
import time

import pytest

from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.core import GrounderCore
from tests.test_ax_round2_speed import World, el, raw_page


class Clock:
    def __init__(self):
        self.now = 10.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def run_open(monkeypatch, *, duration=0.2, stability="standard", pages=None, target=None):
    clock = Clock()
    monkeypatch.setattr(time, "monotonic", clock.monotonic)
    monkeypatch.setattr(time, "sleep", clock.sleep)
    page = raw_page("Document", [el(0, "button", "Ready", "AXButton", [0.1, 0.1, 0.2, 0.1])])
    world = World("App", page)
    calls = []
    original = world.dump

    def dump(**kwargs):
        index = len(calls)
        calls.append((clock.now, kwargs))
        if pages:
            world.state = copy.deepcopy(pages(index, page))
        # Readiness is instantaneous; later walks simulate expensive AX extraction.
        if index:
            clock.now += duration
        return original(**kwargs)

    adapter = AXAdapter(opener=lambda app: None, dumper=dump, action_runner=world.run, open_timeout=0.1)
    core = GrounderCore(adapter)
    start = clock.now
    out = core.open(target or {"app": "App"}, stability=stability)
    assert "error" not in out, out
    return core, adapter, world, calls, clock.now - start


@pytest.mark.parametrize("stability,expected", [("standard", 0.5), ("quick", 0.4)])
def test_slow_first_fresh_walk_counts_toward_spacing(monkeypatch, stability, expected):
    core, adapter, world, calls, elapsed = run_open(monkeypatch, stability=stability)
    assert elapsed == pytest.approx(expected)
    assert len(calls) == 3  # readiness, first fresh walk, final fresh walk
    assert core.states[next(iter(core.states))].page is adapter._last_pages[next(iter(adapter._last_pages))]
    core.close()


def test_loading_after_readiness_is_not_reused(monkeypatch):
    def pages(index, page):
        page["elements"][0]["text"] = "Loading" if index <= 1 else "Ready"
        return page
    core, _, _, calls, elapsed = run_open(monkeypatch, duration=0.05, pages=pages)
    assert len(calls) >= 4
    assert core.states[next(iter(core.states))].page.elements[0].text == "Ready"
    assert elapsed >= 0.35
    core.close()


def test_empty_and_changing_trees_remain_bounded(monkeypatch):
    for changing in (False, True):
        def pages(index, page):
            if changing:
                page["elements"][0]["text"] = str(index)
            else:
                page["elements"] = []
            return page
        core, _, _, calls, elapsed = run_open(monkeypatch, duration=0.02, pages=pages)
        assert elapsed >= 3.0
        assert len(calls) > 3
        core.close()


def test_reopen_preserves_existing_shortcut_and_fresh_walk(monkeypatch):
    core, _, world, calls, _ = run_open(monkeypatch)
    before = len(calls)
    out = core.open({"app": "App"})
    assert "error" not in out
    assert len(calls) == before + 1
    assert world.dumps == len(calls)
    core.close()


def test_process_and_exact_window_binding_are_retained(monkeypatch):
    core, adapter, _, calls, _ = run_open(monkeypatch)
    surface = adapter.register_process(42, "App", "Document")
    calls.clear()
    out = core.open({"surface": surface})
    assert "error" not in out, out
    assert len(calls) >= 2
    assert all(kwargs == {"pid": 42, "window_title": "Document"} for _, kwargs in calls)
    core.close()
