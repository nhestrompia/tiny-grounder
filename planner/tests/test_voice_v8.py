"""voice-v8: verbatim checks across line wraps, OCR text reaching the model, the macOS video-results fallback, Edge
popups that hold the foreground, quitting an app with several windows, bounded open_item, and the v8 dev sets. Every
phrasing here is a generic voice-assistant request, never a benchmark task."""
from __future__ import annotations

import pytest
import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def test_v8_dev_requests_are_far_from_benchmark_requests() -> None:
    """The v8 dev sets are my own: word Jaccard < 0.5 against every benchmark text (a count only), no request is a
    benchmark request's text, and no id repeats an older dev set's."""
    texts = [t["request"] for t in json.loads((ROOT / "everyday" / "tasks.json").read_text(encoding="utf-8"))["tasks"]]
    for f in [ROOT / "demo" / "macapps" / "tasks.json", ROOT / "demo" / "winapps" / "tasks.json",
              *(ROOT / "demo" / "winapps").glob("heldout_v*.json")]:
        data = json.loads(f.read_text(encoding="utf-8"))
        for t in data["tasks"] if isinstance(data, dict) else data:
            texts += [str(t.get(k)) for k in ("request", "goal", "instruction") if t.get(k)]

    def words(x: str) -> set[str]:
        return set(re.sub(r"[^\w\s']", " ", x.casefold()).split())

    bench = [words(t) for t in texts]
    win = json.loads((ROOT / "tools" / "voice_web_dev_v8.json").read_text(encoding="utf-8"))["tasks"]
    mac = json.loads((ROOT / "tools" / "voice_dev_v8_mac.json").read_text(encoding="utf-8"))["tasks"]
    assert len(win) >= 30 and all(t["platform"] == "win" for t in win)
    assert len(mac) >= 12 and all(t["platform"] == "mac" for t in mac)
    old = {t["id"] for f in ("voice_dev_v5.json", "voice_dev_v6.json", "voice_web_dev.json", "voice_dev_tasks.json")
           for t in json.loads((ROOT / "tools" / f).read_text(encoding="utf-8"))["tasks"]}
    ids = [t["id"] for t in win + mac]
    assert len(set(ids)) == len(ids) and not set(ids) & old
    v8 = win + mac
    near = sum(1 for t in v8 if any(len(words(t["request"]) & b) / max(1, len(words(t["request"]) | b)) >= 0.5 for b in bench))
    same = sum(1 for t in v8 if words(t["request"]) in bench)
    del texts, bench
    assert near == 0 and same == 0, f"{near} v8 dev request(s) are near a benchmark text"
    for t in v8:  # every request has a checker in the dev format
        assert any(k in t for k in ("check", "title_check", "answer_check", "toggle_check")), t["id"]


# ------------------------------------------------------------------ 1. verbatim checks ignore line wrapping

import asyncio  # noqa: E402
import sys  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from grounder_planner.assistant import session as vs  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from test_assistant import make_session  # noqa: E402

WRAPPED = ("gregarious adjective\nSimple Definition\n1 a : enjoying the company of others: marked by or showing a liking for\n"
           "companionship:SOCIABLE\nb : tending to associate with others of one's kind : SOCIAL")


def test_v8_a_quote_across_a_line_wrap_is_in_the_page_text() -> None:
    ask = "look up what a gregarious person is like"
    quote = "enjoying the company of others: marked by or showing a liking for companionship"
    assert vs.answer_problem(ask, quote, WRAPPED, "GREGARIOUS Definition & Meaning - Merriam-Webster") == ""
    # a joiner with or without its space is the same text ("companionship:SOCIABLE" / "companionship: SOCIABLE")
    assert vs.answer_problem(ask, "liking for companionship: SOCIABLE", WRAPPED, "") == ""
    assert vs.answer_problem(ask, "liking for  companionship:sociable", WRAPPED, "") == ""
    # still grounded: words the page doesn't have are refused, and so is a value split by other text
    assert vs.answer_problem(ask, "enjoying the company of friends", WRAPPED, "") == "the answer is not in the page text"
    assert vs.answer_problem(ask, "a liking for one's kind", WRAPPED, "") == "the answer is not in the page text"


def test_v8_the_title_checks_compare_flattened_text_too() -> None:
    title = "SERENE Definition &\nMeaning - Some Dictionary"
    # the tab's own title (here wrapped) is never the meaning
    assert vs.answer_problem("what does serene mean", "SERENE Definition & Meaning", "SERENE Definition &\nMeaning\nx", title) \
        == "the answer is only the page's title"
    assert vs.flat("a\n  b:C — d") == "a b: c— d"


def test_v8_the_answer_takes_the_page_spelling() -> None:
    assert vs.page_span("liking for companionship: SOCIABLE", WRAPPED) == "liking for companionship:SOCIABLE"
    assert vs.page_span("not there at all", WRAPPED) == "not there at all"
    # the finish rule's own check (whitespace collapsed) finds the returned span verbatim
    from grounder_planner.skills_session import answer_support
    assert answer_support(vs.page_span("for companionship: sociable", WRAPPED), [], [WRAPPED]) == "quoted"


# ------------------------------------------------------------------ 2. OCR text reaches the model

def test_v8_windows_ocr_lines_from_the_receipt_parser_are_read() -> None:
    """The receipt parser turns Windows' OCR text block into a list of '"text" @x,y' strings: those are the lines."""
    from grounder_planner.client import parse_receipt
    text = ('{"surface":"uia-1","revision":3,"kind":"ocr","data":{"coordinate_frame":{"scope":"window"},'
            '"lines":"text_block","truncated":false}}\nlines:\n"Good night" @152.5,279\n"Buona notte" @578,275.5\n')
    r = parse_receipt("ocr", text)
    assert isinstance(r.data["lines"], list) and r.data["lines"] and isinstance(r.data["lines"][0], str)
    s = make_session()

    async def call(name, args, skill=None):
        return r
    s.call = call
    assert asyncio.run(s.ocr_text()) == "Good night\nBuona notte"


def _read_session(monkeypatch, os_key, body, seen, answers):
    s = make_session()
    s.platform_key = lambda: os_key
    s.client.tools["ocr"] = None
    asked: list[str] = []

    async def read_from(r, kind, step, wide=False):
        return "", "no answer in the page text", "model_read", body, "Translate"

    async def none(*a, **k):
        return None

    async def same(r):
        return r

    async def ocr():
        return seen

    async def model_answer(q, text):
        asked.append(text)
        return answers.pop(0) if answers else ""
    for k, v in dict(read_from=read_from, rewalk=none, refresh=none, nap=none, ocr_text=ocr, model_answer=model_answer,
                     dismiss_consent=same).items():
        monkeypatch.setattr(s, k, v)
    return s, asked


def test_v8_the_ocr_text_alone_is_read_first(monkeypatch) -> None:
    long_tree = "\n".join(f"tree line {i}" for i in range(400))  # a long page: past the model's 120-line window
    s, asked = _read_session(monkeypatch, "windows", long_tree, "good night\nBuona notte", ["Buona notte"])
    s.request = "how do I wish someone good night in italian"
    rep = vs.StepReport({})
    asyncio.run(s.do_read(vs.Step("read", {"question": "translation"}), rep))
    assert asked == ["good night\nBuona notte"]  # OCR alone, not after 400 tree lines
    assert rep.verified and rep.path.endswith("+ocr") and s.answer == "Buona notte " + vs.VoiceSession.OCR_NOTE


def test_v8_ocr_then_ocr_with_the_tree_text_and_still_grounded(monkeypatch) -> None:
    s, asked = _read_session(monkeypatch, "macos", "Danke schoen\nother", "a picture caption", ["", "Danke schoen"])
    s.request = "how do I say thanks in german"
    rep = vs.StepReport({})
    asyncio.run(s.do_read(vs.Step("read", {"question": "translation"}), rep))
    assert asked[0] == "a picture caption" and "Danke schoen" in asked[1] and asked[1].startswith("a picture caption")
    assert rep.verified and s.answer == "Danke schoen"
    # a value in neither text is never an answer
    s, asked = _read_session(monkeypatch, "macos", "x", "y", ["Vielen Dank", "Vielen Dank"])
    s.request = "how do I say thanks in german"
    rep = vs.StepReport({})
    asyncio.run(s.do_read(vs.Step("read", {"question": "translation"}), rep))
    assert not rep.verified and rep.soft and s.answer == ""


# ------------------------------------------------------------------ 3. macOS video results by find

def test_v8_result_words_drop_the_site_and_media_fillers() -> None:
    assert vs.result_words({"site_query": "chill lofi youtube music", "site": "youtube"}) == ["lofi"]
    assert vs.result_words({"query": "rain sounds youtube", "site": "youtube"}) == ["rain"]
    assert vs.result_words({"site_query": "acoustic guitar music"}) == ["acoustic", "guitar"]


def test_v8_found_results_keep_links_and_put_a_video_first() -> None:
    title = "chill lofi youtube music - YouTube"
    matches = [
        {"type": "control", "text": "chill lofi youtube music", "role": "combobox", "ref": "ax-safari:r5:ax33"},  # the field
        {"type": "navigation", "text": "chill lofi youtube music - YouTube", "ref": "ax-safari:r5:ax2"},  # the tab
        {"type": "navigation", "text": "Sign in", "ref": "ax-safari:r5:ax41"},
        {"type": "control", "text": "lofi", "role": "link", "ref": "ax-safari:r5:ax90"},  # too short to be a result
        {"type": "navigation", "text": "Lofi Girl channel page", "ref": "ax-safari:r5:ax70"},
        {"type": "control", "text": "lofi hip hop radio beats to relax 2 hours", "role": "link", "ref": "ax-safari:r5:ax71"},
        {"type": "control", "text": "lofi hip hop radio beats to relax 2 hours", "role": "link", "ref": "ax-safari:r5:ax71"},
        {"type": "control", "text": "Lofi study notes", "role": "text", "ref": "ax-safari:r5:ax72"},
    ]
    got = vs.found_results(matches, "chill lofi youtube music", title, play=True)
    assert [m["ref"] for m in got] == ["ax-safari:r5:ax71", "ax-safari:r5:ax70"]
    assert [m["ref"] for m in vs.found_results(matches, "chill lofi youtube music", title, play=False)] == ["ax-safari:r5:ax70"]


def test_v8_mac_result_links_fall_back_to_find_when_the_walk_has_none(monkeypatch) -> None:
    s = make_session()
    s.platform_key = lambda: "macos"
    s.last_intent, s.last_expect = "music", ["youtube"]
    s.last_nav_args = {"site_query": "chill lofi youtube music", "site": "youtube"}
    empty = SimpleNamespace(ok=True, data={"navigation": [], "other_controls": [{"ref": "x:1", "role": "other", "label": ""}]},
                            payload={"data": {"other_controls": [{"ref": "x:1", "role": "other", "label": ""}]}}, text="")
    found = {"matches": [{"type": "navigation", "text": "Settle | lofi hip hop mix 1 hour", "ref": "ax-safari:r5:ax60"}]}
    finds: list[str] = []

    async def refresh(budget=None):
        return empty

    async def same(r):
        return r

    async def call(name, args, skill=None):
        assert name == "find"
        finds.append(args["text"])
        return SimpleNamespace(ok=True, data=found, payload={"data": found}, text="")
    monkeypatch.setattr(s, "refresh", refresh)
    monkeypatch.setattr(s, "dismiss_consent", same)
    monkeypatch.setattr(s, "call", call)
    monkeypatch.setattr(s, "front_title", lambda: "chill lofi youtube music - YouTube")
    links, title = asyncio.run(s.result_links(set()))
    assert finds == ["lofi"] and [e["ref"] for e in links] == ["ax-safari:r5:ax60"]
    # Windows keeps its walk: no find there
    s.platform_key = lambda: "windows"
    finds.clear()

    async def fast(_):
        return None
    monkeypatch.setattr(s, "nap", fast)
    monkeypatch.setattr(s, "rewalk", refresh)
    import itertools
    clock = itertools.count(0, 5)
    monkeypatch.setattr(vs.time, "monotonic", lambda: next(clock))
    links, _ = asyncio.run(s.result_links(set()))
    assert links == [] and finds == []


# ------------------------------------------------------------------ 4. Windows: a popup that holds the foreground

FLYOUT = ('{"surface":"uia-918458","revision":1,"kind":"snapshot","data":{"surface":{"id":"uia-918458","adapter":"uia",'
          '"kind":"desktop.window","title":"Translate page from Russian?"},"navigation":"text_block","other_controls":"text_block",'
          '"windows":[{"surface":"uia-1115058","title":"Example Domain - Profile 1 - Microsoft\\u200b Edge"},'
          '{"surface":"uia-918458","title":"Translate page from Russian?"}]}}\nnavigation:\nu01:000 button "More"\n\n'
          'other_controls:\nu01:001 button "Close"\nu01:002 combobox "Translate to"\nu01:003 button "Translate"')
REFUSED = ('{"surface":"uia-1115058","revision":2,"kind":"act","data":{"steps":[{"op":"focus"},{"op":null,"status":"failed",'
           '"error":{"code":"unavailable","detail":"the target window did not receive foreground focus; text input is refused"}}],'
           '"stopped_at":1}}\nresult: not applied')


def test_v8_dismiss_label_policy() -> None:
    for ok in ("Close", "Not now", "No thanks", "No, thanks", "Dismiss", "Maybe later", "Never translate Russian"):
        assert vs.dismiss_label(ok) is not None, ok
    for never in ("OK", "Yes", "Allow", "Accept", "Accept all", "Delete", "Save", "Don't save", "Translate", "Sign in",
                  "Continue", "Close and delete", "Yes, close", "Remove", ""):
        assert vs.dismiss_label(never) is None, never
    assert vs.dismiss_label("Close") < vs.dismiss_label("Never translate Russian")  # Close before a lasting choice


def test_v8_a_small_popup_in_front_is_dismissed_by_its_close_button() -> None:
    from grounder_planner.client import parse_receipt
    front = parse_receipt("snapshot", FLYOUT)
    assert vs.popup_dismiss_ref(front, "uia-1115058") == "u01:001"
    assert vs.popup_dismiss_ref(front, "uia-918458") is None  # the target itself is in front: nothing to dismiss
    for title in ("Microsoft Teams", "Windows PowerShell", "notes.txt - Notepad", "Inbox - Outlook",
                  "Example Domain - Profile 1 - Microsoft​ Edge"):
        other = parse_receipt("snapshot", FLYOUT.replace("Translate page from Russian?", title))
        assert vs.popup_dismiss_ref(other, "uia-1115058") is None, title
    big = FLYOUT + "".join(f'\nu01:1{i:02d} button "Item {i}"' for i in range(20))  # a whole window, not a popup
    assert vs.popup_dismiss_ref(parse_receipt("snapshot", big), "uia-1115058") is None
    only_ok = FLYOUT.replace('button "Close"', 'button "OK"')
    assert vs.popup_dismiss_ref(parse_receipt("snapshot", only_ok), "uia-1115058") is None


def test_v8_refused_after_focus_only() -> None:
    from grounder_planner.client import parse_receipt
    r = parse_receipt("act", REFUSED)
    acts = [{"op": "focus", "ref": "u02:00c"}, {"op": "type", "ref": "u02:00c", "text": "x", "submit": True}]
    assert vs.refused_after_focus(r, acts)
    assert not vs.refused_after_focus(r, [{"op": "click", "ref": "u02:001"}, acts[1]])  # a click already ran


def test_v8_the_act_is_retried_once_after_the_popup_is_closed(monkeypatch) -> None:
    from grounder_planner.client import parse_receipt
    s = make_session()
    s.platform_key = lambda: "windows"
    s.browsing = True
    sent: list[tuple[str, Any]] = []
    ok_act = parse_receipt("act", '{"surface":"uia-1115058","revision":3,"kind":"act","data":{"steps":[{"op":"focus"},{"op":"type","status":"settled"}]}}')
    replies = {"act": [parse_receipt("act", REFUSED), parse_receipt("act", '{"surface":"uia-918458","kind":"act","data":{"steps":[{"op":"click","status":"settled"}]}}'), ok_act],
               "snapshot": [parse_receipt("snapshot", FLYOUT)],
               "open": [parse_receipt("open", '{"surface":"uia-1115058","revision":3,"kind":"open","data":{"status":"arrived"}}')]}

    async def base_call(self, tool, args, skill=""):
        sent.append((tool, args))
        return replies[tool].pop(0)
    monkeypatch.setattr(vs.VoiceSession.__mro__[1], "call", base_call)
    acts = [{"op": "focus", "ref": "u02:00c"}, {"op": "type", "ref": "u02:00c", "text": "example.org", "submit": True}]
    got = asyncio.run(s.call("act", {"actions": acts}))
    assert got is ok_act
    assert [t for t, _ in sent] == ["act", "snapshot", "act", "open", "act"]
    assert sent[2][1] == {"actions": [{"op": "click", "ref": "u01:001"}]}  # by ref, never a keyless key
    assert sent[3][1] == {"destination": "uia-1115058"} and sent[4][1]["actions"] == acts


# ------------------------------------------------------------------ 5. Windows: quit an app with several windows

class FakeWin:
    """A Windows desktop: windows by surface id (two may share a title); a closed window's surface stays readable
    (the server's retention) but leaves the window list."""

    def __init__(self, windows: dict[str, str], prompt: str = "", stuck: frozenset[str] = frozenset()) -> None:
        self.windows = dict(windows)
        self.stuck = stuck  # windows whose tab strip keeps Alt+F4 (only their Close button closes them)
        self.retained: set[str] = set()
        self.prompt = prompt
        self.log: list[tuple[str, Any]] = []
        self.front = next(iter(windows))

    def listing(self) -> list[dict[str, str]]:
        return [{"surface": sf, "title": t} for sf, t in self.windows.items()] + [{"surface": "uia-1", "title": "Taskbar"}]

    def receipt(self, surface: str, kind: str, extra: dict | None = None) -> SimpleNamespace:
        title = self.windows.get(surface, "")
        data = {"surface": {"id": surface, "title": title}, "windows": self.listing(),
                "controls": [{"ref": f"{surface}:tab", "role": "tab", "label": "notes"},
                             {"ref": f"{surface}:close", "role": "button", "label": "Close"}], **(extra or {})}
        return SimpleNamespace(ok=True, surface=surface, kind=kind, data=data, payload={"data": data}, text=self.prompt and
                               f"Do you want to save changes to {title}?" or "", error_code="")

    async def call(self, tool, args, skill=""):
        self.log.append((tool, args))
        if tool == "open":
            sf = args["destination"]
            if sf not in self.windows:
                return SimpleNamespace(ok=False, surface="", kind="open", data={}, payload={}, text="", error_code="unknown_surface")
            self.front = sf
            return self.receipt(sf, "open")
        if tool == "snapshot":
            sf = args.get("surface") or self.front
            if sf in self.retained or sf in self.windows:
                r = self.receipt(sf, "snapshot")
                return r
            return SimpleNamespace(ok=False, surface="", kind="snapshot", data={}, payload={}, text="", error_code="unknown_surface")
        if tool == "act":
            a = args["actions"][0]
            sf = a["ref"].split(":")[0]
            if not self.prompt and ((a.get("chord") == "ALT+F4" and sf not in self.stuck)
                                    or (a["op"] == "click" and a["ref"].endswith(":close"))):
                self.windows.pop(sf, None)
                self.retained.add(sf)
                self.front = next(iter(self.windows), "uia-desktop")
            return SimpleNamespace(ok=True, surface=sf, kind="act", data={"steps": [{"op": a["op"], "status": "settled"}]},
                                   payload={}, text="", error_code="")
        raise AssertionError(tool)


def _quit_session(monkeypatch, win: FakeWin):
    s = make_session()
    s.platform_key = lambda: "windows"

    async def fast(_):
        return None
    monkeypatch.setattr(s, "nap", fast)
    monkeypatch.setattr(s, "call", win.call)
    return s


def test_v8_quit_closes_every_window_by_its_surface(monkeypatch) -> None:
    win = FakeWin({"uia-10": "Untitled - Notepad", "uia-11": "Untitled - Notepad", "uia-12": "shopping.txt - Notepad",
                   "uia-20": "Inbox - Mail"})
    s = _quit_session(monkeypatch, win)
    rep = vs.StepReport({})
    first = win.receipt("uia-10", "open")
    asyncio.run(s.quit_windows("Notepad", first, rep))
    assert rep.verified and "3 window(s)" in rep.evidence and list(win.windows) == ["uia-20"]
    keys = [a["actions"][0] for t, a in win.log if t == "act"]
    assert [k["ref"] for k in keys] == ["uia-10:tab", "uia-11:tab", "uia-12:tab"]  # each by its own ref, never keyless
    assert all(k["chord"] == "ALT+F4" for k in keys)
    opens = [a["destination"] for t, a in win.log if t == "open"]
    assert opens == ["uia-11", "uia-12"]  # the same-titled second window by surface id


def test_v8_quit_stops_at_a_save_prompt_and_asks(monkeypatch) -> None:
    win = FakeWin({"uia-10": "draft - Notepad"}, prompt="save")
    s = _quit_session(monkeypatch, win)
    rep = vs.StepReport({})
    asyncio.run(s.quit_windows("Notepad", win.receipt("uia-10", "open"), rep))
    assert not rep.ok and "save" in rep.error and "unsaved" in s.ask and "uia-10" in win.windows


def test_v8_quit_at_most_five_windows(monkeypatch) -> None:
    win = FakeWin({f"uia-{i}": f"n{i}.txt - Notepad" for i in range(10, 17)})
    s = _quit_session(monkeypatch, win)
    rep = vs.StepReport({})
    asyncio.run(s.quit_windows("Notepad", win.receipt("uia-10", "open"), rep))
    assert not rep.ok and "still open" in rep.error and len(win.windows) == 2


def test_v8_quit_keys_the_text_editor_not_a_tab() -> None:
    es = [{"ref": "u:000", "role": "tab", "label": "roster.txt"}, {"ref": "u:002", "role": "menuitem", "label": "File"},
          {"ref": "u:00x", "role": "button", "label": "Close"}, {"ref": "u:008", "role": "textbox", "label": "Text editor"}]
    assert vs.quit_key_ref(es) == "u:008"
    assert vs.quit_key_ref(es[:3]) == "u:000"  # nothing else: the first ref, never keyless
    assert vs.quit_key_ref([]) is None


def test_v8_quit_uses_the_close_button_when_the_key_closes_nothing(monkeypatch) -> None:
    win = FakeWin({"uia-10": "Untitled - Notepad", "uia-12": "shopping.txt - Notepad"}, stuck=frozenset({"uia-12"}))
    s = _quit_session(monkeypatch, win)
    rep = vs.StepReport({})
    asyncio.run(s.quit_windows("Notepad", win.receipt("uia-10", "open"), rep))
    assert rep.verified and "2 window(s)" in rep.evidence and not win.windows
    acts = [a["actions"][0] for t, a in win.log if t == "act"]
    assert [(k["op"], k["ref"]) for k in acts] == [("key", "uia-10:tab"), ("key", "uia-12:tab"), ("click", "uia-12:close")]


def test_v8_opener_and_now_playing_readbacks_are_read_only() -> None:
    from grounder_planner.assistant import shell as vsh
    op = vsh.mac_selection_opener()
    assert "URLForApplicationToOpenURL" in op and "selection()" in op and "openURL" not in op.replace("ToOpenURL", "")
    np = vsh.mac_now_playing("Music")
    assert "is running then" in np and "name of current track" in np and "play" not in np.replace("player state", "")


def test_v8_a_sound_opened_by_the_macs_default_player_is_checked_there(monkeypatch) -> None:
    s, calls = _open_item_session(monkeypatch, "macos", "")
    answers = {"file opener": {"APP": "Music"}, "now playing": {"NAMES": "doorbell recording"}}

    async def shell_readback(script, what):
        calls.append(("shell", what))
        return answers.get(what, {"NAMES": ""})
    monkeypatch.setattr(s, "shell_readback", shell_readback)
    rep = vs.StepReport({})
    asyncio.run(s.do_open_item(vs.Step("open_item", {"item": "doorbell recording"}), rep))
    assert rep.verified and "Music" in rep.evidence and ("shell", "app documents") not in calls


# ------------------------------------------------------------------ 6. open_item: bounded, and the app's own document list

def test_v8_app_document_readbacks_are_read_only() -> None:
    from grounder_planner.assistant import shell as vsh
    mac = vsh.mac_app_documents("QuickTime Player")
    assert "is running then" in mac and "name of every document" in mac and "activate" not in mac and "launch" not in mac
    win = vsh.win_app_windows("notepad")
    assert "Get-Process -Name 'notepad'" in win and "MainWindowTitle" in win and "Stop-Process" not in win
    assert vsh.readback("NAMES=doorbell recording.aiff|other.mov")["NAMES"] == "doorbell recording.aiff|other.mov"


def _open_item_session(monkeypatch, os_key, shell_names):
    s = make_session()
    s.platform_key = lambda: os_key
    calls: list[tuple[str, Any]] = []

    async def front_file_browser():
        return SimpleNamespace(ok=True, verified=True, error="")

    async def listed_here(item):
        return {"ref": "ax-finder:r1:ax75", "label": "doorbell recording.aiff"}

    async def act(*steps):
        calls.append(("act", steps))
        return SimpleNamespace(ok=True, data={}, payload={}, text="")

    async def press(chord, row=None):
        calls.append(("press", chord))
        return True

    async def opened_item(item, tries=8):
        calls.append(("look", tries))
        return False

    async def skill(name, args, retries=None):
        calls.append(("skill", name, retries))
        return SimpleNamespace(ok=False, verified=None, error="open_failed: did not become observable")

    async def shell_readback(script, what):
        calls.append(("shell", what))
        return {"NAMES": shell_names}

    async def fast(_):
        return None
    for k, v in dict(front_file_browser=front_file_browser, listed_here=listed_here, act=act, press=press,
                     opened_item=opened_item, skill=skill, shell_readback=shell_readback, nap=fast).items():
        monkeypatch.setattr(s, k, v)
    monkeypatch.setattr(s, "target_shell", lambda: object())
    return s, calls


def test_v8_a_viewer_the_grounder_cannot_raise_is_checked_by_its_document_list(monkeypatch) -> None:
    s, calls = _open_item_session(monkeypatch, "macos", "doorbell recording.aiff")
    rep = vs.StepReport({})
    asyncio.run(s.do_open_item(vs.Step("open_item", {"item": "doorbell recording"}), rep))
    assert rep.verified and rep.path == "skill+shell" and "QuickTime Player" in rep.evidence
    assert not [c for c in calls if c[0] == "skill"]  # no 5 s raise attempts once the app's own list shows it


def test_v8_a_failed_open_item_tries_the_app_once_without_retries(monkeypatch) -> None:
    s, calls = _open_item_session(monkeypatch, "macos", "")
    rep = vs.StepReport({})
    asyncio.run(s.do_open_item(vs.Step("open_item", {"item": "doorbell recording"}), rep))
    assert not rep.ok and rep.error == "doorbell recording did not open"
    raises = [c for c in calls if c[0] == "skill"]
    assert raises and all(c[2] == 0 for c in raises) and len(raises) <= 2
    assert sum(c[1] for c in calls if c[0] == "look") <= 3 + 3 + 20


def test_v8_the_windows_app_picker_gets_the_named_app_just_once(monkeypatch) -> None:
    s = make_session()
    s.platform_key = lambda: "windows"
    s._last_receipt = SimpleNamespace(ok=True, data={"steps": [{"op": "select"}, {"op": "key", "focus_readback": {
        "role": "group", "name": "Select an app to open this .txt file"}}]}, payload={}, text="")
    picker = {"controls": [{"ref": "u0e:001", "role": "listitem", "label": "Notepad"},
                           {"ref": "u0e:002", "role": "listitem", "label": "Paint"},
                           {"ref": "u0e:003", "role": "button", "label": "Always"},
                           {"ref": "u0e:004", "role": "button", "label": "Just once"}]}
    clicked: list[str] = []

    async def call(name, args, skill=""):
        return SimpleNamespace(ok=True, surface="uia-9", data=picker, payload={"data": picker}, text="")

    async def act(*steps):
        clicked.extend(st["ref"] for st in steps)
        return SimpleNamespace(ok=True, data={}, payload={}, text="")
    monkeypatch.setattr(s, "call", call)
    monkeypatch.setattr(s, "act", act)
    assert asyncio.run(s.pick_open_with("Notepad")) and clicked == ["u0e:001", "u0e:004"]  # never "Always"
    clicked.clear()
    picker["controls"] = [c for c in picker["controls"] if c["label"] != "Just once"]
    assert not asyncio.run(s.pick_open_with("Notepad")) and clicked == []  # no "Just once": nothing is chosen
    s._last_receipt = SimpleNamespace(ok=True, data={"steps": [{"op": "key", "focus_readback": {"name": "Text editor"}}]},
                                      payload={}, text="")
    assert not asyncio.run(s.pick_open_with("Notepad"))


# ------------------------------------------------------------------ round 2: wrong changes the v8 dev set found

def test_v8_appearance_only_for_a_request_about_it() -> None:
    import pytest
    from grounder_planner.assistant import split as sp
    with pytest.raises(sp.SplitRefused):
        sp.to_steps([{"type": "setting", "args": {"name": "appearance", "on": None, "value": "Plain Text"}}],
                    "make the editor start new documents as plain text", "macos")
    with pytest.raises(sp.SplitRefused):
        sp.to_steps([{"type": "toggle", "args": {"setting": "dark mode", "on": True}}], "make the font bigger", "macos")
    got = sp.to_steps([{"type": "setting", "args": {"name": "appearance", "on": True, "value": None}}],
                      "switch my mac over to the dark theme", "macos")
    assert got[0].args == {"setting": "dark mode", "on": True, "appearance": "Dark"}
    got = sp.to_steps([{"type": "toggle", "args": {"setting": "light mode", "on": True}}], "go back to light mode", "macos")
    assert got[0].args["on"] is False


# ------------------------------------------------------------------ round 2: general fixes from the v8 dev traces

def test_v8_stock_prices_open_the_quote_page() -> None:
    from grounder_planner.assistant import split as sp
    from grounder_planner.assistant.steps import web_intent
    assert web_intent("what's apple's share price at the moment").address == "finance.yahoo.com/quote/AAPL/"
    assert web_intent("how much is one share of nvidia trading for").address == "finance.yahoo.com/quote/NVDA/"
    assert sp.web_steps("price", "apple", "x", False)[0].args["url"] == "finance.yahoo.com/quote/AAPL/"
    assert "coinmarketcap" in sp.web_steps("price", "ethereum", "x", False)[0].args["url"]
    assert sp.web_steps("price", "bananas", "x", False)[0].args["url"] == "bing.com/search?q=bananas+price"


def test_v8_the_docs_for_x_on_a_reference_site_opens_the_first_result() -> None:
    from grounder_planner.assistant import split as sp
    st = sp.web_steps("wiki", "mdn docs javascript array map", "pull up the mdn docs for javascript array map", False)
    assert st[0].args["url"] == "developer.mozilla.org/en-US/search?q=javascript+array+map"
    assert st[1].type == "click" and st[1].args.get("first_result")


def test_v8_zoom_requests() -> None:
    from grounder_planner.assistant.steps import compile_request, zoom_request
    assert zoom_request("make this page bigger, I can't read it") == {"direction": "in", "page": True}
    assert zoom_request("zoom out a little on this website") == {"direction": "out", "page": True}
    assert zoom_request("make the text smaller please") == {"direction": "out", "page": False}
    assert zoom_request("zoom into the map of paris") is None
    assert zoom_request("make this page bigger and email it to sam") is None
    steps, path = compile_request("zoom in a bit", "windows")
    assert [s.type for s in steps] == ["zoom"] and path == "grammar"


def test_v8_zoom_presses_the_browser_key_and_reads_the_level(monkeypatch) -> None:
    s = make_session()
    s.platform_key = lambda: "windows"
    pressed: list[str] = []

    async def to_browser():
        return True

    async def press(chord, row=None):
        pressed.append(chord)
        return True

    async def call(tool, args, skill=""):
        return SimpleNamespace(ok=True, data={"matches": [{"ref": "u1", "role": "button", "label": "Zoom: 110%"}]},
                               payload={}, text="", surface="uia-1", kind="find", error_code="")

    async def fast(_):
        return None
    for k, v in dict(to_browser=to_browser, press=press, call=call, nap=fast).items():
        monkeypatch.setattr(s, k, v)
    monkeypatch.setattr(vs, "elements_of", lambda r: r.data["matches"] if r is not None else [])
    rep = vs.StepReport({})
    asyncio.run(s.do_zoom(vs.Step("zoom", {"direction": "in"}), rep))
    assert pressed == ["CTRL+="] and rep.verified and "110%" in rep.evidence


def test_v8_a_search_title_check_matches_words_not_letters() -> None:
    import re as _re
    title = "Example Domain - Profile 1 - Microsoft Edge"
    words = [w for w in _re.findall(r"[\w']+", "price of ethereum in us dollars") if w not in vs.STOPWORDS][:2]
    shown = set(_re.findall(r"[\w']+", vs.clean_title(title).casefold()))
    assert words == ["price", "ethereum"] and not any(w in shown for w in words)


def test_v8_more_ways_to_ask_for_a_play() -> None:
    from grounder_planner.assistant.split import WATCH
    for r in ("start a rain sounds video on youtube so I can sleep", "i want to watch a video about how volcanoes work",
              "throw on some piano covers on youtube"):
        assert WATCH.search(r) and vs.PLAY_ASK.search(r), r
    for r in ("start the timer", "start a new document", "begin the meeting notes"):
        assert not WATCH.search(r) and not vs.PLAY_ASK.search(r), r


def test_v8_found_results_skip_chapters_and_channels_for_a_play() -> None:
    nav = lambda ref, text: {"type": "navigation", "text": text, "ref": ref}
    ms = [nav("a1", "0:00 Introduction to volcanoes"), nav("a2", "Acoustic Guitar Music - Topic"),
          nav("a3", "Acoustic Guitar Music - Topic"), nav("a4", "Subscribe to Acoustic Guitar Music - Topic."),
          nav("a5", "How Volcanoes Work: the science of eruptions")]
    got = vs.found_results(ms, "how volcanoes work", "how volcanoes work - YouTube", play=True)
    assert [e["ref"] for e in got] == ["a5"]
    assert vs.addr_key("https://www.youtube.com/results?search_query=x/") == vs.addr_key("youtube.com/results?search_query=x")


def test_v8_tips_convert_cooking_and_spelled_counts() -> None:
    from grounder_planner.assistant.steps import spoken_number, web_intent
    assert web_intent("what's a twenty percent tip on 64 dollars").address == "bing.com/search?q=20%25+of+64"
    assert web_intent("how much do I tip on a 45 dollar bill at 15 percent").address == "bing.com/search?q=15%25+of+45"
    assert spoken_number("twenty five") == 25 and spoken_number("seven") == 7 and spoken_number("lots") is None
    assert web_intent("show me how to cook shakshuka").address == "bing.com/search?q=shakshuka+recipe"
    assert web_intent("how to make a folder on the desktop") is None or "recipe" not in web_intent("how to make a folder on the desktop").address
    assert not vs.answer_problem("how many hearts does an octopus have", "three", "an octopus has three hearts", "")
    s = make_session()
    s.platform_key = lambda: "windows"
    assert [i.kind for i in s._goal_intents("convert 200 mexican pesos into us dollars")] == []


def test_v8_a_conversion_always_reads_its_value() -> None:
    from grounder_planner.assistant import split as sp
    for r in ("convert one kilogram to ounces", "kilograms to ounces, how many ounces make one kilo"):
        st = sp.to_steps([{"type": "open", "args": {"intent": "convert", "query": "1 kilogram to ounces"}}], r, "macos")
        assert [s.type for s in st] == ["open", "read"] and st[1].args["question"] == "amount", r


def test_v8_a_search_query_of_the_requests_words_in_another_order() -> None:
    from grounder_planner.assistant import split as sp
    st = sp.to_steps([{"type": "search", "args": {"query": "vue framework github stars"}}],
                     "roughly how many github stars has the vue framework got", "windows")
    assert st[0].type == "search"
    with pytest.raises(sp.SplitRefused):
        sp.to_steps([{"type": "search", "args": {"query": "react github stars"}}],
                    "roughly how many github stars has the vue framework got", "windows")


def test_v8_a_search_for_a_question_reads_the_answer() -> None:
    from grounder_planner.assistant import split as sp
    st = sp.to_steps([{"type": "search", "args": {"query": "vue framework github stars"}}],
                     "roughly how many github stars has the vue framework got", "windows")
    assert [s.type for s in st] == ["search", "read"]
    assert [s.type for s in sp.to_steps([{"type": "search", "args": {"query": "cat videos"}}], "search for cat videos", "windows")] == ["search"]


def test_v8_stick_on_one_of_those_videos() -> None:
    from grounder_planner.assistant.steps import web_intent
    w = web_intent("can you stick on one of those crackling fireplace videos")
    assert w.address == "youtube.com/results?search_query=crackling+fireplace+videos" and w.play
    assert web_intent("turn on the lights") is None


def test_v8_a_quote_page_price_is_the_number_under_its_heading() -> None:
    text = ("Apple Inc. (AAPL) Stock Price, Nev, X +\nETF\n723.41\n-7.14 -0.98%\nApple Inc. (AAPL)\nRussell 2000 ETF\n259.94\n"
            "-3.15 -1.20%\nTrending tickers\n337.33\n-2.65 (-0.78%)\n7,265.61\n-65.83 (-0.80%)")
    assert vs.quote_price(text, ["AAPL"]) == "337.33"
    assert vs.quote_price(text, ["apple"]) == "" and vs.quote_price("12.50\n-1.00 (-2%)", ["AAPL"]) == ""


def test_v8_check_the_count_is_a_lookup_that_reads() -> None:
    from grounder_planner.assistant import split as sp
    st = sp.to_steps([{"type": "open", "args": {"intent": "site", "query": "github.com"}}],
                     "check the github star count for the rust language repository", "windows")
    assert [s.type for s in st] == ["open", "read"]
    assert not sp.is_question("check my email") and not sp.is_question("check spelling while typing")


def test_v8_a_calculator_amount_and_a_quote_price_pass_the_shape_check() -> None:
    s = make_session()
    s.platform_key = lambda: "windows"
    s.request = "what's a twenty percent tip on 64 dollars"

    async def model(*a, **k):
        return "12.8"
    s.model_answer = model
    got = asyncio.run(s.answer_from("amount", "20% of 64\nCalculator\n12.8", "20% of 64 - Search", vs.Step("read", {"question": "amount"})))
    assert got[0] == "12.8" and not got[1]
    s.request = "what's apple's share price at the moment"
    s.last_nav_args = {"expect": ["AAPL"], "intent": "price"}

    async def wrong(*a, **k):
        return "723.41"
    s.model_answer = wrong
    text = "ETF\n723.41\n-7.14 -0.98%\nApple Inc. (AAPL)\n337.33\n-2.65 (-0.78%)"
    got = asyncio.run(s.answer_from("price", text, "Apple Inc. (AAPL) Stock Price", vs.Step("read", {"question": "price"})))
    assert got[:2] == ("337.33", "")


def test_v8_how_to_cook_is_a_recipe_whatever_the_model_names() -> None:
    from grounder_planner.assistant import split as sp
    st = sp.to_steps([{"type": "open", "args": {"intent": "wiki", "query": "shakshuka"}}], "show me how to cook shakshuka", "windows")
    assert st[0].args["url"] == "bing.com/search?q=shakshuka+recipe"


def test_v8_a_question_search_goes_to_the_browser_when_a_bubble_is_in_front(monkeypatch) -> None:
    s = make_session()
    s.platform_key = lambda: "windows"
    s.request = "roughly how many github stars has the vue framework got"
    went: list[str] = []
    titles = iter(["Translate page from Russian?", "vue - Search - Profile 1 - Microsoft Edge"])
    current = {"t": next(titles)}
    monkeypatch.setattr(s, "front_title", lambda: current["t"])

    async def to_browser():
        went.append("browser")
        current["t"] = "New tab - Profile 1 - Microsoft Edge"
        return True

    async def navigate(q, *a, **k):
        went.append(q)
        return "vue framework github stars - Search - Profile 1 - Microsoft Edge"
    monkeypatch.setattr(s, "to_browser", to_browser)
    monkeypatch.setattr(s, "navigate", navigate)
    rep = vs.StepReport({})
    asyncio.run(s.do_search(vs.Step("search", {"query": "vue framework github stars"}), rep))
    assert went == ["browser", "vue framework github stars"] and rep.verified
    s2 = make_session()
    s2.request = "search for the budget file"
    assert not s2.web_question(vs.Step("search", {"query": "budget"}))


def _copy_session(monkeypatch, clip: str, before: str = "", page: str | None = None):
    """A translator page with a Copy translation button; the target shell prints the clipboard as the real builder does
    (CLIP64=<base64>), parsed by the real shell_readback -> readback -> parse_kv path."""
    import base64
    s = make_session()
    s.platform_key = lambda: "windows"
    # live, a "translate" open is not a navigation intent: only last_open_args holds its address
    s.last_nav_args = None
    s.last_open_args = {"url": "translate.google.com/?sl=auto&tl=fr&text=library&op=translate", "intent": "translate"}
    acts: list[Any] = []
    clips = [before, clip]

    class Shell:
        async def run(self, script):
            assert "Get-Clipboard" in script and "Set-Clipboard" not in script
            text = clips.pop(0) if clips else clip
            return 0, "CLIP64=" + base64.b64encode(text.encode()).decode() + "\r\n"

    async def call(tool, args, skill=""):
        assert tool == "find"
        return SimpleNamespace(ok=True, data={"matches": [{"ref": "u1:9", "role": "button", "label": "Copy translation"}]},
                               payload={}, text="", surface="uia-1", kind="find", error_code="")

    async def act(*steps):
        acts.append(steps)
        return SimpleNamespace(ok=True, data={}, payload={}, text="")

    async def fast(*a, **k):
        return None
    for k, v in dict(call=call, act=act, nap=fast, refresh=fast).items():
        monkeypatch.setattr(s, k, v)
    monkeypatch.setattr(s, "target_shell", lambda: Shell())
    monkeypatch.setattr(vs, "elements_of", lambda r: r.data["matches"] if r is not None else [])
    monkeypatch.setattr(vs, "main_text", lambda r: f"English\nlibrary\nFrench\n{clip if page is None else page}")
    return s, acts


def test_v8_a_translation_is_copied_with_the_pages_button_accents_kept(monkeypatch) -> None:
    s, acts = _copy_session(monkeypatch, "bibliothèque")
    rep = vs.StepReport({})
    assert asyncio.run(s.copied_translation(rep))
    assert rep.verified and rep.evidence == "bibliothèque" and acts[0][0] == {"op": "click", "ref": "u1:9"}
    s2, _ = _copy_session(monkeypatch, "library")  # the copy is the source text: not a translation
    assert not asyncio.run(s2.copied_translation(vs.StepReport({})))
    from grounder_planner.assistant import shell as vsh
    assert "Set-Clipboard" not in vsh.win_clipboard() and "pbcopy" not in vsh.mac_clipboard()


def test_v8_the_clipboard_readback_parses_base64_with_padding() -> None:
    # review #1: parse_kv took only [A-Z_]{2,} keys, so CLIP64 never parsed and clip_text was always ""
    import base64
    from grounder_planner.assistant import shell as vsh
    out = "CLIP64=" + base64.b64encode("bibliothèque".encode()).decode()  # 'YmlibGlvdGjDqHF1ZQ==': padded
    assert out.endswith("==")
    got = vsh.readback(out + "\r\n")
    assert set(got) == {"CLIP64"} and vsh.clip_text(got) == "bibliothèque"
    assert vsh.clip_text(vsh.readback("CLIP64=")) == ""
    assert vsh.readback("VOL=40 MUTED=false")["VOL"] == 40  # the other keys still parse


def test_v8_a_stale_or_off_page_clipboard_is_not_the_translation(monkeypatch) -> None:
    # review #3: the clipboard already held the text (the click copied nothing new): rejected
    s, _ = _copy_session(monkeypatch, "bibliothèque", before="bibliothèque")
    assert not asyncio.run(s.copied_translation(vs.StepReport({})))
    # a changed clipboard that the page does not show (another app's copy landed): rejected
    s2, _ = _copy_session(monkeypatch, "meeting at 3pm", before="", page="bibliothèque")
    assert not asyncio.run(s2.copied_translation(vs.StepReport({})))
    # the page's OCR text drops the accent: the copy still matches it, accents aside
    s3, _ = _copy_session(monkeypatch, "bibliothèque", before="old text", page="bibliotheque")
    rep = vs.StepReport({})
    assert asyncio.run(s3.copied_translation(rep)) and rep.evidence == "bibliothèque"


def test_v8_zoom_without_a_find_receipt_does_not_raise(monkeypatch) -> None:
    # review #2: elements_of(None) ran before the None guard
    s = make_session()
    s.platform_key = lambda: "windows"

    async def yes(*a, **k):
        return True

    async def none(*a, **k):
        return None
    for k, v in dict(to_browser=yes, press=yes, nap=none, call=none).items():
        monkeypatch.setattr(s, k, v)
    rep = vs.StepReport({})
    asyncio.run(s.do_zoom(vs.Step("zoom", {"direction": "in"}), rep))
    assert rep.ok and not rep.verified and "pressed CTRL+=" in rep.evidence


def test_v8_a_price_open_reads_the_quote_from_its_casefolded_expect() -> None:
    # live, a "price" open is not a navigation intent: only last_expect (casefolded) is kept, no last_nav_args
    s = make_session()
    s.platform_key = lambda: "windows"
    s.request = "what's apple's share price at the moment"
    s.last_nav_args = None
    s.last_expect = ["aapl"]

    async def wrong(*a, **k):
        return "7,265.61"
    s.model_answer = wrong
    text = "US Markets v\n7,265.61\n-65.83 -0.90%\nApple Inc. (AAPL)\nProfile\n337.33\n-2.65 (-0.78%)"
    got = asyncio.run(s.answer_from("price", text, "Apple Inc. (AAPL) Stock Price", vs.Step("read", {"question": "price"})))
    assert got[:2] == ("337.33", "")


def test_v8_a_count_of_another_noun_is_not_the_answer() -> None:
    body = "Vue • GitHub\nYour friendly JavaScript framework. Vue has 124 repositories available. Follow their code."
    req = "roughly how many github stars has the vue framework got"
    assert vs.counts_other_noun(req, "124", body) == "repositories"
    assert "counts repositories" in vs.answer_problem(req, "124", body, "vue framework github stars - Search")
    assert vs.counts_other_noun(req, "52.8k", "vuejs/core\n52.8k stars\n124 repositories") == ""
    assert vs.counts_other_noun(req, "124", "Stars\n124\nForks") == ""  # a bare number on its own line
    assert vs.counts_other_noun("check the github star count for the rust language repository", "110k",
                                "Star 110k\n110k stars") == ""
    assert vs.counts_other_noun("how many people live in tokyo", "14 million", "14 million people") == ""
    assert vs.counts_other_noun("how many moons does jupiter have", "95", "Jupiter has 95 known moons") == ""
    assert vs.counts_other_noun("how many moons does jupiter have", "95", "95 missions visited") == ""  # unknown: allowed


def test_v8_a_count_question_takes_its_first_noun_and_allows_synonyms() -> None:
    # review #7: "how many people live in tokyo" took 'live' as the noun, and a synonym refused a correct count
    assert vs.asked_count_noun("how many people live in tokyo") == "people"
    assert vs.asked_count_noun("roughly how many github stars has the vue framework got") == "stars"
    assert vs.asked_count_noun("check the github star count for the rust language repository") == "star"
    for noun in ("residents", "inhabitants", "members", "people"):
        assert vs.counts_other_noun("how many people live in tokyo", "14,094,034", f"Tokyo\n14,094,034 {noun}") == ""
    assert vs.answer_problem("how many people live in tokyo", "14,094,034", "Population 14,094,034 residents (2023)",
                             "Tokyo - Wikipedia") == ""
    # the metric mix-up is still refused
    assert vs.counts_other_noun("how many github stars does vue have", "124", "Vue has 124 repositories") == "repositories"
    assert vs.counts_other_noun("how many stars does the rust repo have", "12.9k", "12.9k forks\n98k stars") == "forks"
    assert vs.counts_other_noun("how many stars does the rust repo have", "98k", "98k stargazers") == ""
    assert vs.counts_other_noun("what's the weather", "124", "124 repositories") == ""


def test_v8_a_play_never_follows_a_results_channel_avatar() -> None:
    els = [{"ref": "a", "role": "link", "label": "Go to channel FOBOS PLANET"},
           {"ref": "b", "role": "link", "label": "0:00 Crackling fire intro"},
           {"ref": "c", "role": "link", "label": "Cozy Fireplace 4K 12 hours of crackling fire sounds"}]
    r = SimpleNamespace(data={"other_controls": els}, payload={"other_controls": els})
    assert [e["ref"] for e in vs.organic_links(r, play=True)] == ["c"]
    assert [e["ref"] for e in vs.organic_links(r)][0] == "a"  # a non-play read keeps every content link


def test_v8_a_translation_read_only_from_the_screen_says_so(monkeypatch) -> None:
    s, _ = _read_session(monkeypatch, "windows", "Google Translate\nFrench", "library\nbibliothéque", ["bibliothéque"])
    s.request = "what's the french word for library"
    rep = vs.StepReport({})
    asyncio.run(s.do_read(vs.Step("read", {"question": "translation"}), rep))
    assert rep.verified and s.answer == "bibliothéque (read from the screen; the accents may be off)"
    # the finish rule's grounding check takes the noted answer (it refused it live, 89c4182b)
    from grounder_planner.skills_session import answer_support
    assert answer_support(s.answer, [], [t for r in s.history for t in r.texts])
    # in the tree text too: no note (the tree's text is the page's own)
    s2, _ = _read_session(monkeypatch, "windows", "French\nbibliothèque", "bibliothèque", ["bibliothèque"])
    s2.request = "what's the french word for library"
    rep2 = vs.StepReport({})
    asyncio.run(s2.do_read(vs.Step("read", {"question": "translation"}), rep2))
    assert s2.answer == "bibliothèque"


def test_v8_a_question_about_a_folder_is_a_desktop_search(monkeypatch) -> None:
    # review #4: "where's my report in downloads?" searched Bing; a folder step, a place on the computer or an app
    # window in front is a desktop search
    s = make_session()
    s.platform_key = lambda: "windows"
    s.request = "where's my report in downloads?"
    monkeypatch.setattr(s, "front_title", lambda: "Downloads - File Explorer")
    assert not s.web_question(vs.Step("search", {"query": "report"}))
    s.request = "where is the quarterly report"
    assert not s.web_question(vs.Step("search", {"query": "quarterly report"}))  # File Explorer is in front
    monkeypatch.setattr(s, "front_title", lambda: "Translate page from Russian?")  # a bubble: still the web
    assert s.web_question(vs.Step("search", {"query": "quarterly report"}))
    s.reports.append(SimpleNamespace(step={"type": "open_folder", "args": {"folder": "Downloads"}}))
    assert not s.web_question(vs.Step("search", {"query": "quarterly report"}))
    assert vs.DESKTOP_PLACE.search("where's my report in downloads?")
    assert not vs.DESKTOP_PLACE.search("what's the best selling album in the music industry")
    assert not vs.DESKTOP_PLACE.search("how do I wish someone good night in italian")


def test_v8_do_search_types_a_folder_question_into_the_file_browser(monkeypatch) -> None:
    s = make_session()
    s.platform_key = lambda: "windows"
    s.request = "where's my report in downloads?"
    monkeypatch.setattr(s, "front_title", lambda: "Downloads - File Explorer")
    went: list[Any] = []

    async def to_browser():
        went.append("browser")
        return True

    async def resolve_or_pick(rep, step, skill, args, *a):
        went.append((skill, args["text"]))
    monkeypatch.setattr(s, "to_browser", to_browser)
    monkeypatch.setattr(s, "resolve_or_pick", resolve_or_pick)
    asyncio.run(s.do_search(vs.Step("search", {"query": "report"}), vs.StepReport({})))
    assert went == [("type_into", "report")]


def test_v8_only_a_web_search_gets_a_read_after_it(monkeypatch) -> None:
    # review #5: complete_web added a web read after any question's search
    from grounder_planner.assistant import split as sp
    web = sp.complete_web([vs.Step("search", {"query": "tallest building in europe"})], "what's the tallest building in europe")
    assert [s.type for s in web] == ["search", "read"] and web[-1].args.get("web_only")
    folder = sp.complete_web([vs.Step("search", {"query": "report"})], "where's my report in downloads?")
    assert [s.type for s in folder] == ["search"]
    in_app = sp.complete_web([vs.Step("open", {"app": "Notes"}), vs.Step("search", {"query": "groceries"})],
                             "what did I write about groceries")
    assert [s.type for s in in_app] == ["open", "search"]
    # at run time: the search ran in the app in front (not the browser): the added read reads nothing
    s = make_session()
    s.platform_key = lambda: "windows"
    s.last_search_web = False

    async def boom(*a, **k):
        raise AssertionError("no web read after a desktop search")
    monkeypatch.setattr(s, "rewalk", boom)
    monkeypatch.setattr(s, "refresh", boom)
    rep = vs.StepReport({})
    asyncio.run(s.do_read(vs.Step("read", {"question": "question", "intent": "search", "web_only": True}), rep))
    assert rep.ok and not rep.error and not s.unverified


def test_v8_a_video_found_twice_is_kept_once_not_dropped_as_a_channel() -> None:
    # review #6: a thumbnail and a title link (or two query words' finds) carry one label under two refs: that was
    # taken for a channel and the real first video was dropped
    title = "Crackling Fireplace 10 Hours of Cozy Fire Sounds"
    matches = [{"ref": "r1", "type": "navigation", "label": title},
               {"ref": "r2", "type": "navigation", "label": "Relaxing Fireplace"},
               {"ref": "r3", "type": "navigation", "label": title},
               {"ref": "r4", "type": "navigation", "label": "Relaxing Fireplace"},
               {"ref": "r5", "type": "navigation", "label": "Fireplace with crackling sounds 4K 3 hours"}]
    got = [e["ref"] for e in vs.found_results(matches, "crackling fireplace", "crackling fireplace - YouTube", True)]
    # the first video kept (once, r3 is its second link); the short repeated name, not video-like, is the channel
    assert got == ["r1", "r5"]


def test_v8_a_bare_zoom_with_an_app_in_front_zooms_that_app(monkeypatch) -> None:
    # review #8: "zoom in" compiled as browser zoom and brought Edge to the front over Photos
    from grounder_planner.assistant.steps import compile_request
    got = compile_request("zoom in", "windows")
    assert got is not None and got[0][0].args == {"direction": "in", "page": False}
    s = make_session()
    s.platform_key = lambda: "windows"
    monkeypatch.setattr(s, "front_title", lambda: "IMG_0042.jpg - Photos")
    pressed: list[str] = []

    async def no_browser():
        raise AssertionError("the browser was brought forward")

    async def press(chord, row=None):
        pressed.append(chord)
        return True
    monkeypatch.setattr(s, "to_browser", no_browser)
    monkeypatch.setattr(s, "press", press)
    rep = vs.StepReport({})
    asyncio.run(s.do_zoom(got[0][0], rep))
    assert pressed == ["CTRL+="] and rep.ok and rep.soft and not rep.verified and "Photos" in rep.evidence
    # a page named: the browser's zoom, whatever is in front
    assert compile_request("zoom in on this page", "windows")[0][0].args["page"] is True


class DialogWin(FakeWin):
    """Alt+F4 leaves the window open behind a save dialog that the server returns as its own surface (uia-99)."""

    async def call(self, tool, args, skill=""):
        if tool == "snapshot" and args.get("surface") == "uia-10" and any(t == "act" for t, _ in self.log):
            self.log.append((tool, args))
            data = {"surface": {"id": "uia-99", "title": "Notepad"},
                    "windows": self.listing() + [{"surface": "uia-99", "title": "Notepad"}],
                    "controls": [{"ref": "uia-99:save", "role": "button", "label": "Save"}]}
            return SimpleNamespace(ok=True, surface="uia-99", kind="snapshot", data=data, payload={"data": data},
                                   text=self.dialog_text, error_code="")
        if tool == "act":
            self.log.append((tool, args))  # the window stays: its save dialog holds it
            return SimpleNamespace(ok=True, surface="uia-10", kind="act", data={"steps": [{"status": "settled"}]},
                                   payload={}, text="", error_code="")
        return await super().call(tool, args, skill)


def test_v8_quit_is_not_verified_while_a_save_dialog_surface_waits(monkeypatch) -> None:
    # review #9: the save dialog came back as its own surface, and the window counted as gone
    win = DialogWin({"uia-10": "draft.txt - Notepad"})
    win.dialog_text = "Do you want to save changes to draft.txt?"
    s = _quit_session(monkeypatch, win)
    rep = vs.StepReport({})
    asyncio.run(s.quit_windows("Notepad", win.receipt("uia-10", "open"), rep))
    assert not rep.verified and "save" in rep.error and "unsaved" in s.ask
    # another surface answered but the window is still listed: never "gone"
    win2 = DialogWin({"uia-10": "draft.txt - Notepad"})
    win2.dialog_text = ""
    s2 = _quit_session(monkeypatch, win2)
    rep2 = vs.StepReport({})
    asyncio.run(s2.quit_windows("Notepad", win2.receipt("uia-10", "open"), rep2))
    assert not rep2.verified and "still open" in rep2.error


def test_v8_appearance_needs_a_mode_theme_or_appearance() -> None:
    # review #10: a bare light/dark/night matched ("good night in italian", "light roast")
    from grounder_planner.assistant.split import APPEARANCE_ASK
    for ok in ("turn on dark mode", "switch to light mode", "use the dark theme", "change the appearance to dark",
               "turn night mode on", "enable dark-mode", "go dark"):
        assert APPEARANCE_ASK.search(ok), ok
    for no in ("how do I wish someone good night in italian", "find a light roast coffee near me",
               "make textedit start new documents as plain text", "is it dark outside in oslo",
               "go light on the salt in this recipe"):
        assert not APPEARANCE_ASK.search(no), no


def test_v8_a_player_is_polled_until_the_file_plays_and_never_raised_by_name(monkeypatch) -> None:
    # m6-playfile-1 (Mac, dev trace): Music took longer than one now-playing look; the raise of a "doorbell recording"
    # window (Music has none) then spent two 5.8 s open timeouts and the step's whole budget
    s, calls = _open_item_session(monkeypatch, "macos", "")
    playing = iter(["", "", "", "doorbell recording"])

    async def shell_readback(script, what):
        calls.append(("shell", what))
        if what == "file opener":
            return {"APP": "Music"}
        return {"NAMES": next(playing, "doorbell recording")}
    monkeypatch.setattr(s, "shell_readback", shell_readback)
    rep = vs.StepReport({})
    asyncio.run(s.do_open_item(vs.Step("open_item", {"item": "doorbell recording"}), rep))
    assert rep.verified and "Music" in rep.evidence
    assert not [c for c in calls if c[0] == "skill" and c[1] == "open_app"]  # never raised by window name
    assert [c for c in calls if c == ("shell", "now playing")].__len__() == 4


def test_v8_a_player_that_never_plays_gives_up_within_the_budget(monkeypatch) -> None:
    s, calls = _open_item_session(monkeypatch, "macos", "")
    monkeypatch.setattr(s, "OPEN_ITEM_SECONDS", 1.5)

    async def shell_readback(script, what):
        calls.append(("shell", what))
        return {"APP": "Music"} if what == "file opener" else {"NAMES": ""}
    monkeypatch.setattr(s, "shell_readback", shell_readback)
    rep = vs.StepReport({})
    asyncio.run(s.do_open_item(vs.Step("open_item", {"item": "doorbell recording"}), rep))
    assert not rep.ok and "did not start playing in Music" in rep.error


def test_v8_safari_lists_bings_consent_button_as_a_roleless_navigation_match() -> None:
    # m8-convert-2 (Mac, dev trace): find('Reject') returned Bing's button as {"type": "navigation", "text": "Reject"}
    # (macOS navigation matches carry no role); the decline needed role 'button', so the banner stayed over the page
    s = make_session()
    s.platform_key = lambda: "macos"
    nav = {"type": "navigation", "text": "Reject", "label": "Reject", "ref": "ax-safari:r6:ax36"}
    text = {"type": "control", "text": "Reject", "label": "Reject", "role": "text", "ref": "ax-safari:r6:ax37"}
    sentence = {"type": "navigation", "label": "You can select 'Accept' to consent to these uses, 'Reject' to decline these uses",
                "ref": "ax-safari:r6:ax38"}
    assert s.decline_button(nav) and not s.decline_button(text) and not s.decline_button(sentence)
    assert s.decline_button({"role": "button", "label": "Reject all", "ref": "u1"})
    s.platform_key = lambda: "windows"
    assert not s.decline_button(nav)  # Windows finds carry roles: a role-less match is not a button there
