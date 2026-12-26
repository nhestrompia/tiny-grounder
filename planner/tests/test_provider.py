import json

import httpx

from grounder_planner.config import load_config
from grounder_planner.providers.llamacpp import LlamaCppProvider, parse_response
from grounder_planner.cli import parse_time_l

RESPONSE = {
    "choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
        {"id": "a1", "type": "function", "function": {"name": "snapshot", "arguments": "{}"}},
        {"id": "a2", "type": "function", "function": {"name": "act", "arguments": "{bad"}}]}}],
    "usage": {"prompt_tokens": 1500, "completion_tokens": 12},
    "timings": {"cache_n": 1200, "prompt_n": 300, "prompt_ms": 150.0, "predicted_n": 12, "predicted_ms": 240.0},
}


def test_parse_usage_and_calls():
    turn = parse_response(RESPONSE, 400.0)
    assert turn.usage.prompt_tokens == 1500 and turn.usage.cached_tokens == 1200 and turn.usage.prefill_tokens == 300
    assert turn.usage.cache_hit_rate == 0.8 and turn.usage.decode_ms == 240.0
    assert turn.tool_calls[0].name == "snapshot" and not turn.tool_calls[0].invalid
    assert turn.tool_calls[1].invalid.startswith("arguments are not JSON")


def test_payload_caches_prompt_and_thinking_flag():
    seen = {}

    def handler(request):
        seen.clear()
        seen.update(json.loads(request.content))
        return httpx.Response(200, json=RESPONSE)

    provider = LlamaCppProvider("http://x", client=httpx.Client(transport=httpx.MockTransport(handler)))
    provider.chat([{"role": "user", "content": "hi"}], [{"type": "function", "function": {"name": "snapshot"}}])
    assert seen["cache_prompt"] is True and seen["chat_template_kwargs"] == {"enable_thinking": False}
    assert seen["temperature"] == 0.0 and seen["tools"][0]["function"]["name"] == "snapshot"
    provider.chat([{"role": "user", "content": "hi"}], [], thinking=True)
    assert seen["chat_template_kwargs"] == {"enable_thinking": True} and "tools" not in seen
    assert "thinking_budget_tokens" not in seen


def test_grammar_requests_close_the_thought_channel_unless_thinking():
    seen = {}

    def handler(request):
        seen.clear()
        seen.update(json.loads(request.content))
        return httpx.Response(200, json=RESPONSE)

    provider = LlamaCppProvider("http://x", client=httpx.Client(transport=httpx.MockTransport(handler)))
    fmt = {"type": "json_schema", "json_schema": {"name": "decision", "schema": {"type": "object"}}}
    provider.chat([{"role": "user", "content": "hi"}], [], response_format=fmt)
    assert seen["response_format"] == fmt and seen["thinking_budget_tokens"] == 0
    provider.chat([{"role": "user", "content": "hi"}], [], thinking=True, response_format=fmt)
    assert "thinking_budget_tokens" not in seen


def test_pinned_configs_load(tmp_path):
    from pathlib import Path

    for path in sorted((Path(__file__).parent.parent / "configs").glob("*.toml")):
        cfg = load_config(path)
        if cfg.runtime.provider.startswith("scripted"):  # scripted traces load no model
            assert cfg.planner.arm in ("plain", "compact")
            continue
        if cfg.runtime.provider == "claude-cli":  # a reference arm through the Claude Code CLI: no local weights
            assert cfg.planner.arm == "compact" and cfg.model.repo.startswith("claude-")
            continue
        assert cfg.model.repo and len(cfg.model.revision) == 40 and cfg.model.file.endswith(".gguf")
        assert cfg.runtime.llama_cpp_build and cfg.planner.thinking is False and cfg.tool_commit
        assert cfg.record()["model"]["resolved_path"].endswith(cfg.model.file)


def test_time_l_parse():
    text = "  1.0 real\n  2841481184  maximum resident set size\n  3000000000  peak memory footprint\n"
    assert parse_time_l(text) == {"max_rss_bytes": 2841481184, "peak_footprint_bytes": 3000000000}


def test_compact_configs_differ_from_stock_only_in_the_arm():
    from pathlib import Path

    root = Path(__file__).parent.parent / "configs"
    for stock, compact in (("stock-e2b", "compact-e2b"), ("stock-e4b", "compact-e4b"), ("qwen3-8b", "compact-qwen3-8b")):
        a, b = load_config(root / f"{stock}.toml").record(), load_config(root / f"{compact}.toml").record()
        assert b["planner"].pop("arm") == "compact" and a["planner"].pop("arm") == "plain"
        for rec in (a, b):
            rec.pop("name"), rec.pop("source")
        assert a == b
