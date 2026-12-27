"""append_text: add text at the end of a document or note without touching what is there."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import m_append_text
from ...procedures.postconditions import flat
from ..base import DESKTOP, Attempt, Skill, SkillContext, arg
from ..common import editor, read_text
from ..guards import wrong_document


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    el = await editor(ctx, a.get("target"))
    if el is None:
        ctx.fail("not_found", "no text editor in this window", final=True)
    ctx.memo["ref"] = el["ref"]
    await m_append_text(ctx, {"ref": el["ref"], "text": a["text"], "new_line": a.get("new_line", True)})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    typed = ctx.memo.get("typed")
    from ..common import value_of

    text = value_of(typed) if typed is not None and not ctx.on_windows else None
    if text is None:
        text = await read_text(ctx, {"ref": ctx.memo["ref"]}) if ctx.memo.get("ref") else None
    if text is None:
        return False, "no readback of the editor's text"
    if flat(text).endswith(flat(a["text"])):
        return True, f"the text now ends with the added text ({len(flat(text))} characters)"
    return False, f"the text ends with {flat(text)[-80:]!r}, not the added text"


SKILL = Skill(
    "append_text", "Add text at the end of the open document or note (on a new line unless new_line=false).",
    {"text": arg("exact text to add"), "target": arg("the editor's label; omit for the main editor"),
     "new_line": arg("start on a new line (default true)", "boolean")},
    ("text",), (Attempt("append", run),), check, platforms=DESKTOP, preconditions=(wrong_document,))
