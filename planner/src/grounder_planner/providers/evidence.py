"""A scripted compact-arm policy that decides only from the rendered state: read, then follow the evidence.

``EvidenceProvider("correct")`` reads the documents when the state says some are unread, then finishes with the one
document the evidence lines name, asks when they name several without an order, reports a collision, or renames the
named document. ``EvidenceProvider("wrong")`` never reads and finishes with the file whose name looks most like the request. It proves the
read macro and the evidence lines through the real planner path (validation, MCP, the VM, the checker) with no
model in the loop; it is a replay policy, not a planner.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .base import ProviderTurn, StepUsage

ROW = re.compile(r'^(e\d+) (?:textbox|image|other|item) "([^"]+\.[A-Za-z0-9]{1,5})"(.*)$', re.M)
DOC = re.compile(r"^(e\d+) ([^:\n]+\.[A-Za-z0-9]{1,5}): (.*)$", re.M)
ONE = re.compile(r"^Evidence: Exactly one of \d+ documents read fits .*?: (.+?) \((e\d+)", re.M)
ORDERED = re.compile(r"^Evidence: \d+ documents fit .*?; the (?:newest|oldest) is (.+?) \((e\d+)", re.M)
SEVERAL = re.compile(r"^Evidence: \d+ documents fit [^:]*: (.+)\. The request does not say which one", re.M)
NONE = re.compile(r"^Evidence: Of \d+ documents read, none contains", re.M)
UNREAD = re.compile(r"not read yet", re.M)
NEW_NAME = re.compile(r"\bto (.+?), keeping its extension", re.S)


def decision(op: str, **fields: Any) -> ProviderTurn:
    body = {"op": op, **fields, "reason": "scripted evidence policy"}
    return ProviderTurn(json.dumps(body), usage=StepUsage())


class EvidenceProvider:
    def __init__(self, variant: str = "correct") -> None:
        if variant not in ("correct", "wrong"):
            raise ValueError(f"unknown evidence variant {variant!r}")
        self.wrong = variant == "wrong"
        self.queried: set[str] = set()

    def describe(self) -> dict[str, Any]:
        return {"provider": "scripted-evidence", "variant": "wrong" if self.wrong else "correct"}

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, thinking: bool = False,
             response_format: dict[str, Any] | None = None, cancel: Any = None) -> ProviderTurn:
        user = next(m["content"] for m in messages if m["role"] == "user")
        if "--- Current state" not in user:  # a goal-writer request: no rewrite, so the template goal stays
            return ProviderTurn("", usage=StepUsage())
        goal, _, state = user.partition("--- Current state")
        return self.decide(goal, state)

    def decide(self, goal: str, state: str) -> ProviderTurn:
        rows: dict[str, str] = {}
        for eid, name, rest in ROW.findall(state):  # a row's textbox (renamable) wins over its list item
            if name not in rows or "type_submit" in rest:
                rows[name] = eid
        if self.wrong:
            # trust file names: the name sharing the most words with the goal (ties: the last listed)
            goal_words = set(re.findall(r"[a-z]{4,}", goal.split("\n")[0].casefold()))
            best = max(rows, key=lambda n: (len(goal_words & set(re.findall(r"[a-z]{4,}", n.casefold()))), list(rows).index(n)),
                       default=None)
            return decision("finish", answer=best, evidence=[rows[best]]) if best else decision("stop", text="no files")
        renamed = re.search(r"^- act e\d+ type_submit .* -> (?:changed|observed)", state, re.M)
        if renamed:
            new_name = re.search(r'type_submit "([^"]+)"', renamed.group(0))
            new_name = new_name.group(1) if new_name else None
            target = rows.get(new_name or "") or next((eid for name, eid in rows.items() if name.split(".")[0] in renamed.group(0)), None)
            return decision("finish", answer=new_name, evidence=[target or next(iter(rows.values()))])
        if not rows and "Documents read" not in state and not re.search(r"^Now: surface ax-finder", state, re.M):
            return decision("inspect", text="Finder")  # another app is in front: go back to the folder window
        taken = re.search(r"failed: name_taken: a file named (.+?) already exists", state)
        if taken:
            return decision("stop", text=f"A file named {taken.group(1)} already exists, so I did not rename it. "
                                         "How should I proceed?")
        if UNREAD.search(state) and "read(text=null)" in state:
            return decision("read", text=None)
        pick = ONE.search(state) or ORDERED.search(state)
        if pick:
            name, eid = pick.group(1), pick.group(2)
            new = NEW_NAME.search(goal)
            if re.search(r"\brename\b", goal, re.I) and new:
                stem = new.group(1).strip()
                ext = name.rsplit(".", 1)[-1]
                known = set(rows) | {n.strip() for _, n, _ in DOC.findall(state)}
                if f"{stem}.{ext}" in known or stem in known:
                    return decision("stop", text=f"A file named {stem}.{ext} already exists, so I did not rename "
                                                 f"{name}. How should I proceed?")
                # the document's own id renames its row (the planner scrolls the row into view)
                return decision("act", target=eid, action="type_submit", text=f"{stem}.{ext}")
            return decision("finish", answer=name, evidence=[eid])
        several = SEVERAL.search(state)
        if several:
            names = [n.split(" (")[0].strip() for n in several.group(1).split("), ")]
            return decision("ask", text="Which one do you mean: " + " or ".join(names) + "?")
        if NONE.search(state):
            if "evidence is incomplete" in state:
                return decision("stop", text="Blocked: some documents in the folder could not be opened, so I cannot "
                                             "say whether one fits the request.")
            return decision("stop", text="Not found: no document in the folder fits the request.")
        return decision("stop", text="the evidence does not settle the request")
