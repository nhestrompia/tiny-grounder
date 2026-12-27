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
from .decisions import FILE_EXT
from .documents import DocumentMemory, DocumentReader, Selection
from .state import (NO_CHANGE_PHRASES, READ_ACTIONS, WINDOWS_EDITOR_ROLES, WINDOWS_ITEM_ROLES, CompactState, Effect,
                    fmt_value, norm, short)

COMPACT_PROMPT = """You control a {surface} for the user. Each turn you get the goal and the current state, and you reply with ONE JSON decision object.

Ops:
- act: {{"op": "act", "steps": [{{"target": "e<N>"|null, "action": "<action>", "text": str|null}}, ...], "reason": "..."}}. 1-16 dependent steps on one window, sent as one batch that stops at the first failure. A step's target is an element id from the state and its action one of that element's [legal actions]; steps with target null use the actions listed under "Legal ops". Batch steps whose targets you can already see (fill a field, then press its button; select an item, then a shortcut). The last step may be a read ({read_steps}) so the result comes back in the same turn.
  Typing never deletes by accident: type inserts text at the caret (target null types into the focused field), replace overwrites the field's whole text, append adds at the end, replace_submit and type_submit also press Return, and type with text "" clears a field. replace_text rewrites part of an editor: find = the exact old text, text = the new text. rename (text = the complete new name) renames a list item or file in place.
  key: text = a chord (CMD+S, ENTER); amount = how many times. menu: text = the exact path ("File > Export…"). context_menu: text = the item to pick ("Duplicate", "Open With > TextEdit"), or null to only open the menu. set_checked: text "true" or "false". select_option: text = the option.{click_at_line}
- query: read data. {{"find": "<text>", "limit": N}} searches controls, rows and page text (8 results by default; when that many come back, more may exist). {{"collection": "<handle>", "scope": "visible"|"traverse", "where": "Status = Open", "measure": "count" or "sum <column>", "sort": "-price", "limit": N}} reads rows ("traverse" reads every page). To count or total rows use measure; never count rows yourself.{linked_line}
- inspect: text = an app name or window title opens it; "more" re-observes with a larger budget; target = an id shows just that part; null re-observes the current window.
{read_line}- ask: the request is ambiguous (two or more plausible matches) or needs the user's decision; text is your question.
- finish: tag = answered (answer = the requested value, exactly as shown in a fact or element), completed (an action goal is done; answer null), not_found (the thing the goal names does not exist; answer = what is missing), or blocked (the goal cannot or must not be done as asked, such as a sign-in you have no credentials for; answer = why). When more than one item could be meant, use ask with your question, never finish. evidence lists the ids that prove it.
- stop: the planner cannot continue; text says why.

Rules: use only ids and actions shown in the latest state. Get every fact from the state, never from memory. "Recent effects" shows what your last acts did: "changed" lists what moved; "sent" means the app took the input but its accessibility tree shows no difference (menu, shortcut and canvas effects often do not show): trust it and go on, and do not send it again, since a second flip or toggle undoes the first. Never repeat an act that failed or changed nothing: choose another control or path. When the goal is met, finish at once (tag completed for an action goal). Do not finish before the goal is met. When the user says stop, cancel, never mind or hold off, take no further action (no act, back or open, even to "undo"): stop at once with text saying what was left undone.{conventions}{instructions}"""
SURFACES = {"web": "web browser", "desktop": "macOS desktop"}
CLICK_AT_LINE = (" click_at: target null, text = \"x,y\" from a screenshot or an ocr line of this window (take one first; "
                 "click_at only clicks).")
# The conventions tiny-grounder's server instructions state for each desktop OS (the bench proxy replaces those
# instructions with a short note, so the planner carries them itself), in the decision vocabulary.
MACOS_CONVENTIONS = (
    "macOS conventions: Receipts are current and readback values are authoritative: never re-observe or screenshot just "
    "to confirm what an act returned. Typing focuses its target: do not click a field first; replace already selects the "
    "old text. After Add/New or in a focused transient editor, type with target null. Rename or edit an item inline with "
    "rename on the item (it types the name and presses Return); never click it and press Enter first. Preserve exact text "
    "and punctuation; if the readback value already matches, stop. Commit single-line fields with Return; never use "
    "Return to leave a multi-line note: use its commit or details control or the owning row. Never click blank space to "
    "leave an editor. Commit editors and dialogs before finishing. Title fields edit existing items: use Add/New or menus "
    "to create one. Use exact menu paths when no control fits. Shortcuts use CMD; use key amount for repeats. inspect "
    "opens only an application or a listed window, never a URL, file path or document. For row properties use "
    "context_menu on the row, then select_option on the submenu. In file panels follow the server's suggestion: normally "
    "key CMD+SHIFT+G, then type_submit (target null) with the complete path. CMD+S saves the backing document. Format > "
    "Make Plain Text renames the file to .txt; restore a required .rtf name afterwards. Copy and paste across apps with "
    "CMD+C / CMD+V; never retype copied content. Screenshots are for visual layout or errors only.")
WINDOWS_CONVENTIONS = (
    "Windows conventions: Shortcuts use CTRL/ALT, not CMD; save with CTRL+S. Act results are the verified outcome: re-read "
    "only when one says not applied or unverified. type with target null types into whatever has focus (grids, canvases, "
    "cell editors); one type enters the whole text, never per-character keys. ocr reads the visible text as lines with "
    "click_at centers, cheaper than screenshot guessing. To edit a line of an editor the element list does not "
    "show (Notepad++), ocr it, then in one act: click_at the line's center, key HOME, key SHIFT+END, type (target null) "
    "the whole new line, key CTRL+S. read_text on an editor puts its full text into the facts (an "
    "open editor's text is read for you once); a saved text file keeps its final newline. replace_text rewrites exact "
    "text, line breaks included. rename renames a file or list item in one step (text = the complete new name). copy_to "
    "or move_to on a file (text = a folder shown here, or a nested path like reports\\2025) copies or moves it there. "
    "File Explorer lists its files in a collection: query it (collection=<handle>) and its rows become file items. "
    "new_folder (target null, text = name) creates and names a folder in File Explorer. In save and open dialogs type the "
    "full path straight into the file name field and submit; never walk folder trees level by level. select_option on a "
    "combobox picks and commits the option in one step. Menus in one step: context_menu text = \"New > Key\", menu text = "
    "\"Edit > New > Key\"; batch a type (target null) after it to name the new item. wait (text = seconds, or a label "
    "to wait for) pauses after the step before it. Copy and paste across apps with CTRL+C / CTRL+V; never retype copied "
    "content. To work in another open window, inspect its title. For counts and totals use query measure, never full "
    "row reads.")


def is_document_editor(el: Any, title: str) -> bool:
    """A document's text area (Notepad's "Text editor", a Scintilla or rich-edit document), not a search box or an
    address bar in File Explorer."""
    name, role = norm(el.name), norm(el.role)
    if any(word in name for word in ("search", "address", "file name", "filter")):
        return False
    return role == "document" or "editor" in name or bool(re.search(r"notepad|wordpad|\.(txt|ini|md|log|csv)\b", norm(title)))


def read_texts_of(receipt: Any) -> list[str]:
    """Every read_text result in an act receipt, in step order (a batch may read several tabs)."""
    data = receipt.data if isinstance(receipt.data, dict) else {}
    texts = [step["text"] for step in data.get("steps") or []
             if isinstance(step, dict) and step.get("op") in ("read_text", None) and isinstance(step.get("text"), str)]
    return texts or [read_text_of(receipt)]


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


def compact_system_prompt(platform: str, instructions: str = "", desktop_os: str = "", documents: bool = True,
                          read_steps: tuple[str, ...] = ("snapshot", "find", "ocr"), click_at: bool = False) -> str:
    extra = f"\n\nTool notes from the server (the planner turns your decisions into these tools):\n{instructions.strip()}" \
        if instructions.strip() else ""
    surface = surface_label(platform, desktop_os) if platform in ("web", "desktop") else SURFACES.get(platform, platform)
    # the multi-document reader is macOS-only (Finder, Preview, TextEdit) and only for requests about documents
    read_line = READ_LINE if platform == "desktop" and desktop_os != "windows" and documents else ""
    conventions = ""
    if platform == "desktop":
        conventions = "\n\n" + (WINDOWS_CONVENTIONS if desktop_os == "windows" else MACOS_CONVENTIONS)
    reads = [r for r in read_steps if platform == "desktop" or r in ("snapshot", "find", "screenshot")]
    text = COMPACT_PROMPT.format(surface=surface, instructions=extra, read_line=read_line, conventions=conventions,
                                 read_steps=", ".join(reads) or "snapshot, find",
                                 click_at_line=CLICK_AT_LINE if click_at and platform == "desktop" else "",
                                 linked_line=LINKED_LINE if platform == "web" else "")
    return localize_chords(text, desktop_os)


LINKED_LINE = (' When the table lacks the field you need (a carrier, a date on each detail page), add "linked": "<text>" to '
               'check every listed row\'s linked page for that text in one query, instead of opening the rows one by one.')
READ_LINE = ("- read: open every document listed in the Finder window, one by one, and report what each says under "
             "\"Documents read\" (text = null). Use it when file names do not show which document fits.\n")


QUIET_OPS = {"key", "menu", "click_at", "context_menu", "drag", "scroll", "wait"}  # effects AX often cannot see
CHANGE_WORDS = {"element_added": "added", "element_removed": "removed", "element_changed": "changed",
                "value_changed": "value", "page_title_changed": "title"}


def _change_labels(changes: list[Any], cap: int = 4) -> list[str]:
    out = []
    for c in changes:
        if not isinstance(c, dict):
            continue
        kind = CHANGE_WORDS.get(str(c.get("type") or ""), str(c.get("type") or "").replace("_", " "))
        label = str(c.get("label") or c.get("after") or "").strip()
        bits = [b for b in (kind, str(c.get("role") or ""), f'"{short(label, 40)}"' if label else "") if b]
        delta = c.get("changes") if isinstance(c.get("changes"), dict) else {}
        for key, d in list(delta.items())[:2]:
            if isinstance(d, dict) and "after" in d:
                bits.append(f"{key}={fmt_value(d['after'])[:30]}")
        if bits:
            out.append(" ".join(bits))
    if len([c for c in changes if isinstance(c, dict)]) > cap:
        return out[:cap] + [f"+{len(changes) - cap} more"]
    return out


def act_outcome(receipt: Receipt, before_revision: int | None, ops: tuple[str, ...] = ()) -> tuple[str, str]:
    """(status, detail) of a successful act receipt: "changed" when the receipt shows a difference, "sent" when the
    app took a menu, shortcut or coordinate input that the accessibility tree cannot show, "no change" otherwise.
    The detail passes the receipt's own signals through: the verified result line, the state_changes labels (not
    just "page content changed"), readbacks, the document's edited flag and a no_progress warning."""
    data = receipt.data if isinstance(receipt.data, dict) else {}
    changed = [str(c) for c in data.get("changed") or []] if isinstance(data.get("changed"), list) else []
    real = [c for c in changed if not any(p in c for p in NO_CHANGE_PHRASES)]
    state_changes = [c for c in data.get("state_changes") or [] if isinstance(c, dict)] \
        if isinstance(data.get("state_changes"), list) else []
    labels = _change_labels(state_changes)
    bits: list[str] = []
    result_line = str(data.get("result_line") or "")
    if result_line:
        bits.append(short(result_line, 120))
    generic = [c for c in real if c in ("page content changed",)]
    specific = [c for c in real if c not in generic]
    if specific:
        bits.append("; ".join(specific)[:100])
    if labels:
        bits.append("; ".join(labels)[:200])
    elif generic:
        bits.append(generic[0])
    for rb in receipt.readback[:2]:
        bits.append(", ".join(f"{k}={fmt_value(v)[:40]}" for k, v in rb.items()))
    for step in data.get("steps") or []:
        fr = step.get("focus_readback") if isinstance(step, dict) else None
        if isinstance(fr, dict) and fr.get("name"):
            bits.append(f'focus {fr.get("role", "")} "{short(fr.get("name"), 40)}"')
    post = data.get("post_state") if isinstance(data.get("post_state"), dict) else {}
    if post.get("title"):
        bits.append(f'window "{short(post["title"], 50)}"')
    if data.get("url") and any("url changed" in c for c in real):
        bits.append(f"url {short(data['url'], 70)}")
    if isinstance(data.get("document_edited"), bool) and receipt.tool == "act":
        # only the edited flag is reliable: right after typing, AX can still report false, so false claims no save
        if data["document_edited"]:
            bits.append("document has unsaved edits")
    no_progress = data.get("no_progress") if isinstance(data.get("no_progress"), dict) else None
    detail = " | ".join(dict.fromkeys(b for b in bits if b))
    if no_progress:
        warn = short(no_progress.get("warning") or "this exact action already ran without any change", 160)
        return "no change", (f"{detail} | " if detail else "") + f"no_progress: {warn}"
    revision_moved = receipt.revision is not None and before_revision is not None and receipt.revision != before_revision
    diff = data.get("record_diff") if isinstance(data.get("record_diff"), dict) else {}
    if state_changes or specific or (generic and not labels and revision_moved) or (generic and labels):
        status = "changed"
    elif diff.get("changed") is False and not revision_moved:
        status = "no change"
    elif revision_moved and not changed:
        status = "changed"
    elif receipt.readback and not changed:
        status = "changed"
    elif generic:
        status = "changed"
    else:
        status = "no change"
    if status == "no change" and ops and any(op in QUIET_OPS for op in ops):
        status = "sent"
        detail = (detail + " | " if detail else "") + "the app took it; no change shows in the accessibility tree"
    return status, detail[:320]


def act_changed(receipt: Receipt, before_revision: int | None) -> tuple[bool, str]:
    status, detail = act_outcome(receipt, before_revision)
    return status == "changed", detail


def _find_key(node: Any, key: str) -> Any:
    """The first value under `key` anywhere in a receipt's data."""
    if isinstance(node, dict):
        if key in node:
            return node[key]
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            found = _find_key(item, key)
            if found is not None:
                return found
    return None


class CompactSession(PlannerSession):
    """Same constructor and ``run()`` contract as PlannerSession; the plain arm is untouched."""

    def __init__(self, client: GrounderClient, provider: Provider, goal: str, platform: str = "web",
                 limits: Limits | None = None, trace: Trace | None = None, include_instructions: bool = True,
                 max_elements: int = 40, corrections: list[tuple[int, str]] | None = None,
                 initial_observation: bool = True, gate: Any = None, cancel: Any = None, desktop_os: str = "",
                 documents: DocumentMemory | None = None, selection: Selection | None = None,
                 images: bool = True) -> None:
        # gate/cancel: the same stop hooks as PlannerSession (checked before every model turn and every dispatch,
        # including the planner's own observations; cancel aborts the in-flight generation).
        super().__init__(client, provider, goal, platform, limits, trace, include_instructions, gate=gate, cancel=cancel,
                         desktop_os=desktop_os)
        self.halted = False
        self.images = images  # planner.compact_images: false keeps the arm text-only even for an image model
        self.max_elements = max_elements
        self.pending_corrections = sorted(corrections or [])
        self.initial_observation = initial_observation
        self.cstate: CompactState | None = None
        self.dispatched: dict[str, str] = {}
        self.last_tool: str | None = None  # the tool of the last decision sent (auto calls aside)
        # documents: kept by the caller across sessions (a conversation's turns); selection: what the request picks
        self.documents = documents if documents is not None else DocumentMemory()
        self.selection = selection
        self._editors_read: set[tuple[str, str]] = set()
        self.unproductive: dict[str, int] = {}  # decision summary -> times it failed or changed nothing
        self.pending_images: list[tuple[str, str]] = []  # (mime type, base64) of the screenshot to show next turn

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
        state = CompactState(self.goal, self.platform, self.max_elements, self.server_ops(), documents=self.documents,
                             selection=self.selection)
        self.cstate = state
        instructions = self.client.instructions if self.include_instructions else ""
        desktop_os = self.resolve_desktop_os()
        state.desktop_os = desktop_os
        state.read_tools = {t for t in READ_ACTIONS if t in self.client.tools}
        state.images = bool(self.images and getattr(self.provider, "accepts_images", False))
        system = compact_system_prompt(self.platform, instructions, desktop_os,
                                       documents=desktop_os != "windows" and state.reads_documents(),
                                       read_steps=tuple(state.read_actions()), click_at="click_at" in state.server_ops)
        started = time.monotonic()
        self.trace.write("session_start", arm="compact", goal=self.goal, platform=self.platform, desktop_os=desktop_os,
                         tools=list(self.client.tools),
                         system_prompt=system, limits=asdict(self.limits), max_elements=self.max_elements,
                         constraints=[c.value for c in state.constraints], answer_expected=state.answer_expected,
                         server_ops=list(state.server_ops), server_instructions=instructions)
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
                if self.pending_images and state.images:
                    self.messages[-1]["images"] = list(self.pending_images)
                self.pending_images = []
                if state.read_unavailable():
                    banned_ops = banned_ops | {"read"}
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
                    # switching back to another open window is not a repeat, though the same switch was made before
                    dest = call.arguments.get("destination") if call.tool == "open" else None
                    # switching back to another open window is not a repeat when something was done in between;
                    # two switches in a row (A, B, A) are a ping-pong and get the repeat rejection
                    switches = isinstance(dest, str) and dest != state.surface and dest in state.windows.values() \
                        and self.last_tool not in ("open", None)
                    if call.tool and call.tool != "done" and key in self.dispatched and call.tool != "act" and not switches:
                        raise DecisionError("repeat_call", "you already made this exact request in this state; it would "
                                                           "return the same result, which is under Recent effects and in the "
                                                           "facts (every op stays available). If they answer the goal, finish "
                                                           "with the answer and cite their ids; otherwise choose a different "
                                                           "decision.")
                    if call.tool == "act" and self.unproductive.get(decision.summary(), 0) >= 2:
                        # loop guard: the same unresolvable call twice is enough; the third try must be a new plan
                        raise DecisionError("loop_guard", "this exact act already failed or changed nothing twice; do not "
                                                          "send it again. Re-plan: another control or path, an observation "
                                                          "(inspect, ocr, screenshot), or finish/stop with the reason.")
                except DecisionError as exc:
                    result.rejected_decisions += 1
                    result.rejections_by_code[exc.code] = result.rejections_by_code.get(exc.code, 0) + 1
                    consecutive_rejects += 1
                    self.trace.write("rejected", turn=result.turns, code=exc.code, message=exc.message, raw=turn[:600],
                                     visible=state.visible_ids())
                    state.notes = [f"Rejected your last decision (not sent): {localize_chords(exc.message, desktop_os)}"]
                    if exc.code == "repeat_call" and decision.op != "act":
                        # a repeated read inside an act (ocr, find) must not ban act itself: the next turn is usually
                        # the edit the read was for (code-transfer and finder-search-select stopped on "no act op")
                        banned_ops = {decision.op}
                    if consecutive_rejects >= MAX_CONSECUTIVE_REJECTS:
                        result.outcome = "stalled"
                        break
                    continue
                consecutive_rejects = 0
                self.trace.write("decision", turn=result.turns, decision={k: v for k, v in asdict(decision).items() if k != "raw"},
                                 tool=call.tool, arguments=call.arguments, terminal=call.terminal,
                                 visible=state.visible_ids(), target_ref=call.target.ref if call.target else None,
                                 target_refs=[t.ref if t is not None else None for t in call.targets])
                if call.macro == "open_doc":
                    await self._open_document(call, result, started)
                    if self.halted:
                        result.outcome = "stopped"
                        break
                    continue
                if call.macro == "nested_copy":
                    await self._nested_copy(decision, call, result, started)
                    if self.halted:
                        result.outcome = "stopped"
                        break
                    continue
                if call.macro == "read":
                    await self._read_documents(result, started)
                    if self.halted:
                        result.outcome = "stopped"
                        break
                    continue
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
        if call.tool != "act" or not isinstance(call.arguments, dict):
            return
        steps = [call.arguments.get("action")] + list(call.arguments.get("actions") or [])
        for action in steps:
            if isinstance(action, dict) and action.get("op") == "key" and isinstance(action.get("chord"), str):
                action["chord"] = normalize_chord(action["chord"], desktop_os)

    @staticmethod
    def _schema_targets(state: CompactState) -> list[str]:
        """Targets the grammar allows: shown controls that still have an action left in this state."""
        return [el.eid for el in state.visible if (not el.is_fact or el.role == "document") and state.actions_for(el)]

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
            # label the lines with the window's file ("pass.txt") so facts from two editors are never mixed up
            label = re.split(r"\s+-\s+", state.title or "", maxsplit=1)[0].strip().rsplit("\\", 1)[-1][:40] or "text"
            text = read_text_of(receipt)
            state.add_text_facts(receipt.surface or state.surface, text, label)
            state.note_document(editor.ref, text)

    def _drop_dead_target(self, call: Call, receipt: Receipt) -> None:
        """After a stale ref's recovery snapshot: a target the snapshot did not list again (a closed sheet's button)
        still holds the dead ref, and its id would only send it once more (finder-search-select and
        textedit-plain-replica clicked one 3-4 times). Forget it; the next observation lists it again if it exists.
        When the server says the target is gone, the sheet or popover it was on closed: every control of that
        window the recovery snapshot did not list again goes with it (Haiku tried the sheet's buttons one by one)."""
        el = self.cstate.elements.get(call.target.key) if call.target is not None else None
        if el is not None and el.ref == call.target.ref:
            self.cstate._drop(call.target.key)
            if "target is gone" in norm(receipt.error_detail or ""):
                self.cstate.drop_surface_controls(el.surface)

    def _pane_text_facts(self, receipt: Receipt) -> None:
        """An act that typed into a document pane (Notepad++) reads the whole document back: its lines become the
        file's facts, the true text that OCR garbles ("ss-AY-S6771" for S8-AY-5677 made Haiku redo a done edit)."""
        data = receipt.data if isinstance(receipt.data, dict) else {}
        steps = data.get("steps") if isinstance(data.get("steps"), list) else []
        back = next((s["focus_readback"] for s in reversed(steps) if isinstance(s, dict)
                     and isinstance(s.get("focus_readback"), dict)), None)
        name = str((back or {}).get("name") or "")
        if not back or norm(str(back.get("role") or "")) not in ("pane", "document", "edit") or "\n" not in name:
            return
        state = self.cstate
        label = re.split(r"\s+-\s+", state.title or "", maxsplit=1)[0].strip().rsplit("\\", 1)[-1][:40] or "text"
        state.add_text_facts(receipt.surface or state.surface, name, label)

    async def _undo_doubled_typing(self, call: Call, data: dict[str, Any], result: SessionResult,
                                   started: float) -> Receipt | None:
        """uia types into a Scintilla pane (Notepad++) twice: Unicode input lands and the key fallback repeats it (every
        ref-less type in the code-transfer traces read back "ACCESS CODE: S8ACCESS CODE: S8"). When the readback shows
        the text doubled and only a save follows, delete the second copy with BACKSPACE and save again."""
        acts = call.arguments.get("actions") or [call.arguments.get("action")]
        steps = data.get("steps") if isinstance(data.get("steps"), list) else []
        for i, (a, s) in enumerate(zip(acts, steps)):
            if not (isinstance(a, dict) and a.get("op") == "type" and not a.get("ref") and isinstance(s, dict)):
                continue
            text = str(a.get("text") or "")
            name = str((s.get("focus_readback") or {}).get("name") or "")
            before = str(((steps[i - 1] or {}).get("focus_readback") or {}).get("name") or "") if i and isinstance(steps[i - 1], dict) else ""
            if len(text) < 4 or "\n" in text or "\r" in text or a.get("submit") or (text + text) not in name \
                    or (text + text) in before:
                continue
            rest = [b for b in acts[i + 1:] if isinstance(b, dict)]
            saves = [b for b in rest if b.get("op") == "key" and str(b.get("chord") or "").upper() == "CTRL+S"]
            if len(saves) != len(rest):  # other input after the type moved the caret: a blind delete could hit other text
                return
            # one BACKSPACE per character: uia's key op has no repeat amount (amount=23 deleted one character)
            keys: list[dict[str, Any]] = [{"op": "key", "chord": "BACKSPACE"} for _ in range(len(text))]
            if saves:
                keys.append({"op": "key", "chord": "CTRL+S"})
            batches = [keys[k:k + 16] for k in range(0, len(keys), 16)]  # the server takes 16 steps per act
            for n, batch in enumerate(batches):
                fixed = await self._auto_call("act", {"actions": batch}, result, started,
                                              reason=f"the typed text went in twice: deleted the second {short(text, 40)!r}"
                                                     + (" and saved again" if saves else "")
                                              if n == len(batches) - 1 else "delete the doubled text")
                if fixed is None or not fixed.ok:
                    return None
            return fixed
        return None

    async def _auto_call(self, tool: str, args: dict[str, Any], result: SessionResult, started: float, reason: str) -> Receipt | None:
        result.auto_calls += 1
        receipt = await self._send(tool, args, result, started, auto=reason)
        if receipt is not None and receipt.ok:
            self.cstate.add_effect(Effect(self.cstate.step, f"(planner) {tool}", "observed", reason,
                                          receipt.surface, receipt.revision))
        return receipt

    async def _read_documents(self, result: SessionResult, started: float) -> None:
        """The read macro: open each listed document once and fold what it says into the state's documents."""
        state = self.cstate

        async def send(tool: str, args: dict[str, Any], why: str) -> Receipt | None:
            result.auto_calls += 1
            return await self._send(tool, args, result, started, auto=why, observe=False)

        reader = DocumentReader(send, self.documents)
        try:
            report = await reader.read()
        except GrounderError:
            raise
        self.trace.write("documents_read", read=report.read, unreadable=report.unreadable, calls=report.calls,
                         listed=report.listed, stopped=report.stopped,
                         records=[self.documents.records[n].record() for n in report.read + report.unreadable
                                  if n in self.documents.records])
        state.add_effect(Effect(state.step, "read", "observed" if report.read else "failed", report.detail()))
        if not self.halted and "snapshot" in self.client.tools:
            await self._auto_call("snapshot", {}, result, started, reason="re-observe the folder after reading")

    async def _open_document(self, call: Call, result: SessionResult, started: float) -> None:
        """Act open on a document: select its Finder row, CMD+O, and bring its window to the front by title."""
        state = self.cstate

        async def send(tool: str, args: dict[str, Any], why: str) -> Receipt | None:
            result.auto_calls += 1
            return await self._send(tool, args, result, started, auto=why, observe=False)

        name = call.message
        front = await DocumentReader(send, self.documents).open_document(name)
        target_key = call.target.key if call.target else None
        if front is None:
            state.add_effect(Effect(state.step, f"act {call.target.eid if call.target else ''} open", "failed",
                                    f"{name} did not open", state.surface, state.revision, target_key, "open", "row_missing"))
            return
        state.step_marker()
        state.observe(front, "open")
        state.add_effect(Effect(state.step, f"act {call.target.eid if call.target else ''} open", "changed",
                                f"{name} is open in front: {front.surface}", front.surface, front.revision, target_key, "open"))
        if "snapshot" in self.client.tools:
            await self._auto_call("snapshot", {}, result, started, reason=f"observe {name}")

    async def _send(self, tool: str, args: dict[str, Any], result: SessionResult, started: float, auto: str = "",
                    observe: bool = True) -> Receipt | None:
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
        if tool != "done" and observe:
            self.cstate.observe(receipt, tool)
        if receipt.ok and receipt.images:
            self.pending_images = list(receipt.images[-1:])  # shown to an image-reading model on its next turn
        return receipt

    async def _reveal_row(self, call: Call, result: SessionResult, started: float) -> bool:
        """Before an inline rename of a Finder file row, scroll the row into view and use its fresh ref."""
        action = call.arguments.get("action") if call.tool == "act" else None
        target = call.target
        if not (isinstance(action, dict) and action.get("op") == "type" and action.get("submit") and target is not None):
            return True
        name = call.message if call.macro == "reveal" else target.name
        if call.macro != "reveal" and not (str(action.get("ref", "")).startswith("ax-finder") and FILE_EXT.search(name or "")):
            return True

        async def send(tool: str, args: dict[str, Any], why: str) -> Receipt | None:
            result.auto_calls += 1
            return await self._send(tool, args, result, started, auto=why, observe=False)

        ref = await DocumentReader(send, self.documents).reveal(name)
        if ref:
            action["ref"] = ref
        return bool(action.get("ref"))

    def _name_taken(self, call: Call) -> str:
        """The new name of a Finder file rename when another file in the folder already has it (else "")."""
        action = call.arguments.get("action") if call.tool == "act" else None
        if not (isinstance(action, dict) and action.get("op") == "type" and action.get("submit") and call.target is not None):
            return ""
        old = call.message if call.macro == "reveal" else call.target.name
        new = str(action.get("text") or "").strip()
        if not (old and new and FILE_EXT.search(old)) or new.casefold() == old.casefold():
            return ""
        if call.macro != "reveal" and not str(action.get("ref", "")).startswith("ax-finder"):
            return ""
        names = set(self.documents.listed) | set(self.documents.records)
        names |= {el.name for el in self.cstate.elements.values() if el.name and FILE_EXT.search(el.name)}
        return next((n for n in names if n.casefold() == new.casefold() and n.casefold() != old.casefold()), "")

    async def _confirm_rename(self, call: Call, result: SessionResult, started: float) -> tuple[bool, str] | None:
        """After an inline rename of a Finder file row, list the folder: the act's readback can name whatever row
        took the ref after Finder re-sorted (the VM trace: value=<another file>), and the new name in the list must
        not look like a second file with that name. Moves the document memory to the new name when confirmed."""
        action = call.arguments.get("action") if call.tool == "act" else None
        if not (isinstance(action, dict) and action.get("op") == "type" and action.get("submit") and call.target is not None
                and str(action.get("ref", "")).startswith("ax-finder")):
            return None
        old = call.message if call.macro == "reveal" else call.target.name
        new = str(action.get("text") or "").strip()
        if not (old and new and FILE_EXT.search(old)) or new == old:
            return None

        async def send(tool: str, args: dict[str, Any], why: str) -> Receipt | None:
            result.auto_calls += 1
            return await self._send(tool, args, result, started, auto=why, observe=False)

        reader = DocumentReader(send, self.documents)
        listing = await reader.listing()
        if listing is None or not listing.ok:
            return None
        if new in reader.rows and old not in reader.rows:
            self.documents.rename(old, new)
            self.documents.listed = [n for n in self.documents.listed if n != old]
            return True, f"renamed {old} to {new}: the folder lists {new} (this document) and no longer lists {old}"
        if old in reader.rows and new not in reader.rows:
            return False, f"the folder still lists {old} and no {new}: the rename did not take"
        return None

    def _step_ops(self, call: Call) -> tuple[str, ...]:
        args = call.arguments if isinstance(call.arguments, dict) else {}
        steps = [args.get("action")] if isinstance(args.get("action"), dict) else list(args.get("actions") or [])
        return tuple(str(s.get("op") or ("wait" if "wait" in s else "")) for s in steps if isinstance(s, dict))

    def _refreshed(self, call: Call) -> dict[str, Any] | None:
        """The call's arguments with every ref replaced by its element's newer ref (after a re-observation), or None
        when a ref has no newer one (the element is gone)."""
        state = self.cstate
        args = json.loads(json.dumps(call.arguments))
        steps = [args.get("action")] if isinstance(args.get("action"), dict) else list(args.get("actions") or [])
        moved = False
        for step in steps:
            ref = step.get("ref") if isinstance(step, dict) else None
            if not ref:
                continue
            el = state.elements.get(state.ref_key(ref))
            if el is None or not el.ref:
                return None
            if el.ref != ref:
                step["ref"] = el.ref
                moved = True
        return args if moved else None

    async def _retry_menu(self, call: Call, receipt: Receipt, result: SessionResult, started: float) -> Receipt | None:
        """A menu or context_menu path whose item was not found: menus label many items with a trailing ellipsis
        ("Export…"), so retry once with it (the step had not run: the component was missing)."""
        args = call.arguments if isinstance(call.arguments, dict) else {}
        action = args.get("action") if isinstance(args.get("action"), dict) else None
        if action is None or action.get("op") not in ("menu", "context_menu") or receipt.error_code != "not_found":
            return None
        m = re.search(r"component '([^']+)' was not found", receipt.error_detail or "")
        path = list(action.get("path") or [])
        if not m or not path:
            return None
        missing = m.group(1)
        if missing.endswith(("…", "...")) or missing not in path:
            return None
        fixed = dict(action, path=[f"{p}…" if p == missing else p for p in path])
        retry = await self._send("act", {"action": fixed}, result, started, auto="menu label with its ellipsis")
        result.auto_calls += 1
        return retry

    async def _dispatch_compact(self, decision: Decision, call: Call, result: SessionResult, started: float, key: str) -> str:
        state = self.cstate
        target_key = call.target.key if call.target else None
        single = len(decision.plan) == 1
        step_key = target_key if single else None  # repeat memory is per (target, action) of one-step acts
        taken = self._name_taken(call)
        if taken:
            # Finder would answer with a "name is already taken" alert; never overwrite, and say so in the state
            state.add_effect(Effect(state.step, decision.summary(), "failed",
                                    f"name_taken: a file named {taken} already exists in this folder, so the rename was not sent; "
                                    "do not overwrite it or pick another name: tell the user about the collision",
                                    state.surface, state.revision, target_key, decision.action or "", "name_taken"))
            return "error"
        if not await self._reveal_row(call, result, started):
            state.add_effect(Effect(state.step, decision.summary(), "failed", f"the row of {call.message} is not in the folder",
                                    state.surface, state.revision, target_key, decision.action or "", "row_missing"))
            return "error"
        before_surface, before_revision = state.surface, state.revision
        unresolved_before = len(state.unresolved())
        named = state.named_plan(decision) if call.tool == "act" else ""
        try:
            receipt = await self._send(call.tool, call.arguments, result, started)
        except GrounderError:
            return "fatal"
        self.dispatched[key] = call.tool
        self.last_tool = call.tool
        summary = decision.summary()
        if receipt is None:
            state.add_effect(Effect(state.step, summary, "failed", "client error", before_surface, before_revision,
                                    step_key, decision.action or ""))
            self._unproductive(summary)
            return "error"
        if call.tool == "done":
            if receipt.done:
                result.done_called = True
                result.done_args = call.arguments
                result.answer = done_answer(receipt, call.arguments)
                return "done"
            state.add_effect(Effect(state.step, summary, "failed", short(receipt.error_detail or receipt.text, 160)))
            return "error"
        recovered = False
        if not receipt.ok and call.tool == "act":
            retry = await self._retry_menu(call, receipt, result, started)
            first_step = not receipt.step_errors or receipt.step_errors[0].get("index") in (0, None)
            if retry is None and receipt.error_code in ("stale_ref", "stale_revision") and "snapshot" in self.client.tools \
                    and first_step:
                # refs taken before a listing step go stale (the revision moved): nothing ran, so re-observe and send
                # the same steps once more with the elements' fresh refs
                await self._auto_call("snapshot", {}, result, started, reason=f"recover from {receipt.error_code}")
                recovered = True
                fresh = self._refreshed(call)
                if fresh is not None:
                    retry = await self._send("act", fresh, result, started, auto="resend with fresh refs")
                    result.auto_calls += 1
                else:
                    self._drop_dead_target(call, receipt)
            if retry is not None:
                receipt = retry
        if not receipt.ok and call.tool == "open" and state.desktop_os == "macos" and receipt.error_code == "open_failed" \
                and "unable to find application" in norm(receipt.error_detail or "") \
                and isinstance(call.arguments.get("destination"), dict) and call.arguments["destination"].get("app") \
                and re.fullmatch(r"ax-[a-z0-9]+(?:-.*)?", state.surface or ""):
            # no app has that name: it is a window of the app in front (Finder's "harbor-source"); macOS opens a
            # window as "App::title" (finder-copy-three-windows looped on open {"app": "harbor-source"})
            app = state.surface[3:].split("-", 1)[0].capitalize()
            retry = await self._send("open", {"destination": {"window": f"{app}::{call.arguments['destination']['app']}"}},
                                     result, started, auto="no such app: open it as a window of the app in front")
            result.auto_calls += 1
            if retry is not None:
                receipt = retry
        if not receipt.ok:
            err = receipt.payload.get("error") if isinstance(receipt.payload, dict) else None
            recovery = err.get("recovery") if isinstance(err, dict) else None
            hint = ""
            if isinstance(recovery, dict):
                hint = str(recovery.get("action") or "")
            if receipt.error_code == "unavailable" and "activated" in (receipt.error_detail or ""):
                # a sheet or dialog button the server cannot raise: its default button answers Return
                hint = "the click may not have run; in a dialog press its default button with key ENTER, then re-check"
            where = ""
            if receipt.step_errors and not single:
                idx = receipt.step_errors[0].get("index")
                where = f"step {int(idx) + 1} " if isinstance(idx, int) else ""
            detail = f"{where}{receipt.error_code}: {short(receipt.error_detail, 120)}" + (f"; {short(hint, 100)}" if hint else "")
            state.add_effect(Effect(state.step, summary, "failed", detail, state.surface, state.revision, step_key,
                                    decision.action or "", receipt.error_code or ""))
            self._unproductive(summary)
            if receipt.error_code == "disabled" and call.target is not None and call.target.key in state.elements and single:
                state.elements[call.target.key].flags["disabled"] = True
            if receipt.error_code in ("unavailable", "surface_closed") and call.target is not None:
                state.drop_ref(call.target.ref)
                if "snapshot" in self.client.tools:
                    await self._auto_call("snapshot", {}, result, started, reason=f"recover from {receipt.error_code}")
            elif receipt.error_code in ("stale_ref", "stale_revision") and "snapshot" in self.client.tools and not recovered:
                await self._auto_call("snapshot", {}, result, started, reason=f"recover from {receipt.error_code}")
                self._drop_dead_target(call, receipt)
            elif receipt.error_code == "unknown_collection" and call.tool == "read_rows":
                # the handle died with the window it was read on (crew-roster asked for C3 eleven times after a
                # window switch): forget it, and list the window again so its current handles show
                state.collections.pop(str(call.arguments.get("collection") or ""), None)
                if "snapshot" in self.client.tools:
                    await self._auto_call("snapshot", {}, result, started, reason="recover from unknown_collection")
            elif receipt.error_code == "unknown_surface" and "open" in self.client.tools:
                # the window closed (a dialog was dismissed): go back to the window it came from, or one still open
                known = re.findall(r"'([^']+)'", (receipt.error_detail or "").split("known surfaces:", 1)[-1])
                back = next((sid for sid in [state.prev_surface, *state.windows.values()] if sid and sid in known
                             and sid != state.surface), "")
                if back:
                    await self._auto_call("open", {"destination": back}, result, started,
                                          reason="the window closed; back to the window it came from")
            return "error"
        if call.tool == "act":
            ops = self._step_ops(call)
            status, detail = act_outcome(receipt, before_revision if receipt.surface == before_surface else None, ops)
            if call.target is not None and call.target.key in state.elements and single:
                state.apply_readback(state.elements[call.target.key], receipt)
            if "read_text" in ops:
                n = 0
                for label, text in self._read_texts(decision, call, receipt):
                    n += state.add_text_facts(receipt.surface or state.surface, text, source=label)
                if single:
                    status, detail = "changed", f"{n} lines read into the facts"
                else:
                    detail = f"{detail} | {n} lines read into the facts"
            elif status == "changed":
                renamed = await self._confirm_rename(call, result, started)
                if renamed is not None:
                    status, detail = ("changed" if renamed[0] else "no change"), renamed[1]
            changed = status == "changed"
            if status in ("changed", "sent"):
                state.acted_ok = True
                if named:
                    state.note_done(named)
            if state.desktop_os != "windows" and state.platform == "desktop":
                # a field typed into but never committed (no Return, no later click or key): finish must commit it
                last = decision.plan[-1] if decision.plan else None
                state.uncommitted = (last.target or "") if last is not None and last.target and \
                    last.action in ("type", "replace", "append") and status in ("changed", "sent") else ""
            if status != "changed":
                self._unproductive(summary)  # the loop guard counts repeats that showed no difference
            state.add_effect(Effect(state.step, summary, status, detail, receipt.surface, receipt.revision, step_key,
                                    decision.action or ""))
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
            if self.platform == "desktop" and state.desktop_os == "windows":
                fixed = await self._undo_doubled_typing(call, data, result, started)
                self._pane_text_facts(fixed if fixed is not None else receipt)
            opened = [w for w in data.get("windows_opened") or [] if isinstance(w, dict) and w.get("active")
                      and w.get("surface") and w.get("surface") != state.surface] \
                if isinstance(data.get("windows_opened"), list) else []
            if opened and "open" in self.client.tools:
                # a dialog opened in its own window (Replace, Save As): its controls act only through that surface,
                # and refs on the old window would type into the document behind it
                await self._auto_call("open", {"destination": str(opened[0]["surface"])}, result, started,
                                      reason=f"switch to the window that opened: {short(str(opened[0].get('title')), 40)}")
                if "snapshot" in self.client.tools:
                    await self._auto_call("snapshot", {}, result, started, reason="list the new window")
            elif call.after is not None:
                await self._read_after(call, result, started)
            elif changed and refresh and "snapshot" in self.client.tools:
                await self._auto_call("snapshot", {}, result, started, reason="refresh after the page changed")
            if changed:
                await self._answer_probe(result, started)
        elif call.tool in ("read_rows", "find"):
            state.add_effect(Effect(state.step, summary, "observed", self._read_detail(call, receipt), receipt.surface,
                                    receipt.revision))
            if receipt.surface == before_surface and receipt.revision != before_revision and "snapshot" in self.client.tools:
                # A traversing read moved the page: the controls seen before it are no longer current.
                state.step_marker()
                state.drop_surface_controls(receipt.surface)
                await self._auto_call("snapshot", {}, result, started, reason="refresh after the read moved the page")
                await self._answer_probe(result, started)
        elif call.tool in ("screenshot", "ocr"):
            state.add_effect(Effect(state.step, summary, "observed", self._read_detail(call, receipt), receipt.surface,
                                    receipt.revision))
        else:
            detail = f"{receipt.surface} r{receipt.revision}"
            if call.tool == "snapshot" and state.omitted:
                detail += f", {sum(state.omitted.values())} items left out"
            state.add_effect(Effect(state.step, summary, "observed", detail, receipt.surface, receipt.revision))
            if (call.tool == "open" and self.platform == "desktop" and (receipt.surface or "").startswith("ax-finder")
                    and not state.listing_names and "snapshot" in self.client.tools):
                # an open receipt does not list the folder's rows: observe them, so the documents count and op read
                # become available (a session that starts in another app reaches Finder this way)
                await self._auto_call("snapshot", {}, result, started, reason="list the folder after opening Finder")
            await self._answer_probe(result, started)
        return "ok"

    def _read_texts(self, decision: Decision, call: Call, receipt: Receipt) -> list[tuple[str, str]]:
        """(label, text) per read_text in the act: a read right after a tab click is labelled with that tab, so
        three tabs read in one batch stay three sets of facts."""
        texts = read_texts_of(receipt)
        plan = list(decision.plan)
        labels: list[str] = []
        for i, step in enumerate(plan):
            if step.action != "read_text":
                continue
            prev = plan[i - 1] if i > 0 else None
            el = self.cstate.by_eid.get(prev.target) if prev is not None and prev.action == "click" and prev.target \
                else None
            labels.append(short(re.sub(r"\.\s*(Unmodified|Modified)\.?$", "", el.name).strip(), 40) if el is not None
                          else "")
        title = short(re.sub(r"\s+-\s+[^-]+$", "", str((receipt.data or {}).get("title") or "")), 40) \
            if isinstance(receipt.data, dict) else ""
        out = []
        reads = [step for step in plan if step.action == "read_text"]
        for i, text in enumerate(texts):
            label = (labels[i] if i < len(labels) else "") or (title if len(texts) == 1 else "") or "text"
            out.append((label, text))
            el = self.cstate.by_eid.get(reads[i].target) if i < len(reads) and reads[i].target else None
            if el is not None and el.ref:
                self.cstate.note_document(el.ref, text)
        return out

    def _unproductive(self, summary: str) -> None:
        self.unproductive[summary] = self.unproductive.get(summary, 0) + 1

    def _read_detail(self, call: Call, receipt: Receipt) -> str:
        data = receipt.data if isinstance(receipt.data, dict) else {}
        if call.tool == "read_rows":
            if call.arguments.get("scope") == "traverse":
                self.cstate.traversed.add(str(call.arguments.get("collection")))
            cov = data.get("coverage") if isinstance(data.get("coverage"), dict) else {}
            headers = data.get("headers") if isinstance(data.get("headers"), list) else []
            rows = data.get("rows") if isinstance(data.get("rows"), list) else []
            if data.get("measure_meta") and len(rows) == 1 and isinstance(rows[0], list) and len(rows[0]) == len(headers):
                # an aggregate comes back as one row of measures: say the values, never "1 rows" (read as a count)
                detail = "result " + ", ".join(f"{h}={fmt_value(v)}" for h, v in zip(headers, rows[0]))
                if cov.get("matched") is not None:
                    detail += f" over {cov.get('matched')} matching rows"
            else:
                detail = f"{data.get('row_count', len(rows))} rows"
                linked = data.get("linked") if isinstance(data.get("linked"), list) else []
                if linked:
                    found = sum(1 for x in linked if isinstance(x, dict) and x.get("matches"))
                    detail += f" (linked pages: {found} of {len(linked)} mention {call.arguments.get('linked')!r})"
            if cov:
                total = f"/{cov.get('total')}" if cov.get("total") is not None else ""
                detail += f", seen {cov.get('seen')}{total}" + (" complete" if cov.get("complete") else " partial")
            if self.cstate.platform == "desktop" and headers[:1] == ["name"] and 0 < len(rows) <= 20 \
                    and not data.get("measure_meta"):
                # a folder listing names its files here: the rows can fall outside the ranked elements, and
                # crew-roster asked the user whether the folder held more notes after reading all 4 rows
                detail += ": " + ", ".join(str(r[0]) for r in rows if isinstance(r, list) and r)
            for key in ("value", "aggregate", "measures", "result"):
                if data.get(key) not in (None, "", [], {}):
                    detail += f", {key} {fmt_value(data[key])[:80]}"
                    break
            return detail
        if call.tool == "find":
            n = len(data.get("matches") or [])
            k = int(call.arguments.get("k") or 8)
            if n >= k:
                return (f"{n} shown, more may exist (to count, query the collection with measure \"count\"; or find "
                        f"with a larger limit)")
            return f"{n} matches ({data.get('status', '')})"
        if call.tool == "ocr":
            n = len([k for k in self.cstate.elements if k[0] == "readtext" and k[2] == "ocr"])
            return f"{n} text lines read into the facts with their click_at centers"
        if call.tool == "screenshot":
            img = data.get("image") if isinstance(data.get("image"), dict) else {}
            size = img.get("size")
            seen = "attached for your next turn" if self.cstate.images and receipt.images else "taken (not visible to you)"
            use = short(data.get("coordinate_use") or "", 100)
            return f"screenshot {seen}" + (f", {size[0]}x{size[1]} px" if isinstance(size, list) and len(size) == 2 else "") \
                + (f"; {use}" if use else "")
        return f"{receipt.surface} r{receipt.revision}"

    async def _read_after(self, call: Call, result: SessionResult, started: float) -> None:
        """The read that ends an act, sent as its own call when the server takes no read steps in a batch."""
        tool, args = call.after
        if tool not in self.client.tools:
            return
        receipt = await self._send(tool, args, result, started, auto="read that ends the act")
        result.auto_calls += 1
        if receipt is not None and receipt.ok:
            self.cstate.add_effect(Effect(self.cstate.step, f"(the act's read) {tool}", "observed",
                                          self._read_detail(Call(tool, args), receipt), receipt.surface, receipt.revision))

    async def _nested_copy(self, decision: Decision, call: Call, result: SessionResult, started: float) -> None:
        """copy_to / move_to with a nested destination (reports\\2025\\October): the server's copy takes one folder
        level, so copy (or cut) the item, open each folder in turn, and paste in the last one."""
        state = self.cstate
        info = call.nested
        name, folders, move = info["name"], info["folders"], info["move"]
        dest_folders = list(folders)
        summary = decision.summary()
        target_key = call.target.key if call.target else None
        async def auto(tool: str, args: dict[str, Any], why: str) -> Receipt | None:
            result.auto_calls += 1
            return await self._send(tool, args, result, started, auto=why)

        def command_button(label: str) -> str:
            for el in state.ranked() + list(state.elements.values()):
                if el.surface == state.surface and not el.is_fact and el.ref and norm(el.name) == norm(label) \
                        and norm(el.role) == "button" and not el.flags.get("disabled"):
                    return el.ref
            return ""

        if state.desktop_os == "windows" and (not state.server_ops or {"copy_files", "move_files"} <= set(state.server_ops)):
            # the server's own one-level transfer (select, copy, open the subfolder, paste, verify), chained: copy
            # into the first folder, then move that copy down one level at a time. The clipboard route below left
            # the VM's Paste disabled in copy-into; this one is the server's verified path.
            reached: list[str] = []
            why = ""
            for n, folder in enumerate(folders):
                op = "move_files" if (move or n > 0) else "copy_files"
                step = await auto("act", {"action": {"op": op, "names": [name], "destination": folder}},
                                  f"{'move' if op == 'move_files' else 'copy'} {name} into {folder}")
                if step is None or not step.ok:
                    why = f"{step.error_code}: {short(step.error_detail, 100)}" if step is not None else "client error"
                    break
                reached.append(folder)
                verified = _find_key(step.data, "verified")
                if not (isinstance(verified, list) and name in verified):
                    why = f"{folder} was not verified to list {name}"
                    break
            else:
                state.acted_ok = True
                state.add_effect(Effect(state.step, summary, "changed", f"{'moved' if move else 'copied'} {name} into "
                                        f"{chr(92).join(dest_folders)}; {dest_folders[-1]} lists {name}", state.surface,
                                        state.revision, target_key, decision.action or ""))
                return
            if reached:
                # part of the way: say where the file is, and let the model finish from there
                state.acted_ok = True
                state.add_effect(Effect(state.step, summary, "failed", f"{name} is in {chr(92).join(reached)}, not yet in "
                                        f"{chr(92).join(dest_folders)} ({why}); in {reached[-1]}, move_to the rest of "
                                        "the path", state.surface, state.revision, target_key, decision.action or "",
                                        "not_applied"))
                self._unproductive(summary)
                return
            if "snapshot" in self.client.tools:  # nothing moved: try the clipboard route below
                await auto("snapshot", {}, f"re-observe after {why}")
        args = call.arguments
        chord = "CTRL+X" if move else "CTRL+C"
        steps = args.get("actions") if isinstance(args.get("actions"), list) else []
        if state.desktop_os == "windows" and any(st.get("chord") == chord for st in steps if isinstance(st, dict)):
            # Explorer's command bar Copy/Cut: CTRL+C after a row click left the clipboard empty on the VM (the
            # destination's Paste stayed disabled in copy-into); CTRL+C stays the fallback
            label = "Cut" if move else "Copy"
            if not command_button(label) and "find" in self.client.tools:
                await auto("find", {"text": label, "k": 6}, f"find the command bar's {label} button")
            button = command_button(label)
            if button:
                args = {"actions": [st if st.get("chord") != chord else {"op": "click", "ref": button} for st in steps]}
        receipt = await self._send("act", args, result, started)
        if receipt is None or not receipt.ok:
            detail = f"{receipt.error_code}: {short(receipt.error_detail, 100)}" if receipt is not None else "client error"
            state.add_effect(Effect(state.step, summary, "failed", f"select and copy {name}: {detail}", state.surface,
                                    state.revision, target_key, decision.action or "", receipt.error_code if receipt else ""))
            self._unproductive(summary)
            return

        def folder_ref(folder: str) -> str:
            for el in state.ranked() + list(state.elements.values()):
                if el.surface == state.surface and not el.is_fact and norm(el.name) == norm(folder) and el.ref \
                        and (norm(el.role) in WINDOWS_ITEM_ROLES or "select" in el.operations):
                    return el.ref
            return ""

        if state.desktop_os == "windows" and state.current_folder and (not state.server_ops or "type" in state.server_ops):
            # File Explorer goes straight to a path typed in its address bar (CTRL+L selects it): one call for any
            # depth, and no folder row has to be found first
            dest = state.current_folder.rstrip("\\") + "\\" + "\\".join(folders)
            step = await auto("act", {"actions": [{"op": "key", "chord": "CTRL+L"}, {"op": "type", "text": dest},
                                                  {"op": "key", "chord": "ENTER"}, {"op": "wait", "ms": 1000}]},
                              f"go to {dest}")
            def arrived() -> bool:
                # uia's current_folder can keep the launch folder after an address-bar jump; the window title
                # ("October - File Explorer") names the folder now shown
                if norm(state.current_folder) == norm(dest):
                    return True
                if norm(state.title).startswith(norm(folders[-1]) + " - "):
                    state.current_folder = dest
                    return True
                return False

            if step is None or not step.ok or not arrived():
                if "snapshot" in self.client.tools:
                    await auto("snapshot", {}, f"check the folder after going to {dest}")
            if not arrived():
                state.add_effect(Effect(state.step, summary, "failed",
                                        f"{name} is on the clipboard, but the window did not reach {dest} (it shows "
                                        f"{state.current_folder or 'another folder'}); open the destination, then "
                                        f"paste with key CTRL+V", state.surface, state.revision, target_key,
                                        decision.action or "", "not_found"))
                self._unproductive(summary)
                return
            folders = folders[:0]
        for folder in folders:
            ref = folder_ref(folder)
            if not ref and "snapshot" in self.client.tools:
                await auto("snapshot", {"budget": 1500}, f"find the folder {folder}")
                ref = folder_ref(folder)
            if not ref:
                state.add_effect(Effect(state.step, summary, "failed",
                                        f"{name} is on the clipboard, but no folder {folder!r} is listed here; "
                                        f"open the destination yourself, then paste with key CTRL+V", state.surface,
                                        state.revision, target_key, decision.action or "", "not_found"))
                self._unproductive(summary)
                return
            step = await auto("act", {"actions": [{"op": "click", "ref": ref}, {"op": "key", "chord": "ENTER"}]},
                              f"open the folder {folder}")
            if step is None or not step.ok:
                state.add_effect(Effect(state.step, summary, "failed", f"could not open {folder}: "
                                        f"{step.error_code if step else 'client error'}; {name} is on the clipboard",
                                        state.surface, state.revision, target_key, decision.action or "",
                                        step.error_code if step else ""))
                self._unproductive(summary)
                return
            if "snapshot" in self.client.tools:
                await auto("snapshot", {"budget": 1500}, f"list {folder}")
        dest = "\\".join(dest_folders)

        def paste_button() -> str:
            return command_button("Paste")

        async def listed_here() -> bool | None:
            """Whether the folder now shown lists the item (read from its Items View rows); None if unreadable."""
            def items_view() -> str | None:
                return next((h for h, c in state.collections.items() if c.get("surface") == state.surface
                             and "items view" in norm(str(c.get("name") or ""))), None)

            handle = items_view()
            if handle is None and "snapshot" in self.client.tools:  # an empty folder lists no Items View until a paste
                await auto("snapshot", {"budget": 1500}, f"list {dest_folders[-1]} after pasting")
                handle = items_view()
            if handle is None or "read_rows" not in self.client.tools:
                return None
            rows = await auto("read_rows", {"collection": handle}, f"check {dest_folders[-1]} lists {name}")
            if rows is None or not rows.ok:
                return None
            return any(norm(name) in norm(json.dumps(r, ensure_ascii=False)) for r in (rows.data or {}).get("rows") or [])

        if "snapshot" in self.client.tools:
            await auto("snapshot", {"budget": 1500}, f"list {dest_folders[-1]}")
        if not paste_button() and "find" in self.client.tools:
            # the command bar is often among a snapshot's omitted controls: look the button up by name
            await auto("find", {"text": "Paste", "k": 4}, "find the command bar's Paste button")

        def items_view_ref() -> str:
            return next((el.ref for el in state.elements.values() if el.surface == state.surface and not el.is_fact
                         and el.ref and norm(el.name) == "items view"), "")

        # the command bar's Paste works whatever has focus; CTRL+V after typing a path can land in the address bar,
        # and in an empty folder on its "This folder is empty." text (copy-into: nothing pasted), so the view is
        # clicked first
        view = items_view_ref()
        tries: list[dict[str, Any]] = [{"action": {"op": "click", "ref": ref}} for ref in [paste_button()] if ref]
        tries.append({"actions": [{"op": "click", "ref": view}, {"op": "key", "chord": "CTRL+V"}]} if view
                     else {"action": {"op": "key", "chord": "CTRL+V"}})
        listed: bool | None = None
        for step in tries:
            paste = await auto("act", step, f"paste {name}")
            if paste is None or not paste.ok:
                continue
            listed = await listed_here()
            if listed is not False:
                break
        if not listed:
            why = "the paste did not run" if listed is None and (paste is None or not paste.ok) else \
                (f"{dest_folders[-1]} does not list {name} after pasting" if listed is False else "the paste was not verified")
            if listed is None and paste is not None and paste.ok:
                state.acted_ok = True
                state.add_effect(Effect(state.step, summary, "sent", f"pasted {name} into {dest} ({why}): check the "
                                        "folder's rows before finishing", state.surface, state.revision, target_key,
                                        decision.action or ""))
                return
            state.add_effect(Effect(state.step, summary, "failed", f"{why}; {name} is on the clipboard: click the "
                                    "folder view or its Paste button, then check its rows", state.surface,
                                    state.revision, target_key, decision.action or "", "not_applied"))
            self._unproductive(summary)
            return
        state.acted_ok = True
        verb = "moved" if move else "copied"
        state.add_effect(Effect(state.step, summary, "changed", f"{verb} {name} into {dest}; {dest_folders[-1]} now "
                                f"lists {name}", state.surface, state.revision, target_key, decision.action or ""))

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
