#!/usr/bin/env python3
"""Replay r63 UIA results through the real multi-block serializer, offline."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
import re

import tiktoken

from grounder_tool.server.uia_text_blocks import compact_uia_text_blocks

ROOT = Path("/Users/nhestrompia/Projects/tiny-grounder/runs/windows/ab-r63/N-27d193d")
REF = re.compile(r"\b(?:u[0-9a-z]{2}:[0-9a-z]{3}|uia-\d+:r\d+:[^\s\"'<>]+)\b")
TOKENS = tiktoken.get_encoding("cl100k_base")


def _text(payload) -> str:
    if isinstance(payload, str):
        return payload
    return "".join(block.get("text", "") for block in payload or [] if isinstance(block, dict) and block.get("type") == "text")


def replay_trace(path: Path, totals: dict, tool_totals: dict, audit: dict) -> None:
    raw_available: set[str] = set()
    compact_available: set[str] = set()
    uses: dict[str, tuple[str, dict]] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        content = (event.get("message") or {}).get("content") or []
        if event.get("type") == "assistant":
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    args = block.get("input") or {}
                    for ref in REF.findall(json.dumps(args, ensure_ascii=False)):
                        if ref in raw_available and ref not in compact_available:
                            audit["lost"].append({"trace": path.name, "tool": block.get("name"), "ref": ref})
                        elif ref not in raw_available:
                            audit["invented"].append({"trace": path.name, "tool": block.get("name"), "ref": ref})
                    uses[str(block.get("id"))] = (str(block.get("name", "unknown")).rsplit("__", 1)[-1], args)
        elif event.get("type") == "user":
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                tool, _args = uses.get(str(block.get("tool_use_id")), ("unknown", {}))
                raw_result = _text(block.get("content"))
                raw_refs = set(REF.findall(raw_result))
                try:
                    envelope = json.loads(raw_result)
                except json.JSONDecodeError:
                    serialized = raw_result
                    refs = set(REF.findall(raw_result))
                else:
                    if not isinstance(envelope, dict):
                        serialized = raw_result
                        refs = set(REF.findall(raw_result))
                    else:
                        original, second = compact_uia_text_blocks(envelope)
                        if second is None:
                            serialized = raw_result
                            refs = set(REF.findall(raw_result))
                        else:
                            serialized = json.dumps(original, ensure_ascii=False, separators=(",", ":")) + second
                            refs = set(REF.findall(serialized))
                chars = len(serialized)
                n_tokens = len(TOKENS.encode(serialized))
                before_tokens = len(TOKENS.encode(raw_result))
                totals["chars"] += chars
                totals["tokens"] += n_tokens
                totals["chars_before"] += len(raw_result)
                totals["tokens_before"] += before_tokens
                tool_totals[tool]["calls"] += 1
                tool_totals[tool]["chars_before"] += len(raw_result)
                tool_totals[tool]["cl100k_before"] += before_tokens
                tool_totals[tool]["chars_after"] += chars
                tool_totals[tool]["cl100k_after"] += n_tokens
                raw_available.update(raw_refs)
                compact_available.update(refs)


def main() -> None:
    results = [json.loads(line) for line in (ROOT / "results.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    totals = Counter()
    tools = defaultdict(Counter)
    audit = {"lost": [], "invented": []}
    for record in results:
        trace = ROOT / "logs" / str(record.get("agent_log") or "")
        if trace.exists():
            replay_trace(trace, totals, tools, audit)
    print(json.dumps({
        "source": str(ROOT),
        "tokenizer": "tiktoken cl100k_base proxy",
        "records": len(results),
        "total": {
            "calls": sum(value["calls"] for value in tools.values()),
            "chars_before": totals["chars_before"], "cl100k_before": totals["tokens_before"],
            "chars_after": totals["chars"], "cl100k_after": totals["tokens"],
            "char_change_pct": round((totals["chars"] / totals["chars_before"] - 1) * 100, 2),
            "token_change_pct": round((totals["tokens"] / totals["tokens_before"] - 1) * 100, 2),
        },
        "tools": {name: dict(counts) for name, counts in sorted(tools.items())},
        "lost_ref_uses": audit["lost"],
        "agent_invented_ref_uses": audit["invented"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
