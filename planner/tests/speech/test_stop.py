import threading
import time

import pytest

from grounder_planner.speech.base import StopController, is_stop_intent


@pytest.mark.parametrize("text", ["stop", "Stop.", "wait, stop", "Wait stop", "cancel", "No, cancel that", "stop stop stop",
                                  "Hold on, stop it now", "okay cancel", "please stop", "open mail no wait stop"])
def test_stop_phrases(text):
    assert is_stop_intent(text)


@pytest.mark.parametrize("text", ["", "Find the cancelled invoice", "Open the bus stop photo", "Stop the timer at 10 minutes",
                                  "cancel that meeting on Friday", "stop it from syncing", "Find my latest hosting invoice",
                                  "Actually, the one from November"])
def test_not_stop(text):
    assert not is_stop_intent(text)


def test_key_path_fires_once_and_acks():
    acks, heard = [], []
    ctl = StopController(on_ack=acks.append)
    ctl.add_listener(heard.append)
    assert ctl.key_event()
    assert not ctl.key_event()
    assert not ctl.observe_partial("stop")
    assert acks == ["key"] and len(heard) == 1
    assert ctl.stopped.is_set()
    ev = ctl.event
    assert ev.source == "key" and 0 <= ev.ack_latency_s < 0.1 and ev.ack_done_t >= ev.ack_t


def test_spoken_path_records_recognition_delay():
    ctl = StopController(on_ack=lambda src: None)
    assert not ctl.observe_partial("open the", t=1.0)
    assert ctl.observe_partial("open the, wait stop", t=2.25, spoken_t=2.0)
    assert ctl.event.source == "speech" and ctl.event.text == "open the, wait stop"
    assert ctl.event.recognition_delay_s == pytest.approx(0.25)
    assert not ctl.observe_partial("open the, wait stop.", t=2.5)  # later partials of the same stop do not refire


def test_reset_rearms():
    n = []
    ctl = StopController(on_ack=n.append)
    ctl.key_event()
    ctl.reset()
    assert not ctl.stopped.is_set() and ctl.event is None
    ctl.observe_partial("cancel")
    assert n == ["key", "speech"]


def test_concurrent_triggers_fire_exactly_once():
    acks = []
    ctl = StopController(on_ack=acks.append)
    barrier = threading.Barrier(8)

    def hit(i):
        barrier.wait()
        ctl.key_event() if i % 2 else ctl.observe_partial("stop")

    threads = [threading.Thread(target=hit, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(acks) == 1


def test_stop_does_not_wait_for_blocked_generation():
    """A generation step that holds a lock and never yields must not delay the ack or the stopped flag."""
    gen_lock = threading.Lock()
    release = threading.Event()
    generation_saw_stop = threading.Event()
    ctl = StopController(on_ack=lambda src: None)
    ctl.add_listener(lambda ev: None)

    def generation():
        with gen_lock:
            release.wait(5)  # a long, blocked model call
        if ctl.stopped.is_set():
            generation_saw_stop.set()  # the dispatcher checks this before acting

    th = threading.Thread(target=generation)
    th.start()
    time.sleep(0.02)
    t = time.perf_counter()
    assert ctl.key_event(t)
    elapsed = time.perf_counter() - t
    assert ctl.event.ack_latency_s < 0.1 and elapsed < 0.1
    assert gen_lock.locked()  # generation is still blocked; stop did not wait for it
    release.set()
    th.join()
    assert generation_saw_stop.is_set()


def test_failing_listener_does_not_block_others_and_is_recorded():
    seen = []

    def broken(ev):
        raise ValueError("listener broke")

    ctl = StopController(on_ack=lambda src: 1 / 0)
    ctl.add_listener(broken)
    ctl.add_listener(seen.append)
    assert ctl.key_event()
    assert len(seen) == 1 and ctl.event.ack_t is not None
    errors = {e.callback: e.error for e in ctl.listener_errors}
    assert isinstance(errors[broken.__qualname__], ValueError) and isinstance(errors["on_ack"], ZeroDivisionError)
    ctl.reset()
    assert ctl.listener_errors == []


def test_cancel_runs_before_a_slow_acknowledgement():
    order = []
    ctl = StopController(on_ack=lambda src: (time.sleep(0.2), order.append("ack")))
    ctl.add_listener(lambda ev: order.append(("cancel", ev.ack_t)))
    t = time.perf_counter()
    ctl.key_event(t)
    assert order[0] == ("cancel", None) and order[1] == "ack"  # cancel ran before the ack started
    ev = ctl.event
    assert ev.cancel_latency_s < 0.05  # the 200 ms earcon did not delay cancellation
    assert ev.cancel_done_t <= ev.ack_t <= ev.ack_done_t and ev.ack_latency_s < 0.05
    assert ev.ack_done_t - ev.ack_t >= 0.19


def test_configure_realtime():
    import sys

    from grounder_planner.speech import configure_realtime

    old = sys.getswitchinterval()
    try:
        configure_realtime()
        assert sys.getswitchinterval() == pytest.approx(0.001)
    finally:
        sys.setswitchinterval(old)


# -- spoken-stop hold ---------------------------------------------------------------------------

from grounder_planner.speech.base import StopHold, TranscriptEvent, simulate_spoken_stop  # noqa: E402


def test_trailing_the_is_not_a_stop():
    assert not is_stop_intent("Stop the")
    assert is_stop_intent("stop it") and is_stop_intent("stop that") and is_stop_intent("stop all")


def test_hold_zero_fires_on_first_stop_partial():
    h = StopHold(0.0)
    assert h.on_text("Stop.", 1.0) == "fire" and h.first_t == 1.0


def test_hold_drops_when_partial_grows_into_a_command():
    h = StopHold(0.3)
    assert h.on_text("Stop.", 1.0) == "hold"
    assert h.on_text("Stop the timer", 1.2) == "" and not h.pending


def test_hold_fires_on_repeat_final_and_release():
    h = StopHold(0.3)
    assert h.on_text("Stop.", 1.0) == "hold" and h.on_text("Stop, stop", 1.1) == "fire"
    h = StopHold(0.3)
    assert h.on_text("Cancel", 1.0, final=True) == "fire"
    h = StopHold(0.3)
    h.on_text("Stop.", 1.0)
    assert h.on_release() == "fire" and StopHold(0.3).on_release() == ""


def _evs(*pairs):
    return [TranscriptEvent("final" if k == "F" else "partial", text, t) for t, k, text in pairs]


def test_simulate_catches_stop_the_timer_with_a_long_enough_hold():
    evs = _evs((1.148, "P", "Stop"), (1.35, "P", "Stop the"), (1.671, "P", "Stop the timer"), (2.64, "F", "Stop the timer at 10 minutes"))
    assert simulate_spoken_stop(evs, 2.7, 0.0) == (1.148, 1.148, "partial")  # the false stop we have today
    t, first, why = simulate_spoken_stop(evs, 2.7, 0.15)
    assert why == "timeout" and t == pytest.approx(1.298)  # 150 ms is too short for Apple's partial spacing
    assert simulate_spoken_stop(evs, 2.7, 0.3) is None  # "Stop the" arrives within 300 ms and drops it


def test_simulate_release_and_timeout():
    evs = _evs((0.9, "P", "Stop."), (1.3, "P", "Stop."), (1.4, "F", "Stop."))
    assert simulate_spoken_stop(evs, 1.0, 0.3) == (1.0, 0.9, "release")  # released before the hold ran out
    assert simulate_spoken_stop(evs, 2.0, 0.3)[2] == "timeout"
    assert simulate_spoken_stop(evs, 2.0, 0.5) == (1.3, 0.9, "repeat")
    assert simulate_spoken_stop(_evs((0.5, "P", "Open mail")), 1.0, 0.3) is None


def test_controller_hold_fires_from_timer_and_keeps_trigger_time():
    acks = []
    ctl = StopController(on_ack=acks.append, speech_hold_s=0.05)
    t0 = time.perf_counter()
    assert not ctl.observe_partial("Stop.", t=t0)
    assert not ctl.stopped.is_set()
    assert ctl.stopped.wait(1.0)
    ev = ctl.event
    assert ev.fired_by == "timeout" and ev.trigger_t == t0 and ev.held_s >= 0.04 and acks == ["speech"]
    assert ev.ack_latency_s >= 0.04  # the hold counts against the acknowledgement target


def test_controller_hold_dropped_by_command_and_fired_by_release():
    ctl = StopController(speech_hold_s=0.2)
    ctl.observe_partial("Stop.")
    ctl.observe_partial("Stop the timer at 10")
    time.sleep(0.3)
    assert not ctl.stopped.is_set()  # it was a command, not a stop
    ctl.observe_partial("stop")
    assert ctl.ptt_released() and ctl.event.fired_by == "release" and ctl.event.held_s < 0.2
    ctl.reset()
    assert not ctl.ptt_released()  # nothing held


def test_controller_hold_repeat_and_key_stay_immediate():
    ctl = StopController(speech_hold_s=5.0)
    ctl.observe_partial("Stop.", t=1.0)
    assert ctl.observe_partial("Stop, stop", t=1.1) and ctl.event.fired_by == "repeat"
    assert ctl.event.held_s == pytest.approx(0.1)
    ctl.reset()
    ctl.observe_partial("Stop.")
    t = time.perf_counter()
    assert ctl.key_event(t) and ctl.event.source == "key" and ctl.event.ack_latency_s < 0.1
    time.sleep(0.01)
    assert ctl._timer is None  # the pending hold was cancelled with the stop


def test_bare_only_hold_fires_phrases_at_once():
    h = StopHold(0.3, bare_only=True)
    assert h.on_text("Wait, stop", 1.0) == "fire"
    h = StopHold(0.3, bare_only=True)
    assert h.on_text("Stop.", 1.0) == "hold"
    evs = _evs((1.148, "P", "Stop"), (1.35, "P", "Stop the"), (1.671, "P", "Stop the timer"))
    assert simulate_spoken_stop(evs, 2.7, 0.3, bare_only=True) is None
    assert simulate_spoken_stop(_evs((1.0, "P", "No, cancel that")), 2.0, 0.3, bare_only=True) == (1.0, 1.0, "partial")
    ctl = StopController(speech_hold_s=5.0, hold_bare_only=True)
    assert ctl.observe_partial("hold on, stop it now") and ctl.event.held_s == 0.0
