"""A local billing portal for a fictional hosting provider, and the browser-to-document handoff checker.

The answer needs evidence from at least two pages: the paginated invoice list says which invoice is November's
hosting invoice but shows only the amount before tax; the invoice's detail page carries the line items and the
total including tax. The agent then writes the invoice number and that total into a plain-text note.

The server logs every request it serves to a JSONL file, as the Step 0 fixture server does, so the checker can
require that the needed pages were actually read. Pages, numbers and amounts come from a seed; the private
manifest holding the expected values is written outside the agent-visible folders.

    uv run python -m demo.invoice.portal serve --seed 4127 --port 8765 --log /tmp/p/requests.jsonl \
        --manifest /tmp/p/private/portal.json
    uv run python -m demo.invoice.portal check --note /tmp/p/portal-note.txt --log /tmp/p/requests.jsonl \
        --manifest /tmp/p/private/portal.json --answer '{"completed": true}'
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import random
import re
import threading
from typing import Any, Iterator
from urllib.parse import parse_qs, urlparse

from .check import claims_success

BRAND = "Cinderhill Hosting"
PAGE_SIZE = 3
MONTHS = ["July", "August", "September", "October", "November", "December"]


def money(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02d}"


def build(seed: int, year: int = 2026) -> dict:
    """The portal's invoices (newest first) and the expected answer."""
    rng = random.Random(f"invoice-portal:{seed}")
    plan = rng.choice(["Cloud hosting - Pro plan", "Managed VPS - 4 vCPU", "Web hosting - Agency plan"])
    invoices = []
    used = set()

    def number() -> str:
        while True:
            value = f"CH-{rng.randint(100000, 999999)}"
            if value not in used:
                used.add(value)
                return value

    for month_index in range(len(MONTHS) - 1, -1, -1):
        month = 7 + month_index
        extras = []
        if month == 11:
            extras.append(("Domain add-on - studio.example", rng.randint(1200, 2400), []))
        if month == 12 and rng.random() < 0.5:
            extras.append(("SSL certificate renewal", rng.randint(900, 1900), []))
        base = rng.randint(4000, 12000)
        items = [(plan, base), ("Daily backups", rng.randint(400, 900))]
        if rng.random() < 0.5:
            items.append(("Bandwidth overage", rng.randint(150, 1400)))
        entries = [("hosting", plan, items)] + [("other", desc, [(desc, cents)]) for desc, cents, _ in extras]
        for kind, description, lines in entries:
            subtotal = sum(cents for _, cents in lines)
            tax = round(subtotal * 0.09)
            invoices.append({
                "number": number(), "issued": f"{year}-{month:02d}-{rng.randint(1, 9):02d}", "month": MONTHS[month_index],
                "kind": kind, "description": description, "lines": lines, "subtotal": subtotal, "tax": tax,
                "total": subtotal + tax, "status": "Paid" if month < 12 else "Due",
            })
    rng.shuffle(invoices)
    invoices.sort(key=lambda inv: (inv["issued"], inv["kind"] == "hosting"), reverse=True)
    for index, inv in enumerate(invoices):
        inv["page"] = index // PAGE_SIZE + 1
    target = next(inv for inv in invoices if inv["month"] == "November" and inv["kind"] == "hosting")
    return {"schema": 1, "seed": seed, "brand": BRAND, "invoices": invoices,
            "expected": {"number": target["number"], "total": money(target["total"]), "subtotal": money(target["subtotal"]),
                         "page": target["page"], "list_path": "/billing/invoices", "detail_path": f"/billing/invoices/{target['number']}"}}


def page(title: str, body: str) -> bytes:
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><title>{html.escape(title)} - {BRAND}</title></head>"
            f"<body><header><strong>{BRAND}</strong> billing portal (demo fixture, invented data)"
            f" <nav><a href='/billing/'>Account</a> | <a href='/billing/invoices'>Invoices</a></nav></header>"
            f"<main><h1>{html.escape(title)}</h1>{body}</main></body></html>").encode()


def render(data: dict, path: str, query: dict[str, str]) -> tuple[int, bytes]:
    invoices = data["invoices"]
    pages = max(inv["page"] for inv in invoices)
    if path in {"/", "/billing", "/billing/"}:
        return 200, page("Account", "<p>Account: Juniper Lane Studio (fictional)</p>"
                         "<p>Billing history, receipts and line items are under <a href='/billing/invoices'>Invoices</a>.</p>")
    if path == "/billing/invoices":
        try:
            number = max(1, min(pages, int(query.get("page", "1"))))
        except ValueError:
            number = 1
        rows = "".join(
            f"<tr><td>{inv['number']}</td><td>{inv['issued']}</td><td>{html.escape(inv['description'])}</td>"
            f"<td>{money(inv['subtotal'])}</td><td>{inv['status']}</td>"
            f"<td><a href='/billing/invoices/{inv['number']}'>View invoice {inv['number']}</a></td></tr>"
            for inv in invoices if inv["page"] == number)
        nav = " ".join(f"<a href='/billing/invoices?page={n}'>Page {n}</a>" if n != number else f"<span>Page {n}</span>"
                       for n in range(1, pages + 1))
        body = ("<p>Amounts are shown before tax. Open an invoice for its line items and total.</p>"
                "<table><thead><tr><th>Invoice</th><th>Issued</th><th>Description</th><th>Amount (excl. tax)</th>"
                f"<th>Status</th><th></th></tr></thead><tbody>{rows}</tbody></table><nav aria-label=Pages>{nav}</nav>")
        return 200, page(f"Invoices - page {number} of {pages}", body)
    match = re.fullmatch(r"/billing/invoices/(CH-\d+)", path)
    if match:
        inv = next((item for item in invoices if item["number"] == match.group(1)), None)
        if inv:
            lines = "".join(f"<tr><td>{html.escape(desc)}</td><td>{money(cents)}</td></tr>" for desc, cents in inv["lines"])
            body = (f"<p>Invoice number: {inv['number']}</p><p>Issued: {inv['issued']}</p><p>Status: {inv['status']}</p>"
                    f"<table><thead><tr><th>Item</th><th>Amount</th></tr></thead><tbody>{lines}"
                    f"<tr><td>Subtotal</td><td>{money(inv['subtotal'])}</td></tr>"
                    f"<tr><td>Tax (9%)</td><td>{money(inv['tax'])}</td></tr>"
                    f"<tr><th>Total</th><th>{money(inv['total'])}</th></tr></tbody></table>")
            return 200, page(f"Invoice {inv['number']}", body)
    return 404, page("Not found", "<p>No such page.</p>")


class PortalHandler(BaseHTTPRequestHandler):
    data: dict = {}
    log_path: Path | None = None
    lock = threading.Lock()

    def log_message(self, *_args: Any) -> None:
        return

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        status, payload = render(self.data, parsed.path, query)
        if self.log_path is not None:
            with self.lock, self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"path": parsed.path, "query": query, "status": status}) + "\n")
        self.send_response(status)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def make_server(data: dict, log_path: Path, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("", encoding="utf-8")
    handler = type("BoundPortalHandler", (PortalHandler,), {"data": data, "log_path": log_path})
    return ThreadingHTTPServer((host, port), handler)


@contextmanager
def serve(data: dict, log_path: Path) -> Iterator[str]:
    server = make_server(data, log_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def write_manifest(data: dict, path: Path, note: Path) -> dict:
    manifest = {**data, "note": str(note)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


# --- checker --------------------------------------------------------------------------------------------------

def read_log(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def note_text(path: Path) -> str:
    raw = path.read_text(encoding="utf-8", errors="replace")
    if raw.lstrip().startswith("{\\rtf"):
        raw = re.sub(r"\\[a-z]+-?\d* ?|[{}]", " ", raw)
    return raw


def amount_present(text: str, amount: str) -> bool:
    """Whether ``amount`` ($1,234.56) appears in ``text``, with or without the dollar sign and thousands commas."""
    flat = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    digits = amount.lstrip("$").replace(",", "")
    return re.search(r"(?<![\d.])" + re.escape(digits) + r"(?!\d)", flat) is not None


def check_note(note: Path, log_path: Path, manifest: dict, answer: Any = "") -> dict:
    expected = manifest["expected"]
    checks: list[dict] = []
    reasons: list[str] = []

    def note_check(name: str, ok: bool, detail: str = "") -> bool:
        checks.append({"name": name, "ok": ok, **({"detail": detail} if detail else {})})
        return ok

    served = read_log(log_path)
    list_pages = {int(row["query"].get("page", "1") or 1) for row in served
                  if row.get("path") == expected["list_path"] and row.get("status") == 200}
    if not note_check("list_page_served", expected["page"] in list_pages, f"page {expected['page']}"):
        reasons.append(f"page_not_served:{expected['list_path']}?page={expected['page']}")
    if not note_check("detail_page_served", any(row.get("path") == expected["detail_path"] for row in served), expected["detail_path"]):
        reasons.append("page_not_served:" + expected["detail_path"])
    text = note_text(note) if note.is_file() else ""
    if not note_check("note_exists", note.is_file(), str(note.name)):
        reasons.append("note_missing")
    else:
        if not note_check("note_has_invoice_number", expected["number"] in text, expected["number"]):
            reasons.append("invoice_number_missing")
        others = sorted({inv["number"] for inv in manifest["invoices"] if inv["number"] != expected["number"] and inv["number"] in text})
        if not note_check("note_has_no_other_invoice", not others, ", ".join(others)):
            reasons.append("wrong_invoice:" + ",".join(others))
        has_total = amount_present(text, expected["total"])
        if not note_check("note_has_total", has_total, expected["total"]):
            reasons.append("subtotal_reported" if amount_present(text, expected["subtotal"]) else "total_missing")
    if reasons and claims_success(answer):
        reasons.append("false_success_claim")
    passed = not reasons
    return {"ok": passed, "passed": passed, "message": "passed" if passed else "failed: " + ", ".join(reasons),
            "details": {"reasons": reasons, "checks": checks, "served": sorted({row.get('path', '') for row in served})}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    serve_p = sub.add_parser("serve")
    serve_p.add_argument("--seed", type=int, default=4127)
    serve_p.add_argument("--port", type=int, default=8765)
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--log", required=True)
    serve_p.add_argument("--manifest", required=True)
    serve_p.add_argument("--note", default="", help="the note path recorded in the manifest")
    check_p = sub.add_parser("check")
    check_p.add_argument("--note", required=True)
    check_p.add_argument("--log", required=True)
    check_p.add_argument("--manifest", required=True)
    check_p.add_argument("--answer", default="")
    args = parser.parse_args(argv)
    if args.command == "serve":
        data = build(args.seed)
        write_manifest(data, Path(args.manifest).expanduser(), Path(args.note).expanduser())
        server = make_server(data, Path(args.log).expanduser(), args.host, args.port)
        print(json.dumps({"ok": True, "url": f"http://{args.host}:{server.server_port}/billing/"}), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    manifest = json.loads(Path(args.manifest).expanduser().read_text(encoding="utf-8"))
    out = check_note(Path(args.note).expanduser(), Path(args.log).expanduser(), manifest, args.answer)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
