"""Local Chromium checks for renderer calls, safety and asynchronous post-action state."""
from __future__ import annotations

from collections import Counter

import pytest

from grounder_tool.server import web
from grounder_tool.server.adapter import AdapterError


@pytest.fixture
def local_page(tmp_path):
    path = tmp_path / "synthetic.html"
    path.write_text("""<!doctype html><title>Synthetic</title>
      <button onclick="this.textContent = 'Count ' + (++window.clicks)">Count 0</button>
      <input aria-label="Quantity">
      <script>window.clicks = 0;</script>""")
    adapter = web.WebAdapter(allowed_schemes=("file",))
    try:
        surface = adapter.open(path.as_uri())
        page = adapter._page(surface)
        refs = {e.role: e.node_id for e in adapter.extract(surface).elements}
        yield adapter, surface, page, refs
    finally:
        adapter.close()


@pytest.mark.parametrize("op", ["click", "hover", "type", "fill"])
def test_dispatch_binds_metadata_and_input_clock_without_unused_handles(local_page, monkeypatch, op):
    adapter, surface, page, refs = local_page
    original = page.evaluate
    probes = Counter()

    def evaluate(expression, arg=None):
        probes[expression] += 1
        if expression == web.DOM_QUIESCENCE_JS:
            assert arg["inputStartedAt"] == original("() => window.__grounderMutationState.inputStartedAt")
            assert arg["quietMs"] == 50
        return original(expression, arg)

    monkeypatch.setattr(page, "evaluate", evaluate)
    monkeypatch.setattr(adapter, "_element_handle", lambda *_: pytest.fail("unused handle"))
    action = {"op": op}
    node = refs["button"]
    if op in ("type", "fill"):
        node = refs["textbox"]
        action = {"op": "type", "text": "17"}
        if op == "fill":
            action = {"op": "fill", "fields": [dict(action, node_id=node)]}
            node = None
    outcome = adapter.dispatch(surface, action, node)
    assert probes[web.BEFORE_INPUT_JS] == probes[web.META_JS] == 1
    assert probes[web.NODE_PROBE_JS] == probes[web.DOM_QUIESCENCE_JS] == 1
    assert probes[web.NODE_STATE_JS] == (2 if op == "fill" else 1)
    assert outcome["before"]["title"] == outcome["after"]["title"] == "Synthetic"
    assert original("() => window.clicks") == int(op == "click")
    assert original("() => document.querySelector('input').value") == ("17" if op in ("type", "fill") else "")


@pytest.mark.parametrize("immediate", [False, True])
def test_wait_keeps_delayed_response_even_after_loading_feedback(local_page, immediate):
    adapter, surface, page, refs = local_page
    page.evaluate("""early => {
        const button = document.querySelector('button');
        button.onclick = () => {
            if (early) document.title = button.textContent = 'Loading';
            setTimeout(() => { document.title = button.textContent = 'Final'; }, 75);
        };
    }""", immediate)
    result = adapter.dispatch(surface, {"op": "click"}, refs["button"])
    # Dispatch records the title before returning. A slow extraction after an
    # early return must not let an intermediate loading state pass this test.
    assert result["after"]["title"] == "Final"
    assert any(e.text == "Final" for e in adapter.extract(surface).elements)


@pytest.mark.parametrize("remove", [False, True])
def test_final_hit_test_rejects_detached_or_covered_control(local_page, monkeypatch, remove):
    adapter, surface, page, refs = local_page
    probe = adapter._probe_click

    def change_target(page, node):
        if remove:
            page.evaluate("() => document.querySelector('button').remove()")
        else:
            page.evaluate("""() => {
                const overlay = document.createElement('div');
                overlay.style.cssText = "position:fixed;inset:0;z-index:100";
                document.body.appendChild(overlay);
            }""")
        return probe(page, node)

    monkeypatch.setattr(adapter, "_probe_click", change_target)
    with pytest.raises(AdapterError) as err:
        adapter.dispatch(surface, {"op": "click"}, refs["button"])
    assert err.value.code == ("stale_ref" if remove else "not_actionable")
    assert page.evaluate("() => window.clicks") == 0


def test_document_navigation_settles_before_read(local_page, tmp_path):
    adapter, surface, page, refs = local_page
    target = tmp_path / "next.html"
    target.write_text("<!doctype html><title>Arrived</title><h1>Arrived</h1>")
    page.evaluate("""target => {
      document.querySelector('button').onclick = () => setTimeout(() => { location.href = target; }, 25);
    }""", target.as_uri())
    adapter.dispatch(surface, {"op": "click"}, refs["button"])
    assert adapter.extract(surface).title == "Arrived"
    assert adapter.navigation_generation(surface) == 2
