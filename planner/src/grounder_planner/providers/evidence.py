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
# the web path (a goal that names a page by URL, then a note about what it said)
URL = re.compile(r"https?://[^\s\"')]+")
NOW = re.compile(r"^Now: surface (\S+)", re.M)
NAMED = re.compile(r'^(e\d+) \w+ "([^"]*)"', re.M)
WEB_ROW = re.compile(r"^(e\d+) row: invoice=([A-Z]+-\d+), issued=\d{4}-(\d\d)-\d\d, description=([^,\n]*)", re.M)
TOTAL_ROW = re.compile(r"^(e\d+) row: Total \| (\$[0-9][0-9,]*\.\d{2})", re.M)
EARLIER = re.compile(r"([A-Z]{2,4}-\d{4,})[^\n$]{0,80}?(\$[0-9][0-9,]*\.\d{2})")
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]


def decision(op: str, **fields: Any) -> ProviderTurn:
    body = {"op": op, **fields, "reason": "scripted evidence policy"}
    return ProviderTurn(json.dumps(body), usage=StepUsage())


class EvidenceProvider:
    def __init__(self, variant: str = "correct") -> None:
        if variant not in ("correct", "wrong"):
            raise ValueError(f"unknown evidence variant {variant!r}")
        self.wrong = variant == "wrong"
        self.queried: set[str] = set()
        self.portal: dict[str, str] = {}  # what the web path found: number, row and total fact ids, total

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
        first = goal.strip().splitlines()[0] if goal.strip() else ""
        if not self.wrong and (URL.search(first) or (self.portal or "portal" in goal.casefold() and EARLIER.search(goal))
                                and re.search(r"\bnote\b", first, re.I)):
            return self.web(goal, first, state)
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

    def web(self, goal: str, first: str, state: str) -> ProviderTurn:
        """Find the month's invoice on a portal page by page and answer from its detail page; then write what it
        said into the open note and save it. Every step decides from the rendered state alone."""
        now = (NOW.search(state) or [None, ""])[1]
        named = {name: eid for eid, name in NAMED.findall(state)}
        if not URL.search(first):  # the note turn
            if not self.portal:
                earlier = EARLIER.search(goal)
                self.portal = {"number": earlier.group(1), "total": earlier.group(2)} if earlier else {}
            text = f"{self.portal['number']} {self.portal['total']}"
            if not now.startswith("ax-textedit"):
                return decision("inspect", text="TextEdit")
            box = re.search(r"^(e\d+) textbox", state, re.M)
            if box is None:
                return decision("stop", text="the note has no text area")
            if re.search(r"^- act e\d+ type .*-> (?:changed|observed)", state, re.M) is None:
                return decision("act", target=box.group(1), action="type", text=text)
            if re.search(r"^- act key \"?CMD\+S", state, re.M) is None:
                return decision("act", target=None, action="key", text="CMD+S")
            return decision("finish", answer=text, evidence=[box.group(1)])
        url = URL.search(first).group(0).rstrip(".,")  # type: ignore[union-attr]
        origin = re.match(r"https?://[^/]+", url).group(0)  # type: ignore[union-attr]
        if not now.startswith("web-"):
            return decision("inspect", text=url)
        total = TOTAL_ROW.search(state)
        title = re.search(r'^Now: surface \S+ r\d+, title "([^"]*)"', state, re.M)
        number = self.portal.get("number")
        if total and number and title and number in title.group(1):
            self.portal["total"] = total.group(2)
            return decision("finish", answer=f"Invoice {number}, total including tax {total.group(2)}",
                            evidence=[self.portal["row"], total.group(1)])
        month = next((i + 1 for i, m in enumerate(MONTHS) if re.search(rf"\b{m}\b", first, re.I)), None)
        rows = WEB_ROW.findall(state)
        hit = next((r for r in rows if month and int(r[2]) == month and re.search(r"host|vps|server", r[3], re.I)), None)
        if hit:
            self.portal.update(number=hit[1], row=hit[0])
            view = named.get(f"View invoice {hit[1]}")
            if view:
                return decision("act", target=view, action="click")
            # its row's link: the portal keys each row by its detail page's path
            return decision("inspect", text=f"{origin}/billing/invoices/{hit[1]}")
        if rows:
            return decision("stop", text="Not found: no invoice on the portal is that month's hosting invoice.")
        if now.startswith("web-") and re.search(r"^- act e\d+ click -> changed", state, re.M):
            handle = re.search(r'(C\d+) "Invoices', state)
            return decision("query", query={"collection": handle.group(1) if handle else "C1", "scope": "traverse"})
        invoices = [eid for eid, name in NAMED.findall(state) if name == "Invoices"]
        if invoices:
            return decision("act", target=invoices[-1], action="click")
        return decision("stop", text="the portal shows no invoices link")
