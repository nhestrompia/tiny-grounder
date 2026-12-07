from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.model_oracle import (
    MODEL_SAVABLE,
    NECESSARY,
    Call,
    automatic_label,
    claude_call_token_usage,
    codex_call_token_usage,
    load_attempts,
    parse_selector,
)


def test_parse_selector_expands_ranges_and_singletons() -> None:
    assert parse_selector("1,3-5,9") == {1, 3, 4, 5, 9}


def test_claude_usage_deduplicates_streamed_message_and_shares_batched_input(tmp_path: Path) -> None:
    rows = [
        {
            "type": "assistant",
            "message": {
                "id": "m1",
                "content": [{"type": "thinking"}],
                "usage": {"input_tokens": 10, "cache_creation_input_tokens": 90, "cache_read_input_tokens": 100},
            },
        },
        {
            "type": "assistant",
            "message": {
                "id": "m1",
                "content": [
                    {"type": "tool_use", "id": "a"},
                    {"type": "tool_use", "id": "b"},
                ],
                "usage": {"input_tokens": 10, "cache_creation_input_tokens": 90, "cache_read_input_tokens": 100},
            },
        },
    ]
    path = tmp_path / "agent.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert claude_call_token_usage(path) == [100, 100]


def test_codex_estimate_is_monotonic_and_normalised(tmp_path: Path) -> None:
    path = tmp_path / "agent.jsonl"
    rows = []
    for i, size in enumerate((10, 100, 500)):
        rows.append(
            {
                "type": "item.completed",
                "item": {"type": "mcp_tool_call", "arguments": {"x": "x" * size}, "result": {"content": []}},
            }
        )
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    values = codex_call_token_usage(path, 30_000, 3)
    assert len(values) == 3
    assert values == sorted(values)
    assert abs(sum(values) - 30_000) <= 2


def test_same_args_on_different_revisions_are_not_duplicates() -> None:
    def row(n: int, revision: int) -> Call:
        return Call(
            rid="r",
            n=n,
            name="read_rows",
            args={"collection": "Items Ordered"},
            is_error=False,
            chars=100,
            result=f'{{"surface":"web-1","revision":{revision},"kind":"read_rows"}}',
            error_code="",
        )

    label = automatic_label(row(2, 8), [row(1, 7), row(2, 8)], "grounder")
    assert label.cls == NECESSARY


def test_exact_same_page_repeat_is_navigator_savable() -> None:
    def row(n: int) -> Call:
        return Call(
            rid="r",
            n=n,
            name="open",
            args={"destination": "https://example.test/order/1"},
            is_error=False,
            chars=100,
            result='{"data":{"status":"arrived"}}',
            error_code="",
        )

    label = automatic_label(row(2), [row(1), row(2)], "grounder")
    assert label.cls == MODEL_SAVABLE
    assert label.job == "next_step_navigator"


def test_frozen_explore128_labels_cover_official_call_counts() -> None:
    root = Path("runs/webarena/explore128")
    if not (root / "logs").is_dir() or not (root / "scores.jsonl").exists():
        pytest.skip("requires ignored runs/webarena/explore128 artifacts")
    rows = load_attempts(root / "logs", root / "scores.jsonl")
    counts = {arm: sum(len(r) for r in rows.values() if r[0]["arm"] == arm) for arm in {"grounder", "pw-mcp"}}
    assert counts == {"grounder": 871, "pw-mcp": 734}
    assert all(row["class"] for rid_rows in rows.values() for row in rid_rows)
