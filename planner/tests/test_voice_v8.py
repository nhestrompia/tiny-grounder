"""voice-v8: verbatim checks across line wraps, OCR text reaching the model, the macOS video-results fallback, Edge
popups that hold the foreground, quitting an app with several windows, bounded open_item, and the v8 dev sets. Every
phrasing here is a generic voice-assistant request, never a benchmark task."""
from __future__ import annotations

import json
import re
from pathlib import Path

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
    assert rep.verified and rep.path.endswith("+ocr") and s.answer == "Buona notte"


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
