"""Offline AX recovery and current-image geometry contracts."""

from __future__ import annotations

from io import BytesIO

import pytest

from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.visual import window_png
from tests.test_ax_round2_speed import World, el, make, raw_page, ref


MODAL_SHEET = (
    "the referenced element is blocked by a modal sheet; "
    "next: commit or dismiss the sheet, then retry"
)


def world():
    return World("Fixture", raw_page("Fixture", [
        el(1, "button", "Inspect", "AXButton", [0.1, 0.1, 0.1, 0.05]),
    ]))


@pytest.mark.parametrize("pre_dispatch", [False, True])
@pytest.mark.parametrize("existing_recovery", [False, True])
def test_modal_sheet_preserves_refusal_and_exposes_inspection_without_replay(pre_dispatch, existing_recovery):
    app = world()
    core, _adapter, surface = make(app)
    recovery = {
        "action": "inspect the existing dialog recovery",
        "next_call": {"tool": "snapshot", "arguments": {"surface": surface}},
    } if existing_recovery else None

    def refuse(_world, action, node):
        raise AdapterError("invalid_bounds", MODAL_SHEET, pre_dispatch=pre_dispatch, recovery=recovery)

    app.on_action = refuse
    try:
        assert "error" not in core.snapshot(surface)
        result = core.act({"op": "click", "ref": ref(core, surface, "ax1")})
        error = result["error"]
        assert error["code"] == "invalid_bounds"
        assert error["detail"] == MODAL_SHEET
        assert "data" not in result
        actual = error["recovery"]
        assert actual["dispatched"] == (False if pre_dispatch else "unknown")
        assert actual.get("pre_dispatch", False) is pre_dispatch
        assert actual["next_call"] == {"tool": "snapshot", "arguments": {"surface": surface}}
        assert actual["action"] == (
            recovery["action"] if recovery else
            "inspect the modal sheet before interacting with the blocked control"
        )
        assert "corrected_call" not in actual
        assert "corrected_call" not in error
        assert "error" not in core.snapshot(**actual["next_call"]["arguments"])
        assert [(a["op"], node) for a, node in app.actions] == [("click", "ax1")]
    finally:
        core.close()


def test_repeated_ax_images_keep_current_source_and_delivered_dimensions(monkeypatch):
    Image = pytest.importorskip("PIL.Image")
    app = world()
    core, adapter, surface = make(app, policy=SafetyPolicy(allow_desktop_click_at=True))
    sizes = iter([(1600, 1200), (1200, 900), (1200, 900)])
    captures = []

    def capture(current_surface, node=None):
        assert current_surface == surface and node is None
        image = Image.new("RGB", next(sizes), (30, 60, 90))
        captures.append(image.size)
        return window_png(
            image, [100, 100, 800, 600], None,
            units="screen_points", pid=42, window_id=7,
        )

    monkeypatch.setattr(adapter, "screenshot", capture)
    try:
        for size in [(1600, 1200), (1200, 900), (1200, 900)]:
            envelope, delivered, mime = core.screenshot_image(surface, max_side=1000)
            data = envelope["data"]
            with Image.open(BytesIO(delivered)) as decoded:
                assert data["image"]["size"] == list(decoded.size) == [1000, 750]
                assert mime == Image.MIME[decoded.format]
            assert data["image"]["source_size"] == list(size)
            assert data["image"]["scale"] == [1.25, 1.25]
            frame = data["coordinate_frame"]
            assert isinstance(frame, dict)  # AX must describe even repeated geometry.
            assert frame["viewport"] == [800, 600]
            assert frame["backing_scale"] == [size[0] / 800, size[1] / 600]
            assert core.states[surface].image_frame["image_size"] == list(size)
            assert "screen_points" in data["coordinate_use"]

        # A delivered image is wider than its viewport. Pixel x=900 remains
        # invalid as a screen-point coordinate; no rescaling or clamping occurs.
        result = core.act({
            "op": "click_at", "x": 900, "y": 100,
            "surface": surface, "revision": core.states[surface].revision,
        })
        assert result["error"]["code"] == "invalid_bounds"
        assert "outside the image viewport" in result["error"]["detail"]
        assert not app.actions
        assert captures == [(1600, 1200), (1200, 900), (1200, 900)]
    finally:
        core.close()


def test_missing_ax_frame_offers_observation_before_any_input():
    app = world()
    core, _, surface = make(app, policy=SafetyPolicy(allow_desktop_click_at=True))
    try:
        assert "error" not in core.snapshot(surface)
        error = core.act({
            "op": "click_at", "x": 10, "y": 10, "surface": surface,
            "revision": core.states[surface].revision,
        })["error"]
        assert error["code"] == "invalid_argument"
        assert error["recovery"]["next_call"] == {"tool": "screenshot", "arguments": {"surface": surface}}
        assert not app.actions
    finally:
        core.close()
