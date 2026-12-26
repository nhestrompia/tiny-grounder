"""Per-session mutable state for resumable static catalog populations."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from grounder.records import Row


@dataclass
class StaticPopulationEntry:
    """Rows and the next static pagination position for one immutable population."""

    key: str
    rows_by_key: dict[tuple[str, str], Row]
    errors: list[dict[str, Any]] = field(default_factory=list)
    next_index: int = 0
    pages_seen: int = 1
    pages_fetched_last_read: int = 0
    reused_pages: int = 0
    page_row_counts: list[int] = field(default_factory=list)
    page_succeeded: list[bool] = field(default_factory=list)
    # Completed pages behind a gap stay private until preceding pages are consumed.
    pending_pages: dict[int, dict[str, Any]] = field(default_factory=dict)
    stalled_reads: int = 0

    @classmethod
    def from_rows(cls, key: str, rows: list[Row]) -> "StaticPopulationEntry":
        rows_by_key = {(row.key_quality, row.key): row for row in rows}
        return cls(key=key, rows_by_key=rows_by_key)

    def cursor_state(self) -> dict[str, Any]:
        return {
            "cache_key": self.key,
            "next_url_index": self.next_index,
            "pages_seen": self.pages_seen,
            "page_row_counts": list(self.page_row_counts),
            "page_succeeded": list(self.page_succeeded),
            "errors": list(self.errors[:20]),
            "pending_pages": {str(ordinal): item for ordinal, item in self.pending_pages.items()},
            "stalled_reads": self.stalled_reads,
        }


class StaticPopulationCache:
    """Small LRU store; keys already change when the visible population identity changes."""

    def __init__(self, max_entries: int = 8) -> None:
        self.max_entries = max(1, int(max_entries))
        self._items: OrderedDict[str, StaticPopulationEntry] = OrderedDict()
        self._plans: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def get_plan(self, base_key: str) -> dict[str, Any] | None:
        plan = self._plans.get(base_key)
        if plan is not None:
            self._plans.move_to_end(base_key)
            return dict(plan)
        return None

    def put_plan(self, base_key: str, plan: dict[str, Any]) -> None:
        self._plans[base_key] = dict(plan)
        self._plans.move_to_end(base_key)
        while len(self._plans) > self.max_entries:
            self._plans.popitem(last=False)

    def get(self, key: str) -> StaticPopulationEntry | None:
        entry = self._items.get(key)
        if entry is not None:
            self._items.move_to_end(key)
        return entry

    def put(self, entry: StaticPopulationEntry) -> None:
        self._items[entry.key] = entry
        self._items.move_to_end(entry.key)
        while len(self._items) > self.max_entries:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()
        self._plans.clear()
