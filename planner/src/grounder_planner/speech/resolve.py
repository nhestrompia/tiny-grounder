"""Map misheard file and app names in a transcript to the real names the user can see.

``resolve_entities(transcript, candidates)`` looks for spans of the transcript that are close to a
candidate name (a file in the folder, a running app), by spelling and by sound. A span is:

* ``exact`` when it already matches a candidate after normalisation ("text edit" for TextEdit);
* ``resolved`` when one candidate is close enough and clearly closer than any other;
* ``ambiguous`` when two or more candidates are about equally close. The planner must then ask the
  user which one they meant and never pick one itself.

Rules that keep wrong resolutions out:

* **Every word must line up.** A span matches a name only when each word of the name pairs, in
  order, with a word of the span, and each pair is close on its own: the same sound key or at
  least 0.6 spelling similarity. So "november hosting expenses" never becomes "november meeting
  expenses.docx": "hosting"/"meeting" is a whole different word, even though the joined strings
  are similar. A spoken "dot" may be missing, and one word may be split or joined ("key note" /
  Keynote); spelled letters ("t x t") are joined by normalisation first.
* **New names are never resolved.** The words after "rename ... to", "rename it", "save (it) as",
  "call it" and "name it" are a name the user is creating, not a reference to an existing one.
  ``new_name_spans(transcript)`` finds them, and ``resolve_entities`` skips them by default
  (``protect_new_names=True``); the planner can pass more with ``exclude_spans``. "The file called
  X" is not excluded: it refers to an existing file.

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

Speed: candidates are prefiltered on cheap raw tokens (a shared word or sound key with the
transcript) before any normalisation; candidate forms and sound keys are cached across calls and
each transcript span is normalised at most once per call. See ``tests/speech/test_resolve.py`` for
the timing bound and the report for measured numbers.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Iterable, Literal

from .scoring import normalize

THRESHOLD = 0.85  # combined spelling/sound similarity needed for a name of 10+ characters
SHORT_THRESHOLD = 0.92  # for shorter names
SHORT_LEN = 10
MARGIN = 0.05  # the winner must beat every other candidate on the same words by this much
MAX_EXTRA_TOKENS = 3  # a spoken "dot" or spelled letters ("t x t") add words to a span
WORD_SIMILARITY = 0.6  # each aligned word pair needs this spelling similarity, or the same sound key
MERGE_SIMILARITY = 0.8  # a split or joined word ("key note" / "keynote")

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
    excluded: list[tuple[int, int]] = field(default_factory=list)  # character spans left alone (new names)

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


@lru_cache(maxsize=65536)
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


def _within(a: str, b: str, t: float) -> bool:
    """``_sim(a, b) >= t`` without the full table: give up once the edits exceed the allowance."""
    n = max(len(a), len(b))
    if n == 0:
        return True
    k = int((1.0 - t) * n + 1e-9)
    if abs(len(a) - len(b)) > k:
        return False
    if a == b:
        return True
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > k:
            return False
        prev = cur
    return prev[-1] <= k


def _sim(a: str, b: str) -> float:
    n = max(len(a), len(b))
    return 1.0 if n == 0 else 1.0 - _lev(a, b) / n


@dataclass(frozen=True)
class _Key:
    tokens: tuple[str, ...]
    joined: str  # normalised tokens without spaces
    sound: str
    numbers: tuple[str, ...]  # numbers, months and weekdays: must match exactly

    @classmethod
    def of(cls, text: str) -> "_Key":
        toks = tuple(normalize(text))
        return cls(toks, "".join(toks), "".join(phonetic(t) for t in toks),
                   tuple(t for t in toks if t.isdigit() or t in _PROTECTED))


def _protected(t: str) -> bool:
    return t.isdigit() or t in _PROTECTED


@lru_cache(maxsize=262144)
def _close(a: str, b: str) -> bool:
    """One word heard for another: the same word, the same sound, or close in spelling."""
    if a == b:
        return True
    if _protected(a) or _protected(b):
        return False
    return phonetic(a) == phonetic(b) or _within(a, b, WORD_SIMILARITY)


@lru_cache(maxsize=65536)
def _merged_close(a: str, b: str) -> bool:
    if _protected(a) or _protected(b):
        return a == b
    return a == b or _within(a, b, MERGE_SIMILARITY)


def aligns(span_tokens: tuple[str, ...], name_tokens: tuple[str, ...]) -> bool:
    """True when every word of the name pairs, in order, with the span's words (and none is left over).

    Pairs are close words (``_close``). A name's "dot" may be unspoken, and one word may stand for
    two ("keynote" / "key note") when the joined spelling is close.
    """
    m, n = len(name_tokens), len(span_tokens)
    reach = {(0, 0)}
    frontier = [(0, 0)]
    while frontier:
        i, j = frontier.pop()
        if i == m and j == n:
            return True
        nxt = []
        if i < m and j < n and _close(name_tokens[i], span_tokens[j]):
            nxt.append((i + 1, j + 1))
        if i < m and name_tokens[i] == "dot":
            nxt.append((i + 1, j))
        if i + 1 < m and j < n and _merged_close(name_tokens[i] + name_tokens[i + 1], span_tokens[j]):
            nxt.append((i + 2, j + 1))
        if i < m and j + 1 < n and _merged_close(name_tokens[i], span_tokens[j] + span_tokens[j + 1]):
            nxt.append((i + 1, j + 2))
        for st in nxt:
            if st not in reach:
                reach.add(st)
                frontier.append(st)
    return False


def similarity(span: str, name: str) -> float:
    """0..1 similarity of a transcript span and a candidate name.

    0 when their numbers or dates differ or when a word of the name has no close word in the span.
    """
    return _score(_Key.of(span), _Key.of(name))


def _score(a: _Key, b: _Key) -> float:
    if a.numbers != b.numbers or not a.joined or not b.joined:
        return 0.0
    if a.joined == b.joined:
        return 1.0
    longest = max(len(a.joined), len(b.joined))
    if 1.0 - abs(len(a.joined) - len(b.joined)) / longest < 0.75:  # cannot reach the threshold
        return 0.0
    if not aligns(a.tokens, b.tokens):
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


@lru_cache(maxsize=16384)
def _forms(candidate: str) -> tuple[_Form, ...]:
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
    return tuple(out)


# Words too common in file names to show that a candidate is being talked about.
_WEAK = KNOWN_EXTENSIONS | {"the", "a", "an", "of", "and", "to", "for", "in", "on", "my", "dot", "copy", "new", "file"}
_RAW = re.compile(r"[a-z]+|\d+")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


def _raw_tokens(text: str) -> list[str]:
    return _RAW.findall(_CAMEL.sub(" ", text).lower())


@lru_cache(maxsize=16384)
def _cue_words(candidate: str) -> tuple[str, ...]:
    """The candidate's distinctive raw words (cheap: no normalisation)."""
    return tuple(t for t in _raw_tokens(candidate) if t not in _WEAK and (len(t) >= 2 or t.isdigit()))


@dataclass
class _Cues:
    exact: set[str]  # heard words, adjacent heard pairs joined, and their sound keys
    heard: tuple[str, ...]  # heard words, plus adjacent pairs joined ("key note" -> "keynote")
    memo: dict[str, bool] = field(default_factory=dict)


def _transcript_cues(transcript: str) -> _Cues:
    raw = _raw_tokens(transcript)
    norm = normalize(transcript)
    toks = set(raw) | set(norm)
    pairs = {a + b for seq in (raw, norm) for a, b in zip(seq, seq[1:])}
    heard = toks | pairs
    return _Cues(heard | {phonetic(t) for t in heard}, tuple(heard))


def _heard(word: str, cues: _Cues) -> bool:
    hit = cues.memo.get(word)
    if hit is None:
        n = len(word)
        hit = cues.memo[word] = word in cues.exact or phonetic(word) in cues.exact or any(
            abs(len(h) - n) <= 0.4 * max(len(h), n) and _close(word, h) for h in cues.heard)
    return hit


def _mentioned(candidate: str, cues: _Cues) -> bool:
    """Prefilter before any normalisation, in two cheap stages.

    1. Some distinctive word of the candidate is heard as is or by sound (set lookups only).
    2. Every distinctive word of the candidate is close to a heard word (or a joined pair), as a
       match will require.

    Stage 1 means a name every word of which was misheard beyond its sound key is never
    considered; such a name would rarely clear the thresholds anyway. Words are compared raw, so a
    number written with digits ("4471") is not required here; numbers are checked exactly later.
    """
    cw = [t for t in _cue_words(candidate) if not t.isdigit()]
    if not cw:  # only weak words or numbers ("copy.pdf", "2026"): fall back to full matching
        return True
    ex = cues.exact
    if not any(t in ex or phonetic(t) in ex for t in cw):
        return False
    return all(_heard(t, cues) for t in cw)


_NEW_NAME = re.compile(
    r"\b(?:rename\b(?:(?!\band\b)[^,;!?])*?\bto|rename\s+(?:it|this|that|them)|save\s+(?:it\s+|this\s+|that\s+)?as"
    r"|call\s+(?:it|this|that)|name\s+(?:it|this|that))\s+", re.IGNORECASE)
_NAME_END = re.compile(r"\s+(?:and|then|but)\b|[,;!?]|\.(?=\s|$)")


def new_name_spans(transcript: str) -> list[tuple[int, int]]:
    """Character spans of names the user is creating: "rename it to X", "save it as X", "call it X".

    Each span runs from the name's first word to the end of its clause (" and ...", a comma, a
    sentence end). These words must never be resolved toward an existing file.
    """
    spans = []
    for m in _NEW_NAME.finditer(transcript):
        end = _NAME_END.search(transcript, m.end())
        stop = end.start() if end else len(transcript)
        if stop > m.end():
            spans.append((m.end(), stop))
    return spans


@dataclass
class _Proposal:
    candidate: str
    i: int  # first and last word index (inclusive)
    j: int
    score: float
    passes: bool
    full: bool  # matched the whole name, not only the stem
    form: str = ""


@dataclass
class _Words:
    """Per-call view of the transcript's words, shared by every candidate."""

    matches: list[re.Match]
    first: list[str]  # lower-cased first raw piece of each word ("TextEdit" -> "text")
    blocked_prefix: list[int]  # prefix sums of blocked words, for O(1) window checks

    def blocked(self, i: int, j: int) -> bool:
        return self.blocked_prefix[j + 1] - self.blocked_prefix[i] > 0


def _start_ok(f: _Form, w: _Words, i: int) -> bool:
    """Alignment pairs the name's first word with the window's first word (or a split/joined pair)."""
    t0 = f.key.tokens[0]
    if _protected(t0):
        return True  # numbers can be spoken as words; checked exactly by _score
    h = w.first[i]
    if not h:
        return True
    if _close(t0, h):
        return True
    if i + 1 < len(w.first) and w.first[i + 1] and _merged_close(t0, h + w.first[i + 1]):
        return True
    return len(f.key.tokens) > 1 and _merged_close(t0 + f.key.tokens[1], h)


def _best_per_candidate(w: _Words, forms: tuple[_Form, ...], span_key) -> _Proposal | None:
    best: _Proposal | None = None
    n = len(w.matches)
    for f in forms:
        thr = _threshold(f.key)
        lo, hi = 0.5 * len(f.key.joined), 2.5 * len(f.key.joined) + 12
        for i in range(n):
            if not _start_ok(f, w, i):
                continue
            for size in range(max(1, f.words - 1), f.words + MAX_EXTRA_TOKENS + 1):
                j = i + size - 1
                if j >= n:
                    break
                if w.blocked(i, j):
                    break  # a longer window from the same start is blocked too
                raw_len = w.matches[j].end() - w.matches[i].start()
                if raw_len < lo:
                    continue
                if raw_len > hi:
                    break
                sc = _score(span_key(i, j), f.key)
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


def _joined_matches(transcript: str, words: list[re.Match], cands: list[str], taken: set[int],
                    blocked: list[int]) -> list[EntityMatch]:
    """A multi-word name written as one word ("grocerylist.txt" for "Grocery List.txt", "carinsurance" for
    "Car Insurance.pdf"), which recognisers often do with file names. Only an exact join of all the name's
    words counts (case-insensitive, at least two words of 3+ letters together), so nothing fuzzy is added; the
    extension is taken along when the transcript has the candidate's own one right after the word."""
    joins: dict[str, list[tuple[str, str, str]]] = {}
    for c in cands:
        m = _EXT.match(c)
        stem, ext = (m.group(1), m.group(2)) if m else (c, "")
        parts = _WORD.findall(stem)
        if len(parts) < 2 or sum(len(p) for p in parts) < 6:
            continue
        joins.setdefault("".join(parts).lower(), []).append((c, stem, ext))
    out: list[EntityMatch] = []
    if not joins:
        return out
    for k, w in enumerate(words):
        if k in taken or blocked[k]:
            continue
        hits = joins.get(w.group(0).lower())
        if not hits:
            continue
        if len({c for c, _, _ in hits}) > 1:  # "Report.pdf" and "Report.docx" stems join alike: let the
            exts = {e.lower(): (c, s, e) for c, s, e in hits}  # spoken extension decide, else ask
            nxt = words[k + 1] if k + 1 < len(words) else None
            dot = nxt is not None and transcript[w.end():nxt.start()] == "."
            hit = exts.get(nxt.group(0).lower()) if dot else None
            if hit is None:
                alts = tuple((c, 1.0) for c, _, _ in hits)
                out.append(EntityMatch("ambiguous", w.start(), w.end(), w.group(0), None, 1.0, alts))
                continue
            hits = [hit]
        c, stem, ext = hits[0]
        end, form = w.end(), stem
        nxt = words[k + 1] if k + 1 < len(words) else None
        if ext and nxt is not None and transcript[w.end():nxt.start()] == "." and nxt.group(0).lower() == ext.lower():
            end, form = nxt.end(), c
            taken.add(k + 1)
        taken.add(k)
        out.append(EntityMatch("resolved", w.start(), end, transcript[w.start():end], c, 1.0, form=form))
    return out


def resolve_entities(transcript: str, candidates: Iterable[str], *,
                     exclude_spans: Iterable[tuple[int, int]] | None = None,
                     protect_new_names: bool = True) -> Resolution:
    """Find spans of ``transcript`` that name one of ``candidates`` (file names, app names).

    ``exclude_spans`` are character ranges never to resolve. With ``protect_new_names`` (the
    default) the spans from ``new_name_spans`` are excluded too.
    """
    words = list(_WORD.finditer(transcript))
    cands = []
    seen = set()
    for c in candidates:
        c = " ".join(str(c).split())
        if c and c.lower() not in seen:
            seen.add(c.lower())
            cands.append(c)
    excluded = list(exclude_spans or [])
    if protect_new_names:
        excluded += new_name_spans(transcript)
    if not words or not cands:
        return Resolution(transcript, transcript, excluded=excluded)
    blocked = [int(any(w.start() < e and w.end() > s0 for s0, e in excluded)) for w in words]
    prefix = [0]
    for b in blocked:
        prefix.append(prefix[-1] + b)
    view = _Words(words, [(_raw_tokens(m.group(0)) or [""])[0] for m in words], prefix)

    cache: dict[tuple[int, int], _Key] = {}

    def span_key(i: int, j: int) -> _Key:
        k = cache.get((i, j))
        if k is None:
            k = cache[(i, j)] = _Key.of(transcript[words[i].start():words[j].end()])
        return k

    cues = _transcript_cues(transcript)
    proposals: list[_Proposal] = []
    for c in cands:
        if not _mentioned(c, cues):
            continue
        p = _best_per_candidate(view, _forms(c), span_key)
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

    matches += _joined_matches(transcript, words, cands, taken, blocked)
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
    return Resolution(transcript, text, matches, excluded)
