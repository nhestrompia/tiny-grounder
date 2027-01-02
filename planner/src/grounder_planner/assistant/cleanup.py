"""Transcript cleanup for spoken requests: fillers out, self-corrections applied, politeness trimmed.

    "um can you open Safari, actually Notes please" -> "open Notes"
    "turn the volume up to uh like 30 percent" -> "turn the volume up to 30 percent"

Rules only, no model. They are about how people talk, never about particular apps or tasks.
"""
from __future__ import annotations

import re

FILLERS = re.compile(
    r"\b(?:um+|uh+|erm+|er|hmm+|ah+|uhm+|mm+|you know|kind of|sort of|basically|literally)\b[,.]?\s*",
    re.I)
# "like" is a filler before a number or an article ("like 20 percent", "like the blue one"), not as a verb
LIKE = re.compile(r"\blike,?\s+(?=(?:\d|a\b|an\b|the\b|maybe\b|around\b|about\b))", re.I)
LEADING = re.compile(
    r"^(?:(?:hey|ok(?:ay)?|so|well|alright|right|please|yo)[,.!]?\s+)*"
    r"(?:(?:can|could|would|will) you(?: please)?|please|i(?:'d| would) like (?:you )?to|i want (?:you )?to|"
    r"i need (?:you )?to|help me|let's|lets|go ahead and)?\s*",
    re.I)
TRAILING = re.compile(r"[\s,]*(?:please|for me|thanks|thank you|right now|now)?[\s?.!]*$", re.I)
# "X, actually Y" / "X, no, Y" / "X, I mean Y" / "X, sorry, Y" / "X, wait, Y": Y replaces the last item of X's kind
CORRECTION = re.compile(
    r"(?P<before>.+?)[,.]?\s+(?:no,?\s+)?(?:actually|i mean|sorry|wait|no wait|scratch that|or rather|rather|make (?:it|that))[,.]?\s+"
    r"(?:no,?\s+)?(?P<after>.+)$", re.I)
NO_CORRECTION = re.compile(r"(?P<before>.+?),\s+no,?\s+(?P<after>.+)$", re.I)
# repeated number words are values, not stutters: "twenty twenty five" is 2025, "four four" an extension
NUMBER_WORD = re.compile(
    r"^(?:\d+|zero|oh|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
    r"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand)$",
    re.I)
STUTTER = re.compile(r"\b(\w+)\s+\1\b", re.I)
VERB = re.compile(r"^(open|launch|start|play|search|go|turn|set|show|find|look|check|close|add|create|make|type|"
                  r"write|read|tell|what|how|switch|change|put|take|move|copy|rename|delete|save|find)\b", re.I)


def _apply_correction(before: str, after: str) -> str:
    """The correction replaces the matching tail of ``before``: a whole clause when it starts with a verb,
    otherwise the last word group of the same length (``open Safari, actually Notes`` -> ``open Notes``)."""
    after = TRAILING.sub("", after).strip(" ,.")
    if VERB.match(after):
        # a whole new request replaces the last clause ("search for cats, actually play some jazz")
        head = re.split(r"\s+(?:and|then)\s+", before)
        return " and ".join(head[:-1] + [after]) if len(head) > 1 else after
    words = before.split()
    n = len(after.split())
    # replace a trailing preposition phrase as a whole ("in Paris, actually in London")
    m = re.match(r"^(in|to|on|at|for|from|into|by)\s", after, re.I)
    if m:
        idx = max((i for i, w in enumerate(words) if w.lower() == m.group(1).lower()), default=-1)
        if idx >= 0:
            return " ".join(words[:idx] + [after])
    if len(words) > n:
        return " ".join(words[:-n] + [after])
    return after


def clean(text: str) -> str:
    """The request a planner should act on."""
    s = " ".join((text or "").split())
    s = FILLERS.sub("", s)
    s = LIKE.sub("", s)
    s = STUTTER.sub(lambda m: m.group(0) if NUMBER_WORD.match(m.group(1)) else m.group(1), s)  # "open open notes"
    for _ in range(3):  # several corrections in a row
        m = CORRECTION.match(s) or NO_CORRECTION.match(s)
        if not m:
            break
        s = _apply_correction(m.group("before"), m.group("after"))
    s = LEADING.sub("", s, count=1)
    s = TRAILING.sub("", s)
    s = re.sub(r"\s+([,.?!])", r"\1", s).strip(" ,")
    if s[:1].isupper() and not s[:2].isupper() and VERB.match(s):
        s = s[:1].lower() + s[1:]  # "Open notes" -> "open notes"; names keep their case
    return s
