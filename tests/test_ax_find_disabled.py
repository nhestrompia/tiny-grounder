"""Public AX search results must not recommend input on disabled controls."""

import copy

import pytest

from test_ax_round2_speed import World, dispatched_ops, el, make, raw_page


def _button(node: int, title: str, enabled: bool):
    return el(node, "button", title, "AXButton", [0.2, 0.1 * node, 0.2, 0.05],
              active_region=True, enabled=enabled, selected=False)


@pytest.mark.parametrize("batched", [False, True])
def test_disabled_result_has_no_click_but_retains_evidence_and_recovers(batched):
    world = World("Fixture", raw_page("Fixture", [_button(1, "List Options", False)]))
    core, _, surface = make(world)
    try:
        def search():
            if batched:
                receipt = core.act([{"op": "find", "query": "List Options", "surface": surface}])
                return receipt["data"]["then"]["data"]
            return core.find_text("List Options", surface)["data"]

        core.snapshot(surface)
        disabled = search()
        match = disabled["matches"][0]
        assert disabled["status"] == "ok" and match["ref"].endswith(":ax1")
        assert match["selected"] is False and match["enabled"] is False
        assert "call" not in match and "next_call" not in disabled
        assert not dispatched_ops(world)

        world.state = copy.deepcopy(world.state)
        world.state["elements"][0]["enabled"] = True
        core.snapshot(surface)
        enabled = search()
        call = enabled["next_call"]
        assert call == enabled["matches"][0]["call"]
        assert "error" not in core.act(**call["arguments"])
        assert dispatched_ops(world) == ["click"]
    finally:
        core.close()


def test_disabled_search_hit_does_not_remove_a_different_enabled_suggestion():
    world = World("Fixture", raw_page("Fixture", [
        _button(1, "List Options", True), _button(2, "List Options", False),
    ]))
    core, _, surface = make(world)
    try:
        result = core.find_text("List Options", surface)["data"]
        matches = {m["ref"].rsplit(":", 1)[1]: m for m in result["matches"]}
        assert result["next_call"] == matches["ax1"]["call"]
        assert matches["ax2"]["enabled"] is False and "call" not in matches["ax2"]
        assert not dispatched_ops(world)
    finally:
        core.close()


@pytest.mark.parametrize("alternatives", ["one", "two", "other_group", "other_label"])
def test_disabled_top_hit_only_yields_to_unique_equivalent_button(alternatives):
    label = "List Options 4 items"
    buttons = [dict(_button(1, label, False), focused=True), _button(2, label, True)]
    if alternatives == "two":
        buttons.append(_button(3, label, True))
    elif alternatives == "other_group":
        buttons[1]["group"] = "Another panel"
    elif alternatives == "other_label":
        buttons[1]["text"] = "List Options 5 items"
    core, _, surface = make(World("Fixture", raw_page("Fixture", buttons)))
    try:
        result = core.find_text(label, surface)["data"]
        first = result["matches"][0]
        assert first["ref"].endswith(":ax1") and "call" not in first
        if alternatives == "one":
            assert result["next_call"] == result["matches"][1]["call"]
            assert result["next_call"]["arguments"]["action"]["ref"].endswith(":ax2")
        else:
            assert "next_call" not in result
    finally:
        core.close()
