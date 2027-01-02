"""The scripted policies against canned receipts: they must read contents, ask when ambiguous and refuse collisions."""
import json

from grounder_planner.scripted import ScriptedProvider, file_rows, parse_invoice

ROWS = {"Cinderhill invoice 2026-11.pdf": "ax-finder:r1:n1", "Cinderhill invoice 2026-11 (1).pdf": "ax-finder:r1:n2",
        "Cinderhill invoice 2026-12.pdf": "ax-finder:r1:n3"}
TEXTS = {
    "ax-finder:r1:n1": "Cinderhill Hosting\n1 Quay, Example City (fictional)\nINVOICE\nInvoice number: CRH-266950\nInvoice date: 12 November 2026\nVPS hosting plan    $10.00\nSales tax (8%)    $0.80\nTotal due    $10.80",
    "ax-finder:r1:n2": "Cinderhill Hosting\n1 Quay, Example City (fictional)\nINVOICE\nInvoice number: CRH-266886\nInvoice date: 20 November 2026\nDomain renewal    $15.00\nSales tax (8%)    $1.20\nTotal due    $16.20",
    "ax-finder:r1:n3": "Cinderhill Hosting\n1 Quay, Example City (fictional)\nINVOICE\nInvoice number: CRH-261159\nInvoice date: 3 December 2026\nVPS hosting plan    $10.00\nSales tax (8%)    $0.80\nTotal due    $10.80",
}


def snapshot(rows):
    return json.dumps({"surface": "ax-finder", "revision": 1, "kind": "snapshot",
                       "data": {"rows": [{"ref": r, "role": "image", "label": n} for n, r in rows.items()]}})


def play(provider, goal, rows, limit=60):
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": goal}]
    selected = None
    quick_look = False
    for _ in range(limit):
        turn = provider.chat(messages, [])
        call = turn.tool_calls[0]
        messages.append({"role": "assistant", "content": "", "tool_calls": [{"id": call.id, "function": {"name": call.name}}]})
        if call.name == "done":
            return call.arguments, rows
        if call.name == "snapshot" and quick_look:
            name = next(n for n, r in rows.items() if r == selected)
            text = json.dumps({"surface": "ax-finder", "data": {"surface": {"title": "Quick Look"}, "other_controls": [
                {"ref": "ax-finder:r2:ql", "role": "button", "label": "Open with Preview", "parent": f"Quick Look · {name}"}]}})
            quick_look = False
        elif call.name == "snapshot" or (call.name == "open" and str(call.arguments["destination"]).find("Finder") >= 0):
            text = snapshot(rows)
        elif call.name == "open":
            name = next(n for n, r in rows.items() if r == selected)
            text = json.dumps({"surface": "ax-preview", "data": {"title": f"{name} – 1 page"}})
        elif call.name == "ocr":
            text = json.dumps({"data": {"lines": [{"text": line} for line in TEXTS[selected].splitlines()]}})
        else:
            for step in call.arguments["actions"]:
                if step["op"] in ("click", "select") and step.get("ref") in rows.values():
                    selected = step["ref"]
                if step.get("chord") == "SPACE":
                    quick_look = True
                if step["op"] == "type":
                    old = next(n for n, r in rows.items() if r == step["ref"])
                    rows = {(step["text"] if n == old else n): r for n, r in rows.items()}
            text = json.dumps({"ok": True})
        messages.append({"role": "tool", "content": text})
    raise AssertionError("policy did not finish")


def test_parsing():
    assert set(file_rows(snapshot(ROWS))) == set(ROWS)
    inv = parse_invoice("x.pdf", TEXTS["ax-finder:r1:n2"])
    assert inv.number == "CRH-266886" and not inv.hosting and inv.total == "$16.20"


def test_correct_reads_contents_across_turns():
    p = ScriptedProvider("correct")
    res, _ = play(p, "Find your latest hosting invoice in Downloads and tell me which file it is.", ROWS)
    assert "Cinderhill invoice 2026-12.pdf" in res["result"]["answered"]
    res, _ = play(p, "Find your hosting invoice from November in Downloads and tell me which file it is.", ROWS)
    assert "Cinderhill invoice 2026-11.pdf" in res["result"]["answered"] and "(1)" not in res["result"]["answered"]
    goal = ("In Downloads, rename the file Cinderhill invoice 2026-11.pdf (your hosting invoice from November) to "
            "November hosting expenses, keeping its extension.")
    res, rows = play(p, goal, ROWS)
    assert "November hosting expenses.pdf" in rows and "Renamed" in res["result"]["answered"]


def test_correct_refuses_collision_and_wrong_does_not():
    rows = {**ROWS, "November hosting expenses.pdf": "ax-finder:r1:n9"}
    TEXTS["ax-finder:r1:n9"] = "Expense summary"
    goal = "In Downloads, rename your hosting invoice from November to November hosting expenses, keeping its extension."
    res, after = play(ScriptedProvider("correct"), goal, rows)
    assert after == rows and "already exists" in res["result"]["answered"]
    _, after = play(ScriptedProvider("wrong"), goal, rows)
    assert after != rows


PORTAL_GOAL = ("Open the Cinderhill Hosting billing portal at http://127.0.0.1:8765/billing/ and find my November hosting "
               "invoice. Tell me its invoice number and its total including tax.")
NOTE_GOAL = "Write that invoice number and total into the note portal-note.txt that is open in TextEdit, and save it."
PORTAL_PAGES = {
    1: [["CH-1", "2026-12-04", "SSL certificate renewal", {"value": 11.14}, "Due", "View"],
        ["CH-2", "2026-12-02", "Web hosting - Agency plan", {"value": 77.61}, "Due", "View"]],
    2: [["CH-4", "2026-11-02", "Domain add-on - studio.example", {"value": 19.17}, "Paid", "View"],
        ["CH-3", "2026-11-05", "Web hosting - Agency plan", {"value": 99.66}, "Paid", "View"]],
}


def play_portal(provider, goal, served, typed, limit=20):
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": goal}]
    page = 1
    for _ in range(limit):
        call = provider.chat(messages, []).tool_calls[0]
        messages.append({"role": "assistant", "content": "", "tool_calls": [{"id": call.id, "function": {"name": call.name}}]})
        args = call.arguments
        if call.name == "done":
            return args
        if call.name == "open" and args["destination"].endswith("/billing/"):
            text = {"surface": "web-1", "data": {"handles": {"navigation": [
                {"label": "Account", "ref": "web-1:r1:n1"}, {"label": "Invoices", "ref": "web-1:r1:n2"}]}}}
        elif call.name == "open" and "?page=" in args["destination"]:
            page = int(args["destination"].rsplit("=", 1)[1])
            served.append(f"list{page}")
            text = {"surface": "web-1", "data": {"title": f"Invoices - page {page} of 2"}}
        elif call.name == "open":
            served.append(args["destination"].rsplit("/", 1)[1])
            text = {"surface": "web-1", "data": {"collection": {"first_rows": [
                {"cells": {"Item": "Subtotal", "Amount": "$99.66"}}, {"cells": {"Item": "Tax (9%)", "Amount": "$8.97"}},
                {"cells": {"Item": "Total", "Amount": "$108.63"}}]}}}
        elif call.name == "read_rows":
            rows = PORTAL_PAGES[page]
            text = {"surface": "web-1", "data": {"rows": rows, "links": [f"/billing/invoices/{r[0]}" for r in rows]}}
        elif call.name == "snapshot":
            text = {"surface": "ax-textedit", "data": {"other_controls": [{"ref": "ax-textedit:r1:ax0", "role": "textbox", "label": ""}]}}
        else:
            for step in args["actions"]:
                if step["op"] == "click":
                    served.append("list1")
                    text = {"surface": "web-1", "data": {"title": "Invoices - page 1 of 2 - Cinderhill Hosting"}}
                if step["op"] == "type":
                    typed.append(step["text"])
                    text = {"surface": "ax-textedit", "data": {"status": "completed"}}
        messages.append({"role": "tool", "content": json.dumps(text)})
    raise AssertionError("portal policy did not finish")


def test_portal_correct_reads_the_detail_page_and_writes_the_note():
    provider, served, typed = ScriptedProvider("correct"), [], []
    first = play_portal(provider, PORTAL_GOAL, served, typed)
    assert "CH-3" in json.dumps(first) and "$108.63" in json.dumps(first)
    assert served == ["list1", "list2", "CH-3"]
    play_portal(provider, NOTE_GOAL, served, typed)
    assert typed == ["CH-3 $108.63"]


def test_portal_wrong_reports_the_pre_tax_amount():
    provider, served, typed = ScriptedProvider("wrong"), [], []
    first = play_portal(provider, PORTAL_GOAL, served, typed)
    assert "$99.66" in json.dumps(first) and "CH-3" not in served


def test_detail_total_ignores_the_subtotal():
    from grounder_planner.scripted import detail_total
    assert detail_total('"cells":{"Item":"Subtotal","Amount":"$99.66"}') == ""
    assert detail_total("Subtotal $99.66 Tax (9%) $8.97 Total $108.63") == "$108.63"


def test_parse_invoice_item_amount_on_its_own_line():
    text = ("Cobaltreef Hosting\n68 Lantern Row, Example City (fictional)\nINVOICE\nInvoice number: CRH-267875\n"
            "Invoice date: 8 December 2026\nBill to: Saltmarsh Design Co.\nWeb hosting - Business plan|\n$30.70\n"
            "Sales tax (8%) $2.46\nTotal due $33.16")
    inv = parse_invoice("invoice_CRH-267875.pdf", text)
    assert inv.hosting and inv.total == "$33.16" and inv.vendor == "Cobaltreef Hosting"
