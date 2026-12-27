"""toggle: set a checkbox, switch or radio button on or off."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import elem_label
from ..base import ALL, Attempt, Skill, SkillContext, arg
from ..common import found_exact


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    el = await ctx.resolve(a["target"], "control")
    ctx.memo["label"] = elem_label(el)
    want = a.get("checked", True)
    if el.get("checked") is want:
        ctx.notes.append(f"{elem_label(el)!r} was already {'on' if want else 'off'}")
        ctx.memo["already"] = True
        return
    receipt = await ctx.act({"op": "set_checked", "ref": el["ref"], "checked": want}, stop_on_error=False)
    if not receipt.ok:
        await ctx.act({"op": "click", "ref": el["ref"]})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    want = a.get("checked", True)
    label = ctx.memo.get("label") or a["target"]
    if ctx.memo.get("already"):
        return True, f"{label!r} reads {'checked' if want else 'unchecked'}"
    backs = list(ctx.last.readback) if ctx.last is not None else []
    if any(isinstance(b, dict) and b.get("checked") is want for b in backs):
        return True, f"{label!r} reads back {'checked' if want else 'unchecked'}"
    for e in await found_exact(ctx, label, kind="any"):
        if e.get("checked") is want or e.get("selected") is want:
            return True, f"find({label!r}) shows it {'on' if want else 'off'}"
    return False, f"{label!r} does not read back as {'on' if want else 'off'}"


SKILL = Skill("toggle", "Turn a checkbox, switch or radio button on (checked=true) or off.",
              {"target": arg("the control's label"), "checked": arg("on (true, default) or off", "boolean")},
              ("target",), (Attempt("set_checked", run),), check, platforms=ALL)
