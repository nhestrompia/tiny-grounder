"""replace_text: change text in a document: one exact passage, every occurrence of a word, or the whole content."""
from __future__ import annotations

import re
from typing import Any

from ...procedures.macros import m_find_replace_all
from ...procedures.postconditions import flat
from ..base import DESKTOP, WINDOWS, Attempt, Skill, SkillContext, SkillStop, arg
from ..common import editor, read_text, value_of
from ..guards import check_overwrite, wrong_document


async def target(ctx: SkillContext, a: dict[str, Any]) -> dict[str, Any]:
    el = await editor(ctx, a.get("target"))
    if el is None:
        raise SkillStop("not_found", "no text editor in this window", final=True)
    ctx.memo["ref"] = el["ref"]
    return el


def every_word(old: str) -> re.Pattern[str]:
    edge_l = r"(?<!\w)" if old[:1].isalnum() else ""
    edge_r = r"(?!\w)" if old[-1:].isalnum() else ""
    return re.compile(edge_l + re.escape(old) + edge_r)


async def whole(ctx: SkillContext, a: dict[str, Any]) -> None:
    """No find text: the new text replaces everything (guarded against wiping a multi-line document)."""
    if a.get("find"):
        ctx.fail("skipped", "a find text was given")
    el = await target(ctx, a)
    old = await read_text(ctx, el)
    check_overwrite(ctx, old, a["text"])
    ctx.memo["typed"] = await ctx.act({"op": "type", "ref": el["ref"], "text": a["text"], "replace": True})
    ctx.memo["expect"] = a["text"]


async def server_replace(ctx: SkillContext, a: dict[str, Any]) -> None:
    """tiny-grounder's replace_text op: exact old text to new text (Windows editors)."""
    if not a.get("find"):
        ctx.fail("skipped", "no find text")
    el = await target(ctx, a)
    old = await read_text(ctx, el)
    if old is not None and a["find"] not in old:
        raise SkillStop("not_found", f"the document does not contain {a['find']!r}", final=True)
    if a.get("every") and old is not None:
        new = every_word(a["find"]).sub(lambda _: a["text"], old)
        await ctx.act({"op": "replace_text", "ref": el["ref"], "find": old, "text": new})
        ctx.memo["expect"] = new
    else:
        await ctx.act({"op": "replace_text", "ref": el["ref"], "find": a["find"], "text": a["text"]})
        ctx.memo["expect"] = (old.replace(a["find"], a["text"], 1) if old is not None else None)


async def dialog(ctx: SkillContext, a: dict[str, Any]) -> None:
    """The editor's Replace dialog (CTRL+H): Replace All, close (no save here: save is its own skill)."""
    if not (a.get("find") and a.get("every")):
        ctx.fail("skipped", "not an every-occurrence replace")
    await target(ctx, a)
    await m_find_replace_all(ctx, {"find": a["find"], "replace": a["text"], "save": False})


async def rewrite(ctx: SkillContext, a: dict[str, Any]) -> None:
    """Read the document, make the change in the planner, type the whole new text (editors without replace_text)."""
    if not a.get("find"):
        ctx.fail("skipped", "no find text")
    el = await target(ctx, a)
    old = await read_text(ctx, el)
    if old is None:
        ctx.fail("unreadable", "the document's text could not be read")
    if a["find"] not in old:
        raise SkillStop("not_found", f"the document does not contain {a['find']!r}", final=True)
    new = every_word(a["find"]).sub(lambda _: a["text"], old) if a.get("every") else old.replace(a["find"], a["text"], 1)
    ctx.memo["typed"] = await ctx.act({"op": "type", "ref": el["ref"], "text": new, "replace": True})
    ctx.memo["expect"] = new


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    text = value_of(ctx.memo.get("typed")) if ctx.memo.get("typed") is not None and not ctx.on_windows else None
    if text is None and ctx.memo.get("ref"):
        text = await read_text(ctx, {"ref": ctx.memo["ref"]})
    if text is None:
        return False, "no readback of the document's text"
    expect = ctx.memo.get("expect")
    if expect is not None and flat(text) == flat(expect):
        return True, f"the document now reads as expected ({len(flat(text))} characters)"
    if a.get("find") and a.get("every"):
        if every_word(a["find"]).search(text) or a["text"] not in text:
            return False, f"the text still holds {a['find']!r} or lacks {a['text']!r}"
        return True, f"no {a['find']!r} left, {a['text']!r} present"
    if flat(a["text"]) in flat(text) and not (a.get("find") and a["find"] not in a["text"] and a["find"] in text):
        return True, "the new text is in the document"
    return False, f"the document reads {flat(text)[:100]!r}, without the change"


SKILL = Skill(
    "replace_text", "Change text in the open document: find=exact old passage (a line or a word) -> text; every=true "
    "replaces every occurrence; no find replaces the whole content.",
    {"text": arg("the new text"), "find": arg("exact existing text to replace; omit to replace everything"),
     "every": arg("replace every occurrence of find (default false)", "boolean"),
     "target": arg("the editor's label; omit for the main editor")},
    ("text",), (Attempt("whole", whole), Attempt("replace_op", server_replace, frozenset({WINDOWS})),
                Attempt("replace_dialog", dialog, frozenset({WINDOWS})), Attempt("rewrite", rewrite)),
    check, platforms=DESKTOP, preconditions=(wrong_document,), retry_unverified=True)
