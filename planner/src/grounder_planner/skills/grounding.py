"""Grounding: a skill that changes something may only act on names and text the goal (or an earlier read) gave.

A small model fills arguments from its own guesses: it renames a look-alike file when the goal's file is missing,
or types a name it never read. Before an effectful skill runs, its identifying arguments are checked:

- ``GOAL_ONLY``: the item a destructive skill acts on (rename, move, a context-menu command) must be named in the
  goal itself: every word and number of it appears there.
- ``NAMES``: names the skill creates or targets (a new name, a file name in a path) must appear in the goal or in
  what an earlier skill read or the screen shows.
- ``TEXT``: typed text may paraphrase, but its proper names and codes (capitalised words, letter-digit mixes) must
  appear in the goal, an earlier read or the screen; plain words and numbers (sums, counts) are free.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

GOAL_ONLY = {"rename": ("item",), "move_item": ("item",), "context_menu_select": ("item",)}
NAMES = {"rename": ("new_name",), "create_new": ("name",), "copy_files": ("item",), "save_as": ("path",),
         "open_file": ("path",), "move_item": ("destination",)}
TEXT = {"type_into": ("text",), "replace_text": ("text", "find"), "append_text": ("text",)}
PATHS = {"path", "destination"}

TOKEN = re.compile(r"[A-Za-z0-9]+")
SENTENCE_START = re.compile(r"(?:^|[.!?\n])\W*$")
PROPER = re.compile(r"^(?:[A-Z][a-z]{3,}|(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9]{3,})$")


def squash(text: str) -> str:
    return "".join(TOKEN.findall(text.casefold()))


def last_part(path: str) -> str:
    return re.split(r"[\\/]", path.strip().rstrip("\\/"))[-1]


def missing(value: str, source: str, proper_only: bool = False) -> list[str]:
    """Tokens of ``value`` absent from ``source`` (squashed: case, spaces and punctuation ignored)."""
    out = []
    for m in TOKEN.finditer(value):
        tok = m.group(0)
        if proper_only and (not PROPER.match(tok) or SENTENCE_START.search(value[:m.start()])):
            continue  # a capital that only starts a sentence or line is no name
        if not proper_only and len(tok) < 2 and not tok.isdigit():
            continue
        low = tok.casefold()
        if low not in source and not (len(low) > 3 and low.endswith("s") and low[:-1] in source):
            out.append(tok)
    return out


def ungrounded(name: str, args: dict[str, Any], goal: str, seen: Iterable[str]) -> str:
    """Why ``name(args)`` acts on something nobody named ("" when every identifying argument is grounded)."""
    goal_s = squash(goal)
    seen_s = goal_s + "|" + squash(" ".join(s for s in seen if s))
    for key in GOAL_ONLY.get(name, ()):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            gone = missing(value, goal_s)
            if gone:
                return (f"ungrounded: the goal does not name {value!r} (no {', '.join(map(repr, gone[:3]))} in it); "
                        "act only on the item the goal names, or report_not_found if it does not exist")
    for key in NAMES.get(name, ()):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            part = last_part(value) if key in PATHS else value
            gone = missing(part, seen_s)
            if gone:
                return (f"ungrounded: {part!r} is not named in the goal or anything read so far "
                        f"(no {', '.join(map(repr, gone[:3]))}); use the exact name the goal gives")
    for key in TEXT.get(name, ()):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            gone = missing(value, seen_s, proper_only=True)
            if gone:
                return (f"ungrounded: {', '.join(map(repr, gone[:3]))} in the text appear nowhere in the goal or "
                        "anything read so far; type only names and codes the goal or a read gives")
    return ""
