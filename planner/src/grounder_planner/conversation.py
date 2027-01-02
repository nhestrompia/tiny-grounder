"""Multi-turn conversation over one persistent MCP client.

A ``Conversation`` takes utterances one at a time and keeps what a spoken session needs between them:

* the goal history and the constraints carried forward (``utterance.merge``): "Actually, the one from
  November" keeps "hosting";
* conversational references: "it" is the file an earlier turn found (or renamed);
* every action already delivered to the server, so a correction or a stop can say what really happened.

Each utterance becomes one or more ``PlannerSession`` runs on the same client:

* **Correction** (mid-turn, through ``interrupt``): the gate stops the running session before its next dispatch,
  the in-flight generation is aborted, the constraints are merged deterministically, the current state is
  observed again, and a fresh session continues under the merged goal. Nothing decided for the old goal is sent.
* **Stop** (``stop`` or a ``StopController`` listener): the gate blocks any further dispatch and the generation
  is cancelled. The report separates queued work that was cancelled from actions already sent; when an action
  was delivered, the outcome is observed before anything is said about it.
* **Focus change**: when a receipt shows the surface the refs belong to is no longer in front, the next
  mutating call is not sent; the surface is observed again and the fresh receipt goes back to the model.
* **Confirmation**: rename, delete, send, overwrite and move need an utterance that asked for them (or a
  "yes" to a confirmation question). An unrequested one is held back and the turn ends with the question.

Only ``GoalWriter`` may call the model, and only to phrase a merged goal; its wording must keep every
constraint or the deterministic template is used.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Callable

from .client import Receipt, parse_receipt
from .documents import MONTH_INDEX, DocumentMemory, Selection
from .providers.base import Provider, ProviderError, ToolCall
from .session import Limits, PlannerSession, SessionResult, Trace
from .platforms import split_platform
from .utterance import CONSEQUENTIAL, Constraints, Parsed, goal_text, merge, parse, references_in

READ_ONLY_TOOLS = frozenset({"snapshot", "find", "read_rows", "context", "ocr", "screenshot", "surfaces", "done", "wait_for"})
READ_ONLY_OPS = frozenset({"read_text", "scroll", "hover", "focus", "select", "select_files", "expand"})
RENAME_COMMAND = re.compile(r"^\s*rename(?:\s+(?:item|file|folder))?(?:\s*(?:\.\.\.|…))?\s*$", re.I)
MOVE_COMMAND = re.compile(
    r"^\s*move(?:\s+item)?\s+(?:here|to(?:\s+(?:folder|window))?)(?:\s*(?:\.\.\.|…))?\s*$", re.I)
DESTRUCTIVE_LABEL = (
    (re.compile(r"^\s*(move to (the )?(trash|recycle bin|wastebasket)|delete|erase|remove)\b", re.I), "delete"),
    (re.compile(r"^\s*send\b", re.I), "send"),
    (re.compile(r"^\s*(replace|overwrite)\b", re.I), "overwrite"),
    (MOVE_COMMAND, "move"),
)
FILE_LABEL = re.compile(r"\.\w{1,5}$")
TYPED_FILE_NAME = re.compile(r"^[^\n$]{1,200}\.[A-Za-z][A-Za-z0-9]{1,4}$")  # "report.pdf", not "$84.30"
_CHORD_SYMBOLS = {"⌘": "cmd", "⌥": "option", "⇧": "shift", "⌃": "ctrl", "⌫": "backspace", "⌦": "delete"}
_CHORD_ALIASES = {"command": "cmd", "meta": "cmd", "super": "cmd", "control": "ctrl", "ctl": "ctrl",
                  "opt": "option", "alt": "option", "del": "delete"}


def act_steps(args: dict[str, Any]) -> list[dict[str, Any]]:
    steps: Any = args.get("actions")
    if steps is None:
        steps = args.get("action")
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except json.JSONDecodeError:
            return []
    if isinstance(steps, dict):
        steps = [steps]
    if not isinstance(steps, list) and "op" in args:
        steps = [args]
    return [s for s in steps or [] if isinstance(s, dict)]


def is_mutating(name: str, args: dict[str, Any]) -> bool:
    if name in READ_ONLY_TOOLS:
        return False
    if name == "act":
        ops = {str(s.get("op") or "") for s in act_steps(args)}
        return bool(ops - READ_ONLY_OPS)
    return True


@dataclass(frozen=True)
class Effect:
    kind: str  # rename | delete | send | overwrite | move
    ref: str = ""
    label: str = ""  # what the ref showed (the old file name for a rename)
    value: str = ""  # the new name, the destination ...


def _label_for(ref: str, labels: dict[str, str]) -> str:
    label = labels.get(ref, "")
    if not FILE_LABEL.search(label):
        # Finder list rows are labelled by their size; the file name is the row's next node (axN -> axN+1)
        m = re.match(r"(.*:ax)(\d+)$", ref)
        neighbour = labels.get(f"{m.group(1)}{int(m.group(2)) + 1}", "") if m else ""
        label = neighbour if FILE_LABEL.search(neighbour) else label
    return label


def _chord_strokes(chord: str) -> list[list[str]]:
    text = str(chord or "").strip().casefold()
    for symbol, token in _CHORD_SYMBOLS.items():
        text = text.replace(symbol, f" {token} ")
    strokes = []
    for raw in re.split(r"\s+", text):
        parts = [part for part in raw.replace("+", " ").split() if part]
        if parts:
            strokes.append([_CHORD_ALIASES.get(part, part) for part in parts])
    return strokes


def _effect_state(state: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"file": "", "file_ref": "", "rename": None, "clipboard": "", "clipboard_file": "",
                           "last_op": ""}
    if isinstance(state, dict):
        for key in ("file", "file_ref", "clipboard", "clipboard_file", "last_op"):
            out[key] = str(state.get(key) or "")
        pending = state.get("rename")
        out["rename"] = dict(pending) if isinstance(pending, dict) else None
    return out


def _effects_with_state(name: str, args: dict[str, Any], labels: dict[str, str],
                        state: dict[str, Any] | None = None) -> tuple[list[Effect], dict[str, Any]]:
    st = _effect_state(state)
    effects: list[Effect] = []
    if name != "act":
        if name in ("move_files", "delete", "trash", "send"):
            effects.append(Effect("move" if name == "move_files" else ("send" if name == "send" else "delete")))
        return effects, st
    last_file, last_ref = st["file"], st["file_ref"]
    pending, clipboard, clipboard_file = st["rename"], st["clipboard"], st["clipboard_file"]
    last_op = st["last_op"]
    for step in act_steps(args):
        op = str(step.get("op") or "")
        prev_op, last_op = last_op, op
        ref = str(step.get("ref") or "")
        label = _label_for(ref, labels)
        is_file = bool(FILE_LABEL.search(label))
        if is_file:  # clicking or typing on a file row selects that item for the chords that follow
            last_file, last_ref = label, ref
        elif op == "select_files":
            names = [str(name) for name in (step.get("names") or []) if str(name)]
            if names:
                last_file, last_ref = ",".join(names), ""
        if op == "rename":
            effects.append(Effect("rename", ref, label if is_file else last_file, str(step.get("name") or "")))
            pending = None
        elif op == "type":
            text = str(step.get("text") or "")
            if pending is not None and text:
                # A name typed after Rename menu/F2/RETURN commits the pending rename, with or without a ref.
                old_ref = str(pending.get("ref") or ref)
                old_label = str(pending.get("label") or (label if is_file else last_file))
                effects.append(Effect("rename", old_ref, old_label, text))
                pending = None
            elif step.get("submit") and ref and not ref.startswith("web-") and (
                    is_file or last_file or TYPED_FILE_NAME.search(text)):
                # an inline rename: the old name is the row's file name when known, else unknown (""); a web field that
                # submits a search like "strconv.Atoi" is never one
                effects.append(Effect("rename", ref, label if is_file else last_file, text))
            elif ref and not is_file:
                # typing into another app's field drops the file selection context so Ctrl+X/Delete stay ordinary edits
                last_file, last_ref = "", ""
        elif op == "move_files":
            effects.append(Effect("move", "", ",".join(step.get("names") or []), str(step.get("destination") or "")))
        elif op in ("menu", "context_menu", "select_option", "click"):
            texts = [label] if op == "click" else [*(step.get("path") or []), *(step.get("values") or [])]
            matched_command = False
            for text in texts:
                value = str(text or "")
                if RENAME_COMMAND.search(value):
                    old_ref = ref if is_file else last_ref
                    old_label = label if is_file else last_file
                    effects.append(Effect("rename", old_ref, old_label, ""))
                    pending = {"ref": old_ref, "label": old_label}
                    matched_command = True
                    break
                if op == "click" and is_file:
                    continue  # clicking a row whose file name starts with "Delete"/"Rename" is only a selection
                for pattern, kind in DESTRUCTIVE_LABEL:
                    if pattern.search(value):
                        effects.append(Effect(kind, ref, label if is_file else last_file, value))
                        matched_command = True
                        break
                if matched_command:
                    break
            if op in ("click", "select") and not is_file and not matched_command and label:
                last_file, last_ref = "", ""
        elif op == "key":
            for tokens in _chord_strokes(str(step.get("chord") or "")):
                mods, key = set(tokens[:-1]), tokens[-1]
                if "cmd" in mods and key in ("delete", "backspace"):
                    effects.append(Effect("delete", ref, label if is_file else last_file))
                elif key in ("delete", "del") and mods <= {"shift"} and (is_file or last_file):
                    # Windows Delete/Shift+Delete on a selected file; bare Delete in a text editor is an ordinary edit
                    effects.append(Effect("delete", ref or last_ref, label if is_file else last_file))
                elif key == "x" and mods == {"ctrl"} and (is_file or last_file):
                    effects.append(Effect("move", ref or last_ref, label if is_file else last_file, "cut"))
                    clipboard, clipboard_file = "cut", (label if is_file else last_file)
                elif key == "c" and mods in ({"ctrl"}, {"cmd"}) and (is_file or last_file):
                    clipboard, clipboard_file = "copy", (label if is_file else last_file)
                elif key == "v" and mods == {"ctrl"}:
                    if clipboard == "cut":
                        effects.append(Effect("move", ref, clipboard_file or last_file, "paste"))
                    clipboard, clipboard_file = "", ""
                elif key == "v" and mods == {"cmd", "option"}:
                    # Finder's Move Item Here (CMD+C then CMD+OPTION+V); CMD+X does nothing in Finder
                    effects.append(Effect("move", ref, clipboard_file or last_file, "move here"))
                    clipboard, clipboard_file = "", ""
                elif key == "f2" and (is_file or last_file):
                    old_ref, old_label = (ref, label) if is_file else (last_ref, last_file)
                    effects.append(Effect("rename", old_ref, old_label, ""))
                    pending = {"ref": old_ref, "label": old_label}
                elif key == "return" and (is_file or last_file):
                    # Finder's rename key; a rename only once a name is typed (so Return alone stays harmless),
                    # and the Return that commits a just-typed name does not open another rename.
                    if prev_op == "type":
                        pending = None
                    elif pending is None:
                        pending = {"ref": last_ref, "label": last_file}
                elif key in ("escape", "esc"):
                    pending = None
    st.update({"file": last_file, "file_ref": last_ref, "rename": pending, "clipboard": clipboard,
               "clipboard_file": clipboard_file, "last_op": last_op})
    return effects, st


def consequential_effects(name: str, args: dict[str, Any], labels: dict[str, str],
                          state: dict[str, Any] | None = None) -> list[Effect]:
    """The consequential effects a call would have, judged from its arguments, the labels its refs showed, and
    the selection/clipboard context left by earlier calls in the conversation."""
    return _effects_with_state(name, args, labels, state)[0]

def index_labels(receipt: Receipt, into: dict[str, str]) -> None:
    def walk(node: Any) -> None:
        if isinstance(node, dict):
            ref = node.get("ref")
            if isinstance(ref, str) and "op" not in node:  # skip action examples ({"op":"type","ref":..,"text":"text"})
                for key in ("label", "name", "title", "text", "value"):
                    value = node.get(key)
                    if isinstance(value, str) and value.strip():
                        into[ref] = value.strip()
                        break
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
    walk(receipt.payload)


def ref_surface(ref: str) -> str:
    return ref.split(":r", 1)[0] if ":r" in ref else ""


def call_refs(args: dict[str, Any]) -> list[str]:
    refs = []
    for step in act_steps(args):
        for key in ("ref", "to_ref"):
            if isinstance(step.get(key), str):
                refs.append(step[key])
    if isinstance(args.get("ref"), str):
        refs.append(args["ref"])
    return refs


def synthetic_receipt(tool: str, surface: str, code: str, detail: str, **extra: Any) -> Receipt:
    text = json.dumps({"surface": surface, "revision": 0, "error": {"code": code, "detail": detail, **extra}},
                      ensure_ascii=False)
    return parse_receipt(tool, text)


@dataclass
class Delivered:
    turn: int
    attempt: int
    tool: str
    args: dict[str, Any]
    ok: bool
    surface: str
    effects: list[Effect]
    sent_t: float
    done_t: float
    error_code: str = ""

    def describe(self) -> str:
        if self.effects:
            parts = []
            for index, e in enumerate(self.effects):
                if e.kind == "rename":
                    if not e.value and any(o.kind == "rename" and o.label == e.label and o.value
                                          for o in self.effects[index + 1:]):
                        continue  # the placeholder from opening the menu/rename key; the typed name says it
                    parts.append(f"renamed {e.label or 'an item'}" + (f" to {e.value}" if e.value else ""))
                elif e.kind == "move":
                    parts.append(f"moved {e.label} to {e.value}")
                else:
                    parts.append(f"{e.kind} ({e.label or e.value})")
            return "; ".join(parts)
        steps = act_steps(self.args)
        if steps:
            return ", ".join(f"{s.get('op')}" + (f" '{s['text']}'" if s.get("text") else "") for s in steps)
        return f"{self.tool} {json.dumps(self.args, ensure_ascii=False)[:120]}"

    def record(self) -> dict[str, Any]:
        out = asdict(self)
        out["effects"] = [asdict(e) for e in self.effects]
        out["description"] = self.describe()
        return out


@dataclass
class TurnState:
    index: int
    utterance: str
    parsed: Parsed
    constraints: Constraints
    authorized: set[str]
    started_t: float
    attempt: int = 0
    dispatched: int = 0
    mutations: int = 0
    effects: int = 0  # delivered actions with a consequential effect (rename, delete, save, ...)
    first_dispatch_t: float | None = None
    first_effect_t: float | None = None
    focus_reobserves: int = 0
    blocked: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class TurnReport:
    index: int
    utterance: str
    kind: str
    parsed: dict[str, Any]
    constraints: dict[str, Any]
    goals: list[dict[str, Any]]
    outcome: str  # answered | done | asked | blocked | needs_confirmation | stopped | declined | failed | no_op
    answer: Any  # what the checker reads: the done result, or the conversation's own reply text
    reply: str  # what is spoken
    attempts: list[dict[str, Any]] = field(default_factory=list)
    delivered: list[dict[str, Any]] = field(default_factory=list)
    cancelled: dict[str, Any] = field(default_factory=dict)
    stop: dict[str, Any] = field(default_factory=dict)
    corrections: list[str] = field(default_factory=list)
    confirmation: dict[str, Any] = field(default_factory=dict)
    focus_reobserves: int = 0
    blocked: list[dict[str, Any]] = field(default_factory=list)
    timing: dict[str, Any] = field(default_factory=dict)

    def record(self) -> dict[str, Any]:
        return asdict(self)


class ConversationGate:
    """``should_stop()`` for ``PlannerSession``: true once a stop, a correction or a held-back action is pending."""

    def __init__(self, conversation: "Conversation") -> None:
        self.conversation = conversation

    def should_stop(self) -> bool:
        return self.conversation.halted()


class GatedClient:
    """The ``GrounderClient`` the sessions see: same interface, plus confirmation, focus and delivery bookkeeping."""

    def __init__(self, inner: Any, conversation: "Conversation") -> None:
        self.inner = inner
        self.conv = conversation
        self.labels: dict[str, str] = {}
        self.front: str = ""  # the surface the latest receipt reports
        self.focus_lost: str = ""  # the surface whose refs focus moved away from, until it is observed again
        self.revisions: dict[str, int] = {}
        self.effect_state: dict[str, Any] = {}  # selected file, pending rename and file cut/copied for later calls

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    @property
    def tools(self) -> dict[str, Any]:
        return self.inner.tools

    def openai_tools(self) -> list[dict[str, Any]]:
        return self.inner.openai_tools()

    def _note(self, receipt: Receipt, targeted: str = "", explicit: str = "") -> None:
        """Track which surface is in front. ``targeted``: the surface a mutating call's refs belong to.
        ``explicit``: the surface a read named (a read of a named surface says nothing about focus)."""
        index_labels(receipt, self.labels)
        if not receipt.surface:
            return
        if isinstance(receipt.revision, int):
            self.revisions[receipt.surface] = receipt.revision
        data = receipt.data if isinstance(receipt.data, dict) else {}
        if explicit:
            if receipt.surface == explicit and self.focus_lost == explicit:
                self.focus_lost = ""  # its refs are fresh again
            return
        if targeted:
            if receipt.surface != targeted or data.get("focus_changed"):
                self.focus_lost = targeted
            else:
                self.focus_lost = ""
        elif self.focus_lost and receipt.surface == self.focus_lost:
            self.focus_lost = ""  # an observation brought the lost surface back to the front with fresh refs
        elif self.front and receipt.surface != self.front and not self.focus_lost:
            # an observation of "whatever is in front" came back from another surface: focus moved
            self.focus_lost = self.front
        self.front = receipt.surface

    async def observe(self, surface: str = "", reason: str = "") -> Receipt:
        args = {"surface": surface} if surface else {}
        tool = "snapshot" if "snapshot" in self.inner.tools else next(iter(t for t in ("context", "find") if t in self.inner.tools), "snapshot")
        receipt = await self.inner.call(tool, args)
        self.conv.trace.write("reobserve", reason=reason, surface=surface, ok=receipt.ok, kind=receipt.kind,
                              revision=receipt.revision, receipt=receipt.text)
        self._note(receipt, explicit=surface)
        if receipt.ok and surface and receipt.surface == surface:
            self.focus_lost = ""
        return receipt

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> Receipt:
        args = dict(arguments or {})
        conv = self.conv
        turn = conv.turn
        mutating = is_mutating(name, args)
        refs = call_refs(args)
        targeted = ref_surface(refs[0]) if refs else str(args.get("surface") or "")
        front_before = self.front
        if conv.stopped.is_set() and mutating:
            conv.trace.write("not_dispatched", reason="stopped", name=name, args=args)
            return synthetic_receipt(name, targeted, "stopped", "The user said stop; nothing further is sent.")
        effects, next_effect_state = _effects_with_state(name, args, self.labels, self.effect_state)
        if mutating and turn is not None:
            unauthorized = sorted({e.kind for e in effects} - turn.authorized)
            if unauthorized:
                turn.blocked.append({"tool": name, "args": args, "needs": unauthorized,
                                     "effects": [asdict(e) for e in effects]})
                conv.request_confirmation(unauthorized, effects, name, args)
                conv.trace.write("held_for_confirmation", name=name, args=args, needs=unauthorized)
                return synthetic_receipt(name, targeted, "needs_confirmation",
                                         f"Not sent: {', '.join(unauthorized)} needs the user's confirmation.")
            wrong = [e for e in effects if e.kind == "rename" and e.value and turn.constraints.new_name
                     and not name_matches(e.value, turn.constraints.new_name, e.label)]
            if wrong:
                turn.blocked.append({"tool": name, "args": args, "reason": "name_mismatch", "value": wrong[0].value})
                conv.trace.write("blocked_name", name=name, args=args, requested=turn.constraints.new_name)
                return synthetic_receipt(name, targeted, "name_mismatch",
                                         f"Not sent: the user asked for the name {turn.constraints.new_name!r} "
                                         f"(plus the original extension), not {wrong[0].value!r}.")
            referent = conv.refs.get("it") if isinstance(conv.refs.get("it"), str) else ""
            other = [e for e in effects if e.kind == "rename" and referent and FILE_LABEL.search(e.label or "")
                     and e.label.strip().casefold() != referent.strip().casefold()]
            if other:
                # The user authorized renaming the file the conversation found ("it"), not whichever row the model
                # picked: a rename of a different, known file is a wrong-target write and is never sent.
                turn.blocked.append({"tool": name, "args": args, "reason": "target_mismatch", "label": other[0].label})
                conv.trace.write("blocked_target", name=name, args=args, referent=referent, label=other[0].label)
                return synthetic_receipt(name, targeted, "target_mismatch",
                                         f"Not sent: the file to rename is {referent!r}, but this would rename "
                                         f"{other[0].label!r}. Select {referent!r} first.")
            if targeted and self.focus_lost == targeted:
                turn.focus_reobserves += 1
                conv.trace.write("focus_reobserve", name=name, args=args, surface=targeted, front=self.front)
                fresh = await self.observe(targeted, reason="focus_changed")
                note = ("Not sent: another window took focus after your refs were read, so they may be stale. "
                        "The surface was observed again; use the refs below.\n")
                return replace(fresh, text=note + fresh.text)
        if conv.before_dispatch is not None:
            conv.before_dispatch()  # the session runner's timing hooks fire here, as the call is about to go out
            if conv.halted():
                conv.trace.write("not_dispatched", reason="stopped" if conv.stopped.is_set() else "preempted",
                                 name=name, args=args)
                return synthetic_receipt(name, targeted, "not_sent", "Not sent: the user interrupted.")
        sent = time.perf_counter()
        if turn is not None:
            turn.dispatched += 1
            if turn.first_dispatch_t is None:
                turn.first_dispatch_t = sent
        receipt = await self.inner.call(name, args)
        done_t = time.perf_counter()
        if mutating:
            self._note(receipt, targeted=targeted)
        else:
            self._note(receipt, explicit=str(args.get("surface") or ""))
        if mutating:
            effects, next_effect_state = _effects_with_state(name, args, self.labels, self.effect_state)
            if front_before and receipt.surface and receipt.surface != front_before:
                # A different window/app is in front: its selection is not the old one; the clipboard still can be.
                next_effect_state["file"] = ""
                next_effect_state["file_ref"] = ""
                next_effect_state["rename"] = None
            if receipt.ok:
                self.effect_state = next_effect_state
        if mutating and turn is not None:
            item = Delivered(turn.index, turn.attempt, name, args, receipt.ok, receipt.surface or targeted, effects, sent,
                             done_t, receipt.error_code)
            conv.delivered.append(item)
            turn.mutations += 1
            if effects:
                turn.effects += 1
            if receipt.ok and turn.first_effect_t is None:
                turn.first_effect_t = done_t
        return receipt


GENERIC_DOC_TYPES = {"", "file", "files", "document", "documents", "item", "thing"}


def selection_for(c: Constraints) -> Selection:
    """What a find/rename request selects, from the merged constraints (not from the goal's wording)."""
    terms = [t for t in c.category if t]
    if c.doc_type.casefold() not in GENERIC_DOC_TYPES:
        terms.append(c.doc_type)
    month = MONTH_INDEX.get(c.month.casefold()[:3]) if c.month else None
    order = {"latest": "latest", "later": "latest", "earliest": "earliest", "earlier": "earliest"}.get(c.order, "")
    if not terms and not month:
        return Selection()
    return Selection(tuple(dict.fromkeys(t.casefold() for t in terms)), month, order)


def name_matches(value: str, requested: str, old_label: str = "") -> bool:
    v = value.strip().casefold()
    r = requested.strip().casefold()
    if v == r:
        return True
    ext = old_label.rsplit(".", 1)[-1].casefold() if "." in old_label else ""
    return bool(ext) and v == f"{r}.{ext}"


class ReobservedSession(PlannerSession):
    """A session whose first evidence is a fresh observation made by the conversation (after a correction)."""

    def __init__(self, *args: Any, preamble: Receipt | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.preamble = preamble

    def initial_messages(self) -> list[dict[str, Any]]:
        messages = super().initial_messages()
        if self.preamble is not None and self.preamble.ok:
            call_id = "reobserve_0"
            messages.append({"role": "assistant", "content": "", "tool_calls": [
                {"id": call_id, "type": "function", "function": {"name": self.preamble.tool, "arguments": "{}"}}]})
            messages.append({"role": "tool", "tool_call_id": call_id, "name": self.preamble.tool,
                             "content": self.preamble.text[: self.limits.result_chars]})
        return messages


class GoalWriter:
    """Phrases the goal. ``provider=None`` always uses the template; with a provider, a correction's goal is
    rewritten by the model and accepted only if it keeps every required term of the merged constraints."""

    SYSTEM = ("Rewrite the user's latest request as one clear instruction for a desktop agent. Keep every fact in "
              "'constraints' and the user's intent; do not add new facts. Reply with the instruction only.")

    def __init__(self, provider: Provider | None = None, max_tokens: int = 160) -> None:
        self.provider = provider
        self.max_tokens = max_tokens

    async def write(self, constraints: Constraints, parsed: Parsed, previous_goal: str, template: str,
                    cancel: threading.Event | None = None) -> tuple[str, str, float]:
        if self.provider is None or parsed.kind == "command" or not previous_goal:
            return template, "template", 0.0
        started = time.perf_counter()
        messages = [{"role": "system", "content": self.SYSTEM},
                    {"role": "user", "content": json.dumps({"previous_request": previous_goal, "latest_utterance": parsed.text,
                                                            "constraints": constraints.record()}, ensure_ascii=False)}]
        kwargs: dict[str, Any] = {"thinking": False}
        if cancel is not None:
            kwargs["cancel"] = cancel
        try:
            turn = await asyncio.to_thread(self.provider.chat, messages, [], **kwargs)
        except ProviderError:
            return template, "template_after_error", (time.perf_counter() - started) * 1000
        text = turn.content.strip().strip('"')
        missing = [t for t in constraints.required_terms() if t.casefold() not in text.casefold()]
        missing += ["-" + t for t in constraints.dropped_terms(text)]
        ms = (time.perf_counter() - started) * 1000
        if not text or missing:
            return template, "template_rejected_rewrite:" + ",".join(missing), ms
        # The template's safety clauses (ask when ambiguous, never overwrite) always stay.
        tail = template.split(". ", 1)[1] if ". " in template else ""
        return (text + (" " + tail if tail else "")), "model", ms


class Conversation:
    def __init__(self, client: Any, provider: Provider, *, platform: str = "desktop", limits: Limits | None = None,
                 trace: Trace | None = None, goal_writer: GoalWriter | None = None, default_location: str = "",
                 include_instructions: bool = True, turn_wall_seconds: float | None = None,
                 clock: Callable[[], float] = time.perf_counter, arm: str = "plain", max_elements: int = 40) -> None:
        if arm not in ("plain", "compact", "skills"):
            raise ValueError(f"unknown planner arm {arm!r}")
        self.arm = arm
        self.max_elements = max_elements
        self.raw_client = client
        self.provider = provider
        self.platform, self.desktop_os = split_platform(platform)
        self.limits = limits or Limits()
        self.trace = trace or Trace(None)
        self.goal_writer = goal_writer or GoalWriter(None)
        self.include_instructions = include_instructions
        self.turn_wall_seconds = turn_wall_seconds or self.limits.max_wall_seconds
        self.clock = clock
        self.constraints = Constraints(location=default_location)
        self.goal_history: list[dict[str, Any]] = []
        self.refs: dict[str, Any] = {}
        self.delivered: list[Delivered] = []
        self.reports: list[TurnReport] = []
        self.turn: TurnState | None = None
        self.stopped = threading.Event()
        self.cancel = threading.Event()
        self.stop_info: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._corrections: list[str] = []
        self._confirm: dict[str, Any] | None = None
        self.pending_confirmation: dict[str, Any] | None = None
        self.last_was_question = False
        self.gate = ConversationGate(self)
        self.client = GatedClient(client, self)
        # Called immediately before every call is forwarded to the server (after the session's own gate check):
        # the session runner fires timing hooks here.
        self.before_dispatch: Callable[[], None] | None = None
        self.generation_events: list[dict[str, Any]] = []
        # What documents said, kept for the whole conversation (the compact arm's read op fills it)
        self.documents = DocumentMemory()

    # -- signals from other threads --------------------------------------------------------------------

    def halted(self) -> bool:
        with self._lock:
            return self.stopped.is_set() or bool(self._corrections) or self._confirm is not None

    def stop(self, source: str = "key", text: str = "", trigger_t: float | None = None) -> None:
        """Block every further dispatch and abort the in-flight generation. Safe from any thread."""
        with self._lock:
            if self.stopped.is_set():
                return
            self.stopped.set()
            self.cancel.set()
            self.stop_info = {"source": source, "text": text, "trigger_t": trigger_t if trigger_t is not None else self.clock(),
                              "turn": self.turn.index if self.turn else None,
                              "dispatched_before": self.turn.dispatched if self.turn else 0}
        self.trace.write("stop", source=source, text=text)

    def stop_listener(self, event: Any) -> None:
        """A ``StopController`` listener: ``controller.add_listener(conversation.stop_listener)``."""
        self.stop(event.source, getattr(event, "text", ""), getattr(event, "trigger_t", None))

    def interrupt(self, text: str) -> str:
        """A new utterance while a turn runs. A stop stops; anything else is a correction to the running turn."""
        parsed = parse(text)
        if parsed.kind == "stop":
            self.stop("speech", text)
            return "stop"
        with self._lock:
            self._corrections.append(text)
            self.cancel.set()
        self.trace.write("interrupt", text=text, kind=parsed.kind)
        return "correction"

    def request_confirmation(self, kinds: list[str], effects: list[Any], tool: str, args: dict[str, Any]) -> None:
        with self._lock:
            if self._confirm is None:
                self._confirm = {"needs": kinds, "effects": [asdict(e) for e in effects], "tool": tool, "args": args}

    # -- turns -----------------------------------------------------------------------------------------

    async def say(self, text: str, *, heard_t: float | None = None) -> TurnReport:
        """Run one utterance to its end. ``heard_t`` is when its speech ended (for latency figures)."""
        started = heard_t if heard_t is not None else self.clock()
        awaiting_confirmation = self.pending_confirmation is not None
        parsed = parse(text, awaiting_confirmation=awaiting_confirmation, awaiting_answer=self.last_was_question)
        self.trace.write("utterance", index=len(self.reports), text=text, parsed=parsed.record())
        self.stopped.clear()
        self.cancel.clear()
        self.stop_info = {}
        if parsed.kind == "stop":
            report = self._report(parsed, self.constraints, [], "no_op", "Nothing is running.", "Nothing is running.", started)
            return self._finish(report)
        authorized = set(parsed.authorizes)
        if parsed.kind in ("yes", "no") and awaiting_confirmation:
            pending = self.pending_confirmation or {}
            self.pending_confirmation = None
            if parsed.kind == "no":
                reply = "OK, I won't do that. Nothing was changed."
                return self._finish(self._report(parsed, self.constraints, [], "declined", reply, reply, started))
            constraints = Constraints(**{**asdict(Constraints()), **pending["constraints"]})
            constraints = replace(constraints, category=tuple(constraints.category))
            authorized |= set(pending["needs"]) | set(pending.get("authorized", []))
        else:
            constraints = merge(self.constraints, parsed, self.refs)
        previous_goal = self.goal_history[-1]["goal"] if self.goal_history else ""
        context = self._context_lines(constraints, parsed)
        raw = text if parsed.kind == "command" or not previous_goal else f"{previous_goal}\nThe user then said: {text}"
        template = goal_text(constraints, raw=raw, context=context)
        goal, source, write_ms = await self.goal_writer.write(constraints, parsed, previous_goal, template, self.cancel)
        self.turn = TurnState(len(self.reports), text, parsed, constraints, authorized, started)
        goals = [{"goal": goal, "source": source, "write_ms": round(write_ms, 1), "constraints": constraints.record()}]
        self.goal_history.append({"turn": self.turn.index, **goals[0]})
        try:
            report = await self._execute(parsed, constraints, goal, goals, started)
        finally:
            self.turn = None
        return self._finish(report)

    def _session(self, goal: str, limits: Limits, preamble: Receipt | None) -> PlannerSession:
        """One attempt's session in the configured arm; both observe the conversation's gate and cancel event."""
        if self.arm == "skills":
            from .skills_session import SkillsSession

            return SkillsSession(self.client, self.provider, goal, self.platform, limits, self.trace,
                                 include_instructions=self.include_instructions, gate=self.gate, cancel=self.cancel,
                                 desktop_os=self.desktop_os, max_elements=self.max_elements)
        if self.arm == "compact":
            from .compact import CompactSession

            # the compact arm makes its own first observation, so a correction's re-observation needs no preamble
            c = self.turn.constraints if self.turn is not None else self.constraints
            return CompactSession(self.client, self.provider, goal, self.platform, limits, self.trace,
                                  include_instructions=self.include_instructions, max_elements=self.max_elements,
                                  gate=self.gate, cancel=self.cancel, desktop_os=self.desktop_os,
                                  documents=self.documents, selection=selection_for(c))
        return ReobservedSession(self.client, self.provider, goal, self.platform, limits, self.trace,
                                 include_instructions=self.include_instructions, gate=self.gate,
                                 cancel=self.cancel, preamble=preamble, desktop_os=self.desktop_os)

    def _context_lines(self, c: Constraints, parsed: Parsed) -> list[str]:
        lines = []
        mine = [d for d in self.delivered if d.ok and d.effects]
        if mine:
            lines.append("Already done earlier in this conversation: " + "; ".join(d.describe() for d in mine[-4:]) + ".")
        if c.action not in ("find", "rename"):
            known = []
            if self.refs.get("it"):
                known.append(f"the file found earlier is {self.refs['it']}")
            if self.refs.get("answer"):
                known.append(f"the previous answer was: {self.refs['answer']}")
            if known and parsed.reference:
                lines.append("From earlier in this conversation: " + "; ".join(known) + ".")
            if c.url and c.url not in parsed.text:
                lines.append(f"The site from earlier is {c.url}.")
        return lines

    async def _execute(self, parsed: Parsed, constraints: Constraints, goal: str, goals: list[dict[str, Any]],
                       started: float) -> TurnReport:
        assert self.turn is not None
        turn = self.turn
        attempts: list[dict[str, Any]] = []
        corrections: list[str] = []
        preamble: Receipt | None = None
        deadline = self.clock() + self.turn_wall_seconds
        result: SessionResult | None = None
        while True:
            remaining = max(5.0, deadline - self.clock())
            limits = replace(self.limits, max_wall_seconds=min(self.limits.max_wall_seconds, remaining))
            if not self.stopped.is_set():
                self.cancel.clear()
            session = self._session(goal, limits, preamble)
            result = await session.run()
            attempts.append({"attempt": turn.attempt, "outcome": result.outcome, "calls": result.calls,
                             "turns": result.turns, "first_dispatch_ms": result.first_dispatch_ms,
                             "wall_seconds": result.wall_seconds, "answer": result.answer,
                             "prompt_tokens": result.prompt_tokens, "cached_tokens": result.cached_tokens,
                             "prefill_tokens": result.prefill_tokens, "generated_tokens": result.generated_tokens})
            if self.stopped.is_set():
                return await self._stopped_report(parsed, constraints, goals, attempts, corrections, started, session)
            with self._lock:
                pending = list(self._corrections)
                self._corrections.clear()
            if pending:
                for text in pending:
                    corr = parse(text)
                    corrections.append(text)
                    constraints = merge(constraints, corr, self.refs)
                    if corr.authorizes:
                        turn.authorized |= set(corr.authorizes)
                turn.constraints = constraints
                turn.attempt += 1
                lines = self._context_lines(constraints, parsed)
                lines.append("The user corrected the request while you were working: earlier decisions are void and "
                             "the state may have changed. Work from the observation below.")
                template = goal_text(constraints, raw=goal + "\nThe user then said: " + " ".join(pending), context=lines)
                goal, source, write_ms = await self.goal_writer.write(constraints, corr, goal, template, None)
                goals.append({"goal": goal, "source": source, "write_ms": round(write_ms, 1), "constraints": constraints.record(),
                              "after_correction": pending})
                self.goal_history.append({"turn": turn.index, **goals[-1]})
                surface = self.client.front or ""
                preamble = await self.client.observe(surface, reason="correction")
                continue
            break
        assert result is not None
        self.constraints = constraints
        with self._lock:
            confirm, self._confirm = self._confirm, None
        if confirm is not None:
            effect = (confirm["effects"] or [{}])[0]
            what = effect.get("label") or "this item"
            question = (f"That step would {', '.join(confirm['needs'])} {what}"
                        + (f" ({effect.get('value')})" if effect.get("value") else "") + ". Should I go ahead?")
            self.pending_confirmation = {"needs": confirm["needs"], "constraints": constraints.record(),
                                         "authorized": sorted(turn.authorized), "goal": goal}
            self.last_was_question = True
            report = self._report(parsed, constraints, goals, "needs_confirmation", question, question, started,
                                  attempts=attempts, corrections=corrections)
            report.confirmation = confirm
            return report
        answer = result.done_args.get("result") if isinstance(result.done_args.get("result"), dict) else result.answer
        if result.outcome in ("asked", "stopped") and result.handback:
            # compact arm: an ask decision hands the question back (the clarifying turn); a stop decision is a refusal
            outcome = "asked" if result.outcome == "asked" else "blocked"
            reply = result.handback
            answer = {"asked": result.handback} if outcome == "asked" else {"blocked": result.handback}
            self._remember(constraints, answer, outcome)
            return self._report(parsed, constraints, goals, outcome, answer, reply, started, attempts=attempts,
                                corrections=corrections)
        if result.outcome == "done":
            reply = spoken_reply(result.answer, answer)
            if is_question(result.answer, answer):
                outcome = "asked"
            elif isinstance(answer, dict) and answer.get("completed") is True:
                outcome = "done"
            elif isinstance(answer, dict) and ("blocked" in answer or "not_found" in answer):
                outcome = "blocked"
            else:
                outcome = "answered"
        else:
            reply = f"I could not finish that ({result.outcome.replace('_', ' ')})."
            outcome = "failed"
            answer = answer if answer not in (None, "") else reply
        self._remember(constraints, answer, outcome)
        return self._report(parsed, constraints, goals, outcome, answer, reply, started, attempts=attempts,
                            corrections=corrections)

    def _remember(self, constraints: Constraints, answer: Any, outcome: str) -> None:
        text = answer_text(answer)
        found = references_in(text)
        self.last_was_question = outcome == "asked"
        renamed = [e for d in self.delivered if d.ok and self.turn and d.turn == self.turn.index for e in d.effects
                   if e.kind == "rename"]
        if renamed and outcome != "asked":
            ext = renamed[-1].label.rsplit(".", 1)[-1] if "." in renamed[-1].label else ""
            value = renamed[-1].value
            self.refs["it"] = value if not ext or value.casefold().endswith("." + ext.casefold()) else f"{value}.{ext}"
            if renamed[-1].label:
                self.documents.rename(renamed[-1].label, self.refs["it"])
        elif outcome == "asked":
            self.refs["candidates"] = found["files"]
        elif len(found["files"]) == 1:
            self.refs["it"] = found["files"][0]
        if found["amounts"]:
            self.refs["amount"] = found["amounts"][-1]
        if text and outcome != "failed":
            self.refs["answer"] = text[:300]

    async def _stopped_report(self, parsed: Parsed, constraints: Constraints, goals: list[dict[str, Any]],
                              attempts: list[dict[str, Any]], corrections: list[str], started: float,
                              session: PlannerSession) -> TurnReport:
        assert self.turn is not None
        turn = self.turn
        events = session.trace.events
        since = next((i for i in range(len(events) - 1, -1, -1) if events[i].get("type") == "session_start"), 0)
        tail = events[since:]
        cancelled_calls = [{"name": e.get("name"), "args": e.get("args")} for e in tail if e.get("type") == "not_dispatched"]
        generation_cancelled = any(e.get("type") == "generation_cancelled" for e in tail)
        sent = [d for d in self.delivered if d.turn == turn.index]
        stop = dict(self.stop_info)
        stop["handled_t"] = self.clock()
        stop["delivered_before_stop"] = len(sent)
        cancelled = {"generation": generation_cancelled, "calls": cancelled_calls,
                     "summary": ("cancelled the generation in progress" if generation_cancelled else "")
                     + (("; " if generation_cancelled else "") + f"{len(cancelled_calls)} queued call(s) not sent" if cancelled_calls else "")}
        if not sent:
            reply = "Stopped before making any change. Nothing was changed."
            answer = reply
        else:
            verified = await self._verify_after_stop(sent)
            stop["reobserved"] = verified
            reply = verified["reply"]
            answer = reply
        self.constraints = constraints
        self.last_was_question = False
        renamed = [e for d in sent if d.ok for e in d.effects if e.kind == "rename"]
        if renamed and stop.get("reobserved", {}).get("state") == "renamed":
            self.refs["it"] = stop["reobserved"].get("new_name") or renamed[-1].value
        report = self._report(parsed, constraints, goals, "stopped", answer, reply, started, attempts=attempts,
                              corrections=corrections)
        report.cancelled = cancelled
        report.stop = stop
        return report

    async def _verify_after_stop(self, sent: list[Delivered]) -> dict[str, Any]:
        """Observe the outcome of actions that were already sent, and phrase only what the observation shows."""
        renames = [(d, e) for d in sent for e in d.effects if e.kind == "rename"]
        surface = sent[-1].surface
        t0 = self.clock()
        if renames:
            delivered, effect = renames[-1]
            new_stem = re.sub(r"\.\w{1,5}$", "", effect.value.strip())
            old = effect.label
            new_hit = await self._find(new_stem, surface)
            old_hit = await self._find(old, surface) if old else None
            new_name = new_hit.get("name") if new_hit else ""
            state = "renamed" if new_hit and not old_hit else ("unchanged" if old_hit and not new_hit else "unclear")
            if state == "renamed":
                reply = (f"Stopped. The rename had already been sent and it went through: {old or 'the file'} is now "
                         f"{new_name or effect.value}. Nothing else was changed.")
            elif state == "unchanged":
                reply = f"Stopped. I had sent a rename, but {old} still has its old name, so nothing was changed."
            else:
                reply = (f"Stopped. I had already sent a rename of {old or 'the file'} to {effect.value}; I could not "
                         "confirm from the screen whether it took effect, so please check it.")
            return {"state": state, "new_name": new_name, "old_present": bool(old_hit), "reply": reply,
                    "ms": round((self.clock() - t0) * 1000, 1), "surface": surface}
        receipt = await self.client.observe(surface, reason="after_stop")
        what = "; ".join(d.describe() for d in sent)
        if not any(d.effects for d in sent):
            # only steps that look, select or switch windows went out: none of them renames, deletes, sends or overwrites
            reply = (f"Stopped. Only steps that change nothing had been sent ({what}), so nothing was changed."
                     + ("" if receipt.ok else " I could not read the screen afterwards to double-check."))
        else:
            reply = (f"Stopped. These steps had already been sent: {what}. I checked the screen afterwards"
                     + (", so please look at it to see their effect." if receipt.ok else ", but could not read it."))
        return {"state": "observed" if receipt.ok else "unobserved", "reply": reply, "ms": round((self.clock() - t0) * 1000, 1),
                "surface": surface}

    async def _find(self, text: str, surface: str) -> dict[str, Any] | None:
        if not text or "find" not in self.raw_client.tools:
            return None
        args = {"text": text}
        if surface:
            args["surface"] = surface
        receipt = await self.raw_client.call("find", args)
        self.trace.write("reobserve", reason="after_stop_find", text=text, ok=receipt.ok, receipt=receipt.text)
        if not receipt.ok:
            return None
        hits = [label for label in _labels_in(receipt.payload) if text.casefold() in label.casefold()]
        if not hits:
            return None
        exact = [h for h in hits if h.casefold() == text.casefold() or re.fullmatch(re.escape(text) + r"\.\w{1,5}", h, re.I)]
        return {"name": (exact or hits)[0]}

    def _report(self, parsed: Parsed, constraints: Constraints, goals: list[dict[str, Any]], outcome: str, answer: Any,
                reply: str, started: float, *, attempts: list[dict[str, Any]] | None = None,
                corrections: list[str] | None = None) -> TurnReport:
        turn = self.turn
        index = turn.index if turn else len(self.reports)
        now = self.clock()
        timing: dict[str, Any] = {"turn_ms": round((now - started) * 1000, 1)}
        if turn is not None:
            if turn.first_dispatch_t is not None:
                timing["to_first_dispatch_ms"] = round((turn.first_dispatch_t - started) * 1000, 1)
            if turn.first_effect_t is not None:
                timing["to_first_effect_ms"] = round((turn.first_effect_t - started) * 1000, 1)
        delivered = [d.record() for d in self.delivered if turn is not None and d.turn == turn.index]
        return TurnReport(index=index, utterance=parsed.text, kind=parsed.kind, parsed=parsed.record(),
                          constraints=constraints.record(), goals=goals, outcome=outcome, answer=answer, reply=reply,
                          attempts=attempts or [], delivered=delivered, corrections=corrections or [],
                          focus_reobserves=turn.focus_reobserves if turn else 0,
                          blocked=list(turn.blocked) if turn else [], timing=timing)

    def _finish(self, report: TurnReport) -> TurnReport:
        self.reports.append(report)
        self.trace.write("turn_end", **{k: v for k, v in report.record().items() if k not in ("goals",)})
        return report

    def record(self) -> dict[str, Any]:
        return {"turns": [r.record() for r in self.reports], "refs": self.refs,
                "delivered": [d.record() for d in self.delivered], "goal_history": self.goal_history}


def _labels_in(node: Any) -> list[str]:
    out: list[str] = []
    if isinstance(node, dict):
        for key in ("label", "name", "title", "text", "value"):
            value = node.get(key)
            if isinstance(value, str):
                out.append(value)
        for value in node.values():
            if isinstance(value, (dict, list)):
                out.extend(_labels_in(value))
    elif isinstance(node, list):
        for item in node:
            out.extend(_labels_in(item))
    elif isinstance(node, str):
        out.append(node)
    return out


def answer_text(answer: Any) -> str:
    if answer is None:
        return ""
    if isinstance(answer, dict):
        for key in ("answered", "blocked", "not_found", "asked", "question"):
            if key in answer:
                value = answer[key]
                return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return json.dumps(answer, ensure_ascii=False)
    return answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)


def is_question(value: Any, result: Any = None) -> bool:
    text = answer_text(value)
    return "?" in text or (isinstance(result, dict) and ("asked" in result or "question" in result))


def spoken_reply(value: Any, result: Any = None) -> str:
    if isinstance(result, dict) and result.get("completed") is True:
        return "Done."
    return answer_text(value).strip() or "Done."
