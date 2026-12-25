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
                if step["op"] == "click" and step.get("ref") in rows.values():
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
