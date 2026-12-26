"""Compact decisions: one JSON decision per model turn, validated before it becomes one MCP call.

    {"op": "act"|"query"|"inspect"|"ask"|"finish"|"stop", "target": "e<N>"|null, "action": <legal action>|null,
     "text": str|null, "query": {...}|null, "answer": any|null, "evidence": ["e<N>", ...]|null,
     "reason": str (<= 20 words)}

``decision_schema`` builds the JSON schema handed to llama-server's ``response_format`` (it becomes a grammar), with
the current element ids as an enum. ``validate`` rejects a decision without dispatching it; ``translate`` turns a
valid decision into exactly one MCP call (act, read_rows/find, snapshot/open, done) or a terminal ask/stop.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .state import ACTION_TO_OP, GLOBAL_ACTIONS, TARGET_ACTIONS, CompactState, Element, fmt_value, norm

OPS = ("act", "query", "inspect", "read", "ask", "finish", "stop")
QUERY_KEYS = ("find", "collection", "where", "sort", "limit", "scope", "columns", "sql")
FALSE_WORDS = {"false", "off", "no", "0", "uncheck", "unchecked", "unset", "clear"}


@dataclass(frozen=True)
class Decision:
    op: str
    target: str | None = None
    action: str | None = None
    text: str | None = None
    query: dict[str, Any] | None = None
    answer: Any = None
    evidence: tuple[str, ...] = ()
    reason: str = ""
    raw: str = ""

    def summary(self) -> str:
        bits = [self.op]
        if self.target:
            bits.append(self.target)
        if self.action:
            bits.append(self.action)
        if self.text:
            bits.append(json.dumps(self.text[:40], ensure_ascii=False))
        if self.query:
            bits.append(json.dumps(self.query, ensure_ascii=False, separators=(",", ":"))[:80])
        if self.op == "finish":
            bits.append(f"answer={fmt_value(self.answer)[:40]!r}")
        return " ".join(bits)


@dataclass(frozen=True)
class Call:
    """What a valid decision becomes: one MCP tool call, or a terminal handback (ask/stop)."""
    tool: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    terminal: str = ""  # "ask" | "stop" when nothing is dispatched
    message: str = ""
    target: Element | None = None
    macro: str = ""  # "read": the planner's multi-document reader runs instead of one MCP call; "reveal": the Finder
    # row named by ``message`` is scrolled into view and its ref filled in before the call goes out; "open_doc": the
    # document named by ``message`` is opened in its app and its window brought to the front


class DecisionError(ValueError):
    """A decision that must not be dispatched. ``code`` is counted; ``message`` is the one-line correction."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def decision_schema(ids: list[str], evidence_ids: list[str] | None = None, actions: list[str] | None = None,
                    ops: list[str] | None = None) -> dict[str, Any]:
    """One branch per op, each with only the keys that op uses, so the grammar never makes the model spell out
    null fields (decode time is most of a step). Keys an op omits parse as null, as in the full format."""
    acts = list(dict.fromkeys(actions or (*TARGET_ACTIONS, *GLOBAL_ACTIONS)))
    target = {"anyOf": [{"enum": list(ids)}, {"type": "null"}]} if ids else {"type": "null"}
    ev_ids = list(evidence_ids or ids)
    ev_item = {"enum": ev_ids} if ev_ids else {"type": "string", "pattern": "^e[0-9]{1,4}$"}
    text = {"anyOf": [{"type": "string", "maxLength": 400}, {"type": "null"}]}
    reason = {"type": "string", "maxLength": 120}
    # No SQL or free-form keys: given those, E2B spent 400 tokens on an invented SQL clause.
    query = {
        "type": "object",
        "properties": {
            "find": {"type": "string", "maxLength": 80},
            "collection": {"type": "string", "maxLength": 60},
            "scope": {"enum": ["visible", "traverse"]},
            "sort": {"type": "string", "maxLength": 40},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        "additionalProperties": False,
    }
    answer = {"anyOf": [{"type": "string", "maxLength": 300}, {"type": "number"}, {"type": "boolean"}, {"type": "null"},
                        {"type": "array", "items": {"type": "string", "maxLength": 120}, "maxItems": 20}]}
    evidence = {"type": "array", "items": ev_item, "maxItems": 3}
    fields = {
        "act": {"target": target, "action": {"enum": acts}, "text": text},
        "query": {"query": query},
        "inspect": {"target": target, "text": text},
        "read": {"text": text},
        "ask": {"text": {"type": "string", "maxLength": 300}},
        "finish": {"answer": answer, "evidence": evidence},
        "stop": {"text": {"type": "string", "maxLength": 300}},
    }
    branches = []
    for op in ops or OPS:
        props = {"op": {"const": op}, **fields[op], "reason": reason}
        # Every key of a branch is required: with optional keys a small model skips "text" and stalls.
        branches.append({"type": "object", "properties": props, "required": list(props), "additionalProperties": False})
    return {"anyOf": branches}


def response_format(schema: dict[str, Any]) -> dict[str, Any]:
    return {"type": "json_schema", "json_schema": {"name": "decision", "strict": True, "schema": schema}}


def _json_object(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise DecisionError("not_json", "Reply with one JSON decision object only.") from None
        try:
            value = json.loads(m.group(0))
        except json.JSONDecodeError:
            raise DecisionError("not_json", "Reply with one JSON decision object only.") from None
    if not isinstance(value, dict):
        raise DecisionError("not_json", "Reply with one JSON decision object only.")
    return value


def parse_decision(text: str) -> Decision:
    obj = _json_object(text)
    op = obj.get("op")
    if op not in OPS:
        raise DecisionError("bad_op", f"op must be one of {', '.join(OPS)}.")

    def opt_str(key: str) -> str | None:
        v = obj.get(key)
        if v is None or v == "":
            return None
        return v if isinstance(v, str) else json.dumps(v) if isinstance(v, (dict, list)) else str(v)

    query = obj.get("query")
    if query is not None and not isinstance(query, dict):
        raise DecisionError("bad_query", "query must be an object like {\"find\": \"text\"} or {\"collection\": \"C1\"}.")
    evidence = obj.get("evidence") or []
    if isinstance(evidence, str):
        evidence = [evidence]
    if not isinstance(evidence, list):
        raise DecisionError("bad_evidence", "evidence must be a list of element ids.")
    reason = str(obj.get("reason") or "")
    words = reason.split()
    if len(words) > 20:
        reason = " ".join(words[:20])
    target = opt_str("target")
    return Decision(op=op, target=target.strip() if target else None, action=opt_str("action"), text=opt_str("text"),
                    query=query or None, answer=obj.get("answer"), evidence=tuple(str(e) for e in evidence),
                    reason=reason, raw=text)


def _alternatives(state: CompactState, limit: int = 8) -> str:
    acts = [f"{el.eid}:{'/'.join(state.actions_for(el)[:3])}" for el in state.visible
            if not el.is_fact and state.actions_for(el)][:limit]
    return ", ".join(acts)


def validate(decision: Decision, state: CompactState, last_dispatched: tuple | None = None) -> None:
    """Raise DecisionError for a decision that must not be dispatched. ``state.visible`` is the current map."""
    visible = {el.eid: el for el in state.visible}
    if decision.op == "act":
        action = decision.action
        if decision.target is None:
            glob = state.global_actions()
            if action not in glob:
                raise DecisionError("no_target", f"act needs a target id from the list; without a target only "
                                                 f"{', '.join(glob) or 'no actions'} are legal. Try: {_alternatives(state)}")
            if action in ("key", "menu", "type", "new_folder") and not decision.text:
                raise DecisionError("missing_text", f"action {action} needs text (a chord like CMD+S, or a menu path like File > Save).")
            return
        el = visible.get(decision.target)
        if el is None:
            known = state.element_for(decision.target)
            why = "is not in the current list" if known is None else "is no longer shown (stale or off-screen)"
            raise DecisionError("unknown_target", f"target {decision.target} {why}. Legal targets: {_alternatives(state)}")
        legal = state.legal(el)
        if not legal:
            raise DecisionError("read_only", f"{el.eid} is read-only evidence; cite it in finish.evidence. Actable: {_alternatives(state)}")
        if action not in legal:
            raise DecisionError("illegal_action", f"{action or 'null'} is not legal for {el.eid} ({el.role}); legal: {', '.join(legal)}.")
        # An empty string is a real value for type (it clears a field); a rename or transfer needs a name.
        if (action in ("type", "append", "type_submit", "select_option") and decision.text is None) or \
                (action in ("rename", "copy_to", "move_to") and not decision.text):
            raise DecisionError("missing_text", f"action {action} on {el.eid} needs text.")
        if action == "rename" and decision.text and norm(el.name) == norm(decision.text):
            raise DecisionError("already_named", f"{el.eid} is already named {decision.text!r}: the rename is done. "
                                                 "Verify it and finish, citing it as evidence.")
        if action in ("type", "append") and decision.text and el.value and state.already_typed(el, action, decision.text):
            raise DecisionError("already_typed",
                                f"{el.eid} already holds that text; do not type it again. Commit it (type_submit, or "
                                f"act key ENTER), save, or finish. Try: {_alternatives(state)}")
        if state.no_change_on(el.key, action):
            others = [a for a in legal if a != action]
            raise DecisionError("repeat_no_change",
                                f"{action} on {el.eid} already had no effect in this state; do something else"
                                f" (other actions: {', '.join(others) or 'none'}; or inspect, query, finish). Try: {_alternatives(state)}")
        return
    if decision.op == "query":
        q = decision.query or {}
        if not (q.get("find") or q.get("collection") or (decision.text and not q)):
            cols = ", ".join(state.collections) or "none"
            raise DecisionError("bad_query", f"query needs {{find: <text>}} or {{collection: <handle>}}; collections: {cols}.")
        return
    if decision.op == "inspect":
        return
    if decision.op == "read":
        why = state.read_unavailable()
        if why:
            raise DecisionError("read_unavailable", why)
        return
    if decision.op == "finish":
        known = {el.eid for el in state.elements.values()}
        cited = [e for e in decision.evidence if e in known]
        if decision.evidence and len(cited) != len(decision.evidence):
            bad = [e for e in decision.evidence if e not in known]
            raise DecisionError("bad_evidence", f"evidence ids {', '.join(bad)} do not exist; cite ids from the lists.")
        answer = decision.answer
        has_answer = answer not in (None, "", [])
        if state.answer_expected and not has_answer:
            raise DecisionError("missing_answer", "the goal asks for a value: finish with answer=<exact value> taken from a fact.")
        # A value must appear in an observed element or fact; a computed value (a sum, a count) must cite 2+ facts.
        # Windows: a count or a sum over two or more cited items (macOS and web keep the measured rule).
        counted = state.desktop_os == "windows" and is_number(answer) and sum(1 for i in cited if i in state.by_eid) >= 2
        if has_answer and not state.value_in_receipts(answer) and state.facts_cited(cited) < 2 and not counted:
            raise DecisionError("unsupported_answer", f"answer {fmt_value(answer)[:40]!r} does not appear in what was "
                                                      "observed; query for it, then answer exactly as shown and cite the fact id.")
        if not has_answer and not cited:
            raise DecisionError("no_evidence", "finish must cite evidence ids that show the goal is met (an element or "
                                               "fact whose state changed).")
        return
    if decision.op in ("ask", "stop"):
        return
    raise DecisionError("bad_op", f"op must be one of {', '.join(OPS)}.")


FILE_EXT = re.compile(r"\.([A-Za-z][A-Za-z0-9]{1,4})$")


def keep_extension(text: str, el: Element | None) -> str:
    """An inline rename of a file row that drops the extension keeps the old one ("Report" -> "Report.pdf"):
    Finder would otherwise ask whether to remove the extension, and the user rarely means that."""
    if el is None or not el.surface.startswith("ax-finder"):
        return text
    old, new = FILE_EXT.search(el.name or ""), FILE_EXT.search(text.strip())
    if old and not new and text.strip():
        return f"{text.strip()}.{old.group(1)}"
    return text


def _act_payload(decision: Decision, el: Element | None) -> dict[str, Any]:
    action = decision.action or "click"
    op = ACTION_TO_OP.get(action, action)
    out: dict[str, Any] = {"op": op}
    if el is not None:
        out["ref"] = el.ref
    text = decision.text
    if action == "type" and el is None:
        out["text"] = text or ""  # ref-less: types into the focused control
    elif action == "type":
        out.update(text=text or "", replace=True)
    elif action == "append":
        out.update(text=text or "", replace=False)
    elif action == "type_submit":
        out.update(text=keep_extension(text or "", el), replace=True, submit=True)
    elif action == "select_option":
        out["values"] = [text or ""]
    elif action == "set_checked":
        out["checked"] = norm(text) not in FALSE_WORDS
    elif action == "expand":
        out["expanded"] = norm(text) not in FALSE_WORDS
    elif action == "adjust":
        try:
            amount = int(float(text or 1))
        except ValueError:
            amount = 1
        out["amount"] = amount or 1
    elif action == "key":
        out["chord"] = (text or "").strip()
    elif action == "rename":
        out["name"] = (text or "").strip()
    elif action == "new_folder":
        out["name"] = (text or "").strip()
    elif action in ("copy_to", "move_to") and el is not None:
        # Windows composite transfer: select the item, copy or cut, enter the named subfolder, paste.
        return {"op": "copy_files" if action == "copy_to" else "move_files", "names": [el.name],
                "destination": (text or "").strip().strip("\\/")}
    elif action == "menu":
        out["path"] = [p.strip() for p in re.split(r"\s*(?:>|→|/)\s*", text or "") if p.strip()]
    elif action == "scroll":
        direction = norm(text) if norm(text) in ("up", "down", "left", "right") else "down"
        out["direction"] = direction
    return out


def is_number(value: Any) -> bool:
    return bool(re.fullmatch(r"-?\d+(?:\.\d+)?", fmt_value(value).strip()))


def clean_query(text: str) -> str:
    """Small models sometimes spill JSON or a code fence into a string ("notes.txt}}```json {"): keep the text."""
    return re.split(r"\}\}|```|\\n\{", text, maxsplit=1)[0].strip().strip('"').strip()


def translate(decision: Decision, state: CompactState) -> Call:
    """A validated decision as exactly one MCP call (or a terminal ask/stop)."""
    if decision.op == "act":
        el = state.element_for(decision.target) if decision.target else None
        if el is not None and el.role == "document" and decision.action == "open":
            return Call(target=el, macro="open_doc", message=el.key[1])
        if el is not None and el.role == "document":  # rename the document's Finder row, found by file name
            name = el.key[1]
            text = (decision.text or "").strip()
            old, new = FILE_EXT.search(name), FILE_EXT.search(text)
            if old and not new and text:
                text = f"{text}.{old.group(1)}"
            return Call("act", {"action": {"op": "type", "ref": "", "text": text, "replace": True, "submit": True}},
                        target=el, macro="reveal", message=name)
        if decision.action == "append" and el is not None and el.ref and state.platform == "desktop":
            # a desktop type without replace inserts at the caret, which sits at the start of a just-opened document
            # (the VM trace: the total landed above the note's first line): put the caret at the end first
            return Call("act", {"actions": [{"op": "click", "ref": el.ref}, {"op": "key", "chord": "CMD+DOWN"},
                                            {"op": "type", "text": decision.text or "", "replace": False}]}, target=el)
        return Call("act", {"action": _act_payload(decision, el)}, target=el)
    if decision.op == "query":
        q = dict(decision.query or {})
        if q.get("collection"):
            args: dict[str, Any] = {"collection": str(q["collection"])}
            for key in ("where", "sort", "limit", "columns", "sql"):
                if q.get(key) not in (None, "", [], {}):
                    args[key] = q[key]
            if q.get("scope") == "traverse":  # "visible" is the server default: leave it out
                args["scope"] = "traverse"
            return Call("read_rows", args)
        return Call("find", {"text": clean_query(str(q.get("find") or decision.text or ""))})
    if decision.op == "inspect":
        text = (decision.text or "").strip()
        if re.match(r"(?i)https?://\S+$", text):
            # a page by URL: a desktop session's server also serves web pages, but routes a bare string by the
            # active surface (the VM trace: open "http://127.0.0.1:8765/billing/" -> unknown_surface)
            return Call("open", {"destination": text, "platform": "web"})
        if text:
            windows = getattr(state, "windows", {}) or {}
            title = next((t for t in windows if norm(t) == norm(text)), None) \
                or next((t for t in windows if norm(text) in norm(t)), None)
            if title is not None and not any(norm(a) == norm(text) for a in state.apps):
                return Call("open", {"destination": windows[title]})
            match = next((a for a in state.apps if norm(a) == norm(text)), None)
            if match is None and state.platform == "desktop":
                match = next((a for a in state.apps if norm(text) in norm(a)), None) or text
            if match:
                if state.platform == "desktop" and "::" not in match and not re.match(r"(?i)https?://", match):
                    # an app by name: a server that also serves web pages reads a bare string as a surface or URL
                    # (the VM trace: open "Safari" -> unknown_surface "no surfaces are open; call open first")
                    return Call("open", {"destination": {"app": match}})
                return Call("open", {"destination": match})
        el = state.element_for(decision.target) if decision.target else None
        if el is not None and el.ref:
            return Call("snapshot", {"root": el.ref})
        return Call("snapshot", {"surface": state.surface} if state.surface else {})
    if decision.op == "read":
        return Call(macro="read", message=(decision.text or "").strip())
    if decision.op == "finish":
        answer = decision.answer
        if answer not in (None, "", []):
            return Call("done", {"result": {"answered": answer}})
        return Call("done", {"result": {"completed": True}})
    if decision.op == "ask":
        return Call(terminal="ask", message=decision.text or decision.reason)
    return Call(terminal="stop", message=decision.text or decision.reason)
