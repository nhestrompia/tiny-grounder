"""Tool calls a model wrote as text instead of as structured calls (plain arm fallback).

Stock Gemma 4 E2B often answers with the calls spelled out in its reply, in the notation the tiny-grounder
conventions use (``open({'app':'Calculator'})``, ``act(actions=[...])``) or in Gemma's own tool-call markup
(``<|tool_call>call:act{...}<tool_call|>``), and llama-server then reports no tool call. The planner takes the
first such call that names a known tool and parses cleanly, and dispatches only that one: later calls in the same
reply were written before any receipt and are dropped, so the model sees the result before it plans the next step.

Parsing is literal only (``ast`` for the Python notation, a small reader for the Gemma markup): nothing is evaluated.
"""
from __future__ import annotations

import ast
import json
import re
from typing import Any

from .providers.base import ToolCall

NAME_RE = re.compile(r"(?<![\w.])([a-z_][a-z0-9_]*)\s*\(")
GEMMA_RE = re.compile(r"<\|tool_call>\s*call:([A-Za-z_][\w]*)\s*(\{.*?\})\s*<tool_call\|>", re.DOTALL)
LITERAL_NAMES = {"true": True, "false": False, "null": None, "none": None, "True": True, "False": False, "None": None}


def _literal(node: ast.AST) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and node.id in LITERAL_NAMES:
        return LITERAL_NAMES[node.id]
    if isinstance(node, ast.Dict):
        out = {}
        for k, v in zip(node.keys, node.values):
            if k is None:
                raise ValueError("dict unpacking")
            key = _literal(k)
            if not isinstance(key, (str, int, float, bool)):
                raise ValueError("bad key")
            out[str(key)] = _literal(v)
        return out
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_literal(e) for e in node.elts]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
        return -node.operand.value
    raise ValueError(f"not a literal: {type(node).__name__}")


def _balanced(text: str, start: int) -> int:
    """Index just past the parenthesis that closes the one at ``start``; -1 when unbalanced."""
    depth, quote, i = 0, "", start
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def _python_call(src: str, schema: dict[str, Any]) -> dict[str, Any] | None:
    try:
        node = ast.parse(src.strip(), mode="eval").body
    except SyntaxError:
        return None
    if not isinstance(node, ast.Call):
        return None
    try:
        args = {kw.arg: _literal(kw.value) for kw in node.keywords if kw.arg}
        positional = [_literal(a) for a in node.args]
    except ValueError:
        return None
    props = list((schema.get("properties") or {}).keys())
    required = list(schema.get("required") or [])
    if len(positional) == 1 and isinstance(positional[0], dict) and not args:
        given = positional[0]
        # act({'op': ...}) or open({'app': ...}): the dict is either the whole argument object or the first argument
        if given and set(given) <= set(props):
            return given
        first = (required or props or [None])[0]
        return {first: given} if first else None
    for name, value in zip(required or props, positional):
        args.setdefault(name, value)
    return args


def _gemma_value(text: str) -> Any:
    """Gemma markup: bare keys, strings wrapped in <|"|>...<|"|>. Turned into JSON, then parsed."""
    strings: list[str] = []

    def keep(m: re.Match[str]) -> str:
        strings.append(m.group(1))
        return f"\x00{len(strings) - 1}\x00"

    body = re.sub(r'<\|"\|>(.*?)<\|"\|>', keep, text, flags=re.DOTALL)
    body = re.sub(r"([{,]\s*)([A-Za-z_][\w]*)\s*:", r'\1"\2":', body)
    body = re.sub(r"\x00(\d+)\x00", lambda m: json.dumps(strings[int(m.group(1))]), body)
    return json.loads(body)


def parse_text_call(content: str, tools: dict[str, dict[str, Any]], call_id: str = "") -> ToolCall | None:
    """The first tool call written as text in ``content`` that names a tool in ``tools`` (name -> JSON schema)."""
    text = content or ""
    m = GEMMA_RE.search(text)
    if m and m.group(1) in tools:
        try:
            args = _gemma_value(m.group(2))
        except (json.JSONDecodeError, ValueError):
            args = None
        if isinstance(args, dict):
            return ToolCall(m.group(1), args, id=call_id)
    for m in NAME_RE.finditer(text):
        name = m.group(1)
        if name not in tools:
            continue
        end = _balanced(text, m.end() - 1)
        if end < 0:
            continue
        args = _python_call(f"{name}{text[m.end() - 1:end]}", tools[name])
        if isinstance(args, dict):
            return ToolCall(name, args, id=call_id)
        return None  # the first call named is malformed: do not skip ahead to a later, unobserved step
    return None
