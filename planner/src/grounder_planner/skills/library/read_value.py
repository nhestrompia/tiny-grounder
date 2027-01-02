"""read_value: read what a document, field or page section says, as evidence for an answer."""
from __future__ import annotations

import re

import json
from typing import Any

from ...procedures.macros import elem_label, elements_of, norm_label
from ..base import ALL, EVIDENCE_CHARS, Attempt, Skill, SkillContext, SkillStop, arg
from ..common import bring_document, data_of, document_name, editor, lines_of, read_text, select_tab, window_title


FILE_NAME = re.compile(r"^[\w .-]+\.[A-Za-z0-9]{1,5}$")


def match_lines(receipt: Any, query: str, cap: int = 12) -> list[str]:
    """find matches as text lines: the label, its value or cells, and where it sits."""
    out: list[str] = []
    data = data_of(receipt)
    plain = [m for m in data.get("matches") or [] if isinstance(m, dict) and not m.get("ref")
             and isinstance(m.get("text"), str) and m["text"]]  # page text: a match with no control behind it
    for e in elements_of(receipt) + plain:
        label = elem_label(e)
        bits = [label]
        if isinstance(e.get("value"), str) and e["value"] and norm_label(e["value"]) != norm_label(label):
            bits.append(f"= {e['value']}")
        cells = e.get("cells")
        if isinstance(cells, list):
            bits.append(" | ".join(str(c.get("text", c)) if isinstance(c, dict) else str(c) for c in cells))
        elif isinstance(cells, dict):
            bits.append(" | ".join(f"{k}: {v.get('text', v) if isinstance(v, dict) else v}" for k, v in cells.items()))
        if e.get("parent"):
            bits.append(f"(in {e['parent']})")
        line = " ".join(b for b in bits if b)
        if line and line not in out:
            out.append(line)
        if len(out) >= cap:
            break
    return out


def page_text(receipt: Any, cap: int = EVIDENCE_CHARS) -> str:
    """The readable text of a snapshot: element labels and values, rows and text lines, in order."""
    data = data_of(receipt)
    parts: list[str] = []
    for line in data.get("lines") or []:
        parts.append(str(line))
    for e in elements_of(receipt):
        label = elem_label(e)
        value = e.get("value") if isinstance(e.get("value"), str) else ""
        text = f"{label}: {value}" if value and norm_label(value) != norm_label(label) else label
        if text and text not in parts:
            parts.append(text)
    for key in ("text", "content", "markdown"):
        if isinstance(data.get(key), str):
            parts.insert(0, data[key])
    if not parts:  # a page with nothing but its heading: the title (and where it is) is what it says
        surf = data.get("surface") if isinstance(data.get("surface"), dict) else {}
        parts = [str(v) for v in (surf.get("title"), surf.get("url")) if v]
    out = "\n".join(parts)
    return out[:cap]


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    query, target = a.get("query"), a.get("target")
    if query and not ctx.web and FILE_NAME.match(query.strip()):
        # a file's name as the query finds only its tab and title: the reader wants the document itself
        target, query = target or query, None
    if target and not ctx.web and document_name(target) and await bring_document(ctx, target):
        # the target names an open document: read in its window or tab, not the one in front
        ctx.memo["tab"], target = document_name(target), None
    if query:
        receipt = await ctx.run("find", {"text": query, "k": 12}, stop_on_error=False)
        found = match_lines(receipt, query) if receipt.ok else []
        if found:
            text = "\n".join(found)
            ctx.read(text)
            ctx.data["text"] = text
            return
    if not ctx.web:  # web pages have no editors: their text comes from find and the snapshot
        el = None
        if target:
            try:
                el = await editor(ctx, target)
            except SkillStop:
                # a document's name rather than a field's: bring its tab forward and read its editor
                if not await select_tab(ctx, target):
                    raise
                ctx.memo["tab"] = target
        if el is None and (not target or ctx.memo.get("tab")):
            el = await editor(ctx, None)
        if el is not None:
            text = await read_text(ctx, el)
            if text:
                ctx.data["editor"] = True
                ctx.data["text"] = (f"[{ctx.memo['tab']}]\n" if ctx.memo.get("tab") else "") + text[:EVIDENCE_CHARS]
                if query:
                    hits = [line for line in lines_of(text) if norm_label(query) in norm_label(line)]
                    if hits:
                        ctx.data["text"] = "\n".join(hits[:12])
                return
    snap = await ctx.run("snapshot", {}, stop_on_error=False)
    text = page_text(snap) if snap.ok else ""
    if query:
        hits = [line for line in text.splitlines() if norm_label(query) in norm_label(line)]
        text = "\n".join(hits[:12]) or text
    if not text:
        ctx.fail("empty", "nothing readable here")
    title = window_title(snap)
    ctx.read(text)
    ctx.data["text"] = (f"[{title}]\n" if title else "") + text


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    text = ctx.data.get("text", "")
    return None, json.dumps(text[:EVIDENCE_CHARS], ensure_ascii=False)


SKILL = Skill(
    "read_value", "Read text to answer from: the open document, a named field, or the lines on screen that mention "
    "query. The text comes back as evidence.",
    {"query": arg("words to look for (a label, key or heading)"), "target": arg("a field or editor's label")},
    (), (Attempt("read", run),), check, platforms=ALL, kind="read")
