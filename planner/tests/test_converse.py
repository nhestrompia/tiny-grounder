"""The session runner: per-turn hooks fire at the right point and the stop acknowledgement is recorded."""
from __future__ import annotations

import sys

import pytest

from grounder_planner.client import GrounderClient
from grounder_planner.converse import run_conversation
from grounder_planner.session import Limits, Trace
from test_conversation import FAKE_DESKTOP, PolicyProvider

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def spec(hooks):
    return {"id": "s", "location": "Downloads",
            "turns": [{"say": "Find my November hosting invoice."},
                      {"say": "Rename it November hosting expenses.", "hooks": hooks}]}


async def converse(tmp_path, hooks, check=None, provider=None):
    async with GrounderClient(FAKE_DESKTOP) as client:
        return await run_conversation(client, provider or PolicyProvider(), spec(hooks),
                                      limits=Limits(max_turns=12, max_wall_seconds=30),
                                      trace=Trace(tmp_path / "t.jsonl"), turn_check=check)


async def test_after_act_stop_hook_reports_delivered_rename(tmp_path):
    out = await converse(tmp_path, [{"when": "after_act", "count": 1, "action": "stop", "text": "Stop."}])
    first, second = out["turns"]
    assert first["report"]["outcome"] == "answered"
    assert second["hooks"][0]["fired"] and second["report"]["outcome"] == "stopped"
    assert second["report"]["stop"]["reobserved"]["state"] == "renamed"
    assert second["stop_ack"]["ack_latency_ms"] is not None


async def test_effects_only_after_act_waits_for_a_consequential_act(tmp_path):
    out = await converse(tmp_path, [{"when": "after_act", "count": 1, "effects": True, "action": "stop", "text": "Stop."}])
    second = out["turns"][1]
    assert second["hooks"][0]["fired"] and second["report"]["stop"]["reobserved"]["state"] == "renamed"
    out = await converse(tmp_path, [{"when": "after_act", "count": 2, "effects": True, "action": "stop", "text": "Stop."}])
    assert not out["turns"][1]["hooks"][0]["fired"]  # one rename is one effect; the hook never fires


async def test_after_tool_calls_stop_cancels_before_the_rename(tmp_path):
    out = await converse(tmp_path, [{"when": "after_tool_calls", "count": 1, "action": "stop", "text": "Stop."}])
    second = out["turns"][1]
    assert second["report"]["outcome"] == "stopped" and second["report"]["delivered"] == []


async def test_during_generation_stop_cancels_generation(tmp_path):
    out = await converse(tmp_path, [{"when": "during_generation", "step": 1, "delay_ms": 100, "action": "stop"}],
                         provider=PolicyProvider(delay=2.0))
    second = out["turns"][1]
    assert second["report"]["outcome"] == "stopped"
    assert second["stop_ack"].get("generation_cancelled") is True


async def test_turn_check_command_result_is_recorded(tmp_path):
    check = [sys.executable, "-c", "import json,sys; print(json.dumps({'passed': sys.argv[2] == '1'}))"]
    out = await converse(tmp_path, [], check=check)
    assert [t["passed"] for t in out["turns"]] == [False, True]


def test_voice_resolution_protects_new_names_and_maps_known_files():
    from types import SimpleNamespace

    from grounder_planner.voice import resolve_heard

    conv = SimpleNamespace(client=SimpleNamespace(labels={"r1": "Murmurdesk Invoice Nov 2026.pdf"}), refs={})
    r = resolve_heard("Rename it November hosting expenses.", conv)
    assert r.text == "Rename it November hosting expenses."
    r = resolve_heard("Open murmur desk invoice nov 2026 dot pdf", conv)
    assert "Murmurdesk Invoice Nov 2026.pdf" in r.text


def test_heard_new_names_are_put_in_sentence_case():
    from grounder_planner.voice import sentence_case_new_names
    assert sentence_case_new_names("Rename it November Hosting Expenses.") == "Rename it November hosting expenses."
    assert sentence_case_new_names("Rename it Q4 PDF Notes.") == "Rename it Q4 PDF Notes."  # capitals kept
    assert sentence_case_new_names("Rename it November hosting expenses.") == "Rename it November hosting expenses."
    assert sentence_case_new_names("Find my November Hosting Invoice.") == "Find my November Hosting Invoice."  # not a new name


def test_sentence_case_keeps_months_and_known_proper_nouns():
    from grounder_planner.voice import sentence_case_new_names
    assert sentence_case_new_names("Rename it Hosting Costs December.") == "Rename it Hosting costs December."
    known = ["Larchpoint Invoice Nov 2026.pdf"]
    assert sentence_case_new_names("Rename it Larchpoint Hosting Expenses.", known) == "Rename it Larchpoint hosting expenses."
    assert sentence_case_new_names("Rename it Old Larchpoint Bills.", known) == "Rename it Old Larchpoint bills."
