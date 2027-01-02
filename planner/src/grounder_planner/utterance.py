"""Deterministic reading of spoken requests: what kind of turn it is, which constraints it sets, and how a
correction merges with what was said before.

Nothing here calls a model. ``merge`` is the single place where "Actually, the one from November" keeps
"hosting" and drops "latest"; the conversation may ask the model to *phrase* the merged goal, but the
constraints themselves always come from here and are checked against the model's wording.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from .speech.base import is_stop_intent

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
DOC_TYPES = ("invoice", "invoices", "receipt", "bill", "statement", "file", "document", "note", "pdf")
LOCATIONS = ("Downloads", "Documents", "Desktop")
# Order selectors. "later"/"earlier" refine within a month; "latest"/"earliest" pick over everything.
ORDER_PATTERNS = (
    (r"\b(dated later|later in the month|later one|later-dated|the later)\b", "later"),
    (r"\b(dated earlier|earlier in the month|earlier one|earlier-dated|the earlier)\b", "earlier"),
    (r"\b(latest|newest|most recent|last)\b", "latest"),
    (r"\b(oldest|earliest|first)\b", "earliest"),
)
ACTION_PATTERNS = (
    (r"\b(rename|call it|call that|name it)\b", "rename"),
    (r"\b(delete|remove|trash|throw away)\b", "delete"),
    (r"\b(move|transfer)\b", "move"),
    (r"\b(send|email|e-mail)\b", "send"),
    (r"\b(overwrite|replace)\b", "overwrite"),
    (r"\b(write|note down|jot|put|enter|record)\b", "write"),
    (r"\b(find|locate|look for|look up|show me|which|what('s| is)|tell me|get|check)\b", "find"),
    (r"\bopen\b", "open"),
)
# Actions that change something the user would care about: they need an explicit request or a confirmation.
CONSEQUENTIAL = frozenset({"rename", "delete", "send", "overwrite", "move"})
CORRECTION_LEAD = re.compile(
    r"^\s*(actually|no[,.!]|no wait|nope|wait[,.]|i mean|i meant|sorry|instead|rather|not that|make it|change it|"
    r"oh[,.]? (actually|wait)|hmm)\b", re.I)
CORRECTION_ANY = re.compile(r"\b(instead|i mean|i meant|actually|rather than|not the)\b", re.I)
REFERENCE = re.compile(r"\b(it|that( one| file| invoice| total| amount)?|this( one| file)?|the one|same (one|file)|them)\b", re.I)
YES = re.compile(r"^\s*(yes|yeah|yep|yup|sure|ok(ay)?|go ahead|do it|confirm(ed)?|please do|that's (right|it)|correct)\b[\s\w,.!]*$", re.I)
NO = re.compile(r"^\s*(no|nope|don't|do not|never mind|leave it|not now)\s*[.!]*$", re.I)
_EXT = r"\.(?:pdf|txt|rtf|rtfd|md|png|jpe?g|zip|docx?|xlsx?|csv|pages|numbers|key)\b"
# A quoted name may hold any characters; an unquoted one may hold spaces only between capitalised or numeric
# words ("Murmurdesk Invoice Nov 2026.pdf"), so "the file is invoice_CRH-1.pdf" yields just the file name.
QUOTED_FILENAME = re.compile(r"[\"'“‘`]([^\"'“”‘’`\n]+?" + _EXT + r")[\"'”’`]", re.I)
FILENAME = re.compile(r"(?<![\w/.-])((?:[A-Z0-9][\w'&+()-]*\s+)*[\w'&+()-]+" + _EXT + r")")
BARE_FILENAME = re.compile(r"(?<![\w/.-])([\w+-][\w.+-]*" + _EXT + r")", re.I)
URL = re.compile(r"https?://[^\s'\"<>)]+")
MONEY = re.compile(r"\$\s?\d[\d,]*(?:\.\d{2})?")
_STOP_TOKENS = {"my", "the", "a", "an", "that", "this", "one", "from", "in", "of", "for", "me", "your", "find", "show",
                "rename", "get", "which", "is", "it", "to", "and", "with", "on", "at", "all", "our", "whats", "what"}


_ORDER_WORDS = {"latest", "newest", "recent", "most", "last", "oldest", "earliest", "first", "later", "earlier"}


@dataclass(frozen=True)
class Constraints:
    """The slots a request can set. Empty means "not said"; ``merge`` decides what carries forward."""

    action: str = ""
    category: tuple[str, ...] = ()  # content words that restrict the target ("hosting")
    doc_type: str = ""  # invoice, file, note ...
    month: str = ""
    order: str = ""  # latest | earliest | later | earlier
    new_name: str = ""
    location: str = ""
    target: str = ""  # a concrete item resolved from an earlier turn ("it" = this file)
    url: str = ""
    note: str = ""  # a document named as the destination of a write

    def record(self) -> dict[str, Any]:
        return {k: (list(v) if isinstance(v, tuple) else v) for k, v in asdict(self).items() if v}

    def selection(self) -> tuple[Any, ...]:
        """The part that picks *which* item: changing it means the earlier resolved target no longer applies."""
        return (self.category, self.doc_type, self.month, self.order)

    def required_terms(self) -> list[str]:
        """Words any phrasing of this goal must keep (used to validate a model rewrite)."""
        terms = list(self.category)
        for value in (self.month, self.new_name, self.target, self.url, self.note):
            if value:
                terms.append(value)
        if self.order in ("latest", "earliest", "later", "earlier"):
            terms.append({"latest": "latest", "earliest": "earliest", "later": "later", "earlier": "earlier"}[self.order])
        return terms

    def dropped_terms(self, text: str) -> list[str]:
        """Selection words a rewrite must not bring back: an order or month the merge dropped."""
        folded = text.casefold()
        orders = {"latest": r"\b(latest|newest|most recent)\b", "earliest": r"\b(earliest|oldest)\b",
                  "later": r"\blater\b", "earlier": r"\bearlier\b"}
        found = [word for word, pattern in orders.items() if word != self.order and re.search(pattern, folded)]
        months = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
                  "november", "december")
        found += [m for m in months if m != (self.month or "").casefold() and re.search(rf"\b{m}\b", folded)]
        return found


@dataclass(frozen=True)
class Parsed:
    text: str
    kind: str  # stop | yes | no | correction | command | fragment
    slots: Constraints = field(default_factory=Constraints)
    reference: bool = False  # uses "it"/"that one"/... to point at something earlier
    authorizes: frozenset[str] = frozenset()  # consequential actions the user explicitly asked for

    def record(self) -> dict[str, Any]:
        return {"kind": self.kind, "slots": self.slots.record(), "reference": self.reference,
                "authorizes": sorted(self.authorizes)}


def _clean_name(raw: str) -> str:
    name = raw.strip().strip("\"'“”‘’ ")
    name = re.sub(r"\s+(instead|please|then|now)\s*$", "", name, flags=re.I)
    name = re.sub(r"[.!?,;:]+$", "", name).strip().strip("\"'“”‘’ ")
    return name


def extract_new_name(text: str) -> tuple[str, str]:
    """The requested new name and the text with that name removed (so its words set no other slot)."""
    patterns = (
        r"\b(?:rename|call|name)\s+(?:it|that|this|that one|this one|the file|them)\s+(?:to\s+|as\s+)?(?P<name>[^.!?\n]+)",
        r"\brename\s+(?P<what>[^.!?\n]+?)\s+(?:to|as)\s+(?P<name>[^.!?\n]+)",
        r"\b(?:call|name)\s+(?:it|that|this)\s+(?P<name>[^.!?\n]+)",
    )
    for pattern in patterns:
        m = re.search(pattern, text, re.I)
        if m:
            name = _clean_name(m.group("name"))
            if name:
                return name, text[:m.start("name")] + text[m.end("name"):]
    return "", text


# A question about amounts across documents ("how much in total", "which has the highest total"): not a find of
# one document, so it keeps the user's own words and selects documents by type only.
AGGREGATE = re.compile(r"\b(how (much|many)|in total|totals?\b.*\b(all|every)|sum|add (up|together)|highest|lowest|"
                       r"largest|smallest|most|least|cheapest|biggest)\b", re.I)


def extract_slots(text: str) -> Constraints:
    new_name, rest = extract_new_name(text)
    low = rest.casefold()
    action = ""
    for pattern, name in ACTION_PATTERNS:
        if re.search(pattern, low):
            action = name
            break
    if new_name and not action:
        action = "rename"
    month = next((m for m in MONTHS if re.search(rf"\b{m.casefold()}\b", low)), "")
    order = next((name for pattern, name in ORDER_PATTERNS if re.search(pattern, low)), "")
    location = next((loc for loc in LOCATIONS if re.search(rf"\b{loc.casefold()}\b", low)), "")
    url_match = URL.search(rest)
    note_match = None
    if action == "write":
        note_match = BARE_FILENAME.search(rest)
    tokens = re.findall(r"[a-z][a-z'-]*", low)
    doc_type, category = "", []
    for i, tok in enumerate(tokens):
        if tok in DOC_TYPES:
            doc_type = "invoice" if tok == "invoices" else tok
            j = i - 1
            while j >= 0:
                word = tokens[j]
                if word in _STOP_TOKENS:
                    break
                if word in _ORDER_WORDS or word.capitalize() in MONTHS:
                    j -= 1
                    continue
                category.insert(0, word)
                j -= 1
            break
    if AGGREGATE.search(rest):
        category = []
    return Constraints(action=action, category=tuple(category), doc_type=doc_type, month=month, order=order,
                       new_name=new_name, location=location, url=url_match.group(0).rstrip(".,") if url_match else "",
                       note=note_match.group(1) if note_match else "")


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p for p in parts if p.strip()]


def parse(text: str, *, awaiting_confirmation: bool = False, awaiting_answer: bool = False) -> Parsed:
    """Classify one utterance and read its slots. Multi-sentence utterances merge left to right, so
    "Rename it X. No wait, call it Y instead." asks for Y."""
    stripped = text.strip()
    if is_stop_intent(stripped):
        return Parsed(text, "stop")
    if awaiting_confirmation and YES.match(stripped):
        return Parsed(text, "yes")
    if awaiting_confirmation and NO.match(stripped):
        return Parsed(text, "no")
    parts = sentences(stripped) or [stripped]
    slots = Constraints()
    kind = ""
    reference = False
    for index, part in enumerate(parts):
        s = extract_slots(part)
        reference = reference or bool(REFERENCE.search(extract_new_name(part)[1]))
        if index == 0:
            slots = s
            if CORRECTION_LEAD.match(part):
                kind = "correction"
            elif s.action:
                kind = "command"
            else:
                kind = "fragment"
        else:
            # a later sentence corrects the earlier one inside the same utterance
            slots = overlay(slots, s)
    if kind == "command" and CORRECTION_ANY.search(parts[0]) and not re.match(r"^\s*(find|rename|open|write|delete|send|show)\b", parts[0], re.I):
        kind = "correction"
    if kind == "fragment" and awaiting_answer:
        kind = "correction"
    authorizes = frozenset({slots.action} & CONSEQUENTIAL)
    if slots.action == "rename" and slots.new_name:
        authorizes = frozenset({"rename"})
    return Parsed(text, kind, slots, reference, authorizes)


def overlay(base: Constraints, new: Constraints) -> Constraints:
    """Plain overlay: every slot the new request sets replaces the old one."""
    values = {k: v for k, v in asdict(new).items() if v}
    return replace(base, **values)


def merge(base: Constraints, parsed: Parsed, refs: dict[str, str] | None = None) -> Constraints:
    """Carry constraints forward across turns.

    * A correction keeps everything it does not mention ("Actually, the one from November" keeps the category
      and the action). A new month replaces an absolute order ("latest"), because "the one from November" is
      instead of "the latest one"; a relative order ("later in the month") keeps the month.
    * A new command keeps the selection (category, month, order, location) unless it names its own, and takes
      its own action and name.
    * "it"/"that one" resolves to the item found in an earlier turn; a correction that changes the selection
      drops that item, since the user now means a different one.
    """
    refs = refs or {}
    new = parsed.slots
    if parsed.kind == "command":
        carried = replace(base, action="", new_name="", note="")
        if new.category or new.month or new.doc_type or new.order:
            # a command that names its own selection starts it afresh
            carried = replace(carried, category=(), doc_type="", month="", order="",
                              target=base.target if parsed.reference else "")
        merged = overlay(carried, new)
    else:  # correction / fragment / answer to a question
        merged = overlay(base, replace(new, action=new.action if new.action not in ("find",) or not base.action else ""))
    if new.month and not new.order and base.order in ("latest", "earliest"):
        merged = replace(merged, order="")
    if parsed.kind != "command" and new.order in ("latest", "earliest") and not new.month:
        merged = replace(merged, month="")
    if parsed.kind != "command" and merged.selection() != base.selection():
        merged = replace(merged, target="")
    if parsed.reference and refs.get("it") and (parsed.kind == "command" or merged.selection() == base.selection()):
        merged = replace(merged, target=refs["it"])
    return merged


def selection_phrase(c: Constraints) -> str:
    doc = c.doc_type or "file"
    noun = " ".join([*c.category, doc]).strip()
    if c.order in ("latest", "earliest"):
        noun = f"{c.order} {noun}"
    phrase = f"my {noun}"
    if c.month:
        phrase += f" from {c.month}"
        if c.order == "later":
            phrase += ", the one dated later in the month"
        elif c.order == "earlier":
            phrase += ", the one dated earlier in the month"
    elif c.order in ("later", "earlier"):
        phrase += f", the {c.order} one"
    return phrase


def goal_text(c: Constraints, *, raw: str = "", context: list[str] | None = None) -> str:
    """The planner goal for merged constraints. Find and rename have templates; anything else keeps the user's
    own words, followed by what the conversation knows (resolved references, earlier results)."""
    where = f" in {c.location}" if c.location else ""
    lines: list[str] = []
    if c.url:
        lines.append(raw.strip() or "Continue.")  # a web task keeps the user's own words (and its URL)
    elif c.action == "find" and (c.category or c.doc_type or c.month) and not AGGREGATE.search(raw or ""):
        lines.append(f"Find {selection_phrase(c)}{where} and tell me which file it is. Read the file contents if the "
                     "names and dates do not settle it. If more than one file fits, do not pick one: ask me which one "
                     "and name the candidates.")
    elif c.action == "rename" and c.new_name:
        what = f"the file {c.target} ({selection_phrase(c)})" if c.target else selection_phrase(c)
        lines.append(f"{'In ' + c.location + ', r' if c.location else 'R'}ename {what} to {c.new_name}, keeping its "
                     f"extension. Check that it is the right file before and after. If a file with that name already "
                     "exists, do not overwrite it or pick another name: tell me about the collision. If more than one "
                     "file fits, ask me which one.")
    else:
        lines.append(raw.strip() or "Continue.")
        if c.location and c.location.casefold() not in raw.casefold():
            lines.append(f"The files are in {c.location}.")
    lines += [line for line in (context or []) if line]
    return "\n".join(lines)


def references_in(answer: Any) -> dict[str, Any]:
    """Items a turn's answer mentions, for later "it"/"that total": file names, money amounts, URLs."""
    text = answer if isinstance(answer, str) else ("" if answer is None else str(answer))
    quoted = [m.group(1).strip() for m in QUOTED_FILENAME.finditer(text)]
    unquoted = [m.group(1).strip() for m in FILENAME.finditer(QUOTED_FILENAME.sub(" ", text))]
    files = list(dict.fromkeys(quoted + unquoted))
    amounts = list(dict.fromkeys(m.group(0).replace(" ", "") for m in MONEY.finditer(text)))
    return {"files": files, "amounts": amounts}
