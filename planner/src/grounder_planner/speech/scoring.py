"""Transcript normalisation, word error rate and critical-word accuracy.

Normalisation makes written and spoken forms compare equal where a planner would treat them the
same: "expenses.pdf" == "expenses dot PDF", "twenty three" == "23", "3rd" == "third".
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_ONES = {
    "zero": 0, "oh": None, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_ORD_WORDS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
    "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13, "fourteenth": 14,
    "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18, "nineteenth": 19,
    "twentieth": 20, "thirtieth": 30,
}
_ORD_TENS_PREFIX = {"twenty": 20, "thirty": 30}
_ORD_SUFFIX = re.compile(r"^(\d+)(st|nd|rd|th)$")
# US/UK spelling variants that mean the same word.
_SPELLING = {"canceled": "cancelled", "canceling": "cancelling", "color": "colour", "favorite": "favourite",
             "catalog": "catalogue", "organize": "organise", "organized": "organised"}
_SPOKEN_SYMBOLS = {"%": " percent ", "&": " and ", "@": " at ", "+": " plus ", "#": " number "}


def _ordinal(n: int) -> str:
    # Canonical form drops the ordinal: "3rd", "third" and "3" compare equal. A recognizer writing
    # "March 3" for "March third" is not an error a planner would act on differently.
    return f"{n}#"  # "#" keeps an ordinal from pairing with the next number; stripped in normalize()


def _words_to_numbers(tokens: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        # "twenty third"
        if tok in _ORD_TENS_PREFIX and i + 1 < len(tokens) and tokens[i + 1] in _ORD_WORDS and _ORD_WORDS[tokens[i + 1]] < 10:
            out.append(_ordinal(_ORD_TENS_PREFIX[tok] + _ORD_WORDS[tokens[i + 1]]))
            i += 2
            continue
        if tok in _ORD_WORDS:
            # "second" is also a unit of time; only treat it as ordinal after a month or "the".
            if tok == "second" and not (out and (out[-1] in _MONTHS or out[-1] == "the")):
                out.append(tok)
            else:
                out.append(_ordinal(_ORD_WORDS[tok]))
            i += 1
            continue
        if (tok in _ONES and _ONES[tok] is not None) or tok in _TENS:
            total, cur, j = 0, 0, i
            last_kind = ""
            while j < len(tokens):
                w = tokens[j]
                if w in _TENS and last_kind in ("", "hundred", "thousand"):
                    cur += _TENS[w]; last_kind = "tens"
                elif w in _ONES and _ONES[w] is not None and last_kind in ("", "tens", "hundred", "thousand"):
                    if last_kind == "tens" and _ONES[w] >= 10:
                        break
                    cur += _ONES[w]; last_kind = "ones"
                elif w == "hundred" and last_kind in ("ones",) and cur < 10:
                    cur *= 100; last_kind = "hundred"
                elif w == "thousand" and last_kind in ("ones", "tens", "hundred"):
                    total += cur * 1000; cur = 0; last_kind = "thousand"
                elif w == "and" and last_kind in ("hundred", "thousand") and j + 1 < len(tokens) and (tokens[j + 1] in _ONES or tokens[j + 1] in _TENS):
                    pass
                else:
                    break
                j += 1
            out.append(str(total + cur))
            i = j
            continue
        m = _ORD_SUFFIX.match(tok)
        if m:
            out.append(_ordinal(int(m.group(1))))
            i += 1
            continue
        out.append(tok)
        i += 1
    return out


_MONTHS = {
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
    "november", "december",
}


def normalize(text: str) -> list[str]:
    """Lower-cased comparison tokens."""
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)  # "HostingExpenses" -> "Hosting Expenses"
    s = s.lower().replace("’", "'")
    for sym, word in _SPOKEN_SYMBOLS.items():
        s = s.replace(sym, word)
    s = re.sub(r"\$(\d[\d,]*)", r"\1 dollars", s)  # $250 -> 250 dollars
    s = re.sub(r"(?<=\d)[.:](?=\d)", " ", s)  # 3:30 and 3.30 -> 3 30
    s = re.sub(r"(?<=\w)\.(?=[a-z0-9])", " dot ", s)  # file extensions and dotted names
    s = re.sub(r"(?<=\d),(?=\d{3})", "", s)  # 1,200 -> 1200
    s = s.replace("-", " ").replace("_", " ").replace("/", " ")
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    tokens = []
    for t in s.split():
        t = t.strip("'")
        if not t:
            continue
        if _ORD_SUFFIX.match(t):
            tokens.append(t)
        else:  # "invoice4471" -> "invoice 4471", "budget2027draft" -> "budget 2027 draft"
            tokens.extend(x for x in re.split(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])", t) if x)
    # Spelled letters: "t x t" -> "txt", "p d f" -> "pdf".
    spelled: list[str] = []
    run: list[str] = []
    for t in tokens + [""]:
        if len(t) == 1 and t.isalpha():
            run.append(t)
            continue
        spelled.extend(["".join(run)] if len(run) >= 2 else run)
        run = []
        if t:
            spelled.append(t)
    tokens = _words_to_numbers([_SPELLING.get(t, t) for t in spelled])
    # Numbers read in pairs: "twenty twenty six" -> 2026, "forty four seventy one" -> 4471.
    # Only two-digit pairs merge, so "14, 2026" and "3 30" stay apart on both sides.
    merged: list[str] = []
    for t in tokens:
        prev = merged[-1] if merged else ""
        if (t.isdigit() and prev.isdigit() and len(t) == 2 and len(prev) == 2 and not t.startswith("0")
                and not prev.startswith("0")):
            merged[-1] = prev + t
        else:
            merged.append(t)
    return [t.rstrip("#") for t in merged]


def edit_distance(ref: list[str], hyp: list[str]) -> int:
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1]


def wer(ref: str, hyp: str) -> float:
    r, h = normalize(ref), normalize(hyp)
    if not r:
        return 0.0 if not h else 1.0
    return edit_distance(r, h) / len(r)


def _contains(hay: list[str], needle: list[str]) -> bool:
    n = len(needle)
    if n == 0:
        return True
    return any(hay[i:i + n] == needle for i in range(len(hay) - n + 1))


def critical_hits(critical: list[str], hyp: str) -> list[bool]:
    """Which critical words or phrases appear, contiguously and normalised, in the hypothesis."""
    h = normalize(hyp)
    return [_contains(h, normalize(c)) for c in critical]


@dataclass
class CorpusScore:
    n: int = 0
    ref_words: int = 0
    edits: int = 0
    critical_total: int = 0
    critical_hit: int = 0
    utter_all_critical: int = 0
    exact: int = 0

    def add(self, ref: str, hyp: str, critical: list[str]) -> dict:
        r, h = normalize(ref), normalize(hyp)
        e = edit_distance(r, h)
        hits = critical_hits(critical, hyp)
        self.n += 1
        self.ref_words += len(r)
        self.edits += e
        self.critical_total += len(hits)
        self.critical_hit += sum(hits)
        self.utter_all_critical += int(all(hits))
        self.exact += int(r == h)
        return {"wer": (e / len(r)) if r else float(bool(h)), "critical_hits": hits, "all_critical": all(hits), "exact": r == h}

    @property
    def wer(self) -> float:
        return self.edits / self.ref_words if self.ref_words else 0.0

    @property
    def critical_accuracy(self) -> float:
        return self.critical_hit / self.critical_total if self.critical_total else 1.0

    @property
    def utterance_critical_rate(self) -> float:
        return self.utter_all_critical / self.n if self.n else 0.0


def percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank-with-interpolation percentile; q in [0, 100]."""
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    pos = (len(vals) - 1) * q / 100.0
    lo = int(pos)
    hi = min(lo + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (pos - lo)
