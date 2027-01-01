"""After cleanup, before the agent acts: is the heard site or app name one the user could have said, and is the
recognizer sure of the words an effectful step hangs on?

    check_heard(request, names, words) -> Checked(request, ask, fixes)

1. **Known names.** A site or app name in site position ("... on yelled", "hop over to craig's list", "go to the
   louvmuseum website", "take me over to github") is scored against the named sites (``steps.SITES``) and the
   screen's names, over joined and split forms and their sound ("craig's list" = "craigslist", "red it" ~
   "reddit"). A clear, unique match replaces the heard words. A close match that isn't clear becomes a question
   ("Did you mean Yelp?"). An exact known name passes as is.
2. **Unsure key words** (TinyASR's n-best agreement per word, ``words``): for an effectful step (a setting's value, a
   site to open, a message to send), a key word the beam disagrees on (below ``LOW_CONFIDENCE``) becomes a confirm
   question instead of a guess. Backends without confidences pass no ``words``, so this part is skipped.

``ask`` is what grounder-voice says instead of acting ("" = act on ``request``). A site that no check can place is
left to the compiler, which never opens a guessed domain (``split.web_steps``): it searches for the name.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from .checks import split_reading
from .steps import SITES, app_name

REPLACE_AT = 0.85  # a match this close, with MARGIN over the next one, replaces the heard words
MARGIN = 0.15
ASK_AT = 0.55  # a closer match than this, not clear enough to replace: ask
LOW_CONFIDENCE = 0.7  # n-best agreement below this on a key word: confirm first

# where a site name stands: "X on <site>", "<verb> to <site>", "<site> website"
_PREP = r"(?:on|at|from|via|over at)"
_GO = r"(?:(?:go|hop|head|jump|get)(?: on| over| back)? to|take me(?: over| back)? to|navigate to|visit|pull up|bring up|open(?: up)?|load)"
_SUFFIX = r"(?:website|web site|site|homepage|home page|dot com|\.com)"
# spans that name a place on the computer, never a site
_LOCAL = re.compile(r"(?i)\b(?:folder|file|files|desktop|documents|downloads|trash|bin|screen|drive|disk|settings|"
                    r"preferences|window|tab|tabs|app|menu|dock|taskbar|clipboard|pc|computer|mac|laptop|phone|map)\b$")
# "this pc", "a map", "my screen": a thing, not a site's name
_OWNED = re.compile(r"(?i)^(?:this|that|my|your|our|a|an|some|it|me)\b")
_NUMBER_WORD = re.compile(r"(?i)^(?:\d+%?|zero|one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|forty|"
                          r"fifty|sixty|seventy|eighty|ninety|hundred|percent|half|max|maximum|min|minimum|full)$")
_SET = re.compile(r"(?i)\b(?:set|turn|put|change|make|bring|drop|raise|lower|move|dim|crank|pump)\b.*\b(?:volume|sound|"
                  r"brightness|level|speakers?|audio|screen)\b|\b(?:volume|brightness)\b")
_SEND = re.compile(r"(?i)^(?:please\s+)?(?:send|text|message|email|e-mail|tell|reply|write to)\b")
_SAID = re.compile(r"(?i)\b(?:saying|that says|that|to say|with the message|:)\s+(?P<m>.+)$")


@dataclass
class Checked:
    request: str
    ask: str = ""
    offer: str = ""  # with ``ask``: the request a "yes" runs (the suggested name or value in place of the heard one)
    fixes: list[tuple[str, str]] = field(default_factory=list)  # (heard words, the name they were replaced by)
    unsure: list[tuple[str, float]] = field(default_factory=list)  # key words the beam disagreed on
    heard: str = ""  # with ``ask``: the heard words the question is about ("No, Reddit" puts the reply in their place)


def _joined(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def score(span: str, name: str) -> float:
    """0..1: the heard words against a name, joined ("craig's list" = "craigslist") and by sound."""
    from ..speech.resolve import _sim, phonetic

    a, b = _joined(span), _joined(name)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a.isdigit() or b.isdigit():
        return 0.0
    return 0.6 * _sim(a, b) + 0.4 * _sim(phonetic(a), phonetic(b))


def _display(name: str) -> str:
    return name if any(c.isupper() for c in name) or "." in name else " ".join(w.capitalize() for w in name.split())


def site_spans(request: str) -> list[tuple[int, int]]:
    """Character spans of the words that stand where a site name goes (at most three words)."""
    return [(a, b) for a, b, _ in _spans(request)]


def _spans(request: str) -> list[tuple[int, int, str]]:
    """(start, end, role): role "site" when the words can only be a site ("on X", "go to X", "X website"), "name"
    after a verb that also opens apps and files ("open X", "pull up X")."""
    t = request.casefold()
    out = []
    pats = [
        rf"\b{_PREP}\s+(?:the\s+)?(?P<s>[\w'&.-]+(?:\s+[\w'&.-]+){{0,2}}?)(?P<x>\s+{_SUFFIX})?[.!?]*$",
        rf"^(?:(?:please|can you|could you)\s+)*(?P<v>{_GO})\s+(?:the\s+)?(?P<s>[\w'&.-]+(?:\s+[\w'&.-]+){{0,2}}?)(?P<x>\s+{_SUFFIX})?[.!?]*$",
        rf"\b(?:the\s+)?(?P<s>[\w'&.-]+(?:\s+[\w'&.-]+){{0,1}})(?P<x>\s+{_SUFFIX})\b",
    ]
    for p in pats:
        m = re.search(p, t)
        if m and m.group("s"):
            verb = (m.groupdict().get("v") or "").strip()
            generic = bool(re.match(r"(?:open|pull up|bring up|load)\b", verb)) and not m.group("x")
            out.append((*m.span("s"), "name" if generic else "site"))
    return out


_FILE = re.compile(r"(?i)\.[a-z0-9]{1,5}$|\s+dot\s+[a-z0-9]{1,5}$")


def _is_file(span: str, names: list[str]) -> bool:
    """A file, not a site: it has an extension ("budget report.docx", "notes dot txt") or is a screen file's name."""
    if _FILE.search(span.strip(" .,!?")):
        return True
    j = _joined(span)
    return any(_FILE.search(n) and (_joined(n) == j or _joined(re.sub(r"\.[A-Za-z0-9]{1,5}$", "", n)) == j) for n in names)


def _candidates(names: Iterable[str]) -> dict[str, str]:
    """Joined form -> display name, for every named site and the screen's names (not file names: the resolver has them)."""
    out: dict[str, str] = {}
    for k in SITES:
        out.setdefault(_joined(k), k)
    for n in names:
        n = str(n).strip()
        if n and not re.search(r"\.[A-Za-z0-9]{1,5}$", n) and len(n) <= 40:
            out.setdefault(_joined(n), n)
    return out


def _conf_of(words: Iterable[tuple[str, float]] | None) -> dict[str, float]:
    got: dict[str, float] = {}
    for w, c in words or []:
        k = re.sub(r"[^\w%']+", "", str(w).casefold())
        if k:
            got[k] = min(got.get(k, 1.0), float(c))
    return got


def _unsure(text: str, conf: dict[str, float]) -> list[tuple[str, float]]:
    out = []
    for w in text.split():
        k = re.sub(r"[^\w%']+", "", w.casefold())
        if k in conf and conf[k] < LOW_CONFIDENCE:
            out.append((w.strip(".,!?"), conf[k]))
    return out


def check_heard(request: str, names: Iterable[str] = (), words: Iterable[tuple[str, float]] | None = None) -> Checked:
    names = list(names)
    got = Checked(request)
    conf = _conf_of(words)
    cands = _candidates(names)
    for start, end, role in _spans(request):
        span = request[start:end].strip(" .,!?")
        if not span or _LOCAL.search(span) or _OWNED.match(span) or all(_NUMBER_WORD.match(w) for w in span.split()):
            continue
        if _is_file(request[start:end], names):
            continue
        if _joined(span) in cands:
            name = cands[_joined(span)]
            if span.casefold() != name.casefold():  # "craig's list" is craigslist: the name the compiler knows
                i = request.casefold().rfind(span.casefold(), start, end + 1)
                got.request = request[:i] + name + request[i + len(span):]
                got.fixes.append((span, name))
            return got
        if app_name(span, "macos") or app_name(span, "windows"):
            break
        ranked = sorted(((score(span, c), c, span) for c in cands.values()), reverse=True)
        best = ranked[0] if ranked else (0.0, "", "")
        second = next((r[0] for r in ranked[1:] if _joined(r[1]) != _joined(best[1])), 0.0)
        heard_words = best[2]
        unsure = _unsure(heard_words, conf)
        if best[0] >= REPLACE_AT and best[0] - second >= MARGIN:
            i = request.casefold().rfind(heard_words.casefold(), start, end + 1)
            got.request = request[:i] + best[1] + request[i + len(heard_words):]
            got.fixes.append((heard_words, best[1]))
            return got
        if best[0] >= ASK_AT:
            got.ask = f"Did you mean {_display(best[1])}?"
            i = request.casefold().rfind(heard_words.casefold(), start, end + 1)
            got.offer = request[:i] + best[1] + request[i + len(heard_words):]
            got.unsure = unsure
            got.heard = heard_words
            return got
        unsure = _unsure(span, conf)
        if unsure:
            got.unsure = unsure
            what = "Which site" if role == "site" else "What"
            got.ask = f"{what} did you mean? I heard \"{span}\"."  # no offer: the reply names it
            got.heard = span
            return got
        break
    if _SET.search(request):
        nums = [(w, c) for w, c in _unsure(request, conf) if re.search(r"\d", w) or _NUMBER_WORD.match(w)]
        if nums:
            w, c = nums[0]
            v = re.sub(r"[^\d.]", "", w)
            alt = split_reading(float(v)) if v and v.replace(".", "", 1).isdigit() else None
            got.unsure = nums
            got.ask = f"Did you mean {alt} percent?" if alt is not None else f"Did you say {w}?"
            # the number and the unit said after it go together: "220 percent" -> "20%", never "20% percent"
            unit = re.compile(rf"(?i){re.escape(w)}(?:\s*(?:%|(?:percent|per\s+cent)\b))?")
            got.offer = unit.sub(f"{alt}%", request, count=1) if alt is not None else request
            got.heard = w
            return got
    if _SEND.search(request):
        m = _SAID.search(request)
        unsure = _unsure(m.group("m"), conf) if m else []
        if unsure:
            got.unsure = unsure
            got.ask = f"Did you say \"{m.group('m').strip()}\"?"  # type: ignore[union-attr]
            got.offer = request
            return got
    return got


YES = re.compile(r"(?i)^(?:yes|yeah|yep|yup|sure|right|correct|exactly|that's right|that one|please do|do it|go ahead|ok|okay)\b")
NO = re.compile(r"(?i)^(?:no|nope|nah|not that|wrong|cancel|never ?mind|stop)\b")


# what may follow a refusal and still be only a refusal ("no thanks", "no, that's wrong")
_BARE_NO = re.compile(r"(?i)^(?:thanks|thank you|that's (?:wrong|not it)|not that(?: one)?|i didn't|don't|never ?mind|"
                      r"cancel|stop|no|nope)?[\s.,!?]*$")
# a reply that is a request of its own, not just a name ("No, open Yelp", "no, search for tacos")
_VERB = re.compile(r"(?i)^(?:please\s+)?(?:open|go|take|show|search|find|play|set|turn|send|look|pull|bring|navigate|"
                   r"visit|check|launch|start|read|close|quit|put|make|move|copy|delete|rename)\b")


def answer_to(checked: Checked, reply: str) -> tuple[str, str]:
    """A reply to a heard-check question: ("run", request) for a yes with an offer, ("drop", "") for a bare no,
    ("new", request) for anything else. After a no, the rest is the request: "No, open Yelp" -> "open Yelp", and a
    bare name goes in place of the heard words ("No, Reddit" -> the asked request with Reddit)."""
    r = reply.strip()
    if YES.match(r) and checked.offer:
        return "run", checked.offer
    m = NO.match(r)
    if m:
        rest = r[m.end():].strip(" ,.!?;:-")
        if _BARE_NO.match(rest):
            return "drop", ""
        if checked.heard and not _VERB.match(rest) and len(rest.split()) <= 4:
            req = checked.request
            i = req.casefold().rfind(checked.heard.casefold())
            if i >= 0:
                return "new", req[:i] + rest + req[i + len(checked.heard):]
        return "new", rest
    return "new", r


__all__ = ["answer_to", "Checked", "check_heard", "score", "site_spans", "LOW_CONFIDENCE"]
