"""The compact planner arm: one validated JSON decision per turn over a compact state.

The prompt is a stable prefix (instructions, decision format, goal) followed by the current compact state, which
is rebuilt from the latest receipts on every step. There is no growing transcript: the last three effects carry the
history. Every decision is validated against the current element map before it becomes exactly one MCP call;
rejected decisions are never dispatched and come back as one corrective line in the next state.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import asdict
from typing import Any

from .client import GrounderClient, GrounderError, Receipt
from .decisions import OPS, Call, Decision, DecisionError, decision_schema, parse_decision, response_format, translate, validate
from .platforms import localize_chords, normalize_chord, surface_label
from .providers.base import Provider, ProviderError
from .session import Limits, PlannerSession, SessionResult, Trace, done_answer, truncate
from .state import NO_CHANGE_PHRASES, WINDOWS_EDITOR_ROLES, CompactState, Effect, fmt_value, norm, short

COMPACT_PROMPT = """You control a {surface} for the user. Each turn you get the goal and the current state, and you reply with ONE JSON decision:
{{"op": "act"|"query"|"inspect"|"ask"|"finish"|"stop", "target": "e<N>"|null, "action": <legal action>|null, "text": str|null, "query": {{...}}|null, "answer": value|null, "evidence": ["e<N>"]|null, "reason": "<at most 20 words>"}}

Ops:
- act: do one action on one element. target is an element id from the state; action must be one of that element's [legal actions]. type replaces a field's text, append adds to it, type_submit replaces and presses Return. set_checked uses text "true" or "false". select_option uses text = the option. Without a target: key (text = chord like CMD+S or ENTER), menu (text = "File > Save"), back, scroll.
- query: read data. {{"find": "<text>"}} searches controls, rows and page text; {{"collection": "<handle>", "scope": "visible"|"traverse"}} reads rows ("traverse" reads every page; optional "sort": "-price" and "limit": N rank them).
- inspect: text = an app name opens that app; null re-observes the current window.
- ask: the request is ambiguous (two or more plausible matches) or needs the user's decision; text is your question.
- finish: the goal is met. Put the requested value in answer (exactly as shown in a fact or element), or null for an action goal. evidence lists the ids that prove it.
- stop: the goal cannot be done; text says why.

Rules: use only ids and actions shown in the latest state. Get every fact from the state, never from memory. "Recent effects" shows what your last actions did; never repeat an action that produced no change. When the state says "goal condition may be met", check it and finish. Do not finish before the goal is met.{instructions}"""
SURFACES = {"web": "web browser", "desktop": "macOS desktop"}
WINDOWS_OPS = ("- Windows: rename a file or list item with action rename (text = the complete new name); copy_to or move_to "
               "on a file (text = a subfolder shown in the current folder) copies or moves it there; read_text on an editor "
               "puts its full text into the facts (an open editor's text is read for you once); act(target=null, "
               "action=new_folder, text=name) creates a folder in File Explorer. Save with key CTRL+S. To work in another "
               "open window, inspect its title.")


def is_document_editor(el: Any, title: str) -> bool:
    """A document's text area (Notepad's "Text editor", a Scintilla or rich-edit document), not a search box or an
    address bar in File Explorer."""
    name, role = norm(el.name), norm(el.role)
    if any(word in name for word in ("search", "address", "file name", "filter")):
        return False
    return role == "document" or "editor" in name or bool(re.search(r"notepad|wordpad|\.(txt|ini|md|log|csv)\b", norm(title)))


def read_text_of(receipt: Any) -> str:
    """The text a read_text act returned: in the act's step, at the top of its data, or in the readback."""
    data = receipt.data if isinstance(receipt.data, dict) else {}
    for step in data.get("steps") or []:
        if isinstance(step, dict) and isinstance(step.get("text"), str):
            return step["text"]
    if isinstance(data.get("text"), str):
        return data["text"]
    return next((rb.get("value") for rb in receipt.readback if isinstance(rb, dict) and isinstance(rb.get("value"), str)), "")
MAX_CONSECUTIVE_REJECTS = 4


def compact_system_prompt(platform: str, instructions: str = "", desktop_os: str = "") -> str:
    extra = f"\n\nTool notes from the server (the planner turns your decisions into these tools):\n{instructions.strip()}" \
        if instructions.strip() else ""
    surface = surface_label(platform, desktop_os) if platform in ("web", "desktop") else SURFACES.get(platform, platform)
    text = COMPACT_PROMPT.format(surface=surface, instructions=extra)
    if platform == "desktop" and desktop_os == "windows":
        text = text.replace("\n\nRules:", "\n" + WINDOWS_OPS + "\n\nRules:", 1)
    return localize_chords(text, desktop_os)


def act_changed(receipt: Receipt, before_revision: int | None) -> tuple[bool, str]:
    data = receipt.data if isinstance(receipt.data, dict) else {}
    changed = [str(c) for c in data.get("changed") or []] if isinstance(data.get("changed"), list) else []
    real = [c for c in changed if not any(p in c for p in NO_CHANGE_PHRASES)]
    bits = []
    for rb in receipt.readback[:3]:
        bits.append(", ".join(f"{k}={fmt_value(v)[:40]}" for k, v in rb.items()))
    if real:
        bits.insert(0, "; ".join(real)[:80])
    if data.get("url") and any("url changed" in c for c in real):
        bits.append(f"url {short(data['url'], 70)}")
    revision_moved = receipt.revision is not None and before_revision is not None and receipt.revision != before_revision
    # Windows UIA receipts list the changes as state_changes lines and say "record_diff": {"changed": false}
    # when nothing moved; macOS receipts use the "changed" list above.
    uia_changes = [c for c in data.get("state_changes") or [] if isinstance(c, dict)] \
        if isinstance(data.get("state_changes"), list) else []
    if uia_changes:
        real = real or [short(f'{c.get("role", "")} "{c.get("label", "")}" {c.get("type", "")}'.replace(' ""', ""), 50)
                        for c in uia_changes[:2]]
        bits.insert(0, "; ".join(real)[:80])
    diff = data.get("record_diff") if isinstance(data.get("record_diff"), dict) else {}
    if not uia_changes and diff.get("changed") is False and not revision_moved:
        return False, " | ".join(b for b in bits if b)[:200]
    is_changed = bool(real) or (revision_moved and not changed)
    if not is_changed and receipt.readback and not changed:
        is_changed = True
    return is_changed, " | ".join(b for b in bits if b)[:200]


class CompactSession(PlannerSession):
    """Same constructor and ``run()`` contract as PlannerSession; the plain arm is untouched."""

    def __init__(self, client: GrounderClient, provider: Provider, goal: str, platform: str = "web",
                 limits: Limits | None = None, trace: Trace | None = None, include_instructions: bool = True,
                 max_elements: int = 40, corrections: list[tuple[int, str]] | None = None,
                 initial_observation: bool = True, gate: Any = None, cancel: Any = None, desktop_os: str = "") -> None:
        # gate/cancel: the same stop hooks as PlannerSession (checked before every model turn and every dispatch,
        # including the planner's own observations; cancel aborts the in-flight generation).
        super().__init__(client, provider, goal, platform, limits, trace, include_instructions, gate=gate, cancel=cancel,
                         desktop_os=desktop_os)
        self.halted = False
        self.max_elements = max_elements
        self.pending_corrections = sorted(corrections or [])
        self.initial_observation = initial_observation
        self.cstate: CompactState | None = None
        self.dispatched: dict[str, str] = {}
        self._editors_read: set[tuple[str, str]] = set()

    def correct(self, text: str) -> None:
        """Queue a user correction; it is applied before the next decision."""
        self.pending_corrections.append((-1, text))

    def server_ops(self) -> list[str]:
        act = self.client.tools.get("act")
        try:
            return list(act.schema["properties"]["action"]["properties"]["op"]["enum"]) if act else []
        except (KeyError, TypeError):
            return []

    async def run(self) -> SessionResult:
        result = SessionResult(outcome="running")
        result.arm = "compact"
        state = CompactState(self.goal, self.platform, self.max_elements, self.server_ops())
        self.cstate = state
        instructions = self.client.instructions if self.include_instructions else ""
        desktop_os = self.resolve_desktop_os()
        state.desktop_os = desktop_os
        system = compact_system_prompt(self.platform, instructions, desktop_os)
        started = time.monotonic()
        self.trace.write("session_start", arm="compact", goal=self.goal, platform=self.platform, desktop_os=desktop_os,
                         tools=list(self.client.tools),
                         system_prompt=system, limits=asdict(self.limits), max_elements=self.max_elements,
                         constraints=[c.value for c in state.constraints], answer_expected=state.answer_expected)
        consecutive_rejects = 0
        banned_ops: set[str] = set()  # for one turn after a repeated request: require a different decision
        try:
            if self.initial_observation and "snapshot" in self.client.tools:
                await self._auto_call("snapshot", {}, result, started, reason="initial observation")
            while True:
                if result.turns >= self.limits.max_turns:
                    result.outcome = "turn_cap"
                    break
                if time.monotonic() - started >= self.limits.max_wall_seconds:
                    result.outcome = "wall_cap"
                    break
                await self._apply_corrections(result, started)
                await self._read_editor(result, started)
                state.step += 1
                text = state.render()
                user = f"{self.goal.strip()}\n\n--- Current state (step {state.step}) ---\n{text}"
                self.messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
                ops = [op for op in OPS if op not in banned_ops] if banned_ops else None
                schema = decision_schema(self._schema_targets(state), [el.eid for el in state.elements.values()][-200:],
                                         self._schema_actions(state), ops)
                banned_ops = set()
                state.notes = []
                turn = await self._decide(schema, result, text)
                if turn is None:
                    break
                if result.first_step_ms is None:
                    result.first_step_ms = round((time.monotonic() - started) * 1000, 1)
                try:
                    decision = parse_decision(turn)
                    validate(decision, state)
                    call = translate(decision, state)
                    self._localize_call(call, desktop_os)
                    key = json.dumps([call.tool, call.arguments, state.surface, state.revision], sort_keys=True, default=str)
                    if call.tool and call.tool != "done" and key in self.dispatched and call.tool != "act":
                        raise DecisionError("repeat_call", "you already made this exact request in this state; its result "
                                                           "is in the state. If the facts answer the goal, finish with the "
                                                           "answer and cite their ids; otherwise choose a different decision.")
                    if call.tool == "act" and state.desktop_os == "windows" and state.failed_times(decision.summary()) >= 2:
                        raise DecisionError("repeat_failed", "this exact action already failed twice (see Recent effects); "
                                                             "choose a different action or target.")
                except DecisionError as exc:
                    result.rejected_decisions += 1
                    result.rejections_by_code[exc.code] = result.rejections_by_code.get(exc.code, 0) + 1
                    consecutive_rejects += 1
                    self.trace.write("rejected", turn=result.turns, code=exc.code, message=exc.message, raw=turn[:600],
                                     visible=state.visible_ids())
                    state.notes = [f"Rejected your last decision (not sent): {localize_chords(exc.message, desktop_os)}"]
                    if exc.code == "repeat_call":
                        banned_ops = {decision.op}
                    if consecutive_rejects >= MAX_CONSECUTIVE_REJECTS:
                        result.outcome = "stalled"
                        break
                    continue
                consecutive_rejects = 0
                self.trace.write("decision", turn=result.turns, decision={k: v for k, v in asdict(decision).items() if k != "raw"},
                                 tool=call.tool, arguments=call.arguments, terminal=call.terminal,
                                 visible=state.visible_ids(), target_ref=call.target.ref if call.target else None)
                if call.terminal:
                    result.outcome = "asked" if call.terminal == "ask" else "stopped"
                    result.answer = call.message
                    result.handback = call.message
                    break
                status = await self._dispatch_compact(decision, call, result, started, key)
                if self.halted:
                    result.outcome = "stopped"
                    break
                if status == "done":
                    result.outcome = "done"
                    break
                if status == "fatal":
                    result.outcome = "server_error"
                    break
        finally:
            result.wall_seconds = round(time.monotonic() - started, 3)
            self.trace.write("session_end", **{k: v for k, v in result.record().items() if k != "steps"})
        return result

    @staticmethod
    def _localize_call(call: Call, desktop_os: str) -> None:
        """A key chord written for the other OS (CMD+S on Windows) is sent with this OS's modifier."""
        action = call.arguments.get("action") if call.tool == "act" and isinstance(call.arguments, dict) else None
        if isinstance(action, dict) and action.get("op") == "key" and isinstance(action.get("chord"), str):
            action["chord"] = normalize_chord(action["chord"], desktop_os)

    @staticmethod
    def _schema_targets(state: CompactState) -> list[str]:
        """Targets the grammar allows: shown controls that still have an action left in this state."""
        return [el.eid for el in state.visible if not el.is_fact and state.actions_for(el)]

    def _schema_actions(self, state: CompactState) -> list[str]:
        acts: list[str] = []
        for el in state.visible:
            acts += state.actions_for(el)
        acts += state.global_actions()
        return list(dict.fromkeys(acts)) or ["click"]

    async def _apply_corrections(self, result: SessionResult, started: float) -> None:
        due = [c for c in self.pending_corrections if c[0] <= result.calls]
        if not due:
            return
        self.pending_corrections = [c for c in self.pending_corrections if c not in due]
        for _, text in due:
            self.cstate.correct(text)
            self.trace.write("correction", text=text, after_calls=result.calls)
        self.dispatched.clear()
        if "snapshot" in self.client.tools:
            await self._auto_call("snapshot", {}, result, started, reason="re-observe after correction")

    async def _decide(self, schema: dict[str, Any], result: SessionResult, state_text: str) -> str | None:
        if self.halted or self._gate_stops("before_model", result.turns):
            self.halted = True
            result.outcome = "stopped"
            return None
        kwargs: dict[str, Any] = {"thinking": self.limits.thinking, "response_format": response_format(schema)}
        if self.cancel is not None:
            kwargs["cancel"] = self.cancel
        try:
            turn = await asyncio.to_thread(self.provider.chat, self.messages, [], **kwargs)
        except ProviderError as exc:
            if self.cancel is not None and self.cancel.is_set():
                self.halted = True
                result.outcome = "stopped"
                self.trace.write("generation_cancelled", turn=result.turns, error=str(exc))
                return None
            result.outcome = "model_error"
            result.error = str(exc)
            self.trace.write("model_error", error=str(exc))
            return None
        result.turns += 1
        u = turn.usage
        result.prompt_tokens += u.prompt_tokens
        result.cached_tokens += u.cached_tokens
        result.prefill_tokens += u.prefill_tokens
        result.generated_tokens += u.generated_tokens
        result.prefill_ms += u.prefill_ms
        result.decode_ms += u.decode_ms
        step = {"turn": result.turns, **asdict(u), "cache_hit_rate": round(u.cache_hit_rate, 4), "calls": 1,
                "state_chars": len(state_text), "visible": len(self.cstate.visible)}
        result.steps.append(step)
        self.trace.write("model_step", **step, content=turn.content, reasoning_chars=len(turn.reasoning), state=state_text)
        return turn.content

    async def _read_editor(self, result: SessionResult, started: float) -> None:
        """Windows: the first time a window (or one of its tabs, by title) with a document editor is current, read its
        text into the facts, so a note's content is in the state without a decision spent on read_text (Notepad's
        text is not in snapshots)."""
        state = self.cstate
        if state.desktop_os != "windows" or "act" not in self.client.tools or not state.surface:
            return
        seen = (state.surface, state.title)  # a tab switch keeps the window and changes its title
        if seen in self._editors_read or (state.server_ops and "read_text" not in state.server_ops):
            return
        editor = next((el for el in state.ranked() if el.surface == state.surface and not el.is_fact
                       and norm(el.role) in WINDOWS_EDITOR_ROLES and is_document_editor(el, state.title)), None)
        if editor is None:
            return
        self._editors_read.add(seen)
        receipt = await self._auto_call("act", {"action": {"op": "read_text", "ref": editor.ref}}, result, started,
                                        reason="read the open editor's text")
        if receipt is not None and receipt.ok:
            state.add_text_facts(receipt.surface or state.surface, read_text_of(receipt))

    async def _auto_call(self, tool: str, args: dict[str, Any], result: SessionResult, started: float, reason: str) -> Receipt | None:
        result.auto_calls += 1
        receipt = await self._send(tool, args, result, started, auto=reason)
        if receipt is not None and receipt.ok:
            self.cstate.add_effect(Effect(self.cstate.step, f"(planner) {tool}", "observed", reason,
                                          receipt.surface, receipt.revision))
        return receipt

    async def _send(self, tool: str, args: dict[str, Any], result: SessionResult, started: float, auto: str = "") -> Receipt | None:
        if self.halted or self._gate_stops("before_dispatch", result.turns):
            self.halted = True
            self.trace.write("not_dispatched", turn=result.turns, name=tool, args=args, auto=auto or None)
            return None
        if result.first_dispatch_ms is None and not auto:
            result.first_dispatch_ms = round((time.monotonic() - started) * 1000, 1)
        try:
            receipt = await self.client.call(tool, args)
        except GrounderError as exc:
            result.calls += 1
            result.error_calls += 1
            result.errors_by_code[exc.code] = result.errors_by_code.get(exc.code, 0) + 1
            self.trace.write("call", turn=result.turns, name=tool, args=args, ok=False, error_code=exc.code,
                             error_detail=exc.detail, auto=auto or None)
            if exc.code == "transport":
                raise
            return None
        result.calls += 1
        if tool != "done":
            result.receipts.append(receipt.text)
        if not receipt.ok:
            result.error_calls += 1
            code = receipt.error_code or "server_error"
            result.errors_by_code[code] = result.errors_by_code.get(code, 0) + 1
        self.trace.write("call", turn=result.turns, name=tool, args=args, ok=receipt.ok, kind=receipt.kind,
                         surface=receipt.surface, revision=receipt.revision, error_code=receipt.error_code,
                         partial=receipt.partial, refs=len(receipt.refs), elapsed_ms=round(receipt.elapsed_ms, 1),
                         done=receipt.done, receipt=truncate(receipt.text, self.limits.result_chars), auto=auto or None)
        if tool != "done":
            self.cstate.observe(receipt, tool)
        return receipt

    async def _dispatch_compact(self, decision: Decision, call: Call, result: SessionResult, started: float, key: str) -> str:
        state = self.cstate
        before_surface, before_revision = state.surface, state.revision
        unresolved_before = len(state.unresolved())
        try:
            receipt = await self._send(call.tool, call.arguments, result, started)
        except GrounderError:
            return "fatal"
        self.dispatched[key] = call.tool
        summary = decision.summary()
        target_key = call.target.key if call.target is not None else None
        if receipt is None:
            state.add_effect(Effect(state.step, summary, "failed", "client error", before_surface, before_revision,
                                    target_key, decision.action or ""))
            return "error"
        if call.tool == "done":
            if receipt.done:
                result.done_called = True
                result.done_args = call.arguments
                result.answer = done_answer(receipt, call.arguments)
                return "done"
            state.add_effect(Effect(state.step, summary, "failed", short(receipt.error_detail or receipt.text, 160)))
            return "error"
        if not receipt.ok:
            err = receipt.payload.get("error") if isinstance(receipt.payload, dict) else None
            recovery = err.get("recovery") if isinstance(err, dict) else None
            hint = ""
            if isinstance(recovery, dict):
                hint = str(recovery.get("action") or "")
            detail = f"{receipt.error_code}: {short(receipt.error_detail, 120)}" + (f"; {short(hint, 100)}" if hint else "")
            state.add_effect(Effect(state.step, summary, "failed", detail, state.surface, state.revision, target_key,
                                    decision.action or "", receipt.error_code or ""))
            if receipt.error_code == "disabled" and call.target is not None and call.target.key in state.elements:
                state.elements[call.target.key].flags["disabled"] = True
            if receipt.error_code in ("stale_ref", "stale_revision", "unavailable", "surface_closed") and call.target is not None:
                state.drop_ref(call.target.ref)
                if "snapshot" in self.client.tools:
                    await self._auto_call("snapshot", {}, result, started, reason=f"recover from {receipt.error_code}")
            return "error"
        if call.tool == "act":
            changed, detail = act_changed(receipt, before_revision if receipt.surface == before_surface else None)
            if call.target is not None and call.target.key in state.elements:
                state.apply_readback(state.elements[call.target.key], receipt)
            if decision.action == "read_text":
                n = state.add_text_facts(receipt.surface or state.surface, read_text_of(receipt))
                changed, detail = True, f"{n} lines read into the facts"
            state.add_effect(Effect(state.step, summary, "changed" if changed else "no change", detail, receipt.surface,
                                    receipt.revision, target_key, decision.action or ""))
            # This act's effect met the last explicit goal condition: say so, so the model verifies and finishes.
            state.goal_may_be_met = bool(changed and state.constraints and unresolved_before > 0 and not state.unresolved()) \
                or (state.goal_may_be_met and not state.unresolved())
            actionable = [el for el in state.ranked() if not el.is_fact and el.seen_step == state.step]
            data = receipt.data if isinstance(receipt.data, dict) else {}
            navigated = any("url changed" in str(c) for c in data.get("changed") or []) if isinstance(data.get("changed"), list) else False
            # Act receipts list only what changed. Web: after a navigation, or when few controls remain, observe the
            # view. Desktop refs from older revisions stay valid (the server re-resolves them), so only a new
            # surface or a retitled window needs a fresh observation.
            if self.platform == "desktop" and state.desktop_os == "windows":
                # Windows act receipts carry the resulting controls (a "then" snapshot) or say they are unchanged;
                # an extra snapshot would only spend the call budget.
                has_then = isinstance(data.get("then"), dict) and bool(data["then"].get("data"))
                post = data.get("post_state") if isinstance(data.get("post_state"), dict) else {}
                unchanged = post.get("controls") == "unchanged"
                refresh = not has_then and (receipt.surface != before_surface or (not unchanged and len(actionable) == 0))
            elif self.platform == "desktop":
                retitled = any("title changed" in str(c) for c in data.get("changed") or []) if isinstance(data.get("changed"), list) else False
                refresh = receipt.surface != before_surface or retitled or len(actionable) == 0
            else:
                refresh = navigated or len(actionable) < 3
            if changed and refresh and "snapshot" in self.client.tools:
                await self._auto_call("snapshot", {}, result, started, reason="refresh after the page changed")
            if changed:
                await self._answer_probe(result, started)
        elif call.tool in ("read_rows", "find"):
            data = receipt.data if isinstance(receipt.data, dict) else {}
            if call.tool == "read_rows":
                if call.arguments.get("scope") == "traverse":
                    state.traversed.add(str(call.arguments.get("collection")))
                cov = data.get("coverage") if isinstance(data.get("coverage"), dict) else {}
                detail = f"{data.get('row_count', len(data.get('rows') or []))} rows"
                if cov:
                    detail += f", seen {cov.get('seen')}/{cov.get('total')}" + (" complete" if cov.get("complete") else " partial")
            else:
                detail = f"{len(data.get('matches') or [])} matches ({data.get('status', '')})"
            state.add_effect(Effect(state.step, summary, "observed", detail, receipt.surface, receipt.revision))
            if receipt.surface == before_surface and receipt.revision != before_revision and "snapshot" in self.client.tools:
                # A traversing read moved the page: the controls seen before it are no longer current.
                state.step_marker()
                state.drop_surface_controls(receipt.surface)
                await self._auto_call("snapshot", {}, result, started, reason="refresh after the read moved the page")
                await self._answer_probe(result, started)
        else:
            state.add_effect(Effect(state.step, summary, "observed", f"{receipt.surface} r{receipt.revision}",
                                    receipt.surface, receipt.revision))
            await self._answer_probe(result, started)
        return "ok"

    async def _answer_probe(self, result: SessionResult, started: float) -> None:
        """Snapshots omit static page text. When the goal asks for a value and the view changed, look for the
        phrase the goal names ("confirmation code") once per state, so a shown result reaches the facts."""
        state = self.cstate
        key = (state.surface, state.revision)
        if not state.answer_phrase or key in state.probed or "find" not in self.client.tools:
            return
        state.probed.add(key)
        receipt = await self._send("find", {"text": state.answer_phrase}, result, started, auto="answer probe")
        result.auto_calls += 1
        if receipt is not None and receipt.ok:
            data = receipt.data if isinstance(receipt.data, dict) else {}
            n = len(data.get("matches") or [])
            if n:
                state.add_effect(Effect(state.step, f'(planner) find "{state.answer_phrase}"', "observed", f"{n} matches"))
