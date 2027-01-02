"""Benchmark coding-agent CLIs (Claude Code, Codex) on the demo tasks, with our MCP browser server as their only tool.

    uv run --extra demo python -m demo.cli_bench --out runs/cli \
        --agents claude:claude-sonnet-5-5 codex:gpt-6.2-sol --configs full a11y vision top20 find \
        --repeats 2 --parallel 2 --model-dir dist/s-s0

Benchmark v2 (frozen, held-out tasks; see docs/bench-v2-power.md):

    uv run --extra demo python -m demo.cli_bench --out runs/bench-v2 --tasks-file demo/tasks_v2.yaml \
        --agents claude:claude-sonnet-5-5 --repeats 3 \
        --arms a11y-cap vision find@exact find@blend:dist/xs-s0:8

`find+observe@exact+blend:dist/xs-s0:8` selects find and observe rankers independently;
`find+observe@exact` uses exact for both. Actions return the new page digest.

`--arms` are `config` or `config@ranker` (ranker: grounder | bm25 | any grounder_tool.rankers spec). A task with a `har`
field is replayed offline from its frozen snapshot (`--live` ignores it and uses the live web). Success = the page
check plus, when present, a matching `answer_regex` or a schema-valid terminal `done(answer)`.

Agents run through the subscriptions of the locally logged-in CLIs (no API keys). Per run, `demo.mcp_server` starts as
a stdio MCP server inside the agent CLI, owns one browser for the task and writes `OUT/logs/<run>.server.jsonl`;
the agent CLI's own output goes to `OUT/logs/<run>.agent.jsonl`; `OUT/logs/<run>.json` is the merged run record.
Success, tool calls and context volume come from the server log, never from the agent's claims.

Resume preserves existing attempts and stops on unmatched launch traces. Use a fresh output directory to repeat a suite.

Lock-down. Claude: `--tools ""` removes every built-in tool, `--strict-mcp-config` loads only our server,
`--setting-sources ""` skips user/project settings and CLAUDE.md, no skills, empty temp cwd.
Codex: `--ignore-user-config` (no user plugins/MCP), read-only sandbox, empty temp cwd, web search, shell, browser,
computer-use, plugins, apps and sub-agents switched off. (Codex still offers a JavaScript `exec` sandbox with no fetch,
no require and no filesystem; probed, not removable.) Every run records the tools the agent
used (`agent_tools`) and lists any executed tools outside our `ui` MCP server as `foreign_tools`.
Host-rejected nonexistent tool names are recorded separately as `rejected_tool_names`.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from demo.benchmark_attempts import load_attempt
from demo.browser import Task, load_tasks
from demo.mcp_server import BENCH_CONFIGS, CONFIG_HINTS, SERVER_NAME, tools_for
from tools.devin_agent import devin_command, find_devin, parse_devin, prepare_devin

REPO = Path(__file__).resolve().parent.parent
DEFAULT_TIMEOUT_S = 360
LOGS_DIR = "logs"
FOREIGN_NOTE = "foreign_tools"
RANKED_CONFIGS = ("top20", "find", "find+top20", "find+observe")  # configs whose behaviour depends on the ranker
GROUNDER_MCP_CONFIG = "grounder-mcp"
GROUNDER_MCP_TOOLS = {  # what grounder-mcp exposes per --profile; the prompt names exactly these
    "full": ("snapshot", "open", "act", "read_rows", "find", "run", "screenshot", "done"),
    "small": ("snapshot", "open", "act", "read_rows", "find", "screenshot", "done"),
}


def grounder_mcp_tools(profile: str, goal_context: str = "off") -> tuple[str, ...]:
    tools = list(GROUNDER_MCP_TOOLS[profile])
    if goal_context == "on":
        tools.insert(1, "context")
    return tuple(tools)
ARM_CONFIGS = (*BENCH_CONFIGS, GROUNDER_MCP_CONFIG)


def grounder_mcp_executable() -> str:
    """The installed console entry point, falling back to the repository venv when PATH is minimal."""
    return shutil.which("tiny-grounder") or str(REPO / ".venv/bin/tiny-grounder")


@dataclass(frozen=True)
class Agent:
    kind: str  # "claude" | "codex" | "devin"
    model: str

    @property
    def name(self) -> str:
        return f"{self.kind}:{self.model}"


def parse_agent(spec: str) -> Agent:
    kind, _, model = spec.partition(":")
    if kind not in ("claude", "codex", "devin") or not model:
        raise ValueError(f"agent must look like claude:<model>, codex:<model>, or devin:<model>, got {spec!r}")
    return Agent(kind, model)


def slug(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-._" else "-" for c in text)


@dataclass(frozen=True)
class Arm:
    """One benchmark arm: a tool configuration plus (for the ranked ones) the ranker spec behind it."""

    config: str
    ranker: str  # "" for configs that do not rank
    label_override: str = ""  # preregistered display/run label in label=config syntax

    @property
    def label(self) -> str:
        """`a11y-cap`, `vision`, `find[exact]`, `find[blend]` (a ranker spec's kind, not its path and weight)."""
        if self.label_override:
            return self.label_override
        kinds = "+".join(part.split(":")[0] for part in self.ranker.split("+"))
        return f"{self.config}[{kinds}]" if self.ranker else self.config


def parse_arm(spec: str, default_ranker: str = "grounder") -> Arm:
    """`find`, `find@exact`, `find@blend:dist/xs-s0:8`, `a11y-cap`, or `label=config`.

    Without `@` a ranked config uses `default_ranker` and is labelled by its bare config name (the v1 behaviour).
    `label=config` only changes the recorded arm label; it never changes the server configuration.
    """
    original = spec
    label = ""
    if "=" in spec:
        label, spec = spec.split("=", 1)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9+._-]*", label) or not spec:
            raise ValueError(f"invalid labelled arm {original!r}; use label=config")
    config, at, ranker = spec.partition("@")
    if config not in ARM_CONFIGS:
        raise ValueError(f"unknown config {config!r} in arm {original!r}; choose from {', '.join(ARM_CONFIGS)}")
    if config not in RANKED_CONFIGS:
        if at:
            raise ValueError(f"arm {original!r}: {config} has no ranker")
        return Arm(config, "", label)
    selected = ranker if at else default_ranker
    parts = selected.split("+")
    if (selected and not all(parts)) or len(parts) > (2 if config == "find+observe" else 1):
        raise ValueError(f"invalid ranker pair in arm {original!r}")
    return Arm(config, selected, label)


def site_of(url: str) -> str:
    """Registrable domain of a URL: the cluster key of the paired analysis."""
    from grounder.data.crawl import registrable_domain

    return registrable_domain(url)


def arm_label(arm: Arm, explicit: bool) -> str:
    return arm.label if explicit or not arm.ranker else arm.config


def resolve_ranker_spec(spec: str, repo: Path = REPO) -> str:
    """Make the model dir of `model:<dir>`, `blend:<dir>:<alpha>`, `router:<dir>:<tau>` absolute (the MCP server runs in an
    empty temp cwd). Other specs are returned unchanged."""
    if "+" in spec:
        return "+".join(resolve_ranker_spec(part, repo) for part in spec.split("+"))
    kind, _, rest = spec.partition(":")
    if kind not in ("model", "blend", "router") or not rest:
        return spec
    path, sep, tail = rest.rpartition(":")
    try:
        float(tail)
        has_num = bool(sep)
    except ValueError:
        has_num = False
    d, num = (path, ":" + tail) if has_num else (rest, "")
    p = Path(d)
    return f"{kind}:{p if p.is_absolute() else (repo / p).resolve()}{num}"


def run_id(agent: Agent, config: str, task_id: str, repeat: int, arm: str | None = None) -> str:
    return f"{slug(agent.name)}__{slug(arm or config)}__{task_id}__{repeat}"


def new_launch_id(rid: str, *, token: str | None = None) -> str:
    """Immutable artifact prefix for one launch; logical run ids remain the resume key."""
    return f"{rid}__{time.strftime('%Y%m%dT%H%M%S')}Z{token or uuid.uuid4().hex[:8]}"


def build_prompt(task: Task, config: str, grounder_profile: str = "full", grounder_context: str = "off") -> str:
    if config == GROUNDER_MCP_CONFIG:
        tools = ", ".join(grounder_mcp_tools(grounder_profile, grounder_context))
        tool_hint = ""
    else:
        tools = ", ".join(tools_for(config))
        tool_hint = CONFIG_HINTS[config]
    safety = (
        # WebArena tasks carry their own operational constraints (avoid state changes unless required); a blanket
        # permission here made agents place real orders on a refusal task (wa-792) and contaminated later runs.
        "Clicks are not filtered by this tool; follow the task's own rules about which actions are allowed."
        if task.allow_actions and task.record_har else
        "Actions on this disposable demo site are all permitted: log in with the credentials the page gives you, "
        "submit forms, and complete checkouts."
        if task.allow_actions else
        "Some clicks are refused for safety (buttons that submit forms, or that mention paying, buying, deleting, "
        "sending...); pick another way. You can only read and navigate; never log in or change anything."
    )
    if config == GROUNDER_MCP_CONFIG:
        completion = (
            "Work efficiently. When the goal is reached, you MUST call done with result={\"answered\": <final JSON response>} "
            "exactly as specified in the goal; if the goal cannot be reached, call done with a blocked or not_found result "
            "using the response status and reason specified there."
            if task.answer_schema else
            "Work efficiently. When the goal is reached, you MUST call done with result={\"answered\": \"<short answer>\"}; "
            "if the goal cannot be reached, call done with a blocked or not_found result and the reason."
        )
    else:
        completion = (
            "Work efficiently. When the goal is reached, you MUST call done(answer) with the final JSON response exactly "
            "as specified in the goal; if the goal cannot be reached, call done with the response status and reason "
            "specified there."
            if task.answer_schema else
            "Work efficiently. When the goal is reached, you MUST call done(answer) with a short answer; if the goal cannot "
            "be reached, call done with the reason."
        )
    hint_block = f"{tool_hint}\n\n" if tool_hint else ""
    return (
        f"Goal: {task.goal}\n\n"
        f"A web browser is already open on {task.start_url}. You can only act through the browser tools provided by "
        f"the `{SERVER_NAME}` MCP server ({tools}); do not use any other tool, shell, file or web access, and do not "
        f"answer from memory. {safety}\n\n"
        f"{hint_block}"
        f"{completion}"
    )


def task_har(task: Task, live: bool, repo: Path = REPO) -> Path | None:
    """Absolute path of the task's frozen snapshot, or None when it runs on the live web (`--live` or no `har`)."""
    if live or not task.har:
        return None
    path = Path(task.har)
    return path if path.is_absolute() else repo / path


ORACLE_PATHS: dict[str, list[dict[str, Any]]] = {}  # task id -> scripted path, for oracle-ranker arms


def absolute_binder_spec(spec: str) -> str:
    """The agent CLI launches the server from a temporary directory, so a relative oracle labels path must be
    resolved against the repository before it is handed over."""
    kind, sep, path = spec.partition(":")
    if not sep or not path or Path(path).is_absolute():
        return spec
    return f"{kind}:{(REPO / path).resolve()}"


def server_argv(task: Task, config: str, ranker: str, model_dir: Path, log: Path, max_calls: int, observe: bool,
                har: Path | None = None, replay_miss: str = "stub", edge_ranker: str = "rules",
                grounder_profile: str = "full", grounder_binder: str = "none", grounder_context: str = "off",
                grounder_answer_format: str = "off") -> list[str]:
    if config == GROUNDER_MCP_CONFIG:
        if har is not None:
            raise ValueError(f"{GROUNDER_MCP_CONFIG} does not replay frozen HAR snapshots")
        argv = [
            grounder_mcp_executable(), "--goal", task.goal, "--start-url", task.start_url,
            "--log", str(log), "--check", json.dumps(task.check), "--task-id", task.id,
            "--max-calls", str(max_calls), "--no-desktop", "--edge-ranker", edge_ranker,
            "--profile", grounder_profile, "--binder", absolute_binder_spec(grounder_binder), "--goal-context", grounder_context,
            "--answer-format", grounder_answer_format,
        ]
        if task.answer_regex:
            argv += ["--answer-regex", task.answer_regex]
        if task.answer_schema:
            argv += ["--answer-schema", json.dumps(task.answer_schema, separators=(",", ":"))]
        if task.allow_actions:
            argv += ["--allow-actions"]
        if task.storage_state:
            argv += ["--storage-state", str(REPO / task.storage_state)]
        if task.record_har:
            argv += ["--net-log", str(log).removesuffix(".server.jsonl") + ".net.jsonl"]
        return argv
    argv = [
        sys.executable, "-m", "demo.mcp_server", "--config", config, "--goal", task.goal, "--start-url", task.start_url,
        "--log", str(log), "--check", json.dumps(task.check), "--task-id", task.id, "--ranker", ranker,
        "--model-dir", str(model_dir), "--max-calls", str(max_calls),
    ]
    if task.answer_regex:
        argv += ["--answer-regex", task.answer_regex]
    if task.answer_schema:
        argv += ["--answer-schema", json.dumps(task.answer_schema, separators=(",", ":"))]
    if task.allow_actions:
        argv += ["--allow-actions"]
    if task.storage_state:
        argv += ["--storage-state", str(REPO / task.storage_state)]
    if task.record_har:
        argv += ["--net-log", str(log).removesuffix(".server.jsonl") + ".net.jsonl"]
    if any(part.split(":")[0] == "oracle" for part in ranker.split("+")):
        argv += ["--oracle-path", json.dumps(ORACLE_PATHS.get(task.id, []))]
    if har is not None:
        argv += ["--har", str(har), "--replay-miss", replay_miss]
    return argv if observe else argv + ["--no-observe"]


def claude_command(agent: Agent, prompt: str, mcp_config: Path, effort: str | None = None) -> list[str]:
    cmd = [
        "claude", "-p", prompt, "--model", agent.model, "--output-format", "stream-json", "--verbose",
        "--mcp-config", str(mcp_config), "--strict-mcp-config",
        "--tools", "",  # no built-in tools at all: no Bash, WebFetch, WebSearch, Read, Write, Task...
        "--allowedTools", f"mcp__{SERVER_NAME}__*",
        "--permission-mode", "dontAsk",
        "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
    ]
    return cmd + ["--effort", effort] if effort else cmd


def claude_mcp_config(argv: list[str]) -> dict[str, Any]:
    return {"mcpServers": {SERVER_NAME: {"command": argv[0], "args": argv[1:], "env": {"PYTHONPATH": str(REPO)}}}}


def toml_str(value: str) -> str:
    return json.dumps(value)  # JSON strings are valid TOML basic strings


def codex_command(agent: Agent, prompt: str, argv: list[str], workdir: Path, effort: str | None = None) -> list[str]:
    args = "[" + ", ".join(toml_str(a) for a in argv[1:]) + "]"
    cmd = [
        "codex", "exec", "--json", "-m", agent.model, "-s", "read-only", "--skip-git-repo-check", "--ephemeral",
        "--ignore-user-config", "--ignore-rules", "-C", str(workdir),
        "-c", f"mcp_servers.{SERVER_NAME}.command={toml_str(argv[0])}",
        "-c", f"mcp_servers.{SERVER_NAME}.args={args}",
        "-c", f"mcp_servers.{SERVER_NAME}.env={{PYTHONPATH={toml_str(str(REPO))}}}",
        "-c", f"mcp_servers.{SERVER_NAME}.default_tools_approval_mode=\"approve\"",
        "-c", f"mcp_servers.{SERVER_NAME}.tool_timeout_sec=120",
        "-c", f"mcp_servers.{SERVER_NAME}.startup_timeout_sec=180",  # Chromium + HAR replay / a CPU model can exceed the 10 s default under load
        "-c", 'web_search="disabled"', "-c", 'approval_policy="never"',
    ]
    for feature in ("shell_tool", "unified_exec", "apps", "plugins", "browser_use", "browser_use_external",
                    "computer_use", "in_app_browser", "view_image", "image_generation", "skill_search", "multi_agent",
                    "multi_agent_v2", "goals", "sleep_tool",
                    "mcp_lazy_stdio_startup"):  # lazy start lets a turn begin before the bench tools are listed
        cmd += ["--disable", feature]
    if effort:
        cmd += ["-c", f"model_reasoning_effort={toml_str(effort)}"]
    return cmd + [prompt]


# ---- parsing the agents' own output -----------------------------------------------------------------------------


_CLAUDE_COUNTERS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")


def _claude_usage(event: dict[str, Any]) -> dict[str, int]:
    usage = event.get("usage")
    if not isinstance(usage, dict):
        return {}
    return {k: usage[k] for k in _CLAUDE_COUNTERS if type(usage.get(k)) is int and usage[k] >= 0}


def parse_claude(stdout: str) -> dict[str, Any]:
    """Fields of Claude Code's `--output-format stream-json --verbose` events: the final result's usage / turns /
    cost, the tools offered in the init event and every tool the model called."""
    result: dict[str, Any] = {}
    offered: list[str] = []
    used: set[str] = set()
    tool_use_names: dict[str, str] = {}
    rejected: set[str] = set()
    seen_chars = oversized = 0
    no_usage = True
    limited = False
    per_message: dict[str, dict[str, int]] = {}
    for line in io.StringIO(stdout):
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            no_usage = False
            continue
        if not isinstance(ev, dict):
            no_usage = False
            continue
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            offered = list(ev.get("tools") or [])
        elif ev.get("type") == "assistant":
            if ev.get("is_api_error_message") and (ev.get("error") == "rate_limit" or ev.get("api_error_status") == 429):
                limited = True
            message = ev.get("message") or {}
            usage = _claude_usage(message)
            no_usage &= len(usage) == len(_CLAUDE_COUNTERS) and not any(usage.values())
            # A single message can arrive in multiple blocks with cumulative counters.
            totals = per_message.setdefault(str(message.get("id") or ""), {})
            for key, count in usage.items():
                totals[key] = max(totals.get(key, 0), count)
            for block in message.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = str(block.get("name"))
                    used.add(name)
                    tool_use_names[str(block.get("id"))] = name
        elif ev.get("type") == "user":
            for block in (ev.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    content = block.get("content")
                    text = content if isinstance(content, str) else "".join(
                        b.get("text", "") for b in content or [] if isinstance(b, dict))
                    seen_chars += len(text)
                    rejection = re.fullmatch(
                        r"<tool_use_error>\s*Error: No such tool available:\s*([^\s<]+?)\s*</tool_use_error>",
                        text.strip(),
                    ) if block.get("is_error") else None
                    if rejection:
                        called_name = tool_use_names.get(str(block.get("tool_use_id")))
                        if called_name in (None, rejection[1]):
                            rejected.add(rejection[1])
                    # Claude Code refuses / persists to disk MCP results over its token cap; the model sees a stub.
                    oversized += text.startswith(("<persisted-output>", "Error: result ("))
        elif ev.get("type") == "result":
            result = ev
            usage = _claude_usage(result)
            no_usage &= len(usage) == len(_CLAUDE_COUNTERS) and not any(usage.values())
    extra = {"model_visible_chars": seen_chars, "oversized_results": oversized}
    usage = _claude_usage(result)
    observed = {k: sum(m.get(k, 0) for m in per_message.values()) for k in _CLAUDE_COUNTERS}
    if len(usage) != len(_CLAUDE_COUNTERS) or any(observed[k] > usage[k] for k in _CLAUDE_COUNTERS):
        extra["usage_incomplete"] = True
    # Never add final cumulative totals to the per-message lower bound.
    in_new, cache_r, cache_w, output = (max(usage.get(k, 0), observed[k]) for k in _CLAUDE_COUNTERS)
    error = str(result.get("result") or "")[:300] if result.get("is_error") else ""
    if limited and (not result or result.get("is_error")):
        error = "rate limit: " + error
    cost = result.get("total_cost_usd")
    if cost == 0 and any(observed.values()) and extra.get("usage_incomplete"):
        cost = None
    return {
        "zero_usage_confirmed": bool(result) and no_usage and not used and not seen_chars,
        "input_tokens": in_new + cache_r + cache_w, "uncached_input_tokens": in_new, "cache_read_tokens": cache_r,
        "cache_creation_tokens": cache_w, "output_tokens": output,
        "turns": result.get("num_turns"), "cost_usd": cost,
        "agent_duration_ms": result.get("duration_ms"),
        "agent_error": error if result or error else "no result event",
        "agent_tools": sorted(used), "tools_offered": offered, "rejected_tool_names": sorted(rejected), **extra,
    }


def parse_codex(stdout: str) -> dict[str, Any]:
    """Fields of `codex exec --json` events: token usage, turns and every tool item the agent used."""
    tokens = {"input_tokens": 0, "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 0,
              "reasoning_output_tokens": 0}
    turns, tools, error = 0, set(), ""
    for line in io.StringIO(stdout):
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = ev.get("type", "")
        if kind == "turn.completed":
            turns += 1
            for key in tokens:
                tokens[key] += (ev.get("usage") or {}).get(key, 0) or 0
        elif kind in ("error", "turn.failed"):
            error = str(ev.get("message") or ev.get("error") or ev)[:300]
        item = ev.get("item") or {}
        if kind == "item.completed" and item.get("type") not in (None, "agent_message", "reasoning", "error"):
            if item.get("type") == "mcp_tool_call":
                tools.add(f"mcp:{item.get('server')}.{item.get('tool')}")
            else:
                tools.add(str(item.get("type")))
    return {
        "input_tokens": tokens["input_tokens"], "uncached_input_tokens": tokens["input_tokens"] - tokens["cached_input_tokens"],
        "cache_read_tokens": tokens["cached_input_tokens"], "cache_creation_tokens": tokens["cache_write_input_tokens"],
        "output_tokens": tokens["output_tokens"], "reasoning_tokens": tokens["reasoning_output_tokens"],
        "turns": turns, "cost_usd": None, "agent_error": error, "agent_tools": sorted(tools),
        "rejected_tool_names": [],
    }


def foreign(agent_tools: list[str], rejected_tool_names: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Executed tools outside our MCP server; host-rejected nonexistent tools are reported separately."""
    ours = (f"mcp__{SERVER_NAME}__", f"mcp:{SERVER_NAME}.")
    rejected = set(rejected_tool_names)
    return [t for t in agent_tools if not t.startswith(ours) and t not in rejected]


def run_overhead(summary, calls, wall):
    fields = {key: summary.get(key, sum(c.get(key, 0.0) for c in calls))
              for key in ("safety_ms", "settle_ms", "proxy_ms")}
    total = sum(fields.values())
    return {**fields, "harness_overhead_ms": total,
            "wall_seconds_without_harness": max(0.0, wall - total / 1000)}



def server_ready_at(server_log: Path) -> float | None:
    """Epoch time at which the MCP server had finished startup and registered its tools."""
    try:
        lines = server_log.read_text(encoding="utf-8").split("\n")
    except OSError:
        return None
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "ready" and isinstance(event.get("wall_time"), (int, float)):
            return float(event["wall_time"])
    return None

def read_server_log(path: Path) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """(summary or None, call events) of a server log."""
    summary, calls = None, []
    if path.exists():
        for line in path.read_text(encoding="utf-8").split("\n"):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("type") == "summary":
                summary = rec
            elif rec.get("type") == "call":
                calls.append(rec)
    return summary, calls


# ---- running -----------------------------------------------------------------------------------------------------


def kill_group(proc: subprocess.Popen) -> None:
    """SIGTERM the agent's process group (so the MCP server writes its summary), then SIGKILL stragglers."""
    for sig, wait in ((signal.SIGTERM, 8), (signal.SIGKILL, 3)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def server_log_has_summary(server_log: Path) -> bool:
    try:
        lines = server_log.read_text(encoding="utf-8").split("\n")
    except OSError:
        return False
    for line in lines:
        try:
            if json.loads(line).get("type") == "summary":
                return True
        except json.JSONDecodeError:
            continue
    return False


def server_pattern(server_log: Path) -> str:
    return re.escape(str(server_log))


def server_process_alive(server_log: Path) -> bool:
    return subprocess.run(["pgrep", "-f", server_pattern(server_log)], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, check=False).returncode == 0


def kill_server(server_log: Path | None) -> None:
    """Stop the run's MCP server, first giving its exit/signal path a bounded chance to write the summary."""
    if server_log is None:
        return
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if server_log_has_summary(server_log) or not server_process_alive(server_log):
            break
        time.sleep(0.05)
    if server_process_alive(server_log):
        subprocess.run(["pkill", "-f", server_pattern(server_log)], check=False)
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        if not server_process_alive(server_log):
            return
        time.sleep(0.05)
    subprocess.run(["pkill", "-9", "-f", server_pattern(server_log)], check=False)


def run_agent(cmd: list[str], cwd: Path, timeout: int, env: dict[str, str],
              server_log: Path | None = None) -> tuple[str, str, int | None, bool]:
    """(stdout, stderr, returncode, timed_out). Runs in its own process group; the group and the MCP server are
    killed on timeout, and reading the output after that is bounded too (a stray child may hold the pipes)."""
    if server_log is not None:
        # Reserve the launch before the agent can consume usage. The MCP server
        # appends its own events later. An empty trace is never proof of readiness.
        server_log.touch(exist_ok=False)
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        kill_group(proc)
        kill_server(server_log)
        try:
            out, err = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = "", "output unreadable after timeout"
        timed_out = True
    else:
        kill_server(server_log)  # let a cleanly exiting server flush its summary before the group sweep
        try:  # stray children must not outlive the run
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    return out or "", err or "", proc.returncode, timed_out


def run_path(out: Path, rid: str) -> Path:
    return out / LOGS_DIR / f"{rid}.json"


def run_devin(agent: Agent, prompt: str, argv: list[str], workdir: Path, timeout: int, log: Path):
    export = log.with_name(log.name.removesuffix(".server.jsonl") + ".agent.atif.json").resolve()
    env = dict(os.environ)
    binary = find_devin(Path(env["HOME"]))
    cwd, config, clean_env = prepare_devin(workdir, SERVER_NAME, argv, REPO, env)
    prompt += (
        f"\nUse mcp_list_tools for {SERVER_NAME}. For each task tool, call mcp_call_tool with "
        f"server_name={SERVER_NAME}, tool_name set to the tool's name, and arguments set to its parameters. "
        "Do not call an unqualified tool name or a built-in tool."
    )
    command = devin_command(binary, agent.model, config, export, prompt)
    stdout, stderr, code, timed_out = run_agent(command, cwd, timeout, clean_env, log)
    parsed = parse_devin(export.read_text(encoding="utf-8") if export.is_file() else "", SERVER_NAME, agent.model)
    (export.parent / export.name.replace(".atif.json", ".stderr")).write_text(stderr, encoding="utf-8")
    return stdout, stderr, code, timed_out, parsed


def execute(agent: Agent, task: Task, config: str, repeat: int, out: Path, ranker: str, model_dir: Path,
            timeout: int, max_calls: int, observe: bool, effort: str | None, *, arm: str | None = None,
            live: bool = False, replay_miss: str = "stub", edge_ranker: str = "rules",
            grounder_profile: str = "full", grounder_binder: str = "none", grounder_context: str = "off",
            grounder_answer_format: str = "off") -> dict[str, Any]:
    """Run one (agent, task, arm, repeat) and return its merged record (also written to OUT/logs). `arm` labels the
    record (default: the config name); `ranker` is the spec the server uses."""
    arm = arm or config
    rid = run_id(agent, config, task.id, repeat, arm)
    logs = out / LOGS_DIR
    logs.mkdir(parents=True, exist_ok=True)
    launch_id = new_launch_id(rid)
    server_log = (logs / f"{launch_id}.server.jsonl").resolve()
    if server_log.exists():
        raise FileExistsError(f"immutable launch log already exists: {server_log}")
    har = task_har(task, live)
    if har is not None and not har.exists():
        raise FileNotFoundError(f"task {task.id}: snapshot {har} missing (record it with tools.bench_v2, or pass --live)")
    argv = server_argv(task, config, resolve_ranker_spec(ranker), model_dir.resolve(), server_log, max_calls, observe, har,
                       replay_miss, edge_ranker, grounder_profile, grounder_binder, grounder_context, grounder_answer_format)
    prompt = build_prompt(task, config, grounder_profile, grounder_context)
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="cli-bench-") as tmp:
        workdir = Path(tmp)
        if agent.kind == "claude":
            cfg = workdir.parent / f"{workdir.name}.mcp.json"
            cfg.write_text(json.dumps(claude_mcp_config(argv)), encoding="utf-8")
            cmd = claude_command(agent, prompt, cfg, effort)
        elif agent.kind == "devin":
            stdout, stderr, code, timed_out, parsed = run_devin(agent, prompt, argv, workdir, timeout, server_log)
        else:
            cmd = codex_command(agent, prompt, argv, workdir, effort)
        if agent.kind != "devin":
            stdout, stderr, code, timed_out = run_agent(cmd, workdir, timeout, env, server_log)
            parsed = parse_claude(stdout) if agent.kind == "claude" else parse_codex(stdout)
        if agent.kind == "claude":
            cfg.unlink(missing_ok=True)
    wall = time.perf_counter() - started
    (logs / f"{launch_id}.agent.jsonl").write_text(stdout, encoding="utf-8")
    summary, calls = read_server_log(server_log)
    ready_at = server_ready_at(server_log)
    cold_start_failure = ready_at is None
    if ready_at is not None:
        wall = max(0.0, time.time() - ready_at)
    if summary is None:  # the server died without writing one (e.g. never started)
        summary = {"success": False, "done_called": False, "final_url": "", "calls": len(calls), "steps": 0,
                   "tool_chars": sum(c.get("chars", 0) for c in calls), "image_bytes": 0, "images": 0, "errors": 0}
        parsed["agent_error"] = parsed.get("agent_error") or f"no server summary; stderr: {stderr.strip()[-300:]}"
    tools_used = parsed.pop("agent_tools", [])
    foreign_tools = foreign(tools_used, parsed.get("rejected_tool_names", []))
    success = bool(summary["success"])
    if agent.kind == "devin":
        success = success and code == 0 and not (timed_out or foreign_tools or parsed.get("agent_error"))
    tool_chars = summary["tool_chars"]
    image_tokens = summary.get("image_tokens_est") or sum(
        -(-c["width"] * c["height"] // 750) for c in calls if c.get("width") and c.get("height"))
    tokens = {"tool_tokens_est": -(-tool_chars // 4) + image_tokens}  # chars / 4 for text + w*h/750 per screenshot
    if "model_visible_chars" in parsed:  # Claude: what the model was actually shown (the MCP output cap can stub results)
        tokens["model_visible_tokens_est"] = -(-parsed["model_visible_chars"] // 4) + image_tokens
    record = {
        "run_id": rid, "launch_id": launch_id,
        "agent": agent.name, "agent_kind": agent.kind, "model": agent.model, "config": config, "arm": arm,
        "task_id": task.id, "site": task.site or site_of(task.start_url), "family": task.family, "tags": list(task.tags), "repeat": repeat, "ranker": ranker,
        "grounder_binder": grounder_binder, "grounder_context": grounder_context, "grounder_answer_format": grounder_answer_format,
        "success": success, "check_ok": bool(summary.get("check_ok", summary["success"])),
        "answer_ok": bool(summary.get("answer_ok", True)), "done_called": bool(summary["done_called"]),
        "replay": bool(summary.get("replay")), "replay_requests": summary.get("replay_requests", 0),
        "replay_misses": summary.get("replay_misses", 0), "replay_network_failures": summary.get("replay_network_failures", 0),
        "replay_live_requests": summary.get("replay_live_requests", 0),
        **({"competitor": summary["competitor"]} if "competitor" in summary else {}),
        **tokens,
        "answer": summary.get("answer", ""), "final_url": summary["final_url"], "wall_seconds": round(wall, 1),
        **run_overhead(summary, calls, wall),
        "grounding_ms": sum(c.get("extract_ms", 0) + c.get("rank_ms", 0) for c in calls),
        "tool_calls": summary["calls"], "steps": summary["steps"], "tool_errors": summary.get("errors", 0),
        "tool_chars": summary["tool_chars"], "image_bytes": summary.get("image_bytes", 0), "images": summary.get("images", 0),
        "timed_out": timed_out, "returncode": code, "agent_tools": tools_used, FOREIGN_NOTE: foreign_tools,
        "mcp_ready": ready_at is not None, "cold_start_failure": cold_start_failure,
        "server_log": server_log.name, "agent_log": f"{launch_id}.agent.jsonl",
        **parsed,
    }
    run_path(out, rid).write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return record


def load_runs(out: str | Path) -> list[dict[str, Any]]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((Path(out) / LOGS_DIR).glob("*.json"))]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", required=True)
    p.add_argument("--agents", nargs="+", required=True, help="claude:<model> / codex:<model> / devin:<model>")
    p.add_argument("--configs", nargs="+", choices=ARM_CONFIGS, default=None,
                   help="tool configurations (all ranked ones use --ranker); default: all, unless --arms is given")
    p.add_argument("--arms", nargs="+", help="config or config@ranker, e.g. a11y-cap vision find@exact find@blend:dist/xs-s0:8")
    p.add_argument("--live", action="store_true", help="ignore the tasks' frozen snapshots and use the live web")
    p.add_argument("--replay-miss", choices=["stub", "abort"], default="stub", help="page missing from a snapshot")
    p.add_argument("--tasks", nargs="+", help="task ids (default: all)")
    p.add_argument("--tasks-file")
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--parallel", type=int, default=1)
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S, help="seconds per run")
    p.add_argument("--ranker", default="grounder", help="grounder | bm25 | a grounder_tool.rankers spec (default for ranked configs)")
    p.add_argument("--model-dir", default="dist/s-s0")
    p.add_argument("--max-calls", type=int, default=60, help="tool-call budget enforced by the server")
    p.add_argument("--no-observe", action="store_true", help="a11y / vision actions return no new observation")
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], help="reasoning effort, passed to the CLI")
    p.add_argument("--grounder-profile", choices=("full", "small"), default="full",
                   help="grounder-mcp tool profile; small matches the local small-model bench (no run tool)")
    p.add_argument("--edge-ranker", default="rules", help="grounder navigation edge ranker: rules or ettin:<model-dir> (default rules)")
    p.add_argument("--grounder-binder", default="none", help="grounder evidence binder: none, oracle:<labels.json>, or model:<model-dir> (default none)")
    p.add_argument("--grounder-context", choices=("on", "off"), default="off", help="expose/seed session goal context in grounder-mcp (default off)")
    p.add_argument("--grounder-answer-format", choices=("on", "off"), default="off", help="deterministic answer-form hints in grounder-mcp (default off)")
    args = p.parse_args(argv)

    agents = [parse_agent(a) for a in args.agents]
    for agent in agents:
        if shutil.which(agent.kind) is None:
            raise SystemExit(f"`{agent.kind}` CLI not found on PATH")
    tasks = load_tasks(args.tasks_file) if args.tasks_file else load_tasks()
    if args.tasks_file:
        import yaml

        ORACLE_PATHS.update({t["id"]: t.get("path", []) for t in yaml.safe_load(Path(args.tasks_file).read_text())})
    if args.tasks:
        unknown = set(args.tasks) - {t.id for t in tasks}
        if unknown:
            raise SystemExit(f"unknown task ids: {', '.join(sorted(unknown))}")
        tasks = [t for t in tasks if t.id in args.tasks]
    out = Path(args.out)
    model_dir = Path(args.model_dir)
    if args.arms and args.configs:
        raise SystemExit("use --arms or --configs, not both")
    explicit = bool(args.arms)
    try:
        arms = [parse_arm(a, args.ranker) for a in args.arms] if explicit else [
            parse_arm(c, args.ranker) for c in (args.configs or BENCH_CONFIGS)]
    except ValueError as exc:
        raise SystemExit(str(exc))
    labels = [arm_label(a, explicit) for a in arms]
    if len(set(labels)) != len(labels):
        raise SystemExit(f"duplicate arms: {labels}")
    if any(a.ranker == "grounder" for a in arms) and not model_dir.exists():
        raise SystemExit(f"model dir {model_dir} not found")
    if not args.live:
        missing = [t.id for t in tasks if (h := task_har(t, False)) is not None and not h.exists()]
        if missing:
            raise SystemExit(f"{len(missing)} task snapshot(s) missing, e.g. {missing[:5]} (tools.bench_v2 record, or --live)")

    jobs = [(a, t, arm, label, r) for t in tasks for arm, label in zip(arms, labels) for a in agents
            for r in range(args.repeats) if load_attempt(run_path(out, run_id(a, arm.config, t.id, r, label))) is None]
    total = len(jobs)
    print(f"{total} runs to do", file=sys.stderr)

    def work(job: tuple[Agent, Task, Arm, str, int]) -> dict[str, Any]:
        a, t, arm, label, r = job
        return execute(a, t, arm.config, r, out, arm.ranker or args.ranker, model_dir, args.timeout, args.max_calls,
                       not args.no_observe, args.effort, arm=label, live=args.live, replay_miss=args.replay_miss, edge_ranker=args.edge_ranker,
                       grounder_profile=args.grounder_profile, grounder_binder=args.grounder_binder,
                       grounder_context=args.grounder_context, grounder_answer_format=args.grounder_answer_format)

    done = 0
    with cf.ThreadPoolExecutor(max_workers=max(1, args.parallel)) as pool:
        for fut in cf.as_completed([pool.submit(work, j) for j in jobs]):
            rec = fut.result()
            done += 1
            print(f"[{done}/{total}] {rec['agent']} {rec['arm']} {rec['task_id']} #{rec['repeat']}: "
                  f"{'ok' if rec['success'] else 'FAIL'} calls={rec['tool_calls']} chars={rec['tool_chars']} "
                  f"in={rec.get('input_tokens')} {rec['wall_seconds']}s "
                  f"safety_ms={rec['safety_ms']:.1f} settle_ms={rec['settle_ms']:.1f} "
                  f"proxy_ms={rec['proxy_ms']:.1f} adjusted={rec['wall_seconds_without_harness']:.2f}s "
                  f"{rec.get('agent_error', '')[:80]}"
                  f"{' FOREIGN=' + ','.join(rec[FOREIGN_NOTE]) if rec[FOREIGN_NOTE] else ''}", file=sys.stderr)
    from demo.cli_report import write_results

    print(write_results(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
