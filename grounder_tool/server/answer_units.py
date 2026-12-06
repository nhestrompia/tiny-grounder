"""Unit recognition, conversion and quantity canonical forms for answer formatting."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from grounder_tool.query.base import as_decimal, decimal_output

_UNIT_ALIASES = {
    "inch": "in", "inches": "in", "in": "in", '"': "in",
    "centimeter": "cm", "centimeters": "cm", "centimetre": "cm", "centimetres": "cm", "cm": "cm",
    "millimeter": "mm", "millimeters": "mm", "millimetre": "mm", "millimetres": "mm", "mm": "mm",
    "foot": "ft", "feet": "ft", "ft": "ft",
    "pound": "lb", "pounds": "lb", "lb": "lb", "lbs": "lb",
    "kilogram": "kg", "kilograms": "kg", "kg": "kg",
    "ounce": "oz", "ounces": "oz", "oz": "oz",
    "gram": "g", "grams": "g", "g": "g",
}
_UNIT_WORD = r"inches?|centimetres?|centimeters?|cm|millimetres?|millimeters?|mm|feet|foot|ft|pounds?|lbs?|lb|kilograms?|kg|ounces?|oz|grams?|g"
_UNIT_FAMILY = {
    "in": ("length", Decimal("25.4")), "cm": ("length", Decimal("10")), "mm": ("length", Decimal("1")),
    "ft": ("length", Decimal("304.8")),
    "lb": ("mass", Decimal("453.59237")), "kg": ("mass", Decimal("1000")), "oz": ("mass", Decimal("28.349523125")),
    "g": ("mass", Decimal("1")),
}
_EXPLICIT_UNIT_RE = re.compile(rf"\b(?:in|into|as|using|use)\s+({_UNIT_WORD})\b", re.I)
_ANY_UNIT_RE = re.compile(rf"\b({_UNIT_WORD})\b", re.I)
_NAME_UNIT_RE = re.compile(rf"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)*_({_UNIT_WORD})\b", re.I)
_DIMENSION_RE = re.compile(
    r"(?<!\d)(?P<a>\d+(?:\.\d+)?)\s*(?P<ua>inches?|in|cm|mm|ft|\")?\s*[x×*]\s*"
    r"(?P<b>\d+(?:\.\d+)?)\s*(?P<ub>inches?|in|cm|mm|ft|\")?",
    re.I,
)
_QUANTITY_RE = re.compile(rf"(?<!\d)(\d+(?:\.\d+)?)\s*({_UNIT_WORD}|in|\")(?![\w*×x])", re.I)


def _canonical_unit(value: str) -> str:
    return _UNIT_ALIASES.get(str(value or "").casefold(), "")


def _decimal(value: Any) -> Decimal | None:
    try:
        return as_decimal(value)
    except (InvalidOperation, ValueError, TypeError):
        return None


def _number(value: Decimal) -> int | float:
    return decimal_output(value)


def _format_decimal(value: Decimal, places: int = 6) -> str:
    try:
        quantized = value.quantize(Decimal(1).scaleb(-places)).normalize()
    except InvalidOperation:
        quantized = value.normalize()
    text = format(quantized, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _convert(value: Decimal, source: str, target: str) -> Decimal | None:
    source_info, target_info = _UNIT_FAMILY.get(source), _UNIT_FAMILY.get(target)
    if not source_info or not target_info or source_info[0] != target_info[0]:
        return None
    return value * source_info[1] / target_info[1]


def _quantity_forms(value: Decimal, unit: str, cues: dict[str, Any]) -> dict[str, Any]:
    forms = {"source": f"{_format_decimal(value)} {unit}" if unit else _format_decimal(value)}
    family = _UNIT_FAMILY.get(unit, ("", None))[0]
    if family:
        for candidate, info in _UNIT_FAMILY.items():
            if info[0] == family:
                converted = _convert(value, unit, candidate)
                if converted is not None:
                    forms[candidate] = f"{_format_decimal(converted)} {candidate}"
    preferred = ""
    requested = str(cues.get("unit") or "")
    if requested and requested in forms:
        preferred = forms[requested]
    elif cues.get("unit_required") and unit:
        preferred = forms["source"]
    return {"value": _number(value), "unit": unit, "forms": forms, **({"preferred": preferred} if preferred else {})}


def _dimension_field_unit(cues: dict[str, Any], part: str) -> str:
    for name, cue in (cues.get("fields") or {}).items():
        normalized = re.sub(r"[^a-z0-9]+", " ", str(name).casefold())
        if part in normalized.split() and cue.get("unit"):
            return str(cue["unit"])
    return ""


def _extract_dimension(text: str, cues: dict[str, Any]) -> dict[str, Any] | None:
    match = _DIMENSION_RE.search(text)
    if not match:
        return None
    first, second = Decimal(match.group("a")), Decimal(match.group("b"))
    first_unit = _canonical_unit(match.group("ua") or "")
    second_unit = _canonical_unit(match.group("ub") or "")
    if not (first_unit or second_unit) or (first_unit and second_unit and first_unit != second_unit):
        return None
    unit = first_unit or second_unit
    width_cues, height_cues = dict(cues), dict(cues)
    width_unit, height_unit = _dimension_field_unit(cues, "width"), _dimension_field_unit(cues, "height")
    if width_unit:
        width_cues["unit"] = width_unit
    if height_unit:
        height_cues["unit"] = height_unit
    width = _quantity_forms(first, unit, width_cues)
    height = _quantity_forms(second, unit, height_cues)
    preferred = ""
    if width.get("preferred") and height.get("preferred"):
        preferred = {"width": width["preferred"], "height": height["preferred"]}
    return {"width": width, "height": height, **({"preferred": preferred} if preferred else {})}


def _extract_quantities(text: str, cues: dict[str, Any]) -> list[dict[str, Any]]:
    quantities = []
    for match in list(_QUANTITY_RE.finditer(text))[:4]:
        unit = _canonical_unit(match.group(2))
        if unit:
            quantities.append(_quantity_forms(Decimal(match.group(1)), unit, cues))
    return quantities
