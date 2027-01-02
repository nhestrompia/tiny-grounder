"""append_text: add text at the end of a document or note without touching what is there."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import m_append_text
from ...procedures.postconditions import flat
from ..base import DESKTOP, Attempt, Skill, SkillContext, arg
from ..common import editor, lines_of, read_text
from ..guards import wrong_document


def repeated_lines(document: str, text: str) -> list[str]:
    """Lines of an appended block that the document already holds: two or more, and at least half of the block's
    lines, mean the block is a copy of the document (a rewrite), not an addition."""
    have = {ln.strip() for ln in lines_of(document) if ln.strip()}
    block = [ln.strip() for ln in lines_of(text) if ln.strip()]
    dup = [ln for ln in block if ln in have]
    return dup if len(dup) >= 2 and len(dup) * 2 >= len(block) else []


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    el = await editor(ctx, a.get("target"))
    if el is None:
        ctx.fail("not_found", "no text editor in this window", final=True)
    ctx.memo["ref"] = el["ref"]
    before = el.get("value") if isinstance(el.get("value"), str) and el.get("value") else await read_text(ctx, el)
    if before is not None:
        ctx.data.setdefault("before", before)
    repeated = repeated_lines(before or "", a["text"])
    if repeated:
        ctx.fail("rewrite", f"the text repeats {len(repeated)} line(s) already in the document (e.g. {repeated[0]!r}): "
                 "appending it would duplicate the document. To change a line, use replace_text with find= that "
                 "line and text= the new line", final=True)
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
