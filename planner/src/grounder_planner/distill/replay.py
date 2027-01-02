"""Replay a recorded direct-MCP trajectory through the real compact planner to get compact training examples.

A direct trace is an agent (Claude Haiku) calling tiny-grounder's MCP tools itself. To turn it into compact decisions
we run the unchanged :class:`~grounder_planner.compact.CompactSession` against the recording:

* :class:`ReplayClient` answers each MCP call with the recorded receipt, never with anything new. A call the session
  makes that is not the next recorded call (an automatic observation the agent did not make) is not answered: the
  session skips it, so no observation is invented.
* :class:`ReplayProvider` plays the model. For each state it maps the next recorded model-initiated call to the
  compact decision that would produce it (an MCP ``act`` on ref R becomes ``act`` on the element id that holds R in
  the current state, and so on). The session then validates and translates that decision exactly as at inference;
  the replay accepts it only if the translated call matches the recorded one.

Read-only calls the compact arm cannot express (screenshot, OCR, context, a read_rows with SQL) are skipped: their
receipts are not folded into the state, so later decisions can only rely on what the state shows (a finish whose
answer is not in the state is rejected by the planner's own validator). The first call that changes the world and
cannot be expressed (a multi-step batch, a coordinate click) ends the replay: everything after it would be built on a
state the compact arm could not have reached. Steps whose dispatched call failed are not kept as examples (the
decision was wrong); the recovery decision after them is.
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Any

from ..client import Receipt, ToolInfo, parse_receipt
from ..compact import CompactSession
from ..providers.base import ProviderTurn, StepUsage
from ..session import Limits, Trace
from ..state import ACTION_TO_OP, CompactState, fmt_value, norm

READ_ONLY_SKIPPABLE = {"screenshot", "ocr", "context", "run"}
# reverse of decisions._act_payload for the ops whose compact action has the same name
SAME_NAME_OPS = {"click", "select", "context_menu", "focus", "hover", "read_text"}


@dataclass
class RecCall:
    tool: str
    args: dict[str, Any]
    text: str
    is_error: bool = False
    reason: str = ""  # the agent's own words just before the call (its narration), if any


@dataclass
class Example:
    system: str
    user: str
    decision: dict[str, Any]
    step: int
    op: str
    after_error: bool = False
    auto_snapshot_missing: bool = False


class Diverged(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class RaisingTrace(Trace):
    """The session's trace: a rejected decision ends the replay (the recorded call has no valid compact form)."""

    def __init__(self) -> None:
        super().__init__(None)

    def write(self, event: str, **payload: Any) -> None:
        if event == "rejected":
            raise Diverged(f"rejected:{payload.get('code')}")


@dataclass
class ReplayStats:
    recorded_calls: int = 0
    model_calls: int = 0
    mapped: int = 0
    kept: int = 0
    skipped_reads: int = 0
    failed_dispatch: int = 0
    stopped_at: str = ""  # why the replay ended early ("" = reached the end)
    stopped_index: int = -1
    unconsumed: int = 0
    drop_reasons: dict[str, int] = field(default_factory=dict)

    def drop(self, reason: str, n: int = 1) -> None:
        self.drop_reasons[reason] = self.drop_reasons.get(reason, 0) + n


def single_action(args: dict[str, Any]) -> dict[str, Any] | None:
    """The one act step of an act call ({"action": ...} or a one-step {"actions": [...]}); None for a batch."""
    if isinstance(args.get("action"), dict) and "actions" not in args:
        return args["action"]
    acts = args.get("actions")
    if isinstance(acts, list) and len(acts) == 1 and isinstance(acts[0], dict) and "action" not in args:
        return acts[0]
    return None


class ReplayClient:
    """Serves recorded receipts in order. ``cursor`` is the next recorded call."""

    def __init__(self, calls: list[RecCall], tools: dict[str, ToolInfo], instructions: str) -> None:
        self.calls = calls
        self.tools = tools
        self.instructions = instructions
        self.cursor = 0
        self.server_info = {"name": "replay"}

    def peek(self) -> RecCall | None:
        return self.calls[self.cursor] if self.cursor < len(self.calls) else None

    def take(self) -> RecCall:
        call = self.calls[self.cursor]
        self.cursor += 1
        return call

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> Receipt:  # pragma: no cover - unused
        raise Diverged("direct_client_call")


def receipt_of(call: RecCall) -> Receipt:
    return parse_receipt(call.tool, call.text, call.is_error)


class ReplayProvider:
    """Plays the recorded agent: one compact decision per state, from the next model-initiated recorded call."""

    name = "replay"

    def __init__(self) -> None:
        self.session: ReplaySession | None = None
        self.pending: dict[str, Any] | None = None

    def describe(self) -> dict[str, Any]:
        return {"provider": "replay"}

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], **kwargs: Any) -> Turn:
        assert self.session is not None
        decision = self.session.next_decision(messages)
        self.pending = decision
        return ProviderTurn(content=json.dumps(decision, ensure_ascii=False), usage=StepUsage())


def _reason(text: str, fallback: str) -> str:
    words = re.sub(r"\s+", " ", text or "").strip().split(" ")
    words = [w for w in words if w]
    return " ".join(words[:20]) if words else fallback


class ReplaySession(CompactSession):
    """A CompactSession whose MCP calls are answered from a recording and whose model replays the recorded agent."""

    def __init__(self, client: ReplayClient, provider: ReplayProvider, goal: str, platform: str, desktop_os: str = "",
                 max_elements: int = 40, max_turns: int = 400) -> None:
        super().__init__(client, provider, goal, platform, Limits(max_turns=max_turns, max_wall_seconds=10 ** 9),
                         RaisingTrace(), include_instructions=True, max_elements=max_elements, desktop_os=desktop_os)
        provider.session = self
        self.rclient = client
        self.examples: list[Example] = []
        self.stats = ReplayStats(recorded_calls=len(client.calls))
        self._candidate: Example | None = None
        self._last_failed = False
        self._auto_missing_first = False
        self.diverged: Diverged | None = None

    # ---- the model side ----------------------------------------------------------------------------------
    def _skip_reads(self) -> None:
        """Skip recorded read-only calls the compact arm cannot express (their receipts are not observed)."""
        while True:
            nxt = self.rclient.peek()
            if nxt is None:
                return
            act_read = nxt.tool == "act" and (single_action(nxt.args) or {}).get("op") in ("snapshot", "screenshot", "ocr")
            if act_read or nxt.tool in READ_ONLY_SKIPPABLE or (nxt.tool == "read_rows" and self._unmappable_read(nxt.args)) \
                    or (nxt.tool == "find" and set(nxt.args) - {"text"}) \
                    or (nxt.tool == "snapshot" and nxt.args.get("surface") and self.cstate
                        and nxt.args.get("surface") != self.cstate.surface):
                self.rclient.take()
                self.stats.skipped_reads += 1
                self.stats.drop(f"skipped_read:{nxt.tool}")
                continue
            return

    @staticmethod
    def _unmappable_read(args: dict[str, Any]) -> bool:
        return bool(set(args) - {"collection", "scope", "sort", "limit"}) or not args.get("collection")

    def next_decision(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        self._skip_reads()
        nxt = self.rclient.peek()
        if nxt is None:
            raise Diverged("end_of_recording")
        self.stats.model_calls += 1
        decision = self.map_call(nxt)
        if decision is None:
            raise Diverged(f"unmappable:{self._describe(nxt)}")
        decision.setdefault("reason", _reason(nxt.reason, "next step toward the goal"))
        self._candidate = Example(system=messages[0]["content"], user=messages[1]["content"], decision=decision,
                                  step=self.cstate.step, op=decision["op"], after_error=self._last_failed,
                                  auto_snapshot_missing=self._auto_missing_first and self.cstate.step == 1)
        return decision

    @staticmethod
    def _describe(call: RecCall) -> str:
        if call.tool == "act":
            if single_action(call.args) is None:
                return "act_batch"
            return "act_" + str(single_action(call.args).get("op"))
        return call.tool

    def _eid_for_ref(self, ref: Any) -> str | None:
        state = self.cstate
        if not isinstance(ref, str) or not ref:
            return None
        el = state.elements.get(state.ref_key(ref))
        if el is None or el.eid not in {e.eid for e in state.visible}:
            return None
        return el.eid

    def map_call(self, call: RecCall) -> dict[str, Any] | None:
        state = self.cstate
        args = call.args or {}
        if call.tool == "snapshot":
            root = args.get("root")
            if root:
                eid = self._eid_for_ref(root)
                return {"op": "inspect", "target": eid, "text": None} if eid else None
            return {"op": "inspect", "target": None, "text": None}
        if call.tool == "open":
            dest = args.get("destination")
            if isinstance(dest, dict):
                dest = dest.get("app") or dest.get("url") or dest.get("target")
            if not isinstance(dest, str) or not dest:
                return None
            if dest in state.windows.values():
                title = next(t for t, s in state.windows.items() if s == dest)
                return {"op": "inspect", "target": None, "text": title}
            if re.match(r"(?i)https?://", dest) or self.platform == "desktop":
                return {"op": "inspect", "target": None, "text": dest}
            return None  # a web surface id or a relative path: the compact arm opens apps and URLs only
        if call.tool == "find":
            text = args.get("text")
            return {"op": "query", "query": {"find": str(text)}} if text else None
        if call.tool == "read_rows":
            q = {"collection": str(args["collection"])}
            for key in ("scope", "sort", "limit"):
                if args.get(key) not in (None, ""):
                    q[key] = args[key]
            if q.get("scope") not in (None, "visible", "traverse"):
                return None
            return {"op": "query", "query": q}
        if call.tool == "done":
            return self._map_done(args)
        if call.tool == "act":
            step = single_action(args)
            return self._map_act(step) if step is not None else None
        return None

    def _map_act(self, step: dict[str, Any]) -> dict[str, Any] | None:
        op = step.get("op") or step.get("type")
        ref = step.get("ref")
        eid = self._eid_for_ref(ref) if ref else None
        if ref and eid is None:
            return None
        text: Any = None
        if op in SAME_NAME_OPS:
            action = op
        elif op == "type":
            text = step.get("text", "")
            # the compact arm's type inserts at the caret; a recorded type replaced unless it said otherwise
            # (the server's default: web and uia with a ref replace, macOS ax does not)
            overwrite = _effective_replace(step, self.cstate)
            if step.get("submit"):
                action = "replace_submit" if overwrite else "type_submit"
            elif overwrite:
                action = "replace"
            elif step.get("replace") is False:
                action = "append"
            else:
                action = "type"
            if not ref:
                action = "type"
        elif op == "set_checked":
            action, text = "set_checked", "true" if step.get("checked", True) else "false"
        elif op == "select_option":
            values = step.get("values") or ([step["value"]] if step.get("value") else [])
            if len(values) != 1:
                return None
            action, text = "select_option", str(values[0])
        elif op == "expand":
            action, text = "expand", "true" if step.get("expanded", True) else "false"
        elif op == "adjust":
            action, text = "adjust", str(step.get("amount", 1))
        elif op == "key":
            if ref or not step.get("chord"):
                return None
            action, text = "key", str(step["chord"])
        elif op == "menu":
            path = step.get("path")
            if not isinstance(path, list) or not path or ref:
                return None
            action, text = "menu", " > ".join(map(str, path))
        elif op == "scroll":
            action, text = "scroll", str(step.get("direction") or "down")
        elif op == "back":
            action = "back"
        elif op == "rename":
            action, text = "rename", str(step.get("name") or "")
        elif op == "new_folder":
            action, text = "new_folder", str(step.get("name") or "")
        elif op in ("copy_files", "move_files"):
            names = step.get("names") or []
            if len(names) != 1:
                return None
            el = next((e for e in self.cstate.visible if not e.is_fact and e.name == names[0]), None)
            if el is None:
                return None
            eid = el.eid
            action, text = ("copy_to" if op == "copy_files" else "move_to"), str(step.get("destination") or "")
        else:
            return None
        return {"op": "act", "target": eid, "action": action, "text": text}

    def _map_done(self, args: dict[str, Any]) -> dict[str, Any] | None:
        result = args.get("result")
        if not isinstance(result, dict):
            return None
        if "answered" in result:
            answer = result["answered"]
            if isinstance(answer, str) and answer.startswith("{"):
                try:
                    answer = json.loads(answer)
                except json.JSONDecodeError:
                    pass
            if isinstance(answer, dict) and "retrieved_data" in answer:  # a WebArena answer envelope
                data = answer.get("retrieved_data")
                if not isinstance(data, list) or not data or not all(isinstance(x, (str, int, float)) for x in data):
                    return None
                answer = data[0] if len(data) == 1 else [str(x) for x in data]
            if isinstance(answer, (dict,)) or (isinstance(answer, list) and not all(isinstance(a, str) for a in answer)):
                return None
            return {"op": "finish", "tag": "answered", "answer": answer, "evidence": self._evidence_for(answer)}
        if result.get("completed") is True:
            return {"op": "finish", "tag": "completed", "answer": None, "evidence": self._evidence_for(None)}
        for key in ("blocked", "not_found", "ask", "question"):
            if key in result:
                msg = result[key] if isinstance(result[key], str) else json.dumps(result[key], ensure_ascii=False)
                if key in ("ask", "question") or (key == "blocked" and msg.strip().endswith("?")):
                    return {"op": "ask", "text": msg[:300]}
                if key in ("blocked", "not_found"):
                    # the compact arm's finish tags send exactly this done (decisions.translate)
                    return {"op": "finish", "tag": key, "answer": msg[:300], "evidence": []}
                return {"op": "stop", "text": msg[:300]}
        return None

    def _evidence_for(self, answer: Any) -> list[str]:
        """The element ids that show the answer (or, for an action goal, what changed). Labels, not observations:
        every id is taken from the current state."""
        state = self.cstate
        out: list[str] = []
        if answer not in (None, "", []):
            values = answer if isinstance(answer, list) else [answer]
            for v in values:
                needle = norm(fmt_value(v))
                if not needle:
                    continue
                hits = [el for el in state.visible if needle in norm(el.text()) or needle in norm(el.name)]
                hits.sort(key=lambda el: (not el.is_fact, -el.seen_step))
                for el in hits[:1]:
                    if el.eid not in out:
                        out.append(el.eid)
            return out[:3]
        visible = {el.key: el for el in state.visible}
        for eff in reversed(state.effects):
            if eff.status == "changed" and eff.target_key in visible and visible[eff.target_key].eid not in out:
                out.append(visible[eff.target_key].eid)
        if not out:
            for c in state.constraints:
                v = norm(c.value)
                el = next((e for e in state.visible if v and (v in norm(e.name) or v in norm(e.value))), None)
                if el is not None and el.eid not in out:
                    out.append(el.eid)
        return out[:3]

    # ---- the client side ---------------------------------------------------------------------------------
    async def _send(self, tool: str, args: dict[str, Any], result: Any, started: float, auto: str = "",
                    observe: bool = True) -> Receipt | None:
        if auto:
            nxt = self.rclient.peek()
            if nxt is not None and nxt.tool == tool and _same_call(tool, args, nxt.args, self.cstate):
                rec = self.rclient.take()
            else:
                if auto == "initial observation":
                    self._auto_missing_first = True
                return None  # the agent did not make this observation: do not invent it
        else:
            self._skip_reads()
            nxt = self.rclient.peek()
            if nxt is None or nxt.tool != tool or not _same_call(tool, args, nxt.args, self.cstate):
                raise Diverged(f"translated_mismatch:{tool}")
            rec = self.rclient.take()
            self.stats.mapped += 1
        receipt = receipt_of(rec)
        result.calls += 1
        if not receipt.ok:
            result.error_calls += 1
        if tool != "done" and observe:
            self.cstate.observe(receipt, tool)
        if not auto:
            ok = receipt.ok and (tool != "done" or receipt.done)
            if self._candidate is not None:
                if ok:
                    self.examples.append(self._candidate)
                    self.stats.kept += 1
                else:
                    self.stats.failed_dispatch += 1
                    self.stats.drop("dispatch_failed")
                self._candidate = None
            self._last_failed = not ok
        return receipt

    def terminal_example(self) -> None:
        """An ask/stop decision is not dispatched: keep it when the recording ends with the matching done."""
        if self._candidate is not None and self._candidate.op in ("ask", "stop"):
            nxt = self.rclient.peek()
            if nxt is not None and nxt.tool == "done":
                self.rclient.take()
                self.examples.append(self._candidate)
                self.stats.kept += 1
                self.stats.mapped += 1
            self._candidate = None


def _ref_key(state: CompactState, ref: Any) -> Any:
    return state.ref_key(ref) if isinstance(ref, str) and ref else None


def _same_step(a: dict[str, Any], b: dict[str, Any], state: CompactState) -> bool:
    """Two act steps are the same request: same op and target node and the same values (the compact arm always
    sends replace for type; a recorded type that left replace out is the same request)."""
    op_a, op_b = a.get("op") or a.get("type"), b.get("op") or b.get("type")
    if op_a != op_b:
        return False
    if _ref_key(state, a.get("ref")) != _ref_key(state, b.get("ref")):
        return False
    for key in ("text", "chord", "values", "checked", "expanded", "amount", "path", "direction", "name", "names",
                "destination"):
        va, vb = a.get(key), b.get(key)
        if key == "destination":
            va, vb = (str(va or "").strip("\\/"), str(vb or "").strip("\\/"))
        if key == "chord":
            va, vb = norm(va), norm(vb)
        if key == "text" and va is not None and vb is not None:
            va, vb = str(va), str(vb)
        if key in ("checked", "expanded") and (va is None or vb is None):
            continue
        if key == "amount" and (va in (None, 1) and vb in (None, 1)):
            continue
        if va != vb and not (va in (None, "") and vb in (None, "")):
            return False
    if bool(a.get("submit")) != bool(b.get("submit")):
        return False
    if (op_a or "") == "type" and a.get("ref") and _effective_replace(a, state) != _effective_replace(b, state):
        return False
    return True


def _effective_replace(step: dict[str, Any], state: CompactState) -> bool:
    """Whether a type step overwrites the field: its explicit replace, else the server's default (web and uia with
    a ref replace; macOS ax types at the caret)."""
    if "replace" in step and step["replace"] is not None:
        return bool(step["replace"])
    if not step.get("ref"):
        return False
    return not (state.platform == "desktop" and state.desktop_os == "macos")


def _same_call(tool: str, sent: dict[str, Any], recorded: dict[str, Any], state: CompactState) -> bool:
    sent = sent or {}
    recorded = recorded or {}
    if tool == "snapshot":
        if sent.get("root") or recorded.get("root"):
            return _ref_key(state, sent.get("root")) == _ref_key(state, recorded.get("root"))
        return True  # budget, surface and similar arguments only shape the same observation
    if tool == "open":
        def dest(a: dict[str, Any]) -> str:
            d = a.get("destination")
            if isinstance(d, dict):
                d = d.get("app") or d.get("url") or d.get("target")
            return norm(d)
        return dest(sent) == dest(recorded)
    if tool == "find":
        return norm(sent.get("text")) == norm(recorded.get("text"))
    if tool == "read_rows":
        keys = ("collection", "sort", "limit")
        scope = lambda a: a.get("scope") or "visible"  # noqa: E731
        return all(str(sent.get(k) or "") == str(recorded.get(k) or "") for k in keys) and scope(sent) == scope(recorded)
    if tool == "done":
        # the recorded done receipt only acknowledges; the mapping already chose the same ending and value
        return True
    if tool == "act":
        a, b = single_action(sent), single_action(recorded)
        if a is None or b is None:
            return False
        return _same_step(a, b, state)
    return False


def tool_infos(server_ops: list[str], tool_names: list[str]) -> dict[str, ToolInfo]:
    """Tool descriptors with the act op enum the live server advertised (CompactState filters legal actions by it)."""
    tools = {}
    for name in tool_names:
        schema: dict[str, Any] = {"type": "object", "properties": {}}
        if name == "act":
            schema = {"type": "object", "properties": {"action": {"type": "object", "properties": {
                "op": {"enum": list(server_ops)}}}}}
        tools[name] = ToolInfo(name, "", schema)
    return tools


async def _replay(session: ReplaySession) -> None:
    try:
        await session.run()
    except Diverged as exc:
        session.diverged = exc


def replay(calls: list[RecCall], goal: str, platform: str, *, server_ops: list[str], tool_names: list[str],
           instructions: str, desktop_os: str = "", max_elements: int = 40) -> ReplaySession:
    """Run one recorded trajectory through the compact planner. Returns the session (examples, stats)."""
    client = ReplayClient(calls, tool_infos(server_ops, tool_names), instructions)
    provider = ReplayProvider()
    session = ReplaySession(client, provider, goal, platform, desktop_os=desktop_os, max_elements=max_elements)

    async def go() -> None:
        try:
            result = await session.run()
        except Diverged as exc:
            session.diverged = exc
            return
        if result.outcome in ("asked", "stopped"):
            session.terminal_example()
        elif result.outcome == "stalled":
            session.diverged = Diverged("rejected_by_validator")

    asyncio.run(go())
    st = session.stats
    if session.diverged is not None:
        st.stopped_at = session.diverged.reason
        st.stopped_index = client.cursor
    st.unconsumed = len(calls) - client.cursor
    if st.unconsumed and session.diverged is not None:
        st.drop("after_divergence:" + session.diverged.reason.split(":")[0], st.unconsumed)
    return session
