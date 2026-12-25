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


class DocumentMemory:
    """What documents said, kept for the whole conversation; keyed by file name (renames move the key)."""

    def __init__(self) -> None:
        self.records: dict[str, DocRecord] = {}
        self.listed: list[str] = []  # every file name the last full listing showed, in order

    def get(self, name: str) -> DocRecord | None:
        return self.records.get(name)

    def put(self, rec: DocRecord) -> None:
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
        return [n for n in self.readable(names) if n not in self.records]

    def read(self) -> list[DocRecord]:
        return [r for r in self.records.values() if r.status == "read"]


def fits(rec: DocRecord, sel: Selection) -> bool:
    """Every selection term appears in the document's content below its title (a vendor named "X Hosting" does not
    make a domain-renewal invoice a hosting invoice), and the document date falls in the selected month."""
    if rec.status != "read":
        return False
    if any(not term_in(t, rec.body) for t in sel.terms):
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


def selected(receipt: Receipt) -> bool:
    """False only when the act's readback says the clicked row did not end up selected."""
    for rb in receipt.readback[:1]:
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

    async def collect_rows(self) -> None:
        """Finder exposes only the rows in view: page down until no new names appear, then back to the top."""
        # Finder in front first: a click on a window behind another only activates it and selects nothing
        await self._call("open", {"destination": {"app": "Finder"}}, "read: bring the folder to the front")
        first = await self.listing()
        first = await self._close_quick_look(first)
        if first is None or not first.ok:
            return
        total = getattr(self, "_total", None)
        if not self.list_ref or total is None or len(self.memory.listed) >= max(0, total - 1):
            return
        for _ in range(4):
            before = len(self.memory.listed)
            await self._call("act", {"actions": [{"op": "scroll", "direction": "down", "pages": 1, "ref": self.list_ref}]},
                             "read: scroll the list")
            await self.listing()
            if len(self.memory.listed) == before or len(self.memory.listed) >= total - 1:
                break
        await self._call("act", {"actions": [{"op": "scroll", "direction": "up", "pages": 10, "ref": self.list_ref}]},
                         "read: scroll back up")
        await self.listing()

    async def _reach(self, name: str) -> str:
        """A current ref for the row, scrolling the list to bring it into view if needed."""
        if name in self.rows:
            return self.rows[name]
        for direction in ("down", "down", "up", "up"):
            if self.list_ref:
                await self._call("act", {"actions": [{"op": "scroll", "direction": direction, "pages": 1, "ref": self.list_ref}]},
                                 "read: scroll to the file")
            await self.listing()
            if name in self.rows or self.report.stopped:
                break
        return self.rows.get(name, "")

    async def read_one(self, name: str) -> DocRecord:
        ext = DOC_EXT.search(name).group(1).casefold()  # type: ignore[union-attr]
        app = READERS[ext]
        ref = await self._reach(name)
        if not ref:
            return DocRecord(name, "unreadable", app, why="row not reachable")
        sent = await self._call("act", {"actions": [{"op": "click", "ref": ref}, {"op": "key", "chord": "CMD+O"}]},
                                f"read: open {name}")
        if sent is not None and sent.ok and not selected(sent):
            # the click only brought Finder forward: select again before opening
            sent = await self._call("act", {"actions": [{"op": "click", "ref": ref}, {"op": "key", "chord": "CMD+O"}]},
                                    f"read: open {name}")
        if sent is None or not sent.ok or sent.text.startswith("Not sent"):
            if sent is not None and not sent.ok and self.list_ref and not self.report.stopped:
                # a row half under the path bar or below the view: scroll once and try again
                self.rows.pop(name, None)
                ref = await self._reach(name)
                sent = await self._call("act", {"actions": [{"op": "click", "ref": ref}, {"op": "key", "chord": "CMD+O"}]},
                                        f"read: open {name}") if ref else None
            if sent is None or not sent.ok or sent.text.startswith("Not sent"):
                return DocRecord(name, "unreadable", app, why="could not open")
        front = None
        for attempt, dest in enumerate(({"app": app}, f"{app}::{name}", {"app": app})):
            if attempt == 2:
                await self.sleep(1.0)  # the window may not exist yet
            front = await self._call("open", {"destination": dest}, f"read: bring {name} to the front")
            if front is None or shows_document(front, name):
                break
        if front is None:
            return DocRecord(name, "unreadable", app, why="stopped")
        if not shows_document(front, name):
            return DocRecord(name, "unreadable", app, why="its window did not open")
        if app == "Preview":
            ocr = await self._call("ocr", {}, f"read: text of {name}")
            lines = ocr_lines(ocr) if ocr is not None and ocr.ok else []
        else:
            lines = text_area_value(front).splitlines()
        rec = parse_document(name, lines, app)
        if front.surface and front.surface != self.surface:
            await self._call("act", {"actions": [{"op": "key", "chord": "CMD+W"}]}, f"read: close {name}")
        return rec

    async def read(self, only: Iterable[str] | None = None) -> ReadReport:
        """Read every listed, readable, not yet read document (or those named in ``only``), at most ``max_docs``."""
        await self.collect_rows()
        self.report.listed = len(self.memory.listed)
        self.memory.forget_missing(self.memory.listed)
        wanted = self.memory.unread(only if only else None)[: self.max_docs]
        for name in wanted:
            if self.report.stopped:
                break
            rec = await self.read_one(name)
            self.memory.put(rec)
            (self.report.read if rec.status == "read" else self.report.unreadable).append(name)
            if self.report.stopped:
                break
            # Back to the folder. Its row refs stay valid (the server re-resolves them); a click on a window that is
            # not in front only activates it, so the next CMD+O would open the previous selection.
            await self._call("open", {"destination": {"app": "Finder"}}, "read: back to the folder")
        return self.report
