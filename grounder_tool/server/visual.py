"""Shared visual-byte helpers for native desktop screenshot/OCR reads.

All capture is scoped to one already-identified window: there are no full-desktop capture APIs here.
`window_png` validates and crops a decoded capture in window-relative coordinates; `desktop_image_data`
shapes the core payload, defaulting to a private on-disk path rather than inline base64. MCP transport
images use `prepare_mcp_image`, which resizes and compresses without changing the coordinate frame that
authorizes `click_at`.
"""

from __future__ import annotations

import base64
import math
from dataclasses import dataclass
from io import BytesIO
from typing import Any

from grounder_tool.server.adapter import AdapterError

MAX_PNG_BYTES = 8 * 1024 * 1024
MAX_INLINE_BYTES = 64 * 1024
MAX_MCP_IMAGE_BYTES = 1024 * 1024
DEFAULT_MCP_MAX_SIDE = 1280
MAX_IMAGE_PIXELS = 16_000_000


@dataclass(frozen=True)
class ImageToolResult:
    """Transport-coupled screenshot result: compact metadata text plus binary image content."""

    text: str
    data: bytes
    mime_type: str


def _finite4(values: list[float]) -> bool:
    try:
        return len(values) == 4 and all(not isinstance(v, bool) and math.isfinite(float(v)) for v in values)
    except (TypeError, ValueError, OverflowError):
        return False


def _finite2(values: list[float]) -> bool:
    try:
        return len(values) == 2 and all(not isinstance(v, bool) and math.isfinite(float(v)) for v in values)
    except (TypeError, ValueError, OverflowError):
        return False


def _validate_image_header(source: Any) -> None:
    width, height = int(source.width), int(source.height)
    if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
        raise AdapterError("image_too_large", f"the capture is {width}x{height}, above the {MAX_IMAGE_PIXELS}-pixel cap")


def _decode_png(png: bytes):
    from PIL import Image

    if len(png) > MAX_PNG_BYTES:
        raise AdapterError("image_too_large", f"the capture is {len(png)} bytes, above the {MAX_PNG_BYTES}-byte cap")
    try:
        with Image.open(BytesIO(png), formats=["PNG"]) as source:
            _validate_image_header(source)
            return source.copy()
    except AdapterError:
        raise
    except (Image.UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise AdapterError("action_failed", "the capture did not contain a readable PNG") from exc


def window_png(
    image: Any,
    bounds: list[float],
    crop: list[float] | None,
    *,
    units: str,
    pid: int,
    window_id: int,
    encoded: bytes | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Validate, crop and PNG-encode one window capture.

    `bounds` is the screen-space window `[x, y, w, h]` the capture was taken from; `crop` is an optional
    screen-space element rectangle intersected with that window. Pixel scaling uses the ratio between the
    decoded image size and the window size so Retina-class captures crop correctly. When `encoded` is the
    already-validated PNG byte stream for an uncropped capture, it is reused rather than pointlessly
    re-encoded by PIL.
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
    capture_offset = [0.0, 0.0]
    x_ratio = width / bw
    y_ratio = height / bh
    working = image
    cropped = False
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
        px_left = min(max(px_left, 0), width - 1)
        px_top = min(max(px_top, 0), height - 1)
        px_right = min(max(px_right, px_left + 1), width)
        px_bottom = min(max(px_bottom, px_top + 1), height)
        working = image.crop((px_left, px_top, px_right, px_bottom))
        scope = "element"
        origin = "element_top_left"
        region = [(px_right - px_left) / x_ratio, (px_bottom - px_top) / y_ratio]
        capture_offset = [px_left / x_ratio, px_top / y_ratio]
        cropped = True

    if cropped or encoded is None:
        buffer = BytesIO()
        working.save(buffer, format="PNG")
        png = buffer.getvalue()
    else:
        png = encoded
    if len(png) > MAX_PNG_BYTES:
        raise AdapterError("image_too_large", f"the encoded window capture is {len(png)} bytes, above the {MAX_PNG_BYTES}-byte cap")
    frame = {
        "scope": scope,
        "origin": origin,
        "units": units,
        "viewport": [region[0], region[1]],
        "image_size": [working.width, working.height],
        "backing_scale": [x_ratio, y_ratio],
        "capture_offset": capture_offset,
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
    Decoding validates the capture, while the original PNG bytes are reused for uncropped reads.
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
        with open(path, "rb") as handle:
            encoded = handle.read()
        with Image.open(BytesIO(encoded), formats=["PNG"]) as source:
            _validate_image_header(source)
            image = source.copy()
        return window_png(image, bounds, crop, units=units, pid=pid, window_id=window_id, encoded=encoded)
    except AdapterError:
        raise
    except (Image.UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise AdapterError("action_failed", "the window capture did not return a readable PNG") from exc


def annotate_image_frame(frame: dict[str, Any], width: int, height: int) -> dict[str, Any]:
    """Return a copy with pixel dimensions and backing scale needed for OCR/visual coordinate conversion."""
    out = dict(frame)
    viewport = out.get("viewport")
    out["image_size"] = [int(width), int(height)]
    out.setdefault("capture_offset", [0.0, 0.0])
    if "backing_scale" not in out and isinstance(viewport, list) and _finite2(viewport) and float(viewport[0]) > 0 and float(viewport[1]) > 0:
        out["backing_scale"] = [int(width) / float(viewport[0]), int(height) / float(viewport[1])]
    return out


def crop_viewport_png(png: bytes, frame: dict[str, Any], crop: list[float]) -> tuple[bytes, dict[str, Any]]:
    """Crop one viewport screenshot using viewport-relative coordinates in the frame's units."""
    viewport = frame.get("viewport")
    if not isinstance(viewport, list) or not _finite2(viewport) or float(viewport[0]) <= 0 or float(viewport[1]) <= 0:
        raise AdapterError("invalid_bounds", "the screenshot coordinate frame has no valid viewport")
    image = _decode_png(png)
    cropped_png, cropped_frame = window_png(
        image,
        [0.0, 0.0, float(viewport[0]), float(viewport[1])],
        crop,
        units=str(frame.get("units", "css_pixels")),
        pid=0,
        window_id=0,
        encoded=png,
    )
    merged = dict(frame)
    for key in ("scope", "origin", "units", "viewport", "image_size", "backing_scale", "capture_offset"):
        merged[key] = cropped_frame[key]
    return cropped_png, merged


def _jpeg_ready(image: Any):
    if image.mode == "RGB":
        return image
    if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
        from PIL import Image

        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def _encode_jpeg(image: Any, quality: int) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def validate_mcp_max_side(max_side: Any) -> None:
    if isinstance(max_side, bool) or not isinstance(max_side, int) or not 1 <= max_side <= 8192:
        raise AdapterError("invalid_argument", "max_side must be an integer from 1 to 8192")


def prepare_mcp_image(
    png: bytes,
    frame: dict[str, Any],
    *,
    max_side: int = DEFAULT_MCP_MAX_SIDE,
    max_bytes: int = MAX_MCP_IMAGE_BYTES,
) -> tuple[bytes, str, dict[str, Any]]:
    """Resize/compress one PNG capture for MCP ImageContent without altering its coordinate semantics.

    The returned metadata distinguishes image pixels from frame units. `image.scale` is the multiplier
    from frame units (CSS pixels or screen points) to delivered image pixels. Web captures are visual
    reads only; policy-enabled UIA frames, including element crops, can supply `click_at` coordinates.
    """
    validate_mcp_max_side(max_side)
    from PIL import Image as PILImage

    image = _decode_png(png)
    original_width, original_height = int(image.width), int(image.height)
    longest = max(original_width, original_height)
    resize_ratio = min(1.0, max_side / longest)
    target_size = (
        max(1, int(round(original_width * resize_ratio))),
        max(1, int(round(original_height * resize_ratio))),
    )

    direct_png = False
    jpeg_candidate = b""
    if resize_ratio == 1.0 and len(png) <= max_bytes:
        if len(png) <= 128 * 1024:
            direct_png = True
        else:
            # Encode the q85 comparison only when the PNG is large enough for the comparison to matter.
            jpeg_candidate = _encode_jpeg(_jpeg_ready(image), 85)
            direct_png = len(png) <= len(jpeg_candidate)
    if direct_png:
        data = png
        mime_type = "image/png"
        out_width, out_height = original_width, original_height
    else:
        working = image.resize(target_size, resample=PILImage.Resampling.LANCZOS) if target_size != image.size else image.copy()
        rgb = _jpeg_ready(working)
        data = jpeg_candidate
        for quality in (85, 70, 55, 40):
            if resize_ratio == 1.0 and quality == 85 and jpeg_candidate:
                candidate = jpeg_candidate
            else:
                candidate = _encode_jpeg(rgb, quality)
            if not data or len(candidate) < len(data):
                data = candidate
            if len(data) <= max_bytes:
                break
        while len(data) > max_bytes and max(rgb.size) > 320:
            reduced = (max(1, int(rgb.width * 0.85)), max(1, int(rgb.height * 0.85)))
            rgb = rgb.resize(reduced, resample=PILImage.Resampling.LANCZOS)
            data = _encode_jpeg(rgb, 40)
        if len(data) > max_bytes:
            raise AdapterError("image_too_large", f"the compressed capture is {len(data)} bytes, above the {max_bytes}-byte cap")
        mime_type = "image/jpeg"
        out_width, out_height = int(rgb.width), int(rgb.height)

    annotated = annotate_image_frame(frame, original_width, original_height)
    viewport = annotated.get("viewport") if isinstance(annotated.get("viewport"), list) else [0.0, 0.0]
    if _finite2(viewport) and float(viewport[0]) > 0 and float(viewport[1]) > 0:
        scale = [out_width / float(viewport[0]), out_height / float(viewport[1])]
    else:
        scale = [out_width / original_width, out_height / original_height]
    metadata = {
        "mime_type": mime_type,
        "bytes": len(data),
        "size": [out_width, out_height],
        "source_size": [original_width, original_height],
        "scale": [round(float(scale[0]), 6), round(float(scale[1]), 6)],
        "max_side": max_side,
    }
    return data, mime_type, {"coordinate_frame": annotated, "image": metadata}


def ocr_box_in_frame_units(box: Any, frame: dict[str, Any]) -> list[float] | None:
    """Convert one OCR image-pixel box into the frame units used by coordinate actions."""
    if not isinstance(box, list) or not _finite4(box):
        return None
    x, y, width, height = (float(v) for v in box)
    if width <= 0 or height <= 0:
        return None
    scale = frame.get("backing_scale")
    if not isinstance(scale, list) or not _finite2(scale) or float(scale[0]) <= 0 or float(scale[1]) <= 0:
        image_size = frame.get("image_size")
        viewport = frame.get("viewport")
        if not (
            isinstance(image_size, list) and _finite2(image_size)
            and isinstance(viewport, list) and _finite2(viewport)
            and float(image_size[0]) > 0 and float(image_size[1]) > 0
            and float(viewport[0]) > 0 and float(viewport[1]) > 0
        ):
            return None
        scale = [float(image_size[0]) / float(viewport[0]), float(image_size[1]) / float(viewport[1])]
    offset = frame.get("capture_offset") if isinstance(frame.get("capture_offset"), list) else [0.0, 0.0]
    if not _finite2(offset):
        offset = [0.0, 0.0]
    sx, sy = float(scale[0]), float(scale[1])
    return [
        round(float(offset[0]) + x / sx, 1),
        round(float(offset[1]) + y / sy, 1),
        round(width / sx, 1),
        round(height / sy, 1),
    ]


def ocr_lines_in_frame_units(lines: list[dict[str, Any]], frame: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert OCR boxes and add centers in the exact coordinate system accepted by `click_at`."""
    converted = []
    for line in lines:
        if not isinstance(line, dict):
            continue
        box = ocr_box_in_frame_units(line.get("box"), frame)
        if box is None:
            continue
        converted.append({
            "text": str(line.get("text", ""))[:300],
            "box": box,
            "center": [round(box[0] + box[2] / 2, 1), round(box[1] + box[3] / 2, 1)],
        })
    return converted


def desktop_image_data(adapter: Any, png: bytes, frame: dict[str, Any], *, inline: bool = False) -> dict[str, Any]:
    """Shape one visual read payload: inline base64 only when explicitly requested and within the 64 KiB cap."""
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
