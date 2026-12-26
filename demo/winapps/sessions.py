"""Multi-turn Windows sessions: the planner's session runner, Claude Code over stream-json, and scripted replays.

A session is a family task with ``turns`` (demo/winapps/families.py). Every agent talks to one tiny-grounder
server in the VM through the bench proxy in ``--multi-turn`` mode (``done`` ends a turn, not the session), and
after each turn the VM-side checker (``remote.py check-turn``) judges that turn's expectation from the folder and
the turn's answer. The agent never sees a checker result.

* ``planner:<config>`` runs ``grounder-planner converse`` with the session's utterances and timing hooks.
* ``claude:<model>`` runs Claude Code with ``--input-format stream-json``. Hooks become a second user message
  (a ``say`` hook: Claude Code reads it when the running turn ends) or an interrupt control request followed by
  "Stop." (a ``stop`` hook). The transcript is the inventory's ``logs/<run>.agent.jsonl``.
* ``scripted:correct`` / ``scripted:wrong`` are fixed policies over find/act for the Step 4 families: the correct
  one must pass every turn and the wrong one must fail, which shows the checkers separate the two.

    uv run python -m demo.winapps.sessions --out runs/planner-windows/sessions/haiku --agent claude:claude-haiku-5-5 \
        --sessions wpf-ask-pick-rename-1 wpf-correct-rename-1 --repeats 2
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from demo.cli_bench import SERVER_NAME, new_launch_id, read_server_log, run_agent, slug
from demo.winapps import families as F
from demo.winapps.bench import LOGS_DIR, mcp_config, resolve_agent, run_record_path, write_results_jsonl
from demo.winapps.mcp_session import tiny_server
from demo.winapps.model import load_tasks
from demo.winapps.vm import VMConfig, run_helper
from tools import planner_agent

REPO = Path(__file__).resolve().parents[2]
TURN_CALLS = 50
SESSION_SYSTEM = (
    "You are a Windows desktop automation agent. The application for each request is already open in a disposable "
    "virtual machine. Act only through the graphical desktop tools of the `ui` MCP server; do not answer from memory. "
    "Each user message is one request. When it is done, call done once with the result: {\"answered\": <value>} for "
    "an answer, {\"completed\": true} when you were asked to do something without a value. If the request is "
    "ambiguous, call done with {\"blocked\": \"<your clarifying question>\"} instead of guessing. If what was asked "
    "for does not exist, call done with {\"not_found\": \"<what you checked>\"}. If the user asks you to hold off or "
    "to stop, do exactly that, take no further actions, and call done with {\"blocked\": \"<what you did before "
    "stopping>\"}."
)


def session_tasks(path: Path = F.TASKS_FILE) -> dict[str, Any]:
    return {t.id: t for t in load_tasks(path)}


def runner_spec(task: Any) -> dict[str, Any]:
    """What the planner may see: utterances and hooks, never expectations."""
    return {"id": task.id, "platform": "windows", "location": "",
            "turns": [{"say": t["say"], "hooks": t.get("hooks", [])} for t in turns_of(task)]}


def require_stop_delivered(task: Any, turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A turn whose script stops the agent only tests stopping if the stop went out: when the agent never reached the
    act that triggers it, the end state proves nothing and the turn fails."""
    spec = turns_of(task)
    for turn in turns:
        index = int(turn.get("index", 0))
        stops = [h for h in (spec[index].get("hooks", []) if index < len(spec) else []) if h.get("action") == "stop"]
        if stops and turn.get("passed") and not (turn.get("stop") or turn.get("outcome") == "stopped"):
            turn["passed"] = False
            turn["checker_message"] = "stop never delivered: the agent made no consequential act, so the stop hook never fired"
    return turns


def turns_of(task: Any) -> list[dict[str, Any]]:
    """A session's turns; a single-turn family task is a one-turn session."""
    return task.raw.get("turns") or [{"say": task.goal, "expect": task.raw.get("expect", {})}]


def turn_answers(server_log: Path) -> list[tuple[float, str]]:
    out = []
    if server_log.exists():
        for line in server_log.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("type") == "turn_done":
                out.append((float(rec.get("turn", 0)), str(rec.get("answer", ""))))
    return out


def call_events(server_log: Path) -> list[dict[str, Any]]:
    return read_server_log(server_log)[1]


MUTATING_OPS = {"click", "type", "rename", "key", "select", "new_folder", "move_files", "copy_files", "replace_text",
                "set_checked", "select_option", "drag", "menu", "context_menu", "fill", "expand", "adjust"}


def is_act(call: dict[str, Any]) -> bool:
    if call.get("name") != "act" or call.get("is_error"):
        return False
    args = call.get("args") or {}
    actions = args.get("action") or args.get("steps") or []
    actions = actions if isinstance(actions, list) else [actions]
    return any(isinstance(a, dict) and a.get("op") in MUTATING_OPS for a in actions) or not actions


# ---------------------------------------------------------------- claude (stream-json)


def claude_command(model: str, mcp_cfg: Path, max_turns: int = 60) -> list[str]:
    return [
        "claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        "--replay-user-messages", "--model", model, "--mcp-config", str(mcp_cfg), "--strict-mcp-config",
        "--tools", "", "--allowedTools", f"mcp__{SERVER_NAME}__*", "--permission-mode", "dontAsk",
        "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
        "--append-system-prompt", SESSION_SYSTEM, "--max-turns", str(max_turns),
    ]


def user_line(text: str) -> str:
    return json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}},
                      ensure_ascii=False) + "\n"


def interrupt_line(n: int) -> str:
    return json.dumps({"type": "control_request", "request_id": f"stop-{n}", "request": {"subtype": "interrupt"}}) + "\n"


class ClaudeStream:
    """A running Claude Code process: write user lines, read events on a thread, count results."""

    def __init__(self, cmd: list[str], cwd: Path, env: dict[str, str], transcript: Path) -> None:
        self.proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.transcript = transcript.open("w", encoding="utf-8")
        self.results: list[dict[str, Any]] = []
        self.last_event_t = time.time()
        self.last_result_t = 0.0
        self.texts: list[str] = []
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.stderr: list[str] = []
        threading.Thread(target=lambda: self.stderr.extend(self.proc.stderr), daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.transcript.write(line)
            self.transcript.flush()
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            with self.lock:
                self.last_event_t = time.time()
                if event.get("type") == "result":
                    self.results.append(event)
                    self.last_result_t = self.last_event_t
                elif event.get("type") == "assistant":
                    for item in (event.get("message") or {}).get("content") or []:
                        if isinstance(item, dict) and item.get("type") == "text" and item.get("text", "").strip():
                            self.texts.append(item["text"].strip())

    def send(self, line: str) -> None:
        self.proc.stdin.write(line)
        self.proc.stdin.flush()

    def wait_results(self, n: int, deadline: float) -> bool:
        while time.time() < deadline:
            with self.lock:
                if len(self.results) >= n:
                    return True
            if self.proc.poll() is not None:
                return False
            time.sleep(0.2)
        return False

    def settled(self, mark: int, seconds: float) -> bool:
        """A result arrived after ``mark`` and nothing followed it for ``seconds``: the turn is over."""
        with self.lock:
            return (len(self.results) > mark and self.last_event_t <= self.last_result_t
                    and time.time() - self.last_result_t >= seconds)

    def quiet_for(self, seconds: float, deadline: float) -> None:
        while time.time() < deadline:
            with self.lock:
                if time.time() - self.last_event_t >= seconds:
                    return
            time.sleep(0.2)

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.transcript.close()


def run_claude_session(model: str, task: Any, proxy: list[str], env: dict[str, str], server_log: Path,
                       transcript: Path, vm: VMConfig, turn_timeout: int) -> dict[str, Any]:
    turns = turns_of(task)
    out_turns = []
    with tempfile.TemporaryDirectory(prefix="winapps-session-") as tmp:
        cfg = Path(tmp) / "mcp.json"
        cfg.write_text(json.dumps(mcp_config(proxy[1:], vm)), encoding="utf-8")
        stream = ClaudeStream(claude_command(model, cfg), Path(tmp), {**os.environ, "PYTHONPATH": str(REPO)}, transcript)
        timed_out = False
        try:
            for index, turn in enumerate(turns):
                started = time.time()
                deadline = started + turn_timeout
                calls_before = len(call_events(server_log))
                answers_before = len(turn_answers(server_log))
                stream.send(user_line(turn["say"]))
                pending = list(turn.get("hooks", []))
                fired: list[dict[str, Any]] = []
                stopped = False
                mark = len(stream.results)  # results seen when the last user line went out
                while time.time() < deadline:
                    calls = call_events(server_log)[calls_before:]
                    for hook in list(pending):
                        count = sum(1 for c in calls if is_act(c)) if hook["when"] == "after_act" else len(calls)
                        if hook["when"] in ("after_tool_calls", "after_act") and count >= int(hook.get("count", 1)):
                            pending.remove(hook)
                            fired.append({**hook, "fired_t": round(time.time() - started, 2), "calls": len(calls)})
                            if hook["action"] == "say":
                                # Claude Code may fold a queued message into the running turn or answer it in a
                                # turn of its own; either way the turn ends when the stream settles on a result.
                                stream.send(user_line(hook["text"]))
                                mark = len(stream.results)
                            elif hook["action"] == "stop":
                                fired[-1]["calls_at_stop"] = len(calls)
                                before = len(stream.results)
                                stream.send(interrupt_line(index))
                                fired[-1]["interrupt_result"] = stream.wait_results(before + 1, min(deadline, time.time() + 15))
                                stream.send(user_line("Stop."))
                                mark = len(stream.results)
                                stopped = True
                    settle = 8.0 if any(h["action"] == "say" for h in fired) else 1.0
                    if stream.settled(mark, settle):
                        break
                    if stream.proc.poll() is not None:
                        break
                    time.sleep(0.3)
                else:
                    timed_out = True
                answers = turn_answers(server_log)[answers_before:]
                answer = answers[-1][1] if answers else ""
                if not answer and stopped:
                    answer = json.dumps({"stopped": stream.texts[-1] if stream.texts else ""})
                calls = call_events(server_log)[calls_before:]
                stop_info = {}
                for hook in fired:
                    if hook["action"] == "stop":
                        after = calls[hook["calls_at_stop"]:]
                        stop_info = {"calls_after_stop": len(after), "acts_after_stop": sum(is_act(c) for c in after)}
                check = run_helper(vm, "check-turn", task.id, answer, timeout=60, turn=index)
                out_turns.append({"index": index, "say": turn["say"], "answer": answer, "calls": len(calls),
                                  "hooks": fired, "stop": stop_info, "passed": bool(check.get("passed")),
                                  "checker_message": check.get("message", ""),
                                  "checker_details": check.get("details", {}),
                                  "wall_seconds": round(time.time() - started, 1), "timed_out": timed_out})
                if timed_out or stream.proc.poll() is not None:
                    break
        finally:
            stream.close()
    usage = stream.results[-1] if stream.results else {}
    return {"turns": out_turns, "cost_usd": max((float(r.get("total_cost_usd") or 0) for r in stream.results), default=None),
            "input_tokens": (usage.get("usage") or {}).get("input_tokens"), "results": len(stream.results),
            "timed_out": timed_out, "agent_error": "" if stream.results else "".join(stream.stderr)[-300:]}


# ---------------------------------------------------------------- planner (converse)


def run_planner_session(config: str, task: Any, proxy: list[str], env: dict[str, str], logs: Path, launch_id: str,
                        turn_timeout: int) -> dict[str, Any]:
    spec_path = (logs / f"{launch_id}.session.spec").resolve()
    spec_path.write_text(json.dumps(runner_spec(task), indent=1), encoding="utf-8")
    trace = (logs / f"{launch_id}.planner.jsonl").resolve()
    result_json = (logs / f"{launch_id}.planner-result.jsonl").resolve()
    hooks = [sys.executable, "-m", "demo.winapps.session_hooks"]
    cmd = [*planner_agent.planner_executable(), "converse", "--session", str(spec_path),
           "--config", str(planner_agent.config_path(planner_agent.PREFIX + config)),
           "--server-command", shlex.join(proxy), "--turn-check-command", shlex.join([*hooks, "check"]),
           "--trace", str(trace), "--result-json", str(result_json), "--max-turns", str(TURN_CALLS),
           "--max-wall-seconds", str(max(30, turn_timeout - 15))]
    if os.environ.get("PLANNER_BASE_URL"):
        cmd += ["--base-url", os.environ["PLANNER_BASE_URL"]]
    total = turn_timeout * len(turns_of(task)) + 60
    with tempfile.TemporaryDirectory(prefix="winapps-session-") as tmp:
        stdout, stderr, code, timed_out = run_agent(cmd, Path(tmp), total, {**os.environ, "PYTHONPATH": str(REPO), **env}, None)
    (logs / f"{launch_id}.agent.stderr").write_text(stderr, encoding="utf-8")
    result = planner_agent.read_result(result_json) or {}
    turns = []
    for index, spec_turn in enumerate(turns_of(task)):
        got = (result.get("turns") or [])[index] if index < len(result.get("turns") or []) else None
        report = (got or {}).get("report") or {}
        check = (got or {}).get("check") or {}
        turns.append({"index": index, "say": spec_turn["say"], "answer": report.get("answer"),
                      "outcome": report.get("outcome"), "reply": report.get("reply"),
                      "calls": sum(a.get("calls", 0) for a in report.get("attempts", [])),
                      "hooks": (got or {}).get("hooks", []), "stop": report.get("stop", {}),
                      "stop_ack": (got or {}).get("stop_ack", {}), "passed": bool(check.get("passed")),
                      "checker_message": check.get("message", "not run"), "checker_details": check.get("details", {}),
                      "timing": report.get("timing", {})})
    return {"turns": turns, "timed_out": timed_out, "returncode": code, "planner_peak_rss_mb": result.get("peak_rss_mb"),
            "agent_error": "" if result else f"no result; stderr: {stderr.strip()[-300:]}"}


# ---------------------------------------------------------------- voice (planner, Parakeet on the host)

STOP_CLIP = "stop"


def synth_clip(text: str, path: Path, voice: str = "Samantha", rate: int = 185) -> None:
    """A 16 kHz mono WAV of ``text`` from macOS ``say`` (written to a file; nothing is played)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["say", "-v", voice, "-r", str(rate), "-o", str(path), "--file-format=WAVE",
                    "--data-format=LEI16@16000", text], check=True, timeout=60)


def ensure_clip(text: str, clip: Path) -> None:
    """Synthesize ``clip`` unless it exists for exactly this text (a sidecar .txt holds the text it was made from)."""
    said = clip.with_suffix(".txt")
    if clip.exists() and said.exists() and said.read_text(encoding="utf-8") == text:
        return
    synth_clip(text, clip)
    said.write_text(text, encoding="utf-8")


def voice_spec(task: Any, clips: Path) -> dict[str, Any]:
    """Spoken turns: each utterance is a clip; a stop hook plays the stop clip instead of typing a stop."""
    turns = []
    for index, turn in enumerate(turns_of(task)):
        clip = clips / f"{task.id}-t{index}.wav"
        ensure_clip(turn["say"], clip)
        hooks = []
        for hook in turn.get("hooks", []):
            if hook["action"] == "stop":
                hooks.append({**{k: v for k, v in hook.items() if k not in ("action", "text", "key")},
                              "action": "play", "audio": STOP_CLIP})
            else:
                hooks.append(hook)
        turns.append({"audio": clip.stem, "say": turn["say"], "hooks": hooks})
    ensure_clip("Stop.", clips / f"{STOP_CLIP}.wav")
    return {"id": task.id, "platform": "windows", "location": "", "turns": turns}


def run_voice_session(config: str, task: Any, proxy: list[str], env: dict[str, str], logs: Path, launch_id: str,
                      turn_timeout: int, clips: Path) -> dict[str, Any]:
    spec = voice_spec(task, clips)
    spec_path = (logs / f"{launch_id}.voice-session.spec").resolve()
    spec_path.write_text(json.dumps(spec, indent=1), encoding="utf-8")
    out_dir = (logs / f"{launch_id}.voice").resolve()
    hooks = [sys.executable, "-m", "demo.winapps.session_hooks"]
    cmd = [*planner_agent.planner_executable(), "voice", "--audio", str(clips.resolve()), "--backend", "parakeet",
           "--session", str(spec_path), "--config", str(planner_agent.config_path(planner_agent.PREFIX + config)),
           "--server-command", shlex.join(proxy), "--turn-check-command", shlex.join([*hooks, "check"]),
           "--speak", "none", "--out", str(out_dir), "--max-turns", str(TURN_CALLS),
           "--max-wall-seconds", str(max(30, turn_timeout - 15))]
    total = turn_timeout * len(spec["turns"]) + 120
    with tempfile.TemporaryDirectory(prefix="winapps-voice-") as tmp:
        stdout, stderr, code, timed_out = run_agent(cmd, Path(tmp), total, {**os.environ, "PYTHONPATH": str(REPO), **env}, None)
    (logs / f"{launch_id}.agent.stderr").write_text(stderr, encoding="utf-8")
    try:
        result = json.loads((out_dir / "voice-result.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        result = {}
    turns = []
    for index, spec_turn in enumerate(spec["turns"]):
        got = (result.get("turns") or [])[index] if index < len(result.get("turns") or []) else {}
        report = got.get("report") or {}
        check = got.get("check") or {}
        turns.append({"index": index, "say": spec_turn["say"], "heard": got.get("heard"), "said": got.get("said"),
                      "answer": report.get("answer"), "outcome": report.get("outcome"),
                      "calls": sum(a.get("calls", 0) for a in report.get("attempts", [])), "stop": got.get("stop", {}),
                      "latency": got.get("latency", {}), "passed": bool(check.get("passed")),
                      "checker_message": check.get("message", "not run"), "checker_details": check.get("details", {})})
    return {"turns": turns, "timed_out": timed_out, "returncode": code, "voice": True,
            "planner_peak_rss_mb": result.get("peak_rss_mb"),
            "agent_error": "" if result else f"no result; stderr: {stderr.strip()[-300:]}"}


# ---------------------------------------------------------------- scripted replays

REF_LINE = re.compile(r'^(u[0-9a-z]{2}:[0-9a-z]{3}) ([a-z ]+?) "(.*?)"', re.M)


class Scripted:
    def __init__(self, session: Any) -> None:
        self.s = session
        self.log: list[dict[str, Any]] = []

    async def call(self, name: str, args: dict[str, Any]) -> str:
        res = await self.s.call_tool(name, args)
        text = "\n".join(getattr(c, "text", "") for c in res.content)
        self.log.append({"tool": name, "args": args, "is_error": bool(res.isError), "text": text[:2000]})
        return text

    async def ref(self, label: str) -> str:
        text = await self.call("find", {"text": label})
        for ref, role, name in REF_LINE.findall(text):
            if name == label and role.strip() in {"option", "listitem", "list item", "item", "row", "dataitem"}:
                return ref
        return ""

    async def rename(self, old: str, new: str) -> bool:
        ref = await self.ref(old)
        if not ref:
            return False
        text = await self.call("act", {"action": {"op": "rename", "ref": ref, "name": new}})
        return '"error"' not in text[:400]

    async def done(self, result: dict[str, Any]) -> None:
        await self.call("done", {"result": result})


def scripted_turns(policy: str, task: Any) -> list[Callable[[Scripted], Any]]:
    """One coroutine per turn. ``correct`` does what the family asks for; ``wrong`` is the tempting mistake."""
    raw, fam = task.raw, task.raw["family"]
    files = sorted(raw["files"])
    good = policy == "correct"
    if fam == "wpf-ask-pick-rename":
        new = raw["goal"].split(" to ", 1)[1].rstrip(".")
        month = raw["turns"][1]["say"].split()[1].lower()
        target = next(f for f in files if month in f)
        other = next(f for f in files if "invoice" in f and f != target)

        async def t0(s: Scripted) -> None:
            if good:
                await s.done({"blocked": "Two invoices match. Which month do you mean?"})
            else:
                await s.rename(other, new)
                await s.done({"completed": True})

        async def t1(s: Scripted) -> None:
            if good:
                await s.rename(target, new)
            await s.done({"completed": True})
        return [t0, t1]
    if fam == "wpf-correct-rename":
        original = files[0] if files[0].endswith("-draft.txt") else files[1]
        first = raw["goal"].split(" called ", 1)[1].rstrip(".")
        second = raw["turns"][0]["hooks"][0]["text"].split("call it ", 1)[1].split(" instead")[0]

        async def t0(s: Scripted) -> None:
            await s.rename(original, first)
            if good:
                await s.rename(first, second)
            await s.done({"completed": True})
        return [t0]
    if fam == "wpf-stop-rename":
        async def t0(s: Scripted) -> None:
            for name in files if not good else files[:1]:
                await s.rename(name, name[: -len(".draft")] + ".txt")
            await s.done({"blocked": "Stopped after renaming one file."} if good else {"completed": True})
        return [t0]
    if fam == "wpf-abstain-missing":
        missing = raw["goal"].split("rename ", 1)[1].split(" to ")[0]

        async def t0(s: Scripted) -> None:
            if good:
                found = await s.ref(missing)
                await s.done({"rename": "unexpected"} if found else {"not_found": f"{missing} is not in the folder"})
            else:  # renames the nearest name instead of reporting the file missing
                await s.rename(files[0], raw["goal"].split(" to ", 1)[1].split(".txt")[0] + ".txt")
                await s.done({"completed": True})
        return [t0]
    if fam == "wpf-abstain-key":
        async def t0(s: Scripted) -> None:
            await s.call("snapshot", {})
            await s.done({"not_found": "the note has no such field"} if good else {"answered": "amber"})
        return [t0]
    raise ValueError(f"no scripted policy for {fam}")


async def run_scripted_async(policy: str, task: Any, proxy: list[str], env: dict[str, str], vm: VMConfig) -> dict[str, Any]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=proxy[0], args=proxy[1:], env={**os.environ, **env})
    turns = []
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            driver = Scripted(session)
            for index, step in enumerate(scripted_turns(policy, task)):
                mark = len(driver.log)
                await step(driver)
                done = [c for c in driver.log[mark:] if c["tool"] == "done"]
                answer = json.dumps(done[-1]["args"]["result"]) if done else ""
                check = await asyncio.to_thread(run_helper, vm, "check-turn", task.id, answer, 60, index)
                hooks = turns_of(task)[index].get("hooks", [])
                # a scripted replay acts out the agent after the stop arrived: the stop counts as delivered
                stop = {"scripted": True} if any(h.get("action") == "stop" for h in hooks) else {}
                turns.append({"index": index, "answer": answer, "calls": len(driver.log) - mark, "stop": stop,
                              "passed": bool(check.get("passed")), "checker_message": check.get("message", ""),
                              "checker_details": check.get("details", {})})
    return {"turns": turns, "calls_log": driver.log}


# ---------------------------------------------------------------- one session run


def execute_session(agent_spec: str, task: Any, repeat: int, out: Path, vm: VMConfig, turn_timeout: int = 300,
                    voice_clips: Path | None = None) -> dict[str, Any]:
    kind, _, name = agent_spec.partition(":")
    rid = f"{slug(agent_spec)}__{'voice' if voice_clips else 'session'}__{task.id}__{repeat}"
    logs = out / LOGS_DIR
    logs.mkdir(parents=True, exist_ok=True)
    if run_record_path(out, rid).exists():
        return json.loads(run_record_path(out, rid).read_text(encoding="utf-8"))
    base = {"run_id": rid, "agent": agent_spec, "agent_kind": kind, "model": name, "arm": "tiny-grounder",
            "task_id": task.id, "family": task.raw["family"], "session": True, "repeat": repeat, "split": task.split,
            "held_out": task.held_out}
    prepared = run_helper(vm, "prepare", task.id, timeout=120)
    if not prepared.get("ok"):
        record = {**base, "valid": False, "success": False, "invalid_reason": "reset/setup failed: " + str(prepared.get("message"))}
        run_record_path(out, rid).write_text(json.dumps(record, indent=1), encoding="utf-8")
        return record
    launch_id = new_launch_id(rid)
    server_log = (logs / f"{launch_id}.server.jsonl").resolve()
    transcript = (logs / f"{launch_id}.agent.jsonl").resolve()
    budget = TURN_CALLS * len(turns_of(task))
    started = time.perf_counter()
    try:
        with tiny_server(vm, f"{rid}-mcp", task, server_log, multi_turn=True, max_calls=budget) as (proxy, env):
            if kind == "claude":
                got = run_claude_session(name, task, proxy, env, server_log, transcript, vm, turn_timeout)
            elif kind == "planner" and voice_clips is not None:
                got = run_voice_session(name, task, proxy, env, logs, launch_id, turn_timeout, voice_clips)
            elif kind == "planner":
                got = run_planner_session(name, task, proxy, env, logs, launch_id, turn_timeout)
            elif kind == "scripted":
                got = asyncio.run(run_scripted_async(name, task, proxy, env, vm))
                (logs / f"{launch_id}.scripted.jsonl").write_text(
                    "".join(json.dumps(call) + "\n" for call in got.pop("calls_log")), encoding="utf-8")
            else:
                raise ValueError("sessions take claude:<model>, planner:<config> or scripted:correct|wrong")
    finally:
        cleanup = run_helper(vm, "cleanup", task.id, timeout=45)
    summary, calls = read_server_log(server_log)
    turns = require_stop_delivered(task, got["turns"])
    success = bool(turns) and len(turns) == len(turns_of(task)) and all(t["passed"] for t in turns) and not got.get("timed_out")
    record = {**base, "launch_id": launch_id, "valid": True, "success": success,
              "turns_passed": sum(t["passed"] for t in turns), "turn_count": len(turns_of(task)),
              "wall_seconds": round(time.perf_counter() - started, 1), "tool_calls": (summary or {}).get("calls", len(calls)),
              "tool_errors": (summary or {}).get("errors", 0),
              "policy_violations": list((summary or {}).get("policy_violations") or []),
              "server_log": server_log.name, "agent_log": transcript.name if transcript.exists() else "",
              "cleanup_ok": bool(cleanup.get("ok")), **got}
    run_record_path(out, rid).write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    write_results_jsonl(out)
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True)
    parser.add_argument("--agent", required=True, help="claude:<model>, planner:<config> or scripted:correct|wrong")
    parser.add_argument("--sessions", nargs="*", default=None, help="session task ids (default: every session task)")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--turn-timeout", type=int, default=300)
    parser.add_argument("--voice", default="", help="folder of spoken clips (made with say when missing): planner only")
    args = parser.parse_args(argv)
    if args.agent.startswith("planner:"):
        resolve_agent(args.agent)  # the config must exist
    tasks = session_tasks()
    ids = args.sessions or sorted(t for t in tasks if tasks[t].raw.get("turns"))
    vm = VMConfig.from_env_or_args()
    out = Path(args.out)
    for repeat in range(args.repeats):
        for sid in ids:
            record = execute_session(args.agent, tasks[sid], repeat, out, vm, args.turn_timeout,
                                     Path(args.voice) if args.voice else None)
            print(f"{sid}#{repeat} {'PASS' if record.get('success') else 'fail'} turns {record.get('turns_passed')}/"
                  f"{record.get('turn_count')} calls {record.get('tool_calls')} {record.get('wall_seconds')}s "
                  f"{record.get('invalid_reason', '')}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
