"""Element resolution for skills: a description or text in, one element (with a fresh ref) out.

Skills never take refs. ``resolve`` asks tiny-grounder ``find`` for the text, falls back to the current snapshot,
and lets an ``ElementRanker`` pick. The default ranker keeps tiny-grounder's own ranking order and adds two rules:

1. an exact text match (ignoring case, spacing and a trailing ellipsis) beats a partial one;
2. two different elements that match equally well are ambiguous: the skill is refused with the candidates, so the
   model can ask the user or name the element more precisely. The planner never guesses between look-alikes
   (a decoy window or file, a second "budget" file).

Each skill says what kind of element it wants (``item``: a file, row, note or link; ``field``: a text input;
``control``: a button, tab, menu item or toggle; ``any``), which filters out the classic false hits, such as the
search field that echoes the typed name back.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..procedures.macros import elem_label, elements_of, norm_label

INPUT_ROLES = ("text field", "textfield", "textbox", "text area", "textarea", "edit", "combobox", "combo box",
               "searchfield", "search field", "document", "entry")
CONTROL_ROLES = ("button", "link", "tab", "menuitem", "menu item", "checkbox", "check box", "radio", "switch",
                 "popup", "pop up", "slider", "toggle", "disclosure", "segment", "incrementor", "stepper")
ITEM_ROLES = ("row", "option", "listitem", "list item", "cell", "treeitem", "tree item", "file", "outline", "link",
              "navigation", "item")
STATIC_ROLES = ("statictext", "static text", "text", "label", "heading", "image", "group")


def role_of(e: dict[str, Any]) -> str:
    return str(e.get("role") or e.get("type") or "").casefold()


def has(role: str, names: tuple[str, ...]) -> bool:
    return any(n == role or n in role.split() or (len(n) > 4 and n in role) for n in names)


def tier(e: dict[str, Any], kind: str) -> int | None:
    """Preference tier of an element for a kind (lower is better); None = never this kind."""
    role = role_of(e)
    typ = str(e.get("type") or "").casefold()
    is_input = has(role, INPUT_ROLES)
    if kind == "field":
        return 0 if is_input else None
    if kind == "item":
        if is_input or typ == "control" and has(role, ("menuitem", "menu item")):
            return None
        if typ == "row" or has(role, ITEM_ROLES):
            return 0
        if has(role, CONTROL_ROLES):
            return 1
        return 2
    if kind == "control":
        if has(role, CONTROL_ROLES):
            return 0
        if is_input:
            return 2
        if has(role, ITEM_ROLES):
            return 1
        return 3
    # any: actable controls and items first, static text last
    if has(role, STATIC_ROLES) and not has(role, CONTROL_ROLES + ITEM_ROLES):
        return 2
    return 1 if is_input else 0


@dataclass
class Resolution:
    element: dict[str, Any] | None
    reason: str  # exact | partial | ambiguous | not_found
    candidates: list[dict[str, Any]] = field(default_factory=list)


class ElementRanker(Protocol):
    def rank(self, query: str, candidates: list[dict[str, Any]], kind: str) -> Resolution: ...


def dedupe(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per ref, in first-seen order (a Finder row comes back as a navigation and a row match)."""
    seen: dict[str, dict[str, Any]] = {}
    for e in elements:
        ref = e.get("ref")
        if not isinstance(ref, str) or not ref or ref == "-":
            continue
        if ref in seen:
            # keep the richer role: a row beats the navigation entry that shares its ref
            if str(e.get("type") or "") == "row" and str(seen[ref].get("type") or "") != "row":
                seen[ref] = {**seen[ref], **e}
            continue
        seen[ref] = e
    return list(seen.values())


QUALIFIED = re.compile(r'^\s*([\w ]{2,20}?)\s+["“]([^"”]+)["”](?:\s+in\s+(.+?))?\s*$')


def parse_description(query: str) -> tuple[str, str, str]:
    """(label, role, parent) of a description; 'textbox "Find what:" in Replace' (the form ambiguity reports use)
    names the role and the parent too."""
    m = QUALIFIED.match(query or "")
    if m:
        return m.group(2), m.group(1).strip().casefold(), (m.group(3) or "").strip()
    return query, "", ""


def nested_pick(top: list[dict[str, Any]], kind: str) -> dict[str, Any] | None:
    """Two same-label matches where one sits inside the other (a combobox and its own edit box) are one control:
    the inner one for typing, the outer one otherwise."""
    if len(top) != 2:
        return None
    a, b = top
    label = norm_label(elem_label(a))
    if label != norm_label(elem_label(b)):
        return None
    inner = [e for e in top if label and norm_label(str(e.get("parent") or "")).endswith(label)]
    if len(inner) != 1 and norm_label(str(a.get("parent") or "")) == norm_label(str(b.get("parent") or "")):
        # siblings under one parent: a combo box and the text box that edits it (LibreOffice's Replace: field)
        inner = [e for e in top if "combo" not in str(e.get("role") or "").casefold()
                 and any(r in str(e.get("role") or "").casefold() for r in ("text", "edit"))]
        if len(inner) == 1 and any("combo" in str(e.get("role") or "").casefold() for e in top):
            outer = b if inner[0] is a else a
            return inner[0] if kind == "field" else outer
        return None
    if len(inner) != 1:
        return None
    outer = b if inner[0] is a else a
    return inner[0] if kind == "field" else outer


class DefaultRanker:
    """tiny-grounder's order plus exact-text match; equal best matches on different elements are ambiguous."""

    def rank(self, query: str, candidates: list[dict[str, Any]], kind: str) -> Resolution:
        query, role, parent = parse_description(query)
        want = norm_label(query)
        cands = dedupe(candidates)
        if role:
            narrowed = [e for e in cands if role_of(e) == role]
            if parent:
                narrowed = [e for e in narrowed if norm_label(parent) in norm_label(str(e.get("parent") or ""))] or narrowed
            cands = narrowed or cands
        pool = [(e, tier(e, kind)) for e in cands]
        pool = [(e, t) for e, t in pool if t is not None and elem_label(e)]
        if not want or not pool:
            return Resolution(None, "not_found")
        for reason, test in (("exact", lambda have: have == want),
                             ("partial", lambda have: want in have or (len(have) >= 3 and have in want and
                                                                         len(have) >= len(want) // 2)),
                             ("words", lambda have: words_match(want, have))):
            hits = [(e, t) for e, t in pool if test(norm_label(elem_label(e)))]
            if not hits:
                continue
            best = min(t for _, t in hits)
            top = [e for e, t in hits if t == best]
            if len(top) == 1:
                return Resolution(top[0], reason, [e for e, _ in hits])
            labels = {norm_label(elem_label(e)) for e in top}
            if reason == "exact" and len(labels) == 1 and same_place(top):
                return Resolution(top[0], reason, top)  # one item reported twice under different refs
            nested = nested_pick(top, kind)
            if nested is not None:
                return Resolution(nested, reason, top)
            return Resolution(None, "ambiguous", top)
        return Resolution(None, "not_found", [e for e, _ in pool][:8])


def words_match(want: str, have: str) -> bool:
    """Every word of the description appears in the label ("orbit note" in "Bench Orbit Note 10:42")."""
    words = [w for w in re.findall(r"[\w.-]+", want) if len(w) > 1]
    return bool(words) and all(re.search(r"(?<![\w])" + re.escape(w) + r"(?![\w])", have) for w in words)


def same_place(elements: list[dict[str, Any]]) -> bool:
    """Equal labels under the same parent and collection: the same item seen twice, not two items."""
    keys = {(str(e.get("parent") or ""), str(e.get("collection") or "")) for e in elements}
    return len(keys) == 1 and all(e.get("type") in ("row", "navigation") or has(role_of(e), ITEM_ROLES) for e in elements)


def same_item(candidates: list[dict[str, Any]]) -> bool:
    """One label in one place (a row and its own text, a combo and its box): the same item, not a choice. The same
    name under different parents (two folders, two dialogs) is a real choice."""
    labels = {norm_label(elem_label(c)) for c in candidates}
    if len(labels) != 1:
        return False
    label = next(iter(labels))
    parents = {norm_label(str(c.get("parent") or "")) for c in candidates}
    return len({p for p in parents if p and not p.endswith(label)}) <= 1


def describe(candidates: list[dict[str, Any]], cap: int = 6) -> str:
    out = []
    for e in candidates[:cap]:
        role = str(e.get("role") or e.get("type") or "item")
        where = f" in {e['parent']}" if e.get("parent") else ""
        out.append(f'{role} "{elem_label(e)}"{where}')
    return "; ".join(out)


async def resolve(ctx: Any, description: str, kind: str = "any", surface: str = "") -> dict[str, Any]:
    from .base import SkillStop

    ranker = ctx.ranker or DefaultRanker()
    args: dict[str, Any] = {"text": parse_description(description)[0], "k": 20}
    if surface:
        args["surface"] = surface
    receipt = await ctx.run("find", args, stop_on_error=False)
    found = elements_of(receipt) if receipt.ok else []
    res = ranker.rank(description, found, kind)
    if res.element is None and res.reason == "not_found":
        # find greps controls and rows; a snapshot also lists what find's index may lack (static labels, cells)
        snap = await ctx.run("snapshot", {"surface": surface} if surface else {}, stop_on_error=False)
        if snap.ok:
            res = ranker.rank(description, elements_of(snap), kind)
    if res.element is not None:
        ctx.memo.setdefault("resolved", []).append(elem_label(res.element))
        return res.element
    if res.reason == "ambiguous" and same_item(res.candidates):
        # one label on several elements (a row and its text, a combo and its box): the same item, not a choice
        raise SkillStop("duplicate", f"{len(res.candidates)} elements are labelled {description!r}: "
                        f"{describe(res.candidates)}; name one as role \"label\" in parent", final=True)
    if res.reason == "ambiguous":
        raise SkillStop("ambiguous", f"{len(res.candidates)} elements match {description!r}: {describe(res.candidates)}"
                        "; name one exactly or ask the user", final=True)
    near = f"; nearby: {describe(res.candidates, 5)}" if res.candidates else ""
    raise SkillStop("not_found", f"nothing here matches {description!r}{near}", final=True)
