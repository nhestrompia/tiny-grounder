"""find_and_select: select one listed item (file, note, row, list), searching for it when it is not in view."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import elem_label, elements_of, norm_label
from ...procedures.postconditions import readback_value
from ..base import ALL, Attempt, Skill, SkillContext, SkillStop, arg
from ..common import data_of, found_exact
from ..ranker import INPUT_ROLES, has, role_of


async def select(ctx: SkillContext, a: dict[str, Any]) -> None:
    if a.get("search"):
        ctx.fail("skipped", "search requested")
    try:
        el = await ctx.resolve(a["item"], "item")
    except SkillStop as exc:
        if exc.code != "not_found":
            raise
        raise SkillStop(exc.code, exc.detail) from exc  # not final: the search attempt may still find it
    await _select(ctx, el)


async def _select(ctx: SkillContext, el: dict[str, Any]) -> None:
    ctx.memo["item"] = elem_label(el)
    ops = el.get("operations") or []
    op = "select" if ("select" in ops or not ops) and not ctx.web else "click"
    receipt = await ctx.act({"op": op, "ref": el["ref"]}, stop_on_error=False)
    if not receipt.ok and op == "select":
        await ctx.act({"op": "click", "ref": el["ref"]})


async def search(ctx: SkillContext, a: dict[str, Any]) -> None:
    """The window's search field: type the name with submit, then select the matching result."""
    field_ = None
    try:
        field_ = await ctx.resolve("Search", "field")
    except SkillStop:
        button = await ctx.resolve("Search", "control")
        opened = await ctx.act({"op": "click", "ref": button["ref"]})
        inputs = [e for e in elements_of(opened) if has(role_of(e), INPUT_ROLES)]
        field_ = inputs[0] if inputs else None
    step: dict[str, Any] = {"op": "type", "text": a["item"], "replace": True, "submit": True}
    if field_ is not None:
        step["ref"] = field_["ref"]
    await ctx.act(step)
    ctx.memo["searched"] = True
    el = await ctx.resolve(a["item"], "item")
    await _select(ctx, el)


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    name = ctx.memo.get("item") or a["item"]
    data = data_of(ctx.last)
    backs = list(ctx.last.readback) if ctx.last is not None else []
    if any(isinstance(b, dict) and b.get("selected") is True for b in backs):
        return True, f"{name!r} reads back selected"
    focus = data.get("focus") if isinstance(data.get("focus"), dict) else {}
    if norm_label(str(focus.get("label") or "")) == norm_label(name) and not has(role_of(focus), INPUT_ROLES):
        return True, f"{name!r} has the focus"
    for e in await found_exact(ctx, name):
        if e.get("selected") is True:
            return True, f"find({name!r}) shows it selected"
    if readback_value(ctx.last) and norm_label(readback_value(ctx.last) or "") == norm_label(name):
        return True, f"readback value {name!r}"
    return False, f"nothing shows {name!r} as selected"


SKILL = Skill(
    "find_and_select", "Select one listed item (file, note, list, row) by its name; search=true uses the window's "
    "search field first.", {"item": arg("the item's name as listed"), "search": arg("type it into the search field first", "boolean")},
    ("item",), (Attempt("select", select), Attempt("search", search)), check, platforms=ALL, retry_unverified=True)
