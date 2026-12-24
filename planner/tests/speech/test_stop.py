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
