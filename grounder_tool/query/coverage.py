"""Coverage accounting and continuation hints for typed query results."""

from __future__ import annotations


from typing import Any

from grounder.records import Collection
from grounder_tool.pager import pager_next as _pager_next

def coverage_report(collection: Collection, matched: int) -> dict[str, Any]:
    raw = dict(collection.coverage or {})
    unvisited = sum(int(row.unvisited or 0) for row in collection.rows)
    source_complete = bool(raw.get("complete", True))
    complete = source_complete and unvisited == 0
    total = raw.get("total")
    if total is None and complete:
        total = len(collection.rows)
    coverage = {
        "seen": len(collection.rows),
        "total": total,
        "complete": complete,
        "matched": matched,
    }
    if unvisited:
        coverage["unvisited"] = unvisited
        coverage["collapsed_rows"] = raw.get("collapsed_rows", sum(1 for row in collection.rows if row.unvisited))
    for key, value in raw.items():
        if key not in coverage:
            coverage[key] = value
    return coverage


def continuation_guidance(collection: Collection, coverage: dict[str, Any]) -> str:
    total = coverage.get("total")
    total_text = str(total) if total is not None else "?"
    hint = (
        f"partial subtotal over {coverage['seen']}/{total_text} rows; "
        "continue collection traversal before treating it as final"
    )
    next_ref = _pager_next(collection)
    if next_ref is not None:
        hint += f"; next={next_ref}"
    if coverage.get("unvisited"):
        hint += "; expand collapsed rows"
    return hint
