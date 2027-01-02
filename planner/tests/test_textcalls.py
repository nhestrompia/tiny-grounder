"""Tool calls written as text (stock E2B on the plain arm) are recovered one at a time."""
from __future__ import annotations

import json

from planner_fakes import FakeProvider
from grounder_planner.client import GrounderClient
from grounder_planner.providers.base import ProviderTurn
from grounder_planner.session import Limits, PlannerSession, Trace
from grounder_planner.textcalls import parse_text_call

TOOLS = {
    "context": {"properties": {"goal": {}}, "required": ["goal"]},
    "open": {"properties": {"destination": {}}, "required": ["destination"]},
    "act": {"properties": {"action": {}, "actions": {}}},
    "snapshot": {"properties": {"surface": {}}},
    "done": {"properties": {"result": {}}, "required": ["result"]},
}
SEEN = ("context(goal='compute 128 + 256 using the graphical keypad in Calculator')\nopen({'app':'Calculator'})\n"
        "act(action=[{'op':'type','text':'128','replace':true}, {'op':'type','text'+'+','replace':true}])\n"
        "done(result={'completed': true})")


def test_first_call_only():
    call = parse_text_call(SEEN, TOOLS)
    assert call.name == "context" and call.arguments == {"goal": "compute 128 + 256 using the graphical keypad in Calculator"}


def test_positional_dict_maps_to_the_first_argument_or_the_whole_object():
    assert parse_text_call("open({'app':'Calculator'})", TOOLS).arguments == {"destination": {"app": "Calculator"}}
    act = parse_text_call("act({'actions': [{'op': 'key', 'chord': 'CMD+S'}]})", TOOLS)
    assert act.arguments == {"actions": [{"op": "key", "chord": "CMD+S"}]}


def test_json_literals_and_unknown_names():
    call = parse_text_call("I will call print(x) then done(result={'completed': true, 'note': null})", TOOLS)
    assert call.name == "done" and call.arguments == {"result": {"completed": True, "note": None}}


def test_a_malformed_first_call_is_not_skipped():
    # the act literal is broken ('text'+'+'): the planner must not jump to the later done
    assert parse_text_call("act(action=[{'op':'type','text'+'+'}])\ndone(result={'completed': true})", TOOLS) is None


def test_gemma_markup():
    text = '<|tool_call>call:open{destination:{app:<|"|>TextEdit<|"|>}}<tool_call|>'
    assert parse_text_call(text, TOOLS).arguments == {"destination": {"app": "TextEdit"}}


def test_nothing_is_evaluated():
    assert parse_text_call("snapshot(surface=__import__('os').getcwd())", TOOLS) is None


async def test_session_dispatches_a_recovered_call(fake_server_cmd, tmp_path):
    provider = FakeProvider([ProviderTurn("snapshot()\ndone(result={'answered': 'x'})"),
                             ProviderTurn('done(result={"answered": "b"})')])
    async with GrounderClient(fake_server_cmd) as client:
        result = await PlannerSession(client, provider, "Goal: test", "web", Limits(text_calls=True),
                                      Trace(tmp_path / "t.jsonl")).run()
    assert result.text_calls == 2 and result.calls == 2 and result.outcome == "done" and result.answer == "b"
    assistant = [m for m in provider.prompts[1] if m["role"] == "assistant"][0]
    assert assistant["content"] == "" and assistant["tool_calls"][0]["function"]["name"] == "snapshot"


async def test_off_by_default(fake_server_cmd, tmp_path):
    provider = FakeProvider([ProviderTurn("snapshot()"), ProviderTurn("snapshot()")])
    async with GrounderClient(fake_server_cmd) as client:
        result = await PlannerSession(client, provider, "Goal: test", "web", Limits(), Trace(tmp_path / "t.jsonl")).run()
    assert result.outcome == "no_tool_call" and result.calls == 0
