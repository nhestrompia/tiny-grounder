"""Compact planner state, rebuilt from the latest receipts on every step.

The full ref map lives here, outside the prompt. The prompt sees at most K salient elements under short,
session-stable ids (e1, e2, ...), each with its role, name, value/state and the compact actions that are legal
for it, plus the last three effects, the unresolved goal constraints, queryable collections and the legal ops.

Everything is derived from the documented receipt envelope (``surface``, ``revision``, ``kind``, ``data``, or
``error``); nothing here imports or assumes tiny-grounder internals beyond the field names receipts carry.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from urllib.parse import unquote
from dataclasses import dataclass, field
from typing import Any, Iterable

from .client import REF_PATTERN, SHORT_REF_PATTERN, Receipt
from .documents import DocumentMemory, Selection, finder_rows, fit_report, fits, selection_from_goal

# Compact action vocabulary -> server op. Every typing action states whether it replaces: "type" inserts at the
# caret (replace=false), "replace" overwrites the field (replace=true), "append" adds at the end; the *_submit forms
# press Return after. An empty "type" clears the field. "rename" is an inline rename (macOS: type replace+submit on
# the item ref; Windows: the server's rename op).
TYPE_ACTIONS = ("type", "replace", "append", "replace_submit")
REF_TYPE_ACTIONS = ("type", "replace", "append", "type_submit", "replace_submit")
TARGET_ACTIONS = ("click", "type", "replace", "append", "type_submit", "replace_submit", "replace_text", "select_option",
                  "set_checked", "select", "expand", "context_menu", "adjust", "focus", "scroll", "hover", "rename",
                  "read_text", "copy_to", "move_to")
GLOBAL_ACTIONS = ("key", "menu", "back", "scroll")
# Reads that may end an act batch (or stand alone): the planner sends them in the batch where the server takes them
# as act steps, otherwise as their own tool call right after the act.
READ_ACTIONS = ("snapshot", "find", "screenshot", "ocr")
# Windows UIA composite ops the compact arm exposes (the server advertises them; macOS keeps its measured set).
WINDOWS_ITEM_ROLES = {"option", "listitem", "list item", "row", "item", "treeitem", "tree item", "dataitem", "data item"}
WINDOWS_EDITOR_ROLES = {"textbox", "document", "edit", "text area", "textarea"}
WINDOWS_GLOBAL_ACTIONS = ("new_folder",)
ACTION_TO_OP = {"replace": "type", "append": "type", "type_submit": "type", "replace_submit": "type",
                "copy_to": "copy_files", "move_to": "move_files"}


def server_op(action: str, desktop_os: str = "") -> str:
    """The server act op a compact action becomes."""
    if action == "rename":
        return "rename" if desktop_os == "windows" else "type"
    return ACTION_TO_OP.get(action, action)


TEXT_ROLES = {"textbox", "textfield", "text field", "searchbox", "search field", "textarea", "text area", "combobox",
              "combo box", "spinbutton", "editable"}
CHECK_ROLES = {"checkbox", "radio", "radio button", "radiobutton", "switch", "toggle", "toggle button", "menuitemcheckbox",
               "menuitemradio"}
CHOICE_ROLES = {"popup", "popupbutton", "pop up button", "popup button", "listbox", "select", "menu button", "menubutton",
                "combobox", "combo box"}
ADJUST_ROLES = {"slider", "stepper", "incrementor", "spinbutton", "value indicator"}
EXPAND_ROLES = {"disclosure", "disclosure triangle", "treeitem", "outline row", "tree"}
READ_ONLY_ROLES = {"text", "statictext", "static text", "heading", "image", "row", "fact", "cell", "label", "group"}

# Receipt subtrees that hold suggested calls, not observed elements.
SUGGESTION_KEYS = {"call", "next_call", "corrected_call", "example", "act_call", "link_call", "link_hint", "args",
                   "arguments", "action"}
NO_CHANGE_PHRASES = ("same revision content", "no visible change", "no record changes")
STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "by", "at", "from", "into", "is", "it", "its",
    "that", "this", "then", "as", "be", "use", "using", "only", "your", "you", "will", "when", "after", "before", "all",
    "any", "make", "no", "not", "do", "does", "goal", "task", "answer", "exact", "window", "open", "graphical", "interface",
    "result", "done", "leave", "which", "what", "there", "shown", "report", "page", "app",
}


def tokens(text: Any) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9@.%$-]+", str(text or "").casefold()) if len(t) > 1 and t not in STOPWORDS}


def norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def node_of(ref: str) -> tuple[str, str]:
    """(surface, node) for a ref like ``ax-finder:r3:ax38`` or ``web-1:r2:n5``; the revision is dropped."""
    parts = ref.split(":")
    if len(parts) >= 3 and re.fullmatch(r"r\d+", parts[-2]):
        return ":".join(parts[:-2]), parts[-1]
    return ref, ""


def ref_revision(ref: str) -> int:
    m = re.search(r":r(\d+):", ref)
    return int(m.group(1)) if m else 0


def short(text: Any, cap: int) -> str:
    s = re.sub(r"\s+", " ", str(text if text is not None else "")).strip()
    return s if len(s) <= cap else s[: cap - 1] + "…"


def plain(value: Any) -> Any:
    if isinstance(value, dict):
        if "percent" in value and not isinstance(value["percent"], (dict, list)):
            return f"{value['percent']}%"
        if value.get("currency_symbol") and isinstance(value.get("value"), (int, float)):
            return f"{value['currency_symbol']}{value['value']:.2f}"
        for key in ("text", "value", "exact", "label"):
            if key in value and not isinstance(value[key], (dict, list)):
                return value[key]
        if "percent" in value:
            return f"{value['percent']}%"
    return value


def fmt_value(value: Any) -> str:
    value = plain(value)
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


@dataclass
class Element:
    eid: str
    key: tuple
    ref: str = ""
    surface: str = ""
    role: str = ""
    name: str = ""
    value: str = ""
    flags: dict[str, Any] = field(default_factory=dict)
    operations: tuple[str, ...] = ()
    parent: str = ""
    kind: str = "control"  # control | fact
    seen_step: int = 0
    seen_obs: int = 0
    first_step: int = 0
    revision: int = 0

    @property
    def is_fact(self) -> bool:
        return self.kind == "fact"

    def legal_actions(self, platform: str, server_ops: Iterable[str] = (), desktop_os: str = "") -> list[str]:
        if (self.role == "document" and platform == "desktop" and desktop_os != "windows"
                and (not server_ops or "type" in server_ops)):
            # rename renames the document's Finder row (the planner brings the row into view); open opens the
            # document in its app and leaves its window in front, for editing
            return ["rename", "open"]
        return legal_actions(self.role, self.operations, platform, server_ops, fact=self.is_fact, desktop_os=desktop_os)

    def text(self) -> str:
        return " ".join(x for x in (self.role, self.name, self.value, self.parent) if x)


def legal_actions(role: str, operations: Iterable[str], platform: str, server_ops: Iterable[str] = (),
                  fact: bool = False, desktop_os: str = "") -> list[str]:
    """Compact actions legal for an element. The server's own ``operations`` list wins when a receipt gives one;
    otherwise the actions follow from the role. Always intersected with the ops the act tool advertises."""
    if fact:
        return []
    r = norm(role)
    if r == "navigation" and platform == "web":  # a hidden navigation entry: open() takes its path
        return ["open"]
    if r == "file":  # a File Explorer row (no ref): the name-based transfers
        return [a for a in ("copy_to", "move_to") if not server_ops or server_op(a, desktop_os) in set(server_ops)]
    out: list[str] = []
    # Role-derived actions first; the server's operations list adds to them. It is not exhaustive: receipts say
    # "operations omit default actions", and a Finder item listed with only "select" still renames by typing.
    if r in TEXT_ROLES:
        out += [*TYPE_ACTIONS, "click"]
    if r in CHECK_ROLES:
        out += ["set_checked", "click"]
    if r in CHOICE_ROLES:
        out += ["select_option", "click"]
    if r in ADJUST_ROLES:
        out += ["adjust"]
    if r in EXPAND_ROLES:
        out += ["expand", "click", "select"]
    for op in operations or ():
        if op == "type":
            out += list(TYPE_ACTIONS)
        elif op in TARGET_ACTIONS:
            out.append(op)
    if not out and r not in READ_ONLY_ROLES:
        out.append("click")  # buttons, links, tabs, menu items, cells and unlabelled items
    if operations and "click" not in out and r not in TEXT_ROLES:
        out.append("click")  # the default action a listed operations set leaves out
    windows = platform == "desktop" and desktop_os == "windows"
    if windows:
        # Windows renames items with its own rename op and reads editors with read_text; it has no inline
        # rename by typing on the item ref.
        if r in WINDOWS_ITEM_ROLES or "select" in (operations or ()):
            out += ["rename", "copy_to", "move_to"]
        if r in WINDOWS_EDITOR_ROLES:
            out += ["read_text", "replace_text"]
    elif platform == "desktop" and "select" in (operations or ()):
        out += ["rename"]  # list and tree items rename inline: type the new name on the item ref, with submit
    if platform == "desktop" and r in TEXT_ROLES and not windows and "replace_text" in set(server_ops):
        out.append("replace_text")
    if platform == "desktop" and out and "context_menu" not in out and r not in TEXT_ROLES:
        out.append("context_menu")
    if platform == "web" and "hover" in out:
        out.remove("hover")
    allowed = set(server_ops)
    if allowed:
        out = [a for a in out if server_op(a, desktop_os) in allowed]
    return list(dict.fromkeys(out))


# Act failures that recur when the same (target, action) is resent in the same state.
# Words that make a request about documents even when the selection is empty ("how much in total on my receipts").
DOCUMENT_WORDS = re.compile(r"\b(receipts?|invoices?|quotes?|contracts?|statements?|bills?|scans?|meeting notes|notes from)\b",
                            re.I)
SECTION_LINE = re.compile(r"^\s*(?:\[[^\]]+\]|#+\s+\S.*|[A-Z][\w ]{0,40}:)\s*$")
DETERMINISTIC_FAILURES = frozenset({"disabled", "unsupported", "not_actionable", "wrong_role", "name_taken", "row_missing"})


@dataclass
class Effect:
    step: int
    summary: str
    status: str  # changed | no change | failed | observed
    detail: str = ""
    surface: str = ""
    revision: int | None = None
    target_key: tuple | None = None
    action: str = ""
    code: str = ""  # server error code of a failed act

    def line(self) -> str:
        tail = f": {self.detail}" if self.detail else ""
        return f"- {self.summary} -> {self.status}{tail}"


@dataclass
class Constraint:
    value: str
    resolved: bool = False


def goal_core(goal: str) -> str:
    """The task-specific part of a bench prompt, without the shared boilerplate paragraph."""
    text = goal.strip()
    m = re.search(r"(?:^|\n)\s*(?:Task|Goal):\s*(.+?)(?:\n\s*\n|\n(?=The virtual machine)|$)", text, re.S)
    if m:
        return m.group(1).strip()
    return text.split("\n\n")[0].strip()


VALUE_PATTERNS = (
    r"[\"“]([^\"”]{2,80})[\"”]",  # double-quoted
    r"(?<!\w)['‘]([^'’\n]{2,80})['’](?!\w)",  # single-quoted; an apostrophe ("don't book a ... it's") is no quote
    r"\b([\w.+-]+@[\w-]+\.[\w.]+)\b",  # email
    r"\b([\w-]+\.(?:txt|rtf|rtfd|md|pdf|png|jpe?g|odt|docx?|xlsx?|csv|html?|mp4|mov|key|pages|numbers))\b",
    r"(?<![\w.])(\$?\d[\d,]*(?:\.\d+)?%?)(?![\w])",  # numbers, money, percent
    r"(?<=[a-z,;:] )((?:[A-Z][\w'&-]*)(?: [A-Z][\w'&-]*)+)",  # capitalised multiword names mid-sentence
)


def goal_constraints(goal: str) -> list[Constraint]:
    core = goal_core(goal)
    # Examples of an answer format are not constraints ("for example $123.00").
    core = re.sub(r"\b(?:for example|e\.g\.|such as)\s+[^.;,]+", " ", core, flags=re.I)
    # A start URL is where to go, not a value to find: its host and port ("127.0", "60200") never show on the page,
    # so as constraints they stay unresolved and the planner keeps verifying (fx-catalog-ask stalled on them).
    core = re.sub(r"\b(?:https?|file)://\S+|\b(?:localhost|\d{1,3}(?:\.\d{1,3}){3})(?::\d+)?(?:/\S*)?", " ", core)
    seen: dict[str, Constraint] = {}
    for pattern in VALUE_PATTERNS:
        for m in re.finditer(pattern, core):
            value = m.group(1).strip(" .,;:")
            if len(value) < 2 or value.casefold() in seen:
                continue
            if any(value.casefold() in c.casefold() for c in seen):
                continue
            seen[value.casefold()] = Constraint(value)
    # Single capitalised words after a value-ish verb ("Express shipping", "named Comet").
    # A control named in the goal ("the Format menu", "the Save button") is a way there, not a value to see.
    for m in re.finditer(r"(?<=[a-z,] )([A-Z][a-z]{2,})(?= [a-z])(?! (?:menu|button|tab|window|pane|panel|key|field|dialog)s?\b)", core):
        value = m.group(1)
        if value.casefold() not in seen and not any(value.casefold() in c for c in seen):
            seen[value.casefold()] = Constraint(value)
    return list(seen.values())[:8]


def answer_phrase(goal: str) -> str:
    """What the goal asks to report ("answer with only its confirmation code" -> "confirmation code")."""
    core = goal_core(goal)
    m = re.search(r"\b(?:answer|report|reply|respond)\b(?: with)?(?: only)?(?: the| its| their| exact)*\s+([\w\s-]{3,40}?)"
                  r"(?=\s*(?:[.,;(]|$|\bin\b|\bfrom\b|\bshown\b|\bthat\b|\bof\b))", core, re.I)
    if not m:
        return ""
    phrase = re.sub(r"\b(?:only|exact|value|name)\b", " ", m.group(1), flags=re.I)
    return re.sub(r"\s+", " ", phrase).strip()


def wants_answer(goal: str) -> bool:
    core = goal_core(goal).casefold()
    return bool(re.search(r"\b(answer|report|which|what|how many|how much|tell me|read the|find the value)\b", core))


class CompactState:
    """Element store + effects + constraints for one planner session."""

    def __init__(self, goal: str, platform: str = "web", max_elements: int = 40, server_ops: Iterable[str] = (),
                 documents: DocumentMemory | None = None, selection: Selection | None = None) -> None:
        self.goal = goal
        # Multi-document reading (desktop): what documents said, shared across the turns of a conversation.
        self.documents = documents if documents is not None else DocumentMemory()
        self.selection = selection if selection is not None else selection_from_goal(goal)
        self.listing_names: list[str] = []  # file rows the latest folder receipt showed
        self.desktop_os = ""  # "macos" | "windows" on desktop; set by the session from the server
        self.windows: dict[str, str] = {}  # open window title -> surface id (Windows receipts list them)
        self.prev_surface = ""
        self.document_line_counts: dict[str, int] = {}  # editor ref -> lines of the document read from it
        self.current_folder = ""  # the folder a Windows File Explorer window shows (its receipts name it)
        self.short_surfaces: dict[str, str] = {}
        self.short_keys: dict[str, tuple] = {}  # short ref -> element key (identity by role/label/parent)
        self._ordinals: dict[tuple, int] = {}
        self.observe_seq = 0  # Windows short-ref surface alias (u01) -> surface id
        self.platform = platform
        self.max_elements = max_elements
        self.server_ops = tuple(server_ops)
        self.constraints = goal_constraints(goal)
        self.answer_expected = wants_answer(goal)
        self.answer_phrase = answer_phrase(goal) if self.answer_expected else ""
        self.probed: set[tuple[str, Any]] = set()
        self.corrections: list[str] = []
        self.elements: dict[tuple, Element] = {}
        self.by_eid: dict[str, Element] = {}
        self.next_id = 1
        self.step = 0
        self.surface = ""
        self.revision: int | None = None
        self.revision_before: int | None = None
        self.title = ""
        self.url = ""
        self.collections: dict[str, dict[str, Any]] = {}
        self.apps: list[str] = []
        self.effects: list[Effect] = []
        self.done_log: list[str] = []  # acts that took effect, by target name (render: "Done so far")
        self.hint = ""
        self.goal_may_be_met = False
        self.notes: list[str] = []  # one-step notices (rejections, auto observations)
        self.receipt_texts: list[str] = []
        self.visible: list[Element] = []  # the elements shown in the last render: the current map
        self.traversed: set[str] = set()  # collections already read with scope=traverse
        self.read_tools: set[str] = set()  # read tools the server offers (snapshot, find, screenshot, ocr)
        self.images = False  # the model sees screenshots (the provider takes images)
        self.omitted: dict[str, int] = {}  # what the latest snapshot left out, by section
        self.acted_ok = False  # an act in this session took effect (finish may then report completed)
        self.document_path = ""  # the file the front document window has open (AX receipts name it)
        self.searched_urls: set[str] = set()  # web pages a find or read ran on
        self.search_warned = False
        self.uncommitted = ""  # macOS: the id of a field the last act typed into without committing it
        self.commit_warned = False
        self.coordinates = False  # a full-window screenshot or OCR read gave click_at coordinates on this surface

    # ---------- goal ----------
    def goal_tokens(self) -> set[str]:
        text = goal_core(self.goal) + " " + " ".join(self.corrections)
        return tokens(text) | {t for c in self.unresolved() for t in tokens(c.value)}

    def unresolved(self) -> list[Constraint]:
        return [c for c in self.constraints if not c.resolved]

    def correct(self, text: str) -> None:
        """A user correction: new constraints replace conflicting old ones and old no-change memory is dropped."""
        self.corrections.append(text.strip())
        new = goal_constraints("Task: " + text)
        self.constraints = [c for c in self.constraints if not any(norm(c.value) in norm(text) for c in new)] + new
        self.goal_may_be_met = False
        for e in self.effects:
            e.status = "superseded" if e.status == "no change" else e.status

    # ---------- element store ----------
    def _element(self, key: tuple, surface: str) -> Element:
        el = self.elements.get(key)
        if el is None:
            el = Element(eid=f"e{self.next_id}", key=key, surface=surface, first_step=self.step)
            self.next_id += 1
            self.elements[key] = el
            self.by_eid[el.eid] = el
        return el

    def ref_parts(self, ref: str) -> tuple[str, str]:
        """(surface, node) for a full ref, or for a Windows short alias (u01:006), whose surface is the surface
        on which the alias was first seen."""
        if SHORT_REF_PATTERN.fullmatch(ref or ""):
            alias = ref.split(":", 1)[0]
            surface = self.short_surfaces.setdefault(alias, self.surface or alias)
            return surface, ref
        return node_of(ref)

    def ref_key(self, ref: str) -> tuple:
        if ref in self.short_keys:
            return self.short_keys[ref]
        return ("ctl", *self.ref_parts(ref))

    def _short_identity(self, d: dict[str, Any], surface: str) -> tuple:
        """Windows re-aliases a node after a change (u01:006 -> u01:00k), so short-ref elements are keyed by what
        they are: surface, role, label and parent, plus their order among equal ones in this receipt."""
        base = (surface, norm(d.get("role")), norm(d.get("label") or d.get("name") or d.get("text")), norm(d.get("parent")))
        n = self._ordinals.get(base, 0)
        self._ordinals[base] = n + 1
        return ("uia", *base, n)

    def _merge_control(self, d: dict[str, Any], context: str) -> None:
        ref = d.get("ref")
        if not isinstance(ref, str) or not (REF_PATTERN.fullmatch(ref) or SHORT_REF_PATTERN.fullmatch(ref)):
            return
        surface, node = self.ref_parts(ref)
        short_ref = SHORT_REF_PATTERN.fullmatch(ref) is not None
        if short_ref and context != "fresh" and (d.get("role") or d.get("label")):
            key = self.short_keys.get(ref) if context == "state_changes" else None
            key = key or self._short_identity(d, surface)
            self.short_keys[ref] = key
        else:
            key = self.short_keys.get(ref) or ("ctl", surface, node)
        el = self._element(key, surface)
        el.seen_obs = self.observe_seq
        if short_ref:  # aliases carry no revision: the latest receipt that lists one is its revision
            el.ref = ref
            el.revision = self.revision or 0
        elif ref_revision(ref) >= ref_revision(el.ref or ""):
            el.ref = ref
            el.revision = ref_revision(ref)
        role = d.get("role") or ("tree" if d.get("kind") == "tree" else "")
        if role:
            el.role = str(role)
        elif not el.role:
            el.role = "item" if context in ("cells", "rows", "matches") else "control"
        name = d.get("label") or d.get("name") or d.get("text")
        if name and not isinstance(name, (dict, list)):
            el.name = short(name, 80)
        if "value" in d and not isinstance(d["value"], (dict, list)):
            el.value = short(d["value"], 60)
        for flag in ("checked", "selected", "expanded", "enabled", "focused", "disabled"):
            if flag in d and isinstance(d[flag], bool):
                el.flags[flag] = d[flag]
        if isinstance(d.get("active"), bool):  # view_state entries mark the chosen radio/filter as active
            flag = "checked" if norm(el.role) in CHECK_ROLES else "selected"
            el.flags[flag] = d["active"]
            if d["active"] and flag == "checked" and norm(el.role) in {"radio", "radio button", "radiobutton"}:
                for other in self.elements.values():
                    if other is not el and other.surface == el.surface and norm(other.role) == norm(el.role):
                        other.flags["checked"] = False
        ops = d.get("operations")
        if isinstance(ops, list) and ops:
            # A node can appear in several sections with different operation lists (navigation: select; row
            # actions: type, click, context_menu). Each list is valid for the node, so keep their union.
            el.operations = tuple(dict.fromkeys((*el.operations, *(str(o) for o in ops))))
        if d.get("parent") and not el.parent:
            el.parent = short(d["parent"], 50)
        el.seen_step = self.step
        el.kind = "control"

    def _fact(self, key: tuple, surface: str, text: str, role: str = "fact") -> None:
        el = self._element(key, surface)
        el.kind = "fact"
        el.role = role
        el.name = short(text, 140)
        el.seen_step = self.step

    def _walk(self, node: Any, context: str = "") -> None:
        if isinstance(node, dict):
            if "ref" in node:
                self._merge_control(node, context)
            for key, value in node.items():
                if key in SUGGESTION_KEYS:
                    continue
                if key == "state_changes" and isinstance(value, list):
                    self._state_changes(value)
                    continue
                self._walk(value, key if isinstance(value, (list, dict)) else context)
        elif isinstance(node, list):
            for item in node:
                self._walk(item, context)

    def _state_changes(self, changes: list[Any]) -> None:
        for ch in changes:
            if not isinstance(ch, dict):
                continue
            if ch.get("type") == "element_removed" and not ch.get("ref"):
                label, role = norm(ch.get("label")), norm(ch.get("role"))
                for key, el in list(self.elements.items()):
                    if el.surface == self.surface and not el.is_fact and norm(el.name) == label and norm(el.role) == role \
                            and el.seen_step < self.step:
                        self._drop(key)
            elif ch.get("ref"):
                self._merge_control(ch, "state_changes")
                changes_ = ch.get("changes")
                if isinstance(changes_, dict):
                    el = self.elements.get(self.ref_key(ch["ref"]))
                    for flag, delta in changes_.items():
                        if el is not None and isinstance(delta, dict) and isinstance(delta.get("after"), (bool, str, int)):
                            if isinstance(delta["after"], bool):
                                el.flags[flag] = delta["after"]
                            else:
                                el.value = short(delta["after"], 60)

    def _drop(self, key: tuple) -> None:
        el = self.elements.pop(key, None)
        if el is not None:
            self.by_eid.pop(el.eid, None)

    def drop_surface_controls(self, surface: str) -> None:
        """Forget controls not re-reported since the view changed. Facts read earlier stay: they are evidence."""
        for key, el in list(self.elements.items()):
            if el.surface == surface and el.seen_step < self.step and not el.is_fact:
                self._drop(key)

    def drop_ref(self, ref: str) -> None:
        self._drop(self.ref_key(ref))

    def _collections(self, data: Any, surface: str) -> None:
        def visit(node: Any) -> None:
            if isinstance(node, dict):
                handle = node.get("handle")
                if isinstance(handle, str) and re.fullmatch(r"C\d+", handle) and (node.get("name") or node.get("kind")):
                    cov = node.get("coverage") if isinstance(node.get("coverage"), dict) else node
                    self.collections[handle] = {
                        "name": str(node.get("name") or ""), "kind": str(node.get("kind") or ""),
                        "seen": cov.get("seen", cov.get("visible")), "total": cov.get("total"),
                        "complete": cov.get("complete"), "fields": node.get("fields") or [], "surface": surface,
                    }
                    for row in node.get("first_rows") or ([node["sample_row"]] if isinstance(node.get("sample_row"), dict) else []):
                        if isinstance(row, dict):
                            self._row_fact(handle, row, surface)
                for key, value in node.items():
                    if key not in SUGGESTION_KEYS:
                        visit(value)
            elif isinstance(node, list):
                for item in node:
                    visit(item)

        visit(data)

    def _row_fact(self, handle: str, row: dict[str, Any], surface: str) -> None:
        cells = row.get("cells") if isinstance(row.get("cells"), dict) else {}
        values = [fmt_value(v) for v in cells.values() if fmt_value(v)]
        if not values:
            return
        key = ("row", surface, handle, str(row.get("key") or values[0]))
        self._fact(key, surface, " | ".join(values), role="row")

    def _rows(self, data: dict[str, Any], surface: str, collection: str) -> None:
        headers = [str(h) for h in data.get("headers") or []]
        rows = data.get("rows") or []
        linked = data.get("linked") if isinstance(data.get("linked"), list) else []
        for i, row in enumerate(rows[:30]):
            if isinstance(row, list):
                cells = [f"{h}={fmt_value(v)}" if h else fmt_value(v) for h, v in zip(headers or [""] * len(row), row)]
            elif isinstance(row, dict):
                src = row.get("cells", row)
                cells = [f"{k}={fmt_value(v)}" for k, v in src.items()] if isinstance(src, dict) else [fmt_value(src)]
            else:
                cells = [fmt_value(row)]
            text = ", ".join(c for c in cells if c)
            link = linked[i] if i < len(linked) and isinstance(linked[i], dict) else None
            if link is not None:  # read_rows linked: what the row's linked page says about the text
                hits = [short(str(m), 90) for m in link.get("matches") or []]
                text += f" | linked page: {'; '.join(hits)}" if hits else " | linked page: no match"
            name = row[headers.index("name")] if isinstance(row, list) and "name" in headers \
                and headers.index("name") < len(row) else None
            if self.desktop_os == "windows" and self.current_folder and isinstance(name, str) and name:
                # a File Explorer row has no ref, but copy_files/move_files take file names: the row is an item
                el = self._element(("file", surface, self.current_folder, name), surface)
                el.role, el.name, el.ref = "file", name, ""
                el.value = ", ".join(c for c in cells[1:] if c and not c.endswith("="))
                el.seen_step, el.seen_obs = self.step, self.observe_seq
                continue
            self._fact(("readrow", surface, norm(text)), surface, text, role="row")
        for key in ("value", "answer", "aggregate", "measures", "result"):
            if key in data and data[key] not in (None, "", [], {}):
                self._fact(("readval", surface, collection, self.step, key), surface, f"{key}: {fmt_value(data[key])}")

    def _find_matches(self, data: dict[str, Any], surface: str) -> None:
        for m in data.get("matches") or []:
            if not isinstance(m, dict) or not m.get("text"):
                continue
            # a row match carries its cells (a setting's default, a row's status): keep them, not just the title
            cells = [c for c in m.get("cells") or [] if isinstance(c, dict) and str(c.get("text") or "").strip()]
            values = [str(c["text"]).strip() for c in cells if norm(str(c["text"])) != norm(str(m["text"]))]
            call = m.get("call") if isinstance(m.get("call"), dict) else {}
            dest = (call.get("arguments") or {}).get("destination") if call.get("tool") == "open" else None
            if not m.get("ref") and isinstance(dest, str) and dest and self.platform == "web":
                # a hidden navigation entry has no ref but opens by its path: offer that, not a dead text fact
                el = self._element(("nav", surface, dest), surface)
                el.role, el.name, el.ref = "navigation", str(m["text"]), ""
                el.value = short(str(m.get("parent") or ""), 60)
                el.flags["destination"] = dest
                el.seen_step, el.seen_obs = self.step, self.observe_seq
                continue
            if values:
                text = f"{m['text']} | " + " | ".join(values)
                self._fact(("text", surface, norm(text)[:120]), surface, text, role="row")
            elif not m.get("ref"):
                self._fact(("text", surface, norm(m["text"])[:120]), surface, str(m["text"]), role="text")

    # ---------- receipts ----------
    def observe(self, receipt: Receipt, tool: str) -> None:
        """Fold one receipt into the store. Error envelopes carry no state but may carry fresh alternatives."""
        self.receipt_texts.append(receipt.text)
        self.observe_seq += 1
        self._ordinals = {}
        payload = receipt.payload if isinstance(receipt.payload, dict) else {}
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        self.revision_before = self.revision
        if receipt.surface:
            new_surface = receipt.surface != self.surface
            if new_surface and self.surface:
                self.prev_surface = self.surface  # where to go back when a dialog's window closes
            navigated = any("url changed" in str(c) or "title changed" in str(c) for c in data.get("changed") or []) \
                if isinstance(data.get("changed"), list) else False
            self.surface = receipt.surface
            self.revision = receipt.revision
            if navigated or (tool in ("open",) and not new_surface and data.get("url") != self.url):
                self.step_marker()
                self.drop_surface_controls(receipt.surface)
                self.collections = {h: c for h, c in self.collections.items() if c.get("surface") != receipt.surface}
            surf = data.get("surface") if isinstance(data.get("surface"), dict) else {}
            post = data.get("post_state") if isinstance(data.get("post_state"), dict) else {}
            # a Windows act reports the window title after it in post_state (a Notepad tab switch changes it)
            self.title = str(data.get("title") or post.get("title") or surf.get("title") or self.title or "")
            self.url = str(data.get("url") or surf.get("url") or self.url or "")
            doc = surf.get("document") or data.get("document")
            if isinstance(doc, str) and doc.startswith("file://"):
                self.document_path = unquote(doc[len("file://"):])  # the open document's file: where it is saved
            elif new_surface:
                self.document_path = ""
        if receipt.ok and (receipt.surface or "").startswith("ax-finder"):
            rows, _, _ = finder_rows(receipt)
            if rows:
                self.listing_names = list(rows)
                for name in rows:
                    if name not in self.documents.listed:
                        self.documents.listed.append(name)
        if isinstance(data.get("apps"), list):
            self.apps = [str(a.get("target") or a.get("app")) for a in data["apps"] if isinstance(a, dict)]
        folder = data.get("current_folder")
        if not folder and isinstance(data.get("windows"), list):
            folder = next((w.get("path") for w in data["windows"] if isinstance(w, dict) and w.get("active")
                           and w.get("surface") == receipt.surface and w.get("path")), None)
        if isinstance(folder, str) and folder and folder != self.current_folder:
            self.current_folder = folder
            for key, el in list(self.elements.items()):
                if el.role == "file" and key[2] != folder:
                    self._drop(key)
        if isinstance(data.get("windows"), list):
            # Windows lists its open top-level windows; each is an open() target by its surface id.
            self.windows = {str(w.get("title")): str(w.get("surface")) for w in data["windows"]
                            if isinstance(w, dict) and w.get("title") and w.get("surface") and w.get("title") != "Taskbar"}
        self._walk(payload.get("data") if receipt.ok else payload.get("error"))
        om = data.get("omitted") if isinstance(data.get("omitted"), dict) else {}
        whole_mac = self.desktop_os == "macos" and tool == "snapshot" and receipt.kind == "snapshot" \
            and not any(isinstance(v, int) and v > 0 for v in om.values())
        # A macOS snapshot that left nothing out lists the whole window: a closed sheet's controls are gone with it
        # (textedit-plain-replica had saved, then stalled re-observing the Save sheets it still listed).
        if receipt.ok and (whole_mac or self.desktop_os == "windows" and self._full_listing(receipt, data)):
            # A Windows snapshot (or an act receipt's "then" snapshot) lists the current controls: anything on this
            # surface it no longer lists is gone, and its old alias would only come back as stale_ref.
            for key, el in list(self.elements.items()):
                if el.surface == (receipt.surface or self.surface) and not el.is_fact and el.seen_obs != self.observe_seq \
                        and el.role != "file":
                    self._drop(key)
        if receipt.ok and data:
            self._collections(data, receipt.surface or self.surface)
            if tool == "read_rows":
                self._rows(data, receipt.surface or self.surface, str(data.get("collection") or ""))
            if tool == "find":
                self._find_matches(data, receipt.surface or self.surface)
            fresh = data.get("target_fresh_ref")
            if isinstance(fresh, str) and (REF_PATTERN.fullmatch(fresh) or SHORT_REF_PATTERN.fullmatch(fresh)):
                self._merge_control({"ref": fresh}, "fresh")
        if receipt.ok and tool == "snapshot":
            om = data.get("omitted") if isinstance(data.get("omitted"), dict) else {}
            self.omitted = {str(k): int(v) for k, v in om.items() if isinstance(v, int) and v > 0
                            and k in ("navigation", "other_controls", "controls", "collections", "rows")}
        if receipt.ok and tool in ("find", "read_rows") and self.platform == "web" and self.url:
            self.searched_urls.add(self.url.split("#")[0])
        if receipt.ok and tool == "ocr":
            self.add_ocr_facts(receipt.surface or self.surface, data)
        if receipt.ok and tool in ("ocr", "screenshot") and not (isinstance(data.get("coordinate_frame"), dict)
                                                                 and data["coordinate_frame"].get("scope") == "element"):
            self.coordinates = True
        elif receipt.ok and tool in ("act", "open") and receipt.revision != self.revision_before:
            self.coordinates = False
        self.hint = ""
        nxt = data.get("next_call") if isinstance(data, dict) else None
        if isinstance(nxt, dict):
            self.hint = self._compact_hint(nxt)
        self.resolve_constraints()

    @staticmethod
    def _full_listing(receipt: Receipt, data: dict[str, Any]) -> bool:
        if receipt.kind == "snapshot" and receipt.tool == "snapshot":
            return True
        then = data.get("then") if isinstance(data.get("then"), dict) else None
        return bool(then and then.get("kind") == "snapshot" and isinstance(then.get("data"), dict)
                    and any(isinstance(v, list) and v for v in then["data"].values()))

    def resolve_constraints(self) -> None:
        """A constraint is met when the current state shows it: a field holds the value, a checked/selected control
        is named by it, an item on the current surface carries it as its name, or a fact read by a query contains it."""
        for c in self.constraints:
            v = norm(c.value)
            if not v or c.resolved:  # sticky: a page change after submitting must not un-meet a constraint
                continue
            met = False
            if self.desktop_os == "windows" and self.title and len(v) > 3 and v in norm(self.title):
                # Windows titles name the app and document ("notes.txt - Notepad", "Reports - File Explorer"): an
                # app named in the goal is where the work happens, not a value still to be set.
                c.resolved = True
                continue
            for el in self.elements.values():
                if el.surface and el.surface != self.surface and not el.is_fact:
                    continue
                name, value = norm(el.name), norm(el.value)
                if el.is_fact:
                    met = el.first_step > 0 and v in name
                elif el.role and norm(el.role) in CHECK_ROLES:
                    met = v in name and (el.flags.get("checked") is True or el.flags.get("selected") is True)
                elif el.role and norm(el.role) in TEXT_ROLES | CHOICE_ROLES:
                    met = bool(value) and v in value
                else:
                    met = bool(name) and (v == name or (v in name and len(v) > 3) or v in value)
                if met:
                    break
            c.resolved = met

    def apply_readback(self, el: Element, receipt: Receipt) -> None:
        """An act's readback is authoritative for its target: fold it into the element's state."""
        for rb in receipt.readback[:1]:
            for flag in ("checked", "selected", "expanded", "enabled"):
                if isinstance(rb.get(flag), bool):
                    el.flags[flag] = rb[flag]
            if "value" in rb and not isinstance(rb["value"], (dict, list)) and norm(el.role) not in CHECK_ROLES:
                el.value = short(rb["value"], 60)
        self.resolve_constraints()

    def step_marker(self) -> None:
        """Elements seen before this point count as older than the current receipt."""
        for el in self.elements.values():
            if el.seen_step >= self.step:
                el.seen_step = self.step - 1

    def _compact_hint(self, call: dict[str, Any]) -> str:
        tool = call.get("tool")
        args = call.get("arguments") or call.get("args") or {}
        action = args.get("action") if isinstance(args, dict) else None
        if tool == "act" and isinstance(action, dict) and isinstance(action.get("ref"), str):
            el = self.elements.get(self.ref_key(action["ref"]))
            if el is not None:
                op = action.get("op")
                return f"act target={el.eid} action={op}"
        if tool == "read_rows" and isinstance(args, dict):
            return f"query collection={args.get('collection')!r}" + (f" scope={args['scope']!r}" if args.get("scope") else "")
        return ""

    def element_for(self, eid: str) -> Element | None:
        return self.by_eid.get(eid)

    def key_for_ref(self, ref: str) -> tuple:
        return self.ref_key(ref)

    # ---------- effects ----------
    def named_plan(self, decision) -> str:
        """An act's steps with their targets' names ("click \"Add Blue Steel Kettle to cart\""): the record of what was
        done outlives the three recent effects and the page it was done on (a confirmation page that names no item)."""
        bits = []
        for st in decision.plan:
            el = self.by_eid.get(st.target) if st.target else None
            if st.action in (None, "snapshot", "find", "screenshot", "ocr", "read_text"):
                continue
            what = st.action or ""
            if el is not None and el.name:
                what += f' "{short(el.name, 50)}"'
            if st.text and st.action not in ("click",):
                what += " " + json.dumps(st.text[:40], ensure_ascii=False)
            bits.append(what)
        return " > ".join(bits) if any('"' in b for b in bits) else ""

    def note_done(self, line: str) -> None:
        self.done_log.append(line)
        self.done_log = self.done_log[-6:]

    def add_effect(self, effect: Effect) -> None:
        self.effects.append(effect)
        self.effects = self.effects[-3:]

    def actions_for(self, el: Element) -> list[str]:
        """Legal actions minus those whose last receipt reported no change in this very state."""
        return [a for a in self.legal(el) if not self.no_change_on(el.key, a)]

    def blocked_for(self, el: Element) -> list[str]:
        return [a for a in self.legal(el) if self.no_change_on(el.key, a)]

    def legal(self, el: Element) -> list[str]:
        return el.legal_actions(self.platform, self.server_ops, self.desktop_os)

    def no_change_on(self, key: tuple, action: str) -> bool:
        """True when the latest receipt for this (target, action) at the current revision reported no change, or a
        failure that repeating cannot fix (a disabled control, an operation the element does not support)."""
        tries = 0
        for e in reversed(self.effects):
            if e.target_key == key and e.action == action:
                same_state = e.surface == self.surface and e.revision == self.revision
                if (same_state and action == "rename" and e.status == "failed" and e.code == "not_actionable"
                        and self.platform == "desktop"):
                    # Finder's inline rename sometimes does not open its edit field on the first gesture (the VM
                    # trace: "the row edit gesture did not create an editable text session"); a second try works
                    tries += 1
                    if tries < 2:
                        continue
                    return True
                if tries:
                    return False
                return same_state and (e.status == "no change" or (e.status == "failed" and e.code in DETERMINISTIC_FAILURES))
        return False

    # ---------- ranking and rendering ----------
    def score(self, el: Element, goal_toks: set[str]) -> float:
        toks = tokens(el.text())
        overlap = len(toks & goal_toks)
        s = 3.0 * overlap
        name = norm(el.name)
        for c in self.unresolved():
            v = norm(c.value)
            if v and (v in name or (name and name in v and len(name) > 2)):
                s += 4
        if el.seen_step == self.step:
            s += 1.5
        elif el.seen_step >= self.step - 2:
            s += 0.5
        if el.flags.get("focused") or el.flags.get("selected"):
            s += 1
        if not el.name:
            s -= 2
        if el.surface and el.surface != self.surface:
            s -= 6
        if norm(el.name) in {"close window", "minimize window", "zoom window", "this button also has an action to zoom the window"}:
            s -= 3
        if el.is_fact:
            s += 0.5 if overlap else -0.5
        return s

    def ranked(self) -> list[Element]:
        goal_toks = self.goal_tokens()
        pool = [el for el in self.elements.values() if (not el.surface or el.surface == self.surface or el.is_fact)
                and el.key[0] != "doc"]
        pool.sort(key=lambda el: (-self.score(el, goal_toks), int(el.eid[1:])))
        return pool[: self.max_elements]

    # ---------- documents ----------
    def reads_documents(self) -> bool:
        """Whether this request is about documents' contents (a find/rename by what they say, a question about
        receipts or quotes, or earlier turns read some): only then are op read and its prompt line offered, so
        other desktop tasks see the same prompt and ops as before the reader existed. macOS only (Finder, Preview,
        TextEdit): Windows sessions keep their own paths."""
        if self.platform != "desktop" or self.desktop_os == "windows":
            return False
        return bool(self.selection.terms or self.selection.month or self.selection.order or self.documents.records
                    or DOCUMENT_WORDS.search(self.goal))

    def read_unavailable(self) -> str:
        """Why op read cannot run now ("" when it can)."""
        if self.platform != "desktop":
            return "read works on desktop folder listings only."
        if not self.reads_documents():
            return "read is for requests about what documents say; this request is not one."
        if not self.documents.readable():
            return "no readable documents (pdf, txt, rtf) are listed here; open the folder in Finder first."
        if not self.documents.unread():
            return "every listed document has been read: its facts are under Documents read. Finish, ask or act."
        return ""

    def sync_documents(self) -> list[Element]:
        """One fact element per document read (key ("doc", name)), so it can be cited as evidence."""
        out = []
        for rec in self.documents.records.values():
            key = ("doc", rec.name)
            el = self._element(key, "")
            el.kind = "fact"
            el.role = "document"
            el.name = rec.summary()
            el.seen_step = max(el.seen_step, el.first_step or 1)
            if el.first_step == 0:
                el.first_step = max(1, self.step)
            out.append(el)
        live = {("doc", r.name) for r in self.documents.records.values()}
        for key in [k for k in self.elements if k[0] == "doc" and k not in live]:
            self._drop(key)
        return out

    def document_lines(self, docs: list[Element]) -> list[str]:
        if not docs:
            if self.platform == "desktop" and not self.read_unavailable() and (self.selection.terms or self.selection.month):
                n = len(self.documents.unread())
                return [f"{n} listed documents are not read yet; file names do not show what they contain. "
                        "op read opens each one and reports its text here."]
            return []
        pairs = [(el, self.documents.records[el.key[1]]) for el in docs if el.key[1] in self.documents.records]
        pairs.sort(key=lambda p: p[1].date or dt.date.min, reverse=True)
        ids = {rec.name: el.eid for el, rec in pairs}
        lines = ["Documents read (newest first; cite their ids as evidence):"]
        many = len(pairs) > 12  # past a dozen, documents that do not fit the request get one short line
        for el, rec in pairs:
            if many and rec.status == "read" and not fits(rec, self.selection):
                when = f", {rec.date:%-d %b %Y}" if rec.date else ""
                lines.append(f"{el.eid} {rec.name}: {rec.title[:40]}{when}")
            else:
                lines.append(f"{el.eid} {el.name}")
        lines += ["Evidence: " + line for line in fit_report(self.documents, self.selection, ids)]
        lines.append("To rename a document, act on its id here with rename and the new name; to edit one, act on "
                     "its id with open (its window comes to the front).")
        return lines

    def render(self) -> str:
        docs = self.sync_documents()
        self.visible = self.ranked() + docs
        lines = self.document_lines(docs)
        head = f"Now: surface {self.surface or '(none)'}"
        if self.revision is not None:
            head += f" r{self.revision}"
        if self.title:
            head += f', title "{short(self.title, 60)}"'
        if self.url and self.platform == "web":
            head += f", url {short(self.url, 90)}"
        if self.document_path and self.platform == "desktop":
            head += f", document file {short(self.document_path, 110)}"
        lines.append(head)
        if self.corrections:
            lines.append("User corrections (override the goal): " + " | ".join(self.corrections))
        unresolved = self.unresolved()
        if unresolved:
            lines.append("Unresolved constraints: " + ", ".join(f'"{c.value}"' for c in unresolved))
            lines.append(f'Current subgoal: satisfy "{unresolved[0].value}"')
        if self.done_log:
            lines.append("Done so far (acts that took effect): " + " | ".join(self.done_log))
        if self.effects:
            lines.append("Recent effects (oldest first):")
            lines += [e.line() for e in self.effects]
        if self.goal_may_be_met:
            lines.append("The goal's named values now show on screen: check that every part of the goal is done "
                         "(dates, details, commits, saves) before finishing.")
        hint = self.goal_line_hint()
        if hint:
            lines.append(hint)
        controls = [e for e in self.visible if not e.is_fact]
        facts = [e for e in self.visible if e.is_fact]
        if controls:
            lines.append("Elements (id role \"name\" state [legal actions]):")
            for el in controls:
                lines.append(self.element_line(el))
        if facts:
            lines.append("Facts in document order (cite ids as evidence):")
            lines += self.fact_lines(facts)
        if self.omitted:
            parts = ", ".join(f"{k} {v}" for k, v in self.omitted.items())
            where = "window" if self.platform == "desktop" else "page"
            lines.append(f"The last snapshot left out some of this {where} ({parts}): more matches for a name may be "
                         "hidden, so query find with the name before picking one; inspect text=\"more\" shows more, "
                         "inspect target=<id> shows one part.")
        if self.collections:
            cols = []
            for handle, c in list(self.collections.items())[:6]:
                cov = f" {c['seen']}/{c['total']}" if c.get("total") is not None else ""
                done_ = " complete" if c.get("complete") else (" partial" if c.get("complete") is False else "")
                names = [c["fields"]] if isinstance(c.get("fields"), str) else list(c.get("fields") or [])  # uia: "text_box"
                fields = f" fields={','.join(map(str, names[:6]))}" if names else ""
                cols.append(f'{handle} "{short(c["name"], 40)}" {c["kind"]}{cov}{done_}{fields}')
            lines.append("Collections (query collection=<handle>): " + "; ".join(cols))
            partial = [h for h, c in self.collections.items() if c.get("complete") is False
                       and h not in self.traversed and c.get("name") not in self.traversed]
            if partial:
                lines.append(f'{partial[0]} shows only some rows; query {{"collection": "{partial[0]}", "scope": "traverse"}} reads them all.')
        if self.apps and self.platform == "desktop":
            lines.append("Apps (inspect text=<app> opens it): " + ", ".join(self.apps[:12]))
        others = [t for t, s in self.windows.items() if s != self.surface]
        if others and self.platform == "desktop":
            lines.append("Other open windows (inspect text=<window title> switches to it): "
                         + ", ".join(f'"{short(t, 50)}"' for t in others[:8]))
        if self.hint:
            lines.append(f"Server suggests: {self.hint}")
        if not controls and not facts and not self.collections:
            lines.append("This view lists no controls or rows; read its text with query {\"find\": \"<words from the goal>\"}.")
        for note in self.notes:
            lines.append(note)
        lines.append("Legal ops: " + self.legal_ops_line())
        return "\n".join(lines)

    def element_line(self, el: Element) -> str:
        bits = [el.eid, el.role or "item", f'"{el.name}"' if el.name else '""']
        if el.value and norm(el.value) != norm(el.name):
            bits.append(f'value="{el.value}"')
        for flag in ("checked", "selected", "expanded", "focused"):
            if flag in el.flags:
                bits.append(f"{flag}={str(el.flags[flag]).lower()}")
        if el.flags.get("enabled") is False or el.flags.get("disabled") is True:
            bits.append("disabled")
        acts = self.actions_for(el)
        blocked = self.blocked_for(el)
        if acts:
            bits.append(f"[{','.join(acts)}]")
        elif not blocked:
            bits.append("[read-only]")
        if blocked:
            bits.append(f"(no effect from {','.join(blocked)}: do not repeat)")
        return " ".join(bits)

    def global_actions(self) -> list[str]:
        allowed = set(self.server_ops)
        out = [a for a in GLOBAL_ACTIONS if not allowed or a in allowed]
        if self.platform == "web" and "menu" in out:
            out.remove("menu")
        if self.platform == "desktop" and (not allowed or "type" in allowed):
            out += ["type", "type_submit"]  # ref-less typing into the focused control (after New/Add, file panels)
        if self.platform == "desktop" and self.desktop_os == "windows":
            out += [a for a in WINDOWS_GLOBAL_ACTIONS if a in allowed]
            if "wait" in allowed:
                out.append("wait")
        if self.platform == "desktop" and "click_at" in allowed:
            out.append("click_at")
        return out + self.read_actions()

    def read_actions(self) -> list[str]:
        """Reads an act may end with (or consist of): the read tools this server offers."""
        out = [a for a in READ_ACTIONS if a in self.read_tools]
        if "screenshot" in out and not self.images:
            out.remove("screenshot")  # a text-only model cannot see the image
        return out

    def legal_ops_line(self) -> str:
        glob = self.global_actions()
        parts = ["act(steps=[{target:<id>, action:<one of its legal actions>, text:<value if needed>}, ...1-16 steps])"]
        if glob:
            parts.append(f"steps without a target: action={'|'.join(glob)}")
        parts += ["query(query={find:<text>, limit?} or {collection:<handle>, scope:visible|traverse, where?, measure?, sort?, limit?})",
                  "inspect(text=<app or window> to open it, \"more\" for a fuller snapshot, or null to re-observe)"]
        if not self.read_unavailable():
            parts.append("read(text=null) reads every listed document")
        parts += ["ask(text=<question for the user>)",
                  "finish(tag=answered|completed|not_found|blocked, answer=<value or reason>, evidence=[<ids>])", "stop(reason)"]
        return " | ".join(parts)

    def visible_ids(self) -> list[str]:
        return [el.eid for el in self.visible]

    def already_typed(self, el: Element, action: str, text: str) -> bool:
        """The field already shows this text after an earlier type on it (a retype changes nothing on screen)."""
        value, wanted = norm(el.value).rstrip("…"), norm(text)
        if not wanted or not value:
            return False
        typed_before = any(e.target_key == el.key and e.action in REF_TYPE_ACTIONS for e in self.effects)
        if not typed_before:
            return False
        if action in ("replace", "replace_submit"):
            return value == wanted or (len(value) >= 59 and wanted.startswith(value))
        return value.endswith(wanted) or (len(value) >= 59 and wanted[:20] in value)

    def failed_times(self, summary: str) -> int:
        """How often this exact action (by its summary) already failed."""
        return sum(1 for e in self.effects if e.status == "failed" and e.summary == summary)

    def fact_lines(self, facts: list[Element]) -> list[str]:
        """Facts in document order: text lines by line number (with the section header above each shown line, so
        a value is read under its own [section]), other facts in the order the receipts listed them."""
        shown = {el.key for el in facts}
        extra: list[Element] = []
        for el in facts:
            if el.key[0] != "readtext":
                continue
            surface, source, index = el.key[1], el.key[2], el.key[3]
            for i in range(index - 1, -1, -1):
                header = self.elements.get(("readtext", surface, source, i))
                if header is not None and SECTION_LINE.match(header.name.split(": ", 1)[-1]):
                    if header.key not in shown:
                        shown.add(header.key)
                        extra.append(header)
                    break
        ordered = sorted([*facts, *extra], key=lambda el: (0, el.key[1], str(el.key[2]), el.key[3]) if el.key[0] == "readtext"
                         else (1, "", "", int(el.eid[1:])))
        return [f"{el.eid} {el.role}: {el.name}" for el in ordered]

    def goal_line_hint(self) -> str:
        """An OCR line on this window that the goal names (the line to change): say how to edit it in one act. Haiku
        read the line, then went back and forth between the windows re-checking instead of editing (code-transfer)."""
        if self.platform != "desktop" or self.desktop_os != "windows":
            return ""
        if any(k[0] == "readtext" and k[1] == self.surface and k[2] != "ocr" for k in self.elements):
            return ""  # the window's real text is in the facts (read_text or an edit's readback): no OCR recipe
        goal = re.sub(r"[^a-z0-9]", "", goal_core(self.goal).lower())
        best = None
        for key, el in self.elements.items():
            if key[0] != "readtext" or key[1] != self.surface or key[2] != "ocr":
                continue
            m = re.match(r'^ocr "(.*)" @([-\d.]+),([-\d.]+)$', el.name)
            if not m or re.fullmatch(r"\s*[\w-]+\.\w{1,4}\s*", m.group(1)):
                continue  # a tab or title showing a file name ("gate.txt") is not a line to edit
            text = re.sub(r"[^a-z0-9]", "", m.group(1).lower())
            if len(text) >= 6 and text in goal and (best is None or len(text) > best[0]):
                best = (len(text), m)
        if not best:
            return ""
        m = best[1]
        return (f"The goal's line \"{m.group(1)}\" shows here at {m.group(2)},{m.group(3)}: edit it in one act: "
                f'click_at "{m.group(2)},{m.group(3)}", key HOME, key SHIFT+END, type (target null) the whole new '
                "line, key CTRL+S.")

    def add_ocr_facts(self, surface: str, data: dict[str, Any]) -> int:
        """OCR lines as facts with their click_at centers ("text" @x,y), in reading order."""
        lines = data.get("lines")
        out: list[tuple[str, str]] = []
        if isinstance(lines, list):
            for item in lines:
                if isinstance(item, str):
                    m = re.match(r'^"(.*)"\s*@\s*([-\d.]+)\s*,\s*([-\d.]+)', item.strip())
                    if m:
                        out.append((m.group(1), f"@{m.group(2)},{m.group(3)}"))
                    elif item.strip():
                        out.append((item.strip(), ""))
                elif isinstance(item, dict) and item.get("text"):
                    c = item.get("center") if isinstance(item.get("center"), (dict, list)) else None
                    if isinstance(c, dict) and "x" in c and "y" in c:
                        at = f"@{c['x']},{c['y']}"
                    elif isinstance(c, list) and len(c) >= 2:
                        at = f"@{c[0]},{c[1]}"
                    else:
                        at = ""
                    out.append((str(item["text"]), at))
        for key in [k for k in self.elements if k[0] == "readtext" and k[1] == surface and k[2] == "ocr"]:
            self._drop(key)
        for i, (text, at) in enumerate(out[:60]):
            self._fact(("readtext", surface, "ocr", i), surface, f'ocr "{text}" {at}'.strip(), role="text")
        return len(out)

    def note_document(self, ref: str, text: str) -> None:
        """An editor whose read_text returned a multi-line document: a whole-field replace on it overwrites the file."""
        lines = [ln for ln in str(text or "").replace("\r", "\n").split("\n") if ln.strip()]
        if ref:
            self.document_line_counts[ref] = len(lines)

    def add_text_facts(self, surface: str, text: str, source: str = "text") -> int:
        """Lines of text read from an editor (read_text) as facts the model can cite. A re-read replaces the lines
        read before from the same source."""
        for key in [k for k in self.elements if k[0] == "readtext" and k[1] == surface and k[2] == source]:
            self._drop(key)
        n = 0
        for i, line in enumerate(str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")):
            if line.strip() and n < 40:
                where = f"{source} " if source not in ("text", "ocr") else ""  # which tab or file the line is from
                self._fact(("readtext", surface, source, i), surface, f"{where}line {i + 1}: {line.strip()}", role="text")
                n += 1
        return n

    def value_in_receipts(self, value: Any) -> bool:
        """The answer appears in what the planner observed: an element's name or value, or a fact's text.
        Raw receipt JSON is not enough ("0" matches every revision number)."""
        wanted = norm(fmt_value(value)).strip(" .")
        if not wanted:
            return False
        pattern = re.compile(r"(?<![\w])" + re.escape(wanted) + r"(?![\w])")
        if self.platform == "web" and wanted.rstrip("/") in (norm(self.url).rstrip("/"), norm(self.title)):
            return True  # the page now shown (a display goal's answer is its url or title)
        return any(pattern.search(norm(el.name)) or pattern.search(norm(el.value)) for el in self.elements.values())

    def facts_cited(self, ids: Iterable[str]) -> int:
        return sum(1 for i in ids if (el := self.by_eid.get(i)) is not None and el.is_fact)
