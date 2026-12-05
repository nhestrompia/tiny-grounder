"""Small record helpers shared by binding capture and evaluation code."""

from __future__ import annotations

import re
from typing import Any

from grounder.records import Cell, Row


def tuple_texts(row: Row) -> dict[str, str]:
    return {cell.column: cell.text for cell in row.cells}


def numeric_cell(row: Row, column: str) -> float:
    cell = next((cell for cell in row.cells if cell.column == column), None)
    if cell is None:
        return 0.0
    if isinstance(cell.value, (int, float)):
        return float(cell.value)
    match = re.search(r"-?\d+(?:\.\d+)?", cell.text.replace(",", ""))
    return float(match.group(0)) if match else 0.0


def make_cell(column: str, text: str = "", value: int | float | None = None, unit: str = "",
              state: dict[str, Any] | None = None, href: str = "") -> Cell:
    return Cell(column=column, text=text, value=value, unit=unit, state=state or {}, href=href)
