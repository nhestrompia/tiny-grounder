"""The compact arm's safety guards, restated for skills.

- ``overwrites_document``: a whole-content write over a multi-line document the goal does not ask to replace as a
  whole is refused (a gate run once typed a single word over a six-line file, saved it and claimed success).
- ``wrong_document``: on Windows, a write into an open document other than the one file the goal writes into is
  refused (a gate run once wrote into the tab it had just read).
- ``goal_ambiguous``: a click on a control whose label adds words the goal never says, while another control of
  the same role carries every goal word it matched, is refused as ambiguous (the model picked one of several items
  that fit the request).
- decoys: skills never pick between look-alike elements or windows; ranker.py and common.switch_to refuse an
  ambiguous description instead, so a decoy file or window is never touched by a guess.
"""
from __future__ import annotations

import re
from typing import Any

from ..decisions import WHOLE_TEXT, write_target
from ..state import goal_core
from .base import SkillContext, SkillStop
from .common import current_title, lines_of

TITLE_FILE = re.compile(r"([\w.-]+\.[A-Za-z]{2,4})(?:\s+-\s+\w|\s*$|\s+[—–-])")


def wants_whole_text(goal: str) -> bool:
    return bool(WHOLE_TEXT.search(goal_core(goal))) or bool(re.search(r"\b(?:blank|empty)\s+(?:content|document|note)\b",
                                                                     goal_core(goal), re.I))


def check_overwrite(ctx: SkillContext, old: str | None, new: str) -> None:
    """Refuse replacing a multi-line document by fewer lines unless the goal asks for the whole text."""
    if old is None:
        return
    old_lines = [line for line in lines_of(old) if line.strip()]
    new_lines = [line for line in lines_of(new) if line.strip()]
    if len(old_lines) >= 2 and len(new_lines) < len(old_lines) and not wants_whole_text(ctx.goal):
        raise SkillStop("overwrites_document", f"the document has {len(old_lines)} lines; writing {new[:40]!r} over "
                        "all of it would delete them. To change words in it give find (the exact old text) or "
                        "every=true", final=True)


def wrong_document(ctx: SkillContext, args: dict[str, Any]) -> str:
    """Precondition for text writes on Windows: the front document must be the file the goal writes into."""
    if not ctx.on_windows:
        return ""
    written = write_target(ctx.goal)
    shown = TITLE_FILE.search(current_title(ctx))
    if written and shown and shown.group(1).casefold().lstrip("*") != written.casefold():
        return (f"wrong_document: the front document is {shown.group(1)}, but the goal writes into {written}; "
                f"switch to it first (open_app with window {written!r})")
    return ""


WORD = re.compile(r"[a-z0-9]+")
FILLER = {"the", "and", "for", "with", "from", "into", "this", "that", "your", "you", "please", "task"}


def words(text: str) -> set[str]:
    return {w for w in WORD.findall(text.casefold()) if len(w) >= 3 and w not in FILLER}


NAME = re.compile(r"(?<![.!?:]\s)(?<!^)\b([A-Z][a-z]{2,}|\d{3,})\b")


def names_in(goal: str) -> set[str]:
    """Proper names and numbers in the goal: capitalised words not starting a sentence, and 3+ digit numbers."""
    return {m.casefold() for line in goal_core(goal).splitlines() for m in NAME.findall(line.strip())} - FILLER


def goal_ambiguous(ctx: SkillContext, el: dict[str, Any]) -> None:
    """Refuse a control picked among look-alikes: its label adds qualifiers the goal lacks and another control of
    the same role has every goal word the picked one matched."""
    label = str(el.get("label") or el.get("name") or el.get("text") or "")
    goal = words(ctx.goal)
    mine = words(label)
    shared, extra = mine & goal, mine - goal
    if not extra or ctx.state is None or not (len(shared) >= 2 or shared and shared <= names_in(ctx.goal)):
        return  # one shared word counts only when it is a name or a number ("Amara", not "order")
    role = str(el.get("role") or "")
    others = sorted({e.name for e in getattr(ctx.state, "elements", {}).values()
                     if e.name and e.name != label and (not role or e.role == role) and shared <= words(e.name)
                     and (not e.surface or e.surface == getattr(ctx.state, "surface", ""))})
    if others:
        names = "; ".join(repr(n) for n in [label, *others][:5])
        raise SkillStop("ambiguous", f"the goal fits several controls ({names}); ask_user which one", final=True)
