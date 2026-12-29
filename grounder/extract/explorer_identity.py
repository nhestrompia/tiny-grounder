"""Pure, conservative joins between Explorer display rows and file identities."""
from __future__ import annotations

import ntpath
from typing import Any, Sequence


def normalize(value: Any) -> str:
    # Internal whitespace is significant. Casefold would also equate ß with ss.
    return str(value or "").lower()


def identities(node: dict[str, Any]) -> set[str]:
    return {normalize(value) for value in (
        node.get("semantic_name"), ntpath.basename(str(node.get("shell_path") or "")),
    ) if normalize(value)}


def row_signature(rows: Sequence[tuple[str, dict[str, Any]]]) -> tuple:
    # Runtime ids can be recycled by a virtualized items view. Keep order and content.
    return tuple((nid, *(normalize(node.get(key)) for key in (
        "semantic_name", "shell_path", "name", "visible_text",
    ))) for nid, node in rows)


class NameInventory:
    """Index a complete listing once, including every possible extension-hidden display label."""

    def __init__(self, names: Sequence[str] = ()) -> None:
        self.by_display: dict[str, list[str]] = {}
        for name in names:
            full = normalize(name)
            for display in {full, ntpath.splitext(full)[0]}:
                self.by_display.setdefault(display, []).append(full)

    def proves(self, display: str, wanted: str) -> bool:
        return self.by_display.get(display) == [wanted]


class RowIndex:
    """Index the realized viewport once per snapshot, never by recycled node id."""

    def __init__(self, nodes: Sequence[dict[str, Any]]) -> None:
        self.full: dict[str, list[int]] = {}
        self.display: dict[str, list[int]] = {}
        for index, node in enumerate(nodes):
            authoritative = identities(node)
            if authoritative:
                if len(authoritative) == 1:
                    self.full.setdefault(next(iter(authoritative)), []).append(index)
                continue  # Conflicting name/path evidence cannot fall back to a visible label.
            labels = {normalize(node.get(key)) for key in ("name", "visible_text", "label")} - {""}
            if len(labels) == 1:
                self.display.setdefault(next(iter(labels)), []).append(index)

    def match(self, query: str, inventory: NameInventory | None = None) -> int | None:
        wanted = normalize(query)
        if not wanted:
            return None
        exact = self.full.get(wanted, [])
        if inventory is not None and inventory.proves(wanted, wanted):
            exact = exact + self.display.get(wanted, [])
        if exact:
            return exact[0] if len(exact) == 1 else None
        stem, extension = ntpath.splitext(wanted)
        if not extension or inventory is None or not inventory.proves(stem, wanted):
            return None
        candidates = self.display.get(stem, [])
        return candidates[0] if len(candidates) == 1 else None
