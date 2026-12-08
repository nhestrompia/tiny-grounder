"""Shared visual-byte helpers for native desktop screenshot/OCR reads.

All capture is scoped to one already-identified window: there are no full-desktop capture APIs here.
`window_png` validates and crops a decoded capture in window-relative coordinates; `desktop_image_data`
shapes the core/MCP payload, defaulting to a private on-disk path rather than inline base64.
"""

from __future__ import annotations

import base64
import math
from io import BytesIO
from typing import Any

from grounder_tool.server.adapter import AdapterError

MAX_PNG_BYTES = 8 * 1024 * 1024
MAX_INLINE_BYTES = 64 * 1024
MAX_IMAGE_PIXELS = 16_000_000


def _finite4(values: list[float]) -> bool:
    return len(values) == 4 and all(math.isfinite(float(v)) for v in values)


def window_png(
    image: Any,
    bounds: list[float],
    crop: list[float] | None,
    *,
    units: str,
    pid: int,
    window_id: int,
) -> tuple[bytes, dict[str, Any]]:
    """Validate, crop and PNG-encode one window capture.

    `bounds` is the screen-space window `[x, y, w, h]` the capture was taken from; `crop` is an optional
    screen-space element rectangle intersected with that window. Pixel scaling uses the ratio between the
    decoded image size and the window size so Retina-class captures crop correctly.
    """
    if not _finite4(bounds) or float(bounds[2]) <= 0 or float(bounds[3]) <= 0:
        raise AdapterError("invalid_bounds", "the captured window bounds are empty or non-finite")
    bx, by, bw, bh = (float(v) for v in bounds)
    width, height = int(image.width), int(image.height)
    if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
        raise AdapterError("image_too_large", f"the window capture is {width}x{height}, above the {MAX_IMAGE_PIXELS}-pixel cap")

    scope = "window"
    origin = "window_top_left"
    region = [bw, bh]
    x_ratio = width / bw
    y_ratio = height / bh
    working = image
    if crop is not None:
        if not _finite4(crop) or float(crop[2]) <= 0 or float(crop[3]) <= 0:
            raise AdapterError("invalid_bounds", "the crop rectangle is empty or non-finite")
        cx, cy, cw, ch = (float(v) for v in crop)
        left = max(bx, cx)
        top = max(by, cy)
        right = min(bx + bw, cx + cw)
        bottom = min(by + bh, cy + ch)
        if right <= left or bottom <= top:
            raise AdapterError("invalid_bounds", "the crop rectangle does not intersect the captured window")
        # Convert the clipped screen-space intersection into window-relative image pixels.
        px_left = math.floor((left - bx) * x_ratio)
        px_top = math.floor((top - by) * y_ratio)
        px_right = math.ceil((right - bx) * x_ratio)
        px_bottom = math.ceil((bottom - by) * y_ratio)
        px_left = min(max(px_left, 0), width)
        px_top = min(max(px_top, 0), height)
        px_right = min(max(px_right, px_left + 1), width)
        px_bottom = min(max(px_bottom, px_top + 1), height)
        working = image.crop((px_left, px_top, px_right, px_bottom))
        scope = "element"
        origin = "element_top_left"
        region = [right - left, bottom - top]

    buffer = BytesIO()
    working.save(buffer, format="PNG")
    png = buffer.getvalue()
    if len(png) > MAX_PNG_BYTES:
        raise AdapterError("image_too_large", f"the encoded window capture is {len(png)} bytes, above the {MAX_PNG_BYTES}-byte cap")
    frame = {
        "scope": scope,
        "origin": origin,
        "units": units,
        "viewport": [region[0], region[1]],
        "image_size": [working.width, working.height],
        "window_bounds": [bx, by, bw, bh],
        "pid": int(pid),
        "window_id": int(window_id),
    }
    return png, frame


def load_window_png(
    path: str,
    bounds: list[float],
    crop: list[float] | None,
    *,
    units: str,
    pid: int,
    window_id: int,
) -> tuple[bytes, dict[str, Any]]:
    """Decode one already-captured PNG file through `window_png`, refusing empty/oversized/unreadable input.

    The raw byte cap is enforced before decode so a hostile or corrupt capture cannot exhaust memory.
    """
    import os

    from PIL import Image

    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise AdapterError("action_failed", "the window capture produced no image") from exc
    if size <= 0:
        raise AdapterError("action_failed", "the window capture produced no image")
    if size > MAX_PNG_BYTES:
        raise AdapterError("image_too_large", f"the raw window capture exceeds {MAX_PNG_BYTES} bytes")
    try:
        with Image.open(path, formats=["PNG"]) as image:
            return window_png(image, bounds, crop, units=units, pid=pid, window_id=window_id)
    except AdapterError:
        raise
    except (Image.UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise AdapterError("action_failed", "the window capture did not return a readable PNG") from exc


def desktop_image_data(adapter: Any, png: bytes, frame: dict[str, Any], *, inline: bool = False) -> dict[str, Any]:
    """Shape one visual read payload: inline base64 only when explicitly requested and small enough."""
    data: dict[str, Any] = {"view": "image", "mime_type": "image/png", "coordinate_frame": frame}
    if len(png) > MAX_PNG_BYTES:
        raise AdapterError("image_too_large", f"the capture is {len(png)} bytes, above the {MAX_PNG_BYTES}-byte cap")
    if inline:
        if len(png) > MAX_INLINE_BYTES:
            raise AdapterError(
                "image_too_large",
                f"the inline capture is {len(png)} bytes, above the {MAX_INLINE_BYTES}-byte inline cap; use inline=false",
            )
        data["image_base64"] = base64.b64encode(png).decode("ascii")
        return data
    data["path"] = adapter.store_screenshot(png)
    return data
