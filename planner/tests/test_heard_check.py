"""Round 2 of TinyASR in the agent: known-site check, value sanity, confirm questions on unsure words, and never a
guessed domain or a browser error page taken for the site."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from grounder_planner.assistant import split
from grounder_planner.assistant.checks import split_reading, value_question
from grounder_planner.assistant.heard_check import answer_to, check_heard, score, site_spans
from grounder_planner.assistant.session import error_page
from grounder_planner.assistant.steps import Step, known_domain, said_domain, split_generic
from grounder_planner.speech.backends.tinyasr import word_confidence


# ------------------------------------------------------------------ 1. known sites

def test_a_name_heard_split_or_joined_is_the_known_site() -> None:
    got = check_heard("Hop over to Craig's list")
    assert got.request == "Hop over to craigslist" and got.fixes == [("Craig's list", "craigslist")] and not got.ask
    got = check_heard("show me apartments on zillo")
    assert got.request == "show me apartments on zillow" and not got.ask  # 0.9, far ahead of the next name
    got = check_heard("find mechanical keyboards on red it")
    assert got.request.endswith("on reddit")


def test_a_close_name_that_is_not_clear_asks_with_an_offer() -> None:
    got = check_heard("look up tacos on yelled")
    assert got.request == "look up tacos on yelled" and got.ask == "Did you mean Yelp?"
    assert got.offer == "look up tacos on yelp"
    assert answer_to(got, "yes") == ("run", "look up tacos on yelp")
    assert answer_to(got, "no") == ("drop", "")
    assert answer_to(got, "look up tacos on yelp") == ("new", "look up tacos on yelp")


def test_the_screens_names_count_as_known_names() -> None:
    got = check_heard("go to pixel forge", names=["PixelForge", "notes.txt"])
    assert got.request == "go to PixelForge" and not got.ask


@pytest.mark.parametrize("request_", [
    "shut the sound off on this PC", "show me where Machu Picchu is on a map", "move report.txt to the archive folder",
    "get a jazz piano video going on youtube", "go to the louvre museum website", "turn on bluetooth",
    "put a sticky note on my screen saying call mom", "set the volume to 20 percent", "open the downloads folder",
])
def test_no_question_or_change_for_what_is_not_a_misheard_site(request_) -> None:
    got = check_heard(request_)
    assert got.request == request_ and not got.ask and not got.fixes


def test_site_spans_find_the_three_shapes() -> None:
    def spans(r):
        return [r[a:b] for a, b in site_spans(r)]
    assert spans("look up tacos on yelled") == ["yelled"]
    assert "louvmuseum" in spans("go to the louvmuseum website")
    assert spans("take me over to github") == ["github"]


def test_score_joins_and_sounds() -> None:
    assert score("craig's list", "craigslist") == 1.0
    assert score("espen", "espn") > 0.85 and score("yelled", "yelp") < 0.85 and score("220", "2") == 0.0


# ------------------------------------------------------------------ never a guessed domain

def _opens(request: str, query: str) -> list[tuple]:
    st = split.to_steps([{"type": "open", "args": {"intent": "site", "query": query}}], request, "windows")
    return [(s.type, s.args.get("url"), tuple(s.args.get("site_host") or ())) for s in st]


def test_a_domain_the_model_made_up_is_searched_by_the_said_name() -> None:
    got = _opens("go to the Louvmuseum website", "louvmuseum.com")
    assert got[0][1] == "louv museum official site" and got[0][2] == ("louv",) and got[1][0] == "click"
    got = _opens("go to the Louvre Museum website", "louvre.org")
    assert got[0][1] == "louvre museum official site" and got[0][2] == ("louvre",)


def test_a_said_or_known_domain_opens_as_is() -> None:
    assert _opens("go to python.org", "python.org") == [("open", "python.org", ())]
    assert _opens("go to louvre dot fr", "louvre.fr") == [("open", "louvre.fr", ())]
    assert _opens("open craigslist", "craigslist.org") == [("open", "craigslist.org", ())]


def test_domain_helpers() -> None:
    assert said_domain("go to louvre dot fr", "louvre.fr") and not said_domain("go to the louvre website", "louvre.fr")
    assert known_domain("www.yelp.com") and not known_domain("louvmuseum.com")
    assert split_generic("louvmuseum") == "louv museum" and split_generic("museum") == "museum"


def test_the_browsers_error_page_is_never_the_site() -> None:
    receipt = SimpleNamespace(data={"breadcrumb": ["louvmuseum.com - Network error"]}, text="")
    assert error_page("louvmuseum.com - Profile 1 - Microsoft Edge", receipt) == "Network error"
    assert error_page("Hmm, can't reach this page", None)
    ok = SimpleNamespace(data={"breadcrumb": ["Louvre - Official website"]}, text="")
    assert error_page("Louvre - Official website - Microsoft Edge", ok) == ""


# ------------------------------------------------------------------ 2. values in range

def test_a_merged_number_offers_its_reading_in_range() -> None:
    assert split_reading(220) == 20 and split_reading(450) == 50 and split_reading(300) is None and split_reading(99) is None
    q = value_question([Step("set_value", {"control": "volume", "value": 220, "unit": "percent"})])
    assert q.startswith("Did you mean 20 percent?")


def test_out_of_range_levels_ask_and_never_clamp() -> None:
    assert "What level" in value_question([Step("set_value", {"control": "brightness", "value": 150})])
    assert value_question([Step("set_value", {"control": "volume", "value": -5, "unit": "percent"})])
    assert value_question([Step("set_value", {"control": "volume", "value": 35, "unit": "percent"})]) == ""
    assert value_question([Step("set_value", {"control": "key repeat", "value": 300})]) == ""  # not a percentage
    assert value_question([Step("set_value", {"control": "volume", "delta": 25, "unit": "percent"})]) == ""


# ------------------------------------------------------------------ 3. unsure key words

def test_word_confidence_is_the_beams_agreement() -> None:
    nbest = [[[["Drop", "the", "sound", "level", "220%"], -1.0], [["Drop", "the", "sound", "level", "to", "20%"], -1.5]]]
    words = dict(word_confidence("Drop the sound level 220%", nbest))
    assert words["the"] == 1.0 and 0.55 < words["220%"] < 0.7
    assert word_confidence("hello there", []) == [("hello", 1.0), ("there", 1.0)]  # no search: no doubt claimed


def test_an_unsure_value_asks_before_a_set() -> None:
    words = [("drop", 0.99), ("the", 1.0), ("sound", 1.0), ("level", 1.0), ("220%", 0.65), ("or", 1.0), ("so", 1.0)]
    got = check_heard("drop the sound level 220% or so", words=words)
    assert got.ask == "Did you mean 20 percent?" and got.offer == "drop the sound level 20% or so"
    sure = [(w, 0.98) for w, _ in words]
    assert not check_heard("drop the sound level 220% or so", words=sure).ask  # the plan check still asks (checks.py)


def test_an_unsure_message_or_site_asks() -> None:
    got = check_heard("text mom saying running late", words=[("text", 1), ("mom", 1), ("saying", 1), ("running", 0.5), ("late", 1)])
    assert got.ask == 'Did you say "running late"?' and got.offer == "text mom saying running late"
    got = check_heard("go to the flurbix website", words=[("go", 1), ("to", 1), ("the", 1), ("flurbix", 0.4), ("website", 1)])
    assert got.ask.startswith("Which site did you mean?") and not got.offer
    assert not check_heard("go to the flurbix website").ask  # no confidences (Parakeet): the compiler searches it


def test_sure_words_and_known_sites_never_ask() -> None:
    words = [("show", 0.6), ("me", 0.6), ("hiking", 0.6), ("boots", 0.6), ("on", 0.6), ("ebay", 0.6)]
    assert not check_heard("show me hiking boots on ebay", words=words).ask  # a known site said as is


# ------------------------------------------------------------------ PR #59 review fixes

def test_the_percent_offer_replaces_the_number_and_its_unit() -> None:
    from grounder_planner.assistant.steps import compile_request

    for said, w in (("set the volume to 220 percent", "220"), ("set the volume to 220 per cent", "220"),
                    ("set the volume to 220%", "220%"), ("set the volume to 220 %", "220")):
        got = check_heard(said, words=[(w, 0.6)])
        assert got.ask == "Did you mean 20 percent?" and "percent" not in got.offer and "20%" in got.offer, said
        steps, _ = compile_request(got.offer, "windows")
        assert [(s.type, s.args.get("value")) for s in steps] == [("set_value", 20)], got.offer


def test_a_page_that_mentions_a_browser_error_is_not_an_error_page() -> None:
    article = " ".join(["Fix the server not found and ERR_NAME_NOT_RESOLVED errors in Firefox and Chrome."] * 12)
    page = SimpleNamespace(data={"breadcrumb": ["How to fix DNS errors - Example"], "items": [{"text": article}]}, text="")
    assert error_page("How to fix DNS errors - Microsoft Edge", page) == ""
    bare = SimpleNamespace(data={"items": [{"text": "Hmm, can't reach this page. ERR_NAME_NOT_RESOLVED"}]}, text="")
    assert error_page("louvmuseum.com - Microsoft Edge", bare)  # a near-empty page still is one


def test_a_search_landing_that_mentions_an_error_is_not_refused() -> None:
    from grounder_planner.assistant.session import landing_error

    results = SimpleNamespace(data={"breadcrumb": ["ERR_NAME_NOT_RESOLVED - Search"]}, text="")
    for intent in ("search", "wiki", "news"):
        assert landing_error(intent, "ERR_NAME_NOT_RESOLVED - Search - Microsoft Edge", results) == ""
    assert landing_error("site", "louvmuseum.com - Network error - Microsoft Edge", None) == "Network error"


@pytest.mark.parametrize("control, value", [("display scaling", 125), ("zoom", 150), ("zoom level", 150),
                                            ("screen timeout", 300), ("display", 125), ("text size", 200)])
def test_non_level_controls_may_go_past_100(control: str, value: int) -> None:
    assert value_question([Step("set_value", {"control": control, "value": value, "unit": "percent"})]) == ""


@pytest.mark.parametrize("control", ["volume", "output volume", "alert volume", "brightness", "display brightness",
                                     "sound", "sound level", "speakers"])
def test_level_controls_stay_0_to_100(control: str) -> None:
    assert value_question([Step("set_value", {"control": control, "value": 220, "unit": "percent"})])


def test_no_with_a_name_or_a_request_is_a_new_request() -> None:
    asked = check_heard("look up tacos on yelled")
    assert asked.ask == "Did you mean Yelp?"
    assert answer_to(asked, "No, Reddit") == ("new", "look up tacos on Reddit")
    assert answer_to(asked, "No, open Yelp") == ("new", "open Yelp")
    assert answer_to(asked, "no, search for tacos on google") == ("new", "search for tacos on google")
    for bare in ("No.", "no thanks", "Nope", "No, that's wrong", "no no"):
        assert answer_to(asked, bare) == ("drop", ""), bare
    assert answer_to(asked, "Yes") == ("run", "look up tacos on yelp")


@pytest.mark.parametrize("word, whole", [("newsweek", True), ("thesaurus", True), ("parkrun", True), ("banking", True),
                                         ("shopify", True), ("louvmuseum", False), ("harvarduniversity", False)])
def test_split_generic_splits_only_known_endings(word: str, whole: bool) -> None:
    assert (split_generic(word) == word) is whole


def test_a_file_is_never_asked_about_as_a_site() -> None:
    got = check_heard("open budget report.docx", words=[("budget", 0.4), ("report.docx", 0.5)])
    assert not got.ask
    got = check_heard("open budget report", ["budget report.docx"], words=[("budget", 0.4)])
    assert not got.ask
    got = check_heard("open budgit thing", words=[("budgit", 0.4)])
    assert got.ask.startswith("What did you mean?")  # "open" also opens apps and files: no "site" in the question
    got = check_heard("go to budgit thing", words=[("budgit", 0.4)])
    assert got.ask.startswith("Which site did you mean?")


def test_inline_names_json_longer_than_a_file_name(tmp_path) -> None:
    import json

    from grounder_planner.assistant.heard import names_arg

    names = [f"Quarterly report {i} final version.docx" for i in range(20)]
    inline = json.dumps(names)
    assert len(inline) > 255 and names_arg(inline) == names
    f = tmp_path / "names.json"
    f.write_text(json.dumps(["Notes"]))
    assert names_arg(str(f)) == ["Notes"] and names_arg("") == []


def test_a_live_turn_never_waits_for_the_app_list(monkeypatch) -> None:
    import threading
    import time

    from grounder_planner.assistant import cli, heard, shell

    gate = threading.Event()

    class Slow:
        def __init__(self, sh):
            self.apps: list[str] = []

        async def refresh(self):
            gate.wait(5)  # a VM shell call that takes a while
            self.apps = ["Notes"]
            return self.apps

        def names(self, labels):
            return list(self.apps)

    monkeypatch.setattr(heard, "ScreenNames", Slow)
    monkeypatch.setattr(shell, "shell_from_env", lambda os_key: object())
    runner = SimpleNamespace(args=SimpleNamespace(server_command="x", platform="windows", target="win-vm"),
                             client=SimpleNamespace(labels={}))
    names = cli.screen_names(runner)
    names.preload()
    t = time.monotonic()
    assert names() == [] and time.monotonic() - t < 0.5  # the mic starts now; the list comes in the background
    gate.set()
    assert names(wait=True) == ["Notes"]  # a WAV clip may wait for it
