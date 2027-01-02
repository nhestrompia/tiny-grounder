"""The model splitter: a request the clause rules decline becomes typed steps in one constrained call.

Ported from the step-split pilot (tools/step_split/schema.py and prompts.py on t3/step-split-pilot). E4B zero-shot,
with these conventions in the prompt and decoding constrained by the GBNF grammar below, was the best splitter that
pilot measured.

* **Slot form.** Each step type carries exactly the arguments its meaning depends on; every key is present, with null
  when unused. A web ``open`` keeps ``intent`` and ``query``. ``to_steps`` rebuilds the executor's step: the
  address, url, expect, site and strict mode come from the compiler's own URL templates (``steps.web_intent``).
* **Constraint.** Decoding is constrained by a raw ``grammar`` (GBNF), not ``response_format``. With the pinned
  llama.cpp build, Gemma 4 can route json_schema output into a thought channel and leave ``content`` empty.
* **Abstention.** ``{"steps": []}`` means "not something these steps can do": the session asks the user instead of
  acting.
* **Invented text.** Text the steps would type or save must be the request's own words; otherwise the split is
  refused.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .steps import TLDS, known_domain, said_domain, LANGUAGES, split_location, SETTINGS, Step, app_name, default_search_address, explicit_engine, search_address, site_override, strip_article, url_q, web_intent, WebIntent

WEB_INTENTS = ["weather", "convert", "translate", "define", "directions", "place", "music", "video", "news", "chart",
               "price", "wiki", "search", "site"]
USER_FOLDERS = ["Desktop", "Documents", "Downloads", "Pictures", "Music", "Movies", "Videos", "Home"]
SETTING_NAMES = list(SETTINGS)

S = {"type": "string"}
NS = {"type": ["string", "null"]}
NB = {"type": ["boolean", "null"]}
NN = {"type": ["number", "null"]}

# type -> {arg: json schema}; every key is present in model output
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
    "rename": {"item": S, "new_name": S, "location": NS},
    "replace": {"find": S, "text": S},
    "append": {"text": S},
    "copy": {"item": S, "destination": S, "location": NS},
    "move": {"item": S, "destination": S, "location": NS},
    "menu": {"path": {"type": "array", "items": S, "minItems": 1, "maxItems": 4}},
    "close_tab": {"tab": NS},
    "open_folder": {"folder": {"type": "string", "enum": USER_FOLDERS}},
    "open_item": {"item": S, "app": NS, "location": NS},
    "find_file": {"name": S, "location": NS},
    "new_folder": {"name": S, "place": {"type": ["string", "null"], "enum": USER_FOLDERS + [None]}},
    "duplicate": {"item": S, "location": NS},
    "add_note": {"text": S},
    "add_reminder": {"text": S},
    "new_text_file": {"name": S, "place": {"type": ["string", "null"], "enum": USER_FOLDERS + [None]}, "text": S},
    "timer": {"hours": NN, "minutes": NN, "seconds": NN, "label": NS},
    "alarm": {"time": S, "label": NS},
    "calendar_event": {"title": S, "when": S},
    "new_tab": {},
    "bookmark": {},
    "zip": {"item": S, "location": NS},
    "screenshot": {},
    "reminder_done": {"text": S},
    "sticky": {"text": S},
}
MAX_STEPS = 6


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


def gbnf(max_steps: int = MAX_STEPS) -> str:
    """The output {"steps": [...]} as a llama.cpp GBNF grammar: compact JSON, keys in schema order."""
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


GRAMMAR = gbnf()

# --------------------------------------------------------------------------- prompt (the pilot's conventions)

CONVENTIONS = """You turn one spoken computer request into a JSON list of typed steps for a desktop agent.
Reply only with {"steps": [...]}; each step is {"type": ..., "args": {...}} with every arg key present (null when unused).
If the request is not something these steps can do, reply {"steps": []}. Also reply {"steps": []} when the request is unclear, is not a request, needs another app's account or a purchase, or would erase things.

Step types and args:
- open {app}: open an app by its proper name ("Calculator", "TextEdit", "Notepad", "File Explorer", "System Settings" on macOS / "Settings" on Windows).
- open {intent, query}: a web page answers it. intent is one of weather, convert, translate, define, directions, place, music, video, news, chart, price, wiki, search, site. query is the subject only: weather -> the place ("lisbon", "" if none); convert -> "<amount> <CODE> to <CODE>" with ISO codes ("50 USD to EUR"); translate -> the phrase to translate; define -> the word; directions -> the destination; music/video -> what to play; site -> the domain ("github.com"); search -> the search words.
  A question (weather, convert, define, translate asked as "how do you say ...", price) is followed by {"type":"read","args":{}}. "play X" is followed by {"type":"click","args":{"target":"first result"}}.
- quit {app}: quit/close an app.
- open_folder {folder}: one of Desktop, Documents, Downloads, Pictures, Music, Movies, Videos, Home.
- open_item {item, app, location}: open a named file or document; app is the app named for it, else null.
- find_file {name, location}: find/locate a file by name.
- new_folder {name, place}: place is a user folder above or null.
- rename {item, new_name, location}; move {item, destination, location}; copy {item, destination, location}; duplicate {item, location} (a copy in place).
  Item names drop "the"/"my" and a trailing "file"/"folder"; a user folder destination uses its listed name ("Documents").
  location is where the item is now, when said ("the scan in my downloads" -> item "scan", location "Downloads"): a user folder's listed name or the path said; else null. It is never part of the item.
- add_note {text}; add_reminder {text}: text is the words to save, exactly as said.
- new_text_file {name, place, text}.
- setting {name, on, value}: change a known system setting. name is one of: """ + ", ".join(SETTING_NAMES) + """. On/off settings set on (true/false) and value null; choices set value ("Purple", "Always", "Scale Effect", "Genie Effect") and on null; key repeat sets value "max" or "min" (or a number).
- toggle {setting: "dark mode", on}: dark mode on (true) or light mode (false).
- open {app: settings app} then go_to {place, tab: null}: just show a settings pane ("show me the sound settings").
- set_value {control, value, unit, delta}: volume or brightness; "30 percent" -> value 30, unit "percent"; mute -> value 0, unit "percent"; up/down -> value null, unit "percent", delta 25 or -25.
- timer {hours, minutes, seconds, label}: start a countdown; numbers as said ("an hour and a half" -> hours 1, minutes 30), unused ones null; label only when named.
- alarm {time, label}: time as 24-hour "HH:MM" ("7 tomorrow morning" -> "07:00", "half past nine at night" -> "21:30").
- calendar_event {title, when}: title is the event's name as said; when is the day and time words as said ("friday at 3pm").
- zip {item, location}: compress a file or folder into a .zip (item and location as for rename).
- screenshot {}: capture the whole screen as an image file.
- reminder_done {text}: mark an existing reminder as done/completed; text is the reminder as said.
- sticky {text}: a sticky note (Stickies / Sticky Notes) with the said words.
- A place or a route on a map is open {intent: place} or {intent: directions} (query "<destination>" or "<destination> from <origin>").
- new_tab {}: open a new browser tab. bookmark {}: bookmark (add to favorites) the page in front. close_tab {tab}: close a tab (tab names it, else null for the front one).
- type {text, field}: type the said words into the front app (field null unless named). search {query}: search in the current app.
- go_to {place, tab}, click {target}, select {control, option}, key {keys}, read {}, confirm {}, save {}, save_as {path}, replace {find, text}, append {text}, menu {path}, close_tab {tab}.
Text and names come only from the request's own words; never invent them. Several actions become several steps in order."""

# (platform, request, steps): written for the pilot and this port; none is a benchmark request (the leakage test)
FEW_SHOT: list[tuple[str, str, list[dict[str, Any]]]] = [
    ("macos", "could you fire up the photos app", [{"type": "open", "args": {"app": "Photos"}}]),
    ("windows", "how windy does oslo get this weekend", [{"type": "open", "args": {"intent": "weather", "query": "oslo"}},
                                                         {"type": "read", "args": {}}]),
    ("macos", "make a new folder called taxes 2025 in documents",
     [{"type": "new_folder", "args": {"name": "taxes 2025", "place": "Documents"}}]),
    ("macos", "please turn off bluetooth", [{"type": "setting", "args": {"name": "bluetooth", "on": False, "value": None}}]),
    ("windows", "open paint and type hello", [{"type": "open", "args": {"app": "Paint"}},
                                              {"type": "type", "args": {"text": "hello", "field": None}}]),
    ("macos", "remind me to water the ferns", [{"type": "add_reminder", "args": {"text": "water the ferns"}}]),
    ("macos", "could you count down twenty five minutes for the pasta",
     [{"type": "timer", "args": {"hours": None, "minutes": 25, "seconds": None, "label": None}}]),
    ("macos", "get me up at half past six", [{"type": "alarm", "args": {"time": "06:30", "label": None}}]),
    ("macos", "put lunch with priya on my calendar next tuesday at noon",
     [{"type": "calendar_event", "args": {"title": "lunch with priya", "when": "next tuesday at noon"}}]),
    ("windows", "give me a fresh browser tab", [{"type": "new_tab", "args": {}}]),
    ("macos", "squash the band flyers folder into a zip", [{"type": "zip", "args": {"item": "band flyers", "location": None}}]),
    ("windows", "snap a picture of what's on my screen", [{"type": "screenshot", "args": {}}]),
    ("macos", "i already picked up the dry cleaning so tick that off", [{"type": "reminder_done", "args": {"text": "picked up the dry cleaning"}}]),
    ("macos", "leave a yellow note on the screen reading feed the fish", [{"type": "sticky", "args": {"text": "feed the fish"}}]),
    ("windows", "save this page to my favorites", [{"type": "bookmark", "args": {}}]),
    ("windows", "rename the budget file to budget old", [{"type": "rename", "args": {"item": "budget", "new_name": "budget old", "location": None}}]),
    ("macos", "open the cover letter that's in my downloads",
     [{"type": "open_item", "args": {"item": "cover letter", "app": None, "location": "Downloads"}}]),
    ("windows", "shift the old invoices from the desktop into pictures",
     [{"type": "move", "args": {"item": "old invoices", "destination": "Pictures", "location": "Desktop"}}]),
    # abstentions: not a capability, unclear, an account or a purchase, or destructive -> ask the user
    ("macos", "order me a pizza", []),
    ("windows", "fix my printer for me", []),
    ("macos", "uh wait no hold on", []),
    ("windows", "send my landlord an email saying the heater broke", []),
    ("macos", "wipe everything off this laptop", []),
    ("windows", "which of these is better", []),
]


def user_turn(platform: str, request: str) -> str:
    return f"Platform: {platform}\nRequest: {request}"


def dumps(steps: list[dict[str, Any]]) -> str:
    return json.dumps({"steps": steps}, ensure_ascii=False, separators=(",", ":"))


def messages(request: str, platform: str) -> list[dict[str, str]]:
    msgs = [{"role": "system", "content": CONVENTIONS}]
    for plat, req, steps in FEW_SHOT:
        msgs += [{"role": "user", "content": user_turn(plat, req)}, {"role": "assistant", "content": dumps(steps)}]
    return msgs + [{"role": "user", "content": user_turn(platform, request)}]


# --------------------------------------------------------------------------- v6: the compact line form

# The same slot form, one line per step: ``type|key=value|key=value`` (every key, in ARGS order; empty = null),
# ``none`` to abstain. About half the generated tokens of the JSON form (median 12 vs 22 on the pilot sets' outputs),
# so the split decodes in about half the time; ``parse_kv`` turns it back into {"steps": [...]} for ``validate``.

def _kv_value_rule(spec: dict[str, Any]) -> str:
    types = spec.get("type")
    types = types if isinstance(types, list) else [types]
    nullable = "null" in types
    if "enum" in spec:
        alt = "(" + " | ".join(_lit(str(v)) for v in spec["enum"] if v is not None) + ")"
    elif "boolean" in types:
        alt = "kvbool"
    elif types in (["number", "null"], ["number"]):
        alt = "num"
    else:
        alt = "kvstr"  # strings, a string-or-number value, a menu path (items joined by " > ")
    return f"{alt}?" if nullable else alt


def gbnf_kv(max_steps: int = MAX_STEPS) -> str:
    lines = [f'root ::= "none" | step ("\\n" step){{0,{max_steps - 1}}}',
             "step ::= " + " | ".join(f"v-{k.replace('_', '-')}" for k in ARGS)]
    for k, args in ARGS.items():
        typ = "open" if k == "open_web" else k
        parts = [_lit(typ)]
        for a, spec in args.items():
            parts.append(_lit(f"|{a}="))
            parts.append(_kv_value_rule(spec))
        lines.append(f"v-{k.replace('_', '-')} ::= " + " ".join(parts))
    lines += ['kvstr ::= [^|\\n] [^|\\n]{0,79}', 'kvbool ::= "true" | "false"',
              'num ::= "-"? [0-9]{1,6} ("." [0-9]{1,3})?']
    return "\n".join(lines) + "\n"


GRAMMAR_KV = gbnf_kv()


def _kv_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, list):
        return " > ".join(str(x) for x in v)
    return str(v)


def dumps_kv(steps: list[dict[str, Any]]) -> str:
    if not steps:
        return "none"
    return "\n".join("|".join([st["type"], *(f"{a}={_kv_text(v)}" for a, v in st["args"].items())]) for st in steps)


def _kv_parse_value(text: str, spec: dict[str, Any]) -> Any:
    types = spec.get("type")
    types = types if isinstance(types, list) else [types]
    t = text.strip()
    if t == "":
        return None
    if "array" in types:
        return [x.strip() for x in t.split(">") if x.strip()]
    if "boolean" in types:
        return t == "true"
    if "number" in types and re.fullmatch(r"-?\d+(?:\.\d+)?", t):
        n = float(t)
        return int(n) if n.is_integer() else n
    return t


def parse_kv(text: str) -> dict[str, Any]:
    """The line form back as {"steps": [...]} (keys in ARGS order). Raises ValueError on a line it can't read."""
    out: list[dict[str, Any]] = []
    body = (text or "").strip()
    if body == "none":
        return {"steps": []}
    for line in body.splitlines():
        if not line.strip():
            continue
        typ, *fields = line.strip().split("|")
        got: dict[str, str] = {}
        for f in fields:
            if "=" not in f:
                raise ValueError(f"no key in {f!r}")
            k, v = f.split("=", 1)
            got[k.strip()] = v
        kind = "open_web" if typ == "open" and "intent" in got else typ
        if kind not in ARGS or set(got) != set(ARGS[kind]):
            raise ValueError(f"bad keys for {typ}: {sorted(got)}")
        out.append({"type": typ, "args": {a: _kv_parse_value(got[a], spec) for a, spec in ARGS[kind].items()}})
    return {"steps": out}


_KV_HEAD_JSON = ('You turn one spoken computer request into a JSON list of typed steps for a desktop agent.\n'
                 'Reply only with {"steps": [...]}; each step is {"type": ..., "args": {...}} with every arg key present (null when unused).\n'
                 'If the request is not something these steps can do, reply {"steps": []}. Also reply {"steps": []} when')
_KV_HEAD = ('You turn one spoken computer request into typed steps for a desktop agent.\n'
            'Reply only with one line per step: type|key=value|key=value, every arg key present in the order listed (empty after = when unused).\n'
            'If the request is not something these steps can do, reply none. Also reply none when')
assert _KV_HEAD_JSON in CONVENTIONS
CONVENTIONS_KV = (CONVENTIONS.replace(_KV_HEAD_JSON, _KV_HEAD)
                  .replace('{"type":"read","args":{}}', "read")
                  .replace('{"type":"click","args":{"target":"first result"}}', "click|target=first result"))


def messages_kv(request: str, platform: str) -> list[dict[str, str]]:
    msgs = [{"role": "system", "content": CONVENTIONS_KV}]
    for plat, req, steps in FEW_SHOT:
        msgs += [{"role": "user", "content": user_turn(plat, req)}, {"role": "assistant", "content": dumps_kv(steps)}]
    return msgs + [{"role": "user", "content": user_turn(platform, request)}]


# --------------------------------------------------------------------------- validation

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
    if len(obj["steps"]) > MAX_STEPS:
        return "too many steps"
    for i, st in enumerate(obj["steps"]):
        if not isinstance(st, dict) or set(st) != {"type", "args"} or not isinstance(st["args"], dict):
            return f"step {i}: not {{type, args}}"
        kinds = ["open", "open_web"] if st["type"] == "open" else [st["type"]]
        if not any(k in ARGS and set(st["args"]) == set(ARGS[k]) and all(_check(st["args"][a], ARGS[k][a]) for a in ARGS[k])
                   for k in kinds):
            return f"step {i}: bad args for {st['type']}"
    return None


# --------------------------------------------------------------------------- slot form -> executor steps

class SplitRefused(ValueError):
    """The split can't be executed as given (invented text, an unknown setting place): ask instead."""


def location_of(spoken: Any) -> str:
    """A said location as the executor's folder: a user folder's listed name ("my downloads" -> Downloads), else the
    path as said; "" for none."""
    if not isinstance(spoken, str) or not spoken.strip():
        return ""
    x = re.sub(r"^(?:in|on|from|inside|under)\s+", "", spoken.strip(), flags=re.I)
    x = re.sub(r"^(?:the|my)\s+", "", x, flags=re.I)
    x = re.sub(r"\s+folder$", "", x, flags=re.I)
    named = next((f for f in USER_FOLDERS if f.casefold() == x.casefold()), "")
    return named or x


def _words(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def _own_words(text: str, request: str) -> bool:
    """``text`` is the request's own words (ignoring case, punctuation and spacing)."""
    t, r = _words(text), _words(request)
    return bool(t) and (t in r or t.replace(" ", "") in r.replace(" ", ""))


def _query_words_in(query: str, request: str) -> bool:
    """v8: a search query is read-only: every one of its words is one of the request's own (any order, a plural's
    singular too) - "vue framework github stars" for "how many github stars has the vue framework got"."""
    stem = lambda w: w[:-1] if len(w) > 3 and w.endswith("s") else w
    q, r = _words(query).split(), {stem(w) for w in _words(request).split()}
    return bool(q) and all(stem(w) in r for w in q)


def _language_in(request: str) -> str:
    t = _words(request)
    hits = [lang for lang in LANGUAGES if re.search(rf"\b{lang}\b", t)]
    return max(hits, key=len) if hits else ""


WIKI_ATTRIBUTE = re.compile(r"(?i)\b(?:population|temperatures?|height|elevation|depth|length|weight|age|size|"
                            r"area|surface temperature|how (?:tall|high|deep|long|big|old|hot|cold|far))\b")


DOMAIN = re.compile(rf"(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.{TLDS}")
DOMAIN_TLD = re.compile(rf"\.{TLDS}$")


def _is_stock(query: str) -> bool:
    """v8: the price query names a listed company ("apple", "nvidia's shares"), not a coin."""
    from .steps import CRYPTO, STOCKS
    words = re.sub(r"(?i)'s\b|\b(?:shares?|stock|stocks|price)\b", " ", query).casefold().split()
    name = " ".join(words)
    return name in STOCKS and name not in CRYPTO


def web_steps(intent: str, query: str, request: str, strict: bool) -> list[Step]:
    """A web ``open {intent, query}`` as the compiler's own steps: the canonical phrase of the intent goes through the
    URL templates (``web_intent``); a phrase the templates don't take becomes a web search for the query."""
    q = strip_article(query.strip())
    from .steps import recipe_intent
    cook = recipe_intent(request) if intent in ("wiki", "search", "define") else None
    if cook is not None:
        return cook.steps(strict)  # v8: "how to cook X" is X's recipe, whatever intent the model named
    if intent == "wiki":
        # an article is named by its subject: "iceland population" is the "Iceland" article, whose infobox has it
        bare = WIKI_ATTRIBUTE.sub(" ", q)
        bare = " ".join(re.sub(r"^(?:of|the|in|on)\s+|\s+(?:of|in|on)$", "", " ".join(bare.split())).split())
        # a relation between two things ("distance from the sun to earth") is no single subject: keep the words
        q = bare if bare and not re.match(r"(?i)(?:from|to|between|and|vs)\b", bare) else q
    phrase = {
        "weather": f"weather in {q}" if q else "weather",
        "convert": f"convert {q}",
        "translate": f"translate {q} to {_language_in(request)}" if _language_in(request) else "",
        "define": f"define {q}",
        "directions": f"directions to {q}",
        "place": f"show me {q} on a map",
        "music": f"play {q}",
        "video": f"search youtube for {q}",
        "news": f"news about {q}" if q else "show me the news",
        "chart": f"{q} chart",
        "price": f"what's the {q} stock price" if _is_stock(q) else f"what's the {q} price",
        "wiki": f"{q} on wikipedia",
        "search": f"search the web for {q}",
        "site": f"go to {q}",
    }.get(intent, "")
    if intent == "site" and DOMAIN.fullmatch(q.casefold()) and not known_domain(q) and not said_domain(request, q):
        # a domain the model made up from a name ("louvre museum website" -> louvre.org): never opened as is. The
        # site is the web search's first result for the name the request said, on a host that shows the name
        from .steps import NamedSite, named_site, site_intent

        site = named_site(request)
        if site is None or site.domain:
            site = NamedSite(re.sub(r"[.-]", " ", DOMAIN_TLD.sub("", q.casefold().removeprefix("www."))), "", "")
        return site_intent(NamedSite(site.spoken, "", "", site.how)).steps(strict)
    engine = explicit_engine(request) if intent in ("search", "weather", "convert", "price") else ""
    if intent == "search" and engine:
        if not q:
            raise SplitRefused(f"web {intent} with no query")
        wi = WebIntent("search", search_address(q, engine), q, expect=(q.split()[0],))
    else:
        lookup = f"{engine} {phrase}" if engine and phrase else phrase
        wi = web_intent(lookup) if phrase and q or intent in ("weather", "news") else None
    if wi is None:
        if not q:
            raise SplitRefused(f"web {intent} with no query")
        # v8: a price the templates don't know is searched as a price ("apple" alone finds the fruit)
        sq = f"{q} price" if intent == "price" and "price" not in q.casefold() else q
        wi = WebIntent("search", search_address(sq, engine) if engine else default_search_address(sq), sq,
                       expect=(q.split()[0],))
        if intent == "convert":
            # v8: a conversion the templates don't know is still a conversion: its value is read back
            wi = WebIntent("convert", wi.address, sq, expect=(), answer="amount")
    # a request that names a site opens that site, never a plain search engine query for it
    wi = site_override(request, wi) or wi
    return wi.steps(strict)


def to_steps(slot_steps: list[dict[str, Any]], request: str, platform: str, strict: bool = False) -> list[Step]:
    """Model output in slot form -> the executor's steps. Raises SplitRefused when the split can't be acted on as is.
    An empty list is an abstention (the caller asks)."""
    os_key = "windows" if platform == "windows" else "macos"
    out: list[Step] = []
    for st in slot_steps:
        kind, a = st["type"], dict(st.get("args") or {})
        if kind == "open" and "intent" in a:
            out.extend(web_steps(a["intent"], a.get("query") or "", request, strict))
            continue
        prev_web = bool(out) and out[-1].type in ("open", "click", "read") and any(s.type == "open" and "intent" in s.args for s in out)
        if kind == "read" and prev_web:
            if not any(s.type == "read" for s in out):
                intent = next(s.args["intent"] for s in out if s.type == "open" and "intent" in s.args)
                out.append(Step("read", {"question": read_kind(intent, request), "intent": intent}, source="split"))
            continue  # the template already reads the answer back
        if kind == "click" and (_words(a.get("target") or "") == "first result"
                                or (_last_web_intent(out) in ("video", "music") and PLAY_TARGET.search(a.get("target") or ""))):
            if not any(s.type == "click" and s.args.get("first_result") for s in out):
                out.append(Step("click", {"target": "first result", "first_result": True}, source="split"))
            continue
        for key in ("text",):
            if kind in ("type", "add_note", "add_reminder", "append", "new_text_file") and a.get(key) \
                    and not _own_words(a[key], request):
                raise SplitRefused(f"{kind} text {a[key]!r} is not the request's own words")
        if kind == "search" and not _own_words(a.get("query") or "", request) and not _query_words_in(a.get("query") or "", request):
            raise SplitRefused(f"search query {a.get('query')!r} is not the request's own words")
        if kind in ("open", "quit"):
            app = app_name(a["app"], platform) or strip_article(a["app"])
            if app.islower():  # the compiler's form for an app it has no alias for
                app = " ".join(w.capitalize() for w in app.split())
            out.append(Step(kind, {"app": app}, source="split"))
        elif kind == "go_to":
            args = {"place": a["place"]}
            if a.get("tab"):
                args["tab"] = True
            out.append(Step("go_to", args, source="split"))
        elif kind == "setting":
            name = a["name"]
            if name == "appearance":
                # v8: the system's appearance only when the request is about it (a model once turned dark mode on for
                # "make textedit start new documents as plain text": value "Plain Text"), and only to dark or light
                value = _words(str(a.get("value") or ""))
                if not APPEARANCE_ASK.search(request) or (value and not re.search(r"\b(?:dark|light|night|day|auto)\b", value)):
                    raise SplitRefused(f"appearance {a.get('value')!r} for a request that doesn't ask for dark or light mode")
                on = a.get("on") if a.get("on") is not None else "light" not in value
                out.append(Step("toggle", {"setting": "dark mode", "on": bool(on), "appearance": "Dark" if on else "Light"}, source="split"))
                continue
            if os_key not in SETTINGS.get(name, {}):
                raise SplitRefused(f"no {os_key} place is known for {name!r}")
            args = {"name": name}
            if a.get("on") is not None:
                args["on"] = a["on"]
            if a.get("value") is not None:
                args["value"] = a["value"]
            if len(args) == 1:
                raise SplitRefused(f"setting {name!r} with neither on nor value")
            out.append(Step("setting", args, source="split"))
        elif kind == "toggle":
            args = {"setting": a["setting"], "on": a["on"]}
            if _words(a["setting"]) in ("dark mode", "dark", "light mode"):
                if not APPEARANCE_ASK.search(request):
                    raise SplitRefused(f"{a['setting']!r} for a request that doesn't ask for dark or light mode")
                on = a["on"] if _words(a["setting"]) != "light mode" else not a["on"]
                args = {"setting": "dark mode", "on": on, "appearance": "Dark" if on else "Light"}
            out.append(Step("toggle", args, source="split"))
        elif kind == "set_value":
            out.append(Step("set_value", {k: v for k, v in a.items() if v is not None}, source="split"))
        elif kind == "read":
            out.append(Step("read", {"question": request}, source="split"))
        elif kind in ("rename", "move", "copy", "duplicate", "open_item", "find_file"):
            key = "name" if kind == "find_file" else "item"
            item, where = split_location(a[key])
            args = {k: v for k, v in a.items() if v is not None and k != "location"}
            if kind == "open_item":
                args.setdefault("app", None)  # null app is meaningful (the compiler's form)
            args[key] = strip_article(item)
            where = location_of(a.get("location")) or where
            if where:
                args["from"] = where
            out.append(Step(kind, args, source="split"))
        elif kind == "timer":
            args = {k: a[k] for k in ("hours", "minutes", "seconds") if a.get(k)}
            if not args:
                raise SplitRefused("a timer with no duration")
            if a.get("label"):
                if not _own_words(a["label"], request):
                    raise SplitRefused(f"timer label {a['label']!r} is not the request's own words")
                args["label"] = a["label"]
            out.append(Step("timer", args, source="split"))
        elif kind == "alarm":
            m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(a.get("time") or "").strip())
            if not m:
                raise SplitRefused(f"alarm time {a.get('time')!r} is not HH:MM")
            args = {"time": f"{int(m.group(1)):02d}:{m.group(2)}"}
            if a.get("label") and _own_words(a["label"], request):
                args["label"] = a["label"]
            out.append(Step("alarm", args, source="split"))
        elif kind == "calendar_event":
            for key in ("title", "when"):
                if not _own_words(a.get(key) or "", request):
                    raise SplitRefused(f"calendar {key} {a.get(key)!r} is not the request's own words")
            out.append(Step("calendar_event", {"title": a["title"], "when": a["when"]}, source="split"))
        elif kind in ("new_tab", "bookmark", "screenshot"):
            out.append(Step(kind, {}, source="split"))
        elif kind == "zip":
            item, where = split_location(a["item"])
            args = {"item": strip_article(item)}
            where = location_of(a.get("location")) or where
            if where:
                args["from"] = where
            out.append(Step("zip", args, source="split"))
        elif kind in ("reminder_done", "sticky"):
            if not _own_words(a.get("text") or "", request):
                raise SplitRefused(f"{kind} text {a.get('text')!r} is not the request's own words")
            out.append(Step(kind, {"text": a["text"]}, source="split"))
        elif kind == "close_tab":
            out.append(Step("close_tab", {"tab": a.get("tab") or ""}, source="split"))
        elif kind in ("new_folder", "new_text_file", "type"):
            out.append(Step(kind, dict(a), source="split"))  # null place/app/field is meaningful (the compiler's form)
        else:
            out.append(Step(kind, {k: v for k, v in a.items() if v is not None}, source="split"))
    from .steps import maps_steps

    return maps_steps(complete_web(out, request), request, platform)


# the answer kind a read after a web open of the intent copies (the extractors' kinds); else a free question
def read_kind(intent: str, request: str) -> str:
    """What a web plan's read asks: the intent's value, but a weather question about rain, snow or what to wear asks
    that (the model reads it off the forecast), not just the temperature."""
    if intent == "weather" and WEAR_OR_SKY.search(request or ""):
        return "question"
    return READ_KIND.get(intent, "question")


WEAR_OR_SKY = re.compile(r"(?i)\b(?:umbrella|rain\w*|snow\w*|storm\w*|wind\w*|jacket|coat|sunscreen|sunny|cloudy|wear)\b")
READ_KIND = {"weather": "temperature", "convert": "amount", "price": "price", "define": "definition",
             "translate": "translation"}
# a request that asks something: its answer is read back, a landing alone never finishes it
QUESTION = re.compile(r"^\s*(?:(?:roughly|approximately|about|so|and|ok|okay|hey|quick question|i wonder|i'm wondering|"
                      r"do you know|any idea|remind me)[,\s]+)*(?:what|what's|whats|which|who|whom|whose|where|when|how|"
                      r"tell me|find out|is|are|was|were|(?:do|does|did|should|will|would|can|could) (?:i|we|it|they|you know)|am i)\b|\?\s*$", re.I)
# a request to play or watch something (not to search for it): the first result is opened
WATCH = re.compile(r"^\s*(?:(?:please|can you|could you)\s+)?(?:watch|play|put on|stream|listen to|throw on|stick on|pop on|blast)\b"
                   # v6: a play asked another way ("get a ... video going", "i want to hear ...")
                   r"|\bget\b.{1,60}\bgoing\b|\b(?:hear|listen to|start playing)\b"
                   # v8: "start a rain sounds video", "stick on some jazz", "i want to watch a video about ..."
                   r"|^\s*(?:start|begin|stick on|throw on|pop on|queue up)\b.{0,60}\b(?:videos?|songs?|music|tracks?|playlist|sounds?|mix|album)\b"
                   r"|\bi(?: want|'d like| would like) to watch\b", re.I)
# a click a model writes for "play it" on a video or music results page: the first result
PLAY_TARGET = re.compile(r"(?i)\b(?:play|video|song|track|first|top|result)\b")


# v8 review: "dark/light/night mode", a theme, the appearance or "go dark"; never a bare "night" or "light" ("good
# night in italian", "a light roast", "go light on the salt")
APPEARANCE_ASK = re.compile(r"(?i)\b(?:dark|light|night)[\s-]*(?:mode|theme|appearance)\b|\bappearance\b|\bthemes?\b"
                            r"|\bgo (?:dark|light)\b(?! on\b)")


# v8: "check the github star count for X", "look up the population of Y": a lookup that asks for a value
LOOKUP_ASK = re.compile(r"(?i)^\s*(?:please\s+)?(?:check|look up|find out|get me|tell me)\s+(?:the\s+|what\s+)?(?:[\w'-]+\s+){0,4}"
                        r"(?:count|number|price|rating|score|population|temperature|height|age|rate|total|value)\b")


def is_question(request: str) -> bool:
    return bool(QUESTION.search(request or "") or LOOKUP_ASK.search(request or ""))


def _last_web_intent(steps: list[Step]) -> str:
    return next((str(s.args["intent"]) for s in reversed(steps) if s.type == "open" and "intent" in s.args), "")


VALUE_INTENTS = ("translate", "define", "convert")


def complete_web(steps: list[Step], request: str) -> list[Step]:
    """A web plan the request needs more of: a play/watch request opens the first result, and a question reads its
    answer back (a landing on the page is not an answer)."""
    intent = _last_web_intent(steps)
    if not intent:
        if steps and steps[-1].type == "search" and is_question(request) and web_search_plan(steps, request):
            # v8: a web search for a question ends with its answer read back, as an opened search does. Only a web
            # search: the executor drops the read when the search ran in a desktop app (web_only)
            return value_read(list(steps) + [Step("read", {"question": read_kind("search", request), "intent": "search",
                                                           "web_only": True}, source="split")], request)
        return steps
    out = list(steps)
    if intent in ("video", "music") and WATCH.search(request or "") \
            and not any(s.type == "click" and s.args.get("first_result") for s in out):
        at = max(i for i, s in enumerate(out) if s.type == "open" and "intent" in s.args) + 1
        out.insert(at, Step("click", {"target": "first result", "first_result": True}, source="split"))
    # v8: a conversion always asks for its value ("kilograms to ounces, how many ounces make one kilo")
    if intent not in ("video", "music") and (is_question(request) or intent == "convert"
                                             or re.search(r"(?i)[,;]\s*(?:how many|how much|what)\b", request or "")) \
            and not any(s.type == "read" for s in out):
        out.append(Step("read", {"question": read_kind(intent, request), "intent": intent}, source="split"))
    return value_read(out, request)


def web_search_plan(steps: list[Step], request: str) -> bool:
    """v8: a plan whose search is the web's: no app, folder or file step in it, and the request names no place on the
    computer ("where's my report in downloads?" searches the folder)."""
    from .session import DESKTOP_PLACE
    if DESKTOP_PLACE.search(request or ""):
        return False
    return not any(s.type in ("open_item", "open_folder", "find_file") or any(s.args.get(k) for k in ("app", "folder", "from"))
                   for s in steps)


def value_read(steps: list[Step], request: str) -> list[Step]:
    """v6: a translation, a definition or a conversion is a value even when it isn't asked as a question ("teach me
    to say ...", "give me a definition for ..."): a plan that lands on its page reads it, else the finish has nothing
    to check (v5's refusals after a checked step). Any plan: the split's and the rules'."""
    intent = _last_web_intent(steps)
    if intent in VALUE_INTENTS and not any(s.type == "read" for s in steps):
        return [*steps, Step("read", {"question": read_kind(intent, request), "intent": intent}, source="value")]
    return steps


# --------------------------------------------------------------------------- the rules' fast path

# Rule parse shapes kept ahead of the model: >= 98% exact (and at least 3 parses) on the step-split pilot's eval
# sets A, C and C_haiku, measured with tools/voice_rule_shapes.py. Every other request goes to the model first.
FAST_SHAPES = frozenset({"open:convert+read", "add_note", "open_item", "add_reminder", "open+go_to", "find_file",
                         "open:site", "open_folder", "open:directions+read",
                         # v5: narrow verb-anchored rules for the new step types (no pilot data has them; measured on
                         # the dev sets only)
                         "zip", "screenshot", "reminder_done", "sticky", "maps", "mute"})


def shape(steps: list[Step]) -> str:
    def one(s: Step) -> str:
        if s.type == "open" and "intent" in s.args:
            return f"open:{s.args['intent']}"
        if s.type == "set_value" and "mute" in s.args:
            return "mute"  # the verb-anchored mute/unmute rules (v5)
        return s.type
    return "+".join(one(s) for s in steps)


# --------------------------------------------------------------------------- recovery (a step did not settle)

RECOVERY = CONVENTIONS + """

Recovery: a step of the plan did not work. You get the request, the steps already done, the step that failed with the
reason, the front window and the labels visible there. Reply with the remaining steps that finish the request from
here, using a visible label when one means what the failed step wanted. Never repeat a step that is already done.
If nothing visible helps, or the request cannot be finished with these steps, reply {"steps": []} (the user is asked)."""


def recovery_turn(platform: str, request: str, done: list[tuple[dict[str, Any], str]], failed: dict[str, Any],
                  reason: str, front: str, labels: list[str]) -> str:
    lines = [f"Platform: {platform}", f"Request: {request}", "Done:"]
    lines += [f"- {json.dumps(st, ensure_ascii=False)} -> {outcome}" for st, outcome in done] or ["- (nothing)"]
    lines += [f"Failed: {json.dumps(failed, ensure_ascii=False)} -> {reason}", f"Front window: {front!r}",
              "Visible: " + ", ".join(json.dumps(x, ensure_ascii=False) for x in labels[:30])]
    return "\n".join(lines)


def _st(kind: str, **args: Any) -> dict[str, Any]:
    return {"type": kind, "args": args}


# written from general UI knowledge (no benchmark request or trace); each is (turn args, reply steps)
RECOVERY_SHOTS: list[tuple[dict[str, Any], list[dict[str, Any]]]] = [
    ({"platform": "macos", "request": "in notes put kiwis on my fruit list",
      "done": [(_st("open", app="Notes"), "ok; front window 'Notes'")],
      "failed": _st("go_to", place="fruit list", tab=None), "reason": "not_found: nothing here matches 'fruit list'",
      "front": "Notes", "labels": ["New Note", "Fruit & veg", "Recipes", "Work", "Search"]},
     [_st("go_to", place="Fruit & veg", tab=None), _st("append", text="kiwis")]),
    ({"platform": "windows", "request": "put on harp tunes for the evening",
      "done": [(_st("open", intent="music", query="harp music"), "ok; page 'harp music - YouTube'")],
      "failed": _st("click", target="first result"), "reason": "clicking the first result changed nothing",
      "front": "Before you continue to YouTube", "labels": ["Sign in", "Reject all", "Accept all", "More options"]},
     [_st("click", target="Reject all"), _st("click", target="first result")]),
    ({"platform": "windows", "request": "could the bluetooth radio come on now",
      "done": [], "failed": _st("setting", name="bluetooth", on=True, value=None),
      "reason": "could not open 'Bluetooth': no control here is 'Bluetooth'",
      "front": "Settings", "labels": ["Home", "System", "Bluetooth & devices", "Network & internet", "Personalization"]},
     [_st("go_to", place="Bluetooth & devices", tab=None), _st("toggle", setting="Bluetooth", on=True)]),
    ({"platform": "macos", "request": "change the name of the gig poster to gig poster old",
      "done": [], "failed": _st("rename", item="gig poster", new_name="gig poster old", location=None),
      "reason": "not_found: nothing here matches 'gig poster'",
      "front": "Recents", "labels": ["Recents", "Applications", "Desktop", "Documents", "Downloads", "Search"]},
     [_st("open_folder", folder="Desktop"), _st("rename", item="gig poster", new_name="gig poster old", location=None)]),
    ({"platform": "macos", "request": "open the recipe for lemon tart in notes",
      "done": [(_st("open", app="Notes"), "ok; front window 'Notes'")],
      "failed": _st("open_item", item="recipe for lemon tart", app="Notes", location=None),
      "reason": "not_found: nothing here matches 'recipe for lemon tart'",
      "front": "Notes", "labels": ["New Note", "Shopping", "Gym plan", "Search"]},
     []),
]


RECOVERY_NOTE = RECOVERY[len(CONVENTIONS):].strip()


def recovery_messages(platform: str, request: str, done: list[tuple[dict[str, Any], str]], failed: dict[str, Any],
                      reason: str, front: str, labels: list[str]) -> list[dict[str, str]]:
    """The split's own prompt (system + few-shot, token for token) as the prefix, so llama-server's prompt cache
    reuses it; the recovery rules ride on the first recovery turn, then the recovery examples and this turn."""
    msgs = messages("", platform)[:-1]
    for i, (turn, reply) in enumerate(RECOVERY_SHOTS):
        text = recovery_turn(**turn)
        msgs += [{"role": "user", "content": (RECOVERY_NOTE + "\n\n" + text) if i == 0 else text},
                 {"role": "assistant", "content": dumps(reply)}]
    return msgs + [{"role": "user", "content": recovery_turn(platform, request, done, failed, reason, front, labels)}]


def slot_of(step: Step) -> dict[str, Any]:
    """An executor step in slot form (for the recovery prompt): a web open keeps intent and query."""
    a = step.args
    if step.type == "open" and "intent" in a:
        return _st("open", intent=a["intent"], query=a.get("site_query") or a.get("query") or "")
    kind = step.type
    spec = ARGS.get(kind)
    if spec is None:
        return _st(kind)
    args = {k: a.get(k) for k in spec}
    if "location" in spec:
        args["location"] = a.get("from")
    if kind == "find_file":
        args["name"] = a.get("name")
    return {"type": kind, "args": args}


__all__ = ["FAST_SHAPES", "complete_web", "is_question", "RECOVERY", "recovery_messages", "shape", "slot_of", "ARGS", "GRAMMAR", "CONVENTIONS", "FEW_SHOT", "SplitRefused", "gbnf", "gbnf_kv", "GRAMMAR_KV", "messages", "messages_kv", "parse_kv", "dumps_kv", "to_steps", "validate", "web_steps"]
