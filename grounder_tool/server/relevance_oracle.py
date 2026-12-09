"""Evaluation-only priority for annotated, already extracted UI candidates."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

from grounder.records import Collection, Element, Page, Row
from grounder_tool.relevance import normalized_label

if TYPE_CHECKING:
    from grounder_tool.server.semantic import NavigationEdge


def _location(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme and parts.scheme not in {"http", "https"}:
        return url
    return urlunsplit(("", "", parts.path or "/", parts.query, parts.fragment))


def _phrase(needle: str, text: str) -> bool:
    return f" {needle} " in f" {normalized_label(text)} "


@dataclass(frozen=True)
class TargetMatcher:
    id: str
    role: str
    label: str = ""
    label_pattern: str = ""
    context: str = ""
    href: str = ""
    location: str = ""
    title: str = ""
    row_key: str = ""
    cells: dict[str, str] = field(default_factory=dict)
    columns: tuple[str, ...] = ()
    query: str = ""

    def __post_init__(self) -> None:
        if not self.id or not self.role or not all(
            isinstance(value, str) for name, value in vars(self).items() if name not in {"cells", "columns"}
        ):
            raise ValueError("Oracle matchers need a string ID and role.")
        if not isinstance(self.cells, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in self.cells.items()
        ):
            raise ValueError("Oracle row cells must map column IDs to text.")
        if not isinstance(self.columns, (list, tuple)) or not all(isinstance(value, str) for value in self.columns):
            raise ValueError("Oracle columns must be a list of labels.")
        for name in ("label", "context", "query"):
            object.__setattr__(self, name, normalized_label(getattr(self, name)))
        for pattern in (self.label_pattern, self.href, self.location, self.title):
            re.compile(pattern)
        object.__setattr__(self, "cells", {key: normalized_label(value) for key, value in self.cells.items()})
        object.__setattr__(self, "columns", tuple(map(normalized_label, self.columns)))

    def in_page(self, page: Page) -> bool:
        return (not self.location or bool(re.search(self.location, _location(page.url)))) and (
            not self.title or bool(re.search(self.title, page.title, re.IGNORECASE))
        )

    def matches(self, role: str, label: str, context: str, hrefs: tuple[str, ...] = ()) -> bool:
        return (
            role in self.role.split("|")
            and (not self.label or self.label == normalized_label(label))
            and (not self.label_pattern or bool(re.fullmatch(self.label_pattern, normalized_label(label))))
            and (not self.context or _phrase(self.context, context))
            and (not self.href or any(href and re.search(self.href, _location(href)) for href in hrefs))
        )

    def wants(self, query: str) -> bool:
        return bool(self.query and _phrase(self.query, query))


@dataclass(frozen=True)
class RelevanceOracle:
    targets: tuple[TargetMatcher, ...]

    @classmethod
    def load(cls, path: str | Path | None) -> RelevanceOracle | None:
        if path is None:
            return None
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(data, list) or not data:
                raise ValueError
            targets = tuple(TargetMatcher(**item) for item in data)
            if len({target.id for target in targets}) != len(targets):
                raise ValueError
        except (OSError, TypeError, ValueError, re.error) as exc:
            raise ValueError("Cannot load relevance oracle matchers.") from exc
        return cls(targets)

    def for_page(self, page: Page) -> RelevanceOracle:
        return RelevanceOracle(tuple(target for target in self.targets if target.in_page(page)))

    def element(self, element: Element, *, query: str | None = None) -> bool:
        return any(
            target.matches(element.role, element.text, element.context, (element.href,))
            for target in self.targets if query is None or target.wants(query)
        )

    def edge(self, edge: NavigationEdge, *, query: str | None = None) -> bool:
        return any(
            target.matches(edge.role, edge.label, " ".join(edge.parent_path), (edge.href,))
            for target in self.targets if query is None or target.wants(query)
        )

    def collection(self, collection: Collection) -> bool:
        return any(
            target.matches("collection", collection.label, "")
            and set(target.columns) <= {normalized_label(column["label"]) for column in collection.columns}
            for target in self.targets
        )

    def row(self, collection: Collection, row: Row, *, query: str | None = None) -> bool:
        for target in self.targets:
            if "row" not in target.role.split("|") or (query is not None and not target.wants(query)):
                continue
            if target.row_key and (row.key_quality == "position" or target.row_key != row.key):
                continue
            if target.cells:
                cells = {cell.column: normalized_label(cell.text) for cell in row.cells}
                if any(cells.get(key) != value for key, value in target.cells.items()):
                    continue
            if target.matches("row", " ".join(cell.text for cell in row.cells), collection.label,
                              tuple(cell.href for cell in row.cells) + ((row.key,) if row.key_quality == "href" else ())):
                return True
        return False

    def matched_ids(self, page: Page, edges: Sequence[NavigationEdge]) -> set[str]:
        matched = set()
        for target in self.for_page(page).targets:
            one = RelevanceOracle((target,))
            if any(one.element(element) for element in page.elements) or any(one.edge(edge) for edge in edges) or any(
                one.collection(collection) or any(one.row(collection, row) for row in collection.rows)
                for collection in page.collections
            ):
                matched.add(target.id)
        return matched
