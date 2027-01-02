"""Readers for recorded trajectories: Claude Code stream-json transcripts (direct MCP) and compact planner traces."""
from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from .replay import RecCall


def _rows(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                yield row


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    texts = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text":
            texts.append(str(block.get("text") or ""))
    return "\n".join(texts)


@dataclass
class ClaudeTrace:
    calls: list[RecCall] = field(default_factory=list)  # first user turn only
    user_turns: int = 1
    later_calls: int = 0  # calls made after a later user turn (not converted)
    tools: list[str] = field(default_factory=list)


def read_claude(path: str | Path, keep_empty: bool = False) -> ClaudeTrace:
    """The first user turn's MCP calls with their receipts, in call order, and the narration before each call.
    Calls whose result has no text (an image-only screenshot, or no result at all) are left out unless
    ``keep_empty``; the native-call builder keeps them so it can see where a run used an image."""
    out = ClaudeTrace()
    pending: dict[str, RecCall] = {}
    order: list[str] = []
    narration: list[str] = []
    seen_prompt = False
    turn = 0
    for row in _rows(Path(path)):
        kind = row.get("type")
        if kind == "system" and row.get("subtype") == "init":
            out.tools = [str(t).split("__")[-1] for t in row.get("tools") or [] if str(t).startswith("mcp__")]
            continue
        msg = row.get("message") if isinstance(row.get("message"), dict) else {}
        content = msg.get("content")
        if kind == "user":
            if isinstance(content, str) or (isinstance(content, list) and any(
                    isinstance(b, dict) and b.get("type") == "text" for b in content)
                    and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)):
                if seen_prompt:
                    turn += 1
                    out.user_turns += 1
                seen_prompt = True
                continue
            for block in content or []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    call = pending.get(str(block.get("tool_use_id")))
                    if call is not None:
                        call.text = _result_text(block.get("content"))
                        call.is_error = bool(block.get("is_error"))
        elif kind == "assistant":
            for block in content or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    narration.append(str(block.get("text") or ""))
                elif block.get("type") == "tool_use":
                    name = str(block.get("name") or "")
                    if not name.startswith("mcp__"):
                        continue
                    if turn > 0:
                        out.later_calls += 1
                        continue
                    call = RecCall(name.split("__")[-1], block.get("input") if isinstance(block.get("input"), dict) else {},
                                   "", reason=" ".join(narration))
                    narration = []
                    pending[str(block.get("id"))] = call
                    order.append(str(block.get("id")))
    out.calls = [pending[i] for i in order if keep_empty or pending[i].text or pending[i].tool == "done"]
    return out


def _value(v: Any) -> Any:
    """Planner traces written by older code stringify nested values; read them back when they look like literals."""
    if isinstance(v, str) and v[:1] in "[{(" :
        for loader in (json.loads, ast.literal_eval):
            try:
                return loader(v)
            except (ValueError, SyntaxError, json.JSONDecodeError):
                continue
    return v


@dataclass
class CompactTurn:
    """One compact session (one user turn of a conversation) and its accepted decisions."""
    index: int
    goal: str
    system: str
    platform: str
    desktop_os: str
    steps: list[dict[str, Any]] = field(default_factory=list)  # {user, decision, op, ok, after_error}
    passed: bool | None = None
    outcome: str = ""
    utterance: str = ""
    goal_source: str = ""


def read_compact(path: str | Path) -> list[CompactTurn]:
    """Accepted decisions of a compact planner trace, grouped by session. A decision is kept with ``ok`` False when
    the call it made failed (the server returned an error), so the builder can drop it and keep the recovery."""
    turns: list[CompactTurn] = []
    cur: CompactTurn | None = None
    last_step: dict[str, Any] | None = None
    pending: dict[str, Any] | None = None
    utter_index = -1
    utter_text = ""
    after_error = False
    for row in _rows(Path(path)):
        kind = row.get("type")
        if kind == "utterance":
            utter_index = int(_value(row.get("index")) or 0) if str(row.get("index", "")).isdigit() else utter_index + 1
            utter_text = str(row.get("text") or "")
        elif kind == "session_start" and row.get("arm") == "compact":
            cur = CompactTurn(max(utter_index, 0), str(row.get("goal") or ""), str(row.get("system_prompt") or ""),
                              str(row.get("platform") or ""), str(row.get("desktop_os") or ""), utterance=utter_text)
            turns.append(cur)
            after_error = False
        elif kind == "model_step" and cur is not None:
            last_step = row
        elif kind == "rejected":
            last_step = None
        elif kind == "decision" and cur is not None and last_step is not None:
            step_no = int(_value(last_step.get("turn")) or len(cur.steps) + 1)
            user = f"{cur.goal.strip()}\n\n--- Current state (step {step_no}) ---\n{last_step.get('state')}"
            decision = _value(row.get("decision"))
            pending = {"user": user, "content": str(last_step.get("content") or ""), "decision": decision,
                       "op": decision.get("op") if isinstance(decision, dict) else None, "ok": True,
                       "after_error": after_error, "tool": row.get("tool"), "terminal": row.get("terminal")}
            cur.steps.append(pending)
            last_step = None
            if not row.get("tool"):
                pending = None  # ask/stop/read/open_doc: nothing to wait for
        elif kind == "call" and pending is not None and not row.get("auto"):
            ok = str(row.get("ok")) in ("True", "true") or row.get("ok") is True
            pending["ok"] = ok
            after_error = not ok
            pending = None
        elif kind == "session_end" and cur is not None:
            cur.outcome = str(row.get("outcome") or "")
        elif kind == "turn_checked":
            idx = int(_value(row.get("index")) or 0)
            passed = str(row.get("passed")) in ("True", "true") or row.get("passed") is True
            for t in turns:
                if t.index == idx:
                    t.passed = passed
        elif kind == "turn_end":
            idx = int(_value(row.get("index")) or 0)
            for t in turns:
                if t.index == idx and t.goal_source == "":
                    t.goal_source = "turn"
        elif kind == "result":
            history = _value(row.get("goal_history")) or []
            for h in history if isinstance(history, list) else []:
                for t in turns:
                    if isinstance(h, dict) and t.index == h.get("turn"):
                        t.goal_source = str(h.get("source") or t.goal_source)
    return turns
