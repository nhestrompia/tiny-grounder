"""Compact decisions: one JSON decision per model turn, validated before it becomes one MCP call.

    {"op": "act", "steps": [{"target": "e<N>"|null, "action": <legal action>, "text": str|null, "amount"?: int,
                             "find"?: str}, ... 1-16], "reason": str}
    {"op": "query", "query": {...}, "reason": ...}        {"op": "inspect", "target": ..., "text": ..., "reason": ...}
    {"op": "finish", "tag": "answered"|"completed"|"not_found"|"blocked", "answer": any, "evidence": [...], ...}
    {"op": "ask"|"stop"|"read", "text": ..., "reason": ...}

An act is the native call: 1-16 dependent steps on one surface, sent as one batch; the last step may be a read
(snapshot, find, screenshot, ocr). ``decision_schema`` builds the JSON schema handed to llama-server's
``response_format`` (it becomes a grammar), with the current element ids as an enum. ``validate`` rejects a decision
without dispatching it; ``translate`` turns a valid decision into exactly one MCP call (plus the read that ends it,
when the server cannot run that read inside the batch) or a terminal ask/stop.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .state import (GLOBAL_ACTIONS, READ_ACTIONS, REF_TYPE_ACTIONS, TARGET_ACTIONS, CompactState, Element, fmt_value, goal_core, short,
                    norm, server_op)

OPS = ("act", "query", "inspect", "read", "ask", "finish", "stop")
TAGS = ("answered", "completed", "not_found", "blocked")
MAX_STEPS = 16
WHERE_OP = re.compile(r"(=|<|>|\b(contains|like|in|is|between)\b)", re.I)
# A blocked reason that names a choice between candidates ("two budget files", "which one"): a count word, then a
# candidate noun, so "two-factor sign-in" or "both fields are locked" stay blocked.
CANDIDATES = (r"files?|items?|matches|entries|rows|records|options|candidates|products|orders|documents|folders|notes|"
              r"people|persons|contacts|accounts|customers|staff|members|tickets|users|windows|events|reminders")
AMBIGUOUS = re.compile(r"\bwhich one\b|\b(?:two|three|several|multiple|both|more than one)\s+(?:[\w-]+\s+){0,2}?"
                       r"(?:" + CANDIDATES + r")\b", re.I)
QUERY_KEYS = ("find", "collection", "where", "sort", "limit", "scope", "columns", "sql", "measure", "linked")
FALSE_WORDS = {"false", "off", "no", "0", "uncheck", "unchecked", "unset", "clear"}
EXTRA_GLOBALS = ("type", "type_submit", "new_folder", "wait", "click_at")
MEASURES = {"count": "count_rows", "rows": "count_rows", "count_rows": "count_rows", "sum": "sum", "total": "sum",
            "avg": "avg", "average": "avg", "mean": "avg", "min": "min", "max": "max", "distinct": "count_distinct",
            "count_distinct": "count_distinct"}


@dataclass(frozen=True)
class Step:
    target: str | None = None
    action: str | None = None
    text: str | None = None
    amount: int | None = None
    find: str | None = None

    def summary(self) -> str:
        bits = [b for b in (self.target, self.action) if b]
        if self.find:
            bits.append(json.dumps(self.find[:30], ensure_ascii=False) + " ->")
        if self.text is not None and (self.text or self.action in REF_TYPE_ACTIONS):
            bits.append(json.dumps(self.text[:40], ensure_ascii=False))
        if self.amount and self.amount > 1:
            bits.append(f"x{self.amount}")
        return " ".join(bits)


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
    steps: tuple[Step, ...] = ()
    tag: str | None = None
    amount: int | None = None
    find: str | None = None

    @property
    def plan(self) -> tuple[Step, ...]:
        """The act's steps; a single-step decision written with top-level target/action/text is one step."""
        if self.steps:
            return self.steps
        return (Step(self.target, self.action, self.text, self.amount, self.find),)

    def summary(self) -> str:
        bits = [self.op]
        if self.op == "act":
            bits.append(" > ".join(s.summary() for s in self.plan))
            return " ".join(bits)
        if self.target:
            bits.append(self.target)
        if self.action:
            bits.append(self.action)
        if self.text:
            bits.append(json.dumps(self.text[:40], ensure_ascii=False))
        if self.query:
            bits.append(json.dumps(self.query, ensure_ascii=False, separators=(",", ":"))[:200])  # the whole filter: a cut one reads as missing
        if self.op == "finish":
            if self.tag:
                bits.append(self.tag)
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
    # document named by ``message`` is opened in its app and its window brought to the front; "nested_copy": copy or
    # move into a nested folder (copy, walk into each folder, paste), see ``nested``
    after: tuple[str, dict[str, Any]] | None = None  # the read that ends the act, sent right after it
    targets: tuple[Element | None, ...] = ()  # every step's target, in step order
    nested: dict[str, Any] = field(default_factory=dict)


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
    step = {
        "type": "object",
        "properties": {"target": target, "action": {"enum": acts}, "text": text,
                       "amount": {"anyOf": [{"type": "integer", "minimum": 1, "maximum": 100}, {"type": "null"}]},
                       "find": {"anyOf": [{"type": "string", "maxLength": 200}, {"type": "null"}]}},
        # amount (a key repeat) and find (replace_text's old text) are optional: most steps never need them
        "required": ["target", "action", "text"],
        "additionalProperties": False,
    }
    # No SQL or free-form keys: given those, E2B spent 400 tokens on an invented SQL clause.
    query = {
        "type": "object",
        "properties": {
            "find": {"type": "string", "maxLength": 80},
            "collection": {"type": "string", "maxLength": 60},
            "scope": {"enum": ["visible", "traverse"]},
            "where": {"type": "string", "maxLength": 120},
            "measure": {"type": "string", "maxLength": 60},
            "linked": {"type": "string", "maxLength": 60},
            "sort": {"type": "string", "maxLength": 40},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        "additionalProperties": False,
    }
    answer = {"anyOf": [{"type": "string", "maxLength": 300}, {"type": "number"}, {"type": "boolean"}, {"type": "null"},
                        {"type": "array", "items": {"type": "string", "maxLength": 120}, "maxItems": 20}]}
    evidence = {"type": "array", "items": ev_item, "maxItems": 3}
    fields = {
        "act": {"steps": {"type": "array", "items": step, "minItems": 1, "maxItems": MAX_STEPS}},
        "query": {"query": query},
        "inspect": {"target": target, "text": text},
        "read": {"text": text},
        "ask": {"text": {"type": "string", "maxLength": 300}},
        "finish": {"tag": {"enum": list(TAGS)}, "answer": answer, "evidence": evidence},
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


def _opt_str(obj: dict[str, Any], key: str) -> str | None:
    v = obj.get(key)
    if v is None:
        return None
    if v == "":
        return "" if key == "text" else None  # an empty type clears a field
    return v if isinstance(v, str) else json.dumps(v) if isinstance(v, (dict, list)) else str(v)


def _amount(obj: dict[str, Any]) -> int | None:
    v = obj.get("amount")
    if isinstance(v, bool) or v in (None, ""):
        return None
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n


def _step(obj: dict[str, Any]) -> Step:
    target = _opt_str(obj, "target")
    text = _opt_str(obj, "text")
    action = _opt_str(obj, "action")
    if text == "" and action not in REF_TYPE_ACTIONS:
        text = None
    find = _opt_str(obj, "find")
    if action == "find" and not text and find:
        text, find = find, None  # a find read written with its words under "find"
    return Step(target.strip() if target else None, action, text, _amount(obj), find)


def parse_decision(text: str) -> Decision:
    obj = _json_object(text)
    op = obj.get("op")
    if op not in OPS:
        raise DecisionError("bad_op", f"op must be one of {', '.join(OPS)}.")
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
    steps: tuple[Step, ...] = ()
    raw_steps = obj.get("steps")
    if op == "act" and raw_steps not in (None, []):
        if isinstance(raw_steps, dict):
            raw_steps = [raw_steps]
        if not isinstance(raw_steps, list) or not all(isinstance(s, dict) for s in raw_steps):
            raise DecisionError("bad_steps", "steps must be a list of {target, action, text} objects.")
        if len(raw_steps) > MAX_STEPS:
            raise DecisionError("too_many_steps", f"an act takes at most {MAX_STEPS} steps; split it.")
        steps = tuple(_step(s) for s in raw_steps)
    first = steps[0] if steps else _step(obj)
    tag = obj.get("tag") if obj.get("tag") in TAGS else None
    return Decision(op=op, target=first.target, action=first.action, text=first.text if op == "act" else _opt_str(obj, "text") or None,
                    query=query or None, answer=obj.get("answer"), evidence=tuple(str(e) for e in evidence),
                    reason=reason, raw=text, steps=steps, tag=tag, amount=first.amount, find=first.find)


def _alternatives(state: CompactState, limit: int = 8) -> str:
    acts = [f"{el.eid}:{'/'.join(state.actions_for(el)[:3])}" for el in state.visible
            if not el.is_fact and state.actions_for(el)][:limit]
    return ", ".join(acts)


def _validate_step(step: Step, state: CompactState, visible: dict[str, Element], where: str, last: bool) -> None:
    action = step.action
    if action in READ_ACTIONS:
        if action not in state.read_actions():
            raise DecisionError("unavailable", f"{where}{action} is not available here; legal reads: "
                                               f"{', '.join(state.read_actions()) or 'none'}.")
        if not last:
            raise DecisionError("read_not_last", f"{where}a read ({action}) can only be the last step of an act.")
        if action == "find" and not (step.text or "").strip():
            raise DecisionError("missing_text", f"{where}find needs text (the words to look for).")
        if step.target is not None and step.target not in visible:
            raise DecisionError("unknown_target", f"{where}target {step.target} is not in the current list.")
        return
    if step.target is None:
        glob = state.global_actions()
        if action not in glob:
            raise DecisionError("no_target", f"{where}{action or 'null'} needs a target id from the list; without a target "
                                             f"only {', '.join(glob) or 'no actions'} are legal. Try: {_alternatives(state)}")
        if action in ("key", "menu", "new_folder") and not step.text:
            raise DecisionError("missing_text", f"{where}action {action} needs text (a chord like CMD+S, or a menu path "
                                                "like File > Save).")
        if action in ("type", "type_submit") and step.text is None:
            raise DecisionError("missing_text", f"{where}action {action} needs text to type.")
        if action == "click_at":
            if parse_point(step.text) is None:
                raise DecisionError("bad_point", f"{where}click_at needs text \"x,y\" taken from a screenshot or an OCR line.")
            if not state.coordinates:
                raise DecisionError("no_coordinates", f"{where}click_at needs fresh coordinates: take a screenshot or ocr "
                                                      "of the window first (it may end the act before this one).")
        if action == "wait" and not step.text and not step.amount:
            raise DecisionError("missing_text", f"{where}wait needs text: seconds (\"1\") or a label to wait for.")
        return
    el = visible.get(step.target)
    if el is None:
        known = state.element_for(step.target)
        why = "is not in the current list" if known is None else "is no longer shown (stale or off-screen)"
        raise DecisionError("unknown_target", f"{where}target {step.target} {why}. Legal targets: {_alternatives(state)}")
    legal = state.legal(el)
    if not legal:
        raise DecisionError("read_only", f"{where}{el.eid} is read-only evidence; cite it in finish.evidence. "
                                         f"Actable: {_alternatives(state)}")
    if action not in legal:
        raise DecisionError("illegal_action", f"{where}{action or 'null'} is not legal for {el.eid} ({el.role}); "
                                              f"legal: {', '.join(legal)}.")
    # An empty string is a real value for type/replace (it clears a field); a rename or transfer needs a name.
    if (action in (*REF_TYPE_ACTIONS, "select_option") and step.text is None) or \
            (action in ("rename", "copy_to", "move_to") and not step.text):
        raise DecisionError("missing_text", f"{where}action {action} on {el.eid} needs text.")
    lines = getattr(state, "document_line_counts", {}).get(el.ref or "", 0)
    if action in ("replace", "replace_submit") and lines >= 2 and str(step.text or "").count("\n") + 1 < lines \
            and not WHOLE_TEXT.search(goal_core(state.goal)):
        # npp-replace typed "juniper" over the whole 6-line batches.txt, saved it and reported success
        how = "replace_text (find = the exact old text, text = the new)" if "replace_text" in legal else \
            "the app's Replace dialog (type only into its fields)"
        raise DecisionError("overwrites_document", f"{where}{el.eid} is the open document ({lines} lines): {action} "
                                                   f"would overwrite the whole file with {short(step.text, 40)!r}. "
                                                   f"To change words in it use {how}.")
    written = write_target(state.goal)
    shown = re.search(r"([\w.-]+\.[A-Za-z]{2,4})\s+-\s+\w", getattr(state, "title", "") or "")
    if written and shown and action in (*REF_TYPE_ACTIONS, "replace_text") and norm(shown.group(1)) != norm(written) \
            and getattr(state, "desktop_os", "") == "windows" \
            and (el.role == "document" or re.search(r"editor|document|text area", el.name or "", re.I)):
        # crew-roster wrote the roster into harbor-station.txt, the tab it had just read, and reported success
        raise DecisionError("wrong_document", f"{where}the open document is {shown.group(1)}, but the goal writes into "
                                              f"{written}: switch to the {written} tab or window first, then write.")
    if action == "replace_text" and not (step.find and step.text is not None):
        raise DecisionError("missing_text", f"{where}replace_text needs find (the exact text now in {el.eid}) and text "
                                            "(what replaces it).")
    if action == "rename" and step.text and norm(el.name) == norm(step.text):
        raise DecisionError("already_named", f"{where}{el.eid} is already named {step.text!r}: the rename is done. "
                                             "Finish (tag completed), citing it as evidence.")
    if action in ("type", "replace", "append") and step.text and el.value and state.already_typed(el, action, step.text):
        raise DecisionError("already_typed",
                            f"{where}{el.eid} already holds that text; do not type it again. Commit it (key ENTER), "
                            f"save, or finish with tag completed. Try: {_alternatives(state)}")
    if state.no_change_on(el.key, action):
        others = [a for a in legal if a != action]
        raise DecisionError("repeat_no_change",
                            f"{where}{action} on {el.eid} already had no effect in this state; do something else"
                            f" (other actions: {', '.join(others) or 'none'}; or inspect, query, finish). "
                            f"Try: {_alternatives(state)}")


# the goal asks to replace a document's whole text: a whole-field replace is then what it wants
WHOLE_TEXT = re.compile(r"\b(?:all|whole|entire|full)\s+(?:of\s+the\s+)?(?:text|contents?|document|file|note)\b|"
                        r"\bwith\s+only\b|\bnothing\s+else\b", re.I)


WRITE_TARGET = re.compile(r"\b(?:write|type|put|enter|add|append|paste)\b[^.]*?\b(?:into|in|to)\s+"
                          r"([\w-]+\.(?:txt|md|csv|log|ini|json|cfg|conf|py|js|html?|xml|yaml|yml|toml))\b", re.I)


def write_target(goal: str) -> str:
    """The one file the goal writes into ("write them into roster.txt"), or ""."""
    found = {m.group(1).casefold() for m in WRITE_TARGET.finditer(goal_core(goal))}
    return found.pop() if len(found) == 1 else ""


def validate(decision: Decision, state: CompactState, last_dispatched: tuple | None = None) -> None:
    """Raise DecisionError for a decision that must not be dispatched. ``state.visible`` is the current map."""
    visible = {el.eid: el for el in state.visible}
    if decision.op == "act":
        plan = decision.plan
        if len(plan) > MAX_STEPS:
            raise DecisionError("too_many_steps", f"an act takes at most {MAX_STEPS} steps; split it.")
        surfaces: set[str] = set()
        for i, step in enumerate(plan):
            where = f"step {i + 1}: " if len(plan) > 1 else ""
            _validate_step(step, state, visible, where, i == len(plan) - 1)
            el = visible.get(step.target) if step.target else None
            if el is not None and el.surface:
                surfaces.add(el.surface)
            if el is not None and el.role == "document" and len(plan) > 1:
                raise DecisionError("document_alone", "an act on a document id must be the only step.")
            if step.action in ("copy_to", "move_to") and len(plan) > 1:
                raise DecisionError("transfer_alone", f"{step.action} must be the only step of its act.")
        if len(surfaces) > 1:
            raise DecisionError("mixed_surfaces", "one act cannot mix windows: split it into one act per window.")
        return
    if decision.op == "query":
        q = decision.query or {}
        if not (q.get("find") or q.get("collection") or (decision.text and not q)):
            cols = ", ".join(state.collections) or "none"
            raise DecisionError("bad_query", f"query needs {{find: <text>}} or {{collection: <handle>}}; collections: {cols}.")
        if q.get("measure") and parse_measure(str(q["measure"])) is None:
            raise DecisionError("bad_measure", "measure is \"count\", or \"sum <column>\" / \"avg <column>\" / "
                                               "\"min <column>\" / \"max <column>\".")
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
        tag = finish_tag(decision)
        if tag == "not_found" and state.platform == "web" and not state.search_warned:
            # "not found" after searching only the page an earlier turn left open: the goal's own page lists the items
            pages = [u.rstrip(".,)") for u in re.findall(r"https?://\S+", state.goal)]
            missed = [u for u in pages if u.split("#")[0] not in state.searched_urls
                      and u.split("#")[0] != (state.url or "").split("#")[0]]
            if missed:
                state.search_warned = True
                raise DecisionError("not_searched", f"you searched only {state.url or 'this page'}; the goal's page "
                                                    f"{missed[0]} may list it: inspect it (text = the url) and query "
                                                    "there before finishing not_found.")
        if tag in ("not_found", "blocked"):
            # an abstention claims no success: it needs only its reason
            if not has_answer and not decision.reason:
                raise DecisionError("missing_reason", f"finish with tag {tag} needs answer = the reason.")
            return
        if tag == "completed":
            if getattr(state, "uncommitted", "") and not state.commit_warned:
                state.commit_warned = True  # said once: a field that commits itself may then finish
                raise DecisionError("uncommitted", f"{state.uncommitted} was typed into but not committed: press Return "
                                                   "(type_submit / replace_submit, or key ENTER) or its commit control, "
                                                   "and do every other part of the goal, before finishing.")
            if state.acted_ok or cited:
                return
            raise DecisionError("no_evidence", "nothing you did has taken effect yet: act first, or cite evidence ids that "
                                               "show the goal is met (an element or fact whose state changed).")
        if state.answer_expected and not has_answer:
            raise DecisionError("missing_answer", "the goal asks for a value: finish with answer=<exact value> taken from a "
                                                  "fact (or tag not_found / blocked when it does not exist).")
        # A value must appear in an observed element or fact; a computed value (a sum, a count) must cite 2+ facts.
        # Windows: a count or a sum over two or more cited items (macOS and web keep the measured rule).
        counted = state.desktop_os == "windows" and is_number(answer) and sum(1 for i in cited if i in state.by_eid) >= 2
        if has_answer and not state.value_in_receipts(answer) and state.facts_cited(cited) < 2 and not counted:
            hint = " For an action goal finish with tag completed." if not state.answer_expected else ""
            raise DecisionError("unsupported_answer", f"answer {fmt_value(answer)[:40]!r} does not appear in what was "
                                                      "observed; query for it, then answer exactly as shown and cite the "
                                                      f"fact id.{hint}")
        if not has_answer and not cited and not state.acted_ok:
            raise DecisionError("no_evidence", "finish must cite evidence ids that show the goal is met (an element or "
                                               "fact whose state changed).")
        return
    if decision.op in ("ask", "stop"):
        return
    raise DecisionError("bad_op", f"op must be one of {', '.join(OPS)}.")


def finish_tag(decision: Decision) -> str:
    if decision.tag in TAGS:
        if decision.tag == "answered" and decision.answer in (None, "", []):
            return "completed"
        return decision.tag
    return "answered" if decision.answer not in (None, "", []) else "completed"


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


def parse_point(text: str | None) -> tuple[float, float] | None:
    m = re.fullmatch(r"\s*@?\s*\(?\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*\)?\s*", text or "")
    return (float(m.group(1)), float(m.group(2))) if m else None


def parse_measure(text: str) -> dict[str, Any] | str | None:
    """"count" -> "count_rows"; "sum Amount" / "sum:Amount" / "sum(Amount)" -> {"measure": "sum", "column": "Amount"}."""
    m = re.fullmatch(r"\s*([A-Za-z_]+)\s*(?:[:(]\s*|\s+)?([^)]*?)\)?\s*", text or "")
    if not m:
        return None
    op = MEASURES.get(m.group(1).casefold())
    column = m.group(2).strip()
    if op is None:
        return None
    if op == "count_rows":
        return "count_rows"
    return {"measure": op, "column": column} if column else None


def menu_path(text: str | None) -> list[str]:
    return [p.strip() for p in re.split(r"\s*(?:>|→|/)\s*", text or "") if p.strip()]


def _int(text: str | None, default: int = 1) -> int:
    try:
        return int(float(text or default))
    except ValueError:
        return default


def step_payload(step: Step, el: Element | None, state: CompactState) -> dict[str, Any]:
    """One step as the server's act op."""
    action = step.action or "click"
    windows = state.desktop_os == "windows"
    op = server_op(action, state.desktop_os)
    out: dict[str, Any] = {"op": op}
    if el is not None:
        out["ref"] = el.ref
    text = step.text
    if action in ("type", "type_submit"):
        out["text"] = text or ""
        if el is not None:
            # never an implicit overwrite: type inserts at the caret; an empty type clears the field
            out["replace"] = text == ""
        if action == "type_submit":
            out["submit"] = True
    elif action in ("replace", "replace_submit"):
        out.update(text=text or "", replace=True)
        if action == "replace_submit":
            out["submit"] = True
    elif action == "append":
        out.update(text=text or "", replace=False)
    elif action == "rename":
        if windows:
            out = {"op": "rename", "ref": el.ref if el is not None else "", "name": (text or "").strip()}
        else:
            out.update(text=keep_extension(text or "", el), replace=True, submit=True)
    elif action == "replace_text":
        out.update(find=step.find or "", text=text or "")
    elif action == "select_option":
        out["values"] = [text or ""]
    elif action == "set_checked":
        out["checked"] = norm(text) not in FALSE_WORDS
    elif action == "expand":
        out["expanded"] = norm(text) not in FALSE_WORDS
    elif action == "adjust":
        amount = step.amount or _int(text)
        out["amount"] = amount or 1
    elif action == "key":
        out["chord"] = (text or "").strip()
        if step.amount and step.amount > 1:
            out["amount"] = min(int(step.amount), 100)
    elif action == "new_folder":
        out["name"] = (text or "").strip()
    elif action in ("copy_to", "move_to") and el is not None:
        # Windows composite transfer: select the item, copy or cut, enter the named subfolder, paste.
        return {"op": "copy_files" if action == "copy_to" else "move_files", "names": [el.name],
                "destination": (text or "").strip().strip("\\/")}
    elif action in ("menu", "context_menu"):
        path = menu_path(text)
        if path or action == "menu":
            out["path"] = path
    elif action == "scroll":
        direction = norm(text) if norm(text) in ("up", "down", "left", "right") else "down"
        out["direction"] = direction
    elif action == "click_at":
        x, y = parse_point(text) or (0.0, 0.0)
        out = {"op": "click_at", "x": x, "y": y}
    elif action == "wait":
        seconds = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*s?\s*", text or "")
        if seconds or step.amount:
            out = {"op": "wait", "ms": int(min(float(seconds.group(1)) if seconds else float(step.amount), 5.0) * 1000)}
        else:
            out = {"op": "wait", "text": (text or "").strip()}
    return out


def is_number(value: Any) -> bool:
    return bool(re.fullmatch(r"-?\d+(?:\.\d+)?", fmt_value(value).strip()))


def clean_query(text: str) -> str:
    """Small models sometimes spill JSON or a code fence into a string ("notes.txt}}```json {"): keep the text."""
    return re.split(r"\}\}|```|\\n\{", text, maxsplit=1)[0].strip().strip('"').strip()


def read_call(step: Step, el: Element | None, state: CompactState) -> tuple[str, dict[str, Any]]:
    """A read step as its own tool call."""
    action = step.action
    if action == "find":
        return "find", {"text": clean_query(step.text or "")}
    args: dict[str, Any] = {}
    if el is not None and el.ref:
        args["root" if action == "snapshot" else "ref"] = el.ref
    elif state.surface:
        args["surface"] = state.surface
    return str(action), args


def read_step(step: Step, el: Element | None) -> dict[str, Any]:
    """A read step inside the act batch (Windows takes snapshot/find/screenshot/ocr as act steps)."""
    out: dict[str, Any] = {"op": step.action}
    if step.action == "find":
        out["text"] = clean_query(step.text or "")
    elif el is not None and el.ref:
        out["ref"] = el.ref
    return out


def is_nested(destination: str) -> bool:
    return len([p for p in re.split(r"[\\/]+", destination.strip()) if p]) > 1


def translate(decision: Decision, state: CompactState) -> Call:
    """A validated decision as exactly one MCP call (or a terminal ask/stop)."""
    if decision.op == "act":
        plan = decision.plan
        els = tuple(state.element_for(s.target) if s.target else None for s in plan)
        el, first = els[0], plan[0]
        if len(plan) == 1 and el is not None and first.action == "open" and el.flags.get("destination"):
            return Call("open", {"destination": el.flags["destination"]}, target=el, targets=els)
        if len(plan) == 1 and el is not None and el.role == "document" and first.action == "open":
            return Call(target=el, macro="open_doc", message=el.key[1], targets=els)
        if len(plan) == 1 and el is not None and el.role == "document":  # rename the document's Finder row by name
            name = el.key[1]
            text = (first.text or "").strip()
            old, new = FILE_EXT.search(name), FILE_EXT.search(text)
            if old and not new and text:
                text = f"{text}.{old.group(1)}"
            return Call("act", {"action": {"op": "type", "ref": "", "text": text, "replace": True, "submit": True}},
                        target=el, macro="reveal", message=name, targets=els)
        if len(plan) == 1 and first.action in READ_ACTIONS:
            tool, args = read_call(first, el, state)
            return Call(tool, args, target=el, targets=els)
        if (len(plan) == 1 and first.action in ("copy_to", "move_to") and el is not None
                and is_nested(first.text or "")):
            # the server's copy/move takes one subfolder level: copy or cut, walk into each folder, then paste
            parts = [p for p in re.split(r"[\\/]+", (first.text or "").strip()) if p]
            chord = "CTRL+X" if first.action == "move_to" else "CTRL+C"
            pick = {"op": "click", "ref": el.ref} if el.ref else {"op": "select_files", "names": [el.name]}
            return Call("act", {"actions": [pick, {"op": "key", "chord": chord}]}, target=el,
                        targets=els, macro="nested_copy",
                        nested={"name": el.name, "folders": parts, "move": first.action == "move_to"})
        steps: list[dict[str, Any]] = []
        after: tuple[str, dict[str, Any]] | None = None
        for i, (step, target) in enumerate(zip(plan, els)):
            if step.action in READ_ACTIONS:
                if state.desktop_os == "windows" and step.action in state.server_ops:
                    steps.append(read_step(step, target))
                else:
                    after = read_call(step, target, state)
                continue
            if step.action == "append" and target is not None and target.ref and state.platform == "desktop":
                # a desktop type without replace inserts at the caret, which sits at the start of a just-opened document
                # (the VM trace: the total landed above the note's first line): put the caret at the end first
                end = "CTRL+END" if state.desktop_os == "windows" else "CMD+DOWN"
                steps += [{"op": "click", "ref": target.ref}, {"op": "key", "chord": end},
                          {"op": "type", "text": step.text or "", "replace": False}]
                continue
            steps.append(step_payload(step, target, state))
            if step.action == "read_text" and i > 0 and plan[i - 1].action == "click":
                steps[-1].pop("ref", None)  # after a tab click the active editor is read, not the old editor ref
        args = {"action": steps[0]} if len(steps) == 1 else {"actions": steps}
        return Call("act", args, target=el, after=after, targets=els)
    if decision.op == "query":
        q = dict(decision.query or {})
        if q.get("collection"):
            args: dict[str, Any] = {"collection": str(q["collection"])}
            for key in ("where", "sort", "limit", "columns", "sql"):
                if q.get(key) not in (None, "", [], {}):
                    args[key] = q[key]
            where = args.get("where")
            if isinstance(where, str) and not WHERE_OP.search(where):
                # a bare word is no filter the server reads ("unsupported plain-text where"): match it in the
                # collection's first field, or search for it when the fields are unknown
                fields = (state.collections.get(str(q["collection"])) or {}).get("fields") or []
                if not fields:
                    return Call("find", {"text": clean_query(where)})
                args["where"] = [{"column": str(fields[0]), "op": "contains", "value": where.strip().strip("'\"")}]
            if q.get("measure"):
                measure = parse_measure(str(q["measure"]))
                if measure is not None:
                    args["measures"] = [measure]
            if q.get("linked") and state.platform == "web":  # also check each row's linked page for that text
                args["linked"] = str(q["linked"])
            if q.get("scope") == "traverse":  # "visible" is the server default: leave it out
                args["scope"] = "traverse"
            return Call("read_rows", args)
        args = {"text": clean_query(str(q.get("find") or decision.text or ""))}
        if isinstance(q.get("limit"), int) and q["limit"] > 0:
            args["k"] = min(int(q["limit"]), 50)
        return Call("find", args)
    if decision.op == "inspect":
        text = (decision.text or "").strip()
        if re.match(r"(?i)https?://\S+$", text):
            # a page by URL: a desktop session's server also serves web pages, but routes a bare string by the
            # active surface (the VM trace: open "http://127.0.0.1:8765/billing/" -> unknown_surface)
            return Call("open", {"destination": text, "platform": "web"})
        if norm(text) in ("more", "all", "full"):
            args = {"budget": 2000}
            if state.surface:
                args["surface"] = state.surface
            return Call("snapshot", args)
        if text:
            windows = getattr(state, "windows", {}) or {}
            # the state shows long titles cut with "…": a copied cut title matches the window it starts
            want = norm(text).rstrip("….").strip().lstrip("*")
            title = next((t for t in windows if norm(t).lstrip("*") == want), None) \
                or next((t for t in windows if want and norm(t).lstrip("*").startswith(want)), None) \
                or next((t for t in windows if want and want in norm(t)), None)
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
        tag = finish_tag(decision)
        if tag == "answered":
            return Call("done", {"result": {"answered": answer}})
        if tag in ("not_found", "blocked"):
            reason = fmt_value(answer) if answer not in (None, "", []) else decision.reason
            if tag == "blocked" and reason and "?" not in reason and AMBIGUOUS.search(reason):
                # "two files match" is a choice for the user: blocked with a question is the ask ending
                return Call(terminal="ask", message=f"{reason.rstrip('. ')}. Which one do you mean?")
            return Call("done", {"result": {tag: reason or tag.replace("_", " ")}})
        return Call("done", {"result": {"completed": True}})
    if decision.op == "ask":
        return Call(terminal="ask", message=decision.text or decision.reason)
    return Call(terminal="stop", message=decision.text or decision.reason)
