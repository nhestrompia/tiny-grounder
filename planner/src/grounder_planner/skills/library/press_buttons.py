"""press_buttons: click several buttons by label, in order (a keypad, a toolbar sequence)."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import m_click_labels
from ...procedures.postconditions import readback_value
from ...procedures.postconditions import changed
from ..base import DESKTOP, Attempt, Skill, SkillContext, arg


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    await m_click_labels(ctx, {"labels": list(a["labels"])})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    value = readback_value(ctx.last)
    if value:  # a display that reads back a value (a keypad's result); a bare readback flag proves nothing
        return True, f"after the last press the window reads back {value[:60]!r}"
    evidence = changed(ctx.last)
    return (True, evidence) if evidence else (False, "the presses reported no change")


SKILL = Skill("press_buttons", "Click buttons by their labels in order, e.g. keypad keys [\"1\", \"2\", \"Add\", \"3\", \"Equals\"].",
              {"labels": arg("button labels in click order", "array")}, ("labels",), (Attempt("click", run),), check,
              platforms=DESKTOP)
