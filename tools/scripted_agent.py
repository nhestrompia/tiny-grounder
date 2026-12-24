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
    return [c for c in data.get("other_controls") or [] if isinstance(c, dict)]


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
            self.policy = POLICIES[self.task_id_for_goal(messages[1]["content"])](variant)
            name, args = next(self.policy)
        else:
            if self.policy is None:
                raise ScriptError("no active scripted policy")
            last = messages[-1]
            text = last.get("content", "") if last.get("role") == "tool" else ""
            try:
                name, args = self.policy.send(text)
            except StopIteration:
                raise ScriptError("scripted policy ended without done") from None
        self.calls += 1
        call_id = f"call_{self.calls}"
        return {
            "message": {"role": "assistant", "content": "",
                        "tool_calls": [{"id": call_id, "function": {"name": name, "arguments": args}}]},
            "prompt_eval_count": 0,
            "eval_count": 0,
        }
