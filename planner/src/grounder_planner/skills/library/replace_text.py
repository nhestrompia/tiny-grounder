"""replace_text: change text in a document: one exact passage, every occurrence of a word, or the whole content."""
from __future__ import annotations

import re
from typing import Any

from ...procedures.macros import elem_label, elements_of, pick, text_fields
from ...procedures.postconditions import flat
from ..base import DESKTOP, WINDOWS, Attempt, Skill, SkillContext, SkillStop, arg
from ..common import data_of, editor, read_text, value_of
from ..guards import check_overwrite, wrong_document
from .append_text import repeated_lines


async def target(ctx: SkillContext, a: dict[str, Any]) -> dict[str, Any]:
    try:
        el = await editor(ctx, a.get("target"))
    except SkillStop as exc:  # a named editor that is not there: the Replace dialog may still work
        raise SkillStop(exc.code, exc.detail, final=False) from exc
    if el is None:
        raise SkillStop("not_found", "no readable text editor in this window")
    ctx.memo["ref"] = el["ref"]
    return el


def no_rewrite(ctx: SkillContext, old: str | None, a: dict[str, Any]) -> None:
    """The new text must replace the found passage, not re-type the rest of the document around it."""
    if old is None:
        return
    ctx.data.setdefault("before", old)
    rest = old.replace(a["find"], "", 1) if a.get("find") else ""
    dup = repeated_lines(rest, a["text"])
    if dup:
        raise SkillStop("rewrite", f"the new text repeats {len(dup)} line(s) the document already has outside the "
                        f"found passage (e.g. {dup[0]!r}): text= must be only the replacement for find= (one line "
                        "for one line)", final=True)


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
    if old is not None:
        ctx.data.setdefault("before", old)
    check_overwrite(ctx, old, a["text"])
    ctx.memo["typed"] = await ctx.act({"op": "type", "ref": el["ref"], "text": a["text"], "replace": True})
    ctx.memo["expect"] = a["text"]


async def server_replace(ctx: SkillContext, a: dict[str, Any]) -> None:
    """tiny-grounder's replace_text op: exact old text to new text (Windows editors)."""
    if not a.get("find"):
        ctx.fail("skipped", "no find text")
    el = await target(ctx, a)
    old = await read_text(ctx, el)
    no_rewrite(ctx, old, a)
    if old is not None and a["find"] not in old:
        raise SkillStop("not_found", f"the document does not contain {a['find']!r}", final=True)
    if a.get("every") and old is not None:
        new = every_word(a["find"]).sub(lambda _: a["text"], old)
        await ctx.act({"op": "replace_text", "ref": el["ref"], "find": old, "text": new})
        ctx.memo["expect"] = new
    else:
        await ctx.act({"op": "replace_text", "ref": el["ref"], "find": a["find"], "text": a["text"]})
        ctx.memo["expect"] = (old.replace(a["find"], a["text"], 1) if old is not None else None)


REPLACED = re.compile(r"(\d+)\s+occurrences?\s+(?:were\s+|was\s+)?replaced|replaced\s+(\d+)", re.I)


def mentions(receipt: Any, text: str) -> bool:
    """A find receipt shows the text itself (in a label, value or the line a control sits in), not a near match."""
    want = text.casefold()
    return bool(receipt is not None and receipt.ok and any(
        want in " ".join(str(e.get(k) or "") for k in ("label", "name", "text", "value", "parent")).casefold()
        for e in elements_of(receipt)))


def field_for(fields: list[dict[str, Any]], label: str) -> dict[str, Any] | None:
    """The dialog's edit box for a label: the inner text box before the combo box around it."""
    boxes = [e for e in fields if "combo" not in str(e.get("role", "")).casefold()]
    return pick(boxes, label) or pick(fields, label)


async def dialog(ctx: SkillContext, a: dict[str, Any]) -> None:
    """The editor's Replace dialog (CTRL+H): fill Find what / Replace with, Replace All, read the dialog's own count,
    close it (saving is its own skill). For editors whose text the accessibility tree does not expose."""
    if not a.get("find"):
        ctx.fail("skipped", "no find text")
    before = await ctx.run("find", {"text": a["find"], "k": 4}, stop_on_error=False)
    ctx.memo["seen_before"] = mentions(before, a["find"])
    opened = await ctx.act({"op": "key", "chord": "CTRL+H"})
    dialog_surface = next((str(w.get("surface")) for w in (data_of(opened).get("windows_opened") or [])
                           if isinstance(w, dict) and w.get("surface")), "")
    if not dialog_surface:  # already open from an earlier try: the active window titled Replace
        dialog_surface = next((str(w.get("surface")) for w in (data_of(opened).get("windows") or [])
                               if isinstance(w, dict) and w.get("active") and w.get("surface")
                               and "replace" in str(w.get("title") or "").lower()), "")
    if dialog_surface:  # the dialog is a window of its own: read all its controls there (buttons come last)
        snap = await ctx.run("snapshot", {"surface": dialog_surface, "budget": 1500}, stop_on_error=False)
        els = elements_of(snap) if snap.ok else await ctx.elements(refresh=True)
    else:
        els = await ctx.elements(refresh=True)
    fields = text_fields(els)
    find_f = field_for(fields, "Find what") or field_for(fields, "Find")
    repl_f = field_for(fields, "Replace with") or field_for(fields, "Replace")
    button = pick(els, "Replace All", ("button",)) or pick(els, "Replace all")
    if not (find_f and repl_f and button):
        ctx.fail("no_dialog", "the Replace dialog's fields or its Replace All button were not found", final=True)
    await ctx.act({"op": "type", "ref": find_f["ref"], "text": a["find"], "replace": True},
                  {"op": "type", "ref": repl_f["ref"], "text": a["text"], "replace": True},
                  {"op": "click", "ref": button["ref"]})
    snap = await ctx.run("snapshot", {"budget": 1500, **({"surface": dialog_surface} if dialog_surface else {})},
                         stop_on_error=False)
    said = [elem_label(e) for e in elements_of(snap) if REPLACED.search(elem_label(e))] if snap.ok else []
    said += [str(line) for line in (snap.payload.get("lines") or [] if isinstance(snap.payload, dict) else [])
             if REPLACED.search(str(line))]
    ctx.memo["dialog_said"] = said[0] if said else ""
    closed = await ctx.act({"op": "key", "chord": "ESCAPE"})
    # closing the dialog focuses the editor again; its readback name is the document text when values are hidden
    ctx.memo["editor_after"] = " ".join(
        f"{(st.get('focus_readback') or {}).get('name') or ''} {(st.get('focus_readback') or {}).get('value') or ''}"
        for st in data_of(closed).get("steps") or [] if isinstance(st, dict) and isinstance(st.get("focus_readback"), dict))
    ctx.memo["dialog"] = True
    texts = [str(v) for st in data_of(closed).get("steps") or [] if isinstance(st, dict)
             for v in ((st.get("focus_readback") or {}).get("name"), (st.get("focus_readback") or {}).get("value")) if v]
    if texts:
        ctx.data["after"] = max(texts, key=len).replace("\r\n", "\n").replace("\r", "\n")  # the document, for the finish check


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
    no_rewrite(ctx, old, a)
    new = every_word(a["find"]).sub(lambda _: a["text"], old) if a.get("every") else old.replace(a["find"], a["text"], 1)
    ctx.memo["typed"] = await ctx.act({"op": "type", "ref": el["ref"], "text": new, "replace": True})
    ctx.memo["expect"] = new


async def dialog_check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    said = ctx.memo.get("dialog_said", "")
    m = REPLACED.search(said)
    if m:
        n = int(m.group(1) or m.group(2))
        return (n > 0), f"the Replace dialog says: {said!r}"
    doc = ctx.memo.get("editor_after", "")
    if a["text"] in doc and a["find"] not in doc:
        line = next((ln for ln in doc.splitlines() if a["text"] in ln), a["text"]).strip()
        return True, f"the editor now reads {line!r}"
    after = await ctx.run("find", {"text": a["find"], "k": 4}, stop_on_error=False)
    gone = after.ok and not mentions(after, a["find"])
    if gone and mentions(await ctx.run("find", {"text": a["text"], "k": 4}, stop_on_error=False), a["text"]):
        return True, f"{a['find']!r} is gone and {a['text']!r} is in the document"
    if ctx.memo.get("seen_before") and gone:
        return True, f"{a['find']!r} was found before Replace All and is gone now"
    return False, "Replace All ran, but neither the dialog nor a search confirms the change"


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    if ctx.memo.get("dialog"):
        return await dialog_check(ctx, a)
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


def no_op(a: dict[str, Any]) -> str:
    """Replacing a passage with itself changes nothing and would still read back as expected."""
    find, text = a.get("find"), a.get("text")
    if isinstance(find, str) and isinstance(text, str) and find.strip() and find.strip() == text.strip():
        return "replace_text: text equals find, so nothing would change; text must be the new passage (e.g. the line with the value filled in)"
    return ""


SKILL = Skill(
    "replace_text", "Change text in the open document: find=exact old passage (a line or a word) -> text; every=true "
    "replaces every occurrence; no find replaces the whole content.",
    {"text": arg("the new text"), "find": arg("exact existing text to replace; omit to replace everything"),
     "every": arg("replace every occurrence of find (default false)", "boolean"),
     "target": arg("the editor's label; omit for the main editor")},
    ("text",), (Attempt("whole", whole), Attempt("replace_op", server_replace, frozenset({WINDOWS})),
                Attempt("replace_dialog", dialog, frozenset({WINDOWS})), Attempt("rewrite", rewrite)),
    check, platforms=DESKTOP, preconditions=(wrong_document,), retry_unverified=True, rule=no_op)
