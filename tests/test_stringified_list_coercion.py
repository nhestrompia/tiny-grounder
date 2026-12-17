"""Stringified-JSON list parameters coerce instead of crashing the composite file ops."""

from __future__ import annotations

from grounder_tool.server.actions import normalise_action


def test_select_files_stringified_names():
    out = normalise_action({"op": "select_files", "names": '["a.txt", "b.txt"]'})
    assert out["names"] == ["a.txt", "b.txt"]


def test_move_files_stringified_names():
    out = normalise_action({"op": "move_files", "names": '["a.txt"]', "destination": "out"})
    assert out["names"] == ["a.txt"]


def test_copy_files_stringified_names():
    out = normalise_action({"op": "copy_files", "names": '["x.txt", "y.txt"]', "destination": "d"})
    assert out["names"] == ["x.txt", "y.txt"]


def test_real_list_untouched():
    out = normalise_action({"op": "select_files", "names": ["real.txt"]})
    assert out["names"] == ["real.txt"]


def test_select_option_stringified_values():
    out = normalise_action({"op": "select_option", "ref": "r1:x", "values": '["Always"]'})
    assert out["values"] == ["Always"]
