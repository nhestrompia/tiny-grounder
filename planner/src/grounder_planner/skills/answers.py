"""Answer coverage: a question that asks for several distinct parts ("the status and the date", "who and when") is
answered only when the answer covers each part. A part is covered when the answer names it ("Opening date: ...") or
holds the value of an evidence line labelled with it ("Opened | 2026-07-27"). A part that no labelled evidence lets us
check counts as uncovered: the finish is refused and ends blocked, never answered (a lost pass, not a false success).

Conservative on purpose: only a conjunction of attribute nouns or of question words splits a question into parts, so
"find the salt and pepper shaker" stays one request.
"""
from __future__ import annotations

import re
from typing import Iterable

# nouns that name an attribute of a record (what a question asks *about* an item), with the stems their labels use
RECORD_NOUNS = {
    "status": ("status", "state"), "date": ("date", "day"), "time": ("time", "hour"), "name": ("name",),
    "price": ("price", "cost"), "cost": ("cost", "price"), "total": ("total", "sum"), "count": ("count", "number"),
    "number": ("number", "no"), "email": ("email", "mail"), "phone": ("phone", "tel"), "address": ("address",),
    "owner": ("owner", "owned"), "assignee": ("assign",), "assignment": ("assign",), "author": ("author", "by"),
    "title": ("title",), "priority": ("priority",), "size": ("size",), "version": ("version",), "type": ("type", "kind"),
    "category": ("category",), "rating": ("rating", "stars"), "quantity": ("quantity", "qty"), "amount": ("amount",),
    "location": ("location", "where", "place"), "reason": ("reason", "why"), "deadline": ("deadline", "due"),
    "opening": ("open",), "creation": ("creat",), "carrier": ("carrier",), "id": ("id",), "description": ("descr",),
}
WH = {"who": ("who", "assign", "owner", "by", "name"), "when": ("when", "date", "time", "open", "creat", "due"),
      "where": ("where", "location", "place"), "how many": ("count", "number", "total")}
RETRIEVE = re.compile(r"\b(?:retrieve|get|give me|tell me|report|list|find|look up|what (?:is|are|was|were)|"
                      r"which (?:is|are))\b", re.I)


def _part_of(phrase: str) -> tuple[str, tuple[str, ...]] | None:
    words = re.findall(r"[a-z]+", phrase.casefold())
    for w in reversed(words):  # the head noun ends the phrase ("opening date" -> date, with "opening" kept)
        if w in RECORD_NOUNS:
            stems = tuple(dict.fromkeys(s for x in words if x in RECORD_NOUNS for s in RECORD_NOUNS[x]))
            return " ".join(x for x in words if x in RECORD_NOUNS), stems
    return None


def asked_parts(question: str) -> list[tuple[str, tuple[str, ...]]]:
    """The distinct parts a question asks for, each with the label stems that would show it; [] or one part when the
    question is a single request."""
    q = " ".join(question.split())
    wh = re.search(r"\b(who|when|where|how many)\s+and\s+(who|when|where|how many)\b", q, re.I)
    if wh:
        return [(w.casefold(), WH[w.casefold()]) for w in (wh.group(1), wh.group(2))]
    m = RETRIEVE.search(q)
    if not m:
        return []
    tail = re.split(r"\b(?:for|of|from|on|in|at|about)\b", q[m.end():], maxsplit=1)[0]
    pieces = [p for p in re.split(r",\s*|\s+and\s+|\s*&\s*", tail) if p.strip()]
    if len(pieces) < 2:
        return []
    parts = [_part_of(p) for p in pieces]
    if any(p is None for p in parts):  # a piece that names no attribute: not a list of asked parts
        return []
    seen: dict[str, tuple[str, ...]] = {}
    for name, stems in parts:  # type: ignore[misc]
        seen.setdefault(name, stems)
    return list(seen.items()) if len(seen) >= 2 else []


LABELLED = re.compile(r"^\s*([A-Za-z][\w /-]{0,40}?)\s*(?:\|\s*|:\s+)(.+?)\s*$")


def _labelled_values(evidence: Iterable[str]) -> list[tuple[str, str]]:
    out = []
    for text in evidence:
        for line in str(text).splitlines():
            line = re.sub(r"\s*\(in [^)]*\)\s*$", "", line.strip().strip('"'))
            m = LABELLED.match(line)
            if m:
                label, value = m.group(1).casefold(), m.group(2).split("|")[-1].strip()
                if value:
                    out.append((label, value))
    return out


def _hit(stems: tuple[str, ...], text: str) -> bool:
    words = re.findall(r"[a-z]+", text.casefold())
    return any((w == s) if len(s) <= 2 else (w.startswith(s) or (len(s) >= 4 and w.startswith(s[:4])))
               for s in stems for w in words)


def uncovered(parts: list[tuple[str, tuple[str, ...]]], answer: str, evidence: Iterable[str]) -> list[str]:
    """The asked parts the answer does not cover (by name, or by the value of an evidence line labelled with it)."""
    values = _labelled_values(evidence)
    low = answer.casefold()
    missing = []
    for name, stems in parts:
        if _hit(stems, answer):
            continue
        if any(_hit(stems, label) and value.casefold() in low for label, value in values):
            continue
        missing.append(name)
    return missing
