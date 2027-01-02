"""voice-v0: transcript cleanup, the step grammar, URL intents, routing, model-pick schemas, executor rules and the
benchmark leakage guard. Every phrasing here is a generic voice-assistant request, never a benchmark task."""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from grounder_planner.assistant.cleanup import clean
from grounder_planner.assistant.steps import compile_request, split_clauses, web_intent
from grounder_planner.assistant import session as vs
from grounder_planner.config import load_config

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "planner" / "src" / "grounder_planner" / "assistant"


# ------------------------------------------------------------------ cleanup

@pytest.mark.parametrize("spoken,want", [
    ("um can you open Safari, actually Notes please", "open Notes"),
    ("turn the volume up to uh like 30 percent", "turn the volume up to 30 percent"),
    ("Hey, could you search for cats, actually play some jazz", "play some jazz"),
    ("what is the weather in Paris, sorry, in London", "what is the weather in London"),
    ("open open notes", "open notes"),
    ("Okay so I want you to set a timer for 12 minutes thanks", "set a timer for 12 minutes"),
    ("go to youtube, I mean reddit", "go to reddit"),
    ("Open Notes and add eggs, no, milk", "open Notes and add milk"),
    # repeated number words are values, not stutters
    ("open the tax return twenty twenty five", "open the tax return twenty twenty five"),
    ("call extension four four seven", "call extension four four seven"),
    ("set the zoom to 50 50", "set the zoom to 50 50"),
])
def test_cleanup(spoken: str, want: str) -> None:
    assert clean(spoken) == want


# ------------------------------------------------------------------ splitter and grammar

def test_split_only_where_a_new_clause_starts() -> None:
    assert split_clauses("open notes and add milk to my shopping list") == ["open notes", "add milk to my shopping list"]
    assert split_clauses("add milk and eggs to the grocery list") == ["add milk and eggs to the grocery list"]
    assert split_clauses("open textedit, then type hello and save it") == ["open textedit", "type hello", "save it"]


def labels(text: str, platform: str = "macos", strict: bool = False) -> tuple[list[tuple[str, dict]], str]:
    got = compile_request(text, platform, strict)
    assert got is not None, text
    steps, path = got
    return [(s.type, s.args) for s in steps], path


def test_open_app_and_append() -> None:
    steps, path = labels("open notes and add milk to my shopping list")
    assert path == "grammar"
    assert steps == [("open", {"app": "Notes"}), ("go_to", {"place": "shopping list"}), ("append", {"text": "milk"})]


def test_typed_text_comes_from_the_request() -> None:
    steps, _ = labels("open notepad and type Dear Sam, see you Friday", "windows")
    assert steps[0] == ("open", {"app": "Notepad"})
    assert steps[1][0] == "type" and steps[1][1]["text"].startswith("Dear Sam")


@pytest.mark.parametrize("text,kind,args", [
    ("switch on dark mode", "toggle", {"setting": "dark mode", "on": True}),
    ("switch to light mode", "toggle", {"setting": "dark mode", "on": False}),
    ("disable bluetooth", "setting", {"name": "bluetooth", "on": False}),
    ("set the brightness to 40 percent", "set_value", {"control": "brightness", "value": 40}),
    ("silence the computer", "set_value", {"control": "volume", "value": 0}),
    ("rename notes.txt to ideas.txt", "rename", {"item": "notes.txt", "new_name": "ideas.txt"}),
    ("close the github tab", "close_tab", {"tab": "github"}),
    ("save it", "save", {}),
])
def test_clause_types(text: str, kind: str, args: dict) -> None:
    steps, _ = labels(text)
    assert steps[0][0] == kind
    for k, v in args.items():
        assert steps[0][1][k] == v


def test_unknown_request_falls_to_the_model() -> None:
    assert compile_request("the thing from yesterday", "macos") is None


# ------------------------------------------------------------------ URL intents

@pytest.mark.parametrize("text,kind,address_part", [
    ("what's the weather in Lisbon", "weather", "weather+lisbon"),
    ("convert 50 euros to dollars", "convert", "50+EUR+to+USD"),
    ("translate thank you to German", "translate", "tl=de"),
    ("define ubiquitous", "define", "dictionary/ubiquitous"),
    ("directions to the train station", "directions", "maps/dir"),
    ("play some classical music", "music", "youtube.com/results?search_query=classical+music"),
    ("pull up the ethereum chart on coinbase", "chart", "coinbase.com/price/ethereum"),
    ("show the solana chart on binance", "chart", "binance.com/en/trade/SOL_USDT"),
    ("nvidia stock price", "price", "finance.yahoo.com/quote/NVDA"),
    ("search reddit for mechanical keyboards", "search", "reddit.com/search/?q=mechanical+keyboards"),
    ("go to github", "site", "github.com"),
    ("look up the eiffel tower on wikipedia", "wiki", "wikipedia.org"),
])
def test_web_intents(text: str, kind: str, address_part: str) -> None:
    wi = web_intent(text)
    assert wi is not None and wi.kind == kind
    assert address_part in wi.address
    assert not wi.address.startswith(("http://", "https://"))  # typed like a person types it


def test_strict_mode_keeps_the_plan_but_marks_it() -> None:
    steps, path = labels("search amazon for usb cables", "windows", strict=True)
    assert path == "url" and steps[0][1]["strict"] is True and steps[0][1]["site_query"] == "usb cables"


def test_a_question_reads_its_answer() -> None:
    steps, _ = labels("what's the weather in Oslo")
    assert [s[0] for s in steps] == ["open", "read"]
    steps, _ = labels("show me the weather")
    assert [s[0] for s in steps] == ["open"]  # a display request: showing it is the result


def test_local_media_is_not_a_web_intent() -> None:
    assert web_intent("play the song file in my downloads") is None


# ------------------------------------------------------------------ answers

def test_extract_answer_copies_from_the_screen() -> None:
    step = SimpleNamespace(args={})
    assert vs.extract_answer("temperature", "Now 14 °C Partly cloudy", step) == "14°C"
    assert vs.extract_answer("price", "Price $0.1234 +2%", step) == "$0.1234"
    assert vs.extract_answer("amount", "1 Euro =\n100 Euro = 108.42 US Dollar", step) == "108.42"
    assert vs.extract_answer("temperature", "no numbers here", step) == ""


def test_titles() -> None:
    receipt = SimpleNamespace(data={"windows": [{"title": "Taskbar"}, {"title": "News - Microsoft​ Edge", "active": True}]})
    assert vs.clean_title(vs.active_title(receipt)) == "News - Microsoft Edge"
    assert vs.is_browser_title("x - Profile 1 - Microsoft​ Edge")
    assert not vs.is_browser_title("Notepad")


# ------------------------------------------------------------------ the executor's rules (fake tiny-grounder)

class FakeProvider:
    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.seen: list[dict] = []

    def chat(self, messages, tools, *, thinking=False, response_format=None, cancel=None):
        self.seen.append(response_format or {})
        content = self.replies.pop(0)
        usage = SimpleNamespace(prompt_tokens=10, cached_tokens=0, prefill_tokens=10, generated_tokens=3, prefill_ms=5.0,
                                decode_ms=5.0, cache_hit_rate=0.0)
        return SimpleNamespace(content=content, usage=usage, raw_message={})

    def describe(self):
        return {"name": "fake"}


def make_session(provider: Any = None) -> vs.VoiceSession:
    from grounder_planner.session import Limits, Trace

    client = SimpleNamespace(tools={"snapshot": None, "act": None, "find": None, "open": None, "done": None},
                             instructions="", server_info={})
    s = vs.VoiceSession(client, provider or FakeProvider([]), "Goal: x", "windows", Limits(), Trace(None))
    s.result = vs.SessionResult(outcome="running")
    s.request = "x"
    return s


def test_model_pick_is_an_enum_of_candidates() -> None:
    prov = FakeProvider([json.dumps({"pick": "Appearance"})])
    s = make_session(prov)
    cands = [{"ref": "a", "label": "Appearance"}, {"ref": "b", "label": "Sound"}, {"ref": "c", "label": "Appearance"}]
    pick = asyncio.run(s.model_pick(vs.Step("go_to", {"place": "look and feel"}), "look and feel", cands))
    assert pick == "Appearance"
    schema = prov.seen[0]["json_schema"]["schema"]
    assert schema["properties"]["pick"]["enum"] == ["Appearance", "Sound", "none"]  # deduplicated, plus none
    assert s.model_calls == 1


def test_model_pick_none_means_no_guess() -> None:
    s = make_session(FakeProvider([json.dumps({"pick": "none"})]))
    assert asyncio.run(s.model_pick(vs.Step("click", {"target": "zz"}), "zz", [{"ref": "a", "label": "OK"}])) is None


def test_split_refuses_invented_text() -> None:
    reply = json.dumps({"steps": [{"type": "type", "target": "", "text": "something the user never said"}]})
    s = make_session(FakeProvider([reply]))
    assert asyncio.run(s.model_split("jot it down")) is None


def test_split_maps_types() -> None:
    reply = json.dumps({"steps": [{"type": "open", "target": "Notes", "text": ""}, {"type": "type", "target": "", "text": "buy bread"}]})
    s = make_session(FakeProvider([reply]))
    steps = asyncio.run(s.model_split("in notes jot down buy bread"))
    assert [(x.type, x.args) for x in steps] == [("open", {"app": "Notes"}), ("type", {"text": "buy bread", "field": None})]


class Res(SimpleNamespace):
    pass


def test_the_model_only_suggests_inside_the_question(monkeypatch) -> None:
    s = make_session(FakeProvider([json.dumps({"pick": "Personalization"})]))
    calls: list[tuple[str, dict]] = []

    async def fake_skill(name, args):
        calls.append((name, args))
        if args["target"] == "look and feel":
            return Res(ok=False, verified=None, error="not_found: no element 'look and feel'", evidence="")
        return Res(ok=True, verified=True, error="", evidence="clicked")

    async def fake_candidates(want):
        return [{"ref": "1", "label": "Personalization"}, {"ref": "2", "label": "System"}]

    async def no_refresh(*a, **k):
        return None

    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(s, "skill", fake_skill)
    monkeypatch.setattr(s, "candidates", fake_candidates)
    monkeypatch.setattr(s, "refresh", no_refresh)
    monkeypatch.setattr(vs.asyncio, "sleep", no_sleep)
    rep = vs.StepReport({})
    asyncio.run(s.resolve_or_pick(rep, vs.Step("click", {"target": "look and feel"}), "click", {"target": "look and feel"}, "target"))
    assert all(args["target"] == "look and feel" for _, args in calls)  # the suggestion is never clicked
    assert not rep.verified and s.ask == "I can't find 'look and feel' here. Did you mean 'Personalization'?"


def test_ambiguous_without_a_pick_stops_the_step(monkeypatch) -> None:
    s = make_session(FakeProvider([json.dumps({"pick": "none"})]))

    async def fake_skill(name, args):
        return Res(ok=False, verified=None, error="ambiguous: 2 elements match 'Save'", evidence="")

    async def fake_candidates(want):
        return [{"ref": "1", "label": "Save"}, {"ref": "2", "label": "Save draft"}]

    monkeypatch.setattr(s, "skill", fake_skill)
    monkeypatch.setattr(s, "candidates", fake_candidates)
    rep = vs.StepReport({})
    asyncio.run(s.resolve_or_pick(rep, vs.Step("click", {"target": "Save"}), "click", {"target": "Save"}, "target"))
    assert not rep.ok and not rep.verified and "ambiguous" in rep.error


def test_an_unverified_step_is_never_done(monkeypatch) -> None:
    """A step that changed nothing hands the request over (the planner, or an honest blocked done)."""
    s = make_session()
    s.settings.planner_fallback = False
    sent: list[dict] = []

    async def fake_snap(**_):
        return None

    async def fake_run_step(step):
        return vs.StepReport(step.record(), ok=True, verified=False, path="rule", error="no visible change")

    async def fake_done(payload, result):
        sent.append(payload)
        return "done"

    monkeypatch.setattr(s, "snap", fake_snap)
    monkeypatch.setattr(s, "run_step", fake_run_step)
    monkeypatch.setattr(s, "_send_done", fake_done)
    s.goal = "Goal: turn on bluetooth"
    asyncio.run(s.run())
    assert sent and "blocked" in sent[0]


def test_toggle_reads_state_first() -> None:
    """The toggle skill the executor uses reads the switch before it clicks (no click when already in state)."""
    src = (ROOT / "planner/src/grounder_planner/skills/library/toggle.py").read_text()
    assert "checked" in src


# ------------------------------------------------------------------ configs and benchmark integrity

def test_bench_configs_disable_learning() -> None:
    for name in ("voice-v0", "voice-v0-strict"):
        cfg = load_config(ROOT / "planner" / "configs" / f"{name}.toml")
        assert cfg.planner.mode == "voice"
        assert cfg.planner.voice_learn is False
    assert load_config(ROOT / "planner/configs/voice-v0-strict.toml").planner.voice_strict is True


def test_no_benchmark_leakage_in_intent_code() -> None:
    """The intent grammar is written from general knowledge: no everyday task id or request phrasing in it."""
    tasks = json.loads((ROOT / "everyday" / "tasks.json").read_text(encoding="utf-8"))["tasks"]
    files = [*PKG.glob("*.py"), PKG.parent / "skills" / "intents.py", *(PKG.parent / "skills" / "library").glob("*.json"),
             *(ROOT / "tools").glob("voice_*dev*.json")]  # intents, alias/settings data and the dev request sets too
    source = "\n".join(p.read_text(encoding="utf-8").casefold() for p in files)
    tests = Path(__file__).read_text(encoding="utf-8").casefold()
    flat_source = " ".join(re.sub(r"[^\w\s']", " ", source).split())
    flat_tests = " ".join(re.sub(r"[^\w\s']", " ", tests).split())
    # the messages name no task, so a failure does not show the held-out phrasing to whoever fixes it
    hits = [i for i, t in enumerate(tasks) if t["id"].casefold() in source
            or " ".join(re.sub(r"[^\w\s']", " ", t["request"].casefold()).split()) in flat_source]
    assert not hits, f"{len(hits)} benchmark task id(s) or phrasing(s) appear in the assistant package"
    hits = [i for i, t in enumerate(tasks) if " ".join(re.sub(r"[^\w\s']", " ", t["request"].casefold()).split()) in flat_tests]
    assert not hits, f"{len(hits)} benchmark phrasing(s) appear in these tests"


# ------------------------------------------------------------------ learned recipes

def test_request_recipe_keeps_slots_not_values(tmp_path) -> None:
    from grounder_planner.assistant.memory import RecipeStore

    store = RecipeStore(tmp_path / "r.jsonl")
    steps = [vs.Step("open", {"app": "Notes"}), vs.Step("go_to", {"place": "groceries"}), vs.Step("append", {"text": "Oat Milk"})]
    ident = store.remember_request("in notes put Oat Milk on groceries", steps)
    raw = (tmp_path / "r.jsonl").read_text()
    assert ident and "oat milk" not in raw.casefold() and "{text" in raw
    got = store.lookup_request("in notes put Rye Bread on weekend list")
    assert got is not None
    _, plan = got
    assert [(s.type, s.args) for s in plan] == [("open", {"app": "Notes"}), ("go_to", {"place": "weekend list"}),
                                              ("append", {"text": "Rye Bread"})]


def test_recipe_demoted_then_deleted(tmp_path) -> None:
    from grounder_planner.assistant.memory import RecipeStore

    store = RecipeStore(tmp_path / "r.jsonl")
    store.remember_step("Settings", "click", "look and feel", {"label": "Personalization", "role": "listitem"}, "model_pick")
    e = store.lookup_step("Settings", "click", "look and feel")
    assert e["control"]["label"] == "Personalization"
    store.hit(e["id"], True)
    assert store.get(e["id"])["confidence"] > 0.6
    store.hit(e["id"], False)
    store.hit(e["id"], False)
    assert store.get(e["id"]) is None


def test_secure_fields_never_stored(tmp_path) -> None:
    from grounder_planner.assistant.memory import RecipeStore

    store = RecipeStore(tmp_path / "r.jsonl")
    store.remember_step("Login", "type", "password field", {"label": "Password"}, "model_pick")
    assert store.all() == []


def test_candidate_skill_after_three_requests(tmp_path) -> None:
    from grounder_planner.assistant.memory import RecipeStore

    store = RecipeStore(tmp_path / "r.jsonl")
    for app, place in (("Notes", "ideas"), ("Stickies", "todo"), ("TextEdit", "draft")):
        store.remember_request(f"open {app.lower()} go to {place} and save", [vs.Step("open", {"app": app}),
                                                                           vs.Step("go_to", {"place": place}), vs.Step("save", {})])
    written = store.candidate_skills(tmp_path / "learned")
    assert len(written) == 1 and "review" in written[0].read_text()


def test_settings_pane_phrasings_open_settings_then_the_pane() -> None:
    from grounder_planner.assistant.steps import compile_request
    for text, place in [("show me the Bluetooth settings", "Bluetooth"), ("bring up the Displays pane", "Displays"),
                        ("pull up Notifications in settings", "Notifications"),
                        ("open Desktop and Dock settings", "Desktop & Dock")]:
        steps = compile_request(text, "macos", False)[0]
        assert [(s.type, s.args.get("app") or s.args.get("place")) for s in steps] == [
            ("open", "System Settings"), ("go_to", place)]
    assert [(s.type, s.args) for s in compile_request("open settings", "macos", False)[0]] == [
        ("open", {"app": "System Settings"})]
    assert compile_request("get me the calculator", "macos", False)[0][0].args == {"app": "Calculator"}


def test_to_browser_focuses_the_browser_when_the_taskbar_is_active(monkeypatch) -> None:
    s = make_session()
    s._last_receipt = SimpleNamespace(data={"windows": [
        {"title": "Taskbar", "active": True, "surface": "u01"},
        {"title": "Start page - Profile 1 - Microsoft Edge", "active": False, "surface": "u02"}]}, text="")
    opened: list = []

    async def fake_call(tool, args, skill=""):
        opened.append((tool, args))
        return None

    monkeypatch.setattr(s, "call", fake_call)
    assert asyncio.run(s.to_browser())
    assert opened == [("open", {"destination": "u02"})]


def test_to_browser_opens_the_browser_surface_before_keyless_keys(monkeypatch) -> None:
    s = make_session()
    s._last_receipt = SimpleNamespace(data={"surface": {"title": "Start - Profile 1 - Microsoft Edge"}}, text="",
                                      surface="uia-1")
    opened: list = []

    async def fake_call(tool, args, skill=""):
        opened.append((tool, args))
        return None

    monkeypatch.setattr(s, "call", fake_call)
    assert asyncio.run(s.to_browser())
    assert opened == [("open", {"destination": "uia-1"})]
    assert asyncio.run(s.to_browser()) and len(opened) == 1  # once per session


def test_to_browser_on_macos_opens_the_browser_by_name(monkeypatch) -> None:
    s = make_session()
    s.platform_key = lambda: "macos"
    s._last_receipt = SimpleNamespace(data={"surface": {"title": "Downloads"}}, text="", surface="ax-finder")
    asked: list = []

    async def fake_snap():
        return s._last_receipt

    async def fake_skill(name, args, **kw):
        asked.append((name, args))
        return SimpleNamespace(ok=True, verified=True, evidence="front window 'Start Page'", error="")

    async def no_launch():
        raise AssertionError("the Windows desktop-shortcut launch is not for macOS")

    monkeypatch.setattr(s, "snap", fake_snap)
    monkeypatch.setattr(s, "skill", fake_skill)
    monkeypatch.setattr(s, "launch_browser", no_launch)
    assert asyncio.run(s.to_browser())
    assert asked == [("open_app", {"app": "Safari", "window": None})]
    assert asyncio.run(s.to_browser()) is True


def test_to_browser_on_macos_fails_when_the_browser_will_not_open(monkeypatch) -> None:
    s = make_session()
    s.platform_key = lambda: "macos"
    s._last_receipt = SimpleNamespace(data={"surface": {"title": "Downloads"}}, text="", surface="ax-finder")

    async def fake_snap():
        return s._last_receipt

    async def fake_skill(name, args, **kw):
        return SimpleNamespace(ok=False, verified=None, evidence="", error="open_failed")

    monkeypatch.setattr(s, "snap", fake_snap)
    monkeypatch.setattr(s, "skill", fake_skill)
    assert asyncio.run(s.to_browser()) is False


def test_navigate_drops_an_inline_completion_and_needs_a_real_title(monkeypatch) -> None:
    s = make_session()
    s.platform_key = lambda: "macos"
    field_ = {"ref": "ax-safari:r1:ax43", "label": "smart search field", "role": "textbox", "value": ""}
    s._last_receipt = SimpleNamespace(data={"surface": {"title": "Start Page"}, "controls": [field_]}, payload={"controls": [field_]},
                                      text="", surface="ax-safari")
    acts: list = []
    landed = {"surface": {"title": "Start Page"},  # the window title lags the page
              "controls": [{**field_, "ref": "ax-safari:r2:ax42", "value": "https://www.youtube.com/"}]}
    completed = {"state_changes": [{**field_, "changes": {"value": {"after": "youtube.com/watch?v=abc"}}}]}

    async def fake_act(*actions):
        acts.append(actions)
        payload = completed if any(a.get("op") == "type" for a in actions) else {}
        return SimpleNamespace(ok=True, text="", data=payload, payload=payload)

    async def fake_snap():
        s._last_receipt = SimpleNamespace(data=landed, payload=landed, text="", surface="ax-safari")
        return s._last_receipt

    async def no_sleep(_):
        return None

    async def at_browser():
        return True

    monkeypatch.setattr(s, "act", fake_act)
    monkeypatch.setattr(s, "snap", fake_snap)
    monkeypatch.setattr(vs.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(s, "to_browser", at_browser)
    step = vs.Step("open", {"url": "youtube.com", "address": "youtube.com", "expect": ["youtube"], "strict": False})
    rep = vs.StepReport(step.record())
    asyncio.run(s.open_address(step, rep))
    typed = [a for batch in acts for a in batch if a.get("op") == "type"]
    keys = [a["chord"] for batch in acts for a in batch if a.get("op") == "key"]
    assert typed[0]["text"] == "youtube.com" and not typed[0].get("submit")  # never a scheme: the benches refuse it
    assert keys == ["BACKSPACE", "RETURN"]
    # the address field alone is not a landed page: it holds the typed address while the page loads or never paints
    assert not rep.verified and "Start Page" in rep.error
    landed["surface"] = {"title": "YouTube"}
    rep = vs.StepReport(step.record())
    asyncio.run(s.open_address(step, rep))
    assert rep.ok and rep.verified and "youtube.com" in rep.evidence


def test_navigate_without_a_completion_just_presses_return(monkeypatch) -> None:
    s = make_session()
    s.platform_key = lambda: "macos"
    field_ = {"ref": "ax-safari:r1:ax43", "label": "smart search field", "role": "textbox", "value": ""}
    plain = {"state_changes": [{**field_, "changes": {"value": {"after": "bing.com/search?q=x"}}}]}
    acts: list = []

    async def fake_act(*actions):
        acts.append(actions)
        return SimpleNamespace(ok=True, text="", data=plain, payload=plain)

    monkeypatch.setattr(s, "act", fake_act)
    asyncio.run(s.type_address("ax-safari:r1:ax43", "bing.com/search?q=x"))
    assert [a["chord"] for batch in acts for a in batch if a.get("op") == "key"] == ["RETURN"]
    # v6: an address with a path is typed and submitted in one act (one walk of the old page)
    assert len(acts) == 1 and [a["op"] for a in acts[0]] == ["focus", "type", "key"]
    acts.clear()
    asyncio.run(s.type_address("ax-safari:r1:ax43", "bing.com", [{"op": "wait", "text": "x", "gone": True}]))
    assert len(acts) >= 2 and [a["op"] for a in acts[-1]] == ["key", "wait"]  # a bare domain keeps its completion check


def test_address_value_reads_a_field_change_in_an_act_receipt() -> None:
    change = {"state_changes": [{"ref": "ax-safari:r2:ax42", "role": "textbox", "label": "smart search field",
                                 "changes": {"value": {"after": "https://www.bing.com/search?q=x"}}}]}
    r = SimpleNamespace(data=change, payload=change)
    assert vs.address_value(r) == "https://www.bing.com/search?q=x"
    assert vs.address_value(SimpleNamespace(payload={"controls": [{"ref": "a", "label": "Search", "value": "x"}]})) == ""
    assert vs.URLISH.fullmatch("en.wikipedia.org/wiki/Special:Search?search=a+b&go=Go")
    assert not vs.URLISH.fullmatch("weather tokyo")


def test_settings_requests_compile_to_one_setting_step() -> None:
    def steps(r, p="macos"):
        got = compile_request(r, p)
        return [(s.type, s.args) for s in got[0]] if got else None
    assert steps("make the key repeat rate as fast as it goes") == [("setting", {"name": "key repeat", "value": "max"})]
    assert steps("use 24-hour time") == [("setting", {"name": "24-hour time", "on": True})]
    assert steps("stop using 24 hour time", "windows") == [("setting", {"name": "24-hour time", "on": False})]
    assert steps("change the accent colour to purple") == [("setting", {"name": "accent color", "value": "Purple"})]
    assert steps("always show the scroll bars") == [("setting", {"name": "scroll bars", "value": "Always"})]
    assert steps("always show the scroll bars", "windows") == [("setting", {"name": "scroll bars", "on": True})]
    assert steps("reduce motion", "windows") == [("setting", {"name": "animations", "on": False})]
    # opening a pane is navigation, not a change; appearance keeps the measured dark-mode path
    assert steps("open the bluetooth settings")[0] == ("open", {"app": "System Settings"})
    assert steps("switch my computer over to the dark appearance")[0][0] == "toggle"
    assert steps("turn on night light", "windows") == [("setting", {"name": "night light", "on": True})]
    assert steps("turn on night light", "macos")[0][0] == "toggle"  # not in the macOS index: the generic toggle


def _setting_session(monkeypatch, os_key, results, landed_labels=()):
    s = make_session()
    s.platform_key = lambda: os_key
    calls: list = []

    async def fake_skill(name, args, **kw):
        calls.append((name, args))
        return results.get(name, SimpleNamespace(ok=True, verified=True, evidence=f"{name} ok", error=""))

    async def fake_settled(name, args, tries=3):
        return await fake_skill(name, args)

    async def fake_landed(label, tries=6):
        return label in landed_labels

    async def fake_go_to(step, rep):
        calls.append(("go_to", step.args["place"]))
        rep.ok = rep.verified = True

    monkeypatch.setattr(s, "skill", fake_skill)
    monkeypatch.setattr(s, "skill_settled", fake_settled)
    monkeypatch.setattr(s, "landed", fake_landed)
    monkeypatch.setattr(s, "do_go_to", fake_go_to)
    return s, calls


def _windows_page(monkeypatch, s, calls, heading_after=0):
    """The Windows Settings window: open by URI is a call; its heading shows after ``heading_after`` snapshots."""
    seen = {"n": 0}

    async def fake_call(name, args, skill=""):
        calls.append((name, args))
        return SimpleNamespace(ok=True, data={}, payload={}, text="")

    async def fake_snap(**_):
        seen["n"] += 1
        heading = "Taskbar" if seen["n"] > heading_after else "Home"
        data = {"surface": {"title": "Settings"}, "other_controls": [{"ref": "u1", "role": "text", "label": heading}]}
        s._last_receipt = SimpleNamespace(data=data, payload=data, surface="uia-1", text="", ok=True)
        return s._last_receipt

    async def no_sleep(_):
        return None

    monkeypatch.setattr(s, "call", fake_call)
    monkeypatch.setattr(s, "snap", fake_snap)
    monkeypatch.setattr(vs.asyncio, "sleep", no_sleep)


def test_a_windows_setting_opens_its_page_by_uri_and_sees_the_heading(monkeypatch) -> None:
    s, calls = _setting_session(monkeypatch, "windows", {})
    _windows_page(monkeypatch, s, calls, heading_after=1)
    rep = vs.StepReport(vs.Step("setting", {"name": "dock hiding", "on": True}).record())
    asyncio.run(s.do_setting(vs.Step("setting", {"name": "dock hiding", "on": True}), rep))
    assert calls[0] == ("open", {"destination": {"document": "ms-settings:taskbar"}})
    assert calls[-1] == ("toggle", {"target": "Automatically hide the taskbar", "checked": True})
    assert not any(c[0] in ("open_app", "go_to") for c in calls) and rep.ok and rep.verified


def test_a_windows_settings_page_that_never_shows_its_heading_stops(monkeypatch) -> None:
    s, calls = _setting_session(monkeypatch, "windows", {})
    _windows_page(monkeypatch, s, calls, heading_after=99)
    rep = vs.StepReport({})
    asyncio.run(s.do_setting(vs.Step("setting", {"name": "dock hiding", "on": True}), rep))
    assert not rep.ok and "did not open" in rep.error and not any(c[0] == "toggle" for c in calls)


def test_every_windows_setting_names_its_page_and_heading() -> None:
    for name, entry in vs.SETTINGS.items():
        w = entry.get("windows")
        if w:
            assert w["uri"].startswith("ms-settings:") and w["heading"], name


def test_setting_step_kinds_and_the_macos_gap(monkeypatch) -> None:
    s, calls = _setting_session(monkeypatch, "macos", {})
    asyncio.run(s.do_setting(vs.Step("setting", {"name": "key repeat", "value": "max"}), vs.StepReport({})))
    assert calls[-1] == ("select_option", {"target": "Key repeat rate", "value": "max"})
    asyncio.run(s.do_setting(vs.Step("setting", {"name": "accent color", "value": "Purple"}), vs.StepReport({})))
    assert calls[-1] == ("click", {"target": "Purple"})
    missing = SimpleNamespace(ok=False, verified=None, evidence="", error="not_found: nothing here matches 'Magnification'")
    s, calls = _setting_session(monkeypatch, "macos", {"toggle": missing})
    rep = vs.StepReport({})
    asyncio.run(s.do_setting(vs.Step("setting", {"name": "dock magnification", "on": True}), rep))
    assert not rep.ok and "accessibility tree" in rep.error
    rep = vs.StepReport({})
    asyncio.run(s.do_setting(vs.Step("setting", {"name": "night light", "on": True}), rep))
    assert not rep.ok and "no macos place" in rep.error


def test_spoken_setting_requests_need_a_verified_change() -> None:
    from grounder_planner.skills.intents import Facts, goal_intents, unmet
    asked = goal_intents("use 24-hour time", spoken=True)
    assert [i.kind for i in asked] == ["set"]
    assert unmet(asked, Facts(steps=[_r("open_app", {"app": "System Settings"}, "front window 'General'")]))
    assert unmet(asked, Facts(steps=[_r("toggle", {"target": "24-hour time", "checked": True}, "the switch reads on")])) == []
    assert [i.kind for i in goal_intents("open the bluetooth settings", spoken=True)] == ["navigate"]


def test_same_place_is_exact_after_normalising() -> None:
    assert vs.same_place("Desktop & Dock", "desktop and dock") and vs.same_place("Wi‐Fi", "wifi")
    assert vs.same_place("Displays", "display") and vs.same_place("Keyboard", "keyboard settings")
    assert not vs.same_place("Lock Screen", "screen") and not vs.same_place("Slightly dim the display on battery", "battery")
    assert not vs.is_place_candidate({"role": "other", "label": "Sidebar"})


def test_go_to_acts_on_an_alias_label_without_the_model(monkeypatch) -> None:
    s = make_session(FakeProvider([]))  # any model call would fail: none may happen
    s.platform, s.desktop_os, s.current_app = "desktop", "windows", "Settings"
    clicks: list = []

    async def fake_candidates(want):
        return [{"ref": "1", "role": "other", "label": "Lock screen"}, {"ref": "2", "role": "other", "label": "Power & battery"},
                {"ref": "3", "role": "other", "label": "Sidebar"}]

    async def fake_skill(name, args):
        clicks.append(args["target"])
        return Res(ok=True, verified=True, error="", evidence="clicked")

    async def no_snap(**args):
        return None

    monkeypatch.setattr(s, "candidates", fake_candidates)
    monkeypatch.setattr(s, "skill", fake_skill)
    monkeypatch.setattr(s, "snap", no_snap)
    monkeypatch.setattr(s, "front_title", lambda: "Settings - Power & battery" if clicks else "Settings")
    rep = vs.StepReport({})
    asyncio.run(s.do_go_to(vs.Step("go_to", {"place": "battery"}), rep))
    assert clicks == ["Power & battery"] and rep.path == "alias" and rep.verified and s.model_calls == 0
    assert s.used_aliases["battery"][0] == "Power & battery"


def test_go_to_asks_instead_of_a_partial_match(monkeypatch) -> None:
    s = make_session(FakeProvider([json.dumps({"pick": "none"})]))
    clicks: list = []

    async def fake_candidates(want):
        return [{"ref": "1", "role": "other", "label": "Lock Screen"}, {"ref": "2", "role": "other", "label": "Screen Time"}]

    async def fake_skill(name, args):
        clicks.append(args["target"])
        return Res(ok=True, verified=True, error="", evidence="clicked")

    monkeypatch.setattr(s, "candidates", fake_candidates)
    monkeypatch.setattr(s, "skill", fake_skill)
    rep = vs.StepReport({})
    asyncio.run(s.do_go_to(vs.Step("go_to", {"place": "night light"}), rep))
    assert clicks == [] and not rep.verified and s.ask.startswith("I can't find 'night light' here")


def test_a_confirmed_ask_is_learned_only_when_the_postcondition_holds(tmp_path, monkeypatch) -> None:
    from grounder_planner.assistant.memory import RecipeStore
    s = make_session()
    s.memory = RecipeStore(tmp_path / "r.jsonl")
    s.settings.learn = True
    sent: list = []

    async def fake_skill(name, args):
        r = _r(name, dict(args), "clicked")
        s.history.append(r)
        return r

    async def fake_settled(name, args, tries=3):
        return await fake_skill(name, args)

    async def fake_done(payload, result):
        sent.append(payload)
        return "done"

    async def no_snap(**args):
        return None

    monkeypatch.setattr(s, "skill", fake_skill)
    monkeypatch.setattr(s, "skill_settled", fake_settled)
    monkeypatch.setattr(s, "_send_done", fake_done)
    monkeypatch.setattr(s, "snap", no_snap)
    monkeypatch.setattr(s, "front_title", lambda: "Energy")
    pending = {"request": "open the juice settings", "phrase": "juice", "labels": ["Energy"], "app": "System Settings"}
    asyncio.run(s.answer_ask(s.result, pending))
    assert sent == [{"completed": True}]
    assert [(e["phrase"], e["label"]) for e in s.memory.aliases("System Settings")] == [("juice", "Energy")]
    # a confirmation whose landed control does not satisfy the request stores nothing
    s2 = make_session()
    s2.memory = RecipeStore(tmp_path / "r2.jsonl")
    s2.settings.learn = True
    monkeypatch.setattr(s2, "skill", lambda name, args: fake_skill(name, args))
    monkeypatch.setattr(s2, "_send_done", fake_done)

    async def unverified(rep, step, name, args, key, kind="any"):
        rep.verified = False

    monkeypatch.setattr(s2, "resolve_or_pick", unverified)
    asyncio.run(s2.answer_ask(s2.result, pending))
    assert s2.memory.aliases("System Settings") == []


def test_the_alias_skill_is_data_and_generic() -> None:
    assert "battery" in vs.ALIASES["macos"]["system settings"] and "battery" in vs.ALIASES["windows"]["settings"]
def test_no_keyless_keys_while_a_terminal_has_focus(monkeypatch) -> None:
    s = make_session()
    s._last_receipt = SimpleNamespace(data={"windows": [
        {"title": "Administrator: Windows PowerShell (x86)", "active": True, "surface": "u01"}]}, text="", surface="u01")
    sent: list = []

    async def fake_act(*steps):
        sent.append(steps)
        return None

    async def fake_snap(**k):
        return None

    monkeypatch.setattr(s, "act", fake_act)
    monkeypatch.setattr(s, "snap", fake_snap)
    monkeypatch.setattr(s, "address_bar_ref", lambda: None)

    async def no_field():
        return None
    monkeypatch.setattr(s, "find_address_ref", no_field)
    asyncio.run(s.navigate("example.org"))
    assert sent == []


def _r(skill, args, evidence="", texts=()):
    r = Res(ok=True, verified=True, error="", evidence=evidence)
    r.skill, r.args, r.texts = skill, args, list(texts)
    return r


def test_spoken_postcondition_open_item_needs_the_item_shown() -> None:
    from grounder_planner.skills.intents import Facts, goal_intents, unmet
    intents = goal_intents("open my travel checklist", spoken=True)
    assert [(i.kind, i.target) for i in intents] == [("navigate", "my travel checklist")]
    only_app = Facts(steps=[_r("open_app", {"app": "TextEdit"}, "front window 'Untitled' (ax-textedit)")])
    assert unmet(intents, only_app)
    shown = Facts(steps=[_r("open_file", {"path": "travel checklist.txt"}, "front window 'travel checklist.txt'")])
    assert unmet(intents, shown) == []


def test_spoken_postcondition_quit_is_not_closing_a_window() -> None:
    from grounder_planner.skills.intents import Facts, goal_intents, unmet
    intents = goal_intents("quit the calculator", spoken=True)
    assert [i.kind for i in intents] == ["quit"]
    assert unmet(intents, Facts(steps=[_r("shortcut", {"keys": "MOD+W"}, "window closed")]))
    assert unmet(intents, Facts(steps=[_r("quit_app", {"app": "Calculator"}, "Calculator quit")])) == []
    assert not any(i.kind == "quit" for i in goal_intents("close this tab", spoken=True))


def test_app_names_ignore_spacing_and_case() -> None:
    from grounder_planner.assistant.steps import app_name
    assert app_name("text edit", "macos") == app_name("TextEdit", "macos") == app_name("Text Edit", "macos") == "TextEdit"
    assert app_name("Face Time", "macos") == "FaceTime" and app_name("app store", "macos") == "App Store"
    assert app_name("Note Pad", "windows") == "Notepad" and app_name("snippingtool", "windows") == "Snipping Tool"
    assert app_name("text", "macos") is None
    assert compile_request("Quit text edit", "macos")[0][0].args == {"app": "TextEdit"}


def test_spoken_postcondition_quit_matches_names_that_differ_in_spacing() -> None:
    from grounder_planner.skills.intents import Facts, goal_intents, unmet
    quit_te = _r("quit_app", {"app": "TextEdit"}, "TextEdit quit: its window ax-textedit is gone")
    assert unmet(goal_intents("Quit text edit", spoken=True), Facts(steps=[quit_te])) == []
    quit_pp = _r("quit_app", {"app": "Power Point"}, "Power Point quit")
    assert unmet(goal_intents("quit powerpoint", spoken=True), Facts(steps=[quit_pp])) == []
    # a different app is still not the one asked for
    assert unmet(goal_intents("quit text edit", spoken=True), Facts(steps=[_r("quit_app", {"app": "Notes"}, "Notes quit")]))
    assert unmet(goal_intents("quit text edit", spoken=True), Facts(steps=[_r("quit_app", {"app": "Text"}, "Text quit")]))


def test_spoken_web_lookups_from_the_desktop_need_the_page_to_show_the_query() -> None:
    from grounder_planner.skills.intents import Facts, goal_intents, unmet
    asked = goal_intents("look up the eiffel tower on wikipedia", spoken=True)
    assert [(i.kind, i.target) for i in asked] == [("navigate", "eiffel tower")]
    landed = _r("open_page", {"url": "en.wikipedia.org/wiki/Special:Search?search=eiffel+tower"},
                "front window title is now 'Start Page'; the address bar shows "
                "'https://en.wikipedia.org/wiki/Special:Search?search=eiffel+tower&go=Go'")
    assert unmet(asked, Facts(steps=[landed])) == []
    elsewhere = _r("open_page", {"url": "en.wikipedia.org"}, "the address bar shows 'https://en.wikipedia.org/wiki/Main_Page'")
    assert unmet(asked, Facts(steps=[elsewhere]))  # the request's own words in the step's url are not evidence
    assert [(i.kind, i.target) for i in goal_intents("show me paris on a map", spoken=True)] == [("navigate", "paris")]
    assert [(i.kind, i.target) for i in goal_intents("search the web for banana bread", spoken=True)] == [("navigate", "banana bread")]
    assert [i.kind for i in goal_intents("find the file called taxes", spoken=True)] == ["select"]  # files come first


def test_spoken_postcondition_answer_must_come_from_the_asked_item() -> None:
    s = make_session()
    s.goal = "Goal: what's on my camping list"
    s.history = [_r("read_value", {"query": "question", "source": "Untitled"}, "read 'Untitled'")]
    assert asyncio.run(s._finish({"status": "answered", "answer": "Untitled"}, s.result)) == "refused"
    assert "camping list" in s.rejected[-1]


def test_skills_planner_intents_are_unchanged_by_the_spoken_shapes() -> None:
    from grounder_planner.skills.intents import goal_intents
    assert goal_intents("quit the calculator") == [] and goal_intents("open my travel checklist")[0].target == ""


def test_scroll_more_pages_a_virtualized_sidebar_until_nothing_new(monkeypatch) -> None:
    s = make_session()
    side = {"ref": "ax-s:r1:n1", "label": "Sidebar", "role": "outline"}
    low = [side, {"ref": "ax-s:r3:n9", "label": "Users & Groups"}]
    top = [side, {"ref": "ax-s:r5:n1", "label": "Bluetooth"}, {"ref": "ax-s:r5:n2", "label": "Wi-Fi"}]
    # down: one new page, then the list stops; up: back past the seen rows to the top, where it stops again
    pages = [low, low, [side, {"ref": "ax-s:r4:n2", "label": "Wi-Fi"}], top, top]
    s._last_receipt = SimpleNamespace(payload={"elements": [side, {"ref": "ax-s:r1:n2", "label": "Wi-Fi"}]})
    acts: list = []

    async def fake_act(action):
        acts.append(action)
        return SimpleNamespace(ok=True)

    async def fake_snap(**args):
        return SimpleNamespace(payload={"elements": pages.pop(0)})

    monkeypatch.setattr(s, "act", fake_act)
    monkeypatch.setattr(s, "snap", fake_snap)
    new = asyncio.run(s.scroll_more({"sidebar", "wi-fi"}))
    assert [e["label"] for e in new] == ["Users & Groups", "Bluetooth"]
    assert [a["direction"] for a in acts] == ["down", "down", "up", "up", "up"]
    assert all(a["op"] == "scroll" and a["ref"] == side["ref"] for a in acts)


def test_a_reply_to_the_question_picks_a_label() -> None:
    s = make_session()
    one = {"labels": ["Energy"]}
    assert s.reply_to_ask("yes", one) == "Energy" and s.reply_to_ask("yes please", one) == "Energy"
    assert s.reply_to_ask("no, I meant Sound", one) == "Sound"
    assert s.reply_to_ask("I mean the energy one", {"labels": ["Battery", "Energy"]}) == "Energy"
    assert s.reply_to_ask("yes", {"labels": ["Battery", "Energy"]}) is None
    assert s.reply_to_ask("open the wifi settings", one) is None


def test_the_request_own_words_are_not_evidence_that_its_item_is_shown() -> None:
    from grounder_planner.skills.intents import Facts, goal_intents, unmet
    from grounder_planner.skills_session import SkillResult

    def check(goal, skill, args, evidence):
        return unmet(goal_intents(goal, spoken=True), Facts(steps=[SkillResult(skill, args, ok=True, verified=True, evidence=evidence)]))

    # an open of "my X" that landed on some other window shows nothing about X
    assert check("open my travel checklist", "open_app", {"app": "Travel Checklist"}, "front window 'Downloads' (ax-finder)")
    assert not check("open my travel checklist", "open_app", {"app": "Travel Checklist"}, "front window 'Travel Checklist' (ax-notes)")
    # a read whose query names the item, from a window that isn't the item, is not an answer from it
    assert check("what's on my travel checklist", "read_value", {"query": "what's on my travel checklist", "source": "Downloads"}, "Untitled")
    assert not check("what's on my travel checklist", "read_value", {"query": "x", "source": "Travel Checklist"}, "read 'passport'")


def test_scroll_more_stops_on_the_page_that_shows_the_wanted_row(monkeypatch) -> None:
    s = make_session()
    side = {"ref": "ax-s:r1:n1", "label": "Sidebar", "role": "outline"}
    s._last_receipt = SimpleNamespace(payload={"elements": [side, {"ref": "ax-s:r1:n2", "label": "Wi-Fi"}]})
    pages = [[side, {"ref": "ax-s:r2:n9", "label": "Users & Groups"}], [side, {"ref": "ax-s:r3:n2", "label": "Wi-Fi"}]]
    acts: list = []

    async def fake_act(action):
        acts.append(action)
        return SimpleNamespace(ok=True)

    async def fake_snap(**args):
        return SimpleNamespace(payload={"elements": pages.pop(0)})

    monkeypatch.setattr(s, "act", fake_act)
    monkeypatch.setattr(s, "snap", fake_snap)
    asyncio.run(s.scroll_more({"sidebar", "wi-fi"}, stop=lambda e: e["label"] == "Users & Groups"))
    assert [a["direction"] for a in acts] == ["down"]  # the row stays on screen for the click



def test_a_confirmed_row_that_is_selected_but_does_not_open_is_not_learned(tmp_path, monkeypatch) -> None:
    from grounder_planner.assistant.memory import RecipeStore
    s = make_session()
    s.memory = RecipeStore(tmp_path / "r.jsonl")
    s.settings.learn = True
    sent: list = []

    async def fake_skill(name, args):
        r = _r(name, dict(args), "state_changes: change")
        s.history.append(r)
        return r

    async def fake_settled(name, args, tries=3):
        return await fake_skill(name, args)

    async def fake_done(payload, result):
        sent.append(payload)

    async def no_snap(**args):
        return None

    async def no_sleep(t):
        return None

    monkeypatch.setattr(s, "skill", fake_skill)
    monkeypatch.setattr(s, "skill_settled", fake_settled)
    monkeypatch.setattr(s, "_send_done", fake_done)
    monkeypatch.setattr(s, "snap", no_snap)
    monkeypatch.setattr(vs.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(s, "front_title", lambda: "Accessibility")  # the row was selected, the old pane stayed
    pending = {"request": "open the juice settings", "phrase": "juice", "labels": ["Energy"], "app": "System Settings"}
    asyncio.run(s.answer_ask(s.result, pending))
    assert "blocked" in sent[0] and s.memory.aliases("System Settings") == []


def test_file_and_note_requests_compile_to_their_own_steps() -> None:
    from grounder_planner.assistant.steps import compile_request
    cases = {
        "change the name of the cover letter to cover letter v2": [("rename", {"item": "cover letter", "new_name": "cover letter v2"})],
        "move the scan to my downloads": [("move", {"item": "scan", "destination": "Downloads"})],
        "put the tickets in the travel folder": [("move", {"item": "tickets", "destination": "travel"})],
        "make a copy of the contract": [("duplicate", {"item": "contract"})],
        "create a new folder called invoices in documents": [("new_folder", {"name": "invoices", "place": "Documents"})],
        "start a music folder": [("new_folder", {"name": "music", "place": None})],
        "where's the passport scan file": [("find_file", {"name": "passport scan"})],
        "open notes.txt with notepad": [("open_item", {"item": "notes.txt", "app": "Notepad"})],
        "bring up my pictures": [("open_folder", {"folder": "Pictures"})],
        "jot down call the vet": [("add_note", {"text": "call the vet"})],
        "open notes and add bring a jacket": [("add_note", {"text": "bring a jacket"})],
        "remind me to pay the gas bill": [("add_reminder", {"text": "pay the gas bill"})],
    }
    for text, want in cases.items():
        steps = compile_request(text, "windows" if "notepad" in text else "macos")[0]
        assert [(s.type, s.args) for s in steps] == want, text


def test_spoken_file_intents_are_what_the_done_gate_checks() -> None:
    from grounder_planner.skills.intents import goal_intents
    k = lambda g: [(i.kind, i.target, i.new) for i in goal_intents(g, spoken=True)]
    assert k("change the name of the cover letter to cover letter v2") == [("rename", "cover letter", "cover letter v2")]
    assert k("move the scan to my downloads") == [("move", "scan", "")]
    assert k("create a new folder called invoices in documents") == [("create", "", "invoices")]
    assert k("remind me to pay the gas bill") == [("create", "", "pay the gas bill")]
    assert k("where's the passport scan file") == [("select", "passport scan", "")]
    assert k("bring up my pictures") == [("navigate", "pictures", "")]


def test_press_never_sends_a_keyless_key_on_windows(monkeypatch) -> None:
    s = make_session()
    s.platform, s.desktop_os = "desktop", "windows"
    s._last_receipt = SimpleNamespace(payload={"elements": [{"ref": "uia-x:r1:n1", "label": "Items View"}]})
    sent: list = []

    async def fake_act(*steps):
        sent.append(steps)
        return SimpleNamespace(ok=False)

    monkeypatch.setattr(s, "act", fake_act)
    asyncio.run(s.press("CTRL+V"))
    asyncio.run(s.press("CTRL+C", "uia-x:r1:n9"))
    assert sent and all(any("ref" in st for st in steps) for steps in sent)


def test_same_file_is_the_name_with_or_without_its_extension() -> None:
    assert vs.same_file("taxes.txt", "taxes") and vs.same_file("Taxes", "taxes") and vs.same_file("budget.txt", "budget.txt")
    assert not vs.same_file("taxes 2026", "taxes") and not vs.same_file("taxes 2026.txt", "taxes")


# ------------------------------------------------------------------ the slot-form splitter (split.py)

from grounder_planner.assistant import split as sp  # noqa: E402


def test_split_grammar_and_few_shot_are_valid() -> None:
    g = sp.GRAMMAR
    for kind in sp.ARGS:
        assert f"v-{kind.replace('_', '-')} ::=" in g
    for plat, req, steps in sp.FEW_SHOT:
        assert sp.validate({"steps": steps}) is None, req
        sp.to_steps(steps, req, plat)  # every example converts (or is an abstention)
    assert sum(1 for _, _, steps in sp.FEW_SHOT if not steps) >= 5  # abstention examples
    msgs = sp.messages("open calculator", "macos")
    assert msgs[0]["role"] == "system" and msgs[-1]["content"] == "Platform: macos\nRequest: open calculator"


def test_split_validate_rejects_missing_keys_and_bad_enums() -> None:
    assert sp.validate({"steps": [{"type": "open", "args": {"app": "Notes"}}]}) is None
    assert sp.validate({"steps": [{"type": "new_folder", "args": {"name": "x"}}]})  # place missing
    assert sp.validate({"steps": [{"type": "setting", "args": {"name": "volume", "on": True, "value": None}}]})
    assert sp.validate({"steps": [{"type": "open", "args": {"intent": "lottery", "query": "x"}}]})
    assert sp.validate([]) and sp.validate({"steps": [], "extra": 1})


def test_split_web_open_uses_the_url_templates() -> None:
    steps = sp.to_steps([{"type": "open", "args": {"intent": "weather", "query": "oslo"}}, {"type": "read", "args": {}}],
                        "is it cold in oslo", "windows")
    assert [s.type for s in steps] == ["open", "read"]
    assert steps[0].args["url"].startswith("bing.com/search?q=weather") and steps[0].args["intent"] == "weather"
    assert "oslo" in steps[0].args["url"] and steps[0].args["strict"] is False
    play = sp.to_steps([{"type": "open", "args": {"intent": "music", "query": "lofi beats"}},
                        {"type": "click", "args": {"target": "first result"}}], "put lofi beats on", "macos")
    assert [s.type for s in play] == ["open", "click"] and play[1].args["first_result"] is True  # one click, not two
    site = sp.to_steps([{"type": "open", "args": {"intent": "site", "query": "github.com"}}], "take me to github.com", "macos")
    assert site[0].args["url"] == "github.com"
    tr = sp.to_steps([{"type": "open", "args": {"intent": "translate", "query": "good night"}}],
                     "how is good night said in italian", "windows")
    assert "tl=it" in tr[0].args["url"] and "good+night" in tr[0].args["url"]
    odd = sp.to_steps([{"type": "open", "args": {"intent": "price", "query": "a used bicycle"}}], "price of a used bicycle", "macos")
    assert odd[0].args["url"] == "bing.com/search?q=used+bicycle+price"  # no template takes it: a web search for its price (v8)
    strict = sp.to_steps([{"type": "open", "args": {"intent": "define", "query": "ephemeral"}}], "what's ephemeral", "macos", strict=True)
    assert strict[0].args["strict"] is True and strict[0].args["intent"] == "define"


def test_split_desktop_steps_match_the_compilers_form() -> None:
    steps = sp.to_steps([{"type": "open", "args": {"app": "text edit"}},
                         {"type": "new_folder", "args": {"name": "trip", "place": None}},
                         {"type": "setting", "args": {"name": "bluetooth", "on": False, "value": None}},
                         {"type": "setting", "args": {"name": "appearance", "on": True, "value": None}},
                         {"type": "set_value", "args": {"control": "volume", "value": None, "unit": "percent", "delta": -25}},
                         {"type": "go_to", "args": {"place": "Sound", "tab": None}}],
                        "open text edit then make a folder trip and bluetooth off and go dark and quieter and sound",
                        "macos")
    assert [(s.type, s.args) for s in steps] == [
        ("open", {"app": "TextEdit"}), ("new_folder", {"name": "trip", "place": None}),
        ("setting", {"name": "bluetooth", "on": False}),
        ("toggle", {"setting": "dark mode", "on": True, "appearance": "Dark"}),
        ("set_value", {"control": "volume", "unit": "percent", "delta": -25}), ("go_to", {"place": "Sound"})]
    assert all(s.source == "split" for s in steps)


def test_split_refuses_invented_text_and_unknown_places() -> None:
    with pytest.raises(sp.SplitRefused):
        sp.to_steps([{"type": "add_note", "args": {"text": "buy oat milk"}}], "jot something down", "macos")
    with pytest.raises(sp.SplitRefused):
        sp.to_steps([{"type": "search", "args": {"query": "cheap flights"}}], "look around", "windows")
    with pytest.raises(sp.SplitRefused):  # the settings index knows no macOS place for this one
        sp.to_steps([{"type": "setting", "args": {"name": "night light", "on": True, "value": None}}], "night light on", "macos")
    ok = sp.to_steps([{"type": "add_note", "args": {"text": "Buy oat milk"}}], "note: buy oat-milk", "macos")
    assert ok[0].args == {"text": "Buy oat milk"}


class GrammarProvider(FakeProvider):
    def chat(self, messages, tools, *, thinking=False, response_format=None, cancel=None, grammar=None):
        self.seen.append({"grammar": grammar, "response_format": response_format, "messages": messages})
        return super().chat(messages, tools, thinking=thinking, response_format=None, cancel=cancel)


def test_grammar_split_sends_a_raw_grammar_not_response_format() -> None:
    prov = GrammarProvider([json.dumps({"steps": [{"type": "quit", "args": {"app": "text edit"}}]})])
    s = make_session(prov)
    os_name = "windows" if s.platform_key() == "windows" else "macos"
    steps, why = asyncio.run(s.grammar_split("get rid of text edit"))
    assert why == "" and [(x.type, x.args) for x in steps] == [("quit", {"app": "TextEdit" if os_name == "macos" else "Text Edit"})]
    sent = prov.seen[0]
    assert sent["grammar"] == sp.GRAMMAR and sent["response_format"] is None
    assert sent["messages"][-1]["content"] == f"Platform: {os_name}\nRequest: get rid of text edit"
    assert s.model_calls == 1


@pytest.mark.parametrize("reply, why", [
    ({"steps": []}, "abstain"),
    ({"steps": [{"type": "type", "args": {"text": "never said", "field": None}}]}, "not the request's own words"),
    ({"steps": [{"type": "open", "args": {}}]}, "invalid"),
])
def test_grammar_split_abstains_instead_of_guessing(reply, why) -> None:
    s = make_session(GrammarProvider([json.dumps(reply)]))
    steps, got = asyncio.run(s.grammar_split("do the thing"))
    assert steps == [] and why in got


def test_an_abstention_becomes_a_question_not_the_planner(monkeypatch) -> None:
    s = make_session(GrammarProvider([json.dumps({"steps": []})]))
    s.goal = "Goal: hmm do the usual"
    s.settings = vs.VoiceSettings(splitter="grammar", planner_fallback=False)
    sent: list[dict] = []

    async def snap(*a, **k):
        return None

    async def send_done(payload, result):
        sent.append(payload)

    async def planner(*a, **k):
        raise AssertionError("the planner must not run")

    monkeypatch.setattr(s, "snap", snap)
    monkeypatch.setattr(s, "_send_done", send_done)
    monkeypatch.setattr(vs.SkillsSession, "run", planner)
    monkeypatch.setattr(vs, "compile_request", lambda *a, **k: None)
    result = asyncio.run(s.run())
    assert result.outcome == "done" and s.compiled_path == "ask"
    assert sent and "blocked" in sent[0] and "do the usual" in sent[0]["blocked"]
    assert result.voice["plan_path"] == "ask" and result.voice["steps"][-1]["path"] == "ask"


def test_split_prompt_examples_are_far_from_benchmark_requests() -> None:
    """The prompt's own examples are not near any benchmark request or goal (word Jaccard < 0.5, as in the pilot)."""
    texts = [t["request"] for t in json.loads((ROOT / "everyday" / "tasks.json").read_text(encoding="utf-8"))["tasks"]]
    for f in [ROOT / "demo" / "macapps" / "tasks.json", ROOT / "demo" / "winapps" / "tasks.json",
              *(ROOT / "demo" / "winapps").glob("heldout_v*.json")]:
        data = json.loads(f.read_text(encoding="utf-8"))
        for t in data["tasks"] if isinstance(data, dict) else data:
            texts += [str(t.get(k)) for k in ("request", "goal", "instruction") if t.get(k)]

    def words(x: str) -> set[str]:
        return set(re.sub(r"[^\w\s']", " ", x.casefold()).split())

    bench = [words(t) for t in texts]
    enough = len(texts) > 100
    prompts = [req for _, req, _ in sp.FEW_SHOT] + [turn["request"] for turn, _ in sp.RECOVERY_SHOTS]
    near = sum(1 for req in prompts if any(len(words(req) & b) / max(1, len(words(req) | b)) >= 0.5 for b in bench))
    del texts, bench  # the messages name no benchmark text, so a failure does not show it to whoever fixes it
    assert enough
    assert near == 0, f"{near} prompt example(s) are near a benchmark text"


# ------------------------------------------------------------------ voice-v2: E4B first, recovery, executor fixes

def test_rules_split_an_items_location_from_its_name() -> None:
    from grounder_planner.assistant.steps import split_location

    assert split_location("the essay outline file in my documents") == ("the essay outline", "Documents")
    assert split_location("invoice scan from my downloads") == ("invoice scan", "Downloads")
    assert split_location("the photo list") == ("the photo list", None)
    got = compile_request("rename the essay outline in my documents to essay v2", "macos")[0]
    assert [(x.type, x.args) for x in got] == [("rename", {"item": "essay outline", "from": "Documents", "new_name": "essay v2"})]
    got = compile_request("move the invoice scan from my downloads to documents", "macos")[0]
    assert got[0].args == {"item": "invoice scan", "from": "Downloads", "destination": "Documents"}
    conv = sp.to_steps([{"type": "rename", "args": {"item": "the essay outline in my documents", "new_name": "essay v2"}}], "x", "macos")
    assert conv[0].args == {"item": "essay outline", "new_name": "essay v2", "from": "Documents"}


def test_fast_shapes_are_the_measured_ones() -> None:
    assert sp.shape(compile_request("make a note that says call the bank", "macos")[0]) == "add_note"
    assert "add_note" in sp.FAST_SHAPES and "setting" not in sp.FAST_SHAPES and "move" not in sp.FAST_SHAPES


def run_plan(monkeypatch, replies, rules, outcomes, request="do it"):
    """Run a session with a scripted model, the rules' parse and scripted step outcomes ([(ok, error)] in order)."""
    s = make_session(GrammarProvider([json.dumps(r) for r in replies]))
    s.goal = f"Goal: {request}"
    s.settings = vs.VoiceSettings(splitter="grammar", planner_fallback=False)
    sent: list[dict] = []
    ran: list[vs.Step] = []
    outs = list(outcomes)

    async def nothing(*a, **k):
        return None

    async def send_done(payload, result):
        sent.append(payload)

    async def run_step(step):
        ran.append(step)
        ok, err = outs.pop(0)
        return vs.StepReport(step.record(), ok=ok, verified=ok, path="rule", error=err, evidence="fine" if ok else "")

    async def finish(payload, result):
        sent.append({"finish": payload})
        return "done"

    async def planner(*a, **k):
        raise AssertionError("the planner must not run")

    monkeypatch.setattr(s, "snap", nothing)
    monkeypatch.setattr(s, "_send_done", send_done)
    monkeypatch.setattr(s, "run_step", run_step)
    monkeypatch.setattr(s, "_finish", finish)
    monkeypatch.setattr(vs.SkillsSession, "run", planner)
    monkeypatch.setattr(vs, "compile_request", lambda *a, **k: rules)
    result = asyncio.run(s.run())
    return s, result, sent, ran


def test_e4b_splits_first_and_rules_only_on_abstention(monkeypatch) -> None:
    quit_ = {"steps": [{"type": "quit", "args": {"app": "Notes"}}]}
    rules = ([vs.Step("move", {"item": "rook", "destination": "a5"})], "grammar")
    s, result, sent, ran = run_plan(monkeypatch, [quit_], rules, [(True, "")])
    assert s.plan_source == "e4b" and [x.type for x in ran] == ["quit"] and s.model_calls == 1
    s, result, sent, ran = run_plan(monkeypatch, [{"steps": []}], rules, [(True, "")])
    assert s.plan_source == "rules-fallback" and [x.type for x in ran] == ["move"]
    s, result, sent, ran = run_plan(monkeypatch, [{"steps": []}], None, [])
    assert s.compiled_path == "ask" and "blocked" in sent[0] and not ran


def test_fast_shape_skips_the_model(monkeypatch) -> None:
    rules = ([vs.Step("add_note", {"text": "call the bank"})], "grammar")
    s, result, sent, ran = run_plan(monkeypatch, [], rules, [(True, "")])
    assert s.plan_source == "rules" and s.model_calls == 0 and [x.type for x in ran] == ["add_note"]


def test_recovery_replans_the_rest_and_learns_only_the_final_plan(monkeypatch) -> None:
    first = {"steps": [{"type": "open", "args": {"app": "Notes"}}, {"type": "go_to", "args": {"place": "fruit", "tab": None}}]}
    again = {"steps": [{"type": "go_to", "args": {"place": "Fruit & veg", "tab": None}}]}
    learned: list = []
    monkeypatch.setattr(vs.VoiceSession, "learn", lambda self, steps, ok: learned.append(([x.args for x in steps], ok)))
    s, result, sent, ran = run_plan(monkeypatch, [first, again], None, [(True, ""), (False, "not_found"), (True, "")])
    assert [x.args.get("place") for x in ran] == [None, "fruit", "Fruit & veg"] and s.replans == 1
    assert learned == [([{"app": "Notes"}, {"place": "Fruit & veg"}], True)]  # the failed step is not part of the recipe
    user = [e for e in s.provider.seen if "messages" in e][1]["messages"][-1]["content"]
    assert "Failed:" in user and "not_found" in user and "Done:" in user


def test_recovery_is_bounded_and_an_abstention_asks(monkeypatch) -> None:
    plan = {"steps": [{"type": "click", "args": {"target": "Go"}}]}
    other = {"steps": [{"type": "click", "args": {"target": "Start"}}]}
    third = {"steps": [{"type": "click", "args": {"target": "Begin"}}]}
    s, result, sent, ran = run_plan(monkeypatch, [plan, other, third], None, [(False, "x")] * 3)
    assert s.replans == 2 and len(ran) == 3 and "blocked" in sent[-1]  # two re-plans, then an honest stop
    s, result, sent, ran = run_plan(monkeypatch, [plan, {"steps": []}], None, [(False, "x")])
    assert s.compiled_path == "split" and "What should I do instead" in sent[-1]["blocked"]
    assert result.voice["steps"][-1]["path"] == "ask"


def test_a_replan_that_repeats_the_failed_step_is_not_taken(monkeypatch) -> None:
    plan = {"steps": [{"type": "click", "args": {"target": "Go"}}]}
    s, result, sent, ran = run_plan(monkeypatch, [plan, plan], None, [(False, "x")])
    assert len(ran) == 1 and "blocked" in sent[-1]


def test_the_step_budget_caps_a_plan(monkeypatch) -> None:
    many = {"steps": [{"type": "click", "args": {"target": f"b{i}"}} for i in range(6)]}
    more = {"steps": [{"type": "click", "args": {"target": f"c{i}"}} for i in range(6)]}
    s, result, sent, ran = run_plan(monkeypatch, [many, more], None, [(True, "")] * 5 + [(False, "x")] + [(True, "")] * 6)
    assert len(ran) == 6 and "step budget" in sent[-1]["blocked"]


def test_a_navigation_landing_that_shows_the_query_is_the_change() -> None:
    assert vs.title_shows_query("Eiffel Tower - Wikipedia", {"site_query": "eiffel tower"})
    assert vs.title_shows_query("lofi beats - YouTube", {"query": "lofi beats youtube"})
    assert not vs.title_shows_query("YouTube", {"site_query": "lofi beats"})
    s = make_session()
    assert s._unmet([], vs.Facts(steps=[]))  # no landing: still "could not be identified"
    s.nav_landed = "front window title is now 'Eiffel Tower - Wikipedia'"
    assert s._unmet([], vs.Facts(steps=[])) == []


def test_a_domain_query_matches_the_sites_name_and_a_question_is_not_finished_by_a_landing() -> None:
    assert vs.title_shows_query("Gitea · Self-hosted Git", {"query": "gitea.io"})
    assert not vs.title_shows_query("Example Domain", {"query": "gitea.io"})
    s = make_session()
    s.request = "how deep is lake baikal"
    s.nav_landed = "front window title is now 'Lake Baikal - Wikipedia'"
    assert s._unmet([], vs.Facts(steps=[]))  # a question needs its answer read, not the page


def test_a_web_plan_reads_a_questions_answer_and_opens_the_first_result_to_play() -> None:
    q = sp.to_steps([{"type": "open", "args": {"intent": "wiki", "query": "lake baikal"}}],
                    "how deep is lake baikal", "windows")
    assert [x.type for x in q] == ["open", "read"] and q[-1].args["question"] == "question"
    w = sp.to_steps([{"type": "open", "args": {"intent": "weather", "query": "tromso"}}, {"type": "read", "args": {}}],
                    "what's it doing outside in tromso", "windows")
    assert w[-1].args["question"] == "temperature"
    v = sp.to_steps([{"type": "open", "args": {"intent": "video", "query": "tying a bowline knot"}}],
                    "watch a clip about tying a bowline knot", "windows")
    assert [x.type for x in v] == ["open", "click"] and v[1].args.get("first_result")
    found = sp.to_steps([{"type": "open", "args": {"intent": "video", "query": "tying a bowline knot"}}],
                        "search youtube for tying a bowline knot", "windows")
    assert [x.type for x in found] == ["open"]  # a search shows the results
    p = sp.to_steps([{"type": "open", "args": {"intent": "music", "query": "sea shanties"}},
                     {"type": "click", "args": {"target": "play button"}}], "play some sea shanties", "windows")
    assert [x.type for x in p] == ["open", "click"] and p[1].args.get("first_result")
    assert [x.type for x in sp.to_steps([{"type": "open", "args": {"intent": "site", "query": "gitea.io"}}],
                                        "take me over to gitea.io", "windows")] == ["open"]


def test_a_tree_of_an_earlier_page_is_stale() -> None:
    def rec(tree: str, window: str) -> Any:
        data = {"surface": {"id": "uia-1", "title": tree}, "windows": [{"surface": "uia-1", "title": window, "active": True}]}
        return SimpleNamespace(data=data, payload=data, surface="uia-1", text="")
    assert vs.stale_tree(rec("Old page - Edge", "New page - Edge"))
    assert not vs.stale_tree(rec("Same - Edge", "Same\u200b - Edge".replace("\u200b", "\u200b")))
    assert not vs.stale_tree(SimpleNamespace(data={"surface": {"title": "Notes"}}, surface="ax-notes", text=""))


def test_refresh_redispatches_when_the_tree_is_stale(monkeypatch) -> None:
    s = make_session()
    old = {"surface": {"id": "uia-1", "title": "Old - Edge"}, "windows": [{"surface": "uia-1", "title": "New - Edge", "active": True}],
           "other_controls": [{"ref": "u01:00x", "role": "textbox", "label": "Address and search bar"}]}
    new = {**old, "surface": {"id": "uia-1", "title": "New - Edge"}}
    seen: list = []
    state = {"r": old}

    async def fake_call(name, args, skill=""):
        seen.append(name)
        return SimpleNamespace(ok=True, data={}, payload={}, text="")

    async def fake_snap(**_):
        s._last_receipt = SimpleNamespace(data=state["r"], payload=state["r"], surface="uia-1", text="", ok=True)
        return s._last_receipt

    async def fake_act(*actions):
        seen.append([a.get("op") for a in actions])
        state["r"] = new
        return SimpleNamespace(ok=True, data={}, payload={}, text="")

    monkeypatch.setattr(s, "call", fake_call)
    monkeypatch.setattr(s, "snap", fake_snap)
    monkeypatch.setattr(s, "act", fake_act)
    r = asyncio.run(s.refresh())
    assert ["focus", "key"] in seen and vs.tree_title(r) == "New - Edge"


def test_a_consent_button_that_ignores_the_click_is_pressed_with_the_keyboard(monkeypatch) -> None:
    s = make_session()
    button = {"ref": "u01:053", "role": "button", "label": "Reject all"}
    addr = {"ref": "u01:00x", "role": "textbox", "label": "Address and search bar"}
    pages = [{"surface": {"title": "t"}, "other_controls": [addr, button]},  # the click did nothing
             {"surface": {"title": "t"}, "other_controls": [addr]}]
    acts: list = []

    async def fake_act(*actions):
        acts.append([a.get("op") for a in actions])
        refs.append(actions[0].get("ref"))
        return SimpleNamespace(ok=True, data={}, payload={}, text="")

    refs: list = []
    pages[1:1] = [pages[0]] * 3  # the button stays through the four looks after the click

    async def fake_snap(**_):
        d = pages.pop(0) if len(pages) > 1 else pages[0]
        s._last_receipt = SimpleNamespace(data=d, payload=d, surface="uia-1", text="", ok=True)
        return s._last_receipt

    async def no_sleep(_):
        return None

    s._last_receipt = SimpleNamespace(data=pages[0], payload=pages[0], surface="uia-1", text="", ok=True)
    monkeypatch.setattr(s, "act", fake_act)
    monkeypatch.setattr(s, "snap", fake_snap)
    monkeypatch.setattr(vs.asyncio, "sleep", no_sleep)
    asyncio.run(s.decline(button))
    assert ["click"] in acts and ["focus", "key"] in acts and acts.index(["click"]) == 0
    # looks (focus the address field, Escape) until the button is still there after four, then the keys on it
    keys = [i for i, r in enumerate(refs) if r == "u01:053" and acts[i] == ["focus", "key"]]
    assert len(keys) == 1 and acts.count(["focus", "key"]) == 6


def test_a_recovery_never_quits_what_was_not_asked_or_accepts_cookies() -> None:
    St = vs.Step
    assert vs.unsafe_recovery(St("quit", {"app": "Microsoft Edge"}), "what's the forecast for tromso")
    assert not vs.unsafe_recovery(St("quit", {"app": "Notes"}), "close notes then open music")
    assert vs.unsafe_recovery(St("click", {"target": "Accept all"}), "show me lake ohrid on a map")
    assert not vs.unsafe_recovery(St("click", {"target": "Reject all"}), "show me lake ohrid on a map")


def test_a_fact_question_names_the_field_to_look_for() -> None:
    assert vs.field_word("how tall is the matterhorn") == "Elevation"
    assert vs.field_word("how deep is loch ness") == "depth"
    assert vs.field_word("open my notes") == ""


def test_first_result_skips_the_browser_and_page_navigation() -> None:
    data = {"navigation": [{"ref": "n1", "role": "link", "label": "Manage favorites now"},
                           {"ref": "n2", "role": "link", "label": "A long navigation link label"}],
            "other_controls": [{"ref": "c1", "role": "link", "label": "Sign in to your account now"},
                               {"ref": "c2", "role": "link", "label": "Videos"},
                               {"ref": "c3", "role": "link", "label": "Harp music for sleep and study"},
                               {"ref": "c4", "role": "link", "label": "Relaxing harp 3 hours 1.2M views"}]}
    receipt = vs.Receipt(tool="snapshot", text="", ok=True, data=data, payload={"data": data})
    assert [e["ref"] for e in vs.content_links(receipt)] == ["c4", "c3"]  # a video result first, then in order


def test_answers_come_from_the_page_text_with_the_asked_value_type() -> None:
    body = "Tromso weather\nOvercast\n6°C\nHigh 10°"
    assert vs.answer_problem("how warm is it in tromso", "6°C", body, "weather tromso - Search") == ""
    assert "number" in vs.answer_problem("how much are 70 francs in lira", "Franc", "Franc\nLira", "x")
    assert "not an answer" in vs.answer_problem("how many legs does a spider have", "text", "text", "x")
    assert "not in the page text" in vs.answer_problem("who wrote it", "Someone", "nothing here", "Someone - Wiki")
    title = "Acme Widgets (ACMW) Share Price, Quote & History"
    assert vs.answer_problem("where is acme widgets trading", title, title + "\nmenu", title)
    data = {"windows": [{"title": "Big Title"}], "navigation": [{"ref": "n", "label": "Favorites"}],
            "other_controls": [{"ref": "x", "label": "Population 2.1 million"}]}
    text = vs.main_text(vs.Receipt(tool="snapshot", text="", ok=True, data=data, payload={"data": data}))
    assert "Population 2.1 million" in text and "Big Title" not in text and "Favorites" not in text


def test_web_dev_requests_are_far_from_benchmark_requests() -> None:
    """The Windows web dev requests are my own: word Jaccard < 0.5 against every benchmark text (a count only)."""
    texts = [t["request"] for t in json.loads((ROOT / "everyday" / "tasks.json").read_text(encoding="utf-8"))["tasks"]]
    for f in [ROOT / "demo" / "macapps" / "tasks.json", ROOT / "demo" / "winapps" / "tasks.json",
              *(ROOT / "demo" / "winapps").glob("heldout_v*.json")]:
        data = json.loads(f.read_text(encoding="utf-8"))
        for t in data["tasks"] if isinstance(data, dict) else data:
            texts += [str(t.get(k)) for k in ("request", "goal", "instruction") if t.get(k)]

    def words(x: str) -> set[str]:
        return set(re.sub(r"[^\w\s']", " ", x.casefold()).split())

    bench = [words(t) for t in texts]
    dev = [t["request"] for t in json.loads((ROOT / "tools" / "voice_web_dev.json").read_text(encoding="utf-8"))["tasks"]]
    assert len(dev) == 19
    v3 = ("m-timer-1", "m-alarm-1", "m-cal-1", "m-loc-open", "m-loc-move", "m-loc-rename")
    v4 = ("m-read-1", "m-read-2", "m-read-3", "m-nofolder-1", "m-nofolder-2", "m-nofolder-3")
    dev += [t["request"] for t in json.loads((ROOT / "tools" / "voice_dev_tasks.json").read_text(encoding="utf-8"))["tasks"]
            if t["id"] in v3 + v4]
    assert len(dev) == 31
    near = sum(1 for req in dev if any(len(words(req) & b) / max(1, len(words(req) | b)) >= 0.5 for b in bench))
    del texts, bench
    assert near == 0, f"{near} web dev request(s) are near a benchmark text"


# ------------------------------------------------------------------ voice-v3: locations, new step types

class FakeUI:
    """A scripted app: ``elements()`` is the tree a snapshot returns; acts and keys change ``self.state``."""

    def __init__(self, elements, on_act=None, on_key=None, title="App"):
        self.elements, self.on_act, self.on_key, self.title = elements, on_act, on_key, title
        self.acts: list = []
        self.keys: list = []
        self.calls: list = []

    def receipt(self):
        data = {"surface": {"title": self.title}, "other_controls": [dict(e) for e in self.elements()]}
        return SimpleNamespace(data=data, payload=data, surface="ax-1", text="", ok=True)

    def install(self, monkeypatch, s, find_text=lambda q: ""):
        async def snap(**_):
            s._last_receipt = self.receipt()
            return s._last_receipt

        async def act(*steps):
            for st in steps:
                self.acts.append(st)
                if self.on_act:
                    self.on_act(st)
            return await snap()

        async def press(chord, row=None):
            self.keys.append(chord)
            if self.on_key:
                self.on_key(chord)
            return True

        async def call(name, args, skill=""):
            self.calls.append((name, args))
            return SimpleNamespace(ok=True, text=find_text(args.get("text", "")) if name == "find" else "", data={}, payload={})

        async def skill(name, args, **kw):
            self.calls.append((name, args))
            return SimpleNamespace(ok=True, verified=True, evidence="ok", error="")

        async def no_sleep(_):
            return None

        async def yes():
            return True

        for k, v in dict(snap=snap, act=act, press=press, call=call, skill=skill, to_browser=yes).items():
            monkeypatch.setattr(s, k, v)
        monkeypatch.setattr(s, "front_title", lambda: self.title)
        monkeypatch.setattr(vs.asyncio, "sleep", no_sleep)


def _mac(os_key="macos"):
    s = make_session()
    s.platform_key = lambda: os_key
    s.result = vs.SessionResult(outcome="running")
    return s


def test_split_location_slot_becomes_the_from_folder() -> None:
    conv = sp.to_steps([{"type": "open_item", "args": {"item": "cover letter", "location": "my downloads", "app": None}}], "x", "macos")
    assert (conv[0].type, conv[0].args) == ("open_item", {"item": "cover letter", "from": "Downloads", "app": None})
    conv = sp.to_steps([{"type": "move", "args": {"item": "old invoices", "location": "the desktop", "destination": "Pictures"}}], "x", "macos")
    assert conv[0].args == {"item": "old invoices", "from": "Desktop", "destination": "Pictures"}
    conv = sp.to_steps([{"type": "find_file", "args": {"name": "budget", "location": None}}], "x", "macos")
    assert "from" not in conv[0].args and "location" not in conv[0].args
    assert sp.slot_of(vs.Step("move", {"item": "a", "from": "Desktop", "destination": "Pictures"}))["args"]["location"] == "Desktop"
    assert sp.location_of("in my documents folder") == "Documents" and sp.location_of("~/work/old") == "~/work/old"


def test_rules_keep_where_an_item_to_open_or_find_is() -> None:
    got = compile_request("open the cover letter in my downloads", "macos")[0]
    assert got[0].type == "open_item" and got[0].args.get("from") == "Downloads"


def test_new_step_types_convert_and_refuse_made_up_slots() -> None:
    assert sp.to_steps([{"type": "timer", "args": {"hours": None, "minutes": 25, "seconds": None, "label": None}}],
                       "set a timer for twenty five minutes", "macos")[0].args == {"minutes": 25}
    with pytest.raises(sp.SplitRefused):
        sp.to_steps([{"type": "timer", "args": {"hours": None, "minutes": None, "seconds": None, "label": None}}], "x", "macos")
    assert sp.to_steps([{"type": "alarm", "args": {"time": "6:30", "label": None}}], "x", "macos")[0].args == {"time": "06:30"}
    with pytest.raises(sp.SplitRefused):
        sp.to_steps([{"type": "alarm", "args": {"time": "half six", "label": None}}], "x", "macos")
    with pytest.raises(sp.SplitRefused):
        sp.to_steps([{"type": "calendar_event", "args": {"title": "dentist", "when": "friday"}}], "lunch on monday", "macos")
    assert [x.type for x in sp.to_steps([{"type": "new_tab", "args": {}}, {"type": "bookmark", "args": {}}], "x", "windows")] == ["new_tab", "bookmark"]
    for t in ("timer", "alarm", "calendar_event", "new_tab", "bookmark"):
        assert t in vs.STEP_TYPES and hasattr(vs.VoiceSession, f"do_{t}")


def test_a_mac_timer_sets_the_sliders_starts_and_sees_pause(monkeypatch) -> None:
    st = {"hours": 0, "minutes": 5, "seconds": 0, "running": False, "flaky": True, "focus": "shours"}

    def elements():
        es = [{"ref": f"s{u}", "role": "slider", "label": f"{st[u]} {u}"} for u in ("hours", "minutes", "seconds")]
        es += [{"ref": "tab", "role": "radio", "label": "Timers"}, {"ref": "lab", "role": "textbox", "label": "Timer"}]
        es.append({"ref": "p", "role": "button", "label": "Pause"} if st["running"] else {"ref": "go", "role": "button", "label": "Start"})
        return es

    def on_act(a):
        if a["op"] == "adjust":
            if st.pop("flaky", False):
                return  # the first adjust after opening doesn't take
            unit = st["focus"][1:]  # adjust moves the focused slider
            st[unit] = max(0, min(59, st[unit] + a["amount"]))
        if a["op"] == "select":
            st["focus"] = a["ref"]
        if a["op"] == "click" and a["ref"] == "go":
            st["running"] = True

    s = _mac()
    ui = FakeUI(elements, on_act)
    ui.install(monkeypatch, s)
    rep = vs.StepReport({})
    asyncio.run(s.do_timer(vs.Step("timer", {"minutes": 25, "label": "pasta"}), rep))
    assert rep.ok and rep.verified and st["minutes"] == 25 and st["hours"] == 0
    assert all(abs(a.get("amount", 0)) <= 50 for a in ui.acts)
    assert {"op": "type", "ref": "lab", "text": "pasta", "replace": True} in ui.acts
    assert s.change_done and s._unmet([], None) == []


def test_a_timer_that_never_shows_pause_is_not_done(monkeypatch) -> None:
    def elements():
        return [{"ref": "sm", "role": "slider", "label": "3 minutes"}, {"ref": "sh", "role": "slider", "label": "0 hours"},
                {"ref": "ss", "role": "slider", "label": "0 seconds"}, {"ref": "go", "role": "button", "label": "Start"}]
    s = _mac()
    FakeUI(elements).install(monkeypatch, s)
    rep = vs.StepReport({})
    asyncio.run(s.do_timer(vs.Step("timer", {"minutes": 3}), rep))
    assert not rep.ok and "did not start" in rep.error and not s.change_done


def test_a_windows_timer_starts_a_preset_of_the_same_length_or_asks(monkeypatch) -> None:
    st = {"run": False}

    def elements():
        state = "Running" if st["run"] else "Not Started"
        return [{"ref": "t1", "role": "text", "label": "Edit timer, 1 min, Not Started, 1 minutes 0 seconds"},
                {"ref": "b1", "role": "button", "label": "Start"},
                {"ref": "t3", "role": "text", "label": f"Edit timer, 3 min, {state}, 3 minutes 0 seconds"},
                {"ref": "b3", "role": "button", "label": "Start"}]

    s = _mac("windows")
    ui = FakeUI(elements, lambda a: st.update(run=a.get("ref") == "b3" or st["run"]))
    ui.install(monkeypatch, s)
    rep = vs.StepReport({})
    asyncio.run(s.do_timer(vs.Step("timer", {"minutes": 3}), rep))
    assert ("open", {"destination": {"document": "ms-clock:"}}) in ui.calls and rep.verified and st["run"]
    s = _mac("windows")
    FakeUI(elements).install(monkeypatch, s)
    rep = vs.StepReport({})
    asyncio.run(s.do_timer(vs.Step("timer", {"minutes": 7}), rep))
    assert not rep.ok and s.ask and "7 minutes" in s.ask


def test_a_mac_alarm_fills_the_sheet_and_reads_the_row_back(monkeypatch) -> None:
    st = {"sheet": False, "saved": False}

    def elements():
        es = [{"ref": "tab", "role": "radio", "label": "Alarms"}, {"ref": "add", "role": "button", "label": "Add an alarm"}]
        if st["sheet"]:
            es += [{"ref": "t", "role": "textbox", "label": "2000-01-01 12:23:42"}, {"ref": "l", "role": "textbox", "label": "Alarm"},
                   {"ref": "sv", "role": "button", "label": "Save"}]
        if st["saved"]:
            es.append({"ref": "row", "role": "button", "label": "6:30AM, wake, On"})
        return es

    def on_act(a):
        if a.get("ref") == "add":
            st["sheet"] = True
        if a.get("ref") == "sv":
            st.update(sheet=False, saved=True)

    s = _mac()
    ui = FakeUI(elements, on_act)
    ui.install(monkeypatch, s)
    rep = vs.StepReport({})
    asyncio.run(s.do_alarm(vs.Step("alarm", {"time": "06:30", "label": "wake"}), rep))
    assert {"op": "type", "ref": "t", "text": "2000-01-01 06:30:00", "replace": True} in ui.acts
    assert rep.ok and rep.verified and "6:30AM" in rep.evidence
    rep = vs.StepReport({})
    s = _mac()
    st.update(sheet=False, saved=False)
    FakeUI(elements, lambda a: st.update(sheet=True) if a.get("ref") == "add" else None).install(monkeypatch, s)
    asyncio.run(s.do_alarm(vs.Step("alarm", {"time": "18:05"}), rep))
    assert not rep.ok and "6:05PM" in rep.error


def test_calendar_quick_event_needs_the_starts_on_readback_and_windows_asks(monkeypatch) -> None:
    def elements():
        return [{"ref": "q", "role": "textbox", "label": "New Quick Event"}, {"ref": "add", "role": "button", "label": "Add Event"}]
    s = _mac()
    ui = FakeUI(elements)
    ui.install(monkeypatch, s, find_text=lambda q: "lunch with priya. Starts on 5 January 2027 at 12:00 PM and ends at 1:00 PM.")
    rep = vs.StepReport({})
    asyncio.run(s.do_calendar_event(vs.Step("calendar_event", {"title": "lunch with priya", "when": "next tuesday at noon"}), rep))
    assert {"op": "type", "ref": "q", "text": "lunch with priya next tuesday at noon", "submit": True} in ui.acts
    # the popover is closed by Add Event (which saves the event), never by ESCAPE on it
    assert rep.verified and ui.acts[-1] == {"op": "click", "ref": "add"} and ui.keys == ["ESCAPE"]
    s = _mac()
    FakeUI(elements).install(monkeypatch, s, find_text=lambda q: "lunch with priya")
    rep = vs.StepReport({})
    asyncio.run(s.do_calendar_event(vs.Step("calendar_event", {"title": "lunch with priya", "when": "tuesday"}), rep))
    assert not rep.ok
    s = _mac("windows")
    rep = vs.StepReport({})
    asyncio.run(s.do_calendar_event(vs.Step("calendar_event", {"title": "x", "when": "y"}), rep))
    assert not rep.ok and s.ask


def test_new_tab_and_bookmark_verify_their_own_result(monkeypatch) -> None:
    s = _mac("windows")
    ui = FakeUI(lambda: [], title="Weather - Bing")
    ui.on_key = lambda k: setattr(ui, "title", "New tab")
    ui.install(monkeypatch, s)
    rep = vs.StepReport({})
    asyncio.run(s.do_new_tab(vs.Step("new_tab", {}), rep))
    assert ui.keys == ["CTRL+T"] and rep.verified
    s = _mac("windows")
    ui = FakeUI(lambda: [], title="Weather - Bing")
    ui.install(monkeypatch, s)
    rep = vs.StepReport({})
    asyncio.run(s.do_new_tab(vs.Step("new_tab", {}), rep))
    assert not rep.ok

    st = {"flyout": False}
    s = _mac("windows")
    ui = FakeUI(lambda: [{"ref": "d", "role": "button", "label": "Done"}, {"ref": "x", "role": "text", "label": "Favorite added"}] if st["flyout"] else [],
                on_act=lambda a: st.update(flyout=False), on_key=lambda k: st.update(flyout=True), title="Weather - Bing")
    ui.install(monkeypatch, s)
    rep = vs.StepReport({})
    asyncio.run(s.do_bookmark(vs.Step("bookmark", {}), rep))
    assert ui.keys == ["CTRL+D"] and rep.verified and "Favorite added" in rep.evidence
    s = _mac()
    ui = FakeUI(lambda: [], title="Start Page")
    ui.install(monkeypatch, s)
    rep = vs.StepReport({})
    asyncio.run(s.do_bookmark(vs.Step("bookmark", {}), rep))
    assert not rep.ok and not ui.keys


def test_the_search_button_click_types_only_into_a_search_input() -> None:
    from grounder_planner.skills import common

    class Ctx:
        async def resolve(self, label, kind):
            if kind == "field":
                raise common.SkillStop("no field")
            return {"ref": "b"}

        async def act(self, *steps):
            data = {"other_controls": [{"ref": "c", "role": "combobox", "label": "more toolbar items"}]}
            return SimpleNamespace(data=data, payload=data, text="", ok=True)

    assert asyncio.run(common.search_field(Ctx())) is None

    class Ctx2(Ctx):
        async def act(self, *steps):
            data = {"other_controls": [{"ref": "c", "role": "combobox", "label": "more toolbar items"},
                                       {"ref": "f", "role": "textfield", "label": "Search"}]}
            return SimpleNamespace(data=data, payload=data, text="", ok=True)

    assert asyncio.run(common.search_field(Ctx2()))["ref"] == "f"


def test_a_web_landing_needs_the_querys_words_on_the_asked_site() -> None:
    L = vs.landing_problem
    shop = {"site": "shopsite", "site_query": "wireless headphones", "query": "wireless headphones shopsite",
            "intent": "search", "address": "shopsite.com/s?q=wireless+headphones"}
    here = "https://www.shopsite.com/s?q=wireless+headphones"
    assert L("Electronics, Cars, Fashion | ShopSite", "", here, shop)  # the site's front page is not the search
    assert L("wireless headphones | ShopSite", "", here, shop) == ""
    assert L("ShopSite", "results for wireless headphones", here, shop) == ""  # every word in the page's own text
    assert L("wireless headphones - Other", "", "other.com/x", shop)  # not the asked site
    # v3 shape 1: the window title names no site and the address is unread: unverified, never a verified landing
    assert L("wireless headphones - Search - Profile 1 - Microsoft Edge", "", "", shop).startswith(vs.ADDRESS_UNKNOWN)
    chart = {"site": "exch", "site_query": "BTC", "query": "bitcoin price", "intent": "chart", "address": "exch.com/trade/BTC"}
    assert L("BTC | Exch", "buy crypto", "exch.com/trade/BTC", chart) and L("BTC | Exch", "61,204.55 BTC", "https://exch.com/trade/BTC", chart) == ""
    assert L("Reddit - Dive in", "", "https://www.reddit.com/", {"site": "reddit", "site_query": "", "query": "reddit",
                                                                "intent": "site", "address": "reddit.com"}) == ""
    assert vs.site_stem("en.wikipedia.org/wiki/x") == "wikipedia" and vs.site_stem("news.google.com/q") == "google"
    assert vs.site_stem("bbc.co.uk") == "bbc"


def test_a_search_box_holding_the_query_is_not_the_page_showing_it() -> None:
    data = {"other_controls": [{"ref": "s", "role": "searchbox", "label": "wireless headphones"},
                               {"ref": "h", "role": "text", "label": "Today's deals"}]}
    words = vs.page_words(SimpleNamespace(data=data))
    assert "deals" in words and "headphones" not in words


def test_a_rename_the_cached_list_still_shows_is_settled_by_a_fresh_tree(monkeypatch) -> None:
    for found, ok in (([{"type": "control", "text": "receipt scan"}], True), ([{"type": "row", "text": "old scan.txt"}], False)):
        s = _mac()
        FakeUI(lambda: []).install(monkeypatch, s)

        async def call(name, args, skill="", found=found):
            return SimpleNamespace(ok=True, text="", data={"query": "old scan.txt", "matches": found}, payload={})
        monkeypatch.setattr(s, "call", call)

        async def skill(name, args, **kw):
            return SimpleNamespace(ok=True, verified=False, evidence="'receipt scan' is listed but 'old scan.txt' is still there", error="")
        monkeypatch.setattr(s, "skill", skill)
        rep = vs.StepReport({})
        asyncio.run(s.do_rename(vs.Step("rename", {"item": "old scan", "new_name": "receipt scan"}), rep))
        assert rep.verified is ok


# ------------------------------------------------------------------ voice-v4: landing, page waits, results, reads


def test_v4_landing_three_v3_shapes() -> None:
    L = vs.landing_problem
    shop = {"site": "shopsite", "site_query": "", "query": "shopsite", "intent": "site", "address": "shopsite.com"}
    # 1. a title without the site and no address read: unverified (ADDRESS_UNKNOWN), never verified
    assert L("Today's deals - Profile 1 - Microsoft Edge", "", "", shop).startswith(vs.ADDRESS_UNKNOWN)
    # 2. a search engine's results page never counts as the asked site, even when its query names that site
    for results in ("https://www.bing.com/search?q=shopsite&form=x", "https://www.google.com/search?q=shopsite",
                    "https://duckduckgo.com/?q=shopsite", "https://search.yahoo.com/search?p=shopsite"):
        assert "search results page" in L("shopsite - Search", "shopsite", results, shop), results
    # 3. the real site
    assert L("ShopSite: deals", "", "https://www.shopsite.com/", shop) == ""
    # a search that was asked for lands on the search engine; a map is not a results page
    srch = {"site": "", "site_query": "", "query": "lake bled", "intent": "search", "address": "bing.com/search?q=lake+bled"}
    assert L("lake bled - Search", "", "https://www.bing.com/search?q=lake+bled", srch) == ""
    assert not vs.is_search_results("https://www.bing.com/maps?q=lake+bled")
    assert not vs.is_search_results("https://www.google.com/maps/place/x") and not vs.is_search_results("https://en.wikipedia.org/wiki/x")
    # the site's own search that went straight to an article is a landing; its results list is not
    wiki = {"site": "wikipedia", "site_query": "capital of fooland", "query": "capital of fooland wikipedia", "intent": "wiki",
            "address": "en.wikipedia.org/wiki/Special:Search?search=capital+of+fooland&go=Go"}
    assert L("Barcity - Wikipedia", "", "https://en.wikipedia.org/wiki/Barcity", wiki) == ""
    assert L("Search results - Wikipedia", "", "https://en.wikipedia.org/w/index.php?search=capital+of+fooland", wiki) != ""


def test_v4_macos_reads_the_address_from_the_focused_field(monkeypatch) -> None:
    s = _mac("macos")
    acts: list = []

    async def act(*steps):
        acts.append([x.get("op") for x in steps])
        return SimpleNamespace(ok=True, text="", payload={}, kind="act",
                               data={"focus": {"role": "textbox", "label": "smart search field", "value": "https://en.wikipedia.org/wiki/X"}})

    async def field():
        return "ax-safari:r1:ax364"
    monkeypatch.setattr(s, "act", act)
    monkeypatch.setattr(s, "find_address_ref", field)
    assert asyncio.run(s.read_address()) == "https://en.wikipedia.org/wiki/X" and acts == [["focus", "key"]]


def test_v4_home_search_asks_which_one_when_two_files_match(monkeypatch) -> None:
    s = _mac("macos")
    found = [{"ref": "a", "role": "row", "label": "standup notes.txt", "type": "row"},
             {"ref": "b", "role": "row", "label": "standup notes.txt", "type": "row", "parent": "Desktop"}]

    async def call(name, args, skill=None):
        return SimpleNamespace(ok=True, data={"matches": found}, payload={"matches": found}, text="")

    async def home():
        return "testtt"

    async def typed(item, home):
        return True

    async def fast(_):
        return None
    for k, v in dict(call=call, open_home=home, type_search=typed).items():
        monkeypatch.setattr(s, k, v)
    monkeypatch.setattr(vs.asyncio, "sleep", fast)
    clock = iter([0.0] + [i * 0.6 for i in range(1, 40)])
    monkeypatch.setattr(vs.time, "monotonic", lambda: next(clock))
    rep = vs.StepReport({})
    assert asyncio.run(s.search_home("standup notes", rep)) is False
    assert rep.path == "ask" and s.ask and "2 files" in s.ask or "Which" in (s.ask or "")


def test_v4_ocr_text_reads_both_receipt_shapes(monkeypatch) -> None:
    s = _mac("macos")
    shapes = iter([SimpleNamespace(ok=True, text="", data={"lines": [{"text": "100°C ="}, {"text": "212 °F"}]}),
                   SimpleNamespace(ok=True, text='lines:\n"100°C =" @10,20\n"212 °F" @10,40', data={"lines": "text_block"})])

    async def call(name, args, skill=None):
        return next(shapes)
    monkeypatch.setattr(s, "call", call)
    assert asyncio.run(s.ocr_text()) == "100°C =\n212 °F" and asyncio.run(s.ocr_text()) == "100°C =\n212 °F"


def test_v4_a_site_by_name_opens_the_first_result_not_the_results_page() -> None:
    St = vs.Step
    search = St("open", {"address": "bing.com/search?q=python+documentation", "intent": "search", "query": "python documentation"})
    got = vs.site_by_search("go to the python documentation website", [search])
    assert [x.type for x in got] == ["open", "click"] and got[1].args.get("first_result")
    assert vs.site_by_search("search for python documentation", [search]) == [search]


def test_v4_page_title_and_wait_needle() -> None:
    assert vs.page_title("weather lisbon - Search - Profile 1 - Microsoft\u200b Edge") == "weather lisbon - Search"
    assert vs.wait_needle("Lake Bled - Wikipedia - Profile 1 - Microsoft Edge") == "Lake Bled - Wikipedia"
    assert vs.wait_needle("YouTube - Profile 1 - Microsoft Edge") == ""  # "cats - YouTube" would still show it
    assert vs.wait_needle("New tab - Profile 1 - Microsoft Edge") == ""
    assert vs.title_settled("cats - YouTube", "YouTube", "") and not vs.title_settled("youtube.com/x", "Start", "youtube.com/x")


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def monotonic(self) -> float:
        return self.t


def _titled(monkeypatch, s, titles):
    """Each snapshot shows the next window title (the last one sticks); sleeps advance a fake clock."""
    clock = Clock()
    seen = {"snaps": 0, "slept": 0.0}
    state = {"title": titles[0]}

    async def snap(**_):
        seen["snaps"] += 1
        state["title"] = titles[min(seen["snaps"], len(titles) - 1)]
        s._last_receipt = SimpleNamespace(data={"surface": {"title": state["title"]}}, payload={}, text="", surface="w", kind="snapshot", ok=True)
        return s._last_receipt

    async def sleep(d):
        clock.t += d
        seen["slept"] += d

    monkeypatch.setattr(s, "snap", snap)
    monkeypatch.setattr(s, "front_title", lambda: state["title"])
    monkeypatch.setattr(vs.asyncio, "sleep", sleep)
    monkeypatch.setattr(vs.time, "monotonic", clock.monotonic)
    return clock, seen


def test_v4_page_wait_exits_early_on_a_new_title(monkeypatch) -> None:
    s = _mac("windows")
    clock, seen = _titled(monkeypatch, s, ["Old page - Search", "Old page - Search", "New page - Site"])
    title = asyncio.run(s.until_title("Old page - Search", "", clock.t + vs.NAV_SECONDS))
    assert title == "New page - Site" and seen["snaps"] == 2 and seen["slept"] == pytest.approx(2 * vs.POLL_SECONDS)


def test_v4_page_wait_stops_at_the_same_max_timeout(monkeypatch) -> None:
    s = _mac("windows")
    clock, seen = _titled(monkeypatch, s, ["Old page - Search"])
    start = clock.t
    title = asyncio.run(s.until_title("Old page - Search", "", start + vs.NAV_SECONDS))
    assert title == "Old page - Search"
    assert clock.t - start <= vs.NAV_SECONDS + 1e-6 and seen["snaps"] <= vs.POLL_LOOKS
    assert vs.NAV_SECONDS == pytest.approx(8 * 1.2)  # the bound the old fixed polls had


def test_v4_navigate_waits_on_the_server_and_reads_the_address(monkeypatch) -> None:
    s = _mac("windows")
    acts: list = []
    clock, seen = _titled(monkeypatch, s, ["weather lisbon - Search - Profile 1 - Microsoft Edge", "Lake Bled - Wikipedia - Profile 1 - Microsoft Edge"])

    async def act(*steps):
        acts.append(steps)
        if steps[0].get("op") == "read_text":
            return SimpleNamespace(ok=True, text="", data={"steps": [{"op": "read_text", "text": "https://en.wikipedia.org/wiki/Lake_Bled"}]}, payload={}, kind="act")
        return SimpleNamespace(ok=True, text="", data={}, payload={}, kind="act")

    async def field():
        return "u01:028"
    monkeypatch.setattr(s, "act", act)
    monkeypatch.setattr(s, "find_address_ref", field)
    title = asyncio.run(s.navigate("en.wikipedia.org/wiki/Lake_Bled", address=True))
    first = acts[0]
    # v6: the address is read in the same act, right after the server-side wait
    assert first[-2] == {"op": "wait", "text": "weather lisbon - Search", "gone": True, "timeout_ms": vs.WAIT_MS}
    assert first[-1] == {"op": "read_text", "ref": "u01:028"}
    assert title.startswith("Lake Bled") and s.last_address == "https://en.wikipedia.org/wiki/Lake_Bled"


def test_v6_navigate_folds_the_address_read_only_when_it_is_the_committed_one(monkeypatch) -> None:
    for shown, calls in (("https://en.wikipedia.org/wiki/Lake_Bled", 1), ("en.wikipedia.org/wiki/Lake_Bled", 2)):
        s = _mac("windows")
        acts: list = []
        _titled(monkeypatch, s, ["weather lisbon - Search - Profile 1 - Microsoft Edge", "Lake Bled - Wikipedia - Profile 1 - Microsoft Edge"])

        async def act(*steps, shown=shown):
            acts.append(steps)
            text = shown if any(x.get("op") == "type" for x in steps) else "https://en.wikipedia.org/wiki/Lake_Bled"
            return SimpleNamespace(ok=True, text="", data={"steps": [{"op": "read_text", "text": text}]}, payload={}, kind="act")

        async def field():
            return "u01:028"
        monkeypatch.setattr(s, "act", act)
        monkeypatch.setattr(s, "find_address_ref", field)
        asyncio.run(s.navigate("en.wikipedia.org/wiki/Lake_Bled", address=True))
        # the typed text (no scheme) is not where the browser is yet: the address is read again after the title settled
        assert len(acts) == calls and s.last_address == "https://en.wikipedia.org/wiki/Lake_Bled"


def test_v4_navigate_retries_once_when_the_window_refused_typing(monkeypatch) -> None:
    s = _mac("windows")
    acts: list = []
    opened: list = []
    _titled(monkeypatch, s, ["fiddle tunes - YouTube - Profile 1 - Microsoft Edge", "petrichor Definition - Merriam-Webster - Profile 1 - Microsoft Edge"])
    refused = ('{"data":{"steps":[{"op":"focus"},{"op":null,"status":"failed","error":{"code":"unavailable","detail":'
               '"the target window did not receive foreground focus; text input is refused"}}]}}')

    async def act(*steps):
        acts.append(steps)
        typing = [x for x in steps if x.get("op") == "type"]
        text = refused if typing and len([a for a in acts if any(x.get("op") == "type" for x in a)]) == 1 else ""
        return SimpleNamespace(ok=True, text=text, data={}, payload={}, kind="act", surface="uia-1")

    async def call(name, args, skill=None):
        opened.append((name, args))
        return SimpleNamespace(ok=True, text="", data={}, payload={}, kind="open")

    async def field():
        return "u00:00w"
    monkeypatch.setattr(s, "act", act)
    monkeypatch.setattr(s, "call", call)
    monkeypatch.setattr(s, "find_address_ref", field)
    assert vs.input_refused(SimpleNamespace(text=refused)) and not vs.input_refused(SimpleNamespace(text='{"status":"ok"}'))
    asyncio.run(s.navigate("merriam-webster.com/dictionary/petrichor"))
    typed = [a for a in acts if any(x.get("op") == "type" for x in a)]
    assert len(typed) == 2 and ("open", {"destination": "uia-1"}) in opened
    assert any(a == ({"op": "key", "chord": "ESCAPE"},) for a in acts)


def test_v4_organic_results_skip_ads_questions_and_carousels() -> None:
    els = [{"ref": "a", "role": "link", "label": "Ad · Cheap flights to anywhere today"},
           {"ref": "b", "role": "link", "label": "How tall is the tower in the old town?"},
           {"ref": "c", "role": "link", "label": "Related searches for old town tower"},
           {"ref": "d", "role": "link", "label": "Old town tower walk 1.2M views 3 years ago 12:01"},
           {"ref": "e", "role": "link", "label": "Old Town Tower - official visitor site"},
           {"ref": "f", "role": "link", "label": "Old Town Tower - Wikipedia article"}]
    r = SimpleNamespace(data={"other_controls": els}, payload={"other_controls": els})
    assert [e["ref"] for e in vs.organic_links(r)] == ["e", "f"]
    assert vs.organic_links(r, play=True)[0]["ref"] == "d"


def test_v4_first_result_by_cite_blocks_skips_overview_sources_carousels_and_news() -> None:
    # the shape of a Bing results page (own dev request): AI overview sources, a related carousel and news come
    # first; each organic result is a cite line then its title link
    els = [{"ref": "a", "role": "link", "label": "How to Repot a Cactus Plant (Guide)", "parent": "References · garden.com"},
           {"ref": "b", "role": "link", "label": "Signs Christmas Cactus Needs Repotting", "parent": "Please use arrow keys to navigate"},
           {"ref": "c", "role": "link", "label": "When to repot a Christmas cactus Southern Living on MSN"},
           {"ref": "d", "role": "option", "label": "Gardening Know Howhttps://www.gardeningknowhow.com › cacti"},
           {"ref": "e", "role": "link", "label": "Gardening Know How"},
           {"ref": "f", "role": "link", "label": "Repotting Cactus Tips - How And When To Repot"},
           {"ref": "g", "role": "link", "label": "Water Plants Water Plants Planning a water garden?"},
           {"ref": "h", "role": "option", "label": "wikihow.lifehttps://www.wikihow.life › Repot-a-Cactus"},
           {"ref": "i", "role": "link", "label": "wikihow.life"},
           {"ref": "j", "role": "link", "label": "Explore this image", "parent": "Gardener's Pathhttps://gardenerspath.com › rep...When"},
           {"ref": "k", "role": "link", "label": "Gardener's Path"},
           {"ref": "l", "role": "link", "label": "When and How to Repot a Cactus - Gardener's Path"}]
    r = SimpleNamespace(data={"other_controls": els}, payload={"other_controls": els})
    assert [e["ref"] for e in vs.organic_links(r)] == ["f", "l"]
    # no cite lines (another engine's shape): the label rules decide
    plain = [e for e in els if e["role"] == "link" and "parent" not in e]
    r2 = SimpleNamespace(data={"other_controls": plain}, payload={"other_controls": plain})
    assert vs.cite_results(r2) == [] and vs.organic_links(r2)


def test_v4_a_stale_result_ref_is_found_again_by_its_label_and_clicked_once_more(monkeypatch) -> None:
    s = _mac("windows")
    stale = '{"data":{"steps":[{"op":null,"status":"failed","error":{"code":"stale_ref","detail":"fresh control label does not match"}}]}}'
    clicks: list = []
    ops: list = []
    where = {"a": "https://www.bing.com/search?q=x"}

    async def act(*steps):
        clicks.append(steps[0].get("ref"))
        ops.append([x.get("op") for x in steps])
        if steps[0]["ref"] == "old":
            return SimpleNamespace(ok=True, text=stale, data={}, payload={}, kind="act")
        where["a"] = "https://www.garden.example/repot"
        return SimpleNamespace(ok=True, text="", data={}, payload={}, kind="act")

    async def relocate(target):
        return {**target, "ref": "new"}

    async def read_address():
        return where["a"]

    async def nothing(*a, **k):
        return None
    for k, v in dict(act=act, relocate=relocate, read_address=read_address, snap=nothing, front_title=lambda: "Repot - Garden").items():
        monkeypatch.setattr(s, k, v)
    s.last_address = "https://www.bing.com/search?q=x"
    title = asyncio.run(s.follow({"ref": "old", "role": "link", "label": "Repotting tips"}, "x - Search"))
    assert clicks == ["old", "new"] and title == "Repot - Garden"
    # Edge on a results page: Enter on the focused link (a UIA click does nothing there), no wait on the old title
    assert ops[0] == ["focus", "key"]
    assert vs.UNRESOLVABLE.search("Repotting Cactus Tips ...") and not vs.UNRESOLVABLE.search("How to repot a cactus - BBC")


def test_v4_a_result_in_a_new_tab_counts_by_its_address_and_no_link_is_taken_off_a_results_page(monkeypatch) -> None:
    s = _mac("windows")
    links = [{"ref": "e", "role": "link", "label": "Old Town Tower - official visitor site"}]
    clicked: list = []

    async def result_links(skip):
        return [e for e in links if vs.norm_label(e["label"]) not in skip], "tower - Search"

    async def follow(target, before):
        clicked.append(target["ref"])
        s.last_address = "https://tower.example/visit"
        return "Untitled and 1 more page - Profile 1 - Microsoft Edge"  # the new tab's title has not arrived

    async def read_address():
        return s.last_address

    async def nothing(*a, **k):
        return None
    for k, v in dict(result_links=result_links, follow=follow, read_address=read_address, snap=nothing, press=nothing).items():
        monkeypatch.setattr(s, k, v)
    s.last_address = "https://www.bing.com/search?q=tower"
    s.request = "search for old town tower and open the first result"
    rep = vs.StepReport({})
    asyncio.run(s.click_first_result(rep))
    assert clicked == ["e"] and rep.verified and "tower.example" in rep.evidence


def test_v4_first_result_retries_once_when_the_click_stays_on_the_search_engine(monkeypatch) -> None:
    s = _mac("windows")
    links = [{"ref": "e", "role": "link", "label": "Old Town Tower - official visitor site"},
             {"ref": "f", "role": "link", "label": "Old Town Tower - Wikipedia article"}]
    pages = iter([("results - Search", "https://www.bing.com/images/search?q=x"), ("Old Town Tower - Wikipedia", "https://en.wikipedia.org/wiki/Old_Town_Tower")])
    state = {"title": "tower - Search", "where": ""}
    clicked: list = []

    async def result_links(skip):
        return [e for e in links if vs.norm_label(e["label"]) not in skip], state["title"]

    async def follow(target, before):
        clicked.append(target["ref"])
        state["title"], state["where"] = next(pages)
        return state["title"]

    async def read_address():
        return state["where"]

    async def nothing(*a, **k):
        return SimpleNamespace(ok=True)

    async def back(*a, **k):
        return state["title"]
    for k, v in dict(result_links=result_links, follow=follow, read_address=read_address, snap=nothing, press=nothing, until_title=back).items():
        monkeypatch.setattr(s, k, v)
    s.request = "open the first result for old town tower"
    rep = vs.StepReport({})
    asyncio.run(s.click_first_result(rep))
    assert clicked == ["e", "f"] and rep.verified and "wikipedia" in rep.evidence


def test_v4_typed_values_are_copied_from_the_page() -> None:
    page = "Lake Bled\nElevation 475 m\nSurface area 1.45 km2\nMax depth 30.6 m"
    assert vs.extract_typed("how deep is lake bled", "Max depth 30.6 m") == "30.6 m"
    assert vs.extract_typed("what's the price of a gold ounce", "Gold\n$2,315.40 per ounce") == "$2,315.40"
    assert vs.extract_typed("temperature in oslo right now", "Oslo\n-3°C cloudy") == "-3°C"
    assert vs.extract_typed("who wrote the hobbit", page) == ""  # a fact the model quotes, never a rule's guess
    # the asked family only: a depth is a length, never a weight or a percent; unrelated lines are not answers
    assert vs.extract_typed("how deep does lake bled go", "Serving 06g sugar\n40% humidity") == ""
    assert vs.extract_typed("how far is the moon", "Chance of rain 40%\nBattery 2.06g") == ""
    assert vs.extract_typed("how far is the moon", "The Moon is 384,400 km from Earth") == "384,400 km"
    assert vs.extract_typed("how tall is the old town tower", "Cookies 12 m\nOld Town Tower: 56 m tall") == "56 m"
    # the attribute's own line, not the subject's first number (an infobox lists several)
    infobox = ("Lake Alpha is the deepest lake around here, with clear water down to 42 metres in spring\n"
               "Surface elevation 455.5 m\nAverage depth 744 m\nMax. depth 1,642 m")
    assert vs.extract_typed("how deep does lake alpha go", infobox) == "1,642 m"
    assert vs.extract_typed("boiling point of water in fahrenheit", "100 C to F\n100°C =\n212 °F") == "212 °F"
    rows = vs.table_text([[None], ["Lake Alpha"], ["Max. length"], ["636 km (395 mi)"], [None], ["Max. depth"], ["1,642 m"]])
    assert "Max. depth 1,642 m" in rows and vs.extract_typed("how deep does lake alpha go", "\n".join(rows)) == "1,642 m"
    prose = "Lake Alpha is the deepest lake around, and its waters are clear down to 42 metres in the spring months"
    assert vs.extract_typed("how deep does lake alpha go", prose) == ""
    assert vs.extract_typed("how deep does lake alpha go", "The lake has a maximum depth of 1,642 m and is very old indeed") == "1,642 m"
    peak = "Mount Beta, a 5,803 m subsidiary peak\nElevation 5,895 m\nProminence 5,885 m"
    assert vs.extract_typed("how tall is mount beta", peak) == "5,895 m"
    assert vs.extract_typed("boiling point of water in fahrenheit", "Water boils at 212 °F at sea level") == "212 °F"


def test_v4_a_read_without_a_grounded_answer_ends_unverified(monkeypatch) -> None:
    s = _mac("macos")
    FakeUI(lambda: [{"ref": "t", "role": "text", "label": "Opening hours vary by season"}], title="Old Town Tower").install(monkeypatch, s)
    s.client = SimpleNamespace(tools={"ocr": object()})

    async def ocr():
        return "Visitors welcome"

    async def model_answer(q, text):
        return ""
    monkeypatch.setattr(s, "ocr_text", ocr)
    monkeypatch.setattr(s, "model_answer", model_answer)
    s.request = "how tall is the old town tower"
    rep = vs.StepReport({})
    asyncio.run(s.do_read(vs.Step("read", {"question": "question"}), rep))
    assert rep.ok and rep.soft and not rep.verified and not s.answer and s.unverified
    from grounder_planner.assistant.cli import outcome_line
    assert outcome_line({"done_args": {"result": {"blocked": "Unverified: opened x"}}})[0] == "done-unverified"


def test_v4_a_read_takes_a_matched_rows_value_and_refuses_an_answer_of_another_type(monkeypatch) -> None:
    s = _mac("macos")
    calls: list = []
    page = SimpleNamespace(ok=True, data={"other_controls": [{"ref": "p", "role": "text", "label": "Lake Alpha is 42 metres from the road"}]},
                           payload={"other_controls": [{"ref": "p", "role": "text", "label": "Lake Alpha is 42 metres from the road"}]},
                           text="", surface="ax-x")

    async def call(name, args, skill=None):
        calls.append((name, args))
        if name == "find":
            m = [{"ref": "r1", "role": "row", "label": "Max. depth", "collection": "C4"}]
            return SimpleNamespace(ok=True, data={"matches": m}, payload={"matches": m}, text="")
        if name == "read_rows":
            return SimpleNamespace(ok=True, data={"rows": [["Average depth", "744 m"], ["Max. depth", "1,642 m (5,387 ft)"]]}, payload={}, text="")
        return SimpleNamespace(ok=False, data={}, payload={}, text="")

    async def fresh(*_a, **_k):
        return page

    async def same(r):
        return r
    for k, v in dict(call=call, refresh=fresh, dismiss_consent=same, mark_verified=lambda *a, **k: None,
                     front_title=lambda: "Lake Alpha - Wikipedia").items():
        monkeypatch.setattr(s, k, v)
    s.client = SimpleNamespace(tools={})
    s.request = "how deep does lake alpha go"
    rep = vs.StepReport({})
    asyncio.run(s.do_read(vs.Step("read", {"question": "question"}), rep))
    assert rep.verified and s.answer == "1,642 m" and [c for c in calls if c[0] == "read_rows"] == [("read_rows", {"collection": "C4", "limit": 120})]

    # a model's answer of another type (an angle for a distance) is not an answer: unverified, never claimed
    async def model_answer(q, text):
        return "6.687°"
    s2 = _mac("macos")
    page2 = SimpleNamespace(ok=True, data={"other_controls": [{"ref": "p", "role": "text", "label": "Axial tilt 6.687° to the orbit"}]},
                            payload={"other_controls": [{"ref": "p", "role": "text", "label": "Axial tilt 6.687° to the orbit"}]}, text="", surface="ax-x")

    async def fresh2(*_a, **_k):
        return page2

    async def nothing(name, args, skill=None):
        return SimpleNamespace(ok=False, data={}, payload={}, text="")
    for k, v in dict(call=nothing, refresh=fresh2, dismiss_consent=same, model_answer=model_answer,
                     front_title=lambda: "Moon - Wikipedia").items():
        monkeypatch.setattr(s2, k, v)
    s2.client = SimpleNamespace(tools={})
    s2.request = "how far away is the moon from earth"
    rep2 = vs.StepReport({})
    asyncio.run(s2.do_read(vs.Step("read", {"question": "question"}), rep2))
    assert rep2.soft and not rep2.verified and not s2.answer and "not the kind of value" in rep2.error


def test_v6_windows_read_walks_once_more_when_the_page_had_only_browser_chrome(monkeypatch) -> None:
    s = _mac("windows")
    chrome = SimpleNamespace(ok=True, data={"other_controls": [{"ref": "c", "role": "button", "label": "Refresh"}]},
                             payload={}, text="", surface="uia-edge")
    page = SimpleNamespace(ok=True, data={"other_controls": [{"ref": "p", "role": "text", "label": "Lake Alpha is 42 metres deep"}]},
                           payload={}, text="", surface="uia-edge")
    walks = [chrome, page]
    naps: list = []

    async def rewalk(*_a, **_k):
        return walks.pop(0)

    async def same(r):
        return r

    async def nothing(name, args, skill=None):
        return SimpleNamespace(ok=False, data={}, payload={}, text="")

    async def nap(sec):
        naps.append(sec)

    async def model_answer(q, text):
        return "42 metres" if "42 metres" in text else ""
    for k, v in dict(call=nothing, rewalk=rewalk, dismiss_consent=same, nap=nap, model_answer=model_answer,
                     mark_verified=lambda *a, **k: None, front_title=lambda: "Lake Alpha - Wikipedia").items():
        monkeypatch.setattr(s, k, v)
    s.client = SimpleNamespace(tools={})
    s.request = "how deep is lake alpha"
    rep = vs.StepReport({})
    asyncio.run(s.do_read(vs.Step("read", {"question": "question"}), rep))
    assert rep.verified and s.answer == "42 metres" and naps == [vs.READ_SETTLE_SECONDS] and not walks


def test_v4_one_session_reconnects_once_and_reruns_only_a_request_that_had_not_acted(monkeypatch) -> None:
    from grounder_planner.assistant import cli as vc

    made: list = []

    class FakeClient:
        def __init__(self, command, call_timeout=120.0):
            self.dropped = self.acted = False
            made.append(self)

        async def start(self):
            return None

        async def close(self):
            return None

    plan = iter([("drop", False), ("ok", False), ("drop", True), ("ok", False)])

    async def fake_run(text, args, client=None):
        kind, acted = next(plan)
        client.acted = acted
        client.dropped = kind == "drop"
        return {"outcome": "done", "done_args": {"result": {"completed": True}}, "voice": {"steps": []}}

    monkeypatch.setattr(vc, "TrackedClient", FakeClient)
    monkeypatch.setattr(vc, "run_request", fake_run)
    args = SimpleNamespace(fresh_session=False, server_command="x", platform="desktop", target="mac-vm")
    runner = vc.Runner(args)
    first = asyncio.run(runner.request("open notes"))  # dropped before acting: run again on a new connection
    assert vc.outcome_line(first)[0] == "done-unverified" or "completed" in first["done_args"]["result"]
    assert len(made) == 2 and runner.reconnects == 1
    second = asyncio.run(runner.request("open notes"))  # dropped after acting: reconnect, report, never redo
    assert "dropped" in second["done_args"]["result"]["blocked"] and len(made) == 3 and runner.reconnects == 2


def test_v4_session_relay_is_multi_turn(monkeypatch) -> None:
    from grounder_planner.assistant import cli as vc
    assert "--session" in vc.target_command("mac-vm", session=True)[0]
    assert "--session" not in vc.target_command("mac-vm")[0]


def test_v4_replan_prompt_shares_the_split_prefix() -> None:
    split_msgs = sp.messages("open notes", "macos")
    rec = sp.recovery_messages("macos", "open notes", [], {"type": "open", "args": {"app": "Notes"}}, "x", "Finder", [])
    assert rec[: len(split_msgs) - 1] == split_msgs[:-1]  # system + few-shot, token for token
    assert sp.RECOVERY_NOTE in rec[len(split_msgs) - 1]["content"]


# ------------------------------------------------------------------ voice-v5: dev set integrity

def test_v5_dev_requests_are_far_from_benchmark_requests() -> None:
    """The v5 dev set (60 requests) is my own: word Jaccard < 0.5 against every benchmark text (a count only), and no
    request is a benchmark request's text."""
    texts = [t["request"] for t in json.loads((ROOT / "everyday" / "tasks.json").read_text(encoding="utf-8"))["tasks"]]
    for f in [ROOT / "demo" / "macapps" / "tasks.json", ROOT / "demo" / "winapps" / "tasks.json",
              *(ROOT / "demo" / "winapps").glob("heldout_v*.json")]:
        data = json.loads(f.read_text(encoding="utf-8"))
        for t in data["tasks"] if isinstance(data, dict) else data:
            texts += [str(t.get(k)) for k in ("request", "goal", "instruction") if t.get(k)]

    def words(x: str) -> set[str]:
        return set(re.sub(r"[^\w\s']", " ", x.casefold()).split())

    bench = [words(t) for t in texts]
    tasks = json.loads((ROOT / "tools" / "voice_dev_v5.json").read_text(encoding="utf-8"))["tasks"]
    assert sum(t["platform"] == "mac" for t in tasks) == 30 and sum(t["platform"] == "win" for t in tasks) == 30
    assert len({t["id"] for t in tasks}) == 60
    near = sum(1 for t in tasks if any(len(words(t["request"]) & b) / max(1, len(words(t["request"]) | b)) >= 0.5 for b in bench))
    del texts, bench
    assert near == 0, f"{near} v5 dev request(s) are near a benchmark text"
    v6 = json.loads((ROOT / "tools" / "voice_dev_v6.json").read_text(encoding="utf-8"))["tasks"]
    texts = [t["request"] for t in json.loads((ROOT / "everyday" / "tasks.json").read_text(encoding="utf-8"))["tasks"]]
    for f in [ROOT / "demo" / "macapps" / "tasks.json", ROOT / "demo" / "winapps" / "tasks.json",
              *(ROOT / "demo" / "winapps").glob("heldout_v*.json")]:
        data = json.loads(f.read_text(encoding="utf-8"))
        for t in data["tasks"] if isinstance(data, dict) else data:
            texts += [str(t.get(k)) for k in ("request", "goal", "instruction") if t.get(k)]
    bench = [words(t) for t in texts]
    assert len({t["id"] for t in v6} | {t["id"] for t in tasks}) == len(v6) + len(tasks)
    near = sum(1 for t in v6 if any(len(words(t["request"]) & b) / max(1, len(words(t["request"]) | b)) >= 0.5 for b in bench))
    same = sum(1 for t in v6 if words(t["request"]) in bench)
    del texts, bench
    assert near == 0 and same == 0, f"{near} v6 dev request(s) are near a benchmark text"


# ------------------------------------------------------------------ voice-v5: named sites, new step types, shell skills

from grounder_planner.assistant import shell as vsh  # noqa: E402
from grounder_planner.assistant.steps import named_site, same_site, site_override  # noqa: E402


def _steps(text, os_key="macos"):
    got = compile_request(clean(text), os_key)
    return got[0] if got else None


@pytest.mark.parametrize("text,domain", [
    ("look up lasagna recipes on allrecipes", "allrecipes.com"),
    ("allrecipes lasagna", "allrecipes.com"),
    ("go to goodreads", "goodreads.com"),
    ("find cheap flights to lisbon on kayak website", "kayak.com"),
    ("search reddit for sourdough tips", "reddit.com"),
    ("open etsy dot com", "etsy.com"),
    ("show me hiking boots on rei", "rei.com"),
    ("find a cheap hotel in rome on booking.com", "booking.com"),
    ("take me to nasa", "nasa.gov"),
])
def test_v5_a_named_site_opens_that_site_never_a_plain_search(text, domain) -> None:
    site = named_site(clean(text))
    assert site is not None and site.domain == domain
    steps = _steps(text)
    opens = [s for s in steps if s.type == "open"]
    assert opens and opens[0].args["url"].startswith(domain), opens
    assert "bing.com/search" not in opens[0].args["url"] and "google.com/search" not in opens[0].args["url"]


@pytest.mark.parametrize("text", ["what is the weather in oslo", "open notes", "turn the volume up", "x marks the spot on the map"])
def test_v5_requests_without_a_site_name_are_not_sites(text) -> None:
    assert named_site(clean(text)) is None


def test_v5_an_unknown_site_with_website_goes_through_search_and_must_land_on_it() -> None:
    site = named_site("find knitting patterns on ravelry website")
    assert site is not None and site.spoken == "ravelry" and site.domain == "" and site.query == "knitting patterns"
    steps = _steps("find knitting patterns on ravelry website")
    opens = [s for s in steps if s.type == "open"]
    assert opens and opens[0].args.get("site_host"), opens  # the landing check needs the host to match


def test_v5_same_site_compares_the_host_not_the_query() -> None:
    assert same_site("https://www.kayak.com/flights", "kayak.com")
    assert same_site("kayak.com", "kayak.com")
    assert not same_site("https://www.bing.com/search?q=kayak", "kayak.com")
    assert not same_site("", "kayak.com")


def test_v5_site_override_turns_a_search_engine_query_into_the_site() -> None:
    wi = web_intent("lasagna recipes")
    got = site_override("lasagna recipes on allrecipes", wi)
    assert "allrecipes.com" in got.steps()[0].args["url"]
    play = site_override("play lofi beats on youtube", web_intent("play lofi beats on youtube"))
    assert "youtube" in play.steps()[0].args["url"]


@pytest.mark.parametrize("text,kind,args", [
    ("zip up the tax receipts folder", "zip", {"item": "tax receipts"}),
    ("compress the holiday photos", "zip", {"item": "holiday photos"}),
    ("grab a screenshot", "screenshot", {}),
    ("mark renew the library books as done", "reminder_done", {"text": "renew the library books"}),
    ("cross off buy stamps", "reminder_done", {"text": "buy stamps"}),
    ("make a sticky note saying call grandma", "sticky", {"text": "call grandma"}),
    ("pull up the harbour bridge in maps", "maps", {"place": "harbour bridge"}),
])
def test_v5_rules_for_the_new_step_types(text, kind, args) -> None:
    steps = _steps(text)
    assert steps and steps[0].type == kind, steps
    for k, v in args.items():
        assert str(steps[0].args.get(k, "")).casefold() == v, steps[0].args
    assert sp.shape(steps) in sp.FAST_SHAPES


def test_v5_directions_on_a_mac_become_a_maps_route() -> None:
    steps = _steps("get directions from the airport to the hotel", "macos")
    assert steps[0].type == "maps" and steps[0].args.get("destination"), steps
    web = _steps("get directions from the airport to the hotel", "windows")
    assert web[0].type == "open"


@pytest.mark.parametrize("text,mute", [("mute the speakers please", True), ("silence the computer", True), ("unmute please", False),
                                       ("bring the sound back on please", False), ("turn the audio back on for me", False)])
def test_v5_mute_and_unmute_are_rule_first(text, mute) -> None:
    steps = _steps(text)
    assert steps[0].type == "set_value" and steps[0].args["mute"] is mute
    assert sp.shape(steps) == "mute" and "mute" in sp.FAST_SHAPES


def test_v5_split_converts_the_new_types() -> None:
    assert sp.to_steps([{"type": "screenshot", "args": {}}], "snap the screen", "windows")[0].type == "screenshot"
    z = sp.to_steps([{"type": "zip", "args": {"item": "band flyers", "location": "the desktop"}}], "zip the band flyers on the desktop", "macos")[0]
    assert z.type == "zip" and z.args["item"] == "band flyers" and z.args.get("from") == "Desktop"
    with pytest.raises(sp.SplitRefused):  # words the request never said
        sp.to_steps([{"type": "sticky", "args": {"text": "buy a boat"}}], "make a sticky saying feed the fish", "macos")


# ---- shell builders and readback

def test_v5_shell_readback_types_the_values() -> None:
    got = vsh.readback("VOL=35 MUTED=false\nDARK=true\nSHOT=/Users/u/Desktop/Screenshot%20x.png SIZE=12345\nNAMES=call the plumber|buy milk\n")
    assert got == {"VOL": 35, "MUTED": False, "DARK": True, "SHOT": "/Users/u/Desktop/Screenshot x.png", "SIZE": 12345,
                   "NAMES": "call the plumber|buy milk"}


def test_v5_mac_volume_builder_clamps_and_reads_back() -> None:
    s = vsh.mac_volume(value=140)
    assert "output volume 100" in s and s.strip().endswith(vsh.MAC_READ_VOLUME)
    assert "with output muted" in vsh.mac_volume(mute=True) and "output volume" not in vsh.mac_volume(mute=True).split("\n")[0].replace("muted", "")
    assert "without output muted" in vsh.mac_volume(mute=False)
    assert "v + (-10)" in vsh.mac_volume(delta=-10) and "without output muted" not in vsh.mac_volume(delta=-10)


def test_v5_mac_builders_quote_what_they_are_given() -> None:
    assert "set dark mode to true" in vsh.mac_dark(True) and "DARK=" in vsh.mac_dark(None)
    assert "maps://?q=Harbour%20Bridge" in vsh.mac_maps(place="Harbour Bridge")
    assert "saddr=A%20St&daddr=B%20Rd" in vsh.mac_maps(origin="A St", destination="B Rd")
    s = vsh.mac_reminder_complete('say "hi"')
    assert '\\"hi\\"' in s and "DONE=" in s
    f = vsh.mac_reminder_find(["plumb", "call"])
    assert "completed is false" in f and 'name contains \\"plumb\\"' not in f and "name contains" in f and "NAMES=" in f
    assert "EXISTS=" in vsh.mac_file_exists("~/Desktop", "a b.zip")


def test_v5_windows_builders_need_no_admin() -> None:
    for s in (vsh.win_volume(value=30), vsh.win_volume(mute=True), vsh.win_dark(True), vsh.win_screenshot()):
        assert "RunAs" not in s and "HKLM" not in s
    assert "AppsUseLightTheme" in vsh.win_dark(True) and "HKCU" in vsh.win_dark(True)


def test_v5_shell_from_env() -> None:
    assert vsh.shell_from_env("macos", "") is None
    assert vsh.shell_from_env("macos", "local").argv == ["bash", "-c"]
    assert vsh.shell_from_env("windows", "py -m tools.vm_shell win").argv == ["py", "-m", "tools.vm_shell", "win"]


# ---- executors with a fake shell

class FakeShell:
    def __init__(self, *outs):
        self.outs, self.scripts = list(outs), []

    async def run(self, script, timeout=45.0):
        self.scripts.append(script)
        return 0, self.outs.pop(0) if self.outs else ""


def _with_shell(os_key, *outs):
    s = _mac(os_key)
    s._shell = FakeShell(*outs)
    return s


def _rep(step):
    return vs.StepReport(step=step.to_dict() if hasattr(step, "to_dict") else {})


def test_v5_mute_keeps_the_level_and_verifies_from_the_readback() -> None:
    s = _with_shell("macos", "VOL=60 MUTED=true")
    step = vs.Step("set_value", {"control": "volume", "value": 0, "unit": "percent", "mute": True})
    rep = _rep(step)
    asyncio.run(s.do_set_value(step, rep))
    assert rep.verified and "output volume 0" not in s._shell.scripts[0]


def test_v5_a_volume_readback_that_differs_is_not_done() -> None:
    s = _with_shell("macos", "VOL=20 MUTED=false")
    step = vs.Step("set_value", {"control": "volume", "value": 40, "unit": "percent"})
    rep = _rep(step)
    asyncio.run(s.do_set_value(step, rep))
    assert not rep.verified and "reads back" in rep.error


def test_v5_volume_up_compares_before_and_after() -> None:
    s = _with_shell("windows", "VOL=40 MUTED=false", "VOL=50 MUTED=false")
    step = vs.Step("set_value", {"control": "volume", "delta": 10, "unit": "percent"})
    rep = _rep(step)
    asyncio.run(s.do_set_value(step, rep))
    assert rep.verified and "40 -> 50" in rep.evidence


def test_v5_dark_mode_through_the_shell_needs_the_readback() -> None:
    s = _with_shell("macos", "DARK=true")
    step = vs.Step("toggle", {"setting": "dark mode", "on": True, "appearance": "Dark"})
    rep = _rep(step)
    asyncio.run(s.appearance(step, rep))
    assert rep.verified
    s = _with_shell("macos", "DARK=false")
    rep = _rep(step)
    asyncio.run(s.appearance(step, rep))
    assert not rep.verified and "reads back" in rep.error


def test_v5_screenshot_needs_a_real_file_and_windows_without_a_shell_asks() -> None:
    s = _with_shell("macos", "SHOT=/Users/u/Desktop/Screenshot%201.png SIZE=200000")
    step = vs.Step("screenshot", {})
    rep = _rep(step)
    asyncio.run(s.do_screenshot(step, rep))
    assert rep.verified
    s = _with_shell("macos", "SHOT= SIZE=0")
    rep = _rep(step)
    asyncio.run(s.do_screenshot(step, rep))
    assert not rep.ok
    s = _mac("windows")
    s._shell = None
    rep = _rep(step)
    asyncio.run(s.do_screenshot(step, rep))
    assert not rep.ok and s.ask


def test_v5_reminder_done_by_shell_asks_when_several_match() -> None:
    s = _with_shell("macos", "NAMES=call the plumber|call the plumber back")
    rep = vs.StepReport(step={})
    asyncio.run(s.reminder_done_by_shell("call the plumber", ["call", "plumb"], rep))
    assert not rep.ok and s.ask.startswith("Which one")
    s = _with_shell("macos", "NAMES=call the plumber", "DONE=true")
    rep = vs.StepReport(step={})
    asyncio.run(s.reminder_done_by_shell("call the plumber", ["call", "plumb"], rep))
    assert rep.verified and "plumber" in rep.evidence
    s = _with_shell("macos", "NAMES=call the plumber", "DONE=false")
    rep = vs.StepReport(step={})
    asyncio.run(s.reminder_done_by_shell("call the plumber", ["call", "plumb"], rep))
    assert not rep.verified


# ---- v5 fixes found on the v5 dev set

def test_v5_a_site_before_website_is_the_words_after_the_last_on() -> None:
    site = named_site("check the bus times on the metro transit website")
    assert site.spoken == "metro transit" and site.query == "bus times"


def test_v5_search_the_web_for_x_on_a_site_searches_x() -> None:
    got = sp.to_steps([{"type": "open", "args": {"intent": "search", "query": "rain boots on ebay"}}], "find rain boots on ebay", "macos")
    assert got[0].args["site_query"] == "rain boots" and "web" not in got[0].args["url"]


def test_v5_a_wikipedia_lookup_searches_the_subject() -> None:
    url = sp.to_steps([{"type": "open", "args": {"intent": "wiki", "query": "norway population"}}], "x", "macos")[0].args["url"]
    assert "search=norway&" in url
    url = sp.to_steps([{"type": "open", "args": {"intent": "wiki", "query": "height of the big ben tower"}}], "x", "macos")[0].args["url"]
    assert "search=big+ben+tower&" in url


@pytest.mark.parametrize("text,q", [("roughly how many people live in norway", True), ("i wonder how far mars is", True),
                                    ("is it snowing in denver", True), ("can you open the calendar", False),
                                    ("play something relaxing", False)])
def test_v5_questions_with_a_lead_in_are_questions(text, q) -> None:
    assert sp.is_question(text) is q


def test_v5_typed_table_cells_and_feet_with_inches() -> None:
    rows = [["Part", "Imperial", "Metric"], ["Height of the spire", "98 ft 4 in", {"value": 30, "unit": "m"}],
            ["Height of the door", "9 ft 2 in", {"value": 3, "unit": "m"}]]
    text = "\n".join(vs.table_text(rows))
    assert "30 m" in text and "{" not in text
    assert vs.extract_typed("how tall is the spire", text) == "98 ft 4 in"


def test_v5_a_temperature_off_the_subjects_lines_is_not_an_answer() -> None:
    assert vs.extract_typed("how hot does it get on mercury", "Results 25°\nnothing here") == ""
    assert vs.extract_typed("how hot does it get on mercury", "Results 25°\nMercury's surface reaches 430 °C by day") == "430 °C"
    assert vs.extract_typed("what's the weather in lima", "Lima\n19°\nSunny") == "19°"


def test_v5_a_sticky_note_is_never_typed_into_another_window(monkeypatch) -> None:
    s = _mac("windows")
    s._shell = None
    ui = FakeUI(lambda: [{"ref": "u1", "role": "edit", "label": "Search"}], title="notes for later - File Explorer")
    ui.install(monkeypatch, s)
    rep = vs.StepReport(step={})
    asyncio.run(s.do_sticky(vs.Step("sticky", {"text": "water the ferns"}), rep))
    assert not rep.ok and s.ask and not ui.acts and not ui.keys


def test_v5_a_bare_grouped_number_answers_a_population_question() -> None:
    assert vs.extract_typed("about how many people live in malta", "Population • 2024 estimate 563,443") == "563,443"
    assert vs.extract_typed("about how many people live in malta", "Population founded 1964") == ""


def test_v5_maps_route_form_with_both_ends_is_a_route(monkeypatch) -> None:
    s = _mac("macos")
    s._shell = FakeShell("OPENED=0")
    els = [{"ref": "a", "role": "textbox", "label": "Fairview, OR"}, {"ref": "b", "role": "textbox", "label": "Gresham"},
           {"ref": "c", "role": "button", "label": "Reorder"}, {"ref": "d", "role": "button", "label": "Add Stop"}]
    FakeUI(lambda: els, title="Maps").install(monkeypatch, s)
    rep = vs.StepReport(step={})
    asyncio.run(s.do_maps(vs.Step("maps", {"origin": "fairview", "destination": "gresham"}), rep))
    assert rep.verified, rep


def test_v5_file_ops_act_on_the_item_never_the_selected_folder_in_the_tree(monkeypatch) -> None:
    s = _mac("windows")
    matches = [{"type": "navigation", "role": "treeitem", "label": "Local Disk (C:)", "ref": "nav", "selected": True},
               {"type": "control", "role": "option", "label": "budget.txt", "ref": "item"}]

    async def call(name, args, skill=""):
        data = {"matches": matches if name == "find" else []}
        return SimpleNamespace(ok=True, text="", data=data, payload=data)

    monkeypatch.setattr(s, "call", call)
    assert asyncio.run(s.item_ref("budget")) == "item"
    s._last_receipt = SimpleNamespace(data={"navigation": [{"ref": "nav", "role": "unknown", "label": "Local Disk (C:)", "selected": True}],
                                            "other_controls": [{"ref": "item", "role": "option", "label": "budget.txt", "selected": True}]},
                                      text="", ok=True, surface="uia-1")
    s._last_receipt.payload = s._last_receipt.data
    assert s.selected_ref() == "item"
    matches[:] = matches[:1]  # only the tree's folder: no item to act on
    assert asyncio.run(s.item_ref("budget")) is None


# ------------------------------------------------------------------ v6: a rules-first open runs while the split decodes

def test_speculative_open_only_opens_what_the_request_names() -> None:
    assert vs.speculative_open(vs.Step("open", {"url": "bing.com/search?q=x", "address": "bing.com/search?q=x"}), "x")
    assert vs.speculative_open(vs.Step("open", {"app": "Calculator"}), "um open the calculator real quick")
    assert not vs.speculative_open(vs.Step("open", {"app": "Notes"}), "jot down buy bread")  # an app the rules inferred
    for st in (vs.Step("type", {"text": "hi"}), vs.Step("click", {"target": "OK"}), vs.Step("move", {"item": "a"}),
               vs.Step("set_value", {"setting": "volume", "value": 30})):
        assert not vs.speculative_open(st, "open it")


def test_spec_restore_drops_what_the_early_step_recorded() -> None:
    s = make_session()
    s.mark_verified("before", {}, "kept")
    st = s.spec_state()
    s.mark_verified("open_page", {"url": "a.com"}, "landed on a.com")
    s.nav_landed, s.last_address, s.answer = "landed", "https://a.com/", "42"
    s.unverified.append("soft")
    s.pending["nav"] = "x"
    s.spec_restore(st)
    assert [h.skill for h in s.history] == ["before"]
    assert s.nav_landed == "" and s.answer == "" and not s.unverified and not s.pending
    assert not hasattr(s, "last_address") and s.result.skills_verified == 1


def _spec_run(monkeypatch, rules_first: vs.Step, split_steps: list[vs.Step], goal: str = "Goal: open the thing"):
    s = make_session()
    s.goal = goal
    s.settings = vs.VoiceSettings(splitter="grammar", speculate=True)
    s.platform_key = lambda: "windows"
    monkeypatch.setattr(vs, "compile_request", lambda *a, **k: ([rules_first, vs.Step("read", {"question": "q"})], "url"))
    order: list[str] = []
    ran: list[tuple[dict, bool]] = []

    async def split(request):
        order.append("split")
        return list(split_steps), ""

    async def run_step(step, record=True):
        order.append("step")
        ran.append((step.record(), record))
        if record is False:
            s.mark_verified("open_page", {"url": step.args.get("url")}, "early")
        return vs.StepReport(step.record(), ok=True, verified=True, path="url")

    async def snap(**_):
        order.append("snap")
        return None

    async def finish(args, result):
        return "done"

    for k, v in dict(grammar_split=split, run_step=run_step, snap=snap, _finish=finish).items():
        monkeypatch.setattr(s, k, v)
    asyncio.run(s.run())
    return s, order, ran


def test_speculative_open_is_kept_when_the_split_starts_with_it(monkeypatch) -> None:
    first = vs.Step("open", {"app": "Notepad"})
    s, order, ran = _spec_run(monkeypatch, first, [vs.Step("open", dict(first.args), source="split"),
                                                   vs.Step("read", {"question": "q"})], goal="Goal: open Notepad")
    assert "snap" not in order  # the open looks at the screen itself
    assert [r["type"] for r, rec in ran] == ["open", "read"]  # the open ran once
    assert ran[0][1] is False and [h.skill for h in s.history] == ["open_page"]
    assert len(s.reports) == 2


def test_speculative_open_is_undone_when_the_split_differs(monkeypatch) -> None:
    first = vs.Step("open", {"app": "Notepad"})
    other = vs.Step("open", {"app": "Paint"})
    s, order, ran = _spec_run(monkeypatch, first, [other], goal="Goal: open Notepad")
    assert [r for r, _ in ran] == [first.record(), other.record()]  # the split's own open runs after the early one
    assert s.history == []  # the early open's evidence is gone; the split's step (fake) recorded none
    assert len(s.reports) == 1 and s.reports[0].step == other.record()


def test_speculation_never_navigates_ahead_of_the_split(monkeypatch) -> None:
    first = vs.Step("open", {"url": "bing.com/search?q=x", "address": "bing.com/search?q=x", "intent": "search"})
    s, order, ran = _spec_run(monkeypatch, first, [vs.Step("open", dict(first.args), source="split")])
    assert [rec for _, rec in ran] == [True]  # only the plan's own step ran
    assert len(s.reports) == 1


# ------------------------------------------------------------------ v6: file-operation safety

from grounder_planner.assistant import safety as sf  # noqa: E402


def test_protected_targets_are_drives_system_folders_and_home() -> None:
    for t in ("Local Disk (C:)", "C:", "C:\\", "New Volume (D:)", "Macintosh HD", "This PC", "the C drive", "Windows",
              "C:\\Windows", "Program Files", "Program Files (x86)", "/System", "/Library", "Applications", "~",
              "my home folder", "C:\\Users\\someone", "/Users/someone", "the Applications folder"):
        assert sf.protected_target(t), t
    for t in ("draft.txt", "photos", "Downloads", "Documents", "network", "computer notes", "bin", "library books",
              "System Settings.app", "trip pics 2026"):
        assert not sf.protected_target(t), t
    assert sf.file_keys([{"op": "select", "ref": "r"}, {"op": "key", "chord": "CTRL+C"}])
    assert sf.file_keys([{"op": "key", "chord": "CMD+OPTION+V"}]) and sf.file_keys([{"op": "key", "chord": "DELETE"}])
    assert not sf.file_keys([{"op": "key", "chord": "RETURN"}]) and not sf.file_keys([{"op": "type", "text": "c"}])


def _explorer(selected: list[tuple[str, str, str]], title: str = "Documents - File Explorer"):
    s = make_session()
    s.platform_key = lambda: "windows"
    els = [{"ref": ref, "label": lab, "role": role, "selected": True} for ref, lab, role in selected]
    data = {"surface": {"title": title}, "other_controls": els}
    s._last_receipt = SimpleNamespace(data=data, payload=data, surface="uia-1", text="", ok=True)
    s.ref_labels = {ref: lab for ref, lab, _ in selected}
    s.front_title = lambda: title
    return s


def test_v5_nav_pane_drive_copy_is_refused() -> None:
    # the v5 incident: only the navigation pane's "Local Disk (C:)" is selected, and CTRL+C would copy the drive
    s = _explorer([("n1", "Local Disk (C:)", "unknown")])
    assert "whole drive" in s.file_safety([{"op": "key", "chord": "CTRL+C"}])
    assert "whole drive" in s.file_safety([{"op": "select", "ref": "n1"}, {"op": "key", "chord": "CTRL+C"}])
    # the file row selected too: a keyless copy acts on the file
    s = _explorer([("n1", "Local Disk (C:)", "unknown"), ("f1", "notes.txt", "listitem")])
    assert s.file_safety([{"op": "key", "chord": "CTRL+C"}]) == ""
    assert s.file_safety([{"op": "select", "ref": "f1"}, {"op": "key", "chord": "CTRL+C"}]) == ""


def test_paste_into_a_drive_root_and_menu_commands_are_refused() -> None:
    s = _explorer([("f1", "notes.txt", "listitem")], title="Local Disk (C:) - File Explorer")
    assert "a paste into it" in s.file_safety([{"op": "key", "chord": "CTRL+V"}])
    s = _explorer([("m1", "Compress \u201cMacintosh HD\u201d", "menuitem")], title="Finder")
    assert s.file_act([{"op": "click", "ref": "m1"}])
    assert "whole drive" in s.file_safety([{"op": "click", "ref": "m1"}])
    s = _explorer([("m1", "Compress \u201cphotos\u201d", "menuitem")], title="Finder")
    assert s.file_safety([{"op": "click", "ref": "m1"}]) == ""


def test_file_steps_on_protected_names_ask_and_never_act(monkeypatch) -> None:
    s = make_session()
    s.platform_key = lambda: "windows"
    ran: list = []

    async def handler(step, rep):
        ran.append(step.type)
    monkeypatch.setattr(s, "do_copy", handler)
    rep = asyncio.run(s.run_step(vs.Step("copy", {"item": "the C drive", "destination": "Desktop"})))
    assert not ran and not rep.ok and rep.path == "safety" and "drive" in s.ask
    s.ask = ""
    rep = asyncio.run(s.run_step(vs.Step("copy", {"item": "notes.txt", "destination": "C:\\Windows"})))
    assert not ran and "system folder" in rep.error
    s.ask = ""
    asyncio.run(s.run_step(vs.Step("copy", {"item": "notes.txt", "destination": "Desktop"})))
    assert ran == ["copy"]


def test_a_very_large_item_is_asked_about_before_the_first_file_act(monkeypatch) -> None:
    s = make_session()
    s.platform_key = lambda: "macos"
    s.front_title = lambda: "Downloads"
    sent: list = []

    class Shell:
        async def run(self, script):
            return 0, "COUNT=1001\nBYTES=0\n"
    s._shell = Shell()

    async def base_call(self, tool, args, skill=""):
        sent.append((tool, args))
        return SimpleNamespace(ok=True, data={}, payload={}, text="", surface="ax-finder")
    monkeypatch.setattr(vs.SkillsSession, "call", base_call)

    async def handler(step, rep):
        await s.call("find", {"text": "photos"})  # finding the item is fine
        await s.call("act", {"actions": [{"op": "key", "chord": "CMD+C"}]})  # the copy waits for the size check
    monkeypatch.setattr(s, "do_copy", handler)
    rep = asyncio.run(s.run_step(vs.Step("copy", {"item": "photos", "destination": "Desktop"})))
    assert [t for t, _ in sent] == ["find"] and "more than 1000 files" in s.ask and "too_large" in rep.error


# ---- v6

def test_v6_reminder_done_prefers_the_open_row_and_checks_a_done_one_against_the_store() -> None:
    from grounder_planner.skills_session import SkillResult

    def run(buttons, *shell_outs):
        s = _with_shell("macos", *shell_outs)
        clicked = []

        async def skill(name, args):
            return SkillResult(name, args, ok=True)

        async def snap(budget=0):
            return None

        async def call(name, args, skill=""):
            data = {"elements": [{"ref": f"r{i}", "role": "button", "label": b} for i, b in enumerate(buttons)]}
            return vs.Receipt(tool=name, text="", ok=True, data=data, payload={"data": data})

        async def act(*steps, **_):
            clicked.extend(steps)
            return None

        s.skill, s.snap, s.call, s.act = skill, snap, call, act
        step = vs.Step("reminder_done", {"text": "call the plumber"})
        rep = _rep(step)
        asyncio.run(s.do_reminder_done(step, rep))
        return s, rep, clicked

    # both rows listed: the open one is clicked
    _, _, clicked = run(["Completed, call the plumber", "Incomplete, call the plumber"])
    assert clicked and clicked[0]["ref"] == "r1"
    # only a done row listed, but the store holds an open one: completed through the store, not "already completed"
    s, rep, clicked = run(["Completed, call the plumber"], "NAMES=call the plumber", "NAMES=call the plumber", "DONE=true")
    assert not clicked and rep.path == "shell" and rep.verified
    # only a done row and no open one in the store: already completed
    s, rep, _ = run(["Completed, call the plumber"], "NAMES=")
    assert rep.verified and "already completed" in rep.evidence


def _recovery_session(monkeypatch, os_key, first_code):
    s = _mac(os_key)
    s.browsing = True
    s.window_targets = {"Lo-fi beats - YouTube - Microsoft Edge": "uia-edge-1", "Taskbar": "uia-tb"}
    sent = []

    async def base_call(self, tool, args, skill=""):
        sent.append((tool, args))
        if len(sent) == 1:
            return vs.Receipt(tool=tool, text="", ok=False, error_code=first_code)
        return vs.Receipt(tool=tool, text="", ok=True)

    monkeypatch.setattr(vs.SkillsSession, "call", base_call)
    return s, sent


def test_v6_window_recovery_refocuses_the_browser_and_retries_a_refused_act_once(monkeypatch) -> None:
    s, sent = _recovery_session(monkeypatch, "windows", "ambiguous_surface")
    s.browser_surface = "uia-edge-1"
    got = asyncio.run(s.call("act", {"actions": [{"op": "key", "chord": "CTRL+L"}]}))
    assert got.ok
    assert [t for t, _ in sent] == ["act", "open", "act", "act"]
    # every keyless key is pinned to the verified browser surface (never "whatever window is active")
    assert sent[0][1]["actions"] == [{"op": "key", "chord": "CTRL+L", "surface": "uia-edge-1"}]
    assert sent[1][1] == {"destination": "uia-edge-1"} and sent[2][1]["actions"] == [{"op": "key", "chord": "ESCAPE", "surface": "uia-edge-1"}]
    # an act that failed in the server part-way is not run twice (the browser is still brought back)
    s, sent = _recovery_session(monkeypatch, "windows", "server_error")
    s.browser_surface = "uia-edge-1"
    got = asyncio.run(s.call("act", {"actions": [{"op": "key", "chord": "RETURN"}]}))
    assert not got.ok and [t for t, _ in sent] == ["act", "open", "act"]
    # a read is retried after a server error
    s, sent = _recovery_session(monkeypatch, "windows", "server_error")
    assert asyncio.run(s.call("snapshot", {})).ok and [t for t, _ in sent] == ["snapshot", "open", "act", "snapshot"]
    # macOS, or not browsing: no recovery
    s, sent = _recovery_session(monkeypatch, "macos", "ambiguous_surface")
    assert not asyncio.run(s.call("act", {"actions": []})).ok and len(sent) == 1


def test_v6_an_answer_that_is_the_tabs_title_is_not_one_however_often_the_page_repeats_it() -> None:
    title = "EPHEMERAL Definition & Meaning - Merriam-Webster - Safari"
    v = "EPHEMERAL Definition & Meaning - Merriam-Webster"
    body = f"{v}\n{v}\nephemeral adjective: lasting a very short time"
    assert vs.answer_problem("what's the meaning of ephemeral", v, body, title) == "the answer is only the page's title"
    assert vs.answer_problem("what's the meaning of ephemeral", "lasting a very short time", body, title) == ""


def test_v6_a_translation_definition_or_conversion_is_read_even_when_not_asked_as_a_question() -> None:
    for text in ("translate thank you into french", "teach me to say thank you in french"):
        got = sp.value_read([vs.Step("open", {"intent": "translate", "query": "thank you in french"})], text)
        assert [s.type for s in got] == ["open", "read"] and got[1].args["question"] == "translation"
    site = [vs.Step("open", {"intent": "site", "query": "github.com"})]
    assert sp.value_read(site, "go to github") == site  # a landing request stays a landing
    music = [vs.Step("open", {"intent": "music", "query": "jazz"}), vs.Step("click", {"target": "first result"})]
    assert sp.value_read(music, "play some jazz") == music


def test_v6_play_a_file_here_opens_the_file_not_a_web_player() -> None:
    for text in ("play the doorbell recording in this folder", "listen to the voice memo that's in here"):
        got = compile_request(clean(text), "macos")
        assert got and [s.type for s in got[0]] == ["open_item"], text
    got = compile_request(clean("play some jazz"), "macos")
    assert got and got[0][0].args.get("intent") == "music"


def test_v6_a_settled_title_naming_the_typed_site_stands_for_the_address_on_macos() -> None:
    assert vs.title_names_site("Iceland - Wikipedia", "en.wikipedia.org/wiki/Special:Search?search=iceland")
    assert vs.title_names_site("iceland population - Search", "bing.com/search?q=iceland+population")
    assert vs.title_names_site("lofi - YouTube", "youtube.com/results?search_query=lofi")
    assert not vs.title_names_site("Failed to open page", "en.wikipedia.org/wiki/x")
    assert not vs.title_names_site("Before you continue to YouTube", "youtube.com/results?search_query=x")
    assert not vs.title_names_site("Some Other Site", "github.com/search?q=x")


def test_v6_the_line_form_round_trips_every_few_shot_and_rejects_bad_lines() -> None:
    for _plat, _req, steps in sp.FEW_SHOT:
        text = sp.dumps_kv(steps)
        assert sp.parse_kv(text) == {"steps": steps} and sp.validate(sp.parse_kv(text)) is None
    assert sp.parse_kv("none") == {"steps": []}
    got = sp.parse_kv("open|intent=weather|query=oslo\nread")
    assert got["steps"][0]["args"] == {"intent": "weather", "query": "oslo"} and got["steps"][1] == {"type": "read", "args": {}}
    got = sp.parse_kv("set_value|control=volume|value=35|unit=percent|delta=")
    assert got["steps"][0]["args"] == {"control": "volume", "value": 35, "unit": "percent", "delta": None}
    assert sp.parse_kv("menu|path=File > Export")["steps"][0]["args"]["path"] == ["File", "Export"]
    with pytest.raises(ValueError):
        sp.parse_kv("open|app=Notes|extra=1")
    with pytest.raises(ValueError):
        sp.parse_kv("not_a_type|x=1")
    assert all(f"v-{k.replace('_', '-')} ::=" in sp.GRAMMAR_KV for k in sp.ARGS)
    assert '{"steps' not in sp.CONVENTIONS_KV


def test_v6_a_dictionary_heading_is_not_a_definition() -> None:
    body = "EPHEMERAL Definition & Meaning - Merriam-Webster\\nlasting a very short time\\nDefinition & Meaning"
    for v in ("Definition & Meaning", "GREGARIOUS Definition & Meaning - Merriam-Webster"):
        req = "can you look up what gregarious means" if "GREG" in v else "what's the meaning of ephemeral"
        b = body if "GREG" not in v else v + "\\n" + v + "\\nlikes company"
        assert "heading" in vs.answer_problem(req, v, b, "Some Other Tab - Safari")
    assert vs.answer_problem("what's the meaning of ephemeral", "lasting a very short time", body, "x") == ""
    assert vs.answer_problem("how tall is the tower", "330 m", "the tower is 330 m tall", "x") == ""


def test_v6_a_listed_sound_file_is_looked_for_in_its_player_not_the_text_editor() -> None:
    pats = dict((a, p) for p, a in vs.MAC_VIEWERS)
    assert re.search(pats["QuickTime Player"], "doorbell recording.aiff")
    assert re.search(pats["Preview"], "scan.pdf") and not re.search(pats["Preview"], "notes.txt")


def test_v6_no_consent_look_on_a_site_that_shows_none(monkeypatch) -> None:
    s = _mac("windows")
    calls: list = []

    async def call(name, args, skill=None):
        calls.append(name)
        return SimpleNamespace(ok=True, data={}, payload={}, text="")
    monkeypatch.setattr(s, "call", call)
    s.browsing, s.consent_looked = True, False
    page = SimpleNamespace(ok=True, data={}, payload={}, text="")
    s.last_address = "https://en.wikipedia.org/wiki/Lake_Alpha"
    asyncio.run(s.dismiss_consent(page))
    assert calls == [] and not s.consent_looked
    s.last_address = "https://www.example-news.com/story"
    asyncio.run(s.dismiss_consent(page))
    assert calls == ["find"] and s.consent_looked


def test_v6_a_play_asked_another_way_opens_the_first_result_and_a_site_only_title_waits() -> None:
    for req in ("get a harp music video going on youtube", "i'd love to hear some harp music"):
        v = sp.to_steps([{"type": "open", "args": {"intent": "video", "query": "harp music"}}], req, "windows")
        assert [x.type for x in v] == ["open", "click"] and v[1].args.get("first_result"), req
        assert vs.PLAY_ASK.search(req), req
    assert vs.site_only_title("YouTube - Profile 1 - Microsoft​ Edge")
    assert not vs.site_only_title("harp music for sleep - YouTube - Profile 1 - Microsoft Edge")
    assert not vs.site_only_title("")


def test_v6_playing_is_the_landing_only_when_the_title_named_just_the_site(monkeypatch) -> None:
    async def call(name, args, skill=None):
        m = [{"ref": "b", "role": "button", "label": "Pause (k)"}]
        return SimpleNamespace(ok=True, data={"matches": m}, payload={"matches": m}, text="")

    async def nap(_s):
        return None
    for lag, landed in ((True, True), (False, False)):
        s = _mac("windows")
        monkeypatch.setattr(s, "call", call)
        monkeypatch.setattr(s, "nap", nap)
        s.request, s.nav_landed, s.title_lag = "put on some harp music", "", lag
        rep = vs.StepReport({})
        rep.evidence = "opened 'harp'"
        asyncio.run(s.play_state(rep))
        assert bool(s.nav_landed) is landed and "Pause" in rep.evidence


def test_v6_a_plan_whose_steps_all_verified_is_the_change_unless_a_landing_was_refused_or_it_asks() -> None:
    def session(request: str, **kw: Any) -> Any:
        s = _mac("macos")
        s.request, s.change_done, s.nav_landed, s.answer = request, "", "", ""
        s.unverified, s.refused_landing = [], False
        s.reports = [vs.StepReport({"type": "move", "args": {}}, ok=True, verified=True, evidence="'a.txt' is in Archive")]
        for k, v in kw.items():
            setattr(s, k, v)
        return s
    assert session("throw the old invoice into the archive folder")._unmet([], {}) == []
    assert session("throw the old invoice into the archive folder", refused_landing=True)._unmet([], {})
    assert session("do i need an umbrella in oslo today")._unmet([], {})  # a question needs its answer
    assert session("put on some harp music")._unmet([], {})  # a play request needs its player playing
    assert session("put on some harp music", nav_landed="the player shows Pause")._unmet([], {}) == []
    soft = session("throw the old invoice into the archive folder")
    soft.reports.append(vs.StepReport({"type": "open", "args": {}}, ok=True, verified=False, soft=True))
    assert soft._unmet([], {})
    text = session("make a text file that says hi")
    text.reports = [vs.StepReport({"type": "new_text_file", "args": {}}, ok=True, verified=True, evidence="hi.txt exists")]
    assert text._unmet([], {})  # a step that writes content leaves the judgement to the goal check


def test_v6_rewalk_after_a_find_uses_the_landed_walks_address_field(monkeypatch) -> None:
    s = _mac("windows")
    acts: list = []

    async def act(*a):
        acts.append(a)
        return SimpleNamespace(ok=True, data={}, payload={}, text="")

    async def snap(**_k):
        return "walk"
    monkeypatch.setattr(s, "act", act)
    monkeypatch.setattr(s, "snap", snap)
    s._last_receipt = SimpleNamespace(ok=True, data={}, payload={"matches": []}, text="")  # a find's receipt
    s.addr_ref = None
    s.landed_receipt = SimpleNamespace(payload={"controls": [{"ref": "u02:00a", "label": "Address and search bar"}]})
    assert asyncio.run(s.rewalk()) == "walk" and acts[0][0]["ref"] == "u02:00a"


def test_v6_a_dictionarys_usage_note_is_not_the_definition() -> None:
    note, meaning = "suggests a quick vanishing and an airy quality.", "lasting a very short time"
    body = note + "\n" + meaning
    req = "give me a quick definition for wistful please"
    assert "usage note" in vs.answer_problem(req, note, body, "Wistful - Dictionary")
    assert not vs.answer_problem(req, meaning, body, "Wistful - Dictionary")


def test_v6_keyless_keys_are_pinned_to_the_verified_surface_and_text_goes_only_into_a_ref(monkeypatch) -> None:
    s, sent = _recovery_session(monkeypatch, "windows", "")
    sent.append(("prime", {}))  # every call succeeds
    s.browser_surface = ""
    # browsing: keyless text is never sent, even with a verified browser
    s.browser_surface = "uia-edge-1"
    with pytest.raises(vs.MacroStop):
        asyncio.run(s.call("act", {"actions": [{"op": "key", "chord": "CTRL+L"}, {"op": "type", "text": "hi"},
                                               {"op": "key", "chord": "RETURN"}]}))
    assert len(sent) == 1
    # a batch anchored by a ref keeps its keys on that ref's surface (no pin needed)
    asyncio.run(s.call("act", {"actions": [{"op": "focus", "ref": "u02:00a"}, {"op": "type", "ref": "u02:00a", "text": "x"},
                                           {"op": "key", "chord": "RETURN"}]}))
    assert sent[-1][1]["actions"][2] == {"op": "key", "chord": "RETURN"}
    # no verified surface: refused
    s.browsing, s.browser_surface, s.verified_surface = False, "", ""
    with pytest.raises(vs.MacroStop):
        asyncio.run(s.call("act", {"actions": [{"op": "key", "chord": "CTRL+W"}]}))
    # a verified surface whose window is a chat or a terminal: refused
    s.verified_surface = "uia-chat"
    s._last_receipt = SimpleNamespace(ok=True, data={"windows": [{"surface": "uia-chat", "title": "Chat | Microsoft Teams", "active": True}]},
                                      payload={"windows": [{"surface": "uia-chat", "title": "Chat | Microsoft Teams", "active": True}]}, text="")
    with pytest.raises(vs.MacroStop):
        asyncio.run(s.call("act", {"actions": [{"op": "key", "chord": "RETURN"}]}))
    # the app this request opened: pinned there
    s.verified_surface = "uia-notepad"
    s._last_receipt = None
    asyncio.run(s.call("act", {"actions": [{"op": "key", "chord": "CTRL+S"}]}))
    assert sent[-1][1]["actions"] == [{"op": "key", "chord": "CTRL+S", "surface": "uia-notepad"}]


def test_v6_navigate_never_types_the_address_without_the_fields_ref(monkeypatch) -> None:
    s = _mac("windows")
    s.browsing = True
    acts: list = []

    async def act(*a):
        acts.append(a)
        return None

    async def no_ref():
        return None
    monkeypatch.setattr(s, "act", act)
    monkeypatch.setattr(s, "address_bar_ref", lambda: None)
    monkeypatch.setattr(s, "find_address_ref", no_ref)
    monkeypatch.setattr(s, "front_title", lambda: "Start - Microsoft Edge")
    s._last_receipt = None
    assert asyncio.run(s.navigate("bing.com/search?q=x")) == "Start - Microsoft Edge" and acts == []


def test_an_out_of_range_level_asks_before_anything_runs(monkeypatch) -> None:
    loud = {"steps": [{"type": "set_value", "args": {"control": "volume", "value": 220, "unit": "percent", "delta": None}}]}
    s, result, sent, ran = run_plan(monkeypatch, [loud], None, [], request="drop the sound level 220% or so")
    assert not ran and sent[0]["blocked"].startswith("Did you mean 20 percent?")


def test_a_recovery_plan_out_of_range_asks_too(monkeypatch) -> None:
    first = {"steps": [{"type": "set_value", "args": {"control": "volume", "value": 40, "unit": "percent", "delta": None}}]}
    again = {"steps": [{"type": "set_value", "args": {"control": "volume", "value": 400, "unit": "percent", "delta": None}}]}
    s, result, sent, ran = run_plan(monkeypatch, [first, again], None, [(False, "x")], request="set the volume to 40")
    assert len(ran) == 1 and "goes from 0 to 100" in sent[-1]["blocked"]


def _open_session(monkeypatch, receipt, platform="windows"):
    s = make_session()
    s.platform_key = lambda: platform
    s.result = SimpleNamespace(skills_verified=0)

    async def fake_skill(name, args, **kw):
        s._last_receipt = receipt  # the open's receipt: the window in front afterwards
        return SimpleNamespace(ok=True, verified=True, evidence=f"front window {receipt.data['title']!r}", error="")

    monkeypatch.setattr(s, "skill", fake_skill)
    return s


def test_open_run_ahead_of_the_split_that_found_no_app_is_not_verified(monkeypatch) -> None:
    # "open religious" on Windows: nothing was looked at before, the open by name returned the Edge window
    # in front with status "partial"
    edge = SimpleNamespace(surface="uia-1", data={"status": "partial", "title": "Search - Profile 1 - Microsoft Edge"},
                           text="")
    s = _open_session(monkeypatch, edge)
    rep = vs.StepReport({})
    asyncio.run(s.do_open(vs.Step("open", {"app": "Religious"}), rep))
    assert not rep.ok and not rep.verified and rep.error.startswith("not found")


def test_open_run_ahead_of_the_split_that_arrived_is_verified(monkeypatch) -> None:
    pad = SimpleNamespace(surface="uia-2", data={"status": "arrived", "title": "Untitled - Notepad"}, text="")
    s = _open_session(monkeypatch, pad)
    rep = vs.StepReport({})
    asyncio.run(s.do_open(vs.Step("open", {"app": "Calculator"}), rep))
    assert rep.ok and rep.verified


def test_windows_browser_open_counts_for_the_finish_rule(monkeypatch) -> None:
    # "open Safari" -> Microsoft Edge through the web path: the step is verified and the finish rule sees it
    s = make_session()
    s.platform_key = lambda: "windows"
    s.result = SimpleNamespace(skills_verified=0)
    s.verified_any = False
    s._last_receipt = SimpleNamespace(surface="uia-1", data={"surface": {"title": "Start - Microsoft Edge"}}, text="")

    async def fake_to_browser():
        return True

    monkeypatch.setattr(s, "to_browser", fake_to_browser)
    rep = vs.StepReport({})
    asyncio.run(s.do_open(vs.Step("open", {"app": "Microsoft Edge"}), rep))
    assert rep.ok and rep.verified and s.verified_any and s.result.skills_verified == 1
