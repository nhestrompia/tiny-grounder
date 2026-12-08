from __future__ import annotations

import pytest

from tools.ax_gap_audit import (
    AuditRow,
    VisualEstimate,
    audit_payload,
    combine,
    covered_by_ax,
    merge_candidates,
    ocr_absent_candidates,
    pick_text,
)

PIL = pytest.importorskip("PIL.Image")
import PIL.Image

from tools.ax_gap_audit import icon_absent_candidates


def element(tag="AXButton", text="", role="button", box=None):
    return {
        "tag": tag,
        "role": role,
        "text": text,
        "abs_box": box or [10, 10, 24, 24],
    }


def payload(elements):
    return {"viewport": [200, 200], "doc_size": [200, 200], "origin": [0, 0], "elements": elements, "walk_ms": 12.5}


def test_pick_text_counts_ax_help_as_accessible_name():
    assert pick_text({"title": "", "description": "", "help": "Share", "text": ""}) == "Share"


def test_audit_counts_controls_after_fallback_and_ignores_static_text():
    row = audit_payload(
        "fixture",
        payload([
            element(text=""),
            element(text="Save"),
            element(tag="AXStaticText", text="", role="text"),
        ]),
    )
    assert row.interactive_controls == 2
    assert row.unnamed_controls == 1
    assert row.ax_walk_ms == 12.5
    assert row.node_count == 3


def test_visual_estimate_feeds_absent_rate():
    row = audit_payload(
        "fixture",
        payload([element(text="Save"), element(text="")]),
        visual=VisualEstimate(absent=2, text_candidates=1, icon_candidates=2, zone_counts={"toolbar": 2}),
    )
    assert row.absent_estimate == 2
    assert row.absent_text_candidates == 1
    assert row.absent_icon_candidates == 2


def test_combine_uses_default_rows_and_excludes_visual_failures_from_absent_denominator():
    good = AuditRow("a", 10, 2, 0, 0, absent_estimate=3, unnamed_kinds={"toolbar icon button": 2})
    manual = AuditRow("a", 20, 8, 0, 0, variant="manual-accessibility", absent_estimate=2)
    no_visual = AuditRow("b", 10, 1, 0, 0, absent_estimate=9, visual_error="no screen permission")
    result = combine([good, manual, no_visual])
    assert result["interactive_controls"] == 20
    assert result["unnamed_controls"] == 3
    assert result["p_unnamed_real"] == pytest.approx(3 / 20)
    assert result["absent_visual_controls"] == 10
    assert result["absent_estimate"] == 3
    assert result["p_absent_real"] == pytest.approx(3 / 13)
    assert result["top_unnamed_kinds"] == {"toolbar icon button": 2}


def test_candidate_merge_counts_icon_plus_label_once():
    merged = merge_candidates([
        {"kind": "icon-blob", "zone": "toolbar", "box": [40, 40, 12, 12]},
        {"kind": "ocr-text", "zone": "toolbar", "box": [56, 40, 42, 14]},
        {"kind": "icon-blob", "zone": "toolbar", "box": [130, 40, 12, 12]},
    ])
    assert len(merged) == 2


def test_ocr_candidates_are_zone_size_and_coverage_filtered():
    viewport = [300, 200]
    frames = [[20, 30, 100, 24]]
    candidates = ocr_absent_candidates(
        [
            [24, 32, 50, 12],    # covered by an AX control
            [140, 32, 50, 12],   # toolbar, uncovered
            [20, 140, 50, 12],   # sidebar, uncovered
            [150, 140, 50, 12],  # content zone
            [140, 32, 50, 40],   # too tall
        ],
        viewport,
        frames,
    )
    assert [(item["zone"], item["box"]) for item in candidates] == [
        ("toolbar", [140, 32, 50, 12]),
        ("sidebar", [20, 140, 50, 12]),
    ]


def test_covered_by_ax_uses_centre_or_material_overlap():
    assert covered_by_ax([10, 10, 10, 10], [[12, 12, 30, 30]])
    assert covered_by_ax([0, 0, 20, 20], [[5, 5, 30, 30]])
    assert not covered_by_ax([0, 0, 10, 10], [[30, 30, 10, 10]])


def test_icon_detector_finds_uncovered_toolbar_blob_and_suppresses_covered_blob():
    image = PIL.Image.new("RGB", (300, 300), (238, 238, 238))
    for x in range(240, 252):
        for y in range(42, 54):
            image.putpixel((x, y), (30, 30, 30))
    found = icon_absent_candidates(image, [300, 300], [], [])
    assert len(found) == 1
    assert found[0]["zone"] == "toolbar"
    covered = icon_absent_candidates(image, [300, 300], [[238, 40, 20, 20]], [])
    assert covered == []
