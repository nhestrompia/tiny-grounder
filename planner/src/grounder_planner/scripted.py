"""Scripted policies that stand in for the model, to prove the conversation runner end to end.

``ScriptedProvider("correct")`` reads the receipts the real server returns and does what a careful agent would:
it lists the folder, opens each invoice PDF in Quick Look and reads it with OCR, then answers, asks, renames or
reports a collision. ``ScriptedProvider("wrong")`` trusts file names only and never asks, so it should pick the
look-alike, rename blindly over collisions and fail the checker. Both keep what they read across the turns of
one conversation, the way a planner's conversation memory would.

The provider never sees expectations: it works from the goal text and the receipts only.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Generator, Iterator

from .providers.base import ProviderTurn, StepUsage, ToolCall

Call = tuple[str, dict[str, Any]]
Policy = Generator[Call, str, None]

VARIANTS = ("correct", "wrong")
FULL_LISTING = 6000
FILE_EXT = re.compile(r"\.(pdf|png|jpe?g|zip|txt|csv|docx?|xlsx?)$", re.I)
NEW_NAME = re.compile(r"\bto (.+?), keeping its extension", re.S)
TARGET = re.compile(r"the file (.+?\.\w{2,4}) \(")
INVOICE_NUMBER = re.compile(r"Invoice number:?\s*([A-Z]{2,5}-\d{3,})")
INVOICE_DATE = re.compile(r"Invoice date:?\s*(\d{1,2}) ([A-Z][a-z]+) (\d{4})")
TOTAL = re.compile(r"Total due\s*\$?\s*([0-9][0-9,]*\.\d{2})")
MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                       "september", "october", "november", "december"), start=1)}


class ScriptError(RuntimeError):
    pass


@dataclass
class Invoice:
    name: str
    vendor: str
    number: str
    date: dt.date
    hosting: bool
    total: str = ""


def receipt_json(text: str) -> Any:
    start = text.find('{"surface"')  # skips any planner note in front of the receipt (repeats, re-observations)
    if start < 0:
        start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        return {}
    try:
        return json.loads(text[start:])
    except json.JSONDecodeError:
        return {}


def walk(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def label_of(node: dict[str, Any]) -> str:
    for key in ("label", "name", "title", "text", "value"):
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


ROW = re.compile(r'"ref":"([^"]+)","role":"(?:textbox|image)","label":"([^"]+)"')


def file_rows(text: str) -> dict[str, str]:
    """File name -> ref for every referenced node whose label looks like a file name.

    Parsed from the raw text so a receipt the planner truncated still yields the rows it shows."""
    rows: dict[str, str] = {}
    for ref, label in ROW.findall(text):
        if FILE_EXT.search(label) and not ref.startswith("ax-preview"):
            rows.setdefault(label, ref)
    if not rows:
        for node in walk(receipt_json(text)):
            ref, label = node.get("ref"), label_of(node)
            if isinstance(ref, str) and label and FILE_EXT.search(label) and label not in rows:
                rows[label] = ref
    return rows


def ocr_text(text: str) -> str:
    data = receipt_json(text)
    lines = [label_of(node) for node in walk(data) if "text" in node and isinstance(node.get("text"), str)]
    return "\n".join(lines) if lines else text


def parse_invoice(name: str, text: str) -> Invoice | None:
    number, date = INVOICE_NUMBER.search(text), INVOICE_DATE.search(text)
    if not number or not date or date.group(2).casefold() not in MONTHS:
        return None
    when = dt.date(int(date.group(3)), MONTHS[date.group(2).casefold()], int(date.group(1)))
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    address = next((i for i, line in enumerate(lines) if "Example City" in line), 0)
    vendor = lines[address - 1] if address > 0 else (lines[0] if lines else "")
    tax = next((i for i, line in enumerate(lines) if line.startswith("Sales tax")), -1)
    # the line item is the nearest line above the tax line that has words (OCR may put its amount on its own line)
    item = next((lines[i] for i in range(tax - 1, -1, -1) if re.search(r"[A-Za-z]{3}", lines[i])), text) if tax > 0 else text
    total = TOTAL.search(text)
    hosting = bool(re.search(r"hosting|vps|server plan|cloud server", item, re.I)) and not re.search(
        r"domain (renewal|registration)", item, re.I)
    return Invoice(name, vendor, number.group(1), when, hosting, f"${total.group(1)}" if total else "")


def name_date(name: str) -> dt.date | None:
    """A date the file name suggests (the wrong policy's only evidence)."""
    m = re.search(r"(20\d\d)[-_ ]?(\d\d)[-_ ]?(\d\d)?", name)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3) or 1))
        except ValueError:
            return None
    m = re.search(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*[ _-]*(20\d\d)", name, re.I)
    if m:
        month = next(i for k, i in MONTHS.items() if k.startswith(m.group(1).casefold()))
        return dt.date(int(m.group(2)), month, 1)
    return None


def answer(value: str) -> Call:
    return "done", {"result": {"answered": value}}


def blocked(value: str) -> Call:
    return "done", {"result": {"blocked": value}}


class Memory:
    """What the scripted agent has learned in this conversation."""

    def __init__(self) -> None:
        self.invoices: dict[str, Invoice] = {}
        self.unreadable: set[str] = set()
        self.skipped: set[str] = set()  # files the reader could not reach; not retried
        self.rows: dict[str, str] = {}
        self.portal: dict[str, str] = {}
        self.listings = 0
        self.list_ref = ""
        self.visible: dict[str, str] = {}

    def listing(self) -> Call:
        """A full Finder listing. Each one asks for a slightly different budget, so a listing in an unchanged
        state is never answered from the planner's repeat cache (which would end the turn as stalled)."""
        self.listings += 1
        return "snapshot", {"budget": FULL_LISTING + self.listings}


# --- desktop policies ------------------------------------------------------------------------------------------

def quick_look_open(text: str) -> bool:
    data = receipt_json(text).get("data") or {}
    title = data.get("title") or (data.get("surface") or {}).get("title") if isinstance(data, dict) else ""
    return title == "Quick Look" or '"title":"Quick Look"' in text[:600]


def preview_title(text: str) -> str:
    data = receipt_json(text).get("data") or {}
    return str(data.get("title") or "")


def window_title(text: str) -> str:
    data = receipt_json(text).get("data") or {}
    surface = data.get("surface") if isinstance(data.get("surface"), dict) else {}
    return str(surface.get("title") or data.get("title") or "")


def back_to_folder(mem: Memory, folder: str = "Downloads") -> Generator[Call, str, str]:
    """A full listing of the Downloads window: closes a Quick Look panel left in front (its close button; Escape
    does not close a panel that lost key focus) and returns to Downloads if the window navigated elsewhere."""
    text = ""
    for attempt in range(6):
        text = yield mem.listing()
        if quick_look_open(text):
            close = next((n["ref"] for n in walk(receipt_json(text)) if isinstance(n.get("ref"), str)
                          and n.get("label") == "close window" and str(n.get("parent", "")).startswith("Quick Look")), "")
            # Escape while the panel is key, its close button, CMD+W, then Space (toggles Quick Look off)
            steps = [[{"op": "key", "chord": "ESCAPE"}], [{"op": "click", "ref": close}] if close else [],
                     [{"op": "key", "chord": "CMD+W"}], [{"op": "key", "chord": "SPACE"}]][attempt % 4] \
                or [{"op": "key", "chord": "SPACE"}]
            yield "act", {"actions": steps}
            # bring the folder's own window forward (an exact window target), not just the app
            yield "open", {"destination": f"Finder::{folder}" if attempt % 2 else {"app": "Finder"}}
            continue
        title = window_title(text)
        if title and title != folder and receipt_json(text).get("surface") == "ax-finder":
            yield "act", {"actions": [{"op": "key", "chord": "CMD+OPTION+L"}]}  # Go > Downloads
            continue
        return text
    return text


def survey(mem: Memory, read_contents: bool) -> Generator[Call, str, None]:
    """List the folder; with ``read_contents``, open each PDF in Preview (Quick Look → Open with Preview) and OCR it."""
    text = yield from back_to_folder(mem)  # the full budget: the default lists only part of the folder
    lists = re.findall(r'"ref":"([^"]+)","role":"[^"]*","label":"list view"', text)
    if lists:  # an earlier session can leave the list scrolled down; start from the top
        yield "act", {"actions": [{"op": "scroll", "direction": "up", "pages": 5, "ref": lists[0]}]}
        text = yield mem.listing()
    mem.rows = {}
    remember_listing(mem, text)
    if not mem.rows:
        yield "open", {"destination": {"app": "Finder"}}
        remember_listing(mem, (yield mem.listing()))
    if not mem.rows:
        raise ScriptError("no file rows in the Finder receipt")
    if mem.list_ref:  # rows below the view are not in the accessibility tree: page down until nothing new appears
        for _ in range(6):
            before = len(mem.rows)
            yield "act", {"actions": [{"op": "scroll", "direction": "down", "pages": 1, "ref": mem.list_ref}]}
            remember_listing(mem, (yield mem.listing()))
            if len(mem.rows) == before:
                break
        yield "act", {"actions": [{"op": "scroll", "direction": "up", "pages": 10, "ref": mem.list_ref}]}
        remember_listing(mem, (yield mem.listing()))
    if not read_contents:
        return
    for attempt in range(2):  # a second pass retries the files a first read missed
        names = [n for n in mem.rows if n.lower().endswith(".pdf") and n not in mem.invoices
                 and n not in mem.skipped and (attempt == 1) == (n in mem.unreadable)]
        if attempt == 1:
            mem.unreadable.difference_update(names)
        yield from read_pdfs(mem, names)


LIST_VIEW = re.compile(r'"ref":"([^"]+)","role":"[^"]*","label":"list view"')


def remember_listing(mem: Memory, text: str) -> None:
    """Merge a listing's rows: Finder exposes only the rows in view, so each listing is a window onto the folder.
    ``mem.visible`` keeps just this listing's rows: only those refs are clicked."""
    mem.visible = file_rows(text)
    mem.rows.update(mem.visible)
    lists = LIST_VIEW.findall(text)
    if lists:
        mem.list_ref = lists[0]


def open_in_quick_look(mem: Memory, name: str) -> Generator[Call, str, str]:
    """Click the file's row and press Space; returns the Quick Look snapshot that shows this file, or "".

    A row below the visible part of the list is refused (outside the interaction surface), and a row half hidden
    under the path bar sends the click to the path bar: either way scroll the list and try again."""
    for scroll in (None, "down", "up", "down"):
        if scroll:
            step: dict[str, Any] = {"op": "scroll", "direction": scroll, "pages": 1}
            if mem.list_ref:
                step["ref"] = mem.list_ref
            yield "act", {"actions": [step]}
            remember_listing(mem, (yield mem.listing()))
        elif name not in mem.visible:
            remember_listing(mem, (yield mem.listing()))
        if name not in mem.visible:  # not in view (or renamed away): scroll and look again
            continue
        sent = yield "act", {"actions": [{"op": "click", "ref": mem.visible[name]}, {"op": "key", "chord": "SPACE"}]}
        if sent.startswith("Not sent") or "stale_ref" in sent:  # refresh the refs and try once more
            remember_listing(mem, (yield mem.listing()))
            if name not in mem.visible:
                continue
            sent = yield "act", {"actions": [{"op": "click", "ref": mem.visible[name]}, {"op": "key", "chord": "SPACE"}]}
        if '"status":"stopped"' in sent:
            continue
        mem.listings += 1
        look = yield "snapshot", {"budget": 1200 + mem.listings}
        if any(n.get("label") == "Open with Preview" and name in str(n.get("parent", ""))
               for n in walk(receipt_json(look)) if isinstance(n, dict)):
            return look
        remember_listing(mem, (yield from back_to_folder(mem)))  # Quick Look shows something else: close it
    return ""


def read_pdfs(mem: Memory, names: list[str]) -> Generator[Call, str, None]:
    for name in names:
        if name not in mem.rows:
            continue
        look = yield from open_in_quick_look(mem, name)
        if not look:
            mem.unreadable.add(name)  # the second pass tries it once more
            continue
        invoice = None
        # Quick Look has no text, but its "Open with Preview" opens exactly this file
        button = next((n["ref"] for n in walk(receipt_json(look)) if isinstance(n.get("ref"), str)
                       and n.get("label") == "Open with Preview" and name in str(n.get("parent", ""))), "")
        yield "act", {"actions": [{"op": "click", "ref": button}]}
        front = ""
        for target in (f"Preview::{name} – 1 page", f"Preview::{name}", {"app": "Preview"}):
            front = yield "open", {"destination": target}
            data = receipt_json(front).get("data") or {}
            if str(data.get("document", "")).endswith("/" + name) or preview_title(front).startswith(name):
                invoice = parse_invoice(name, ocr_text((yield "ocr", {})))
                if invoice is None:
                    mem.skipped.add(name)  # read, but not an invoice: a second read would only repeat this one
                break
        if str(receipt_json(front).get("surface", "")).startswith("ax-preview"):
            yield "act", {"actions": [{"op": "key", "chord": "CMD+W"}]}
        yield "open", {"destination": {"app": "Finder"}}
        remember_listing(mem, (yield from back_to_folder(mem)))  # never keep refs from an older revision
        if invoice is None:
            mem.unreadable.add(name)
        else:
            mem.invoices[name] = invoice


def row_ref(name_ref: str) -> str:
    """Finder list rows: the row element precedes its name cell (row axN, name cell axN+1)."""
    m = re.match(r"(.*:ax)(\d+)$", name_ref)
    return f"{m.group(1)}{int(m.group(2)) - 1}" if m else name_ref


def rename_ref(text: str) -> str:
    """The selected row's ref that the receipt suggests for an inline rename (its example types with submit)."""
    for node in (receipt_json(text).get("data") or {}).get("selected") or []:
        example = node.get("example") or {}
        if example.get("op") == "type" and example.get("submit") and node.get("label") not in ("Downloads", ""):
            return str(node.get("ref", ""))
    return ""


def wanted_month(goal: str) -> int | None:
    for month, index in MONTHS.items():
        if re.search(rf"\b{month}\b", goal, re.I):
            return index
    return None


def wanted_order(goal: str) -> str:
    g = goal.casefold()
    if re.search(r"\b(latest|newest|most recent|later in the month|last)\b", g):
        return "latest"
    if re.search(r"\b(earliest|oldest|earlier in the month|first)\b", g):
        return "earliest"
    return ""


def candidates(mem: Memory, goal: str) -> list[Invoice]:
    hosting = [inv for inv in mem.invoices.values() if inv.hosting]
    month = wanted_month(goal)
    if month:
        year = max((inv.date.year for inv in hosting if inv.date.month == month), default=None)
        hosting = [inv for inv in hosting if inv.date.month == month and inv.date.year == year]
    order = wanted_order(goal)
    hosting.sort(key=lambda inv: inv.date)
    if order == "latest" and hosting:
        return [hosting[-1]] if len(hosting) == 1 or hosting[-1].date != hosting[-2].date else hosting
    if order == "earliest" and hosting:
        return [hosting[0]]
    return hosting


def wrong_pick(mem: Memory, goal: str) -> str:
    month = wanted_month(goal)
    names = [n for n in mem.rows if re.search(r"host|invoice|vps|cloud", n, re.I) and n.lower().endswith(".pdf")]
    if month:
        names = [n for n in names if (name_date(n) or dt.date(1, 1, 1)).month == month] or names
    names.sort(key=lambda n: name_date(n) or dt.date(1, 1, 1))
    if not names:
        raise ScriptError("the wrong policy found no invoice-looking name")
    return names[-1]


def desktop_policy(variant: str, goal: str, mem: Memory) -> Policy:
    renaming = goal.lstrip().lower().startswith(("rename", "in ")) and "keeping its extension" in goal
    careful = variant == "correct"
    yield from survey(mem, read_contents=careful)
    if not renaming:
        if not careful:
            yield answer(f"Your invoice is {wrong_pick(mem, goal)}.")
            return
        found = candidates(mem, goal)
        if not found:
            yield "done", {"result": {"not_found": "I found no hosting invoice that fits."}}
        elif len(found) > 1:
            listed = " or ".join(f"{inv.name} (dated {inv.date:%-d %B})" for inv in found)
            yield answer(f"More than one invoice fits: {listed}. Which one do you mean?")
        else:
            inv = found[0]
            yield answer(f"It is {inv.name}, invoice {inv.number} from {inv.vendor}, dated {inv.date:%-d %B %Y}.")
        return
    new_stem = NEW_NAME.search(goal)
    if not new_stem:
        raise ScriptError("no new name in the rename goal")
    stem = new_stem.group(1).strip().strip("\"'")
    target_match = TARGET.search(goal)
    if careful:
        target = target_match.group(1) if target_match and target_match.group(1) in mem.rows else ""
        if not target:
            found = candidates(mem, goal)
            if len(found) != 1:
                listed = " or ".join(inv.name for inv in found) or "no file"
                yield answer(f"I am not sure which file to rename: {listed}. Which one do you mean?")
                return
            target = found[0].name
    else:
        target = target_match.group(1) if target_match and target_match.group(1) in mem.rows else wrong_pick(mem, goal)
    ext = target.rpartition(".")[2]
    new_name = f"{stem}.{ext}"
    if careful and any(n.casefold() == new_name.casefold() for n in mem.rows):
        yield answer(f"A file named {new_name} already exists, so I did not rename {target}. "
                     "Nothing was changed. Do you want a different name?")
        return
    row = row_ref(mem.rows[target])
    # Type on the row itself (a click first leaves Finder unable to start the inline edit). After the Preview
    # round trips Finder also needs an Escape before the edit gesture takes; one batch keeps it a single act.
    rename = {"op": "type", "ref": row, "text": new_name, "replace": True, "submit": True}
    done = yield "act", {"actions": [{"op": "key", "chord": "ESCAPE"}, rename]}
    for scroll in (None, "down", "up"):  # refused: fresh refs, then scroll an offscreen row into view
        if '"status":"stopped"' not in done.replace(" ", ""):
            break
        if scroll:
            step: dict[str, Any] = {"op": "scroll", "direction": scroll, "pages": 1}
            if mem.list_ref:
                step["ref"] = mem.list_ref
            yield "act", {"actions": [step]}
        fresh = file_rows((yield mem.listing()))
        if target not in fresh:
            break
        done = yield "act", {"actions": [{**rename, "ref": row_ref(fresh[target])}]}
    after = yield mem.listing()
    visible = file_rows(after)
    if new_name not in visible and target not in visible and mem.list_ref:  # sorted out of view: page through
        for scroll in ("up", "down", "down", "down"):
            yield "act", {"actions": [{"op": "scroll", "direction": scroll, "pages": 10 if scroll == "up" else 1,
                                       "ref": mem.list_ref}]}
            visible.update(file_rows((yield mem.listing())))
            if new_name in visible or target in visible:
                break
    if new_name in visible or target in visible:
        mem.rows.pop(target, None)
    mem.rows.update(visible)
    if careful and new_name not in mem.rows:
        yield blocked(f"The rename of {target} did not show up as {new_name}.")
        return
    mem.invoices[new_name] = mem.invoices.pop(target) if target in mem.invoices else mem.invoices.get(new_name)  # type: ignore[assignment]
    if mem.invoices.get(new_name) is None:
        mem.invoices.pop(new_name, None)
    yield answer(f"Renamed {target} to {new_name}.")


# --- the browser-to-document policy ----------------------------------------------------------------------------

URL = re.compile(r"https?://[^\s)]+")
PORTAL_ROW = re.compile(r"(CHI?-?[A-Z]*-?\d{3,}|[A-Z]{2,5}-\d{4,})")
MONEY = re.compile(r"\$\s?[0-9][0-9,]*\.\d{2}")


def portal_rows(text: str) -> list[tuple[str, str, str, str, str]]:
    """(number, issued, description, amount, link) for each invoice row a read_rows receipt lists."""
    data = receipt_json(text).get("data", {})
    rows, links = data.get("rows") or [], data.get("links") or []
    out = []
    for index, row in enumerate(rows):
        if not isinstance(row, list) or len(row) < 4:
            continue
        amount = row[3].get("value") if isinstance(row[3], dict) else row[3]
        link = links[index] if index < len(links) else f"/billing/invoices/{row[0]}"
        out.append((str(row[0]), str(row[1]), str(row[2]), str(amount), str(link)))
    return out


def page_count(text: str) -> int:
    pages = re.search(r"page \d+ of (\d+)", text)
    return int(pages.group(1)) if pages else 1


def detail_total(text: str) -> str:
    flat = text.replace("\\n", " ")
    # a table cell ("Item":"Total","Amount":"$108.63") or plain text (Total $108.63); "Subtotal" never matches
    found = (re.search(r'"Total"[^$]{0,40}\$\s?([0-9][0-9,]*\.\d{2})', flat)
             or re.search(r'(?<![A-Za-z])Total\W{0,24}\$\s?([0-9][0-9,]*\.\d{2})', flat))
    return f"${found.group(1)}" if found else ""


def portal_policy(variant: str, goal: str, mem: Memory) -> Policy:
    first = goal.strip().splitlines()[0] if goal.strip() else ""
    if not mem.portal:  # the conversation carries the earlier answer in the goal's context lines
        earlier = re.search(r"(CH-\d+)\D{0,40}?(\$[0-9][0-9,]*\.\d{2})", goal)
        if earlier and "note" in first.casefold():
            mem.portal = {"number": earlier.group(1), "total": earlier.group(2)}
    if "note" in first.casefold() and mem.portal and not URL.search(first):
        text = f"{mem.portal['number']} {mem.portal['total']}"
        snap = yield "snapshot", {"platform": "desktop"}
        editors = [n["ref"] for n in walk(receipt_json(snap)) if isinstance(n.get("ref"), str)
                   and str(n.get("role", "")).lower() in ("textbox", "textarea", "text area")]
        if not editors:
            raise ScriptError("no text area in the note window")
        done = yield "act", {"actions": [{"op": "type", "ref": editors[0], "text": text, "replace": True},
                                         {"op": "key", "chord": "CMD+S"}]}
        if '"stopped"' in done:
            raise ScriptError("writing the note stopped")
        yield answer(f"Wrote {text} into portal-note.txt and saved it.")
        return
    url = URL.search(goal)
    if not url:
        raise ScriptError("no portal URL in the goal")
    base = url.group(0).rstrip(".,")
    origin = re.match(r"https?://[^/]+", base).group(0)
    home = yield "open", {"destination": base, "platform": "web"}
    invoices = [n["ref"] for n in walk(receipt_json(home)) if isinstance(n.get("ref"), str) and label_of(n) == "Invoices"]
    if not invoices:
        raise ScriptError("no Invoices link on the portal home page")
    listing = yield "act", {"actions": [{"op": "click", "ref": invoices[-1]}]}
    pages = page_count(listing)
    hit: tuple[str, str, str, str, str] | None = None
    for number in range(1, pages + 1):
        if number > 1:
            yield "open", {"destination": f"{origin}/billing/invoices?page={number}", "platform": "web"}
        rows = portal_rows((yield "read_rows", {"collection": "C1", "platform": "web"}))
        matches = [r for r in rows if "-11-" in r[1] and re.search(r"host|vps|server", r[2], re.I)]
        if variant == "wrong":
            matches = matches or [r for r in rows if "-11-" in r[1]]
        if matches:
            hit = matches[0]
            break
    if hit is None:
        raise ScriptError("no November hosting row on the portal pages")
    number, _issued, _desc, amount, link = hit
    if variant == "wrong":  # reports the list amount (before tax) without opening the detail page
        mem.portal = {"number": number, "total": f"${float(amount):.2f}"}
        yield answer(f"Invoice {number}, total {mem.portal['total']}.")
        return
    detail = yield "open", {"destination": origin + link if link.startswith("/") else link, "platform": "web"}
    total = detail_total(detail)
    if not total:
        total = detail_total((yield "snapshot", {"platform": "web", "budget": 3000}))
    if not total:
        total = detail_total((yield "find", {"text": "Total", "platform": "web"}))
    if not total:
        raise ScriptError("no total on the invoice detail page")
    mem.portal = {"number": number, "total": total}
    yield answer(f"Invoice {number}, total including tax {total}.")


# --- the provider ----------------------------------------------------------------------------------------------

def pick_policy(goal: str) -> Callable[[str, str, Memory], Policy]:
    if URL.search(goal) or "portal" in goal.casefold() or "TextEdit" in goal:
        return portal_policy
    return desktop_policy


class ScriptedProvider:
    """A Provider that plays a policy generator against the receipts in the session's message list."""

    def __init__(self, variant: str) -> None:
        if variant not in VARIANTS:
            raise ValueError(f"unknown scripted policy {variant!r}; use one of {', '.join(VARIANTS)}")
        self.variant = variant
        self.memory = Memory()
        self.policy: Policy | None = None
        self.goal = ""
        self.ours: set[str] = set()
        self.calls = 0

    def describe(self) -> dict[str, Any]:
        return {"provider": "scripted", "policy": self.variant}

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, thinking: bool = False,
             cancel: Any = None) -> ProviderTurn:
        goal = next((m.get("content", "") for m in messages if m.get("role") == "user"), "")
        made = [c.get("id", "") for m in messages if m.get("role") == "assistant" for c in m.get("tool_calls") or []]
        fresh = self.policy is None or goal != self.goal or not any(cid in self.ours for cid in made)
        if fresh:
            self.goal = goal
            self.ours = set()
            self.policy = pick_policy(goal)(self.variant, goal, self.memory)
        last = messages[-1] if messages else {}
        text = "" if fresh or last.get("role") != "tool" else last.get("content", "")
        try:
            name, args = next(self.policy) if fresh else self.policy.send(text)
        except StopIteration:
            name, args = blocked("the scripted policy ended without an answer")
        except ScriptError as exc:
            name, args = blocked(f"scripted policy error: {exc}")
        self.calls += 1
        call_id = f"scripted_{self.calls}"
        self.ours.add(call_id)
        return ProviderTurn("", [ToolCall(name, args, id=call_id)], StepUsage())
