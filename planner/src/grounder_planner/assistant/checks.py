"""Checks a plan must pass before anything runs: a value the setting can't take is a question, never a clamp.

    value_question(steps, request) -> ""  or  "Did you mean 20 percent?"

A spoken level above 100 percent (or below 0) for the volume, the brightness or any percent value is not something
to round into range: "twenty percent" heard as "220%" would otherwise set the volume to its maximum. When the said
digits have a reading in range once a merged "to"/"two"/"too" (2) or "for" (4) is taken off the front ("220" -> "20",
"450" -> "50"), the question offers that reading; else it asks for the level.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

# level controls: a value there is a 0-100 level whatever the unit said ("set the brightness to 70"). Display
# scaling (125%), zoom (150%) or a screen timeout (300) are not levels and are never checked here.
PERCENT_CONTROLS = re.compile(r"(?i)\b(?:volume|brightness)\b|^(?:the\s+)?(?:(?:sound|audio|speakers?|output|screen|"
                              r"display)\s+)?level$|^(?:the\s+)?(?:sound|audio|speakers?)$")
LOW, HIGH = 0, 100
# words a recognizer merges into the number after them: "to twenty" -> "220", "for fifty" -> "450"
MERGED_LEAD = {"2": "to", "4": "for"}


def _number(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*%?\s*", str(v or ""))
    return float(m.group(1)) if m else None


def _label(control: str) -> str:
    c = " ".join(str(control or "").split()).casefold()
    return f"the {c}" if c and not c.startswith("the ") else (c or "it")


def split_reading(value: float) -> int | None:
    """The in-range reading of a merged number: "220" -> 20 (a "to" merged in front), None when there is none."""
    if value != int(value) or value <= HIGH:
        return None
    digits = str(int(value))
    if digits[0] in MERGED_LEAD and len(digits) >= 2:
        rest = int(digits[1:])
        if LOW <= rest <= HIGH and digits[1] != "0":
            return rest
    return None


def value_question(steps: Iterable[Any], request: str = "") -> str:
    """The question to ask instead of running a set step whose value is out of its range ("" = every value fits)."""
    for st in steps:
        kind = getattr(st, "type", "")
        args = getattr(st, "args", {}) or {}
        if kind not in ("set_value", "setting") or "value" not in args:
            continue
        control = str(args.get("control") or args.get("name") or "")
        # only level controls: "percent" alone is also display scaling and zoom, which go past 100
        percent = bool(PERCENT_CONTROLS.search(control.strip()))
        v = _number(args.get("value"))
        if v is None or not percent or LOW <= v <= HIGH:
            continue
        said = f"{int(v) if v == int(v) else v} percent"
        alt = split_reading(v)
        if alt is not None:
            return f"Did you mean {alt} percent? I heard {said} for {_label(control)}, which only goes up to {HIGH}."
        return f"{_label(control).capitalize()} goes from {LOW} to {HIGH} percent, and I heard {said}. What level do you want?"
    return ""


__all__ = ["value_question", "split_reading", "PERCENT_CONTROLS"]
