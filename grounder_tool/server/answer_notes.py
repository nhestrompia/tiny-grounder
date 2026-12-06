"""Non-blocking terminal-answer form checks over recently read evidence."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from grounder_tool.query.base import as_decimal
from grounder_tool.server.answer_cues import _norm_text, _unit_from_name, detect_format_cues
from grounder_tool.server.answer_format import _shortened_prefix
from grounder_tool.server.answer_units import _convert


def _flatten_answer(value: Any, path: str = "$") -> Iterable[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, child in value.items():
            if key not in {"task_type", "status", "error_details"}:
                yield from _flatten_answer(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _flatten_answer(child, f"{path}[{index}]")
    elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
        yield path, value


def _analysis_entries(analyses: Iterable[dict[str, Any]]) -> Iterable[tuple[str, dict[str, Any]]]:
    for analysis in analyses:
        for column, data in (analysis.get("columns") or {}).items():
            for entry in data.get("entries") or []:
                yield str(column), entry


def _as_decimal_answer(value: Any) -> Decimal | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return Decimal(str(value))
    if isinstance(value, str) and re.fullmatch(r"\s*[+-]?(?:\d+(?:\.\d+)?|\.\d+)\s*", value):
        return Decimal(value.strip())
    return None


def _close(left: Decimal, right: Any) -> bool:
    try:
        other = as_decimal(right)
    except (InvalidOperation, ValueError, TypeError):
        return False
    return abs(left - other) <= Decimal("0.000001")


def _entry_quantities(path: str, entry: dict[str, Any]) -> Iterable[dict[str, Any]]:
    if isinstance(entry.get("quantity"), dict):
        yield entry["quantity"]
    for quantity in entry.get("quantities") or []:
        if isinstance(quantity, dict):
            yield quantity
    dimension = entry.get("dimension")
    if not isinstance(dimension, dict):
        return
    lowered = path.casefold()
    keys = []
    if "width" in lowered:
        keys = ["width"]
    elif "height" in lowered:
        keys = ["height"]
    else:
        keys = ["width", "height"]
    for key in keys:
        if isinstance(dimension.get(key), dict):
            yield dimension[key]


def _quantity_note(path: str, answer: Decimal, column: str, quantity: dict[str, Any], cues: dict[str, Any]) -> dict[str, Any] | None:
    value, unit = quantity.get("value"), str(quantity.get("unit") or "")
    path_unit = _unit_from_name(path)
    if value is None or not unit or not (cues.get("unit") or path_unit or cues.get("unit_required")):
        return None
    requested = str(cues.get("unit") or path_unit or unit)
    forms = quantity.get("forms") or {}
    expected = forms.get(requested) or forms.get("source")
    if _close(answer, value):
        reason = "appears to omit its unit"
        if unit != requested:
            reason = f"appears unconverted from {unit} to {requested} and to omit its unit"
        return {"path": path, "kind": "missing_unit", "message": f"submitted value {answer:g} matches quantity evidence in column {column!r} and {reason}; source form is {forms.get('source')}, expected form is about {expected}"}
    converted = _convert(Decimal(str(value)), unit, requested)
    if converted is not None and _close(answer, converted):
        return {"path": path, "kind": "missing_unit", "message": f"{answer:g} matches the converted value but appears to omit the requested unit; use {expected}"}
    return None


def _rating_note(path: str, answer: Decimal, column: str, rating: dict[str, Any], cues: dict[str, Any]) -> dict[str, Any] | None:
    preference = str(cues.get("rating") or "")
    forms = rating.get("forms") or {}
    if preference == "percent" and isinstance(forms.get("raw"), dict) and "percent" in forms:
        raw = forms["raw"].get("value")
        if raw is not None and _close(answer, raw) and not _close(answer, forms["percent"]):
            return {"path": path, "kind": "rating_scale", "message": f"submitted value {answer:g} matches raw-scale evidence in column {column!r}; the goal/schema cue prefers percent {forms['percent']}"}
    if preference == "scaled" and "percent" in forms and isinstance(forms.get("raw"), dict):
        raw = forms["raw"].get("value")
        if raw is not None and _close(answer, forms["percent"]) and not _close(answer, raw):
            return {"path": path, "kind": "rating_scale", "message": f"submitted value {answer:g} matches percent evidence in column {column!r}; the goal/schema cue prefers the raw scale value {raw}"}
    return None


def _exact_note(path: str, answer: Any, column: str, exact: str) -> dict[str, Any] | None:
    if not isinstance(answer, str) or not exact or answer == exact or len(answer) < 3:
        return None
    normalized_answer, normalized_exact = _norm_text(answer), _norm_text(exact)
    if normalized_answer == normalized_exact:
        return {"path": path, "kind": "inexact_exact", "message": f"{answer!r} normalizes to exact source string {exact!r} in column {column!r} but differs in case, punctuation or whitespace; use the exact source string when a string answer is required"}
    if not normalized_exact.startswith(normalized_answer):
        return None
    substantial = len(answer.strip()) >= max(3, len(exact.strip()) // 2)
    shortened = answer.strip() == str(_shortened_prefix(exact))
    if substantial or shortened:
        return {"path": path, "kind": "shortened_exact", "message": f"{answer!r} is a shortened form of exact source string {exact!r} in column {column!r}; use the exact source string when a string answer is required"}
    return None


def answer_format_notes(answer: Any, output_schema: dict[str, Any] | None, goal: str,
                        analyses: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return conservative non-blocking notes for answers that visibly lose a recently read canonical form."""
    material = list(analyses)
    if not material:
        return []
    cues = detect_format_cues(goal, output_schema)
    notes: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    exact_values = {
        str(entry.get("exact") or "")
        for _column, entry in _analysis_entries(material)
        if entry.get("exact")
    }

    def add(note: dict[str, Any] | None) -> None:
        if note is None:
            return
        key = (str(note.get("path")), str(note.get("kind")))
        if key not in seen:
            seen.add(key)
            notes.append(note)

    for path, value in _flatten_answer(answer):
        numeric = _as_decimal_answer(value)
        for column, entry in _analysis_entries(material):
            if numeric is not None:
                for quantity in _entry_quantities(path, entry):
                    add(_quantity_note(path, numeric, column, quantity, cues))
                if isinstance(entry.get("rating"), dict):
                    add(_rating_note(path, numeric, column, entry["rating"], cues))
            if cues.get("exact_strings") and value not in exact_values:
                exact = str((entry.get("source") or {}).get("exact") or entry.get("exact") or "")
                add(_exact_note(path, value, column, exact))
        if len(notes) >= 6:
            return notes[:6]
    return notes
