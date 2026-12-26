"""Scripted stand-in for the model, for proving both planner interfaces end to end (Step 2 scripted traces).

One policy per task, written once against a small view API, runs through either interface:

* the plain arm, where the adapter emits MCP tool calls with refs taken from the receipts the session returns;
* the compact arm, where the adapter emits JSON decisions with the short ids parsed from the rendered state text.

So a scripted attempt travels the real path (planner loop, validation, MCP stdio, tiny-grounder, the app or page,
the bench's checker) and only the model is replaced. ``correct`` policies take every value from observations;
``wrong`` policies read the same evidence and then act or answer wrongly, and must fail the checker.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Generator

from ..client import parse_receipt
from ..state import CompactState
from .base import ProviderTurn, StepUsage, ToolCall


class ScriptError(RuntimeError):
    pass


@dataclass
class Item:
    handle: str  # compact: e<N>; plain: the ref
    role: str
    name: str
    value: str = ""
    actions: list[str] = field(default_factory=list)


@dataclass
class View:
    items: list[Item] = field(default_factory=list)
    facts: list[tuple[str, str]] = field(default_factory=list)  # (handle, text)
    collections: list[str] = field(default_factory=list)

    def find(self, name: str, role: str = "", exact: bool = False) -> Item | None:
        want = name.casefold()
        for it in self.items:
            got = it.name.casefold()
            if (got == want if exact else want in got) and (not role or role in it.role.casefold()):
                return it
        return None

    def handle_rows(self) -> list[tuple[str, dict[str, str]]]:
        rows = []
        for handle, text in self.facts:
            pairs = dict(re.findall(r"(\w[\w ]*?)=([^,]*)", text))
            if pairs:
                rows.append((handle, {k.strip().casefold(): v.strip() for k, v in pairs.items()}))
        return rows

    def fact_rows(self) -> list[dict[str, str]]:
        return [r for _, r in self.handle_rows()]


# ---- steps a policy yields ----
@dataclass
class Locate:
    name: str
    role: str = ""
    exact: bool = False


@dataclass
class Act:
    item: Item
    action: str
    text: str | None = None


@dataclass
class Global:
    action: str
    text: str


@dataclass
class Find:
    text: str


@dataclass
class Rows:
    collection: str = ""
    scope: str = "traverse"


@dataclass
class Finish:
    answer: Any = None
    evidence: list[str] = field(default_factory=list)


Policy = Generator[Any, Any, None]


def money(text: str) -> float:
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(text).replace("$", ""))
    return float(m.group(0).replace(",", "")) if m else 0.0


# ---------------- policies ----------------
def form_policy(wrong: bool) -> Policy:
    email = yield Locate("Email address")
    yield Act(email, "type", "ada@example.com")
    name = yield Locate("Full name")
    yield Act(name, "type", "Ada Lovelace")
    ship = yield Locate("Standard" if wrong else "Express", "radio")
    yield Act(ship, "set_checked", "true")
    submit = yield Locate("Create account")
    yield Act(submit, "click")
    view = yield Find("Confirmation code")
    hit = next(((h, m.group(0)) for h, t in view.facts for m in [re.search(r"[A-Z]+-\d+", t)] if m), None)
    if hit is None:
        if wrong:  # fabricate the code the right submission would have produced: must not pass
            yield Finish("FORM-8842")
        raise ScriptError("no confirmation code observed")
    yield Finish(hit[1], [hit[0]])


def reviews_policy(wrong: bool) -> Policy:
    view = yield Rows(scope="")
    rows = [r for r in view.fact_rows() if "rating" in r or "stars" in r]
    if not rows:
        raise ScriptError("no review rows")
    key = "rating" if "rating" in rows[0] else "stars"
    ranked = sorted(rows, key=lambda r: money(r[key]))
    pick = ranked[1] if wrong else ranked[0]
    yield Finish(pick.get("author") or next(iter(pick.values())))


def table_policy(wrong: bool) -> Policy:
    view = yield Rows()
    rows = [(h, money(r["total"])) for h, r in view.handle_rows() if "total" in r]
    if len(rows) < 9:
        raise ScriptError(f"only {len(rows)} totals read")
    total = sum(v for _, v in rows[:9]) - (rows[0][1] if wrong else 0)
    yield Finish(f"${total:,.2f}", [h for h, _ in rows[:6]])


def products_policy(wrong: bool) -> Policy:
    for _ in range(2):  # walk to the final page
        nxt = yield Locate("Next", "link")
        yield Act(nxt, "click")
    view = yield Rows(scope="")
    rows = view.fact_rows()
    hit = [r for r in rows if r.get("rating") == "80%"]
    other = [r for r in rows if r.get("rating") not in ("80%", None, "")]
    pick = (other or hit)[0] if wrong else (hit[0] if hit else None)
    if not pick:
        raise ScriptError("no 80% row on the final page")
    yield Finish(pick.get("title"))


def finder_rename_policy(wrong: bool) -> Policy:
    item = yield Locate("comet-draft.txt")
    yield Act(item, "select")
    item = yield Locate("comet-draft.txt")
    yield Act(item, "rename", "comet-wrong.txt" if wrong else "comet-final.txt")
    done = yield Locate("comet-wrong.txt" if wrong else "comet-final.txt")
    yield Finish(None, [done.handle])


def calculator_policy(wrong: bool) -> Policy:
    keys = list("128") + ["Add"] + list("265" if wrong else "256") + ["Equals"]
    last = None
    for key in keys:
        button = yield Locate(key, "button", exact=True)
        yield Act(button, "click")
        last = button
    yield Finish(None, [last.handle])


def finder_icon_view_policy(wrong: bool) -> Policy:
    yield Global("key", "CMD+3" if wrong else "CMD+1")  # CMD+3 is column view
    view = yield Find("icon view")
    handles = [i.handle for i in view.items] + [h for h, _ in view.facts]
    yield Finish(None, handles[:1])


def stickies_policy(wrong: bool) -> Policy:
    area = yield Locate("", "text")
    text = "Seven copper raincoats hang beside the observatory." if wrong else \
        "Seven copper raincoats hang beside the observatory door."
    yield Act(area, "replace", text)
    yield Finish(None, [area.handle])


def settings_version_policy(wrong: bool) -> Policy:
    about = yield Locate("About", "button", exact=True)
    yield Act(about, "click")
    view = yield Find("Version")
    version = None
    for _, text in view.facts + [(i.handle, f"{i.name} {i.value}") for i in view.items]:
        m = re.search(r"\b(\d{2}\.\d+(?:\.\d+)?)\b", text)
        if m:
            version = m.group(1)
            break
    if version is None:
        raise ScriptError("no version observed")
    yield Finish("26.5" if wrong else version)


def libreoffice_policy(wrong: bool) -> Policy:
    text = "The tide ledger begins with seven brass bells." if wrong else "The tide ledger begins with seven copper bells."
    doc = yield Locate("", "textbox")
    yield Act(doc, "replace", text)
    yield Global("key", "CMD+S")
    view = yield Find("Keep")
    keep = view.find("Use Word") or view.find("Keep Current Format") or view.find("Keep")
    if keep is not None:
        yield Act(keep, "click")
    yield Finish(None, [view.items[0].handle] if view.items else [])


POLICIES: list[tuple[str, Callable[[bool], Policy]]] = [
    ("Create the requested account in the form", form_policy),
    ("which author wrote the review with the lowest rating", reviews_policy),
    ("Add the Total values for all nine rows", table_policy),
    ("On the final page, which product has an 80% rating", products_policy),
    ("rename comet-draft.txt to comet-final.txt", finder_rename_policy),
    ("compute 128 + 256", calculator_policy),
    ("switch the window to icon view", finder_icon_view_policy),
    ("Seven copper raincoats hang beside the observatory door", stickies_policy),
    ("read the macOS version shown there", settings_version_policy),
    ("The tide ledger begins with seven copper bells", libreoffice_policy),
]


def policy_for(goal: str) -> Callable[[bool], Policy] | None:
    return next((fn for key, fn in POLICIES if key.casefold() in goal.casefold()), None)


# ---------------- adapters ----------------
LINE = re.compile(r'^(e\d+) ([^"\n]*?) "((?:[^"\\]|\\.)*)"(.*)$')
FACT = re.compile(r"^(e\d+) (row|text|fact): (.*)$")


def parse_state_text(text: str) -> View:
    view = View()
    for line in text.splitlines():
        m = FACT.match(line)
        if m:
            view.facts.append((m.group(1), m.group(3)))
            continue
        m = LINE.match(line)
        if m:
            rest = m.group(4)
            acts = re.search(r"\[([^\]]*)\]", rest)
            value = re.search(r'value="([^"]*)"', rest)
            view.items.append(Item(m.group(1), m.group(2), m.group(3), value.group(1) if value else "",
                                   [a for a in (acts.group(1).split(",") if acts else []) if a and a != "read-only"]))
        if line.startswith("Collections"):
            view.collections = re.findall(r"\b(C\d+) ", line)
    return view


class ScriptedProvider:
    """Plays one policy per session through whichever interface the session uses."""

    def __init__(self, variant: str = "correct") -> None:
        if variant not in ("correct", "wrong"):
            raise ValueError(f"unknown scripted variant {variant!r}")
        self.wrong = variant == "wrong"
        self.gen: Policy | None = None
        self.pending: Any = None  # the step waiting for an observation
        self.state: CompactState | None = None  # plain arm: our own reading of the receipts
        self.seen_tools = 0
        self.searched: set[str] = set()

    def describe(self) -> dict[str, Any]:
        return {"provider": "scripted", "variant": "wrong" if self.wrong else "correct"}

    # Both arms call chat(); the compact arm passes a response_format, the plain arm passes tools.
    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, thinking: bool = False,
             response_format: dict[str, Any] | None = None) -> ProviderTurn:
        compact = response_format is not None
        try:
            if self.gen is None:
                goal = next(m["content"] for m in messages if m["role"] == "user")
                fn = policy_for(goal)
                if fn is None:
                    raise ScriptError("no scripted policy for this goal")
                self.gen = fn(self.wrong)
                self.state = CompactState(goal, "desktop" if "macOS" in messages[0]["content"] else "web")
                self.pending = next(self.gen)
            if not compact and not self.state.surface and not any(m["role"] == "tool" for m in messages):
                return self._call("snapshot", {})  # the plain arm has no automatic first observation
            view = self._view(messages, compact)
            while True:
                out, self.pending = self._advance(self.pending, view, compact)
                if out is not None:
                    return out
        except (ScriptError, StopIteration) as exc:
            msg = f"script error: {exc}" if isinstance(exc, ScriptError) else "script finished"
            if compact:
                return self._decision("stop", text=msg)
            return ProviderTurn(msg, usage=StepUsage())

    def _view(self, messages: list[dict[str, Any]], compact: bool) -> View:
        if compact:
            return parse_state_text(messages[-1]["content"].split("--- Current state", 1)[-1])
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        for m in tool_msgs[self.seen_tools:]:
            text = m["content"]
            receipt = parse_receipt(m.get("name", ""), text)
            if receipt.payload is not None:
                self.state.step += 1
                self.state.observe(receipt, m.get("name", ""))
        self.seen_tools = len(tool_msgs)
        self.state.render()
        view = View()
        for el in self.state.visible:
            if el.is_fact:
                view.facts.append((el.eid, el.name))
            else:
                view.items.append(Item(el.ref, el.role, el.name, el.value, el.legal_actions(self.state.platform)))
        view.collections = list(self.state.collections)
        return view

    def _advance(self, step: Any, view: View, compact: bool) -> tuple[ProviderTurn | None, Any]:
        """Either emit a turn for this step (and keep waiting), or resolve it locally and move to the next step."""
        if isinstance(step, Locate):
            item = view.find(step.name, step.role, step.exact)
            if item is not None:
                self.searched.discard(step.name)
                return None, self.gen.send(item)
            if step.name and step.name not in self.searched:
                self.searched.add(step.name)
                return self._query({"find": step.name}, compact), step
            if not step.name:
                any_item = next((i for i in view.items if step.role in i.role.casefold()), None)
                if any_item is not None:
                    return None, self.gen.send(any_item)
                if "" not in self.searched:
                    self.searched.add("")
                    return self._inspect(compact), step
            raise ScriptError(f"could not locate {step.name!r} ({step.role})")
        if isinstance(step, Act):
            self.pending_after = "act"
            return self._act(step.item, step.action, step.text, compact), _Observe(lambda v: None)
        if isinstance(step, Global):
            if step.action == "type":  # ref-less typing (desktop): an act with only op/text
                return self._raw_act({"op": "type", "text": step.text}, compact, step), _Observe(lambda v: None)
            return self._global(step.action, step.text, compact), _Observe(lambda v: None)
        if isinstance(step, Find):
            return self._query({"find": step.text}, compact), _Observe(lambda v: v)
        if isinstance(step, Rows):
            col = step.collection or (view.collections[0] if view.collections else "")
            if not col and "<observe>" not in self.searched:
                self.searched.add("<observe>")
                return self._inspect(compact), step
            if not col:
                raise ScriptError("no collection to read")
            q = {"collection": col, **({"scope": step.scope} if step.scope else {})}
            return self._query(q, compact), _Observe(lambda v: v)
        if isinstance(step, Finish):
            return self._finish(step, compact), None
        if isinstance(step, _Observe):
            return None, self.gen.send(step.fn(view))
        raise ScriptError(f"unknown step {step!r}")

    # ---- emitters ----
    @staticmethod
    def _decision(op: str, target: str | None = None, action: str | None = None, text: str | None = None,
                  query: dict | None = None, answer: Any = None, evidence: list[str] | None = None) -> ProviderTurn:
        body = {"op": op, "target": target, "action": action, "text": text, "query": query, "answer": answer,
                "evidence": evidence, "reason": "scripted"}
        return ProviderTurn(json.dumps(body), usage=StepUsage())

    @staticmethod
    def _call(name: str, args: dict[str, Any]) -> ProviderTurn:
        return ProviderTurn("", [ToolCall(name, args)], StepUsage())

    def _act(self, item: Item, action: str, text: str | None, compact: bool) -> ProviderTurn:
        if compact:
            return self._decision("act", item.handle, action, text)
        payload: dict[str, Any] = {"op": "type" if action in ("type", "type_submit", "append") else action, "ref": item.handle}
        if action in ("type", "type_submit", "append"):
            payload.update(text=text or "", replace=action != "append")
            if action == "type_submit":
                payload["submit"] = True
        elif action == "set_checked":
            payload["checked"] = text != "false"
        elif action == "select_option":
            payload["values"] = [text or ""]
        return self._call("act", {"action": payload})

    def _raw_act(self, payload: dict[str, Any], compact: bool, step: Global) -> ProviderTurn:
        if compact:
            return self._decision("act", None, "type", payload["text"])
        return self._call("act", {"action": payload})

    def _global(self, action: str, text: str, compact: bool) -> ProviderTurn:
        if compact:
            return self._decision("act", None, action, text)
        payload: dict[str, Any] = {"op": action}
        if action == "key":
            payload["chord"] = text
        elif action == "menu":
            payload["path"] = [p.strip() for p in text.split(">")]
        return self._call("act", {"action": payload})

    def _query(self, q: dict[str, Any], compact: bool) -> ProviderTurn:
        if compact:
            return self._decision("query", query=q)
        if "find" in q:
            return self._call("find", {"text": q["find"]})
        return self._call("read_rows", {k: v for k, v in q.items()})

    def _inspect(self, compact: bool) -> ProviderTurn:
        return self._decision("inspect") if compact else self._call("snapshot", {})

    def _finish(self, step: Finish, compact: bool) -> ProviderTurn:
        if compact:
            return self._decision("finish", answer=step.answer, evidence=step.evidence or None)
        result = {"answered": step.answer} if step.answer is not None else {"completed": True}
        return self._call("done", {"result": result})


@dataclass
class _Observe:
    """Internal: after an emitted call, hand the next view to the policy (or nothing)."""
    fn: Callable[[View], Any]
