"""Learned recipes: the agent remembers what it verified, so the next time needs fewer model calls.

Local only (``~/.grounder-voice/recipes.jsonl``), never committed, and OFF in every benchmark config (the everyday
benchmark must stay held out). Two kinds of entries:

* **step**: a step that verified but needed a model pick, a fallback or a skill. Key: app/window signature + step type
  + normalised target phrase. Value: the resolved control (label, role, ancestor labels; never a ref) and the path
  that solved it. The rule layer tries it first; the receipt still has to verify, so a stale entry cannot make a
  false success.
* **request**: a whole request that ended done-verified, as its step list with the request's own words turned into
  slots ("add {text} to {place}"). A matching request reuses the plan and skips the split call; each step is still
  executed and verified.

Updating: a verified hit raises confidence, a failed hit demotes it, two failures delete it, newer resolutions
replace older ones. Values typed by the user (step texts, passwords, secure fields) are never stored: request
recipes keep slot names, step entries keep UI labels. A multi-step pattern seen verified in 3+ different requests is
written out as a candidate skill for review (``~/.grounder-voice/learned/``), never enabled automatically.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

from .steps import Step

TEXT_ARGS = ("text", "query", "new_name", "option", "path", "find")  # what the user said: slots, never stored
SLOT_ARGS = ("text", "query", "place", "target", "item", "new_name", "option", "destination", "setting", "control",
             "tab", "path", "find")
SECURE = re.compile(r"(?i)password|passcode|pin|secret|token|credit card|card number|cvv|ssn")
CANDIDATE_MIN = 3
WEB_OPEN_ARGS = frozenset(("url", "address", "query", "site", "site_query", "expect", "intent", "strict",
                           "site_host", "site_search", "first", "play"))
SLOT = re.compile(r"\{\w+\}")
ENGINE_HOSTS = ("bing.com", "google.com", "duckduckgo.com", "yahoo.com", "search.yahoo.com")


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").casefold()).split())


def entry_id(kind: str, key: str) -> str:
    return hashlib.sha1(f"{kind}:{key}".encode()).hexdigest()[:10]


def _has_slot(value: Any) -> bool:
    if isinstance(value, str):
        return SLOT.search(value) is not None
    if isinstance(value, (list, tuple)):
        return any(_has_slot(v) for v in value)
    if isinstance(value, dict):
        return any(_has_slot(v) for v in value.values())
    return False


def _is_web_open(step: dict[str, Any]) -> bool:
    args = step.get("args")
    return step.get("type") == "open" and isinstance(args, dict) and (
        "app" not in args or any(k in args for k in WEB_OPEN_ARGS))


def _search_host(value: Any) -> str:
    a = re.sub(r"^[a-z][a-z0-9+.-]*://", "", str(value or "").casefold()).removeprefix("www.")
    host = a.split("/")[0].split("?")[0]
    return next((h for h in ENGINE_HOSTS if host == h or host.endswith("." + h)), "")


def _recipe_ok(pattern: str, steps: list[dict[str, Any]]) -> bool:
    """A request recipe is only reusable when its stored steps are the request's slots, not one request's resolution.
    A web navigation/search bakes in a site, URL and page words from the request that was learned: never replay it
    for other words (and never let a stored engine URL keep an old default engine alive)."""
    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get("args"), dict):
            return False
        if not _is_web_open(step):
            continue
        if _has_slot(step["args"]):
            return False
        args = step["args"]
        host = _search_host(args.get("address") or args.get("url"))
        if host:
            engine = re.escape(host.split(".")[0])
            explicit = rf"(?:^{engine}\b|^(?:search|look(?: up)?)\s+(?:(?:on|with|using)\s+)?(?:the\s+)?{engine}\s+for\b|" \
                       rf"\s+(?:on|with|using)\s+(?:the\s+)?{engine}$)"
            if not re.search(explicit, pattern):
                return False
    return True


def request_pattern(request: str, steps: list[Step]) -> tuple[str, list[dict[str, Any]]] | None:
    """The request with its step arguments turned into slots, and the steps referring to those slots.
    None when an argument cannot be found in the request (it would have to be stored as a value)."""
    pattern = norm(request)
    templated: list[dict[str, Any]] = []
    slots = 0
    for step in steps:
        args: dict[str, Any] = {}
        for key, value in step.args.items():
            if key in SLOT_ARGS and isinstance(value, str) and value.strip():
                v = norm(value)
                if v and v in pattern:
                    name = f"{key}{slots}"
                    slots += 1
                    pattern = pattern.replace(v, "{" + name + "}", 1)
                    args[key] = "{" + name + "}"
                    continue
                if key in TEXT_ARGS:
                    return None  # user text that is not in the request's words: never store it
                args[key] = value  # a fixed UI word the grammar supplied (an app name, "dark mode")
            elif not isinstance(value, str) or key not in TEXT_ARGS:
                args[key] = value
        templated.append({"type": step.type, "args": args})
    if not _recipe_ok(pattern, templated):
        return None
    return pattern, templated


def match_pattern(pattern: str, request: str) -> dict[str, str] | None:
    parts = re.split(r"(\{\w+\})", pattern)
    rx = "".join(f"(?P<{p[1:-1]}>.+?)" if p.startswith("{") else re.escape(p) for p in parts)
    m = re.fullmatch(rx, norm(request))
    return m.groupdict() if m else None


class RecipeStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.entries: dict[str, dict[str, Any]] = {}
        self.load()

    # ------------------------------------------------------------------ storage

    def load(self) -> None:
        self.entries = {}
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    e = json.loads(line)
                    if e.get("kind") == "request" and (
                            not isinstance(e.get("steps"), list) or not _recipe_ok(str(e.get("key") or ""), e["steps"])):
                        continue  # a recipe from an older build (a baked-in search URL or query): never reuse it
                    self.entries[e["id"]] = e
                except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
                    continue
        except OSError:
            pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in self.entries.values()), encoding="utf-8")
        tmp.replace(self.path)

    def all(self) -> list[dict[str, Any]]:
        return sorted(self.entries.values(), key=lambda e: -e.get("updated", 0))

    def get(self, ident: str) -> dict[str, Any] | None:
        return self.entries.get(ident)

    def delete(self, ident: str) -> bool:
        found = self.entries.pop(ident, None) is not None
        self.save()
        return found

    def clear(self) -> None:
        self.entries = {}
        self.save()

    # ------------------------------------------------------------------ step memory

    def step_key(self, signature: str, step_type: str, phrase: str) -> str:
        return f"{norm(signature)}|{step_type}|{norm(phrase)}"

    def lookup_step(self, signature: str, step_type: str, phrase: str) -> dict[str, Any] | None:
        return self.entries.get(entry_id("step", self.step_key(signature, step_type, phrase)))

    def remember_step(self, signature: str, step_type: str, phrase: str, control: dict[str, Any], path: str) -> None:
        if SECURE.search(phrase) or SECURE.search(str(control.get("label", ""))):
            return
        key = self.step_key(signature, step_type, phrase)
        ident = entry_id("step", key)
        old = self.entries.get(ident)
        self.entries[ident] = {
            "id": ident, "kind": "step", "key": key, "updated": time.time(), "path": path,
            "control": {k: control.get(k) for k in ("label", "role", "ancestors") if control.get(k)},
            "confidence": min(1.0, (old or {}).get("confidence", 0.5) + 0.1) if old else 0.6, "failures": 0,
        }
        self.save()

    # ------------------------------------------------------------------ aliases (confirmed asks)

    def remember_alias(self, app: str, phrase: str, label: str, request: str = "") -> str | None:
        """A spoken phrase the user confirmed means ``label`` in ``app`` ("battery" -> "Energy"). Stored only after the
        request's postcondition passed on the landed control; demoted and deleted like any entry (``hit``)."""
        if SECURE.search(phrase) or SECURE.search(label):
            return None
        key = f"{norm(app)}|{norm(phrase)}"
        ident = entry_id("alias", key)
        old = self.entries.get(ident)
        self.entries[ident] = {"id": ident, "kind": "alias", "key": key, "app": norm(app), "phrase": norm(phrase),
                               "label": label, "updated": time.time(), "path": "confirmed",
                               "confidence": min(1.0, (old or {}).get("confidence", 0.6) + 0.1) if old else 0.7,
                               "failures": 0}
        self.save()
        return ident

    def aliases(self, app: str) -> list[dict[str, Any]]:
        return [e for e in self.all() if e["kind"] == "alias" and e.get("app") == norm(app)]

    def set_pending_ask(self, ask: dict[str, Any] | None) -> None:
        """The one open question ("Did you mean Energy?"): kept until the next request answers it."""
        self.entries.pop("pending-ask", None)
        if ask:
            self.entries["pending-ask"] = {"id": "pending-ask", "kind": "pending", "key": "pending-ask", "updated": time.time(), "confidence": 1.0, "failures": 0, **ask}
        self.save()

    def pending_ask(self) -> dict[str, Any] | None:
        return self.entries.get("pending-ask")

    # ------------------------------------------------------------------ request memory

    def lookup_request(self, request: str) -> tuple[dict[str, Any], list[Step]] | None:
        for e in self.all():
            if e["kind"] != "request":
                continue
            if not isinstance(e.get("steps"), list) or not _recipe_ok(str(e.get("key") or ""), e["steps"]):
                continue
            slots = match_pattern(e["key"], request)
            if slots is None:
                continue
            steps = []
            for s in e["steps"]:
                args = {k: (_fill(v, slots, request) if isinstance(v, str) else v) for k, v in s["args"].items()}
                steps.append(Step(s["type"], args, source="memory"))
            return e, steps
        return None

    def remember_request(self, request: str, steps: list[Step]) -> str | None:
        got = request_pattern(request, steps)
        if got is None or any(SECURE.search(str(s.args)) for s in steps):
            return None
        pattern, templated = got
        ident = entry_id("request", pattern)
        old = self.entries.get(ident)
        self.entries[ident] = {"id": ident, "kind": "request", "key": pattern, "steps": templated, "updated": time.time(),
                               "confidence": min(1.0, old["confidence"] + 0.1) if old else 0.6, "failures": 0,
                               "requests": sorted(set((old or {}).get("requests", [])) | {entry_id("r", norm(request))})}
        self.save()
        return ident

    # ------------------------------------------------------------------ feedback

    def hit(self, ident: str, verified: bool) -> None:
        e = self.entries.get(ident)
        if e is None:
            return
        if verified:
            e["confidence"] = min(1.0, e.get("confidence", 0.5) + 0.1)
            e["failures"] = 0
        else:
            e["failures"] = e.get("failures", 0) + 1
            e["confidence"] = max(0.0, e.get("confidence", 0.5) - 0.3)
            if e["failures"] >= 2:
                del self.entries[ident]
        if ident in self.entries:
            self.entries[ident]["updated"] = time.time()
        self.save()

    # ------------------------------------------------------------------ candidate skills

    def candidate_skills(self, out_dir: Path | str) -> list[Path]:
        """Step-type sequences (of 2+ steps) that verified in CANDIDATE_MIN+ different request recipes, written out
        for review. Never registered in the skills library by this code."""
        seqs: Counter[tuple[str, ...]] = Counter()
        examples: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for e in self.entries.values():
            if e["kind"] != "request" or len(e["steps"]) < 2:
                continue
            seq = tuple(s["type"] for s in e["steps"])
            seqs[seq] += len(e.get("requests") or [1])  # different requests, not repeats of one
            examples.setdefault(seq, []).append({"pattern": e["key"], "steps": e["steps"]})
        written = []
        out = Path(out_dir)
        for seq, n in seqs.items():
            if n < CANDIDATE_MIN:
                continue
            out.mkdir(parents=True, exist_ok=True)
            name = "_".join(seq)
            path = out / f"{name}.json"
            path.write_text(json.dumps({"candidate_skill": name, "status": "review: not enabled", "seen": n,
                                        "examples": examples[seq][:5]}, indent=2, ensure_ascii=False), encoding="utf-8")
            written.append(path)
        return written


def _fill(value: str, slots: dict[str, str], request: str) -> str:
    from .steps import _orig

    def sub(m: re.Match[str]) -> str:
        got = slots.get(m.group(1))
        return _orig(request, got) if got is not None else m.group(0)  # the request's own case and punctuation
    return re.sub(r"\{(\w+)\}", sub, value)


__all__ = ["RecipeStore", "request_pattern", "match_pattern"]
