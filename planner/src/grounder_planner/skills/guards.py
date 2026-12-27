"""The compact arm's safety guards, restated for skills.

- ``overwrites_document``: a whole-content write over a multi-line document the goal does not ask to replace as a
  whole is refused (a gate run once typed a single word over a six-line file, saved it and claimed success).
- ``wrong_document``: on Windows, a write into an open document other than the one file the goal writes into is
  refused (a gate run once wrote into the tab it had just read).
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
