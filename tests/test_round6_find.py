"""Round 6 regression tests for honest find precision."""

from __future__ import annotations

from grounder.records import Element, Page
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.refs import SurfaceState


def nav_page() -> Page:
    return Page(
        "p", "https://example.test/", "x", "Shop", [800, 600], [800, 600],
        [
            Element(1, "link", "Home", "header", href="/", node_id="n1"),
            Element(2, "link", "Sale", "header", href="/sale", node_id="n2"),
            Element(3, "link", "Contact Us", "footer", href="/contact", node_id="n3"),
        ],
    )


def test_find_does_not_invent_navigation_near_matches_for_unrelated_text():
    out = find_text_data(SurfaceState("web-1", "web", "web"), nav_page(), "zzz nonexistent warranty detail", 5)
    assert out["status"] == "absent"
    assert out["matches"] == []
    assert "next_call" not in out


def test_find_suppresses_zero_similarity_menu_fallback_noise():
    out = find_text_data(SurfaceState("web-1", "web", "web"), nav_page(), "refund policy", 5)
    assert all(match["score"] >= 12 for match in out["matches"])
    assert not [match for match in out["matches"] if match["type"] == "navigation" and match["score"] <= 8]
