#!/usr/bin/env python3
"""Estimate r61 N result savings from replacing revisioned UIA refs with r63 aliases.

This is a transcript replay, not an adapter execution: it rewrites only reference values
inside recorded tool results, keeps all other JSON content, and audits later tool inputs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

LONG_REF = re.compile(r"^(?P<surface>[^:\s]+):r(?P<revision>\d+):(?P<node>[^:\s]+)$")
COMPACT_REF = re.compile(r"^r(?P<revision>\d+):(?P<node>[^:\s]+)$")
SHORT_REF = re.compile(r"^u[0-9a-z]{2}:[0-9a-z]{3}$")
BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def base36(value: int, width: int) -> str:
    out = ""
    for _ in range(width):
        value, remainder = divmod(value, 36)
        out = BASE36[remainder] + out
    if value:
        raise ValueError("alias space exhausted")
    return out


class AliasMap:
    def __init__(self, node_width: int) -> None:
        self.node_width = node_width
        self.surface_alias: dict[str, str] = {}
        self.node_alias: dict[tuple[str, str], str] = {}
        self.node_owner: dict[str, dict[str, str]] = defaultdict(dict)
        self.next_node: dict[str, int] = defaultdict(int)
        self.next_surface = 0

    def short(self, surface: str, node: str) -> str:
        if surface not in self.surface_alias:
            self.surface_alias[surface] = base36(self.next_surface, 2)
            self.next_surface += 1
        key = (surface, node)
        if key not in self.node_alias:
            capacity = 36**self.node_width
            if self.node_width == 3:
                ordinal = self.next_node[surface]
                if ordinal >= capacity:
                    raise ValueError("node alias space exhausted")
                self.next_node[surface] = ordinal + 1
                self.node_alias[key] = base36(ordinal, self.node_width)
            else:
                seed = int.from_bytes(hashlib.sha256(node.encode()).digest()[:8], "big") % capacity
                for offset in range(capacity):
                    candidate = base36((seed + offset) % capacity, self.node_width)
                    owner = self.node_owner[surface].get(candidate)
                    if owner in (None, node):
                        self.node_owner[surface][candidate] = node
                        self.node_alias[key] = candidate
                        break
                else:
                    raise ValueError("node alias space exhausted")
            if key not in self.node_alias:
                raise ValueError("node alias space exhausted")
        return f"u{self.surface_alias[surface]}:{self.node_alias[key]}"


def reference_parts(value: Any, current_surface: str | None) -> tuple[str, str] | None:
    if not isinstance(value, str):
        return None
    match = LONG_REF.fullmatch(value)
    if match:
        return match.group("surface"), match.group("node")
    match = COMPACT_REF.fullmatch(value)
    if match and current_surface:
        return current_surface, match.group("node")
    return None


def rewrite_refs(value: Any, aliases: AliasMap, current_surface: str | None) -> Any:
    if isinstance(value, list):
        return [rewrite_refs(item, aliases, current_surface) for item in value]
    if isinstance(value, dict):
        out = {}
        for key, child in value.items():
            if key == "ref":
                parts = reference_parts(child, current_surface)
                out[key] = aliases.short(*parts) if parts else child
            else:
                out[key] = rewrite_refs(child, aliases, current_surface)
        return out
    return value


def input_refs(value: Any, current_surface: str | None) -> list[tuple[str, str, str]]:
    found = []
    if isinstance(value, list):
        for item in value:
            found.extend(input_refs(item, current_surface))
    elif isinstance(value, dict):
        for key, child in value.items():
            if key == "ref":
                parts = reference_parts(child, current_surface)
                if parts:
                    found.append((str(child), *parts))
            else:
                found.extend(input_refs(child, current_surface))
    return found


def walk_refs(value: Any, current_surface: str | None) -> list[tuple[str, str]]:
    found = []
    if isinstance(value, list):
        for item in value:
            found.extend(walk_refs(item, current_surface))
    elif isinstance(value, dict):
        for key, child in value.items():
            if key == "ref":
                parts = reference_parts(child, current_surface)
                if parts:
                    found.append(parts)
            else:
                found.extend(walk_refs(child, current_surface))
    return found


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path, help="directory containing N-29c805a/logs/*.agent.jsonl")
    args = parser.parse_args()
    logs = args.root / "logs" if (args.root / "logs").is_dir() else args.root
    try:
        import tiktoken
        encoder = tiktoken.get_encoding("cl100k_base")
        token_note = "cl100k_base proxy (not Haiku billing tokens)"
        token_count = lambda value: len(encoder.encode(value))
    except Exception:
        token_note = "unavailable"
        token_count = None
    lost: list[tuple[str, str, str]] = []
    variants = {}
    for width in (8, 3):
        totals: dict[str, Counter[str]] = defaultdict(Counter)
        parsed_ok = 0
        paths = sorted(logs.glob("*.agent.jsonl"))
        for path in paths:
            aliases = AliasMap(width)
            available: set[tuple[str, str]] = set()
            current_surface: str | None = None
            pending: dict[str, tuple[str, dict[str, Any]]] = {}
            for line in path.read_text(errors="replace").splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("type") == "assistant":
                    for item in (row.get("message") or {}).get("content") or []:
                        if item.get("type") != "tool_use":
                            continue
                        name = str(item.get("name", "")).split("__")[-1]
                        tool_input = item.get("input") or {}
                        pending[str(item.get("id"))] = (name, tool_input)
                        if width == 3:
                            for raw, surface, node in input_refs(tool_input, current_surface):
                                if (surface, node) not in available:
                                    lost.append((path.name, name, raw))
                if row.get("type") != "user":
                    continue
                for item in (row.get("message") or {}).get("content") or []:
                    if item.get("type") != "tool_result":
                        continue
                    pending_row = pending.pop(str(item.get("tool_use_id", "")), None)
                    if pending_row is None:
                        continue
                    name, _tool_input = pending_row
                    for block in item.get("content") or []:
                        if not isinstance(block, dict) or block.get("type") != "text":
                            continue
                        text = block.get("text", "")
                        try:
                            parsed = json.loads(text)
                        except (TypeError, json.JSONDecodeError):
                            before = after = text
                        else:
                            parsed_ok += 1
                            if isinstance(parsed, dict):
                                current_surface = str(parsed.get("surface") or current_surface or "") or None
                            rewritten = rewrite_refs(parsed, aliases, current_surface)
                            before = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
                            after = json.dumps(rewritten, ensure_ascii=False, separators=(",", ":"))
                            for surface, node in walk_refs(parsed, current_surface):
                                available.add((surface, node))
                        totals[name]["calls"] += 1
                        totals[name]["before_chars"] += len(before)
                        totals[name]["after_chars"] += len(after)
                        if token_count:
                            totals[name]["before_tokens"] += token_count(before)
                            totals[name]["after_tokens"] += token_count(after)
        variants[width] = (totals, parsed_ok, len(paths))

    print(f"source={logs}; token estimate={token_note}")
    for width in (8, 3):
        totals, parsed_ok, session_count = variants[width]
        label = "12-char refs" if width == 8 else "7-char refs"
        print(f"\n{label}: transcripts={session_count}; parsed tool results={parsed_ok}")
        print("tool,calls,before_chars,after_chars,saved_chars,before_tokens,after_tokens,saved_tokens")
        all_counts = Counter()
        for tool in sorted(totals):
            row = totals[tool]
            before_t = row.get("before_tokens", 0)
            after_t = row.get("after_tokens", 0)
            print(f"{tool},{row['calls']},{row['before_chars']},{row['after_chars']},"
                  f"{row['before_chars']-row['after_chars']},{before_t},{after_t},{before_t-after_t}")
            all_counts.update(row)
        print(f"TOTAL,{all_counts['calls']},{all_counts['before_chars']},{all_counts['after_chars']},"
              f"{all_counts['before_chars']-all_counts['after_chars']},{all_counts['before_tokens']},"
              f"{all_counts['after_tokens']},{all_counts['before_tokens']-all_counts['after_tokens']}")
    unique_lost = list(dict.fromkeys(lost))
    print(f"\nlost-ref audit: {len(unique_lost)} ref uses lacked an earlier tool-result ref")
    for filename, tool, ref in unique_lost[:25]:
        print(f"  {filename} {tool}: {ref}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
