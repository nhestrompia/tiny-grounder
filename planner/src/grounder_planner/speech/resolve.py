"""Map misheard file and app names in a transcript to the real names the user can see.

``resolve_entities(transcript, candidates)`` looks for spans of the transcript that are close to a
candidate name (a file in the folder, a running app), by spelling and by sound. A span is:

* ``exact`` when it already matches a candidate after normalisation ("text edit" for TextEdit);
* ``resolved`` when one candidate is close enough and clearly closer than any other;
* ``ambiguous`` when two or more candidates are about equally close. The planner must then ask the
  user which one they meant and never pick one itself.

Rules that keep wrong resolutions out:

* **Numbers and dates are never fuzzed.** A span and a candidate must contain the same numbers,
  month names and weekday names, so "budget 2027 draft" never becomes the existing "budget 2026
  draft.xlsx", "meeting notes December" never becomes "meeting notes November.txt", and "invoice
  4470" is left alone. These are the words that tell sibling files apart.
* **Short names need a closer match** (``SHORT_THRESHOLD``), so "page" does not become Pages and
  "note" does not become Notes.
* **Confidence threshold and margin are fixed** (``THRESHOLD``, ``SHORT_THRESHOLD``, ``MARGIN``) and
  were set before scoring the benchmark, not tuned on it. (The month and weekday rule was added after
  the first benchmark pass showed the December/November case; see the report.)

Nothing is resolved when the candidates list is empty: this only ever repairs names toward real ones.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Literal

from .scoring import normalize

THRESHOLD = 0.85  # combined spelling/sound similarity needed for a name of 10+ characters
SHORT_THRESHOLD = 0.92  # for shorter names
SHORT_LEN = 10
MARGIN = 0.05  # the winner must beat every other candidate on the same words by this much
MAX_EXTRA_TOKENS = 3  # a spoken "dot" or spelled letters ("t x t") add words to a span

_PROTECTED = {
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
    "december", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
}
_WORD = re.compile(r"[A-Za-z0-9']+")
_EXT = re.compile(r"^(.+?)\.([A-Za-z0-9]{1,5})$")

Status = Literal["exact", "resolved", "ambiguous"]


@dataclass(frozen=True)
class EntityMatch:
    status: Status
    start: int  # character offsets of the matched span in the transcript
    end: int
    span: str
    candidate: str | None  # the real name (None when ambiguous)
    score: float
    alternatives: tuple[tuple[str, float], ...] = ()  # the close candidates, best first (ambiguous)
    form: str = ""  # what the span matched: the candidate, or its name without the extension


@dataclass
class Resolution:
    transcript: str
    text: str  # transcript with exact and resolved spans replaced by the real names
    matches: list[EntityMatch] = field(default_factory=list)

    @property
    def ambiguous(self) -> list[EntityMatch]:
        return [m for m in self.matches if m.status == "ambiguous"]

    @property
    def resolved(self) -> list[EntityMatch]:
        return [m for m in self.matches if m.status == "resolved"]

    @property
    def needs_question(self) -> bool:
        """True when the planner must ask which name was meant before acting."""
        return bool(self.ambiguous)


# ---------------------------------------------------------------------------------------------
# extensions

KNOWN_EXTENSIONS = {
    "pdf", "docx", "doc", "xlsx", "xls", "pptx", "ppt", "txt", "rtf", "csv", "md", "json", "key", "numbers", "pages",
    "png", "jpg", "jpeg", "gif", "heic", "mov", "mp4", "mp3", "wav", "zip", "html",
}
_EXT_START = re.compile(r"\.|\s+dot\s+", re.IGNORECASE)
_PIECE = re.compile(r"\s*([A-Za-z]{1,4})(?=$|[\s,.;:!?])")


def repair_extensions(text: str) -> str:
    """Join a spoken or split extension into its written form: "draft.XLS X" -> "draft.xlsx".

    Only 2-4 pieces that join exactly into a known extension are touched, so this never changes
    letters or guesses between extensions ("docs" stays "docs"; ``resolve_entities`` handles real names).
    """
    out, pos = [], 0
    for m in _EXT_START.finditer(text):
        if m.start() < pos or m.start() == 0 or not text[m.start() - 1].isalnum():
            continue
        pieces, end = [], m.end()
        while len(pieces) < 4:
            pm = _PIECE.match(text, end)
            if not pm or (pieces and not text[end:pm.start(1)].isspace()):
                break
            pieces.append((pm.group(1), pm.end()))
            end = pm.end()
        for k in range(len(pieces), 1, -1):
            joined = "".join(p for p, _ in pieces[:k]).lower()
            if joined in KNOWN_EXTENSIONS:
                out.append(text[pos:m.start()] + "." + joined)
                pos = pieces[k - 1][1]
                break
    out.append(text[pos:])
    return "".join(out)


# ---------------------------------------------------------------------------------------------
# similarity

_VOICING = str.maketrans({"d": "t", "b": "p", "g": "k", "v": "f", "z": "s", "q": "k", "j": "k"})


def phonetic(word: str) -> str:
    """A rough English sound key: "price"/"prize", "docs"/"docx" and "Safari"/"Saffari" collide."""
    w = word.lower()
    if not w or w.isdigit():
        return w
    for a, b in (("tch", "ch"), ("sch", "sk"), ("ph", "f"), ("ck", "k"), ("qu", "kw"), ("wh", "w"), ("gh", "g"),
                 ("dg", "j"), ("x", "ks"), ("th", "t"), ("sh", "s"), ("ch", "k")):
        w = w.replace(a, b)
    w = re.sub(r"c(?=[eiy])", "s", w).replace("c", "k").translate(_VOICING)
    head, tail = w[0], re.sub(r"[aeiouyhw]", "", w[1:])
    out = head
    for ch in tail:
        if ch != out[-1]:
            out += ch
    return out


def _lev(a: str, b: str) -> int:
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _sim(a: str, b: str) -> float:
    n = max(len(a), len(b))
    return 1.0 if n == 0 else 1.0 - _lev(a, b) / n


@dataclass(frozen=True)
class _Key:
    joined: str  # normalised tokens without spaces
    sound: str
    numbers: tuple[str, ...]  # numbers, months and weekdays: must match exactly

    @classmethod
    def of(cls, text: str) -> "_Key":
        toks = normalize(text)
        return cls("".join(toks), "".join(phonetic(t) for t in toks), tuple(t for t in toks if t.isdigit() or t in _PROTECTED))


def similarity(span: str, name: str) -> float:
    """0..1 similarity of a transcript span and a candidate name; 0 when their numbers or dates differ."""
    return _score(_Key.of(span), _Key.of(name))


def _score(a: _Key, b: _Key) -> float:
    if a.numbers != b.numbers or not a.joined or not b.joined:
        return 0.0
    if a.joined == b.joined:
        return 1.0
    longest = max(len(a.joined), len(b.joined))
    if 1.0 - abs(len(a.joined) - len(b.joined)) / longest < 0.75:  # cannot reach the threshold
        return 0.0
    return 0.7 * _sim(a.joined, b.joined) + 0.3 * _sim(a.sound, b.sound)


def _threshold(name_key: _Key) -> float:
    return SHORT_THRESHOLD if len(name_key.joined) < SHORT_LEN else THRESHOLD


# ---------------------------------------------------------------------------------------------
# matching

@dataclass(frozen=True)
class _Form:
    candidate: str
    text: str  # the candidate itself, or its name without the extension
    key: _Key
    words: int


def _forms(candidate: str) -> list[_Form]:
    texts = [candidate]
    m = _EXT.match(candidate.strip())
    if m and not m.group(2).isdigit():
        stem = m.group(1)
        if m.group(2).lower() == "app":
            texts = [stem]
        elif _WORD.search(stem):
            texts.append(stem)
    out = []
    for t in texts:
        k = _Key.of(t)
        if k.joined:
            out.append(_Form(candidate, t, k, max(1, len(_WORD.findall(t)))))
    return out


@dataclass
class _Proposal:
    candidate: str
    i: int  # first and last word index (inclusive)
    j: int
    score: float
    passes: bool
    full: bool  # matched the whole name, not only the stem
    form: str = ""


def _best_per_candidate(words: list[re.Match], transcript: str, forms: list[_Form]) -> _Proposal | None:
    best: _Proposal | None = None
    for f in forms:
        thr = _threshold(f.key)
        for size in range(max(1, f.words - 1), f.words + MAX_EXTRA_TOKENS + 1):
            for i in range(0, len(words) - size + 1):
                j = i + size - 1
                span = transcript[words[i].start():words[j].end()]
                sc = _score(_Key.of(span), f.key)
                if sc <= 0:
                    continue
                p = _Proposal(f.candidate, i, j, sc, sc >= thr, f.text == f.candidate, f.text)
                if best is None or _better(p, best):
                    best = p
    return best


def _better(p: _Proposal, q: _Proposal) -> bool:
    # A passing match beats a failing one; then a whole-name match beats a stem match (so
    # "final dot docs" maps to "final.docx" rather than stopping at the exact stem "final");
    # then the higher score; then the longer span.
    return (p.passes, p.full and p.passes, p.score, p.j - p.i) > (q.passes, q.full and q.passes, q.score, q.j - q.i)


def resolve_entities(transcript: str, candidates: Iterable[str]) -> Resolution:
    """Find spans of ``transcript`` that name one of ``candidates`` (file names, app names)."""
    words = list(_WORD.finditer(transcript))
    cands = []
    seen = set()
    for c in candidates:
        c = " ".join(str(c).split())
        if c and c.lower() not in seen:
            seen.add(c.lower())
            cands.append(c)
    if not words or not cands:
        return Resolution(transcript, transcript)

    proposals: list[_Proposal] = []
    for c in cands:
        p = _best_per_candidate(words, transcript, _forms(c))
        if p is not None and p.passes:
            proposals.append(p)
    proposals.sort(key=lambda p: (p.score, p.full, p.j - p.i), reverse=True)

    taken: set[int] = set()
    matches: list[EntityMatch] = []
    for p in proposals:
        if any(k in taken for k in range(p.i, p.j + 1)):
            continue
        rivals = [q for q in proposals if q is not p and q.candidate != p.candidate and not (q.j < p.i or q.i > p.j)
                  and q.score >= p.score - MARGIN and not any(k in taken for k in range(q.i, q.j + 1))]
        i = min([p.i] + [q.i for q in rivals])
        j = max([p.j] + [q.j for q in rivals])
        start, end = words[i].start(), words[j].end()
        if rivals:
            alts = tuple((q.candidate, round(q.score, 3)) for q in [p, *rivals])
            matches.append(EntityMatch("ambiguous", start, end, transcript[start:end], None, round(p.score, 3), alts))
        else:
            start, end = words[p.i].start(), words[p.j].end()
            status: Status = "exact" if p.score >= 1.0 else "resolved"
            matches.append(EntityMatch(status, start, end, transcript[start:end], p.candidate, round(p.score, 3), form=p.form))
        taken.update(range(i, j + 1))

    matches.sort(key=lambda m: m.start)
    text = transcript
    for m in reversed(matches):
        if m.status == "ambiguous" or m.candidate is None:
            continue  # leave the words as heard; the planner asks
        if m.status == "exact" and (m.form != m.candidate or m.span.lower() == m.form.lower()):
            # "hosting invoice copy" for "hosting invoice copy.pdf", or "notes" for Notes: the words
            # already name it, and a common word is not rewritten into an app name.
            continue
        # Resolved: the real spelling of whatever form matched (a stem match adds no extension).
        # Exact full-name match: the canonical spelling ("text edit" -> "TextEdit").
        text = text[:m.start] + m.form + text[m.end:]
    return Resolution(transcript, text, matches)
