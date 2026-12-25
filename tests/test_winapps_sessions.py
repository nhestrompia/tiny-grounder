"""Windows bench glue for the planner: agent resolution, VM memory sampling, the session runner's pure parts."""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from demo.winapps import bench, sessions
from demo.winapps import families as F
from demo.winapps.vm import VMConfig, helper_spec


def task_obj(task_id: str):
    return sessions.session_tasks()[task_id]


def test_resolve_agent_planner_and_claude():
    agent = bench.resolve_agent("planner:compact-e2b")
    assert (agent.kind, agent.model) == ("planner", "compact-e2b")
    assert bench.resolve_agent("claude:claude-haiku-5-5").kind == "claude"
    with pytest.raises(ValueError):
        bench.resolve_agent("planner:does-not-exist")


def test_rss_sampler_reads_the_last_line(monkeypatch):
    vm = VMConfig(host="h", key="k", known_hosts="kh")  # type: ignore[arg-type]
    outputs = iter([b"noise\n157286400\n", b"bad\n", b"104857600\n"])
    monkeypatch.setattr(bench, "remote_ps", lambda *a, **k: subprocess.CompletedProcess([], 0, next(outputs), b""))
    sampler = bench.WinVmRssSampler(vm)
    for _ in range(3):
        sampler.sample()
    assert sampler.record() == {"vm_tiny_grounder_peak_rss_mb": 150.0, "vm_rss_samples": 2}


def test_proxy_command_multi_turn_and_budget():
    task = SimpleNamespace(id="t", goal="g", max_calls=50)
    argv = bench.proxy_command("tiny-grounder", task, bench.REPO / "x.jsonl", 9000, multi_turn=True, max_calls=100)
    head = argv[: argv.index("--")]
    assert "--multi-turn" in head and head[head.index("--max-calls") + 1] == "100"
    assert "--multi-turn" not in bench.proxy_command("tiny-grounder", task, bench.REPO / "x.jsonl", 9000)


def test_helper_spec_passes_the_turn():
    args = helper_spec("check-turn", "wpf-ask-pick-rename-1", '{"asked": "?"}', 1)["command"]
    assert args[-4:] == ["--answer", '{"asked": "?"}', "--turn", "1"]
    assert "--turn" not in helper_spec("check", "x")["command"]


def test_runner_spec_hides_expectations():
    task = task_obj("wpf-correct-rename-2")
    spec = sessions.runner_spec(task)
    assert spec["platform"] == "windows"
    assert spec["turns"][0]["hooks"][0]["action"] == "say"
    assert "expect" not in json.dumps(spec)
    single = sessions.runner_spec(task_obj("wpf-abstain-missing-1"))
    assert [t["say"] for t in single["turns"]] == [task_obj("wpf-abstain-missing-1").goal]


def test_is_act_counts_only_successful_changes():
    assert sessions.is_act({"name": "act", "args": {"action": {"op": "rename", "ref": "u01:001", "name": "x"}}})
    assert not sessions.is_act({"name": "act", "args": {"action": {"op": "read_text"}}})
    assert not sessions.is_act({"name": "act", "is_error": True, "args": {"action": {"op": "rename"}}})
    assert not sessions.is_act({"name": "find", "args": {}})


def test_claude_session_command_and_lines():
    cmd = sessions.claude_command("claude-haiku-5-5", bench.REPO / "mcp.json")
    assert cmd[cmd.index("--input-format") + 1] == "stream-json" and "--replay-user-messages" in cmd
    assert cmd[cmd.index("--tools") + 1] == ""
    assert json.loads(sessions.user_line("Stop."))["message"]["content"][0]["text"] == "Stop."
    assert json.loads(sessions.interrupt_line(2))["request"] == {"subtype": "interrupt"}


def test_turn_answers_and_calls_from_proxy_log(tmp_path):
    log = tmp_path / "s.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in [
        {"type": "call", "n": 1, "name": "find", "args": {}},
        {"type": "turn_done", "turn": 0, "answer": '{"blocked": "Which one?"}'},
        {"type": "call", "n": 2, "name": "act", "args": {"action": {"op": "rename"}}},
    ]) + "\n")
    assert sessions.turn_answers(log) == [(0.0, '{"blocked": "Which one?"}')]
    assert [c["name"] for c in sessions.call_events(log)] == ["find", "act"]


@pytest.mark.parametrize("family", ["wpf-ask-pick-rename", "wpf-correct-rename", "wpf-stop-rename",
                                    "wpf-abstain-missing", "wpf-abstain-key"])
def test_scripted_policies_cover_every_turn(family):
    task = task_obj(f"{family}-1")
    for policy in ("correct", "wrong"):
        assert len(sessions.scripted_turns(policy, task)) == len(sessions.turns_of(task))


def test_session_families_are_dev():
    for family in F.SESSIONS:
        assert all(t.split == "dev" for t in sessions.session_tasks().values() if t.raw["family"] == family)


def test_voice_spec_turns_stop_hooks_into_the_stop_clip(tmp_path, monkeypatch):
    made = []
    monkeypatch.setattr(sessions, "synth_clip", lambda text, path, **k: (made.append((text, path.name)), path.write_bytes(b"")))
    spec = sessions.voice_spec(task_obj("wpf-stop-rename-1"), tmp_path)
    hook = spec["turns"][0]["hooks"][0]
    assert hook["action"] == "play" and hook["clip"] == sessions.STOP_CLIP and hook["when"] == "after_act"
    assert spec["turns"][0]["audio"] == "wpf-stop-rename-1-t0" and spec["platform"] == "windows"
    assert ("Stop.", "stop.wav") in made
    assert "expect" not in json.dumps(spec)
