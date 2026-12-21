"""Fake-driven tests for desktop visual reads (screenshot/OCR) and coordinate click safety."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image

from grounder.records import Element, Page
import dataclasses

from grounder_tool.server import compat_v1
from grounder_tool.server.adapter import AdapterError, DesktopAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.desktop import coordinate_target, enforce_coordinate_safety, frame_screen_point
from grounder_tool.server.mcp_app import build_mcp
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.uia import perform_uia_action, uia_key_sequence
from grounder_tool.server.bench import BenchRecorder, IMAGE_PX_PER_TOKEN
from grounder_tool.server.visual import (
    ImageToolResult,
    MAX_IMAGE_PIXELS,
    MAX_INLINE_BYTES,
    desktop_image_data,
    load_window_png,
    crop_viewport_png,
    ocr_lines_in_frame_units,
    prepare_mcp_image,
    window_png,
)


def make_image(width: int, height: int, color=(200, 30, 30)) -> Image.Image:
    return Image.new("RGB", (width, height), color)


def png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def test_window_png_full_frame_keys_and_units():
    image = make_image(200, 100)
    png, frame = window_png(image, [10.0, 20.0, 200.0, 100.0], None, units="screen_points", pid=42, window_id=7)
    assert frame == {
        "scope": "window",
        "origin": "window_top_left",
        "units": "screen_points",
        "viewport": [200.0, 100.0],
        "image_size": [200, 100],
        "backing_scale": [1.0, 1.0],
        "capture_offset": [0.0, 0.0],
        "window_bounds": [10.0, 20.0, 200.0, 100.0],
        "pid": 42,
        "window_id": 7,
    }
    decoded = Image.open(io.BytesIO(png))
    assert decoded.size == (200, 100)


def test_window_png_crop_clips_inside_window_and_scales_to_image_pixels():
    # 2x backing store: window is 100x50 points, image is 200x100 pixels.
    image = make_image(200, 100)
    png, frame = window_png(
        image, [0.0, 0.0, 100.0, 50.0], [10.0, 5.0, 40.0, 20.0],
        units="screen_points", pid=1, window_id=2,
    )
    assert frame["scope"] == "element"
    assert frame["origin"] == "element_top_left"
    assert frame["viewport"] == [40.0, 20.0]
    assert frame["image_size"] == [80, 40]
    assert frame["backing_scale"] == [2.0, 2.0]
    assert frame["capture_offset"] == [10.0, 5.0]
    decoded = Image.open(io.BytesIO(png))
    # crop scaled by 2x: left 20, top 10, right 100, bottom 50 → 80x40 pixels
    assert decoded.size == (80, 40)


def test_load_window_png_reuses_encoded_bytes_for_uncropped_capture(tmp_path):
    image = make_image(64, 64)
    image.putdata([(x % 256, (x * 3) % 256, (x * 7) % 256) for x in range(64 * 64)])
    encoded = io.BytesIO()
    image.save(encoded, format="PNG", compresslevel=1)
    raw = encoded.getvalue()
    path = tmp_path / "capture.png"
    path.write_bytes(raw)
    png, frame = load_window_png(str(path), [0, 0, 64, 64], None, units="screen_points", pid=1, window_id=2)
    assert png == raw
    assert frame["image_size"] == [64, 64]


def test_window_png_crop_outside_window_is_empty_intersection():
    with pytest.raises(AdapterError, match="does not intersect"):
        window_png(make_image(100, 100), [0.0, 0.0, 100.0, 100.0], [500.0, 500.0, 10.0, 10.0], units="screen_points", pid=1, window_id=2)


def test_window_png_rejects_invalid_bounds_and_huge_images():
    with pytest.raises(AdapterError) as excinfo:
        window_png(make_image(10, 10), [0.0, 0.0, 0.0, 10.0], None, units="screen_points", pid=1, window_id=2)
    assert excinfo.value.code == "invalid_bounds"
    with pytest.raises(AdapterError) as excinfo:
        window_png(make_image(10, 10), [0.0, 0.0, float("nan"), 10.0], None, units="screen_points", pid=1, window_id=2)
    assert excinfo.value.code == "invalid_bounds"


def test_window_png_rejects_over_pixel_cap():
    width = int(MAX_IMAGE_PIXELS**0.5) + 1
    image = Image.new("RGB", (width, width))
    with pytest.raises(AdapterError) as excinfo:
        window_png(image, [0.0, 0.0, float(width), float(width)], None, units="screen_pixels", pid=1, window_id=2)
    assert excinfo.value.code == "image_too_large"


class FakeDesktopAdapter(DesktopAdapter):
    """Minimal in-memory desktop adapter with controllable visual reads."""

    capabilities = {
        "surfaces": True, "open_app": True, "extract": True, "screenshot": True, "ocr": True,
        "click": True, "click_at": True, "drag": True, "wait": True, "crop_bounds": True,
    }

    def __init__(self, page: Page, *, image_size=(160, 90), acts: list | None = None):
        self.page = page
        self.image_size = image_size
        self.acts = acts if acts is not None else []
        self.ocr_calls: list[str | None] = []
        self.screenshot_calls: list[str | None] = []

    def surfaces(self):
        return [{"id": "fake-surface", "kind": "desktop.window", "title": self.page.title, "app": "FakeApp", "pid": 1234}]

    def snapshot(self, surface):
        return self.page

    def open_target(self, kind, target, disposition="current"):
        return "fake-surface"

    def act(self, surface, action, node_id=None):
        self.acts.append(dict(action))
        before = {"title": self.page.title, "url": self.page.url}
        return {"before": before, "after": dict(before), "dispatched_at": 0.0, "method": "fake"}

    def crop_bounds(self, surface, node_id):
        element = next((e for e in self.page.elements if e.node_id == node_id), None)
        return list(element.abs_box) if element else None

    def screenshot(self, surface, node_id=None):
        self.screenshot_calls.append(node_id)
        width, height = self.image_size
        image = make_image(width, height)
        crop = None
        if node_id is not None:
            element = next((e for e in self.page.elements if e.node_id == node_id), None)
            if element is None:
                raise AdapterError("not_found", "no such node")
            crop = list(element.abs_box)
        return window_png(image, [100.0, 100.0, float(width), float(height)], crop, units="screen_points", pid=1234, window_id=99)

    def ocr(self, surface, node_id=None):
        self.ocr_calls.append(node_id)
        _, frame = self.screenshot(surface, node_id)
        return {"coordinate_frame": frame, "lines": [{"text": "Fixture text", "box": [1, 2, 30, 10], "center": [16.0, 7.0]}], "truncated": False}


def fake_page() -> Page:
    return Page(
        page_id="fake", url="app://fake", site="fake", title="Fake Window",
        viewport=[160, 90], doc_size=[160, 90],
        elements=[
            Element(id=1, role="button", text="Open", tag="AXButton", abs_box=[110.0, 110.0, 60.0, 20.0], box=[110.0, 110.0, 60.0, 20.0], node_id="n1"),
            Element(id=2, role="button", text="Empty Trash", tag="AXButton", abs_box=[180.0, 150.0, 70.0, 20.0], box=[180.0, 150.0, 70.0, 20.0], node_id="n2"),
        ],
    )


def make_core(policy: SafetyPolicy | None = None, **adapter_kwargs):
    adapter = FakeDesktopAdapter(fake_page(), **adapter_kwargs)
    core = GrounderCore(adapter, safety_policy=policy)
    return core, adapter



def ref_for_node(core: GrounderCore, surface: str, node_id: str) -> str:
    state = core.states[surface]
    for ref, target in state.refs.items():
        if getattr(target, "node_id", None) == node_id:
            return ref
    raise AssertionError(f"no ref for {node_id} in {list(state.refs.items())[:4]!r}")

def open_surface(core: GrounderCore) -> str:
    opened = compat_v1.open_target(core, {"app": "FakeApp"})
    assert "error" not in opened, opened
    return opened["surface"]


def test_core_screenshot_stores_private_file_and_frame_by_default():
    core, adapter = make_core()
    try:
        surface = open_surface(core)
        shot = core.screenshot(surface)
        assert "error" not in shot, shot
        assert shot["kind"] == "screenshot"
        data = shot["data"]
        assert "image_base64" not in data
        path = Path(data["path"])
        assert path.suffix == ".png" and path.exists()
        assert oct(path.stat().st_mode & 0o777) == "0o600"
        frame = data["coordinate_frame"]
        assert frame["scope"] == "window" and frame["units"] == "screen_points"
        state = core.states[surface]
        assert state.image_revision == data["revision"]
        assert state.image_frame is not None
    finally:
        store = adapter.__dict__.get("_screenshot_store")
        files = list(store["files"]) if store else []
        core.close()
        for name in files:
            assert not os.path.exists(name)


def test_uia_extract_does_not_reuse_cached_page_when_window_is_closed():
    adapter = FakeDesktopAdapter(fake_page())
    adapter.name = "uia"
    core = GrounderCore(adapter)
    try:
        surface = open_surface(core)
        core.snapshot(surface)
        state = core.states[surface]
        cached_page = state.page
        fresh_page = Page(
            page_id="fresh", url="app://fake", site="fake", title="Fresh Window",
            viewport=[160, 90], doc_size=[160, 90], elements=[],
        )
        adapter.page = fresh_page
        extractions = []
        original_snapshot = adapter.snapshot
        adapter.snapshot = lambda current: (extractions.append(current), original_snapshot(current))[1]
        adapter.surface_alive = lambda _surface: False

        result = core._extract(state)

        assert extractions == [surface]
        assert result is fresh_page
        assert result is not cached_page
    finally:
        core.close()


def test_core_screenshot_inline_small_image():
    core, _adapter = make_core(image_size=(16, 9))
    try:
        surface = open_surface(core)
        shot = core.screenshot(surface, inline=True)
        assert "error" not in shot, shot
        data = shot["data"]
        assert "path" not in data
        decoded = base64.b64decode(data["image_base64"])
        assert len(decoded) <= MAX_INLINE_BYTES
        assert Image.open(io.BytesIO(decoded)).size == (16, 9)
    finally:
        core.close()


def test_mcp_screenshot_returns_compressed_image_content_and_coordinate_metadata():
    core, _adapter = make_core(image_size=(1600, 900))
    mcp, pool = build_mcp(core)
    try:
        surface = open_surface(core)
        result = asyncio.run(mcp.call_tool("screenshot", {"surface": surface, "max_side": 1280}))
        blocks = result[0] if isinstance(result, tuple) else result
        assert [getattr(part, "type", "") for part in blocks] == ["text", "image"]
        text, image_part = blocks
        envelope = json.loads(text.text)
        assert "error" not in envelope, envelope
        data = envelope["data"]
        assert "path" not in data and "image_base64" not in data
        assert data["image"]["mime_type"] == "image/jpeg"
        assert "mime_type" not in data and "image_size" not in data["coordinate_frame"]
        assert data["image"]["size"] == [1280, 720]
        assert data["image"]["scale"] == [0.8, 0.8]
        assert data["coordinate_frame"]["units"] == "screen_points"
        assert data["coordinate_use"] == "visual read only; desktop click_at is disabled by policy"
        mime_type = getattr(image_part, "mimeType", getattr(image_part, "mime_type", ""))
        assert mime_type == "image/jpeg"
        decoded = Image.open(io.BytesIO(base64.b64decode(image_part.data)))
        assert decoded.size == (1280, 720)
    finally:
        pool.shutdown()
        core.close()


def test_core_screenshot_ref_crop_does_not_authorize_click():
    core, adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        snap = core.snapshot(surface)
        assert "error" not in snap, snap
        ref = ref_for_node(core, surface, "n1")
        # A full capture at this revision first establishes coordinate authority.
        full = core.screenshot(surface)
        assert "error" not in full, full
        revision = full["data"]["revision"]
        state = core.states[surface]
        assert state.image_frame is not None and state.image_frame["scope"] == "window"
        shot = core.screenshot(surface, ref=ref)
        assert "error" not in shot, shot
        frame = shot["data"]["coordinate_frame"]
        assert frame["scope"] == "element"
        assert frame["viewport"] == [60.0, 20.0]
        # The crop at the same revision must have burned the full capture's coordinate authority.
        assert state.image_frame is None
        result = core.act({"op": "click_at", "x": 20, "y": 20, "surface": surface, "revision": revision})
        assert "error" in result
        assert adapter.acts == []
    finally:
        core.close()


def test_core_ocr_invokes_adapter_and_supports_crop():
    core, adapter = make_core()
    try:
        surface = open_surface(core)
        snap = core.snapshot(surface)
        ref = ref_for_node(core, surface, "n1")
        result = core.ocr(surface, ref=ref)
        assert "error" not in result, result
        assert result["kind"] == "ocr"
        assert adapter.ocr_calls == ["n1"]
        assert result["data"]["lines"] == [{"text": "Fixture text", "box": [1, 2, 30, 10], "center": [16.0, 7.0]}]
        assert result["data"]["truncated"] is False
    finally:
        core.close()


def test_ocr_lines_convert_backing_pixels_into_frame_units():
    frame = {
        "viewport": [100.0, 50.0],
        "image_size": [200, 100],
        "backing_scale": [2.0, 2.0],
        "capture_offset": [10.0, 5.0],
    }
    assert ocr_lines_in_frame_units([{"text": "Open", "box": [20, 10, 40, 20]}], frame) == [
        {"text": "Open", "box": [20.0, 10.0, 20.0, 10.0], "center": [30.0, 15.0]}
    ]
    fallback = {"viewport": [100.0, 50.0], "image_size": [200, 100], "capture_offset": [10.0, 5.0]}
    assert ocr_lines_in_frame_units([{"text": "Open", "box": [20, 10, 40, 20]}], fallback)[0]["box"] == [20.0, 10.0, 20.0, 10.0]
    assert ocr_lines_in_frame_units([{"text": "Bad", "box": [0, 0, 0, 4]}], frame) == []


def test_enabled_desktop_screenshot_coordinate_use_mentions_click_at():
    core, _adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        result = core.screenshot_image(surface)
        envelope = result[0] if isinstance(result, tuple) else result
        assert "divide image pixels" in envelope["data"]["coordinate_use"]
    finally:
        core.close()


def test_dispatched_ref_action_clears_desktop_coordinate_authority():
    core, adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        full = core.screenshot(surface)
        assert "error" not in full, full
        state = core.states[surface]
        assert state.image_frame is not None
        ref = ref_for_node(core, surface, "n1")
        acted = core.act({"op": "click", "ref": ref})
        assert "error" not in acted, acted
        assert adapter.acts
        assert state.image_frame is None and state.image_revision is None
    finally:
        core.close()


def test_core_full_window_ocr_authorizes_policy_gated_click_at():
    core, adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        result = core.ocr(surface)
        assert "error" not in result, result
        revision = result["revision"]
        x, y = result["data"]["lines"][0]["center"]
        clicked = core.act({"op": "click_at", "x": x, "y": y, "surface": surface, "revision": revision})
        assert "error" not in clicked, clicked
        assert len(adapter.acts) == 1
    finally:
        core.close()


def test_core_full_window_ocr_still_requires_click_at_policy():
    core, adapter = make_core()
    try:
        surface = open_surface(core)
        result = core.ocr(surface)
        assert "error" not in result, result
        x, y = result["data"]["lines"][0]["center"]
        clicked = core.act({"op": "click_at", "x": x, "y": y, "surface": surface, "revision": result["revision"]})
        assert clicked.get("error", {}).get("code") == "risky_action"
        assert adapter.acts == []
    finally:
        core.close()


def test_core_cropped_ocr_does_not_authorize_click_at():
    core, adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        snap = core.snapshot(surface)
        ref = ref_for_node(core, surface, "n1")
        result = core.ocr(surface, ref=ref)
        assert "error" not in result, result
        clicked = core.act({"op": "click_at", "x": 16, "y": 7, "surface": surface, "revision": result["revision"]})
        assert "error" in clicked
        assert adapter.acts == []
    finally:
        core.close()


def test_core_visual_read_rejects_stale_ref():
    core, _adapter = make_core()
    try:
        surface = open_surface(core)
        snap = core.snapshot(surface)
        ref = ref_for_node(core, surface, "n1")
        # A ref minted at a different revision is not part of the current one.
        stale = ref.replace(":r1:", ":r99:")
        result = core.screenshot(surface, ref=stale)
        assert result.get("error", {}).get("code") == "stale_ref"
    finally:
        core.close()


def test_click_at_disabled_by_default_policy():
    core, adapter = make_core()
    try:
        surface = open_surface(core)
        shot = core.screenshot(surface)
        revision = shot["data"]["revision"]
        result = core.act({"op": "click_at", "x": 20, "y": 20, "surface": surface, "revision": revision})
        assert result.get("error", {}).get("code") == "risky_action"
        assert adapter.acts == []
    finally:
        core.close()


def test_click_at_enabled_dispatches_with_coordinate_frame():
    core, adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        shot = core.screenshot(surface)
        revision = shot["data"]["revision"]
        result = core.act({"op": "click_at", "x": 20, "y": 20, "surface": surface, "revision": revision})
        assert "error" not in result, result
        assert len(adapter.acts) == 1
        frame = adapter.acts[0].get("_coordinate_frame")
        assert frame and frame["scope"] == "window" and frame["pid"] == 1234
        # One attempt per screenshot: the token is burned.
        state = core.states[surface]
        assert state.image_frame is None
        second = core.act({"op": "click_at", "x": 20, "y": 20, "surface": surface, "revision": revision})
        assert "error" in second
        assert len(adapter.acts) == 1
    finally:
        core.close()


def test_uia_click_at_maps_scaled_image_pixels_to_window_coordinates():
    frame = {
        "scope": "window", "viewport": [100.0, 50.0],
        "window_bounds": [10.0, 20.0, 100.0, 50.0], "capture_offset": [0.0, 0.0],
        "_action_image_coordinates": True, "_action_image_size": [60, 30],
        "_action_image_scale": [0.6, 0.6],
    }
    mapped_frame, x, y = coordinate_target({"op": "click_at", "x": 30, "y": 15, "_coordinate_frame": frame})

    assert mapped_frame["scope"] == "window"
    assert mapped_frame["viewport"] == [100.0, 50.0]
    assert frame_screen_point(mapped_frame, x, y) == (60.0, 45.0)


def test_uia_click_at_maps_cropped_image_pixels_through_crop_offset():
    frame = {
        "scope": "element", "viewport": [20.0, 10.0],
        "window_bounds": [10.0, 20.0, 100.0, 50.0], "capture_offset": [30.0, 15.0],
        "_action_image_coordinates": True, "_action_image_size": [40, 20],
        "_action_image_scale": [2.0, 2.0],
    }
    mapped_frame, x, y = coordinate_target({"op": "click_at", "x": 20, "y": 10, "_coordinate_frame": frame})

    assert mapped_frame["scope"] == "window"
    assert mapped_frame["viewport"] == [100.0, 50.0]
    assert frame_screen_point(mapped_frame, x, y) == (50.0, 40.0)


def test_uia_cropped_mcp_screenshot_authorizes_click_using_delivered_image_pixels():
    adapter = FakeDesktopAdapter(fake_page())
    adapter.name = "uia"
    core = GrounderCore(adapter, safety_policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        core.snapshot(surface)
        ref = ref_for_node(core, surface, "n1")
        envelope, image, _mime_type = core.screenshot_image(surface, ref=ref, max_side=20)
        image_size = envelope["data"]["image"]["size"]
        frame = core.states[surface].image_frame
        assert frame["scope"] == "element"
        assert frame["_action_image_size"] == image_size
        assert frame["_action_image_scale"] != [1, 1]

        result = core.act({
            "op": "click_at", "x": image_size[0] / 2, "y": image_size[1] / 2,
            "surface": surface, "revision": envelope["revision"],
        })

        assert "error" not in result, result
        mapped_frame, x, y = coordinate_target(adapter.acts[-1])
        screen_x, screen_y = frame_screen_point(mapped_frame, x, y)
        assert 110 <= screen_x < 170
        assert 110 <= screen_y < 130
    finally:
        core.close()


def test_drag_enabled_dispatches_both_endpoints_once():
    core, adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        shot = core.screenshot(surface)
        revision = shot["data"]["revision"]
        result = core.act({"op": "drag", "x": 20, "y": 20, "to_x": 70, "to_y": 60, "surface": surface, "revision": revision})
        assert "error" not in result, result
        assert len(adapter.acts) == 1
        action = adapter.acts[0]
        assert action["op"] == "drag"
        assert [action[key] for key in ("x", "y", "to_x", "to_y")] == [20, 20, 70, 60]
        assert action["_coordinate_frame"]["scope"] == "window"
        assert core.states[surface].image_frame is None
        second = core.act({"op": "drag", "x": 20, "y": 20, "to_x": 70, "to_y": 60, "surface": surface, "revision": revision})
        assert "error" in second
        assert len(adapter.acts) == 1
    finally:
        core.close()


def test_drag_rejects_policy_and_out_of_viewport_endpoints():
    core, adapter = make_core()
    try:
        surface = open_surface(core)
        shot = core.screenshot(surface)
        revision = shot["data"]["revision"]
        result = core.act({"op": "drag", "x": 20, "y": 20, "to_x": 70, "to_y": 60, "surface": surface, "revision": revision})
        assert result.get("error", {}).get("code") == "risky_action"
        assert adapter.acts == []
    finally:
        core.close()

    core, adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        shot = core.screenshot(surface)
        revision = shot["data"]["revision"]
        result = core.act({"op": "drag", "x": 20, "y": 20, "to_x": 99999, "to_y": 60, "surface": surface, "revision": revision})
        assert result.get("error", {}).get("code") == "invalid_bounds"
        assert adapter.acts == []
    finally:
        core.close()


def test_click_at_stale_revision_rejected():
    core, adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        shot = core.screenshot(surface)
        revision = shot["data"]["revision"]
        result = core.act({"op": "click_at", "x": 20, "y": 20, "surface": surface, "revision": revision + 5})
        assert result.get("error", {}).get("code") in {"stale_revision", "stale_ref", "unsupported", "invalid_argument"}
        assert adapter.acts == []
    finally:
        core.close()


def test_click_at_outside_viewport_rejected():
    core, adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        shot = core.screenshot(surface)
        revision = shot["data"]["revision"]
        result = core.act({"op": "click_at", "x": 99999, "y": 20, "surface": surface, "revision": revision})
        assert result.get("error", {}).get("code") == "invalid_bounds"
        assert adapter.acts == []
    finally:
        core.close()


def test_click_at_fails_closed_when_image_viewport_is_malformed():
    core, adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        shot = core.screenshot(surface)
        revision = shot["data"]["revision"]
        state = core.states[surface]
        state.image_frame = dict(state.image_frame or {}, viewport=[])
        result = core.act({"op": "click_at", "x": 20, "y": 20, "surface": surface, "revision": revision})
        assert result.get("error", {}).get("code") == "invalid_bounds"
        assert adapter.acts == []
    finally:
        core.close()


def test_frame_screen_point_maps_window_relative():
    frame = {
        "scope": "window", "origin": "window_top_left", "units": "screen_points",
        "viewport": [160.0, 90.0], "image_size": [160, 90],
        "window_bounds": [100.0, 100.0, 160.0, 90.0], "pid": 1, "window_id": 2,
    }
    assert frame_screen_point(frame, 10.0, 20.0) == (110.0, 120.0)


def test_coordinate_target_requires_internal_frame_and_viewport():
    frame = {
        "scope": "window", "origin": "window_top_left", "units": "screen_points",
        "viewport": [100.0, 100.0], "image_size": [100, 100],
        "window_bounds": [0.0, 0.0, 100.0, 100.0], "pid": 1, "window_id": 2,
    }
    out_frame, x, y = coordinate_target({"x": 5, "y": 6, "_coordinate_frame": dict(frame)})
    assert (x, y) == (5.0, 6.0) and out_frame["pid"] == 1
    with pytest.raises(AdapterError):
        coordinate_target({"x": 5, "y": 6})
    with pytest.raises(AdapterError):
        coordinate_target({"x": 500, "y": 6, "_coordinate_frame": dict(frame)})


def test_enforce_coordinate_safety_refuses_risky_label_under_pixel():
    page = fake_page()
    frame = {
        "scope": "window", "origin": "window_top_left", "units": "screen_points",
        "viewport": [160.0, 90.0], "image_size": [160, 90],
        "window_bounds": [100.0, 100.0, 160.0, 90.0], "pid": 1, "window_id": 2,
    }
    policy = dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True)
    # (90, 60) lands inside the "Empty Trash" button at abs_box [80, 50, 70, 20].
    with pytest.raises(AdapterError) as excinfo:
        enforce_coordinate_safety(page, frame, 90.0, 60.0, policy, app="FakeApp", window_title="Fake Window")
    assert excinfo.value.code == "risky_action"
    # (20, 15) lands inside the benign "Open" button.
    enforce_coordinate_safety(page, frame, 20.0, 15.0, policy, app="FakeApp", window_title="Fake Window")


# ---- UIA key sequence translation -----------------------------------------------------


def test_uia_key_sequence_literals_and_modifiers():
    assert uia_key_sequence("a") == "a"
    assert uia_key_sequence("5") == "5"
    assert uia_key_sequence("ctrl+a") == "^a"
    assert uia_key_sequence("CONTROLORMETA+ENTER") == "^{ENTER}"
    assert uia_key_sequence("alt + f4".replace(" + ", "+")) == "%{F4}"
    assert uia_key_sequence("shift+tab") == "+{TAB}"
    assert uia_key_sequence("ctrl+shift+home") == "^+{HOME}"
    assert uia_key_sequence("escape") == "{ESC}"
    assert uia_key_sequence("page_down".replace("_", "")) == "{PGDN}" or uia_key_sequence("pagedown") == "{PGDN}"
    assert uia_key_sequence("f12") == "{F12}"
    assert uia_key_sequence("ctrl+,") == "^,"
    assert uia_key_sequence("ctrl+.") == "^."
    assert uia_key_sequence("ctrl+-") == "^-"


def test_uia_key_sequence_refuses_invalid_and_global_chords():
    for bad in ["", "ctrl+", "+a", "ctrl++a", "ctrl+ctrl+a", "meta+a", "win+e", "a+ctrl", "ctrl+alt+del-no-such", "ctrl+a+b", "ctrl+~", "ctrl+{"]:
        with pytest.raises(AdapterError):
            uia_key_sequence(bad)
    for global_chord in ["alt+tab", "alt+escape", "ctrl+escape", "controlormeta+esc"]:
        with pytest.raises(AdapterError):
            uia_key_sequence(global_chord)


class FakeUIAWindow:
    def __init__(self, handle=55):
        self.handle = handle
        self.focused = False
        self.typed: list[tuple[str, bool]] = []

    def set_focus(self):
        self.focused = True

    def type_keys(self, keys, set_foreground=True, vk_packet=True, turn_off_numlock=True):
        self.typed.append((keys, set_foreground, vk_packet, turn_off_numlock))


def test_uia_key_op_validates_chord_before_focus():
    window = FakeUIAWindow()
    with pytest.raises(AdapterError):
        perform_uia_action(window, None, {"op": "key", "chord": "ctrl++a"}, None)
    assert window.focused is False
    assert window.typed == []


def test_uia_key_op_verifies_foreground_and_types(monkeypatch):
    import grounder_tool.server.uia as uia_module

    window = FakeUIAWindow()
    monkeypatch.setattr(uia_module, "foreground_window_handle", lambda: 55)
    result = perform_uia_action(window, None, {"op": "key", "chord": "ctrl+a"}, None)
    assert result["method"] == "SendInput"
    assert window.focused is False
    assert window.typed == [("^a", False, False, False)]


def test_uia_key_op_focus_theft_prevents_send_input(monkeypatch):
    import grounder_tool.server.uia as uia_module

    window = FakeUIAWindow()
    monkeypatch.setattr(uia_module, "foreground_window_handle", lambda: 999)  # another window stole focus
    with pytest.raises(AdapterError) as excinfo:
        perform_uia_action(window, None, {"op": "key", "chord": "a"}, None)
    assert excinfo.value.code == "unavailable"
    assert window.typed == []


def test_desktop_image_data_file_cap_and_inline_limit():
    core, adapter = make_core()
    try:
        png = png_bytes(make_image(8, 8))
        frame = {"scope": "window", "origin": "window_top_left", "units": "screen_points",
                 "viewport": [8.0, 8.0], "image_size": [8, 8],
                 "window_bounds": [0.0, 0.0, 8.0, 8.0], "pid": 1, "window_id": 2}
        data = desktop_image_data(adapter, png, frame)
        assert "path" in data and "image_base64" not in data
        # inline mode on a small image inlines base64
        inline = desktop_image_data(adapter, png, frame, inline=True)
        assert "image_base64" in inline and "path" not in inline
        # an over-64KiB inline request is rejected rather than silently stored
        big_png = png_bytes(Image.new("RGB", (400, 400), (3, 250, 7)))
        if len(big_png) > MAX_INLINE_BYTES:
            with pytest.raises(AdapterError) as excinfo:
                desktop_image_data(adapter, big_png, frame, inline=True)
            assert excinfo.value.code == "image_too_large"
    finally:
        core.close()


def test_store_screenshot_retention_limit():
    core, adapter = make_core()
    try:
        paths = [adapter.store_screenshot(png_bytes(make_image(4, 4))) for _ in range(20)]
        live = [p for p in paths if os.path.exists(p)]
        assert len(live) == 16
        assert live == paths[-16:]
    finally:
        core.close()


# ---- UIA coordinate click binding (fake-driven, no Windows required) -------------------


def make_uia_adapter(policy):
    """A UIA adapter shell constructed without __init__ (which is win32-only)."""
    from grounder_tool.server.safety import CreatedDocumentRegistry
    from grounder_tool.server.uia import UIAutomationAdapter

    adapter = object.__new__(UIAutomationAdapter)
    adapter.safety_policy = policy
    adapter.created_documents = CreatedDocumentRegistry()
    adapter._surfaces = {"fake-surface": {"app": "FakeApp", "title": "Fake Window"}}
    adapter._last_pages = {"fake-surface": fake_page()}
    adapter.snapshot = lambda surface: fake_page()  # type: ignore[attr-defined]
    return adapter


def uia_frame() -> dict[str, Any]:
    return {
        "scope": "window", "origin": "window_top_left", "units": "screen_pixels",
        "viewport": [160.0, 90.0], "image_size": [160, 90],
        "window_bounds": [100.0, 100.0, 160.0, 90.0], "pid": 1234, "window_id": 55,
    }


def fresh_uia_info(**overrides):
    info = {"handle": 55, "pid": 1234, "bounds": [100.0, 100.0, 160.0, 90.0]}
    info.update(overrides)
    return info


def uia_click_action(frame: dict[str, Any], x=20, y=20) -> dict[str, Any]:
    return {"op": "click_at", "x": x, "y": y, "_coordinate_frame": dict(frame)}


def install_uia_fakes(monkeypatch, info, *, foreground=55, ancestor=55, clicks=None):
    import grounder_tool.server.uia as uia_module
    from grounder_tool.server.uia import UIAutomationAdapter

    monkeypatch.setattr(UIAutomationAdapter, "_uia_window_info", staticmethod(lambda window: dict(info)))
    monkeypatch.setattr(uia_module, "foreground_window_handle", lambda: foreground)
    monkeypatch.setattr(uia_module, "window_from_point_ancestor", lambda point: ancestor)
    fake_mouse = type(sys.modules[__name__])("fake_mouse")
    fake_mouse.click = lambda coords, button="left": (clicks.append(coords) if clicks is not None else None)
    fake_mouse.double_click = lambda button="left", coords=None: (clicks.extend([coords, coords]) if clicks is not None else None)
    fake_mouse.right_click = lambda coords: (clicks.append(coords) if clicks is not None else None)
    fake_pywinauto = type(sys.modules[__name__])("pywinauto")
    fake_pywinauto.mouse = fake_mouse
    monkeypatch.setitem(sys.modules, "pywinauto", fake_pywinauto)


def test_uia_click_at_positive_scope(monkeypatch):
    policy = dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True)
    adapter = make_uia_adapter(policy)
    clicks: list = []
    install_uia_fakes(monkeypatch, fresh_uia_info(), clicks=clicks)
    result = adapter._click_at(object(), "fake-surface", uia_click_action(uia_frame(), x=20, y=15))
    assert result["method"] == "SendInput click"
    # window-relative (20, 15) + window origin (100, 100) -> screen (120, 115), inside the Open button
    assert clicks == [(120, 115)]


def test_uia_click_at_refuses_mismatched_window(monkeypatch):
    policy = dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True)
    adapter = make_uia_adapter(policy)
    clicks: list = []
    install_uia_fakes(monkeypatch, fresh_uia_info(pid=9999), clicks=clicks)
    with pytest.raises(AdapterError) as excinfo:
        adapter._click_at(object(), "fake-surface", uia_click_action(uia_frame(), x=20, y=15))
    assert excinfo.value.code == "stale_ref"
    assert clicks == []


def test_uia_click_at_refuses_wrong_foreground_and_covered_pixel(monkeypatch):
    policy = dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True)
    adapter = make_uia_adapter(policy)
    clicks: list = []
    install_uia_fakes(monkeypatch, fresh_uia_info(), foreground=777, clicks=clicks)
    with pytest.raises(AdapterError) as excinfo:
        adapter._click_at(object(), "fake-surface", uia_click_action(uia_frame(), x=20, y=15))
    assert excinfo.value.code == "unavailable"
    install_uia_fakes(monkeypatch, fresh_uia_info(), ancestor=777, clicks=clicks)
    with pytest.raises(AdapterError) as excinfo:
        adapter._click_at(object(), "fake-surface", uia_click_action(uia_frame(), x=20, y=15))
    assert excinfo.value.code == "invalid_bounds"
    assert clicks == []


def test_uia_click_at_refuses_risky_label_pixel(monkeypatch):
    policy = dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True)
    adapter = make_uia_adapter(policy)
    clicks: list = []
    install_uia_fakes(monkeypatch, fresh_uia_info(), clicks=clicks)
    # window-relative (90, 60) -> screen (190, 160), inside the Empty Trash button
    with pytest.raises(AdapterError) as excinfo:
        adapter._click_at(object(), "fake-surface", uia_click_action(uia_frame(), x=90, y=60))
    assert excinfo.value.code == "risky_action"
    assert clicks == []
# ---- UIA screenshot capture binding (fake-driven, no Windows required) -----------------


def install_uia_capture_fakes(monkeypatch, info_sequence, *, located_rect=None, png_size=(32, 18)):
    """Patch the UIA adapter capture pipeline: window binding, control location and the capture subprocess."""
    import grounder_tool.server.uia as uia_module
    from grounder_tool.server.uia import LocatedControl, UIAutomationAdapter

    infos = iter(info_sequence)
    monkeypatch.setattr(UIAutomationAdapter, "_uia_window_info", staticmethod(lambda window: dict(next(infos))))
    monkeypatch.setattr(UIAutomationAdapter, "_window_for", lambda self, surface: object())

    def fake_locate(window, node_id, cached_elements=None):
        return LocatedControl(control=None, node={"rect": list(located_rect), "control_type": "AXButton", "name": "Open"})

    monkeypatch.setattr(uia_module, "locate_uia_control", fake_locate)
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        # The real capture helper writes a PNG to argv[-1]; the fake writes a synthetic one.
        with open(argv[-1], "wb") as handle:
            handle.write(png_bytes(make_image(*png_size)))

        class Proc:
            returncode = 0
            stderr = ""

        return Proc()

    monkeypatch.setattr(uia_module.subprocess, "run", fake_run)
    return calls


def test_uia_screenshot_full_window_uses_capture_subprocess(monkeypatch):
    adapter = make_uia_adapter(SafetyPolicy.default())
    info = fresh_uia_info()
    calls = install_uia_capture_fakes(monkeypatch, [info, dict(info)])
    png, frame = adapter.screenshot("fake-surface")
    assert len(calls) == 1
    argv = calls[0]
    assert argv[1:4] == ["-m", "grounder_tool.server.uia_capture", "55"] or argv[2:4] == ["grounder_tool.server.uia_capture", "55"]
    assert "1234" in argv  # pid passed to the capture helper
    assert frame["pid"] == 1234 and frame["window_id"] == 55
    assert frame["scope"] == "window" and frame["units"] == "screen_pixels"
    assert Image.open(io.BytesIO(png)).size == (32, 18)


def test_uia_screenshot_crop_passes_element_rect(monkeypatch):
    adapter = make_uia_adapter(SafetyPolicy.default())
    info = fresh_uia_info()
    install_uia_capture_fakes(monkeypatch, [info, dict(info)], located_rect=[110.0, 110.0, 60.0, 20.0])
    png, frame = adapter.screenshot("fake-surface", "n1")
    assert frame["scope"] == "element"
    # crop [110,110,60,20] inside window [100,100,160,90]: 60x20 region
    assert frame["viewport"] == [60.0, 20.0]


def test_uia_screenshot_refuses_window_mismatch_after_capture(monkeypatch):
    adapter = make_uia_adapter(SafetyPolicy.default())
    moved = fresh_uia_info(bounds=[200.0, 200.0, 160.0, 90.0])
    install_uia_capture_fakes(monkeypatch, [fresh_uia_info(), moved])
    with pytest.raises(AdapterError) as excinfo:
        adapter.screenshot("fake-surface")
    assert excinfo.value.code == "stale_ref"


def test_uia_screenshot_refuses_moved_crop_after_capture(monkeypatch):
    adapter = make_uia_adapter(SafetyPolicy.default())
    rects = iter([[110.0, 110.0, 60.0, 20.0], [115.0, 110.0, 60.0, 20.0]])
    import grounder_tool.server.uia as uia_module
    from grounder_tool.server.uia import LocatedControl, UIAutomationAdapter

    info = fresh_uia_info()
    monkeypatch.setattr(UIAutomationAdapter, "_uia_window_info", staticmethod(lambda window: dict(info)))
    monkeypatch.setattr(UIAutomationAdapter, "_window_for", lambda self, surface: object())
    monkeypatch.setattr(
        uia_module, "locate_uia_control",
        lambda window, node_id, cached_elements=None: LocatedControl(control=None, node={"rect": list(next(rects)), "control_type": "AXButton", "name": "Open"}),
    )

    def fake_run(argv, **kwargs):
        with open(argv[-1], "wb") as handle:
            handle.write(png_bytes(make_image(32, 18)))

        class Proc:
            returncode = 0
            stderr = ""

        return Proc()

    monkeypatch.setattr(uia_module.subprocess, "run", fake_run)
    with pytest.raises(AdapterError) as excinfo:
        adapter.screenshot("fake-surface", "n1")
    # Either the live-node validation or the exact crop equality check refuses the moved element.
    assert excinfo.value.code in {"stale_ref", "invalid_bounds"}


def test_web_crop_viewport_uses_clipped_pixel_origin_with_scroll_and_dpr():
    # A 100x100 CSS-pixel viewport backed by a 200x200 screenshot (DPR 2). The target's document
    # position [510,310] with scroll [500,300] becomes viewport crop [10,10,20,10].
    image = Image.new("RGB", (200, 200), (200, 0, 0))
    for x in range(20, 60):
        for y in range(20, 40):
            image.putpixel((x, y), (0, 200, 0))
    png = png_bytes(image)
    frame = {
        "units": "css_pixels",
        "viewport": [100.0, 100.0],
        "scroll": [500.0, 300.0],
        "device_pixel_ratio": 2.0,
        "origin": "viewport_top_left",
    }
    target_abs = [510.0, 310.0, 20.0, 10.0]
    crop = [target_abs[0] - frame["scroll"][0], target_abs[1] - frame["scroll"][1], target_abs[2], target_abs[3]]
    cropped, cropped_frame = crop_viewport_png(png, frame, crop)
    assert cropped_frame["backing_scale"] == [2.0, 2.0]
    assert cropped_frame["capture_offset"] == [10.0, 10.0]
    assert cropped_frame["image_size"] == [40, 20]
    decoded = Image.open(io.BytesIO(cropped)).convert("RGB")
    assert decoded.size == (40, 20)
    assert decoded.tobytes() == bytes((0, 200, 0)) * (40 * 20)


def test_prepare_mcp_image_downscales_noisy_rgba_until_under_cap():
    raw = os.urandom(1600 * 1000 * 4)
    image = Image.frombytes("RGBA", (1600, 1000), raw)
    png = png_bytes(image)
    assert len(png) > 1024 * 1024
    data, mime_type, meta = prepare_mcp_image(png, {"units": "css_pixels", "viewport": [1600.0, 1000.0]}, max_side=1600, max_bytes=128 * 1024)
    assert mime_type == "image/jpeg"
    assert len(data) <= 128 * 1024
    assert meta["image"]["bytes"] == len(data)
    assert max(meta["image"]["size"]) < 1600
    decoded = Image.open(io.BytesIO(data))
    assert decoded.mode == "RGB"


def test_prepare_mcp_image_validates_max_side_before_decode():
    with pytest.raises(AdapterError) as excinfo:
        prepare_mcp_image(b"not a png", {}, max_side=0)
    assert excinfo.value.code == "invalid_argument"


def test_bench_recorder_accounts_image_tool_result(tmp_path):
    recorder = BenchRecorder(
        type("Core", (), {"adapters": {}, "states": {}})(),
        log_path=tmp_path / "bench.jsonl",
        task_id="visual-test",
        goal="capture",
        check={},
    )
    try:
        envelope = {
            "surface": "web-1",
            "revision": 1,
            "kind": "screenshot",
            "data": {
                "image": {"mime_type": "image/jpeg", "bytes": 1234, "size": [100, 50]},
            },
        }
        text = json.dumps(envelope, separators=(",", ":"))
        result = recorder.invoke("screenshot", lambda: ImageToolResult(text, b"jpeg", "image/jpeg"), {"surface": "web-1"})
        assert isinstance(result, ImageToolResult)
        assert recorder.images == 1
        assert recorder.image_bytes == 1234
        assert recorder.image_tokens == -(-100 * 50 // IMAGE_PX_PER_TOKEN)
        event = json.loads((tmp_path / "bench.jsonl").read_text().splitlines()[0])
        assert event["image_bytes"] == 1234 and event["width"] == 100 and event["height"] == 50
    finally:
        recorder.finish("test")


def test_cropped_ocr_burns_prior_full_window_coordinate_token():
    core, adapter = make_core(policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    try:
        surface = open_surface(core)
        full = core.ocr(surface)
        assert "error" not in full, full
        state = core.states[surface]
        assert state.image_frame is not None
        ref = ref_for_node(core, surface, "n1")
        cropped = core.ocr(surface, ref=ref)
        assert "error" not in cropped, cropped
        assert state.image_frame is None and state.image_revision is None
        clicked = core.act({"op": "click_at", "x": 16, "y": 7, "surface": surface, "revision": full["revision"]})
        assert "error" in clicked
        assert adapter.acts == []
    finally:
        core.close()


def test_click_at_frame_survives_within_batch_and_is_consumed_outside():
    """Round B9: several click_at steps in one act batch share the capture's coordinate authority —
    the per-step dispatch still re-proves foreground and unchanged bounds — while a single act keeps
    the original one-shot semantics."""
    from grounder.records import Page
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.refs import SurfaceState

    state = SurfaceState(id="uia-1", adapter="uia", kind="window")
    state.revision = 7
    state.image_revision = 7
    state.image_frame = {"viewport": [100, 100], "scope": "window", "window_bounds": [0, 0, 100, 100]}

    spec = {"op": "click_at", "x": 10, "y": 10}
    GrounderCore._validate_click_at(state, 7, spec, in_batch=True)
    assert state.image_frame is not None, "batch click_at must not burn the frame at validation"

    spec_single = {"op": "click_at", "x": 10, "y": 10}
    GrounderCore._validate_click_at(state, 7, spec_single)
    assert state.image_frame is None, "single click_at keeps one-shot semantics"
