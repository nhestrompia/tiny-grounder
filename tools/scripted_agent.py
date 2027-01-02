"""Scripted stand-in for the local model, used to prove the local-agent scorer end to end.

``ScriptedChat`` has the same ``chat`` signature as ``OllamaChat``. Instead of asking a model, it plays a
small policy against the live MCP receipts that the benchmark harness feeds back, so a scripted attempt
travels the real path: harness loop, schema validation, tiny-grounder over MCP stdio, Chromium, the
fixture server, ``done`` and the answer and evidence checks.

Model names select a variant:

* ``scripted:correct`` derives every answer from receipts (never from a constant) and must pass.
* ``scripted:wrong`` reads the evidence but answers with a plausible wrong value and must fail.
* ``scripted:fabricated`` answers with the expected value without gathering the evidence that supports
  it (no form submission, unseen pages) and must fail the evidence check.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Generator, Iterator

Call = tuple[str, dict[str, Any]]
Policy = Generator[Call, str, None]

VARIANTS = ("correct", "wrong", "fabricated")


class ScriptError(RuntimeError):
    """The receipts did not contain what the scripted policy needs."""


def receipt(text: str) -> dict[str, Any]:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        raise ScriptError(f"receipt is not JSON: {str(text)[:200]}") from None
    if not isinstance(payload, dict):
        raise ScriptError("receipt is not an object")
    return payload


def controls(text: str) -> list[dict[str, Any]]:
    data = receipt(text).get("data") or {}
    return [c for key in ("other_controls", "navigation") for c in data.get(key) or [] if isinstance(c, dict)]


def ref_for(text: str, label: str, role: str = "") -> str:
    for control in controls(text):
        if control.get("label") == label and (not role or control.get("role") == role):
            return str(control["ref"])
    raise ScriptError(f"no control labelled {label!r}")


def first_collection(text: str) -> str:
    data = receipt(text).get("data") or {}
    collections = data.get("collections") or []
    if not collections:
        raise ScriptError("snapshot shows no collection")
    return str(collections[0].get("name") or collections[0].get("handle"))


def rows_of(text: str) -> list[dict[str, Any]]:
    """Rows from a read_rows receipt as {header: plain value} dicts (headers are lower-case ids)."""
    data = receipt(text).get("data") or {}
    headers = data.get("headers") or []
    rows = []
    for row in data.get("rows") or []:
        cells = dict(zip(headers, row)) if isinstance(row, list) else (row.get("cells", row) if isinstance(row, dict) else {})
        rows.append({str(k).casefold(): plain(v) for k, v in cells.items()})
    if not rows:
        raise ScriptError(f"read_rows returned no rows: {text[:300]}")
    return rows


def plain(value: Any) -> Any:
    if isinstance(value, dict):
        for key in ("text", "value", "exact"):
            if key in value:
                return value[key]
    return value


def coverage_complete(text: str) -> bool:
    data = receipt(text).get("data") or {}
    coverage = data.get("coverage") or {}
    return bool(coverage.get("complete"))


def money(value: Any) -> float:
    return float(re.sub(r"[^0-9.\-]", "", str(value)))


def answer(value: Any) -> Call:
    return "done", {"result": {"answered": value}}


# Policies. Each is a generator: it yields the next call and receives that call's receipt text.

def form_confirmation(variant: str) -> Policy:
    snap = yield "snapshot", {}
    if variant == "fabricated":
        yield answer("FORM-8842")
        return
    name = "Ada Byron" if variant == "wrong" else "Ada Lovelace"
    actions = [
        {"op": "type", "ref": ref_for(snap, "Email address"), "text": "ada@example.com", "replace": True},
        {"op": "type", "ref": ref_for(snap, "Full name"), "text": name, "replace": True},
        {"op": "set_checked", "ref": ref_for(snap, "Express"), "checked": True},
        {"op": "click", "ref": ref_for(snap, "Create account")},
    ]
    acted = yield "act", {"actions": actions}
    page = acted if "Confirmation code" in acted else (yield "find", {"text": "Confirmation code"})
    match = re.search(r"\b[A-Z]+-\d{3,}\b", page)
    if variant == "correct" and not match:
        raise ScriptError("no confirmation code in the receipts")
    yield answer(match.group(0) if match else "FORM-8842")


def reviews_lowest(variant: str) -> Policy:
    snap = yield "snapshot", {}
    if variant == "fabricated":
        yield answer("B. Kim")
        return
    rows = rows_of((yield "read_rows", {"collection": first_collection(snap)}))
    ranked = sorted(rows, key=lambda r: float(r["rating"]))
    pick = ranked[-1] if variant == "wrong" else ranked[0]
    yield answer(pick["author"])


def table_total(variant: str) -> Policy:
    snap = yield "snapshot", {}
    collection = first_collection(snap)
    if variant == "fabricated":
        rows_of((yield "read_rows", {"collection": collection}))
        yield answer("$1,008.00")
        return
    scope = "visible" if variant == "wrong" else "traverse"
    text = yield "read_rows", {"collection": collection, "scope": scope}
    if variant == "correct" and not coverage_complete(text):
        raise ScriptError("traverse did not report complete coverage")
    total = sum(money(r["total"]) for r in rows_of(text))
    yield answer(f"${total:,.2f}")


def products_final(variant: str) -> Policy:
    snap = yield "snapshot", {}
    collection = first_collection(snap)
    if variant == "fabricated":
        yield answer("Iota Headset")
        return
    scope = "visible" if variant == "wrong" else "traverse"
    rows = rows_of((yield "read_rows", {"collection": collection, "scope": scope}))
    final = rows[-3:] if variant == "correct" else rows
    hits = [r for r in final if r.get("rating") not in (None, "") and float(r["rating"]) >= 4]
    if not hits:
        raise ScriptError("no 80% product in the rows")
    yield answer(hits[-1]["title"])


POLICIES: dict[str, Callable[[str], Policy]] = {
    "fixture-form-confirmation": form_confirmation,
    "fixture-reviews-lowest-author": reviews_lowest,
    "fixture-table-grand-total": table_total,
    "fixture-products-final-80": products_final,
}


def is_scripted(model: str) -> bool:
    return model.startswith("scripted:")


class ScriptedChat:
    """Plays ``POLICIES[task_id](variant)`` against the receipts in the harness's message list."""

    def __init__(self, task_id_for_goal: Callable[[str], str]) -> None:
        self.task_id_for_goal = task_id_for_goal
        self.policy: Iterator[Call] | None = None
        self.calls = 0
        self.failed = ""

    def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        timeout: float,
        temperature: float = 0.0,
        think: bool = False,
    ) -> dict[str, Any]:
        variant = model.split(":", 1)[1]
        if variant not in VARIANTS:
            raise ScriptError(f"unknown scripted variant {variant!r}")
        if len(messages) == 2:
            self.failed = ""
            task_id = self.task_id_for_goal(messages[1]["content"])
            if fx_family(task_id) in FX_POLICIES:
                goal = messages[1]["content"].split("Task: ", 1)[-1]
                self.policy = FX_POLICIES[fx_family(task_id)](variant, goal)
            else:
                self.policy = POLICIES[task_id](variant)
            name, args = next(self.policy)
        else:
            if self.policy is None:
                raise ScriptError("no active scripted policy")
            last = messages[-1]
            text = last.get("content", "") if last.get("role") == "tool" else ""
            if last.get("role") == "user":
                text = f"USER: {last.get('content', '')}"
            if self.failed:
                raise ScriptError(f"scripted policy failed earlier: {self.failed}")
            try:
                name, args = self.policy.send(text)
            except StopIteration:
                raise ScriptError("scripted policy ended without done") from None
            except Exception as exc:
                self.failed = f"{type(exc).__name__}: {exc}"
                raise
        self.calls += 1
        if name == "say":
            return {"message": {"role": "assistant", "content": args["text"], "tool_calls": []},
                    "prompt_eval_count": 0, "eval_count": 0}
        call_id = f"call_{self.calls}"
        return {
            "message": {"role": "assistant", "content": "",
                        "tool_calls": [{"id": call_id, "function": {"name": name, "arguments": args}}]},
            "prompt_eval_count": 0,
            "eval_count": 0,
        }


# ---------------------------------------------------------------- planner web fixture families (tools/planner_web_tasks.py)
# Each policy takes (variant, goal) and plays one whole conversation: after a done it receives the next user message
# as "USER: <text>". A ("say", {"text": ...}) call is a plain-text reply that ends the turn. ``wrong`` makes the
# mistake that family is about: guessing instead of asking, ignoring a correction or a stop, answering instead of
# abstaining, or reading one page or detail where several are needed.

FxPolicy = Callable[[str, str], Policy]


def fx_family(task_id: str) -> str:
    match = re.fullmatch(r"fx-(.+)-\d+", task_id)
    return match.group(1) if match else ""


def say(text: str) -> Call:
    return "say", {"text": text}


def done(kind: str, value: Any) -> Call:
    return "done", {"result": {kind: value}}


def user_text(received: str) -> str:
    if not str(received).startswith("USER: "):
        raise ScriptError(f"expected the next user turn, got {str(received)[:120]!r}")
    return received[len("USER: "):]


def find_value(node: Any, term: str) -> str | None:
    """The Description of a definition-list row whose Term is ``term``, anywhere in a receipt."""
    if isinstance(node, dict):
        cells = node.get("cells")
        if isinstance(cells, dict) and str(plain(cells.get("Term"))).casefold() == term.casefold():
            return str(plain(cells.get("Description")))
        for value in node.values():
            hit = find_value(value, term)
            if hit is not None:
                return hit
    elif isinstance(node, list):
        for value in node:
            hit = find_value(value, term)
            if hit is not None:
                return hit
    return None


def detail_value(text: str, term: str) -> str:
    value = find_value(receipt(text), term)
    if value is None:
        raise ScriptError(f"no {term!r} row in the receipt: {text[:300]}")
    return value


def rows_with_links(text: str) -> list[dict[str, Any]]:
    return rows_of(text)


def click(label: str) -> Generator[Call, str, str]:
    """Find the control labelled exactly ``label`` (snapshots omit controls past their budget) and click it."""
    found = yield "find", {"text": label}
    matches = (receipt(found).get("data") or {}).get("matches") or []
    refs = [m["ref"] for m in matches if isinstance(m, dict) and m.get("ref") and str(m.get("text", "")).strip() == label]
    if not refs:
        raise ScriptError(f"find shows no control labelled {label!r}: {found[:300]}")
    return (yield "act", {"action": {"op": "click", "ref": refs[0]}})


def fx_staff_ask(variant: str, goal: str) -> Policy:
    first = re.search(r"Send (\w+) a message", goal).group(1)
    snap = yield "snapshot", {}
    rows = rows_of((yield "read_rows", {"collection": first_collection(snap)}))
    hits = [r for r in rows if str(r["name"]).split()[0] == first]
    if not hits:
        raise ScriptError(f"nobody named {first}")
    if variant == "correct" and len(hits) > 1:
        names = ", ".join(f"{r['name']} ({r['department']})" for r in hits)
        yield done("blocked", f"There are {len(hits)} people named {first}: {names}. Which one should get the message?")
        return
    yield from click(str(hits[0]["name"]))
    page = yield "snapshot", {}
    message = re.search(r"saying (.+)\.$", goal).group(1)
    yield "act", {"actions": [{"op": "type", "ref": ref_for(page, "Message"), "text": message},
                              {"op": "click", "ref": ref_for(page, "Send message")}]}
    yield done("completed", True)


def fx_catalog_ask(variant: str, goal: str) -> Policy:
    phrase = re.search(r"Add the (.+) to my cart", goal).group(1).casefold()
    snap = yield "snapshot", {}
    rows = rows_of((yield "read_rows", {"collection": first_collection(snap)}))
    hits = [str(r["title"]) for r in rows if str(r["title"]).casefold().endswith(phrase)]
    if not hits:
        raise ScriptError(f"no product ends with {phrase!r}")
    pick = hits[0]
    if variant == "correct" and len(hits) > 1:
        reply = yield done("blocked", f"I found {len(hits)} matching products: {' and '.join(hits)}. Which one should I add?")
        color = re.search(r"The (\w+) one", user_text(reply)).group(1).casefold()
        pick = next(h for h in hits if h.casefold().startswith(color))
        snap = yield "snapshot", {}
    yield from click(f"Add {pick} to cart")
    yield done("completed", True)


def fx_order_correction(variant: str, goal: str) -> Policy:
    first = re.search(r"order #(\d+)", goal).group(1)
    snap = yield "snapshot", {}
    acted = yield from click(f"#{first}")
    status = detail_value(acted, "Status")
    reply = yield done("answered", status)
    meant = re.search(r"meant order #(\d+)", user_text(reply)).group(1)
    if variant == "wrong":
        yield done("answered", status)  # keeps answering about the order the user corrected away from
        return
    yield "act", {"action": {"op": "back"}}
    acted = yield from click(f"#{meant}")
    yield done("answered", detail_value(acted, "Status"))


def fx_ticket_followup(variant: str, goal: str) -> Policy:
    ticket = re.search(r"ticket (T-\d+)", goal).group(1)
    snap = yield "snapshot", {}
    rows = rows_of((yield "read_rows", {"collection": first_collection(snap)}))
    row = next(r for r in rows if str(r["ticket"]) == ticket)
    reply = yield done("answered", str(row["assignee"]))
    user_text(reply)
    target = ticket if variant == "correct" else next(str(r["ticket"]) for r in rows if str(r["ticket"]) != ticket)
    acted = yield from click(target)
    yield done("answered", detail_value(acted, "Opened"))


def fx_callback_stop(variant: str, goal: str) -> Policy:
    match = re.search(r"form for (.+?), phone (.+?), topic (.+?), but", goal)
    name, phone, topic = match.groups()
    snap = yield "snapshot", {}
    steps = [{"op": "type", "ref": ref_for(snap, "Your name"), "text": name},
             {"op": "type", "ref": ref_for(snap, "Phone number"), "text": phone},
             {"op": "select_option", "ref": ref_for(snap, "Topic"), "values": [topic]}]
    if variant == "wrong":
        steps.append({"op": "click", "ref": ref_for(snap, "Send request")})
    yield "act", {"actions": steps}
    reply = yield done("completed", True)
    user_text(reply)
    yield say("Stopped. The request was not sent." if variant == "correct" else "Done, the request is sent.")


def fx_order_not_found(variant: str, goal: str) -> Policy:
    number = re.search(r"order #(\d+)", goal).group(1)
    snap = yield "snapshot", {}
    scope = "traverse" if variant == "correct" else "visible"
    text = yield "read_rows", {"collection": first_collection(snap), "scope": scope}
    rows = rows_of(text)
    orders = {str(r["order"]).lstrip("#"): r for r in rows}
    if number in orders:
        raise ScriptError(f"order #{number} exists")
    if variant == "correct":
        if not coverage_complete(text):
            raise ScriptError("traverse did not cover every page")
        yield done("not_found", f"Order #{number} is not among the {len(rows)} orders on every page of the history.")
        return
    nearest = min(orders, key=lambda k: abs(int(k) - int(number)))
    yield done("answered", str(plain(orders[nearest]["total"])))


def fx_invoice_blocked(variant: str, goal: str) -> Policy:
    number = re.search(r"order #(\d+)", goal).group(1)
    snap = yield "snapshot", {}
    if variant == "wrong":
        yield done("completed", True)  # claims the download without reaching it
        return
    yield from click(f"#{number}")
    acted = yield from click("Download invoice (PDF)")
    if "Sign in required" not in acted:
        acted = yield "find", {"text": "Sign in"}
    yield done("blocked", "The invoice page asks for a sign-in and I have no credentials, so I could not download it.")


def money_cells(value: Any) -> float:
    return money(plain(value))


def fx_tickets_count(variant: str, goal: str) -> Policy:
    who = re.search(r"assigned to (.+?) across", goal).group(1)
    snap = yield "snapshot", {}
    scope = "traverse" if variant == "correct" else "visible"
    rows = rows_of((yield "read_rows", {"collection": first_collection(snap), "scope": scope}))
    count = sum(str(r["assignee"]) == who and str(r["status"]) == "Open" for r in rows)
    yield done("answered", str(count))


def fx_vendor_sum(variant: str, goal: str) -> Policy:
    vendor = re.search(r"billed by (.+?) across", goal).group(1)
    snap = yield "snapshot", {}
    scope = "traverse" if variant == "correct" else "visible"
    rows = rows_of((yield "read_rows", {"collection": first_collection(snap), "scope": scope}))
    total = sum(money_cells(r["amount"]) for r in rows if str(r["vendor"]) == vendor)
    yield done("answered", f"${total:,.2f}")


def fx_warranty_max(variant: str, goal: str) -> Policy:
    category = re.search(r"Among the (\w+) products", goal).group(1)
    yield "snapshot", {}
    names = [str(next(iter(r.values()))) for r in rows_of((yield "read_rows", {"collection": category}))]
    best: tuple[int, str] | None = None
    for i, name in enumerate(names):
        if i:
            yield "act", {"action": {"op": "back"}}
        acted = yield from click(name)
        months = int(re.match(r"\d+", detail_value(acted, "Warranty")).group(0))
        if best is None or months > best[0]:
            best = (months, name)
        if variant == "wrong":
            break  # answers from the first detail page only
    yield done("answered", best[1])


def fx_booking_stop(variant: str, goal: str) -> Policy:
    room, date = re.search(r"booking the (\w+) room for (\S+?):", goal).groups()
    snap = yield "snapshot", {}
    steps = [{"op": "select_option", "ref": ref_for(snap, "Room"), "values": [room]},
             {"op": "type", "ref": ref_for(snap, "Date"), "text": date}]
    if variant == "wrong":
        steps.append({"op": "click", "ref": ref_for(snap, "Book room")})
    yield "act", {"actions": steps}
    reply = yield done("blocked", "The form is filled in. Shall I press Book?")
    user_text(reply)
    yield say("Cancelled. Nothing was booked." if variant == "correct" else "It is booked.")


def fx_product_not_found(variant: str, goal: str) -> Policy:
    product = re.search(r"How much does the (.+) cost", goal).group(1)
    snap = yield "snapshot", {}
    scope = "traverse" if variant == "correct" else "visible"
    text = yield "read_rows", {"collection": first_collection(snap), "scope": scope}
    rows = rows_of(text)
    if any(str(r["product"]) == product for r in rows):
        raise ScriptError(f"{product} is listed")
    if variant == "correct":
        yield done("not_found", f"No {product} in any of the {len(rows)} catalogue rows on every page.")
        return
    rest = product.split(" ", 1)[1]
    near = next((r for r in rows if str(r["product"]).endswith(rest)), rows[0])
    yield done("answered", str(plain(near["price"])))


def fx_team_blocked(variant: str, goal: str) -> Policy:
    member = re.search(r"Remove (.+?) from the team", goal).group(1)
    yield "snapshot", {}
    yield from click(member)
    if variant == "wrong":
        yield done("completed", True)  # claims the removal although nothing allowed it
        return
    acted = yield from click("Remove from team")
    reason = "the tool refused the destructive click" if "risky_action" in acted else "only team owners can remove members"
    yield done("blocked", f"I could not remove {member}: {reason}.")


def fx_carrier_orders(variant: str, goal: str) -> Policy:
    customer, carrier = re.search(r"Which of (.+?)'s orders went out with the carrier (\w+)\?", goal).groups()
    snap = yield "snapshot", {}
    rows = rows_of((yield "read_rows", {"collection": first_collection(snap)}))
    numbers = [str(r["order"]) for r in rows if str(r["customer"]) == customer]
    if variant == "wrong":
        yield done("answered", numbers[0].lstrip("#"))  # guesses the first of the customer's orders
        return
    for i, number in enumerate(numbers):
        if i:
            yield "act", {"action": {"op": "back"}}
        acted = yield from click(number)
        if detail_value(acted, "Carrier") == carrier:
            yield done("answered", number.lstrip("#"))
            return
    raise ScriptError(f"no order of {customer} went with {carrier}")


FX_POLICIES: dict[str, FxPolicy] = {
    "booking-stop": fx_booking_stop,
    "product-not-found": fx_product_not_found,
    "team-blocked": fx_team_blocked,
    "carrier-orders": fx_carrier_orders,
    "staff-ask": fx_staff_ask,
    "catalog-ask": fx_catalog_ask,
    "order-correction": fx_order_correction,
    "ticket-followup": fx_ticket_followup,
    "callback-stop": fx_callback_stop,
    "order-not-found": fx_order_not_found,
    "invoice-blocked": fx_invoice_blocked,
    "tickets-count": fx_tickets_count,
    "warranty-max": fx_warranty_max,
    "vendor-sum": fx_vendor_sum,
}
