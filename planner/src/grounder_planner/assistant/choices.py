"""'No, the other one': pick among the last ask's options or the last candidates, by ordinal and by label.

Two kinds of choice are remembered (``ChoiceLog``):

* ``ask``: the open question's options ("Which one do you mean: 'Sound' or 'Sound Effects'?"), read from the
  session's memory (``pending_ask``). The user heard them, so ordinals work ("the second one", "the last one"),
  labels work ("the Sound Effects one", "I meant Sound"), and "the other one" works when one option was suggested
  ("Did you mean 'Sound'?" -> "no, the other one" with two options).
* ``pick``: a control the agent chose itself among similar ones (``choose()`` found one match while other candidates
  share the step's words). The user only saw the result, so "the other one" works when there was exactly one
  alternative, and a label works ("no, the Sound Effects one"); ordinals don't (nothing was read out).

The result is text the existing paths already take: an answer "I meant <label>" (the session's ``NAMED`` rule and
``answer_ask``), or a corrected request (the step's words replaced by the label) for the interrupt gate and the idle
follow-up correction. Nothing here edits the session; ``ChoiceLog.watch`` wraps the session instance's ``choose``.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

FILLER = r"(?:(?:um+|uh+|erm|hmm+|oh|ok(?:ay)?|so|well|sorry|actually|wait)[,.]?\s+)*"
ORDINALS = {
    "first": 0, "1st": 0, "top": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "fourth": 3, "4th": 3, "fifth": 4,
    "5th": 4, "last": -1, "bottom": -1, "final": -1, "middle": "middle",
}
NUMBERS = {"one": 0, "two": 1, "three": 2, "four": 3, "five": 4, "1": 0, "2": 1, "3": 2, "4": 3, "5": 4}
# the whole utterance only selects: an optional "no", a verb of choosing, then what is chosen
SELECT = re.compile(
    r"^" + FILLER + r"(?:(?:no+|nope|nah|not\s+that(?:\s+one)?|wrong\s+one)\b[,.!]?\s*)*"
    r"(?:(?:i\s+(?:meant|mean|want(?:ed)?|said)|i'd\s+like|pick|choose|take|use|go\s+with|select|try|do|open|"
    r"(?:it's|it\s+is|it\s+was)|make\s+it|(?:give\s+me|show\s+me))\s+)?"
    r"(?P<what>.+?)[.!?]*$", re.I)
NONE = re.compile(r"^(?:neither(?:\s+of\s+them)?|none(?:\s+of\s+(?:them|those|these))?|no(?:t|ne)\s+(?:of\s+)?(?:them|those))$")
OTHER = re.compile(r"^(?:the\s+)?other(?:\s+(?:one|option|choice))?$")
ORDINAL = re.compile(r"^(?:the\s+)?(?P<o>first|1st|top|second|2nd|third|3rd|fourth|4th|fifth|5th|last|bottom|final|middle)"
                     r"(?:\s+(?:one|option|choice|result|item|link|entry))?(?:\s+(?:on\s+the\s+list|in\s+the\s+list))?$")
NUMBERED = re.compile(r"^(?:(?:number|option|choice|item)\s+)(?P<n>one|two|three|four|five|[1-5])$")
LABELED = re.compile(r"^(?:the\s+)?(?P<label>.+?)(?:\s+(?:one|option|button|item|tab|pane|setting|page))?$")


@dataclass
class Choice:
    options: list[str]
    chosen: str | None  # what the agent suggested or acted on (None: nothing was singled out)
    want: str  # the step's words the options were found for
    request: str
    source: str  # ask | pick
    t: float = field(default_factory=time.monotonic)


@dataclass
class Pick:
    label: str | None
    how: str  # ordinal | other | label | none | ambiguous | no (the utterance doesn't select)
    reason: str = ""


def _norm(text: str) -> str:
    t = (text or "").lower().replace("’", "'")
    t = re.sub(r"[^a-z0-9' ]+", " ", t)
    return " ".join(t.split())


def _words(text: str) -> set[str]:
    return {w for w in _norm(text).split() if len(w) > 1 and w not in {"the", "a", "an", "one", "of", "in", "on"}}


def _select_part(reply: str) -> str | None:
    m = SELECT.match((reply or "").strip())
    if not m:
        return None
    return _norm(m.group("what"))


def by_label(what: str, options: list[str]) -> list[str]:
    """Options the words name: the whole label, else every word of what was said is in the label (or the reverse)."""
    w = _norm(what)
    exact = [o for o in options if _norm(o) == w]
    if exact:
        return exact
    said = _words(w)
    if not said:
        return []
    hits = [o for o in options if said <= _words(o)]
    if len(hits) > 1:  # "the sound one" with 'Sound' and 'Sound Effects': the shortest label that holds all of them
        best = min(len(_words(o)) for o in hits)
        tight = [o for o in hits if len(_words(o)) == best]
        if len(tight) == 1 and best == len(said):
            return tight
    if not hits:
        hits = [o for o in options if _words(o) and _words(o) <= said]
    return hits


def is_selection(normed: str) -> bool:
    """The (normalized) utterance is only "the other one" / an ordinal / "neither", with an optional "no" first."""
    what = _select_part(normed)
    return bool(what) and bool(OTHER.match(what) or ORDINAL.match(what) or NUMBERED.match(what) or NONE.match(what))


def pick(reply: str, choice: Choice | None) -> Pick:
    """Which option ``reply`` selects. ``how == "no"``: it doesn't read as a selection at all (a new request, say)."""
    what = _select_part(reply)
    if what is None or not what:
        return Pick(None, "no")
    if choice is None or not choice.options:
        is_sel = bool(OTHER.match(what) or ORDINAL.match(what) or NUMBERED.match(what))
        return Pick(None, "ambiguous" if is_sel else "no", "nothing to choose from")
    opts = choice.options
    if NONE.match(what):
        return Pick(None, "none")
    if OTHER.match(what):
        rest = [o for o in opts if o != choice.chosen] if choice.chosen else []
        if choice.chosen and len(rest) == 1:
            return Pick(rest[0], "other")
        if not choice.chosen and len(opts) == 2:
            return Pick(None, "ambiguous", "two options, neither was singled out")
        return Pick(None, "ambiguous", f"{len(rest) or len(opts)} others")
    m = ORDINAL.match(what) or NUMBERED.match(what)
    if m:
        if choice.source != "ask":
            return Pick(None, "ambiguous", "no list was read out")
        i = ORDINALS[m.group("o")] if "o" in m.groupdict() and m.group("o") else NUMBERS[m.group("n")]
        if i == "middle":
            return Pick(opts[1], "ordinal") if len(opts) == 3 else Pick(None, "ambiguous", "no single middle")
        if -len(opts) <= i < len(opts):
            return Pick(opts[i], "ordinal")
        return Pick(None, "ambiguous", f"only {len(opts)} options")
    lm = LABELED.match(what)
    hits = by_label(lm.group("label") if lm else what, opts) or by_label(what, opts)
    if len(hits) == 1:
        return Pick(hits[0], "label")
    if len(hits) > 1:
        return Pick(None, "ambiguous", "several options match")
    return Pick(None, "no", "names none of the options")


def corrected_request(choice: Choice, label: str) -> str:
    """The request with the step's words replaced by the picked label ("open the sound settings" + 'Sound Effects'
    -> "open the Sound Effects settings"); when the words aren't in it, the label is appended as a correction."""
    req, want = choice.request, choice.want
    if want:
        pat = re.compile(r"(?<![\w])" + re.escape(want) + r"(?![\w])", re.I)
        if pat.search(req):
            return pat.sub(label.replace("\\", r"\\"), req, count=1)
    from .turns import merge_correction

    return merge_correction(req, label)


class ChoiceLog:
    """The last choice the user can refer back to. ``watch(session)`` (called by the interrupt gate at the session's
    first pause point) wraps that instance's ``choose`` to record silent picks, and keeps its memory for the open
    question's options. ``begin()`` at each new request forgets the previous request's pick."""

    def __init__(self, max_age_s: float = 120.0) -> None:
        self.last: Choice | None = None
        self.memory: Any = None
        self.max_age_s = max_age_s

    def begin(self) -> None:
        self.last = None

    def watch(self, session: Any) -> None:
        if getattr(session, "_choice_log", None) is self:
            return
        session._choice_log = self
        if getattr(session, "memory", None) is not None:
            self.memory = session.memory
        orig_choose, orig_candidates = session.choose, session.candidates
        seen: dict[str, list[str]] = {}

        async def candidates(want: str) -> list[dict[str, Any]]:
            out = await orig_candidates(want)
            try:
                from ..procedures.macros import elem_label

                seen[want] = list(dict.fromkeys(l for l in (elem_label(e).strip() for e in out) if l and len(l) < 120))
            except Exception:
                pass
            return out

        async def choose(step: Any, want: str, places: bool = False) -> tuple[str | None, str]:
            label, path = await orig_choose(step, want, places)
            if label and path != "ask":
                self.note_pick(want, label, seen.get(want, []), session.request)
            return label, path

        session.candidates, session.choose = candidates, choose

    def note_pick(self, want: str, chosen: str, labels: list[str], request: str) -> None:
        """A silent pick: the alternatives are the other candidates that share a word with the step's words."""
        ws = _words(want) | _words(chosen)
        alts = [l for l in labels if l != chosen and _words(l) & ws]
        if alts:
            self.last = Choice([chosen] + alts[:4], chosen, want, request, "pick")

    def current(self, ask_open: bool) -> Choice | None:
        if ask_open and self.memory is not None:
            try:
                p = self.memory.pending_ask()
            except Exception:
                p = None
            labels = [str(x) for x in (p or {}).get("labels") or []]
            if labels:
                return Choice(labels, labels[0] if len(labels) == 1 else None, str(p.get("phrase") or ""),
                              str(p.get("request") or ""), "ask")
        if self.last is not None and time.monotonic() - self.last.t <= self.max_age_s:
            return self.last
        return None
