"""The user-facing sentence for ``done.summary`` ("Opened Notepad.", "It's 14°C in Lisbon.").

The runner's outcome line is evidence for logs ("front window 'Untitled - Notepad' (uia-1050430)"): it goes to
``done.evidence``. The summary is built from what the steps did (their kinds and arguments), the answer, or the
reason the request stopped, and never carries a ref or a surface id (``clean()`` strips any that slip through).
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

# refs and surface ids: uia-1050430, ax-calculator:r3:n12, web-1:r2:n5, (ref=...), r4:n7
_REF_PARENS = re.compile(r"\s*\((?:ref[=: ]\s*)?(?:uia|ax|web|win|mac)[-\w.]*(?::[\w.-]+)*\)", re.I)
_REF = re.compile(r"\b(?:uia|ax|web|win)-[\w.-]+(?::[\w.-]+)*", re.I)
_REF_KV = re.compile(r"\b(?:ref|refs|surface|node)\s*[=:]\s*\S+", re.I)
_RN = re.compile(r"\br\d+:n\d+\b")


def clean(text: str) -> str:
    """Strip refs and surface ids, collapse whitespace."""
    text = _REF_PARENS.sub("", str(text or ""))
    text = _REF_KV.sub("", text)
    text = _REF.sub("", text)
    text = _RN.sub("", text)
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return re.sub(r"\s{2,}", " ", text).strip(" ,;:")


def sentence(text: str, limit: int = 160) -> str:
    text = clean(text)
    if not text:
        return ""
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".!?…" else text + "."


def _q(v: Any, n: int = 40) -> str:
    s = clean(str(v))
    return f"'{s[:n]}{'…' if len(s) > n else ''}'"


def _first(args: dict[str, Any], *keys: str) -> str:
    for k in keys:
        v = args.get(k)
        if v not in (None, "", [], {}) and not isinstance(v, (bool, dict, list)):
            return clean(str(v))
    return ""


def _host(url: str) -> str:
    host = urlparse(url if "://" in url else f"https://{url}").netloc or url
    return host.removeprefix("www.")


def step_phrase(step: dict[str, Any]) -> str:
    """Past tense, lower-case verb first ("opened Notepad", "turned on clipboard history"); "" when nothing to say."""
    kind = str(step.get("type") or "")
    a = dict(step.get("args") or {})
    any_arg = next((clean(str(v)) for v in a.values()
                    if v not in (None, "", [], {}) and not isinstance(v, (bool, dict, list))), "")
    if kind == "open":
        if a.get("url"):
            return f"opened {_host(str(a['url']))}"
        return f"opened {_first(a, 'app', 'item') or 'it'}"
    if kind == "quit":
        return f"quit {_first(a, 'app') or 'the app'}"
    if kind == "toggle":
        what = _first(a, "setting", "appearance", "target") or "the setting"
        on = a.get("on")
        return f"turned {'on' if on else 'off'} {what}" if on is not None else f"switched {what}"
    if kind == "set_value":
        control = _first(a, "control") or "it"
        if "mute" in a and a.get("value") in (None, ""):
            return "muted the sound" if a["mute"] else "unmuted the sound"
        if a.get("delta") not in (None, ""):
            return f"changed {control} by {a['delta']}{_first(a, 'unit')}"
        return f"set {control} to {_first(a, 'value')}{_first(a, 'unit')}".strip()
    if kind == "select":
        return f"set {_first(a, 'control') or 'it'} to {_first(a, 'option')}".strip()
    if kind == "type":
        return f"typed {_q(_first(a, 'text') or any_arg)}"
    if kind in ("add_note", "sticky"):
        return "added a note" if kind == "add_note" else "added a sticky note"
    if kind == "add_reminder":
        return f"added the reminder {_q(_first(a, 'text'))}" if a.get("text") else "added a reminder"
    if kind == "reminder_done":
        return f"marked {_q(_first(a, 'text'))} done"
    if kind == "rename":
        return f"renamed {_first(a, 'item')} to {_first(a, 'new_name')}"
    if kind == "replace":
        return f"replaced {_q(_first(a, 'find'))} with {_q(_first(a, 'text'))}"
    if kind == "append":
        return f"added {_q(_first(a, 'text'))}"
    if kind == "save":
        return "saved it"
    if kind == "save_as":
        return f"saved it as {_first(a, 'path')}"
    simple = {
        "go_to": lambda: f"went to {_first(a, 'place', 'tab') or 'the page'}",
        "search": lambda: f"searched for {_q(_first(a, 'query') or any_arg)}",
        "click": lambda: f"clicked {_first(a, 'target') or 'it'}",
        "key": lambda: f"pressed {_first(a, 'keys')}",
        "confirm": lambda: "confirmed",
        "menu": lambda: f"chose {_first(a, 'path')}",
        "compute": lambda: "",
        "read": lambda: "",
        "copy": lambda: f"copied {any_arg or 'it'}",
        "move": lambda: f"moved {any_arg or 'it'}",
        "duplicate": lambda: f"duplicated {any_arg or 'it'}",
        "zip": lambda: f"zipped {any_arg or 'it'}",
        "close_tab": lambda: "closed the tab",
        "new_tab": lambda: "opened a new tab",
        "bookmark": lambda: "bookmarked the page",
        "open_folder": lambda: f"opened {_first(a, 'folder') or 'the folder'}",
        "open_item": lambda: f"opened {_first(a, 'item') or 'it'}",
        "find_file": lambda: f"found {_first(a, 'name') or 'the file'}",
        "new_folder": lambda: f"made the folder {_first(a, 'name')}".strip(),
        "new_text_file": lambda: "made a new text file",
        "timer": lambda: f"started a {any_arg} timer" if any_arg else "started a timer",
        "alarm": lambda: f"set an alarm for {any_arg}" if any_arg else "set an alarm",
        "calendar_event": lambda: f"added {_q(_first(a, 'title'))} to the calendar",
        "screenshot": lambda: "took a screenshot",
        "maps": lambda: (f"showed directions to {_first(a, 'destination')}" if a.get("destination")
                         else f"showed {_first(a, 'place')} in Maps"),
        "setting": lambda: f"opened {any_arg} settings" if any_arg else "opened Settings",
    }
    if kind in simple:
        return simple[kind]()
    return f"{kind.replace('_', ' ')} {any_arg}".strip() if kind else ""


def _join(phrases: list[str]) -> str:
    phrases = list(dict.fromkeys(p for p in phrases if p))
    if not phrases:
        return ""
    if len(phrases) > 3:
        phrases = phrases[:2] + [f"{len(phrases) - 2} more steps"]
    text = phrases[0] if len(phrases) == 1 else ", ".join(phrases[:-1]) + " and " + phrases[-1]
    return sentence(text)


_WEATHER = re.compile(r"\b(?:weather|temperature|how (?:hot|cold|warm))\b.*?\bin ([A-Z][\w .'-]+?)[?.!]*$", re.I)
_TEMP = re.compile(r"^-?\d+(?:[.,]\d+)?\s*°\s*[CF]?$")


def answer_sentence(answer: str, request: str = "") -> str:
    ans = clean(answer)
    m = _WEATHER.search(request or "")
    if m and _TEMP.match(ans):
        return f"It's {ans} in {m.group(1).strip()}."
    return sentence(ans, 240)


def _failed_phrase(reports: list[dict[str, Any]]) -> str:
    bad = next((r for r in reports if not r.get("ok")), None)
    if not bad:
        return ""
    step = bad.get("step") or {}
    a = dict(step.get("args") or {})
    target = _first(a, "target", "control", "app", "item", "setting", "place", "name", "folder", "query")
    err = str(bad.get("error") or "").lower()
    if target and any(w in err for w in ("not found", "no match", "can't find", "cannot find", "missing", "no such")):
        return f"Couldn't find {target}."
    phrase = step_phrase(step)
    if phrase:
        verb, _, rest = phrase.partition(" ")
        base = {"opened": "open", "quit": "quit", "turned": "turn", "set": "set", "typed": "type", "clicked": "click",
                "went": "go", "searched": "search", "saved": "save", "renamed": "rename", "chose": "choose",
                "copied": "copy", "moved": "move", "added": "add", "made": "make", "pressed": "press"}.get(verb)
        if base:
            return sentence(f"couldn't {base} {rest}")
    return ""


def user_summary(status: str, line: str, record: dict[str, Any], request: str = "") -> str:
    """One short sentence for the user; ``line`` (the runner's evidence) only feeds it after ``clean()``."""
    voice = record.get("voice") or {}
    reports = [r for r in voice.get("steps") or [] if isinstance(r, dict)]
    result = (record.get("done_args") or {}).get("result") or {}
    if status == "stopped":
        return "Stopped."
    if status == "error":
        return "Something went wrong. Please try again."
    if status == "asked":
        return sentence(line, 240) or "Which one do you mean?"
    if "answered" in result:
        return answer_sentence(str(result["answered"]), request) or "Done."
    gone = next((r.get("step") or {} for r in reports if (r.get("step") or {}).get("type") == "unavailable"), None)
    if gone is not None:
        a = gone.get("args") or {}
        return f"{clean(str(a.get('app') or 'That app'))} isn't on {a.get('os') or 'this computer'}."
    did = _join([step_phrase(r.get("step") or {}) for r in reports if r.get("ok")])
    swap = next(((r.get("step") or {}).get("args") or {} for r in reports
                 if ((r.get("step") or {}).get("args") or {}).get("instead_of")), None)
    if swap and did:  # "Safari isn't on Windows, so I opened Microsoft Edge."
        did = f"{swap['instead_of']} isn't on {swap.get('os') or 'this computer'}, so I {did[0].lower()}{did[1:]}"
    if status == "done-verified":
        return did or "Done."
    if status == "done-unverified":
        return f"{did[:-1]}, but I couldn't confirm it worked." if did else "Done, but I couldn't confirm it worked."
    # blocked
    if "not_found" in result:
        what = clean(str(result["not_found"]))
        return f"Couldn't find {what}." if what else "Couldn't find that."
    failed = _failed_phrase(reports)
    if failed:
        return failed
    text = str(result.get("blocked") or "")
    m = re.match(r"(?:not found|no match(?:es)?)(?: for)?:?\s*(.+)", clean(text), re.I)
    if m:
        return f"Couldn't find {m.group(1).rstrip('.')}."
    if text and not text.startswith("stopped ("):
        return sentence(text) or "I couldn't do that."
    return "I couldn't do that."


# --------------------------------------------------------------------------- slow requests (the progress watchdog)

BRANDS = {"youtube": "YouTube", "google": "Google", "wikipedia": "Wikipedia", "reddit": "Reddit", "amazon": "Amazon",
          "ebay": "eBay", "bing": "Bing", "github": "GitHub", "netflix": "Netflix", "spotify": "Spotify"}


def _what(step: Any) -> tuple[str, str]:
    """(kind of wait, the thing): ("load", "YouTube"), ("open", "Notepad"), ("find", "the search box"), ..."""
    kind = getattr(step, "type", "") or (step.get("type", "") if isinstance(step, dict) else "")
    a = dict(getattr(step, "args", None) or (step.get("args") if isinstance(step, dict) else {}) or {})
    if kind == "open" and (a.get("url") or a.get("site")):
        site = str(a.get("site") or "")
        return "load", BRANDS.get(site.lower(), site.capitalize() if site else _host(str(a.get("url"))))
    if kind == "go_to":
        place = _first(a, "place")
        return "load", BRANDS.get(place.lower(), place)
    if kind in ("open", "open_item", "open_folder"):
        return "open", _first(a, "app", "item", "folder") or "it"
    if kind == "search":
        return "search", _q(_first(a, "query"))
    if kind in ("click", "select", "set_value", "toggle"):
        return "find", _first(a, "target", "control", "setting") or "it"
    if kind == "read":
        return "read", "the page"
    return "do", (clean(step_phrase({"type": kind, "args": a})) or "that")


def still_detail(step: Any) -> str:
    """The state detail after ``slow_after_s`` without progress: "Still loading YouTube…"."""
    if step is None:
        return "Still working out the steps…"
    verb, thing = _what(step)
    return {"load": f"Still loading {thing}…", "open": f"Still opening {thing}…", "search": f"Still searching for {thing}…",
            "find": f"Still looking for {thing}…", "read": "Still reading the page…"}.get(verb, "Still working on it…")


def timeout_summary(step: Any, seconds: float) -> str:
    """``done.summary`` when the watchdog stops a request: what blocked it."""
    n = int(round(seconds))
    secs = f"{n} second{'s' if n != 1 else ''}"
    if step is None:
        return f"I couldn't work out the steps within {secs}, so I stopped."
    verb, thing = _what(step)
    return {"load": f"{thing} didn't load within {secs}, so I stopped.",
            "open": f"{thing} didn't open within {secs}, so I stopped.",
            "search": f"The search for {thing} didn't finish within {secs}, so I stopped.",
            "find": f"I couldn't find {thing} within {secs}, so I stopped.",
            "read": f"I couldn't read the page within {secs}, so I stopped."}.get(
        verb, f"That didn't finish within {secs}, so I stopped.")
