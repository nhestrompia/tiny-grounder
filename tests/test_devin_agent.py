import json
import stat
from contextlib import contextmanager

import pytest

from demo.cli_bench import foreign, parse_agent
from tools import canary
from tools.devin_agent import devin_command, find_devin, parse_devin, prepare_devin


def test_print_command_uses_newest_executable_install(tmp_path):
    def install(version, platform="darwin-aarch64", executable=True):
        binary = tmp_path / f".t3/tools/devin/{version}/{platform}/bin/devin"
        binary.parent.mkdir(parents=True)
        binary.touch()
        binary.chmod(0o700 if executable else 0o600)
        return binary

    install("3000.9.1")
    latest = install("3000.14.1")
    install("3000.15.0", platform="linux-x64")
    install("3000.16.0", executable=False)
    agent = parse_agent("devin:example-model")
    assert find_devin(tmp_path) == latest
    config, export = tmp_path / "temp config.json", tmp_path / "trace.json"
    assert devin_command(latest, agent.model, config, export, "prompt") == [
        str(latest), "--config", str(config), "--process-model", "in-process", "--model", "example-model",
        "--respect-workspace-trust", "false", "--permission-mode", "auto", "--sandbox",
        "--export", str(export), "--verbosity", "0", "-p", "prompt",
    ]


def test_isolated_home_contains_only_arm_config_and_auth(tmp_path):
    home, data = tmp_path / "real-home", tmp_path / "real-data"
    (data / "devin").mkdir(parents=True)
    (home / ".config/devin").mkdir(parents=True)
    (home / ".config/devin/mcp_config.json").write_text('{"mcpServers":{"foreign":{}}}')
    (data / "devin/credentials.toml").write_text("dummy auth")
    (data / "devin/plugin.json").write_text("foreign plugin")
    env = {
        "HOME": str(home), "XDG_DATA_HOME": str(data), "DEVIN_MODEL": "wrong",
        "DEPRECATED_SECRET": "none", "PLAYWRIGHT_BROWSERS_PATH": "/test/cache",
    }
    cwd, config, new_env = prepare_devin(tmp_path / "attempt", "ui", ["server", "--local"], tmp_path, env)
    assert not list(cwd.iterdir())
    assert new_env["HOME"] != env["HOME"] and new_env["XDG_DATA_HOME"] != env["XDG_DATA_HOME"]
    assert {"DEVIN_MODEL", "DEPRECATED_SECRET"}.isdisjoint(new_env)
    assert new_env["DEVIN_PLUGIN_DISCOVERY"] == "0"
    assert new_env["PLAYWRIGHT_BROWSERS_PATH"] == "/test/cache"
    new_data = tmp_path / "attempt/home/.local/share/devin"
    assert set(new_data.iterdir()) == {new_data / "credentials.toml", new_data / "cli"}
    assert (new_data / "cli/plugins_cache").is_file()
    assert (new_data / "credentials.toml").read_text() == "dummy auth"
    assert stat.S_IMODE((new_data / "credentials.toml").stat().st_mode) == 0o600
    settings = json.loads(config.read_text())
    assert not any(settings["read_config_from"].values())
    assert settings["subagents_enabled"] is False
    assert settings["permissions"]["allow"] == ["mcp__ui__*"]
    assert {"exec", "read", "write", "web_search", "webfetch", "browser_preview", "computer", "computer_use", "screenshot", "mcp_read_resource"} <= set(settings["permissions"]["deny"])
    assert json.loads(config.with_name("mcp_config.json").read_text()) == {
        "mcpServers": {"ui": {"command": "server", "args": ["--local"], "env": {"PYTHONPATH": str(tmp_path)}}},
    }


@pytest.fixture
def atif():
    def call(name, call_id, args=None):
        return {"function_name": name, "tool_call_id": call_id, "arguments": args or {}}

    return {
        "schema_version": "ATIF-v1.7",
        "steps": [
            {"source": "system", "message": '## Available MCP Servers\n\n{"servers":[{"name":"ui"}]}'},
            {"source": "system", "message": '<available_skills>\n- **devin-cli**: Docs. (source: /test/share/devin/docs)'},
            {"source": "user", "message": "Inspect the fixture."},
            {
                "source": "agent", "model_name": "test-model", "message": "",
                "tool_calls": [
                    call("mcp__ui__open", "a"),
                    call("mcp_call_tool", "b", {"server_name": "ui", "tool_name": "done"}),
                    call("exec", "c"),
                    call("mcp__other__read", "d"),
                    call("mcp_call_tool", "e", {"server_name": "other", "tool_name": "read"}),
                    call("mcp_list_tools", "f", {"server_name": "ui"}),
                    call("mcp_list_servers", "g"),
                    call("mcp_list_tools", "h", {"server_name": "other"}),
                ],
                "observation": {"results": [
                    {"source_call_id": "a", "content": "\u00e9"},
                    {"source_call_id": "b", "content": "OK"},
                    {"source_call_id": "c", "content": "Denied"},
                ]},
            },
            {"source": "agent", "model_name": "test-model", "message": "Finished.", "tool_calls": []},
        ],
        "final_metrics": {"total_prompt_tokens": 120, "total_cached_tokens": 30, "total_completion_tokens": 20},
    }


def test_atif_usage_and_scope(atif):
    parsed = parse_devin(json.dumps(atif), "ui", "test-model")
    assert parsed["agent_error"] is None
    assert (parsed["input_tokens"], parsed["cached_input_tokens"], parsed["output_tokens"]) == (120, 30, 20)
    assert (parsed["agent_tool_calls"], parsed["final_answer"], parsed["tool_response_bytes"]) == (8, "Finished.", 4)
    assert foreign(parsed["agent_tools"]) == ["exec", "mcp__other__read", "mcp_call_tool", "mcp_list_tools"]


def test_atif_falls_back_to_bytes_and_rejects_unverifiable_audit(atif):
    del atif["final_metrics"]
    result = parse_devin(json.dumps(atif), "ui", "test-model")
    assert result["input_tokens"] is None and result["tool_response_bytes"] == 4 and not result["agent_error"]
    assert parse_devin(json.dumps(atif), "ui", "wrong-model")["agent_error"]
    del next(step for step in atif["steps"] if step.get("source") == "agent")["tool_calls"]
    assert parse_devin(json.dumps(atif), "ui", "test-model")["agent_error"]
    assert parse_devin("{", "ui", "test-model")["agent_error"]


@pytest.mark.parametrize("message", [
    '## Available MCP Servers\n\n{"servers":[{"name":"ui"},{"name":"other"}]}',
    "<available_skills>\n- **user-extension**: Custom instructions. (source: /test/skills/user-extension/SKILL.md)",
])
def test_atif_rejects_exposed_user_config_even_if_not_used(atif, message):
    atif["steps"].insert(1, {"source": "system", "message": message})
    assert parse_devin(json.dumps(atif), "ui", "test-model")["agent_error"]


def test_canary_keeps_foreign_call_invalid_but_preserves_verification(tmp_path, monkeypatch, atif):
    from demo import cli_bench

    def fake_devin(agent, prompt, argv, cwd, timeout, log):
        log.write_text(json.dumps({
            "type": "summary", "done_called": True, "answer_ok": True, "calls": 2, "answer": "correct",
        }))
        return "", "", 0, False, parse_devin(json.dumps(atif), "ui", agent.model)

    monkeypatch.setattr(cli_bench, "run_devin", fake_devin)
    task = canary.Task("task", "web", "web", "read")
    verified = []

    @contextmanager
    def setup(_):
        def verify(attempt):
            verified.append(attempt)
            return attempt.answer == "correct"

        yield canary.Prepared("prompt", verify, canary.Attempt, "fake")

    def run(task, ready):
        return canary.run_arm(task, ready, arm="tiny-grounder", agent=parse_agent("devin:test-model"),
                              out=tmp_path, timeout=1, max_calls=5)

    row = canary.run_task(task, setup, run, "tiny-grounder")
    assert len(verified) == 1
    assert (row["status"], row["verified_success"], row["failure_class"]) == ("invalid", True, "harness or isolation")
    assert row["input_tokens_per_success"] is None
    assert "exec" in row["foreign_tools"]


def test_builtin_denies_do_not_block_screenshot_only_mcp_dispatch(tmp_path):
    home = tmp_path / "home"
    data = tmp_path / "data"
    (home / ".config/devin").mkdir(parents=True)
    (data / "devin").mkdir(parents=True)
    env = {"HOME": str(home), "XDG_DATA_HOME": str(data)}
    _cwd, config, _new_env = prepare_devin(tmp_path / "attempt", "screens", ["server"], tmp_path, env)
    permissions = json.loads(config.read_text())["permissions"]
    assert {"screenshot", "click", "type", "mcp_read_resource"} <= set(permissions["deny"])
    assert "mcp_call_tool" not in permissions["deny"]
    assert permissions["allow"] == ["mcp__screens__*"]


def test_atif_rejects_context_markers_in_user_steps(atif):
    atif["steps"][2]["message"] = 'prefix ## Available MCP Servers\n\n{"servers":[{"name":"ui"}]}'
    assert parse_devin(json.dumps(atif), "ui", "test-model")["agent_error"]
    atif["steps"][2]["message"] = "prefix <available_skills>"
    assert parse_devin(json.dumps(atif), "ui", "test-model")["agent_error"]
