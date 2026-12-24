"""Bench glue for planner:<config> agents (no model, no VM)."""
from __future__ import annotations

import json
import shlex

from demo.macapps.bench import parse_planner, resolve_agent
from tools import planner_agent


def test_config_resolution_and_command(tmp_path):
    assert planner_agent.is_planner("planner:stock-e2b") and not planner_agent.is_planner("qwen3:8b")
    assert planner_agent.config_path("planner:stock-e2b").name == "stock-e2b.toml"
    server = ["python", "-m", "grounder_tool.server.mcp_app", "--start-url", "http://x/a b"]
    cmd = planner_agent.planner_command("planner:stock-e2b", "Goal", "web", server, tmp_path / "t.jsonl",
                                        tmp_path / "r.json", 12, 90)
    assert cmd[cmd.index("--server-command") + 1] == shlex.join(server)
    assert cmd[cmd.index("--platform") + 1] == "web" and cmd[cmd.index("--max-turns") + 1] == "12"
    agent = resolve_agent("planner:stock-e2b")
    assert agent.kind == "planner" and agent.name == "planner:stock-e2b"


def test_parse_planner_fields(tmp_path):
    record = {"outcome": "done", "turns": 3, "calls": 3, "prompt_tokens": 900, "cached_tokens": 600, "prefill_tokens": 300,
              "generated_tokens": 40, "cache_hit_rate": 0.667, "first_dispatch_ms": 812.0, "peak_rss_mb": 70.0,
              "steps": [{"prefill_tokens": 200, "cache_hit_rate": 0.0}, {"prefill_tokens": 100, "cache_hit_rate": 0.9}]}
    (tmp_path / "r.json").write_text(json.dumps(record) + "\n")
    (tmp_path / "t.jsonl").write_text(json.dumps({"type": "call", "name": "open", "receipt": "{}"}) + "\n"
                                      + json.dumps({"type": "call", "name": "done", "receipt": "{}"}) + "\n")
    out = parse_planner(tmp_path / "r.json", tmp_path / "t.jsonl")
    assert out["input_tokens"] == 900 and out["output_tokens"] == 40 and out["agent_error"] == ""
    assert out["planner_first_dispatch_ms"] == 812.0 and out["planner_prefill_tokens_by_step"] == [200, 100]
    assert out["planner_tools_called"] == ["done", "open"] and out["cost_usd"] == 0.0
    missing = parse_planner(tmp_path / "none.json", tmp_path / "none.jsonl")
    assert missing["agent_error"] == "planner produced no result"
    assert planner_agent.trace_receipts(planner_agent.read_trace(tmp_path / "t.jsonl")) == ["{}"]
