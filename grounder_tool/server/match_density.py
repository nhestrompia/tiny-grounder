"""Shared trailing-match density diagnostic for incomplete filtered scans."""

from __future__ import annotations

from typing import Any


def dense_match_tail(match_pages: Any) -> bool:
    """Whether the trailing scanned pages still have a dense stream of matches."""
    if not isinstance(match_pages, list):
        return False
    pairs: list[tuple[int, int]] = []
    for item in match_pages:
        if not isinstance(item, list) or len(item) != 2:
            continue
        matches, rows = item
        if isinstance(matches, int) and isinstance(rows, int) and not isinstance(matches, bool) and not isinstance(rows, bool) and rows > 0:
            pairs.append((matches, rows))
    if len(pairs) < 2:
        return False
    tail = pairs[-3:]
    if len(tail) < 2 or any(matches <= 0 for matches, _rows in tail):
        return False
    matched = sum(matches for matches, _rows in tail)
    scanned = sum(rows for _matches, rows in tail)
    return min(matches for matches, _rows in tail) >= 2 or (scanned > 0 and matched / scanned >= 0.25)
