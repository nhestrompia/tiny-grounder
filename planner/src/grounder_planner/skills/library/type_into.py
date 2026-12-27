"""type_into: type exact text into a named field (search box, form field, name field), replacing what it holds."""
from __future__ import annotations

from typing import Any

from ..base import ALL, Attempt, Skill, SkillContext, arg
from ..common import contains_text, editor, field_value, read_text, same_text
from ..guards import check_overwrite, wrong_document


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    el = await editor(ctx, a.get("target")) if a.get("target") else None
    replace = a.get("replace", True)
    if el is not None and replace and len(str(el.get("value") or "").splitlines()) >= 2:
        check_overwrite(ctx, str(el.get("value") or ""), a["text"])
    step: dict[str, Any] = {"op": "type", "text": a["text"], "replace": bool(replace)}
    if el is not None:
        step["ref"] = el["ref"]
        ctx.memo["ref"] = el["ref"]
    if a.get("submit"):
        step["submit"] = True
    ctx.memo["typed"] = await ctx.act(step)


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    value = await field_value(ctx, ctx.memo.get("typed"), ctx.memo.get("ref", ""))
    if ctx.on_windows and ctx.memo.get("ref"):
        value = await read_text(ctx, {"ref": ctx.memo["ref"]}) or value
    if value is None:
        if a.get("submit"):
            return None, "typed and submitted; the field has no readback"
        return False, "the field gave no readback of its text"
    want = a["text"]
    if same_text(value, want) if a.get("replace", True) else contains_text(value, want):
        return True, f"the field reads back {value[:80]!r}"
    if a.get("submit") and not value.strip():
        return True, "submitted; the field was cleared by the submit"
    return False, f"the field reads back {value[:80]!r}, not the text"


SKILL = Skill(
    "type_into", "Type exact text into a field by its label (search, form or name field); replaces its content unless "
    "replace=false; submit=true presses Return after.",
    {"target": arg("the field's label or placeholder; omit to type where the focus is"), "text": arg("exact text"),
     "replace": arg("replace the field's content (default true)", "boolean"), "submit": arg("press Return after", "boolean")},
    ("text",), (Attempt("type", run),), check, platforms=ALL, preconditions=(wrong_document,))
