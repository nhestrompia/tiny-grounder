import json
import sys
from pathlib import Path

from planner_fakes import FakeProvider
from grounder_planner.client import GrounderClient
from grounder_planner.providers.base import ProviderTurn, ToolCall
from grounder_planner.session import Limits, PlannerSession, Trace


async def run(cmd, turns, tmp_path, **limits):
    provider = FakeProvider(turns)
    async with GrounderClient(cmd) as client:
        trace = Trace(tmp_path / "trace.jsonl")
        result = await PlannerSession(client, provider, "Goal: test", "web", Limits(**limits), trace).run()
    events = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    return result, provider, events


async def test_discovers_tools_and_instructions(fake_server_cmd):
    async with GrounderClient(fake_server_cmd) as client:
        assert set(client.tools) == {"snapshot", "act", "read_rows", "done"}
        assert client.tools["act"].schema["properties"]["actions"]["type"] == "array"
        assert "Fake server" in client.instructions


async def test_happy_path_done(fake_server_cmd, tmp_path):
    turns = [("snapshot", {}), ("act", {"actions": [{"op": "click", "ref": "web-1:r1:n1"}]}),
             ("read_rows", {"collection": "Rows"}), ("done", {"result": {"answered": "b"}})]
    result, provider, events = await run(fake_server_cmd, turns, tmp_path)
    assert result.outcome == "done" and result.answer == "b" and result.calls == 4 and result.error_calls == 0
    assert result.first_dispatch_ms is not None and result.cached_tokens == 320 and result.cache_hit_rate == 0.8
    # The stable prefix is never rewritten: each prompt extends the previous one.
    for earlier, later in zip(provider.prompts, provider.prompts[1:]):
        assert later[: len(earlier)] == earlier
    assert "Fake server" in provider.prompts[0][0]["content"]
    kinds = [e["type"] for e in events]
    assert kinds[0] == "session_start" and kinds[-2:] == ["session_end", "transcript"] and kinds.count("call") == 4
    # the transcript event holds the full conversation: system, goal, then one assistant + tool message per call
    msgs = events[-1]["messages"]
    assert [m["role"] for m in msgs[:2]] == ["system", "user"] and sum(m["role"] == "tool" for m in msgs) == 4


async def test_stale_ref_goes_back_to_model(fake_server_cmd, tmp_path):
    turns = [("act", {"actions": [{"op": "click", "ref": "web-1:r0:n1"}]}), ("done", {"result": {"answered": "x"}})]
    result, provider, _ = await run(fake_server_cmd, turns, tmp_path)
    assert result.errors_by_code == {"stale_ref": 1}
    tool_msg = [m for m in provider.prompts[1] if m["role"] == "tool"][0]
    assert "stale_ref" in tool_msg["content"]


async def test_repeat_returns_previous_evidence_then_stops(fake_server_cmd, tmp_path):
    turns = [("snapshot", {}), ("snapshot", {}), ("snapshot", {}), ("done", {"result": {"answered": "x"}})]
    result, provider, events = await run(fake_server_cmd, turns, tmp_path)
    # reads are sent again; they stall only because the result is identical each time
    assert result.outcome == "stalled" and result.calls == 3 and result.repeats == 2
    repeat_reply = [m for m in provider.prompts[2] if m["role"] == "tool"][-1]["content"]
    assert repeat_reply.startswith("Repeated read") and '"kind": "snapshot"' in repeat_reply
    assert [e["type"] for e in events].count("repeat") == 2


async def test_same_call_in_new_state_is_not_a_repeat(fake_server_cmd, tmp_path):
    turns = [("snapshot", {}), ("act", {"actions": [{"op": "click", "ref": "web-1:r1:n1"}]}), ("snapshot", {}),
             ("done", {"result": {"answered": "x"}})]
    result, _, _ = await run(fake_server_cmd, turns, tmp_path)
    assert result.outcome == "done" and result.repeats == 0


async def test_turn_cap_and_nudge(fake_server_cmd, tmp_path):
    result, _, _ = await run(fake_server_cmd, [("snapshot", {}), ("read_rows", {"collection": "Rows"})] * 3, tmp_path, max_turns=2)
    assert result.outcome == "turn_cap" and result.turns == 2
    result, provider, _ = await run(fake_server_cmd, ["thinking out loud", "the answer is b"], tmp_path)
    assert result.outcome == "no_tool_call" and result.nudges == 1 and result.answer == "the answer is b"


async def test_invalid_and_unknown_calls_are_not_dispatched(fake_server_cmd, tmp_path):
    turns = [ProviderTurn("", [ToolCall("act", {}, invalid="arguments are not JSON")]), ("bash", {"cmd": "ls"}),
             ("done", {"result": {"answered": "x"}})]
    result, _, _ = await run(fake_server_cmd, turns, tmp_path)
    assert result.invalid_calls == 2 and result.calls == 1 and result.outcome == "done"


async def test_error_envelope_does_not_reset_state(fake_server_cmd, tmp_path):
    turns = [("snapshot", {}), ("read_rows", {"collection": "nope"}), ("snapshot", {}), ("done", {"result": {"answered": "x"}})]
    result, _, events = await run(fake_server_cmd, turns, tmp_path)
    # The second snapshot is in the same state as the first and returns the same receipt, so it is a repeat (a read
    # is sent again, then counted as a stall because nothing changed).
    assert result.repeats == 1 and [e["type"] for e in events].count("call") == 4


async def test_progress_between_repeats_resets_the_stall_count(fake_server_cmd, tmp_path):
    turns = [("snapshot", {}), ("snapshot", {}), ("act", {"actions": [{"op": "click", "ref": "web-1:r1:n1"}]}),
             ("snapshot", {}), ("snapshot", {}), ("done", {"result": {"answered": "x"}})]
    result, _, _ = await run(fake_server_cmd, turns, tmp_path)
    assert result.outcome == "done" and result.repeats == 2


async def test_history_window_stubs_old_receipts(fake_server_cmd, tmp_path):
    from grounder_planner.history import STUB_MARK

    turns = [("snapshot", {}), ("act", {"actions": [{"op": "click", "ref": "web-1:r1:n1"}]}), ("snapshot", {}),
             ("read_rows", {"collection": "Rows"}), ("done", {"result": {"answered": "b"}})]
    result, provider, events = await run(fake_server_cmd, turns, tmp_path, history_window=2, stub_chars=40)
    assert result.outcome == "done"
    last = provider.prompts[-1]
    tools = [m for m in last if m["role"] == "tool"]
    assert len(tools) == 4
    assert all(m["content"].endswith(STUB_MARK) and len(m["content"]) <= 40 + len(STUB_MARK) for m in tools[:2])
    assert not any(m["content"].endswith(STUB_MARK) for m in tools[2:])
    # every assistant call is still there with its arguments
    assert sum(len(m.get("tool_calls") or []) for m in last if m["role"] == "assistant") == 4
    start = events[0]
    assert start["history_window"] == 2 and {t["function"]["name"] for t in start["tool_schemas"]} >= {"snapshot", "done"}


VISION = [sys.executable, str(Path(__file__).parent / "fake_vision.py")]


async def test_changed_reads_do_not_stall(tmp_path):
    turns = [("snapshot", {}), ("snapshot", {}), ("snapshot", {}), ("done", {"result": {"completed": True}})]
    result, _, events = await run(VISION, turns, tmp_path)
    assert result.outcome == "done" and result.repeats == 0 and result.calls == 4


async def test_repeated_action_is_still_not_resent(fake_server_cmd, tmp_path):
    bad = ("act", {"actions": [{"op": "click", "ref": "web-1:r0:n1"}]})
    result, provider, _ = await run(fake_server_cmd, [bad, bad, bad, ("done", {"result": {"answered": "x"}})], tmp_path)
    assert result.calls == 1 and result.repeats == 2 and result.outcome == "stalled"
    assert [m for m in provider.prompts[2] if m["role"] == "tool"][-1]["content"].startswith("Repeated call")


async def test_text_only_screenshot_answered_with_ocr(tmp_path):
    from grounder_planner.session import SCREENSHOT_AS_OCR

    turns = [("screenshot", {"surface": "ax-app"}), ("done", {"result": {"completed": True}})]
    result, provider, events = await run(VISION, turns, tmp_path)
    reply = [m for m in provider.prompts[1] if m["role"] == "tool"][-1]["content"]
    assert reply.startswith(SCREENSHOT_AS_OCR) and "Flip Horizontal done" in reply and "image omitted" not in reply
    swap = [e for e in events if e["type"] == "screenshot_as_ocr"]
    assert swap and swap[0]["sent"] == {"surface": "ax-app"}
    assert [e.get("sent_as") for e in events if e["type"] == "call"][0] == "ocr"


async def test_text_only_screenshot_without_ocr_gets_a_note(tmp_path, monkeypatch):
    from grounder_planner.session import NO_SCREENSHOT

    monkeypatch.setenv("FAKE_NO_OCR", "1")
    turns = [("screenshot", {}), ("done", {"result": {"completed": True}})]
    result, provider, events = await run(VISION, turns, tmp_path)
    assert [m for m in provider.prompts[1] if m["role"] == "tool"][-1]["content"] == NO_SCREENSHOT
    assert result.calls == 1 and result.outcome == "done"


async def _plain_with_image_provider(tmp_path, **kw):
    """The plain arm with a provider that accepts images, as the Claude CLI provider does."""
    provider = FakeProvider([("screenshot", {"surface": "ax-app"}), ("done", {"result": {"completed": True}})])
    provider.accepts_images = True
    async with GrounderClient(VISION) as client:
        await PlannerSession(client, provider, "Goal: test", "desktop", Limits(), Trace(tmp_path / "t.jsonl"), **kw).run()
    events = [json.loads(line) for line in (tmp_path / "t.jsonl").read_text().splitlines()]
    return [e.get("sent_as") or e.get("name") for e in events if e["type"] == "call"]


async def test_plain_arm_with_the_claude_cli_provider_still_reads_screenshots_as_ocr(tmp_path):
    from grounder_planner.config import PlannerConfig
    from grounder_planner.providers.claude_cli import ClaudeCliProvider

    assert getattr(ClaudeCliProvider, "accepts_images", False) is True  # one flag name for both arms
    assert PlannerConfig().plain_images is False  # the plain arm's recorded data reads screenshots as text
    assert (await _plain_with_image_provider(tmp_path))[0] == "ocr"


async def test_plain_arm_sends_the_screenshot_only_when_the_config_opts_in(tmp_path):
    assert (await _plain_with_image_provider(tmp_path, images=True))[0] == "screenshot"
