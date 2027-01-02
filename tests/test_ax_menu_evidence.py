"""AX highlights, checkmarks and persisted properties are separate claims."""

from tests.test_ax_round2_speed import World, el, make, raw_page


def test_highlight_does_not_imply_checkmark_or_property_commit():
    items = [
        el(i, "menuitem", label, "AXMenuItem", [0.1, 0.1 * i, 0.2, 0.1],
           selected=True, **state)
        for i, (label, state) in enumerate([
            ("Unknown", {}),
            ("Marked", {"checked": True}),
            ("Unmarked", {"checked": False}),
        ])
    ]
    world = World("Finder", raw_page("Menu", items))
    core, _, _ = make(world)
    try:
        data = core.act({"op": "key", "chord": "down"}, detail="compact")["data"]
        selected = {item["label"]: item for item in data["selected"]}
        assert all(item["selected"] is True for item in selected.values())
        assert "checked" not in selected["Unknown"]
        assert selected["Marked"]["checked"] is True
        assert selected["Unmarked"]["checked"] is False
        assert "verified" not in data and "hint" not in data
        assert len(world.actions) == 1
    finally:
        core.close()
