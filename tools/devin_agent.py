"""Config and ATIF parser for an isolated Devin print-mode attempt."""
from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


IMPORT_SOURCES = (
    "agents_standard", "cursor", "windsurf", "claude", "copilot", "codex", "kiro", "opencode", "zed", "cloud",
)
DENY_TOOLS = (
    "exec", "get_output", "kill_shell", "write_to_process", "read", "edit", "write", "grep", "glob",
    "find_file_by_name", "notebook_read", "notebook_edit", "Read(/**)", "Write(/**)",
    "web_search", "webfetch", "Fetch(*)", "Fetch(http://*)", "Fetch(https://*)", "browser_preview", "close_browser_preview", "read_page_content",
    "request_scope", "skill", "run_subagent", "read_subagent", "ask_user_question", "todo_write",
    "computer", "computer_use", "screenshot", "click", "type", "mcp_read_resource", "browser", "browser_*", "preview_*",
    "html_preview", "html_render", "shell_*", "filesystem_*", "delegate_task", "t3_*",
)


# The only tools the agent may be offered: Devin's MCP gateway. Everything else is removed with `disabled_tools`
# (hidden from the model and rejected at call time); the deny rules above stay as a second layer. Permission
# rules alone do not block `webfetch` (probed on 3000.17.20), so the offered list is audited per run.
ALLOWED_TOOLS = frozenset({"mcp_list_servers", "mcp_list_tools", "mcp_call_tool"})
# Offered even when listed in `disabled_tools`; the PreToolUse gate (GATE_SCRIPT) refuses them at call time.
GATED_TOOLS = frozenset({"mcp_read_resource", "read_page_content", "skill"})
DISABLED_TOOLS = (
    "add_workspace_directory", "ask_user_question", "browser_preview", "close_browser_preview", "edit", "exec",
    "find_file_by_name", "get_output", "grep", "glob", "kill_shell", "mcp_read_resource", "notebook_edit",
    "notebook_read", "read", "read_page_content", "request_scope", "skill", "todo_write", "web_search", "webfetch",
    "write", "write_to_process", "run_subagent", "read_subagent", "html_preview", "html_render", "apply_patch",
    "view_image",
)


def find_devin(home: Path) -> Path:
    root = home / ".t3/tools/devin"
    installs = [
        path for path in root.glob("*/darwin-aarch64/bin/devin")
        if re.fullmatch(r"\d+(?:\.\d+)*", path.parents[2].name) and path.is_file() and os.access(path, os.X_OK)
    ]
    if not installs:
        raise FileNotFoundError("No T3 Devin CLI installation found for darwin-aarch64")
    return max(installs, key=lambda path: tuple(map(int, path.parents[2].name.split("."))))


NO_FINAL_ANSWER = "Devin export did not contain a final answer"
LIMIT = re.compile(r"\brate[ _-]?limit(?:ed|ing)?\b|\busage limit\b|\bquota\b|\btoo many requests\b|\b429\b", re.I)


def cli_error(stderr: str) -> str:
    """The CLI's own last `Error: ...` line (rate limits, silent turn ends), or ''."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip().startswith("Error:")]
    return next((line for line in lines if LIMIT.search(line)), lines[-1] if lines else "")[:300]


def rate_limited(parsed: dict[str, Any]) -> bool:
    return bool(LIMIT.search(parsed.get("cli_error") or ""))


def retry_delay(attempt: int, error: str) -> int:
    """Honor the CLI's reset time even when it exceeds the exponential backoff."""
    reset = re.search(r"reset in (\d+) (second|minute|hour)", error, re.I)
    wait = min(300, 15 * 2 ** attempt)
    if reset:
        seconds = int(reset[1]) * {"second": 1, "minute": 60, "hour": 3600}[reset[2].lower()]
        wait = max(wait, seconds + 2)
    return wait


def blocking_error(parsed: dict[str, Any]) -> str:
    """Errors that invalidate a Devin attempt. A model that calls done and then ends its turn silently (Devin then
    exits 1) is scored by the server's check like any other backend; audit, export and rate-limit errors are not."""
    if rate_limited(parsed):
        return parsed["cli_error"]
    error = parsed.get("agent_error") or ""
    return "" if error == NO_FINAL_ANSWER else error


GATE_REJECTION = "Tool rejected: blocked by benchmark tool gate"
GATE_SCRIPT = """import json, sys
data = json.load(sys.stdin)
name = str(data.get("tool_name") or "")
args = data.get("tool_input") or {}
server = sys.argv[1]
ok = name in ("mcp_list_servers", "mcp_list_tools", "mcp_call_tool") and args.get("server_name") in (None, server)
ok = ok or name.startswith("mcp__" + server + "__")
if not ok:
    print("blocked by benchmark tool gate: only the " + server + " MCP server's tools are allowed", file=sys.stderr)
sys.exit(0 if ok else 2)
"""


def devin_config(server: str, gate: Path | None = None) -> dict[str, Any]:
    config: dict[str, Any] = {
        "read_config_from": dict.fromkeys(IMPORT_SOURCES, False),
        "subagents_enabled": False,
        "disabled_tools": list(DISABLED_TOOLS),
        "permissions": {"deny": list(DENY_TOOLS), "allow": [f"mcp__{server}__*"]},
    }
    if gate is not None:  # call-time allowlist for the few tools `disabled_tools` cannot remove (skill, ...)
        command = f"{json.dumps(sys.executable)} {json.dumps(str(gate))} {json.dumps(server)}"
        config["hooks"] = {"PreToolUse": [{"matcher": "", "hooks": [{"type": "command", "command": command, "timeout": 10}]}]}
    return config


def prepare_devin(
    attempt_dir: Path, server: str, argv: list[str], repo: Path, env: dict[str, str],
    server_env: dict[str, str] | None = None,
) -> tuple[Path, Path, dict[str, str]]:
    cwd = attempt_dir / "workspace"
    home = attempt_dir / "home"
    config = home / ".config/devin"
    data = home / ".local/share/devin"
    for directory in (cwd, config, data):
        directory.mkdir(parents=True)
    # A managed bundle can still load after account policy refresh. Do not give it a cache directory.
    (data / "cli").mkdir()
    (data / "cli/plugins_cache").touch()
    source_home = Path(env["HOME"])
    source_data = Path(env.get("XDG_DATA_HOME") or source_home / ".local/share")
    credentials = source_data / "devin/credentials.toml"
    if credentials.is_file():
        # Copy only authentication. Do not link a file that the CLI could update in the real home.
        dest = data / "credentials.toml"
        with credentials.open("rb") as src, dest.open("xb") as dst:
            dest.chmod(0o600)
            shutil.copyfileobj(src, dst)
    config_path = config / "config.json"
    gate = config / "tool_gate.py"
    gate.write_text(GATE_SCRIPT, encoding="utf-8")
    config_path.write_text(json.dumps(devin_config(server, gate)), encoding="utf-8")
    mcp = {server: {"command": argv[0], "args": argv[1:], "env": server_env or {"PYTHONPATH": str(repo)}}}
    (config / "mcp_config.json").write_text(json.dumps({"mcpServers": mcp}), encoding="utf-8")
    browser_cache = source_home / ("Library/Caches" if sys.platform == "darwin" else ".cache") / "ms-playwright"
    clean = {key: env[key] for key in ("PATH", "TMPDIR", "LANG", "LC_ALL", "WINDSURF_API_KEY") if key in env}
    clean.update(
        HOME=str(home), XDG_CONFIG_HOME=str(config.parent), XDG_DATA_HOME=str(data.parent),
        XDG_CACHE_HOME=str(home / ".cache"), XDG_STATE_HOME=str(home / ".local/state"),
        DEVIN_PLUGIN_DISCOVERY="0",
        PLAYWRIGHT_BROWSERS_PATH=env.get("PLAYWRIGHT_BROWSERS_PATH") or str(browser_cache),
    )
    return cwd, config_path, clean


def devin_command(binary: Path, model: str, config: Path, export: Path, prompt: str) -> list[str]:
    return [
        str(binary), "--config", str(config), "--process-model", "in-process", "--model", model,
        "--respect-workspace-trust", "false", "--permission-mode", "autonomous", "--sandbox",
        "--export", str(export), "--verbosity", "0", "-p", prompt,
    ]


PRICE_LINE = re.compile(
    r"^\s+(?P<uid>\S+)\s+.*\[.*?\$(?P<input>[\d.]+) / 1M Input · \$(?P<cached>[\d.]+) / 1M Cached input · "
    r"\$(?P<output>[\d.]+) / 1M Output\]\s*$"
)


def parse_prices(text: str) -> dict[str, tuple[float, float, float]]:
    """`devin models` lines -> {uid: (input, cached input, output) USD per 1M tokens}; free models are absent."""
    return {m["uid"]: (float(m["input"]), float(m["cached"]), float(m["output"]))
            for m in map(PRICE_LINE.match, text.splitlines()) if m}


@functools.lru_cache(maxsize=None)
def model_prices(binary: str) -> dict[str, tuple[float, float, float]]:
    out = subprocess.run([binary, "models"], capture_output=True, text=True, timeout=60, check=False)
    return parse_prices(out.stdout)


def devin_cost(parsed: dict[str, Any], price: tuple[float, float, float] | None) -> float | None:
    """USD from ATIF totals; Devin's prompt-token total includes the cached part."""
    prompt, cached, output = (parsed.get(k) for k in ("input_tokens", "cached_input_tokens", "output_tokens"))
    if price is None or prompt is None or output is None:
        return None
    cached = min(cached or 0, prompt)
    return round(((prompt - cached) * price[0] + cached * price[1] + output * price[2]) / 1e6, 6)


def _nonnegative_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _audit_context(steps: list, server: str) -> str | None:
    servers = []
    for step in steps:
        if step.get("source") not in {"system", "user"}:
            continue
        message = step.get("message") or ""
        header = re.search(r"## Available MCP Servers", message)
        if header:
            listing_match = re.search(r"(?m)^\{.*\}$", message[header.end():])
            if step.get("source") != "system" or not listing_match:
                return "Devin export exposed MCP server context in a user step"
            try:
                servers.append([entry["name"] for entry in json.loads(listing_match[0])["servers"]])
            except (KeyError, TypeError, ValueError):
                return "Devin export MCP server listing was malformed"
        if re.search(r"<available_skills>", message):
            if step.get("source") != "system":
                return "Devin export exposed skill context in a user step"
            for name, source in re.findall(r"^- \*\*(.+?)\*\*: .* \(source: (.+?)\)$", message, re.M):
                if source in {"builtin:drs", "builtin:upload-secrets"}:
                    continue
                if name == "devin-cli" and source.endswith("/share/devin/docs"):
                    continue
                return "Devin export advertised a non-bundled skill"
    if not servers or any(listing != [server] for listing in servers):
        return "Devin export did not advertise exactly the arm's MCP server"
    return None


def parse_devin(raw: str, server: str, model: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "input_tokens": None, "cached_input_tokens": None, "output_tokens": None,
        "tool_response_bytes": None, "agent_tool_calls": None, "final_answer": None,
        "turns": 0, "cost_usd": None, "agent_tools": [], "agent_error": "missing or malformed Devin ATIF export",
    }
    try:
        doc = json.loads(raw)
        if not doc["schema_version"].startswith("ATIF-v") or not isinstance(doc["steps"], list):
            return result
        context_error = _audit_context(doc["steps"], server)
        offered = sorted(t["function"]["name"] for t in (doc.get("agent") or {}).get("tool_definitions") or [])
        result["tools_offered"] = offered
        extra_tools = sorted(set(offered) - ALLOWED_TOOLS - GATED_TOOLS)
        if not offered or extra_tools:
            context_error = context_error or f"Devin offered tools outside the MCP gateway: {extra_tools or 'none listed'}"
        totals = doc.get("final_metrics") or {}
        result.update(
            input_tokens=_nonnegative_int(totals.get("total_prompt_tokens")),
            cached_input_tokens=_nonnegative_int(totals.get("total_cached_tokens")),
            output_tokens=_nonnegative_int(totals.get("total_completion_tokens")),
        )
        tools, models, rejected, executed = [], set(), set(), set()
        response_bytes = 0
        for step in doc["steps"]:
            if step["source"] != "agent":
                continue
            result["turns"] += 1
            models.add(step["model_name"])
            calls = step["tool_calls"]
            if not isinstance(calls, list):
                return result
            arm_calls, other_calls = set(), {}
            for call in calls:
                name = call["function_name"]
                if not isinstance(name, str) or not name:
                    return result
                if name in {"mcp_call_tool", "mcp_list_tools", "mcp_list_servers"}:
                    args = call["arguments"]
                    tool = args.get("tool_name")
                    selected = args.get("server_name")
                    if name == "mcp_call_tool" and selected == server and isinstance(tool, str) and tool:
                        name = f"mcp__{server}__{tool}"
                    elif name != "mcp_call_tool" and selected in {None, server} and context_error is None:
                        name = f"mcp__{server}__{name.removeprefix('mcp_')}"
                if name.startswith(f"mcp__{server}__"):
                    arm_calls.add(call["tool_call_id"])
                else:
                    other_calls[call["tool_call_id"]] = name
                tools.append(name)
            for observation in (step.get("observation") or {}).get("results", []):
                name = other_calls.get(observation.get("source_call_id"))
                if name is not None:  # a call the host refused never ran: rejected, not foreign
                    text = str(observation.get("content") or "")
                    if (text == f"Unknown tool '{name}'. This tool is not available."
                            or text.startswith(f"Failed to parse arguments for tool '{name}':")
                            or text.startswith(GATE_REJECTION)):
                        rejected.add(name)
                        other_calls.pop(observation["source_call_id"])
                if observation.get("source_call_id") in arm_calls:
                    content = observation.get("content")
                    if content is not None:
                        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
                        response_bytes += len(text.encode("utf-8"))
            # A rejection cannot excuse a second call of the same name that actually ran.
            executed.update(other_calls.values())
            message = step.get("message")
            if not calls and isinstance(message, str) and message.strip():
                result["final_answer"] = message
        result.update(agent_tools=tools, agent_tool_calls=len(tools), tool_response_bytes=response_bytes,
                      rejected_tool_names=sorted(rejected - executed))
        if context_error:
            result["agent_error"] = context_error
        elif models == {model} and result["final_answer"] is not None:
            result["agent_error"] = None
        elif models and models != {model}:
            result["agent_error"] = "Devin export model did not match the requested model"
        else:
            result["agent_error"] = NO_FINAL_ANSWER
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError):
        pass
    return result
