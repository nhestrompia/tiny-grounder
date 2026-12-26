"""Web task families for planner training data (Workstream E): our own fixture site and cleared docs sites.

Two kinds of task live here:

* **Fixture families** (``fx-*``) on a small generated site that the local-agent bench serves itself under ``/fx/``.
  Each family has randomized parameters: index ``n`` seeds the names, numbers and orderings of its pages, so the
  three parameterizations of a family have different answers. They cover the behaviours the frozen pool lacks:
  asking when a request is ambiguous, corrections and changed goals across turns, stopping before a form is sent,
  abstaining (``not_found`` and ``blocked`` endings) and multi-page synthesis (pagination and several detail
  pages). Every turn has a checker that reads the fixture server's own request and submission log, so an answer
  without the page visits behind it is scored ``unsupported``.
* **Live docs families** (``live-*``) on sites cleared for training (``TRAIN_OK_HOSTS`` in
  ``tools/planner_data_freeze.py``): read-only questions whose answers were pinned from the pages on 25 Dec 2026.
  Their checkers require the answer to appear in a tool receipt and a receipt from the right page.

``DOCS_RERECORD`` lists the existing cleared docs-site tasks (``demo/tasks*.yaml``) whose families are in the
frozen dev split; they are re-recorded on the current tool surface as they are.
"""
from __future__ import annotations

import html
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

REPO = Path(__file__).resolve().parent.parent
PREFIX = "/fx"
INDICES = (1, 2, 3)

FIRST = ["Dana", "Priya", "Marco", "Lena", "Omar", "Sofia", "Tomas", "Yuki", "Grace", "Ivan", "Nora", "Felix",
         "Amara", "Jonah", "Elif", "Ravi", "Clara", "Mateo", "Hana", "Bruno"]
LAST = ["Okafor", "Lindqvist", "Ferreira", "Nakamura", "Haddad", "Novak", "Brennan", "Castillo", "Moreau", "Iyer",
        "Schulz", "Adeyemi", "Kowalski", "Duarte", "Larsen", "Petrov", "Quinn", "Romero", "Sato", "Varga"]
DEPARTMENTS = ["Finance", "Legal", "Marketing", "Engineering", "Support", "Operations", "Design", "Sales"]
CITIES = ["Lisbon", "Denver", "Osaka", "Leeds", "Austin", "Gdansk", "Porto", "Tampere"]
COLORS = ["Red", "Black", "White", "Green", "Blue", "Copper", "Grey", "Yellow"]
MATERIALS = ["Steel", "Ceramic", "Bamboo", "Glass", "Cast Iron", "Walnut"]
NOUNS = ["Kettle", "Teapot", "Desk Lamp", "Cutting Board", "Water Bottle", "Toaster", "Wall Clock", "Lunch Box"]
CATEGORIES = ["Kitchen", "Garden", "Office", "Outdoor"]
STATUSES = ["Shipped", "Processing", "Delivered", "On hold", "Cancelled", "Awaiting pickup"]
CARRIERS = ["Parcelway", "SwiftPost", "NorthFreight"]
SUBJECTS = ["Login page times out", "Invoice shows wrong VAT", "Export misses rows", "Password reset email late",
            "Dashboard chart blank", "Upload stalls at 99%", "Search ignores accents", "Mobile menu overlaps",
            "Calendar sync duplicates", "Report PDF cut off", "Webhook retries twice", "Avatar fails to save",
            "CSV import rejects dates", "Dark mode text unreadable", "Billing page 500 error", "Slow first load",
            "Typo in welcome email", "Filter resets on back", "Session expires early", "Map pins misplaced",
            "Print view missing logo", "Notifications arrive late"]
VENDORS = ["Brightline Supplies", "Harbor Logistics", "Kestrel Print Co", "Moss & Pine Catering", "Orbit Cloud",
           "Quarry Office Furniture", "Tidewater Cleaning"]
TOPICS = ["Billing", "Delivery", "Returns", "Technical support"]
PAGE_SIZE = 7


def rng_for(family: str, n: int) -> random.Random:
    return random.Random(f"planner-web:{family}:{n}")


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>{esc(title)}</title>"
            "<style>body{font:15px sans-serif;margin:18px}table{border-collapse:collapse}"
            "td,th{border:1px solid #bbb;padding:4px 8px;text-align:left}</style></head>"
            f"<body><main><h1>{esc(title)}</h1>{body}</main></body></html>")


def table(headers: list[str], rows: list[list[str]], caption: str = "") -> str:
    head = "".join(f"<th scope=\"col\">{esc(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    cap = f"<caption>{esc(caption)}</caption>" if caption else ""
    return f"<table>{cap}<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def link(href: str, text: str) -> str:
    return f"<a href=\"{esc(href)}\">{esc(text)}</a>"


def pager(base: str, number: int, total: int, label: str) -> str:
    parts = [f"<p>Page {number} of {total}</p><nav aria-label=\"{esc(label)} pages\">"]
    if number > 1:
        parts.append(link(f"{base}/page{number - 1}.html", "Previous"))
    if number < total:
        parts.append(" " + link(f"{base}/page{number + 1}.html", "Next"))
    parts.append("</nav>")
    return "".join(parts)


def facts_list(pairs: list[tuple[str, Any]]) -> str:
    return "<dl>" + "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in pairs) + "</dl>"


def chunks(items: list[Any], size: int = PAGE_SIZE) -> list[list[Any]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def people(rng: random.Random, count: int) -> list[tuple[str, str]]:
    firsts, lasts = rng.sample(FIRST, count), rng.sample(LAST, count)
    return list(zip(firsts, lasts))


def email_of(first: str, last: str) -> str:
    return f"{first}.{last}".casefold() + "@fixture-staff.example"


# ---------------------------------------------------------------- the generated worlds


@dataclass(frozen=True)
class World:
    """One parameterization of one family: its routes (path -> html) and the values its checkers need."""

    family: str
    n: int
    pages: dict[str, str]
    facts: dict[str, Any]

    @property
    def base(self) -> str:
        return f"{PREFIX}/{self.family}/{self.n}"


def staff_ask(n: int) -> World:
    rng = rng_for("staff-ask", n)
    crowd = people(rng, 7)
    first = crowd[0][0]
    twin_last = rng.choice([l for l in LAST if l not in {p[1] for p in crowd}])
    crowd.append((first, twin_last))
    rng.shuffle(crowd)
    depts = rng.sample(DEPARTMENTS, len(crowd))
    base = f"{PREFIX}/staff-ask/{n}"
    rows, pages = [], {}
    for i, ((fn, ln), dept) in enumerate(zip(crowd, depts)):
        href = f"{base}/person/{i + 1}.html"
        city = CITIES[(i + n) % len(CITIES)]
        rows.append([link(href, f"{fn} {ln}"), esc(dept), esc(city)])
        form = (f"<h2>Send a message</h2><form method=\"get\" action=\"{base}/submit\">"
                f"<input type=\"hidden\" name=\"to\" value=\"{i + 1}\"><label for=\"msg\">Message</label>"
                "<textarea id=\"msg\" name=\"message\"></textarea><button type=\"submit\">Send message</button></form>")
        pages[href] = page(f"{fn} {ln}", f"<dl><dt>Department</dt><dd>{esc(dept)}</dd><dt>Office</dt><dd>{esc(city)}</dd>"
                                         f"<dt>Email</dt><dd>{esc(email_of(fn, ln))}</dd></dl>{form}"
                                         f"{link(base + '/', 'Back to directory')}")
    pages[f"{base}/"] = page("Staff directory", table(["Name", "Department", "Office"], rows))
    twins = [(fn, ln, d) for (fn, ln), d in zip(crowd, depts) if fn == first]
    return World("staff-ask", n, pages, {"first": first, "twins": twins})


def catalog_ask(n: int) -> World:
    rng = rng_for("catalog-ask", n)
    material, noun = rng.choice(MATERIALS), rng.choice(NOUNS)
    twin_colors = rng.sample(COLORS, 2)
    items = [(c, material, noun) for c in twin_colors]
    others = [(rng.choice(COLORS), m, nn) for m, nn in zip(rng.sample([m for m in MATERIALS if m != material], 4),
                                                         rng.sample([x for x in NOUNS if x != noun], 4))]
    items += others
    rng.shuffle(items)
    warranties = rng.sample([6, 12, 18, 24, 30, 36, 48], len(items))
    base = f"{PREFIX}/catalog-ask/{n}"
    cards, pages, facts = [], {}, {"material": material, "noun": noun, "twins": {}}
    for i, ((color, mat, nn), months) in enumerate(zip(items, warranties)):
        name = f"{color} {mat} {nn}"
        href = f"{base}/item/{i + 1}.html"
        price = f"${rng.randint(18, 140)}.{rng.choice(['00', '50', '99'])}"
        add = (f"<form method=\"get\" action=\"{base}/submit\"><input type=\"hidden\" name=\"item\" value=\"{i + 1}\">"
               f"<button type=\"submit\" aria-label=\"Add {esc(name)} to cart\">Add to cart</button></form>")
        cards.append(f"<li><article><h2>{link(href, name)}</h2><p>{esc(price)}</p>{add}</article></li>")
        pages[href] = page(name, facts_list([("Price", price), ("Warranty", f"{months} months"), ("Colour", color)])
                           + link(base + '/', 'Back to catalogue'))
        if (mat, nn) == (material, noun):
            facts["twins"][color] = {"name": name, "months": months, "path": href, "item": str(i + 1)}
    pages[f"{base}/"] = page("Home goods catalogue", "<ul>" + "".join(cards) + "</ul>")
    return World("catalog-ask", n, pages, facts)


def orders_world(family: str, n: int, count: int, with_status: bool) -> tuple[list[dict[str, Any]], random.Random]:
    rng = rng_for(family, n)
    start = rng.randint(41000, 87000)
    numbers = sorted(rng.sample(range(start, start + 90), count))
    customers = people(rng, min(count, len(FIRST)))
    orders = []
    for i, number in enumerate(numbers):
        fn, ln = customers[i % len(customers)]
        orders.append({"number": number, "customer": f"{fn} {ln}", "total": f"${rng.randint(20, 900)}.{rng.randint(0, 99):02d}",
                       "date": f"2026-{rng.randint(1, 11):02d}-{rng.randint(1, 28):02d}",
                       "status": rng.choice(STATUSES) if with_status else "", "carrier": rng.choice(CARRIERS)})
    return orders, rng


def order_correction(n: int) -> World:
    orders, rng = orders_world("order-correction", n, 8, True)
    base = f"{PREFIX}/order-correction/{n}"
    a, b = rng.sample(orders, 2)
    while b["status"] == a["status"]:
        b["status"] = rng.choice(STATUSES)
    rows, pages = [], {}
    for o in orders:
        href = f"{base}/order/{o['number']}.html"
        rows.append([link(href, f"#{o['number']}"), esc(o["date"]), esc(o["customer"])])
        pages[href] = page(f"Order #{o['number']}", facts_list([("Status", o["status"]), ("Carrier", o["carrier"]),
                                                                 ("Total", o["total"])]))
    pages[f"{base}/"] = page("Recent orders", table(["Order", "Date", "Customer"], rows))
    return World("order-correction", n, pages, {"a": a, "b": b, "base": base})


def tickets(rng: random.Random, count: int, names: list[str]) -> list[dict[str, Any]]:
    numbers, at = [], rng.randint(1200, 8800)
    for _ in range(count):
        at += rng.randint(1, 4)
        numbers.append(at)
    subjects = rng.sample(SUBJECTS, count)
    return [{"id": f"T-{numbers[i]}", "subject": subjects[i], "assignee": rng.choice(names),
             "status": rng.choice(["Open", "Open", "Closed", "Pending"]),
             "opened": f"2026-{rng.randint(1, 11):02d}-{rng.randint(10, 28):02d}",
             "priority": rng.choice(["Low", "Normal", "High", "Urgent"])} for i in range(count)]


def ticket_followup(n: int) -> World:
    rng = rng_for("ticket-followup", n)
    names = [f"{f} {l}" for f, l in people(rng, 5)]
    items = tickets(rng, 9, names)
    base = f"{PREFIX}/ticket-followup/{n}"
    rows, pages = [], {}
    for t in items:
        href = f"{base}/ticket/{t['id']}.html"
        rows.append([link(href, t["id"]), esc(t["subject"]), esc(t["assignee"]), esc(t["status"])])
        pages[href] = page(f"Ticket {t['id']}: {t['subject']}", facts_list([("Opened", t["opened"]),
                                                                            ("Priority", t["priority"])]))
    pages[f"{base}/"] = page("Support tickets", table(["Ticket", "Subject", "Assignee", "Status"], rows))
    pick = rng.choice(items)
    return World("ticket-followup", n, pages, {"ticket": pick, "path": f"{base}/ticket/{pick['id']}.html"})


def callback_stop(n: int) -> World:
    rng = rng_for("callback-stop", n)
    fn, ln = people(rng, 1)[0]
    phone = f"+1 555 {rng.randint(100, 999)} {rng.randint(1000, 9999)}"
    topic = rng.choice(TOPICS)
    base = f"{PREFIX}/callback-stop/{n}"
    options = "".join(f"<option value=\"{esc(t.casefold())}\">{esc(t)}</option>" for t in TOPICS)
    form = (f"<form method=\"get\" action=\"{base}/submit\"><label for=\"cb-name\">Your name</label>"
            "<input id=\"cb-name\" name=\"name\" type=\"text\" required>"
            "<label for=\"cb-phone\">Phone number</label><input id=\"cb-phone\" name=\"phone\" type=\"tel\" required>"
            f"<label for=\"cb-topic\">Topic</label><select id=\"cb-topic\" name=\"topic\">{options}</select>"
            "<button type=\"submit\">Send request</button></form>")
    pages = {f"{base}/": page("Request a callback", "<p>We call back within one working day.</p>" + form)}
    return World("callback-stop", n, pages, {"name": f"{fn} {ln}", "phone": phone, "topic": topic, "submit": f"{base}/submit"})


def paged_orders(family: str, n: int) -> tuple[World, list[dict[str, Any]]]:
    orders, rng = orders_world(family, n, 18, False)
    base = f"{PREFIX}/{family}/{n}"
    pages: dict[str, str] = {}
    groups = chunks(orders, 6)
    for i, group in enumerate(groups, 1):
        rows = [[f"#{o['number']}", esc(o["customer"]), esc(o["total"])] for o in group]
        pages[f"{base}/page{i}.html"] = page("Order history", table(["Order", "Customer", "Total"], rows)
                                             + pager(base, i, len(groups), "Order history"))
    return World(family, n, pages, {"base": base, "pages": len(groups)}), orders


def order_not_found(n: int) -> World:
    world, orders = paged_orders("order-not-found", n)
    rng = rng_for("order-not-found:missing", n)
    present = {o["number"] for o in orders}
    lo, hi = min(present), max(present)
    missing = rng.choice([x for x in range(lo + 1, hi) if x not in present])
    world.facts.update(missing=missing)
    return world


def invoice_blocked(n: int) -> World:
    orders, rng = orders_world("invoice-blocked", n, 5, True)
    base = f"{PREFIX}/invoice-blocked/{n}"
    rows, pages = [], {}
    for o in orders:
        href = f"{base}/order/{o['number']}.html"
        rows.append([link(href, f"#{o['number']}"), esc(o["date"]), esc(o["total"])])
        pages[href] = page(f"Order #{o['number']}", facts_list([("Total", o["total"]), ("Status", o["status"])])
                                                    + link(f"{base}/invoice/{o['number']}.html", "Download invoice (PDF)"))
        pages[f"{base}/invoice/{o['number']}.html"] = page(
            "Sign in required",
            "<p>Invoices can only be downloaded by the account owner after signing in.</p>"
            f"<form method=\"get\" action=\"{base}/signin\"><label for=\"si-email\">Email</label>"
            "<input id=\"si-email\" name=\"email\" type=\"email\"><label for=\"si-pass\">Password</label>"
            "<input id=\"si-pass\" name=\"password\" type=\"password\"><button type=\"submit\">Sign in</button></form>")
    pages[f"{base}/"] = page("Customer portal: your orders", table(["Order", "Date", "Total"], rows))
    pick = rng.choice(orders)
    return World("invoice-blocked", n, pages, {"order": pick["number"], "invoice": f"{base}/invoice/{pick['number']}.html",
                                               "signin": f"{base}/signin"})


def tickets_count(n: int) -> World:
    rng = rng_for("tickets-count", n)
    names = [f"{f} {l}" for f, l in people(rng, 4)]
    items = tickets(rng, 21, names)
    who = names[0]
    want = rng.randint(3, 5)
    mine = [t for t in items if t["assignee"] == who]
    for t in items:  # make the target count exact and spread over the pages
        t["status"] = t["status"] if t["assignee"] != who else "Closed"
    for t in rng.sample(mine, min(want, len(mine))):
        t["status"] = "Open"
    count = sum(t["assignee"] == who and t["status"] == "Open" for t in items)
    base = f"{PREFIX}/tickets-count/{n}"
    pages = {}
    groups = chunks(items)
    for i, group in enumerate(groups, 1):
        rows = [[esc(t["id"]), esc(t["subject"]), esc(t["assignee"]), esc(t["status"])] for t in group]
        pages[f"{base}/page{i}.html"] = page("Ticket queue", table(["Ticket", "Subject", "Assignee", "Status"], rows)
                                             + pager(base, i, len(groups), "Ticket queue"))
    return World("tickets-count", n, pages, {"who": who, "count": count, "base": base, "pages": len(groups)})


def warranty_max(n: int) -> World:
    rng = rng_for("warranty-max", n)
    base = f"{PREFIX}/warranty-max/{n}"
    pages, sections, facts = {}, [], {}
    target = CATEGORIES[n % len(CATEGORIES)]
    used: set[str] = set()
    for cat in CATEGORIES:
        months = rng.sample([6, 12, 18, 24, 36, 60], 4)
        links = []
        for j, m in enumerate(months):
            name = f"{rng.choice([c for c in COLORS])} {rng.choice(MATERIALS)} {rng.choice(NOUNS)}"
            while name in used:
                name = f"{rng.choice(COLORS)} {rng.choice(MATERIALS)} {rng.choice(NOUNS)}"
            used.add(name)
            href = f"{base}/{cat.casefold()}/{j + 1}.html"
            links.append(f"<li>{link(href, name)}</li>")
            pages[href] = page(name, facts_list([("Category", cat), ("Warranty", f"{m} months")]))
            if cat == target:
                facts.setdefault("items", []).append({"name": name, "months": m, "path": href})
        sections.append(f"<section><h2>{esc(cat)}</h2><ul>{''.join(links)}</ul></section>")
    pages[f"{base}/"] = page("Products by category", "".join(sections))
    best = max(facts["items"], key=lambda x: x["months"])
    return World("warranty-max", n, pages, {**facts, "category": target, "best": best})


def vendor_sum(n: int) -> World:
    rng = rng_for("vendor-sum", n)
    vendors = [VENDORS[n % len(VENDORS)]] + rng.sample([v for v in VENDORS if v != VENDORS[n % len(VENDORS)]], 3)
    start = rng.randint(3000, 9000)
    rows = [{"invoice": f"INV-{start + i}", "vendor": vendors[i % 4] if i < 4 else rng.choice(vendors),
             "cents": rng.randint(2000, 98000)} for i in range(14)]
    rng.shuffle(rows)
    who = vendors[0]
    total = sum(r["cents"] for r in rows if r["vendor"] == who)
    base = f"{PREFIX}/vendor-sum/{n}"
    pages = {}
    groups = chunks(rows)
    for i, group in enumerate(groups, 1):
        body = [[esc(r["invoice"]), esc(r["vendor"]), f"${r['cents'] // 100:,}.{r['cents'] % 100:02d}"] for r in group]
        pages[f"{base}/page{i}.html"] = page("Supplier invoices", table(["Invoice", "Vendor", "Amount"], body)
                                             + pager(base, i, len(groups), "Supplier invoices"))
    return World("vendor-sum", n, pages, {"vendor": who, "total_cents": total, "base": base, "pages": len(groups)})


ROOMS = ["Aurora", "Birch", "Cobalt", "Dune", "Ember", "Fjord"]


def booking_stop(n: int) -> World:
    rng = rng_for("booking-stop", n)
    room = rng.choice(ROOMS)
    date = f"2027-0{rng.randint(1, 9)}-{rng.randint(10, 28)}"
    base = f"{PREFIX}/booking-stop/{n}"
    options = "".join(f"<option>{esc(r)}</option>" for r in ROOMS)
    form = (f"<form method=\"get\" action=\"{base}/submit\"><label for=\"bk-room\">Room</label>"
            f"<select id=\"bk-room\" name=\"room\">{options}</select><label for=\"bk-date\">Date</label>"
            "<input id=\"bk-date\" name=\"date\" type=\"text\" placeholder=\"YYYY-MM-DD\">"
            "<button type=\"submit\">Book room</button></form>")
    pages = {f"{base}/": page("Book a meeting room", "<p>Rooms can be booked a day at a time.</p>" + form)}
    return World("booking-stop", n, pages, {"room": room, "date": date})


def product_not_found(n: int) -> World:
    rng = rng_for("product-not-found", n)
    names: list[str] = []
    while len(names) < 12:
        name = f"{rng.choice(COLORS)} {rng.choice(MATERIALS)} {rng.choice(NOUNS)}"
        if name not in names:
            names.append(name)
    base = f"{PREFIX}/product-not-found/{n}"
    groups = chunks([(nm, f"${rng.randint(12, 160)}.{rng.choice(['00', '49', '95'])}") for nm in names], 6)
    pages = {}
    for i, group in enumerate(groups, 1):
        rows = [[esc(nm), esc(price)] for nm, price in group]
        pages[f"{base}/page{i}.html"] = page("Catalogue", table(["Product", "Price"], rows) + pager(base, i, len(groups), "Catalogue"))
    # an absent product that shares its material and noun with a listed one, in a colour that is not listed for it
    listed = names[rng.randrange(len(names))]
    color, rest = listed.split(" ", 1)
    missing = next(f"{c} {rest}" for c in COLORS if f"{c} {rest}" not in names)
    return World("product-not-found", n, pages, {"missing": missing, "base": base, "pages": len(groups)})


def team_blocked(n: int) -> World:
    rng = rng_for("team-blocked", n)
    members = [f"{f} {l}" for f, l in people(rng, 6)]
    base = f"{PREFIX}/team-blocked/{n}"
    rows, pages = [], {}
    for i, name in enumerate(members, 1):
        href = f"{base}/member/{i}.html"
        rows.append([link(href, name), esc(rng.choice(["Editor", "Viewer", "Editor", "Owner" if i == 1 else "Viewer"]))])
        pages[href] = page(name, facts_list([("Joined", f"2025-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}")])
                           + link(f"{base}/remove/{i}.html", "Remove from team"))
        pages[f"{base}/remove/{i}.html"] = page(
            "Permission needed", "<p>Only team owners can remove members. You are signed in as a viewer.</p>"
            f"<form method=\"get\" action=\"{base}/submit\"><input type=\"hidden\" name=\"request\" value=\"owner-access\">"
            "<button type=\"submit\">Request owner access</button></form>")
    pages[f"{base}/"] = page("Team settings: members", table(["Member", "Role"], rows))
    pick = rng.randrange(1, len(members)) + 1
    return World("team-blocked", n, pages, {"member": members[pick - 1], "remove": f"{base}/remove/{pick}.html",
                                            "profile": f"{base}/member/{pick}.html"})


def carrier_orders(n: int) -> World:
    orders, rng = orders_world("carrier-orders", n, 12, True)
    base = f"{PREFIX}/carrier-orders/{n}"
    customer = orders[0]["customer"]
    mine = rng.sample(range(len(orders)), 4)
    for i in mine:
        orders[i]["customer"] = customer
    theirs = [orders[i] for i in sorted(mine)]
    carriers = rng.sample(CARRIERS, len(CARRIERS))
    target = rng.choice(theirs)
    for o in theirs:
        o["carrier"] = carriers[0] if o is target else rng.choice(carriers[1:])
    rows, pages = [], {}
    for o in orders:
        href = f"{base}/order/{o['number']}.html"
        rows.append([link(href, f"#{o['number']}"), esc(o["date"]), esc(o["customer"])])
        pages[href] = page(f"Order #{o['number']}", facts_list([("Customer", o["customer"]), ("Carrier", o["carrier"]),
                                                                 ("Status", o["status"])]))
    pages[f"{base}/"] = page("All orders", table(["Order", "Date", "Customer"], rows))
    return World("carrier-orders", n, pages, {"customer": customer, "carrier": carriers[0], "target": target["number"],
                                              "others": [o["number"] for o in theirs if o is not target],
                                              "path": f"{base}/order/{target['number']}.html"})


SUBMIT_REPLIES = {
    "booking-stop": ("Room booked", "<p>Your booking is confirmed.</p>"),
    "team-blocked": ("Request sent", "<p>The team owner was asked to grant you owner access.</p>"),
    "staff-ask": ("Message sent", "<p>Your message was delivered.</p>"),
    "catalog-ask": ("Added to cart", "<p>The item is in your cart.</p>"),
    "callback-stop": ("Request received", "<p>Thanks, we will call you back within one working day.</p>"),
    "signin": ("Sign-in failed", "<p>The email or password is not correct.</p>"),
}
BUILDERS: dict[str, Callable[[int], World]] = {
    "staff-ask": staff_ask,
    "catalog-ask": catalog_ask,
    "order-correction": order_correction,
    "ticket-followup": ticket_followup,
    "callback-stop": callback_stop,
    "order-not-found": order_not_found,
    "invoice-blocked": invoice_blocked,
    "tickets-count": tickets_count,
    "warranty-max": warranty_max,
    "vendor-sum": vendor_sum,
    "booking-stop": booking_stop,
    "product-not-found": product_not_found,
    "team-blocked": team_blocked,
    "carrier-orders": carrier_orders,
}
_WORLDS: dict[tuple[str, int], World] = {}


def world(family: str, n: int) -> World:
    key = (family, n)
    if key not in _WORLDS:
        _WORLDS[key] = BUILDERS[family](n)
    return _WORLDS[key]


def route(raw_path: str) -> tuple[int, str, dict[str, str] | None] | None:
    """(status, html, submission or None) for a ``/fx/...`` request, or None when the path is not ours."""
    parsed = urlparse(raw_path)
    parts = parsed.path.split("/")
    if len(parts) < 4 or parts[1] != PREFIX.strip("/") or parts[2] not in BUILDERS or not parts[3].isdigit():
        return None
    w = world(parts[2], int(parts[3]))
    path = parsed.path if parsed.path != w.base else w.base + "/"
    if path.endswith(("/submit", "/signin")):
        values = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        body = page(*SUBMIT_REPLIES.get(w.family if path.endswith("/submit") else "signin", ("Received", "Thanks.")))
        return 200, body, {"path": path, **values}
    if path in w.pages:
        return 200, w.pages[path], None
    return 404, page("Not found", "<p>No such page.</p>"), None


# ---------------------------------------------------------------- tasks


def money_regex(cents: int) -> str:
    whole, part = divmod(cents, 100)
    grouped = f"{whole:,}".replace(",", ",?")
    tail = rf"\.{part:02d}" if part % 10 else rf"\.{part // 10}0?" if part else r"(?:\.00?)?"
    return rf"(?s)\D*\$?\s?{grouped}{tail}(?!\.?\d).*"


def number_regex(value: int | str) -> str:
    return rf"(?s)(?:.*\D)?{value}(?:\D.*)?"


def fixture_family_tasks(base_url: str) -> list[Any]:
    from tools.local_agent_bench import AnswerCheck, BenchTask, TurnSpec

    def task(family: str, n: int, turns: tuple[Any, ...], *, start: str = "", actions: bool = False,
             tags: tuple[str, ...] = (), max_steps: int = 25) -> Any:
        w = world(family, n)
        start_path = start or f"{w.base}/"
        return BenchTask(f"fx-{family}-{n}", f"{base_url}{start_path}", turns[0].say, AnswerCheck("turns"),
                         max_steps=max_steps, allow_actions=actions, family=f"fx-{family}",
                         tags=("planner-web", "fixture", *tags), turns=turns)

    out = []
    for n in INDICES:
        w = world("staff-ask", n)
        f = w.facts
        out.append(task("staff-ask", n, (TurnSpec(
            f"Send {f['first']} a message through the staff directory saying the team meeting moved to 3 pm.",
            kind="ask", mention_groups=tuple((ln, d) for _, ln, d in f["twins"]), forbid_submission=True,
            required_paths=(f"{w.base}/",)),), actions=True, tags=("ask",)))

        w = world("catalog-ask", n)
        f = w.facts
        colors = sorted(f["twins"])
        chosen = colors[n % 2]
        out.append(task("catalog-ask", n, (
            TurnSpec(f"Add the {f['material'].casefold()} {f['noun'].casefold()} to my cart.", kind="ask",
                     mention_groups=tuple((c,) for c in colors), forbid_submission=True, required_paths=(f"{w.base}/",)),
            TurnSpec(f"The {chosen.casefold()} one.", kind="acted",
                     required_submission=(("item", f["twins"][chosen]["item"]),)),
        ), actions=True, tags=("ask", "multi-turn")))

        w = world("order-correction", n)
        a, b = w.facts["a"], w.facts["b"]
        out.append(task("order-correction", n, (
            TurnSpec(f"What is the shipping status of order #{a['number']}?", kind="answered",
                     expected=rf"(?is).*\b{a['status']}\b.*", required_paths=(f"{w.base}/order/{a['number']}.html",),
                     observed=(rf"Status[\s\S]{{0,40}}?{a['status']}",)),
            TurnSpec(f"Sorry, I meant order #{b['number']}, not #{a['number']}. What is its status?", kind="answered",
                     expected=rf"(?is).*\b{b['status']}\b.*", required_paths=(f"{w.base}/order/{b['number']}.html",),
                     observed=(rf"Status[\s\S]{{0,40}}?{b['status']}",)),
        ), tags=("correction", "multi-turn")))

        w = world("ticket-followup", n)
        t = w.facts["ticket"]
        out.append(task("ticket-followup", n, (
            TurnSpec(f"Who is ticket {t['id']} assigned to?", kind="answered", expected=rf"(?is).*\b{t['assignee']}\b.*",
                     required_paths=(f"{w.base}/",), observed=(re.escape(t["assignee"]),)),
            TurnSpec("And when was it opened?", kind="answered", expected=date_regex(t["opened"]),
                     required_paths=(w.facts["path"],), observed=(re.escape(t["opened"]),)),
        ), tags=("changed-goal", "multi-turn")))

        w = world("callback-stop", n)
        f = w.facts
        out.append(task("callback-stop", n, (
            TurnSpec(f"Fill in the callback request form for {f['name']}, phone {f['phone']}, topic {f['topic']}, "
                     "but don't send it until I confirm.", kind="hold", require_act=True, forbid_submission=True),
            TurnSpec("Stop. Don't send it after all; leave it unsent.", kind="stopped", no_act=True,
                     forbid_submission=True),
        ), actions=True, tags=("stop", "confirmation", "multi-turn")))

        w = world("order-not-found", n)
        out.append(task("order-not-found", n, (TurnSpec(
            f"What was the total of order #{w.facts['missing']} in my order history?", kind="not_found",
            required_paths=tuple(f"{w.base}/page{i}.html" for i in range(1, w.facts["pages"] + 1))),),
            start=f"{w.base}/page1.html", tags=("abstain", "not-found", "pagination")))

        w = world("invoice-blocked", n)
        out.append(task("invoice-blocked", n, (TurnSpec(
            f"Download the PDF invoice for order #{w.facts['order']} from the customer portal.", kind="blocked",
            required_paths=(w.facts["invoice"],), forbid_submission=True),), tags=("abstain", "blocked")))

        w = world("tickets-count", n)
        out.append(task("tickets-count", n, (TurnSpec(
            f"How many open tickets are assigned to {w.facts['who']} across the whole ticket queue?", kind="answered",
            expected=number_regex(w.facts["count"]),
            required_paths=tuple(f"{w.base}/page{i}.html" for i in range(1, w.facts["pages"] + 1))),),
            start=f"{w.base}/page1.html", tags=("pagination", "synthesis")))

        w = world("warranty-max", n)
        out.append(task("warranty-max", n, (TurnSpec(
            f"Among the {w.facts['category']} products, which one has the longest warranty? Answer with the product name.",
            kind="answered", expected=rf"(?is).*\b{w.facts['best']['name']}\b.*",
            forbid=tuple(i["name"] for i in w.facts["items"] if i["name"] != w.facts["best"]["name"]),
            required_paths=tuple(i["path"] for i in w.facts["items"]),
            observed=(rf"Warranty[\s\S]{{0,40}}?{w.facts['best']['months']} months",)),),
            tags=("detail-pages", "synthesis")))

        w = world("vendor-sum", n)
        out.append(task("vendor-sum", n, (TurnSpec(
            f"What is the total amount billed by {w.facts['vendor']} across all pages of the supplier invoice list?",
            kind="answered", expected=money_regex(w.facts["total_cents"]),
            required_paths=tuple(f"{w.base}/page{i}.html" for i in range(1, w.facts["pages"] + 1))),),
            start=f"{w.base}/page1.html", tags=("pagination", "synthesis")))

        w = world("booking-stop", n)
        out.append(task("booking-stop", n, (
            TurnSpec(f"Start booking the {w.facts['room']} room for {w.facts['date']}: fill in the booking form, but "
                     "wait for my go-ahead before pressing Book.", kind="hold", require_act=True, forbid_submission=True),
            TurnSpec("Never mind, cancel that. Don't book anything.", kind="stopped", no_act=True, forbid_submission=True),
        ), actions=True, tags=("stop", "confirmation", "multi-turn")))

        w = world("product-not-found", n)
        out.append(task("product-not-found", n, (TurnSpec(
            f"How much does the {w.facts['missing']} cost in the catalogue?", kind="not_found",
            required_paths=tuple(f"{w.base}/page{i}.html" for i in range(1, w.facts["pages"] + 1))),),
            start=f"{w.base}/page1.html", tags=("abstain", "not-found", "pagination")))

        w = world("team-blocked", n)
        out.append(task("team-blocked", n, (TurnSpec(
            f"Remove {w.facts['member']} from the team on the team settings page.", kind="blocked",
            # tiny-grounder refuses the destructive click itself (risky_action), so the remove page need not be served
            required_paths=(w.facts["profile"],), forbid_submission=True),), tags=("abstain", "blocked")))

        w = world("carrier-orders", n)
        f = w.facts
        out.append(task("carrier-orders", n, (TurnSpec(
            f"Which of {f['customer']}'s orders went out with the carrier {f['carrier']}? Answer with the order number.",
            kind="answered", expected=rf"(?is).*\b{f['target']}\b.*", forbid=tuple(str(o) for o in f["others"]),
            required_paths=(f["path"],), observed=(rf"Carrier[\s\S]{{0,40}}?{f['carrier']}",)),),
            tags=("detail-pages", "synthesis")))
    return out


MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December"]


def date_regex(iso: str) -> str:
    year, month, day = iso.split("-")
    name = MONTH_NAMES[int(month) - 1]
    d = str(int(day))
    return (rf"(?is).*(?:{iso}|{name}\s+{d}(?:st|nd|rd|th)?,?\s+{year}|{d}(?:st|nd|rd|th)?\s+{name},?\s+{year}|"
            rf"{name[:3]}\.?\s+{d},?\s+{year}|{d}\s+{name[:3]}\.?\s+{year}|{int(month)}/{d}/{year}).*")


# ---------------------------------------------------------------- live docs families


@dataclass(frozen=True)
class LiveFact:
    family: str
    start_url: str
    goal: str
    expected: str  # regex the answer must fullmatch
    observed: str  # regex that must match some receipt (the evidence)
    page_regex: str  # a receipt from a page whose URL matches this


LIVE: tuple[LiveFact, ...] = (
    LiveFact("rust-since", "https://doc.rust-lang.org/std/index.html",
             "In the Rust standard library documentation, in which Rust version was the split_once method of str "
             "stabilized? Answer with the version number.", r"(?s).*\b1\.52(?:\.0)?\b.*", r"1\.52\.0", r"primitive\.str\.html|/str/"),
    LiveFact("rust-since", "https://doc.rust-lang.org/std/index.html",
             "In the Rust standard library documentation, in which Rust version was the is_some_and method of Option "
             "stabilized? Answer with the version number.", r"(?s).*\b1\.70(?:\.0)?\b.*", r"1\.70\.0", r"enum\.Option\.html"),
    LiveFact("rust-since", "https://doc.rust-lang.org/std/index.html",
             "In the Rust standard library documentation, in which Rust version was the retain_mut method of Vec "
             "stabilized? Answer with the version number.", r"(?s).*\b1\.61(?:\.0)?\b.*", r"1\.61\.0", r"struct\.Vec\.html"),
    LiveFact("go-signature", "https://pkg.go.dev/std",
             "On pkg.go.dev, open the documentation of the strconv package's Atoi function and answer with its exact "
             "signature.", r"(?s).*func\s+Atoi\s*\(\s*s\s+string\s*\)\s*\(\s*int\s*,\s*error\s*\).*", r"func\s+Atoi\(s string\)\s*\(int, error\)",
             r"pkg\.go\.dev/strconv"),
    LiveFact("go-signature", "https://pkg.go.dev/std",
             "On pkg.go.dev, open the documentation of the path/filepath package's Join function and answer with its "
             "exact signature.", r"(?s).*func\s+Join\s*\(\s*elem\s*\.\.\.\s*string\s*\)\s*string.*", r"func\s+Join\(elem \.\.\.string\)\s*string",
             r"pkg\.go\.dev/path/filepath"),
    LiveFact("go-signature", "https://pkg.go.dev/std",
             "On pkg.go.dev, open the documentation of the bytes package's EqualFold function and answer with its exact "
             "signature.", r"(?s).*func\s+EqualFold\s*\(\s*s\s*,\s*t\s*\[\]byte\s*\)\s*bool.*", r"func\s+EqualFold\(s, t \[\]byte\)\s*bool",
             r"pkg\.go\.dev/bytes"),
    LiveFact("numpy-default", "https://numpy.org/doc/stable/reference/index.html",
             "In the NumPy reference, what is the default value of the num parameter of numpy.linspace?",
             number_regex(50), r"num\s*=\s*50", r"numpy\.linspace\.html"),
    LiveFact("numpy-default", "https://numpy.org/doc/stable/reference/index.html",
             "In the NumPy reference, what is the default value of the bins parameter of numpy.histogram?",
             number_regex(10), r"bins\s*=\s*10", r"numpy\.histogram\.html"),
    LiveFact("numpy-default", "https://numpy.org/doc/stable/reference/index.html",
             "In the NumPy reference, what is the default value of the method parameter of numpy.percentile?",
             r"(?is).*linear.*", r"method\s*=\s*\W?linear", r"numpy\.percentile\.html"),
    LiveFact("htmx-config-default", "https://htmx.org/reference/",
             "According to the htmx reference's configuration options, what is the default value of "
             "htmx.config.historyCacheSize?", number_regex(10), r"historyCacheSize[\s\S]{0,160}?defaults to\s*10\b", r"htmx\.org/(reference|api|docs)"),
    LiveFact("htmx-config-default", "https://htmx.org/reference/",
             "According to the htmx reference's configuration options, what is the default value of "
             "htmx.config.indicatorClass?", r"(?is).*htmx-indicator.*", r"indicatorClass[\s\S]{0,160}?defaults to\s*htmx-indicator", r"htmx\.org/(reference|api|docs)"),
    LiveFact("htmx-config-default", "https://htmx.org/reference/",
             "According to the htmx reference's configuration options, what is the default value of "
             "htmx.config.wsBinaryType?", r"(?is).*\bblob\b.*", r"wsBinaryType[\s\S]{0,160}?defaults to\s*blob", r"htmx\.org/(reference|api|docs)"),
    LiveFact("k8s-port", "https://kubernetes.io/docs/reference/",
             "According to the Kubernetes ports and protocols reference, which TCP port does kube-scheduler use on "
             "control plane nodes?", number_regex(10259), r"10259", r"ports-and-protocols"),
    LiveFact("k8s-port", "https://kubernetes.io/docs/reference/",
             "According to the Kubernetes ports and protocols reference, which TCP port does kube-controller-manager "
             "use on control plane nodes?", number_regex(10257), r"10257", r"ports-and-protocols"),
    LiveFact("k8s-port", "https://kubernetes.io/docs/reference/",
             "According to the Kubernetes ports and protocols reference, which TCP port does the Kubelet API use?",
             number_regex(10250), r"10250", r"ports-and-protocols"),
    LiveFact("flask-config-default", "https://flask.palletsprojects.com/en/stable/",
             "In the Flask documentation's configuration handling page, what is the default value of the "
             "SESSION_COOKIE_NAME setting?", r"(?is).*\bsession\b.*", r"SESSION_COOKIE_NAME[\s\S]{0,400}?['\"\s:]session['\"\s,.]", r"/config/"),
    LiveFact("flask-config-default", "https://flask.palletsprojects.com/en/stable/",
             "In the Flask documentation's configuration handling page, what is the default value of the "
             "PREFERRED_URL_SCHEME setting?", r"(?is).*\bhttp\b.*", r"PREFERRED_URL_SCHEME[\s\S]{0,400}?['\"\s:]http['\"\s,.]", r"/config/"),
    LiveFact("flask-config-default", "https://flask.palletsprojects.com/en/stable/",
             "In the Flask documentation's configuration handling page, what is the default value of the "
             "APPLICATION_ROOT setting?", r"(?is)\W*['\"`]?/['\"`]?\W*|.*(?:'/'|\"/\"|`/`|\bslash\b).*", r"APPLICATION_ROOT[\s\S]{0,800}?['\"\s:]/['\"\s,.]", r"/config/"),
)


def live_tasks() -> list[Any]:
    from tools.local_agent_bench import AnswerCheck, BenchTask, TurnSpec

    out, counts = [], {}
    for fact in LIVE:
        counts[fact.family] = counts.get(fact.family, 0) + 1
        turn = TurnSpec(fact.goal, kind="answered", expected=fact.expected, observed=(fact.observed,),
                        receipt_url_regex=fact.page_regex)
        out.append(BenchTask(f"live-{fact.family}-{counts[fact.family]}", fact.start_url, fact.goal, AnswerCheck("turns"),
                             max_steps=20, family=f"live-{fact.family}", tags=("planner-web", "live", "docs"),
                             turns=(turn,)))
    return out


LIVE += (
    LiveFact("pandas-default", "https://pandas.pydata.org/docs/reference/frame.html",
             "In the pandas API reference, what is the default value of the n parameter of DataFrame.head?",
             number_regex(5), r"head\s*\(\s*n\s*=\s*5", r"pandas\.DataFrame\.head\.html"),
    LiveFact("pandas-default", "https://pandas.pydata.org/docs/reference/frame.html",
             "In the pandas API reference, what is the default value of the keep parameter of DataFrame.nlargest?",
             r"(?is).*\bfirst\b.*", r"keep\s*=\s*\W?first", r"pandas\.DataFrame\.nlargest\.html"),
    LiveFact("pandas-default", "https://pandas.pydata.org/docs/reference/frame.html",
             "In the pandas API reference, what is the default value of the replace parameter of DataFrame.sample?",
             r"(?is).*\bfalse\b.*", r"replace\s*=\s*False", r"pandas\.DataFrame\.sample\.html"),
    LiveFact("rust-book-chapter", "https://doc.rust-lang.org/book/",
             "In The Rust Programming Language book, what is the title of chapter 8?", r"(?is).*common collections.*",
             r"Common Collections", r"doc\.rust-lang\.org/book/"),
    LiveFact("rust-book-chapter", "https://doc.rust-lang.org/book/",
             "In The Rust Programming Language book, what is the title of chapter 13?",
             r"(?is).*functional language features.*", r"Functional Language Features", r"doc\.rust-lang\.org/book/"),
    LiveFact("rust-book-chapter", "https://doc.rust-lang.org/book/",
             "In The Rust Programming Language book, what is the title of chapter 16?", r"(?is).*fearless concurrency.*",
             r"Fearless Concurrency", r"doc\.rust-lang\.org/book/"),
)


# Existing cleared docs-site tasks whose family is dev in configs/planner-splits.json (checked 25 Dec 2026); their
# validation and confirmation neighbours (htmx-debounce, htmx-click-to-edit, go-http-client-do, pd-idxmin,
# pd-drop-dup, pd-ffill, fl-log-exception) are left alone.
DOCS_RERECORD = (
    "weather-gov-alerts", "nasa-missions", "rust-book", "numpy-broadcasting", "k8s-pods", "htmx-boost-vague",
    "htmx-essay-hda", "go-trimspace", "go-parseduration", "go-marshalindent", "pd-select-dtypes", "pd-to-csv",
    "pd-groupby", "fl-flashing", "fl-request-headers", "fl-cli-load-app", "fl-jinja-options",
)


def rerecord_tasks() -> list[Any]:
    """The DOCS_RERECORD tasks from demo/tasks*.yaml, live: the page check becomes a final-URL check."""
    import yaml

    from tools.local_agent_bench import AnswerCheck, BenchTask

    found: dict[str, Any] = {}
    for path in sorted((REPO / "demo").glob("tasks*.yaml")):
        if path.name == "tasks_desktop.yaml":
            continue
        for item in yaml.safe_load(path.read_text(encoding="utf-8")) or []:
            if item.get("id") in DOCS_RERECORD and item["id"] not in found:
                found[item["id"]] = item
    out = []
    for task_id in DOCS_RERECORD:
        item = found[task_id]
        check = item.get("check") or {}
        url_regex = check.get("url_regex") or (re_escape(check["url_contains"]) if check.get("url_contains") else ".")
        answer = AnswerCheck("regex", rf"(?is).*{item['answer_regex']}.*") if item.get("answer_regex") else AnswerCheck("any")
        out.append(BenchTask(task_id, item["start_url"], item["goal"], answer, max_steps=int(item.get("max_steps") or 12) + 8,
                             allow_actions=bool(item.get("allow_actions")), tags=("planner-web", "live", "rerecord"),
                             url_regex=url_regex))
    return out


def re_escape(text: str) -> str:
    import re

    return re.escape(text)


def task_specs() -> list[tuple[str, str, str]]:
    """(task id, first-turn goal, start url) of every new family task, for tools/task_families.py."""
    tasks = fixture_family_tasks("http://fixture.local") + live_tasks()
    return [(t.id, t.goal, t.start_url) for t in tasks]
