"""read_rows: read a listed collection's rows (files, orders, tickets), optionally filtered and counted."""
from __future__ import annotations

import re

import json
from typing import Any

from ..base import ALL, EVIDENCE_CHARS, Attempt, Skill, SkillContext, arg
from ..common import data_of

MODES = ("contains", "equals", "starts_with", "ends_with")


def collection_name(ctx: SkillContext, given: str | None) -> str:
    cols = dict(getattr(ctx.state, "collections", {}) or {}) if ctx.state is not None else {}
    if given:
        for handle, c in cols.items():
            if given.casefold() in (handle.casefold(), str(c.get("name", "")).casefold()):
                return handle
        return given
    if not cols:
        return ""
    # the biggest collection on the current surface: the main list, not the sidebar
    here = [h for h, c in cols.items() if c.get("surface") in ("", getattr(ctx.state, "surface", ""))] or list(cols)
    return max(here, key=lambda h: (str(cols[h].get("name", "")).casefold() not in ("sidebar", "navigation pane"),
                                     cols[h].get("total") or cols[h].get("seen") or 0))


def row_texts(data: dict[str, Any]) -> list[str]:
    rows = data.get("rows") or []
    headers = [str(h) for h in data.get("headers") or []]
    out = []
    for row in rows:
        if isinstance(row, list):
            cells = [str(c) for c in row]
            out.append(" | ".join(f"{h}: {c}" if h else c for h, c in zip(headers or [""] * len(cells), cells)))
        elif isinstance(row, dict):
            cells = row.get("cells", row)
            if isinstance(cells, dict):
                out.append(" | ".join(f"{k}: {v.get('text', v) if isinstance(v, dict) else v}" for k, v in cells.items()))
            else:
                out.append(json.dumps(cells, ensure_ascii=False))
        else:
            out.append(str(row))
    return out


def linked_rows(data: dict[str, Any]) -> list[str] | None:
    """With a linked scan, the rows whose own page mentioned the text, each with what that page said; else None."""
    links = data.get("linked")
    if not isinstance(links, list):
        return None
    out = []
    for text, hit in zip(row_texts(data), links):
        said = [str(m) for m in (hit.get("matches") or [])] if isinstance(hit, dict) else []
        if said:
            out.append(text + " | linked page: " + " / ".join(said)[:200])
    return out


def matches(text: str, needle: str, mode: str) -> bool:
    cells = [c.split(": ", 1)[-1].strip().casefold() for c in text.split(" | ")]
    n = needle.casefold()
    if mode == "equals":
        return any(c == n for c in cells)
    if mode == "starts_with":
        return any(c.startswith(n) for c in cells)
    if mode == "ends_with":
        return any(c.endswith(n) for c in cells)
    return n in text.casefold()


def literal(needle: str) -> str:
    """A pattern a model wrote for a plain text (".*\\.csv$", "*.csv", "^Open") is that text (".csv", "Open")."""
    if not re.search(r"[*$^\\]", needle):
        return needle
    out = re.sub(r"^\^?(?:\.\*|\*)?", "", needle.strip())
    out = re.sub(r"(?:\.\*|\*)?\$?$", "", out)
    return out.replace("\\.", ".").replace("\\", "")


def pattern_mode(raw: str, given: str, goal: str) -> str:
    """The match mode a pattern or the goal implies: an anchored or glob pattern (".*\\.csv$", "*.csv", "^Open")
    keeps its anchor, and "contains" for a text the goal says names "end in" / "start with" takes that end."""
    text = literal(raw)
    if raw.strip().endswith("$") or re.match(r"^\s*(?:\.\*|\*)", raw) and not re.search(r"(?:\.\*|\*)\s*$", raw):
        return "ends_with"
    if raw.strip().startswith("^") or re.search(r"(?:\.\*|\*)\s*$", raw) and not re.match(r"^\s*(?:\.\*|\*)", raw):
        return "starts_with"
    if given == "contains" and text:
        t = re.escape(text.strip())
        if re.search(r"\b(?:end|ends|ending)\s+(?:in|with)\s+[\"'\u201c]?" + t + r"(?![\w.])", goal, re.I):
            return "ends_with"
        if re.search(r"\b(?:start|starts|starting|begin|begins|beginning)\s+with\s+[\"'\u201c]?" + t + r"(?![\w.])", goal, re.I):
            return "starts_with"
    return given


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    handle = collection_name(ctx, a.get("collection"))
    if not handle:
        ctx.fail("not_found", "no collection is listed here; open the list first", final=True)
    args: dict[str, Any] = {"collection": handle, "scope": "traverse"}
    linked = a.get("linked") if ctx.web else None
    if linked:
        args["linked"] = linked
    receipt = await ctx.run("read_rows", args, stop_on_error=False)
    if not receipt.ok:
        receipt = await ctx.run("read_rows", {"collection": handle})
    data = data_of(receipt)
    rows = row_texts(data)
    total = len(rows)
    if linked:
        rows = linked_rows(data) or []
    given = a.get("mode") or "contains"
    raw = [n for n in (a.get("match"), a.get("and_match")) if n and literal(n)]
    modes = {literal(n): pattern_mode(n, given, ctx.goal) for n in raw}
    needles = list(modes)
    mode = modes[needles[0]] if needles else given
    for needle in needles:
        mode = modes[needle]
        kept = [r for r in rows if matches(r, needle, mode)]
        if not kept and rows and ctx.web and not linked and data.get("link_hint"):
            # the text is in no cell, but each row links to its own page: look for it there
            linked = needle
            again = await ctx.run("read_rows", {**args, "linked": needle}, stop_on_error=False)
            if again.ok:
                data = data_of(again)
                done = needles[:needles.index(needle)]  # the filters already applied, re-applied to the new rows
                kept = [r for r in linked_rows(data) or [] if all(matches(r, n, modes[n]) for n in done)]
                ctx.notes.append(f"{needle!r} is in no row's cells; checked each row's linked page for it")
        rows = kept
    coverage = data.get("coverage") or {}
    complete = coverage.get("complete")
    ctx.data.update(count=len(rows), rows=rows, complete=complete)
    head = f"{len(rows)} row(s)" + (f" whose linked page mentions {linked!r}" if linked else "")
    if needles:
        head += " matching " + " and ".join(f"{n!r} ({modes[n]})" for n in needles)
        head += f", out of {total} row(s)"
    if complete is False:
        head += " (coverage incomplete: more rows may exist)"
    elif complete:
        pages = coverage.get("pages")
        head += " (complete: every row of the list was read" + (f", all {pages} pages" if pages and pages > 1 else "") + ")"
    text = head + ("\n" + "\n".join(rows) if rows else "")
    ctx.read(text[:EVIDENCE_CHARS * 2])
    ctx.data["text"] = text[:EVIDENCE_CHARS]


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    return None, ctx.data.get("text", "")


SKILL = Skill(
    "read_rows", "Read the rows of a listed collection (files, orders, tickets); match/mode filter them and the "
    "result gives the count.",
    {"collection": arg("collection name as listed; omit for the main list"), "match": arg("text a row must have"),
     "and_match": arg("a second text the same row must also have"),
     "linked": arg("web: text each row's linked page (its detail page) must mention"),
     "mode": arg("how match applies to a cell", enum=list(MODES))},
    (), (Attempt("read", run),), check, platforms=ALL, kind="read")
