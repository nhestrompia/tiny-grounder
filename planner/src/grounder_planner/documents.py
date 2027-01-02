"""Multi-document reading for the compact planner: open each candidate document once, keep what it said.

A small model cannot keep track of a dozen PDFs opened one by one, so the planner does the iteration itself, with
the same MCP tools any agent has (no server change):

    act [click <Finder row>, key CMD+O]  ->  open <App>  (checked: the window shows exactly this file)
    ->  ocr (Preview) or the text area's value (TextEdit)  ->  act key CMD+W  ->  snapshot the folder again

Quick Look is never used: its panel exposes no text and sometimes does not close (Step 3 report).

What a document said is kept in a ``DocumentMemory`` that outlives one planner session, so later turns of a
conversation reuse it ("Actually, the one from November" reads nothing again). Each record is bounded (a title,
up to a few labelled fields, a few content lines) and keyed by file name, so the same file is never shown twice.

``Selection`` is what the goal asks for (content words, a month, latest/earliest). ``fit_report`` matches the
records against it and states the evidence plainly: which documents fit, which is newest, or that several fit and
the user must choose. The model still makes the decision (finish, ask or read more); the planner only aggregates.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable
from urllib.parse import unquote

from .client import Receipt

MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december")
MONTH_INDEX = {m: i for i, m in enumerate(MONTHS, start=1)} | {m[:3]: i for i, m in enumerate(MONTHS, start=1)}
# Extensions the reader opens, and the app that shows their text.
READERS = {"pdf": "Preview", "txt": "TextEdit", "rtf": "TextEdit"}
DOC_EXT = re.compile(r"\.([A-Za-z0-9]{1,5})$")
FILE_NAME = re.compile(r"\.(pdf|txt|rtf|rtfd|md|png|jpe?g|zip|csv|docx?|xlsx?|pages|numbers|key|odt|html?)$", re.I)
ORDER_WORDS = {"latest": "latest", "newest": "latest", "most recent": "latest", "last": "latest", "recent": "latest",
               "earliest": "earliest", "oldest": "earliest", "first": "earliest"}
# Words of a find/rename request that say what to do, not what the document is about.
GENERIC = {
    "find", "tell", "which", "file", "files", "it", "is", "me", "my", "the", "a", "an", "in", "from", "of", "to", "and",
    "or", "for", "with", "show", "open", "read", "contents", "content", "names", "name", "dates", "date", "settle",
    "document", "documents", "folder", "rename", "keeping", "extension", "check", "right", "before", "after", "report",
    "answer", "what", "say", "says", "look", "get", "give", "list", "one", "only", "exactly", "please", "this", "that",
    "there", "where", "copy", "into", "put", "write", "note", "save", "then", "all", "each", "every", "any", "total",
    "sum", "amount", "number", "value", "how", "much", "many", "do", "does", "not", "if", "than", "more", "pick", "ask",
    "candidates", "fits", "fit", "be", "are", "was", "has", "have", "its", "their", "on", "at", "by", "as", "about",
    "latest", "newest", "most", "recent", "last", "earliest", "oldest", "first", "year", "month", "day", "downloads",
    "desktop", "documents", "finder", "window", "app", "you", "your", "i", "we", "our", "us", "so", "can", "could",
}
DATE_PATTERNS = (
    (re.compile(r"\b(\d{1,2})\s+(" + "|".join(MONTHS) + r"|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.?,?\s+(20\d\d)\b", re.I), "dmy"),
    (re.compile(r"\b(" + "|".join(MONTHS) + r"|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.?\s+(\d{1,2}),?\s+(20\d\d)\b", re.I), "mdy"),
    (re.compile(r"\b(20\d\d)-(\d{2})-(\d{2})\b"), "iso"),
)
MONEY = re.compile(r"(?<![\w.])[$€£]\s?\d[\d,]*(?:\.\d{2})?(?![\d])")
FIELD = re.compile(r"^([A-Z][A-Za-z ./&()-]{1,32}?):\s*(.+)$")
ROW_CLEARANCE = 18.0  # a list row whose OCR centre is closer than this below the column header is partly covered
CHROME_Y = 52.0  # OCR lines whose centre is above this (window points) belong to the title bar and toolbar


def norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.casefold()))


def parse_date(text: str) -> dt.date | None:
    for pattern, kind in DATE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        try:
            if kind == "dmy":
                return dt.date(int(m.group(3)), MONTH_INDEX[m.group(2).casefold()[:3]], int(m.group(1)))
            if kind == "mdy":
                return dt.date(int(m.group(3)), MONTH_INDEX[m.group(1).casefold()[:3]], int(m.group(2)))
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except (KeyError, ValueError):
            continue
    return None


@dataclass
class DocRecord:
    name: str
    status: str = "read"  # read | unreadable | skipped
    app: str = ""
    title: str = ""
    fields: dict[str, str] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)  # content lines below the title, bounded
    date: dt.date | None = None
    total: str = ""
    why: str = ""  # for unreadable/skipped
    tries: int = 1

    @property
    def body(self) -> str:
        return " ".join([*(f"{k}: {v}" for k, v in self.fields.items()), *self.lines])

    def summary(self, cap: int = 260) -> str:
        if self.status != "read":
            return f"{self.name}: not read ({self.why or self.status})"
        bits = [self.title] if self.title else []
        for key, value in list(self.fields.items())[:4]:
            bits.append(f"{key}: {value}")
        bits += [line for line in self.lines if not FIELD.match(line)][:3]
        text = " | ".join(b for b in bits if b)
        out = f"{self.name}: {text}"
        return out if len(out) <= cap else out[: cap - 1] + "…"

    def record(self) -> dict[str, Any]:
        return {"name": self.name, "status": self.status, "app": self.app, "title": self.title, "fields": self.fields,
                "lines": self.lines, "date": self.date.isoformat() if self.date else None, "total": self.total,
                "why": self.why}


def parse_document(name: str, lines: Iterable[str], app: str = "") -> DocRecord:
    """A bounded record of a document's text: title (first line), labelled fields, content lines, a date, a total."""
    clean = [re.sub(r"\s+", " ", ln).strip() for ln in lines]
    clean = [ln for ln in clean if len(ln) > 1 and not norm(ln).startswith(norm(name)[:12] or "\0")]
    rec = DocRecord(name=name, app=app)
    if not clean:
        rec.status, rec.why = "unreadable", "no text"
        return rec
    rec.title = clean[0][:80]
    for ln in clean[1:]:
        m = FIELD.match(ln)
        if m and len(rec.fields) < 6 and m.group(1).strip() not in rec.fields:
            rec.fields[m.group(1).strip()] = m.group(2).strip()[:60]
        elif len(rec.lines) < 8:
            rec.lines.append(ln[:90])
    dated = next((v for k, v in rec.fields.items() if "date" in k.casefold() and parse_date(v)), "")
    rec.date = parse_date(dated) or parse_date(" ".join(clean))
    total_line = next((ln for ln in clean if "total" in ln.casefold() and MONEY.search(ln)), "")
    if total_line:
        rec.total = MONEY.findall(total_line)[-1].replace(" ", "")
    return rec


@dataclass
class Selection:
    """What the request selects: content words every fitting document must contain, a month, an order."""
    terms: tuple[str, ...] = ()
    month: int | None = None
    order: str = ""  # latest | earliest | ""

    def describe(self) -> str:
        bits = list(self.terms)
        if self.month:
            bits.append(f"dated in {MONTHS[self.month - 1].title()}")
        return ", ".join(bits) or "the request"


# A request to pick out a document by what it contains (not a request to edit a named file).
DOC_REQUEST = re.compile(r"\b(find|which|identify|locate|rename my|read the (?:file )?contents?)\b[^.]*\b(file|document|invoice|receipt|"
                         r"statement|report|letter|contract|bill|pdf|memo|notice)s?\b", re.I)


def selection_from_goal(goal: str, exclude: Iterable[str] = ()) -> Selection:
    """Derive a Selection from a find/rename goal's first sentence ("Find my latest hosting invoice in Downloads")."""
    if not DOC_REQUEST.search(goal):
        return Selection()
    core = re.split(r"(?<=[.!?])\s", goal.strip().split("\n")[0], maxsplit=1)[0]
    core = re.sub(r"^(?:task|goal):\s*", "", core, flags=re.I)
    # a rename's new name and an "in <folder>" location are not about the document's content
    core = re.sub(r"\bto\s+[\"“']?([^,.;]+?)[\"”']?(?:,|\.|;|$).*", " ", core, flags=re.I) if re.search(r"\brename\b", core, re.I) else core
    core = re.sub(r"\bin\s+(?:the\s+)?[A-Z][\w-]*(?:\s+folder)?", " ", core)
    low = core.casefold()
    order = next((v for k, v in ORDER_WORDS.items() if re.search(rf"\b{k}\b", low)), "")
    month = next((MONTH_INDEX[m] for m in MONTHS if re.search(rf"\b{m}\b", low)), None)
    skip = {norm(x) for x in exclude} | GENERIC | set(MONTHS)
    terms = [w for w in re.findall(r"[a-z][a-z0-9-]{2,}", low) if w not in skip and not w.isdigit()]
    return Selection(tuple(dict.fromkeys(terms)), month, order)


def term_in(term: str, text: str) -> bool:
    return re.search(rf"\b{re.escape(term)}", text, re.I) is not None


MAX_TRIES = 2


class DocumentMemory:
    """What documents said, kept for the whole conversation; keyed by file name (renames move the key)."""

    def __init__(self) -> None:
        self.records: dict[str, DocRecord] = {}
        self.listed: list[str] = []  # every file name the last full listing showed, in order

    def get(self, name: str) -> DocRecord | None:
        return self.records.get(name)

    def put(self, rec: DocRecord) -> None:
        old = self.records.get(rec.name)
        if old is not None and old.status != "read" and rec.status != "read":
            rec.tries = old.tries + 1
        self.records[rec.name] = rec

    def rename(self, old: str, new: str) -> None:
        rec = self.records.pop(old, None)
        if rec is not None:
            rec.name = new
            self.records[new] = rec
        self.listed = [new if n == old else n for n in self.listed]

    def forget_missing(self, present: Iterable[str]) -> None:
        names = set(present)
        if names:
            self.records = {k: v for k, v in self.records.items() if k in names}

    def readable(self, names: Iterable[str] | None = None) -> list[str]:
        pool = list(names) if names is not None else self.listed
        return [n for n in pool if (m := DOC_EXT.search(n)) and m.group(1).casefold() in READERS]

    def unread(self, names: Iterable[str] | None = None) -> list[str]:
        """Not read yet, or not readable on fewer than ``MAX_TRIES`` attempts (the next read retries those)."""
        return [n for n in self.readable(names) if (r := self.records.get(n)) is None
                or (r.status != "read" and r.tries < MAX_TRIES)]

    def failed(self) -> list[str]:
        """Listed documents given up on: every attempt to read them failed."""
        return [n for n in self.readable() if (r := self.records.get(n)) is not None and r.status != "read"
                and r.tries >= MAX_TRIES]

    def read(self) -> list[DocRecord]:
        return [r for r in self.records.values() if r.status == "read"]


# Words that say what a document is about. In a title they are only part of a vendor's name ("Larchpoint Hosting"
# also sends domain renewals), so they must appear in the content; any other word (a named vendor) may be the title.
CATEGORY_WORDS = frozenset({
    "hosting", "domain", "domains", "cloud", "server", "power", "water", "energy", "electric", "electricity", "gas",
    "internet", "broadband", "phone", "mobile", "insurance", "rent", "utility", "utilities", "software",
    "subscription", "storage", "registry", "catering", "printing", "travel", "taxi", "rail",
})


def fits(rec: DocRecord, sel: Selection) -> bool:
    """Every selection term appears in the document's content below its title, or for a named vendor (not a
    category word, see CATEGORY_WORDS) in its title; and the document date falls in the selected month."""
    if rec.status != "read":
        return False
    if any(not (term_in(t, rec.body) or (t not in CATEGORY_WORDS and term_in(t, rec.title))) for t in sel.terms):
        return False
    if sel.month and (rec.date is None or rec.date.month != sel.month):
        return False
    return True


def fit_report(memory: DocumentMemory, sel: Selection, ids: dict[str, str] | None = None) -> list[str]:
    """Plain evidence lines for the state: which read documents fit, ordered by date."""
    ids = ids or {}
    read = memory.read()
    if not read:
        return []
    tag = lambda r: f"{r.name}" + (f" ({ids[r.name]}" + (f", {r.date:%-d %b %Y})" if r.date else ")") if r.name in ids else
                                   (f" ({r.date:%-d %b %Y})" if r.date else ""))
    good = sorted((r for r in read if fits(r, sel)), key=lambda r: r.date or dt.date.min, reverse=True)
    what = sel.describe()
    unread = memory.unread()
    lines = []
    if not good:
        lines.append(f"Of {len(read)} documents read, none contains every one of: {what}.")
    elif len(good) == 1:
        lines.append(f"Exactly one of {len(read)} documents read fits {what}: {tag(good[0])}.")
    elif sel.order:
        pick = good[0] if sel.order == "latest" else good[-1]
        lines.append(f"{len(good)} documents fit {what}; the {'newest' if sel.order == 'latest' else 'oldest'} is "
                     f"{tag(pick)}. Others: " + ", ".join(tag(r) for r in good if r is not pick)[:300] + ".")
    else:
        lines.append(f"{len(good)} documents fit {what}: " + ", ".join(tag(r) for r in good)[:300]
                     + ". The request does not say which one: ask the user, naming them.")
    failed = memory.failed()
    if failed:
        lines.append(f"{len(failed)} listed documents could not be read, so this evidence is incomplete: "
                     + ", ".join(failed[:6]) + (" …" if len(failed) > 6 else "") + ".")
    if unread:
        lines.append(f"{len(unread)} listed documents are not read yet: " + ", ".join(unread[:6])
                     + (" …" if len(unread) > 6 else "") + ". Use op read to read them.")
    return lines


# ---------- the reader ---------------------------------------------------------------------------------------------

Send = Callable[[str, dict[str, Any], str], Awaitable[Receipt | None]]


def walk(node: Any):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def finder_rows(receipt: Receipt) -> tuple[dict[str, str], str, int | None]:
    """(file name -> ref, list view ref, total rows) from a Finder snapshot."""
    rows: dict[str, str] = {}
    list_ref, total = "", None
    data = receipt.data if isinstance(receipt.data, dict) else {}
    for node in walk(data):
        ref, label = node.get("ref"), node.get("label")
        if not isinstance(ref, str) or not isinstance(label, str):
            if node.get("name") == "list view" and isinstance(node.get("coverage"), dict):
                total = node["coverage"].get("total")
            continue
        if label == "list view" and not list_ref:
            list_ref = ref
        elif FILE_NAME.search(label) and node.get("role") in ("textbox", "image", "text", "other") and label not in rows:
            if node.get("role") in ("textbox", "image"):
                rows[label] = ref
    return rows, list_ref, total


def ocr_lines(receipt: Receipt) -> list[str]:
    data = receipt.data if isinstance(receipt.data, dict) else {}
    out = []
    for line in data.get("lines") or []:
        if not isinstance(line, dict) or not isinstance(line.get("text"), str):
            continue
        center = line.get("center")
        if isinstance(center, list) and len(center) == 2 and isinstance(center[1], (int, float)) and center[1] < CHROME_Y:
            continue
        out.append(line["text"])
    return out


def ocr_match(text: str, names: list[str], floor: float = 0.82) -> str | None:
    """The listed name an OCR line shows: OCR misreads a few glyphs ("paf" for "pdf") and may prefix the icon."""
    text = re.sub(r"^\W{1,2}\s", "", text.strip()).casefold()
    if not text:
        return None
    best, score = None, floor
    for name in names:
        low = name.casefold()
        if low == text:
            return name
        r = difflib.SequenceMatcher(None, low, text).ratio()
        if r > score:
            best, score = name, r
    return best


def text_area_value(receipt: Receipt) -> str:
    data = receipt.data if isinstance(receipt.data, dict) else {}
    best = ""
    for node in walk(data):
        if node.get("role") in ("textbox", "text area", "textarea") and isinstance(node.get("value"), str):
            if len(node["value"]) > len(best):
                best = node["value"]
    return best


def shows_document(receipt: Receipt | None, name: str) -> bool:
    if receipt is None or not receipt.ok:
        return False
    data = receipt.data if isinstance(receipt.data, dict) else {}
    surface = data.get("surface") if isinstance(data.get("surface"), dict) else {}
    doc = str(data.get("document") or surface.get("document") or "")
    if doc:
        return unquote(doc).rsplit("/", 1)[-1] == name
    title = str(data.get("title") or surface.get("title") or "")
    return title == name or title.startswith(name + " ")


def error_text(receipt: Receipt) -> str:
    """The full error detail (the receipt text is JSON with escapes; ``error_detail`` may be cut short)."""
    try:
        body = json.loads(receipt.text)
    except ValueError:
        return receipt.text
    err = body.get("error") if isinstance(body, dict) else None
    return str(err.get("detail") or "") if isinstance(err, dict) else receipt.text


LISTED_WINDOWS = re.compile(r"'([^']+)'")  # the titles quoted in an open_failed detail


def window_target(receipt: Receipt | None, name: str) -> str:
    """The exact open target of the document's window from a receipt's window list ("" if none is listed).

    Preview titles its windows "<file> – 1 page", and a ``Preview::<file>`` target does not resolve to that title,
    so the listed target is used as given."""
    if receipt is None or not receipt.ok or not isinstance(receipt.data, dict):
        return ""
    for win in receipt.data.get("windows") or []:
        if isinstance(win, dict):
            title, target = str(win.get("title") or ""), str(win.get("target") or "")
            if target and (title == name or title.startswith(name + " ")):
                return target
    return ""


def close_ref(receipt: Receipt | None) -> str:
    """The front window's close button ("" if the receipt does not show one)."""
    if receipt is None or not receipt.ok:
        return ""
    for node in walk(receipt.data):
        if node.get("label") == "close window" and isinstance(node.get("ref"), str) and "op" not in node:
            return node["ref"]
    return ""


def selected(receipt: Receipt) -> bool:
    """False only when the act's readback says the clicked row did not end up selected."""
    for rb in receipt.readback[-1:]:
        if rb.get("selected") is False:
            return False
    return True


@dataclass
class ReadReport:
    read: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)
    calls: int = 0
    listed: int = 0
    stopped: bool = False

    def detail(self) -> str:
        bits = [f"read {len(self.read)}"]
        if self.unreadable:
            bits.append(f"could not read {len(self.unreadable)}")
        bits.append(f"{self.listed} files listed")
        return ", ".join(bits) + (", stopped" if self.stopped else "")


class DocumentReader:
    """Reads the documents listed in the front Finder window through ``send`` (the session's gated dispatch)."""

    def __init__(self, send: Send, memory: DocumentMemory, max_docs: int = 30, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
        self.send = send
        self.memory = memory
        self.max_docs = max_docs
        self.sleep = sleep
        self.rows: dict[str, str] = {}
        self.list_ref = ""
        self.surface = "ax-finder"
        self.budget = 6000
        self.report = ReadReport()
        self.close_step: dict[str, Any] = {"op": "key", "chord": "CMD+W"}
        self._total: int | None = None

    async def _call(self, tool: str, args: dict[str, Any], why: str) -> Receipt | None:
        self.report.calls += 1
        receipt = await self.send(tool, args, why)
        if receipt is None:
            self.report.stopped = True
        return receipt

    async def listing(self) -> Receipt | None:
        self.budget += 1  # a distinct request each time, so no cache answers it
        receipt = await self._call("snapshot", {"surface": self.surface, "budget": self.budget}, "read: list the folder")
        if receipt is not None and receipt.ok:
            rows, list_ref, total = finder_rows(receipt)
            self.rows = rows
            self.list_ref = list_ref or self.list_ref
            for name in rows:
                if name not in self.memory.listed:
                    self.memory.listed.append(name)
            self._total = total
        return receipt

    async def _close_quick_look(self, receipt: Receipt | None) -> Receipt | None:
        """A Quick Look panel left open (by the model) covers the list; Escape, then Space, closes it."""
        for chord in ("ESCAPE", "SPACE"):
            if receipt is None or "Quick Look" not in receipt.text[:2000]:
                return receipt
            await self._call("act", {"actions": [{"op": "key", "chord": chord}]}, "read: close Quick Look")
            receipt = await self.listing()
        return receipt

    async def visible_rows(self) -> list[str]:
        """File names fully inside the list, top to bottom, from OCR of the Finder window.

        The snapshot also lists rows scrolled out of view, and a click on one of those lands wherever its old
        position is: on the column header it re-sorts the folder. So only rows the window shows are clicked."""
        ocr = await self._call("ocr", {"surface": self.surface}, "read: which rows are in view")
        if ocr is None or not ocr.ok:
            return []
        data = ocr.data if isinstance(ocr.data, dict) else {}
        lines = [ln for ln in data.get("lines") or [] if isinstance(ln, dict) and isinstance(ln.get("text"), str)
                 and isinstance(ln.get("center"), list) and len(ln["center"]) == 2]
        header = next((ln["center"][1] for ln in lines if ln["text"].strip() == "Name"), None)
        frame = data.get("coordinate_frame") if isinstance(data.get("coordinate_frame"), dict) else {}
        viewport = frame.get("viewport") if isinstance(frame.get("viewport"), list) else None
        bottom = float(viewport[1]) - 8 if viewport and len(viewport) == 2 else float("inf")
        top = (header + ROW_CLEARANCE) if header is not None else 0.0
        names = list(self.rows)
        out = []
        for ln in sorted(lines, key=lambda ln: ln["center"][1]):
            y = ln["center"][1]
            if not top < y < bottom:
                continue
            hit = ocr_match(ln["text"], [n for n in names if n not in out])
            if hit:
                out.append(hit)
        return out

    async def collect_rows(self) -> None:
        """Finder in front, a listing for the row refs, and the list scrolled to its top."""
        # a click on a window behind another only activates it and selects nothing
        await self._call("open", {"destination": {"app": "Finder"}}, "read: bring the folder to the front")
        first = await self.listing()
        first = await self._close_quick_look(first)
        if first is not None and first.ok and not self.list_ref and self.rows:
            # icon (or gallery) view: no list to scroll and no rows OCR can place, so switch the window to list view
            await self._call("act", {"actions": [{"op": "key", "chord": "CMD+2"}]}, "read: show the folder as a list")
            first = await self.listing()
        if first is None or not first.ok or not self.list_ref:
            return
        await self._call("act", {"actions": [{"op": "scroll", "direction": "up", "pages": 10, "ref": self.list_ref}]},
                         "read: scroll the list to the top")

    async def _select(self, name: str, ref: str) -> bool:
        """Click the row until its readback says selected (a first click on an inactive window only activates it).
        CMD+O goes out only after that, so it never opens the previous selection."""
        for _ in range(3):
            # a click adds the row to Finder's selection, so CMD+O would reopen every row clicked before it:
            # deselect all first (CMD+OPTION+A), in the same batch
            sent = await self._call("act", {"actions": [{"op": "key", "chord": "CMD+OPTION+A"}, {"op": "click", "ref": ref}]},
                                    f"read: select {name}")
            if sent is not None and sent.stale_ref:  # the listing moved on: list again for a current ref
                await self.listing()
                ref = self.rows.get(name, "")
                if not ref:
                    return False
                continue
            if sent is None or not sent.ok or sent.text.startswith("Not sent"):
                return False
            if selected(sent):
                return True
        return False

    async def _select_and_open(self, name: str, ref: str, label: str) -> str:
        """Deselect all, click the row and CMD+O in one call ("opened" when the batch went through); "unsent" when
        it was refused or its ref was stale, "failed" when there was no receipt or the run stopped.

        A session's call budget is shared by its turns, and two calls per document (select, then CMD+O) left
        nothing for the rename turn after a 19-document read (the VM trace: "call budget of 140 used up"). With
        everything deselected first, CMD+O can open only the row this click selected, or nothing."""
        sent = await self._call("act", {"actions": [{"op": "key", "chord": "CMD+OPTION+A"}, {"op": "click", "ref": ref},
                                                    {"op": "key", "chord": "CMD+O"}]}, f"{label} {name}")
        if self.report.stopped or sent is None:
            return "failed"
        if sent.ok and not sent.text.startswith("Not sent") and not sent.stale_ref:
            # the readback is taken after CMD+O, when Finder may no longer be in front: in the VM it said
            # selected=false for every other row although the document opened, so the window decides
            return "opened"
        return "unsent"

    async def _open_row(self, app: str, name: str, ref: str, label: str) -> Receipt | None:
        """Open the row's document and return the receipt of its window in front (None if it did not come up):
        the one-call batch first, then select-until-selected and a separate CMD+O."""
        first = await self._select_and_open(name, ref, f"{label}: select and open")
        if first == "failed":
            return None
        if first == "opened":
            front = await self._raise(app, name)
            if front is None or shows_document(front, name) or self.report.stopped:
                return front
            await self._call("open", {"destination": {"app": "Finder"}}, f"{label}: back to the folder")
        ref = self.rows.get(name, "") or ref
        if not await self._select(name, ref):
            return None
        sent = await self._call("act", {"actions": [{"op": "key", "chord": "CMD+O"}]}, f"{label}: open {name}")
        if sent is None or not sent.ok:
            return None
        return await self._raise(app, name)

    async def read_one(self, name: str) -> DocRecord:
        ext = DOC_EXT.search(name).group(1).casefold()  # type: ignore[union-attr]
        app = READERS[ext]
        ref = self.rows.get(name, "")
        if not ref:
            return DocRecord(name, "unreadable", app, why="could not select its row")
        front = await self._open_row(app, name, ref, "read")
        if front is None:
            return DocRecord(name, "unreadable", app, why="stopped" if self.report.stopped else "could not open")
        if not shows_document(front, name):
            return DocRecord(name, "unreadable", app, why="its window did not open")
        if app == "Preview":
            ocr = await self._call("ocr", {}, f"read: text of {name}")
            lines = ocr_lines(ocr) if ocr is not None and ocr.ok else []
        else:
            lines = text_area_value(front).splitlines()
        rec = parse_document(name, lines, app)
        if front.surface and front.surface != self.surface:
            # CMD+W on the surface just raised by its exact title closes that window (a click on the close button
            # reported surface_closed but left the window open in the VM)
            await self._call("act", {"actions": [dict(self.close_step)]}, f"read: close {name}")
        return rec

    async def open_document(self, name: str) -> Receipt | None:
        """Open one listed document in its app and leave its window in front (the receipt of that window), for
        editing; None when its row could not be selected or its window did not come up."""
        ext = DOC_EXT.search(name)
        if not ext or ext.group(1).casefold() not in READERS:
            return None
        app = READERS[ext.group(1).casefold()]
        await self.collect_rows()
        ref = await self.reveal(name)
        if not ref:
            return None
        front = await self._open_row(app, name, ref, "open")
        return front if front is not None and shows_document(front, name) else None

    async def _raise(self, app: str, name: str) -> Receipt | None:
        """Bring the window CMD+O just opened to the front and return its receipt.

        Restored or earlier windows of the app may be in front, and receipts list an app's windows from a stale
        cache, so the window is raised by its exact title: Preview's is "<file> – 1 page" (``Preview::<file>`` does
        not resolve), and when the page count differs the open_failed detail lists the real titles."""
        if app == "Preview":
            guess = f"{app}::{name} – 1 page"
        else:
            front = await self._call("open", {"destination": {"app": app}}, f"read: bring {name} to the front")
            if front is None or shows_document(front, name):
                return front
            guess = window_target(front, name) or f"{app}::{name}"
        front = None
        for attempt in range(2):
            front = await self._call("open", {"destination": guess}, f"read: bring {name} to the front")
            if front is None or shows_document(front, name):
                return front
            titled = [t for t in LISTED_WINDOWS.findall(error_text(front))
                      if (t == name or t.startswith(name + " ")) and f"{app}::{t}" != guess]
            if titled:
                guess = f"{app}::{titled[0]}"
            elif attempt == 0:
                await self.sleep(1.0)  # still opening
        return front

    async def reveal(self, name: str) -> str:
        """Scroll the Finder list until OCR shows the row ``name`` whole, and return its current ref ("" if it never
        came into view). An inline rename on a row scrolled out of view fails ("no clickable frame")."""
        await self.listing()
        if not self.list_ref:
            return ""
        # nothing selected: Finder's inline rename gesture failed while another row stayed selected
        await self._call("act", {"actions": [{"op": "key", "chord": "CMD+OPTION+A"}]}, f"reveal {name}: deselect all")
        if name in await self.visible_rows():
            return self.rows.get(name, "")
        await self._call("act", {"actions": [{"op": "scroll", "direction": "up", "pages": 10, "ref": self.list_ref}]},
                         f"reveal {name}: scroll the list to the top")
        for _ in range(8):
            await self.listing()
            view = await self.visible_rows()
            if name in view:
                return self.rows.get(name, "")
            if self.report.stopped or not view:
                return ""
            await self._call("act", {"actions": [{"op": "scroll", "direction": "down", "pages": 1, "ref": self.list_ref}]},
                             f"reveal {name}: scroll the list down a page")
        return ""

    async def read(self, only: Iterable[str] | None = None) -> ReadReport:
        """Read every listed, readable, not yet read document (or those named in ``only``), at most ``max_docs``,
        page by page: the rows the window shows, then one page down, until no new rows come into view."""
        await self.collect_rows()
        self.report.listed = len(self.memory.listed)
        self.memory.forget_missing(self.memory.listed)
        names = list(only) if only else None
        wanted = self.memory.unread(names)[: self.max_docs]
        tried: set[str] = set()
        seen: set[str] = set()
        scrolled = False
        for _page in range(10):
            if self.report.stopped or not wanted:
                break
            view = await self.visible_rows()
            fresh = [n for n in view if n not in seen]
            seen.update(view)
            for name in [n for n in view if n in wanted]:
                if self.report.stopped:
                    break
                rec = await self.read_one(name)
                self.memory.put(rec)
                wanted.remove(name)
                tried.add(name)
                (self.report.read if rec.status == "read" else self.report.unreadable).append(name)
                if self.report.stopped:
                    break
                # back to the folder; its row refs stay valid (the server re-resolves them)
                await self._call("open", {"destination": {"app": "Finder"}}, "read: back to the folder")
            if self.report.stopped or (not fresh and _page > 0) or not self.list_ref:
                break
            if not wanted and len(self.memory.listed) >= (self._total or 0) - 1:  # the total counts the header row
                break
            await self.listing()  # refs from the first listing go stale as the folder's revision moves
            await self._call("act", {"actions": [{"op": "scroll", "direction": "down", "pages": 1, "ref": self.list_ref}]},
                             "read: scroll the list down a page")
            scrolled = True
            await self.listing()  # Finder lists rows near the view only: rows scrolled in are listed now
            self.report.listed = len(self.memory.listed)
            budget = self.max_docs - len(tried) - len(wanted)
            wanted += [n for n in self.memory.unread(names) if n not in wanted and n not in tried][: max(0, budget)]
        if tried and not self.report.stopped and self.list_ref:
            # leave the folder as it was found: nothing selected (with the last read row still selected, Finder's
            # inline rename gesture failed in the VM) and scrolled to the top
            await self.listing()
            steps: list[dict[str, Any]] = [{"op": "key", "chord": "CMD+OPTION+A"}]
            if scrolled:
                steps.append({"op": "scroll", "direction": "up", "pages": 10, "ref": self.list_ref})
            await self._call("act", {"actions": steps}, "read: leave the folder as it was found")
        for name in wanted:  # listed but never in view
            self.memory.put(DocRecord(name, "unreadable", READERS.get(DOC_EXT.search(name).group(1).casefold(), ""),
                                      why="never came into view"))
            self.report.unreadable.append(name)
        return self.report
