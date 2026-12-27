"""read_rows: read a listed collection's rows (files, orders, tickets), optionally filtered and counted."""
from __future__ import annotations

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


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    handle = collection_name(ctx, a.get("collection"))
    if not handle:
        ctx.fail("not_found", "no collection is listed here; open the list first", final=True)
    args: dict[str, Any] = {"collection": handle, "scope": "traverse"}
    receipt = await ctx.run("read_rows", args, stop_on_error=False)
    if not receipt.ok:
        receipt = await ctx.run("read_rows", {"collection": handle})
    data = data_of(receipt)
    rows = row_texts(data)
    needle = a.get("match") or ""
    if needle:
        rows = [r for r in rows if matches(r, needle, a.get("mode") or "contains")]
    complete = (data.get("coverage") or {}).get("complete")
    ctx.data.update(count=len(rows), rows=rows, complete=complete)
    head = f"{len(rows)} row(s)" + (f" matching {needle!r} ({a.get('mode') or 'contains'})" if needle else "")
    head += "" if complete is not False else " (coverage incomplete: more rows may exist)"
    text = head + ("\n" + "\n".join(rows) if rows else "")
    ctx.read(text[:EVIDENCE_CHARS * 2])
    ctx.data["text"] = text[:EVIDENCE_CHARS]


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    return None, ctx.data.get("text", "")


SKILL = Skill(
    "read_rows", "Read the rows of a listed collection (files, orders, tickets); match/mode filter them and the "
    "result gives the count.",
    {"collection": arg("collection name as listed; omit for the main list"), "match": arg("text a row must have"),
     "mode": arg("how match applies to a cell", enum=list(MODES))},
    (), (Attempt("read", run),), check, platforms=ALL, kind="read")
