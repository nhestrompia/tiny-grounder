"""Typed cell values, unit and date parsing, column inference, literals, and display values."""

from __future__ import annotations


import re
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any

from grounder.records import Cell

from .base import ColumnInfo, QueryError, RowCtx, TValue, clean_text, as_decimal, decimal_output, numeric_output

def _identifier_column(column_id: str, label: str) -> bool:
    ident = column_id.casefold().replace("-", "_")
    words = set(re.split(r"[^a-z0-9]+", label.casefold()))
    return (
        ident in {"id", "sku", "zip", "postal_code", "phone"}
        or ident.endswith("_id")
        or label.casefold().endswith(" id")
        or bool(words & {"sku", "zip", "phone"})
    )


def _ratingish_column(column_id: str, label: str) -> bool:
    text = f"{column_id} {label}".casefold()
    return "rating" in text or "star" in text


def _parse_number_text(text: str) -> tuple[Decimal, str] | None:
    s = clean_text(text).replace("\u00a0", " ")
    match = re.fullmatch(r"([+-]?)\s*([$€£¥₹₩₽])?\s*([+-]?[0-9][0-9., ]*)\s*(%)?", s)
    if not match:
        return None
    leading_sign, symbol, number, percent = match.groups()
    if leading_sign:
        if number.startswith(("+", "-")):
            return None
        number = leading_sign + number
    number = number.replace(" ", "")
    if not number or not re.search(r"\d", number):
        return None
    if "," in number and "." in number:
        if number.rfind(",") > number.rfind("."):
            number = number.replace(".", "").replace(",", ".")
        else:
            number = number.replace(",", "")
    elif "," in number:
        parts = number.lstrip("+-").split(",")
        sign = "-" if number.startswith("-") else ""
        unsigned = number.lstrip("+-")
        if len(parts) > 2 and all(len(p) == 3 for p in parts[1:]) and 1 <= len(parts[0]) <= 3:
            number = sign + "".join(parts)
        elif len(parts) == 2 and len(parts[1]) in (1, 2):
            number = sign + parts[0] + "." + parts[1]
        elif len(parts) == 2 and len(parts[1]) == 3 and 1 <= len(parts[0]) <= 3:
            number = sign + parts[0] + parts[1]
        elif len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) > 3:
            number = unsigned.replace(",", ".")
        else:
            return None
    try:
        return Decimal(number), (percent and "%") or symbol or ""
    except InvalidOperation:
        return None


def _parse_datetime_text(text: str) -> TValue | None:
    s = clean_text(text)
    if not s:
        return None
    datetime_formats = [
        "%b %d, %Y, %I:%M:%S %p", "%B %d, %Y, %I:%M:%S %p",
        "%b %d, %Y %I:%M:%S %p", "%B %d, %Y %I:%M:%S %p",
        "%b %d, %Y, %I:%M %p", "%B %d, %Y, %I:%M %p",
        "%b %d, %Y %I:%M %p", "%B %d, %Y %I:%M %p",
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
    ]
    for fmt in datetime_formats:
        try:
            return TValue("datetime", datetime.strptime(s, fmt), text=s)
        except ValueError:
            pass
    date_formats = ["%b %d, %Y", "%B %d, %Y", "%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d", "%b %Y", "%B %Y"]
    for fmt in date_formats:
        try:
            return TValue("date", datetime.strptime(s, fmt).date(), text=s)
        except ValueError:
            pass
    time_formats = ["%I:%M:%S %p", "%I:%M %p", "%H:%M:%S", "%H:%M"]
    for fmt in time_formats:
        try:
            return TValue("time", datetime.strptime(s, fmt).time(), text=s)
        except ValueError:
            pass
    return None


def _parse_rating_match(text: str) -> tuple[Decimal, Decimal] | None:
    match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*/\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))", clean_text(text))
    if not match:
        return None
    value, scale = Decimal(match.group(1)), Decimal(match.group(2))
    if scale == 0:
        return None
    return value, scale



_CURRENCY_SYMBOL_CODES = {"€": "EUR", "£": "GBP", "₹": "INR", "₩": "KRW", "₽": "RUB"}
_CURRENCY_SYMBOLS = {"$", "€", "£", "¥", "₹", "₩", "₽"}


def _currency_code(unit: str, state: dict[str, Any] | None = None) -> str:
    explicit = str((state or {}).get("currency") or "").upper()
    if len(explicit) == 3 and explicit.isalpha():
        return explicit
    return _CURRENCY_SYMBOL_CODES.get(unit, "")


def _decimal_places(value: Decimal, places: int = 6) -> Decimal:
    quantum = Decimal(1).scaleb(-places)
    return value.quantize(quantum).normalize()

def parse_cell(cell: Cell | None, column_id: str, label: str) -> TValue:
    if cell is None:
        return TValue("null")
    text = clean_text(cell.text)
    state = cell.state or {}
    if not text and cell.value is None and not state:
        return TValue("null")
    if _identifier_column(column_id, label):
        if text:
            return TValue("string", text, text=text)
        if cell.value is not None:
            return TValue("string", str(cell.value), text=str(cell.value))
        return TValue("null")
    if "checked_of" in state:
        try:
            checked, scale = state["checked_of"]
            scale_decimal = as_decimal(scale)
            if scale_decimal != 0:
                return TValue("rating", as_decimal(checked), scale=scale_decimal, style="scaled", text=text)
        except (TypeError, ValueError, InvalidOperation):
            pass
    if "percent" in state and (_ratingish_column(column_id, label) or "of" in state):
        try:
            scale = as_decimal(state["of"]) if state.get("of") not in (None, "") else None
            return TValue("rating", as_decimal(state["percent"]), scale=scale, style="percent", text=text)
        except (ValueError, InvalidOperation):
            pass
    rating = _parse_rating_match(text)
    if rating:
        value, scale = rating
        return TValue("rating", value, scale=scale, style="scaled", text=text)
    if "checked" in state and cell.value is None and not text:
        return TValue("bool", bool(state["checked"]), text=text)
    parsed_datetime = _parse_datetime_text(text)
    if parsed_datetime is not None:
        return parsed_datetime
    ratingish = _ratingish_column(column_id, label) or cell.unit.casefold() in {"star", "stars"}
    if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
        unit = cell.unit or ""
        if not unit:
            parsed_unit = _parse_number_text(text)
            unit = parsed_unit[1] if parsed_unit else ""
        if ratingish:
            style = "percent" if unit == "%" else "scaled"
            return TValue("rating", as_decimal(cell.value), unit=unit, style=style, text=text)
        return TValue("number", as_decimal(cell.value), unit=unit, text=text, currency=_currency_code(unit, state))
    parsed_number = _parse_number_text(text)
    if parsed_number is not None:
        value, detected_unit = parsed_number
        unit = cell.unit or detected_unit
        if ratingish:
            style = "percent" if unit == "%" else "scaled"
            return TValue("rating", value, unit=unit, style=style, text=text)
        return TValue("number", value, unit=unit, text=text, currency=_currency_code(unit, state))
    if text:
        return TValue("string", text, text=text)
    return TValue("null")


def typed_value(ctx: RowCtx, info: ColumnInfo) -> TValue:
    if info.id not in ctx.parsed:
        ctx.parsed[info.id] = parse_cell(ctx.cells.get(info.id), info.id, info.label)
    return ctx.parsed[info.id]


def analyze_columns(contexts: list[RowCtx], specs: list[dict[str, str]]) -> dict[str, ColumnInfo]:
    infos: dict[str, ColumnInfo] = {}
    for spec in specs:
        info = ColumnInfo(
            id=spec["id"], label=spec["label"], identifier=_identifier_column(spec["id"], spec["label"])
        )
        values = [typed_value(ctx, info) for ctx in contexts]
        nonnull = [v for v in values if v.kind != "null"]
        info.nulls = len(values) - len(nonnull)
        kinds = {v.kind for v in nonnull}
        if not kinds:
            info.kind = "null"
        elif kinds == {"rating"} or (("rating" in kinds) and kinds <= {"rating", "number"}):
            info.kind = "rating"
        elif kinds <= {"date", "datetime"}:
            info.kind = "datetime" if "datetime" in kinds else "date"
        elif len(kinds) == 1:
            info.kind = next(iter(kinds))
        else:
            info.kind = "mixed"
        info.units = {v.unit for v in nonnull if v.unit}
        scales = {v.scale for v in nonnull if v.kind == "rating" and v.scale is not None and v.scale != 0}
        info.scale = next(iter(scales)) if len(scales) == 1 else None
        info.scale_conflict = len(scales) > 1
        infos[info.id] = info
    return infos


def require_orderable(info: ColumnInfo) -> None:
    if info.kind == "mixed":
        raise QueryError("type_mismatch", f"column {info.id!r} mixes incompatible value types")
    if info.kind == "null":
        raise QueryError("type_mismatch", f"column {info.id!r} has no non-null values to compare")


def _require_rating_scale(info: ColumnInfo) -> Decimal:
    if info.scale_conflict:
        raise QueryError(
            "unknown_scale",
            f"rating column {info.id!r} has multiple declared scales; use one scale per column",
        )
    if info.scale is None or info.scale == 0:
        raise QueryError(
            "unknown_scale",
            f"rating column {info.id!r} has no declared scale; percent ratings cannot be compared",
        )
    return info.scale


def _rating_on_scale(value: TValue, info: ColumnInfo) -> Decimal:
    column_scale = _require_rating_scale(info)
    raw = as_decimal(value.value)
    if value.style == "percent":
        return raw / Decimal(100) * column_scale
    if value.scale is not None and value.scale != 0:
        return raw / value.scale * column_scale
    return raw


def date_sort_key(value: TValue) -> datetime:
    if isinstance(value.value, datetime):
        return value.value
    if isinstance(value.value, date):
        return datetime.combine(value.value, time.min)
    raise TypeError(value.kind)


def time_sort_key(value: TValue) -> float:
    t = value.value
    return t.hour * 3600 + t.minute * 60 + t.second + t.microsecond / 1_000_000


def canonical_key(value: TValue, info: ColumnInfo) -> Any:
    if value.kind == "null":
        return None
    if info.kind == "rating":
        return _rating_on_scale(value, info)
    if value.kind == "number":
        return as_decimal(value.value)
    if value.kind in {"date", "datetime"}:
        return date_sort_key(value)
    if value.kind == "time":
        return time_sort_key(value)
    if value.kind == "bool":
        return bool(value.value)
    return str(value.value).casefold()


def _coerce_rating_literal(raw: Any, info: ColumnInfo) -> TValue:
    column_scale = _require_rating_scale(info)
    if isinstance(raw, (int, float, Decimal)) and not isinstance(raw, bool):
        return TValue("rating", as_decimal(raw), scale=column_scale, style="scaled", text=str(raw))
    if not isinstance(raw, str):
        raise QueryError("type_mismatch", f"rating literal {raw!r} is not numeric")
    text = clean_text(raw)
    rating = _parse_rating_match(text)
    if rating:
        value, scale = rating
        return TValue("rating", value, scale=scale, style="scaled", text=text)
    if re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)\s*%", text):
        return TValue("rating", Decimal(text.rstrip("%").strip()), style="percent", text=text)
    parsed = _parse_number_text(text)
    if parsed is not None:
        return TValue("rating", parsed[0], scale=column_scale, style="scaled", text=text)
    raise QueryError("type_mismatch", f"rating literal {raw!r} is not numeric")


def coerce_literal(info: ColumnInfo, raw: Any) -> TValue:
    if raw is None:
        return TValue("null")
    if info.kind == "mixed":
        raise QueryError("type_mismatch", f"column {info.id!r} mixes incompatible value types")
    if info.kind == "rating":
        return _coerce_rating_literal(raw, info)
    if info.kind == "number":
        if isinstance(raw, (int, float, Decimal)) and not isinstance(raw, bool):
            return TValue("number", as_decimal(raw), text=str(raw))
        parsed = _parse_number_text(str(raw)) if isinstance(raw, str) else None
        if parsed is not None:
            return TValue("number", parsed[0], text=str(raw))
        raise QueryError("type_mismatch", f"numeric column {info.id!r} cannot compare with {raw!r}")
    if info.kind in {"date", "datetime"}:
        if isinstance(raw, datetime):
            return TValue("datetime", raw, text=raw.isoformat())
        if isinstance(raw, date):
            return TValue("date", raw, text=raw.isoformat())
        if isinstance(raw, str):
            parsed = _parse_datetime_text(raw)
            if parsed is not None and parsed.kind in {"date", "datetime"}:
                return parsed
        raise QueryError("type_mismatch", f"date column {info.id!r} cannot compare with {raw!r}")
    if info.kind == "time":
        if isinstance(raw, time):
            return TValue("time", raw, text=raw.isoformat())
        if isinstance(raw, str):
            parsed = _parse_datetime_text(raw)
            if parsed is not None and parsed.kind == "time":
                return parsed
        raise QueryError("type_mismatch", f"time column {info.id!r} cannot compare with {raw!r}")
    if info.kind == "bool":
        if isinstance(raw, bool):
            return TValue("bool", raw, text=str(raw))
        text = str(raw).casefold()
        if text in {"true", "checked", "yes", "1"}:
            return TValue("bool", True, text=text)
        if text in {"false", "unchecked", "no", "0"}:
            return TValue("bool", False, text=text)
        raise QueryError("type_mismatch", f"boolean column {info.id!r} cannot compare with {raw!r}")
    return TValue("string", str(raw), text=str(raw))


def display_value(value: TValue, info: ColumnInfo) -> Any:
    if value.kind == "null":
        return None
    if info.kind == "rating":
        scale = _require_rating_scale(info)
        scaled = _rating_on_scale(value, info)
        percent = Decimal(0) if scale == 0 else _decimal_places(scaled / scale * Decimal(100))
        return {"value": decimal_output(scaled), "scale": decimal_output(scale), "percent": decimal_output(percent)}
    if value.kind == "number":
        number = numeric_output(as_decimal(value.value))
        unit = value.unit or ""
        currency = value.currency or _CURRENCY_SYMBOL_CODES.get(unit, "")
        if currency:
            out = {"value": number, "currency": currency}
            if unit:
                out["currency_symbol"] = unit
            return out
        if unit and unit != "%" and unit not in _CURRENCY_SYMBOLS:
            return {"value": number, "unit": unit}
        if unit in _CURRENCY_SYMBOLS:
            return {"value": number, "currency_symbol": unit}
        return number
    if value.kind in {"date", "datetime", "time"}:
        return value.value.isoformat()
    if value.kind == "bool":
        return bool(value.value)
    return str(value.value)
