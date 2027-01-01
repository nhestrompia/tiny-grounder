"""voice-ux v1: the hands-free listener, the turn classifier and the interrupt hook (no models, no audio device)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

np = pytest.importorskip("numpy")

from grounder_planner.assistant import interrupts, turns  # noqa: E402
from grounder_planner.assistant.steps import Step  # noqa: E402
from grounder_planner.speech import listener as L  # noqa: E402
from grounder_planner.speech.turn_models import TurnVerdict, log_mel  # noqa: E402

SR = 16000


# ----------------------------------------------------------------------------- the Whisper front end

def test_log_mel_matches_whisper_feature_extractor():
    # reference: transformers 4.57.1 WhisperFeatureExtractor(chunk_length=8) on the same signal, zero-padded at the
    # start to 8 s, do_normalize=True (Smart Turn's inference.py)
    t = np.arange(SR * 2) / SR
    x = (0.3 * np.sin(2 * np.pi * (200 + 300 * t) * t) + 0.05 * np.sin(2 * np.pi * 1234 * t)).astype(np.float32)
    f = log_mel(x)
    assert f.shape == (80, 800) and f.dtype == np.float32
    assert f.mean() == pytest.approx(-0.10409, abs=2e-4)
    assert f.std() == pytest.approx(0.28849, abs=2e-4)
    assert f.max() == pytest.approx(1.8252469, abs=2e-4)
    assert np.unravel_index(np.argmax(f), f.shape) == (14, 660)
    assert f[30, 720] == pytest.approx(1.21546, abs=2e-4)
    assert f[2, 720] == pytest.approx(-0.17475, abs=2e-4)


# ----------------------------------------------------------------------------- the engine with fake models

class FakeVAD:
    """Speech where the signal is loud: |x| mean over the frame above 0.05."""

    def reset(self) -> None: ...

    def prob(self, frame) -> float:
        return 0.9 if float(np.abs(frame).mean()) > 0.05 else 0.02


class FakeTurn:
    THRESHOLD = 0.5

    def __init__(self, p: float = 0.9) -> None:
        self.p = p
        self.calls = 0

    def predict(self, audio) -> TurnVerdict:
        self.calls += 1
        return TurnVerdict(self.p >= 0.5, self.p)


class FakeASR:
    name = "fake"

    def __init__(self, texts: dict[int, str] | None = None, default: str = "open notes") -> None:
        self.texts, self.default = texts or {}, default

    def load(self) -> None: ...

    def transcribe(self, audio) -> str:
        # the text depends on how many loud seconds the audio holds (a stand-in for "what was said so far")
        loud = int(round(float((np.abs(audio) > 0.05).sum()) / SR))
        return self.texts.get(loud, self.default)


def tone(seconds: float):
    return (0.3 * np.ones(int(seconds * SR))).astype(np.float32) * np.sign(np.sin(np.arange(int(seconds * SR))))


def silence(seconds: float):
    return np.zeros(int(seconds * SR), dtype=np.float32)


def run(samples, *, turn_p=0.9, asr=None, classify=None, acting=False, text_complete=None, **cfg):
    async def go():
        lis = L.Listener(asr or FakeASR(), vad=FakeVAD(), turn=FakeTurn(turn_p), classify=classify,
                         config=L.ListenConfig(partials=False, **cfg), text_complete=text_complete)
        lis.acting = acting
        await lis.start(L.ArraySource(samples, realtime=False))
        await lis.wait_stopped()
        return lis

    return asyncio.run(go())


def kinds(lis) -> list[str]:
    return [e.kind for e in lis.history]


def test_complete_turn_commits_after_200_ms_of_silence():
    lis = run(np.concatenate([silence(0.5), tone(1.0), silence(1.0)]))
    commits = [e for e in lis.history if e.kind == "turn_committed"]
    assert len(commits) == 1 and commits[0].data["why"] == "complete"
    assert commits[0].text == "open notes"
    assert kinds(lis)[0] == "speech_started" and "request" in kinds(lis)
    # decided on the frame that completes 200 ms of silence (speech end is at 1.5 s; frames are 32 ms)
    assert commits[0].audio_t == pytest.approx(1.5, abs=0.033)
    assert lis.player.played[-1][0] == "got_it"


def test_incomplete_turn_waits_for_more_speech_and_keeps_one_utterance():
    audio = np.concatenate([silence(0.3), tone(1.0), silence(0.9), tone(1.0), silence(3.0)])
    lis = run(audio, turn_p=0.1, asr=FakeASR({1: "open safari and", 2: "open safari and go to the news"}),
              text_complete=lambda t, acting: t.endswith("news"))
    commits = [e for e in lis.history if e.kind == "turn_committed"]
    assert [c.text for c in commits] == ["open safari and go to the news"]
    assert commits[0].data["pauses"] == 1


def test_dangling_word_beats_a_confident_turn_model():
    audio = np.concatenate([silence(0.3), tone(1.0), silence(0.8), tone(1.0), silence(3.0)])
    lis = run(audio, turn_p=0.99, asr=FakeASR({1: "set a timer for", 2: "set a timer for ten minutes"}))
    assert [e.text for e in lis.history if e.kind == "turn_committed"] == ["set a timer for ten minutes"]


def test_incomplete_turn_commits_after_the_extension():
    lis = run(np.concatenate([silence(0.3), tone(1.0), silence(3.0)]), turn_p=0.1)
    c = next(e for e in lis.history if e.kind == "turn_committed")
    assert c.data["why"] == "timeout"
    assert c.t >= 0  # committed at ~2.2 s of silence
    assert c.audio_t == pytest.approx(1.3, abs=0.033)


def test_prosody_alone_waits_through_a_thinking_pause():
    # Smart Turn says done, but the words don't make a request: wait ``prosody_only_s`` before taking it
    audio = np.concatenate([silence(0.3), tone(1.0), silence(1.0), tone(1.0), silence(3.0)])
    lis = run(audio, turn_p=0.9, asr=FakeASR({1: "add a reminder too", 2: "add a reminder to pay the bill"}),
              text_complete=lambda t, acting: t.endswith("bill"))
    assert [e.text for e in lis.history if e.kind == "turn_committed"] == ["add a reminder to pay the bill"]


def test_short_noise_is_ignored():
    lis = run(np.concatenate([silence(0.3), tone(0.1), silence(1.0)]), onset_frames=1)
    assert "turn_committed" not in kinds(lis)
    assert any(e.kind == "ignored" and e.data["reason"] == "too short" for e in lis.history)


def test_acting_turns_are_interrupts_with_their_kind():
    c = turns.TurnClassifier(None)
    lis = run(np.concatenate([silence(0.3), tone(1.0), silence(1.0)]), asr=FakeASR(default="never mind"),
              classify=c.classify, acting=True)
    ev = next(e for e in lis.history if e.kind == "interrupt")
    assert ev.data["kind"] == "stop"
    assert lis.player.played[0][0] == "heard"  # acting: the onset is acknowledged


def test_background_talk_is_ignored_while_idle():
    c = turns.TurnClassifier(None)
    lis = run(np.concatenate([silence(0.3), tone(1.0), silence(1.0)]),
              asr=FakeASR(default="So I was talking to my brother about the game."), classify=c.classify)
    assert "request" not in kinds(lis) and "ignored" in kinds(lis)
    assert lis.player.played == []


def test_interrupt_phrases_are_complete_turns_while_acting():
    for t in ("Stop.", "Wait.", "And also mute it.", "Actually, Lisbon."):
        assert turns.complete_request(t, acting=True), t
    assert not turns.complete_request("Wait.", acting=False)


# ----------------------------------------------------------------------------- streaming ASR

class FakeStream:
    def __init__(self, owner, on_partial) -> None:
        self.owner, self.on_partial, self.chunks, self.finish_ms = owner, on_partial, [], None
        self.state = "open"

    def feed(self, samples) -> None:
        assert self.state == "open"
        self.chunks.append(np.asarray(samples))
        if self.on_partial and len(self.chunks) % 20 == 0:
            self.on_partial("partial text")

    def finish(self) -> str:
        assert self.state == "open"
        self.state, self.finish_ms = "finished", 5.0
        return self.owner.transcribe_fed(np.concatenate(self.chunks))

    def abort(self) -> None:
        self.state = "aborted"


class FakeStreamASR(FakeASR):
    def __init__(self, *a, **k) -> None:
        super().__init__(*a, **k)
        self.streams: list[FakeStream] = []
        self.span_calls = 0

    def transcribe(self, audio) -> str:
        self.span_calls += 1
        return super().transcribe(audio)

    def transcribe_fed(self, audio) -> str:
        return super().transcribe(audio)

    def open_stream(self, on_partial=None) -> FakeStream:
        self.streams.append(FakeStream(self, on_partial))
        return self.streams[-1]


def test_streaming_asr_gets_the_audio_as_it_arrives_and_finishes_once():
    asr = FakeStreamASR()
    lis = run(np.concatenate([silence(0.5), tone(1.0), silence(1.0)]), asr=asr)
    c = next(e for e in lis.history if e.kind == "turn_committed")
    assert c.text == "open notes" and c.data["streamed"] and c.data["finish_ms"] == 5.0
    assert asr.span_calls == 0 and len(asr.streams) == 1 and asr.streams[0].state == "finished"
    fed = np.concatenate(asr.streams[0].chunks)
    assert len(fed) >= SR * 1.0  # the preroll and the whole utterance, then two silent frames


def test_streaming_pause_reopens_with_the_whole_utterance():
    asr = FakeStreamASR({1: "open safari and", 2: "open safari and go to the news"})
    audio = np.concatenate([silence(0.3), tone(1.0), silence(0.9), tone(1.0), silence(3.0)])
    lis = run(audio, turn_p=0.1, asr=asr, text_complete=lambda t, acting: t.endswith("news"))
    assert [e.text for e in lis.history if e.kind == "turn_committed"] == ["open safari and go to the news"]
    assert len(asr.streams) == 2 and all(s.state == "finished" for s in asr.streams)
    # the second stream was refed the first second of speech, so its final covers the whole span
    assert int(round(float((np.abs(np.concatenate(asr.streams[1].chunks)) > 0.05).sum()) / SR)) == 2
    assert asr.span_calls == 0


def test_streaming_short_noise_leaves_no_stream_open():
    asr = FakeStreamASR()
    lis = run(np.concatenate([silence(0.3), tone(0.1), silence(1.0)]), asr=asr, onset_frames=1, decode_short=False)
    assert "turn_committed" not in kinds(lis) and asr.streams[0].state != "open"  # never left open


def test_streaming_decodes_a_short_word_and_drops_empty_noise():
    asr = FakeStreamASR(default="Stop.")
    lis = run(np.concatenate([silence(0.3), tone(0.1), silence(1.0)]), asr=asr, onset_frames=1)
    c = next(e for e in lis.history if e.kind == "turn_committed")
    assert c.text == "Stop." and c.data["short"] and all(s.state != "open" for s in asr.streams)
    asr = FakeStreamASR(default="")
    lis = run(np.concatenate([silence(0.3), tone(0.1), silence(1.0)]), asr=asr, onset_frames=1)
    assert any(e.kind == "ignored" and e.data.get("reason") == "no words" for e in lis.history)
    assert "request" not in kinds(lis) and "interrupt" not in kinds(lis)


def test_failed_early_finish_falls_back_to_a_span_decode():
    class Broken(FakeStream):
        def finish(self) -> str:
            self.state = "finished"
            raise RuntimeError("tinyasr: helper died")

    class BrokenASR(FakeStreamASR):
        def open_stream(self, on_partial=None):
            self.streams.append(Broken(self, on_partial))
            return self.streams[-1]

    asr = BrokenASR()
    lis = run(np.concatenate([silence(0.5), tone(1.0), silence(1.0)]), asr=asr)
    c = next(e for e in lis.history if e.kind == "turn_committed")
    assert c.text == "open notes" and asr.span_calls == 1
    assert not any(e.kind == "ignored" and e.data.get("reason") == "no words" for e in lis.history)


def test_stream_off_uses_span_decodes():
    asr = FakeStreamASR()
    run(np.concatenate([silence(0.5), tone(1.0), silence(1.0)]), asr=asr, stream=False)
    assert asr.streams == [] and asr.span_calls == 1


class FakeTinyStream:
    def __init__(self, log, sid, context, on_event) -> None:
        self.log, self.sid, self.on_event = log, sid, on_event
        log.append(("open", sid, tuple(context)))

    def feed(self, samples) -> None:
        self.log.append(("audio", self.sid, len(samples)))
        self.on_event(SimpleNamespace(kind="partial", text=" so far "))

    def finish(self, pad_ms=None):
        self.log.append(("finish", self.sid, pad_ms))
        return SimpleNamespace(text="Open notes.", error="", short_fix="")

    def close(self) -> None:
        self.log.append(("close", self.sid))


def test_tinyasr_streaming_adapter_uses_the_stream_api():
    from grounder_planner.speech import asr as A

    log: list[tuple] = []
    n = [0]

    def open_stream(context, on_event):
        n[0] += 1
        return FakeTinyStream(log, f"s{n[0]}", context, on_event)

    speech = SimpleNamespace(open_stream=open_stream, load=lambda: None, context_score=1.3, pad_ms=300)
    turn = SimpleNamespace(name="tinyasr-en-ru-uk", speech=speech, context=["Safari"], load=lambda: None,
                           set_context=lambda names: None, transcribe=lambda x: "span")
    ts = A.TinyASRStreaming(turn, pad_ms=300, recheck_short=False)
    parts: list[str] = []
    s1 = ts.open_stream(parts.append)
    s2 = ts.open_stream()
    for _ in range(5):
        s1.feed(np.zeros(512, dtype=np.float32))  # 2560 samples: one 2048 push, the rest at finish
    assert s1.finish() == "Open notes." and s1.finish_ms is not None
    s2.abort()
    assert [e[1] for e in log if e[0] == "open"] == ["s1", "s2"] and log[0][2] == ("Safari",)
    assert [e[2] for e in log if e[0] == "audio" and e[1] == "s1"] == [2048, 512]
    assert ("finish", "s1", 300) in log and ("close", "s2") in log
    assert parts == ["so far", "so far"]
    assert s1.finish() == ""


def test_short_turn_recheck_uses_a_keyword_session():
    from grounder_planner.speech import asr as A

    assert A.needs_recheck("") and A.needs_recheck("Cause...") and A.needs_recheck("Capsule.")
    assert not A.needs_recheck("Stop.") and not A.needs_recheck("Mm-hmm.") and not A.needs_recheck("No, no, stop.")
    assert not A.needs_recheck("You know, stop...") and not A.needs_recheck("Open Safari and go to the news.")
    opened: list = []

    class Turn:
        def __init__(self, text): self.text = text

        def feed(self, x): pass

        def finish(self, pad_ms=None): return SimpleNamespace(text=self.text, error="", short_fix="")

        def close(self): pass

    class Kw(Turn):
        def __init__(self, word):
            self.text, self.interrupts = "", ([SimpleNamespace(word=word)] if word else [])

    def speech_with(turn_text, kw_word):
        def open_stream(context=None, on_event=None, *, keywords=None):
            opened.append(keywords)
            return Kw(kw_word) if keywords is not None else Turn(turn_text)
        return SimpleNamespace(open_stream=open_stream)

    for t, w in [("Cause...", "pause"), ("Cance that?", "cancel"), ("Capsule...", "cancel"), ("Muse.", "mute")]:
        assert A.sounds_like(t, w), (t, w)
    for t, w in [("Go now", "no"), ("Not now", "no"), ("Music", "mute"), ("Open Notes", "no"), ("Go on", "no")]:
        assert not A.sounds_like(t, w), (t, w)
    for turn_text, kw, want in [("Cause...", "pause", "pause"), ("", "", ""), ("Stop.", "cancel", "Stop."),
                                ("Go now", "no", "Go now"), ("Open Notes", "no", "Open Notes"), ("", "stop", "stop"),
                                ("Open Safari and go to the news.", "stop", "Open Safari and go to the news.")]:
        opened.clear()
        turn = SimpleNamespace(name="t", speech=speech_with(turn_text, kw), context=[])
        s = A.TinyASRStreaming(turn).open_stream()
        s.feed(np.zeros(4096, dtype=np.float32))
        assert s.finish() == want, turn_text
        assert (opened[-1] is not None) == A.needs_recheck(turn_text)
        assert (s.short_fix.startswith("keyword:")) == (want != turn_text)


def test_dangling():
    assert L.dangling("open safari and")
    assert L.dangling("Set a timer for")
    assert L.dangling("Search for um")
    assert L.dangling("make a note that says,")
    assert not L.dangling("Turn the volume down to 30%.")
    assert not L.dangling("open notes")
    assert not L.dangling("Open my documents folder and find the text file...")
    assert L.dangling("Open Safari and...")


# ----------------------------------------------------------------------------- the classifier (rules)

IDLE = [
    ("Open Safari and go to the news.", "request"), ("what's the weather in Lisbon", "request"),
    ("make a note that says buy milk", "request"), ("Turn on dark mode please", "request"),
    ("So I was talking to my brother yesterday.", "other"), ("What a match that was, honestly.", "other"),
    ("You should open a window when it gets hot.", "other"), ("Hmm.", "other"), ("Wait.", "other"),
    ("What is the point of all this?", "other"), ("Stop.", "stop"),
]
ACTING = [
    ("stop", "stop"), ("Never mind.", "stop"), ("cancel that", "stop"), ("forget it", "stop"),
    ("Okay, that's enough.", "stop"), ("No no no, stop.", "stop"), ("Actually, don't bother.", "stop"),
    ("No, the other one.", "correction"), ("Not that, the blue one.", "correction"), ("Actually, Lisbon.", "correction"),
    ("Wait, no, I meant Notes.", "correction"), ("Oops, wrong one.", "correction"), ("open notes instead", "correction"),
    ("Wait.", "hold"), ("Hang on.", "hold"), ("One sec.", "hold"), ("Hold on a minute.", "hold"),
    ("And also mute it.", "addition"), ("Then make a note that says done.", "addition"), ("mute it too", "addition"),
    ("ok go on", "resume"), ("Mm-hmm.", "other"), ("No idea, ask your dad.", "other"), ("No, Lisbon.", "correction"),
]


@pytest.mark.parametrize("text,kind", IDLE)
def test_idle_rules(text, kind):
    v = turns.TurnClassifier(None).classify(text, acting=False)
    assert v.kind == kind, v


@pytest.mark.parametrize("text,kind", ACTING)
def test_acting_rules(text, kind):
    v = turns.TurnClassifier(None).classify(text, acting=True)
    assert v.kind == kind, v


def test_correction_words_keep_their_case_and_merge_into_the_request():
    v = turns.TurnClassifier(None).classify("Actually, Lisbon.", acting=True)
    assert v.text == "Lisbon"
    assert turns.merge_correction("what's the weather in Paris", v.text) == "what's the weather in Lisbon"


def test_idle_correction_right_after_a_request_redoes_it():
    c = turns.TurnClassifier(None)
    v = c.classify("Actually, Lisbon.", acting=False, request="what's the weather in Paris")
    assert v.kind == "request" and v.text == "what's the weather in Lisbon"
    assert c.classify("Actually, Lisbon.", acting=False).kind == "other"  # nothing to correct


def test_model_request_with_broadcast_words_is_not_for_us():
    class P:
        def chat(self, msgs, tools, thinking=False, **kw):
            return SimpleNamespace(content='{"kind": "request", "words": "check the show notes"}')

    v = turns.TurnClassifier(P()).classify("Check out the show notes for the links we mentioned today.", acting=False)
    assert v.kind == "other"


def test_model_failure_is_never_acted_on():
    class P:
        def chat(self, *a, **k):
            raise RuntimeError("connection refused")

    v = turns.TurnClassifier(P()).classify("could you sort of do the thing with the stuff", acting=True)
    assert v.kind == "other" and v.source == "e4b-failed"


# ----------------------------------------------------------------------------- the interrupt gate

@dataclass
class FakeSession:
    request: str = "open Safari and go to the news"
    goal: str = "Goal: open Safari and go to the news"
    reports: list[Any] = field(default_factory=list)
    trace: Any = field(default_factory=lambda: SimpleNamespace(write=lambda *a, **k: None))
    settings: Any = field(default_factory=lambda: SimpleNamespace(strict=False, splitter="rules"))
    sent: list[Any] = field(default_factory=list)
    cstate: Any = None

    def platform_key(self) -> str:
        return "desktop"

    async def _send_done(self, payload, result):
        self.sent.append(payload)
        result.done_args = {"result": payload}
        return "done"

    async def ask_user(self, result, question, why):
        self.sent.append({"blocked": question})
        return result


class FakeListener:
    def __init__(self) -> None:
        self.q: asyncio.Queue = asyncio.Queue()
        self.busy = False

    def subscribe(self):
        return self.q


def interrupt(kind: str, text: str = "", heard: str = ""):
    v = turns.Verdict(kind, text)  # type: ignore[arg-type]
    return L.ListenEvent("interrupt", 0.0, text, 1.0, {"kind": kind, "heard": heard or text, "verdict": v,
                                                       "speech_end_audio_t": 1.0})


def gate_run(events: list[Any], plan: list[Step], done=(), busy=False, hold_s=1.0):
    async def go():
        lis = FakeListener()
        lis.busy = busy
        g = interrupts.InterruptGate(lis, hold_s=hold_s)
        for e in events:
            lis.q.put_nowait(e)
        sess = FakeSession()
        res = SimpleNamespace(outcome="running", done_args=None)
        got = await g(sess, plan, list(done), res)
        return got, sess, res, g

    return asyncio.run(go())


def test_gate_passes_through_when_nobody_talks():
    plan = [Step("open", {"app": "Safari"})]
    got, sess, _, g = gate_run([], plan)
    assert got == plan and g.records == []


def test_gate_stop_ends_cleanly_with_what_was_done():
    from grounder_planner.assistant.session import StepReport

    async def go():
        lis = FakeListener()
        g = interrupts.InterruptGate(lis)
        lis.q.put_nowait(interrupt("stop", heard="never mind"))
        sess = FakeSession()
        sess.reports.append(StepReport({"type": "open", "args": {"app": "Safari"}}, ok=True, verified=True, path="rule"))
        res = SimpleNamespace(outcome="running", done_args=None)
        got = await g(sess, [Step("open", {"url": "news.google.com"})], [], res)
        return got, sess

    got, sess = asyncio.run(go())
    assert got.outcome == "done"
    assert sess.sent[-1]["blocked"].startswith("Stopped. Done: open Safari")


def test_gate_correction_replans_without_steps_already_done():
    done = [(Step("open", {"app": "Safari"}), None)]
    got, sess, _, g = gate_run([interrupt("correction", "the weather")], [Step("open", {"url": "x"})], done)
    assert sess.request == "open Safari and go to the weather"
    assert sess.goal == "Goal: open Safari and go to the weather"
    assert got and got[0].type == "open" and got[0].args != {"app": "Safari"}
    assert g.records[0].kind == "correction"


def test_gate_addition_appends_steps():
    plan = [Step("open", {"app": "Notes"})]
    got, sess, _, _ = gate_run([interrupt("addition", "turn on dark mode")], plan)
    assert got[0] is plan[0] and got[-1].type == "toggle"
    assert sess.request.endswith("and turn on dark mode")


def test_gate_hold_then_go_on_resumes_the_plan():
    plan = [Step("open", {"app": "Notes"})]
    got, _, _, g = gate_run([interrupt("hold"), interrupt("resume")], plan)
    assert got == plan and [r.kind for r in g.records] == ["hold", "resume"]


def test_gate_hold_without_a_word_stops():
    got, sess, _, _ = gate_run([interrupt("hold")], [Step("open", {"app": "Notes"})], hold_s=0.1)
    assert sess.sent and sess.sent[-1]["blocked"].startswith("Stopped")


def test_gate_not_for_me_resumes_at_once():
    plan = [Step("open", {"app": "Notes"})]
    got, _, _, g = gate_run([interrupt("other", heard="honey where are my keys")], plan)
    assert got == plan and g.records[0].kind == "other"


def test_session_without_a_hook_keeps_its_plan():
    from grounder_planner.assistant.session import VoiceSession

    plan = [Step("open", {"app": "Notes"})]
    got = asyncio.run(VoiceSession.interrupt_point(SimpleNamespace(), plan, [], None))  # type: ignore[arg-type]
    assert got is plan



def test_busy_drops_only_after_the_interrupt_is_queued():
    import threading

    async def go():
        lis = L.Listener(FakeASR())
        lis._loop = asyncio.get_running_loop()
        q = lis.subscribe()
        lis._pending(1)

        def classify_thread():
            lis._emit("interrupt", "", 0.0, kind="stop")
            lis._classified()

        th = threading.Thread(target=classify_thread)
        th.start()
        th.join()
        assert lis.busy and q.empty()  # the put hasn't run on the loop yet, so the gate must keep waiting
        await asyncio.sleep(0)
        assert not lis.busy and q.get_nowait().kind == "interrupt"

    asyncio.run(go())


def test_pending_count_is_safe_across_threads():
    import threading

    lis = L.Listener(FakeASR())

    def bump(d):
        for _ in range(20000):
            lis._pending(d)

    ts = [threading.Thread(target=bump, args=(d,)) for d in (1, -1, 1, -1)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert lis.pending_classify == 0



def test_stalled_helper_finish_releases_and_closes_the_stream_within_2s():
    import threading
    import time as _time

    from grounder_planner.speech import asr as A

    closed = threading.Event()

    class Stalled:
        def feed(self, x): pass

        def finish(self, pad_ms=None):
            raise TimeoutError("tinyasr helper: no final in 30 s")

        def close(self):
            closed.set()
            _time.sleep(30)  # the helper never answers the close either
            raise RuntimeError("never reached in time")

    speech = SimpleNamespace(open_stream=lambda context=None, on_event=None, **kw: Stalled())
    turn = SimpleNamespace(name="t", speech=speech, context=[])
    s = A.TinyASRStreaming(turn, recheck_short=False).open_stream()
    s.feed(np.zeros(4096, dtype=np.float32))
    t0 = _time.perf_counter()
    with pytest.raises(TimeoutError):
        s.finish()
    assert closed.is_set() and _time.perf_counter() - t0 < 3.0  # closed, and the close didn't hold us past ~2 s
    assert s.done and s.buf == [] and s.finish() == ""  # released: a second finish is a no-op
    s.abort()  # and abort after it doesn't touch the stream again


def test_close_quietly_swallows_errors():
    from grounder_planner.speech import asr as A

    class Bad:
        def close(self):
            raise OSError("broken pipe")

    A.close_quietly(Bad(), 0.5)
