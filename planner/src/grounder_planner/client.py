"""Persistent MCP stdio client for the installed tiny-grounder executable.

The planner never imports tiny-grounder; everything here is derived from the MCP wire format and the
documented receipt envelope: ``{"surface", "revision", "kind", "data"}`` on success and
``{"surface", "revision", "error": {"code", "detail", ...}}`` on failure.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from typing import Any, Iterator

from mcp import ClientSession, StdioServerParameters

from .lines import parse_line_receipt
from mcp.client.stdio import stdio_client

REF_PATTERN = re.compile(r"\b(?:web-\d+|ax-[^\s:\"']+|uia-[^\s:\"']+):r\d+:[A-Za-z0-9_.-]+")
# Windows UIA receipts hand out short aliases: u<surface>:<node>, base 36 (u01:006).
SHORT_REF_PATTERN = re.compile(r"u[0-9a-z]{2}:[0-9a-z]{3}")


class GrounderError(RuntimeError):
    """A tool call that the server answered with an error envelope (or the transport failed)."""

    def __init__(self, code: str, detail: str = "", receipt: "Receipt | None" = None) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
        self.receipt = receipt


class StaleRefError(GrounderError):
    pass


class PartialCoverageError(GrounderError):
    pass


class ServerError(GrounderError):
    pass


@dataclass(frozen=True)
class ToolInfo:
    name: str
    description: str
    schema: dict[str, Any]

    def openai(self) -> dict[str, Any]:
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": self.schema}}


@dataclass(frozen=True)
class Receipt:
    tool: str
    text: str
    ok: bool
    kind: str = ""
    surface: str = ""
    revision: int | None = None
    data: Any = None
    error_code: str = ""
    error_detail: str = ""
    refs: tuple[str, ...] = ()
    readback: tuple[dict[str, Any], ...] = ()
    coverage: tuple[dict[str, Any], ...] = ()
    partial: bool = False
    done: bool = False
    done_result: Any = None
    step_errors: tuple[dict[str, Any], ...] = ()
    elapsed_ms: float = 0.0
    payload: Any = field(default=None, repr=False)
    images: tuple[tuple[str, str], ...] = field(default=(), repr=False)  # (mime type, base64) image blocks

    @property
    def stale_ref(self) -> bool:
        return self.error_code == "stale_ref"

    @property
    def state_key(self) -> tuple[str, Any]:
        return (self.surface, self.revision)

    def raise_for_error(self) -> "Receipt":
        if self.ok:
            return self
        cls = StaleRefError if self.stale_ref else ServerError
        raise cls(self.error_code or "server_error", self.error_detail, self)

    def require_complete(self) -> "Receipt":
        self.raise_for_error()
        if self.partial:
            raise PartialCoverageError("partial_coverage", "the read covered only part of the population", self)
        return self


def _walk(node: Any) -> Iterator[tuple[str, Any]]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield key, value
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def is_ref(value: Any) -> bool:
    return isinstance(value, str) and bool(REF_PATTERN.fullmatch(value) or SHORT_REF_PATTERN.fullmatch(value))


def parse_receipt(tool: str, text: str, is_error: bool = False, elapsed_ms: float = 0.0) -> Receipt:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        payload = parse_line_receipt(text) if isinstance(text, str) else None
    if not isinstance(payload, dict):
        code = ("invalid_arguments" if "validation error" in (text or "") else "server_error") if is_error else ""
        return Receipt(tool, text, not is_error, error_code=code, error_detail=text[:500] if is_error else "",
                       refs=tuple(dict.fromkeys(REF_PATTERN.findall(text or ""))), elapsed_ms=elapsed_ms, payload=payload)
    error = payload.get("error")
    data = payload.get("data")
    refs: list[str] = []
    readback: list[dict[str, Any]] = []
    coverage: list[dict[str, Any]] = []
    partial = False
    for key, value in _walk(payload):
        if key == "ref" and isinstance(value, str):
            refs.append(value)
        elif key == "readback" and isinstance(value, dict):
            readback.append(value)
        elif key == "coverage" and isinstance(value, dict):
            coverage.append(value)
            if value.get("complete") is False:
                partial = True
        elif key == "partial" and value is True:
            partial = True
    kind = str(payload.get("kind") or "")
    ok = not is_error and not isinstance(error, dict)
    # A batch that stopped reports its failing step inside data.steps; the call as a whole did not complete.
    step_errors = []
    if isinstance(data, dict) and isinstance(data.get("steps"), list):
        for step in data["steps"]:
            if isinstance(step, dict) and isinstance(step.get("error"), dict):
                step_errors.append({"index": step.get("index"), **step["error"]})
    if ok and step_errors and data.get("status") in ("stopped", "failed"):
        ok = False
        error = {"code": step_errors[0].get("code") or "step_failed", "detail": step_errors[0].get("detail") or ""}
    done = False
    done_result: Any = None
    if ok and tool == "done":
        if isinstance(data, dict) and "acknowledged" in data:
            done = data.get("acknowledged") is not False
            done_result = data.get("result")
        elif payload.get("done") is True:  # a benchmark proxy's own done tool
            done = True
        else:
            done = True
            done_result = data
    revision = payload.get("revision")
    return Receipt(
        tool=tool, text=text, ok=ok, kind=kind, surface=str(payload.get("surface") or ""),
        revision=revision if isinstance(revision, int) else None, data=data,
        error_code=str(error.get("code") or "server_error") if isinstance(error, dict) else ("server_error" if is_error else ""),
        error_detail=str(error.get("detail") or error.get("message") or "") if isinstance(error, dict) else (text[:500] if is_error else ""),
        refs=tuple(dict.fromkeys(refs)), readback=tuple(readback), coverage=tuple(coverage), partial=partial,
        done=done, done_result=done_result, step_errors=tuple(step_errors), elapsed_ms=elapsed_ms, payload=payload,
    )


def content_images(result: Any) -> tuple[tuple[str, str], ...]:
    """The image blocks of a tool result (a screenshot), for a provider that shows images to the model."""
    out = []
    for block in getattr(result, "content", None) or []:
        if getattr(block, "type", "") == "image" and getattr(block, "data", ""):
            out.append((str(getattr(block, "mimeType", "") or "image/png"), str(block.data)))
    return tuple(out)


def content_text(result: Any) -> str:
    texts, images = [], 0
    for block in getattr(result, "content", None) or []:
        btype = getattr(block, "type", "")
        if btype == "text":
            texts.append(block.text)
        elif btype == "image":
            images += len(getattr(block, "data", "") or "") * 3 // 4
    if images:
        texts.append(f"[image omitted for the text-only planner: about {images} bytes]")
    if texts:
        return "\n".join(texts)
    structured = getattr(result, "structuredContent", None)
    return json.dumps(structured, ensure_ascii=False) if structured is not None else ""


class GrounderClient:
    """One persistent MCP session to tiny-grounder (or a compatible proxy) over stdio."""

    def __init__(self, command: list[str], env: dict[str, str] | None = None, cwd: str | None = None,
                 call_timeout: float = 120.0) -> None:
        if not command:
            raise ValueError("empty server command")
        self.command = list(command)
        self.env = {**os.environ, **(env or {})}
        self.cwd = cwd
        self.call_timeout = call_timeout
        self.tools: dict[str, ToolInfo] = {}
        self.instructions = ""
        self.server_info: dict[str, Any] = {}
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None

    async def __aenter__(self) -> "GrounderClient":
        await self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def start(self) -> None:
        self._stack = AsyncExitStack()
        params = StdioServerParameters(command=self.command[0], args=self.command[1:], env=self.env, cwd=self.cwd)
        try:
            read, write = await self._stack.enter_async_context(stdio_client(params, errlog=open(os.devnull, "w")))
            self._session = await self._stack.enter_async_context(ClientSession(read, write))
            init = await self._session.initialize()
            self.instructions = str(getattr(init, "instructions", "") or "")
            info = getattr(init, "serverInfo", None)
            self.server_info = {"name": getattr(info, "name", ""), "version": getattr(info, "version", "")}
            await self.refresh_tools()
        except BaseException:
            await self.close()
            raise

    async def refresh_tools(self) -> dict[str, ToolInfo]:
        listed = await self._require().list_tools()
        self.tools = {
            tool.name: ToolInfo(tool.name, tool.description or "",
                                tool.inputSchema if isinstance(tool.inputSchema, dict) else {"type": "object", "properties": {}})
            for tool in listed.tools
        }
        return self.tools

    async def close(self) -> None:
        stack, self._stack, self._session = self._stack, None, None
        if stack is not None:
            try:
                await stack.aclose()
            except Exception:
                pass

    def _require(self) -> ClientSession:
        if self._session is None:
            raise ServerError("not_connected", "the MCP session is not started")
        return self._session

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> Receipt:
        started = time.perf_counter()
        try:
            result = await asyncio.wait_for(self._require().call_tool(name, arguments or {}), self.call_timeout)
        except asyncio.TimeoutError as exc:
            raise ServerError("client_timeout", f"{name} took longer than {self.call_timeout:.0f}s") from exc
        except GrounderError:
            raise
        except Exception as exc:
            raise ServerError("transport", f"{type(exc).__name__}: {exc}") from exc
        elapsed = (time.perf_counter() - started) * 1000
        receipt = parse_receipt(name, content_text(result), bool(getattr(result, "isError", False)), elapsed)
        images = content_images(result)
        return replace(receipt, images=images) if images else receipt

    def openai_tools(self) -> list[dict[str, Any]]:
        return [tool.openai() for tool in self.tools.values()]
