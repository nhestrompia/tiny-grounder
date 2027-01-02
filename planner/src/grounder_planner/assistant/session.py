"""voice-v0: the step compiler + step executor on tiny-grounder (``planner.mode = "voice"``).

A request is cleaned (assistant/cleanup.py), compiled into typed steps (assistant/steps.py: URL intents first, then
the clause grammar, then one E2B json_schema split call), and each step is executed with tiny-grounder:

* by rule first: a skill (skills/library) or a fixed tiny-grounder macro whose target is resolved by an exact or
  normalised label match (skills/ranker.py). A unique match acts at once, with no model call;
* when the rule finds nothing or several equally good controls, the model PICKS one candidate label from a short
  list (json_schema enum of the candidates plus "none") and the same skill runs again on that label;
* every step must settle with a confirming receipt (the skill's own postcondition, a window-title change, a value
  read back). A step that changes nothing is a failed step, never a done.

The finish goes through the skills session's goal-derived finish rule (false-success guards included). When the
compiled plan cannot finish, the E2B skills planner takes over from the current screen (the "planner" path).
Each step's path (url / rule / skill / model_pick / split / planner) is written to the trace and the result.

The model only ever chooses (a split, a candidate, an answer quoted from the screen); it never plans freely here.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path
from dataclasses import asdict, dataclass, field
from typing import Any

from ..client import Receipt
from ..procedures.macros import MacroStop, elem_label, elements_of, norm_label
from ..providers.base import ProviderError
from ..session import SessionResult
from ..skills.base import SkillResult
from ..skills.intents import Facts, goal_intents, unmet
from ..skills.registry import response_format
from ..skills_session import SkillsSession
from ..state import CompactState, goal_core
from .cleanup import clean, protected_utterance
from .steps import (BROWSERS, SETTINGS, STEP_TYPES, USER_FOLDERS, Step, compile_request, default_search_address,
                    raw_search_safe, same_site)

PICK_CANDIDATES = 48  # a whole settings sidebar (about 35 rows) fits


@dataclass
class StepReport:
    step: dict[str, Any]
    ok: bool = False
    verified: bool = False
    path: str = ""  # rule | skill | url | model_pick | planner
    model_calls: int = 0
    seconds: float = 0.0
    evidence: str = ""
    error: str = ""
    soft: bool = False  # done but not verifiable (an unreadable address, no grounded answer): the request ends unverified


@dataclass
class VoiceSettings:
    strict: bool = False  # --no-address-bar: web intents go through the browser's default search and the site's UI
    learn: bool = False  # learned recipes (assistant/memory.py); always off in benchmark configs
    planner_fallback: bool = True  # hand an unfinished request to the E2B skills planner
    splitter: str = "json"  # "json": the E2B json_schema split; "grammar": the slot-form splitter under a GBNF grammar (split.py)
    split_format: str = "json"  # the grammar splitter's output form: "json" or "kv" (split.py, v6)
    pick_threshold: float = 0.8
    slots: int = 1  # llama-server slots: with 3, the split, the re-plans and the picks/answers each keep their own cache
    speculate: bool = False  # v6: a rules-first open (a named app, an address) runs while the split decodes


def window_list(receipt: Receipt | None) -> list[dict[str, Any]]:
    data = receipt.data if receipt is not None and isinstance(receipt.data, dict) else {}
    wins = data.get("windows")
    return [w for w in wins if isinstance(w, dict)] if isinstance(wins, list) else []


def active_title(receipt: Receipt | None) -> str:
    """The front window's title: the window list's active entry (fresh after a navigation), else the surface's."""
    for w in window_list(receipt):
        if w.get("active") and w.get("title"):
            return str(w["title"])
    data = receipt.data if receipt is not None and isinstance(receipt.data, dict) else {}
    surf = data.get("surface") if isinstance(data.get("surface"), dict) else {}
    post = data.get("post_state") if isinstance(data.get("post_state"), dict) else {}
    return str(surf.get("title") or post.get("title") or data.get("title") or "")


SHELL_WINDOW = re.compile(r"(?i)\b(?:powershell|command prompt|cmd\.exe|terminal|iterm|windows terminal|bash|zsh)\b")

ALIASES: dict[str, dict[str, dict[str, list[str]]]] = {
    k: v for k, v in json.loads((Path(__file__).parent.parent / "skills" / "library" / "aliases.json").read_text(
        encoding="utf-8")).items() if not k.startswith("_")}

CONTAINER_LABELS = {"sidebar", "toolbar", "content", "window", "search", "main", "navigation", "scroll area", "group"}


def same_file(listed: str, name: str) -> bool:
    """A listed file IS the named one: its name, or its name without the extension ("taxes.txt" is "taxes"; "taxes
    2026" is not)."""
    a, b = norm_label(listed), norm_label(name)
    return a == b or re.sub(r"\.[a-z0-9]{1,5}$", "", a) == re.sub(r"\.[a-z0-9]{1,5}$", "", b)


def is_place_candidate(e: dict[str, Any]) -> bool:
    """A control a place can be: not a container (the Sidebar itself), not a text field."""
    label = elem_label(e).strip()
    role = str(e.get("role") or "")
    return bool(label) and norm_label(label) not in CONTAINER_LABELS and "textbox" not in role and "edit" not in role \
        and role not in ("group", "scrollarea", "window", "statictext", "text")


def _place_key(text: str) -> str:
    words = re.sub(r"[^a-z0-9 ]+", " ", text.casefold().replace("&", " and ").replace("\u2010", "")).split()
    words = [w for w in words if w not in ("the", "settings", "setting")]
    return " ".join(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words).replace("wi fi", "wifi")


def same_place(label: str, place: str) -> bool:
    """The label names the place: equal after case, plurals, '&'/'and', hyphens and a trailing 'settings'."""
    a, b = _place_key(label), _place_key(place)
    return bool(a) and a == b


def _is_question(request: str) -> bool:
    from .split import is_question
    return is_question(request)


def _play_target(target: str) -> bool:
    from .split import PLAY_TARGET
    return bool(PLAY_TARGET.search(target))


QUIT_ASKED = re.compile(r"(?i)\b(?:quit|close|exit|shut|kill)\b")
ACCEPT_ALL = re.compile(r"(?i)^(?:accept(?: all)?(?: cookies)?|allow all(?: cookies)?|agree|i agree|αποδοχή όλων|alle akzeptieren|"
                        r"tout accepter|aceptar todo|accetta tutto)$")


def speculative_open(step: Step, request: str) -> bool:
    """A first step that may run before the plan is final: it only opens (an address, or an app the request names
    itself), so running it early changes what is in front and nothing else. Never a write, a key or a click."""
    if step.type != "open":
        return False
    if step.args.get("url") or step.args.get("address"):
        return True
    app = str(step.args.get("app") or "").strip()
    return bool(app) and re.search(r"(?i)\b" + re.escape(app) + r"\b", request) is not None


def unsafe_recovery(step: Step, request: str) -> str:
    """Why a recovery step goes beyond the request ("" when it doesn't): it never quits or closes what the request
    did not ask to, and never accepts tracking for the user (consent is declined, or the user is asked)."""
    if step.type in ("quit", "close_tab") and not QUIT_ASKED.search(request or ""):
        return f"the re-plan {step.type}s something the request did not ask to"
    if step.type == "click" and ACCEPT_ALL.match(str(step.args.get("target") or "").strip()):
        return "the re-plan accepts cookies for the user"
    return ""


# a consent page shown before the site itself ("Before you continue to ..."), in the languages a VM's region shows
CONSENT_TITLE = re.compile(r"(?i)^(?:before you continue|πριν συνεχίσετε|bevor sie (?:zu \S+ )?weiter|avant d'accéder|"
                           r"antes de (?:continuar|ir)|prima di continuare|voordat je verdergaat)")
# a bot check that clears itself after a few seconds ("Checking your browser..."): wait for the real page, never click
BOT_CHECK_TITLE = re.compile(r"(?i)^(?:pardon our interruption|just a moment|checking your browser|attention required|"
                             r"one more step|please wait|security check)\b")


def shows_heading(receipt: Receipt | None, heading: str) -> bool:
    """A page heading is shown: an element whose label is exactly the heading (or ends a breadcrumb "A > heading")."""
    want = " ".join(heading.casefold().split())

    def labels(node: Any) -> list[str]:
        if isinstance(node, dict):
            out = [str(node[k]) for k in ("label", "text", "name") if isinstance(node.get(k), str)]
            for v in node.values():
                out += labels(v)
            return out
        if isinstance(node, list):
            return [x for v in node for x in labels(v)]
        return []

    data = receipt.data if receipt is not None and isinstance(receipt.data, dict) else {}
    for lab in labels(data):
        lab = " ".join(lab.casefold().split())
        if lab == want or lab.endswith("> " + want) or lab.endswith("\u203a " + want):
            return True
    return False


def find_ref(receipt: Receipt | None, label: str, role: str | None = None, exact: bool = True) -> str | None:
    """The first element whose label is ``label`` (or contains it, ``exact=False``), of a role containing ``role``."""
    if receipt is None:
        return None
    want = label.casefold()
    for e in elements_of(receipt):
        lab = (elem_label(e) or "").casefold()
        if (lab == want if exact else want in lab) and (role is None or role in str(e.get("role") or "")):
            return str(e["ref"])
    return None


def label_of(receipt: Receipt | None, ref: str) -> str:
    return next((elem_label(e) or "" for e in elements_of(receipt) if e.get("ref") == ref), "") if receipt else ""


def tree_title(receipt: Receipt | None) -> str:
    """The title of the window the receipt's tree was walked from (the window list's titles can be newer)."""
    data = receipt.data if receipt is not None and isinstance(receipt.data, dict) else {}
    surf = data.get("surface") if isinstance(data.get("surface"), dict) else {}
    return str(surf.get("title") or "")


def stale_tree(receipt: Receipt | None) -> bool:
    """The receipt's tree is of an earlier page than the one its window now shows (a page that loaded after the
    last dispatch: the server re-walks a window only after a dispatch)."""
    tree = clean_title(tree_title(receipt)).strip()
    if not tree:
        return False
    surf = str(getattr(receipt, "surface", "") or "")
    for w in window_list(receipt):
        if (str(w.get("surface") or "") == surf or (not surf and w.get("active"))) and w.get("title"):
            return clean_title(str(w["title"])).strip() != tree
    return False


def clean_title(title: str) -> str:
    return title.replace("​", "")


# a browser's own end of a window title: " - Profile 1 - Microsoft Edge", " - Google Chrome", " — Mozilla Firefox"
BROWSER_SUFFIX = re.compile(r"(?i)(?:\s+[-–—]\s+(?:(?:personal|work|profile \d+)|microsoft edge|google chrome|"
                            r"(?:mozilla )?firefox|safari))+\s*$")


# a place on this computer a request names: a search there is the file browser's, never the web's
DESKTOP_PLACE = re.compile(r"(?i)\b(?:in|on|from|under) (?:(?:my |the )?(?:downloads?|documents?|desktop)\b|"
                           r"my (?:pictures|music|videos|home)\b|(?:my |the )?[\w-]+ folder\b)"
                           r"|\bmy (?:files?|folders?|computer|pc|mac|documents|downloads)\b")


def is_browser_title(title: str) -> bool:
    t = clean_title(title)
    return any(b in t for b in ("Microsoft Edge", "Safari", "Google Chrome", "Firefox")) or t.endswith(" - Edge")


TEMP = re.compile(r"(-?\d{1,3})\s*°\s*([FC])?")
MONEY = re.compile(r"(?:US)?\$\s?\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s?(?:USD|USDT)\b")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


STOPWORDS = frozenset("a an the my me i to of for in on at is are was what what's whats how how's much many show "
                      "open find look up search please can you could tell give get go pull bring take some it this that "
                      "and or with from by about who when where which does do did will be".split())


def query_words(text: str) -> list[str]:
    """The content words of a request or query, in order (no question words, no fillers)."""
    words = re.findall(r"[\w'.-]+", str(text or "").casefold())
    return [w.strip(".'-") for w in words if w.strip(".'-") and w.strip(".'-") not in STOPWORDS]


def title_shows_query(title: str, args: dict[str, Any]) -> bool:
    """A landed page's title shows the navigation's query: at least half of its content words (at least one), or
    the site's name for a site open."""
    t = title.casefold()
    words = query_words(args.get("site_query") or args.get("query") or "")
    words = [w for w in words if w not in ("youtube", "wikipedia", "news", "map", "maps", "music", "video", "videos")] or words
    if not words and args.get("site"):
        words = query_words(str(args["site"]))
    if not words:
        return False
    hits = sum(1 for w in words if w in t or ("." in w and w.split(".")[0] in t))
    return hits >= max(1, (len(words) + 1) // 2)


INTENT_WORDS = ("youtube", "wikipedia", "news", "map", "maps", "music", "video", "videos")
INPUT_ROLE = re.compile(r"(?i)text|search|combo|edit")
FIELD_ROLE = re.compile(r"(?i)^(?:textbox|textfield|text field|searchfield|search field|search|edit|combobox|combo box|combo)$")
PRICE = re.compile(r"\d{1,3}(?:[,.\s]\d{3})+(?:\.\d+)?|\d+\.\d{2,}")


def site_stem(site: str) -> str:
    """The site's own name in an address or a spoken site: "en.wikipedia.org/wiki/x" -> "wikipedia",
    "google.com/maps/..." -> "google", "yahoo finance" -> "yahoofinance"."""
    host = re.sub(r"^[a-z]+://", "", str(site or "").casefold().strip()).split("/")[0]
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 2:
        return parts[-3] if len(parts) >= 3 and parts[-2] in ("co", "com") and len(parts[-1]) == 2 else parts[-2]
    return host.replace(" ", "")


def page_words(receipt: Receipt | None) -> str:
    """The page's own words for a landing check: main text without what an input holds (a search box holds the
    query on any page)."""
    if receipt is None:
        return ""
    data = receipt.data if isinstance(receipt.data, dict) else {}
    keep = {k: v for k, v in data.items() if k not in ("navigation", "windows", "surface", "breadcrumb", "budget",
                                                         "omitted", "continuation")}
    out: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if INPUT_ROLE.search(str(node.get("role") or "")) and node.get("role") != "text":
                return
            for key in ("label", "name", "text"):
                v = node.get(key)
                if isinstance(v, str) and not BROWSER_CHROME.search(v):
                    out.append(v)
            for k, v in node.items():
                if k not in ("label", "name", "text", "value"):
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(keep)
    return " \n".join(out).casefold()


SEARCH_ENGINES = ("bing", "google", "duckduckgo", "yahoo")
ADDRESS_UNKNOWN = "the page's address could not be read"


def host_of(address: str) -> str:
    """The host of an address or URL ("https://www.bing.com/search?q=x" -> "www.bing.com")."""
    return re.sub(r"^[a-z][a-z0-9+.-]*://", "", str(address or "").casefold().strip()).split("/")[0].split("?")[0]


# v6: sites that show no cookie consent dialog (the read skips its look for a decline button there)
NO_CONSENT_HOST = re.compile(r"(?:^|\.)(?:wikipedia|wiktionary|wikimedia)\.org$")


TITLE_LAG_SECONDS = 3.0  # a followed video page whose title names only the site: how long its title may take


def site_only_title(title: str) -> bool:
    """A window title that names only a site ("YouTube - Profile 1 - Microsoft Edge"): one or two words, no query."""
    bare = BROWSER_SUFFIX.sub("", clean_title(title or "")).strip()
    return bool(bare) and len(bare.split()) <= 2 and not re.search(r"[-–—|:]", bare)


# v6 safety: windows that never get a keyless key (a key or text there could send a message or run a command)
UNSAFE_KEY_WINDOW = re.compile(r"(?i)\b(?:microsoft teams|teams|slack|discord|outlook|mail|messages|whatsapp|telegram|skype|zoom)\b"
                               r"|powershell|command prompt|\bcmd(?:\.exe)?\b|terminal|windows terminal|bash|\bssh\b")


# v8: an Edge popup or flyout in front of the browser (a translate offer, a restore bubble) is closed by its own
# dismiss button, by ref; a button that agrees to, saves, deletes or allows something is never pressed
DISMISS_LABELS = (re.compile(r"(?i)^close$"), re.compile(r"(?i)^not now$"), re.compile(r"(?i)^no,? thanks$"),
                  re.compile(r"(?i)^dismiss$"), re.compile(r"(?i)^maybe later$"), re.compile(r"(?i)^never translate\b.{0,40}$"))
NEVER_PRESS = re.compile(r"(?i)\b(?:ok|okay|yes|allow|accept|agree|delete|remove|save|send|install|sign in|buy|pay)\b")
POPUP_MAX_CONTROLS = 12


def dismiss_label(label: str) -> int | None:
    """The rank of a dismiss button's label (lower is preferred: Close first), None when it is not one."""
    lab = " ".join((label or "").split())
    if not lab or NEVER_PRESS.search(lab):
        return None
    return next((i for i, pat in enumerate(DISMISS_LABELS) if pat.match(lab)), None)


def popup_dismiss_ref(front: Receipt | None, target: str) -> str | None:
    """The dismiss button of a small popup surface that holds the foreground in place of ``target`` (the window the
    input was for): another surface, not a terminal, a chat app, a browser window or an app's document window
    ("report.txt - Notepad"), with at most POPUP_MAX_CONTROLS controls. None when it isn't one."""
    if front is None or not getattr(front, "ok", False) or not front.surface or front.surface == target:
        return None
    data = front.data if isinstance(front.data, dict) else {}
    surf = data.get("surface") if isinstance(data.get("surface"), dict) else {}
    title = clean_title(str(surf.get("title") or active_title(front) or ""))
    if not title or UNSAFE_KEY_WINDOW.search(title) or SHELL_WINDOW.search(title) or is_browser_title(title) \
            or re.search(r"\s[-\u2013\u2014]\s", title):
        return None
    controls = {str(e["ref"]): e for e in elements_of(front) if e.get("ref")}
    if not controls or len(controls) > POPUP_MAX_CONTROLS:
        return None
    ranked = sorted(((dismiss_label(elem_label(e)), ref) for ref, e in controls.items()
                     if "button" in str(e.get("role") or "button").casefold()), key=lambda x: (x[0] is None, x[0] or 0))
    return ranked[0][1] if ranked and ranked[0][0] is not None else None


QUIT_KEY_ROLE = re.compile(r"(?i)^(?:document|textbox|edit|pane|text)$")


def quit_key_ref(elements: list[dict[str, Any]]) -> str | None:
    """v8: the ref Alt+F4 is pressed on: the window's document or text editor, else its first control that is not a
    tab, menu item or Close button (a tab keeps the key in Notepad's tab strip)."""
    es = [e for e in elements if e.get("ref")]
    doc = next((e for e in es if QUIT_KEY_ROLE.search(str(e.get("role") or ""))), None)
    if doc is None:
        doc = next((e for e in es if not re.search(r"(?i)tab|menu", str(e.get("role") or ""))
                    and elem_label(e).strip() != "Close"), None)
    if doc is None and es:
        doc = es[0]
    return str(doc["ref"]) if doc is not None else None


def refused_after_focus(receipt: Receipt | None, actions: list[Any]) -> bool:
    """An act whose input was refused for foreground focus with only focus steps before it: nothing was typed or
    pressed, so the act can run again."""
    if not input_refused(receipt):
        return False
    steps = (receipt.data or {}).get("steps") if isinstance(getattr(receipt, "data", None), dict) else None
    if not isinstance(steps, list):
        return False
    failed = next((i for i, st in enumerate(steps) if isinstance(st, dict) and st.get("status") == "failed"), None)
    return failed is not None and all(isinstance(a, dict) and a.get("op") == "focus" for a in actions[:failed])


def is_search_results(address: str) -> bool:
    """A search engine's results page (Bing, Google, DuckDuckGo, Yahoo): never the page of another site that was asked
    for, even when the query names that site ("bing.com/search?q=ebay" is not eBay). A map or another service of the
    same company is not a results page."""
    a = re.sub(r"^[a-z][a-z0-9+.-]*://", "", str(address or "").casefold().strip())
    host, _, path = a.partition("/")
    if "?" in host:
        host, path = host.split("?", 1)[0], "?" + host.split("?", 1)[1]
    if site_stem(host) not in SEARCH_ENGINES:
        return False
    return bool(re.match(r"(?:search\b|html\b|\?|(?:images|videos|news|shop)/search\b|$)", path))


def addr_key(address: str) -> str:
    """v8: an address compared as a page: no scheme, no "www.", no trailing slash, casefolded."""
    a = re.sub(r"^[a-z][a-z0-9+.-]*://", "", str(address or "").casefold().strip())
    return re.sub(r"^www\.", "", a).rstrip("/")


def is_address(value: str) -> bool:
    v = str(value or "").strip()
    return bool(v) and " " not in v and ("." in host_of(v) or v.startswith(("about:", "edge:", "file:")))


SEARCH_QUERY_PARAMS = ("q", "query", "p", "search", "search_query", "s", "term", "terms", "keyword", "keywords")


def decoded_search_query(address: str) -> str:
    """The non-empty search query in a landed results URL ("" when absent or ambiguous): reliable for generic web
    results because it is what the browser/provider actually searched for, not what a title happens to say."""
    raw = str(address or "").strip()
    if not raw or not (is_address(raw) or "://" in raw):
        return ""
    from urllib.parse import parse_qs, urlparse

    try:
        parsed = urlparse(raw if "://" in raw else "https://" + raw)
        params = parse_qs(parsed.query, keep_blank_values=False)
    except ValueError:
        return ""
    found = []
    for key in SEARCH_QUERY_PARAMS:
        for value in params.get(key) or []:
            value = " ".join(str(value).split())
            if value and value not in found:
                found.append(value)
    return found[0] if len(found) == 1 else ""


def _normalize_query(text: str) -> str:
    """Query comparison keeps meaningful symbols (+ # & % ...): case and whitespace are the only normalisation."""
    return " ".join(str(text or "").casefold().split())


def _has_word(word: str, text: str) -> bool:
    edge = r"[\w+#&%]"
    return bool(word) and re.search(rf"(?<!{edge}){re.escape(word)}(?!{edge})", text) is not None


def _expected_search_query(addr_arg: str, args: dict[str, Any]) -> str:
    if addr_arg and not is_address(addr_arg):
        return " ".join(addr_arg.split())
    decoded = decoded_search_query(addr_arg)
    if decoded:
        return decoded
    return str(args.get("site_query") or args.get("query") or "").strip()


def search_navigation_text(args: dict[str, Any], strict: bool = False) -> str:
    """What to type into the browser's address field for a web open: a real address/URL or a safe raw search query.
    In strict mode a plain query goes to the browser's default search, but an explicit search engine's results address
    and any unsafe query keep their encoded address; in normal mode an unsafe raw query is never typed as an address."""
    address = str(args.get("address") or "")
    query = str(args.get("query") or "")
    if strict:
        if address and is_search_results(address):
            return address
        if query and raw_search_safe(query):
            return query
        if address:
            return address if is_address(address) or raw_search_safe(address) else default_search_address(address)
        return default_search_address(query) if query else ""
    if address and not is_address(address) and not raw_search_safe(address):
        return default_search_address(address)
    if address:
        return address
    return query if query and raw_search_safe(query) else (default_search_address(query) if query else "")


def landing_problem(title: str, text: str, address: str, args: dict[str, Any], followed: bool = False) -> str:
    """Why a landed web page does not show what was asked ("" = it does). The page must be on the asked site, read
    from its address (never the window title: Edge's often names no site): a search engine's results page is never
    another site, and an address that could not be read is ADDRESS_UNKNOWN (an unverified landing, never a verified
    one). A raw search query in ``address`` is not a site: its results are checked by the query's words only. The
    query's content words (the site's own name never counts) must show in the title or the page's own text; a chart
    must show a price. ``followed``: a result link was followed from the results page, so one content word is enough."""
    t, text, where = title.casefold(), (text or "").casefold(), (address or "").casefold()
    addr_arg = str(args.get("address") or "")
    site = site_stem(addr_arg) if is_address(addr_arg) else ""
    site_words = set(query_words(str(args.get("site") or ""))) | ({site} if site else set())
    words = [w for w in query_words(args.get("site_query") or args.get("query") or "")
             if w not in INTENT_WORDS and w not in site_words and site_stem(w) not in site_words]
    hosts = [str(w).casefold() for w in args.get("site_host") or [] if w]
    if hosts and followed:
        # a site named with no known domain ("the nasa website"): the opened result's host must show its name
        if not is_address(where):
            return f"{ADDRESS_UNKNOWN} (title {title!r})"
        if not any(w in host_of(where).replace("-", "") for w in hosts):
            return f"the page is not the site named {' '.join(hosts)!r} (address {where[:80]!r})"
        return ""
    if site:
        if not is_address(where):
            return f"{ADDRESS_UNKNOWN} (title {title!r})"
        host = host_of(where)
        if is_search_results(where) and site_stem(host) != site:
            return f"a search results page ({host}) is not {site!r}"
        if site not in host.replace("-", ""):
            return f"the page is not on {site!r} (address {where[:80]!r})"
    if site and "special:search" in str(args.get("address") or "").casefold() and re.search(r"/wiki/(?!special:)", where):
        return ""  # the site's own search went straight to the article it chose ("capital of x" -> the city's page)
    engine_names = ("", "google", "bing", "duckduckgo", "yahoo")
    if args.get("intent") == "search" and str(args.get("site") or "").casefold() in engine_names:
        # a generic web query: the landed URL's own query parameter is authoritative when it is readable (a wrong
        # shared-word result is rejected even when its title names half the query). Comparison keeps meaningful symbols
        # (+ # & ...): C, C++ and C# are different queries. Without a readable parameter (a custom provider), require
        # every query term to match as a whole token with the same symbol boundaries; short/symbolic queries are never
        # skipped.
        expected = _expected_search_query(addr_arg, args)
        expected_norm = _normalize_query(expected)
        expected_tokens = expected_norm.split() or list(words)
        landed_query = decoded_search_query(where)
        if expected_norm and landed_query:
            if _normalize_query(landed_query) != expected_norm:
                return f"the search query was {landed_query!r}, not {expected!r}"
            return ""
        if not expected_tokens:
            return "" if title_shows_query(title, args) else f"the page title {title!r} does not show the query"
        full_title = all(_has_word(w, t) for w in expected_tokens)
        full_text = bool(text) and all(_has_word(w, text) for w in expected_tokens)
        if not (full_title or full_text):
            return f"the page does not show the full query {expected_tokens} (title {title!r})"
        return ""
    if not words:
        return "" if (site or title_shows_query(title, args)) else f"the page title {title!r} does not show the query"
    shown = [w for w in words if w in t or re.search(rf"(?<![\w]){re.escape(w)}", text)]
    in_title = [w for w in words if w in t]
    enough = shown if followed else (len(in_title) >= max(1, (len(words) + 1) // 2) or len(shown) == len(words))
    if not enough:
        return f"the page does not show enough of {words} (title {title!r})"
    if args.get("intent") == "chart" and not PRICE.search(t + " " + text):
        return f"the chart page shows no price (title {title!r})"
    return ""


NAV_SECONDS = 9.6  # how long a page may take to show (the bound the fixed polls had: 8 looks x 1.2 s)
POLL_SECONDS = 0.25  # between client-side looks at the window title
READ_SETTLE_SECONDS = 1.0  # Windows, a read that found nothing: once, before the page is walked again (failure path only)
POLL_LOOKS = 8  # at most this many looks per wait (each look is one tool call); later looks spread over the rest
WAIT_MS = 5000  # the server-side wait in the same act: until the old page's title text is gone (one call)


def page_title(window_title: str) -> str:
    """The page's own title in a browser window's title ("x - Search - Profile 1 - Microsoft Edge" -> "x - Search")."""
    t = clean_title(window_title).strip()
    t = re.sub(r"\s+[-\u2013\u2014]\s+(?:Profile \d+|Personal|Work|InPrivate)\s+[-\u2013\u2014]\s+Microsoft\s*Edge$", "", t)
    t = re.sub(r"\s+[-\u2013\u2014]\s+(?:Microsoft\s*Edge|Safari|Google Chrome|Mozilla Firefox)$", "", t)
    return t.strip()


def wait_needle(window_title: str) -> str:
    """Text whose disappearance means the page changed: the old page's title, when it is distinctive enough that the
    next page will not show it too (two words, 12+ characters; "YouTube" stays in "cats - YouTube"). "" = none."""
    p = page_title(window_title)
    if len(p) < 12 or " " not in p or PLACEHOLDER_TITLE.match(p) or is_browser_title(p):
        return ""
    return p[:80]


def title_settled(title: str, before: str, typed: str) -> bool:
    """The browser shows a new page: a title that is not the old one, not the typed address (shown while loading)
    and not a placeholder."""
    return bool(title) and title != before and not (typed and title.casefold().startswith(typed)) \
        and not title.startswith(("New tab", "New Tab", "Untitled", "Loading"))


# a search engine's results page names the engine its own way (Bing's tab reads "<query> - Search")
TITLE_SITE = {"bing": re.compile(r"(?i)(?:\s[-–—]\s(?:bing|search)\b|\bbing\b)"),
              "google": re.compile(r"(?i)\bgoogle\b"), "duckduckgo": re.compile(r"(?i)\bduckduckgo\b")}


def title_names_site(title: str, address: str) -> bool:
    """The settled page title names the site of the address typed: a page on that site, not an error page, a consent
    interstitial or another site the address led to."""
    stem = site_stem(address)
    if not stem or len(stem) < 3 or CONSENT_TITLE.search(title or ""):
        return False
    low = BROWSER_SUFFIX.sub("", clean_title(title or "")).casefold()
    rule = TITLE_SITE.get(stem)
    return bool(rule.search(low)) if rule is not None else stem in low.replace(" ", "")


def focus_value(receipt: Any) -> str:
    """The focused field's value an act receipt reports ("" when none)."""
    data = receipt.data if receipt is not None and isinstance(getattr(receipt, "data", None), dict) else {}
    focus = data.get("focus") if isinstance(data.get("focus"), dict) else {}
    return str(focus.get("value") or "").strip()


def last_read_text(receipt: Any) -> str:
    """The text of the last read_text step in an act receipt ("" when none or it failed)."""
    data = receipt.data if receipt is not None and isinstance(getattr(receipt, "data", None), dict) else {}
    got = [st for st in data.get("steps") or [] if isinstance(st, dict) and st.get("op") == "read_text"
           and isinstance(st.get("text"), str) and st.get("status") != "failed"]
    return got[-1]["text"].strip() if got else ""


def read_text_value(receipt: Any) -> str:
    """The text a read_text step returned in an act receipt ("" when none)."""
    data = receipt.data if receipt is not None and isinstance(getattr(receipt, "data", None), dict) else {}
    for st in data.get("steps") or []:
        if isinstance(st, dict) and isinstance(st.get("text"), str) and st.get("status") != "failed":
            return st["text"].strip()
    return ""


BROWSER_CHROME = re.compile(r"(?i)\b(?:favorites?|bookmarks?|profile|sign in|tab search|search tabs|extensions?|"
                            r"downloads|history|reading mode|collections|copilot)\b")
RESULT_SKIP = re.compile(r"(?i)\b(?:sign in|privacy|terms of|cookies?|sponsored|ads?|learn more|install|feedback|"
                         r"skip navigation|accessibility help)\b")
RESULT_CONTROL = re.compile(r"(?i)^(?:home|shorts|subscriptions|history|settings|about|filters?|more|images|videos|news|"
                            r"maps|shopping|all|accept all|reject all|next|previous|page \d+|search tools|tools|"
                            # a site's own chrome around its search results (Wikipedia's header and sidebar)
                            r"create account|log in|donate|jump to content|main page|contents|current events|"
                            r"random article|about wikipedia|contact us|help|learn to edit|community portal|"
                            r"recent changes|upload file|special pages|advanced search|search|"
                            r"wikipedia the free encyclopedia|article|talk|read|view source|view history)$")
VIDEO_LABEL = re.compile(r"(?i)\b(?:views?|ago|minutes?|seconds?|hours?|\d+:\d\d)\b")


def _refs(node: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(node, dict):
        if isinstance(node.get("ref"), str):
            out.add(node["ref"])
        for v in node.values():
            out |= _refs(v)
    elif isinstance(node, list):
        for v in node:
            out |= _refs(v)
    return out


def content_links(receipt: Receipt | None) -> list[dict[str, Any]]:
    """The page-content links of a receipt, in order: links outside its navigation section (the browser's own controls
    and the page's menus), not chrome, not the page's own controls, with a label long enough to be a result. A video
    result (views, length) goes first when the page lists any."""
    if receipt is None:
        return []
    data = receipt.data if isinstance(receipt.data, dict) else {}
    nav = _refs(data.get("navigation"))
    out = []
    for e in elements_of(receipt):
        lab = " ".join(elem_label(e).split())
        if "link" not in str(e.get("role") or "") or str(e.get("ref")) in nav or len(lab) < 12:
            continue
        if BROWSER_CHROME.search(lab) or RESULT_SKIP.search(lab) or RESULT_CONTROL.match(lab):
            continue
        out.append(e)
    videos = [e for e in out if VIDEO_LABEL.search(elem_label(e))]
    return videos[:1] + [e for e in out if e not in videos[:1]]


SECTION_SKIP = re.compile(r"(?i)^(?:people also (?:ask|search)|related searches|see (?:more|all)|explore (?:more|further)|"
                          r"top stories|news about|images? (?:for|of)|videos? (?:for|of)|more (?:images|videos|results)|"
                          r"shopping|ad|ads|sponsored|view (?:full )?playlist|play all|mix\b)\b")


CITE = re.compile(r"(?i)https?://[\w.-]+|\w\.[a-z]{2,}\s›\s")
CITE_SKIP = re.compile(r"(?i)^(?:explore this image|see results only from|feedback|more results from)\b")


def cite_results(receipt: Receipt | None) -> list[dict[str, Any]]:
    """A results page's organic results by their blocks: each one starts at a cite line (a non-link element whose
    text shows the result's address, "Site https://site.com › path") and its result is the block's first title link
    (not the site's own name, not an image link). A block with no title link adds nothing; links before the first
    cite (an AI overview's sources, carousels, news) are not results. [] when the page shows no cite lines."""
    if receipt is None:
        return []
    data = receipt.data if isinstance(receipt.data, dict) else {}
    nav = _refs(data.get("navigation"))
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    site = None  # the open block's site name, None before the first cite
    taken = False
    for e in elements_of(receipt):
        ref = str(e.get("ref"))
        if ref in seen or ref in nav:
            continue
        seen.add(ref)
        lab = " ".join(elem_label(e).split())
        role = str(e.get("role") or "")
        if "link" not in role:
            m = CITE.search(lab)
            if m and len(lab) < 400:
                site, taken = lab[:m.start()].strip().casefold(), False
            continue
        ctx = str(e.get("parent") or "")
        m = CITE.search(ctx)
        if m and lab.casefold() == ctx[:m.start()].strip().casefold():
            continue  # the site's own name, under a cite line kept as the link's parent
        if m and ctx[:m.start()].strip().casefold() != site:
            site, taken = ctx[:m.start()].strip().casefold(), False  # a block whose cite line is only a parent
        if site is None or taken or len(lab) < 12 or CITE_SKIP.match(lab) or lab.casefold() == site:
            continue
        if BROWSER_CHROME.search(lab) or RESULT_CONTROL.match(lab):
            continue
        out.append(e)
        taken = True
    return out


def organic_links(receipt: Receipt | None, play: bool = False) -> list[dict[str, Any]]:
    """The organic results of a results page, in page order: content links that are not an ad, a "people also ask"
    question (a label that asks), a section's own link ("Related searches", "Images for ..."), or inside such a
    section. Video results (views, length) are skipped unless the request plays something: then the first video
    goes first."""
    cited = [] if play else cite_results(receipt)
    if cited:
        return cited
    out = []
    for e in content_links(receipt):
        lab = " ".join(elem_label(e).split())
        ctx = " ".join(str(e.get(k) or "") for k in ("parent", "context", "group"))
        if lab.endswith("?") or SECTION_SKIP.match(lab) or (ctx and SECTION_SKIP.search(ctx.split(" · ")[-1].strip())):
            continue
        out.append(e)
    if play:
        # v8: a results page's channel avatar ("Go to channel X") and chapter marks are links too, never the video
        out = [e for e in out if not NOT_A_VIDEO.search(" ".join(elem_label(e).split()))]
    videos = [e for e in out if VIDEO_LABEL.search(elem_label(e))]
    if play:
        return videos[:1] + [e for e in out if e not in videos[:1]]
    return [e for e in out if e not in videos] or out


RESULT_FILLER = frozenset("youtube music video videos song songs playlist mix sounds sound watch play listen "
                          "chill relaxing best new latest".split())


def result_words(args: dict[str, Any]) -> list[str]:
    """A results page's query words that a result's own label names ("lofi" for "chill lofi youtube music"): the
    navigation's query without the site's name and generic media words, longest first, at most two."""
    site = set(re.findall(r"[a-z0-9]+", str(args.get("site") or "").casefold()))
    words = [w for w in query_words(str(args.get("site_query") or args.get("query") or ""))
             if len(w) > 2 and w not in site and w not in RESULT_FILLER]
    return sorted(dict.fromkeys(words), key=len, reverse=True)[:2]


def found_results(matches: list[dict[str, Any]], query: str, title: str, play: bool) -> list[dict[str, Any]]:
    """Result links among find matches (macOS: a video site's results sit in the tree's navigation, where a walk at
    the reading budget never reaches them): links only (a navigation match carries no role), never the search
    field's echo of the query, the tab's own title, the site's chrome or a short control. The organic filters, and
    with ``play`` the first video first."""
    q, t = " ".join(query.casefold().split()), " ".join(clean_title(title).casefold().split())
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in matches:
        ref, role, lab = str(m.get("ref") or ""), str(m.get("role") or ""), " ".join(elem_label(m).split())
        if not ref or ref in seen or len(lab) < 12:
            continue
        if role and "link" not in role.casefold():
            continue
        if not role and str(m.get("type") or "") != "navigation":
            continue
        low = lab.casefold()
        if low == q or (t and low in t) or low.endswith(" - youtube"):
            continue
        if BROWSER_CHROME.search(lab) or RESULT_SKIP.search(lab) or RESULT_CONTROL.match(lab) or SECTION_SKIP.match(lab) \
                or lab.endswith("?"):
            continue
        seen.add(ref)
        out.append(m)
    if play:
        # v8: a video site's results also link chapter marks ("0:00 Introduction") and channels ("X - Topic", one
        # channel's name under several results): never the video itself. One label under two refs is often one
        # result (its thumbnail and its title link, or two query words' finds): it is kept once, and dropped as a
        # channel only when it is short and not video-like
        counts: dict[str, int] = {}
        for e in out:
            counts[norm_label(elem_label(e))] = counts.get(norm_label(elem_label(e)), 0) + 1
        kept: list[dict[str, Any]] = []
        labels: set[str] = set()
        for e in out:
            lab, key = " ".join(elem_label(e).split()), norm_label(elem_label(e))
            if key in labels or NOT_A_VIDEO.search(lab):
                continue
            if counts[key] >= 2 and len(lab.split()) <= 4 and not VIDEO_LABEL.search(lab):
                continue
            labels.add(key)
            kept.append(e)
        out = kept
    videos = [e for e in out if VIDEO_LABEL.search(elem_label(e))]
    return (videos[:1] + [e for e in out if e not in videos[:1]]) if play else ([e for e in out if e not in videos] or out)


NOT_A_VIDEO = re.compile(r"(?i)^\d{1,2}:\d{2}(?::\d{2})?\b|^subscribe\b|\s-\stopic\.?$|^view full playlist\b|^(?:shorts|channel)$|^go to channel\b")


def main_text(receipt: Receipt | None) -> str:
    """The page's own text: element labels and row text outside the navigation section and the window list."""
    if receipt is None:
        return ""
    data = receipt.data if isinstance(receipt.data, dict) else {}
    keep = {k: v for k, v in data.items() if k not in ("navigation", "windows", "surface", "breadcrumb", "budget",
                                                         "omitted", "continuation")}
    lines: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key in ("label", "name", "text", "value"):
                v = node.get(key)
                if isinstance(v, str) and v.strip() and not BROWSER_CHROME.search(v):
                    lines.append(v.strip())
            for k, v in node.items():
                if k not in ("label", "name", "text", "value"):
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, str) and len(node) > 2 and "\n" in node:
            lines.extend(x.strip() for x in node.splitlines() if x.strip())

    walk(keep)
    return "\n".join(dict.fromkeys(lines))


NUMBER_ASK = re.compile(r"(?i)\b(?:how (?:much|many|far|long|old|tall|big|hot|cold|warm)|price|cost|costs|worth|convert|"
                        r"rate|temperature|degrees|percent|%|stock|trading|score|population|exchange|"
                        r"\d+\s*(?:[a-z]{3}|dollars?|euros?|pounds?|yen)\b|in (?:dollars|euros|pounds|yen))")
TIME_ASK = re.compile(r"(?i)\b(?:what time|when (?:is|does|do|did|will)|sunrise|sunset|what year|what date)\b")
GENERIC_VALUE = frozenset({"text", "link", "button", "page", "search", "results", "result", "image", "video", "menu",
                           "home", "none", "unknown", "n/a"})


# the label a fact page (an infobox, a data table) gives the value a question asks for
ASK_FIELD = ((re.compile(r"(?i)\bhow (?:tall|high)\b|\bheight\b|\belevation\b"), "Elevation"),
             (re.compile(r"(?i)\bhow deep\b|\bdepth\b"), "depth"),
             (re.compile(r"(?i)\bhow long\b|\blength\b"), "Length"),
             (re.compile(r"(?i)\bhow (?:big|large)\b|\barea\b"), "Area"),
             (re.compile(r"(?i)\bhow many people\b|\bpopulation\b"), "Population"),
             (re.compile(r"(?i)\bhow old\b|\bwhen was \S+ born\b"), "Born"),
             (re.compile(r"(?i)\bhow far\b|\bdistance\b"), "distance"))


def field_word(request: str) -> str:
    return next((word for pat, word in ASK_FIELD if pat.search(request or "")), "")


# the macOS app a file of this kind opens in by default (its window names the file)
MAC_VIEWERS = ((r"(?i)\.(?:aiff?|wav|mp3|m4a|aac|mov|mp4|m4v)$", "QuickTime Player"),
               (r"(?i)\.(?:pdf|png|jpe?g|gif|heic|tiff?)$", "Preview"))


# v8: a count the page spells out ("three hearts") is a number too
NUMBER_WORD = re.compile(r"(?i)\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
                         r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|"
                         r"ninety|hundred|thousand|million|billion|dozen)\b")
DEFINE_ASK = re.compile(r"(?i)\b(?:meaning|define|definitions?)\b|\bmeans?\s*[?.!]*\s*$|\bdoes\b.*\bmean\b")
USAGE_NOTE = re.compile(r"(?i)^(?:it\s+|this\s+)?(?:suggests|implies|stresses|emphasizes|applies to|may apply|is applied|"
                        r"connotes|carries the idea)\b")
HEADING_WORDS = frozenset("definition definitions meaning meanings define defined synonyms synonym usage examples "
                          "and of the a an in english dictionary merriam webster cambridge oxford collins thesaurus "
                          "vocabulary com word pronunciation".split())


JOINER = re.compile(r"\s*([:\u2013\u2014])\s*")


def flat(text: str) -> str:
    """Text as compared verbatim: casefolded, every whitespace run (a line wrap too) one space, and a ':' or dash
    joined to the next word without a space ("companionship:SOCIABLE") the same as with one."""
    return " ".join(JOINER.sub(r"\1 ", text or "").casefold().split())


def folded(text: str) -> str:
    """``flat`` with the accents dropped ("bibliothèque" ~ OCR's "bibliothéque" ~ "bibliotheque")."""
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", flat(text)) if not unicodedata.combining(c))


def page_span(value: str, body: str) -> str:
    """``value`` as the page text spells it (its own words and joiners, a line wrap read as one space): the answer
    the finish rule finds verbatim in what was read. ``value`` unchanged when the page has no such span."""
    toks = re.findall(r"[^\s:\u2013\u2014]+|[:\u2013\u2014]", value or "")
    if not toks:
        return value
    m = re.search(r"\s*".join(re.escape(t) for t in toks), body or "", re.I)
    return " ".join(m.group(0).split()) if m else value


def answer_problem(request: str, value: str, body: str, title: str) -> str:
    """Why ``value`` is not an answer to ``request`` read from the page body ("" when it is one): it must be in the
    page's own text (not only its title), not a generic word, and of the value type the request asks for. v8: the
    value and the text are compared with line wraps and runs of spaces collapsed (an OCR line break inside a quoted
    definition is not a different text)."""
    v = (value or "").strip()
    if not v:
        return "no answer in the page text"
    if v.casefold() in GENERIC_VALUE:
        return f"{v!r} is not an answer"
    low, fv, ft = flat(body), flat(v), flat(title)
    if fv not in low:
        return "the answer is not in the page text"
    if ft and (fv in ft or ft in fv) and low.count(fv) <= 1 and len(v) > 20:
        return "the answer is only the page's title"
    page = flat(BROWSER_SUFFIX.sub("", clean_title(title or "")).strip(" ."))
    if page and (fv.strip(" .") == page or (len(v) > 20 and fv.strip(" .") in page)):
        # v6: the tab's own title, however often the page repeats it ("WORD Definition & Meaning - Site")
        return "the answer is only the page's title"
    if DEFINE_ASK.search(request):
        # v6: a dictionary page's heading ("EPHEMERAL Definition & Meaning - Merriam-Webster") names the word, not
        # its meaning: a definition says something beyond the word, "definition"/"meaning" and the site's name
        said = set(re.findall(r"[a-z']+", request.casefold()))
        rest = [w for w in re.findall(r"[a-z']+", v.casefold()) if w not in said and w not in HEADING_WORDS]
        if len(rest) < 2:
            return f"{v!r} is a heading, not the meaning"
        if USAGE_NOTE.match(v.strip()):
            # v6: a dictionary's synonym discussion ("... suggests a quick vanishing") compares words; it is not the
            # word's own definition
            return f"{v[:60]!r} is a usage note, not the meaning"
    if NUMBER_ASK.search(request) and not re.search(r"\d", v) and not NUMBER_WORD.search(v):
        return f"the question asks for a number and {v!r} has none"
    if TIME_ASK.search(request) and not re.search(r"\d|\b(?:noon|midnight|today|tomorrow|yesterday)\b", v, re.I):
        return f"the question asks for a time or date and {v!r} has none"
    other = counts_other_noun(request, v, body)
    if other:
        return f"{v!r} counts {other}, not what was asked"
    return ""


COUNT_NOUN_ASK = re.compile(r"(?i)\bhow many ((?:[a-z]+ ){0,3}[a-z]+)|\b([a-z]+) (?:count|total)\b|\bnumber of ([a-z]+)")
IRREGULAR_PLURALS = frozenset(("people", "children", "men", "women", "feet", "teeth", "mice", "geese", "sheep", "fish",
                               "deer", "staff", "police", "cattle"))
# the counts a page shows next to each other (a repository's stars, forks and watchers; a channel's views and
# subscribers): a number labelled by one of these is not a count of another. Any other word after a number is
# unknown and never a mismatch ("14 million residents" for "how many people")
PAGE_METRICS = frozenset(("repositories", "repos", "forks", "followers", "following", "watchers", "watching", "issues",
                          "commits", "contributors", "stars", "stargazers", "views", "likes", "comments", "subscribers",
                          "videos", "posts", "reviews", "ratings", "downloads", "releases", "branches", "tags",
                          "packages", "projects", "tweets", "shares", "retweets", "votes", "answers", "questions"))
METRIC_SYNONYMS = ({"stars", "stargazers"}, {"repositories", "repos"}, {"watchers", "watching"},
                   {"shares", "retweets"})


def asked_count_noun(request: str) -> str:
    """The noun a count question asks about: the first plural after "how many" ("how many github stars" -> stars, "how
    many people live in tokyo" -> people), else the word before "count"/"total" or after "number of"; "" when none."""
    m = COUNT_NOUN_ASK.search(request or "")
    if not m:
        return ""
    if m.group(1):
        words = m.group(1).casefold().split()
        plural = next((w for w in words if w in IRREGULAR_PLURALS or (len(w) > 3 and w.endswith("s")
                                                                        and not w.endswith("ss"))), "")
        return plural or words[0]
    return (m.group(2) or m.group(3) or "").casefold()


def counts_other_noun(request: str, value: str, body: str) -> str:
    """v8: a count question's answer must not be a number that counts another of the page's metrics ("Vue has 124
    repositories" for "how many github stars"): the word right after every bare occurrence of the value, when it is a
    known page metric other than the asked noun (or its synonym). "" otherwise: no asked noun, a value with words of
    its own, an unknown or synonymous word ("14 million residents"), or any occurrence that fits."""
    asked = asked_count_noun(request)
    v = (value or "").strip()
    if not asked or not re.fullmatch(r"[\d.,]+\s?[kKmMbB]?", v):
        return ""
    stem = asked[:4]
    same = next((g for g in METRIC_SYNONYMS if asked in g or asked + "s" in g), {asked, asked + "s"})
    others = []
    for hit in re.finditer(r"(?<![\w.,])" + re.escape(v) + r"(?![\w.,])((?:[ \t]+[A-Za-z]+){0,3})", body or ""):
        words = [w.casefold() for w in hit.group(1).split()]
        if any(w.startswith(stem) or w in same for w in words):
            return ""
        nxt = words[0] if words else ""
        if nxt not in PAGE_METRICS or nxt in same:
            return ""
        others.append(nxt)
    return others[0] if others else ""


def quote_price(text: str, symbols: list[str], title: str = "") -> str:
    """v8: a quote page's price: the first bare price followed by its change line with the percent in parentheses
    ("337.33" then "-2.65 (-0.78%)"; a ticker strip's lines read "-7.14 -0.98%"), only on the page of the instrument
    the step opened (its title or text names "(SYM)"); "" otherwise."""
    syms = [str(x) for x in symbols if re.fullmatch(r"[A-Z][A-Z.\-]{0,5}", str(x))]
    if not syms:
        return ""
    named = re.compile(r"\((?:" + "|".join(re.escape(x) for x in syms) + r")\)")
    if not named.search(title or "") and not named.search(text or ""):
        return ""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    for ln, nxt in zip(lines, lines[1:]):
        m = re.fullmatch(r"\$?(\d{1,3}(?:,\d{3})*\.\d{2,4})", ln)
        if m and re.match(r"^[+\-\u2212]\s?\d[\d.,]*\s*\(\s*[+\-\u2212]?\d[\d.,]*\s?%\s*\)", nxt):
            return m.group(1)
    return ""


def extract_answer(kind: str, text: str, step: Step) -> str:
    """A value for a lookup intent, copied from screen text (never computed). Empty when none is there."""
    if kind == "temperature":
        m = TEMP.search(text)
        return (m.group(1) + "°" + (m.group(2) or "")) if m else ""
    if kind == "price":
        m = MONEY.search(text)
        return m.group(0).strip() if m else ""
    if kind == "amount":
        # the converted amount: the first number on a line that names the target currency, after the "=" if any
        for line in text.splitlines():
            if "=" in line:
                tail = line.split("=", 1)[1]
                m = NUMBER.search(tail)
                if m:
                    return m.group(0)
        return ""
    return ""


NUM = r"(?<![\w.,])-?(?:[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d*|0)(?:\.\d+)?"
LENGTH_UNITS = r"km|kilometers?|kilometres?|miles?|mi|m|meters?|metres?|ft|feet|foot|cm|mm|yards?|yd"
TIME_UNITS = r"hours?|hrs?|minutes?|mins?|seconds?|days?|years?"
# (what the question asks, the words a line names that attribute with, the units of its value)
UNIT_FAMILIES: list[tuple[re.Pattern[str], re.Pattern[str], str]] = [
    (re.compile(r"(?i)\bhow (?:tall|high)\b|\b(?:height|elevation|tall)\b"),
     re.compile(r"(?i)\b(?:height|elevation|tall|high|summit)\b"), LENGTH_UNITS),
    (re.compile(r"(?i)\bhow deep\b|\b(?:depth|deep)\b"), re.compile(r"(?i)\b(?:depth|deep|deepest)\b"), LENGTH_UNITS),
    (re.compile(r"(?i)\bhow far\b|\bdistance\b"), re.compile(r"(?i)\b(?:distance|far|away|from)\b"), LENGTH_UNITS),
    (re.compile(r"(?i)\bhow long\b|\blength\b"), re.compile(r"(?i)\b(?:length|long|lasts?|takes?|duration)\b"),
     LENGTH_UNITS + "|" + TIME_UNITS),
    (re.compile(r"(?i)\bhow heavy\b|\b(?:weight|weigh|weighs|mass)\b"), re.compile(r"(?i)\b(?:weight|weighs?|mass)\b"),
     r"kg|kilograms?|g|grams?|lbs?|pounds?|oz|ounces?|tons?|tonnes?"),
    (re.compile(r"(?i)\bhow fast\b|\bspeed\b"), re.compile(r"(?i)\b(?:speed|fast|top speed|velocity)\b"), r"mph|km/h|kph|m/s|knots?"),
    (re.compile(r"(?i)\bhow old\b|\bage\b"), re.compile(r"(?i)\b(?:age|aged|old)\b"), r"years?(?: old)?"),
    (re.compile(r"(?i)\bpopulation\b|\bhow many people\b"), re.compile(r"(?i)\b(?:population|inhabitants|residents|people)\b"),
     r"people|inhabitants|residents|million|billion"),
    (re.compile(r"(?i)\bpercent|percentage|\bshare of\b"), re.compile(r"(?i)\b(?:percent|percentage|share)\b|%"), r"%|percent"),
]
MONEY_ANY = re.compile(r"(?i)(?:US)?[$€£¥]\s?\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s?(?:USD|EUR|GBP|JPY|CHF|CAD|AUD|USDT|"
                       r"dollars?|euros?|pounds?|yen|francs?)\b")
PRICE_ASK = re.compile(r"(?i)\b(?:price|cost|costs|how much is|trading at|worth|value of)\b")
TEMP_ASK = re.compile(r"(?i)\b(?:temperature|degrees|how (?:hot|cold|warm)|weather|boiling point|freezing point|melting point)\b")
ASK_WORDS = {"how", "far", "tall", "high", "deep", "long", "heavy", "fast", "old", "many", "much", "distance", "height",
             "length", "elevation", "depth", "population", "weight", "weigh", "speed", "age", "price", "cost", "temperature",
             "degrees", "meters", "metres", "feet", "miles", "kilometers", "fahrenheit", "celsius", "point", "percent", "go",
             "does", "right", "now", "today", "current"}


UNRESOLVABLE = re.compile("\\.\\.\\.|\u2026|[\U00010000-\U0010FFFF]")
# a request to start something playing (not just to find it): the player's state is checked
PLAY_ASK = re.compile(r"(?i)^\s*(?:(?:please|can you|could you|would you)\s+)?(?:play|put on|start playing|stream|listen to|watch|blast|throw on)\b|\b(?:and|then)\s+(?:play|watch|listen to|put on)\b"
                      r"|\bget\b.{1,60}\bgoing\b|\b(?:hear|listen to|start playing)\b"
                      # v8: "start a rain sounds video", "stick on some jazz", "i want to watch a video about ..."
                      r"|^\s*(?:start|begin|stick on|throw on|pop on|queue up)\b.{0,60}\b(?:videos?|songs?|music|tracks?|playlist|sounds?|mix|album)\b"
                      r"|\bi(?: want|'d like| would like) to watch\b")


SITE_ASK = re.compile(r"(?i)^(?:go to|open|visit|take me to|navigate to|pull up|bring up|load|show me)\b.*\b(?:website|web site|site|homepage|home page)$")
SITE_PLAN_STEPS = ("open", "search", "go_to", "read", "click", "type")


def site_by_search(request: str, steps: list[Any]) -> list[Any]:
    """A request that names a site opens that site. A website asked by its name whose address isn't known ("go to the
    python documentation website") compiles to a search: the site is then the search's first result, opened, and
    never the results page itself. A plan with no web open at all for a request that names a known site (a model's
    in-app search, a browser and a typed query) becomes the site's own page or search."""
    from .steps import named_site, site_intent

    if len(steps) == 1 and steps[0].type == "open" and steps[0].args.get("intent") == "search" \
            and SITE_ASK.search(request.strip().rstrip(".!")) and not steps[0].args.get("site_host"):
        return [steps[0], Step("click", {"target": "first result", "first_result": True}, steps[0].source)]
    site = named_site(request)
    if site is None or not site.domain or any(s.type == "open" and "intent" in s.args for s in steps):
        return steps
    browsers = ("Safari", "Microsoft Edge", "Google Chrome", "Firefox")
    if not steps or any(s.type not in SITE_PLAN_STEPS for s in steps) \
            or any(s.type == "open" and s.args.get("app") not in browsers for s in steps) \
            or not any(s.type in ("search", "go_to", "type") for s in steps):
        return steps
    out = site_intent(site).steps()
    if any(s.type == "read" for s in steps) or _is_question(request):
        out.append(Step("read", {"question": "question", "intent": "search"}, "site"))
    return out


def step_failed(receipt: Receipt | None, code: str) -> bool:
    """An act whose step failed with ``code`` (the call itself is ok: a stale ref, a refused input)."""
    text = (getattr(receipt, "text", "") or "").replace(" ", "")
    return receipt is not None and '"status":"failed"' in text and f'"code":"{code}"' in text


def input_refused(receipt: Receipt | None) -> bool:
    """An act the server accepted but whose typing step it refused (the window had lost the foreground): the call
    is ok, its step failed, and nothing was typed."""
    text = getattr(receipt, "text", "") or ""
    return receipt is not None and '"status":"failed"' in text.replace(" ", "") and "foreground focus" in text


MAXIMUM = re.compile(r"(?i)\b(?:max\.?|maximum|greatest|deepest|highest|summit|peak|top)\b")
READ_FILLER = {"word", "words", "mean", "means", "meaning", "define", "definition", "what's", "whats", "tell", "look",
               "find", "out", "please", "know", "like", "outside", "exactly", "approximately", "about"}


def table_text(rows: list[Any]) -> list[str]:
    """A table's rows as lines of their cells. An infobox read one cell per row puts a label ("Max. depth") and its
    value ("1,642 m") on rows of their own: a short label row is joined with the value row after it."""
    def cell(c: Any) -> str:
        if isinstance(c, dict) and "value" in c:  # a typed cell: {"value": 46, "unit": "m"} reads "46 m"
            return f"{c['value']} {c.get('unit') or ''}".strip()
        return str(c)

    cells = [" ".join(cell(c) for c in row if c not in (None, "")).strip() for row in rows if isinstance(row, list)]
    cells = [c for c in cells if c]
    out: list[str] = []
    for i, c in enumerate(cells):
        nxt = cells[i + 1] if i + 1 < len(cells) else ""
        if len(c) <= 40 and not re.search(r"\d", c) and nxt and re.search(r"\d", nxt):
            out.append(f"{c} {nxt}")
        else:
            out.append(c)
    return out


def ask_pattern(request: str) -> tuple[re.Pattern[str] | None, re.Pattern[str] | None]:
    """(value pattern, attribute pattern) the question asks for: a price, a temperature, or a number with a unit of
    the asked family (a depth is a length, never a percent or a weight); the attribute pattern finds the lines that
    name what is asked ("Max. depth", "Elevation"). (None, None) when it asks no typed value."""
    if PRICE_ASK.search(request):
        return MONEY_ANY, PRICE_ASK
    if TEMP_ASK.search(request):
        return TEMP, TEMP_ASK
    for ask, attr, units in UNIT_FAMILIES:
        if ask.search(request) and units.startswith("people"):
            # a head count is a bare number as often as not ("Population 394,324"): a grouped number, or one with a
            # unit or "million"
            big = r"(?<![\w.,])[1-9]\d{0,2}(?:,\d{3})+(?![\d,])"
            return re.compile(rf"(?i){big}(?:\s?(?:{units}))?|{NUM}\s?(?:{units})(?![\w/²])"), attr
        if ask.search(request):
            # feet and inches are one value: "151 ft 1 in", "5 feet 7 inches"
            inches = r"(?:\s\d{1,2}\s?(?:in|inches|inch)\b\.?)?" if units is LENGTH_UNITS else ""
            return re.compile(rf"(?i){NUM}\s?(?:{units})(?![\w/²]){inches}"), attr
    return None, None


def extract_typed(request: str, text: str) -> str:
    """A value of the type the question asks for, copied from the text (never computed): a price, a temperature or
    a number with a unit of the asked family, only on a line that names the asked attribute ("Max. depth 1,642 m"),
    the ones that also name the subject first. A number on any other line is not the answer: the model reads those.
    A temperature may stand on its own line (a weather card). "" when none."""
    pat, attr = ask_pattern(request)
    if pat is None or attr is None:
        return ""
    words = [w for w in query_words(request) if len(w) > 2 and w not in ASK_WORDS]
    lines = [ln for ln in text.splitlines() if ln.strip()]
    named = [ln for ln in lines if attr.search(ln)]
    # "how deep/tall" asks the greatest: a "Max." or "highest" line before an average one; a short line (a table row,
    # "Max. depth 1,642 m") before prose; then the subject's lines
    near = sorted(named, key=lambda ln: (not MAXIMUM.search(ln), len(ln) > 60, not any(w in ln.casefold() for w in words)))
    if pat is MONEY_ANY:
        near += [ln for ln in lines if any(w in ln.casefold() for w in words)]  # a currency sign names a price itself
    if pat is TEMP:
        # a weather card shows its temperature on a line of its own; any other temperature is on a line that names
        # what it is the temperature of ("Venus ... surface temperature of 464 °C"), never a stray "25°" elsewhere
        weather = re.search(r"(?i)\b(?:weather|outside|forecast|right now|today|tonight|tomorrow|this (?:morning|afternoon|evening))\b", request)
        unit = "F" if re.search(r"(?i)fahrenheit|°\s?f\b", request) else "C" if re.search(r"(?i)celsius|centigrade|°\s?c\b", request) else ""
        near += lines if weather or unit else [ln for ln in lines if any(w in ln.casefold() for w in words)]
        if unit:  # the scale asked for: "in fahrenheit" is never the page's °C line
            for ln in near:
                for m in TEMP.finditer(ln):
                    if (m.group(2) or "").upper() == unit:
                        return m.group(0).strip()  # verbatim: the answer is checked against the page text
            return ""
    for ln in near:
        for m in pat.finditer(ln):
            # in prose the attribute names this value only right before it ("a maximum depth of 1,642 m"), not
            # anywhere on the line ("the deepest lake ... clear down to 42 metres")
            if len(ln) > 60 and not attr.search(ln[max(0, m.start() - 40):m.start()]):
                continue
            return m.group(0).strip()  # verbatim: the answer is checked against the page text
    return ""


URLISH = re.compile(r"(?i)(?!https?://)[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:[/?#]\S*)?")
# the browser's own page for an address that did not load (Edge, Chrome, Safari, Firefox): never the asked site
ERROR_PAGE = re.compile(r"(?i)\b(?:network error|can.t reach this page|this site can.t be reached|server not found|"
                        r"hmm,? we can.t reach|safari can.t (?:open|find) the (?:page|server)|problem loading page|"
                        r"err_(?:name_not_resolved|connection_[a-z_]+|address_unreachable|internet_disconnected|timed_out)|"
                        r"dns_probe_[a-z_]+|inet_e_resource_not_found)\b")


ERROR_PAGE_WORDS = 60  # a page with more words than this is a page about the error, not the browser's error page


def error_page(title: str, receipt: Any) -> str:
    """The browser's error text when the front page is its own error page for an address that did not load ("" = it
    is not): the window title and the breadcrumb (Edge: "louvmuseum.com - Network error"), and the page's words only
    when the page is near-empty. An article or a search result page that mentions "server not found" or
    ERR_NAME_NOT_RESOLVED is a real page."""
    data = getattr(receipt, "data", None)
    crumbs = " ".join(str(x) for x in (data.get("breadcrumb") or [])) if isinstance(data, dict) else ""
    m = ERROR_PAGE.search(f"{title} \n {crumbs}")
    if not m:
        words = page_words(receipt)
        if len(words.split()) <= ERROR_PAGE_WORDS:
            m = ERROR_PAGE.search(words)
    return m.group(0) if m else ""


def landing_error(intent: Any, title: str, receipt: Any) -> str:
    """``error_page`` for a landing: a search, wiki or news page can be about a browser error, so only an intent that
    opens an address (a site, a place, a video) can land on one."""
    return "" if intent in ("search", "wiki", "news") else error_page(title, receipt)


PLACEHOLDER_TITLE = re.compile(r"(?i)^(?:new tab|start page|untitled|favorites|loading)\b")
ADDRESS_LABEL = re.compile(r"(?i)^(?:address and search bar|address bar|search or enter (?:an )?address|"
                           r"smart search field|search or enter website name)$")


def address_value(receipt: Any) -> str:
    """The URL a browser's address field holds in a receipt ("" when none): a listed control's value, or an act's
    state change of that field."""
    if receipt is None:
        return ""
    for e in elements_of(receipt):
        if not ADDRESS_LABEL.match(elem_label(e).strip()):
            continue
        after = ((e.get("changes") or {}).get("value") or {}).get("after") if isinstance(e.get("changes"), dict) else None
        value = after if isinstance(after, str) else e.get("value")
        if isinstance(value, str) and "." in value and " " not in value.strip():
            return value.strip()
    return ""


class VoiceSession(SkillsSession):
    """One request: compile, execute step by step, finish through the skills finish rule; else the E2B planner."""

    def __init__(self, *args: Any, settings: VoiceSettings | None = None, memory: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.settings = settings or VoiceSettings()
        self.memory = memory
        self.reports: list[StepReport] = []
        self.plan_steps: list[Step] = []
        self.consent_looked = False
        self.step_memories: list[tuple] = []  # model picks, stored only once the request's postcondition holds
        self.ask: str = ""  # a question for the user when no candidate fits
        self.current_app: str = ""
        self.used_aliases: dict[str, list[str]] = {}
        self.model_calls = 0
        self.request = ""
        self.compiled_path = ""
        self.answer: str = ""
        self.browsing = False  # a web step ran: refreshes go to the browser window
        if self.memory is None and self.settings.learn:
            import os
            from pathlib import Path

            from .memory import RecipeStore

            home = Path(os.environ.get("GROUNDER_VOICE_HOME", Path.home() / ".grounder-voice"))
            self.memory = RecipeStore(home / "recipes.jsonl")
        self.recipe_id = ""
        self.plan_source = ""  # rules | e4b | rules-fallback | memory
        self.replans = 0
        self.nav_landed = ""  # a web navigation step landed on a page whose title shows the query's words
        self.nav_settled = True  # the last navigate settled on a new page (False: still the old page)
        self.verified_surface = ""  # v6 safety: the surface this request opened or acted on by a ref (keyless keys go there)
        self.refused_landing = False  # v6: a landing was refused (a verified click can still land on the wrong page)
        self.title_lag = False  # v6: the followed page's title named only its site (a video page that fills it in later)
        self.change_done: list[str] = []  # verified timer/alarm/calendar_event/new_tab/bookmark steps
        self.failed_steps: list[dict[str, Any]] = []  # steps that did not settle in this request (re-plans never repeat one)
        self.unverified: list[str] = []  # what soft steps found: the request ends done-unverified with it
        self.ref_labels: dict[str, str] = {}  # ref -> label, from every receipt (the file-safety guard's lookup)
        self.size_task: Any = None  # the running file step's size check (safety.size_script), awaited before its first file act

    # ------------------------------------------------------------------ model calls (choose only)

    MAX_STEPS = 6  # steps executed per request, re-plans included
    MAX_REPLANS = 2

    SPLIT_SLOT, REPLAN_SLOT, OTHER_SLOT = 0, 1, 2

    def _chat(self, msgs: list[dict[str, str]], slot: int, **kw: Any) -> Any:
        if self.settings.slots >= 3:
            kw["slot"] = slot
        return self.provider.chat(msgs, [], thinking=False, **kw)

    def _ask_json(self, system: str, user: str, schema: dict[str, Any]) -> Any:
        turn = self._chat([{"role": "system", "content": system}, {"role": "user", "content": user}], self.OTHER_SLOT,
                          response_format=response_format(schema))
        self.model_calls += 1
        assert self.result is not None
        self.result.turns += 1
        u = turn.usage
        self.result.prompt_tokens += u.prompt_tokens
        self.result.generated_tokens += u.generated_tokens
        self.result.prefill_ms += u.prefill_ms
        self.result.decode_ms += u.decode_ms
        self.trace.write("voice_model", system=system[:400], user=user[:3000], content=turn.content,
                         prefill_ms=u.prefill_ms, decode_ms=u.decode_ms, prompt_tokens=u.prompt_tokens,
                         cached_tokens=getattr(u, "cached_tokens", 0), generated_tokens=u.generated_tokens)
        return json.loads(turn.content)

    def _ask_grammar(self, msgs: list[dict[str, str]], grammar: str, slot: int = 0, parse: Any = None) -> Any:
        turn = self._chat(msgs, slot, grammar=grammar)
        self.model_calls += 1
        assert self.result is not None
        self.result.turns += 1
        u = turn.usage
        self.result.prompt_tokens += u.prompt_tokens
        self.result.generated_tokens += u.generated_tokens
        self.result.prefill_ms += u.prefill_ms
        self.result.decode_ms += u.decode_ms
        self.trace.write("voice_model", system="split (grammar)", user=msgs[-1]["content"][:3000], content=turn.content,
                         prefill_ms=u.prefill_ms, decode_ms=u.decode_ms, prompt_tokens=u.prompt_tokens,
                         cached_tokens=getattr(u, "cached_tokens", 0), generated_tokens=u.generated_tokens)
        return (parse or json.loads)(turn.content)

    async def grammar_split(self, request: str) -> tuple[list[Step], str]:
        """One constrained call (split.py): (steps, "") or ([], why) when the model abstains, its output is invalid or
        the split can't be acted on as given. An empty result is an ask, never a guess."""
        from . import split

        platform = "windows" if self.platform_key() == "windows" else "macos"
        try:
            if self.settings.split_format == "kv":  # v6: one line per step, about half the tokens
                data = await asyncio.to_thread(self._ask_grammar, split.messages_kv(request, platform), split.GRAMMAR_KV,
                                               0, split.parse_kv)
            else:
                data = await asyncio.to_thread(self._ask_grammar, split.messages(request, platform), split.GRAMMAR)
        except (ProviderError, ValueError, json.JSONDecodeError) as exc:
            self.trace.write("voice_split_error", error=str(exc))
            return [], f"the splitter failed: {exc}"
        bad = split.validate(data)
        if bad:
            self.trace.write("voice_split_invalid", reason=bad, output=data)
            return [], f"the splitter's output was invalid: {bad}"
        if not data["steps"]:
            self.trace.write("voice_split_abstain")
            return [], "abstain"
        try:
            steps = split.to_steps(data["steps"], request, platform, self.settings.strict)
        except split.SplitRefused as exc:
            self.trace.write("voice_split_refused", reason=str(exc), output=data)
            return [], str(exc)
        self.trace.write("voice_split", slots=data["steps"], steps=[x.record() for x in steps])
        return steps, ""

    async def ask_user(self, result: SessionResult, question: str, why: str) -> SessionResult:
        """Finish with a question for the user (blocked), never a guess and never an autonomous planner."""
        self.compiled_path = self.compiled_path or "ask"
        if not self.reports or self.reports[-1].path != "ask":
            self.reports.append(StepReport({"type": "ask", "args": {"reason": why[:200]}}, path="ask"))
        self.ask = question
        self.trace.write("voice_ask", question=question, why=why)
        result.handback = question
        await self._send_done({"blocked": question}, result)
        result.outcome = "done"
        return result

    def visible_labels(self, limit: int = 30) -> list[str]:
        """Up to ``limit`` distinct short labels of the front window (the recovery prompt's candidates)."""
        out: list[str] = []
        for e in elements_of(self._last_receipt) if self._last_receipt is not None else []:
            lab = " ".join(elem_label(e).split())
            if lab and len(lab) <= 80 and lab not in out:
                out.append(lab)
            if len(out) >= limit:
                break
        return out

    async def replan(self, done: list[tuple[Step, StepReport]], failed: Step, rep: StepReport) -> tuple[list[Step], str]:
        """The local recovery loop: E4B plans the remaining steps from here, under the same grammar. ([], "abstain")
        means ask the user; ([], why) means the re-plan was unusable."""
        from . import split

        await self.snap()
        platform = "windows" if self.platform_key() == "windows" else "macos"
        done_view = [(split.slot_of(st), f"ok; {r.evidence[:100]}") for st, r in done]
        msgs = split.recovery_messages(platform, self.request, done_view, split.slot_of(failed), (rep.error or "unverified")[:200],
                                       self.front_title()[:120], self.visible_labels())
        try:
            data = await asyncio.to_thread(self._ask_grammar, msgs, split.GRAMMAR, self.REPLAN_SLOT)
        except (ProviderError, ValueError, json.JSONDecodeError) as exc:
            self.trace.write("voice_replan_error", error=str(exc))
            return [], f"the re-plan failed: {exc}"
        bad = split.validate(data)
        if bad:
            self.trace.write("voice_replan_invalid", reason=bad, output=data)
            return [], f"invalid re-plan: {bad}"
        if not data["steps"]:
            self.trace.write("voice_replan_abstain", failed=failed.record())
            return [], "abstain"
        try:
            steps = split.to_steps(data["steps"], self.request, platform, self.settings.strict)
        except split.SplitRefused as exc:
            self.trace.write("voice_replan_refused", reason=str(exc), output=data)
            return [], str(exc)
        done_records = [st.record()["args"] | {"type": st.type} for st, _ in done]
        steps = [st for st in steps if st.args | {"type": st.type} not in done_records]  # never redo a done step
        self.failed_steps.append(failed.record())
        tried = [(f["type"], f["args"]) for f in self.failed_steps]
        again = next((st for st in steps if (st.type, st.args) in tried), None)
        if again is not None:
            # a step that already failed here fails the same way on the same screen: stop instead of looping
            self.trace.write("voice_replan_same", step=again.record())
            return [], "the re-plan repeats a step that already failed"
        unsafe = next((why for st in steps if (why := unsafe_recovery(st, self.request))), "")
        if unsafe:
            self.trace.write("voice_replan_unsafe", reason=unsafe, steps=[x.record() for x in steps])
            return [], unsafe
        self.trace.write("voice_replan", n=self.replans, failed=failed.record(), slots=data["steps"],
                         steps=[x.record() for x in steps])
        return steps, ""

    def recovery_question(self, step: Step, rep: StepReport) -> str:
        return (f"I couldn't finish \"{self.request}\": {step.label()} didn't work ({(rep.error or 'unverified')[:120]}). "
                "What should I do instead?")

    # navigation intents: showing the page is the request (the question intents are finished by their answer)
    NAV_INTENTS = ("site", "search", "wiki", "news", "place", "directions", "video", "music", "chart")
    PLAY_INTENTS = ("video", "music")

    def _unmet(self, intents: list[Any], facts: Any) -> list[str]:  # type: ignore[override]
        if self.change_done:
            # a clock/calendar/browser step read its own result back (a running timer's Pause button, the saved
            # alarm row, the event's "Starts on" text, the new tab): that verified step is the requested change.
            # The finish only runs after every planned step verified
            self.trace.write("step_change_as_change", evidence=self.change_done)
            return []
        if not intents and self.nav_landed and not _is_question(self.request):
            # a navigation request has no goal-derived change: the verified landing on a page that shows the
            # query's words is that change
            self.trace.write("nav_landed_as_change", evidence=self.nav_landed)
            return []
        unmet = super()._unmet(intents, facts)
        if unmet and self.verified_plan():
            # v6: the goal-derived check could not name the change, or names it in other words than the steps' own
            # readbacks ("the bbc website", "draft two" for draft two.txt): every planned step verified its own
            # postcondition by a readback, no landing was refused, the request asks no question, and a play request
            # saw its player playing. That verified plan is the change
            self.trace.write("verified_plan_as_change", unmet=[u[:120] for u in unmet],
                             steps=[r.step.get("type") for r in self.reports])
            return []
        return unmet

    # v6: steps that write text content: their own readback (the file or note exists) doesn't show the content is
    # what was asked, so the goal check stays the judge (a TextEdit file claimed but failed at 83c232fa)
    CONTENT_STEPS = ("new_text_file", "append", "type", "add_note", "sticky", "add_reminder", "calendar_event")

    def verified_plan(self) -> bool:
        steps = [r for r in self.reports if r.step.get("type") not in ("stop", "planner")]
        if any(r.step.get("type") in self.CONTENT_STEPS for r in steps):
            return False
        return bool(steps) and all(r.ok and r.verified and not r.soft for r in steps) \
            and not getattr(self, "refused_landing", False) and not self.unverified and not self.answer \
            and not _is_question(self.request) and (not PLAY_ASK.search(self.request) or bool(self.nav_landed))

    def split_question(self, why: str) -> str:
        return (f"I don't know how to do \"{self.request}\" with the steps I have. Could you say it as one action at a "
                "time, or tell me the app to use?")

    async def model_split(self, request: str) -> list[Step] | None:
        """One E2B call: the request as an array of typed steps (only when the grammar fails)."""
        schema = {"type": "object", "properties": {"steps": {"type": "array", "maxItems": 6, "items": {
            "type": "object", "properties": {
                "type": {"type": "string", "enum": [t for t in STEP_TYPES if t not in ("compute",)]},
                "target": {"type": "string"}, "text": {"type": "string"}}, "required": ["type", "target", "text"],
            "additionalProperties": False}}}, "required": ["steps"], "additionalProperties": False}
        system = ("Split a spoken computer request into small steps. Types: open (target=app name), go_to (target=a "
                  "section, tab, folder, note or list named in the request), search (text=query), click (target=label), "
                  "type (text=exact words from the request, target=field or empty), toggle (target=setting, text=on/off), "
                  "select (target=control, text=option), set_value (target=control, text=number), read (text=the "
                  "question), key (text=chord), save, confirm. Use only words from the request; never invent text. "
                  'Reply JSON {"steps":[{"type":..,"target":..,"text":..}]}.')
        try:
            data = await asyncio.to_thread(self._ask_json, system, f"Request: {request}", schema)
        except (ProviderError, ValueError, json.JSONDecodeError) as exc:
            self.trace.write("voice_split_error", error=str(exc))
            return None
        out: list[Step] = []
        words = norm_label(request)
        for item in data.get("steps") or []:
            kind, target, text = item.get("type"), str(item.get("target") or ""), str(item.get("text") or "")
            if text and kind in ("type", "search") and norm_label(text) not in words:
                self.trace.write("voice_split_invented", step=item)
                return None  # typed text must be the request's own words
            args: dict[str, Any] = {
                "open": {"app": target}, "go_to": {"place": target}, "search": {"query": text or target},
                "click": {"target": target}, "type": {"text": text, "field": target or None},
                "toggle": {"setting": target, "on": text.casefold() not in ("off", "false", "disable")},
                "select": {"control": target, "option": text}, "set_value": {"control": target, "value": _num(text)},
                "read": {"question": text or request}, "key": {"keys": text or target}, "save": {}, "confirm": {},
            }.get(kind, {"target": target, "text": text})
            out.append(Step(kind, args, source="split"))
        return out or None

    async def model_pick(self, step: Step, want: str, candidates: list[dict[str, Any]]) -> str | None:
        """The model picks one candidate label for a step (or none). Constrained by an enum of the labels."""
        labels: list[str] = []
        for e in candidates:
            lab = elem_label(e).strip()
            if lab and lab not in labels and len(lab) < 120:
                labels.append(lab)
            if len(labels) >= PICK_CANDIDATES:
                break
        if not labels:
            return None
        schema = {"type": "object", "properties": {"pick": {"type": "string", "enum": labels + ["none"]}},
                  "required": ["pick"], "additionalProperties": False}
        listing = "\n".join(f"- {lab}" for lab in labels)
        user = (f"Request: {self.request}\nStep: {step.type} {want!r}\nControls on screen:\n{listing}\n"
                'Which control is the same thing the step names? A broader section that might contain it is not it. '
                'Reply {"pick": "<label>"}, or {"pick": "none"} if no control here is that thing.')
        try:
            data = await asyncio.to_thread(self._ask_json, "You match a step of a request to one on-screen control.", user, schema)
        except (ProviderError, ValueError, json.JSONDecodeError) as exc:
            self.trace.write("voice_pick_error", error=str(exc))
            return None
        pick = data.get("pick")
        return pick if isinstance(pick, str) and pick != "none" else None

    async def model_answer(self, question: str, text: str) -> str:
        """The answer, quoted from screen text (the finish rule refuses an answer that is not on screen)."""
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()][:120]
        schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"],
                  "additionalProperties": False}
        user = (f"Question: {question}\nScreen text:\n" + "\n".join(lines)[:6000] +
                '\nCopy the shortest exact value from the screen text that answers the question. '
                'Reply {"answer": "<value>"} or {"answer": ""} if the text does not answer it.')
        try:
            data = await asyncio.to_thread(self._ask_json, "You read answers off the screen; you never guess.", user, schema)
        except (ProviderError, ValueError, json.JSONDecodeError) as exc:
            # v8: a failed read is traced (no prompt cache sits in front of _ask_json: every call reaches the server)
            self.trace.write("voice_model_error", where="model_answer", error=f"{type(exc).__name__}: {exc}"[:300])
            return ""
        return str(data.get("answer") or "").strip()

    # ------------------------------------------------------------------ helpers

    async def skill(self, name: str, args: dict[str, Any], retries: int | None = None) -> SkillResult:
        skill = self.registry.get(name)
        assert skill is not None, name
        args = {k: v for k, v in args.items() if k in skill.properties}
        assert self.result is not None
        await self._run_skill(skill, args, self.result)
        res = self.history[-1]
        if name == "open_app" and res.ok and args.get("app"):
            self.current_app = str(args["app"])
        for _ in range((2 if retries is None else retries) if name == "open_app" else 0):
            # a launch that is still starting (no running app yet, or no window yet): give it a moment, once or twice
            if res.ok or not re.search(r"did not become observable|has no accessible window|no running app", res.error):
                break
            await self.nap(2.0)
            await self._run_skill(skill, args, self.result)
            res = self.history[-1]
        return res

    async def skill_settled(self, name: str, args: dict[str, Any], tries: int = 3) -> SkillResult:
        """A skill whose element may not be there yet (a pane still loading after a click): look again after a
        short settle, up to ``tries`` times, before anything else is tried."""
        res = await self.skill(name, args)
        for _ in range(tries - 1):
            if res.ok or not res.error.startswith("not_found"):
                break
            await self.nap(1.2)
            await self.refresh()  # a re-opened surface re-reads the tree (a pane's content can lag behind its title)
            res = await self.skill(name, args)
        return res

    @staticmethod
    def ambiguous_choices(error: str) -> list[str]:
        """The candidate descriptions an ambiguous refusal lists (``role "label" in parent``)."""
        body = error.split(":", 1)[1] if ":" in error else error
        body = body.split("; name one exactly")[0]
        body = re.sub(r"^\s*\d+ elements match '[^']*':\s*", "", body)
        return [c.strip() for c in body.split("; ") if '"' in c]

    def by_context(self, choices: list[str], hint: str, label: str) -> str | None:
        """Duplicates: the one whose group (the part of its context after the window) names the words the request
        gives; None when that does not single one out (then the model or the user decides)."""
        words = {w for w in re.findall(r"\w+", hint.casefold()) if len(w) > 2} - {w for w in re.findall(r"\w+", label.casefold())}
        if not words:
            return None
        scored = []
        for c in choices:
            ctx = c.split(" in ", 1)[1] if " in " in c else ""
            group = ctx.split(" · ", 1)[1] if " · " in ctx else ctx
            head = " ".join(group.split()[:3]).casefold()
            scored.append((sum(w in head for w in words), c))
        scored.sort(key=lambda x: -x[0])
        if scored and scored[0][0] > 0 and (len(scored) == 1 or scored[1][0] < scored[0][0]):
            return scored[0][1]
        return None

    VALUE_CONVERT = re.compile(r"(?i)^\s*(?:please\s+)?(?:can you\s+|could you\s+)?convert\s+(?:a\s+|an\s+)?[\d.,]+\s*[a-z$\u20ac\u00a3]")

    def _goal_intents(self, core: str) -> list[Any]:  # type: ignore[override]
        """The goal-derived postcondition with the spoken shapes (quit an app, open or read a named item). v8: "convert
        200 pesos into dollars" asks for a value, not a file edit."""
        got = goal_intents(core, web=self.platform_key() == "web", spoken=True)
        if self.VALUE_CONVERT.match(clean(core)):
            got = [i for i in got if i.kind != "edit"]
        return got

    async def _finish(self, args: dict[str, Any], result: SessionResult) -> str:  # type: ignore[override]
        if args.get("status") == "answered":
            # an answer about a named item must come from that item, not from whatever window is in front
            items = [i for i in self._goal_intents(goal_core(self.goal)) if i.kind == "answer_from"]
            problems = unmet(items, Facts(steps=list(self.history))) if items else []
            if problems:
                why = "; ".join(problems)
                result.done_refused += 1
                self.trace.write("finish_refused", turn=result.turns, args=args, reason=why)
                self.rejected.append(f"finish refused: {why}.")
                return "refused"
        return await super()._finish(args, result)

    SET_TYPES = ("toggle", "set_value", "select", "setting")

    def screen_readback_needed(self) -> bool:  # type: ignore[override]
        """A setting changed through the shell is verified by the system's own readback (shell.py): a screen look at
        finish shows nothing more. Any setting step that went through the GUI still needs it."""
        sets = [r for r in self.reports if r.step.get("type") in self.SET_TYPES]
        return not (sets and all(r.path == "shell" and r.verified for r in sets))

    def screenless(self, step: Step) -> bool:
        """A step that runs in the target's shell and never looks at the screen (volume, mute, dark mode, a
        screenshot): no snapshot is taken before it."""
        if self.target_shell() is None:
            return False
        if step.type == "set_value":
            return step.args.get("control") in ("volume", "sound", "output volume", "audio")
        if step.type == "toggle":
            return step.args.get("setting") == "dark mode"
        return step.type == "screenshot"

    async def facts(self, intents: Any) -> Any:  # type: ignore[override]
        f = await super().facts(intents)
        f.aliases = dict(self.used_aliases)
        return f

    CONFIRM = re.compile(r"(?i)^(?:yes|yeah|yep|yup|correct|right|that's (?:it|right|the one)|that one|sure|ok(?:ay)?)"
                         r"(?:[, ]+(?:please|that one|do it))?$")
    # "no, I meant Sound" / "I mean the Sound one": the user names the control themselves
    NAMED = re.compile(r"(?i)^(?:no[,.!]?\s*)?(?:i meant|i mean|pick|it's|it is)\s+(?:the\s+)?(.+?)(?:\s+one)?[.!]?$")

    def reply_to_ask(self, reply: str, pending: dict[str, Any]) -> str | None:
        """The label a reply to the open question chooses: a confirmation takes the one suggestion, a named choice
        takes that name (one of the suggestions, or any other label: the postcondition still has to hold)."""
        reply = reply.strip()
        labels = [str(x) for x in pending.get("labels") or []]
        if self.CONFIRM.match(reply):
            return labels[0] if len(labels) == 1 else None
        m = self.NAMED.match(reply)
        if not m:
            return None
        named = m.group(1).strip()
        return next((lab for lab in labels if same_place(lab, named)), named)

    async def answer_ask(self, result: SessionResult, pending: dict[str, Any], label: str | None = None) -> SessionResult:
        """The user confirmed the suggested control of the last question ("Did you mean 'Energy'?" -> "yes"): act on
        it, then check the ORIGINAL request's postcondition with that alias. Only when it holds is the alias learned
        (phrase -> label, in that app); otherwise nothing is stored and the run says so."""
        labels = pending.get("labels") or []
        label = label or (labels[0] if len(labels) == 1 else None)
        if not label:
            await self._send_done({"blocked": "Which one do you mean? Say its name."}, result)
            result.outcome = "done"
            return result
        phrase, app = str(pending.get("phrase") or ""), str(pending.get("app") or "")
        self.trace.write("voice_ask_confirmed", phrase=phrase, label=label, app=app, request=pending.get("request"))
        if app:
            await self.skill("open_app", {"app": app, "window": None})
        step = Step("go_to", {"place": label}, "confirm")
        rep = StepReport(step.record())
        await self.resolve_or_pick(rep, step, "click", {"target": label}, "target")
        if rep.verified and not await self.landed(label):
            rep.ok = rep.verified = False
            rep.error = f"{label!r} was selected but did not open"
        rep.path = "confirmed"
        self.reports.append(rep)
        intents = self._goal_intents(goal_core("Goal: " + str(pending.get("request") or "")))
        problems = unmet(intents, Facts(steps=list(self.history), aliases={phrase: [label]})) if rep.verified else [rep.error or "the click did not verify"]
        assert self.memory is not None
        self.memory.set_pending_ask(None)
        if problems:
            self.trace.write("voice_alias_rejected", phrase=phrase, label=label, problems=problems)
            await self._send_done({"blocked": "; ".join(problems)[:300]}, result)
        else:
            ident = self.memory.remember_alias(app, phrase, label, str(pending.get("request") or ""))
            self.trace.write("voice_alias_learned", phrase=phrase, label=label, app=app, id=ident)
            await self._send_done({"completed": True}, result)
        result.outcome = "done"
        return result

    def mark_verified(self, name: str, args: dict[str, Any], evidence: str, texts: list[str] | None = None) -> None:
        """A macro step that verified counts like a verified skill for the finish rule."""
        res = SkillResult(name, args, ok=True, verified=True, evidence=evidence)
        res.texts = list(texts or [])
        self.history.append(res)
        self.verified_any = True
        assert self.result is not None
        self.result.skills_verified += 1

    FILE_STEPS = ("zip", "move", "copy", "duplicate", "rename", "trash", "delete")

    def pin_keyless(self, actions: list[Any]) -> list[Any] | None:
        """v6 safety: a key or text with no element ref goes to whatever window the server takes as active, and on a
        VM with a chat or terminal window open that can send a message or run a command. So:
        * a batch whose earlier action names a ref is anchored (a batch never spans surfaces): its keys ride on it;
        * while browsing, text is typed only into a ref on the browser surface (never keyless);
        * any other keyless key or text is pinned to the surface this request verified (opened, or acted on by a
          ref): the browser's surface while browsing; with none, or when that window is a terminal or a chat app,
          the act is refused (None) and the step ends unverified."""
        out: list[Any] = []
        anchored = False
        for a in actions:
            if not isinstance(a, dict):
                out.append(a)
                continue
            if a.get("ref") or a.get("fields"):
                anchored = True
            op = str(a.get("op") or "")
            if op in ("key", "type") and not a.get("ref") and not anchored and a.get("surface") in (None, "", "current", "active"):
                target = (getattr(self, "browser_surface", "") if self.browsing else "") or getattr(self, "verified_surface", "")
                title = next((str(w.get("title") or "") for w in window_list(self._last_receipt)
                              if str(w.get("surface") or "") == target), "")
                why = ("text in a browser goes only into an element ref" if op == "type" and self.browsing else
                       "no verified surface to send it to" if not target else
                       "the target window is a terminal or a chat app" if UNSAFE_KEY_WINDOW.search(clean_title(title)) else "")
                if why:
                    self.trace.write("voice_keyless_refused", op=op, why=why, surface=target)
                    return None
                a = {**a, "surface": target}
            out.append(a)
        return out

    async def call(self, tool: str, args: dict[str, Any], skill: str = "") -> Receipt:  # type: ignore[override]
        """Every tiny-grounder call (the voice steps' and the skill macros'): an act that copies, cuts, pastes or
        deletes files is refused when what it acts on is a drive, a system folder or the home folder (safety.py)."""
        if tool == "act" and self.file_act(list(args.get("actions") or [])):
            acts = list(args.get("actions") or [])
            why = self.file_safety(acts)
            if why:
                self.trace.write("voice_safety_refused", why=why, actions=acts)
                self.ask = self.ask or (f"I stopped: that would act on {why.split(' is ', 1)[0]}, which {why.split(' is ', 1)[1]}. "
                                        "Which file or folder did you mean?")
                raise MacroStop("protected_target")
            if self.size_task is not None:
                big = await self.size_task  # started with the step, while it found the item: ready by now
                if big:
                    self.trace.write("voice_safety_large", why=big)
                    self.ask = self.ask or f"{big}. Should I really go ahead with all of it?"
                    raise MacroStop("too_large")
        if tool == "act":
            pinned = self.pin_keyless(list(args.get("actions") or []))
            if pinned is None:
                raise MacroStop("keyless_refused")
            args = {**args, "actions": pinned}
        receipt = await super().call(tool, args, skill)
        if tool == "act" and self.platform_key() == "windows" and self.browsing \
                and refused_after_focus(receipt, list(args.get("actions") or [])) and await self.clear_popup(receipt.surface):
            receipt = await super().call(tool, args, skill)
            self.trace.write("voice_popup_retry", ok=receipt.ok, refused=input_refused(receipt))
        if not receipt.ok and tool in ("act", "snapshot", "find") and await self.recover_window(receipt) \
                and (tool != "act" or receipt.error_code == "ambiguous_surface"):
            # once, the browser in front again: a read, or an act the server refused before running any of it (an
            # act that failed part-way is not run twice; the step's own checks see the failure)
            receipt = await super().call(tool, args, skill)
            self.trace.write("voice_window_recovery_retry", ok=receipt.ok, error_code=receipt.error_code)
        if receipt.ok:
            if receipt.surface and self.browsing and is_browser_title(clean_title(active_title(receipt))):
                self.browser_surface = receipt.surface
            if receipt.surface and (tool == "open" or (tool == "act" and any(
                    a.get("ref") for a in args.get("actions") or [] if isinstance(a, dict)))):
                # a surface this request opened, or acted on by an element ref: where keyless keys may go
                self.verified_surface = receipt.surface
            for e in elements_of(receipt):
                if e.get("ref"):
                    self.ref_labels[str(e["ref"])] = elem_label(e)
        return receipt

    async def clear_popup(self, target: str) -> bool:
        """v8, Windows: an input refused because another surface holds the foreground. When the front surface is a
        small popup (a browser's flyout: "Translate page from Russian?"), its dismiss button is clicked by ref and
        ``target`` opened again; True then (the caller retries once). Once per request; never a keyless key."""
        if getattr(self, "_popup_cleared", 0) >= 1 or not target:
            return False
        self._popup_cleared = getattr(self, "_popup_cleared", 0) + 1
        try:
            front = await super().call("snapshot", {}, "voice")
        except MacroStop:
            return False
        ref = popup_dismiss_ref(front, target)
        self.trace.write("voice_popup", front=front.surface if front is not None else "", title=active_title(front)[:80],
                         dismiss=label_of(front, ref) if ref else "", target=target)
        if ref is None:
            return False
        try:
            clicked = await super().call("act", {"actions": [{"op": "click", "ref": ref}]}, "voice")
            opened = await super().call("open", {"destination": target}, "voice") if clicked.ok else None
        except MacroStop:
            return False
        return bool(opened is not None and opened.ok)

    RECOVER_CODES = ("ambiguous_surface", "server_error")

    async def recover_window(self, receipt: Receipt) -> bool:
        """v6: a call refused because no single window is in front (ambiguous_surface) or failed in the server while
        browsing (a media page's player, a stray dialog or a second window took the foreground): bring the browser's
        own window to the front by its surface, press Escape (a dialog or flyout closes; a page is unchanged), and let
        the caller retry once. Windows only, never re-entered, at most twice per request. True when it recovered."""
        code = receipt.error_code or "server_error"
        if (code not in self.RECOVER_CODES or not self.browsing or self.platform_key() != "windows"
                or getattr(self, "_recovering", False) or getattr(self, "recoveries", 0) >= 2):
            return False
        self._recovering = True
        self.recoveries = getattr(self, "recoveries", 0) + 1
        try:
            targets = getattr(self, "window_targets", {}) or {}
            browsers = [(t, sf) for t, sf in targets.items() if is_browser_title(clean_title(t))]
            surface = getattr(self, "browser_surface", "") or ""
            if surface not in [sf for _, sf in browsers]:
                surface = browsers[0][1] if browsers else surface
            self.trace.write("voice_window_recovery", code=code, surface=surface, browsers=len(browsers))
            if not surface:
                return False
            try:
                opened = await super().call("open", {"destination": surface}, "voice")
                if not opened.ok:
                    return False
                await super().call("act", {"actions": [{"op": "key", "chord": "ESCAPE", "surface": surface}]}, "voice")
            except MacroStop:
                return False
            return True
        finally:
            self._recovering = False

    MENU_FILE = re.compile(r"(?i)^(?:compress|copy|duplicate|cut|delete|move to (?:the )?(?:trash|bin|recycle bin))\b")

    def file_act(self, actions: list[dict[str, Any]]) -> bool:
        """An act batch that copies, cuts, pastes, duplicates, compresses or deletes files: by key, by op, or by a
        click on a file browser's menu command."""
        from .safety import file_keys

        return file_keys(actions) or any(a.get("op") == "click" and a.get("ref")
                                         and self.MENU_FILE.match(self.ref_labels.get(str(a["ref"]), "")) for a in actions)

    def file_safety(self, actions: list[dict[str, Any]]) -> str:
        """Why this act batch must not run ("" when it may): a file key on a protected item, or a paste into a
        protected place."""
        from .safety import acted_refs, protected_target

        refs = acted_refs(actions)
        labels = [self.ref_labels.get(r) or label_of(self._last_receipt, r) for r in refs]
        menu = [lab for lab in labels if self.MENU_FILE.match(lab or "")]
        if menu:
            # a menu command names its item ('Compress "photos"'); the row it was opened on was selected before
            quoted = [m.group(1) for lab in menu for m in [re.search(r"[\"\u201c\u2018']([^\"\u201d\u2019']+)[\"\u201d\u2019']", lab)] if m]
            labels = [lab for lab in labels if lab not in menu] + quoted
            refs = [r for r in refs if (self.ref_labels.get(r) or "") not in menu]
        if not refs:
            # a keyless key acts on the selection: refused when everything selected is protected (the navigation
            # pane's drive with no file selected is the v5 case)
            picked = [elem_label(e) for e in (elements_of(self._last_receipt) if self._last_receipt is not None else [])
                      if e.get("selected")]
            if picked and all(protected_target(x) for x in picked):
                labels = picked
        for lab in labels:
            why = protected_target(lab or "")
            if why:
                return why
        if any(str(a.get("chord") or "").upper().endswith("+V") for a in actions):
            here = re.split(r" [-\u2013\u2014] ", clean_title(self.front_title() or ""))[0]
            why = protected_target(here)
            if why:
                return f"{why} (a paste into it)"
        return ""

    async def file_step_safety(self, step: Step, rep: StepReport) -> bool:
        """Before a file step: its item, source and destination are never a drive, a system folder or the home
        folder, and a very large item (files or GB, read through the shell when there is one) is asked about
        first. False (with the question set) when the step must not run."""
        from .safety import protected_target, size_script, too_large

        for key in ("item", "from", "destination"):
            name = str(step.args.get(key) or "")
            why = protected_target(name) if key != "from" or name not in USER_FOLDERS.values() else ""
            if key == "destination" and name in USER_FOLDERS.values() and name != "Home":
                why = ""
            if why:
                rep.path, rep.error = "safety", f"refused: {why}"
                self.ask = f"I won't {step.type} {name!r}: it {why.split(' is ', 1)[1]}. Which file or folder did you mean?"
                self.trace.write("voice_safety_refused", why=why, step=step.record())
                return False
        item = str(step.args.get("item") or "")
        if not item or step.type == "rename" or self.target_shell() is None:
            return True
        folder = str(step.args.get("from") or "")
        if not folder:
            front = re.split(r" [-\u2013\u2014] ", clean_title(self.front_title() or ""))[0]
            folder = front if front in USER_FOLDERS.values() else ""
        if not folder or folder == "Home":
            return True  # where the item is isn't known as a path: the act-level guard still applies
        windows = self.platform_key() == "windows"
        path = "~" + ("\\" if windows else "/") + folder + ("\\" if windows else "/") + item

        async def size_reason() -> str:
            got = await self.shell_readback(size_script(path, "windows" if windows else "macos"), "item size")
            why = too_large(got)
            return f"{item!r} is big ({why})" if why else ""

        # the size is read while the step finds the item; the first act that would copy, move, zip or delete
        # waits for it (call())
        self.size_task = asyncio.create_task(size_reason())
        return True

    async def nap(self, seconds: float) -> None:
        """A fixed wait in the executor, logged with the function that waited (the time budget's "naps")."""
        if seconds <= 0:
            return
        await asyncio.sleep(seconds)
        self.trace.write("voice_nap", seconds=round(float(seconds), 3), where=sys._getframe(1).f_code.co_name)

    async def poll(self, check: Any, seconds: float, first: Receipt | None = None, budget: int | None = 3000,
                   gap: float = POLL_SECONDS) -> Any:
        """Event-driven wait: ``check(receipt)`` on ``first`` (an act's own receipt is current), then on a fresh
        snapshot every ``gap`` seconds until it returns something truthy or ``seconds`` pass. What check returned,
        else None. Replaces "sleep a fixed time, then look once"."""
        if first is not None:
            got = check(first)
            if got:
                return got
        deadline = time.monotonic() + seconds
        looks, most = 0, max(1, int(seconds / gap) + 1)
        while True:
            r = await self.snap(**({"budget": budget} if budget else {}))
            looks += 1
            got = check(r) if r is not None else None
            if got or looks >= most or time.monotonic() + gap > deadline:
                self.trace.write("voice_poll", looks=looks, hit=bool(got), where=sys._getframe(1).f_code.co_name)
                return got or None
            await asyncio.sleep(gap)

    async def snap(self, **args: Any) -> Receipt | None:
        try:
            return await self.call("snapshot", args, skill="voice")
        except MacroStop:
            return None

    async def act(self, *steps: dict[str, Any]) -> Receipt | None:
        try:
            return await self.call("act", {"actions": list(steps)}, skill="voice")
        except MacroStop:
            return None

    async def refresh(self, budget: int | None = None) -> Receipt | None:
        """A fresh tree of the front window: after a page load the cached tree is stale until the surface is opened
        again (the window list's title is fresh first)."""
        surface = ""
        wins = window_list(self._last_receipt)
        if self.browsing:
            surface = next((str(w["surface"]) for w in wins if w.get("surface") and is_browser_title(str(w.get("title") or ""))), "")
        if not surface:
            surface = next((str(w["surface"]) for w in wins if w.get("active") and w.get("surface")
                            and str(w.get("title")) not in ("Taskbar", "Program Manager")), "")
        if not surface and not wins and self._last_receipt is not None:
            # macOS receipts list no windows: re-open the surface the last receipt came from
            surface = str(getattr(self._last_receipt, "surface", "") or "")
        if surface:
            try:
                await self.call("open", {"destination": surface}, skill="voice")
            except MacroStop:
                pass
        r = await self.snap(**({"budget": budget} if budget else {}))
        if stale_tree(r):
            self.trace.write("voice_stale_tree", tree=tree_title(r)[:120], window=active_title(r)[:120])
            r = await self.rewalk(budget) or r
        return r

    async def rewalk(self, budget: int | None = None) -> Receipt | None:
        """A fresh tree of the browser window even when its title did not change: the server walks a window again
        only after a dispatch, and focusing the address field and leaving it (Escape) changes nothing on the page."""
        addr = self.address_bar_ref()
        if addr is None:
            # v6: after a find (no address field in its receipt) the field's ref from the last walk that listed it
            addr = getattr(self, "addr_ref", None) or next(
                (str(e["ref"]) for e in (elements_of(self.landed_receipt) if getattr(self, "landed_receipt", None) is not None else [])
                 if e.get("ref") and self.ADDRESS.match(elem_label(e).strip())), None)
        if addr is None:
            return None
        await self.act({"op": "focus", "ref": addr}, {"op": "key", "chord": "ESCAPE"})
        return await self.snap(**({"budget": budget} if budget else {}))

    CONSENT = re.compile(r"(?i)^(?:reject all|reject the use of cookies|reject|decline(?: all)?|refuse all|i decline|"
                         r"only (?:allow )?(?:essential|necessary) cookies|necessary only|απόρριψη όλων)\b")

    def decline_button(self, e: dict[str, Any]) -> bool:
        """A consent dialog's decline button: a button whose label declines; v8, macOS: also a role-less navigation
        match whose whole label is a decline ("Reject"), the way Safari's find lists Bing's consent buttons (never a
        sentence that mentions 'Reject', never plain text)."""
        label = elem_label(e).strip()
        if not e.get("ref") or not self.CONSENT.match(label):
            return False
        if "button" in str(e.get("role") or ""):
            return True
        return (self.platform_key() == "macos" and not e.get("role") and str(e.get("type") or "") == "navigation"
                and len(label.split()) <= 4 and not label.endswith((".", ",")))

    async def dismiss_consent(self, receipt: Receipt | None) -> Receipt | None:
        """A cookie/consent banner covers the page: decline it (the privacy-preserving choice), then refresh."""
        if receipt is None:
            return receipt
        for e in elements_of(receipt):
            if self.decline_button(e):
                return await self.decline(e)
        where = host_of(str(getattr(self, "last_address", "") or (getattr(self, "last_nav_args", None) or {}).get("address") or ""))
        if self.browsing and not self.consent_looked and not NO_CONSENT_HOST.search(where):
            # a consent dialog can sit outside the snapshot's budget: look for its decline button once (v6: not on a
            # site that shows none, where the find is a whole-page walk for nothing: 1.5-4 s)
            self.consent_looked = True
            try:
                found = await self.call("find", {"text": "Reject"}, skill="voice")
            except MacroStop:
                return receipt
            for e in elements_of(found):
                if self.decline_button(e):
                    return await self.decline(e, via="find")
            # the dialog's own subtree: its buttons are past what find realized ("Before you continue to YouTube")
            box = next((e for e in elements_of(receipt) if e.get("ref") and CONSENT_TITLE.search(elem_label(e).strip())), None)
            if box is not None:
                try:
                    inner = await self.call("snapshot", {"root": box["ref"], "budget": 3000}, skill="voice")
                except MacroStop:
                    return receipt
                for e in elements_of(inner) if inner is not None and inner.ok else []:
                    if self.decline_button(e):
                        return await self.decline(e, via="root")
                # the dialog's buttons are not in the tree at all (Safari): walk its controls with the keyboard (Safari's
                # Tab skips buttons, Option-Tab reaches them) to the decline button, then press it
                chord = "TAB" if self.platform_key() == "windows" else "OPTION+TAB"
                for _ in range(12):
                    got = await self.act({"op": "key", "chord": chord})
                    focus = ((getattr(got, "data", None) or {}).get("focus") or {}) if got is not None else {}
                    label = str(focus.get("label") or "").strip()
                    if "button" in str(focus.get("role") or "") and self.CONSENT.match(label):
                        self.trace.write("voice_consent", label=label, via="keys")
                        await self.act({"op": "key", "chord": "SPACE"})
                        for _ in range(8):
                            await self.nap(POLL_SECONDS * 2)
                            r = await self.refresh(self.page_budget())
                            if r is None or not any(CONSENT_TITLE.search(elem_label(e).strip()) for e in elements_of(r)):
                                return r
                        return r
        return receipt

    async def decline(self, button: dict[str, Any], via: str = "snapshot") -> Receipt | None:
        """Press a consent dialog's decline button; the dialog closes without a title change, so the tree is walked
        again to see it gone. A form button that ignores the click is pressed with the keyboard (focus, Enter)."""
        label = elem_label(button).strip()
        self.trace.write("voice_consent", label=label, via=via)
        await self.act({"op": "click", "ref": button["ref"]})
        r: Receipt | None = None
        for attempt in range(2):
            # look again every half second (at most 4 looks) until the button is gone
            for _ in range(4):
                await self.nap(0.5)
                r = await self.rewalk(self.page_budget()) or await self.refresh(self.page_budget())
                still = next((e for e in elements_of(r) if e.get("ref") and elem_label(e).strip() == label
                              and "button" in str(e.get("role") or "")), None) if r is not None else None
                if still is None:
                    return r
            if attempt or still is None:
                break
            self.trace.write("voice_consent_keys", label=label)
            await self.act({"op": "focus", "ref": still["ref"]}, {"op": "key", "chord": "RETURN"})
        return r

    def signature(self) -> str:
        """The app and window context of a step, for step memory: the app (a macOS surface is the app, while its
        window title is the current pane), else the front window title's app part."""
        surf = str(getattr(self._last_receipt, "surface", "") or "")
        if surf.startswith("ax-"):
            return surf
        title = self.front_title()
        parts = [p.strip() for p in title.split(" - ") if p.strip()]
        return parts[-1] if parts else title

    def front_title(self) -> str:
        if self.browsing:
            w = self.browser_window()
            if w is not None:
                return clean_title(str(w.get("title") or ""))
        return clean_title(active_title(self._last_receipt))

    def browser_window(self) -> dict[str, Any] | None:
        for w in window_list(self._last_receipt):
            if is_browser_title(str(w.get("title") or "")):
                return w
        return None

    ADDRESS = re.compile(r"(?i)^(?:address and search bar|address bar|search or enter (?:an )?address|"
                         r"smart search field|search or enter website name)$")

    def address_bar_ref(self) -> str | None:
        for e in elements_of(self._last_receipt) if self._last_receipt is not None else []:
            if e.get("ref") and self.ADDRESS.match(elem_label(e).strip()):
                return str(e["ref"])
        return None

    def browser_app(self) -> str:
        return "Microsoft Edge" if self.platform_key() == "windows" else "Safari"

    # ------------------------------------------------------------------ step execution

    async def run_step(self, step: Step, record: bool = True) -> StepReport:
        rep = StepReport(step.record())
        started = time.monotonic()
        calls_before = self.model_calls
        pending_before = set(self.pending)
        try:
            handler = getattr(self, f"do_{step.type}", None)
            if handler is None:
                rep.error = f"no executor for step type {step.type}"
            elif step.type in self.FILE_STEPS and not await self.file_step_safety(step, rep):
                pass  # a protected target: the request ends with the question
            else:
                await handler(step, rep)
        except MacroStop as exc:
            rep.ok, rep.error = False, f"stopped: {exc}"
        finally:
            if self.size_task is not None and not self.size_task.done():
                self.size_task.cancel()  # the step never reached a file act
            self.size_task = None
        if rep.ok and rep.verified and step.type in ("toggle", "set_value", "select", "setting"):
            # the step read the setting back changed: that is the verified setting change the postcondition asks for
            self.mark_verified("toggle", {k: str(v) for k, v in step.args.items()}, rep.evidence)
        if rep.ok and rep.verified:
            # the navigation inside a step (a pane click that was already showing) is settled by the step's own
            # verified result; it is not a change still waiting for verification
            for key in set(self.pending) - pending_before:
                self.pending.pop(key, None)
        rep.model_calls = self.model_calls - calls_before
        rep.seconds = round(time.monotonic() - started, 2)
        if record:
            self.trace.write("voice_step", **asdict(rep))
        return rep

    SPEC_ATTRS = ("nav_landed", "nav_settled", "answer", "ask", "last_address", "last_nav_args", "last_expect", "last_intent", "last_open_args", "last_search_web")

    def spec_state(self) -> dict[str, Any]:
        """What a step records as evidence (the finish rule's facts, landings, answers): kept before a step runs
        ahead of the split, so a plan that turns out different starts from none of it."""
        return {"history": len(self.history), "pending": dict(self.pending), "change_done": list(self.change_done),
                "unverified": list(self.unverified), "failed_steps": list(self.failed_steps),
                "verified_any": getattr(self, "verified_any", False),
                "skills_verified": self.result.skills_verified if self.result is not None else 0,
                "attrs": {k: getattr(self, k) for k in self.SPEC_ATTRS if hasattr(self, k)}}

    def spec_restore(self, st: dict[str, Any]) -> None:
        del self.history[st["history"]:]
        self.pending.clear()
        self.pending.update(st["pending"])
        self.change_done[:] = st["change_done"]
        self.unverified[:] = st["unverified"]
        self.failed_steps[:] = st["failed_steps"]
        self.verified_any = st["verified_any"]
        if self.result is not None:
            self.result.skills_verified = st["skills_verified"]
        for k in self.SPEC_ATTRS:
            if k in st["attrs"]:
                setattr(self, k, st["attrs"][k])
            elif hasattr(self, k) and k not in ("nav_landed", "answer", "ask"):
                delattr(self, k)

    def settle(self, rep: StepReport, res: SkillResult, path: str) -> None:
        rep.path = path
        rep.ok = res.ok
        rep.verified = bool(res.ok and res.verified)
        rep.evidence = res.evidence[:300]
        rep.error = res.error[:300]

    async def resolve_or_pick(self, rep: StepReport, step: Step, name: str, args: dict[str, Any], label_key: str,
                              kind: str = "any") -> SkillResult:
        """Run a skill on the step's own words; when its element is not found or ambiguous, let the model pick one of
        the on-screen candidates and run the skill again on that label."""
        want = str(args.get(label_key) or "")
        sig = self.signature()
        if self.memory is not None and self.settings.learn:
            hit = self.memory.lookup_step(sig, step.type, want)
            label = ((hit or {}).get("control") or {}).get("label")
            if hit and label and norm_label(label) != norm_label(want):
                res = await self.skill(name, {**args, label_key: label})
                self.memory.hit(hit["id"], bool(res.ok and res.verified))
                if res.ok and res.verified:
                    self.settle(rep, res, "memory")
                    return res
        res = await self.skill_settled(name, args)
        if res.ok and res.verified:
            self.settle(rep, res, "rule" if name in ("click", "toggle", "select_option", "type_into") else "skill")
            return res
        if not res.ok and res.error.startswith("ambiguous"):
            choice = self.by_context(self.ambiguous_choices(res.error), str(step.args.get("hint") or self.request), want)
            if choice:
                res = await self.skill(name, {**args, label_key: choice})
                if res.ok:
                    self.settle(rep, res, "rule")
                    return res
        if not res.ok and (res.error.startswith(("not_found", "ambiguous")) or "not found" in res.error):
            label, path = await self.choose(step, want)
            if label:
                res = await self.skill(name, {**args, label_key: label})
                self.settle(rep, res, path)
                return res
        self.settle(rep, res, "skill" if name not in ("click", "toggle") else "rule")
        return res

    async def landed(self, label: str, tries: int = 6) -> bool:
        """A place is open when the front window's title is its label, or the page shows it as a heading (Windows
        Settings keeps the title "Settings"). Selecting a row is not enough: some panes don't open on select."""
        title = ""
        for i in range(tries):
            snap = await self.snap()
            title = self.front_title()
            # "Downloads - File Explorer", "poem.txt - Notepad": the title's first part is the place
            if title and (same_place(title, label) or same_place(re.split(r" [-\u2013\u2014] ", title)[0], label)):
                self.mark_verified("landed", {}, f"front window {title!r}")
                return True
            heads = [e for e in (elements_of(snap) if snap is not None else []) if "heading" in str(e.get("role") or "")
                     and same_place(elem_label(e), label)]
            if heads:
                self.mark_verified("landed", {}, f"heading {elem_label(heads[0])!r}")
                return True
            if i < tries - 1:
                await self.nap(0.4)
        self.trace.write("voice_not_landed", label=label, title=title)
        return False

    def expansions(self, phrase: str) -> list[str]:
        """The phrase and the labels the alias skill (and, with learning on, confirmed asks) give it in this app."""
        os_key = "windows" if self.platform_key() == "windows" else "macos"
        table = ALIASES.get(os_key, {})
        app = norm_label(self.current_app or "")
        rows = dict(table.get(app, {})) if app in table else {k: v for t in table.values() for k, v in t.items()}
        if self.memory is not None and self.settings.learn:
            for e in self.memory.aliases(app):
                rows.setdefault(e["phrase"], [])
                rows[e["phrase"]] = [e["label"], *[x for x in rows[e["phrase"]] if x != e["label"]]]
        key = _place_key(phrase)
        out = [phrase]
        for k, labels in rows.items():
            if _place_key(k) == key or re.search(r"\b" + re.escape(_place_key(k)) + r"\b", key):
                out += [lab for lab in labels if lab not in out]
                self.used_aliases[k] = list(labels)
        if len(out) > 1:
            self.trace.write("voice_alias", phrase=phrase, app=app, expansions=out[1:])
        return out

    async def scroll_more(self, seen: set[str], stop: Any = None) -> list[dict[str, Any]]:
        """A virtualized list or sidebar shows only its visible rows, and it reopens where it was left: scroll it down,
        then up, reading again each page, until the list stops moving (its own scroll range; at most 6 pages down and
        12 up). With ``stop``, it stops on the first page showing a row that ``stop`` accepts, so that row stays on
        screen for the click."""
        r = self._last_receipt
        side = next((e for e in elements_of(r) if norm_label(elem_label(e)) in ("sidebar", "source list") and e.get("ref")),
                    None) if r is not None else None
        if side is None:
            return []
        new: list[dict[str, Any]] = []
        for direction in ("down", "up"):
            prev: set[str] = set()
            for _ in range(6 if direction == "down" else 12):
                got = await self.act({"op": "scroll", "ref": side["ref"], "direction": direction, "pages": 1})
                if got is None or not got.ok:
                    break
                snap = await self.snap(budget=6000)
                if snap is None:
                    break
                labels = {norm_label(elem_label(e)) for e in elements_of(snap) if elem_label(e).strip()}
                fresh = [e for e in elements_of(snap) if elem_label(e).strip() and norm_label(elem_label(e)) not in seen]
                side = next((e for e in elements_of(snap) if norm_label(elem_label(e)) in ("sidebar", "source list")
                             and e.get("ref")), side)
                if labels == prev:
                    break  # the list did not move: that end of its scroll range
                prev = labels
                seen.update(norm_label(elem_label(e)) for e in fresh)
                new += fresh
                if stop is not None and any(stop(e) for e in elements_of(snap)):
                    self.trace.write("voice_scroll_list", new=len(new), stopped=direction)
                    return new
        self.trace.write("voice_scroll_list", new=len(new))
        return new

    async def choose(self, step: Step, want: str, places: bool = False) -> tuple[str | None, str]:
        """The control a step names, by word match on the step's words plus their alias expansions (one unique
        label acts). No match after scrolling the list: ask. The model only suggests a label inside the question."""
        exps = self.expansions(want)
        cands = await self.candidates(want)
        if places:
            cands = [e for e in cands if is_place_candidate(e)]

        def matches(es: list[dict[str, Any]]) -> list[tuple[str, str]]:
            out = []
            for e in es:
                lab = elem_label(e).strip()
                for x in exps:
                    if lab and same_place(lab, x):
                        out.append((lab, "rule" if x == want else "alias"))
                        break
            return list(dict.fromkeys(out))

        hit = matches(cands)
        if not hit:
            more = await self.scroll_more({norm_label(elem_label(e)) for e in cands},
                                          stop=lambda e: (not places or is_place_candidate(e)) and bool(matches([e])))
            cands += [e for e in more if not places or is_place_candidate(e)]
            hit = matches(cands)
        labels = list(dict.fromkeys(h[0] for h in hit))
        if len(labels) == 1:
            return labels[0], hit[0][1]
        suggestion = await self.model_pick(step, want, cands) if not labels else None
        choices = labels or ([suggestion] if suggestion else [])
        if len(choices) == 1:
            self.ask = f"I can't find {want!r} here. Did you mean {choices[0]!r}?"
        elif choices:
            self.ask = f"Which one do you mean: {' or '.join(repr(c) for c in choices[:3])}?"
        else:
            self.ask = f"I can't find {want!r} here. Which one do you mean?"
        if self.memory is not None and self.settings.learn:
            self.memory.set_pending_ask({"request": self.request, "phrase": want, "labels": choices[:3],
                                         "app": self.current_app, "step": step.record()})
        self.trace.write("voice_ask_pending", phrase=want, suggestions=choices[:3], app=self.current_app)
        return None, "ask"

    async def candidates(self, want: str) -> list[dict[str, Any]]:
        """Candidate controls: find() on the step's words first, then the current snapshot."""
        out: list[dict[str, Any]] = []
        words = [w for w in re.findall(r"\w+", want) if len(w) > 2][:3]
        for w in words:
            try:
                r = await self.call("find", {"text": w}, skill="voice")
                out += elements_of(r)
            except MacroStop:
                pass
        # the whole list or sidebar, not the first screenful: a large budget, then the omitted rest if any
        r = await self.snap(budget=6000)
        if r is not None:
            out += elements_of(r)
            omitted = (r.data or {}).get("omitted") if isinstance(r.data, dict) else None
            if omitted:
                self.trace.write("voice_candidates_omitted", omitted=omitted)
        seen, uniq = set(), []
        for e in out:
            key = norm_label(elem_label(e))
            if key and key not in seen:
                seen.add(key)
                uniq.append(e)
        return uniq

    # -- open: an app or an address

    async def do_open(self, step: Step, rep: StepReport) -> None:
        if step.args.get("url") or step.args.get("address"):
            await self.open_address(step, rep)
            return
        res = await self.skill("open_app", {"app": step.args["app"], "window": None})
        if not res.ok and step.args["app"] in BROWSERS:
            await self.launch_browser()
            res = await self.skill("open_app", {"app": step.args["app"], "window": None})
        self.settle(rep, res, "rule")

    async def launch_browser(self) -> bool:
        """Windows: the browser is not on PATH, so open it from its desktop shortcut."""
        r = await self.snap()
        if r is None:
            return False
        for e in elements_of(r):
            if norm_label(elem_label(e)) in ("microsoft edge", "safari", "google chrome") and e.get("ref"):
                await self.act({"op": "select", "ref": e["ref"]}, {"op": "key", "chord": "RETURN"})
                for _ in range(8):
                    await self.nap(1.5)
                    r = await self.snap()
                    if self.browser_window():
                        return True
        return False

    def web_question(self, step: Step) -> bool:
        """v8: the search is a web lookup: the request asks a question, its plan opens no app, folder or file, the
        request names no place on the computer ("in downloads", "my documents"), and no app window other than the
        browser is in front (a browser bubble like Edge's "Translate page from Russian?" is not an app window)."""
        from .split import is_question
        steps = [r.step for r in self.reports] + [step.record()]
        desktop = any(isinstance(st, dict) and (st.get("type") in ("open_item", "open_folder", "find_file", "reveal")
                                                or any((st.get("args") or {}).get(k) for k in ("app", "folder", "from")))
                      for st in steps)
        return is_question(self.request) and not desktop and not DESKTOP_PLACE.search(self.request) \
            and not self.app_window_in_front()

    def app_window_in_front(self) -> bool:
        """A desktop app's own window is in front, not the browser: a Windows title with its app's name after " - "
        ("Downloads - File Explorer", "report.txt - Notepad"); on macOS the front surface is another app's."""
        title = clean_title(self.front_title())
        if not title or is_browser_title(title):
            return False
        if self.platform_key() == "macos":
            surface = str(getattr(self._last_receipt, "surface", "") or "").casefold()
            return surface.startswith("ax-") and "safari" not in surface
        return bool(re.search(r" [-\u2013\u2014] [A-Z][\w.]*(?: [A-Z][\w.]*){0,3}$", title))

    async def to_browser(self) -> bool:
        self.browsing = True
        # the window that has focus, not the browser window's title (front_title() prefers that while browsing):
        # keys typed while the Taskbar is active go nowhere
        r = self._last_receipt
        if is_browser_title(clean_title(active_title(r))) and getattr(self, "browser_opened", False):
            return True
        if not window_list(r) and r is not None and r.surface and is_browser_title(clean_title(active_title(r))):
            # the receipt is the browser's own surface (no window list): open it, so keyless acts (CTRL+L) have a
            # target when other surfaces (Program Manager, the Taskbar) are also open
            try:
                await self.call("open", {"destination": r.surface}, skill="voice")
            except MacroStop:
                return False
            self.browser_opened = True
            return True
        w = self.browser_window()
        if w is None and self.platform_key() != "macos":
            # v6: not on macOS, where a look lists no other app's windows (and walks the front page, 2-6 s in Safari):
            # the browser is opened by name below
            await self.snap()
            w = self.browser_window()
        if w is None and self.platform_key() == "macos":
            # macOS lists no other apps' windows and the browser is a named app: open it by name (a desktop request
            # like "directions to X" starts from Finder or any other app, never from a browser)
            res = await self.skill("open_app", {"app": self.browser_app(), "window": None})
            if res.ok:
                self.browser_opened = True
                return True
            return False
        if w is None and not await self.launch_browser():
            return False
        w = self.browser_window()
        if w is None:
            return False
        try:
            await self.call("open", {"destination": w["surface"]}, skill="voice")
        except MacroStop:
            return False
        self.browser_opened = True
        return True

    async def until_title(self, before: str, typed: str, deadline: float, accept: Any = None) -> str:
        """Look at the front window's title every POLL_SECONDS until it shows a new page (``title_settled``, or
        ``accept(title)``), the deadline passes or POLL_LOOKS looks are used (the later ones spread over the time
        left). The title it ended on."""
        title = self.front_title()
        looks = 0
        while not (title_settled(title, before, typed) or (accept is not None and accept(title))):
            left = deadline - time.monotonic()
            if left <= 0 or looks >= POLL_LOOKS:
                break
            gap = POLL_SECONDS if looks < POLL_LOOKS // 2 else max(POLL_SECONDS, left / (POLL_LOOKS - looks))
            await self.nap(min(gap, left))
            got = await self.snap()
            looks += 1
            if got is None or not getattr(got, "ok", True):
                break  # a refused call (a spent call budget, a dropped connection): looking again changes nothing
            title = self.front_title()
        self.trace.write("voice_page_wait", looks=looks, settled=title_settled(title, before, typed))
        return title

    async def find_address_ref(self) -> str | None:
        """The browser's address field, by find (a default snapshot's budget often leaves it out)."""
        ref = self.address_bar_ref()
        if ref is not None:
            return ref
        label = "Address and search bar" if self.platform_key() == "windows" else "Smart Search Field"
        try:
            got = await self.call("find", {"text": label}, skill="voice")
        except MacroStop:
            return None
        for e in elements_of(got) if got is not None else []:
            if e.get("ref") and ADDRESS_LABEL.match(elem_label(e).strip()):
                return str(e["ref"])
        return None

    async def read_address(self) -> str:
        """Where the browser is: the address field's own text, read back (one act). "" when it can't be read or holds
        no address (Safari shows a search's words there)."""
        cached = getattr(self, "addr_ref", None)
        for ref in ([cached] if cached else []) + [None]:
            ref = ref or await self.find_address_ref()
            if ref is None:
                return ""
            if self.platform_key() == "macos":
                # macOS (ax) has no read_text: a focused field reports its value (Safari: the full URL), and Escape
                # leaves it as it was
                got = await self.act({"op": "focus", "ref": ref}, {"op": "key", "chord": "ESCAPE"})
                value = focus_value(got)
            else:
                got = await self.act({"op": "read_text", "ref": ref})
                value = read_text_value(got)
            if got is not None and got.ok and value:
                self.addr_ref = ref
                return value if is_address(value) else ""
            self.addr_ref = None  # a stale ref (the window changed): find the field again, once
        return ""

    async def navigate(self, text: str, expect: list[str] | None = None, address: bool = False) -> str:
        """Type ``text`` into the address bar and wait for a new page: the same act waits on the server until the old
        page's title text is gone (one call, early exit), then the title is looked at every POLL_SECONDS until it
        shows the new page (within NAV_SECONDS of the submit; on a reload of the same page, until its title shows
        ``expect``). The address is then read from the address field. The new title."""
        before = self.front_title()
        self.last_address = ""
        self.nav_settled = False
        needle = wait_needle(before)
        wait = [{"op": "wait", "text": needle, "gone": True, "timeout_ms": WAIT_MS}] if needle else []
        addr = self.address_bar_ref() or await self.find_address_ref()
        started = time.monotonic()
        receipt: Receipt | None = None
        if addr is not None:
            # by ref: a ref names its surface, so the keys reach the browser even when other surfaces are open
            # focus first: submit's Enter goes to the focused window, which may be another app
            if URLISH.fullmatch(text.strip()) and self.platform_key() == "macos":  # Windows keeps its measured path
                receipt = await self.type_address(addr, text.strip(), wait)
            else:
                steps = ({"op": "focus", "ref": addr}, {"op": "type", "ref": addr, "text": text, "replace": True, "submit": True})
                # v6: the address is read in the same act, after the wait (Windows' read_text): one call less
                tail = [{"op": "read_text", "ref": addr}] if address and wait and self.platform_key() == "windows" else []
                receipt = await self.act(*steps, *wait, *tail)
                if input_refused(receipt):
                    # the window lost the foreground (a flyout, another app): bring the browser to the front by its
                    # surface, close any flyout, then type once more
                    self.trace.write("voice_input_refused", surface=getattr(receipt, "surface", ""))
                    try:
                        await self.call("open", {"destination": receipt.surface}, skill="voice")
                    except MacroStop:
                        pass
                    await self.act({"op": "key", "chord": "ESCAPE"})
                    started = time.monotonic()
                    receipt = await self.act(*steps, *wait)
            if receipt is None or not receipt.ok or input_refused(receipt):
                addr = None
        if addr is None and SHELL_WINDOW.search(clean_title(active_title(self._last_receipt))):
            # never type keys without a target while a terminal has focus: they would run as commands
            self.trace.write("voice_refused_keys", reason="a terminal window has focus")
            return before
        if addr is None:
            # v6 safety: never Ctrl/Cmd+L and keyless typing (the text and its Enter would go to whatever window the
            # server takes as active: a chat, a terminal); without the address field's ref the page is not opened
            self.trace.write("voice_refused_keys", reason="no address field ref on the browser surface")
            return before
        replaced = receipt is not None and "page_replaced" in receipt.text
        # while a typed address loads, the browser shows it as the title; a typed query's results page starts with it
        typed = text.casefold()[:40] if URLISH.fullmatch(text.strip()) else ""
        accept = (lambda t: any(e.casefold() in t.casefold() for e in expect or []) and not (typed and t.casefold().startswith(typed))) \
            if replaced and expect else None
        folded = last_read_text(receipt) if address else ""
        title = await self.until_title(before, typed, started + NAV_SECONDS, accept)
        if address and re.match(r"(?i)^https?://", folded) and is_address(folded) and title_settled(title, before, typed):
            # the committed address (the browser shows the scheme only once the new page commits), read after the
            # old page's title went away
            self.last_address = folded
            self.addr_ref = addr
        elif address and self.platform_key() == "macos" and URLISH.fullmatch(text.strip()) \
                and title_settled(title, before, typed) and title_names_site(title, text.strip()):
            # v6, macOS: Safari's field only gives its address when focused, and that act walks the whole page again
            # (2-8 s on a long article): the address typed is where the browser is when the settled title names the
            # same site (a redirect elsewhere, an error page or a consent page names another)
            self.last_address = "https://" + re.sub(r"(?i)^https?://", "", text.strip())
            self.trace.write("voice_address_from_title", address=self.last_address[:200], title=title[:120])
        elif address:
            self.last_address = await self.read_address()
        if getattr(self._last_receipt, "kind", "") != "snapshot":
            await self.snap()  # the landed page's own tree and window list (the wait committed a fresh walk)
            title = self.front_title() if title_settled(self.front_title(), before, typed) else title
        # a snapshot's address field (not the typing act's echo of the typed text) is the live address too
        shown = address_value(self._last_receipt)
        self.last_address = self.last_address or (shown if is_address(shown) else "")
        self.landed_receipt = self._last_receipt  # the landed page's walk: a read right after reads it (do_read)
        self.nav_settled = title_settled(title, before, typed) or bool(accept is not None and accept(title))
        return title

    async def type_address(self, addr: str, text: str, wait: list[dict[str, Any]] | None = None) -> Receipt | None:
        """Type a bare address, then Enter. A browser completes a typed domain inline from its history
        ("youtube.com" -> "youtube.com/watch?v=..."), and Enter would open that entry: when the field shows more than
        was typed, Delete first drops the selected completion. (A typed scheme is not an option: the GUI-only benches
        refuse http:// arguments.) ``wait`` rides on the Enter's act. v6: an address with a path or query is submitted in the same act (one walk
        of the old page instead of two); history rarely completes past a typed path, and a wrong landing is refused by
        the landing check."""
        if re.search(r"[/?]", text):
            self.trace.write("voice_address_one_act", typed=text[:200])
            return await self.act({"op": "focus", "ref": addr}, {"op": "type", "ref": addr, "text": text, "replace": True},
                                  {"op": "key", "chord": "RETURN"}, *(wait or []))
        receipt = await self.act({"op": "focus", "ref": addr}, {"op": "type", "ref": addr, "text": text, "replace": True})
        if receipt is None or not receipt.ok:
            return receipt
        shown = address_value(receipt)
        bare = re.sub(r"(?i)^https?://(?:www\.)?", "", shown)
        keys = ["RETURN"]
        if shown and bare.casefold() != text.casefold() and bare.casefold().startswith(text.casefold()):
            keys.insert(0, "BACKSPACE")
            self.trace.write("voice_address_completion", typed=text, shown=shown[:200])
        for k in keys:  # macOS only: a keyless key goes to the browser surface just typed into
            receipt = await self.act({"op": "key", "chord": k}, *((wait or []) if k == "RETURN" else []))
        return receipt

    async def open_address(self, step: Step, rep: StepReport) -> None:
        if not await self.to_browser():
            rep.error, rep.path = "no browser window", "url"
            return
        strict = self.settings.strict or step.args.get("strict")
        expect = [e.casefold() for e in step.args.get("expect") or []]
        if self.platform_key() == "windows" and str(step.args.get("address") or "").startswith("google.com/maps/search/"):
            # Google's consent page before Maps takes no decline in some regions; Bing Maps shows a place without one
            step = Step(step.type, {**step.args, "address": "bing.com/maps?q=" + step.args["address"].split("/search/", 1)[1],
                                    "url": "bing.com/maps?q=" + step.args["address"].split("/search/", 1)[1]},
                        source=step.source)
        landing = step.args.get("intent") in self.NAV_INTENTS
        self.nav_settled = True
        if not strict:
            title = await self.navigate(search_navigation_text(step.args), expect, address=landing)
            rep.path = "url"
        else:
            # strict: the browser's default search, then the named site's own result link and search box
            title = await self.navigate(search_navigation_text(step.args, strict=True), expect)
            rep.path = "url-strict"
            site = step.args.get("site") or ""
            if site and step.args.get("intent") not in ("weather", "convert"):
                res = await self.skill("click", {"target": site})
                if not res.ok:
                    label, _ = await self.choose(step, site)
                    res = await self.skill("click", {"target": label}) if label else res
                if res.ok and step.args.get("site_query"):
                    await self.until_title(title, "", time.monotonic() + NAV_SECONDS)
                    title = self.front_title()
                    await self.skill("type_into", {"target": "Search", "text": step.args["site_query"], "replace": True,
                                                   "submit": True})
                title = await self.until_title(title, "", time.monotonic() + NAV_SECONDS)
            if landing:
                self.last_address = await self.read_address()
        if CONSENT_TITLE.search(title):
            # a consent interstitial stands before the page: decline it, then the page loads
            before = title
            await self.dismiss_consent(await self.refresh(3000))
            title = await self.until_title(before, "", time.monotonic() + 6.0)
            if landing:
                self.last_address = await self.read_address()
                await self.snap()
        if title and URLISH.fullmatch(BROWSER_SUFFIX.sub("", clean_title(title)).strip()):
            # a title that is still the address: the page has not loaded its own title yet
            before = title
            title = await self.until_title(before, "", time.monotonic() + NAV_SECONDS)
            self.trace.write("voice_title_was_address", title=before[:120], after=title[:120])
        if BOT_CHECK_TITLE.search(title):
            before = title
            title = await self.until_title(before, "", time.monotonic() + 10.0)
            self.trace.write("voice_bot_check", title=before, after=title)
            if landing:
                self.last_address = await self.read_address()
                await self.snap()
        low = title.casefold()
        where = str(getattr(self, "last_address", "") or "")
        hit = [e for e in expect if e and e in low]
        problem = ""
        if title and not getattr(self, "nav_settled", True):
            # the title never changed from the old page: only the landed URL matching the navigation confirms it is
            # this page (a safe raw search must be on a search results page, a URL open on its own site); never a
            # stale unrelated page whose title happens to share a query word
            addr_arg = str(step.args.get("address") or "")
            confirmed = bool(where) and (same_site(where, addr_arg) if is_address(addr_arg) else is_search_results(where))
            if not confirmed:
                problem = f"the page did not change (title still {title!r})"
        if not problem and title and step.args.get("intent") in self.NAV_INTENTS:
            # a site whose own search box takes the query: the open lands on the site (its host); the search is checked after
            check = {**step.args, "site_query": "", "query": ""} if step.args.get("site_search") else step.args
            problem = landing_problem(title, page_words(self._last_receipt), where, check)
            # v6: the title can settle before the page fills (the address is read in the submit act now, no act
            # after it gives the page time): walk the page again before a landing is refused for missing words
            for _ in range(2 if self.platform_key() == "windows" else 1):
                if not problem.startswith("the page does not show enough"):
                    break
                self.trace.write("voice_landing_rewalk", why=problem[:160])
                await self.nap(POLL_SECONDS)
                if await self.rewalk(self.page_budget()) is None:
                    break
                title = self.front_title() or title
                problem = landing_problem(title, page_words(self._last_receipt), where, check)
            self.last_nav_args = dict(step.args)
        broken = landing_error(step.args.get("intent"), title, self._last_receipt) if landing else ""
        if broken:
            # the address did not load (a guessed domain, no network): the browser's error page is never the site
            rep.ok, rep.verified = True, False
            rep.error = f"the browser shows an error page ({broken}) for {where[:80] or title[:80]!r}"
            self.refused_landing = True
            self.trace.write("voice_landing_refused", why=rep.error, title=title)
        elif problem.startswith(ADDRESS_UNKNOWN) and (hit if expect else True) and not PLACEHOLDER_TITLE.match(title) \
                and not landing_problem(title, page_words(self._last_receipt), "", {**step.args, "address": ""}):
            # the page shows the request but where it is could not be read: an unverified landing, never a verified one
            rep.ok, rep.verified, rep.soft = True, False, True
            rep.error = problem
            rep.evidence = f"opened {title!r}; couldn't read its address to confirm the site"
            self.unverified.append(rep.evidence)
            self.trace.write("voice_landing_unverified", why=problem, title=title)
        elif problem and (hit if expect else True) and not PLACEHOLDER_TITLE.match(title):
            # the browser opened something, but not a page that shows the request: never a verified open
            rep.ok, rep.verified = True, False
            rep.error = problem
            self.refused_landing = True
            self.trace.write("voice_landing_refused", why=problem, title=title)
        elif title and (hit if expect else True) and not PLACEHOLDER_TITLE.match(title):
            rep.ok = rep.verified = True
            rep.evidence = f"front window title is now {title!r}" + (f"; the address bar shows {where[:120]!r}" if where else "")
            self.mark_verified("open_page", {"url": step.args.get("address")}, rep.evidence)
            self.last_expect = expect
            self.last_intent = str(step.args.get("intent") or "")
            self.last_open_args = dict(step.args)  # v8: every verified open's args (last_nav_args: navigation intents only)
            if step.args.get("intent") in self.NAV_INTENTS and step.args.get("intent") not in self.PLAY_INTENTS:
                self.nav_landed = rep.evidence
            if step.args.get("site_search") and step.args.get("site_query"):
                await self.site_search(step, rep, title)
            if step.args.get("intent") == "wiki" and re.search(r"(?i)\bsearch results\b", title):
                # Wikipedia's Go found no article by that name: its first result is the article, never the results
                # page itself (a snippet there is not the article's answer)
                sub = StepReport(step={})
                await self.click_first_result(sub)
                self.trace.write("voice_wiki_first_result", ok=sub.ok, verified=sub.verified, error=sub.error[:120])
                if not sub.verified:
                    rep.verified, rep.soft = False, True
                    rep.evidence = f"Wikipedia showed search results for {step.args.get('site_query')!r}, and no article opened"
                    self.unverified.append(rep.evidence)
        else:
            rep.ok = bool(title)
            rep.error = f"the page title {title!r} does not show {expect}"

    SITE_SEARCH = re.compile(r"(?i)^(?:search|find|what are you looking for|search\b.*|.*\bsearch$|.*\bsearch (?:for|the)\b.*|q)$")

    async def site_search(self, step: Step, rep: StepReport, title: str) -> None:
        """The query typed into the open site's own search box (a site with no search address); verified by a page
        on the same site that shows the query's words. No search box: the site is open, the search is not (unverified)."""
        query = str(step.args["site_query"])
        self.nav_landed = ""
        r = await self.rewalk(self.page_budget()) or await self.refresh(self.page_budget())
        boxes = [e for e in elements_of(r) if e.get("ref") and FIELD_ROLE.search(str(e.get("role") or ""))
                 and self.SITE_SEARCH.match(norm_label(elem_label(e)) or "q")
                 and not ADDRESS_LABEL.match(elem_label(e))] if r is not None else []
        if not boxes:
            # a search button that opens the box ("Search", a magnifier)
            button = next((e for e in elements_of(r) if e.get("ref") and "button" in str(e.get("role") or "")
                           and re.match(r"(?i)^(?:open )?search\b", elem_label(e))), None) if r is not None else None
            if button is not None:
                await self.act({"op": "click", "ref": button["ref"]})
                await self.nap(POLL_SECONDS * 2)
                r = await self.refresh(self.page_budget())
                boxes = [e for e in elements_of(r) if e.get("ref") and FIELD_ROLE.search(str(e.get("role") or ""))
                         and not ADDRESS_LABEL.match(elem_label(e))] if r is not None else []
        if not boxes:
            rep.ok, rep.verified, rep.soft = True, False, True
            rep.evidence = f"opened {title!r}, but found no search box there for {query!r}"
            self.unverified.append(rep.evidence)
            return
        start = str(getattr(self, "last_address", "") or "")
        await self.act({"op": "type", "ref": boxes[0]["ref"], "text": query, "replace": True, "submit": True})
        new = await self.until_title(title, query, time.monotonic() + NAV_SECONDS)
        where = await self.read_address()
        self.last_address = where
        problem = landing_problem(new, page_words(self._last_receipt), where, {**step.args, "site_search": False}) \
            if new else "the page did not change after the search"
        if problem or not where or where == start:
            rep.ok, rep.verified = True, False
            rep.error = problem or "the search did not open a new page"
            self.trace.write("voice_site_search_refused", why=rep.error, title=new)
            return
        rep.evidence = f"searched {query!r} on the site; title {new!r}; address {where[:100]!r}"
        self.mark_verified("open_page", {"url": where}, rep.evidence)
        if not _is_question(self.request):
            self.nav_landed = rep.evidence

    # -- web follow-ups

    async def do_click(self, step: Step, rep: StepReport) -> None:
        if step.args.get("first_result") or (getattr(self, "last_intent", "") in self.PLAY_INTENTS
                                             and _play_target(str(step.args.get("target") or ""))):
            await self.click_first_result(rep)
            return
        await self.resolve_or_pick(rep, step, "click", {"target": step.args["target"]}, "target", "control")

    RESULT_SKIP = re.compile(r"(?i)\b(?:sign in|privacy|terms|cookie|cookies|settings|shorts|home|subscriptions|history|"
                             r"skip|about|filters?|learn more|accept|reject|youtube home|more|install)\b")

    def page_budget(self) -> int:
        """A snapshot budget for reading a whole page: a results page lists its results past 3000 tokens, and a
        Windows tree walk costs the same at any budget (~20 ms); a macOS walk grows with it."""
        return 12000 if self.platform_key() == "windows" else 3000

    async def result_links(self, skip: set[str]) -> tuple[list[dict[str, Any]], str]:
        """(organic result links in page order, the results page's title), once the results page is in front and any
        consent banner is declined; looks again for a moment while the page fills in."""
        expect = [e for e in getattr(self, "last_expect", []) if e]
        play = getattr(self, "last_intent", "") in self.PLAY_INTENTS
        links: list[dict[str, Any]] = []
        title = ""
        deadline = time.monotonic() + (8.0 if play else 4.0)  # a video site fills its results in late
        looks = 0
        while True:
            # the first look takes the cached tree; later ones walk the page again (the server re-walks a window only
            # after a dispatch, and the wait's walk can predate the results)
            fresh = (await self.rewalk(self.page_budget())) if looks else None
            r = await self.dismiss_consent(fresh or await self.refresh(self.page_budget()))
            looks += 1
            title = self.front_title()
            on_results = not expect or any(e in title.casefold() for e in expect)
            links = [e for e in organic_links(r, play) if norm_label(elem_label(e)) not in skip] if (r is not None and on_results) else []
            if not links and r is not None and on_results and self.platform_key() == "macos":
                # v8, macOS: Safari's walk of a video site's results page at the reading budget is filled by empty
                # containers (the result links are past it, in the navigation section): grep for the query's words
                links = [e for e in await self.find_result_links(play) if norm_label(elem_label(e)) not in skip]
            # a label with an ellipsis or an emoji never resolves by ref (the live name differs from the walked
            # one: stale_ref): those links go last
            links.sort(key=lambda e: bool(UNRESOLVABLE.search(elem_label(e))))
            if links or time.monotonic() >= deadline:
                return links, title
            await self.nap(POLL_SECONDS * 2)

    async def find_result_links(self, play: bool) -> list[dict[str, Any]]:
        """v8, macOS: result links found by the query's own words (tiny-grounder's find, k=8 per word), filtered as
        organic results; [] when the query names nothing a result would."""
        nav = getattr(self, "last_nav_args", None) or {}
        words = result_words(nav)
        matches: list[dict[str, Any]] = []
        for w in words:
            try:
                got = await self.call("find", {"text": w, "k": 16 if play else 8}, skill="voice")
            except MacroStop:
                got = None
            if got is not None and got.ok:
                matches.extend(elements_of(got))
        hits = found_results(matches, str(nav.get("site_query") or nav.get("query") or ""), self.front_title(), play)
        self.trace.write("voice_result_links_by_find", words=words, matches=len(matches), links=len(hits),
                         first=elem_label(hits[0])[:80] if hits else "")
        return hits

    async def follow(self, target: dict[str, Any], before: str) -> str:
        """Click a result link and wait for the new page: the server-side wait in the click's act, then the address
        field read back until it differs from the results page's (a video site changes its address at once and its
        title seconds later). A link that ignores the click is followed with the keyboard (focus, Enter). The title
        it ended on ("" = nothing changed)."""
        needle = wait_needle(before)
        wait = [{"op": "wait", "text": needle, "gone": True, "timeout_ms": WAIT_MS}] if needle else []
        start_addr = str(getattr(self, "last_address", "") or "") or await self.read_address()
        started = time.monotonic()
        # Edge on a results page: a UIA click on a result link does nothing, Enter on the focused link opens it in a
        # new tab (the results tab stays, so the old title never goes: no server-side wait, the address is polled)
        keys_first = self.platform_key() == "windows" and is_search_results(start_addr)
        if keys_first:
            wait = []
        for keys in ((True, False) if keys_first else (False, True)):
            for _ in range(2):
                if keys:
                    self.trace.write("voice_first_result_keys", label=elem_label(target)[:80])
                    got = await self.act({"op": "focus", "ref": target["ref"]}, {"op": "key", "chord": "RETURN"}, *wait)
                else:
                    got = await self.act({"op": "click", "ref": target["ref"]}, *wait)
                if not step_failed(got, "stale_ref"):
                    break
                # the page re-rendered since its tree was read: the same link by its label in a fresh tree, once
                again = await self.relocate(target)
                if again is None:
                    return ""
                target = again
            first = keys == keys_first
            deadline = started + ((NAV_SECONDS / 2 if keys_first else NAV_SECONDS / 3) if first else NAV_SECONDS)
            looks = 0
            while True:
                where = await self.read_address()
                if where and start_addr and where != start_addr:
                    self.last_address = where
                    await self.snap()
                    self.trace.write("voice_page_wait", looks=looks, settled=True, by="address")
                    title = self.front_title()
                    if not title or PLACEHOLDER_TITLE.match(title):
                        # a new tab names itself "Untitled" until its page's title arrives
                        title = await self.until_title(title, "", time.monotonic() + NAV_SECONDS / 2)
                    return title or where
                left = deadline - time.monotonic()
                if left <= 0 or looks >= POLL_LOOKS // 2:
                    break
                await self.nap(min(left, POLL_SECONDS * (1 + looks)))
                looks += 1
            await self.snap()
            if title_settled(self.front_title(), before, ""):
                return self.front_title()
        return ""

    async def relocate(self, target: dict[str, Any]) -> dict[str, Any] | None:
        """The same link (by its label) in a fresh tree of the page; None when it is gone."""
        r = await self.rewalk(self.page_budget()) or await self.refresh(self.page_budget())
        want = norm_label(elem_label(target))
        hit = next((e for e in elements_of(r) if "link" in str(e.get("role") or "") and norm_label(elem_label(e)) == want),
                   None) if r is not None else None
        self.trace.write("voice_relocate", label=elem_label(target)[:80], found=bool(hit))
        return hit

    async def click_first_result(self, rep: StepReport) -> None:
        """The first organic result of a results page (not an ad, a "people also ask" question or an image/video
        carousel; on a video site, the first video), clicked; verified by a new page whose address is off the search
        engine. One retry with the next result (after going back) when the click stays on the search engine."""
        rep.path = "rule"
        tried: set[str] = set()
        results_page = ""
        for attempt in range(2):
            if attempt:
                here = await self.read_address()
                if here and not is_search_results(here) and not (results_page and addr_key(here) == addr_key(results_page)):
                    # the next result only from a results page: never a link on whatever page opened
                    self.trace.write("voice_first_result_off_results", address=here[:120])
                    return
            links, before = await self.result_links(tried)
            if not links:
                rep.error = rep.error or "no result link in the page content"
                return
            target = links[0]
            tried.add(norm_label(elem_label(target)))
            start = str(getattr(self, "last_address", "") or "")
            title = await self.follow(target, before)
            where = str(getattr(self, "last_address", "") or "")
            moved = bool(where and where != start and not is_search_results(where))
            if not moved and (not title or PLACEHOLDER_TITLE.match(title)):
                rep.error = "clicking the first result changed nothing"
                continue
            if where and start and addr_key(where) == addr_key(start):
                # v8: the address is still the results page (a link inside a result, like a chapter mark)
                rep.error = f"clicking {elem_label(target)[:60]!r} stayed on the results page"
                self.trace.write("voice_first_result_same_page", label=elem_label(target)[:80])
                results_page = start
                continue
            where = where or await self.read_address()
            if where and is_search_results(where):
                rep.error = f"the result {elem_label(target)[:60]!r} stayed on the search engine ({host_of(where)})"
                self.trace.write("voice_first_result_on_search", label=elem_label(target)[:80], host=host_of(where))
                if attempt == 0:
                    await self.press("ALT+LEFT" if self.platform_key() == "windows" else "CMD+[")
                    await self.until_title(title, "", time.monotonic() + NAV_SECONDS / 2)
                continue
            nav = getattr(self, "last_nav_args", None)
            if (nav or {}).get("intent") in ("music", "video") and where and start \
                    and site_stem(host_of(where)) != site_stem(host_of(start)):
                # v8: a play follows a video on the player site itself, never an ad that leaves it
                rep.error = f"the result {elem_label(target)[:60]!r} left {host_of(start)} for {host_of(where)}"
                self.trace.write("voice_first_result_left_site", label=elem_label(target)[:80], host=host_of(where))
                if attempt == 0:
                    await self.press("ALT+LEFT" if self.platform_key() == "windows" else "CMD+[")
                    await self.until_title(title, "", time.monotonic() + NAV_SECONDS / 2)
                    self.last_address = await self.read_address()
                    results_page = start
                continue
            hosts = [str(w).casefold() for w in (nav or {}).get("site_host") or [] if w]
            if hosts and where and not any(w in host_of(where).replace("-", "") for w in hosts):
                # the named site is not this result's host: back to the results and the next one
                rep.error = f"the result {elem_label(target)[:60]!r} is not the site named {' '.join(hosts)!r} ({host_of(where)})"
                self.trace.write("voice_first_result_wrong_site", label=elem_label(target)[:80], host=host_of(where))
                if attempt == 0:
                    await self.press("ALT+LEFT" if self.platform_key() == "windows" else "CMD+[")
                    await self.until_title(title, "", time.monotonic() + NAV_SECONDS / 2)
                    self.last_address = await self.read_address()
                continue
            rep.ok = rep.verified = True
            rep.error = ""
            rep.evidence = f"opened {elem_label(target)[:80]!r}; title {title!r}" + (f"; address {where[:100]!r}" if where else "")
            self.mark_verified("click", {"target": elem_label(target)}, rep.evidence)
            problem = landing_problem(title, page_words(self._last_receipt), where, {**nav, "address": ""}, followed=True) if nav else ""
            self.title_lag = False
            if problem and site_only_title(title):
                # v6: a video page's title names only the site until the player fills it in ("YouTube"): wait for it
                later = await self.until_title(title, "", time.monotonic() + TITLE_LAG_SECONDS)
                if later and later != title:
                    title = later
                    await self.snap()
                    problem = landing_problem(title, page_words(self._last_receipt), where, {**nav, "address": ""}, followed=True)
                self.title_lag = bool(problem) and site_only_title(title)
            if problem:
                # the followed result is the step's change, not proof the request is shown: no landing for the finish
                self.refused_landing = True
                self.trace.write("voice_landing_refused", why=problem, title=title)
            elif not _is_question(self.request):
                self.nav_landed = rep.evidence
            if getattr(self, "last_intent", "") in self.PLAY_INTENTS and PLAY_ASK.search(self.request):
                await self.play_state(rep)
            return

    async def play_state(self, rep: StepReport) -> None:
        """A played item is playing when its player shows a Pause button; a Play button is pressed once. A player
        whose state can't be read leaves the request done-unverified (the page is open, playing is not shown)."""
        for attempt in range(4):
            await self.nap(POLL_SECONDS * (4 if attempt == 0 else 2))
            try:
                got = await self.call("find", {"text": "Pause", "k": 10}, skill="voice")
            except MacroStop:
                got = None
            es = elements_of(got) if got is not None and got.ok else []
            if any(re.match(r"(?i)^pause\b", elem_label(e)) and "button" in str(e.get("role") or "") for e in es):
                rep.evidence += "; the player shows Pause (playing)"
                self.trace.write("voice_play_state", playing=True, looks=attempt + 1)
                if getattr(self, "title_lag", False) and not _is_question(self.request):
                    # v6: the player playing is the requested change when the followed page's title still names only
                    # the site ("YouTube": Edge fills it in after the video starts); a title naming something else
                    # stays refused
                    self.nav_landed = rep.evidence
                    self.trace.write("voice_play_as_landing", evidence=rep.evidence[:160])
                return
            if attempt == 1:
                try:
                    got = await self.call("find", {"text": "Play", "k": 10}, skill="voice")
                except MacroStop:
                    got = None
                play = next((e for e in (elements_of(got) if got is not None and got.ok else [])
                             if e.get("ref") and "button" in str(e.get("role") or "")
                             and re.match(r"(?i)^play(?:\s*\(k\))?$", elem_label(e))), None)
                if play is not None:
                    await self.act({"op": "click", "ref": play["ref"]})
        self.trace.write("voice_play_state", playing=None)
        self.nav_landed = ""
        note = f"opened {self.front_title()!r}; couldn't see that it is playing"
        self.unverified.append(note)

    async def do_read(self, step: Step, rep: StepReport) -> None:
        """An answer from the page's main text (not the window or tab title, not the browser's controls), of the value
        type the request asks for (the tree's text, then the window's OCR text); else done-unverified with what was found.
        An answer that only the title shows is not one."""
        kind = step.args.get("question") or ""
        if step.args.get("web_only") and getattr(self, "last_search_web", None) is False:
            # v8: the read the split adds after a question's web search; the search ran in a desktop app (a file
            # browser's own search): no web page to read, the search's result is the answer
            rep.ok, rep.path = True, "rule"
            rep.evidence = "the search ran in the app in front; no web page to read"
            return
        if kind == "translation" and await self.copied_translation(rep):
            return
        # macOS, v6: the landing's own snapshot (taken after the new page's title showed, nothing done since) is the
        # page; a fresh open + walk of a heavy page costs 2-6 s. Read from it first, and walk again only when it
        # doesn't hold the answer
        landed = getattr(self, "landed_receipt", None)
        reuse = self.platform_key() == "macos" and landed is not None and self._last_receipt is landed
        if reuse:
            r = await self.dismiss_consent(landed)
        else:
            # Windows: walk the page again (the cached walk dates from the moment the old page left, before this one filled)
            fresh = await self.rewalk(self.page_budget()) if self.platform_key() == "windows" else None
            r = await self.dismiss_consent(fresh or await self.refresh(self.page_budget()))
        value, problem, path, body, title = await self.read_from(r, kind, step)
        if problem and reuse:
            self.trace.write("voice_read_rewalk", problem=problem[:120])
            r = await self.dismiss_consent(await self.refresh(self.page_budget()))
            value, problem, path, body, title = await self.read_from(r, kind, step, wide=True)
        elif problem and self.platform_key() == "windows":
            # v6: the landing no longer pauses for a separate address read, and Edge can expose a page's text (or a
            # result that fills in after the load, a translation) a moment later: one more walk before giving up
            self.trace.write("voice_read_rewalk", problem=problem[:120])
            await self.nap(READ_SETTLE_SECONDS)
            fresh = await self.rewalk(self.page_budget())
            if fresh is not None:
                value, problem, path, body, title = await self.read_from(await self.dismiss_consent(fresh), kind, step, wide=True)
        if problem and self.platform != "web" and "ocr" in getattr(self.client, "tools", {}):
            # the accessibility tree often leaves a page's text out (Safari's web content, canvases): read the window's
            # pixels too, then the same extraction and checks on that text
            seen = await self.ocr_text()
            if seen:
                # v8: the OCR text alone first (what the user sees; after a long tree text it fell past the model's
                # 120-line window), then OCR and tree text together. The value must be in the text it was read from
                value2, problem2, path2 = await self.answer_from(kind, seen, title, step)
                read_from = seen
                if problem2:
                    self.trace.write("voice_read_ocr_widen", problem=problem2[:120])
                    read_from = seen + "\n" + body
                    value2, problem2, path2 = await self.answer_from(kind, read_from, title, step)
                if not problem2:
                    tree = body
                    value, problem, path, body = value2, problem2, path2 + "+ocr", read_from
                    if kind == "translation" and flat(value) not in flat(tree):
                        # v8: OCR drops or swaps accents ("bibliothèque" read as "bibliothéque") and the translator's
                        # own copy button is not in Edge's tree: the answer says where it was read
                        value = f"{value} {self.OCR_NOTE}"
        rep.path = path
        if not problem:
            rep.ok = rep.verified = True
            rep.evidence = value
            self.answer = value
            # the screen-read note is ours, not the page's: the noted answer (its value grounded in body) is evidence too
            noted = [value] if value.endswith(self.OCR_NOTE) else []
            self.mark_verified("read_value", {"query": kind, "source": title}, f"read {value!r}", texts=[body, *noted])
        else:
            # no grounded answer: done, unverified, with what was found (never a made-up answer, never a claim)
            rep.ok, rep.soft = True, True
            rep.error = problem
            rep.evidence = (f"opened {title or 'the page'!r} but couldn't read the answer there ({problem})"
                            + (f"; the closest text was {value[:80]!r}" if value else ""))
            self.unverified.append(rep.evidence)

    OCR_NOTE = "(read from the screen; the accents may be off)"
    COPY_TRANSLATION = re.compile(r"(?i)^copy translation$")

    async def copied_translation(self, rep: StepReport) -> bool:
        """v8: a translator page's own "Copy translation" button (clicked by ref), then the clipboard read back through
        the target's shell: the exact text, accents included (OCR drops or swaps them). Verified when the copy is not
        empty, differs from the text that was translated and from what the clipboard held before the click (read, never
        cleared), and the page shows it (its text, else its OCR text with the accents aside). False (the usual read follows) without that button or a
        shell. Side effect: the clipboard holds the translation (what the button is for)."""
        from urllib.parse import parse_qs, urlparse

        from .shell import clip_text, mac_clipboard, win_clipboard

        nav = getattr(self, "last_open_args", None) or getattr(self, "last_nav_args", None) or {}
        if self.target_shell() is None or "translate" not in str(nav.get("url") or nav.get("address") or "").casefold():
            return False
        try:
            got = await self.call("find", {"text": "Copy translation", "k": 5}, skill="voice")
        except MacroStop:
            return False
        ref = next((str(e["ref"]) for e in (elements_of(got) if got is not None and got.ok else [])
                    if e.get("ref") and self.COPY_TRANSLATION.match(elem_label(e).strip())), None)
        self.trace.write("voice_copy_translation", found=ref is not None)
        if ref is None:
            return False
        script = win_clipboard() if self.platform_key() == "windows" else mac_clipboard()
        # what the clipboard held before (read, never cleared: it is the user's): a copy that changes nothing is stale
        before = clip_text(await self.shell_readback(script, "clipboard"))
        clicked = await self.act({"op": "click", "ref": ref})
        if clicked is None or not clicked.ok:
            return False
        await self.nap(0.3)
        text = clip_text(await self.shell_readback(script, "clipboard"))
        source = " ".join(parse_qs(urlparse("https://" + re.sub(r"^https?://", "", str(nav.get("url") or ""))).query)
                          .get("text", [""])[0].split())
        why = ("empty" if not text else "too long" if len(text) > 400
               else "the source text" if source and text.casefold() == source.casefold()
               else "unchanged" if text == before else "")
        if not why:
            # the copy must be the page's own translation: in its text or (accents aside) its OCR text
            page = main_text(await self.refresh(self.page_budget()))
            if folded(text) not in folded(page) and "ocr" in getattr(self.client, "tools", {}):
                page += "\n" + await self.ocr_text()
            why = "" if folded(text) in folded(page) else "not on the page"
        if why:
            self.trace.write("voice_copy_translation_rejected", why=why)
            return False
        rep.path, rep.ok, rep.verified = "rule+clipboard", True, True
        rep.evidence = text
        self.answer = text
        self.mark_verified("read_value", {"query": "translation", "source": self.front_title()},
                           f"read {text!r} (copied with the page's Copy translation button)", texts=[text])
        return True

    async def read_from(self, r: Receipt | None, kind: str, step: Step, wide: bool = False) -> tuple[str, str, str, str, str]:
        """The answer read from receipt ``r`` and the finds on its page: (value, problem, path, body, title)."""
        title = self.front_title()
        subject = [w for w in query_words(self.request) if w not in ASK_WORDS and w not in READ_FILLER]
        attr = re.findall(r"(?i)\b(height|depth|distance|length|elevation|population|weight|speed|area)\b", self.request)[:1]
        asked = list(dict.fromkeys(([field_word(self.request)] if field_word(self.request) else []) + attr))
        words = list(dict.fromkeys(asked + (subject or query_words(self.request))[:2]))
        if asked and not wide:
            # v6: the asked field's find first (each find walks the page: 1-4 s on a long article); the subject's words
            # only when that read has no answer
            value, problem, path, body, title = await self.read_words(r, kind, step, asked, title)
            if not problem:
                return value, problem, path, body, title
            self.trace.write("voice_read_widen", problem=problem[:120])
        return await self.read_words(r, kind, step, words, title)

    async def read_words(self, r: Receipt | None, kind: str, step: Step, words: list[str],
                         title: str) -> tuple[str, str, str, str, str]:
        found: list[str] = []
        tables: list[str] = []
        for word in words:
            try:
                got = await self.call("find", {"text": word, "k": 8}, skill="voice")
            except MacroStop:
                got = None
            if got is not None and got.ok:
                # Windows lists matches as text lines, macOS as dicts: elements_of reads both
                matches = elements_of(got)
                found.extend(elem_label(m) for m in matches if elem_label(m))
                tables.extend(str(m["collection"]) for m in matches if m.get("collection") and str(m["collection"]) not in tables)
        # a matched row ("Max. depth") keeps its value in the row's other cells: read those tables' rows (label, value);
        # with no matched row (macOS find names no table), the page's first tables (an infobox is one)
        if not tables and r is not None and isinstance(r.data, dict):
            tables = [str(c.get("handle") or c.get("id")) for c in r.data.get("collections") or []
                      if isinstance(c, dict) and (c.get("kind") == "table" or "table" in str(c.get("name") or ""))
                      and (c.get("handle") or c.get("id"))][:2]
        rows = [ln for c in tables[:2] for ln in await self.table_lines(c)]
        # the rows and the matches near the asked field and the query's words first: the model reads a bounded prefix
        body = "\n".join(rows + found + [main_text(r)])
        value, problem, path = await self.answer_from(kind, body, title, step)
        return value, problem, path, body, title

    async def table_lines(self, collection: str) -> list[str]:
        """A table's rows as lines of their cells ("Max. depth 1,642 m (5,387 ft)"), read with tiny-grounder's rows tool."""
        try:
            got = await self.call("read_rows", {"collection": collection, "limit": 120}, skill="voice")
        except MacroStop:
            return []
        data = got.data if (got is not None and got.ok and isinstance(got.data, dict)) else {}
        return table_text(data.get("rows") or [])

    async def answer_from(self, kind: str, body: str, title: str, step: Step) -> tuple[str, str, str]:
        """(value, problem, path): the rules' value of the asked type from ``body``, else the model's quote; then the
        checks (in the text, of the asked type, a temperature for weather)."""
        value = extract_answer(kind, body, step) or (extract_typed(self.request, body) if kind in ("question", "") else "")
        path = "rule"
        # the symbols the last verified open expected (last_expect is kept for every intent; last_nav_args only for
        # the navigation intents, so a "price" open never reached this rule live)
        symbols = [str(e).upper() for e in getattr(self, "last_expect", None) or []] \
            or list((getattr(self, "last_nav_args", None) or {}).get("expect") or [])
        quote = quote_price(body, symbols, title) if kind == "price" else ""
        if quote and (not value or not MONEY.search(value)):
            # v8: a quote page's price is the bare number right under the "Name (SYM)" heading (the ticker strip
            # above it holds other instruments' numbers)
            value, path = quote, "rule"
        if not value:
            value = await self.model_answer(self.request if kind in ("temperature", "price", "amount", "definition",
                                                                     "translation", "question") else kind, body)
            path = "model_read"
        problem = answer_problem(self.request, value, body, title)
        if not problem:
            value = page_span(value, body)  # v8: the page's own spelling across a line wrap ("companionship:SOCIABLE")
        asked, _ = ask_pattern(self.request)
        if not problem and value and asked is not None and asked is not TEMP and not asked.search(value) and value != quote \
                and not (kind == "amount" and re.fullmatch(r"[\d.,]+", value.strip())):  # v8: a calculator's bare amount
            # the question asks a typed value (a length, a price): an answer of another type is not one
            problem = f"{value!r} is not the kind of value asked"
        if not problem and kind == "temperature" and not TEMP.search(value):
            # a weather answer carries the temperature: the page's own, else the answer is not one
            m = TEMP.search(body)
            if m:
                value = f"{value}, {m.group(1)}°{m.group(2) or ''}"
            else:
                problem = f"{value!r} has no temperature"
        return value, problem, path

    async def ocr_text(self) -> str:
        """The front window's text read from its pixels (tiny-grounder's OCR), one line per text run."""
        try:
            got = await self.call("ocr", {}, skill="voice")
        except MacroStop:
            return ""
        if got is None or not got.ok:
            return ""
        lines = got.data.get("lines") if isinstance(got.data, dict) else None
        if isinstance(lines, list) and any(isinstance(ln, dict) for ln in lines):  # macOS: the lines as records
            return "\n".join(str(ln.get("text") or "") for ln in lines if isinstance(ln, dict) and ln.get("text"))
        if isinstance(lines, list):
            # v8, Windows: the receipt parser turns the text block into a list of '"text" @x,y' strings (before, this
            # read none of them: no Windows read ever saw its OCR text)
            text = "\n".join(str(ln) for ln in lines if isinstance(ln, str))
        else:
            text = got.text or ""
        return "\n".join(m.group(1) for m in re.finditer(r'(?m)^"(.*)" @[\d.,-]+', text))  # Windows: text lines

    # -- desktop steps

    async def do_go_to(self, step: Step, rep: StepReport) -> None:
        place = step.args["place"]
        if step.args.get("tab"):
            res = await self.skill("open_app", {"app": self.browser_app(), "window": place})
            self.settle(rep, res, "rule")
            return
        # a place is a control whose label IS the place, or one the alias table names for it: "screen" is not
        # "Lock Screen". A word match acts; anything else asks (the model only suggests inside the question)
        if self.memory is not None and self.settings.learn:
            hit = self.memory.lookup_step(self.signature(), step.type, place)
            label = ((hit or {}).get("control") or {}).get("label")
            if hit and label:
                res = await self.skill("click", {"target": label})
                ok = bool(res.ok and res.verified) and await self.landed(label)
                self.memory.hit(hit["id"], ok)
                if ok:
                    self.settle(rep, res, "memory")
                    return
        label, path = await self.choose(step, place, places=True)
        if not label:
            rep.path, rep.error = "ask", f"no control here is {place!r}"
            return
        await self.resolve_or_pick(rep, step, "click", {"target": label}, "target")
        if rep.path == "rule" and path == "alias":
            rep.path = "alias"
        if rep.verified and not await self.landed(label):
            rep.ok = rep.verified = False
            rep.error = f"{label!r} was selected but did not open (front window {self.front_title()!r})"

    async def do_quit(self, step: Step, rep: StepReport) -> None:
        """Quit the app (not just its window): its quit shortcut by ref, then its surface must be gone. A save prompt
        is the user's choice: ask, never discard."""
        app = step.args["app"]
        rep.path = "rule"
        res = await self.skill("open_app", {"app": app, "window": None})
        r = self._last_receipt
        if not res.ok or r is None or not r.surface:
            rep.error = res.error or f"{app} is not open"
            return
        surface = r.surface
        if self.platform_key() == "windows":
            await self.quit_windows(app, r, rep)
            return
        await self.press("CMD+Q")
        for _ in range(3 + 4):
            await self.nap(1.2)
            try:
                after = await self.call("snapshot", {"surface": surface}, skill="voice")
            except MacroStop:
                after = None
            if after is None or not after.ok or (after.surface and after.surface != surface):
                rep.ok = rep.verified = True
                rep.evidence = f"{app} quit: its window {surface} is gone"
                self.mark_verified("quit_app", {"app": app}, rep.evidence)
                return
            if re.search(r"(?i)don.t save|do you want to (?:save|keep)", after.text):
                rep.error = f"{app} asks whether to save changes"
                self.ask = f"{app} has unsaved changes. Should I save them or discard them?"
                return
        rep.error = f"{app} is still open"

    QUIT_WINDOWS = 5  # Windows: at most this many windows of one app are closed per request
    SAVE_PROMPT = re.compile(r"(?i)don.t save|do you want to (?:save|keep)|save changes")

    async def front_window(self, surface: str, opened: Receipt | None = None) -> Receipt | None:
        """v8, Windows: ``surface`` opened (brought to the front) by its own id, once more when the open didn't
        arrive on it. The open receipt, None when the window is gone or never came up. (tiny-grounder refuses a key
        by ref unless that window holds the foreground, so the key after this goes to it or nowhere.)"""
        for attempt in range(2):
            if opened is None or attempt:
                try:
                    opened = await self.call("open", {"destination": surface}, skill="voice")
                except MacroStop:
                    opened = None
            if opened is not None and opened.ok and opened.surface == surface:
                return opened
            await self.nap(POLL_SECONDS)
        return None

    async def quit_windows(self, app: str, first: Receipt, rep: StepReport) -> None:
        """v8, Windows: an app quits per window. Each remaining window of ``app`` (from a fresh window list, at most
        QUIT_WINDOWS) is opened and confirmed in front, then Alt+F4 by its ref; a window that won't come forward is
        closed by its own Close button by ref instead (never a key that could land on another window: the desktop
        takes Alt+F4 as shut down). A save prompt stops the step with a question: unsaved work is never discarded."""
        mine = re.compile(rf"(?i)(?:^|\s[-\u2013\u2014]\s){re.escape(app)}$")
        closed: list[str] = []
        surface, opened = first.surface, first
        for _ in range(self.QUIT_WINDOWS):
            opened = await self.front_window(surface, opened)
            if opened is None:
                rep.error = f"{app}'s window {surface} would not come to the front"
                return
            ref = quit_key_ref(elements_of(opened))
            close = next((str(e["ref"]) for e in elements_of(opened) if e.get("ref") and elem_label(e).strip() == "Close"
                          and "button" in str(e.get("role") or "")), None)
            sent = await self.act({"op": "key", "chord": "ALT+F4", "ref": ref}) if ref else None
            pressed_close = False
            if sent is None or not sent.ok or step_failed(sent, "unavailable"):
                # the key was refused (the window didn't hold the foreground): its own Close button, by ref
                self.trace.write("voice_quit_close_button", surface=surface, found=bool(close))
                if close is None:
                    rep.error = f"{app}'s window {clean_title(active_title(opened))!r} would not come to the front"
                    return
                await self.act({"op": "click", "ref": close})
                pressed_close = True
            gone = False
            for look_no in range(7):
                if look_no == 3 and not pressed_close and close is not None:
                    # the key settled on a control that kept it (a tab strip): the window's own Close button, by ref
                    self.trace.write("voice_quit_close_button", surface=surface, found=True, after_key=True)
                    await self.act({"op": "click", "ref": close})
                    pressed_close = True
                await self.nap(POLL_SECONDS * 2)
                try:
                    after = await self.call("snapshot", {"surface": surface}, skill="voice")
                except MacroStop:
                    after = None
                # a save prompt first, wherever it shows (the window's snapshot, or the dialog returned as its own
                # surface): while it waits the window is not gone
                if after is not None and after.ok and self.SAVE_PROMPT.search(after.text or ""):
                    rep.error = f"{app} asks whether to save changes"
                    self.ask = f"{app} has unsaved changes. Should I save them or discard them?"
                    return
                listed = [str(w.get("surface")) for w in window_list(after)] if after is not None and after.ok else []
                if not listed:
                    # no window list in that receipt (the surface is gone, or another one answered): a fresh look
                    try:
                        look = await self.call("snapshot", {}, skill="voice")
                    except MacroStop:
                        look = None
                    if look is not None and look.ok and self.SAVE_PROMPT.search(look.text or ""):
                        rep.error = f"{app} asks whether to save changes"
                        self.ask = f"{app} has unsaved changes. Should I save them or discard them?"
                        return
                    listed = [str(w.get("surface")) for w in window_list(look)] if look is not None and look.ok else []
                # the server keeps a closed window's surface for a while: only the fresh window list says it is gone
                if listed and surface not in listed:
                    gone = True
                    break
            if not gone:
                rep.error = f"{app} is still open"
                return
            closed.append(surface)
            # the next window of the same app ("x.txt - Notepad"), from the server's current window list (two windows
            # can share a title, so never by title alone); only windows that list shows: never a launch
            try:
                look = await self.call("snapshot", {}, skill="voice")
            except MacroStop:
                look = None
            wins = window_list(look) if look is not None and look.ok else window_list(self._last_receipt)
            nxt = next((str(w["surface"]) for w in wins if w.get("surface") and str(w["surface"]) not in closed
                        and mine.search(clean_title(str(w.get("title") or "")))), None)
            if nxt is None:
                rep.ok = rep.verified = True
                rep.evidence = f"{app} quit: {len(closed)} window(s) closed, none left"
                self.mark_verified("quit_app", {"app": app}, rep.evidence)
                return
            surface, opened = nxt, None
        rep.error = f"{app} is still open" + (f" ({len(closed)} windows closed)" if closed else "")

    async def do_append(self, step: Step, rep: StepReport) -> None:
        res = await self.skill("append_text", {"text": step.args["text"], "target": None, "new_line": None})
        self.settle(rep, res, "skill")

    async def do_type(self, step: Step, rep: StepReport) -> None:
        field_ = step.args.get("field")
        if field_:
            await self.resolve_or_pick(rep, step, "type_into", {"target": field_, "text": step.args["text"], "replace": None,
                                                                "submit": None}, "target", "field")
            return
        res = await self.skill("append_text", {"text": step.args["text"], "target": None, "new_line": False})
        self.settle(rep, res, "skill")

    async def do_search(self, step: Step, rep: StepReport) -> None:
        web_question = not is_browser_title(self.front_title()) and self.web_question(step)
        if web_question:
            # v8: a question searched with no app in the plan is a web search (a browser bubble in front, like
            # Edge's "Translate page", is not the app to search in)
            self.trace.write("voice_search_to_browser", front=clean_title(self.front_title())[:80])
            if not await self.to_browser():
                rep.error = "no browser window for the web search"
                return
        self.last_search_web = bool(web_question or is_browser_title(self.front_title()) or self.platform == "web")
        if self.last_search_web:
            query = str(step.args.get("query") or "")
            address = default_search_address(query)
            search_args: dict[str, Any] = {
                "address": address, "query": query, "site": "", "site_query": "", "expect": [],
                "intent": "search", "strict": False,
            }
            before = self.front_title()
            self.last_address = ""
            self.nav_settled = False
            title = await self.navigate(search_navigation_text(search_args), [], address=True)
            where = str(getattr(self, "last_address", "") or "")
            if CONSENT_TITLE.search(title):
                saved = title
                await self.dismiss_consent(await self.refresh(3000))
                title = await self.until_title(saved, "", time.monotonic() + 6.0)
                self.last_address = await self.read_address()
                await self.snap()
                where = str(getattr(self, "last_address", "") or "")
            if title and URLISH.fullmatch(BROWSER_SUFFIX.sub("", clean_title(title)).strip()):
                saved = title
                title = await self.until_title(saved, "", time.monotonic() + NAV_SECONDS)
                self.trace.write("voice_title_was_address", title=saved[:120], after=title[:120])
            if BOT_CHECK_TITLE.search(title):
                saved = title
                title = await self.until_title(saved, "", time.monotonic() + 10.0)
                self.trace.write("voice_bot_check", title=saved, after=title)
                self.last_address = await self.read_address()
                await self.snap()
                where = str(getattr(self, "last_address", "") or "")
            problem = ""
            if title and title == before and not (where and is_search_results(where)):
                problem = f"the page did not change (title still {title!r})"
            if not problem:
                problem = landing_problem(title, page_words(self._last_receipt), where, search_args)
                for _ in range(2 if self.platform_key() == "windows" else 1):
                    if not problem.startswith("the page does not show"):
                        break
                    self.trace.write("voice_landing_rewalk", why=problem[:160])
                    await self.nap(POLL_SECONDS)
                    if await self.rewalk(self.page_budget()) is None:
                        break
                    title = self.front_title() or title
                    where = str(getattr(self, "last_address", "") or where)
                    problem = landing_problem(title, page_words(self._last_receipt), where, search_args)
            rep.path = "rule"
            if problem:
                rep.ok = rep.verified = False
                rep.error = problem
                rep.evidence = f"title {title!r}"
                self.refused_landing = True
                self.trace.write("voice_landing_refused", why=problem, title=title)
                return
            rep.ok = rep.verified = True
            rep.evidence = f"search {query!r} landed at {where or title!r}: title {title!r}"
            self.mark_verified("open_page", {"url": address}, rep.evidence)
            self.last_expect = []
            self.last_intent = "search"
            self.last_nav_args = dict(search_args)
            self.last_open_args = dict(search_args)
            self.nav_landed = rep.evidence
            return
        await self.resolve_or_pick(rep, step, "type_into", {"target": "Search", "text": step.args["query"], "replace": True,
                                                            "submit": True}, "target", "field")

    async def do_toggle(self, step: Step, rep: StepReport) -> None:
        if step.args.get("setting") == "dark mode":
            await self.appearance(step, rep)
            return
        await self.resolve_or_pick(rep, step, "toggle", {"target": step.args["setting"], "checked": bool(step.args.get("on", True))},
                                   "target", "control")

    async def do_setting(self, step: Step, rep: StepReport) -> None:
        """A known setting (the settings index in the skill library): open the settings app, go down the setting's pane path (each
        place must be shown: its title or heading), then set its control by kind and read it back."""
        os_key = "windows" if self.platform_key() == "windows" else "macos"
        place = SETTINGS[step.args["name"]].get(os_key)
        rep.path = "skill"
        if place is None:
            rep.error = f"no {os_key} place is known for {step.args['name']!r}"
            return
        if os_key == "windows" and place.get("uri"):
            # Windows Settings pages open directly by their ms-settings: URI; the page heading shows it opened
            if not await self.settings_page(place["uri"], place.get("heading") or place["pane"][-1], rep):
                return
            place = {**place, "pane": []}
        else:
            res = await self.skill("open_app", {"app": "Settings" if os_key == "windows" else "System Settings", "window": None})
            if not res.ok:
                self.settle(rep, res, "skill")
                return
        for label in place["pane"]:
            if await self.landed(label, tries=1):
                continue
            sub = StepReport(Step("go_to", {"place": label}, "setting").record())
            await self.do_go_to(Step("go_to", {"place": label}, "setting"), sub)
            if not (sub.ok and sub.verified):
                rep.error = f"could not open {label!r}: {sub.error or 'not shown'}"
                return
        kind = place["kind"]
        if kind == "toggle":
            res = await self.skill_settled("toggle", {"target": place["control"], "checked": bool(step.args.get("on", True))}, tries=4)
        elif kind == "choice":
            res = await self.skill_settled("click", {"target": step.args["value"]}, tries=4)
        else:
            res = await self.skill_settled("select_option", {"target": place["control"], "value": str(step.args["value"])}, tries=4)
        self.settle(rep, res, "skill")
        if not res.ok and res.error.startswith("not_found") and os_key == "macos":
            # macOS 26 System Settings: the pane is on screen but its controls are not in the AX tree after a sidebar
            # switch (see docs/voice-v0.md, "System Settings controls on macOS 26")
            rep.error += " (the pane's controls are not in the accessibility tree)"

    async def settings_page(self, uri: str, heading: str, rep: StepReport) -> bool:
        """Open a Windows Settings page by its ms-settings: URI and see its heading (the window title stays
        "Settings"). False with rep.error when the page did not show."""
        rep.path = "skill"
        try:
            await self.call("open", {"destination": {"document": uri}}, skill="voice")
        except MacroStop as exc:
            rep.error = f"could not open {uri}: {exc}"
            return False
        for attempt in range(4):
            if attempt:
                await self.nap(1.0)
            r = await self.snap()
            if shows_heading(r, heading):
                self.trace.write("voice_settings_page", uri=uri, heading=heading)
                return True
            try:
                got = await self.call("find", {"text": heading, "k": 5}, skill="voice")
            except MacroStop:
                got = None
            if got is not None and got.ok and shows_heading(got, heading):
                self.trace.write("voice_settings_page", uri=uri, heading=heading, via="find")
                return True
        rep.error = f"the {heading!r} settings page did not open ({uri})"
        return False

    async def appearance(self, step: Step, rep: StepReport) -> None:
        mode = step.args.get("appearance") or ("Dark" if step.args.get("on", True) else "Light")
        if self.target_shell() is not None:
            # the OS's own appearance setting through the shell (System Events on macOS, the per-user theme values on
            # Windows), read back: macOS 26's Appearance buttons are not in the accessibility tree, and an unactivated
            # Windows disables the Personalization page
            from .shell import mac_dark, win_dark

            on = mode == "Dark"
            got = await self.shell_readback(win_dark(on) if self.platform_key() == "windows" else mac_dark(on), "appearance")
            rep.path = "shell"
            if got is not None and got.get("DARK") is on:
                self.done_change(rep, "toggle", {"setting": "dark mode", "on": str(on)}, f"the system reads back dark mode = {on}")
                return
            if got is not None:
                rep.error = f"dark mode reads back {got.get('DARK')} after setting it to {on}"
                return
        if self.platform_key() == "windows":
            place = SETTINGS["appearance"]["windows"]
            if not await self.settings_page(place["uri"], place["heading"], rep):
                return
            res = await self.skill_settled("select_option", {"target": place["control"], "value": mode})
        else:
            res = await self.skill("open_app", {"app": "System Settings", "window": None})
            if res.ok:
                res = await self.skill_settled("click", {"target": "Appearance"})
            if res.ok:
                res = await self.skill_settled("click", {"target": mode}, tries=4)
                if not res.ok and res.error.startswith("ambiguous"):
                    choice = self.by_context(self.ambiguous_choices(res.error), "appearance", mode)
                    if choice:
                        res = await self.skill("click", {"target": choice})
        self.settle(rep, res, "skill")

    MUTE_ASK = re.compile(r"(?i)\b(?:mute|silence|no\s+sound)\b|\b(?:turn|shut|switch|cut|kill)\s+(?:the\s+)?(?:sound|volume|audio)\s+off\b"
                          r"|\b(?:kill|cut)\s+the\s+(?:sound|audio)\b")
    UNMUTE_ASK = re.compile(r"(?i)\b(?:unmute|un-mute)\b|\bturn\s+(?:the\s+)?(?:sound|volume|audio)\s+(?:back\s+)?on\b|\bsound\s+back\b")

    async def shell_volume(self, step: Step, rep: StepReport) -> bool:
        """Volume set, changed or muted through the shell, verified by the value read back (False: no shell)."""
        from .shell import mac_volume, win_volume

        if self.target_shell() is None:
            return False
        value, delta, mute = step.args.get("value"), step.args.get("delta"), step.args.get("mute")
        if mute is None and self.UNMUTE_ASK.search(self.request):
            mute, value = False, None
        elif mute is None and (value in (0, 0.0, "0")) and self.MUTE_ASK.search(self.request):
            mute, value = True, None
        if mute is not None:
            value = None  # mute keeps the level, so an unmute brings the same sound back
        build = win_volume if self.platform_key() == "windows" else mac_volume
        before = await self.shell_readback(build(), "volume before") if delta is not None else None
        got = await self.shell_readback(build(value=value, delta=delta, mute=mute), "volume")
        rep.path = "shell"
        if got is None or "VOL" not in got:
            rep.error = "the volume could not be read back"
            return True
        vol, muted = int(got["VOL"]), bool(got.get("MUTED"))
        if mute is not None:
            ok = muted is mute
            what = f"output muted = {muted} (volume {vol})"
        elif value is not None:
            ok = abs(vol - int(round(float(value)))) <= 1 and not muted
            what = f"output volume {vol}"
        else:
            b = int((before or {}).get("VOL", vol))
            ok = (vol > b or vol == 100) if float(delta) > 0 else (vol < b or vol == 0)
            what = f"output volume {b} -> {vol}"
        if ok:
            self.done_change(rep, "toggle", {"setting": "volume", "value": str(vol), "muted": str(muted)}, f"the system reads back {what}")
        else:
            rep.error = f"the system reads back {what}, not what was asked"
        return True

    async def do_set_value(self, step: Step, rep: StepReport) -> None:
        control = step.args["control"]
        value = step.args.get("value")
        if control in ("volume", "sound", "output volume", "audio") and await self.shell_volume(step, rep):
            return
        if control in ("volume", "sound", "output volume") and value is not None:
            if self.platform_key() == "windows":
                if not await self.settings_page("ms-settings:sound", "Sound", rep):
                    return
                path = ()
                target = "Volume"
            else:
                path = (("open_app", {"app": "System Settings", "window": None}), ("click", {"target": "Sound"}))
                target = "Output volume"
            for name, args in path:
                res = await self.skill_settled(name, args)
                if not res.ok:
                    self.settle(rep, res, "skill")
                    return
            res = await self.skill_settled("select_option", {"target": target, "value": str(value)}, tries=4)
            self.settle(rep, res, "skill")
            return
        if value is None:
            rep.error = "no value to set"
            return
        await self.resolve_or_pick(rep, step, "select_option", {"target": control, "value": str(value)}, "target", "control")

    async def do_select(self, step: Step, rep: StepReport) -> None:
        await self.resolve_or_pick(rep, step, "select_option", {"target": step.args["control"], "value": step.args["option"]},
                                   "target", "control")

    async def do_key(self, step: Step, rep: StepReport) -> None:
        res = await self.skill("shortcut", {"keys": step.args["keys"], "times": None})
        rep.path, rep.ok = "rule", res.ok
        rep.verified = bool(res.verified)
        rep.evidence, rep.error = res.evidence[:200], res.error[:200]

    async def do_close_tab(self, step: Step, rep: StepReport) -> None:
        tab = step.args.get("tab") or ""
        if tab:
            res = await self.skill("open_app", {"app": self.browser_app(), "window": tab})
            if not res.ok:
                self.settle(rep, res, "rule")
                return
        await self.snap()
        before = [str(w.get("title")) for w in window_list(self._last_receipt)]
        title = self.front_title()
        await self.act({"op": "key", "chord": "CTRL+W" if self.platform_key() == "windows" else "CMD+W"})
        await self.nap(1.0)
        await self.snap()
        after = self.front_title()
        rep.path = "rule"
        gone = after != title and (not tab or tab.casefold() not in after.casefold())
        rep.ok = rep.verified = gone
        rep.evidence = f"front window was {title!r}, now {after!r}"
        if gone:
            self.mark_verified("shortcut", {"keys": "MOD+W"}, rep.evidence)
        else:
            rep.error = "the tab is still in front"
        del before

    # ------------------------------------------------------------------ clock, calendar, browser tabs

    def done_change(self, rep: StepReport, name: str, args: dict[str, Any], evidence: str) -> None:
        rep.ok = rep.verified = True
        rep.evidence = evidence[:300]
        self.change_done.append(f"{name}: {evidence[:120]}")
        self.mark_verified(name, args, evidence)

    async def open_named(self, app: str, rep: StepReport) -> Receipt | None:
        res = await self.skill("open_app", {"app": app, "window": None})
        if not res.ok:
            self.settle(rep, res, "rule")
            return None
        self.current_app = app
        return await self.snap(budget=3000)

    async def open_tab(self, r: Receipt | None, name: str, expect: Any = None) -> Receipt | None:
        """A Clock view (World Clock / Alarms / Stopwatch / Timers) by its tab: a click, then a fresh tree. With
        ``expect`` (receipt -> bool), the tree is looked at until the view shows what it should (up to 1.5 s)."""
        tab = find_ref(r, name, "radio") or find_ref(r, name)
        if tab:
            await self.act({"op": "click", "ref": tab})
            if expect is None:
                await self.nap(0.5)
        if expect is not None:
            kept: list[Receipt] = []
            await self.poll(lambda x: (kept.append(x), expect(x))[1], 1.5)
            return kept[-1] if kept else None
        return await self.snap(budget=3000)

    async def do_timer(self, step: Step, rep: StepReport) -> None:
        want = {u: int(step.args.get(u) or 0) for u in ("hours", "minutes", "seconds")}
        rep.path = "rule"
        if not any(want.values()):
            rep.error = "a timer with no duration"
            return
        if self.platform_key() == "windows":
            await self.windows_timer(step, rep, want)
            return
        r = await self.open_named("Clock", rep)
        if r is None:
            return
        r = await self.open_tab(r, "Timers", lambda x: bool(find_ref(x, "minutes", "slider", exact=False) or find_ref(x, "Add", "button")))
        if not find_ref(r, "minutes", "slider", exact=False):
            add = find_ref(r, "Add", "button")  # a timer already runs: a new one is added beside it
            if add:
                r = await self.act({"op": "click", "ref": add})
                await self.nap(0.5)
                r = await self.snap(budget=3000)
                custom = find_ref(r, "Custom Timer", "menuitem", exact=False)  # Add opens a menu: Custom Timer… / Presets
                if custom:
                    await self.act({"op": "click", "ref": custom})
                    await self.nap(0.5)
                    r = await self.snap(budget=3000)
        for unit, value in want.items():
            # the sliders adjust by an amount (at most 50 per call, no wrap); the label is read back until it
            # shows the value
            for _ in range(5):
                ref = find_ref(r, unit, "slider", exact=False)
                if not ref:
                    rep.error = f"no {unit} slider in Clock's Timers view"
                    return
                got = re.match(r"\d+", label_of(r, ref))
                cur = int(got.group()) if got else 0
                if cur == value:
                    break
                # adjust moves whichever slider has the focus: the slider is selected in the same batch
                await self.act({"op": "select", "ref": ref}, {"op": "adjust", "ref": ref, "amount": max(-50, min(50, value - cur))})
                r = await self.snap(budget=3000)
            else:
                rep.error = f"the {unit} slider did not reach {value}"
                return
        if step.args.get("label"):
            box = find_ref(r, "Timer", "textbox")
            if box:
                await self.act({"op": "type", "ref": box, "text": step.args["label"], "replace": True})
        start = find_ref(r, "Start", "button")
        if not start:
            rep.error = "no Start button in Clock's Timers view"
            return
        r = await self.act({"op": "click", "ref": start})
        if await self.poll(lambda x: find_ref(x, "Pause", "button"), 3.0, first=r):
            spoken = ", ".join(f"{v} {u}" for u, v in want.items() if v)
            self.done_change(rep, "timer", {k: str(v) for k, v in want.items()}, f"timer for {spoken} runs (Pause shown)")
            return
        rep.error = "the timer did not start (no Pause button)"

    TIMER_PRESET = re.compile(r"(?:(\d+)\s*hours?\s*)?(\d+)\s*minutes?\s*(\d+)\s*seconds?", re.I)

    async def windows_timer(self, step: Step, rep: StepReport, want: dict[str, int]) -> None:
        """Windows Clock: its time pickers can't be set from the tree, so a preset timer of the same length is
        started; with none, ask."""
        try:
            await self.call("open", {"destination": {"document": "ms-clock:"}}, skill="voice")
        except MacroStop as exc:
            rep.error = f"could not open Clock: {exc}"
            return
        r = await self.snap(budget=6000)
        r = await self.open_tab(r, "Timer") if find_ref(r, "Timer") else r
        total = want["hours"] * 3600 + want["minutes"] * 60 + want["seconds"]
        presets = [e for e in elements_of(r) if elem_label(e).startswith("Edit timer")] if r is not None else []
        starts = [e["ref"] for e in elements_of(r) if elem_label(e) == "Start"] if r is not None else []
        for i, e in enumerate(presets):
            m = self.TIMER_PRESET.search(elem_label(e))
            if not m or int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) != total:
                continue
            if i >= len(starts):
                break
            await self.act({"op": "click", "ref": starts[i]})
            await self.nap(1.0)
            r = await self.snap(budget=6000)
            now = next((elem_label(x) for x in elements_of(r) if elem_label(x).startswith("Edit timer")
                        and self.TIMER_PRESET.search(elem_label(x)) and elem_label(x).split(",")[1:2] == elem_label(e).split(",")[1:2]), "") if r else ""
            if now and "not started" not in now.casefold():
                self.done_change(rep, "timer", {k: str(v) for k, v in want.items()}, f"Clock timer {now[:80]!r}")
                return
            rep.error = "the Clock timer did not start"
            return
        rep.error = "Windows Clock has no timer of that length to start (its time pickers can't be set)"
        self.ask = (f"Windows Clock has no {self.spoken(want)} timer I can start. Should I start one of its "
                    "existing timers instead?")

    @staticmethod
    def spoken(want: dict[str, int]) -> str:
        return " ".join(f"{v} {u[:-1] if v == 1 else u}" for u, v in want.items() if v)

    async def do_alarm(self, step: Step, rep: StepReport) -> None:
        rep.path = "rule"
        hh, mm = (int(x) for x in str(step.args["time"]).split(":"))
        if self.platform_key() == "windows":
            rep.error = "alarms are only set on macOS here"
            self.ask = f"I can't set alarms on Windows yet. Should I open the Clock app so you can set {hh:02d}:{mm:02d}?"
            return
        r = await self.open_named("Clock", rep)
        if r is None:
            return
        r = await self.open_tab(r, "Alarms", lambda x: bool(find_ref(x, "Add an alarm", "button") or find_ref(x, "Add", "button")))
        add = find_ref(r, "Add an alarm", "button") or find_ref(r, "Add", "button")
        if not add:
            rep.error = "no Add an alarm button in Clock"
            return
        time_field = lambda x: (find_ref(x, "2000-01-01", "textbox", exact=False) or next(
            (e["ref"] for e in elements_of(x) if re.match(r"\d{4}-\d\d-\d\d", elem_label(e)) and "text" in str(e.get("role"))), None)) if x else None
        sheet: list[Receipt] = []
        field_ref = await self.poll(lambda x: (sheet.append(x), time_field(x))[1], 2.4,
                                    first=await self.act({"op": "click", "ref": add}))
        r = sheet[-1] if sheet else None
        if not field_ref:
            rep.error = "the alarm sheet has no time field"
            return
        # the sheet's time field takes the whole date-time (24 h); AM/PM follows from it
        acts: list[dict[str, Any]] = [{"op": "type", "ref": field_ref, "text": f"2000-01-01 {hh:02d}:{mm:02d}:00", "replace": True}]
        label_box = find_ref(r, "Alarm", "textbox")
        if step.args.get("label") and label_box:
            acts.append({"op": "type", "ref": label_box, "text": step.args["label"], "replace": True})
        await self.act(*acts)
        r = await self.snap(budget=3000)
        save = find_ref(r, "Save", "button")
        if not save:
            rep.error = "the alarm sheet has no Save button"
            return
        saved = await self.act({"op": "click", "ref": save})
        h12, half = (hh % 12 or 12), ("AM" if hh < 12 else "PM")
        shown = re.compile(rf"^{h12}:{mm:02d}\s*{half}\b", re.I)

        def alarm_row(x: Receipt | None) -> str:
            row = next((elem_label(e) for e in elements_of(x) if shown.match(elem_label(e))), "") if x else ""
            return row if row and (not step.args.get("label") or step.args["label"].casefold() in row.casefold()) else ""

        row = await self.poll(alarm_row, 2.4, first=saved)
        if row:
            self.done_change(rep, "alarm", {"time": f"{hh:02d}:{mm:02d}"}, f"alarm row {row!r}")
            return
        rep.error = f"no {h12}:{mm:02d}{half} alarm in the list after Save"

    async def do_calendar_event(self, step: Step, rep: StepReport) -> None:
        rep.path = "rule"
        title, when = str(step.args["title"]), str(step.args["when"])
        if self.platform_key() == "windows":
            rep.error = "no calendar app on this Windows machine (Outlook needs an account)"
            self.ask = "There's no calendar app set up on this PC, so I can't add the event. Should I do something else?"
            return
        r = await self.open_named("Calendar", rep)
        if r is None:
            return
        quick = find_ref(r, "New Quick Event", "textbox")
        if not quick:
            add = find_ref(r, "Add Event", "button")
            if not add:
                rep.error = "no Add Event button in Calendar"
                return
            r = await self.act({"op": "click", "ref": add})
            quick = find_ref(r, "New Quick Event", "textbox") or find_ref(await self.snap(budget=3000), "New Quick Event", "textbox")
        if not quick:
            rep.error = "Calendar's quick event field did not open"
            return
        # the quick event field reads natural language ("lunch with priya next tuesday at noon")
        await self.act({"op": "type", "ref": quick, "text": f"{title} {when}", "submit": True})
        for _ in range(12):  # every POLL_SECONDS for up to 3 s (was 3 looks 1 s apart)
            await self.nap(POLL_SECONDS)
            try:
                got = await self.call("find", {"text": title, "k": 5}, skill="voice")
            except MacroStop:
                got = None
            text = got.text if got is not None and got.ok else ""
            m = re.search(re.escape(title) + r"[^\n]*?Starts on [^\n]*", text, re.I)
            if m:
                break
        else:
            rep.error = f"no {title!r} event shown after the quick event"
            return
        # the new event's edit popover stays open and the event is only saved when it closes: ESCAPE there
        # discards it. Add Event closes (saves) it, then ESCAPE closes the empty quick event field
        r = await self.snap(budget=3000)
        add = find_ref(r, "Add Event", "button")
        if not add:
            rep.error = "the new event's popover could not be closed to save it (no Add Event button)"
            return
        await self.act({"op": "click", "ref": add})
        await self.nap(0.8)
        await self.press("ESCAPE")
        await self.nap(0.8)
        try:
            got = await self.call("find", {"text": title, "k": 5}, skill="voice")
        except MacroStop:
            got = None
        kept = re.search(re.escape(title) + r"[^\n]*?Starts on [^\n]*", got.text if got is not None and got.ok else "", re.I)
        if kept:
            self.done_change(rep, "calendar_event", {"title": title, "when": when}, kept.group(0))
        else:
            rep.error = f"the {title!r} event was not kept after its popover closed"

    async def tab_titles(self) -> tuple[str, int]:
        r = await self.snap()
        return self.front_title(), len([w for w in window_list(r) if is_browser_title(str(w.get("title") or ""))])

    NEW_TAB_TITLE = re.compile(r"\b(new tab|start page|favorites|untitled)\b", re.I)

    async def do_new_tab(self, step: Step, rep: StepReport) -> None:
        rep.path = "rule"
        if not await self.to_browser():
            rep.error = "no browser window to open a tab in"
            return
        before, _ = await self.tab_titles()
        await self.press("CTRL+T" if self.platform_key() == "windows" else "CMD+T")
        for _ in range(3):
            await self.nap(0.8)
            after, _ = await self.tab_titles()
            if self.NEW_TAB_TITLE.search(after) and (after != before or not self.NEW_TAB_TITLE.search(before)):
                self.done_change(rep, "new_tab", {}, f"front tab was {before!r}, now {after!r}")
                return
        rep.error = f"no new tab in front (front window {after!r})"

    ZOOM_SHOWN = re.compile(r"(?i)\bzoom\b[^\d]{0,12}(\d{2,3})\s*%")

    async def do_zoom(self, step: Step, rep: StepReport) -> None:
        """v8: the browser page's zoom, one step in or out (the browser's own Ctrl/Cmd + '=' or '-', by ref on the
        browser window); verified when the browser shows a zoom level other than 100%."""
        rep.path = "rule"
        out = step.args.get("direction") == "out"
        mod = "CTRL" if self.platform_key() == "windows" else "CMD"
        chord = f"{mod}+-" if out else (f"{mod}+=" if self.platform_key() == "windows" else f"{mod}+EQUALS")
        if not step.args.get("page", True) and self.app_window_in_front():
            # v8 review: a bare "zoom in" with an app's window in front (Preview, Photos, a text editor) is that app's
            # own zoom, the same keys; never the browser brought forward. Its zoom level can't be read: unverified
            app = clean_title(self.front_title())
            if not await self.press(chord):
                rep.error = f"the zoom keys were not taken by {app!r}"
                return
            rep.ok, rep.soft = True, True
            rep.evidence = f"pressed {chord} in {app!r}; couldn't read its zoom level"
            self.unverified.append(rep.evidence)
            return
        if not await self.to_browser():
            rep.error = "no web page in front to zoom"
            return
        before = self.front_title()
        if not await self.press(chord):
            rep.error = "the zoom keys were not taken"
            return
        await self.nap(0.4)
        try:
            got = await self.call("find", {"text": "Zoom"}, skill="voice")
        except MacroStop:
            got = None
        shown = next((m for m in (self.ZOOM_SHOWN.search(elem_label(e)) for e in (elements_of(got) if got is not None and got.ok else []))
                      if m), None)
        rep.ok = True
        if shown is not None and shown.group(1) != "100":
            self.done_change(rep, "zoom", {"direction": "out" if out else "in"},
                             f"{clean_title(before)!r} is now at {shown.group(1)}% zoom")
            return
        rep.evidence = f"pressed {chord} on {clean_title(before)!r}"

    BOOKMARK_DONE = re.compile(r"\b(favorite added|added to favorites|bookmark added|favorite edited)\b", re.I)

    async def do_bookmark(self, step: Step, rep: StepReport) -> None:
        """The browser's add-bookmark shortcut, then its own confirm (Safari's Add sheet, Edge's Done flyout)."""
        rep.path = "rule"
        if not await self.to_browser():
            rep.error = "no browser window to bookmark"
            return
        page = self.front_title()
        if not page or self.NEW_TAB_TITLE.search(page):
            rep.error = "no page to bookmark in front"
            return
        windows = self.platform_key() == "windows"
        await self.press("CTRL+D" if windows else "CMD+D")
        for _ in range(3):
            await self.nap(0.8)
            r = await self.snap()
            said = self.BOOKMARK_DONE.search(" ".join(elem_label(e) for e in elements_of(r))) if r else None
            dialog = active_title(r) if r is not None else ""
            said = said or self.BOOKMARK_DONE.search(dialog)
            confirm = find_ref(r, "Done", "button") if windows else find_ref(r, "Add", "button")
            if confirm:
                await self.act({"op": "click", "ref": confirm})
                await self.nap(0.5)
                r = await self.snap()
                # closed: the flyout's window is no longer in front (Edge's is its own window), or no confirm button
                if (dialog and active_title(r) != dialog) or find_ref(r, "Done" if windows else "Add", "button") is None:
                    self.done_change(rep, "bookmark", {"page": page},
                                     f"{said.group(0) if said else 'bookmark dialog'} for {page!r} confirmed")
                    return
                rep.error = "the bookmark dialog did not close"
                return
        rep.error = "the bookmark dialog did not show"

    async def do_confirm(self, step: Step, rep: StepReport) -> None:
        res = await self.skill("shortcut", {"keys": "RETURN", "times": None})
        self.settle(rep, res, "rule")

    async def _skill_step(self, rep: StepReport, name: str, args: dict[str, Any]) -> None:
        res = await self.skill(name, args)
        self.settle(rep, res, "skill")

    async def do_save(self, step: Step, rep: StepReport) -> None:
        await self._skill_step(rep, "save", {})

    async def do_save_as(self, step: Step, rep: StepReport) -> None:
        await self._skill_step(rep, "save_as", {"path": step.args["path"], "menu": None, "format": None})

    async def open_from(self, step: Step, rep: StepReport) -> bool:
        """The item was said with where it is ("the essay outline in my documents"): open that folder first."""
        sub = StepReport(Step("open_folder", {"folder": step.args["from"]}, step.source).record())
        await self.do_open_folder(Step("open_folder", {"folder": step.args["from"]}, step.source), sub)
        if not (sub.ok and sub.verified):
            rep.path, rep.error = sub.path or "rule", f"could not open {step.args['from']!r}: {sub.error or 'not shown'}"
            return False
        return True

    async def do_rename(self, step: Step, rep: StepReport) -> None:
        if step.args.get("from") and not await self.open_from(step, rep):
            return
        new_name = str(step.args["new_name"])
        if not re.search(r"\.[A-Za-z0-9]{1,5}$", new_name):
            # the file browser shows extensions ("draft.txt"): a new name said without one keeps the file's own, so the
            # rename never changes the file's type (and Explorer's "change the extension?" prompt never comes up)
            try:
                got = await self.call("find", {"text": str(step.args["item"]), "k": 20}, skill="voice")
            except MacroStop:
                got = None
            listed = [elem_label(e) for e in (elements_of(got) if got is not None and got.ok else [])]
            exts = {m.group(0) for t in listed if same_file(t, str(step.args["item"]))
                    for m in [re.search(r"\.[A-Za-z0-9]{1,5}$", t.strip())] if m and norm_label(t) != norm_label(str(step.args["item"]))}
            if len(exts) == 1:
                new_name += exts.pop()
                self.trace.write("voice_rename_keeps_extension", new_name=new_name)
        await self._skill_step(rep, "rename", {"item": step.args["item"], "new_name": new_name})
        m = re.match(r"'(.+)' is listed but '(.+)' is still there", rep.evidence or "")
        if rep.ok and not rep.verified and m:
            # Finder's file list can keep the old row in its cached collection right after an inline rename: a
            # fresh tree decides
            await self.nap(1.0)
            await self.snap(budget=3000)
            try:
                got = await self.call("find", {"text": m.group(2), "k": 20}, skill="voice")
            except MacroStop:
                got = None
            data = got.data if got is not None and got.ok and isinstance(got.data, dict) else {}
            matches = data.get("matches") if isinstance(data.get("matches"), list) else None
            old_left = matches is None or any(str(x.get("text") or "").casefold() == m.group(2).casefold()
                                              for x in matches if isinstance(x, dict))
            if not old_left:
                rep.verified = True
                rep.evidence = f"a fresh tree lists no {m.group(2)!r} after the rename to {m.group(1)!r}"
                self.mark_verified("rename", {"item": step.args["item"], "new_name": new_name}, rep.evidence)

    async def do_replace(self, step: Step, rep: StepReport) -> None:
        await self._skill_step(rep, "replace_text", {"text": step.args["text"], "find": step.args["find"], "every": None,
                                                     "target": None})

    async def do_copy(self, step: Step, rep: StepReport) -> None:
        if step.args.get("from") and not await self.open_from(step, rep):
            return
        item, dest = step.args["item"], step.args["destination"]
        res = await self.skill("copy_files", {"item": item, "destination": dest})
        self.settle(rep, res, "skill")
        if res.ok and not res.verified and dest in USER_FOLDERS.values():
            # the paste lands a moment after the skill's one look at the folder: look again, bounded
            for _ in range(6):
                await self.nap(0.5)
                try:
                    got = await self.call("find", {"text": item, "k": 10}, skill="voice")
                except MacroStop:
                    got = None
                hits = [m for m in ((got.data or {}).get("matches") or []) if same_file(str(m.get("text") or ""), item)] \
                    if got is not None and got.ok else []
                if hits and dest.casefold() in self.front_title().casefold():
                    rep.ok = rep.verified = True
                    rep.evidence = f"{hits[0].get('text')!r} is listed in {dest}"
                    self.mark_verified("copy_files", {"item": item, "destination": dest}, rep.evidence)
                    return

    async def do_move(self, step: Step, rep: StepReport) -> None:
        if step.args.get("from") and not await self.open_from(step, rep):
            return
        item, dest = step.args["item"], step.args["destination"]
        if dest not in USER_FOLDERS.values():
            await self._skill_step(rep, "move_item", {"item": item, "destination": dest})
            return
        # a user folder (Desktop, Documents, ...) is no subfolder here: cut, open it from the sidebar, paste-move
        windows = self.platform_key() == "windows"
        res = await self.front_file_browser()
        if res.ok:
            res = await self.skill("find_and_select", {"item": item, "search": None})
        if not (res.ok and res.verified):
            self.settle(rep, res, "skill")
            return
        row = await self.item_ref(item)  # never the navigation pane's selected folder: a cut there moves the folder
        if not row:
            rep.error = f"{item!r} is not listed"
            return
        await self.press("CTRL+X" if windows else "CMD+C", row)
        await self.do_open_folder(Step("open_folder", {"folder": dest}, step.source), rep)
        if not rep.verified:
            return
        rep.ok = rep.verified = False
        await self.press("CTRL+V" if windows else "CMD+OPTION+V")
        rep.path = "skill"
        for _ in range(6):
            await self.nap(0.5)
            try:
                got = await self.call("find", {"text": item, "k": 10}, skill="voice")
            except MacroStop:
                got = None
            hits = [m for m in ((got.data or {}).get("matches") or []) if same_file(str(m.get("text") or ""), item)] \
                if got is not None and got.ok else []
            if hits:
                rep.ok = rep.verified = True
                rep.evidence = f"{hits[0].get('text')!r} is listed in {dest}"
                self.mark_verified("move_item", {"item": item, "destination": dest}, rep.evidence)
                return
        rep.error = f"{item!r} is not listed in {dest} after the paste"


    # ------------------------------------------------------------------ files, folders, notes, reminders

    def file_browser_app(self) -> str:
        return "File Explorer" if self.platform_key() == "windows" else "Finder"

    async def front_file_browser(self) -> SkillResult:
        """The file browser's window in front (the one the user is looking at, if any). On Windows, opening File
        Explorer by name makes a new window on Home: the Explorer window already in front is raised by its title."""
        app = self.file_browser_app()
        front = clean_title(self.front_title() or "")
        if app == "File Explorer" and front.endswith(" - File Explorer") and not front.startswith("Home - "):
            res = await self.skill("open_app", {"app": app, "window": front})
            if res.ok:
                return res
        return await self.skill("open_app", {"app": app, "window": None})

    async def press(self, chord: str, row: str | None = None) -> bool:
        """A key on the front surface. With ``row``, the row is selected in the same batch first (the way the skills
        send CMD+C), since a key that names an element ref is refused for most elements. Otherwise keyless, with the
        front window's first ref as the fallback when the server can't tell the surface."""
        if row:
            got = await self.act({"op": "select", "ref": row}, {"op": "key", "chord": chord})
            if got is not None and got.ok:
                return True
        windows = self.platform_key() == "windows"
        got = None
        if not windows:  # on Windows a terminal can hold focus: never a keyless key there (see SHELL_WINDOW)
            got = await self.act({"op": "key", "chord": chord})
            if got is not None and got.ok:
                return True
        ref = next((str(e["ref"]) for e in elements_of(self._last_receipt) if e.get("ref")), None) if self._last_receipt else None
        if ref and (not row or windows):
            got = await self.act({"op": "key", "chord": chord, "ref": ref})
        return bool(got is not None and got.ok)

    async def item_ref(self, item: str) -> str | None:
        """The listed item's own ref (a find match that is the named file), never the navigation pane's current folder,
        which is selected too in File Explorer: a copy or a menu on that one acts on the whole folder."""
        try:
            got = await self.call("find", {"text": item, "k": 20}, skill="voice")
        except MacroStop:
            got = None
        hits = [e for e in (elements_of(got) if got is not None and got.ok else []) if same_file(elem_label(e), item)
                and e.get("ref") and str(e.get("type") or "") != "navigation" and "tree" not in str(e.get("role") or "")]
        return str(hits[0]["ref"]) if hits else None

    def selected_ref(self) -> str | None:
        r = self._last_receipt
        picked = [e for e in (elements_of(r) if r is not None else []) if e.get("selected") and e.get("ref")]
        # the navigation pane's current folder is selected too (Explorer's tree): the item is the selected one outside it
        items = [e for e in picked if re.search(r"(?i)option|listitem|list item|row|cell|dataitem", str(e.get("role") or ""))] \
            or [e for e in picked if "tree" not in str(e.get("role") or "").casefold()
                and str(e.get("type") or "") != "navigation" and str(e.get("kind") or "") != "tree"
                and str(e.get("role") or "") != "unknown"]
        if items or picked:
            return str((items or picked)[0]["ref"])
        return next((str(e["ref"]) for e in (elements_of(r) if r is not None else []) if e.get("ref")), None)

    async def opened_item(self, item: str, tries: int = 8) -> bool:
        """A file opened when a window whose title names it is in front ("poem.txt - Notepad", "budget.txt")."""
        want = [w for w in re.findall(r"[\w']+", item.casefold()) if w not in ("txt", "rtf", "doc", "docx", "pdf")]
        title = ""
        for i in range(tries):
            await self.snap()
            title = self.front_title()
            have = re.findall(r"[\w']+", title.casefold())
            if want and all(w in have for w in want) and not same_place(title, self.file_browser_app()):
                self.mark_verified("landed", {}, f"front window {title!r}")
                return True
            await self.nap(0.5)
        self.trace.write("voice_not_landed", label=item, title=title)
        return False

    async def do_open_folder(self, step: Step, rep: StepReport) -> None:
        """A user folder (Desktop, Documents, Downloads, ...) from the file browser's sidebar: a place step there."""
        res = await self.front_file_browser()
        if not res.ok:
            self.settle(rep, res, "rule")
            return
        self.current_app = self.file_browser_app()
        folder = step.args["folder"]
        go = {"Desktop": "CMD+SHIFT+D", "Documents": "CMD+SHIFT+O", "Downloads": "CMD+OPTION+L", "Home": "CMD+SHIFT+H"}
        if self.platform_key() != "windows" and folder in go:
            # Finder's Go menu: every user folder, whether or not the sidebar lists it
            if await self.press(go[folder]) and await self.landed(folder if folder != "Home" else self.front_title() or folder, tries=4):
                rep.path, rep.ok, rep.verified, rep.evidence = "rule", True, True, f"{folder} is open"
                return
        await self.do_go_to(Step("go_to", {"place": folder}, step.source), rep)

    async def do_new_folder(self, step: Step, rep: StepReport) -> None:
        place = step.args.get("place")
        if place:
            await self.do_open_folder(Step("open_folder", {"folder": place}, step.source), rep)
            if not rep.verified:
                return
        else:
            res = await self.front_file_browser()
            if not res.ok:
                self.settle(rep, res, "rule")
                return
        res = await self.skill("create_new", {"name": step.args["name"], "kind": "folder", "menu": None})
        self.settle(rep, res, "skill")

    async def do_add_note(self, step: Step, rep: StepReport) -> None:
        await self._new_in_app(rep, "Notes", "note", step.args["text"])

    async def do_add_reminder(self, step: Step, rep: StepReport) -> None:
        await self._new_in_app(rep, "Reminders", "reminder", step.args["text"])

    async def _new_in_app(self, rep: StepReport, app: str, kind: str, text: str) -> None:
        if self.platform_key() == "windows":
            rep.path, rep.error = "rule", f"no {app} app on Windows"
            return
        res = await self.skill("open_app", {"app": app, "window": None})
        if not res.ok:
            self.settle(rep, res, "rule")
            return
        self.current_app = app
        res = await self.skill("create_new", {"name": text, "kind": kind, "menu": None})
        self.settle(rep, res, "skill")

    async def do_find_file(self, step: Step, rep: StepReport) -> None:
        """The file browser's own search: the name typed into its search field, then the matching result selected."""
        if step.args.get("from") and not await self.open_from(step, rep):
            return
        name = step.args["name"]
        res = await self.front_file_browser()
        if not res.ok:
            self.settle(rep, res, "rule")
            return
        res = await self.skill("find_and_select", {"item": name, "search": None})
        if res.ok and res.verified:
            self.settle(rep, res, "skill")
            return
        rep.path = "skill"
        await self.press("CTRL+F" if self.platform_key() == "windows" else "CMD+F")
        snap = await self.snap()
        field_ = next((e for e in (elements_of(snap) if snap is not None else []) if e.get("ref") and re.search(
            r"search|textfield|edit", str(e.get("role") or ""), re.I) and re.search(r"(?i)search", elem_label(e) or "search")), None)
        if field_ is not None:
            await self.act({"op": "type", "ref": field_["ref"], "text": name, "replace": True, "submit": True})
        elif self.platform_key() != "windows":
            # Finder's toolbar search field has the focus after CMD+F but isn't in the tree: type into the focus
            typed = await self.act({"op": "type", "text": name, "submit": True})
            if typed is None or not typed.ok:
                rep.error = "no search field took the name"
                return
        else:
            rep.error = "no search field"
            return
        for _ in range(10):
            await self.nap(0.8)
            try:
                got = await self.call("find", {"text": name, "k": 10}, skill="voice")
            except MacroStop:
                got = None
            found = [m for m in ((got.data or {}).get("matches") or []) if m.get("ref") and m.get("type") in ("row", "navigation")
                     and norm_label(str(m.get("text") or "")).startswith(norm_label(name))] if got is not None and got.ok else []
            hits = [m for m in found if same_file(str(m.get("text") or ""), name)]
            if not hits and found:
                near = list(dict.fromkeys(str(m.get("text")) for m in found))[:3]
                self.ask = f"I can't find a file called {name!r}. Did you mean {' or '.join(repr(n) for n in near)}?"
                rep.path, rep.error = "ask", f"no file is called {name!r}"
                return
            if hits:
                sel = await self.act({"op": "select", "ref": hits[0]["ref"]})
                if sel is not None and sel.ok:
                    rep.ok = rep.verified = True
                    rep.evidence = f"found and selected {hits[0].get('text')!r}"
                    self.mark_verified("find_and_select", {"item": name}, rep.evidence)
                    return
                rep.error = f"found {hits[0].get('text')!r} but could not select it"
                return  # the same select on an unchanged screen fails the same way
        rep.error = f"the search found no {name!r}"

    async def do_open_item(self, step: Step, rep: StepReport) -> None:
        """Select the file in the file browser (searching when it isn't listed), open it, and see its window."""
        opened_ref: str | None = None
        here: dict[str, Any] | None = None
        if step.args.get("from") and not await self.open_from(step, rep):
            return
        item = step.args["item"]
        if step.args.get("from"):
            res = await self.skill("find_and_select", {"item": item, "search": None})
            if not (res.ok and res.verified):
                self.settle(rep, res, "skill")
                return
        else:
            # no folder named: the folder the file browser shows (the one the user is looking at), else the home
            # folder's search (one match opens; several are a question; none is said)
            res = await self.front_file_browser()
            if not res.ok:
                self.settle(rep, res, "skill")
                return
            here = await self.listed_here(item)
            opened_ref = str(here["ref"]) if here is not None and here.get("ref") else None
            if here is not None:
                sel = await self.act({"op": "select", "ref": here["ref"]})
                if sel is None or not sel.ok:
                    rep.error = f"found {elem_label(here)!r} but could not select it"
                    return
                self.mark_verified("find_and_select", {"item": item}, f"{elem_label(here)!r} is in the open folder")
            elif not await self.search_home(item, rep):
                return
        chord = "ENTER" if self.platform_key() == "windows" else "CMD+DOWN"
        await self.press(chord, opened_ref or await self.item_ref(item) or self.selected_ref())
        rep.path = "skill"
        # v6: the listed file's own name says what it is ("doorbell recording.aiff" for "the doorbell recording"): a
        # sound, a film, a PDF or a picture opens in its viewer, never in the text editor
        listed = elem_label(here) if here is not None else ""
        named = listed if re.search(r"\.\w{2,4}$", listed) else item
        app = step.args.get("app") or ("Notepad" if self.platform_key() == "windows" else "TextEdit") \
            if re.search(r"(?i)\.(?:txt|rtf|md|log|csv)$", named) or not re.search(r"\.\w{2,4}$", named) else step.args.get("app")
        started = time.monotonic()
        if not app and self.platform_key() == "macos":
            app = next((a for pat, a in MAC_VIEWERS if re.search(pat, named)), None)
            if app:
                # v8: the Mac's own default for this file type decides the app (a sound opens in Music on some
                # Macs, not QuickTime): asked of Launch Services for Finder's selection (read-only)
                app = await self.mac_opener() or app
        if app and self.platform_key() == "windows":
            await self.pick_open_with(app)
        if app:
            # v8: the opened document usually comes to the front by itself; a look first, then the app's own list of
            # open documents (a read-only shell readback), and only then one raise of the app (an app the grounder
            # can't observe waits out a 5 s timeout per open: three tries of two opens took 30 s or more). Every
            # stage only while the step is inside OPEN_ITEM_SECONDS
            stem = re.sub(r"\.\w{2,4}$", "", item)
            if await self.opened_item(item, tries=3):
                rep.ok = rep.verified = True
                rep.evidence = f"{item} is open"
                return
            if await self.opened_by_shell(app, item, rep):
                return
            if self.platform_key() == "macos" and app.casefold() in self.MAC_PLAYERS:
                # v8: a player (Music, TV) imports the file, then starts it: seconds on a slow Mac. Its now-playing
                # track is polled (read-only); a player has no document window to raise by the file's name
                while time.monotonic() - started < self.OPEN_ITEM_SECONDS - 1:
                    await self.nap(0.8)
                    if await self.opened_by_shell(app, item, rep):
                        return
                rep.error = f"{item} did not start playing in {app}"
                return
            if time.monotonic() - started < self.OPEN_ITEM_SECONDS - 6:
                raised = await self.skill("open_app", {"app": app, "window": None}, retries=0)
                if getattr(raised, "ok", True) and not await self.opened_item(item, tries=3) \
                        and time.monotonic() - started < self.OPEN_ITEM_SECONDS - 6:
                    await self.skill("open_app", {"app": app, "window": stem}, retries=0)
        left = self.OPEN_ITEM_SECONDS - (time.monotonic() - started)
        if left > 0 and await self.opened_item(item, tries=max(2, min(8, int(left / 0.7)))):
            rep.ok = rep.verified = True
            rep.evidence = f"{item} is open"
        elif app and time.monotonic() - started < self.OPEN_ITEM_SECONDS and await self.opened_by_shell(app, item, rep):
            return
        else:
            rep.error = f"{item} did not open"

    OPEN_WITH = re.compile(r"(?i)^(?:select an app to open this|how do you want to open (?:this|this file)|open with)\b")

    async def pick_open_with(self, app: str) -> bool:
        """v8, Windows: a file type with no default app opens Windows' app picker ("Select an app to open this .txt
        file") instead of the file. The app the step names (the default for its type: Notepad for text) is picked by
        its ref, then "Just once" by its ref: never "Always" (no default is changed). True when it was picked."""
        r = self._last_receipt
        data = r.data if r is not None and isinstance(r.data, dict) else {}
        named = " ".join(str((st.get("focus_readback") or {}).get("name") or "") for st in data.get("steps") or []
                         if isinstance(st, dict))
        if not self.OPEN_WITH.search(named.strip()):
            return False
        try:
            look = await self.call("snapshot", {}, skill="voice")
        except MacroStop:
            return False
        es = [e for e in elements_of(look) if e.get("ref")] if look is not None and look.ok else []
        pick = next((e for e in es if norm_label(elem_label(e)) == norm_label(app)), None)
        once = next((e for e in es if norm_label(elem_label(e)) == "just once" and "button" in str(e.get("role") or "button")), None)
        self.trace.write("voice_open_with", app=app, title=active_title(look)[:80] if look is not None else "",
                         app_found=pick is not None, once_found=once is not None)
        if pick is None or once is None:
            return False
        got = await self.act({"op": "click", "ref": pick["ref"]})
        if got is None or not got.ok:
            return False
        await self.act({"op": "click", "ref": once["ref"]})
        return True

    OPEN_ITEM_SECONDS = 14.0  # v8: a failed open_item gives up within this (after the open key)
    WIN_PROCESS = {"notepad": "notepad", "paint": "mspaint", "wordpad": "wordpad", "photos": "Microsoft.Photos",
                   "media player": "Microsoft.Media.Player"}

    MAC_PLAYERS = frozenset({"music", "tv"})  # apps that load a file as a track, not a document

    async def mac_opener(self) -> str | None:
        """v8, macOS: the app Finder's selected file opens with by default (Launch Services, read-only), or None
        without a shell."""
        from .shell import mac_selection_opener

        if self.target_shell() is None:
            return None
        got = await self.shell_readback(mac_selection_opener(), "file opener")
        app = str((got or {}).get("APP") or "").strip()
        return app or None

    async def opened_by_shell(self, app: str, item: str, rep: StepReport) -> bool:
        """v8: the file is open when ``app``'s own list of open documents (macOS: its documents; Windows: its
        window titles) names it, read through the target's shell (read-only). False without a shell."""
        from .shell import mac_app_documents, mac_now_playing, win_app_windows

        if self.target_shell() is None:
            return False
        if self.platform_key() == "windows":
            proc = self.WIN_PROCESS.get(app.casefold())
            if not proc:
                return False
            got = await self.shell_readback(win_app_windows(proc), "app windows")
        elif app.casefold() in self.MAC_PLAYERS:
            got = await self.shell_readback(mac_now_playing(app), "now playing")
        else:
            got = await self.shell_readback(mac_app_documents(app), "app documents")
        names = [n for n in str((got or {}).get("NAMES") or "").split("|") if n.strip()]
        want = [w for w in re.findall(r"[\w']+", re.sub(r"\.\w{2,4}$", "", item).casefold())]
        hit = next((n for n in names if want and all(w in re.findall(r"[\w']+", n.casefold()) for w in want)), None)
        if hit is None:
            return False
        rep.ok = rep.verified = True
        rep.path = "skill+shell"
        rep.evidence = f"{app} has {hit!r} open"
        self.mark_verified("landed", {}, rep.evidence)
        return True

    HOME_SEARCH_SECONDS = 8.0

    async def listed_here(self, item: str) -> dict[str, Any] | None:
        """The file in the folder the file browser shows (exactly one row that is that file), else None."""
        try:
            got = await self.call("find", {"text": item, "k": 20}, skill="voice")
        except MacroStop:
            return None
        rows = {norm_label(elem_label(m)): m for m in (elements_of(got) if got is not None and got.ok else [])
                if m.get("ref") and same_file(elem_label(m), item) and not FIELD_ROLE.search(str(m.get("role") or ""))
                and not re.search(r"(?i)sidebar|navigation", str(m.get("parent") or "") + str(m.get("type") or ""))}
        return next(iter(rows.values())) if len(rows) == 1 else None

    async def search_home(self, item: str, rep: StepReport) -> bool:
        """The file browser's search over the user's home folder (Finder: Home, Find, the home scope; File
        Explorer: the user folder, its search box), then the results that are that file. Exactly one: selected
        (True). Several: ask which one. None: say so. Never a guess."""
        rep.path = "search"
        windows = self.platform_key() == "windows"
        home = await self.open_home()
        if not home:
            rep.error = "could not open the home folder to search it"
            return False
        if not await self.type_search(item, home):
            rep.error = "no search field took the name"
            return False
        hits: list[dict[str, Any]] = []
        near: list[str] = []
        typed_at = time.monotonic()
        deadline = typed_at + self.HOME_SEARCH_SECONDS
        stable, last = 0, None
        while time.monotonic() < deadline:
            await self.nap(POLL_SECONDS * 2)
            try:
                got = await self.call("find", {"text": item, "k": 20}, skill="voice")
            except MacroStop:
                got = None
            # results: rows and items of the result list, not the sidebar, not the search field holding the typed name
            rows = [m for m in (elements_of(got) if got is not None and got.ok else [])
                    if str(m.get("type") or "row") in ("row", "control") and m.get("ref")
                    and not re.search(r"(?i)sidebar|navigation", str(m.get("parent") or ""))
                    and not FIELD_ROLE.search(str(m.get("role") or "")) and m.get("role") != "radio"]
            names = [elem_label(m) for m in rows]
            # one entry per result row (two files of one name in two folders are two rows with the same label)
            hits = list({str(m["ref"]): m for m in rows if same_file(elem_label(m), item)}.values())
            near = list(dict.fromkeys(n for n in names if all(w in norm_label(n) for w in norm_label(item).split())))[:3]
            key = (len(hits), tuple(names[:10]))
            stable = stable + 1 if key == last else 0
            last = key
            if hits and stable >= 2 and time.monotonic() >= typed_at + 1.5:
                break  # the results stopped changing (the search fills them in over a second or two)
        self.trace.write("voice_home_search", item=item, hits=len(hits), near=len(near))
        if len(hits) == 1:
            sel = await self.act({"op": "select", "ref": hits[0]["ref"]})
            if sel is not None and sel.ok:
                self.mark_verified("find_and_select", {"item": item}, f"the home folder search found {elem_label(hits[0])!r}")
                return True
            rep.error = f"found {elem_label(hits[0])!r} but could not select it"
            return False
        if len(hits) > 1:
            names = list(dict.fromkeys(elem_label(h) for h in hits))
            self.ask = (f"Which one: {' or '.join(repr(n) for n in names[:3])}?" if len(names) > 1 else
                        f"I found {len(hits)} files called {names[0]!r} in your home folder. Which folder is the one you mean?")
            rep.path, rep.error = "ask", f"{len(hits)} files match {item!r}"
            return False
        if near:
            self.ask = f"I can't find a file called {item!r}. Did you mean {' or '.join(repr(n) for n in near)}?"
            rep.path, rep.error = "ask", f"no file is called {item!r}"
            return False
        self.ask = f"I couldn't find a file called {item!r} in your home folder."
        rep.path, rep.error = "ask", f"the home folder search found no {item!r}"
        return False

    async def open_home(self) -> str:
        """The home folder in the file browser; its name ("" when it didn't open)."""
        if self.platform_key() == "windows":
            res = await self.front_file_browser()
            if not res.ok:
                return ""
            field_ = await self.explorer_address()
            if field_ is None:
                return ""
            await self.act({"op": "type", "ref": field_, "text": "%USERPROFILE%", "replace": True, "submit": True})
            title = await self.until_title("", "%userprofile%", time.monotonic() + 4.0)
            return re.split(r" [-\u2013\u2014] ", title)[0] if title else ""
        if not await self.press("CMD+SHIFT+H"):
            return ""
        await self.snap()
        return self.front_title()

    async def explorer_address(self) -> str | None:
        """File Explorer's address field (its breadcrumb bar turns into an edit when clicked)."""
        try:
            got = await self.call("find", {"text": "Address"}, skill="voice")
        except MacroStop:
            return None
        cands = [e for e in elements_of(got) if e.get("ref") and norm_label(elem_label(e)).startswith("address")]
        edit = next((e for e in cands if FIELD_ROLE.search(str(e.get("role") or ""))), None)
        if edit is not None:
            return str(edit["ref"])
        if cands:
            clicked = await self.act({"op": "click", "ref": cands[0]["ref"]})
            edit = next((e for e in elements_of(clicked) if e.get("ref") and FIELD_ROLE.search(str(e.get("role") or ""))
                         and norm_label(elem_label(e)).startswith("address")), None) if clicked is not None else None
            return str(edit["ref"]) if edit is not None else None
        return None

    async def type_search(self, item: str, home: str) -> bool:
        """The name typed into the file browser's search, scoped to the home folder."""
        if self.platform_key() == "windows":
            try:
                got = await self.call("find", {"text": "Search"}, skill="voice")
            except MacroStop:
                return False
            box = next((e for e in elements_of(got) if e.get("ref") and FIELD_ROLE.search(str(e.get("role") or ""))
                        and norm_label(elem_label(e)).startswith("search")), None)
            if box is None:
                return False
            typed = await self.act({"op": "type", "ref": box["ref"], "text": item, "replace": True, "submit": True})
            return bool(typed is not None and typed.ok)
        await self.press("CMD+F")
        snap = await self.snap()
        scope = next((e for e in (elements_of(snap) if snap is not None else []) if "radio" in str(e.get("role") or "")
                      and norm_label(elem_label(e).strip("\u201c\u201d\"")) == norm_label(home)), None)
        if scope is not None and not scope.get("checked"):
            await self.act({"op": "set_checked", "ref": scope["ref"], "checked": True})
            await self.snap()  # the search field's ref from a tree walked after the scope changed
        def search_field() -> dict[str, Any] | None:
            return next((e for e in (elements_of(self._last_receipt) if self._last_receipt is not None else [])
                         if e.get("ref") and re.search(r"(?i)search|textfield|edit|textbox", str(e.get("role") or ""))
                         and re.search(r"(?i)search", elem_label(e) or "search")), None)
        field_ = search_field()
        if field_ is None:
            await self.nap(POLL_SECONDS)  # the search bar slides in after Find
            await self.snap()
            field_ = search_field()
        typed = await self.act({"op": "type", "ref": field_["ref"], "text": item, "replace": True}) if field_ is not None \
            else await self.act({"op": "type", "text": item})
        return bool(typed is not None and typed.ok)

    async def do_duplicate(self, step: Step, rep: StepReport) -> None:
        if step.args.get("from") and not await self.open_from(step, rep):
            return
        item = step.args["item"]
        res = await self.front_file_browser()
        if res.ok:
            res = await self.skill("find_and_select", {"item": item, "search": None})
        if not (res.ok and res.verified):
            self.settle(rep, res, "skill")
            return
        row = await self.item_ref(item)
        if not row:
            rep.error = f"{item!r} is not listed"
            return
        keys = ["CTRL+C", "CTRL+V"] if self.platform_key() == "windows" else ["CMD+D"]
        for i, k in enumerate(keys):
            await self.press(k, row if i == 0 else None)
        rep.path = "skill"
        for _ in range(6):
            await self.nap(0.5)
            snap = await self.snap()
            labels = [elem_label(e) for e in (elements_of(snap) if snap is not None else [])]
            copy = next((lab for lab in labels if re.match(rf"(?i)^{re.escape(item)}\b.*\bcopy\b", lab)), None)
            if copy:
                rep.ok = rep.verified = True
                rep.evidence = f"new item {copy!r}"
                self.mark_verified("copy_files", {"item": item, "destination": "the same folder"}, rep.evidence)
                return
        rep.error = f"no copy of {item!r} appeared"

    async def do_new_text_file(self, step: Step, rep: StepReport) -> None:
        """A new text document with the text, saved under its name in the named folder."""
        windows = self.platform_key() == "windows"
        app = "Notepad" if windows else "TextEdit"
        res = await self.skill("open_app", {"app": app, "window": None})
        if not res.ok:
            self.settle(rep, res, "rule")
            return
        self.current_app = app
        await self.press("CTRL+N" if windows else "CMD+N")
        await self.snap()
        res = await self.skill("append_text", {"text": step.args["text"], "target": None, "new_line": False})
        if not (res.ok and res.verified):
            self.settle(rep, res, "skill")
            return
        folder = step.args.get("place") or "Documents"
        name = step.args["name"] if re.search(r"\.\w{2,4}$", step.args["name"]) else step.args["name"] + ".txt"
        path = f"%USERPROFILE%\\{folder}\\{name}" if windows else f"~/{folder}/{name}"
        res = await self.skill("save_as", {"path": path, "menu": None, "format": None})
        self.settle(rep, res, "skill")
        if rep.verified:
            self.mark_verified("create_new", {"name": step.args["name"], "kind": "file"}, f"saved as {path}")

    # ------------------------------------------------------------------ v5 step types

    def target_shell(self) -> Any:
        """The shell on the target computer (assistant/shell.py; GROUNDER_VOICE_SHELL), or None."""
        if not hasattr(self, "_shell"):
            from .shell import shell_from_env

            self._shell = shell_from_env("windows" if self.platform_key() == "windows" else "macos")
        return self._shell

    async def shell_readback(self, script: str, what: str) -> dict[str, Any] | None:
        """Run a shell builder's script on the target and parse what it printed; None when there is no shell or it
        failed (the step then says it couldn't verify)."""
        from .shell import readback

        sh = self.target_shell()
        if sh is None:
            return None
        started = time.monotonic()
        rc, out = await sh.run(script)
        got = readback(out)
        self.trace.write("voice_shell", what=what, rc=rc, readback=got, ms=round((time.monotonic() - started) * 1000))
        return got if rc == 0 and got else None

    async def do_zip(self, step: Step, rep: StepReport) -> None:
        """A file or folder compressed into a .zip with the file browser's own command (Finder: Compress "X";
        File Explorer: Compress to > ZIP File); verified by the .zip listed next to it (and on disk, when a shell
        reads it)."""
        rep.path = "rule"
        if step.args.get("from") and not await self.open_from(step, rep):
            return
        item = str(step.args["item"])
        res = await self.front_file_browser()

        async def listed_hits() -> list[dict[str, Any]]:
            try:
                got = await self.call("find", {"text": item, "k": 20}, skill="voice")
            except MacroStop:
                got = None
            return [e for e in (elements_of(got) if got is not None and got.ok else []) if same_file(elem_label(e), item)]

        # v6: the item listed in the open folder is selected with its menu in one act below; the skill's select (one
        # act more) only when it isn't listed there
        hits = await listed_hits() if res.ok else []
        if not hits:
            if res.ok:
                res = await self.skill("find_and_select", {"item": item, "search": None})
            if not (res.ok and res.verified):
                self.settle(rep, res, "skill")
                rep.path = "rule"
                if not step.args.get("from"):
                    self.ask = f"I couldn't find {item!r} in the folder that's open. Which folder is it in?"
                return
            # the item's name as listed (with its extension; a row's label can be another column's text) and its own
            # ref: the selected element can be the navigation pane's current folder (Explorer), never the item to zip
            hits = await listed_hits()
        listed = [elem_label(e) for e in hits]
        name = min(listed, key=len) if listed else item
        row = next((str(e["ref"]) for e in hits if e.get("ref") and str(e.get("type") or "") != "navigation"
                    and "tree" not in str(e.get("role") or "")), None) or self.selected_ref()
        if not row:
            rep.error = f"{item!r} is not selected"
            return
        await self.act({"op": "select", "ref": row}, {"op": "context_menu", "ref": row})
        windows = self.platform_key() == "windows"
        snap = await self.snap(budget=6000 if windows else 3000)
        menu = [e for e in elements_of(snap) if e.get("ref") and "menu" in str(e.get("role") or "")] if snap is not None else []
        if windows:
            sub = next((e for e in menu if re.match(r"(?i)^compress to\b", elem_label(e))), None)
            if sub is None:
                rep.error = "the item's menu has no Compress to"
                await self.press("ESCAPE")
                return
            await self.act({"op": "click", "ref": sub["ref"]})
            snap = await self.snap(budget=6000)
            pick = next((e for e in elements_of(snap) if e.get("ref") and re.match(r"(?i)^zip file$", elem_label(e))), None) \
                if snap is not None else None
        else:
            pick = next((e for e in menu if re.match(r"(?i)^compress\b", elem_label(e))), None)
            if pick is None:
                # the context menu's items are not always in the first tree: look them up by name
                try:
                    got = await self.call("find", {"text": "Compress", "k": 5}, skill="voice")
                except MacroStop:
                    got = None
                pick = next((e for e in elements_of(got) if e.get("ref") and re.match(r"(?i)^compress\b", elem_label(e))), None) \
                    if got is not None and got.ok else None
        if pick is None:
            rep.error = "the item's menu has no zip command"
            await self.press("ESCAPE")
            return
        clicked = await self.act({"op": "click", "ref": pick["ref"]})
        if windows:
            # File Explorer names the new .zip in an inline editor: Enter keeps its name, once the editor is there
            # (v6: polled, not a fixed second; Enter on a plain selected row would open it)
            base = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name).casefold()
            editor = lambda r: any("edit" in str(e.get("role") or "").casefold() and base in
                                   f"{elem_label(e)} {e.get('value') or ''}".casefold() for e in elements_of(r))
            await self.poll(editor, POLL_SECONDS * 6, first=clicked, budget=6000)
            await self.press("RETURN")
        zipped = re.sub(r"(?i)\.zip$", "", name) + ".zip"
        stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name) if not windows and "." in name else name
        wanted = {zipped.casefold(), (stem + ".zip").casefold()}
        for look in range(12):
            if look:
                await self.nap(POLL_SECONDS * 2)
            try:
                got = await self.call("find", {"text": re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name), "k": 20}, skill="voice")
            except MacroStop:
                got = None
            labels = [elem_label(e) for e in (elements_of(got) if got is not None and got.ok else [])]
            hit = next((lab for lab in labels if lab.casefold() in wanted), "")
            if hit:
                self.done_change(rep, "zip", {"item": name}, f"{hit!r} is listed next to {name!r}")
                return
        rep.error = f"no {zipped!r} appeared after the zip command"

    async def do_screenshot(self, step: Step, rep: StepReport) -> None:
        """A screenshot of the whole screen saved where the system saves them, verified by the new image file. The
        shell takes it when there is one (Windows refuses Win+PrintScreen to tiny-grounder); otherwise macOS takes it
        with Cmd-Shift-3 and the step is unverified (no way to see the file)."""
        from .shell import mac_screenshot, win_screenshot

        rep.path = "shell"
        windows = self.platform_key() == "windows"
        got = await self.shell_readback(win_screenshot() if windows else mac_screenshot(), "screenshot")
        if got is not None:
            if got.get("SHOT") and int(got.get("SIZE") or 0) > 1000:
                self.done_change(rep, "screenshot", {}, f"saved {got['SHOT']!r} ({got['SIZE']} bytes)")
                return
            rep.error = "the screenshot file was not written"
            return
        if windows:
            rep.error = "no way to capture the screen here (Win+PrintScreen is refused)"
            self.ask = "I can't take screenshots on this PC from here. Should I open the Snipping Tool for you?"
            return
        rep.path = "rule"
        ok = await self.press("CMD+SHIFT+3")
        rep.ok, rep.soft = ok, ok
        rep.evidence = "pressed Cmd-Shift-3; couldn't check that the image was saved"
        if ok:
            self.unverified.append(rep.evidence)

    async def do_reminder_done(self, step: Step, rep: StepReport) -> None:
        """An existing reminder marked completed: its row's completion button in Reminders, read back from the row
        ("Completed, X") and, when a shell is there, from Reminders' own store."""
        from .shell import mac_reminder_state

        rep.path = "rule"
        text = str(step.args["text"])
        if self.platform_key() == "windows":
            rep.error = "no Reminders app on Windows"
            self.ask = "There's no reminders app on this PC. Where is that to-do kept?"
            return
        res = await self.skill("open_app", {"app": "Reminders", "window": None})
        if not res.ok:
            self.settle(rep, res, "rule")
            return
        snap = await self.snap(budget=3000)
        words = [w for w in query_words(text) if len(w) > 2]

        def stem(w: str) -> str:
            return w[:max(4, len(w) - 3)] if len(w) > 4 else w

        async def look() -> list[dict[str, Any]]:
            found: dict[str, dict[str, Any]] = {}
            for q in [text, *sorted(words, key=len, reverse=True)[:3]]:
                try:
                    got = await self.call("find", {"text": q, "k": 20}, skill="voice")
                except MacroStop:
                    got = None
                for e in elements_of(got) if got is not None and got.ok else []:
                    if e.get("ref") and "button" in str(e.get("role") or "") \
                            and re.match(r"(?i)^(?:incomplete|completed),\s", elem_label(e)):
                        found[elem_label(e)] = e
                if found:
                    break
            return list(found.values())

        buttons = await look()
        if not buttons:
            # a reminder in another list: the "All" smart list shows every list's reminders
            every = next((e for e in elements_of(snap) if e.get("ref") and re.match(r"(?i)^all\b", elem_label(e))), None) \
                if snap is not None else None
            if every is not None:
                await self.act({"op": "select", "ref": every["ref"]})
                await self.nap(POLL_SECONDS * 2)
                await self.snap(budget=3000)
                buttons = await look()
        want = {stem(w) for w in words}
        scored = sorted(((len(want & {stem(w) for w in query_words(elem_label(b).split(",", 1)[1])}), b) for b in buttons),
                        key=lambda x: -x[0])
        best = [b for n, b in scored if n and n == scored[0][0]] if scored else []
        names = sorted({elem_label(b).split(",", 1)[1].strip() for b in best})
        if not best and self.target_shell() is not None:
            # this Reminders build shows some rows without their completion button: Reminders' own store instead
            await self.reminder_done_by_shell(text, [stem(w) for w in words], rep)
            return
        if not best or len(names) > 1:
            rep.error = "no reminder matches" if not best else f"several reminders match: {names}"
            self.ask = (f"I couldn't find a reminder called {text!r}." if not best else
                        "Which one: " + " or ".join(repr(n) for n in names[:3]) + "?")
            return
        # the same name done before and to do now: the row still to do is the one meant
        b = min(best, key=lambda e: 0 if elem_label(e).casefold().startswith("incomplete") else 1)
        name = elem_label(b).split(",", 1)[1].strip()
        if elem_label(b).casefold().startswith("completed"):
            if self.target_shell() is not None:
                # a done row with this name is not proof: an open one may be listed without its button (see above)
                from .shell import mac_reminder_find

                got = await self.shell_readback(mac_reminder_find([stem(w) for w in words] or [text]), "reminder find")
                if str((got or {}).get("NAMES", "")).strip():
                    await self.reminder_done_by_shell(text, [stem(w) for w in words], rep)
                    return
            self.done_change(rep, "reminder_done", {"text": name}, f"{name!r} was already completed")
            return
        await self.act({"op": "click", "ref": b["ref"]})
        for _ in range(4):
            await self.nap(POLL_SECONDS * 2)
            try:
                got = await self.call("find", {"text": name, "k": 20}, skill="voice")
            except MacroStop:
                got = None
            done = any(re.match(rf"(?i)^completed,\s*{re.escape(name)}$", elem_label(e))
                       for e in (elements_of(got) if got is not None and got.ok else []))
            if done:
                shell = await self.shell_readback(mac_reminder_state(name), "reminder state")
                if shell is not None and "true" not in str(shell.get("DONE", "")).casefold():
                    rep.error = f"Reminders' row says completed, but its store does not ({shell.get('DONE')!r})"
                    return
                self.done_change(rep, "reminder_done", {"text": name}, f"the row now reads 'Completed, {name}'")
                return
        rep.error = f"{name!r} did not show as completed"

    async def reminder_done_by_shell(self, text: str, stems: list[str], rep: StepReport) -> None:
        """Mark the one open reminder whose name holds every stem completed through Reminders' scripting, verified by
        reading its completed flag back; several matches ask which, none asks."""
        from .shell import mac_reminder_complete, mac_reminder_find

        rep.path = "shell"
        got = await self.shell_readback(mac_reminder_find(stems or [text]), "reminder find")
        names = sorted({n.strip() for n in str((got or {}).get("NAMES", "")).split("|") if n.strip()})
        if len(names) != 1:
            rep.error = "no reminder matches" if not names else f"several reminders match: {names}"
            self.ask = (f"I couldn't find a reminder called {text!r}." if not names else
                        "Which one: " + " or ".join(repr(n) for n in names[:3]) + "?")
            return
        name = names[0]
        done = await self.shell_readback(mac_reminder_complete(name), "reminder complete")
        flags = [f for f in str((done or {}).get("DONE", "")).casefold().split(",") if f]
        if flags and all(f == "true" for f in flags):
            self.done_change(rep, "reminder_done", {"text": name}, f"Reminders reads {name!r} as completed")
            return
        rep.error = f"{name!r} did not read back as completed ({(done or {}).get('DONE')!r})"

    async def do_sticky(self, step: Step, rep: StepReport) -> None:
        """A new sticky note with the said words (macOS Stickies; Windows Sticky Notes when installed), verified by a
        note whose text reads them back."""
        text = str(step.args["text"])
        rep.path = "rule"
        windows = self.platform_key() == "windows"
        app = "Sticky Notes" if windows else "Stickies"
        res = await self.skill("open_app", {"app": app, "window": None})
        if not res.ok:
            self.settle(rep, res, "rule")
            rep.error = f"{app} is not available: {res.error[:120]}"
            self.ask = f"I couldn't open {app} here, so I can't make a sticky note. Should I put it in a note instead?"
            return
        front = await self.snap(budget=3000)
        where = f"{self.front_title()} {getattr(front, 'surface', '') or ''}".casefold()
        if not any(k in where for k in ("sticky notes", "stickies")):
            # an open by name can land on another window whose title shares a word ("... note - File Explorer"):
            # never type a note into it
            rep.error = f"{app} did not open (the front window is {self.front_title()!r})"
            self.ask = f"I couldn't open {app} here, so I can't make a sticky note. Should I put it in a note instead?"
            return
        self.current_app = app
        await self.press("CTRL+N" if windows else "CMD+N")
        await self.nap(POLL_SECONDS * 2)
        for attempt in range(3):
            snap = await self.snap(budget=3000)
            boxes = [e for e in elements_of(snap) if e.get("ref") and FIELD_ROLE.search(str(e.get("role") or ""))
                     and not norm_label(elem_label(e)).startswith("search")] if snap is not None else []
            empty = [e for e in boxes if not str(e.get("value") or elem_label(e)).strip()]
            box = (empty or boxes or [None])[0]
            if box is not None:
                break
            await self.nap(POLL_SECONDS * 2)
        if box is None:
            rep.error = f"no new note's text area in {app}"
            return
        got = await self.act({"op": "type", "ref": box["ref"], "text": text})
        data = got.data if got is not None and isinstance(got.data, dict) else {}
        seen = " ".join(str(v) for v in ((data.get("focus") or {}).get("value"), (data.get("readback") or {}).get("value")) if v)
        if not seen:
            await self.nap(POLL_SECONDS)
            snap = await self.snap(budget=3000)
            seen = " ".join(str(e.get("value") or elem_label(e)) for e in elements_of(snap)) if snap is not None else ""
            seen += " " + self.front_title()
        if norm_label(text) and norm_label(text) in norm_label(seen):
            self.done_change(rep, "sticky", {"text": text}, f"a {app} note reads {text!r}")
            return
        rep.error = f"the new note does not read {text!r}"

    async def do_maps(self, step: Step, rep: StepReport) -> None:
        """A place or a route in the Maps app (macOS): opened by a maps:// address through the shell, else typed into
        Maps' search; verified by the place card or the route planner showing the asked words."""
        from .shell import mac_maps

        rep.path = "rule"
        place, origin, dest = (str(step.args.get(k) or "") for k in ("place", "origin", "destination"))
        want = place or dest
        opened = await self.shell_readback(mac_maps(place=place, origin=origin, destination=dest), "maps") if want else None
        res = await self.skill("open_app", {"app": "Maps", "window": None})
        if not res.ok:
            self.settle(rep, res, "rule")
            return
        self.current_app = "Maps"
        if opened is None:
            snap = await self.snap(budget=3000)
            box = next((e for e in elements_of(snap) if e.get("ref") and FIELD_ROLE.search(str(e.get("role") or ""))), None) \
                if snap is not None else None
            if box is None:
                rep.error = "no search field in Maps"
                return
            await self.act({"op": "type", "ref": box["ref"], "text": want if not dest else f"{dest}", "replace": True, "submit": True})
        words = [w for w in query_words(want) if len(w) > 2]
        picked: list[str] = []
        took = ""
        for look in range(8):
            await self.nap(POLL_SECONDS * (4 if look == 0 else 2))
            snap = await self.snap(budget=3000)
            shown = " ".join([self.front_title(), *(elem_label(e) for e in elements_of(snap))]).casefold() if snap is not None else ""
            # an end Maps can't place on its own ("Oakland") shows a list of suggestions: take its first one
            for end in (origin, dest):
                if not end or end in picked or snap is None:
                    continue
                lead = end.casefold().split(",")[0].strip()
                hints = [e for e in elements_of(snap) if e.get("ref") and "button" in str(e.get("role") or "")
                         and elem_label(e).casefold().startswith(lead + ",") and "search nearby" not in elem_label(e).casefold()]
                if hints and any(FIELD_ROLE.search(str(e.get("role") or "")) and elem_label(e).casefold() == lead
                                 for e in elements_of(snap)):
                    picked.append(end)
                    took = f"Maps suggested several places for {end!r}; took the first, {elem_label(hints[0])!r}"
                    await self.act({"op": "click", "ref": hints[0]["ref"]})
                    break
            stems = [w[:5] for w in words]
            fields = [elem_label(e).casefold() for e in elements_of(snap) if FIELD_ROLE.search(str(e.get("role") or ""))] \
                if snap is not None else []
            ends = [w for w in (origin, dest) if w]
            route_form = bool(dest) and all(any(e.casefold().split(",")[0].strip()[:5] in f for f in fields) for e in ends) \
                and re.search(r"\b(?:add stop|reorder|avoid)\b", shown)
            if dest and (("route planner" in shown and ("routes" in shown or "directions" in shown)) or route_form):
                self.done_change(rep, "maps", {"destination": dest}, f"Maps shows a route ({self.front_title()!r})"
                                 + (f"; {took}" if took else ""))
                return
            if place and stems and any(st in shown for st in stems) and re.search(r"\b(?:directions|share|call|website)\b", shown):
                self.done_change(rep, "maps", {"place": place}, f"Maps shows {place!r} ({self.front_title()!r})")
                return
        rep.ok, rep.soft = True, True
        rep.evidence = f"Maps is open, but its card doesn't show {want!r}"
        self.unverified.append(rep.evidence)

    async def do_menu(self, step: Step, rep: StepReport) -> None:
        await self._skill_step(rep, "menu_path", {"path": step.args["path"]})

    # ------------------------------------------------------------------ the run

    async def run(self) -> SessionResult:
        result = SessionResult(outcome="running")
        result.arm = "voice"
        self.result = result
        self.started = time.monotonic()
        self.cstate = CompactState(self.goal, self.platform, self.max_elements)
        self.cstate.desktop_os = self.resolve_desktop_os()
        raw_request = goal_core(self.goal)
        self.request = clean(raw_request)
        literal_request = protected_utterance(self.request)
        protected_request = protected_utterance(raw_request) or literal_request
        os_key = self.platform_key()
        self.trace.write("session_start", arm="voice", goal=self.goal, request=self.request, platform=self.platform,
                         desktop_os=self.cstate.desktop_os, strict=self.settings.strict, learn=self.settings.learn)
        try:
            compiled = None
            pending = self.memory.pending_ask() if self.memory is not None and self.settings.learn else None
            if pending and (self.CONFIRM.match(self.request.strip()) or self.NAMED.match(self.request.strip())):
                await self.snap()
                result.auto_calls += 1
                return await self.answer_ask(result, pending, self.reply_to_ask(self.request, pending))
            if pending:
                self.memory.set_pending_ask(None)  # a new request: the open question lapses
            if compiled is None and not protected_request and self.memory is not None and self.settings.learn:
                got = self.memory.lookup_request(self.request)
                if got is not None:
                    self.recipe_id = got[0]["id"]
                    compiled = (got[1], "memory")
                    self.plan_source = "memory"
            rules = None
            if compiled is None:
                rules = compile_request(self.request, "windows" if os_key == "windows" else "macos", self.settings.strict)
            split_task = None
            spec: tuple[Step, Any, dict[str, Any]] | None = None  # (step, task, state before it) run ahead of the split
            if compiled is None and self.settings.splitter == "grammar":
                from . import split

                deterministic = rules is not None and bool(rules[0]) and (
                    split.shape(rules[0]) in split.FAST_SHAPES
                    or (protected_request and rules[0][0].type in ("type", "key", "search", "open")))
                if deterministic:
                    compiled = rules  # rules already know this shape/payload; no model split over protected text
                    self.plan_source = "rules"
                else:
                    # the split needs only the request: it runs while the first snapshot is taken
                    split_task = asyncio.create_task(self.grammar_split(self.request))
                    first = site_by_search(self.request, list(rules[0]))[0] if rules is not None and rules[0] else None
                    if first is not None and self.settings.speculate and speculative_open(first, self.request) \
                            and not (first.args.get("url") or first.args.get("address")):
                        # v6: the rules' first step opens an app the request names (nothing is written): it runs while
                        # the split decodes, and counts only when the split's own first step is the same step. Never an
                        # address: the rules' address differs from the split's one time in three and a navigation
                        # can't be taken back; bringing the browser forward early saved nothing (the step does it, and
                        # on macOS an open by name re-walks the page in front: 2-9 s on a long one)
                        spec = (first, None, self.spec_state())
                        spec = (first, asyncio.create_task(self.run_step(first, record=False)), spec[2])
            no_look = lambda st: self.settings.speculate and (speculative_open(st, self.request) or self.screenless(st))
            ahead_plan = compiled[0] if compiled is not None else (rules[0] if rules is not None else [])
            looked = False
            try:
                if spec is None and not (ahead_plan and no_look(ahead_plan[0])):
                    await self.snap()  # an open step looks at the screen itself, a shell step never does: no snapshot
                    looked = True
            finally:
                result.auto_calls += 1
                if split_task is not None:
                    steps, why = await split_task
            spec_rep: StepReport | None = None
            if spec is not None:
                spec_rep = await spec[1]
            if split_task is not None:
                if steps:
                    compiled, self.plan_source = (steps, "split"), "e4b"
                elif rules is not None:
                    # the model abstained or its output was unusable: the rules' full parse takes over
                    compiled, self.plan_source = rules, "rules-fallback"
                else:
                    return await self.ask_user(result, self.split_question(why), why)
            elif compiled is None:
                compiled = rules
                if compiled is None:
                    steps = await self.model_split(self.request)
                    compiled = (steps, "split") if steps else None
            if compiled is None:
                self.compiled_path = "planner"
                return await self.hand_over(result, "the request did not compile into steps")
            steps, self.compiled_path = compiled
            from .split import value_read

            if protected_request:
                steps = list(steps)  # literal search words are never rewritten into a site or a read
            else:
                steps = value_read(site_by_search(self.request, steps), self.request)
            if not looked and spec is None and steps and not no_look(steps[0]):
                await self.snap()  # the split's first step is not the open or shell step the rules had: look now
            self.trace.write("voice_plan", path=self.compiled_path, source=self.plan_source, steps=[s.record() for s in steps])
            from .checks import value_question

            out_of_range = value_question(steps, self.request)
            if out_of_range:
                # a level the setting can't take ("220%" for "to twenty percent"): ask, never clamp it into range
                return await self.ask_user(result, out_of_range, "value out of range")
            plan, done = list(steps), []
            ahead: StepReport | None = None
            if spec is not None and spec_rep is not None:
                if plan and (plan[0].type, plan[0].args) == (spec[0].type, spec[0].args):
                    ahead = spec_rep  # the step already ran while the split decoded: its report is the plan's first
                    self.trace.write("voice_speculative", kept=True, seconds=spec_rep.seconds)
                else:
                    self.spec_restore(spec[2])  # another plan: what the early step found is not its evidence
                    self.trace.write("voice_speculative", kept=False, seconds=spec_rep.seconds)
            while True:
                got = await self.interrupt_point(plan, done, result)  # voice-ux: pause / stop / re-plan between steps
                if isinstance(got, SessionResult):
                    return got
                plan = got
                if not plan:
                    break
                step = plan.pop(0)
                if time.monotonic() - self.started > self.limits.max_wall_seconds * 0.6:
                    return await self.hand_over(result, "out of time for the plan")
                if len(self.reports) >= self.MAX_STEPS:
                    return await self.hand_over(result, f"the step budget ({self.MAX_STEPS}) is used up")
                if ahead is not None:
                    rep, ahead = ahead, None
                    self.trace.write("voice_step", **asdict(rep))
                else:
                    rep = await self.run_step(step)
                self.reports.append(rep)
                if rep.ok and rep.verified:
                    done.append((step, rep))
                    continue
                if rep.ok and rep.soft:
                    continue  # done, not verifiable: the rest of the plan runs, and the request ends unverified
                if literal_request:
                    # protected literal instructions are final: no model re-plan, no planner fallback, no retry
                    why = rep.error or f"I couldn't do {step.label().split('(')[0]!r} on the focused window"
                    if not why.endswith((".", "!", "?")):
                        why += "."
                    self.trace.write("grounded_refused", step=step.record(), reason=why)
                    return await self.ask_user(result, why, "protected instruction refused")
                if self.ask:
                    # none of the candidates fits (or the answer is not on the page): ask instead of a guess
                    return await self.ask_user(result, self.ask, "step ask")
                if self.settings.splitter == "grammar" and self.replans < self.MAX_REPLANS:
                    self.replans += 1
                    more, why = await self.replan(done, step, rep)
                    if more and value_question(more, self.request):
                        return await self.ask_user(result, value_question(more, self.request), "value out of range")
                    if more:
                        plan = more
                        continue
                    if why == "abstain":
                        return await self.ask_user(result, self.recovery_question(step, rep), "recovery abstained")
                return await self.hand_over(result, f"step {step.label()} did not settle: {rep.error or 'unverified'}")
            steps = [st for st, _ in done]
            if self.unverified and not self.answer:
                # never a verified done (and never a claim) without the proof: say what was done and what was found
                self.trace.write("voice_unverified", evidence=self.unverified)
                await self._send_done({"blocked": ("Unverified: " + "; ".join(self.unverified))[:300]}, result)
                result.outcome = "done"
                return result
            payload = {"status": "answered", "answer": self.answer} if self.answer else {"status": "completed", "answer": None}
            self.plan_steps = list(steps)
            if self.replans:
                self.compiled_path = "split"  # the plan that finished came from the model: a learnable recipe
            status = await self._finish(payload, result)
            if status == "done":
                result.outcome = "done"
                self.learn(steps, True)
                return result
            self.learn(steps, False)
            return await self.hand_over(result, "the finish rule refused: " + "; ".join(self.rejected))
        finally:
            result = self.result or result
            result.wall_seconds = round(time.monotonic() - self.started, 3)
            result.voice = {"request": self.request, "plan_path": self.compiled_path, "model_calls": self.model_calls,
                            "plan_source": self.plan_source, "replans": self.replans,
                            "steps": [asdict(r) for r in self.reports]}  # type: ignore[attr-defined]
            self.trace.write("voice_end", **result.voice)  # type: ignore[attr-defined]

    async def interrupt_point(self, plan: list[Step], done: list[Any], result: SessionResult) -> Any:
        """voice-ux: the listener's pause point (assistant/interrupts.py). No hook (benchmarks, typed): the plan as is.
        Returns the plan to go on with, or a finished SessionResult (stopped, or a question)."""
        from .interrupts import INTERRUPT_HOOK

        hook = INTERRUPT_HOOK.get()
        return plan if hook is None else await hook(self, plan, done, result)

    def learn(self, steps: list[Step], verified: bool) -> None:
        """Request memory: a done-verified plan that needed the model (a split or a pick) is kept as a recipe; a recipe
        that was reused is promoted or demoted by how its steps ended."""
        if self.memory is None or not self.settings.learn:
            return
        if verified:
            for entry in self.step_memories:
                self.memory.remember_step(*entry)
        self.step_memories = []
        if self.recipe_id:
            self.memory.hit(self.recipe_id, verified)
        elif verified and (self.compiled_path == "split" or self.model_calls > 0):
            self.memory.remember_request(self.request, steps)
            self.memory.candidate_skills(self.memory.path.parent / "learned")

    async def hand_over(self, result: SessionResult, why: str) -> SessionResult:
        """The E2B skills planner takes over from the current screen (or the run stops honestly)."""
        self.trace.write("voice_handover", reason=why, planner=self.settings.planner_fallback)
        kind = "planner" if self.settings.planner_fallback else "stop"
        self.reports.append(StepReport({"type": kind, "args": {"reason": why[:200]}}, path=kind))
        if self.recipe_id and self.memory is not None:
            self.memory.hit(self.recipe_id, False)
        if not self.settings.planner_fallback:
            await self._send_done({"blocked": why[:300]}, result)
            result.outcome = "done"
            return result
        prior = result
        self.rejected = []
        inner = await SkillsSession.run(self)
        # keep the voice part's counts in the record
        for key in ("calls", "error_calls", "auto_calls", "skill_calls", "skills_verified", "skills_unverified",
                    "skills_failed", "turns", "prompt_tokens", "generated_tokens", "prefill_ms", "decode_ms"):
            setattr(inner, key, getattr(inner, key) + getattr(prior, key))
        if inner.first_dispatch_ms is None:
            inner.first_dispatch_ms = prior.first_dispatch_ms
        inner.arm = "voice"
        inner.receipts = prior.receipts + inner.receipts
        self.result = inner
        return inner


def _num(text: str) -> float | int | None:
    m = re.search(r"-?\d+(?:\.\d+)?", text or "")
    if not m:
        return None
    return float(m.group(0)) if "." in m.group(0) else int(m.group(0))


__all__ = ["VoiceSession", "VoiceSettings", "StepReport", "extract_answer"]
