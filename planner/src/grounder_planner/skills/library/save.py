"""save: save the front document with the save shortcut, then the File menu; a keep-format prompt keeps the
document's own format."""
from __future__ import annotations

import re
from typing import Any

from ...procedures.macros import _menu, elem_label
from ...procedures.postconditions import EDITED_RE, KEEP_FORMAT, confirm_open, buttons, fresh, prompt_open, save_error, title_of
from ..base import DESKTOP, Attempt, Skill, SkillContext, mod_key

FILE_TOKEN = re.compile(r"[\w.-]+\.[A-Za-z0-9]{1,5}\b")


def other_extension(goal: str, title: str, document: str) -> tuple[str, str] | None:
    """The front document has the goal's file name with another extension (a conversion renamed cedar.rtf to
    cedar.txt): (the document's name, the goal's name), else None."""
    from urllib.parse import unquote

    from ..common import document_name

    # the document URL's file name, else the title's ("ledger.txt - Notepad", "*memo.rtf — Edited")
    current = document_name(unquote(document).rstrip("/").rsplit("/", 1)[-1] if document else "") \
        or document_name(title.split(" \u2014 ")[0].strip())
    if not current:
        return None
    stem, ext = current.rsplit(".", 1)
    for name in FILE_TOKEN.findall(goal or ""):
        s, e = name.rsplit(".", 1)
        if s.casefold() == stem.casefold() and e.casefold() != ext.casefold():
            if not any(n.casefold() == current.casefold() for n in FILE_TOKEN.findall(goal)):
                return current, name
    return None


async def answer_format_prompt(ctx: SkillContext) -> None:
    """A "keep the current format?" prompt after saving: keep the document's own format (its own file type)."""
    receipt = await fresh(ctx)
    names = buttons(receipt)
    title, _ = title_of(receipt)
    ext = title.rsplit(".", 1)[-1].casefold() if "." in title else ""
    keep = [e for n, e in names.items() if KEEP_FORMAT.match(n) and (not ext or ext in n or "keep" in n or "odf" in n and ext.startswith("od"))]
    if len(keep) == 1:
        await ctx.act({"op": "click", "ref": keep[0]["ref"]})
        ctx.notes.append(f"answered the format prompt with {elem_label(keep[0])!r}")


async def by_key(ctx: SkillContext, a: dict[str, Any]) -> None:
    await ctx.act({"op": "key", "chord": mod_key(ctx, "S")})
    await answer_format_prompt(ctx)


async def by_menu(ctx: SkillContext, a: dict[str, Any]) -> None:
    await _menu(ctx, ["File", "Save"])
    await answer_format_prompt(ctx)


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    receipt = await fresh(ctx)
    title, doc = title_of(receipt)
    err = save_error(receipt)
    if err:
        return False, f"saving failed: {err!r} (dismiss the alert; the document is not saved)"
    question = confirm_open(receipt)
    if question:
        return False, f"a confirmation is open and unanswered: {question!r}; answer it (press_buttons), then save"
    why = prompt_open(receipt)
    if why:
        return False, f"{why} (window {title!r}); the document is not saved yet"
    if not title:
        return False, "the window title could not be read"
    renamed = other_extension(ctx.goal, title, doc)
    if renamed:
        return False, (f"the document was saved as {renamed[0]!r}, but the goal names {renamed[1]!r}: use save_as "
                       f"with the folder path and {renamed[1]!r} (keep its format when asked)")
    if EDITED_RE.search(title):
        return False, f"the window title {title!r} still shows unsaved changes"
    data = receipt.data if receipt is not None and isinstance(receipt.data, dict) else {}
    surf = data.get("surface") if isinstance(data.get("surface"), dict) else {}
    if surf.get("document_edited") is True or data.get("document_edited") is True:
        return False, "the window reports unsaved changes"
    return True, f"window title {title!r} shows no unsaved changes" + (f"; document {doc}" if doc else "")


SKILL = Skill("save", "Save the front document (when it was never saved, use save_as with a path instead).", {}, (),
              (Attempt("shortcut", by_key), Attempt("menu", by_menu)), check, platforms=DESKTOP, retry_unverified=True)
