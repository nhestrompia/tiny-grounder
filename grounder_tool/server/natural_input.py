"""Shared interpretation of natural filter shapes and operator-bearing values."""

from __future__ import annotations

import re
from typing import Any

from grounder_tool.server.errors import ServerError

_NUMBER = r"\$?\s*(-?\d[\d,]*(?:\.\d+)?)"
_NATURAL_OPERATORS = {
    "under": "lt", "less than": "lt", "below": "lt", "fewer than": "lt",
    "at most": "le", "no more than": "le", "up to": "le", "maximum of": "le",
    "over": "gt", "greater than": "gt", "more than": "gt", "above": "gt",
    "at least": "ge", "no less than": "ge", "minimum of": "ge",
}
_SYMBOL_OPERATORS = {"<": "lt", "<=": "le", "≤": "le", ">": "gt", ">=": "ge", "≥": "ge", "!=": "ne", "≠": "ne", "=": "eq", "==": "eq"}
_TYPED_NESTED_KEYS = {"op", "operator", "value"}


def _number(text: str) -> int | float:
    value = float(text.replace(",", ""))
    return int(value) if value.is_integer() else value


def _numeric_literal(text: str) -> int | float | None:
    match = re.fullmatch(rf"\s*{_NUMBER}\s*", text, flags=re.I)
    return _number(match.group(1)) if match else None


def parse_embedded_value(value: Any) -> tuple[str | None, Any]:
    """Return ``(embedded_operator, interpreted_value)`` for a filter value.

    Only explicit operator language changes the operator. A bare numeric or currency string is
    numeric interpretation with equality semantics unchanged; plain range-looking text such as
    ``0-20`` is deliberately left alone because visible facets use that text as a label.
    """
    if not isinstance(value, str):
        return None, value
    text = " ".join(value.strip().split())
    between = re.fullmatch(
        rf"between\s+{_NUMBER}\s*(?:,)?\s*(?:and|to)\s+{_NUMBER}",
        text,
        flags=re.I,
    )
    if between:
        return "between", [_number(between.group(1)), _number(between.group(2))]
    symbolic = re.fullmatch(rf"\s*(!=|==|<=|>=|<|>|≤|≥|≠|=)\s*{_NUMBER}\s*", text, flags=re.I)
    if symbolic:
        return _SYMBOL_OPERATORS[symbolic.group(1)], _number(symbolic.group(2))
    for phrase in sorted(_NATURAL_OPERATORS, key=len, reverse=True):
        match = re.fullmatch(rf"{re.escape(phrase)}\s+{_NUMBER}", text, flags=re.I)
        if match:
            return _NATURAL_OPERATORS[phrase], _number(match.group(1))
    numeric = _numeric_literal(text)
    if numeric is not None:
        return None, numeric
    return None, value


def interpret_filter_value(
    *,
    field: str,
    operator: str,
    value: Any,
    explicit_operator: bool,
    context: str,
) -> tuple[str, Any, list[dict[str, Any]]]:
    embedded, parsed = parse_embedded_value(value)
    if embedded is None:
        notes = []
        if parsed != value:
            notes.append({
                "field": context,
                "given": value,
                "interpreted_as": parsed,
                "reason": "numeric or currency literal",
            })
        return operator, parsed, notes
    if explicit_operator and operator != embedded:
        raise ServerError(
            "invalid_argument",
            f"conflicting operators for {field!r}: explicit {operator!r} but value {value!r} embeds {embedded!r}",
            {
                "valid_options": [{"operator": embedded, "value": parsed}],
                "action": "pass one operator spelling only; omit the explicit operator when it is embedded in the value",
            },
        )
    note = {
        "field": context,
        "given": value,
        "interpreted_as": {"operator": embedded, "value": parsed},
        "reason": "embedded operator in value",
    }
    return embedded, parsed, [note]


def natural_filter_entries(item: dict[str, Any], *, context: str, harmless_keys: set[str] | None = None) -> tuple[list[dict[str, Any]], bool]:
    """Expand ``{field: value}`` or ``{field: {op: value}}`` into typed filter entries."""
    if any(key in item for key in ("field", "column", "op", "operator", "value")):
        return [], False
    harmless = harmless_keys or set()
    entries = []
    for field, spec in item.items():
        if field in harmless:
            continue
        operator = None
        value = spec
        if isinstance(spec, dict):
            operator, value = _nested_operator(spec, context=f"{context}.{field}")
        entries.append({
            "field": str(field),
            "operator": operator,
            "value": value,
            "explicit_operator": operator is not None,
            "given": {field: spec},
        })
    return entries, True


def _mongo_word(value: Any) -> str:
    return str(value or "").strip().casefold().replace("-", "_").replace(" ", "_").lstrip("$")


def _nested_operator(spec: dict[str, Any], *, context: str) -> tuple[str | None, Any]:
    mongo_ops = {_mongo_word(key): value for key, value in spec.items()}
    if len(mongo_ops) > 1:
        lower = next((mongo_ops[key] for key in ("gte", "ge") if key in mongo_ops), None)
        upper = next((mongo_ops[key] for key in ("lte", "le") if key in mongo_ops), None)
        lower_keys = {"gte", "ge"} & set(mongo_ops)
        upper_keys = {"lte", "le"} & set(mongo_ops)
        if len(mongo_ops) == 2 and lower_keys and upper_keys:
            return "between", [lower, upper]
    if len(mongo_ops) == 1 and next(iter(mongo_ops)) not in _TYPED_NESTED_KEYS:
        operator, value = next(iter(mongo_ops.items()))
        return str(operator), value
    if any(key in spec for key in _TYPED_NESTED_KEYS):
        unknown = sorted(set(spec) - _TYPED_NESTED_KEYS)
        if unknown or "value" not in spec:
            raise ServerError(
                "invalid_argument",
                f"nested filter {context} must be {{op: value}} or {{operator, value}}",
                {"valid_options": [{"<operator>": "<value>"}, {"operator": "lt", "value": 199}]},
            )
        operators = [spec[key] for key in ("op", "operator") if spec.get(key) not in (None, "")]
        if len(set(operators)) > 1:
            raise ServerError("invalid_argument", f"conflicting operators in nested filter {context}")
        return (str(operators[0]) if operators else None), spec["value"]
    if len(spec) != 1:
        raise ServerError(
            "invalid_argument",
            f"conflicting operators in nested filter {context}: pass one operator for one field",
            {"valid_options": [{"operator": "lt", "value": 199}, {"operator": "between", "value": [50, 100]}]},
        )
    operator, value = next(iter(spec.items()))
    return str(operator), value
