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
    assert odd[0].args["url"] == "bing.com/search?q=used+bicycle"  # no template takes it: a web search for the query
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
        return SimpleNamespace(ok=True, data={}, payload={}, text="")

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
    assert acts.count(["focus", "key"]) == 3  # rewalk, keys on the button, rewalk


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
    assert len(dev) == 14
    v3 = ("m-timer-1", "m-alarm-1", "m-cal-1", "m-loc-open", "m-loc-move", "m-loc-rename")
    dev += [t["request"] for t in json.loads((ROOT / "tools" / "voice_dev_tasks.json").read_text(encoding="utf-8"))["tasks"]
            if t["id"] in v3]
    assert len(dev) == 20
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
    assert L("Electronics, Cars, Fashion | ShopSite", "", "", shop)  # the site's front page is not the search
    assert L("wireless headphones | ShopSite", "", "", shop) == ""
    assert L("ShopSite", "results for wireless headphones", "", shop) == ""  # every word in the page's own text
    assert L("wireless headphones - Other", "", "other.com/x", shop)  # not the asked site
    # an unread address never refuses: the window title alone often names no site
    assert L("wireless headphones - Search - Profile 1 - Microsoft Edge", "", "", shop) == ""
    chart = {"site": "exch", "site_query": "BTC", "query": "bitcoin price", "intent": "chart", "address": "exch.com/trade/BTC"}
    assert L("BTC | Exch", "buy crypto", "", chart) and L("BTC | Exch", "61,204.55 BTC", "", chart) == ""
    assert L("Reddit - Dive in", "", "", {"site": "reddit", "site_query": "", "query": "reddit", "intent": "site",
                                           "address": "reddit.com"}) == ""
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
