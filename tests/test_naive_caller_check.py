from __future__ import annotations

from tools.naive_caller_check import run_checks


def test_naive_playwright_style_variants_are_accepted_or_helpfully_rejected():
    result = run_checks()
    assert result["positive_acceptance_rate"] == 1.0
    assert result["negative_helpful_rejections"] == result["negative_variants"]
    assert result["dead_end_count"] == 0
