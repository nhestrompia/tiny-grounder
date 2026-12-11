"""Read-only real-application AX-gap prevalence audit.

This tool is intentionally separate from the fixture benchmark. It audits a pre-registered corpus of real
macOS applications and reports two different mechanisms after the same text fallback order used by axdump:
interactive controls that remain unnamed, and controls visible in toolbar/sidebar regions but absent from the
AX projection. It performs no input and makes no network or model calls.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

try:
    import numpy as np
    from PIL import Image
except ImportError:  # visual estimation is macOS-only; saved-dump analysis still works without Pillow
    np = None
    Image = None

from grounder.extract.ax import AXDUMP, macos_helper

OCRLINES = macos_helper("ocrlines", require=False)

# Compact canary API semantics. The live audit below deliberately uses the broader actionable set in
# INTERACTIVE_TAGS; audit_payload defaults to this compact set so saved canary fixtures keep stable semantics.
CANARY_INTERACTIVE_TAGS = {
    "AXButton", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXSegmentedControl",
    "AXRow", "AXCell",
}
INTERACTIVE_TAGS = CANARY_INTERACTIVE_TAGS | {
    "AXLink", "AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXSlider", "AXIncrementor",
    "AXDisclosureTriangle", "AXGroup", "AXUnknown", "AXMenuItem",
}
GENERIC_TEXT = {"", "button", "axbutton", "image", "icon"}

# Pre-registration is part of the measurement: expected probes are declared before looking at any prevalence
# result. `probes` are semantic controls a sighted tester can see in the first window. A probe is absent only
# when no interactive extracted node matches its label or stable identifier/bounds evidence.
DEFAULT_CORPUS: dict[str, Any] = {
    "version": 1,
    "apps": [
        {
            "app": "Calculator",
            "start_state": "standard calculator window, English macOS UI",
            "probes": [
                {"label": "0"}, {"label": "1"}, {"label": "2"}, {"label": "Add"},
                {"label": "Multiply"}, {"label": "Equals"}, {"label": "Clear"},
            ],
        },
        {
            "app": "System Settings",
            "start_state": "root settings window, English macOS UI",
            "probes": [{"label": "General"}, {"label": "Accessibility"}, {"label": "Wi-Fi"}],
        },
    ],
}


@dataclass(frozen=True)
class AuditRow:
    app: str
    interactive_controls: int
    unnamed_controls: int
    expected_probes: int
    absent_probes: int
    error: str = ""
    variant: str = "default"
    absent_estimate: int = 0
    absent_text_candidates: int = 0
    absent_icon_candidates: int = 0
    absent_zone_counts: dict[str, int] | None = None
    ax_walk_ms: float | None = None
    node_count: int = 0
    visual_error: str = ""
    launched: bool = False
    unnamed_kinds: dict[str, int] | None = None


@dataclass(frozen=True)
class VisualEstimate:
    absent: int
    text_candidates: int
    icon_candidates: int
    zone_counts: dict[str, int]
    error: str = ""


class LiveAuditError(RuntimeError):
    pass


def collapse(text: Any) -> str:
    return " ".join(str(text or "").split())[:80]


def pick_text(element: dict[str, Any]) -> str:
    """Mirror axdump pickText: title, description, non-secret value, help, placeholder.

    Normal axdump JSON has already applied this fallback and exposes only `text`; raw enriched audit rows may
    expose the component fields. In either case AXHelp is deliberately counted as a real accessible name here,
    so it must not inflate `p_unnamed_real`.
    """
    if "text" in element and not any(key in element for key in ("title", "description", "help", "placeholder")):
        return collapse(element.get("text"))
    for key in ("title", "description", "value", "help", "placeholder", "text"):
        value = collapse(element.get(key))
        if value:
            return value
    return ""


def interactive_elements(payload: dict[str, Any], tags: Iterable[str] | None = None) -> list[dict[str, Any]]:
    wanted = set(tags or CANARY_INTERACTIVE_TAGS)
    return [element for element in payload.get("elements", []) if element.get("tag") in wanted]


def probe_matches(probe: dict[str, Any], element: dict[str, Any]) -> bool:
    label = str(probe.get("label") or "").casefold()
    if label and collapse(label).casefold() == pick_text(element).casefold():
        return True
    identifier = str(probe.get("identifier") or "")
    element_identifier = str(element.get("identifier") or element.get("automation_id") or "")
    if identifier and identifier == element_identifier:
        return True
    bounds = probe.get("bounds")
    actual = element.get("abs_box")
    if isinstance(bounds, list) and isinstance(actual, list) and len(bounds) == len(actual) == 4:
        return all(abs(float(a) - float(b)) <= 2.0 for a, b in zip(bounds, actual))
    return False


def valid_box(box: Any) -> bool:
    return isinstance(box, list) and len(box) == 4 and box[2] > 0 and box[3] > 0


def window_relative_box(element: dict[str, Any], payload: dict[str, Any]) -> list[float] | None:
    box = element.get("abs_box")
    origin = payload.get("origin") or [0, 0]
    if not valid_box(box) or not isinstance(origin, list) or len(origin) != 2:
        return None
    return [float(box[0]) - float(origin[0]), float(box[1]) - float(origin[1]), float(box[2]), float(box[3])]


def zone_for_box(box: list[float], viewport: list[int] | list[float]) -> str:
    width, height = float(viewport[0]), float(viewport[1])
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    toolbar_high = min(110.0, height * 0.22)
    sidebar_width = min(320.0, width * 0.34)
    sidebar_top = max(48.0, height * 0.10)
    if 24.0 <= cy <= toolbar_high:
        return "toolbar"
    if cx <= sidebar_width and cy > sidebar_top:
        return "sidebar"
    return "content"


def unnamed_kind(element: dict[str, Any], payload: dict[str, Any]) -> str:
    role = str(element.get("role") or element.get("tag") or "control")
    box = window_relative_box(element, payload)
    zone = "content"
    small = False
    if box is not None and payload.get("viewport"):
        zone = zone_for_box(box, payload["viewport"])
        small = box[2] <= 48 and box[3] <= 40
    if small and role in {"button", "other"}:
        return f"{zone} icon {role}"
    if small:
        return f"{zone} small {role}"
    return f"{zone} {role}"


def audit_payload(
    app: str,
    payload: dict[str, Any],
    probes: Iterable[dict[str, Any]] = (),
    *,
    visual: VisualEstimate | None = None,
    variant: str = "default",
    launched: bool = False,
    tags: Iterable[str] | None = None,
) -> AuditRow:
    controls = interactive_elements(payload, tags)
    unnamed_counter: Counter[str] = Counter()
    unnamed = 0
    for element in controls:
        if pick_text(element).casefold() in GENERIC_TEXT:
            unnamed += 1
            unnamed_counter[unnamed_kind(element, payload)] += 1
    probe_list = list(probes)
    absent = 0
    for probe in probe_list:
        if not any(probe_matches(probe, element) for element in controls):
            absent += 1
    visual = visual or VisualEstimate(0, 0, 0, {})
    return AuditRow(
        app, len(controls), int(unnamed), len(probe_list), absent,
        variant=variant, absent_estimate=visual.absent,
        absent_text_candidates=visual.text_candidates, absent_icon_candidates=visual.icon_candidates,
        absent_zone_counts=dict(visual.zone_counts),
        ax_walk_ms=_float_or_none(payload.get("_audit_wall_ms")),
        node_count=len(payload.get("elements", [])), visual_error=visual.error, launched=launched,
        unnamed_kinds=dict(unnamed_counter),
    )


def _float_or_none(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def row_dict(row: AuditRow) -> dict[str, Any]:
    out = dict(row.__dict__)
    out["p_unnamed"] = (row.unnamed_controls / row.interactive_controls) if row.interactive_controls else None
    visual_total = row.interactive_controls + row.absent_estimate
    out["p_absent"] = (row.absent_estimate / visual_total) if visual_total and not row.visual_error else None
    return out


def spread(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"min": None, "median": None, "mean": None, "max": None}
    return {"min": min(values), "median": statistics.median(values), "mean": statistics.mean(values), "max": max(values)}


def combine(rows: list[AuditRow]) -> dict[str, Any]:
    measured = [row for row in rows if not row.error]
    primary = [row for row in measured if row.variant == "default"] or measured
    controls = sum(row.interactive_controls for row in primary)
    unnamed = sum(row.unnamed_controls for row in primary)
    probes = sum(row.expected_probes for row in primary)
    absent_probes = sum(row.absent_probes for row in primary)
    visual_rows = [row for row in primary if not row.visual_error]
    visual_controls = sum(row.interactive_controls for row in visual_rows)
    absent_estimate = sum(row.absent_estimate for row in visual_rows)
    unnamed_kinds: Counter[str] = Counter()
    for row in primary:
        unnamed_kinds.update(row.unnamed_kinds or {})
    p_unnamed_values = [row.unnamed_controls / row.interactive_controls for row in primary if row.interactive_controls]
    p_absent_values = [
        row.absent_estimate / (row.interactive_controls + row.absent_estimate)
        for row in visual_rows if row.interactive_controls + row.absent_estimate
    ]
    large_rows = [row for row in primary if row.interactive_controls >= 15]
    large_controls = sum(row.interactive_controls for row in large_rows)
    large_unnamed = sum(row.unnamed_controls for row in large_rows)
    small_rows = [row for row in primary if 0 < row.interactive_controls < 15]
    return {
        "type": "ax-gap-audit-summary",
        "apps": [row_dict(row) for row in rows],
        "interactive_controls": controls,
        "unnamed_controls": unnamed,
        "p_unnamed_real": (unnamed / controls) if controls else None,
        "small_denominator_threshold": 15,
        "small_denominator_apps": [row.app for row in small_rows],
        "large_denominator_interactive_controls": large_controls,
        "large_denominator_unnamed_controls": large_unnamed,
        "p_unnamed_real_without_small_denominators": (large_unnamed / large_controls) if large_controls else None,
        "expected_probes": probes,
        "absent_probes": absent_probes,
        "p_absent_probes": (absent_probes / probes) if probes else None,
        "absent_visual_controls": visual_controls,
        "absent_estimate": absent_estimate,
        "p_absent_real": (absent_estimate / (visual_controls + absent_estimate)) if visual_controls + absent_estimate else None,
        "unnamed_app_spread": spread(p_unnamed_values),
        "absent_app_spread": spread(p_absent_values),
        "top_unnamed_kinds": dict(unnamed_kinds.most_common(12)),
        "measured_apps": len(primary),
        "visual_measured_apps": len(visual_rows),
        "unavailable_apps": [row.app for row in rows if row.error],
        "note": "unnamed prevalence is after axdump pickText fallbacks; absent prevalence is the pre-registered visual toolbar/sidebar heuristic, not a exact semantic control census",
    }


def load_corpus(path: Path | None) -> dict[str, Any]:
    if path is None:
        return DEFAULT_CORPUS
    return json.loads(path.read_text(encoding="utf-8"))


def audit_dump(app: str, dump: dict[str, Any], probes: Iterable[dict[str, Any]]) -> AuditRow:
    return audit_payload(app, dump, probes)


# ---- visual absence heuristic ---------------------------------------------------------------------------------

def intersection_area(a: list[float], b: list[float]) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def covered_by_ax(box: list[float], frames: list[list[float]], pad: float = 2.0) -> bool:
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    area = max(1.0, box[2] * box[3])
    for frame in frames:
        x, y, w, h = frame
        if x - pad <= cx <= x + w + pad and y - pad <= cy <= y + h + pad:
            return True
        if intersection_area(box, frame) / area > 0.25:
            return True
    return False


def ax_control_frames(payload: dict[str, Any], controls: list[dict[str, Any]]) -> list[list[float]]:
    frames = []
    for element in controls:
        box = window_relative_box(element, payload)
        if box is not None:
            frames.append(box)
    return frames


def logical_box(box: list[float], sx: float, sy: float) -> list[float]:
    return [box[0] / sx, box[1] / sy, box[2] / sx, box[3] / sy]


def ocr_boxes(png_path: Path, viewport: list[int], binary: Path = OCRLINES) -> list[list[float]]:
    proc = subprocess.run([str(binary), str(png_path)], capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise LiveAuditError(proc.stderr.strip() or f"ocrlines exited with {proc.returncode}")
    payload = json.loads(proc.stdout)
    sx = float(payload["width"]) / max(1.0, float(viewport[0]))
    sy = float(payload["height"]) / max(1.0, float(viewport[1]))
    # Deliberately keep only geometry. Recognized strings are process-local and never written anywhere.
    return [logical_box(line["box"], sx, sy) for line in payload.get("lines", []) if valid_box(line.get("box"))]


def ocr_absent_candidates(boxes: list[list[float]], viewport: list[int], frames: list[list[float]]) -> list[dict[str, Any]]:
    candidates = []
    for box in boxes:
        if not (8 <= box[3] <= 24 and 12 <= box[2] <= 220):
            continue
        zone = zone_for_box(box, viewport)
        if zone == "content" or covered_by_ax(box, frames):
            continue
        candidates.append({"kind": "ocr-text", "zone": zone, "box": box})
    return candidates


def roi_mask(shape: tuple[int, int], viewport: list[int]) -> np.ndarray:
    height, width = shape
    yy, xx = np.mgrid[:height, :width]
    vw, vh = float(viewport[0]), float(viewport[1])
    toolbar_high = min(110.0, vh * 0.22)
    sidebar_width = min(320.0, vw * 0.34)
    sidebar_top = max(48.0, vh * 0.10)
    toolbar = (yy >= 24.0) & (yy <= toolbar_high)
    sidebar = (xx <= sidebar_width) & (yy > sidebar_top)
    return toolbar | sidebar


def dilate(mask: np.ndarray, iterations: int = 2) -> np.ndarray:
    out = mask.astype(bool)
    for _ in range(iterations):
        padded = np.pad(out, 1, mode="constant")
        grown = np.zeros_like(out)
        for dy in range(3):
            for dx in range(3):
                grown |= padded[dy:dy + out.shape[0], dx:dx + out.shape[1]]
        out = grown
    return out


def component_stats(mask: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    height, width = mask.shape
    labels = np.zeros((height, width), dtype=np.int32)
    parent = [0]

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for y in range(height):
        for x in np.flatnonzero(mask[y]):
            x = int(x)
            neighbours = []
            if x and labels[y, x - 1]:
                neighbours.append(int(labels[y, x - 1]))
            if y:
                for xx in (x - 1, x, x + 1):
                    if 0 <= xx < width and labels[y - 1, xx]:
                        neighbours.append(int(labels[y - 1, xx]))
            if not neighbours:
                label = len(parent)
                parent.append(label)
                labels[y, x] = label
            else:
                label = min(neighbours)
                labels[y, x] = label
                for other in neighbours:
                    union(label, other)

    stats: dict[int, list[int]] = {}
    for y in range(height):
        for x in np.flatnonzero(mask[y]):
            root = find(int(labels[y, int(x)]))
            if root not in stats:
                stats[root] = [int(x), y, int(x), y, 0]
            item = stats[root]
            item[0] = min(item[0], int(x)); item[1] = min(item[1], y)
            item[2] = max(item[2], int(x)); item[3] = max(item[3], y)
            item[4] += 1
    return [(x0, y0, x1, y1, count) for x0, y0, x1, y1, count in stats.values()]


def padded_intersects(a: list[float], b: list[float], xpad: float = 8.0, ypad: float = 4.0) -> bool:
    return (
        a[0] - xpad < b[0] + b[2] and b[0] - xpad < a[0] + a[2]
        and a[1] - ypad < b[1] + b[3] and b[1] - ypad < a[1] + a[3]
    )


def merge_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    parent = list(range(len(candidates)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i, first in enumerate(candidates):
        for j in range(i + 1, len(candidates)):
            if padded_intersects(first["box"], candidates[j]["box"]):
                union(i, j)
    clusters: dict[int, dict[str, Any]] = {}
    for i, candidate in enumerate(candidates):
        root = find(i)
        if root not in clusters:
            clusters[root] = {"kinds": set(), "zones": set(), "count": 0}
        clusters[root]["kinds"].add(candidate["kind"])
        clusters[root]["zones"].add(candidate["zone"])
        clusters[root]["count"] += 1
    return [
        {"kinds": sorted(item["kinds"]), "zones": sorted(item["zones"]), "count": item["count"]}
        for item in clusters.values()
    ]


def icon_absent_candidates(
    image: Image.Image,
    viewport: list[int],
    frames: list[list[float]],
    text_boxes: list[list[float]],
) -> list[dict[str, Any]]:
    if np is None or Image is None:
        raise LiveAuditError("Pillow and numpy are required for visual absence estimation")
    width, height = int(viewport[0]), int(viewport[1])
    logical = image.convert("RGB").resize((width, height), Image.Resampling.BILINEAR)
    rgb = np.asarray(logical).astype(np.float32) / 255.0
    roi = roi_mask((height, width), viewport)
    for box in text_boxes:
        x0 = max(0, int(np.floor(box[0] - 3))); y0 = max(0, int(np.floor(box[1] - 3)))
        x1 = min(width, int(np.ceil(box[0] + box[2] + 3))); y1 = min(height, int(np.ceil(box[1] + box[3] + 3)))
        roi[y0:y1, x0:x1] = False
    if not np.any(roi):
        return []
    background = np.median(rgb[roi], axis=0)
    diff = np.sqrt(np.sum((rgb - background) ** 2, axis=2))
    maximum = rgb.max(axis=2)
    minimum = rgb.min(axis=2)
    saturation = (maximum - minimum) / np.maximum(maximum, 0.01)
    mask = roi & ((diff > 0.14) | ((saturation > 0.20) & (diff > 0.06)))
    base = mask.copy()
    mask = dilate(mask, iterations=2)
    candidates = []
    for x0, y0, x1, y1, _count in component_stats(mask):
        ox0, oy0, ox1, oy1 = x0 + 2, y0 + 2, x1 + 1 - 2, y1 + 1 - 2
        bw, bh = ox1 - ox0, oy1 - oy0
        if not (7 <= bw <= 36 and 7 <= bh <= 36):
            continue
        if bw / max(1, bh) < 0.25 or bw / max(1, bh) > 4.0:
            continue
        ox0c, oy0c = max(0, ox0), max(0, oy0)
        ox1c, oy1c = min(width, ox1), min(height, oy1)
        if ox1c <= ox0c or oy1c <= oy0c:
            continue
        pixels = int(base[oy0c:oy1c, ox0c:ox1c].sum())
        if not (12 <= pixels <= 800):
            continue
        box = [float(ox0c), float(oy0c), float(ox1c - ox0c), float(oy1c - oy0c)]
        zone = zone_for_box(box, viewport)
        if zone == "content" or covered_by_ax(box, frames):
            continue
        candidates.append({"kind": "icon-blob", "zone": zone, "box": box})
    return candidates


def estimate_absent_visual(
    png_path: Path,
    payload: dict[str, Any],
    controls: list[dict[str, Any]],
    ocrlines: Path = OCRLINES,
) -> VisualEstimate:
    viewport = [int(v) for v in payload.get("viewport", [0, 0])]
    if len(viewport) != 2 or viewport[0] <= 0 or viewport[1] <= 0:
        return VisualEstimate(0, 0, 0, {}, "invalid viewport")
    frames = ax_control_frames(payload, controls)
    try:
        text_boxes = ocr_boxes(png_path, viewport, ocrlines)
        text_candidates = ocr_absent_candidates(text_boxes, viewport, frames)
        with Image.open(png_path) as image:
            icon_candidates = icon_absent_candidates(image, viewport, frames, text_boxes)
    except Exception as exc:
        return VisualEstimate(0, 0, 0, {}, str(exc)[:160])
    clusters = merge_candidates(text_candidates + icon_candidates)
    zone_counts: Counter[str] = Counter()
    for cluster in clusters:
        for zone in cluster["zones"]:
            zone_counts[zone] += 1
    return VisualEstimate(len(clusters), len(text_candidates), len(icon_candidates), dict(zone_counts))


# ---- live macOS driver -----------------------------------------------------------------------------------------

def run_process(args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def app_running(app: str) -> bool:
    try:
        proc = subprocess.run(["osascript", "-e", f'application "{app}" is running'], capture_output=True, text=True, timeout=5)
        if proc.returncode == 0 and proc.stdout.strip() == "true":
            return True
    except Exception:
        pass
    return bool(app_bundle_pids(app))


def launch_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("ELECTRON_RUN_AS_NODE", None)
    return env


def activate_app(app: str, running: bool) -> None:
    if running:
        try:
            proc = subprocess.run(
                ["osascript", "-e", f'tell application "{app}" to activate'],
                capture_output=True, text=True, timeout=5,
            )
            if proc.returncode == 0:
                return
        except Exception:
            pass
    proc = subprocess.run(["open", "-a", app], capture_output=True, text=True, timeout=10, env=launch_env())
    if proc.returncode != 0:
        raise LiveAuditError(proc.stderr.strip() or f"open -a {app} failed")


def app_bundle_pids(app: str) -> list[int]:
    try:
        proc = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True, timeout=5)
    except Exception:
        return []
    marker = f"/{app}.app/Contents/MacOS/"
    pids = []
    for line in proc.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and marker in parts[1]:
            try:
                pids.append(int(parts[0]))
            except ValueError:
                pass
    return pids


def quit_app(app: str) -> None:
    try:
        subprocess.run(["osascript", "-e", f'tell application "{app}" to quit'], capture_output=True, text=True, timeout=4)
    except Exception:
        pass
    for pid in app_bundle_pids(app):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and app_bundle_pids(app):
        time.sleep(0.2)


def mail_configured() -> bool | None:
    try:
        proc = subprocess.run(
            ["osascript", "-e", 'tell application "Mail" to count of accounts'],
            capture_output=True, text=True, timeout=8,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    try:
        return int(proc.stdout.strip() or "0") > 0
    except ValueError:
        return None


def axdump_once(axdump: Path, app: str, timeout: float, manual: bool = False) -> tuple[dict[str, Any] | None, str]:
    args = [str(axdump), "--app", app, "--timeout", str(timeout)]
    # axdump enables AXManualAccessibility by default; the default-state measurement must opt out.
    args.append("--manual-accessibility" if manual else "--no-manual-accessibility")
    started = time.perf_counter()
    try:
        proc = run_process(args, timeout + 4)
    except Exception as exc:
        return None, type(exc).__name__
    wall_ms = (time.perf_counter() - started) * 1000.0
    if proc.returncode != 0:
        return None, proc.stderr.strip() or f"axdump exited with {proc.returncode}"
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return None, f"invalid axdump JSON: {exc}"
    # In-process audit metadata only. axdump stdout remains byte-identical to the normal dump format.
    payload["_audit_wall_ms"] = wall_ms
    return payload, ""


def wait_for_dump(axdump: Path, app: str, timeout: float, manual: bool = False, wait: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + wait
    last_error = "unknown"
    while time.monotonic() < deadline:
        payload, error = axdump_once(axdump, app, timeout, manual)
        if payload is not None:
            return payload
        last_error = error
        time.sleep(0.5)
    raise LiveAuditError(last_error)


def window_info(axdump: Path, app: str, manual: bool = False) -> dict[str, Any]:
    args = [str(axdump), "--app", app, "--timeout", "3", "--act", "window-info"]
    # axdump enables AXManualAccessibility by default; the default-state measurement must opt out.
    args.append("--manual-accessibility" if manual else "--no-manual-accessibility")
    proc = run_process(args, 8)
    if proc.returncode != 0:
        raise LiveAuditError(proc.stderr.strip() or f"window-info exited with {proc.returncode}")
    return json.loads(proc.stdout)


def capture_window(window_id: int, path: Path) -> None:
    proc = subprocess.run(
        ["screencapture", "-x", "-o", f"-l{window_id}", str(path)],
        capture_output=True, text=True, timeout=10,
    )
    if proc.returncode != 0 or not path.exists() or path.stat().st_size == 0:
        raise LiveAuditError(proc.stderr.strip() or "screencapture failed")


def visual_for_app(axdump: Path, ocrlines: Path, app: str, payload: dict[str, Any], controls: list[dict[str, Any]], workdir: Path, manual: bool) -> VisualEstimate:
    path = workdir / "window.png"
    try:
        info = window_info(axdump, app, manual)
        capture_window(int(info["window_id"]), path)
        return estimate_absent_visual(path, payload, controls, ocrlines)
    except Exception as exc:
        return VisualEstimate(0, 0, 0, {}, str(exc)[:160])
    finally:
        path.unlink(missing_ok=True)


def measure_variant(
    axdump: Path,
    ocrlines: Path,
    entry: dict[str, Any],
    workdir: Path,
    timeout: float,
    manual: bool,
    launched: bool,
    visual: bool,
) -> AuditRow:
    app = str(entry.get("app") or "")
    target = str(entry.get("bundle_id") or app)
    variant = "manual-accessibility" if manual else "default"
    try:
        if manual:
            axdump_once(axdump, target, min(timeout, 3.0), manual=True)
            time.sleep(2.0)
        payload = wait_for_dump(axdump, target, timeout, manual=manual)
    except LiveAuditError as exc:
        return AuditRow(app, 0, 0, len(entry.get("probes", [])), 0, str(exc)[:180], variant=variant, launched=launched)
    controls = interactive_elements(payload, INTERACTIVE_TAGS)
    estimate = visual_for_app(axdump, ocrlines, target, payload, controls, workdir, manual) if visual else VisualEstimate(0, 0, 0, {}, "visual disabled")
    return audit_payload(
        app, payload, entry.get("probes", []), visual=estimate,
        variant=variant, launched=launched, tags=INTERACTIVE_TAGS,
    )


def measure_app(
    axdump: Path,
    ocrlines: Path,
    entry: dict[str, Any],
    workdir: Path,
    timeout: float,
    visual: bool,
) -> list[AuditRow]:
    app = str(entry.get("app") or "")
    running_before = app_running(app)
    launched = False
    rows: list[AuditRow] = []
    try:
        if app == "Mail":
            configured = mail_configured()
            if configured is not True:
                if not running_before:
                    quit_app(app)
                return [AuditRow(app, 0, 0, len(entry.get("probes", [])), 0, "unavailable: Mail is not configured or account count is unavailable")]
        launched = not running_before
        activate_app(app, running_before)
        time.sleep(1.0)
        rows.append(measure_variant(axdump, ocrlines, entry, workdir, timeout, False, launched, visual))
        if entry.get("electron"):
            rows.append(measure_variant(axdump, ocrlines, entry, workdir, timeout, True, launched, visual))
    except Exception as exc:
        rows.append(AuditRow(app, 0, 0, len(entry.get("probes", [])), 0, type(exc).__name__, launched=launched))
    finally:
        if launched:
            quit_app(app)
    return rows


def console_locked() -> bool:
    try:
        proc = subprocess.run(["ioreg", "-n", "Root", "-d1", "-a"], capture_output=True, timeout=5)
        return bool(plistlib.loads(proc.stdout).get("IOConsoleLocked"))
    except Exception:
        return True


def run_live(
    corpus: dict[str, Any],
    axdump: Path,
    timeout: float = 8.0,
    *,
    ocrlines: Path = OCRLINES,
    visual: bool = True,
) -> dict[str, Any]:
    rows: list[AuditRow] = []
    entries = list(corpus.get("apps", []))
    locked_midway = False
    with tempfile.TemporaryDirectory(prefix="ax-gap-audit-") as temp:
        workdir = Path(temp)
        for index, entry in enumerate(entries):
            app = str(entry.get("app") or "")
            if console_locked():
                locked_midway = True
                for remaining in entries[index:]:
                    remaining_app = str(remaining.get("app") or "")
                    rows.append(AuditRow(
                        remaining_app, 0, 0, len(remaining.get("probes", [])), 0,
                        "not measured: macOS console locked before this app",
                    ))
                break
            print(f"[ax-gap-audit] measuring {app}", file=sys.stderr, flush=True)
            rows.extend(measure_app(axdump, ocrlines, entry, workdir, timeout, visual))
    result = combine(rows)
    result["partial"] = locked_midway
    if locked_midway:
        result["partial_reason"] = "macOS console locked before all pre-registered apps were measured"
    return result


def timestamped_output_path(path: Path, now: float | None = None) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() if now is None else now))
    suffix = path.suffix
    stem = path.name[:-len(suffix)] if suffix else path.name
    for counter in range(100):
        serial = f"-{counter:02d}" if counter else ""
        candidate = path.with_name(f"{stem}-{stamp}{serial}{suffix}")
        if not candidate.exists():
            return candidate
    raise LiveAuditError(f"could not allocate a new timestamped output path for {path}")


def write_new_result_file(path: Path, text: str) -> Path:
    candidate = timestamped_output_path(path)
    candidate.parent.mkdir(parents=True, exist_ok=True)
    try:
        with candidate.open("x", encoding="utf-8") as handle:
            handle.write(text + "\n")
    except FileExistsError as exc:
        raise LiveAuditError(f"refusing to overwrite existing results file: {candidate}") from exc
    return candidate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, help="pre-registered corpus JSON; defaults to the built-in read-only corpus")
    parser.add_argument("--axdump", type=Path, default=AXDUMP)
    parser.add_argument("--ocrlines", type=Path, default=OCRLINES)
    parser.add_argument("--dump", type=Path, action="append", help="evaluate one saved axdump JSON file instead of live auditing")
    parser.add_argument("--app", default="fixture", help="app name used with --dump")
    parser.add_argument("--timeout", type=float, default=8.0)
    parser.add_argument("--no-visual", action="store_true", help="measure AX only; absent estimates are marked unavailable")
    parser.add_argument("--out", type=Path, help="base path for a new timestamped sanitized JSON summary; existing files are never overwritten")
    args = parser.parse_args(argv)
    corpus = load_corpus(args.corpus)
    if args.dump:
        probes = []
        for entry in corpus.get("apps", []):
            if str(entry.get("app") or "").casefold() == args.app.casefold():
                probes = entry.get("probes", [])
                break
        rows = [audit_dump(args.app, json.loads(path.read_text(encoding="utf-8")), probes) for path in args.dump]
        result = combine(rows)
    else:
        if sys.platform != "darwin":
            result = {"type": "ax-gap-audit-summary", "error": "macOS required"}
            print(json.dumps(result, indent=2))
            return 2
        if console_locked():
            result = {"type": "ax-gap-audit-summary", "error": "macOS console is locked; live AX measurement refused"}
            print(json.dumps(result, indent=2))
            return 3
        result = run_live(corpus, args.axdump, args.timeout, ocrlines=args.ocrlines, visual=not args.no_visual)
    text = json.dumps(result, indent=2)
    if args.out:
        written = write_new_result_file(args.out, text)
        print(f"[ax-gap-audit] wrote {written}", file=sys.stderr)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
