"""Step schema for the step-split pilot: the compiler's typed steps in a compact "slot form".

voice-v0's compiler (planner/src/grounder_planner/assistant/steps.py) emits ``Step(type, args, source)``. The slot form
keeps exactly the arguments a step's meaning depends on and drops what the executor derives from them:

* ``source`` (the clause the step came from) is dropped.
* A one-step web intent's ``open`` keeps ``intent`` and ``query``; ``address``/``url``/``expect``/``site``/``strict``
  are derived from those two by the URL templates. ``query`` is the intent's subject (``site_query`` when the
  intent names a site, else ``query``, minus the intent's own leading word such as "weather").
* ``read`` keeps no argument: the grammar's question is the request clause itself and a web read's answer kind is
  derived from the intent.
* ``toggle(dark mode)`` drops ``appearance`` (derived from ``on``); ``click(first_result)`` keeps only ``target``.

Every step type has a fixed set of argument keys, all required in model output (optional values are ``null``), so a
json_schema grammar can constrain the output fully. ``{"steps": []}`` means "I can't do this" (an abstention).
"""
from __future__ import annotations

import json
import re
from typing import Any

WEB_INTENTS = ["weather", "convert", "translate", "define", "directions", "place", "music", "video", "news", "chart",
               "price", "wiki", "search", "site"]
USER_FOLDERS = ["Desktop", "Documents", "Downloads", "Pictures", "Music", "Movies", "Videos", "Home"]
SETTING_NAMES = ["appearance", "accent color", "scroll bars", "dock magnification", "dock hiding", "minimize effect",
                 "key repeat", "24-hour time", "clock seconds", "natural scrolling", "bluetooth", "wifi", "night light",
                 "do not disturb", "transparency", "animations", "clipboard history", "location",
                 "set time automatically"]

S = {"type": "string"}
NS = {"type": ["string", "null"]}
NB = {"type": ["boolean", "null"]}
NN = {"type": ["number", "null"]}

# type -> {arg: json schema}; every key is required in model output
ARGS: dict[str, dict[str, Any]] = {
    "open": {"app": S},
    "open_web": {"intent": {"type": "string", "enum": WEB_INTENTS}, "query": S},  # serialised as type "open"
    "quit": {"app": S},
    "go_to": {"place": S, "tab": NB},
    "search": {"query": S},
    "click": {"target": S},
    "type": {"text": S, "field": NS},
    "toggle": {"setting": S, "on": {"type": "boolean"}},
    "setting": {"name": {"type": "string", "enum": SETTING_NAMES}, "on": NB, "value": NS},
    "select": {"control": S, "option": S},
    "set_value": {"control": S, "value": {"type": ["number", "string", "null"]}, "unit": NS, "delta": NN},
    "read": {},
    "key": {"keys": S},
    "confirm": {},
    "save": {},
    "save_as": {"path": S},
    "rename": {"item": S, "new_name": S},
    "replace": {"find": S, "text": S},
    "append": {"text": S},
    "copy": {"item": S, "destination": S},
    "move": {"item": S, "destination": S},
    "menu": {"path": {"type": "array", "items": S, "minItems": 1, "maxItems": 4}},
    "close_tab": {"tab": NS},
    "open_folder": {"folder": {"type": "string", "enum": USER_FOLDERS}},
    "open_item": {"item": S, "app": NS},
    "find_file": {"name": S},
    "new_folder": {"name": S, "place": {"type": ["string", "null"], "enum": USER_FOLDERS + [None]}},
    "duplicate": {"item": S},
    "add_note": {"text": S},
    "add_reminder": {"text": S},
    "new_text_file": {"name": S, "place": {"type": ["string", "null"], "enum": USER_FOLDERS + [None]}, "text": S},
}
STEP_KINDS = sorted({("open" if k == "open_web" else k) for k in ARGS})


def step_variant(kind: str) -> dict[str, Any]:
    args = ARGS[kind]
    return {"type": "object", "additionalProperties": False, "required": ["type", "args"], "properties": {
        "type": {"type": "string", "enum": ["open" if kind == "open_web" else kind]},
        "args": {"type": "object", "additionalProperties": False, "required": list(args), "properties": args}}}


def output_schema(max_steps: int = 6) -> dict[str, Any]:
    """The model's output: {"steps": [...]}, each step one of the typed variants."""
    return {"type": "object", "additionalProperties": False, "required": ["steps"], "properties": {
        "steps": {"type": "array", "maxItems": max_steps, "items": {"anyOf": [step_variant(k) for k in ARGS]}}}}


def _lit(s: str) -> str:
    return json.dumps(s)  # a GBNF string literal of these characters


def _value_rule(spec: dict[str, Any]) -> str:
    types = spec.get("type")
    types = types if isinstance(types, list) else [types]
    alts = []
    if "enum" in spec:
        alts += [_lit(json.dumps(v)) for v in spec["enum"] if v is not None]
    for t in types:
        if t == "string" and "enum" not in spec:
            alts.append("str")
        elif t == "boolean":
            alts.append("bool")
        elif t == "number":
            alts.append("num")
        elif t == "array":
            alts.append('"[" str ("," str){0,3} "]"')
        elif t == "null":
            alts.append('"null"')
    return "(" + " | ".join(alts) + ")"


def gbnf(max_steps: int = 6) -> str:
    """The same output as output_schema(), as a llama.cpp GBNF grammar (compact JSON, keys in schema order).
    llama-server's json_schema/response_format path puts Gemma 4 output in a thought channel and runs to max_tokens
    with this build, so constrained decoding passes this grammar instead."""
    lines = [f'root ::= "{{\\"steps\\":[" (step ("," step){{0,{max_steps - 1}}})? "]}}"',
             "step ::= " + " | ".join(f"v-{k.replace('_', '-')}" for k in ARGS)]
    for k, args in ARGS.items():
        typ = "open" if k == "open_web" else k
        parts = [_lit('{"type":' + json.dumps(typ) + ',"args":{')]
        for i, (a, spec) in enumerate(args.items()):
            parts.append(_lit(("," if i else "") + json.dumps(a) + ":"))
            parts.append(_value_rule(spec))
        parts.append(_lit("}}"))
        lines.append(f"v-{k.replace('_', '-')} ::= " + " ".join(parts))
    lines += ['str ::= "\\"" char{0,80} "\\""',
              'char ::= [^"\\\\\\x00-\\x1f] | "\\\\" (["\\\\/bfnrt] | "u" [0-9a-fA-F]{4})',
              'bool ::= "true" | "false"',
              'num ::= "-"? [0-9]{1,6} ("." [0-9]{1,3})?']
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- compiler steps -> slot form

INTENT_LEAD = {"weather": r"^weather\s+", "directions": r"^directions to\s+", "define": r"^define\s+",
               "news": r"^news\s+", "translate": r"^translate\s+", "chart": r"\s+(?:stock )?chart$",
               "price": r"\s+price$"}


def _web_query(args: dict[str, Any]) -> str:
    q = args.get("site_query") or args.get("query") or ""
    lead = INTENT_LEAD.get(args.get("intent", ""))
    if lead and not args.get("site_query"):
        q = re.sub(lead, "", q, flags=re.I)
    if args.get("intent") in ("music", "video"):  # the URL template appends the medium
        q = re.sub(r"\s+(?:music|video|videos)$", "", q, flags=re.I)
    return q.strip()


def canonical(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compiler step records ({type, args, source}) in slot form."""
    out: list[dict[str, Any]] = []
    for s in steps:
        kind, a = s["type"], dict(s.get("args") or {})
        if kind == "open" and "intent" in a:
            out.append({"type": "open", "args": {"intent": a["intent"], "query": _web_query(a)}})
            continue
        spec = ARGS.get(kind)
        if spec is None:
            raise ValueError(f"unknown step type {kind}")
        args = {k: a.get(k) for k in spec}
        if kind == "go_to":
            args["tab"] = True if a.get("tab") else None
        out.append({"type": kind, "args": args})
    return out


# --------------------------------------------------------------------------- validation and comparison

def _check(value: Any, spec: dict[str, Any]) -> bool:
    types = spec.get("type")
    types = types if isinstance(types, list) else [types]
    ok = False
    for t in types:
        if t == "null" and value is None or t == "string" and isinstance(value, str) \
                or t == "boolean" and isinstance(value, bool) \
                or t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool) \
                or t == "array" and isinstance(value, list) and all(isinstance(v, str) for v in value):
            ok = True
    if ok and "enum" in spec and value not in spec["enum"]:
        return False
    return ok


def validate(obj: Any) -> str | None:
    """None when ``obj`` is a valid model output ({"steps": [...]}), else the reason."""
    if not isinstance(obj, dict) or set(obj) != {"steps"} or not isinstance(obj["steps"], list):
        return "not {steps: [...]}"
    for i, st in enumerate(obj["steps"]):
        if not isinstance(st, dict) or set(st) != {"type", "args"} or not isinstance(st["args"], dict):
            return f"step {i}: not {{type, args}}"
        kinds = ["open", "open_web"] if st["type"] == "open" else [st["type"]]
        if not any(k in ARGS and set(st["args"]) == set(ARGS[k]) and all(_check(st["args"][a], ARGS[k][a]) for a in ARGS[k])
                   for k in kinds):
            return f"step {i}: bad args for {st['type']}"
    return None


STOP = {"the", "a", "an", "my", "to", "of", "for", "in", "on", "me", "please", "some"}


def norm_value(v: Any, loose: bool = False) -> Any:
    if v is None or v == "" or v == []:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, list):
        return tuple(norm_value(x) for x in v)
    s = str(v).casefold().replace("&", " and ")
    s = re.sub(r"[^\w\s%]", " ", s)
    words = s.split()
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s.strip()):
        return float(s)
    while words and words[0] in ("the", "a", "an", "my"):
        words = words[1:]
    if loose:  # web queries: a bag of content words
        return tuple(sorted(w for w in words if w not in STOP))
    return " ".join(words) or None


def slots(step: dict[str, Any]) -> dict[str, Any]:
    web = step["type"] == "open" and "intent" in step["args"]
    out = {"type": "open_web" if web else step["type"]}
    for k, v in step["args"].items():
        out[k] = norm_value(v, loose=web and k == "query")
    return out


def comparable(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Two conventions that do not change what the executor does are folded before comparing (for every model alike):
    a YouTube play is intent "music" whether it was called music or video (both open the results and click the first),
    and a ``read`` right after a web ``open`` is dropped (whether a web answer is read back is the compiler's
    question-form heuristic, not part of the request's meaning)."""
    out: list[dict[str, Any]] = []
    for st in steps:
        a = st.get("args") or {}
        if st.get("type") == "read" and out and out[-1]["type"] == "open" and "intent" in out[-1]["args"]:
            continue
        if st.get("type") == "open" and a.get("intent") == "video":
            st = {"type": "open", "args": {**a, "intent": "music"}}
        out.append(st)
    return out


def compare(gold: list[dict[str, Any]], pred: list[dict[str, Any]] | None) -> dict[str, Any]:
    """exact (all steps equal), and slot hits over the gold slots (the type of each step counts as a slot)."""
    gold, pred = comparable(gold), comparable(pred or [])
    total = hits = 0
    for i, g in enumerate(gold):
        gs = slots(g)
        ps = slots(pred[i]) if i < len(pred) else {}
        for k, v in gs.items():
            total += 1
            if k == "type":
                hits += int(ps.get("type") == v)
            else:
                hits += int(ps.get("type") == gs["type"] and ps.get(k) == v)
    exact = len(gold) == len(pred) and all(slots(g) == slots(p) for g, p in zip(gold, pred))
    return {"exact": exact, "slot_hits": hits, "slot_total": total}


def dumps(steps: list[dict[str, Any]]) -> str:
    return json.dumps({"steps": steps}, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    print(json.dumps(output_schema(), indent=1))
