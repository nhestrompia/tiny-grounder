"""The skill contract: a generic UI pattern the planner runs as a fixed sequence of tiny-grounder calls.

A small model plans at the skill level only. It picks one skill from a short list and fills in its arguments; the
planner runs the skill's body (ordered attempts, each a fallback for the one before), then checks the result with
tiny-grounder reads and hands back ``{ok, verified, evidence, error}``. Skills are UI patterns (rename an item, save
under a path, read a document), never per-app or per-task scripts, and they take elements as descriptions or texts,
never refs: the skill resolves them with ``find``/``snapshot`` through a pluggable ranker (ranker.py).

The registry is built for hundreds of skills: one module per skill under ``skills/library``, each exporting
``SKILL``; ``registry.load()`` imports them all. A skill declares

- ``name``/``description`` (one line, shown to the model),
- ``args``: a JSON schema of its arguments (properties plus required), so the model's output can be constrained,
- ``preconditions``: checks that refuse a call before anything is dispatched (guards included),
- ``attempts``: the body, ordered fallbacks; an attempt that fails (or, for idempotent skills, whose result does
  not verify) hands over to the next,
- ``check``: the postcondition, a tiny-grounder read that says whether the effect is really there.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..client import Receipt
from ..procedures.macros import DESKTOP, MAC, WEB, WINDOWS, MacroContext, MacroStop

ALL = frozenset({MAC, WINDOWS, WEB})
EVIDENCE_CHARS = 1500


class SkillStop(MacroStop):
    """An attempt cannot go on. ``final`` stops the whole skill (the next fallback would hit the same wall: the
    element is missing or ambiguous); otherwise the next attempt runs."""

    def __init__(self, code: str, detail: str = "", final: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.final = final

    def __str__(self) -> str:
        return f"{self.code}: {self.detail}" if self.detail else self.code


PLACEHOLDERS = ("", "null", "none", "nil", "n/a", "true", "false", "undefined")


def focus_refused(receipt: Any) -> bool:
    data = getattr(receipt, "data", None)
    steps = data.get("steps") if isinstance(data, dict) else None
    return any(isinstance(st, dict) and st.get("status") == "failed" and isinstance(st.get("error"), dict)
               and st["error"].get("code") == "unavailable" and "focus" in str(st["error"].get("detail", ""))
               for st in steps or [])


@dataclass
class SkillContext(MacroContext):
    """A macro context plus what skills need: the goal, element resolution, a log of read evidence."""

    goal: str = ""
    ranker: Any = None  # an ElementRanker (ranker.py); the session sets the default
    state: Any = None  # the session's CompactState: the latest elements, title, windows (read-only here)
    texts: list[str] = field(default_factory=list)  # text the skill read (evidence that answers may cite)
    data: dict[str, Any] = field(default_factory=dict)  # structured output of a read skill (rows, count, text)
    window_targets: dict[str, Any] = field(default_factory=dict)  # open window title -> its open() destination
    evidence: list[str] = field(default_factory=list)  # what earlier reads returned, newest last (compute uses it)

    @property
    def on_windows(self) -> bool:
        return self.platform == WINDOWS

    @property
    def web(self) -> bool:
        return self.platform == WEB

    def fail(self, code: str, detail: str = "", final: bool = False) -> None:
        raise SkillStop(code, detail, final)

    async def act(self, *steps: dict[str, Any], stop_on_error: bool = True) -> Any:
        """An act; input the window refused (no foreground focus) raises that window again and retries once, and a
        second refusal stops the skill (nothing more is typed into whatever has focus)."""
        receipt = await super().act(*steps, stop_on_error=stop_on_error)
        if not focus_refused(receipt):
            return receipt
        if receipt.surface:
            await self.run("open", {"destination": receipt.surface}, stop_on_error=False)
        receipt = await super().act(*steps, stop_on_error=stop_on_error)
        if focus_refused(receipt) and stop_on_error:
            self.fail("no_focus", "the window did not take keyboard focus, so the input was refused")
        return receipt

    async def resolve(self, description: str, kind: str = "any", surface: str = "") -> dict[str, Any]:
        """The one element ``description`` names, or a final SkillStop (not_found / ambiguous, with candidates)."""
        from .ranker import resolve  # local: ranker imports this module

        return await resolve(self, description, kind, surface)

    def read(self, text: str) -> None:
        if text:
            self.texts.append(text)


Check = Callable[[SkillContext, dict[str, Any]], Awaitable[tuple[bool | None, str]]]
Body = Callable[[SkillContext, dict[str, Any]], Awaitable[None]]
Precondition = Callable[[SkillContext, dict[str, Any]], str]  # "" = fine, else why the call is refused


@dataclass(frozen=True)
class Attempt:
    name: str
    run: Body
    platforms: frozenset[str] = ALL


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    properties: dict[str, Any]
    required: tuple[str, ...]
    attempts: tuple[Attempt, ...]
    check: Check | None = None
    platforms: frozenset[str] = ALL
    preconditions: tuple[Precondition, ...] = ()
    kind: str = "act"  # act (changes the app) | read (returns evidence) | terminal (ends the run)
    retry_unverified: bool = False  # idempotent: an unverified attempt may hand over to the next attempt
    done_tag: str = ""  # terminal skills: the done result tag (blocked | not_found)
    rule: Callable[[dict[str, Any]], str] | None = None  # a decision this skill refuses before running (why, else "")

    def args_schema(self) -> dict[str, Any]:
        """Every declared key is required in the grammar (optional keys take null): a small model then never skips
        an argument it needs, and decoding never has to choose whether to emit a key."""
        props: dict[str, Any] = {}
        for key, spec in self.properties.items():
            spec = {k: v for k, v in spec.items() if k != "description"}
            props[key] = spec if key in self.required else {"anyOf": [spec, {"type": "null"}]}
        return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}

    def attempts_for(self, platform: str) -> list[Attempt]:
        return [a for a in self.attempts if platform in a.platforms]

    def clean(self, args: Any) -> Any:
        """Optional arguments a small model fills with placeholders ("null", "none", "true" for a text) become null;
        "true"/"false" strings for a boolean become booleans."""
        if not isinstance(args, dict):
            return args
        out = dict(args)
        for key, value in args.items():
            spec = self.properties.get(key) or {}
            if not isinstance(value, str):
                continue
            low = value.strip().casefold()
            if spec.get("type") == "boolean" and low in ("true", "false"):
                out[key] = low == "true"
            elif key not in self.required and spec.get("type") == "string" and low in PLACEHOLDERS:
                out[key] = None
        return out

    def validate(self, args: Any) -> str:
        if not isinstance(args, dict):
            return f"{self.name}: args must be an object"
        unknown = [k for k in args if k not in self.properties]
        if unknown:
            return f"{self.name} has no argument {unknown[0]!r}; it takes {', '.join(self.properties) or 'none'}"
        missing = [k for k in self.required if args.get(k) in (None, "", [])]
        if missing:
            return f"{self.name} needs {', '.join(missing)}"
        for key, value in args.items():
            if value is None:
                continue
            want = self.properties[key].get("type")
            if want == "string" and not isinstance(value, str):
                return f"{self.name}.{key} must be a string"
            if want == "boolean" and not isinstance(value, bool):
                return f"{self.name}.{key} must be true or false"
            if want == "integer" and not (isinstance(value, int) and not isinstance(value, bool)):
                return f"{self.name}.{key} must be an integer"
            if want == "array" and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                return f"{self.name}.{key} must be a list of strings"
            enum = self.properties[key].get("enum")
            if enum and value not in enum:
                return f"{self.name}.{key} must be one of {', '.join(map(str, enum))}"
        return self.rule(args) if self.rule else ""

    def line(self) -> str:
        """The one-line entry the model sees: name(args) - description."""
        sig = ", ".join(k if k in self.required else f"{k}?" for k in self.properties)
        return f"{self.name}({sig}) - {self.description}"


@dataclass
class SkillResult:
    skill: str
    args: dict[str, Any]
    ok: bool
    verified: bool | None = None
    evidence: str = ""
    error: str = ""
    attempts: list[str] = field(default_factory=list)  # attempt names tried, in order, with their outcome
    notes: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)
    calls: int = 0

    def record(self) -> dict[str, Any]:
        return {"skill": self.skill, "args": self.args, "ok": self.ok, "verified": self.verified,
                "evidence": self.evidence, "error": self.error, "attempts": self.attempts, "calls": self.calls}

    def line(self) -> str:
        args = ", ".join(f"{k}={v!r}" for k, v in self.args.items() if v not in (None, "", []))
        head = f"{self.skill}({args})"
        if not self.ok:
            out = f"{head} -> failed: {self.error}"
        elif self.verified is True:
            out = f"{head} -> ok, verified: {self.evidence}"
        elif self.verified is False:
            out = f"{head} -> ran, NOT verified: {self.evidence}"
        else:
            out = f"{head} -> ok" + (f": {self.evidence}" if self.evidence else "")
        if self.notes:
            out += " | " + " | ".join(self.notes[-2:])
        return out


def mod_key(ctx: SkillContext, key: str) -> str:
    return f"{ctx.mod}+{key}"


async def execute(skill: Skill, ctx: SkillContext, args: dict[str, Any]) -> SkillResult:
    """Run a skill: preconditions, then each attempt in order until one verifies (or, for non-idempotent skills,
    until one runs without an error), then the postcondition. Never raises for app-level failures."""
    args = {k: v for k, v in args.items() if v is not None}
    out = SkillResult(skill.name, args, ok=False)
    for pre in skill.preconditions:
        why = pre(ctx, args)
        if why:
            out.error = f"refused: {why}"
            return out
    attempts = skill.attempts_for(ctx.platform)
    if not attempts:
        out.error = f"{skill.name} is not available on this platform"
        return out
    last_error = ""
    for attempt in attempts:
        try:
            await attempt.run(ctx, dict(args))
        except SkillStop as exc:
            if exc.code != "skipped" or not last_error:  # an attempt that does not apply keeps the real error
                last_error = str(exc)
            out.attempts.append(f"{attempt.name}: {exc}")
            if exc.final or exc.code in ("transport", "stopped"):
                break
            continue
        except MacroStop as exc:  # a macro step's receipt was an error
            last_error = str(exc) or "error"
            out.attempts.append(f"{attempt.name}: {last_error}")
            if last_error in ("transport", "stopped"):
                break
            continue
        if skill.check is None:
            out.attempts.append(f"{attempt.name}: ok")
            out.ok, out.verified = True, None
            break
        try:
            verified, evidence = await skill.check(ctx, args)
        except MacroStop as exc:
            verified, evidence = False, f"the check could not run ({exc})"
        except Exception as exc:  # a check never breaks the run; it just cannot vouch for the result
            verified, evidence = False, f"the check could not run ({type(exc).__name__}: {exc})"
        out.attempts.append(f"{attempt.name}: {'verified' if verified else 'unverified' if verified is False else 'ok'}")
        out.ok, out.verified, out.evidence = True, verified, evidence
        if verified is not False or not skill.retry_unverified:
            break
    if not out.ok:
        out.error = last_error or "no attempt succeeded"
    out.notes = list(ctx.notes)
    out.texts = list(ctx.texts)
    out.data = dict(ctx.data)
    return out


__all__ = ["ALL", "DESKTOP", "MAC", "WEB", "WINDOWS", "Attempt", "Skill", "SkillContext", "SkillResult", "SkillStop",
           "execute", "mod_key", "Receipt", "EVIDENCE_CHARS"]


# argument schema shorthands for skill modules
def arg(desc: str, type_: str = "string", **extra: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {"type": type_, "description": desc, **extra}
    if type_ == "array":
        spec.setdefault("items", {"type": "string"})
    # no maxLength: llama.cpp expands x{0,N} into N nested grammar rules per field; max_tokens bounds a reply anyway
    return spec
