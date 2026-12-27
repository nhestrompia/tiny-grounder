"""select_option: set a pop-up, combo box, list box or slider to a value."""
from __future__ import annotations

import re
from typing import Any

from ...procedures.macros import elem_label, norm_label
from ...procedures.postconditions import EDITED_RE, fresh, readback_value, title_of
from ..base import ALL, Attempt, Skill, SkillContext, SkillStop, arg
from ..common import found_exact, pick_editor
from ...procedures.macros import elements_of
from ..ranker import role_of

FORMAT_CONTROL = re.compile(r"\b(?:font|fonts|typeface|type face|font size|text size|style|styles|colou?r|"
                            r"highlight|align(?:ment)?|line spacing|spacing|weight)\b", re.I)

EXTREMES = {"max": 1, "maximum": 1, "fastest": 1, "highest": 1, "largest": 1, "longest": 1, "most": 1,
            "min": -1, "minimum": -1, "slowest": -1, "lowest": -1, "smallest": -1, "shortest": -1, "least": -1}


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    el = await ctx.resolve(a["target"], "control")
    ctx.memo["label"] = elem_label(el)
    if FORMAT_CONTROL.search(elem_label(el)):
        snap = await fresh(ctx)  # resolve left a find receipt: look at the whole window once
        if snap is not None and pick_editor(elements_of(snap)) is not None:
            # a formatting control in a document window changes only the selected text
            ctx.memo["format"] = True
            ctx.memo["edited_before"] = bool(EDITED_RE.search(title_of(snap)[0] or ""))
    value = a["value"].strip()
    if "slider" in role_of(el) or "incrementor" in role_of(el) or "stepper" in role_of(el):
        direction = EXTREMES.get(value.casefold())
        if direction is not None:
            ctx.memo["extreme"] = direction
            await ctx.act({"op": "adjust", "ref": el["ref"], "amount": 50 * direction})
        elif re.fullmatch(r"-?\d+(?:\.\d+)?", value):
            await ctx.act({"op": "adjust", "ref": el["ref"], "value": float(value)})
        else:
            raise SkillStop("invalid_value", f"a slider takes a number or max/min, not {value!r}", final=True)
        return
    receipt = await ctx.act({"op": "select_option", "ref": el["ref"], "values": [value]}, stop_on_error=False)
    if receipt.ok:
        return
    # a radio group or a list: the option is its own control
    opt = await ctx.resolve(value, "control")
    await ctx.act({"op": "click", "ref": opt["ref"]})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    value = readback_value(ctx.last)
    if ctx.memo.get("extreme") is not None:
        backs = [b for b in (ctx.last.readback if ctx.last is not None else ()) if isinstance(b, dict)]
        for b in backs:
            v, lo, hi = b.get("value"), b.get("min"), b.get("max")
            if isinstance(v, (int, float)) and isinstance(hi, (int, float)) and ctx.memo["extreme"] > 0 and v >= hi:
                return True, f"the slider reads {v}, its maximum"
            if isinstance(v, (int, float)) and isinstance(lo, (int, float)) and ctx.memo["extreme"] < 0 and v <= lo:
                return True, f"the slider reads {v}, its minimum"
        return (True, f"the slider reads back {value!r}") if value is not None else (False, "the slider gave no readback")
    if value is not None and norm_label(str(value)) == norm_label(a["value"]):
        if ctx.memo.get("format"):
            return await document_changed(ctx, value)
        return True, f"{ctx.memo.get('label', a['target'])!r} reads back {value!r}"
    for e in await found_exact(ctx, a["value"], kind="any"):
        if e.get("selected") is True or e.get("checked") is True:
            return True, f"{a['value']!r} shows as selected"
    return False, f"{ctx.memo.get('label', a['target'])!r} reads back {value!r}, not {a['value']!r}"


async def document_changed(ctx: SkillContext, value: Any) -> tuple[bool | None, str]:
    """A formatting control's readback is the control, not the document: verified only when the document turns
    edited (the change reached the text). With nothing selected, only the insertion point changes."""
    receipt = await fresh(ctx)
    title, _ = title_of(receipt)
    label = ctx.memo.get("label", "")
    if not ctx.memo.get("edited_before") and title and EDITED_RE.search(title):
        return True, f"{label!r} reads back {value!r} and the document now shows unsaved changes ({title!r})"
    return None, (f"{label!r} shows {value!r}, but a formatting control changes only the selected text and the "
                  "document shows no change: select the text first (shortcut MOD+A), then set it again")


SKILL = Skill("select_option", "Set a pop-up menu, combo box, list box or slider (value max/min/a number) to a value.",
              {"target": arg("the control's label"), "value": arg("the option to choose, or max/min/a number for a slider")},
              ("target", "value"), (Attempt("select", run),), check, platforms=ALL)
