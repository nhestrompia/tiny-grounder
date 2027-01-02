"""Search safety: literal searches never become actions, and a plain web search uses the browser's own default.

Covers the reviewed guards ported from the voice planner: quoted/unquoted explicit searches, ASR punctuation and
plain conjunctions, explicit engines, URL-like and money-shaped queries, local file searches, in-app context, learned
recipes, landing checks, and the real VoiceSession path (no model split, no re-plan, no stale recipe).
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from grounder_planner.assistant import session as vs
from grounder_planner.assistant import split as sp
from grounder_planner.assistant import turns
from grounder_planner.assistant.cleanup import clean
from grounder_planner.assistant.memory import RecipeStore
from grounder_planner.assistant.steps import (
    Step, compile_request, default_search_address, raw_search_safe, search_address, web_intent,
)
from grounder_planner.client import parse_receipt
from grounder_planner.session import Limits, Trace

BUDGET = 12000


# ------------------------------------------------------------------ default search and query safety

def test_default_search_uses_browser_raw_query_where_safe() -> None:
    for text, want in (
        ("search the web for museum tickets", "museum tickets"),
        ("search online for museum tickets", "museum tickets"),
        ("show me how to cook shakshuka", "shakshuka recipe"),
        ("what's the weather in Lisbon", "weather lisbon"),
        ("convert 50 euros to dollars", "50 EUR to USD"),
        ("what's a twenty percent tip on 64 dollars", "20% of 64"),
    ):
        wi = web_intent(text)
        assert wi is not None and wi.address == want and "bing.com" not in wi.address, text
        assert wi.query == want, text
    steps = sp.to_steps([{"type": "open", "args": {"intent": "site", "query": "louvmuseum.com"}}],
                        "go to the Louvmuseum website", "windows")
    assert steps[0].args["url"] == "louv museum official site"
    assert steps[0].args["site_host"] == ["louv"] and steps[1].type == "click"
    assert "bing.com" not in steps[0].args["url"]
    # model split: generic search and unknown conversion fallback
    generic = sp.web_steps("search", "museum tickets", "find museum tickets", False)
    assert generic[0].args["url"] == "museum tickets" and generic[0].args["intent"] == "search"
    assert generic[0].args["expect"] == ["museum"]
    convert = sp.web_steps("convert", "javascript:alert(1)", "convert javascript", False)
    assert convert[0].args["url"].startswith("google.com/search?q=") and "javascript:" not in convert[0].args["url"]


def test_explicit_engine_requests_are_preserved() -> None:
    assert web_intent("google museum tickets").address == "google.com/search?q=museum+tickets"
    assert web_intent("bing museum tickets").address == "bing.com/search?q=museum+tickets"
    assert web_intent("search google for museum tickets").address == "google.com/search?q=museum+tickets"
    assert web_intent("search bing for museum tickets").address == "bing.com/search?q=museum+tickets"
    assert web_intent("bing weather in oslo").address == "bing.com/search?q=weather+oslo"
    assert web_intent("google convert 50 usd to eur").address == "google.com/search?q=50+USD+to+EUR"
    assert compile_request("bing museum tickets", "macos")[0][0].args["url"] == "bing.com/search?q=museum+tickets"
    assert compile_request("google museum tickets", "macos")[0][0].args["url"] == "google.com/search?q=museum+tickets"
    assert sp.web_steps("search", "museum tickets", "search bing for museum tickets", False)[0].args["url"] \
        == "bing.com/search?q=museum+tickets"
    assert sp.web_steps("search", "museum tickets", "search google for museum tickets", False)[0].args["url"] \
        == "google.com/search?q=museum+tickets"


def test_queries_that_could_be_addresses_or_code_use_google() -> None:
    for unsafe in ("javascript:alert(1)", "data:text/html,x", "file:///tmp/x", "https://example.com", "example.com",
                   "www.example.com", "localhost", "12345", "0x7f000001", "1e5", "123,456", "//example.com",
                   "C:\\\\Windows", "", "two\nlines", "cats\tmuseum", "cats\x00museum",
                   "example.com tutorial", "visit example.com.", "go to python.org now", "cats javascript:alert(1)",
                   "a foo@bar.com"):
        assert not raw_search_safe(unsafe), unsafe
        assert default_search_address(unsafe).startswith("google.com/search?q="), unsafe
    assert "\n" not in default_search_address("cats\nmuseum") and "\t" not in default_search_address("cats\tmuseum")
    for safe in ("museum tickets", "weather lisbon", "20% of 64", "1 USD to EUR", "python"):
        assert raw_search_safe(safe) and default_search_address(safe) == safe, safe
    assert web_intent("search the web for example.com").address == "google.com/search?q=example.com"
    assert sp.web_steps("search", "12345", "find 12345", False)[0].args["url"] == "google.com/search?q=12345"
    assert sp.web_steps("search", "example.com tutorial", "find a tutorial", False)[0].args["url"] \
        == "google.com/search?q=example.com+tutorial"
    assert sp.web_steps("price", "cats\nmuseum", "price of cats museum", False)[0].args["url"] \
        .startswith("google.com/search?q=")
    assert search_address("museum tickets", "bing") == "bing.com/search?q=museum+tickets"
    assert "javascript" in default_search_address("javascript:alert(1)") \
        and "javascript:" not in default_search_address("javascript:alert(1)")
    # navigation text guard: unsafe/numeric/address-like raw input is never typed raw; explicit engines stay explicit
    assert vs.search_navigation_text({"address": "museum tickets", "query": "museum tickets"}) == "museum tickets"
    assert vs.search_navigation_text({"address": "12345", "query": "12345"}) == "google.com/search?q=12345"
    assert vs.search_navigation_text({"address": "example.com tutorial", "query": "example.com tutorial"}) \
        == "google.com/search?q=example.com+tutorial"
    assert vs.search_navigation_text({"address": "javascript:alert(1)", "query": "javascript:alert(1)"}) \
        .startswith("google.com/search?q=javascript")
    assert vs.search_navigation_text({"address": "google.com/search?q=javascript%3Aalert%281%29",
                                      "query": "javascript:alert(1)"}, True) \
        == "google.com/search?q=javascript%3Aalert%281%29"
    assert vs.search_navigation_text({"address": "bing.com/search?q=museum+tickets", "query": "museum tickets"}, True) \
        == "bing.com/search?q=museum+tickets"


# ------------------------------------------------------------------ recipes

def test_learned_find_bitcoin_recipe_never_reuses_its_page_for_museum_tickets(tmp_path) -> None:
    store = RecipeStore(tmp_path / "recipes.jsonl")
    steps, _ = compile_request("find Bitcoin price", "macos")
    assert steps and "coinmarketcap.com" in steps[0].args["address"]
    assert store.remember_request("find Bitcoin price", steps) is None
    assert store.lookup_request("find museum tickets") is None


def test_pre_existing_web_recipes_are_dropped_and_valid_ones_kept(tmp_path) -> None:
    path = tmp_path / "recipes.jsonl"
    lines = [
        {"id": "keep-tab", "kind": "request", "key": "open a new tab", "steps": [{"type": "new_tab", "args": {}}],
         "updated": 1, "confidence": 0.6, "failures": 0, "requests": ["r1"]},
        {"id": "keep-notes", "kind": "request", "key": "in notes put {text0} on {place1}",
         "steps": [{"type": "open", "args": {"app": "Notes"}}, {"type": "go_to", "args": {"place": "{place1}"}},
                   {"type": "append", "args": {"text": "{text0}"}}],
         "updated": 2, "confidence": 0.6, "failures": 0, "requests": ["r2"]},
        {"id": "stale-bing", "kind": "request", "key": "go to the {query0} website",
         "steps": [{"type": "open", "args": {
             "url": "bing.com/search?q=python+documentation", "address": "bing.com/search?q=python+documentation",
             "query": "{query0}", "site": "", "site_query": "", "expect": ["python"], "intent": "search",
             "strict": False}}],
         "updated": 3, "confidence": 0.6, "failures": 0, "requests": ["r3"]},
        {"id": "stale-bing-plain", "kind": "request", "key": "search the web for maple syrup",
         "steps": [{"type": "open", "args": {
             "url": "bing.com/search?q=maple+syrup", "address": "bing.com/search?q=maple+syrup",
             "query": "maple syrup", "site": "", "site_query": "", "expect": ["maple"], "intent": "search",
             "strict": False}}],
         "updated": 4, "confidence": 0.6, "failures": 0, "requests": ["r4"]},
        {"id": "stale-find", "kind": "request", "key": "find {query0}",
         "steps": [{"type": "open", "args": {
             "url": "coinmarketcap.com/currencies/bitcoin/", "address": "coinmarketcap.com/currencies/bitcoin/",
             "query": "{query0}", "site": "coinmarketcap", "site_query": "bitcoin", "expect": ["BTC"],
             "intent": "price", "strict": False}}, {"type": "read", "args": {"question": "price", "intent": "price"}}],
         "updated": 5, "confidence": 0.6, "failures": 0, "requests": ["r5"]},
        {"id": "explicit-bing", "kind": "request", "key": "bing maple syrup",
         "steps": [{"type": "open", "args": {
             "url": "bing.com/search?q=maple+syrup", "address": "bing.com/search?q=maple+syrup",
             "query": "maple syrup", "site": "", "site_query": "", "expect": ["maple"], "intent": "search",
             "strict": False}}],
         "updated": 6, "confidence": 0.6, "failures": 0, "requests": ["r6"]},
    ]
    path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    original = path.read_text(encoding="utf-8")
    store = RecipeStore(path)
    assert store.get("keep-tab") is not None and store.get("keep-notes") is not None
    assert store.get("explicit-bing") is not None
    for stale in ("stale-bing", "stale-bing-plain", "stale-find"):
        assert store.get(stale) is None, stale
    assert store.lookup_request("go to the python documentation website") is None
    assert store.lookup_request("go to the museum website") is None
    assert store.lookup_request("search the web for maple syrup") is None
    assert store.lookup_request("find museum tickets") is None
    got = store.lookup_request("in notes put Rye Bread on weekend list")
    assert got is not None and [(s.type, s.args) for s in got[1]] == [
        ("open", {"app": "Notes"}), ("go_to", {"place": "weekend list"}), ("append", {"text": "Rye Bread"})]
    # reading the store never rewrites the existing file
    assert path.read_text(encoding="utf-8") == original


# ------------------------------------------------------------------ landing verification

def test_landing_problem_rejects_shared_word_half_query_google_result() -> None:
    args = web_intent("search the web for museum tickets").steps()[0].args
    assert vs.landing_problem("museum hours - Google Search", "", "https://google.com/search?q=museum+hours", args)
    assert vs.landing_problem("museum tickets - Google Search", "", "https://google.com/search?q=museum+tickets",
                              args) == ""
    # shared-word result with no readable query parameter is still rejected by the full-query word check
    assert vs.landing_problem("museum hours - Search", "", "https://search.example/results", args)
    assert vs.landing_problem("museum tickets - Search", "", "https://search.example/results", args) == ""
    # word boundaries: "cat" is not in "category"
    cat = web_intent("search the web for cat").steps()[0].args
    assert vs.landing_problem("category - Search", "", "https://search.example/results", cat)
    assert vs.landing_problem("cat - Search", "", "https://search.example/results", cat) == ""


def test_landing_problem_custom_provider_and_search_fallback_still_pass() -> None:
    args = web_intent("search the web for museum tickets").steps()[0].args
    assert vs.landing_problem("Search results", "", "https://search.example/search?q=museum+tickets", args) == ""
    assert vs.landing_problem("Search results", "", "https://search.example/search?query=museum+tickets", args) == ""
    assert vs.landing_problem("Search results", "", "https://search.example/search?q=museum+hours", args)
    fallback = sp.to_steps([{"type": "open", "args": {"intent": "site", "query": "louvmuseum.com"}}],
                           "go to the Louvmuseum website", "windows")
    first = fallback[0]
    assert vs.landing_problem("louv museum - Google Search", "",
                              "https://www.google.com/search?q=louv+museum+official+site", first.args) == ""
    assert vs.landing_problem("Louvre Museum - Official Site", "", "https://www.louvre.fr/",
                              {**first.args, "address": ""}, followed=True) == ""
    site = compile_request("go to github", "windows")[0][0]
    assert vs.landing_problem("GitHub", "", "https://github.com/", site.args) == ""


def test_landing_problem_preserves_symbols_for_short_generic_queries() -> None:
    cpp = web_intent("search the web for C++").steps()[0].args
    csharp = web_intent("search the web for C#").steps()[0].args
    c = web_intent("search the web for C").steps()[0].args
    plusplus = web_intent("search the web for ++").steps()[0].args
    assert vs.landing_problem("C++ - Google Search", "", "https://google.com/search?q=C%2B%2B", cpp) == ""
    assert vs.landing_problem("C# - Google Search", "", "https://google.com/search?q=C%23", csharp) == ""
    assert vs.landing_problem("C - Google Search", "", "https://google.com/search?q=C", c) == ""
    assert vs.landing_problem("++ - Google Search", "", "https://google.com/search?q=%2B%2B", plusplus) == ""
    for encoded, args in (
            ("C", cpp), ("C%2B", cpp), ("C%23", cpp),
            ("C", csharp), ("C%2B%2B", csharp), ("%2B%2B", csharp),
            ("C%2B%2B", c), ("C%23", c), ("C", plusplus)):
        where = f"https://google.com/search?q={encoded}"
        assert vs.landing_problem("Result - Google Search", "", where, args), (encoded, args["address"])
    assert vs.landing_problem("C - Search", "", "https://search.example/results", cpp)
    assert vs.landing_problem("C++ - Search", "", "https://search.example/results", cpp) == ""
    assert vs.landing_problem("C - Search", "", "https://search.example/results", csharp)
    assert vs.landing_problem("C# - Search", "", "https://search.example/results", csharp) == ""
    assert vs.landing_problem("C++ - Search", "", "https://search.example/results", c)
    assert vs.landing_problem("C# - Search", "", "https://search.example/results", c)
    assert vs.landing_problem("C - Search", "", "https://search.example/results", c) == ""
    assert vs.landing_problem("C - Search", "", "https://search.example/results", plusplus)
    assert vs.landing_problem("++ - Search", "", "https://search.example/results", plusplus) == ""


def _fake_browser(monkeypatch, *, before: str, after: str, result_url: str, typed: list[str],
                  unchanged: bool = False):
    from test_assistant import make_session

    s = make_session()
    s.platform_key = lambda: "windows"
    state = {"title": before, "url": result_url}

    async def to_browser() -> bool:
        return True

    async def act(*steps):
        for action in steps:
            if action.get("op") == "type":
                typed.append(str(action.get("text") or ""))
        if not unchanged:
            state["title"] = after
            state["url"] = result_url
        return SimpleNamespace(ok=True, text="", data={}, payload={}, kind="act", surface="uia-1")

    async def snap(**args):
        r = SimpleNamespace(ok=True, text="", data={}, payload={}, kind="snapshot", surface="uia-1")
        s._last_receipt = r
        return r

    async def read_address() -> str:
        return state["url"]

    async def nap(_):
        return None

    async def rewalk(*a, **k):
        return None

    monkeypatch.setattr(s, "to_browser", to_browser)
    monkeypatch.setattr(s, "act", act)
    monkeypatch.setattr(s, "snap", snap)
    monkeypatch.setattr(s, "read_address", read_address)
    monkeypatch.setattr(s, "nap", nap)
    monkeypatch.setattr(s, "rewalk", rewalk)
    monkeypatch.setattr(s, "front_title", lambda: state["title"])
    monkeypatch.setattr(s, "address_bar_ref", lambda: "addr-1")
    s._last_receipt = SimpleNamespace(ok=True, text="", data={}, payload={}, kind="snapshot", surface="uia-1")
    return s, state


def test_open_address_verifies_raw_default_search_google_results(monkeypatch) -> None:
    for query, title in (("museum tickets", "museum tickets - Google Search"), ("cats", "cats - Google Search")):
        typed: list[str] = []
        step = compile_request(f"search the web for {query}", "windows")[0][0]
        s, _ = _fake_browser(monkeypatch, before="New tab - Profile 1 - Microsoft Edge", after=title,
                             result_url=f"https://www.google.com/search?q={query.replace(' ', '+')}", typed=typed)
        rep = vs.StepReport(step.record())
        asyncio.run(s.open_address(step, rep))
        assert typed == [query] and rep.ok and rep.verified and not rep.error, (query, rep.error)


def test_open_address_rejects_wrong_query_and_stale_unrelated_page(monkeypatch) -> None:
    typed: list[str] = []
    step = compile_request("search the web for museum tickets", "windows")[0][0]
    s, _ = _fake_browser(monkeypatch, before="New tab - Profile 1 - Microsoft Edge", after="dogs - Google Search",
                         result_url="https://www.google.com/search?q=dogs", typed=typed)
    rep = vs.StepReport(step.record())
    asyncio.run(s.open_address(step, rep))
    assert not rep.verified and rep.error

    typed = []
    cats = compile_request("search the web for cats", "windows")[0][0]
    s, _ = _fake_browser(monkeypatch, before="Cats - Example", after="Cats - Example",
                         result_url="https://example.com/cats", typed=typed, unchanged=True)
    rep = vs.StepReport(cats.record())
    asyncio.run(s.open_address(cats, rep))
    assert not rep.verified and "did not change" in rep.error


def test_open_address_strict_and_unsafe_model_fallback_never_type_raw_code_or_address(monkeypatch) -> None:
    typed: list[str] = []
    safe = compile_request("search the web for museum tickets", "windows", strict=True)[0][0]
    assert safe.args["strict"] is True and safe.args["address"] == "museum tickets"
    s, _ = _fake_browser(monkeypatch, before="New tab - Profile 1 - Microsoft Edge",
                         after="museum tickets - Google Search",
                         result_url="https://www.google.com/search?q=museum+tickets", typed=typed)
    rep = vs.StepReport(safe.record())
    asyncio.run(s.open_address(safe, rep))
    assert typed == ["museum tickets"] and rep.verified and not rep.error

    unsafe = sp.web_steps("convert", "javascript:alert(1)", "convert javascript", True)[0]
    assert unsafe.args["address"].startswith("google.com/search?q=") and unsafe.args["strict"] is True
    typed = []
    s, _ = _fake_browser(monkeypatch, before="New tab - Profile 1 - Microsoft Edge",
                         after="javascript alert 1 - Google Search",
                         result_url="https://www.google.com/search?q=javascript+alert+1", typed=typed)
    rep = vs.StepReport(unsafe.record())
    asyncio.run(s.open_address(unsafe, rep))
    assert typed == [unsafe.args["address"]] and "javascript:" not in typed[0] and rep.verified and not rep.error

    bing = sp.web_steps("search", "museum tickets", "search bing for museum tickets", True)[0]
    assert bing.args["address"] == "bing.com/search?q=museum+tickets" and bing.args["strict"] is True
    typed = []
    s, _ = _fake_browser(monkeypatch, before="New tab - Profile 1 - Microsoft Edge", after="museum tickets - Bing",
                         result_url="https://www.bing.com/search?q=museum+tickets", typed=typed)
    rep = vs.StepReport(bing.record())
    asyncio.run(s.open_address(bing, rep))
    assert typed == ["bing.com/search?q=museum+tickets"] and rep.verified and not rep.error


# ------------------------------------------------------------------ classifier and compiler

@pytest.mark.parametrize("goal,query", [
    ('search for "turn off wifi"', "turn off wifi"),
    ("search for how to turn off wifi", "how to turn off wifi"),
    ("search for turn off wifi", "turn off wifi"),
    ("look up how to disable bluetooth", "how to disable bluetooth"),
    ('search for "open settings"', "open settings"),
    ("search for “hello actually delete file”", "hello actually delete file"),
    ("please search for “hello actually delete file”", "hello actually delete file"),
    ('please search for "turn off wifi"', "turn off wifi"),
])
def test_explicit_search_payload_never_becomes_setting_file_or_open(goal, query) -> None:
    got = compile_request(clean(goal), "macos")
    assert got is not None
    steps, _ = got
    assert [s.type for s in steps] == ["search"]
    assert query in steps[0].args["query"]
    v = turns.TurnClassifier(None).classify(goal, False)
    assert v.kind == "request" and v.source == "rules"
    assert [s.type for s in v.steps] == ["search"]
    assert query in v.steps[0].args["query"]
    assert all(s.type not in ("setting", "toggle", "open", "find_file", "delete", "click") for s in v.steps)
    assert turns.complete_request(goal, False, "macos") is True


@pytest.mark.parametrize("text,cleaned,query", [
    ("search for “cats actually open safari”", "search for “cats actually open safari”", "cats actually open safari"),
    ('search for "cats actually open safari"', 'search for "cats actually open safari"', "cats actually open safari"),
    ("look up “hello actually delete file”", "look up “hello actually delete file”", "hello actually delete file"),
    ("please search for “cats actually open safari”", "search for “cats actually open safari”",
     "cats actually open safari"),
])
def test_quoted_search_payload_with_correction_words_survives_cleanup_and_stays_search(text, cleaned, query) -> None:
    assert clean(text) == cleaned
    v = turns.TurnClassifier(None).classify(text, False)
    assert v.kind == "request" and v.source == "rules"
    assert [s.type for s in v.steps] == ["search"]
    assert query in v.steps[0].args["query"]
    assert all(s.type not in ("click", "open", "delete") for s in v.steps)
    assert turns.complete_request(text, False, "macos") is True


def test_correction_outside_quotes_is_still_applied() -> None:
    for text in ('search for "cats", actually open safari', "search for “cats”, actually open safari"):
        assert clean(text) == "open safari"
        v = turns.TurnClassifier(None).classify(text, False)
        assert v.kind == "request" and v.text == "open safari"
        assert v.steps and v.steps[0].type == "open" and v.steps[0].args.get("app") == "Safari"


def test_literal_payloads_and_quotes_protect_web_intents_and_split_clauses() -> None:
    assert compile_request(clean('search for "cats and click next"'), "macos")[0] == [
        Step("search", {"query": '"cats and click next"'}, 'search for "cats and click next"')]
    assert [(s.type, s.args) for s in compile_request(clean("look up cats"), "macos")[0]] == [("search", {"query": "cats"})]
    v = turns.TurnClassifier(None).classify('search for "cats and click next"', False)
    assert v.kind == "request" and [(s.type, s.args) for s in v.steps] == [("search", {"query": '"cats and click next"'})]


def test_web_search_protection_preserves_engines_sites_files_multistep_and_corrections() -> None:
    def steps(text: str):
        got = compile_request(clean(text), "macos")
        assert got is not None, text
        return [(s.type, s.args) for s in got[0]]

    assert steps("google cats")[0][0] == "open" and "google.com/search?q=cats" in steps("google cats")[0][1]["url"]
    site = steps("search for cats on reddit")
    assert site[0][0] == "open" and site[0][1]["url"] == "reddit.com/search/?q=cats"
    assert steps("search for the file called budget") == [("find_file", {"name": "budget"})]
    assert steps("find the file called taxes") == [("find_file", {"name": "taxes"})]
    assert steps("search for my budget file") == [("find_file", {"name": "budget"})]
    multi = steps("search for cats and click next")
    assert [t for t, _ in multi] == ["search", "click"] and multi[0][1]["query"] == "cats"
    assert clean("search for cats, actually play some jazz") == "play some jazz"
    assert clean('search for "cats", actually open safari') == "open safari"
    assert steps('search for "cats", actually open safari') == [("open", {"app": "Safari"})]


@pytest.mark.parametrize("goal,query", [
    ("search for how to turn off wifi and turn on bluetooth", "how to turn off wifi and turn on bluetooth"),
    ("search for how to mute and unmute", "how to mute and unmute"),
    ("look up cats and turn off wifi", "cats and turn off wifi"),
    ('search for "how to turn off wifi and turn on bluetooth"', "how to turn off wifi and turn on bluetooth"),
])
def test_coordinated_search_queries_never_dispatch_mutations(goal, query) -> None:
    got = compile_request(clean(goal), "macos")
    assert got is not None
    steps, _ = got
    assert [s.type for s in steps] == ["search"]
    assert query in steps[0].args["query"]
    v = turns.TurnClassifier(None).classify(goal, False)
    assert v.kind == "request" and [s.type for s in v.steps] == ["search"]
    assert all(s.type not in ("setting", "set_value", "toggle", "click", "open") for s in v.steps)


@pytest.mark.parametrize("prefix", ["search for", "look up", "google"])
@pytest.mark.parametrize("sep", [" and ", ", ", ", and ", "; "])
def test_asr_punctuation_and_plain_conjunction_after_search_never_authorize_action(prefix, sep) -> None:
    goal = f"{prefix} how to turn off Wi-Fi{sep}turn on Bluetooth."
    steps, _ = compile_request(clean(goal), "macos")
    assert len(steps) == 1 and steps[0].type in ("search", "open")
    payload = " ".join(str(v) for v in steps[0].args.values()).lower()
    assert "turn off wi-fi" in payload and "turn on bluetooth" in payload
    assert all(s.type not in ("setting", "set_value", "toggle", "click") for s in steps)
    v = turns.TurnClassifier(None).classify(goal, False)
    assert v.kind == "request" and len(v.steps) == 1 and v.steps[0].type in ("search", "open")
    assert all(s.type not in ("setting", "set_value", "toggle", "click") for s in v.steps)


@pytest.mark.parametrize("prefix", ["search for", "look up", "google"])
@pytest.mark.parametrize("sep", [" then ", ", then ", " and then ", ", and then ", "; then "])
def test_explicit_spoken_sequencing_after_search_still_authorizes_action(prefix, sep) -> None:
    goal = f"{prefix} how to turn off Wi-Fi{sep}turn on Bluetooth."
    steps, _ = compile_request(clean(goal), "macos")
    assert [s.type for s in steps][0] in ("search", "open")
    assert [s.type for s in steps][-1] == "setting"
    assert steps[-1].args == {"name": "bluetooth", "on": True}
    v = turns.TurnClassifier(None).classify(goal, False)
    assert v.kind == "request" and v.steps[-1].type == "setting"
    assert v.steps[-1].args == {"name": "bluetooth", "on": True}


def test_valid_commands_and_named_engines_still_work_without_search_payload() -> None:
    assert compile_request(clean("turn on bluetooth"), "macos")[0][0].args == {"name": "bluetooth", "on": True}
    assert compile_request(clean("turn off wifi"), "macos")[0][0].args == {"name": "wifi", "on": False}
    assert compile_request(clean("unmute"), "macos")[0][0].type == "set_value"
    assert compile_request(clean("google cats"), "macos")[0][0].args["url"] == "google.com/search?q=cats"
    assert compile_request(clean("bing cats"), "macos")[0][0].args["url"] == "bing.com/search?q=cats"
    assert compile_request(clean("DuckDuckGo cats"), "macos")[0][0].args["url"] == "duckduckgo.com/?q=cats"
    assert compile_request(clean("search google for cats"), "macos")[0][0].args["url"] == "google.com/search?q=cats"
    assert compile_request(clean("search for cats on reddit"), "macos")[0][0].args["url"] == \
        "reddit.com/search/?q=cats"
    plain = compile_request(clean("Look for cats"), "macos")[0]
    assert len(plain) == 1 and plain[0].type == "search" and plain[0].args == {"query": "cats"}
    assert "url" not in plain[0].args


@pytest.mark.parametrize("goal,expected", [
    ("Look for cats", [("search", {"query": "cats"})]),
    ("DuckDuckGo cats", [("open", {"url": "duckduckgo.com/?q=cats", "query": "cats"})]),
    ("Bing cats", [("open", {"url": "bing.com/search?q=cats", "query": "cats"})]),
    ("Look for cats and click next", [("search", {"query": "cats"}), ("click", {"target": "next"})]),
    ("DuckDuckGo cats and click next", [("open", {"url": "duckduckgo.com/?q=cats", "query": "cats"}),
                                        ("click", {"target": "next"})]),
    ("Bing cats and click next", [("open", {"url": "bing.com/search?q=cats", "query": "cats"}),
                                  ("click", {"target": "next"})]),
    ("Look for cats, and turn on bluetooth", [("search", {"query": "cats, and turn on bluetooth"})]),
    ("DuckDuckGo how to turn off wifi and turn on bluetooth",
     [("open", {"url": "duckduckgo.com/?q=how+to+turn+off+wifi+and+turn+on+bluetooth",
                "query": "how to turn off wifi and turn on bluetooth"})]),
    ("Bing how to turn off wifi and turn on bluetooth",
     [("open", {"url": "bing.com/search?q=how+to+turn+off+wifi+and+turn+on+bluetooth",
                "query": "how to turn off wifi and turn on bluetooth"})]),
    ('Google "cats on reddit"', [("open", {"url": "google.com/search?q=cats+on+reddit",
                                            "query": "cats on reddit"})]),
    ('Bing "cats on reddit"', [("open", {"url": "bing.com/search?q=cats+on+reddit",
                                          "query": "cats on reddit"})]),
    ('DuckDuckGo "cats on reddit"', [("open", {"url": "duckduckgo.com/?q=cats+on+reddit",
                                                "query": "cats on reddit"})]),
    ('Look for "cats on reddit"', [("search", {"query": '"cats on reddit"'})]),
])
def test_supported_search_heads_classify_and_compile_safely(goal, expected) -> None:
    got = compile_request(clean(goal), "macos")
    assert got is not None
    steps, _ = got
    assert [s.type for s in steps] == [t for t, _ in expected]
    for step, (_, want) in zip(steps, expected):
        for key, value in want.items():
            assert step.args[key] == value
    v = turns.TurnClassifier(None).classify(goal, False)
    assert v.kind == "request" and v.source == "rules"
    assert [s.type for s in v.steps] == [t for t, _ in expected]
    assert all(s.type not in ("setting", "set_value", "toggle") for s in v.steps)
    if not any(t == "open" for t, _ in expected):
        assert all("url" not in s.args for s in v.steps)  # plain search stays browser default


def test_search_head_addition_keeps_background_speech_filtered() -> None:
    for line in ("We should look for cats.", "Bing is a search engine.", "DuckDuckGo is a search engine.",
                 "They use Bing every day."):
        assert turns.TurnClassifier(None).classify(line, False).kind == "other", line


def test_explicit_then_boundaries_and_click_navigation_remain_multistep() -> None:
    for text in ("search for how to turn off wifi then turn on bluetooth",
                 "search for how to turn off wifi and then turn on bluetooth"):
        steps, _ = compile_request(clean(text), "macos")
        assert [s.type for s in steps] == ["search", "setting"]
        assert steps[1].args == {"name": "bluetooth", "on": True}
        v = turns.TurnClassifier(None).classify(text, False)
        assert [s.type for s in v.steps] == ["search", "setting"]
    steps, _ = compile_request(clean("search for cats and click next"), "macos")
    assert [s.type for s in steps] == ["search", "click"] and steps[1].args == {"target": "next"}


@pytest.mark.parametrize("goal,query", [
    ('look up "bitcoin price"', "bitcoin price"),
    ("look up “bitcoin price”", "bitcoin price"),
    ('search for "bitcoin price"', "bitcoin price"),
    ('search for "cats on reddit"', "cats on reddit"),
    ("search for “cats on reddit”", "cats on reddit"),
    ('look up "cats on reddit"', "cats on reddit"),
])
def test_whole_quoted_search_is_literal_not_a_site_or_price_shortcut(goal, query) -> None:
    steps, path = compile_request(clean(goal), "macos")
    assert path == "grammar" and [s.type for s in steps] == ["search"]
    assert query in steps[0].args["query"]
    assert all("url" not in s.args for s in steps)
    v = turns.TurnClassifier(None).classify(goal, False)
    assert v.kind == "request" and [s.type for s in v.steps] == ["search"]
    assert all(s.type not in ("open", "maps") for s in v.steps)


def test_outside_site_directives_and_apple_maps_search_are_preserved() -> None:
    for text in ('search for "cats" on reddit', "search for cats on reddit"):
        steps, path = compile_request(clean(text), "macos")
        assert path == "url" and steps[0].type == "open"
        assert steps[0].args["url"] == "reddit.com/search/?q=cats"
    for text in ("search for coffee in apple maps", "look up coffee in apple maps"):
        steps, _ = compile_request(clean(text), "macos")
        assert [(s.type, s.args) for s in steps] == [("maps", {"place": "coffee"})]
        v = turns.TurnClassifier(None).classify(text, False)
        assert v.kind == "request" and [s.type for s in v.steps] == ["maps"]
    quoted, _ = compile_request(clean('search for "coffee in apple maps"'), "macos")
    assert [s.type for s in quoted] == ["search"]


def test_real_search_correction_still_replaces_the_request() -> None:
    assert clean("search for cats, actually play some jazz") == "play some jazz"
    v = turns.TurnClassifier(None).classify("search for cats, actually play some jazz", False)
    assert v.kind == "request" and v.text == "play some jazz"
    assert v.steps and v.steps[0].type == "open" and v.steps[0].args.get("intent") == "music"


# ------------------------------------------------------------------ real VoiceSession (offline)

class NoModel:
    def __init__(self) -> None:
        self.calls = 0

    def chat(self, *a, **k):
        self.calls += 1
        raise AssertionError("the model must not be called for a literal search")

    def describe(self):
        return {"name": "no-model"}


class FakeClient:
    def __init__(self, respond) -> None:
        self.tools = {k: None for k in ("snapshot", "act", "done", "open", "find")}
        self.instructions = ""
        self.server_info = {}
        self.calls: list[tuple[str, dict]] = []
        self._respond = respond

    async def call(self, tool: str, args: dict):
        self.calls.append((tool, json.loads(json.dumps(args))))
        return self._respond(tool, args)


class NoRecipeMemory:
    def __init__(self) -> None:
        self.looked = False

    def pending_ask(self):
        return None

    def lookup_request(self, request):
        self.looked = True
        raise AssertionError("a stale recipe must not be read for a literal search")

    def set_pending_ask(self, value):
        pass

    def hit(self, *a, **k):
        pass

    def remember_request(self, *a, **k):
        pass

    def candidate_skills(self, *a, **k):
        pass


def snapshot(surface: str, title: str, controls: list[dict], *, url: str = "", rev: int = 1, windows: bool = False):
    data: dict = {}
    encoded = [{**c, "ref": c.get("ref") or f"{surface}:r{rev}:{i}"} for i, c in enumerate(controls)]
    if windows:
        data["windows"] = [{"surface": surface, "title": title, "active": True}]
        data["other_controls"] = encoded
        data["surface"] = {"id": surface, "adapter": "uia"}
    else:
        data["surface"] = {"id": surface, "title": title, "url": url}
        data["other_controls"] = encoded
    return parse_receipt("snapshot", json.dumps({"surface": surface, "revision": rev, "kind": "snapshot", "data": data}))


def done_receipt(result: dict):
    return parse_receipt("done", json.dumps({"surface": "done", "kind": "done",
                                             "data": {"acknowledged": True, "result": result}}))


def run_voice(goal: str, script: list[tuple[str, object]], *, platform: str = "web", desktop_os: str = "macos",
              memory: NoRecipeMemory | None = None, splitter: str = "grammar", planner_fallback: bool = False):
    remaining = list(script)

    def respond(tool: str, args: dict):
        if tool == "done":
            return done_receipt(args.get("result", {}))
        if not remaining:
            raise AssertionError(f"unexpected extra call {tool} {args}")
        want, fn = remaining.pop(0)
        assert tool == want, f"expected {want}, got {tool} {args}"
        return fn(args)  # type: ignore[operator]

    client = FakeClient(respond)
    provider = NoModel()
    s = vs.VoiceSession(client, provider, f"Goal: {goal}", platform, Limits(), Trace(None), desktop_os=desktop_os)
    s.settings = vs.VoiceSettings(splitter=splitter, planner_fallback=planner_fallback, learn=memory is not None)
    s.memory = memory
    result = asyncio.run(s.run())
    assert not remaining, f"unused scripted responses: {[w for w, _ in remaining]}"
    return s, result, provider, client


def forbid_planner(monkeypatch) -> None:
    async def boom(*a, **k):
        raise AssertionError("the model planner must never take over a literal search")
    monkeypatch.setattr(vs.SkillsSession, "run", boom)


@pytest.mark.parametrize("goal,query", [
    ('search for "turn off wifi"', "turn off wifi"),
    ("search for how to turn off wifi", "how to turn off wifi"),
    ("search for turn off wifi", "turn off wifi"),
    ("look up how to disable bluetooth", "how to disable bluetooth"),
    ('search for "open settings"', "open settings"),
    ("search for “hello actually delete file”", "hello actually delete file"),
    ("please search for “hello actually delete file”", "hello actually delete file"),
])
def test_real_session_explicit_search_never_authorizes_changes(monkeypatch, goal, query) -> None:
    forbid_planner(monkeypatch)
    seen: list[tuple[str, dict]] = []

    async def fake_step(self, step, rep):
        seen.append((step.type, dict(step.args)))
        rep.path, rep.ok, rep.soft, rep.evidence = "rule", True, True, "recorded"

    for name in ("do_type", "do_search", "do_key", "do_open", "do_setting", "do_toggle", "do_find_file",
                 "do_click", "do_delete"):
        if hasattr(vs.VoiceSession, name):
            monkeypatch.setattr(vs.VoiceSession, name, fake_step)
    page = snapshot("web-9", "Page", [{"label": "Safari", "role": "button"},
                                      {"label": "Turn off Wi-Fi", "role": "button"}], rev=1)
    memory = NoRecipeMemory()
    s, result, provider, client = run_voice(goal, [("snapshot", lambda a: page)], platform="web", desktop_os="",
                                            splitter="grammar", planner_fallback=False, memory=memory)
    assert len(seen) == 1 and seen[0][0] == "search" and query in seen[0][1]["query"]
    assert memory.looked is False
    assert provider.calls == 0 and s.model_calls == 0 and s.replans == 0
    assert not any(t == "act" for t, _ in client.calls)
    assert result.outcome == "done"


@pytest.mark.parametrize("goal,expected", [
    ("Look for cats", [("search", {"query": "cats"})]),
    ("DuckDuckGo cats", [("open", {"url": "duckduckgo.com/?q=cats", "query": "cats"})]),
    ("Bing cats", [("open", {"url": "bing.com/search?q=cats", "query": "cats"})]),
    ("Look for cats and click next", [("search", {"query": "cats"}), ("click", {"target": "next"})]),
    ("DuckDuckGo cats and click next", [("open", {"url": "duckduckgo.com/?q=cats", "query": "cats"}),
                                        ("click", {"target": "next"})]),
    ("Bing cats and click next", [("open", {"url": "bing.com/search?q=cats", "query": "cats"}),
                                  ("click", {"target": "next"})]),
    ("Look for cats, and turn on bluetooth", [("search", {"query": "cats, and turn on bluetooth"})]),
    ("DuckDuckGo how to turn off wifi and turn on bluetooth",
     [("open", {"url": "duckduckgo.com/?q=how+to+turn+off+wifi+and+turn+on+bluetooth",
                "query": "how to turn off wifi and turn on bluetooth"})]),
    ("Bing how to turn off wifi and turn on bluetooth",
     [("open", {"url": "bing.com/search?q=how+to+turn+off+wifi+and+turn+on+bluetooth",
                "query": "how to turn off wifi and turn on bluetooth"})]),
    ('Google "cats on reddit"', [("open", {"url": "google.com/search?q=cats+on+reddit",
                                            "query": "cats on reddit"})]),
    ('Look for "cats on reddit"', [("search", {"query": '"cats on reddit"'})]),
])
def test_real_session_supported_search_heads(monkeypatch, goal, expected) -> None:
    forbid_planner(monkeypatch)
    seen: list[tuple[str, dict]] = []

    async def fake_step(self, step, rep):
        seen.append((step.type, dict(step.args)))
        rep.path, rep.ok, rep.soft, rep.evidence = "rule", True, True, "ok"

    for name in ("do_search", "do_open", "do_click", "do_setting", "do_set_value", "do_toggle", "do_key"):
        if hasattr(vs.VoiceSession, name):
            monkeypatch.setattr(vs.VoiceSession, name, fake_step)
    page = snapshot("web-9", "Page", [{"label": "Next", "role": "link"},
                                      {"label": "Turn on Bluetooth", "role": "button"}], rev=1)
    memory = NoRecipeMemory()
    s, result, provider, client = run_voice(goal, [("snapshot", lambda a: page)], platform="web", desktop_os="",
                                            splitter="grammar", planner_fallback=False, memory=memory)
    assert [t for t, _ in seen] == [t for t, _ in expected]
    for got, (_, want) in zip(seen, expected):
        for key, value in want.items():
            assert got[1].get(key) == value
    assert memory.looked is False and provider.calls == 0 and s.model_calls == 0
    assert not any(t == "act" for t, _ in client.calls)
    assert result.outcome == "done"


@pytest.mark.parametrize("goal,query", [
    ("search for how to turn off wifi and turn on bluetooth", "how to turn off wifi and turn on bluetooth"),
    ("search for how to mute and unmute", "how to mute and unmute"),
    ('look up "bitcoin price"', "bitcoin price"),
    ('search for "cats on reddit"', "cats on reddit"),
])
def test_real_session_coordinated_and_whole_quoted_search(monkeypatch, goal, query) -> None:
    forbid_planner(monkeypatch)
    seen: list[tuple[str, dict]] = []

    async def fake_step(self, step, rep):
        seen.append((step.type, dict(step.args)))
        rep.path, rep.ok, rep.soft, rep.evidence = "rule", True, True, "recorded"

    for name in ("do_type", "do_search", "do_key", "do_open", "do_setting", "do_set_value", "do_toggle",
                 "do_find_file", "do_click", "do_delete"):
        if hasattr(vs.VoiceSession, name):
            monkeypatch.setattr(vs.VoiceSession, name, fake_step)
    page = snapshot("web-9", "Page", [{"label": "Next", "role": "link"}, {"label": "Turn off Wi-Fi", "role": "button"}],
                    rev=1)
    memory = NoRecipeMemory()
    s, result, provider, client = run_voice(goal, [("snapshot", lambda a: page)], platform="web", desktop_os="",
                                            splitter="grammar", planner_fallback=False, memory=memory)
    assert len(seen) == 1 and seen[0][0] == "search" and query in seen[0][1]["query"]
    assert memory.looked is False
    assert provider.calls == 0 and s.model_calls == 0
    assert not any(t == "act" for t, _ in client.calls)
    assert result.outcome == "done"


@pytest.mark.parametrize("prefix", ["search for", "look up", "google"])
@pytest.mark.parametrize("sep", [" and ", ", ", ", and ", "; "])
def test_real_session_cross_product_search_punctuation_never_authorizes_setting(monkeypatch, prefix, sep) -> None:
    forbid_planner(monkeypatch)
    seen: list[tuple[str, dict]] = []

    async def fake_step(self, step, rep):
        seen.append((step.type, dict(step.args)))
        rep.path, rep.ok, rep.soft, rep.evidence = "rule", True, True, "ok"

    for name in ("do_search", "do_open", "do_setting", "do_set_value", "do_toggle", "do_click", "do_key"):
        if hasattr(vs.VoiceSession, name):
            monkeypatch.setattr(vs.VoiceSession, name, fake_step)
    page = snapshot("web-9", "Page", [{"label": "Turn off Wi-Fi", "role": "button"}], rev=1)
    goal = f"{prefix} how to turn off Wi-Fi{sep}turn on Bluetooth."
    memory = NoRecipeMemory()
    s, result, provider, client = run_voice(goal, [("snapshot", lambda a: page)], platform="web", desktop_os="",
                                            splitter="grammar", planner_fallback=False, memory=memory)
    assert len(seen) == 1 and seen[0][0] in ("search", "open")
    payload = " ".join(str(v) for v in seen[0][1].values()).lower()
    assert "turn off wi-fi" in payload and "turn on bluetooth" in payload
    assert memory.looked is False and provider.calls == 0 and s.model_calls == 0
    assert not any(t == "act" for t, _ in client.calls)


@pytest.mark.parametrize("prefix", ["search for", "look up", "google"])
@pytest.mark.parametrize("sep", [" then ", ", then ", " and then ", ", and then ", "; then "])
def test_real_session_explicit_then_dispatches_search_then_setting(monkeypatch, prefix, sep) -> None:
    forbid_planner(monkeypatch)
    seen: list[tuple[str, dict]] = []

    async def fake_step(self, step, rep):
        seen.append((step.type, dict(step.args)))
        rep.path, rep.ok, rep.soft, rep.evidence = "rule", True, True, "ok"

    for name in ("do_search", "do_open", "do_setting"):
        if hasattr(vs.VoiceSession, name):
            monkeypatch.setattr(vs.VoiceSession, name, fake_step)
    page = snapshot("web-9", "Page", [{"label": "Turn off Wi-Fi", "role": "button"}], rev=1)
    goal = f"{prefix} how to turn off Wi-Fi{sep}turn on Bluetooth."
    s, result, provider, client = run_voice(goal, [("snapshot", lambda a: page)], platform="web", desktop_os="",
                                            splitter="grammar", planner_fallback=False)
    assert len(seen) == 2 and seen[0][0] in ("search", "open")
    assert seen[1] == ("setting", {"name": "bluetooth", "on": True})
    assert provider.calls == 0 and not any(t == "act" for t, _ in client.calls)


def test_real_session_protected_search_failure_does_not_replan_or_call_model(monkeypatch) -> None:
    forbid_planner(monkeypatch)

    async def failing_search(self, step, rep):
        rep.path, rep.ok, rep.error = "rule", False, "search failed"

    monkeypatch.setattr(vs.VoiceSession, "do_search", failing_search)
    page = snapshot("web-9", "Page", [{"label": "Turn off Wi-Fi", "role": "button"}], rev=1)
    s, result, provider, client = run_voice('search for "turn off wifi"', [("snapshot", lambda a: page)],
                                            platform="web", desktop_os="", splitter="grammar",
                                            planner_fallback=True, memory=NoRecipeMemory())
    assert result.outcome == "done" and "search failed" in result.answer["blocked"]
    assert provider.calls == 0 and s.model_calls == 0 and s.replans == 0
    assert not any(t == "act" for t, _ in client.calls)
    assert not any(t == "done" and c.get("result") == {"completed": True} for t, c in client.calls)


def test_real_session_quoted_search_literal_never_acts(monkeypatch) -> None:
    forbid_planner(monkeypatch)
    seen: list[tuple[str, dict]] = []

    async def fake_step(self, step, rep):
        seen.append((step.type, dict(step.args)))
        rep.path, rep.ok, rep.soft, rep.evidence = "rule", True, True, "recorded"

    for name in ("do_type", "do_search", "do_key", "do_open", "do_click", "do_delete"):
        if hasattr(vs.VoiceSession, name):
            monkeypatch.setattr(vs.VoiceSession, name, fake_step)
    page = snapshot("web-9", "Page", [{"label": "Safari", "role": "button"}, {"label": "Delete file", "role": "button"}],
                    rev=1)
    memory = NoRecipeMemory()
    s, result, provider, client = run_voice('search for "cats actually open safari"', [("snapshot", lambda a: page)],
                                            platform="web", desktop_os="", splitter="grammar",
                                            planner_fallback=False, memory=memory)
    assert len(seen) == 1 and seen[0][0] == "search" and "cats actually open safari" in seen[0][1]["query"]
    assert all(step[0] not in ("open", "click", "delete") for step in seen)
    assert memory.looked is False and provider.calls == 0 and s.model_calls == 0
    assert not any(t == "act" for t, _ in client.calls)
