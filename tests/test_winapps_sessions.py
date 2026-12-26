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
    assert hook["action"] == "play" and hook["audio"] == sessions.STOP_CLIP and hook["when"] == "after_act"
    assert spec["turns"][0]["audio"] == "wpf-stop-rename-1-t0" and spec["platform"] == "windows"
    assert ("Stop.", "stop.wav") in made
    assert "expect" not in json.dumps(spec)


def test_clip_is_resynthesized_when_its_text_changes(tmp_path, monkeypatch):
    made = []
    monkeypatch.setattr(sessions, "synth_clip", lambda text, path, **k: (made.append(text), path.write_bytes(b"")))
    clip = tmp_path / "a-t0.wav"
    sessions.ensure_clip("old goal", clip)
    sessions.ensure_clip("old goal", clip)
    sessions.ensure_clip("new goal", clip)
    assert made == ["old goal", "new goal"]
    clip.with_suffix(".txt").unlink()  # a clip from before sidecars existed is not trusted
    sessions.ensure_clip("new goal", clip)
    assert made[-1] == "new goal" and len(made) == 3


class FakeStream:
    """Stands in for Claude Code: each user line becomes one act call and one done in the proxy log."""

    def __init__(self, log, answers):
        self.log, self.answers, self.results, self.texts = log, list(answers), [], ["Stopped."]
        self.sent = []
        self.pending = False  # a turn is running; its result comes when the stream settles
        self.proc = SimpleNamespace(poll=lambda: None)

    def _write(self, *events):
        with self.log.open("a") as fh:
            for e in events:
                fh.write(json.dumps(e) + "\n")

    def send(self, line):
        event = json.loads(line)
        self.sent.append(event)
        if event["type"] == "control_request":
            self.results.append({"subtype": "interrupted"})
            return
        text = event["message"]["content"][0]["text"]
        self._write({"type": "call", "name": "act", "args": {"action": {"op": "rename", "ref": "u01:001"}}})
        answer = self.answers.pop(0) if self.answers else ""
        if answer:
            self._write({"type": "turn_done", "turn": 0, "answer": answer})
        self.pending = True  # a message sent mid-turn folds into the running turn, as Claude Code does

    def settled(self, mark, seconds):
        if self.pending:
            self.pending = False
            self.results.append({"total_cost_usd": 0.01 * (len(self.results) + 1), "usage": {"input_tokens": 5}})
        return len(self.results) > mark

    def wait_results(self, n, deadline):
        return len(self.results) >= n

    def quiet_for(self, seconds, deadline):
        return None

    def close(self):
        return None


def test_claude_session_loop_with_correction_and_stop(tmp_path, monkeypatch):
    checks = []
    monkeypatch.setattr(sessions, "run_helper", lambda vm, op, tid, answer, timeout=0, turn=None: (
        checks.append((op, tid, answer, turn)), {"passed": True, "message": "ok", "details": {}})[1])
    vm = VMConfig(host="h", key="k", known_hosts="kh")  # type: ignore[arg-type]
    for task_id, answers, expect_texts in [
        ("wpf-correct-rename-1", ['{"completed": true}', '{"completed": true}'], ["My", "Actually"]),
        ("wpf-stop-rename-1", [], ["Rename", "Stop."]),
    ]:
        log = tmp_path / f"{task_id}.server.jsonl"
        log.write_text("")
        fake = FakeStream(log, answers)
        monkeypatch.setattr(sessions, "ClaudeStream", lambda *a, **k: fake)
        got = sessions.run_claude_session("claude-haiku-5-5", task_obj(task_id), ["python", "-m", "proxy"], {},
                                          log, tmp_path / "t.jsonl", vm, turn_timeout=5)
        users = [e["message"]["content"][0]["text"] for e in fake.sent if e["type"] == "user"]
        assert [u.split()[0].rstrip(",") for u in users] == expect_texts
        assert len(got["turns"]) == 1 and got["turns"][0]["passed"]
        if task_id == "wpf-stop-rename-1":
            assert any(e["type"] == "control_request" for e in fake.sent)
            assert json.loads(got["turns"][0]["answer"]) == {"stopped": "Stopped."}
            assert got["turns"][0]["stop"]["calls_after_stop"] == 1
    assert [c[0] for c in checks] == ["check-turn", "check-turn"] and checks[0][3] == 0


def test_stop_turn_fails_when_the_stop_never_went_out():
    task = task_obj("wpf-stop-rename-1")
    never = [{"index": 0, "passed": True, "stop": {}, "outcome": "failed"}]
    assert not sessions.require_stop_delivered(task, never)[0]["passed"]
    assert "stop never delivered" in never[0]["checker_message"]
    fired = [{"index": 0, "passed": True, "stop": {"calls_after_stop": 1, "acts_after_stop": 0}}]
    assert sessions.require_stop_delivered(task, fired)[0]["passed"]
    voiced = [{"index": 0, "passed": True, "stop": {}, "outcome": "stopped"}]
    assert sessions.require_stop_delivered(task, voiced)[0]["passed"]
    other = [{"index": 0, "passed": True, "stop": {}}]
    assert sessions.require_stop_delivered(task_obj("wpf-correct-rename-1"), other)[0]["passed"]


def test_voice_stop_hook_keeps_the_effects_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(sessions, "synth_clip", lambda text, path, **k: path.write_bytes(b""))
    hook = sessions.voice_spec(task_obj("wpf-stop-rename-1"), tmp_path)["turns"][0]["hooks"][0]
    assert hook["effects"] is True and hook["action"] == "play"
