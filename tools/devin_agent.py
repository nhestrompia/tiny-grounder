"""Config and ATIF parser for an isolated Devin print-mode attempt."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any


IMPORT_SOURCES = (
    "agents_standard", "cursor", "windsurf", "claude", "copilot", "codex", "kiro", "opencode", "zed", "cloud",
)
DENY_TOOLS = (
    "exec", "get_output", "kill_shell", "write_to_process", "read", "edit", "write", "grep", "glob",
    "find_file_by_name", "notebook_read", "notebook_edit", "Read(/**)", "Write(/**)",
    "web_search", "webfetch", "Fetch(*)", "browser_preview", "close_browser_preview", "read_page_content",
    "request_scope", "skill", "run_subagent", "read_subagent", "ask_user_question", "todo_write",
    "computer", "computer_use", "screenshot", "click", "type", "mcp_read_resource", "browser", "browser_*", "preview_*",
    "html_preview", "html_render", "shell_*", "filesystem_*", "delegate_task", "t3_*",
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


def devin_config(server: str) -> dict[str, Any]:
    return {
        "read_config_from": dict.fromkeys(IMPORT_SOURCES, False),
        "subagents_enabled": False,
        "permissions": {"deny": list(DENY_TOOLS), "allow": [f"mcp__{server}__*"]},
    }


def prepare_devin(
    attempt_dir: Path, server: str, argv: list[str], repo: Path, env: dict[str, str],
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
    config_path.write_text(json.dumps(devin_config(server)), encoding="utf-8")
    mcp = {server: {"command": argv[0], "args": argv[1:], "env": {"PYTHONPATH": str(repo)}}}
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
        "--respect-workspace-trust", "false", "--permission-mode", "auto", "--sandbox",
        "--export", str(export), "--verbosity", "0", "-p", prompt,
    ]


def _nonnegative_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _audit_context(steps: list, server: str) -> str | None:
    servers = []
    skills_seen = False
    for step in steps:
        if step.get("source") not in {"system", "user"}:
            continue
        message = step.get("message") or ""
        if re.search(r"## Available MCP Servers", message):
            listing_match = re.search(r"(?m)^\{.*\}$", message)
            if step.get("source") != "system" or not listing_match:
                return "Devin export exposed MCP server context in a user step"
            try:
                servers.append([entry["name"] for entry in json.loads(listing_match[0])["servers"]])
            except (KeyError, TypeError, ValueError):
                return "Devin export MCP server listing was malformed"
        if re.search(r"<available_skills>", message):
            skills_seen = True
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
        totals = doc.get("final_metrics") or {}
        result.update(
            input_tokens=_nonnegative_int(totals.get("total_prompt_tokens")),
            cached_input_tokens=_nonnegative_int(totals.get("total_cached_tokens")),
            output_tokens=_nonnegative_int(totals.get("total_completion_tokens")),
        )
        tools, models = [], set()
        response_bytes = 0
        for step in doc["steps"]:
            if step["source"] != "agent":
                continue
            result["turns"] += 1
            models.add(step["model_name"])
            calls = step["tool_calls"]
            if not isinstance(calls, list):
                return result
            arm_calls = set()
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
                tools.append(name)
            for observation in (step.get("observation") or {}).get("results", []):
                if observation.get("source_call_id") in arm_calls:
                    content = observation.get("content")
                    if content is not None:
                        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
                        response_bytes += len(text.encode("utf-8"))
            message = step.get("message")
            if not calls and isinstance(message, str) and message.strip():
                result["final_answer"] = message
        result.update(agent_tools=tools, agent_tool_calls=len(tools), tool_response_bytes=response_bytes)
        if models == {model} and result["final_answer"] is not None:
            result["agent_error"] = context_error
        elif models and models != {model}:
            result["agent_error"] = "Devin export model did not match the requested model"
        else:
            result["agent_error"] = "Devin export did not contain a final answer"
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError):
        pass
    return result
