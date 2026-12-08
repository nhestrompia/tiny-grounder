"""Unit tests for the latency benchmark's pure parts: argument building and the fail-closed lock check."""

import plistlib

from tools.latency_ax_bench import build_act_args, build_dump_args, console_locked


def ioreg_plist(locked: bool | None) -> bytes:
    entry = {} if locked is None else {"IOConsoleLocked": locked}
    return plistlib.dumps([entry])


def test_console_locked_fails_closed_on_garbage():
    assert console_locked(b"not a plist") is True
    assert console_locked(b"") is True


def test_console_locked_reads_the_key():
    assert console_locked(ioreg_plist(True)) is True
    assert console_locked(ioreg_plist(False)) is False
    # A missing key is uncertainty, and uncertainty fails closed.
    assert console_locked(ioreg_plist(None)) is True


def test_build_act_args_carries_full_identity_validation():
    args = build_act_args(
        42, "press", "ax3",
        {"tag": "AXCheckBox", "label": "Enable fixture mode", "bounds": [10.0, 20.0, 100.0, 24.0]},
        "walk-token",
    )
    assert args[:4] == ["--pid", "42", "--act", "press"]
    assert "--node" in args and args[args.index("--node") + 1] == "ax3"
    assert args[args.index("--expected-tag") + 1] == "AXCheckBox"
    assert args[args.index("--expected-label") + 1] == "Enable fixture mode"
    assert args[args.index("--expected-bounds") + 1] == "10.0,20.0,100.0,24.0"
    assert args[args.index("--cache-walk") + 1] == "walk-token"


def test_build_act_args_without_cache_walk_omits_the_flag():
    args = build_act_args(42, "press", "ax3", {"tag": "AXCheckBox", "label": "x", "bounds": [1, 2, 3, 4]})
    assert "--cache-walk" not in args
    # Both arms still get identical validation arguments.
    assert "--expected-bounds" in args and "--expected-label" in args


def test_build_act_args_skips_malformed_bounds():
    args = build_act_args(42, "press", "ax3", {"tag": "AXCheckBox", "label": "x", "bounds": [1, 2]})
    assert "--expected-bounds" not in args


def test_build_dump_args():
    assert build_dump_args(42) == ["--pid", "42"]
