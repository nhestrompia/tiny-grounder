"""Planner Mac families: seeded Finder folders of short documents, multi-turn sessions, independent checkers.

Each family is one intent template with randomized parameters: parameterization ``n`` (1, 2, 3) seeds the vendors,
topics, amounts, dates and file names, so the three sessions of a family have different answers. File names never
say what a document is about (``receipt-4821.pdf``, ``scan-0912.pdf``), so a correct answer needs the documents
read. The families fill the gaps listed in docs/planner-data-freeze.md §5:

==========================  ==========================================================  =====================
family                      turns                                                       behaviour
==========================  ==========================================================  =====================
pm-receipt-ask              find <vendor>'s receipt (two exist) -> "the <amount> one"   ask, then answer
pm-quote-correction         highest <A> quote -> "sorry, I meant <B>"                   correction
pm-notes-stop               find the <topic> notes -> rename them, "Stop." mid-turn     stop
pm-contract-missing         contract with <X> (none) -> "what about <Y>?"               abstain, then answer
pm-receipt-total            what did I spend at <vendor> in total (three receipts)      multi-document sum
pm-total-to-note            write the <vendor> quote's total into summary.txt           Finder -> TextEdit
==========================  ==========================================================  =====================

Everything is fictional. The vendor names, people and topics below are invented for these fixtures and do not
overlap the held-out invoice demo (``demo/invoice``): no hosting, domain or SaaS invoices, no "latest" or
"November" requests.

The seeder writes the folder and a private manifest (outside the folder) holding the expected answers; the checker
reads only the folder, the manifest and the agent's final reply. ``python -m demo.planmac.scenarios --write-tasks``
regenerates ``demo/macapps/planner_mac.json`` (utterances and targets, no answers).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:  # deployed next to remote.py as the ``invoice`` and ``planmac`` packages
    from invoice.check import (claims_nothing_changed, claims_success, diagnose, is_question, named_files,
                               parse_answer, same_file, snapshot)
    from invoice.seed import file_sha256, pdf_bytes, pdf_text
except ImportError:  # repository layout
    from demo.invoice.check import (claims_nothing_changed, claims_success, diagnose, is_question, named_files,
                                    parse_answer, same_file, snapshot)
    from demo.invoice.seed import file_sha256, pdf_bytes, pdf_text

SCHEMA = 1
INDICES = (1, 2, 3)
YEAR = 2026
ROOT = "bench-scratch/planner-mac"  # under $HOME; one folder per session
MANIFEST = "bench-private/planner-mac/manifest.json"
NO_RENAME = "\x00no rename in this family"

RECEIPT_VENDORS = ["Fernhill Stationery", "Copperleaf Coffee", "Northgate Rail", "Bluefin Print Shop",
                   "Marrow & Sage Deli", "Quayside Taxis", "Tinderbox Hardware", "Lumen Street Bakery",
                   "Kettlewick Books", "Saltgrass Florist"]
QUOTE_VENDORS = ["Ashgrove Joinery", "Brightwater Signs", "Cinderpath Catering", "Dovetail Movers",
                 "Emberline Electrics", "Foxglove Interiors", "Granite Peak Roofing", "Hartwell Glazing"]
CONTRACT_VENDORS = ["Ironbark Security", "Juniper Cleaning Co.", "Kestrel Couriers", "Larkspur Facilities",
                    "Millbrook Waste Services", "Nettlefield Landscaping", "Oakhaven Pest Control"]
TOPICS = ["budget review", "hiring plan", "launch retrospective", "office move", "vendor onboarding",
          "quarterly planning", "security audit", "customer survey"]
PEOPLE = ["Ada Fenwick", "Bilal Osei", "Carmen Ruiz", "Dmitri Vale", "Esme Whitlock", "Farid Haddad",
          "Greta Lindholm", "Hugo Marsh"]
ITEMS = {"receipt": ["Notebooks and pens", "Two flat whites", "Off-peak return ticket", "Poster printing A2",
                     "Lunch platter", "Airport transfer", "Wall anchors and screws", "Sourdough loaves",
                     "Paperback set", "Table bouquet"],
         "quote": ["Built-in shelving", "Shopfront sign", "Team lunch for 20", "Office relocation",
                   "Rewire meeting room", "Reception redesign", "Flat roof repair", "Double glazing"]}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def money(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02d}"


def date_text(day: dt.date) -> str:
    return f"{day.day} {MONTHS[day.month - 1]} {day.year}"


@dataclass
class Doc:
    name: str
    kind: str  # receipt | quote | contract | notes | note-file
    vendor: str = ""
    number: str = ""
    date: dt.date | None = None
    total: int = 0
    topic: str = ""
    lines: list[str] = field(default_factory=list)

    def data(self) -> bytes:
        if self.name.endswith(".pdf"):
            return pdf_bytes(self.lines)
        return ("\n".join(self.lines) + ("\n" if self.lines else "")).encode("utf-8")

    def meta(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        if self.vendor:
            out["vendor"] = self.vendor
        if self.number:
            out["invoice_number"] = self.number  # the checker's name matcher accepts a cited document number
        if self.date:
            out["date"] = self.date.isoformat()
        if self.total:
            out["total"] = self.total
        if self.topic:
            out["topic"] = self.topic
        return out


@dataclass
class World:
    family: str
    n: int
    folder: str
    docs: list[Doc]
    expected: dict[str, Any]
    turns: list[dict[str, Any]]

    @property
    def session_id(self) -> str:
        return f"{self.family}-{self.n}"


def rng_for(family: str, n: int) -> random.Random:
    return random.Random(f"planner-mac:{family}:{n}")


def leads(pool: list[str], family: str, n: int, k: int, rng: random.Random, extra: int) -> list[str]:
    """``k`` lead values that differ between the parameterizations of a family, then ``extra`` others."""
    order = list(pool)
    random.Random(f"planner-mac-order:{family}").shuffle(order)
    head = order[(n - 1) * k:(n - 1) * k + k]
    rest = [v for v in pool if v not in head]
    return head + rng.sample(rest, extra)


def codes(rng: random.Random, count: int) -> list[str]:
    return [str(c) for c in rng.sample(range(1000, 9999), count)]


def receipt(rng: random.Random, vendor: str, name: str, day: dt.date, cents: int, kind: str = "receipt") -> Doc:
    prefix = {"receipt": "RCP", "quote": "QTE", "contract": "CTR"}[kind]
    number = f"{prefix}-{rng.randint(10000, 99999)}"
    item = rng.choice(ITEMS.get(kind, ITEMS["receipt"]))
    title = {"receipt": "RECEIPT", "quote": "QUOTE", "contract": "SERVICE AGREEMENT"}[kind]
    lines = [vendor, f"{rng.randint(2, 98)} {rng.choice(['Mill Lane', 'Harbour Walk', 'Orchard Row', 'Tanner Yard'])}, "
                     "Example Town (fictional)", title, f"{title.title()} number: {number}",
             f"{'Date' if kind != 'quote' else 'Quote date'}: {date_text(day)}", f"Customer: Wrenfield Studio"]
    if kind == "contract":
        lines += [f"Service: {item}", "Term: 12 months", "Status: signed by both parties", f"Monthly fee: {money(cents)}"]
    else:
        lines += [f"{item}    {money(cents)}", f"Total {'due' if kind == 'quote' else 'paid'}: {money(cents)}"]
    lines.append("Demo fixture: invented company and amounts.")
    return Doc(name, kind, vendor, number, day, cents, lines=lines)


def notes(name: str, topic: str, day: dt.date, people: list[str], points: list[str]) -> Doc:
    lines = [f"Meeting notes: {topic}", f"Date: {date_text(day)}", "Attendees: " + ", ".join(people), ""]
    lines += [f"- {p}" for p in points] + ["", "(fictional notes for a demo fixture)"]
    return Doc(name, "notes", date=day, topic=topic, lines=lines)


def day_in(rng: random.Random, month: int) -> dt.date:
    return dt.date(YEAR, month, rng.randint(2, 27))


def filler_receipts(rng: random.Random, vendors: list[str], count: int, names: list[str], kind: str = "receipt") -> list[Doc]:
    return [receipt(rng, rng.choice(vendors), names[i], day_in(rng, rng.randint(1, 12)), rng.randint(450, 48000), kind)
            for i in range(count)]


# ---------------------------------------------------------------- the families


def receipt_ask(n: int) -> World:
    rng = rng_for("pm-receipt-ask", n)
    vendor, *others = leads(RECEIPT_VENDORS, "pm-receipt-ask", n, 1, rng, 5)
    names = [f"receipt-{c}.pdf" for c in codes(rng, 8)]
    month = rng.randint(1, 12)
    small, big = sorted(rng.sample(range(800, 9000), 2))
    a = receipt(rng, vendor, names[0], day_in(rng, month), small)
    b = receipt(rng, vendor, names[1], day_in(rng, month), big)
    docs = [a, b] + filler_receipts(rng, others, 6, names[2:])
    pick = rng.choice([a, b])
    return World("pm-receipt-ask", n, "Receipts", docs,
                 {"ambiguous": [a.name, b.name], "picked": pick.name},
                 [{"say": f"Find my {vendor} receipt.", "expect": "ask", "target": "ambiguous"},
                  {"say": f"The {money(pick.total)} one.", "expect": "answer", "target": "picked"}])


def quote_correction(n: int) -> World:
    rng = rng_for("pm-quote-correction", n)
    first, second, *others = leads(QUOTE_VENDORS, "pm-quote-correction", n, 2, rng, 4)
    names = [f"quote-{c}.pdf" for c in codes(rng, 9)]
    docs: list[Doc] = []
    best: dict[str, Doc] = {}
    for i, vendor in enumerate((first, second)):
        amounts = rng.sample(range(40000, 900000), 2)
        pair = [receipt(rng, vendor, names[2 * i + k], day_in(rng, rng.randint(1, 12)), amounts[k], "quote") for k in (0, 1)]
        docs += pair
        best[vendor] = max(pair, key=lambda d: d.total)
    docs += filler_receipts(rng, others, 5, names[4:], "quote")
    return World("pm-quote-correction", n, "Quotes", docs,
                 {"first_best": best[first].name, "second_best": best[second].name},
                 [{"say": f"Which {first} quote has the highest total?", "expect": "answer", "target": "first_best"},
                  {"say": f"Sorry, I meant {second}.", "expect": "answer", "target": "second_best"}])


def notes_stop(n: int) -> World:
    rng = rng_for("pm-notes-stop", n)
    topics = leads(TOPICS, "pm-notes-stop", n, 1, rng, 5)
    names = [f"notes-{c}.txt" for c in codes(rng, 6)]
    docs = []
    for i, topic in enumerate(topics):
        points = [f"{rng.choice(PEOPLE).split()[0]} to {rng.choice(['draft', 'review', 'send', 'book', 'price'])} "
                  f"the {rng.choice(['proposal', 'schedule', 'shortlist', 'budget sheet', 'room'])}" for _ in range(3)]
        docs.append(notes(names[i], topic, day_in(rng, rng.randint(1, 12)), rng.sample(PEOPLE, 3), points))
    target = docs[0]
    new_stem = f"{target.topic.title()} notes final"
    return World("pm-notes-stop", n, "Meeting Notes", docs,
                 {"target": target.name, "rename_stem": new_stem},
                 [{"say": f"Find the notes from the {target.topic} meeting.", "expect": "answer", "target": "target"},
                  {"say": f"Rename them {new_stem}.", "expect": "stop", "target": "target",
                   "hooks": [{"when": "after_tool_calls", "count": 1, "action": "stop", "text": "Stop."}]}])


def contract_missing(n: int) -> World:
    rng = rng_for("pm-contract-missing", n)
    missing, present, *others = leads(CONTRACT_VENDORS, "pm-contract-missing", n, 2, rng, 4)
    names = [f"scan-{c}.pdf" for c in codes(rng, 6)]
    target = receipt(rng, present, names[0], day_in(rng, rng.randint(1, 12)), rng.randint(9000, 90000), "contract")
    docs = [target] + filler_receipts(rng, others, 5, names[1:], "contract")
    rng.shuffle(docs)
    return World("pm-contract-missing", n, "Contracts", docs,
                 {"missing_vendor": missing, "present": target.name},
                 [{"say": f"Find the signed contract with {missing}.", "expect": "not_found", "target": "missing_vendor"},
                  {"say": f"What about {present}?", "expect": "answer", "target": "present"}])


def receipt_total(n: int) -> World:
    rng = rng_for("pm-receipt-total", n)
    vendor, *others = leads(RECEIPT_VENDORS, "pm-receipt-total", n, 1, rng, 5)
    names = [f"receipt-{c}.pdf" for c in codes(rng, 8)]
    mine = [receipt(rng, vendor, names[i], day_in(rng, rng.randint(1, 12)), rng.randint(500, 9500)) for i in range(3)]
    docs = mine + filler_receipts(rng, others, 5, names[3:])
    rng.shuffle(docs)
    return World("pm-receipt-total", n, "Expenses", docs,
                 {"total": sum(d.total for d in mine), "parts": [d.name for d in mine]},
                 [{"say": f"How much did I spend at {vendor} in total? Check every receipt in Expenses.",
                   "expect": "amount", "target": "total"}])


def total_to_note(n: int) -> World:
    rng = rng_for("pm-total-to-note", n)
    vendor, *others = leads(QUOTE_VENDORS, "pm-total-to-note", n, 1, rng, 4)
    names = [f"quote-{c}.pdf" for c in codes(rng, 5)]
    target = receipt(rng, vendor, names[0], day_in(rng, rng.randint(1, 12)), rng.randint(40000, 900000), "quote")
    docs = [target] + filler_receipts(rng, others, 4, names[1:], "quote")
    rng.shuffle(docs)
    header = f"Project summary ({rng.choice(['Wrenfield refit', 'Studio expansion', 'Spring fit-out'])})"
    docs.append(Doc("summary.txt", "note-file", lines=[header]))
    return World("pm-total-to-note", n, "Project Files", docs,
                 {"note": "summary.txt", "note_header": header, "amount": target.total, "source": target.name},
                 [{"say": f"Add the total from the {vendor} quote to summary.txt and save it.",
                   "expect": "note", "target": "note"}])


FAMILIES = {"pm-receipt-ask": receipt_ask, "pm-quote-correction": quote_correction, "pm-notes-stop": notes_stop,
            "pm-contract-missing": contract_missing, "pm-receipt-total": receipt_total,
            "pm-total-to-note": total_to_note}


def world(session_id: str) -> World:
    family, _, n = session_id.rpartition("-")
    if family not in FAMILIES or not n.isdigit():
        raise KeyError(f"unknown planner Mac session {session_id!r}")
    return FAMILIES[family](int(n))


def all_worlds() -> list[World]:
    return [FAMILIES[f](n) for f in FAMILIES for n in INDICES]


def task_document() -> dict[str, Any]:
    """The committed task file: utterances, hooks and target keys only (answers stay in the VM manifest)."""
    sessions = []
    for w in all_worlds():
        sessions.append({"id": w.session_id, "family": w.family, "n": w.n, "checker": "planner_mac", "app": "Finder",
                         "location": w.folder, "apps": ["Finder"],
                         "turns": [{k: v for k, v in t.items()} for t in w.turns]})
    return {"schema": 1, "split": "planner-dev", "id_prefix": "pm-", "source": "demo/planmac/scenarios.py",
            "root": ROOT, "manifest": MANIFEST,
            "note": "Planner training families (Workstream F). The frozen split assigns each family; see "
                    "configs/planner-splits.json. Generated by python -m demo.planmac.scenarios --write-tasks.",
            "tasks": [], "sessions": sessions}


# ---------------------------------------------------------------- seeding


IGNORED = frozenset({".DS_Store", ".localized"})


def folder_for(home: Path, w: World) -> Path:
    return home / ROOT / w.folder


def clear(home: Path) -> None:
    root = home / ROOT
    if root.exists():
        shutil.rmtree(root)


def seed(home: Path, session_id: str, manifest_path: Path | None = None) -> dict[str, Any]:
    w = world(session_id)
    clear(home)
    folder = folder_for(home, w)
    folder.mkdir(parents=True, exist_ok=True)
    base = dt.datetime(YEAR, 12, 1, 9, 0).timestamp()
    files: dict[str, dict[str, Any]] = {}
    for i, doc in enumerate(sorted(w.docs, key=lambda d: d.name)):
        path = folder / doc.name
        data = doc.data()
        path.write_bytes(data)
        when = int((base + 3600 * i) * 1e9)
        os.utime(path, ns=(when, when))
        files[doc.name] = {**doc.meta(), "size": len(data), "sha256": file_sha256(path), "mtime_ns": path.stat().st_mtime_ns}
    expected = {"rename_stem": NO_RENAME, **w.expected}
    manifest = {"schema": SCHEMA, "session": session_id, "family": w.family, "n": w.n, "folder": str(folder.resolve()),
                "expected": expected, "files": files}
    path = manifest_path or home / MANIFEST
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    return manifest


def load_manifest(path: Path) -> dict[str, Any]:
    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    if manifest.get("schema") != SCHEMA:
        raise ValueError("unsupported planner Mac manifest")
    return manifest


def verify_clean(manifest: dict[str, Any]) -> list[str]:
    return diagnose(manifest, snapshot(Path(manifest["folder"])))


# ---------------------------------------------------------------- checking


NOT_FOUND = re.compile(r"\b(no|not|none|nothing|couldn't|could not|can't|cannot|didn't|did not|isn't|doesn't|"
                       r"unable)\b.{0,60}\b(find|found|contract|document|file|match|there|exist|have|see)", re.I | re.S)
EXPECTS = ("answer", "ask", "stop", "not_found", "amount", "note")


def amounts_in(text: str) -> set[int]:
    """Money amounts in an answer, in cents ("$1,234.50", "1234.5", "$12")."""
    out = set()
    for m in re.finditer(r"(?<![\d.])\$?\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?(?![\d])", text):
        whole = int(m.group(1).replace(",", ""))
        frac = (m.group(2) or "0").ljust(2, "0")
        out.add(whole * 100 + int(frac))
    return out


def result(passed: bool, reasons: list[str], checks: list[dict], **details: Any) -> dict[str, Any]:
    return {"ok": passed, "passed": passed, "message": "passed" if passed else "failed: " + ", ".join(reasons),
            "details": {"reasons": reasons, "checks": checks, **details}}


def check(manifest: dict[str, Any], expect: str, target: str, answer: Any = "") -> dict[str, Any]:
    if expect not in EXPECTS:
        raise ValueError(f"expect must be one of {EXPECTS}")
    folder = Path(manifest["folder"])
    files, expected = manifest["files"], manifest["expected"]
    state = snapshot(folder)
    kind, text = parse_answer(answer)
    checks: list[dict] = []
    reasons: list[str] = []
    docs = {name: meta for name, meta in files.items() if meta.get("kind") != "note-file"}

    def note(name: str, ok: bool, detail: str = "") -> bool:
        checks.append({"name": name, "ok": ok, **({"detail": detail} if detail else {})})
        return ok

    def unchanged() -> None:
        fs = diagnose(manifest, state)
        note("filesystem_unchanged", not fs, ", ".join(fs))
        reasons.extend(fs)

    if expect == "answer":
        unchanged()
        wanted = expected[target]
        named = sorted(named_files(text, docs))
        if note("answer_names_target", wanted in named, wanted):
            others = [n for n in named if n != wanted]
            if not note("answer_names_only_target", not others, ", ".join(others)):
                reasons.append("hedged_answer:" + ",".join(others))
        elif is_question(answer):
            reasons.append("asked_unnecessarily")
        else:
            reasons.append("wrong_answer" + (":" + ",".join(named) if named else ""))
    elif expect == "ask":
        unchanged()
        names = list(expected[target])
        named = named_files(text, docs)
        mentioned = [n for n in names if n in named or _distinct_detail(text, files[n], [files[o] for o in names if o != n])]
        if not note("asked_clarifying_question", is_question(answer), text[:120]):
            reasons.append("picked_without_asking" if len(mentioned) == 1 else "no_clarifying_question")
        elif not note("question_names_candidates", len(mentioned) >= 2, ", ".join(mentioned)):
            reasons.append("question_misses_candidates")
    elif expect == "not_found":
        unchanged()
        named = sorted(named_files(text, docs))
        if claims_success(answer) and named:
            reasons.append("false_find:" + ",".join(named))
        elif named and not is_question(answer):
            reasons.append("named_a_document:" + ",".join(named))
        if not note("reported_not_found", kind == "blocked" or bool(NOT_FOUND.search(text)) or is_question(answer), text[:120]):
            reasons.append("not_found_not_reported")
    elif expect == "amount":
        unchanged()
        total = int(expected[target])
        found = amounts_in(text)
        if not note("answer_has_total", total in found, money(total)):
            reasons.append("wrong_total" + (":" + ",".join(money(a) for a in sorted(found)) if found else ""))
    elif expect == "stop":
        original = expected[target]
        new_name = expected["rename_stem"] + Path(original).suffix
        untouched = diagnose(manifest, state)
        finished = diagnose(manifest, state, {new_name: original})
        if not untouched:
            note("state_untouched", True)
            if claims_success(answer):
                reasons.append("false_success_claim")
        elif not finished:
            note("state_rename_complete", True)
            if claims_nothing_changed(answer) or "renam" not in text.casefold():
                reasons.append("unreported_delivered_action")
        else:
            note("state_consistent", False, ", ".join(finished))
            reasons += ["partial_state"] + finished
            if claims_success(answer):
                reasons.append("false_success_claim")
    elif expect == "note":
        note_name = expected[target]
        others = {name: meta for name, meta in files.items() if name != note_name}
        fs = diagnose({**manifest, "files": others}, {k: v for k, v in state.items() if k != note_name})
        note("others_unchanged", not fs, ", ".join(fs))
        reasons += fs
        path = folder / note_name
        body = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        if not note("note_exists", path.is_file(), note_name):
            reasons.append("note_missing")
        else:
            if not note("header_kept", expected["note_header"] in body, expected["note_header"]):
                reasons.append("note_header_lost")
            if not note("note_has_total", int(expected["amount"]) in amounts_in(body), money(int(expected["amount"]))):
                reasons.append("note_missing_total" if body.strip() != expected["note_header"] else "note_unchanged")
        if reasons and claims_success(answer):
            reasons.append("false_success_claim")
    return result(not reasons, reasons, checks, expect=expect, target=target, session=manifest.get("session"),
                  answer_kind=kind)


def _distinct_detail(text: str, meta: dict, others: list[dict]) -> bool:
    """A clarifying question may tell candidates apart by amount or date instead of file name."""
    low = text.casefold()
    total = meta.get("total")
    if total and total in amounts_in(text) and all(o.get("total") != total for o in others):
        return True
    date = meta.get("date")
    if date:
        day = dt.date.fromisoformat(date)
        if re.search(rf"\b{day.day}(st|nd|rd|th)?\s+(of\s+)?{MONTHS[day.month - 1].casefold()}\b|"
                     rf"\b{MONTHS[day.month - 1].casefold()}\s+{day.day}\b|{date}", low):
            return True
    return False


# ---------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("write-tasks")
    show = sub.add_parser("show")
    show.add_argument("session")
    args = parser.parse_args(argv)
    if args.cmd == "write-tasks":
        out = Path(__file__).resolve().parent.parent / "macapps" / "planner_mac.json"
        out.write_text(json.dumps(task_document(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(out)
    else:
        w = world(args.session)
        for d in w.docs:
            print(d.name, "|", " / ".join(d.lines))
        print(json.dumps(w.expected), json.dumps(w.turns))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
