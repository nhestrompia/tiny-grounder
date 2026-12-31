"""Skill-level planner mode (``planner.mode = "skills"``): the model picks one skill per turn, the planner runs it.

Each turn the model sees the goal, the skill list (one line each), a compact state summary (names, no refs, no raw
receipts) and the results of the skills so far, and returns one JSON object ``{"skill": <name>, "args": {...}}``,
constrained by a JSON schema (an enum of skills with per-skill argument schemas; llama-server turns it into a
grammar). The planner validates it, runs the skill as tiny-grounder calls (skills/base.py ``execute``) and records
``{ok, verified, evidence, error}``.

``finish`` with ``completed`` is sent as ``done`` only when the last skill that changed the app was verified;
``answered`` only when the answer appears in what tiny-grounder returned (or is a number derived from read
evidence). Otherwise the finish is refused with the reason (twice at most); a third unverified finish ends the
task as blocked, never as a success claim. ``ask_user``, ``report_not_found`` and ``report_blocked`` end the task
with the matching done tag.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import asdict
from typing import Any, Iterable

from .client import GrounderError, Receipt
from .procedures.macros import MacroStop, elem_label, elements_of
from .providers.base import ProviderError
from .session import PlannerSession, SessionResult
from .skills.grounding import ungrounded
from .skills.base import SkillContext, SkillResult, execute
from .skills.ranker import DefaultRanker
from .skills.registry import FINISH, FINISH_LINE, FINISH_STATUSES, decision_schema, load, response_format
from .skills.summary import render
from .skills.answers import asked_parts, uncovered
from .skills.intents import Facts, goal_intents, unmet
from .state import CompactState, goal_core, norm

DONE_REFUSAL_CAP = 2
MAX_CONSECUTIVE_INVALID = 4
QUESTION = re.compile(r"(?<![?\s:])\?(?!\?)|\b(?:what|which|who|when|how many|how much|report|tell me)\b", re.I)
DESTRUCTIVE = ("rename", "move_item", "copy_files", "context_menu_select", "find_and_select")
AFTER_AMBIGUOUS = ("ask_user", "report_blocked")
SWITCHES = ("open_app", "open_page")  # going back to a window or page is never a wasted repeat
REPEAT_CAP = 2  # the same skill with the same args, failing the same way, this many times in a row = stalled
EFFECT_OPS = {"act", "open"}

PLATFORM_NOTES = {
    "macos": "macOS desktop apps. MOD in a shortcut is CMD. Windows of one app are switched with open_app(app, window).",
    "windows": "Windows desktop apps. MOD in a shortcut is CTRL. Notepad tabs and other windows are switched with "
               "open_app(app, window) using the tab or window title.",
    "web": "A web page in a browser. Navigate with click on links and buttons, or open_page (an address or 'back'); "
           "answer from read_value or read_rows. A detail a list's columns do not show is on the row's own page: "
           "click the row's link, then read_value there.",
}

SYSTEM = """You complete a computer task by choosing skills. Each turn, reply with exactly ONE JSON object:
{{"skill": "<name>", "args": {{...}}}}
The planner runs the skill with real UI calls, checks the result and reports it under "Results so far".

{platform}

Rules:
- Name elements, items and windows by their labels exactly as the state shows them (or as the goal names them).
- One skill per turn. Read the latest result before choosing the next skill; never repeat a skill that worked.
- A failed skill reports why: pick another skill or other arguments, do not resend the same call.
- finish with status "completed" only after a result says "verified". Save documents the goal asks to save first.
- For questions, read the value first (read_value or read_rows), then finish with status "answered" and the answer
  copied exactly from the evidence.
- When the user says stop, cancel, never mind or hold off: report_blocked at once, saying what was left undone;
  no other skill (not even a read).
- If what the goal names fits several listed items (two people with that name, several products of that kind),
  ask_user naming them before any act: never pick one yourself.
- If a skill reports "ambiguous" and the goal says not to guess, ask_user naming the candidates. If what the goal
  names does not exist, report_not_found. If the goal says to stop or wait before a step, report_blocked or ask_user.

Skills:
{skills}
{finish}"""


def skills_prompt(platform_key: str, lines: list[str]) -> str:
    return SYSTEM.format(platform=PLATFORM_NOTES.get(platform_key, ""), skills="\n".join(f"- {line}" for line in lines),
                         finish=f"- {FINISH_LINE}")


def parse_decision(text: str) -> tuple[str, dict[str, Any]] | str:
    """(skill, args) from the model's JSON, or a reason it is not one."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```\w*\s*|\s*```$", "", raw)
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        try:
            obj, _ = json.JSONDecoder().raw_decode(raw[start:]) if start >= 0 else (None, 0)
        except json.JSONDecodeError:
            obj = None
    if not isinstance(obj, dict) or not isinstance(obj.get("skill"), str):
        return "the reply is not a JSON object with a skill name"
    args = obj.get("args")
    if args is None:
        args = {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return "args is not a JSON object"
    if not isinstance(args, dict):
        return "args is not a JSON object"
    return obj["skill"].strip(), args


NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")


def answer_support(answer: Any, receipts: list[str], evidence: list[str]) -> str:
    """How tiny-grounder's output supports an answer: "quoted" (it appears there), "derived" (a number computed
    from read evidence that holds numbers), or "" (unsupported)."""
    text = norm(json.dumps(answer, ensure_ascii=False) if not isinstance(answer, str) else answer).strip('" ')
    if not text:
        return ""
    hay = norm(" ".join(receipts) + " " + " ".join(evidence)).replace("\\n", " ")
    if text in hay:
        return "quoted"
    if NUMBER.fullmatch(text.replace(" ", "")) and any(NUMBER.search(e) for e in evidence):
        return "derived"
    return ""


COMMIT_KEYS = {"ENTER", "RETURN", "CMD+ENTER", "CMD+RETURN", "ESCAPE", "TAB", "CTRL+ENTER"}


def commit_actions(receipt: Receipt) -> list[dict[str, Any]]:
    """A receipt's next_call when it is only commit keys (the server's "the editor is still open" batch)."""
    data = receipt.data if isinstance(receipt.data, dict) else {}
    nxt = data.get("next_call") if isinstance(data.get("next_call"), dict) else {}
    actions = nxt.get("actions") if isinstance(nxt.get("actions"), list) else []
    if actions and all(isinstance(a, dict) and a.get("op") == "key" and str(a.get("chord", "")).upper() in COMMIT_KEYS
                       for a in actions):
        return [dict(a) for a in actions]
    return []


CHANGE_KINDS = {"save": "save", "save_as": "save", "type_into": "text", "replace_text": "text", "append_text": "text",
                "copy_text": "text", "copy_files": "files", "move_item": "files", "rename": "rename"}


def change_kind(name: str, args: dict[str, Any]) -> str:
    """What an effectful skill changes: an unverified change is cleared only by a verified skill of the same kind
    (a verified button click does not make an unsaved document saved)."""
    if name == "shortcut" and str(args.get("keys") or "").upper().replace(" ", "") in ("MOD+S", "CMD+S", "CTRL+S"):
        return "save"
    return CHANGE_KINDS.get(name, name + ":" + json.dumps({k: v for k, v in args.items() if v is not None}, sort_keys=True))


WHEN = re.compile(r"\bwhen\b|\bwhat (?:date|day|time|year)\b", re.I)
HOW_MANY = re.compile(r"\bhow (?:many|much)\b|\bwhat (?:is|was) the (?:total|count|number|sum)\b", re.I)
DATE_LIKE = re.compile(r"\d|\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
                       r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b|\b(?:today|yesterday|"
                       r"tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|ago|noon|midnight)\b", re.I)


TEXT_ARGS = ("text", "find", "new_name", "name", "value")
ANSWER_CUE = re.compile(r"(?<![?\s:])\?(?!\?)|\b(?:what|which|who|when|how many|how much|report|tell me|answer)\b", re.I)


def strip_tab(text: str) -> str:
    """read_value prefixes a tab's text with "[tab name]"; the document is what follows."""
    return re.sub(r"^\[[^\]\n]*\]\n", "", text)
SAVE_GOAL = re.compile(r"\bsav(?:e|ing)\b", re.I)


def truncated_arg(args: dict[str, Any]) -> str:
    """A text argument copied from a shortened display ("The cedar inventory counts nine r…") is not the text."""
    for key in TEXT_ARGS:
        value = args.get(key)
        if isinstance(value, str) and len(value) > 8 and re.search(r"(?:\u2026|\.\.\.)\s*$", value) \
                and not re.search(r"(?:\u2026|\.\.\.)", value.rstrip().rstrip(".\u2026")):
            return (f"{key} ends with an ellipsis ({value[-24:]!r}): that is shortened display text, not the text; "
                    "write the full text from the goal or from what a read returned")
    return ""


def answer_shape_problem(goal: str, answer: Any) -> str:
    """The latest question's kind against the answer's shape: "when" wants a date or time, "how many" a number."""
    questions = [q for q in re.split(r"(?<=\?)", goal) if "?" in q]
    if not questions or not isinstance(answer, str):
        return ""
    q = questions[-1]
    if WHEN.search(q) and not DATE_LIKE.search(answer):
        return f"the question asks when ({q.strip()[-80:]!r}); answer with the date or time you read, not {answer!r}"
    if HOW_MANY.search(q) and not re.search(r"\d|\b(?:none|zero|one|two|three|four|five|six|seven|eight|nine|ten)\b",
                                          answer, re.I):
        return f"the question asks how many ({q.strip()[-80:]!r}); answer with the number you read or counted"
    return ""


ASKS = re.compile(r"(?<![?\s:])\?(?!\?)|(?:^|[.!;:]\s+)(?:what|which|who|whom|whose|how many|how much)\b", re.I)


def asks(core: str) -> bool:
    """The goal asks a question: a sentence that ends in "?" or starts with a question word."""
    return bool(ASKS.search(core.strip()))


def changes(core: str, web: bool) -> list[Any]:
    """The goal's change intents; navigation only reaches the place an answer or change is read or made."""
    return [i for i in goal_intents(core, web=web) if i.kind != "navigate"]


LATER = re.compile(r"\bthe user then said:\s*", re.I)
STOP_TURN = re.compile(r"\b(?:never ?mind|cancel (?:that|it|this|everything)|forget (?:it|that)|stop (?:there|now|that))\b", re.I)
DONT = re.compile(r"\b(?:don['\u2019]?t|do not|never)\s+([a-z]{3,})\b", re.I)
HOLD = re.compile(r"\b(?:wait|go-?ahead|confirm|ask)\b[^.]*?\bbefore\s+(?:pressing|clicking|hitting|submitting|tapping)\s+"
                  r"(?:the\s+)?[\"'\u2018\u201c]?([a-z]{3,})", re.I)
GRANT = re.compile(r"\b(?:go ahead|go-ahead given|you can (?:now )?\w+|proceed|confirmed|yes,? (?:book|submit|send|press))\b", re.I)
NOT_ACTIONS = {"know", "have", "need", "want", "see", "think", "worry", "forget", "mind", "change", "touch"}
LABEL_ARGS = ("target", "button", "buttons", "item", "menu", "path", "value")


def turns_of(core: str) -> list[str]:
    """The user's turns, oldest first (a follow-up is appended as "The user then said: ...")."""
    return [t.strip() for t in LATER.split(core) if t.strip()]


def forbidden(core: str) -> tuple[str, set[str]]:
    """What the user's words forbid now: a stop request in the latest turn (no more actions at all), and the verbs
    the user said not to do or to wait for a go-ahead on ("don't book", "before pressing Book"); a later turn that
    gives the go-ahead lifts a hold."""
    turns = turns_of(core)
    # only a follow-up can call the request off ("Start a timer, then cancel it" asks for the cancel)
    stop = next((m.group(0) for m in [STOP_TURN.search(turns[-1])] if m), "") if len(turns) > 1 else ""
    verbs: set[str] = set()
    for i, turn in enumerate(turns):
        held = {m.group(1).casefold() for m in HOLD.finditer(turn)}
        if held and not any(GRANT.search(t) for t in turns[i + 1:]):
            verbs |= held
        said = DONT.sub(" ", turn)  # the turn without its negations: a verb it also commands stays allowed
        verbs |= {v for v in (m.group(1).casefold() for m in DONT.finditer(turn))
                  if v not in NOT_ACTIONS and not re.search(rf"\b{re.escape(v)}", said, re.I)}
    return stop, verbs


DONT_OBJECT = re.compile(r"\b(?:don['\u2019]?t|do not|never)\s+([a-z]{3,})\s+(?:(?:any|the|a|an|other|more|some|its|their)\s+)?"
                         r"([a-z]+(?:\s+[a-z]+)?)", re.I)
WILDCARDS = {"anything", "everything", "it", "them", "this", "that", "nothing", "or", "and", "until", "unless", "before",
             "yet", "without", "anyone", "any"}
PREPOSITIONS = {"to", "into", "from", "in", "on", "onto", "with", "for", "at", "by"}
CREATING = re.compile(r"\b(?:create|make|new|start|set up)\b", re.I)


def dont_objects(core: str) -> dict[str, set[str]]:
    """The thing each "do not VERB ..." names ("do not add any tracks" -> tracks); a verb with no concrete thing
    ("don't book anything", "don't send it") maps to an empty set: every control it labels is refused."""
    out: dict[str, set[str]] = {}
    for m in DONT_OBJECT.finditer(core):
        words = [w.casefold() for w in m.group(2).split()]
        concrete = [w for w in words[:1] if w not in WILDCARDS]
        out.setdefault(m.group(1).casefold(), set()).update(concrete)
    return out


def _stem_hit(word: str, others: Iterable[str]) -> bool:
    return any(word[:4] == o[:4] and min(len(word), len(o)) >= 4 for o in others)


def created_here(label_rest: list[str], verb: str, core: str) -> bool:
    """A control "VERB <thing>" where <thing> is what the goal creates ("create a new empty playlist" makes "Add
    playlist" the creation), and not the forbidden thing nor a target ("Add to Playlist" adds something to it)."""
    objects = dont_objects(core).get(verb)
    if not objects or not label_rest or label_rest[0] in PREPOSITIONS:
        return False
    if any(_stem_hit(w, objects) for w in label_rest):
        return False
    positive = DONT_OBJECT.sub(" ", core)
    sentences = [x for x in re.split(r"(?<=[.!?;])\s+", positive) if CREATING.search(x)]
    words = {w.casefold() for x in sentences for w in re.findall(r"[a-z]+", x, re.I)}
    return any(_stem_hit(w, words) for w in label_rest)


def labels_in(args: dict[str, Any]) -> list[str]:
    out = []
    for key in LABEL_ARGS:
        value = args.get(key)
        out += [str(v) for v in (value if isinstance(value, list) else [value]) if isinstance(v, str) and v]
    return out


def read_lines(data: dict[str, Any]) -> str:
    """What compute works over: the rows a list read kept (not its summary line), else the text read."""
    rows = data.get("rows")
    if isinstance(rows, list) and rows and all(isinstance(r, str) for r in rows):
        return "\n".join(rows)
    return str(data["text"])


def answer_core(answer: str, supported: Any) -> str:
    """The single supported value inside a sentence answer: a quoted part, the text after "is"/":", or a number."""
    cands: list[str] = re.findall(r"[\"'\u201c\u2018]([^\"'\u201d\u2019]{1,80})[\"'\u201d\u2019]", answer)
    for m in re.finditer(r"(?:\bis|\bare|\bwas|:)\s+(.+?)\s*[.!]?\s*$", answer):
        cands.append(m.group(1).strip())
    cands += re.findall(r"-?\d+(?:[.,]\d+)*", answer)
    found = list(dict.fromkeys(c for c in cands if c and c != answer and supported(c)))
    return found[0] if len(found) == 1 or (found and all(f in found[0] for f in found[1:])) else ""


def pin_front(args: dict[str, Any], surface: str) -> dict[str, Any]:
    """Ref-less actions of an act call aimed at ``surface`` (the window open() just brought forward)."""
    acts = args.get("actions")
    if not isinstance(acts, list) or any(isinstance(a, dict) and (a.get("ref") or a.get("surface")) for a in acts):
        return args  # a ref names its own surface, and one batch cannot mix surfaces
    return {**args, "actions": [{**a, "surface": surface} if isinstance(a, dict) and not a.get("ref")
                                and not a.get("surface") else a for a in acts]}


def decision_key(name: str, args: dict[str, Any]) -> str:
    return json.dumps([name, {k: v for k, v in args.items() if v is not None}], sort_keys=True)


class SkillsSession(PlannerSession):
    def __init__(self, *args: Any, ranker: Any = None, max_elements: int = 40, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.registry = load()
        self.ranker = ranker or DefaultRanker()
        self.max_elements = max_elements
        self.cstate: CompactState | None = None
        self.window_targets: dict[str, Any] = {}
        self.history: list[SkillResult] = []
        self.rejected: list[str] = []  # one-turn notices (invalid decisions, refused finishes)
        self.pending: dict[str, str] = {}  # change kind -> the effectful skill of that kind that did not verify
        self.verified_any = False
        self.result: SessionResult | None = None
        self.started = 0.0
        self.calls_in_skill: list[str] = []
        self.failed_at: dict[str, Any] = {}  # decision key -> where it last failed (refused as a repeat there)
        self.verified_at: dict[str, Any] = {}  # decision key -> where it verified (a moved page may redo it)
        self.pending_commit: list[dict[str, Any]] = []  # a key-only commit the last act's receipt asks for

    # ---------------------------------------------------------------- tiny-grounder calls

    def platform_key(self) -> str:
        return "web" if self.platform == "web" else (self.resolve_desktop_os() or "macos")

    def _fit_args(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        info = self.client.tools.get(tool) if isinstance(self.client.tools, dict) else None
        props = ((getattr(info, "schema", None) or {}).get("properties")) if info is not None else None
        if not props:
            return args
        return {k: v for k, v in args.items() if k in props}

    async def call(self, tool: str, args: dict[str, Any], skill: str = "") -> Receipt:
        result = self.result
        assert result is not None
        if self._gate_stops("before_dispatch", result.turns):
            raise MacroStop("stopped")
        if tool not in self.client.tools:  # a read the server lacks (a bench proxy may hide find): an error receipt
            return Receipt(tool, json.dumps({"error": {"code": "unavailable", "detail": f"no {tool} tool"}}), False,
                           error_code="unavailable", error_detail=f"no {tool} tool")
        args = self._fit_args(tool, args)
        if result.first_dispatch_ms is None:
            result.first_dispatch_ms = round((time.monotonic() - self.started) * 1000, 1)
        try:
            receipt = await self.client.call(tool, args)
        except GrounderError as exc:
            result.calls += 1
            result.error_calls += 1
            result.errors_by_code[exc.code] = result.errors_by_code.get(exc.code, 0) + 1
            self.trace.write("call", turn=result.turns, name=tool, args=args, skill=skill, ok=False, error_code=exc.code,
                             error_detail=exc.detail)
            raise MacroStop("transport" if exc.code == "transport" else exc.code) from exc
        result.calls += 1
        if tool != "done":
            result.receipts.append(receipt.text)
        if not receipt.ok:
            result.error_calls += 1
            code = receipt.error_code or "server_error"
            result.errors_by_code[code] = result.errors_by_code.get(code, 0) + 1
        self.trace.write("call", turn=result.turns, name=tool, args=args, skill=skill, ok=receipt.ok, kind=receipt.kind,
                         surface=receipt.surface, revision=receipt.revision, error_code=receipt.error_code,
                         partial=receipt.partial, refs=len(receipt.refs), elapsed_ms=round(receipt.elapsed_ms, 1),
                         done=receipt.done, receipt=receipt.text)
        if tool in EFFECT_OPS and not (tool == "act" and all(s.get("op") == "read_text" for s in args.get("actions") or [])):
            self.calls_in_skill.append(tool)
        if receipt.surface and receipt.ok:
            self._last_receipt = receipt
        if tool in EFFECT_OPS and receipt.ok and not all(s.get("op") == "read_text" for s in args.get("actions") or [{}]):
            self.pending_commit = commit_actions(receipt) if self.platform != "web" else []
        if tool != "done" and self.cstate is not None:
            self.cstate.observe(receipt, tool)
            self._windows(receipt)
        return receipt

    def _windows(self, receipt: Receipt) -> None:
        data = receipt.data if isinstance(receipt.data, dict) else {}
        if isinstance(data.get("windows"), list):  # Windows: every top-level window, by surface id
            self.window_targets = {str(w["title"]): str(w["surface"]) for w in data["windows"]
                                   if isinstance(w, dict) and w.get("title") and w.get("surface") and w["title"] != "Taskbar"}
        if isinstance(data.get("apps"), list):  # macOS: each app's windows, opened as App::title
            for app in data["apps"]:
                if not isinstance(app, dict):
                    continue
                target = str(app.get("target") or app.get("app") or "")
                for title in app.get("windows") or []:
                    if isinstance(title, str) and title:
                        self.window_targets[title] = {"window": f"{target}::{title}"}

    # ---------------------------------------------------------------- the loop

    def skills(self) -> list[Any]:
        return self.registry.for_platform(self.platform_key())

    def flat_schema(self) -> bool:
        provider = self.provider
        while getattr(provider, "inner", None) is not None:  # the conversation layer wraps the provider
            if getattr(provider, "flat_schema", False):
                return True
            provider = provider.inner
        return type(provider).__name__ == "ClaudeCliProvider" or getattr(provider, "flat_schema", False)

    def user_message(self) -> str:
        assert self.cstate is not None
        parts = [f"Goal: {goal_core(self.goal)}", "", "--- State ---", render(self.cstate, self.window_targets,
                                                                             max_elements=min(self.max_elements, 30))]
        parts += ["", "--- Results so far ---"]
        if self.history:
            for i, r in enumerate(self.history[-12:], max(1, len(self.history) - 11)):
                parts.append(f"{i}. {r.line()}")
                if r.data.get("text") and r is self.history[-1]:
                    parts.append(f"   evidence: {r.data['text'][:1500]}")
        else:
            parts.append("(none yet)")
        nxt = self.next_hint()
        if nxt:
            parts.append(f"Next: {nxt}")
        parts += [f"! {note}" for note in self.rejected]
        parts.append("\nReply with one JSON object: {\"skill\": ..., \"args\": {...}}.")
        return "\n".join(parts)

    async def run(self) -> SessionResult:
        result = SessionResult(outcome="running")
        result.arm = "skills"
        self.result = result
        self.started = time.monotonic()
        desktop_os = self.resolve_desktop_os()
        self.cstate = CompactState(self.goal, self.platform, self.max_elements)
        self.cstate.desktop_os = desktop_os
        skills = self.skills()
        system = skills_prompt(self.platform_key(), [s.line() for s in skills])
        schema = decision_schema(skills, flat=self.flat_schema())
        self.trace.write("session_start", arm="skills", goal=self.goal, platform=self.platform, desktop_os=desktop_os,
                         tools=list(self.client.tools), skills=[s.name for s in skills], system_prompt=system,
                         limits=asdict(self.limits), schema_chars=len(json.dumps(schema)))
        invalid_streak = 0
        last_key, repeat_count = "", 0
        try:
            if "snapshot" in self.client.tools:
                try:
                    await self.call("snapshot", {}, skill="initial")
                    result.auto_calls += 1
                except MacroStop as exc:
                    if str(exc) == "transport":
                        result.outcome = "server_error"
                        return result
            while True:
                if result.turns >= self.limits.max_turns:
                    result.outcome = "turn_cap"
                    break
                if time.monotonic() - self.started >= self.limits.max_wall_seconds:
                    result.outcome = "wall_cap"
                    break
                if self._gate_stops("before_model", result.turns):
                    result.outcome = "stopped"
                    break
                user = self.user_message()
                self.rejected = []
                self.messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
                content = await self._decide(schema, result, user)
                if content is None:
                    break
                if result.first_step_ms is None:
                    result.first_step_ms = round((time.monotonic() - self.started) * 1000, 1)
                parsed = parse_decision(content)
                problem = parsed if isinstance(parsed, str) else ""
                if not problem:
                    name, args = parsed
                    if self.registry.get(name) is not None:
                        args = self.registry.get(name).clean(args)
                    problem = self._validate(name, args)
                if problem:
                    invalid_streak += 1
                    result.invalid_calls += 1
                    result.rejected_decisions += 1
                    self.trace.write("invalid_decision", turn=result.turns, content=content, reason=problem)
                    self.rejected.append(f"Your last reply was refused: {problem}.")
                    if invalid_streak >= MAX_CONSECUTIVE_INVALID:
                        result.outcome = "invalid"
                        break
                    continue
                invalid_streak = 0
                result.skill_sequence.append(name)
                if name == FINISH:
                    status = await self._finish(args, result)
                    if status == "done":
                        result.outcome = "done"
                        break
                    if status == "fatal":
                        result.outcome = "server_error"
                        break
                    continue
                skill = self.registry.get(name)
                assert skill is not None
                if skill.kind == "terminal":
                    status = await self._terminal(skill, args, result)
                    result.outcome = "done" if status == "done" else "server_error"
                    break
                key = decision_key(name, args)
                prior = next((r for r in reversed(self.history) if r.skill == name and r.args == {k: v for k, v in args.items() if v is not None}), None)
                same_read = (prior is not None and prior.ok and skill.kind == "read" and self.history[-1] is prior
                             and self.verified_at.get(key) == self.place())
                failed_here = (prior is not None and not prior.ok and self.history[-1] is prior and name not in SWITCHES
                               and self.failed_at.get(key) == self.place())
                if failed_here:
                    result.repeats += 1
                    self.rejected.append(
                        f"{name} with these arguments just failed here ({prior.error[:120]}) and nothing has changed since: "
                        "change an argument (a field or editor's own label from the result, or omit the target for the "
                        "main editor; to move one value between documents, read_value it there, then replace_text "
                        "or type_into here) or choose another skill.")
                    self.trace.write("repeat", turn=result.turns, skill=name, args=args, failed=True)
                    repeat_count = repeat_count + 1 if key == last_key else 1
                    last_key = key
                    if repeat_count > REPEAT_CAP:
                        result.outcome = "stalled"
                        break
                    continue
                if same_read or (prior is not None and prior.ok and prior.verified is True and skill.kind == "act"
                                 and name not in SWITCHES and self.verified_at.get(key) == self.place()
                                 and not self.changed_since(prior, name, args)):
                    result.repeats += 1
                    self.rejected.append(
                        f"{name} with these arguments was just read here: answer from that result (finish answered), "
                        "or read something else" if same_read else
                        f"{name} with these arguments already worked (verified); do the next step or finish.")
                    self.trace.write("repeat", turn=result.turns, skill=name, args=args)
                    repeat_count = repeat_count + 1 if key == last_key else 1
                    last_key = key
                    if repeat_count > REPEAT_CAP:
                        result.outcome = "stalled"
                        break
                    continue
                outcome = await self._run_skill(skill, args, result)
                if outcome == "fatal":
                    result.outcome = "server_error"
                    break
                if outcome == "stopped":
                    result.outcome = "stopped"
                    break
                last = self.history[-1]
                repeat_count = repeat_count + 1 if key == last_key and not (last.ok and last.verified) else 1
                last_key = key
                if repeat_count > REPEAT_CAP:
                    result.outcome = "stalled"
                    break
        finally:
            result.wall_seconds = round(time.monotonic() - self.started, 3)
            self.trace.write("session_end", **{k: v for k, v in result.record().items() if k != "steps"})
        return result

    def _validate(self, name: str, args: dict[str, Any]) -> str:
        if name == FINISH:
            status = args.get("status")
            if status not in FINISH_STATUSES:
                return f"finish needs status {' or '.join(FINISH_STATUSES)}"
            if status == "answered" and args.get("answer") in (None, "", []):
                return "finish answered needs the answer"
            return ""
        skill = self.registry.get(name)
        if skill is None or skill not in self.skills():
            return f"unknown skill {name!r}"
        if self.must_ask and name not in AFTER_AMBIGUOUS:
            return f"{self.must_ask}; after an ambiguous match only ask_user (naming the candidates) or report_blocked may follow"
        problem = skill.validate(args)
        if not problem and skill.kind == "act":
            problem = self.consent(args)
        if not problem and skill.kind == "act":
            problem = truncated_arg(args)
        if not problem and skill.kind == "act":
            # an item this run created but could not name (created_unnamed) is the run's own: rename may name it
            created = any(r.skill == "create_new" and r.error.startswith("created_unnamed") for r in self.history)
            problem = ungrounded(name, args, self.goal, self.seen_texts(), own_items=created)
        return problem

    def consent(self, args: dict[str, Any]) -> str:
        """An act the user's words forbid: anything after a stop request, or a control named by a held verb."""
        stop, verbs = forbidden(goal_core(self.goal))
        if stop:
            return (f"the user said {stop!r}: take no further action on the page; finish with report_blocked "
                    "saying the request was cancelled")
        for label in labels_in(args):
            words = re.findall(r"[a-z]+", label.casefold())
            core = goal_core(self.goal)
            hit = next((v for v in verbs if words and (words[0].startswith(v) or v.startswith(words[0]) and len(words[0]) >= 4)
                        and not created_here(words[1:], v, core)), "")
            if hit:
                return (f"the user said not to {hit} without their go-ahead, and {label!r} would {hit}: leave it; "
                        "fill in the rest, then finish (completed if the rest is verified)")
        return ""

    def screen_readback_needed(self) -> bool:
        """Whether a setting must be read back from the screen at finish (a subclass whose change was read back by
        the system itself says no)."""
        return True

    async def facts(self, intents: list[Any]) -> Facts:
        """The run's verified steps and the document text before the first change and now (read once, at finish,
        only when an intent is about the document's text)."""
        before = next((r.data["before"] for r in self.history if r.ok and isinstance(r.data.get("before"), str)), None)
        if before is None:
            before = next((strip_tab(r.data["text"]) for r in self.history
                           if r.ok and r.skill == "read_value" and r.data.get("editor") and isinstance(r.data.get("text"), str)), None)
        after = None
        if self.platform_key() != "web" and any(i.kind in ("replace", "type", "append", "prepend", "compute") for i in intents):
            self._skill_name = "postcondition"
            try:
                res = await execute(self.registry.get("read_value"), self.context(), {})
                if res.ok and res.data.get("editor") and isinstance(res.data.get("text"), str):
                    after = strip_tab(res.data["text"])
            except MacroStop:
                after = None
            if after is None:
                # an editor whose text the tree hides: the latest document text a verified change read back
                after = next((r.data["after"] for r in reversed(self.history)
                              if r.ok and r.verified is True and isinstance(r.data.get("after"), str)), None)
        screen = dialog_open = None
        if self.platform_key() != "web" and any(i.kind == "set" for i in intents) and "snapshot" in self.client.tools \
                and self.screen_readback_needed():
            # a setting is read back from the screen as it is now: a fresh snapshot after the last act
            self._skill_name = "postcondition"
            try:
                receipt = await self.call("snapshot", {}, skill="postcondition")
                now = elements_of(receipt) if receipt.ok else []
                title = str(getattr(self.cstate, "title", "") or "")
                screen = [title, receipt.text] + [str(e.get(k) or "") for e in now for k in ("label", "name", "value")]
                buttons = {norm(elem_label(e)) for e in now if str(e.get("role") or "").casefold() == "button"}
                dialog_open = "ok" in buttons and "cancel" in buttons
            except MacroStop:
                screen = dialog_open = None
        return Facts(steps=list(self.history), doc_before=before, doc_after=after, web=self.platform_key() == "web",
                     screen=screen, dialog_open=dialog_open)

    def changed_since(self, prior: Any, name: str, args: dict[str, Any]) -> bool:
        """A save that already worked is worth redoing after a verified change of another kind made since."""
        if change_kind(name, args) != "save":
            return False
        later = self.history[next(i for i, r in enumerate(self.history) if r is prior) + 1:]
        return any(r.ok and r.verified is True and self.registry.get(r.skill) is not None
                   and self.registry.get(r.skill).kind == "act" and change_kind(r.skill, r.args) != "save" for r in later)

    def next_hint(self) -> str:
        """After a verified change: say what the goal still asks (a save) or that finishing is allowed."""
        last = self.history[-1] if self.history else None
        if (last is not None and last.ok and last.data.get("text") and self.registry.get(last.skill) is not None
                and self.registry.get(last.skill).kind == "read" and last.skill != "compute"):
            core = goal_core(self.goal)
            if not goal_intents(core, web=self.platform_key() == "web"):
                # a question: the read is the evidence; reading it again shows nothing new
                return ("the evidence above was read: if it answers the goal, finish answered with that value copied "
                        "exactly (a count it states needs no compute)")
        acts = [(i, r) for i, r in enumerate(self.history) if r.ok and r.verified is True
                and (self.registry.get(r.skill) is not None and self.registry.get(r.skill).kind == "act")]
        if not acts or self.history[-1] is not acts[-1][1]:
            return ""
        saves = [i for i, r in acts if change_kind(r.skill, r.args) == "save"]
        changes = [i for i, r in acts if change_kind(r.skill, r.args) != "save"]
        if SAVE_GOAL.search(goal_core(self.goal)) and changes and (not saves or saves[-1] < changes[-1]):
            return ("the last change is verified; the goal also asks to save, so save next (save_as when the goal "
                    "names a new file or format)")
        if not self.pending:
            return "the last step is verified; if nothing else in the goal is left, finish completed"
        return ""

    def seen_texts(self) -> list[str]:
        """What earlier skills read and the screen shows: the sources an argument may be grounded in."""
        out = [t for r in self.history for t in (*r.texts, r.evidence)]
        st = self.cstate
        if st is not None:
            out.append(str(getattr(st, "title", "") or ""))
            out += [str(getattr(e, "name", "") or "") for e in (getattr(st, "elements", {}) or {}).values()]
            out += [str(w.get("title", "")) if isinstance(w, dict) else str(w) for w in getattr(st, "windows", []) or []]
        out += list(self.window_targets)
        if self.result is not None:  # what tiny-grounder returned lately: document paths, panel contents
            out += self.result.receipts[-30:]
        return out

    async def _decide(self, schema: dict[str, Any], result: SessionResult, state_text: str) -> str | None:
        kwargs: dict[str, Any] = {"thinking": self.limits.thinking, "response_format": response_format(schema)}
        if self.cancel is not None:
            kwargs["cancel"] = self.cancel
        try:
            turn = await asyncio.to_thread(self.provider.chat, self.messages, [], **kwargs)
        except ProviderError as exc:
            if self.cancel is not None and self.cancel.is_set():
                result.outcome = "stopped"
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
        cost = (turn.raw_message or {}).get("cost_usd") if isinstance(turn.raw_message, dict) else None
        step = {"turn": result.turns, **asdict(u), "cache_hit_rate": round(u.cache_hit_rate, 4), "calls": 1,
                "state_chars": len(state_text), "cost_usd": cost}
        result.steps.append(step)
        self.trace.write("model_step", **step, content=turn.content, state=state_text)
        return turn.content

    def context(self) -> SkillContext:
        async def run_one(tool: str, args: dict[str, Any]) -> Receipt:
            if tool == "act" and self._front:
                args = pin_front(args, self._front)
                self._front = ""
            receipt = await self.call(tool, args, skill=self._skill_name)
            if tool == "open" and receipt.ok and receipt.surface and self.platform != "web":
                # the server routes ref-less input to the surface the last act used; after a window switch that is
                # the old window, so the next act names the window open() just brought forward
                self._front = receipt.surface
            return receipt

        return SkillContext(self.platform_key(), run_one, last=self._last_receipt, settle_wait=2.0, goal=self.goal,
                            ranker=self.ranker, state=self.cstate, window_targets=dict(self.window_targets),
                            evidence=[read_lines(r.data) for r in self.history if r.ok and r.skill != "compute"
                                      and isinstance(r.data.get("text"), str)])

    _skill_name = ""
    _front = ""
    must_ask = ""
    _last_receipt: Receipt | None = None

    def place(self) -> tuple[str, str, str]:
        """Where the front surface is (url, title, folder): a verified act redone from another place is not a repeat."""
        st = self.cstate
        if st is None:
            return ("", "", "")
        return (str(getattr(st, "url", "") or ""), str(getattr(st, "title", "") or ""),
                str(getattr(st, "current_folder", "") or ""))

    async def _run_skill(self, skill: Any, args: dict[str, Any], result: SessionResult) -> str:
        self._skill_name = skill.name
        self.calls_in_skill = []
        before = result.calls
        ctx = self.context()
        where = self.place()
        res = await execute(skill, ctx, args)
        res.calls = result.calls - before
        fatal = any(a.endswith(": transport") or a.endswith("transport") for a in res.attempts)
        stopped = any(a.endswith("stopped") for a in res.attempts)
        # keep the summary current: one snapshot after a skill that changed something and ended on a non-listing
        if not fatal and not stopped and self.calls_in_skill and ctx.last is not None and ctx.last.tool not in ("snapshot", "open") \
                and "snapshot" in self.client.tools:
            try:
                self._skill_name = "refresh"
                await self.call("snapshot", {}, skill="refresh")
                result.auto_calls += 1
            except MacroStop:
                pass
        self.history.append(res)
        result.skill_calls += 1
        if not res.ok:
            self.failed_at[decision_key(skill.name, args)] = self.place()
        if (skill.kind == "act" and not res.ok and res.error.startswith("ambiguous")
                and (skill.name in DESTRUCTIVE or "the goal fits several" in res.error)):
            # the goal's item fits several: never pick one by retrying (a vague click description may retry)
            self.must_ask = res.error.split(";")[0]
        effectful = bool(self.calls_in_skill)
        if skill.kind == "act":
            if res.ok and res.verified is True:
                result.skills_verified += 1
                self.pending.pop(change_kind(skill.name, args), None)
                self.verified_any = True
                self.verified_at[decision_key(skill.name, args)] = where
            elif res.ok and res.verified is None:
                pass  # nothing to check (a read-like act): neither proves nor disproves the goal
            else:
                if res.ok:
                    result.skills_unverified += 1
                else:
                    result.skills_failed += 1
                if effectful:
                    self.pending[change_kind(skill.name, args)] = res.line()
        elif not res.ok:
            result.skills_failed += 1
        else:
            self.verified_at[decision_key(skill.name, args)] = where  # a read: where it was read
        self.trace.write("skill", turn=result.turns, **res.record(), effectful=effectful, notes=res.notes,
                         texts=[t[:2000] for t in res.texts])
        if fatal:
            return "fatal"
        if stopped:
            return "stopped"
        return "ok"

    def _goal_intents(self, core: str) -> list[Any]:
        return goal_intents(core, web=self.platform_key() == "web")

    def _unmet(self, intents: list[Any], facts: Facts) -> list[str]:
        return unmet(intents, facts)

    async def _finish(self, args: dict[str, Any], result: SessionResult) -> str:
        status = args["status"]
        evidence = [t for r in self.history for t in r.texts]
        if isinstance(args.get("answer"), str) and args["answer"].strip() and (status == "answered" or QUESTION.search(goal_core(self.goal))):
            if not answer_support(args["answer"], result.receipts, evidence):
                # a sentence around the value ("The port ... is 6570."): the one part of it that was read
                core = answer_core(args["answer"], lambda c: bool(answer_support(c, result.receipts, evidence)))
                if core:
                    self.trace.write("answer_core", answer=args["answer"], core=core)
                    args = {**args, "answer": core}
            if (status == "completed" and answer_support(args["answer"], result.receipts, evidence)
                    and (asks(goal_core(self.goal)) or not changes(goal_core(self.goal), self.platform_key() == "web"))):
                # a completion that carries a value read on screen is an answer (small models pick "completed"
                # for questions); a filler note ("Message sent") stays a completion. A goal that asks for a change
                # never converts: its completion is checked by the postcondition below
                status = "answered"
                self.trace.write("completed_as_answer", answer=args["answer"])
        if status == "completed":
            intents = self._goal_intents(goal_core(self.goal))
            # a selection changes nothing the goal checks unless the goal asks for one: an unverified
            # find_and_select does not hold back a finish whose postcondition is checked below
            blocking = {k: v for k, v in self.pending.items()
                        if not (k.startswith("find_and_select") and not any(i.kind == "select" for i in intents))}
            why = blocking and ("a change is not verified (" + "; ".join(blocking.values()) + ")")
            if not why and asks(goal_core(self.goal)) and not changes(goal_core(self.goal), self.platform_key() == "web"):
                # a question is finished by its answer: reaching the page that shows it is not the answer
                why = ("the goal asks a question: finish answered with the value copied exactly from what was read")
            if not why and not self.verified_any:
                why = "no skill result is verified yet"
            if not why:
                # the goal-derived postcondition: every intent met by a verified change of its kind, on its target
                problems = self._unmet(intents, await self.facts(intents))
                self.trace.write("postcondition", intents=[i.label() for i in intents], unmet=problems)
                why = "; ".join(problems)
            payload = {"completed": True}
        else:
            evidence = [t for r in self.history for t in r.texts]
            support = answer_support(args["answer"], result.receipts, evidence)
            core = goal_core(self.goal)
            why = "" if support else (f"the answer {args['answer']!r} does not appear in anything read so far; "
                                      "read it first (read_value or read_rows) and copy it exactly")
            if not ANSWER_CUE.search(core) and [i for i in self._goal_intents(core) if i.kind != "answer_from"]:
                # a goal that asks for a change is finished by the change, not by an answer that names it
                why = "the goal asks for a change, not an answer: finish completed once the change is verified"
            why = why or answer_shape_problem(self.goal, args["answer"])
            if not why:
                # a question (or a "retrieve X and Y" request) that asks for several parts is answered only when the answer covers each of them
                parts = asked_parts(turns_of(core)[-1])
                missing = uncovered(parts, str(args["answer"]), [*evidence, *result.receipts[-30:]]) if parts else []
                if missing:
                    why = (f"the question asks for {' and '.join(p for p, _ in parts)}, and the answer does not give "
                           f"{' or '.join(missing)} (nothing read under that label): read each part and answer with "
                           "all of them, or report_blocked")
                    self.trace.write("answer_uncovered", parts=[p for p, _ in parts], missing=missing)
            if support == "derived":
                self.trace.write("answer_derived", answer=args["answer"])
            payload = {"answered": args["answer"]}
        if not why and status == "completed" and self.pending_commit:
            # the server says the last edit is still open (an inline editor, a date field): commit it before done
            actions, self.pending_commit = self.pending_commit, []
            self._skill_name = "commit"
            try:
                await self.call("act", {"actions": actions}, skill="commit")
                result.auto_calls += 1
            except MacroStop:
                pass
        if why:
            result.done_refused += 1
            self.trace.write("finish_refused", turn=result.turns, args=args, reason=why)
            if result.done_refused <= DONE_REFUSAL_CAP:
                self.rejected.append(f"finish refused: {why}.")
                return "refused"
            result.done_unverified += 1
            payload = {"blocked": f"could not verify the result: {why}"}
        return await self._send_done(payload, result)

    async def _terminal(self, skill: Any, args: dict[str, Any], result: SessionResult) -> str:
        text = str(args.get("question") or args.get("reason") or skill.done_tag).strip()
        if skill.name == "ask_user" and not text.endswith("?"):
            text = text.rstrip(".") + "?"
        result.handback = text
        self.trace.write("skill", turn=result.turns, skill=skill.name, args=args, ok=True, verified=None, evidence=text,
                         error="", attempts=[], calls=1)
        return await self._send_done({skill.done_tag: text}, result)

    async def _send_done(self, payload: dict[str, Any], result: SessionResult) -> str:
        try:
            receipt = await self.call("done", {"result": payload}, skill="finish")
        except MacroStop as exc:
            return "fatal" if str(exc) == "transport" else "error"
        result.done_called = True
        result.done_args = {"result": payload}
        key = next(iter(payload))
        result.answer = payload[key] if key == "answered" else payload
        self.trace.write("done", result=payload, ok=receipt.ok)
        return "done"


__all__ = ["SkillsSession", "answer_support", "parse_decision", "skills_prompt"]
