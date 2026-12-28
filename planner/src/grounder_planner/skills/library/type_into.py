"""type_into: type exact text into a named field (search box, form field, name field), replacing what it holds."""
from __future__ import annotations

import re
from typing import Any

from ...procedures.macros import MacroStop, elem_label
from ..base import ALL, Attempt, Skill, SkillContext, arg
from ..common import SEARCH_TARGET, search_field, contains_text, editor, field_value, read_text, same_text
from ..guards import check_overwrite, wrong_document


DATE_FIELD = re.compile(r"\b(?:date|due|deadline|day|today|tomorrow|yesterday|time|alarm)\b|^\d{1,4}[/.-]\d{1,2}", re.I)
DATE_TEXT = re.compile(r"\d|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|"
                       r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|^(?:today|tomorrow)$", re.I)


CHOICE_ROLES = ("combobox", "combo_box", "popup", "pop_up", "listbox", "list_box", "select", "menu_button")


def date_field(el: dict[str, Any] | None) -> bool:
    if el is None:
        return False
    role = str(el.get("role") or "").casefold()
    if any(r in role for r in ("text_area", "textarea", "document", "editor")):
        return False
    value = str(el.get("value") or "")
    value = value if len(value) <= 24 and "\n" not in value else ""  # a date picker shows a short value; a document is no date field
    # find matches name the field under "text", snapshots under "label"
    return "date" in role or "time" in role or bool(DATE_FIELD.search(f"{elem_label(el)} {value}"))


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    target = a.get("target")
    el = await search_field(ctx) if target and SEARCH_TARGET.match(target) else (await editor(ctx, target) if target else None)
    if date_field(el) and not DATE_TEXT.search(a["text"].strip()):
        ctx.fail("not_a_date", f"{elem_label(el)!r} is a date/time field; type a date (e.g. 12/29/2026 or "
                 "December 29, 2026), computed from the goal's dates, not a phrase", final=True)
    replace = a.get("replace", True)
    if date_field(el) and not replace:
        replace = True  # a date field holds one date: typing after "Today" makes "<text>Today", never a date
        ctx.notes.append("a date field: replaced its value instead of appending")
        ctx.memo["forced_replace"] = True
    if el is not None and replace and len(str(el.get("value") or "").splitlines()) >= 2:
        check_overwrite(ctx, str(el.get("value") or ""), a["text"])
    step: dict[str, Any] = {"op": "type", "text": a["text"], "replace": bool(replace)}
    if el is not None:
        step["ref"] = el["ref"]
        ctx.memo["ref"] = el["ref"]
    if a.get("submit"):
        step["submit"] = True
    receipt = await ctx.act(step, stop_on_error=False)
    if not receipt.ok and receipt.error_code == "wrong_role":
        role = str((el or {}).get("role") or "").casefold()
        if any(r in role for r in CHOICE_ROLES):
            # a pop-up or list of choices takes no typing: the value is chosen, not typed
            ctx.fail("wrong_role", f"{elem_label(el)!r} is a {role} (a list of choices), not a text field: use "
                     f"select_option with target={elem_label(el)!r} and value={a['text']!r}", final=True)
        ctx.fail("wrong_role", "the target is not a text field; type into a field, or use select_option for a "
                 "pop-up or list", final=True)
    if not receipt.ok:
        raise MacroStop(receipt.error_code or "error")  # as before: every other failure stops the skill unchanged
    ctx.memo["typed"] = receipt


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    value = await field_value(ctx, ctx.memo.get("typed"), ctx.memo.get("ref", ""))
    if ctx.on_windows and ctx.memo.get("ref"):
        value = await read_text(ctx, {"ref": ctx.memo["ref"]}) or value
    if value is None:
        if a.get("submit"):
            return None, "typed and submitted; the field has no readback"
        return False, "the field gave no readback of its text"
    want = a["text"]
    if same_text(value, want) if a.get("replace", True) or ctx.memo.get("forced_replace") else contains_text(value, want):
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
