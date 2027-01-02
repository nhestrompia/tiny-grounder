import json

from tools import planner_model_screen as screen


def _write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_screen_summary_counts_labels_and_throughput(tmp_path):
    m = tmp_path / "compact-x"
    _write(m / "web" / "results.jsonl", [
        {"task_id": "a", "success": True, "planner_first_dispatch_ms": 500},
        {"task_id": "a", "success": False, "outcome": "stalled", "planner_outcome": "stalled", "planner_calls": 4,
         "planner_errors_by_code": {"unknown_surface": 3}, "planner_first_dispatch_ms": 900},
    ])
    _write(m / "targeted" / "results.jsonl", [
        {"scenario": "retention", "passed": False, "outcome": "turn_cap", "calls": 10, "errors_by_code": {}, "first_dispatch_ms": 700},
    ])
    _write(m / "fx" / "results.jsonl", [
        {"task_id": "fx-staff-ask-1", "success": False, "outcome": "wrong_ending",
         "turn_results": [{"index": 0, "outcome": "wrong_ending", "issues": ["expected ask"]}]},
    ])
    _write(m / "fx" / "logs" / "r.planner.jsonl", [
        {"type": "mcp_ready", "time": 1.0},
        {"type": "model_step", "generated_tokens": 50, "decode_ms": 1000, "prefill_tokens": 400, "prefill_ms": 200, "prompt_tokens": 900,
         "reasoning_chars": 12},
        {"type": "call", "time": 1.2, "auto": "initial"},
        {"type": "call", "time": 1.5},
    ])
    _write(m / "sessions" / "results.jsonl", [
        {"id": "inv-a", "platform": "desktop", "turns": [{"say": "spec row"}]},
        {"run_id": "r1", "task_id": "inv-a", "success": False, "valid": True,
         "turns": [{"index": 0, "passed": True}, {"index": 1, "passed": False, "reasons": ["wrong_answer"]}]},
    ])
    (m / "llama-memory.json").write_text(json.dumps({"max_rss_mb": 1800.0, "peak_footprint_mb": 1200.0}))
    s = screen.model_summary(tmp_path, "compact-x")
    assert s["labels"] == {"translation": 1, "model": 3}
    assert "turn 2: wrong_answer" in screen.render(tmp_path, ["compact-x"])
    assert s["first_dispatch_median"] == 700 and s["decode_tok_s"] == 50.0 and s["prefill_tok_s"] == 2000.0
    assert screen.trace_stats(m)["first_dispatch_from_traces_ms"] == [500.0]
    assert s["reasoning_chars"] == 12 and s["median_generated_per_step"] == 50
    text = screen.render(tmp_path, ["compact-x"])
    assert "| compact-x | 1/2 | 0/1 | 0/1 | – | 0/1 (turns 1/2) |" in text
    assert "| expected ask | 1 |" in text
    assert "turn 1: wrong_ending (expected ask)" in text and "| 1800 | 1200 |" in text and "| 50 | 900 | 12 |" in text
