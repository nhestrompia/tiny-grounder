from __future__ import annotations

from pathlib import Path

from tools.replay_explore128_actions import read_act_errors, replay_all, replay_payload


def test_explore128_replay_covers_all_logged_stale_and_invalid_act_errors() -> None:
    import pytest

    if not Path("runs/webarena/explore128/logs").is_dir():
        pytest.skip("requires ignored runs/webarena/explore128 artifacts")
    rows = read_act_errors(Path("runs/webarena/explore128/logs"))
    assert len(rows) == 63
    assert sum(row.code == "stale_revision" for row in rows) == 33
    assert sum(row.code == "invalid_argument" for row in rows) == 30


def test_explore128_replay_accepts_current_shapes_with_exactly_one_correct_dispatch() -> None:
    import pytest

    if not Path("runs/webarena/explore128/logs").is_dir():
        pytest.skip("requires ignored runs/webarena/explore128 artifacts")
    rows = replay_all(Path("runs/webarena/explore128/logs"))
    assert len(rows) == 63
    assert all(row["accepted"] for row in rows)
    assert all(row["dispatches"] == 1 for row in rows)
    assert all(row["target_identity"] in {"exact_replacement", "none"} for row in rows)
    assert sum(row["re_resolved"] for row in rows) == sum(1 for row in rows if row["target_identity"] == "exact_replacement")


def test_replay_payload_still_rejects_malformed_shape_before_dispatch() -> None:
    out = replay_payload({"op": "click"})
    assert out["accepted"] is False
    assert out["dispatches"] == 0
    assert out["code"] == "invalid_argument"
