"""Tests for the persistent axdump helper transport against executable Python fakes.

The fakes mimic the real binary's two modes: one-shot (print the result JSON and exit) and `--stdio`
(handshake `{"protocol": 1}`, then one reply per newline-framed request). Behavior hooks are keyed on
marker tokens in the request arguments: "err" replies with a structured application error, "crash"
kills the process after the request arrives, "hang" never replies.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from grounder.extract.ax import AxdumpError
from grounder.extract.ax_process import AXHelper

FAKE = '''
import json, os, sys, time

def result_for(args):
    return {"elements": [], "pid": os.getpid()}

if "--stdio" in sys.argv:
    print(json.dumps({"protocol": 1}), flush=True)
    for line in sys.stdin:
        args = json.loads(line)
        if "hang" in args:
            time.sleep(60)
        if "crash" in args:
            os._exit(1)
        if "malformed" in args:
            print(json.dumps({"ok": True}), flush=True)
            continue
        if "err" in args:
            print(json.dumps({"ok": False, "code": 4, "error": "disabled: the target is disabled"}), flush=True)
        elif "--act" in args:
            print(json.dumps({"ok": True, "result": {"ok": True, "method": "AXPress", "pid": os.getpid()}}), flush=True)
        else:
            print(json.dumps({"ok": True, "result": result_for(args)}), flush=True)
else:
    print(json.dumps({"elements": [], "pid": os.getpid(), "oneshot": True}))
'''

OLD_FAKE = '''
import json, sys
if "--stdio" in sys.argv:
    sys.stderr.write("usage: axdump --pid <pid>")
    sys.exit(1)
print(json.dumps({"elements": [], "oneshot": True}))
'''


def write_fake(tmp_path: Path, body: str = FAKE) -> Path:
    path = tmp_path / "axdump-fake"
    path.write_text(f"#!{sys.executable}\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def helper(tmp_path: Path, body: str = FAKE) -> AXHelper:
    return AXHelper(write_fake(tmp_path, body), startup_timeout=2.0)


def test_successes_and_ordinary_errors_share_one_helper_process(tmp_path):
    h = helper(tmp_path)
    first = h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)
    second = h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)
    assert first["pid"] == second["pid"]

    with pytest.raises(AxdumpError) as err:
        h.run(["--app", "err"], binary=h.binary, timeout=5.0)
    assert err.value.returncode == 4
    assert "disabled" in str(err.value)

    # An ordinary structured application error keeps the helper alive.
    third = h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)
    assert third["pid"] == first["pid"]
    h.close()


def test_actions_use_the_same_persistent_process(tmp_path):
    h = helper(tmp_path)
    dumped = h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)
    acted = h.run(["--app", "Finder", "--act", "press", "--node", "ax1"], binary=h.binary, timeout=5.0)
    assert acted["method"] == "AXPress"
    assert acted["pid"] == dumped["pid"]
    h.close()


def test_crashed_read_falls_back_to_oneshot_and_recovers(tmp_path):
    h = helper(tmp_path)
    first = h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)

    recovered = h.run(["--app", "crash"], binary=h.binary, timeout=5.0)
    assert recovered["oneshot"] is True  # read-only fallback after the helper died mid-request

    restarted = h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)
    assert "oneshot" not in restarted
    assert restarted["pid"] != first["pid"]  # a fresh helper replaced the crashed one
    h.close()


def test_timed_out_action_is_never_replayed(tmp_path):
    h = helper(tmp_path)
    assert h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)["pid"]

    with pytest.raises(AxdumpError, match="action outcome unknown"):
        h.run(["--app", "hang", "--act", "press", "--node", "ax1"], binary=h.binary, timeout=0.5)

    # The next call spawns a recovered helper instead of reusing the hung one.
    restarted = h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)
    assert "oneshot" not in restarted
    h.close()


def test_timed_out_read_falls_back_without_mutation_concern(tmp_path):
    h = helper(tmp_path)
    result = h.run(["--app", "hang"], binary=h.binary, timeout=0.5)
    assert result["oneshot"] is True
    h.close()


def test_malformed_reply_after_dispatched_action_is_not_replayed(tmp_path):
    h = helper(tmp_path)
    assert h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)["pid"]

    # The reply frame is malformed after the action request was fully written: the action may already
    # have been performed, so the transport failure must surface as outcome-unknown, never a one-shot retry.
    with pytest.raises(AxdumpError, match="action outcome unknown"):
        h.run(["--app", "malformed", "--act", "press", "--node", "ax1"], binary=h.binary, timeout=5.0)

    restarted = h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)
    assert "oneshot" not in restarted
    h.close()


def test_malformed_reply_on_read_falls_back_to_oneshot(tmp_path):
    h = helper(tmp_path)
    result = h.run(["--app", "malformed"], binary=h.binary, timeout=5.0)
    assert result["oneshot"] is True
    h.close()


def test_old_binary_without_stdio_falls_back_to_oneshot(tmp_path):
    h = helper(tmp_path, OLD_FAKE)
    result = h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)
    assert result["oneshot"] is True
    h.close()


def test_detailed_run_returns_cache_metadata_without_changing_result(tmp_path):
    body = FAKE.replace(
        'print(json.dumps({"ok": True, "result": result_for(args)}), flush=True)',
        'print(json.dumps({"ok": True, "result": result_for(args), "cache": {"walk": "walk-1"}}), flush=True)',
    )
    h = helper(tmp_path, body)
    result, metadata = h.run_detailed(["--app", "Finder"], binary=h.binary, timeout=5.0)
    assert result["pid"]
    assert metadata == {"walk": "walk-1"}
    # The compatibility wrapper keeps returning only the result payload.
    assert h.run(["--app", "Finder"], binary=h.binary, timeout=5.0)["pid"] == result["pid"]
    h.close()
