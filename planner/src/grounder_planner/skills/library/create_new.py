"""create_new: add a new item (note, reminder, collection, folder, shortcut, document) and give it a name."""
from __future__ import annotations

import asyncio
from typing import Any

from ...procedures.macros import elem_label, ellipsis_variants
from ...procedures.postconditions import readback_value
from ..base import DESKTOP, Attempt, Skill, SkillContext, SkillStop, arg, mod_key
from ..common import found_exact, same_text
from ..ranker import CONTROL_ROLES, has, role_of


def kind_words(a: dict[str, Any]) -> str:
    return (a.get("kind") or "").strip()


async def name_it(ctx: SkillContext, a: dict[str, Any]) -> None:
    """After New/Add the new item's name field has the focus: a ref-less type names it. The name field can take a
    moment to open, so a refused type is retried; if it still fails the item exists unnamed, and the skill stops
    (final) rather than letting a later attempt create a second one."""
    if not a.get("name"):
        return
    step = {"op": "type", "text": a["name"], "replace": True, "submit": True}
    for i in range(3):
        if i:
            await asyncio.sleep(max(ctx.settle_wait, 0.5) if ctx.settle_wait else 0)
            focus = await ctx.run("snapshot", {}, stop_on_error=False)
            ref = focused_editable(focus)
            step = {**step, **({"ref": ref} if ref else {})}
        receipt = await ctx.act(step, stop_on_error=False)
        if receipt.ok:
            ctx.memo["typed"] = receipt
            return
    ctx.fail("created_unnamed", "the new item was created but its name field never took the typing; rename it "
             "(rename skill) instead of creating another", final=True)


def focused_editable(receipt: Any) -> str:
    data = receipt.data if receipt is not None and isinstance(receipt.data, dict) else {}
    focus = data.get("focus") if isinstance(data.get("focus"), dict) else {}
    role = str(focus.get("role") or "").casefold()
    return str(focus.get("ref") or "") if focus and any(r in role for r in ("text", "edit", "field")) else ""


async def via_menu(ctx: SkillContext, a: dict[str, Any]) -> None:
    path = list(a.get("menu") or [])
    if not path:
        if not kind_words(a):
            ctx.fail("skipped", "no menu path or kind")
        path = ["File", f"New {kind_words(a).title()}"]
    for candidate in ellipsis_variants(path):
        receipt = await ctx.act({"op": "menu", "path": candidate}, stop_on_error=False)
        if receipt.ok:
            await name_it(ctx, a)
            return
    ctx.fail("not_found", f"no menu item {' > '.join(path)}")


async def via_button(ctx: SkillContext, a: dict[str, Any]) -> None:
    """A toolbar or list button: "New <kind>", "Add <kind>", "Add", "New" or "+" (the most specific one shown)."""
    kind = kind_words(a)
    labels = ([f"New {kind}", f"Add {kind}", f"Create {kind}"] if kind else []) + ["Add", "New", "+", "Create"]
    for label in labels:
        try:
            el = await ctx.resolve(label, "control")
        except SkillStop:
            continue
        if not has(role_of(el), CONTROL_ROLES):
            continue
        await ctx.act({"op": "click", "ref": el["ref"]})
        ctx.memo["button"] = elem_label(el)
        await name_it(ctx, a)
        return
    ctx.fail("not_found", "no New or Add button here")


async def via_shortcut(ctx: SkillContext, a: dict[str, Any]) -> None:
    await ctx.act({"op": "key", "chord": mod_key(ctx, "N")})
    await name_it(ctx, a)


async def via_new_folder(ctx: SkillContext, a: dict[str, Any]) -> None:
    if "folder" not in kind_words(a).casefold():
        ctx.fail("skipped", "not a folder")
    await ctx.act({"op": "new_folder", "name": a["name"]})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    name = a.get("name") or ""
    if not name:
        return None, "created; no name to check"
    if same_text(readback_value(ctx.memo.get("typed")), name):
        return True, f"the new item's name field reads back {name!r}"
    hits = await found_exact(ctx, name, kind="any")
    if hits:
        return True, f"find({name!r}) shows the new {kind_words(a) or 'item'}"
    return False, f"find({name!r}) shows no item with that name"


SKILL = Skill(
    "create_new", "Create a new item (note, reminder, list, collection, folder, shortcut, document) and type its name.",
    {"name": arg("the new item's exact name or first line"), "kind": arg("what to create, e.g. note, reminder, folder"),
     "menu": arg("optional menu path that creates it, e.g. [\"File\", \"New Collection\"]", "array")},
    ("name",), (Attempt("new_folder", via_new_folder, frozenset({"windows"})), Attempt("menu_given", via_menu),
                Attempt("button", via_button), Attempt("shortcut", via_shortcut)), check, platforms=DESKTOP)
