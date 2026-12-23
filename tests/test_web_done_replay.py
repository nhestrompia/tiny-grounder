"""Offline replay of recorded web attempts through the done checks (tools/web_done_replay.py).

The fixtures are page sequences and final done calls in the recorded grounder server-log format: real
passing attempts from development-set runs, plus synthetic failing attempts that reproduce the shapes the checks
catch. No browser or live benchmark is involved."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from web_done_replay import replay  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "web_done_replay"
EXPECTED_FAILING = {
    "synthetic_left_opened_item.json": "wrong_final_page",  # left the opened item for a search listing that lists it
    "synthetic_empty_success.json": "not_found_status",     # SUCCESS with an empty list
    "synthetic_absence_sentence.json": "not_found_status",  # SUCCESS with a sentence saying nothing exists
}
PASSING = sorted(path.name for path in FIXTURES.glob("pass_*.json"))


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name, kind", sorted(EXPECTED_FAILING.items()))
def test_checks_fire_at_the_final_done_of_failed_attempts(name, kind):
    result = replay(load(name))
    assert result.get("acknowledged") is False, result
    assert result["new_kinds"] == [kind], result


def test_enough_passing_attempts_are_replayed():
    assert len(PASSING) >= 8
    assert any(name.startswith("pass_compare_") for name in PASSING)


@pytest.mark.parametrize("name", PASSING)
def test_passing_attempts_get_no_new_block(name):
    fixture = load(name)
    result = replay(fixture)
    assert "error" not in result and "skipped" not in result, result
    blocking = [kind for kind in result["new_kinds"] if kind != "confirm_final_page"]
    assert blocking == [], result
    if "confirm_final_page" in result["new_kinds"]:
        # The one-time confirm is only for checked navigation outcomes; the second done is accepted unchanged.
        value = fixture["done"]["result"]["answered"]
        assert fixture["done"]["check"] is True and value.get("retrieved_data") is None
