"""Benchmark logging and completion accounting for the revisioned MCP server.

This module is deliberately transport-neutral: `BenchRecorder.invoke` wraps the same core operations the
ordinary stdio binding exposes. It writes the JSONL contract consumed by `demo.cli_bench` without making the
production query/action semantics depend on the benchmark harness.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from grounder.records import Page
from grounder_tool.server.errors import DONE_ARGUMENT_CONFLICT
from grounder_tool.server.serialization import jsonable
from grounder_tool.server.visual import ImageToolResult

RESULT_LOG_CHARS = 4000
IMAGE_PX_PER_TOKEN = 750


def check_page_success(check: dict[str, str], url: str, text: str) -> bool:
    """Evaluate the small page-check language shared by the benchmark task files."""
    return all(
        {
            "url_contains": lambda value: value in url,
            "url_regex": lambda value: re.search(value, url) is not None,
            "text_contains": lambda value: value.casefold() in text.casefold(),
            "text_not_contains": lambda value: value.casefold() not in text.casefold(),
            "text_regex": lambda value: re.search(value, text, re.IGNORECASE | re.DOTALL) is not None,
        }[key](value)
        for key, value in check.items()
    )


def answer_matches(answer_regex: str, answer: str) -> bool:
    return not answer_regex or re.search(answer_regex, answer or "", re.IGNORECASE) is not None


def page_text(page: Page | None) -> str:
    """Text of the last committed extraction, without touching a thread-bound browser adapter."""
    if page is None:
        return ""
    parts = [element.text for element in page.elements if element.text]
    for collection in page.collections:
        parts.extend(cell.text for row in collection.rows for cell in row.cells if cell.text)
    return "\n".join(parts)


class BenchRecorder:
    """Count, redact-neutralise and log MCP calls for one benchmark attempt."""

    def __init__(
        self,
        core,
        *,
        log_path: str | Path,
        task_id: str,
        goal: str,
        check: dict[str, str],
        config: str = "grounder-mcp",
        max_calls: int = 60,
        answer_regex: str = "",
        require_done: bool = False,
    ) -> None:
        self.core = core
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.log_path.open("a", encoding="utf-8")
        self.task_id = task_id
        self.goal = goal
        self.check = dict(check)
        self.config = config
        self.max_calls = max_calls
        self.answer_regex = answer_regex
        self.require_done = require_done
        self.started = time.perf_counter()
        self.calls = 0
        self.steps = 0
        self.errors = 0
        self.chars = 0
        self.image_bytes = 0
        self.images = 0
        self.image_tokens = 0
        self.done_called = False
        self.done_response_ok = False
        self.answer = ""
        self.finished = False
        self._lock = threading.RLock()

    def _log(self, event: dict[str, Any]) -> None:
        self._fh.write(json.dumps(jsonable(event), ensure_ascii=False) + "\n")
        self._fh.flush()

    def _overhead_totals(self) -> dict[str, float]:
        safety = sum(float(getattr(adapter, "safety_ms_total", 0.0)) for adapter in self.core.adapters.values())
        settle = sum(float(getattr(adapter, "settle_ms_total", 0.0)) for adapter in self.core.adapters.values())
        return {
            "safety_ms": safety,
            "settle_ms": settle,
            "proxy_ms": 0.0,
            "harness_overhead_ms": safety + settle,
        }

    def _final_page(self) -> Page | None:
        active = ""
        for adapter in self.core.adapters.values():
            active = active or str(getattr(adapter, "active_surface", "") or "")
        state = self.core.states.get(active) if active else None
        if state is not None and state.page is not None:
            return state.page
        for candidate in reversed(list(self.core.states.values())):
            if candidate.page is not None:
                return candidate.page
        return None

    def summary(self, reason: str) -> dict[str, Any]:
        page = self._final_page()
        url = page.url if page is not None else ""
        check_ok = check_page_success(self.check, url, page_text(page)) if page is not None else False
        if self.require_done:
            answer_ok = self.done_called and self.done_response_ok and answer_matches(self.answer_regex, self.answer)
        else:
            answer_ok = (not self.done_called or self.done_response_ok) and answer_matches(
                self.answer_regex, self.answer if self.done_called else ""
            )
        return {
            **self._overhead_totals(),
            "startup_settle_ms": 0.0,
            "type": "summary",
            "reason": reason,
            "task_id": self.task_id,
            "config": self.config,
            "goal": self.goal,
            "success": check_ok and answer_ok,
            "check_ok": check_ok,
            "answer_ok": answer_ok,
            "answer_regex": self.answer_regex,
            "done_called": self.done_called,
            "answer": self.answer,
            "final_url": url,
            "calls": self.calls,
            "steps": self.steps,
            "errors": self.errors,
            "tool_chars": self.chars,
            "image_bytes": self.image_bytes,
            "images": self.images,
            "image_tokens_est": self.image_tokens,
            "replay": False,
            "replay_requests": 0,
            "replay_misses": 0,
            "replay_miss_urls": [],
            "replay_network_failures": 0,
            "replay_live_requests": 0,
            "seconds": round(time.perf_counter() - self.started, 2),
        }

    def finish(self, reason: str) -> None:
        """Write the summary once (first of done, exit or signal wins) and close the log."""
        with self._lock:
            if self.finished:
                return
            self.finished = True
            self._log(self.summary(reason))
            self._fh.close()

    @staticmethod
    def _payload(text: str) -> dict[str, Any]:
        try:
            parsed = json.loads(text)
        except (TypeError, json.JSONDecodeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @staticmethod
    def _error_payload(code: str, detail: str) -> str:
        return json.dumps({
            "surface": "",
            "revision": 0,
            "error": {"code": code, "detail": detail},
        }, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _attempted_answer(args: dict[str, Any]) -> str:
        if args.get("answer") is not None:
            value = args["answer"]
        else:
            result = args.get("result")
            if isinstance(result, dict) and "answered" in result:
                value = result["answered"]
            elif isinstance(result, dict) and result.get("type") == "answered":
                value = result.get("value")
            else:
                value = result
        if isinstance(value, str):
            return value
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(value or "")

    def _record_done_answer(self, payload: dict[str, Any], args: dict[str, Any]) -> None:
        self.done_response_ok = "error" not in payload
        if not self.done_response_ok:
            self.answer = self._attempted_answer(args)  # preserve the terminal attempt for the official scorer/audit
            return
        result = ((payload.get("data") or {}).get("result") or {}) if isinstance(payload, dict) else {}
        if result.get("type") == "answered":
            try:
                self.answer = json.dumps(result.get("value"), ensure_ascii=False)
            except (TypeError, ValueError):
                self.answer = str(result.get("value", ""))
        elif result.get("type"):
            self.answer = json.dumps({key: result.get(key) for key in ("type", "reason") if key in result}, ensure_ascii=False)

    def _image_facts(self, payload: dict[str, Any], text: str) -> dict[str, Any]:
        data = payload.get("data") or {}
        image_meta = data.get("image") if isinstance(data.get("image"), dict) else {}
        size = image_meta.get("size") if isinstance(image_meta.get("size"), list) else []
        if str(image_meta.get("mime_type", "")).startswith("image/") and len(size) == 2:
            try:
                width, height = int(size[0]), int(size[1])
                raw_len = int(image_meta.get("bytes") or 0)
            except (TypeError, ValueError):
                width = height = raw_len = 0
            if width > 0 and height > 0 and raw_len > 0:
                return {"image_bytes": raw_len, "width": width, "height": height}
        if data.get("mime_type") != "image/png" or not data.get("image_base64"):
            return {}
        raw_len = len(data["image_base64"]) * 3 // 4
        width = height = 0
        frame_size = ((data.get("coordinate_frame") or {}).get("image_size") or [])
        try:
            width, height = int(frame_size[0]), int(frame_size[1])
        except (TypeError, ValueError, IndexError):
            width = height = 0
        try:
            import struct

            png = base64.b64decode(data["image_base64"])
            if png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) >= 24:
                width, height = struct.unpack(">II", png[16:24])
        except (ValueError, struct.error):
            pass
        return {"image_bytes": raw_len, "width": width, "height": height}

    def ready(self) -> None:
        """Mark the point at which the MCP transport can accept its first initialize/request exchange."""
        self._log({"type": "ready", "wall_time": time.time(), "startup_ms": round((time.perf_counter() - self.started) * 1000)})

    def invoke(self, name: str, operation: Callable[[], str | ImageToolResult], args: dict[str, Any]) -> str | ImageToolResult:
        """Run one tool operation, log its exact envelope, and enforce the terminal/call budget."""
        with self._lock:
            if self.finished:
                return self._error_payload("task_finished", "the task is over")
            before = self._overhead_totals()
            t0 = time.perf_counter()
            event: dict[str, Any] = {"type": "call", "n": self.calls + 1, "name": name, "args": jsonable(args)}
            if self.calls >= self.max_calls and name != "done":
                result = self._error_payload(
                    "call_budget_exceeded",
                    f"call budget of {self.max_calls} used up; call done now",
                )
            else:
                self.calls += 1
                self.steps += name == "act"
                try:
                    result = operation()
                except Exception as exc:  # the benchmark log must see defects that escape the core boundary
                    result = self._error_payload("internal_error", f"{type(exc).__name__}: {exc}")
            text = result.text if isinstance(result, ImageToolResult) else result
            payload = self._payload(text)
            is_error = "error" in payload
            self.errors += is_error
            self.chars += len(text)
            event.update({
                "n": self.calls,
                "is_error": is_error,
                "chars": len(text),
                "result": text[:RESULT_LOG_CHARS],
                "ms": round((time.perf_counter() - t0) * 1000),
                "extract_ms": 0.0,
                "rank_ms": 0.0,
            })
            after = self._overhead_totals()
            event.update({key: after[key] - before[key] for key in ("safety_ms", "settle_ms", "proxy_ms")})
            image = self._image_facts(payload, text)
            if image:
                self.image_bytes += image["image_bytes"]
                self.images += 1
                self.image_tokens += -(-image["width"] * image["height"] // IMAGE_PX_PER_TOKEN) if image["width"] else 0
                event.update(image)
            self._log(event)
            done_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            blocked_done = done_data.get("acknowledged") is False and isinstance(done_data.get("check"), dict)
            if name == "done" and (payload.get("error") or {}).get("code") != DONE_ARGUMENT_CONFLICT and not blocked_done:
                self.done_called = True
                self._record_done_answer(payload, args)
                self.finish("done")
            return result
