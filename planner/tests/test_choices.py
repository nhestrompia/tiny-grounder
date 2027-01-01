"""voice-ux v2: "no, the other one" picks among the last ask's options or the last silent pick's candidates."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from grounder_planner.assistant import choices as C
from grounder_planner.assistant import interrupts, turns
from grounder_planner.assistant.steps import Step

ASK = C.Choice(["Sound", "Sound Effects", "Display"], None, "sound", "open the sound settings", "ask")
ASK1 = C.Choice(["Sound"], "Sound", "sound", "open the sound settings", "ask")
PICK = C.Choice(["Sound", "Sound Effects"], "Sound", "sound", "open the sound settings", "pick")


@pytest.mark.parametrize("reply,label,how", [
    ("the second one", "Sound Effects", "ordinal"),
    ("The last one.", "Display", "ordinal"),
    ("Pick the first.", "Sound", "ordinal"),
    ("number two", "Sound Effects", "ordinal"),
    ("go with option 3", "Display", "ordinal"),
    ("the middle one", "Sound Effects", "ordinal"),
    ("the Sound Effects one", "Sound Effects", "label"),
    ("no, the effects one", "Sound Effects", "label"),
    ("I meant display", "Display", "label"),
    ("No, not that one, the display one", "Display", "label"),
    ("Sound.", "Sound", "label"),
    ("neither", None, "none"),
    ("no, the other one", None, "ambiguous"),  # three options, none singled out
    ("open Notes", None, "no"),
])
def test_pick_from_an_open_question(reply, label, how):
    p = C.pick(reply, ASK)
    assert (p.label, p.how) == (label, how), p


def test_the_other_one_needs_a_single_other():
    assert C.pick("no, the other one", PICK) == C.Pick("Sound Effects", "other")
    assert C.pick("the other one", ASK1).how == "ambiguous"  # "Did you mean Sound?" has no other
    assert C.pick("the other one", None).how == "ambiguous"


def test_ordinals_need_a_list_that_was_read_out():
    assert C.pick("the second one", PICK).how == "ambiguous"
    assert C.pick("the Sound Effects one", PICK) == C.Pick("Sound Effects", "label")


def test_corrected_request_replaces_the_step_words():
    assert C.corrected_request(PICK, "Sound Effects") == "open the Sound Effects settings"
    odd = C.Choice(["A", "B"], "A", "zzz", "open the thing", "pick")
    assert C.corrected_request(odd, "B") == turns.merge_correction("open the thing", "B")


def test_selection_phrases_are_complete_turns():
    for t in ("the second one", "No, the other one.", "neither", "number two"):
        assert turns.complete_request(t), t


class Log:
    def __init__(self, c):
        self.c = c

    def current(self, ask_open):
        return self.c


def classify(text, choice, acting=False, ask_open=False, request="open the sound settings"):
    return turns.TurnClassifier(None, choices=Log(choice)).classify(text, acting, ask_open, request)


def test_answers_to_the_open_question_name_the_label():
    v = classify("the second one", ASK, ask_open=True)
    assert (v.kind, v.text) == ("answer", "I meant Sound Effects")
    assert classify("open Notes", ASK, ask_open=True).kind == "request"


def test_other_one_while_acting_is_a_whole_corrected_request():
    v = classify("no, the other one", PICK, acting=True)
    assert (v.kind, v.text) == ("correction", "open the Sound Effects settings") and v.reason.startswith("choice:")
    v = classify("the second one", PICK, acting=True)
    assert v.kind == "correction" and v.text == "" and "ambiguous" in v.reason


def test_idle_pick_reference_only_inside_the_follow_up_window():
    v = classify("no, the other one", PICK)
    assert (v.kind, v.text) == ("request", "open the Sound Effects settings")
    assert classify("no, the other one", PICK, request="").kind == "other"
    assert classify("Sound.", PICK).reason != "choice: label of the last pick"  # the same label: not a choice


def test_bare_selection_with_nothing_to_choose_from_is_ignored():
    assert classify("the second one", None).kind == "other"


class FakeSess:
    def __init__(self):
        self.request = "open the sound settings"
        self.goal = "Goal: open the sound settings"
        self.cstate = None
        self.settings = SimpleNamespace(strict=False, splitter="rules", learn=True)
        self.trace = SimpleNamespace(write=lambda *a, **k: None)
        self.sent, self.pending = [], None
        self.current_app = "System Settings"
        self.memory = SimpleNamespace(set_pending_ask=lambda a: setattr(self, "pending", a), pending_ask=lambda: self.pending)
        self.reports = []

    def platform_key(self):
        return "desktop"

    async def ask_user(self, result, question, why):
        self.sent.append({"blocked": question})
        return result

    async def candidates(self, want):
        return [{"name": "Sound"}, {"name": "Sound Effects"}, {"name": "Wi-Fi"}]

    async def choose(self, step, want, places=False):
        await self.candidates(want)
        return "Sound", "rule"


class Lis:
    def __init__(self):
        self.q = asyncio.Queue()
        self.busy = False

    def subscribe(self):
        return self.q


def ev(v):
    from grounder_planner.speech import listener as L

    return L.ListenEvent("interrupt", 0.0, v.text, 1.0, {"kind": v.kind, "heard": "", "verdict": v, "speech_end_audio_t": 1.0})


def test_gate_takes_the_corrected_request_whole():
    async def go():
        lis, sess = Lis(), FakeSess()
        g = interrupts.InterruptGate(lis)
        lis.q.put_nowait(ev(classify("no, the other one", PICK, acting=True)))
        got = await g(sess, [Step("open", {"app": "Notes"})], [], SimpleNamespace(outcome="running"))
        return got, sess

    got, sess = asyncio.run(go())
    assert sess.request == "open the Sound Effects settings"  # not merged again through "actually"


def test_gate_asks_which_one_and_keeps_the_options():
    async def go():
        lis, sess = Lis(), FakeSess()
        g = interrupts.InterruptGate(lis)
        three = C.Choice(["Sound", "Sound Effects", "Sound Input"], "Sound", "sound", sess.request, "pick")
        lis.q.put_nowait(ev(classify("the other one", three, acting=True)))
        await g(sess, [], [], SimpleNamespace(outcome="running"))
        return sess

    sess = asyncio.run(go())
    assert sess.sent[-1]["blocked"] == "Which one do you mean: 'Sound Effects' or 'Sound Input'?"
    assert sess.pending["labels"] == ["Sound Effects", "Sound Input"]
    log = C.ChoiceLog()
    log.memory = sess.memory
    assert C.pick("the second one", log.current(True)) == C.Pick("Sound Input", "ordinal")


def test_choice_log_records_silent_picks_through_the_gate():
    async def go():
        log, sess = C.ChoiceLog(), FakeSess()
        g = interrupts.InterruptGate(Lis(), choices=log)
        await g(sess, [], [], SimpleNamespace(outcome="running"))  # the first pause point wraps the session
        await g(sess, [], [], SimpleNamespace(outcome="running"))  # idempotent
        assert await sess.choose(Step("go_to", {"place": "sound"}), "sound") == ("Sound", "rule")
        return log

    log = asyncio.run(go())
    ch = log.current(False)
    assert ch is not None and ch.source == "pick" and ch.options == ["Sound", "Sound Effects"] and ch.chosen == "Sound"
    log.begin()
    assert log.current(False) is None
