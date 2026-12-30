"""Goal-derived postconditions: what a ``completed`` finish must have shown.

The goal's task sentence is parsed into intents: a kind (replace, append, type, create, rename, copy, move, extract,
save, save_as, set, select, edit, compute, navigate, submit) with its target and text. A completed finish is allowed
only when every intent is met by a verified change of the matching kind, on that target, and the document-side
facts agree (the document text at finish, the text before the change, whether a save saved changes). A goal with no
recognised intent never ends as completed: it is answered from evidence, or blocked.

The rules are about verbs and sentence shapes, never about apps or tasks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..procedures.macros import norm_label

TEXT_CHANGES = ("replace_text", "type_into", "append_text", "copy_text")
QUOTED = r"""['"‘“]([^'"’”]+)['"’”]"""
FILE = r"([\w.-]+\.[A-Za-z0-9]{1,5})\b"
SENTENCE_END = r"(?=\s+(?:and|then)\s+(?:save|press|close|keep|leave)\b|[,;]|\s*$|\.\s|\.$)"


@dataclass
class Intent:
    kind: str
    target: str = ""  # the item or file the change is on
    old: str = ""  # replace: the passage that must be gone
    new: str = ""  # the text or name that must be there
    exact: bool = False  # the document must read exactly ``new``
    line: bool = False  # replace one line: every other line stays

    def label(self) -> str:
        bits = [self.kind] + [f"{k}={v!r}" for k, v in (("target", self.target), ("old", self.old), ("new", self.new)) if v]
        return " ".join(bits)


@dataclass
class Facts:
    """What the run showed: the verified steps, and the document text before the first change and at finish."""
    steps: list[Any] = field(default_factory=list)  # SkillResult-like: .skill .args .ok .verified .evidence .data
    doc_before: str | None = None
    doc_after: str | None = None
    web: bool = False
    screen: list[str] | None = None  # the texts a fresh snapshot at finish shows (None: not taken)
    dialog_open: bool | None = None  # that snapshot shows a dialog waiting for OK or Cancel
    aliases: dict[str, list[str]] = field(default_factory=dict)  # spoken phrase -> the labels it names (voice only)


def _clean(s: str) -> str:
    return s.strip().strip(".").strip()


def goal_intents(core: str, web: bool = False, spoken: bool = False) -> list[Intent]:
    """The intents of a goal's task sentence (``goal_core``). Order follows the sentence. ``spoken`` adds the short
    shapes people say to a voice assistant (quit an app, open a named item, read a named item, turn a setting on)."""
    g = " ".join(core.split())
    out: list[Intent] = []

    def add(intent: Intent) -> None:
        if not any(i.kind == intent.kind and i.target == intent.target and i.new == intent.new for i in out):
            out.append(intent)

    # replace: a line, every occurrence of a word, or the whole content
    for m in re.finditer(r"\breplace (?:the line|the text|the passage) (.+?) (?:in [\w.-]+ )?with\b", g, re.I):
        add(Intent("replace", old=_clean(m.group(1)), line=True))
    for m in re.finditer(r"\breplace every occurrence of (?:the word |the text )?(\S+) with (\S+?)(?=[\s,.;]|$)", g, re.I):
        add(Intent("replace", old=_clean(m.group(1)), new=_clean(m.group(2))))
    for m in re.finditer(r"\breplace (?:its|the|the entire|all)\b[^.]*?\bcontent\b[^.]*? with exactly (.+?)" + SENTENCE_END, g, re.I):
        add(Intent("replace", new=_clean(m.group(1)).strip("'\""), exact=True))
    if re.search(r"\breplace\b", g, re.I) and not any(i.kind == "replace" for i in out) \
            and not re.search(r"\bmust replace\b|\bto replace\b", g, re.I):
        add(Intent("replace"))
    # typing, prepending and appending text
    for m in re.finditer(r"\btype (?:exactly )?" + QUOTED, g, re.I):
        add(Intent("type", new=m.group(1)))
    at_start = r"(?:at the (?:very )?(?:top|start|beginning)(?: of [\w.-]+)?|as the (?:new )?first line|before the first line|above the first line)"
    for m in re.finditer(r"\bprepend (?:the line |the text |a line |the )?(?:" + QUOTED + r"|(.+?))(?= to\b| at\b| in\b|[,;]|\s*$|\.\s|\.$)", g, re.I):
        add(Intent("prepend", new=_clean(m.group(1) or m.group(2) or "")))
    for m in re.finditer(r"\b(?:add|insert|put|write) (?:the line |the text |a (?:new )?line |the )?(?:" + QUOTED + r"|(.+?)) " + at_start, g, re.I):
        add(Intent("prepend", new=_clean(m.group(1) or m.group(2) or "")))
    if re.search(r"\bprepend\b|\b(?:add|insert|put|write)\b[^.]*?" + at_start, g, re.I) and not any(i.kind == "prepend" for i in out):
        add(Intent("prepend"))
    if not any(i.kind == "prepend" for i in out):  # a line added at the start is a prepend, not an append
        for m in re.finditer(r"\b(?:append|add) (?:the |a |one )?(?:line|sentence|text) " + QUOTED, g, re.I):
            add(Intent("append", new=m.group(1)))
        if re.search(r"\bappend\b|\badd (?:a|the|one) (?:new )?line\b", g, re.I) and not any(i.kind == "append" for i in out):
            add(Intent("append"))
    if re.search(r"\bwrite (?:them|it|the \w+)? ?into\b", g, re.I):
        add(Intent("type"))
    # a computed value written into the document
    if re.search(r"\badd up\b|\bthe sum\b|\bsum of\b|\btotal of\b|\bthe difference\b|\bcount (?:of|the)\b.*\b(?:write|replace|type)\b", g, re.I) \
            and any(i.kind in ("replace", "type", "append", "prepend") for i in out):
        add(Intent("compute"))
    # items
    for m in re.finditer(r"\brename (?:the )?(.+?) to " + FILE, g, re.I):
        add(Intent("rename", target=_clean(m.group(1)), new=m.group(2)))
    for m in re.finditer(r"\b(copy|move) (?!the (?:text|line|value|code)\b)" + FILE + r" (?:from [\w .-]+? )?(?:into|to)\b", g, re.I):
        add(Intent(m.group(1).lower(), target=m.group(2)))
    for m in re.finditer(r"\bextract " + FILE, g, re.I):
        add(Intent("extract", target=m.group(1)))
    for m in re.finditer(r"\b(?:create|add|make)\b(?: (?:a|an|one|the))?(?: new)?(?: [\w-]+){0,3}? (?:named|titled|called) "
                         r"(.+?)" + r"(?= to\b| for\b| with\b| in\b|[,;]|\s*$|\.\s|\.$)", g, re.I):
        add(Intent("create", new=_clean(m.group(1)).strip("'\"")))
    for m in re.finditer(r"\bleave (?:that|the|it)?\s*(?:file|item|row)? ?(?:selected|highlighted)\b", g, re.I):
        sel = re.search(r"\bfind " + FILE, g, re.I)
        add(Intent("select", target=sel.group(1) if sel else ""))
    # documents
    for m in re.finditer(r"\b(?:save (?:it|the \w+|them)? ?as|export\b[^.]*?\bnamed) " + FILE, g, re.I):
        add(Intent("save_as", new=m.group(1)))
    if re.search(r"\bsav(?:e|ing)\b(?! (?:it |the \w+ |them )?as\b)", g, re.I):
        add(Intent("save"))
    if not web and re.search(r"\b(?:flip|rotate|crop|resize|markup|arrow|font|convert|make (?:it )?plain|bold|italic|underline)\b", g, re.I):
        add(Intent("edit"))
    # settings
    if not web and re.search(r"\b(?:change|set|move|switch|turn)\b[^.]*\bto\b(?! the folder)", g, re.I) and not any(
            i.kind in ("rename", "copy", "move", "replace", "save_as") for i in out):
        to = re.search(r"\b(?:change|set|switch|turn)\b[^.]*?\bto\s+(?:" + QUOTED + r"|(.+?))" + SENTENCE_END, g, re.I)
        value = _clean((to.group(1) or to.group(2) or "")) if to else ""
        # a description ("a font other than the default") is no value the screen can show
        literal = 0 < len(value) <= 40 and not re.match(r"(?:a|an|any|another|some|the|one|its|their)\b", value, re.I)
        add(Intent("set", new=value if literal else ""))
    if not web and re.search(r"\bwith a (?:due )?date\b|\bdue date\b|\bfor \d{1,2}:\d{2}\b", g, re.I):
        add(Intent("set"))
    # display goals on the desktop: a window or file brought up
    if not web and not out and re.search(r"^(?:\w+ )?(?:show|open|bring up|switch to)\b", g, re.I):
        add(Intent("navigate"))
    if spoken:
        _spoken_intents(g, web, out, add)
    # web outcomes
    if web:
        if re.search(r"\badd\b[^.]*\bto (?:my |the )?cart\b|\bsend\b[^.]*\bmessage\b|\bdownload\b|\bsubmit\b|\bplace (?:the |an )?order\b", g, re.I):
            add(Intent("submit"))
        elif re.search(r"^(?:\w+ )?(?:open|find|jump to|go to|show|navigate to)\b|\bopen (?:its|the|that) page\b", g, re.I):
            add(Intent("navigate"))
    return out


REQUEST_ARGS = {"app", "query", "question", "goal"}
SPOKEN_GLUE = {"the", "a", "an", "my", "me", "our", "your", "this", "that", "app", "application", "window", "settings",
               "setting", "pane", "page", "please", "up", "of", "for", "in", "on"}
NOT_AN_APP = r"(?:tab|tabs|window|windows|dialog|it|this|that|the (?:tab|window|dialog|document|file|popup))"


def _words(text: str) -> list[str]:
    text = re.sub(r"&(?=\w+=)", " ", text)  # a URL query's "&go=" separates words ("eiffel+tower&go=Go")
    words = (w.strip("'") for w in re.findall(r"[\w'&]+", text.casefold().replace("\u2019", "'")))
    return [w for w in words if w and w not in SPOKEN_GLUE]


SPOKEN_FOLDERS = r"(?:desktop|documents|downloads|pictures|photos|music|movies|videos|home)"


def _spoken_item(x: str) -> str:
    x = re.sub(r"^(?:the|my|a|an)\s+", "", x.strip(), flags=re.I)
    return _clean(re.sub(r"\s+(?:file|document|doc|folder)$", "", x, flags=re.I))


def _spoken_files(t: str) -> list[Intent]:
    """What a spoken file, folder, note or reminder request asks for (desktop only). These short shapes say neither
    quotes nor paths, so the written-goal patterns above misread them ("move invoice to the desktop" is no setting)."""
    file_noun = r"(?:file|document|doc|folder)"
    place = r"(?:\s+(?:on|in|inside|into|to)\s+(?:the\s+|my\s+)?(?:" + SPOKEN_FOLDERS + r"|here|this folder)(?:\s+folder)?)?"
    m = re.match(r"^(?:rename|re-name)\s+(?P<x>.+?)\s+(?:to|as|into)\s+(?P<y>.+)$", t, re.I) \
        or re.match(r"^(?:change|switch)\s+the\s+name\s+of\s+(?P<x>.+?)\s+to\s+(?P<y>.+)$", t, re.I)
    if m:
        return [Intent("rename", target=_spoken_item(m.group("x")), new=_clean(m.group("y")))]
    m = re.match(r"^(?:make|create)\s+(?:a\s+)?(?:copy|duplicate)\s+of\s+(?P<x>.+)$|^duplicate\s+(?P<y>.+)$", t, re.I)
    if m:
        return [Intent("copy", target=_spoken_item(m.group("x") or m.group("y")))]
    m = re.match(r"^(?P<v>copy|move|put|drop)\s+(?P<x>.+?)\s+(?:to|into|in|onto|on)\s+(?P<y>.+)$", t, re.I)
    if m and (m.group("v").lower() in ("copy", "move") or re.search(SPOKEN_FOLDERS + r"(?:\s+folder)?$|\bfolder$", m.group("y"), re.I)):
        return [Intent("copy" if m.group("v").lower() == "copy" else "move", target=_spoken_item(m.group("x")))]
    m = re.match(r"^(?:make|create|add|set up|start)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?folder\s+(?:called|named|for)\s+(?P<n>.+?)" + place + "$", t, re.I) \
        or re.match(r"^(?:make|create|add|set up|start)\s+(?:me\s+)?(?:a|an)\s+(?:new\s+)?(?P<n>[\w '&.-]+?)\s+folder" + place + "$", t, re.I)
    if m:
        return [Intent("create", new=_clean(m.group("n")))]
    m = re.match(r"^(?:make|create|write|start)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?(?:text\s+)?(?:file|document)\s+(?:called|named)\s+(?P<n>[\w '&.-]+?)"
                 + place + r"\s+(?:that says|saying|with|containing|that reads)\s+(?P<x>.+)$", t, re.I)
    if m:
        return [Intent("create", new=_clean(m.group("n"))), Intent("append", new=_clean(m.group("x")))]
    m = re.match(r"^(?:make|take|write|create|add|jot down|start)\s+(?:me\s+)?(?:a\s+)?(?:new\s+|quick\s+)?note\s*"
                 r"(?:that says|saying|that reads|to say|reading|:|-|that)?\s+(?P<x>.+)$", t, re.I) \
        or re.match(r"^(?:remind me to|remember to|set a reminder to|add a reminder to|make a reminder to)\s+(?P<x>.+)$", t, re.I) \
        or re.match(r"^(?:add|put)\s+(?P<x>.+?)\s+(?:to|on|in)\s+(?:my\s+|the\s+)?(?:reminders|reminder list|notes)$", t, re.I) \
        or re.match(r"^open\s+(?:the\s+)?(?:notes|reminders)(?: app)?\s+and\s+(?:add|write|put)\s+(?P<y>.+)$", t, re.I)
    if m:
        return [Intent("create", new=_clean(m.group("x") if "x" in m.groupdict() and m.group("x") else m.group("y")))]
    m = re.match(r"^open\s+(?:the\s+|my\s+)?(?P<n>[\w '&-]+\.[a-z0-9]{2,4})\s+and\s+(?:add|write|put)\s+(?P<x>.+)$", t, re.I)
    if m:
        return [Intent("navigate", target=_clean(m.group("n"))), Intent("append", new=_clean(m.group("x")))]
    m = re.match(r"^(?:find|locate|look for|search for|where is|where's)\s+(?:the\s+|my\s+)?" + file_noun + r"\s+(?:called|named)\s+(?P<n>.+)$", t, re.I) \
        or re.match(r"^(?:find|locate|look for|search for|where is|where's)\s+(?:the\s+|my\s+)?(?P<n>[\w '&.-]+?)\s+" + file_noun + "$", t, re.I)
    if m:
        return [Intent("select", target=_clean(m.group("n")))]
    m = re.match(r"^(?:open|show(?: me)?|pull up|bring up|take me to|go to|get me|jump to|navigate to)\s+(?:the\s+|my\s+)?(?P<f>"
                 + SPOKEN_FOLDERS + r")(?:\s+folder)?(?:\s+(?:in|with)\s+(?:finder|file explorer|explorer|files))?$", t, re.I)
    if m:
        f = m.group("f").lower()
        return [Intent("navigate", target={"photos": "pictures"}.get(f, f))]
    m = re.match(r"^(?:open|show me|bring up|pull up)\s+(?:the\s+|my\s+)?" + file_noun + r"\s+(?:called|named)\s+(?P<n>.+?)(?:\s+(?:in|with)\s+[\w ]+)?$", t, re.I) \
        or re.match(r"^(?:open|show me|bring up|pull up)\s+(?:the\s+|my\s+)?(?P<n>[\w '&-]+\.[a-z0-9]{2,4})(?:\s+(?:in|with)\s+[\w ]+)?$", t, re.I)
    if m:
        return [Intent("navigate", target=_clean(m.group("n")))]
    return []


def _spoken_intents(g: str, web: bool, out: list[Intent], add: Any) -> None:
    t = g.strip().rstrip(".!?")
    files = [] if web else _spoken_files(t)
    if files:
        out[:] = []
        for i in files:
            add(i)
        return
    if not web:
        # a web lookup asked from the desktop: the page the browser lands on must show what was asked for (its
        # address carries the query: ".../search?q=banana+bread", ".../maps/search/paris")
        m = (re.match(r"^(?:look up|search(?: the web| online| google| bing)? for|google|bing)\s+(?P<x>.+?)"
                      r"(?:\s+on\s+(?:the web|google|bing|wikipedia|youtube|amazon|ebay|reddit))?$", t, re.I)
             or re.match(r"^(?:show me|find|where is|where's)\s+(?P<x>.+?)\s+on\s+(?:a |the )?map$", t, re.I)
             or re.match(r"^(?:directions|how do i get|how to get|get me directions)\s+(?:to|for)\s+(?P<x>.+?)$", t, re.I))
        if m:
            out[:] = []
            add(Intent("navigate", target=_clean(re.sub(r"^(?:the|a|an|some)\s+", "", m.group("x").strip(), flags=re.I))))
            return
    m = re.match(r"^(?:close|quit|exit|shut down)\s+(?!" + NOT_AN_APP + r"$)(?P<x>.+?)$", t, re.I)
    if m and not web and not re.search(r"\btab\b", t, re.I):
        add(Intent("quit", target=_clean(m.group("x"))))
        return
    m = re.search(r"\b(?:what's|what is|whats|read(?: me)?|tell me what's)\s+(?:on|in)\s+(?:my|the)\s+(?P<x>[\w' ]+?)$"
                  r"|\bwhat does (?:my|the) (?P<y>[\w' ]+?) say$", t, re.I)
    if m:
        add(Intent("answer_from", target=_clean(m.group("x") or m.group("y"))))
        return
    if not web and re.search(r"\b(?:dark|light) (?:mode|theme)\b|^(?:turn|switch) (?:on|off)\b|\bturn (?:it |the \w+ )?(?:on|off|up|down)\b"
                             r"|^(?:enable|disable|mute|unmute)\b", t, re.I) and not any(i.kind == "set" for i in out):
        add(Intent("set"))
    elif not web and not any(i.kind == "set" for i in out) and _names_a_setting(t):
        # "use 24-hour time", "make the key repeat rate as fast as it goes": a change to a known setting
        out[:] = [i for i in out if i.kind != "navigate"]
        add(Intent("set"))
    for i in out:
        if i.kind == "set" and i.new:
            i.new = re.sub(r"\s*(?:percent|%)$", "", i.new, flags=re.I)  # "35 percent" is shown as 35
            i.new = re.sub(r"\s+(?:mode|theme)$", "", i.new, flags=re.I)  # "dark mode" is shown as Dark
    m = re.match(r"^(?:\w+ )?(?:open|show(?: me)?|bring up|pull up|take me to|go to|switch to)\s+(?P<x>.+?)$", t, re.I)
    if m and not web:
        for i in out:
            if i.kind == "navigate" and not i.target:
                i.target = _clean(m.group("x"))


def _names_a_setting(t: str) -> bool:
    from ..assistant.steps import norm, setting_match  # the settings index; imported late (no import cycle)
    n = norm(t)
    if re.match(r"^(?:open|go to|take me to|bring up|pull up|show me the|where (?:is|are))\b", n) \
            or re.search(r"\b(?:settings|preferences|pane)$", n):
        return False
    return setting_match(n, "macos") is not None or setting_match(n, "windows") is not None


def _shown(target: str, facts: Facts, names: Iterable[str] | None = None, evidence_only: bool = False) -> bool:
    """Every content word of ``target`` is in what a verified step acted on or showed (its arguments and evidence).
    Arguments that only repeat the request (the app it named, the question it asked) are not evidence: an open of
    "my X" that lands on another window, or a read whose query names X, shows nothing about X."""
    want = _words(target)
    seen = " ".join(" ".join(str(v) for k, v in r.args.items() if k not in REQUEST_ARGS and not evidence_only) + " " + str(r.evidence) + " " + " ".join(getattr(r, "texts", []) or [])
                    for r in facts.steps if r.ok and r.verified is True and (names is None or r.skill in names))
    have = set(_words(seen)) | {w.rstrip("s") for w in _words(seen)}
    if not want:
        return False
    if all(w in have or w.rstrip("s") in have for w in want):
        return True
    if _squashed_match(want, _words(seen)):
        return True
    # a phrase the alias table (or a confirmed ask) maps to a label: that label shown stands for the phrase
    for phrase, labels in facts.aliases.items():
        pw = _words(phrase)
        if pw and all(w in want for w in pw):
            rest = [w for w in want if w not in pw]
            if all(w in have or w.rstrip("s") in have for w in rest) and any(
                    _words(lab) and all(w in have for w in _words(lab)) for lab in labels):
                return True
    return False


def _squashed_match(want: list[str], seen: list[str]) -> bool:
    """Names that differ only in spacing are the same name: speech writes "text edit" for TextEdit and "power point"
    for PowerPoint, and a label may be split the other way. The whole target, spaces removed, must equal one seen
    word or a run of up to three adjacent seen words joined."""
    squash = "".join(want)
    if len(squash) < 4:
        return False
    if len(want) > 1 and squash in seen:
        return True
    return any("".join(seen[i:i + n]) == squash for n in (2, 3) for i in range(len(seen) - n + 1))


def _verified(facts: Facts, names: Iterable[str]) -> list[Any]:
    names = tuple(names)
    return [r for r in facts.steps if r.ok and r.verified is True and r.skill in names]


def _same(a: str, b: str) -> bool:
    return norm_label(a) == norm_label(b)


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.replace("\r", "\n").split("\n") if ln.strip()]


def _replace_kind(r: Any) -> bool:
    if r.skill == "replace_text":
        return True
    if r.skill == "type_into":
        return r.args.get("replace") is not False
    if r.skill == "copy_text":
        return r.args.get("new_item") is False
    return False


def unmet(intents: list[Intent], facts: Facts) -> list[str]:
    """Why a completed finish is not shown yet, one reason per unmet intent ([] = every intent is met)."""
    if not intents:
        return ["the goal's change could not be identified, so a completed finish cannot be checked; finish "
                "answered with what was read, or report_blocked"]
    why: list[str] = []
    doc = facts.doc_after
    text_changes = _verified(facts, TEXT_CHANGES)
    last_change = max((i for i, r in enumerate(facts.steps) if r.ok and r.verified is True
                       and r.skill not in ("save", "save_as", "compute", "read_value", "read_rows")
                       and getattr(r, "kind", "act") != "read"), default=-1)
    for it in intents:
        if it.kind == "replace":
            if not any(_replace_kind(r) for r in text_changes):
                why.append("the goal replaces text, but no replacement is verified (an append or a new item is not "
                           "a replacement): use replace_text")
                continue
            if doc is None:
                why.append("the document could not be read to confirm the replacement")
                continue
            if it.old:
                pat = (r"\b" + re.escape(it.old) + r"\b") if it.old[0].isalnum() and it.old[-1].isalnum() else re.escape(it.old)
                if re.search(pat, doc, re.I):
                    why.append(f"the document still contains {it.old!r}")
                    continue
            if it.new and it.exact and doc.strip().rstrip(".") != it.new.strip().rstrip("."):
                why.append(f"the document does not read exactly {it.new!r} (it reads {doc.strip()[:60]!r})")
                continue
            if it.new and not it.exact and it.new.casefold() not in doc.casefold():
                why.append(f"the document does not contain {it.new!r}")
                continue
            if it.line and facts.doc_before is not None:
                before, after = _lines(facts.doc_before), _lines(doc)
                if len(after) != len(before):
                    why.append(f"replacing {it.old!r} changed the document from {len(before)} to {len(after)} lines: "
                               "only that line may change")
        elif it.kind in ("type", "append"):
            kinds = text_changes if it.kind == "type" else [r for r in text_changes if not _replace_kind(r) or r.skill == "append_text"]
            if not kinds:
                why.append(f"no verified {'typing' if it.kind == 'type' else 'append'} into the document")
            elif it.new and (doc is None or it.new.casefold() not in doc.casefold()):
                why.append(f"the document does not contain {it.new!r}")
        elif it.kind == "prepend":
            if not text_changes:
                why.append("no verified change puts the text at the start of the document")
            elif doc is None:
                why.append("the document could not be read to confirm the new first line")
            else:
                after = _lines(doc)
                new = _lines(it.new) if it.new else []
                if new and [ln.casefold() for ln in after[:len(new)]] != [ln.casefold() for ln in new]:
                    why.append(f"the document does not start with {it.new!r} (its first line is "
                               f"{(after[0] if after else '')[:60]!r})")
                elif facts.doc_before is not None:
                    before = _lines(facts.doc_before)
                    rest = after[len(new):] if new else after[len(after) - len(before):]
                    if [ln.casefold() for ln in rest] != [ln.casefold() for ln in before] or (not new and len(after) <= len(before)):
                        why.append("the original lines did not stay unchanged below the new first line "
                                   f"({len(before)} before, {len(rest)} below it now)")
        elif it.kind == "compute":
            results = [str(r.data.get("result")) for r in facts.steps if r.skill == "compute" and r.ok and "result" in r.data]
            if not results:
                why.append("the goal needs a computed value: use compute (the planner does the arithmetic) and write "
                           "its result")
            elif doc is None or not any(re.search(r"(?<![\d.])" + re.escape(v) + r"(?![\d.])", doc) for v in results):
                why.append(f"the document does not hold the computed value ({', '.join(results)})")
        elif it.kind == "save":
            saves = [i for i, r in enumerate(facts.steps) if r.ok and r.verified is True and r.skill in ("save", "save_as")]
            if not saves:
                why.append("the goal asks to save, and no save is verified")
            elif saves[-1] < last_change:
                why.append("a change was made after the last save: save again")
        elif it.kind == "save_as":
            if not any(r.args.get("path", "").replace("\\", "/").rsplit("/", 1)[-1].casefold() == it.new.casefold()
                       for r in _verified(facts, ("save_as",))):
                why.append(f"no verified save_as of {it.new!r}")
        elif it.kind == "edit":
            # the document side: a save that saved changes, or a step that saw the document turn edited
            if not any(r.data.get("had_changes") for r in _verified(facts, ("save", "save_as"))) and not any(
                    "unsaved changes" in r.evidence and "now shows" in r.evidence for r in facts.steps if r.verified is True):
                why.append("the document shows no change: nothing was edited (a save with nothing to save is not "
                           "an edit)")
        elif it.kind == "rename":
            if not any(_same(r.args.get("new_name", ""), it.new) for r in _verified(facts, ("rename",))):
                why.append(f"no verified rename to {it.new!r}")
        elif it.kind in ("copy", "move"):
            skill = "copy_files" if it.kind == "copy" else "move_item"
            items = [r for r in _verified(facts, (skill, "copy_files", "move_item"))]
            if not any(it.target.casefold() in str(r.args.get("item") or r.args.get("items") or "").casefold() for r in items):
                why.append(f"no verified {it.kind} of {it.target!r}")
        elif it.kind == "extract":
            if not any(it.target.casefold() in str(r.args.get("item", "")).casefold() for r in _verified(facts, ("context_menu_select",))):
                why.append(f"no verified extract of {it.target!r}")
        elif it.kind == "create":
            made = _verified(facts, ("create_new",))
            named = [r for r in made if _same(r.args.get("name", ""), it.new)] or (
                made and [r for r in _verified(facts, ("rename", "type_into")) if _same(str(r.args.get("new_name") or r.args.get("text") or ""), it.new)])
            if not named:
                why.append(f"no verified new item named {it.new!r}")
        elif it.kind == "set":
            sets = [i for i, r in enumerate(facts.steps) if r.ok and r.verified is True
                    and r.skill in ("select_option", "toggle", "type_into", "press_buttons", "click")]
            if not _verified(facts, ("select_option", "toggle", "type_into", "press_buttons")):
                why.append("no setting change is verified")
            elif facts.dialog_open:
                why.append("a dialog is still open (OK and Cancel): press OK to commit the setting, then read it back")
            elif it.new and facts.screen is not None:
                # the value must be read back after the dialog that held it closed, not inside it
                closed = max([i for i, r in enumerate(facts.steps) if r.ok and i > sets[-1] and r.skill in ("click", "press_buttons")
                              and re.search(r"\b(?:ok|apply|cancel|close|save|done)\b", " ".join(
                                  str(v) for v in r.args.values() if isinstance(v, (str, list))), re.I)], default=sets[-1])
                reads = [t for r in facts.steps[closed + 1:] if r.ok and r.skill in ("read_value", "read_rows")
                         for t in (*getattr(r, "texts", []), str(r.evidence))]
                want = it.new.casefold()
                if not any(want in str(t).casefold() for t in [*facts.screen, *reads]):
                    why.append(f"{it.new!r} is not shown after the setting was committed: read the setting back "
                               "(read_value or read_rows) once its dialog is closed, then finish")
        elif it.kind == "select":
            if not any(not it.target or it.target.casefold() in str(r.args.get("item", "")).casefold()
                       for r in _verified(facts, ("find_and_select",))):
                why.append(f"{it.target or 'the item'} is not verified as selected (find_and_select)")
        elif it.kind == "quit":
            if not any(_shown(it.target, Facts(steps=[r])) for r in _verified(facts, ("quit_app",))):
                why.append(f"{it.target!r} is not shown to have quit (closing a window is not quitting the app)")
        elif it.kind == "answer_from":
            if not _shown(it.target, facts, ("read_value", "read_rows")):
                why.append(f"nothing was read from {it.target!r}: the answer must come from that item")
        elif it.kind == "navigate" and it.target:
            # what is shown, not what was clicked: a selected row whose pane did not open shows nothing
            if not _shown(it.target, facts, evidence_only=True):
                why.append(f"{it.target!r} is not shown: no verified step opened or showed it")
        elif it.kind in ("navigate", "submit"):
            if not any(str(r.evidence).startswith("navigated to") or r.skill in ("open_page", "press_buttons", "open_app", "open_file")
                       for r in facts.steps if r.ok and r.verified is True):
                why.append("no verified navigation or submission")
    return why


__all__ = ["Facts", "Intent", "goal_intents", "unmet"]
