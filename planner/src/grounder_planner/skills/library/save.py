"""save: save the front document with the save shortcut, then the File menu; a keep-format prompt keeps the
document's own format."""
from __future__ import annotations

import re
from typing import Any

from ...procedures.macros import _menu, elem_label, elements_of, norm_label
from ...procedures.postconditions import EDITED_RE, KEEP_FORMAT, confirm_open, buttons, fresh, prompt_open, save_error, title_of
from ..base import DESKTOP, Attempt, Skill, SkillContext, mod_key

FILE_TOKEN = re.compile(r"[\w.-]+\.[A-Za-z0-9]{1,5}\b")


def other_extension(goal: str, title: str, document: str) -> tuple[str, str] | None:
    """The front document has the goal's file name with another extension (a conversion renamed cedar.rtf to
    cedar.txt): (the document's name, the goal's name), else None."""
    from urllib.parse import unquote

    from ..common import document_name

    # the document URL's file name, else the title's ("memo.txt - Editor", "*memo.rtf — Edited")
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


async def note_before(ctx: SkillContext) -> None:
    """Whether the front document had unsaved changes before the save (a save with nothing to save is no edit). The
    title shows it on Windows ("*name"); macOS documents show an "Edited" button in the title bar instead."""
    if "edited_before" in ctx.memo:
        return
    from ..common import current_title

    edited = bool(EDITED_RE.search(current_title(ctx) or ""))
    if not edited and ctx.platform == "macos":
        found = await ctx.run("find", {"text": "Edited", "k": 4}, stop_on_error=False)
        edited = any(norm_label(elem_label(e)) == "edited" for e in elements_of(found)) if found.ok else False
    ctx.memo["edited_before"] = edited


async def by_key(ctx: SkillContext, a: dict[str, Any]) -> None:
    await note_before(ctx)
    await ctx.act({"op": "key", "chord": mod_key(ctx, "S")})
    await answer_format_prompt(ctx)


async def by_menu(ctx: SkillContext, a: dict[str, Any]) -> None:
    await note_before(ctx)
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
    from ..common import document_name

    if not doc and not document_name(title.split(" \u2014 ")[0]):
        return False, (f"the front window {title!r} is no document (a dialog or panel?): close it (shortcut ESCAPE "
                       "or its Close button), then save the document")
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
    ctx.data["had_changes"] = bool(ctx.memo.get("edited_before"))
    note = "" if ctx.memo.get("edited_before") else "; it had no unsaved changes (nothing was saved)"
    return True, f"window title {title!r} shows no unsaved changes" + (f"; document {doc}" if doc else "") + note


SKILL = Skill("save", "Save the front document (when it was never saved, use save_as with a path instead).", {}, (),
              (Attempt("shortcut", by_key), Attempt("menu", by_menu)), check, platforms=DESKTOP, retry_unverified=True)
