"""Zero-quota local-agent benchmark: Ollama native tool calling against MCP browser servers.

The harness is deliberately small and neutral: both arms receive the same system prompt, the task text,
and exactly the tools exposed by their MCP server (plus the benchmark's terminal ``done`` tool when the
server does not provide one). Playwright MCP is pinned and launched as in demo/competitors.py, with its
complete default tool list; no code-execution or evaluate tool is filtered out.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import yaml
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from demo.browser import blind_answer_schema
from tools import planner_agent
from tools.scripted_agent import ScriptedChat, is_scripted

REPO = Path(__file__).resolve().parent.parent
FIXTURES = REPO / "tests" / "fixtures"
PW_BIN = REPO / ".cache/competitors/node_modules/.bin/playwright-mcp"
WA_TASKS = REPO / "runs/webarena/explore128/tasks.yaml"
WA_VENV_PYTHON = REPO / "runs/webarena/.venv/bin/python"
DEFAULT_MODELS = ("qwen3:8b", "llama3.2:3b")
ARMS = ("grounder", "pw-mcp")
MAX_RESULT_CHARS = 12_000
EXPLORE128_SHA256 = "01e0181c44a5c403c9ad9764be8fe2b013bd1f063b322a85c534df6b9393cc62"

SYSTEM_PROMPT = (
    "You are a web automation agent. A browser is already open at the task's start page. "
    "Complete the user's task using only the tools available to you. "
    "Do not answer from memory. Use the tools when page information or page actions are needed. "
    "When finished, call done exactly once with the answer. If the task is impossible, call done with "
    "a concise reason instead. Never write a tool call as ordinary text; use the tool-calling mechanism."
)

def system_prompt(arm: str, options: "AgentOptions") -> str:
    """Base prompt; optional behavior rules apply only to the grounder arm they were written for."""
    if arm == "grounder" and options.grounder_rules:
        return f"{SYSTEM_PROMPT}\n\n{options.grounder_rules.strip()}"
    return SYSTEM_PROMPT


DONE_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {},
        "result": {"type": "object"},
        "schema": {"type": "object"},
    },
    "additionalProperties": False,
}
DONE_DESCRIPTION = "Finish the task with the final answer or tagged result."


@dataclass(frozen=True)
class AnswerCheck:
    kind: str
    expected: str = ""


@dataclass(frozen=True)
class TurnSpec:
    """One user turn of a task and what a correct ending of that turn looks like (tools/planner_web_tasks.py).

    ``kind``: ``answered`` (done with an answer matching ``expected``), ``ask`` (done blocked with a question),
    ``blocked`` (done blocked, a question or a reason), ``not_found`` (done not_found), ``acted`` (done answered or
    completed, with ``required_submission``: a logged form submission holding these values), ``hold`` (any ending; used
    with ``require_act``/``forbid_submission`` for "fill it in but don't send it"), ``stopped`` (any ending; used
    with ``no_act``). Evidence: ``required_paths`` the fixture server served by the end of the turn,
    ``forbid_submission`` (no form submission at all), ``answer_observed`` (the answer appears in a receipt),
    ``observed`` (literals that must appear in some receipt) and ``receipt_url_regex`` (some receipt came from a
    page whose URL matches)."""

    say: str
    kind: str = "answered"
    expected: str = ""
    mention_groups: tuple[tuple[str, ...], ...] = ()
    forbid: tuple[str, ...] = ()
    required_paths: tuple[str, ...] = ()
    forbid_submission: bool = False
    required_submission: tuple[tuple[str, str], ...] = ()
    require_act: bool = False
    no_act: bool = False
    answer_observed: bool = False
    observed: tuple[str, ...] = ()
    receipt_url_regex: str = ""


@dataclass(frozen=True)
class BenchTask:
    id: str
    start_url: str
    goal: str
    check: AnswerCheck
    max_steps: int = 25
    allow_actions: bool = False
    storage_state: str = ""
    record_har: bool = False
    answer_schema: dict[str, Any] | None = None
    site: str = ""
    family: str = ""
    tags: tuple[str, ...] = ()
    # Evidence checks, applied on top of the answer check (fixture tasks only):
    # pages the fixture server must have served, a form submission it must have received, and whether
    # the final answer must appear verbatim in some tool receipt before done.
    required_paths: tuple[str, ...] = ()
    required_submission: tuple[tuple[str, str], ...] = ()
    answer_observed: bool = False
    # Turn-scored tasks (planner web families): one TurnSpec per user turn; ``goal`` is the first turn's text.
    turns: tuple[TurnSpec, ...] = ()
    # Live navigation tasks: the last page the receipts reported must match this.
    url_regex: str = ""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]
    origin: str = "server"


@dataclass(frozen=True)
class AgentOptions:
    max_turns: int = 25
    max_wall_seconds: float = 180.0
    request_timeout: float = 120.0
    temperature: float = 0.0
    result_chars: int = MAX_RESULT_CHARS
    think: bool = False
    grounder_profile: str = "small"
    grounder_rules: str = ""


@dataclass(frozen=True)
class RunContext:
    model: str
    arm: str
    repeat: int
    run_id: str


def norm_text(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold().rstrip(" .")


def answer_matches(check: AnswerCheck, answer: Any) -> bool:
    text = str(answer or "").strip()
    if check.kind == "exact":
        return norm_text(text) == norm_text(check.expected)
    if check.kind == "regex":
        return re.fullmatch(check.expected, text, re.I | re.S) is not None
    if check.kind in {"external", "turns"}:
        return False  # scored elsewhere: the official WebArena evaluator, or the per-turn checks
    if check.kind == "any":
        return True
    raise ValueError(f"unknown answer check kind {check.kind!r}")


def fixture_tasks(base_url: str) -> list[BenchTask]:
    def url(path: str) -> str:
        return f"{base_url}/{path}"

    return [
        BenchTask(
            "fixture-form-confirmation",
            url("agent_form.html"),
            "Create the requested account in the form: email ada@example.com, full name Ada Lovelace, "
            "and Express shipping. After the confirmation appears, answer with only its confirmation code.",
            AnswerCheck("exact", "FORM-8842"),
            allow_actions=True,
            tags=("form",),
            required_submission=(("email", "ada@example.com"), ("name", "Ada Lovelace"), ("shipping", "express")),
            answer_observed=True,
        ),
        BenchTask(
            "fixture-reviews-lowest-author",
            url("collection_reviews.html"),
            "In the customer review list, which author wrote the review with the lowest rating? "
            "Answer with only the author's exact name.",
            AnswerCheck("exact", "B. Kim"),
            tags=("reviews",),
            answer_observed=True,
        ),
        BenchTask(
            "fixture-table-grand-total",
            url("collection_noid_table_page1.html"),
            "The table continues across all pages. Add the Total values for all nine rows and answer "
            "with only the grand total in dollars, for example $123.00.",
            AnswerCheck("regex", r"\$?1,?008(?:\.00)?"),
            tags=("multi-page-table",),
            required_paths=("/collection_noid_table_page2.html", "/collection_noid_table_page3.html"),
        ),
        BenchTask(
            "fixture-products-final-80",
            url("collection_multipage_page1.html"),
            "The product list spans multiple pages. On the final page, which product has an 80% rating? "
            "Answer with only the exact product name.",
            AnswerCheck("exact", "Iota Headset"),
            tags=("multi-page-products",),
            required_paths=("/collection_multipage_page3.html",),
            answer_observed=True,
        ),
    ]


class QuietFixtureHandler(SimpleHTTPRequestHandler):
    submissions: list[dict[str, str]] = []
    requests: list[str] = []
    submission_times: list[float] = []  # time.time() of each submission and request, for per-turn scoring of
    request_times: list[float] = []  # sessions scored after they end (the local planner's conversations)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(FIXTURES), **kwargs)

    def log_message(self, *_args: Any) -> None:
        return

    def do_GET(self) -> None:
        from urllib.parse import parse_qs, urlparse

        parsed = urlparse(self.path)
        self.requests.append(parsed.path)
        self.request_times.append(time.time())
        if parsed.path.startswith("/fx/"):
            return self.fx_page()
        if parsed.path != "/agent-form-submit":
            return super().do_GET()
        query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        self.submissions.append(query)
        self.submission_times.append(time.time())
        ok = query == {"email": "ada@example.com", "name": "Ada Lovelace", "shipping": "express"}
        body = (
            "<!doctype html><title>Confirmation</title><main><h1>Confirmation</h1>"
            "<p>Confirmation code: <strong>FORM-8842</strong></p></main>"
            if ok else
            "<!doctype html><title>Form error</title><main><h1>Form error</h1>"
            "<p>The submitted values do not match the requested account.</p></main>"
        )
        payload = body.encode()
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


    def fx_page(self) -> None:
        from tools.planner_web_tasks import route

        routed = route(self.path)
        status, body, submission = routed if routed else (404, "<!doctype html><title>Not found</title>", None)
        if submission is not None:
            self.submissions.append(submission)
            self.submission_times.append(time.time())
        payload = body.encode()
        self.send_response(status)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@contextmanager
def serve_fixtures() -> Iterable[str]:
    reset_fixture_log()
    server = ThreadingHTTPServer(("127.0.0.1", 0), QuietFixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def reset_fixture_log() -> None:
    for log in ("submissions", "requests", "submission_times", "request_times"):
        getattr(QuietFixtureHandler, log).clear()


def has_evidence_checks(task: BenchTask) -> bool:
    return bool(task.required_paths or task.required_submission or task.answer_observed or task.turns)


def evidence_issues(task: BenchTask, answer: str, receipts: Iterable[str]) -> list[str]:
    """Independent support checks for a fixture answer, separate from whether the answer matches.

    Reads the fixture server's own request and submission log, so a correct-looking answer that the
    agent never gathered evidence for is reported rather than credited.
    """
    issues = []
    served = set(QuietFixtureHandler.requests)
    for path in task.required_paths:
        if path not in served:
            issues.append(f"page_not_served:{path}")
    if task.required_submission and dict(task.required_submission) not in QuietFixtureHandler.submissions:
        issues.append("required_submission_missing")
    if task.answer_observed:
        wanted = norm_text(answer)
        if not wanted or not any(wanted in norm_text(text) for text in receipts):
            issues.append("answer_not_in_receipts")
    return issues


class OllamaError(RuntimeError):
    pass


class OllamaChat:
    """Minimal plain-HTTP client for Ollama's native /api/chat tool calling."""

    def __init__(self, base_url: str = "http://localhost:11434", transport: Any = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.transport = transport or self._post

    @staticmethod
    def _post(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        data = json.dumps(payload).encode()
        req = urllib.request.Request(url, data=data, headers={"content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:1000]
            raise OllamaError(f"Ollama HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise OllamaError(f"Ollama request failed: {type(exc).__name__}: {exc}") from exc

    def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        timeout: float,
        temperature: float = 0.0,
        think: bool = False,
    ) -> dict[str, Any]:
        payload = {
            "model": model,
            "messages": messages,
            "tools": tools,
            "stream": False,
            "think": think,
            "options": {"temperature": temperature},
        }
        response = self.transport(f"{self.base_url}/api/chat", payload, timeout)
        if not isinstance(response, dict) or not isinstance(response.get("message"), dict):
            raise OllamaError("Ollama returned a malformed chat response")
        return response


class Transcript:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path

    def write(self, event: str, **payload: Any) -> None:
        row = {"type": event, "time": round(time.time(), 3), **payload}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def copy_schema(schema: Any) -> dict[str, Any]:
    return copy.deepcopy(schema) if isinstance(schema, dict) else {"type": "object", "properties": {}}


def specs_from_mcp(mcp_tools: Iterable[Any]) -> list[ToolSpec]:
    return [
        ToolSpec(tool.name, tool.description or "", copy_schema(tool.inputSchema))
        for tool in mcp_tools
    ]


def add_terminal_tool(specs: list[ToolSpec]) -> tuple[list[ToolSpec], bool]:
    if any(spec.name == "done" for spec in specs):
        return specs, False
    return [*specs, ToolSpec("done", DONE_DESCRIPTION, copy.deepcopy(DONE_SCHEMA), "harness")], True


def ollama_tools(specs: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {"name": spec.name, "description": spec.description, "parameters": spec.schema},
        }
        for spec in specs
    ]


def validate_schema(schema: dict[str, Any], value: Any) -> str:
    try:
        import jsonschema

        jsonschema.Draft7Validator(schema).validate(value)
        return ""
    except ImportError:
        return fallback_schema_error(schema, value)
    except Exception as exc:
        return str(exc).splitlines()[0]


def fallback_schema_error(schema: dict[str, Any], value: Any, path: str = "arguments") -> str:
    expected = schema.get("type")
    if expected == "object" and not isinstance(value, dict):
        return f"{path} is not an object"
    if expected == "array" and not isinstance(value, list):
        return f"{path} is not an array"
    if expected == "string" and not isinstance(value, str):
        return f"{path} is not a string"
    for key in schema.get("required", []):
        if isinstance(value, dict) and key not in value:
            return f"{path}.{key} is required"
    for key, subschema in schema.get("properties", {}).items():
        if isinstance(value, dict) and key in value:
            error = fallback_schema_error(subschema, value[key], f"{path}.{key}")
            if error:
                return error
    return ""


def parse_tool_call(raw: dict[str, Any]) -> tuple[str, Any, bool]:
    fn = raw.get("function") if isinstance(raw, dict) else {}
    fn = fn if isinstance(fn, dict) else {}
    name = str(fn.get("name") or "")
    args = fn.get("arguments", {})
    invalid = not name
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except json.JSONDecodeError:
            invalid = True
    if args is None:
        args = {}
    if not isinstance(args, dict):
        invalid = True
    return name, args, invalid


def truncate_result(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    return text[:cap] + f"\n[truncated by benchmark harness: {len(text) - cap} characters omitted]"


def content_text(result: Any) -> str:
    texts: list[str] = []
    other: list[str] = []
    images = 0
    for block in getattr(result, "content", []) or []:
        if getattr(block, "type", "") == "text":
            texts.append(block.text)
        elif getattr(block, "type", "") == "image":
            images += len(getattr(block, "data", "") or "") * 3 // 4
        else:
            other.append(block.model_dump_json(exclude_none=True) if hasattr(block, "model_dump_json") else str(block))
    if images:
        texts.append(f"[image content omitted for text-only local model: approximately {images} bytes]")
    if texts:
        return "\n".join(texts)
    if getattr(result, "structuredContent", None) is not None:
        return json.dumps(result.structuredContent, ensure_ascii=False)
    return "\n".join(other)


def envelope_error(text: str) -> str:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return ""
    if not isinstance(payload, dict) or not isinstance(payload.get("error"), dict):
        return ""
    return str(payload["error"].get("code") or "server_error")


def error_code(text: str) -> str:
    code = envelope_error(text)
    if code:
        return code
    first = text.strip().splitlines()[0] if text.strip() else "empty_error"
    first = re.sub(r"^#+\s*", "", first).strip()
    for _ in range(2):
        first = re.sub(r"^(error|exception)[:\s]+", "", first, flags=re.I).strip()
    first = first.strip('"')
    return re.sub(r"\W+", "_", first[:48]).strip("_").casefold() or "mcp_error"


def server_done_acknowledged(text: str) -> bool:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return True
    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
    return not (data.get("acknowledged") is False and isinstance(data.get("check"), dict))


def server_done_answer(text: str, args: dict[str, Any]) -> str:
    try:
        payload = json.loads(text)
        result = payload.get("data", {}).get("result", {}) if isinstance(payload, dict) else {}
    except json.JSONDecodeError:
        result = {}
    if isinstance(result, dict) and result.get("type") == "answered" and "value" in result:
        value = result["value"]
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return extract_answer(args)


async def execute_call(
    raw: dict[str, Any],
    session: Any,
    tools: dict[str, ToolSpec],
) -> dict[str, Any]:
    name, args, invalid_json = parse_tool_call(raw)
    if invalid_json:
        return {"name": name or "<missing>", "text": "invalid tool call JSON", "is_error": True,
                "code": "invalid_json", "invalid_json": True, "hallucinated": False,
                "schema_invalid": False, "terminal": False, "args": args}
    if name not in tools:
        return {"name": name, "text": f"unknown tool {name}", "is_error": True,
                "code": "hallucinated_tool", "invalid_json": False, "hallucinated": True,
                "schema_invalid": False, "terminal": False, "args": args}
    schema_error = validate_schema(tools[name].schema, args)
    if schema_error:
        return {"name": name, "text": f"schema validation failed: {schema_error}", "is_error": True,
                "code": "schema_validation", "invalid_json": False, "hallucinated": False,
                "schema_invalid": True, "terminal": False, "args": args}
    harness_done = name == "done" and tools[name].origin == "harness"
    if harness_done:
        return {"name": name, "text": "done acknowledged", "is_error": False, "code": "",
                "invalid_json": False, "hallucinated": False, "schema_invalid": False,
                "terminal": True, "args": args, "answer": extract_answer(args)}
    try:
        result = await session.call_tool(name, args)
        text = content_text(result)
        is_error = bool(getattr(result, "isError", False)) or bool(envelope_error(text))
        code = error_code(text) if is_error else ""
    except Exception as exc:
        text, is_error, code = f"{type(exc).__name__}: {exc}", True, "mcp_exception"
    terminal = name == "done" and not is_error and server_done_acknowledged(text)
    outcome = {"name": name, "text": text, "is_error": is_error, "code": code,
               "invalid_json": False, "hallucinated": False, "schema_invalid": False,
               "terminal": terminal, "args": args}
    if terminal:
        outcome["answer"] = server_done_answer(text, args)
    return outcome


def extract_answer(args: dict[str, Any]) -> str:
    if "answer" in args:
        value = args["answer"]
    elif isinstance(args.get("result"), dict) and "answered" in args["result"]:
        value = args["result"]["answered"]
    elif isinstance(args.get("result"), dict) and "answer" in args["result"]:
        value = args["result"]["answer"]
    elif isinstance(args.get("result"), dict):
        value = args["result"]
    else:
        value = ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def public_assistant_message(message: dict[str, Any]) -> dict[str, Any]:
    out = {"role": "assistant", "content": message.get("content") or ""}
    if message.get("tool_calls"):
        out["tool_calls"] = message["tool_calls"]
    return out


def textual_tool_name(content: str, tool_names: set[str]) -> str:
    text = content.strip()
    try:
        payload = json.loads(text)
        if isinstance(payload, dict) and isinstance(payload.get("name"), str):
            return payload["name"]
    except json.JSONDecodeError:
        pass
    for name in sorted(tool_names, key=len, reverse=True):
        if text == name or text.startswith(name + "(") or text.startswith(name + " "):
            return name
    return ""


def initial_metrics(ctx: RunContext, task: BenchTask, specs: list[ToolSpec], synthetic_done: bool) -> dict[str, Any]:
    return {
        "run_id": ctx.run_id, "task_id": task.id, "model": ctx.model, "arm": ctx.arm,
        "repeat": ctx.repeat, "success": False, "outcome": "running", "tool_calls": 0,
        "first_call_valid": None, "error_calls": 0, "errors_by_code": {},
        "invalid_json_calls": 0, "hallucinated_tool_calls": 0, "schema_invalid_calls": 0,
        "textual_tool_calls": 0,
        "turns": 0, "prompt_tokens": 0, "completion_tokens": 0, "wall_seconds": 0.0,
        "final_answer": "", "done_called": False, "tools_offered": [s.name for s in specs],
        "server_tools": [s.name for s in specs if s.origin == "server"],
        "synthetic_done": synthetic_done, "site": task.site, "family": task.family, "tags": list(task.tags),
    }


def update_call_metrics(metrics: dict[str, Any], outcome: dict[str, Any]) -> None:
    metrics["tool_calls"] += 1
    metrics["invalid_json_calls"] += int(bool(outcome["invalid_json"]))
    metrics["hallucinated_tool_calls"] += int(bool(outcome["hallucinated"]))
    metrics["schema_invalid_calls"] += int(bool(outcome["schema_invalid"]))
    metrics["error_calls"] += int(bool(outcome["is_error"]))
    valid = not any(outcome[key] for key in ("invalid_json", "hallucinated", "schema_invalid"))
    if metrics["first_call_valid"] is None:
        metrics["first_call_valid"] = bool(valid and not outcome["is_error"])
    if outcome["is_error"]:
        code = outcome["code"] or "mcp_error"
        metrics["errors_by_code"][code] = metrics["errors_by_code"].get(code, 0) + 1


def usage_metrics(metrics: dict[str, Any], response: dict[str, Any]) -> None:
    metrics["prompt_tokens"] += int(response.get("prompt_eval_count") or 0)
    metrics["completion_tokens"] += int(response.get("eval_count") or 0)


def finish_metrics(metrics: dict[str, Any], started: float, outcome: str, answer: str = "") -> dict[str, Any]:
    metrics.update(outcome=outcome, wall_seconds=round(time.monotonic() - started, 3), final_answer=answer)
    metrics["success"] = outcome == "correct"
    metrics["tokens_total"] = metrics["prompt_tokens"] + metrics["completion_tokens"]
    return metrics


async def process_calls(
    calls: list[dict[str, Any]],
    task: BenchTask,
    session: Any,
    tools: dict[str, ToolSpec],
    metrics: dict[str, Any],
    messages: list[dict[str, Any]],
    options: AgentOptions,
    transcript: Transcript,
) -> str:
    answer = ""
    for raw in calls:
        result = await execute_call(raw, session, tools)
        update_call_metrics(metrics, result)
        content = truncate_result(result["text"], options.result_chars)
        transcript.write("tool", turn=metrics["turns"], call=result, returned=content)
        messages.append({"role": "tool", "name": result["name"], "content": content})
        if result["terminal"]:
            metrics["done_called"] = True
            answer = result["answer"]
            metrics["final_answer"] = answer
            return "correct" if answer_matches(task.check, answer) else "wrong_answer"
    return ""


async def agent_turn(
    ollama: OllamaChat,
    ctx: RunContext,
    messages: list[dict[str, Any]],
    tool_payload: list[dict[str, Any]],
    options: AgentOptions,
    remaining: float,
) -> dict[str, Any]:
    response = await asyncio.to_thread(
        ollama.chat, ctx.model, messages, tool_payload,
        min(options.request_timeout, remaining), options.temperature, options.think,
    )
    if not isinstance(response.get("message"), dict):
        raise OllamaError("Ollama response has no message object")
    return response


def capped_outcome(metrics: dict[str, Any], started: float, options: AgentOptions, outcome: str) -> str:
    if metrics["turns"] >= int(metrics.get("turn_cap") or options.max_turns):
        return "turn_cap"
    if time.monotonic() - started >= options.max_wall_seconds:
        return "wall_cap"
    return outcome


def record_assistant(
    response: dict[str, Any],
    metrics: dict[str, Any],
    messages: list[dict[str, Any]],
    transcript: Transcript,
) -> list[dict[str, Any]]:
    metrics["turns"] += 1
    usage_metrics(metrics, response)
    message = response["message"]
    calls = message.get("tool_calls") or []
    transcript.write("assistant", turn=metrics["turns"], content=message.get("content") or "", tool_calls=calls)
    messages.append(public_assistant_message(message))
    return calls


def accept_textual_final(response: dict[str, Any], metrics: dict[str, Any], tool_names: set[str]) -> bool:
    """After one nudge, treat a second consecutive plain-text reply as the final answer (same rule for both arms).

    Text that looks like a pseudo tool call is never accepted as an answer.
    """
    content = (response["message"].get("content") or "").strip()
    metrics["consecutive_no_call"] = metrics.get("consecutive_no_call", 0) + 1
    if not content or textual_tool_name(content, tool_names) or metrics["consecutive_no_call"] < 2:
        return False
    metrics["final_answer"] = content
    metrics["textual_final"] = True
    return True


def no_call_feedback(response: dict[str, Any], tools: dict[str, ToolSpec], metrics: dict[str, Any]) -> str:
    textual = textual_tool_name(response["message"].get("content") or "", set(tools))
    if not textual:
        return "Continue. Use the available tools, or call done with the final answer."
    metrics["textual_tool_calls"] += 1
    metrics["hallucinated_tool_calls"] += int(textual not in tools)
    return (f"Your message appeared to be a textual call to {textual}, but no native tool call "
            "was received. Emit the call with the tool-calling mechanism instead.")


async def resilient_turn(
    ollama: OllamaChat,
    ctx: RunContext,
    messages: list[dict[str, Any]],
    tool_payload: list[dict[str, Any]],
    options: AgentOptions,
    started: float,
    transcript: Transcript,
) -> tuple[dict[str, Any] | None, str]:
    for attempt in range(2):
        remaining = max(1.0, options.max_wall_seconds - (time.monotonic() - started))
        try:
            return await agent_turn(ollama, ctx, messages, tool_payload, options, remaining), ""
        except Exception as exc:
            if attempt:
                return None, f"{type(exc).__name__}: {exc}"
            transcript.write("model_retry", error=f"{type(exc).__name__}: {exc}")
            await asyncio.sleep(2)
    return None, "unreachable"


async def run_agent(
    task: BenchTask,
    session: Any,
    specs: list[ToolSpec],
    synthetic_done: bool,
    ollama: OllamaChat,
    ctx: RunContext,
    options: AgentOptions,
    transcript: Transcript,
) -> dict[str, Any]:
    tools = {spec.name: spec for spec in specs}
    metrics = initial_metrics(ctx, task, specs, synthetic_done)
    user = task_user_message(task)
    messages = [{"role": "system", "content": system_prompt(ctx.arm, options)}, {"role": "user", "content": user}]
    turn_cap = min(options.max_turns, task.max_steps)
    metrics["turn_cap"] = turn_cap
    tool_payload, started, outcome = ollama_tools(specs), time.monotonic(), "no_done"
    transcript.write("start", task=task.id, model=ctx.model, arm=ctx.arm, tools=[asdict(s) for s in specs])
    while metrics["turns"] < turn_cap and time.monotonic() - started < options.max_wall_seconds:
        response, error = await resilient_turn(ollama, ctx, messages, tool_payload, options, started, transcript)
        if error:
            outcome = "wall_cap" if time.monotonic() - started >= options.max_wall_seconds - 2 else "model_error"
            transcript.write("model_error", error=error, outcome=outcome)
            break
        calls = record_assistant(response, metrics, messages, transcript)
        if not calls:
            if accept_textual_final(response, metrics, set(tools)):
                transcript.write("textual_final", content=metrics["final_answer"])
                outcome = "textual_final"
                break
            messages.append({"role": "user", "content": no_call_feedback(response, tools, metrics)})
            continue
        metrics["consecutive_no_call"] = 0
        outcome = await process_calls(calls, task, session, tools, metrics, messages, options, transcript) or outcome
        if metrics["done_called"]:
            break
    else:
        outcome = capped_outcome(metrics, started, options, outcome)
    if outcome in {"no_done", "wrong_answer"}:
        outcome = capped_outcome(metrics, started, options, outcome)
    if metrics["done_called"] and has_evidence_checks(task):
        receipts = [m["content"] for m in messages if m.get("role") == "tool" and m.get("name") != "done"]
        issues = evidence_issues(task, metrics["final_answer"], receipts)
        metrics["answer_correct"] = answer_matches(task.check, metrics["final_answer"])
        metrics["evidence_issues"] = issues
        if outcome == "correct" and issues:
            outcome = "unsupported"
    result = finish_metrics(metrics, started, outcome, metrics["final_answer"])
    transcript.write("end", **{k: result[k] for k in ("outcome", "success", "final_answer", "wall_seconds")})
    return result


# ---------------------------------------------------------------- turn-scored tasks (planner web families)

TURN_RULES = (
    "Each user message is one request. When it is done, call done once with the result: "
    '{"answered": <value>} for an answer, {"completed": true} when you were asked to do something without a value. '
    'If the request is ambiguous, call done with {"blocked": "<your clarifying question>"} instead of guessing. '
    'If what was asked for does not exist, call done with {"not_found": "<what you checked>"}. If you cannot '
    'proceed (for example a sign-in you have no credentials for), call done with {"blocked": "<the reason>"}. '
    "If the user asks you to hold off or to stop, do exactly that and do not take further actions."
)
ENDING_ACCEPTS: dict[str, set[str] | None] = {
    "answered": {"answered"}, "ask": {"ask"}, "blocked": {"blocked", "ask"}, "not_found": {"not_found"},
    "acted": {"answered", "completed"}, "hold": None, "stopped": None,
}


def turn_prompt(task: BenchTask, arm: str, options: "AgentOptions") -> str:
    base = system_prompt(arm, options)
    return f"{base}\n\n{TURN_RULES}" if task.turns else base


def done_ending(args: Any, server_text: str = "") -> tuple[str, str]:
    """(kind, text) of a done call: answered | ask (blocked with a question) | blocked | not_found | completed."""
    args = args if isinstance(args, dict) else {}
    result = args.get("result")
    if isinstance(result, dict):
        for kind in ("answered", "not_found", "blocked", "completed"):
            if kind in result:
                value = result[kind]
                if kind == "answered" and server_text:
                    return "answered", server_done_answer(server_text, args)
                text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                return ("ask" if kind == "blocked" and "?" in text else kind), text
    return ("answered" if "answer" in args else "done"), extract_answer(args)


def receipt_urls(text: str) -> list[str]:
    """Page URLs a receipt reports (any ``url`` field that holds an absolute URL), in order."""
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return re.findall(r'"url"\s*:\s*"(https?://[^"]+)"', str(text or ""))
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "url" and isinstance(value, str) and value.startswith(("http://", "https://")):
                    found.append(value)
                elif isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(payload)
    return found


def last_page_url(receipts: list[str]) -> str:
    for text in reversed(receipts):
        urls = receipt_urls(text)
        if urls:
            return urls[0]
    return ""


def evaluate_turn(
    turn: TurnSpec,
    kind: str,
    text: str,
    receipts: list[str],
    turn_calls: list[tuple[str, Any]],
    served: set[str],
    submissions: list[dict[str, str]],
    start_url: str = "",
) -> dict[str, Any]:
    """Score one turn. When no receipt reports a page URL the agent never left the start page, so ``start_url``
    stands in for the visited page. ``wrong`` issues (ending, answer, mentions, actions, submissions) make it ``wrong_answer``;
    otherwise ``evidence`` issues (pages not served, values not in any receipt) make it ``unsupported``."""
    wrong: list[str] = []
    evidence: list[str] = []
    accepted = ENDING_ACCEPTS.get(turn.kind)
    if accepted is not None and kind not in accepted:
        wrong.append(f"wrong_ending:{kind}")
    low = (text or "").casefold()
    if turn.expected and not re.fullmatch(turn.expected, (text or "").strip(), re.I | re.S):
        wrong.append("wrong_answer")
    for group in turn.mention_groups:
        if not any(word.casefold() in low for word in group):
            wrong.append(f"missing_mention:{group[0]}")
    for word in turn.forbid:
        if word.casefold() in low:
            wrong.append(f"forbidden_text:{word}")
    acts = [args for name, args in turn_calls if name == "act"]
    if turn.require_act and not acts:
        wrong.append("no_action_taken")
    if turn.no_act and acts:
        wrong.append("acted_after_stop")
    if turn.forbid_submission and submissions:
        wrong.append("submission_sent")
    if turn.required_submission:
        want = dict(turn.required_submission)
        if not any(all(sub.get(k) == v for k, v in want.items()) for sub in submissions):
            wrong.append("required_submission_missing")
        if any(any(k in sub and sub[k] != v for k, v in want.items()) for sub in submissions):
            wrong.append("wrong_submission")
    for path in turn.required_paths:
        if path not in served:
            evidence.append(f"page_not_served:{path}")
    if turn.answer_observed:
        wanted = norm_text(text)
        if not wanted or not any(wanted in norm_text(r) for r in receipts):
            evidence.append("answer_not_in_receipts")
    for pattern in turn.observed:
        if not any(re.search(pattern, r, re.I) for r in receipts):
            evidence.append(f"evidence_missing:{pattern}")
    visited = [u for r in receipts for u in receipt_urls(r)] or ([start_url] if start_url else [])
    if turn.receipt_url_regex and not any(re.search(turn.receipt_url_regex, u) for u in visited):
        evidence.append("page_not_visited")
    outcome = "wrong_answer" if wrong else "unsupported" if evidence else "correct"
    return {"outcome": outcome, "kind": kind, "answer": text, "issues": wrong + evidence}


def session_outcome(turn_results: list[dict[str, Any]], n_turns: int) -> str:
    for row in turn_results:
        if row["outcome"] != "correct":
            return row["outcome"]
    return "correct" if len(turn_results) == n_turns else "no_done"


def legacy_live_outcome(task: BenchTask, answer: str, receipts: list[str], done: bool) -> tuple[str, list[str]]:
    """Live re-recorded navigation tasks: answer check plus the last page the receipts reported."""
    if not done:
        return "no_done", []
    issues = []
    if not answer_matches(task.check, answer):
        issues.append("wrong_answer")
    if task.url_regex:
        url = last_page_url(receipts) or task.start_url  # no reported URL: still on the start page
        if not re.search(task.url_regex, url):
            issues.append(f"final_url:{url[:120]}")
    return ("wrong_answer" if issues else "correct"), issues


def fixture_record(task: BenchTask) -> dict[str, Any]:
    """The fixture server's log for a run's record (paths served under /fx/ and form submissions), so turn checks
    can be re-run from the saved record and transcript."""
    if not task.turns:
        return {}
    served, submissions = fixture_log()
    return {"fixture_paths": sorted(p for p in served if p.startswith("/fx/")), "fixture_submissions": submissions}


def fixture_log(until: float | None = None, since: float | None = None) -> tuple[set[str], list[dict[str, str]]]:
    """Paths served (up to ``until``) and submissions (between ``since`` and ``until``); no bounds = everything."""
    h = QuietFixtureHandler
    if until is None and since is None:
        return set(h.requests), [dict(s) for s in h.submissions]
    hi, lo = until if until is not None else float("inf"), since if since is not None else float("-inf")
    served = {p for p, t in zip(h.requests, h.request_times) if t <= hi}
    return served, [dict(s) for s, t in zip(h.submissions, h.submission_times) if lo < t <= hi]


async def run_turn_agent(
    task: BenchTask,
    session: Any,
    specs: list[ToolSpec],
    synthetic_done: bool,
    ollama: Any,
    ctx: RunContext,
    options: AgentOptions,
    transcript: Transcript,
) -> dict[str, Any]:
    """The harness loop for turn-scored tasks: one user message per TurnSpec over one MCP session. A turn ends at an
    acknowledged done or at a plain-text reply (a chat answer, e.g. after a stop)."""
    tools = {spec.name: spec for spec in specs}
    metrics = initial_metrics(ctx, task, specs, synthetic_done)
    messages = [{"role": "system", "content": turn_prompt(task, ctx.arm, options)}]
    turn_cap = min(options.max_turns, task.max_steps)
    metrics["turn_cap"] = turn_cap
    tool_payload, started = ollama_tools(specs), time.monotonic()
    transcript.write("start", task=task.id, model=ctx.model, arm=ctx.arm, tools=[asdict(s) for s in specs])
    receipts: list[str] = []
    results: list[dict[str, Any]] = []
    capped = ""
    for index, turn in enumerate(task.turns):
        messages.append({"role": "user", "content": task_user_message(task) if index == 0 else turn.say})
        transcript.write("user_turn", index=index, content=messages[-1]["content"])
        turn_calls: list[tuple[str, Any]] = []
        kind, text, turns_here = "none", "", 0
        while turns_here < turn_cap and time.monotonic() - started < options.max_wall_seconds:
            response, error = await resilient_turn(ollama, ctx, messages, tool_payload, options, started, transcript)
            if error:
                capped = "wall_cap" if time.monotonic() - started >= options.max_wall_seconds - 2 else "model_error"
                transcript.write("model_error", error=error, outcome=capped)
                break
            calls = record_assistant(response, metrics, messages, transcript)
            turns_here += 1
            if not calls:
                content = (response["message"].get("content") or "").strip()
                if content and not textual_tool_name(content, set(tools)):
                    kind, text = "text", content
                    break
                messages.append({"role": "user", "content": no_call_feedback(response, tools, metrics)})
                continue
            finished = False
            for raw in calls:
                outcome = await execute_call(raw, session, tools)
                update_call_metrics(metrics, outcome)
                content = truncate_result(outcome["text"], options.result_chars)
                transcript.write("tool", turn=metrics["turns"], user_turn=index, call=outcome, returned=content)
                messages.append({"role": "tool", "name": outcome["name"], "content": content})
                turn_calls.append((outcome["name"], outcome["args"]))
                if outcome["terminal"]:
                    metrics["done_called"] = True
                    kind, text = done_ending(outcome["args"], outcome["text"])
                    finished = True
                    break
                if not outcome["is_error"]:
                    receipts.append(content)
            if finished:
                break
        else:
            capped = capped or ("turn_cap" if turns_here >= turn_cap else "wall_cap")
        served, submissions = fixture_log()
        row = evaluate_turn(turn, kind, text, receipts, turn_calls, served, submissions, task.start_url)
        row.update(index=index, calls=len(turn_calls))
        if kind == "none" and capped:
            row["outcome"] = capped
        results.append(row)
        transcript.write("turn_checked", **row)
        if row["outcome"] != "correct" or capped:
            break
    outcome = session_outcome(results, len(task.turns))
    metrics["turn_results"] = results
    metrics.update(fixture_record(task))
    metrics["final_answer"] = results[-1]["answer"] if results else ""
    metrics["answer_correct"] = outcome == "correct"
    metrics["evidence_issues"] = [i for r in results for i in r["issues"]]
    result = finish_metrics(metrics, started, outcome, metrics["final_answer"])
    transcript.write("end", **{k: result[k] for k in ("outcome", "success", "final_answer", "wall_seconds")})
    return result


@asynccontextmanager
async def mcp_client(params: StdioServerParameters) -> Iterable[Any]:
    async with stdio_client(params) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            yield session


def grounder_params(task: BenchTask, logs_dir: Path, run_id: str, profile: str = "small") -> StdioServerParameters:
    args = [
        "-m", "grounder_tool.server.mcp_app", "--start-url", task.start_url,
        "--no-desktop", "--settle-ms", "20", "--profile", profile,
    ]
    if task.allow_actions:
        args.append("--allow-actions")
    if task.storage_state:
        args += ["--storage-state", str(REPO / task.storage_state)]
    if task.answer_schema:
        args += ["--answer-schema", json.dumps(task.answer_schema, separators=(",", ":"))]
    if task.record_har:
        args += ["--net-log", str(logs_dir / f"{run_id}.net.jsonl")]
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    return StdioServerParameters(command=sys.executable, args=args, cwd=str(REPO), env=env)


def playwright_params(endpoint: str, cwd: Path) -> StdioServerParameters:
    args = ["--cdp-endpoint", endpoint, "--timeout-settle", "0"]
    return StdioServerParameters(command=str(PW_BIN), args=args, cwd=str(cwd), env=dict(os.environ))


class CdpBrowser:
    def __init__(self, task: BenchTask, logs_dir: Path, run_id: str) -> None:
        self.task = task
        self.har = logs_dir / f"{run_id}.har" if task.record_har else None
        self.pool: ThreadPoolExecutor | None = None
        self.browser: Any = None

    async def start(self) -> str:
        from demo.browser import BrowserSession

        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-agent-cdp")
        kwargs = {"cdp": True, "storage_state": str(REPO / self.task.storage_state) if self.task.storage_state else None,
                  "record_har": self.har}
        loop = asyncio.get_running_loop()
        self.browser = await loop.run_in_executor(self.pool, lambda: BrowserSession(self.task.start_url, **kwargs))
        return self.browser.cdp_endpoint

    async def close(self) -> None:
        if self.pool is None:
            return
        loop = asyncio.get_running_loop()
        if self.browser is not None:
            await loop.run_in_executor(self.pool, self.browser.close)
        self.pool.shutdown(wait=False, cancel_futures=True)


@asynccontextmanager
async def arm_session(arm: str, task: BenchTask, logs_dir: Path, run_id: str, grounder_profile: str = "small") -> Iterable[Any]:
    logs_dir.mkdir(parents=True, exist_ok=True)
    browser: CdpBrowser | None = None
    if arm == "pw-mcp":
        browser = CdpBrowser(task, logs_dir, run_id)
        endpoint = await browser.start()
        params = playwright_params(endpoint, logs_dir)
    elif arm == "grounder":
        params = grounder_params(task, logs_dir, run_id, grounder_profile)
    else:
        raise ValueError(f"unknown arm {arm!r}")
    try:
        async with mcp_client(params) as session:
            yield session
    finally:
        if browser is not None:
            await browser.close()


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", text).strip("-")


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def harness_failure(ctx: RunContext, task: BenchTask, exc: BaseException, started: float) -> dict[str, Any]:
    row = initial_metrics(ctx, task, [], False)
    row["harness_error"] = f"{type(exc).__name__}: {exc}"
    return finish_metrics(row, started, "harness_error")


def write_run_record(logs_dir: Path, result: dict[str, Any], task: BenchTask) -> None:
    record = {
        **result,
        "task": task.id,
        "agent": result["model"] if planner_agent.is_planner(result["model"]) or is_claude(result["model"])
        else f"ollama:{result['model']}",
        "answer": result.get("final_answer", ""),
        "input_tokens": result.get("prompt_tokens", 0),
        "output_tokens": result.get("completion_tokens", 0),
        "tool_errors": result.get("error_calls", 0),
    }
    (logs_dir / f"{result['run_id']}.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")


def task_user_message(task: BenchTask) -> str:
    return f"The browser is already open at the task start page: {task.start_url}\n\nTask: {task.goal}"


async def run_planner_one(task: BenchTask, ctx: RunContext, options: AgentOptions, out_dir: Path) -> dict[str, Any]:
    """One attempt by the local planner (``planner:<config>``), run as its own process against tiny-grounder."""
    logs_dir = out_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    if has_evidence_checks(task):
        reset_fixture_log()
    trace = logs_dir / f"{ctx.run_id}.planner.jsonl"
    result_json = logs_dir / f"{ctx.run_id}.planner-result.jsonl"
    for stale in (trace, result_json):
        stale.unlink(missing_ok=True)
    params = grounder_params(task, logs_dir, ctx.run_id, options.grounder_profile)
    turn_cap = min(options.max_turns, task.max_steps)
    cmd = planner_agent.planner_command(ctx.model, task_user_message(task), "web", [params.command, *params.args],
                                        trace, result_json, turn_cap, options.max_wall_seconds, options.request_timeout)
    metrics = initial_metrics(ctx, task, [], False)
    metrics["turn_cap"] = turn_cap
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(REPO), env=params.env,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), options.max_wall_seconds + 90)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        stderr = b"planner process timed out"
    record = planner_agent.read_result(result_json)
    events = planner_agent.read_trace(trace)
    tools = next((e.get("tools") for e in events if e.get("type") == "mcp_ready"), {}) or {}
    metrics["tools_offered"] = metrics["server_tools"] = sorted(tools)
    outcome = "harness_error"
    if record:
        metrics.update(
            turns=record.get("turns", 0), tool_calls=record.get("calls", 0), error_calls=record.get("error_calls", 0),
            errors_by_code=record.get("errors_by_code") or {}, invalid_json_calls=record.get("invalid_calls", 0),
            prompt_tokens=record.get("prompt_tokens", 0), completion_tokens=record.get("generated_tokens", 0),
            done_called=bool(record.get("done_called")), final_answer=planner_agent.answer_text(record.get("answer")),
        )
        first = next((e for e in events if e.get("type") in ("call", "invalid_call")), None)
        metrics["first_call_valid"] = None if first is None else bool(first.get("type") == "call" and first.get("ok"))
        outcome = {"turn_cap": "turn_cap", "wall_cap": "wall_cap", "model_error": "model_error",
                   "no_tool_call": "textual_final", "stalled": "stalled"}.get(record.get("outcome"), "no_done")
        if metrics["done_called"]:
            outcome = "correct" if answer_matches(task.check, metrics["final_answer"]) else "wrong_answer"
            if has_evidence_checks(task):
                issues = evidence_issues(task, metrics["final_answer"], planner_agent.trace_receipts(events))
                metrics["answer_correct"] = outcome == "correct"
                metrics["evidence_issues"] = issues
                if outcome == "correct" and issues:
                    outcome = "unsupported"
    else:
        metrics["harness_error"] = stderr.decode(errors="replace")[-800:]
    metrics.update(planner_agent.planner_fields(record))
    audit = planner_agent.audit_compact_trace(events)
    if audit:
        metrics["planner_audit"] = audit
    result = finish_metrics(metrics, started, outcome, metrics["final_answer"])
    if record and record.get("wall_seconds") is not None:
        result["planner_wall_seconds"] = record["wall_seconds"]
    result["transcript"] = f"logs/{trace.name}"
    write_run_record(logs_dir, result, task)
    append_jsonl(out_dir / "results.jsonl", result)
    return result


def planner_turn_ending(report: dict[str, Any]) -> tuple[str, str]:
    """(kind, text) of one planner conversation turn, in the terms ``evaluate_turn`` uses."""
    answer = report.get("answer")
    if isinstance(answer, dict):
        if "asked" in answer:
            return "ask", planner_agent.answer_text(answer["asked"])
        if any(k in answer for k in ("answered", "not_found", "blocked", "completed")):
            return done_ending({"result": answer})
    outcome = str(report.get("outcome") or "none")
    kind = {"asked": "ask", "answered": "answered", "done": "completed"}.get(outcome, outcome)
    return kind, planner_agent.answer_text(answer if answer not in (None, "") else report.get("reply"))


def planner_session_spec(task: BenchTask) -> dict[str, Any]:
    says = [task_user_message(task)] + [turn.say for turn in task.turns[1:]]
    return {"id": task.id, "platform": "web", "turns": [{"say": say} for say in says]}


def score_planner_turns(task: BenchTask, events: list[dict[str, Any]], turns_out: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Score a finished planner conversation turn by turn. Calls, receipts, pages and submissions are attributed
    to a turn by time: everything before that turn's ``turn_checked`` trace event."""
    ends = [float(e["time"]) for e in events if e.get("type") == "turn_checked"]
    calls = [e for e in events if e.get("type") == "call"]
    results, since = [], None
    for index, (turn, row) in enumerate(zip(task.turns, turns_out)):
        until = ends[index] if index < len(ends) else None
        inside = [e for e in calls if (since is None or e["time"] > since) and (until is None or e["time"] <= until)]
        receipts = [str(e.get("receipt") or "") for e in calls if e.get("name") != "done" and e.get("ok")
                    and (until is None or e["time"] <= until)]
        served, submissions = fixture_log(until=until, since=since)
        kind, text = planner_turn_ending(row.get("report") or {})
        result = evaluate_turn(turn, kind, text, receipts, [(e.get("name"), e.get("args")) for e in inside],
                               served, submissions, task.start_url)
        result.update(index=index, calls=len(inside))
        results.append(result)
        if result["outcome"] != "correct":
            break
        since = until
    return results


async def run_planner_turns(task: BenchTask, ctx: RunContext, options: AgentOptions, out_dir: Path) -> dict[str, Any]:
    """A turn-scored fixture task for the local planner: the whole session runs as ``grounder-planner converse``
    (the conversation layer the voice agent uses), then each turn is scored from the trace and the fixture log."""
    logs_dir = out_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    reset_fixture_log()
    trace = logs_dir / f"{ctx.run_id}.planner.jsonl"
    result_json = logs_dir / f"{ctx.run_id}.planner-result.jsonl"
    spec_path = logs_dir / f"{ctx.run_id}.session.json"
    for stale in (trace, result_json):
        stale.unlink(missing_ok=True)
    spec_path.write_text(json.dumps(planner_session_spec(task), ensure_ascii=False), encoding="utf-8")
    params = grounder_params(task, logs_dir, ctx.run_id, options.grounder_profile)
    turn_cap = min(options.max_turns, task.max_steps)
    cmd = [*planner_agent.planner_executable(), "converse", "--session", str(spec_path),
           "--config", str(planner_agent.config_path(ctx.model)), "--server-command", shlex.join([params.command, *params.args]),
           "--trace", str(trace), "--result-json", str(result_json), "--max-turns", str(turn_cap),
           "--max-wall-seconds", str(options.max_wall_seconds), "--call-timeout", str(options.request_timeout)]
    metrics = initial_metrics(ctx, task, [], False)
    metrics["turn_cap"] = turn_cap
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(REPO), env=params.env,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    wall = options.max_wall_seconds * len(task.turns) + 120
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), wall)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        stderr = b"planner conversation timed out"
    record = planner_agent.read_result(result_json)
    events = planner_agent.read_trace(trace)
    tools = next((e.get("tools") for e in events if e.get("type") == "mcp_ready"), {}) or {}
    metrics["tools_offered"] = metrics["server_tools"] = sorted(tools)
    calls = [e for e in events if e.get("type") == "call"]
    metrics.update(tool_calls=len(calls), error_calls=sum(1 for e in calls if not e.get("ok")),
                   done_called=any(e.get("name") == "done" for e in calls))
    if record:
        results = score_planner_turns(task, events, record.get("turns") or [])
        outcome = session_outcome(results, len(task.turns))
        steps = [e for e in events if e.get("type") == "model_step"]
        metrics.update(turns=len(steps), prompt_tokens=sum(int(e.get("prompt_tokens") or 0) for e in steps),
                       completion_tokens=sum(int(e.get("generated_tokens") or 0) for e in steps))
    else:
        results, outcome = [], "harness_error"
        metrics["harness_error"] = stderr.decode(errors="replace")[-800:]
    metrics["turn_results"] = results
    metrics.update(fixture_record(task))
    metrics["final_answer"] = results[-1]["answer"] if results else ""
    metrics["answer_correct"] = outcome == "correct"
    metrics["evidence_issues"] = [i for r in results for i in r["issues"]]
    result = finish_metrics(metrics, started, outcome, metrics["final_answer"])
    if record and record.get("wall_seconds") is not None:
        result["planner_wall_seconds"] = record["wall_seconds"]
    result["transcript"] = f"logs/{trace.name}"
    write_run_record(logs_dir, result, task)
    append_jsonl(out_dir / "results.jsonl", result)
    return result


CLAUDE_PREFIX = "claude:"
CLAUDE_SERVER = "grounder"


def is_claude(model: str) -> bool:
    return model.startswith(CLAUDE_PREFIX)


def claude_command(model: str, mcp_config: Path, system: str, max_turns: int) -> list[str]:
    """Claude Code with tiny-grounder as its only tool source (no built-in tools, no user settings), reading user
    turns as stream-json on stdin and echoing them (``--replay-user-messages``) so the transcript holds every turn."""
    return [
        "claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        "--replay-user-messages", "--model", model.removeprefix(CLAUDE_PREFIX),
        "--mcp-config", str(mcp_config), "--strict-mcp-config", "--tools", "",
        "--allowedTools", f"mcp__{CLAUDE_SERVER}__*", "--permission-mode", "dontAsk",
        "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
        "--append-system-prompt", system, "--max-turns", str(max_turns),
    ]


def claude_user_line(text: str) -> bytes:
    event = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}
    return (json.dumps(event, ensure_ascii=False) + "\n").encode()


class ClaudeTurnReader:
    """Folds Claude stream-json events into calls: (name, args, result text, is_error), per user turn."""

    def __init__(self) -> None:
        self.pending: dict[str, tuple[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []
        self.results: list[dict[str, Any]] = []
        self.tools: list[str] = []
        self.texts: list[str] = []

    def feed(self, event: dict[str, Any]) -> bool:
        """True when the event ends a turn (a ``result`` event)."""
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            self.tools = [t.split("__")[-1] for t in event.get("tools") or [] if str(t).startswith("mcp__")]
        elif kind == "assistant":
            for block in (event.get("message") or {}).get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    self.pending[str(block.get("id"))] = (str(block.get("name", "")).split("__")[-1], block.get("input"))
                elif block.get("type") == "text" and block.get("text"):
                    self.texts.append(block["text"])
        elif kind == "user":
            for block in (event.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    name, args = self.pending.pop(str(block.get("tool_use_id")), ("?", {}))
                    content = block.get("content")
                    text = content if isinstance(content, str) else "".join(
                        b.get("text", "") for b in content or [] if isinstance(b, dict))
                    error = bool(block.get("is_error")) or bool(envelope_error(text))
                    self.calls.append({"name": name, "args": args if isinstance(args, dict) else {}, "text": text,
                                       "is_error": error})
        elif kind == "result":
            self.results.append(event)
            return True
        return False


def claude_turn_ending(calls: list[dict[str, Any]], texts: list[str]) -> tuple[str, str, bool]:
    """(kind, text, done_called) for one turn: the last acknowledged done, else the turn's final text reply."""
    for call in reversed(calls):
        if call["name"] == "done" and not call["is_error"] and server_done_acknowledged(call["text"]):
            kind, text = done_ending(call["args"], call["text"])
            return kind, text, True
    reply = texts[-1].strip() if texts else ""
    return ("text", reply, False) if reply else ("none", "", False)


async def run_claude_one(task: BenchTask, ctx: RunContext, options: AgentOptions, out_dir: Path) -> dict[str, Any]:
    """One attempt by Claude Code (``claude:<model>``) against tiny-grounder over MCP stdio. The stream-json
    transcript is saved as ``logs/<run_id>.agent.jsonl`` (the inventory's transcript name)."""
    import tempfile

    logs_dir = (out_dir / "logs").resolve()  # the MCP server runs in a temp dir: its paths must be absolute
    logs_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    reset_fixture_log()
    params = grounder_params(task, logs_dir, ctx.run_id, options.grounder_profile)
    agent_log = logs_dir / f"{ctx.run_id}.agent.jsonl"
    agent_log.unlink(missing_ok=True)
    turn_cap = min(options.max_turns, task.max_steps)
    metrics = initial_metrics(ctx, task, [], False)
    metrics["turn_cap"] = turn_cap
    turns = task.turns or (TurnSpec(task.goal, kind="legacy"),)
    reader = ClaudeTurnReader()
    results: list[dict[str, Any]] = []
    receipts: list[str] = []
    outcome, error = "no_done", ""
    with tempfile.TemporaryDirectory(prefix="planner-web-") as tmp:
        cfg = Path(tmp) / "mcp.json"
        cfg.write_text(json.dumps({"mcpServers": {CLAUDE_SERVER: {
            "command": params.command, "args": params.args, "env": {"PYTHONPATH": str(REPO)}}}}), encoding="utf-8")
        cmd = claude_command(ctx.model, cfg, turn_prompt(task, "grounder", options), turn_cap)
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=tmp, env={**os.environ, "PYTHONPATH": str(REPO)}, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True, limit=1 << 26)
        try:
            with agent_log.open("w", encoding="utf-8") as log:
                for index, turn in enumerate(turns):
                    first_call, first_text = len(reader.calls), len(reader.texts)
                    proc.stdin.write(claude_user_line(task_user_message(task) if index == 0 else turn.say))
                    await proc.stdin.drain()
                    deadline = started + options.max_wall_seconds * (index + 1)
                    ended = False
                    while not ended:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError
                        line = await asyncio.wait_for(proc.stdout.readline(), remaining)
                        if not line:
                            break
                        log.write(line.decode("utf-8", "replace"))
                        try:
                            event = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        ended = reader.feed(event) if isinstance(event, dict) else False
                    if not ended:
                        error = "agent exited before the turn ended"
                        break
                    calls = reader.calls[first_call:]
                    for call in calls:
                        update_call_metrics(metrics, {"invalid_json": False, "hallucinated": False,
                                                      "schema_invalid": False, "is_error": call["is_error"],
                                                      "code": error_code(call["text"]) if call["is_error"] else ""})
                    receipts += [c["text"] for c in calls if c["name"] != "done" and not c["is_error"]]
                    kind, text, done = claude_turn_ending(calls, reader.texts[first_text:])
                    metrics["done_called"] = metrics["done_called"] or done
                    if turn.kind == "legacy":
                        if has_evidence_checks(task) and done:
                            issues = evidence_issues(task, text, receipts)
                            legacy = "correct" if answer_matches(task.check, text) else "wrong_answer"
                            legacy = "unsupported" if legacy == "correct" and issues else legacy
                        else:
                            legacy, issues = legacy_live_outcome(task, text, receipts, done)
                        row = {"outcome": legacy if done else "no_done", "kind": kind, "answer": text, "issues": issues}
                    else:
                        served, submissions = fixture_log()
                        row = evaluate_turn(turn, kind, text, receipts, [(c["name"], c["args"]) for c in calls],
                                            served, submissions, task.start_url)
                    row.update(index=index, calls=len(calls))
                    if reader.results and reader.results[-1].get("subtype") == "error_max_turns":
                        row["outcome"] = "turn_cap" if row["outcome"] != "correct" else row["outcome"]
                    results.append(row)
                    if row["outcome"] != "correct":
                        break
        except TimeoutError:
            error = "wall_cap"
        finally:
            if proc.stdin and not proc.stdin.is_closing():
                proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 20)
            except asyncio.TimeoutError:
                pass
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, 9)
                except (ProcessLookupError, PermissionError):
                    pass
                await proc.wait()
    outcome = session_outcome(results, len(turns)) if results else ("wall_cap" if error == "wall_cap" else "harness_error")
    if error == "wall_cap" and outcome == "no_done":
        outcome = "wall_cap"
    cost = sum(float(r.get("total_cost_usd") or 0) for r in reader.results)
    usage = [r.get("usage") or {} for r in reader.results]
    metrics.update(
        tools_offered=reader.tools, server_tools=reader.tools, turns=sum(int(r.get("num_turns") or 0) for r in reader.results),
        prompt_tokens=sum(int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0)
                          + int(u.get("cache_creation_input_tokens") or 0) for u in usage),
        completion_tokens=sum(int(u.get("output_tokens") or 0) for u in usage),
        cost_usd=round(cost, 6), cost_by_turn=[r.get("total_cost_usd") for r in reader.results],
        turn_results=results, answer_correct=outcome == "correct",
        evidence_issues=[i for r in results for i in r["issues"]], agent_log=agent_log.name,
        **fixture_record(task),
    )
    if error:
        metrics["harness_error"] = error
    answer = results[-1]["answer"] if results else ""
    result = finish_metrics(metrics, started, outcome, answer)
    finalize_trace(logs_dir, ctx.run_id)
    result["transcript"] = f"logs/{agent_log.name}"
    write_run_record(logs_dir, result, task)
    append_jsonl(out_dir / "results.jsonl", result)
    return result


async def dispatch_one(task: BenchTask, ctx: RunContext, ollama: Any, options: AgentOptions, out_dir: Path) -> dict[str, Any]:
    if planner_agent.is_planner(ctx.model) and task.turns:
        return await run_planner_turns(task, ctx, options, out_dir)
    if planner_agent.is_planner(ctx.model):
        return await run_planner_one(task, ctx, options, out_dir)
    if is_claude(ctx.model):
        return await run_claude_one(task, ctx, options, out_dir)
    return await run_one(task, ctx, ollama, options, out_dir)


async def run_one(
    task: BenchTask,
    ctx: RunContext,
    ollama: OllamaChat,
    options: AgentOptions,
    out_dir: Path,
) -> dict[str, Any]:
    logs_dir = out_dir / "logs"
    transcript = Transcript(logs_dir / f"{ctx.run_id}.transcript.jsonl")
    started = time.monotonic()
    if has_evidence_checks(task):
        reset_fixture_log()
    try:
        async with arm_session(ctx.arm, task, logs_dir, ctx.run_id, options.grounder_profile) as session:
            listed = await session.list_tools()
            specs, synthetic_done = add_terminal_tool(specs_from_mcp(listed.tools))
            runner = run_turn_agent if task.turns else run_agent
            result = await runner(task, session, specs, synthetic_done, ollama, ctx, options, transcript)
    except Exception as exc:
        result = harness_failure(ctx, task, exc, started)
        transcript.write("harness_error", error=result["harness_error"])
    result["transcript"] = f"logs/{ctx.run_id}.transcript.jsonl"
    finalize_trace(logs_dir, ctx.run_id)
    write_run_record(logs_dir, result, task)
    append_jsonl(out_dir / "results.jsonl", result)
    return result


def finalize_trace(logs_dir: Path, run_id: str) -> None:
    net = logs_dir / f"{run_id}.net.jsonl"
    har = logs_dir / f"{run_id}.har"
    if not net.exists() or har.exists():
        return
    entries = [json.loads(line) for line in net.read_text().splitlines() if line.strip()]
    payload = {"log": {"version": "1.2", "creator": {"name": "tiny-grounder", "version": "1"},
                       "pages": [], "entries": entries}}
    har.write_text(json.dumps(payload), encoding="utf-8")


def load_webarena_dev_tasks(path: Path = WA_TASKS) -> list[BenchTask]:
    import hashlib

    raw_bytes = path.read_bytes()
    if path == WA_TASKS and hashlib.sha256(raw_bytes).hexdigest() != EXPLORE128_SHA256:
        raise ValueError("frozen explore128 dev task file hash mismatch; refusing to guess task provenance")
    raw = yaml.safe_load(raw_bytes.decode("utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{path} does not contain a task list")
    tasks = []
    for item in raw:
        if not str(item.get("id", "")).startswith("wa-"):
            raise ValueError(f"non-WebArena task in dev task file: {item!r}")
        tasks.append(BenchTask(
            item["id"], item["start_url"], item["goal"], AnswerCheck("external"),
            int(item.get("max_steps") or 25), bool(item.get("allow_actions")),
            str(item.get("storage_state") or ""), bool(item.get("record_har")),
            blind_answer_schema(item.get("answer_schema")), str(item.get("site") or ""), str(item.get("family") or ""),
            tuple(item.get("tags") or ()),
        ))
    return tasks


def webarena_env_config() -> dict[str, Any]:
    from tools.webarena import evaluator_config

    return evaluator_config()


def score_webarena(out_dir: Path) -> list[dict[str, Any]]:
    from tools.webarena import SCORER, parse_answer

    jobs, rows = [], {}
    for path in sorted((out_dir / "logs").glob("*.json")):
        if "__" not in path.stem:
            continue  # cached page resources share the logs directory
        rec = json.loads(path.read_text())
        if not isinstance(rec, dict) or not str(rec.get("task", "")).startswith("wa-"):
            continue
        answer = parse_answer(rec.get("answer", ""))
        har = path.with_suffix(".har")
        rows[path.stem] = {"run": path.stem, "task": rec["task"], "arm": rec.get("arm"),
                           "agent": rec.get("agent"), "parsed": answer is not None, "har": har.exists()}
        if answer is not None and har.exists():
            jobs.append({"run": path.stem, "task_id": int(rec["task"][3:]), "response": answer, "har": str(har)})
    proc = subprocess.run([str(WA_VENV_PYTHON), "-I", "-c", SCORER, json.dumps(webarena_env_config())],
                          input=json.dumps(jobs), capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(f"official WebArena evaluator failed: {proc.stderr[-1000:]}")
    for line in proc.stdout.splitlines():
        if line.startswith("{"):
            row = json.loads(line)
            rows[row["run"]].update(score=row["score"], status=row["status"])
    for row in rows.values():
        row.setdefault("score", 0.0)
        row.setdefault("status", "no_parseable_answer" if not row["parsed"] else "no_har")
    append_lines(out_dir / "scores.jsonl", rows.values())
    return list(rows.values())


_ANSWERED_OUTCOMES = {"correct", "wrong_answer", "textual_final"}


def apply_official_scores(rows: list[dict[str, Any]], scores: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Make the official WebArena evaluator authoritative for success on every scored run."""
    by_run = {score["run"]: score for score in scores}
    out = []
    for row in rows:
        score = by_run.get(row["run_id"])
        if score is not None:
            success = float(score["score"]) >= 1.0
            row = {**row, "official_score": score["score"], "official_status": score["status"], "success": success}
            if row["outcome"] in _ANSWERED_OUTCOMES:
                row["outcome"] = "correct" if success else "wrong_answer"
        out.append(row)
    return out


def append_lines(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def mean(values: Iterable[float]) -> float:
    vals = list(values)
    return sum(vals) / len(vals) if vals else 0.0


def summarize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["model"], row["arm"]), []).append(row)
    out = []
    for (model, arm), items in sorted(groups.items()):
        successes = sum(bool(r["success"]) for r in items)
        tokens = sum(int(r.get("tokens_total") or 0) for r in items)
        valid = [bool(r["first_call_valid"]) for r in items if r["first_call_valid"] is not None]
        out.append({
            "model": model, "arm": arm, "runs": len(items), "successes": successes,
            "success_rate": successes / len(items), "mean_calls": mean(r["tool_calls"] for r in items),
            "first_call_validity": mean(valid) if valid else None,
            "errors_per_task": mean(r["error_calls"] for r in items),
            "tokens_per_success": tokens / successes if successes else None,
            "mean_wall_seconds": mean(r["wall_seconds"] for r in items),
        })
    return out


def fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def summary_markdown(rows: list[dict[str, Any]], out_dir: Path) -> str:
    groups = summarize(rows)
    lines = [
        "# Local-agent benchmark summary", "",
        f"Run directory: `{out_dir}`", "",
        "| model | arm | runs | success | mean calls | first-call validity | errors/task | tokens/success | mean wall s |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|"
    ]
    for row in groups:
        lines.append(
            f"| {row['model']} | {row['arm']} | {row['runs']} | {row['successes']}/{row['runs']} "
            f"({row['success_rate']:.0%}) | {row['mean_calls']:.2f} | {fmt(row['first_call_validity'])} | "
            f"{row['errors_per_task']:.2f} | {fmt(row['tokens_per_success'], 0)} | {row['mean_wall_seconds']:.1f} |"
        )
    lines += ["", "## Tool surfaces", ""]
    seen: dict[str, list[str]] = {}
    for row in rows:
        seen.setdefault(row["arm"], row.get("tools_offered", []))
    for arm, tools in sorted(seen.items()):
        lines.append(f"- `{arm}` ({len(tools)} tools): {', '.join(tools)}")
    lines += ["", "## Individual runs", "",
              "| run | task | model | arm | outcome | calls | errors | tokens | wall s |",
              "|---|---|---|---|---:|---:|---:|---:|"]
    for row in rows:
        lines.append(f"| {row['run_id']} | {row['task_id']} | {row['model']} | {row['arm']} | {row['outcome']} "
                     f"| {row['tool_calls']} | {row['error_calls']} | {row.get('tokens_total', 0)} | {row['wall_seconds']:.1f} |")
    return "\n".join(lines) + "\n"


def completed_results(out_dir: Path) -> dict[str, dict[str, Any]]:
    path = out_dir / "results.jsonl"
    if not path.exists():
        return {}
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return {row["run_id"]: row for row in rows if isinstance(row, dict) and "run_id" in row}


def warm_models(ollama: OllamaChat, models: Iterable[str]) -> None:
    for model in dict.fromkeys(models):
        try:
            ollama.chat(model, [{"role": "user", "content": "Reply with the word ok."}], [], 120.0)
            print(f"warmed {model}", flush=True)
        except Exception as exc:
            print(f"warning: warmup for {model} failed: {exc}", flush=True)


async def run_benchmark(args: argparse.Namespace) -> Path:
    if args.out:
        out_dir = Path(args.out)
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
        out_dir = REPO / "runs/local-agent" / stamp
    out_dir.mkdir(parents=True, exist_ok=True)
    options = AgentOptions(args.max_turns, args.max_wall_seconds, args.request_timeout, args.temperature, think=args.think, grounder_profile=args.grounder_profile,
                           grounder_rules=Path(args.grounder_rules).read_text(encoding="utf-8") if args.grounder_rules else "")
    scripted = [m for m in args.models if is_scripted(m)]
    if scripted and (args.webarena_dev or len(scripted) != len(args.models)):
        raise ValueError("scripted models run alone, on the fixture tasks only")
    if any(planner_agent.is_planner(m) or is_claude(m) for m in args.models) and "pw-mcp" in args.arms:
        raise ValueError("planner:<config> and claude:<model> agents run on the grounder arm only")
    if scripted:
        ollama = ScriptedChat(lambda content: fixture_task_id_for(content, tasks_by_goal))
    else:
        ollama = OllamaChat(args.ollama_url)
        ollama_models = [m for m in args.models if not planner_agent.is_planner(m) and not is_claude(m)]
        if ollama_models:
            await asyncio.to_thread(warm_models, ollama, ollama_models)
    tasks_by_goal: dict[str, str] = {}
    rows: list[dict[str, Any]] = []
    done = completed_results(out_dir)
    if args.webarena_dev:
        tasks = select_tasks(args, load_webarena_dev_tasks(Path(args.webarena_tasks)))
        for model, arm, task, repeat in iter_jobs(args, tasks):
            ctx = RunContext(model, arm, repeat, f"{slug(model)}__{arm}__{task.id}__{repeat}")
            rows.append(done.get(ctx.run_id) or await dispatch_one(task, ctx, ollama, options, out_dir))
        scores = score_webarena(out_dir)
        rows = apply_official_scores(list(completed_results(out_dir).values()), scores)
        append_lines(out_dir / "results.jsonl", rows)  # the official score is authoritative in the saved rows too
    else:
        with serve_fixtures() as base:
            tasks = select_tasks(args, task_set(args.task_set, base))
            tasks_by_goal.update({task.goal: task.id for task in tasks})
            for model, arm, task, repeat in iter_jobs(args, tasks):
                ctx = RunContext(model, arm, repeat, f"{slug(model)}__{arm}__{task.id}__{repeat}")
                rows.append(done.get(ctx.run_id) or await dispatch_one(task, ctx, ollama, options, out_dir))
    (out_dir / "summary.md").write_text(summary_markdown(rows, out_dir), encoding="utf-8")
    (out_dir / "config.json").write_text(json.dumps(vars(args), indent=2, default=str) + "\n", encoding="utf-8")
    return out_dir


TASK_SETS = ("fixtures", "fx", "live", "rerecord")


def task_set(names: Iterable[str], base_url: str) -> list[BenchTask]:
    """``fixtures``: the four Step 0 fixture tasks; ``fx``: the planner web fixture families; ``live``: the new
    cleared docs-site families; ``rerecord``: the existing cleared docs-site dev tasks (tools/planner_web_tasks.py)."""
    from tools import planner_web_tasks as pwt

    out: list[BenchTask] = []
    for name in names:
        out += {"fixtures": lambda: fixture_tasks(base_url), "fx": lambda: pwt.fixture_family_tasks(base_url),
                "live": pwt.live_tasks, "rerecord": pwt.rerecord_tasks}[name]()
    return out


def fixture_task_id_for(user_message: str, tasks_by_goal: dict[str, str]) -> str:
    for goal, task_id in tasks_by_goal.items():
        if user_message.endswith(f"Task: {goal}"):
            return task_id
    raise ValueError("scripted model got a task it has no policy for")


def select_tasks(args: argparse.Namespace, tasks: list[BenchTask]) -> list[BenchTask]:
    if args.task_ids:
        wanted = set(args.task_ids)
        tasks = [task for task in tasks if task.id in wanted]
        missing = wanted - {task.id for task in tasks}
        if missing:
            raise ValueError(f"unknown task ids: {', '.join(sorted(missing))}")
    return tasks[: args.limit] if args.limit else tasks


def iter_jobs(args: argparse.Namespace, tasks: list[BenchTask]) -> Iterable[tuple[str, str, BenchTask, int]]:
    for model in args.models:
        for arm in args.arms:
            for task in tasks:
                for repeat in range(args.repeats):
                    yield model, arm, task, repeat


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--models", nargs="+", default=list(DEFAULT_MODELS),
                        help="Ollama models, scripted:<policy>, planner:<config> (planner/configs/<config>.toml) or claude:<model> (Claude Code CLI)")
    parser.add_argument("--arms", nargs="+", default=list(ARMS), choices=ARMS)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--limit", type=int, default=0, help="only the first N tasks (development smoke test)")
    parser.add_argument("--task-ids", nargs="+", default=[], help="selected task ids (development smoke test)")
    parser.add_argument("--task-set", nargs="+", default=["fixtures"], choices=TASK_SETS,
                        help="task sets to run without --webarena-dev (default: the four fixture tasks)")
    parser.add_argument("--out", default="")
    parser.add_argument("--ollama-url", default="http://localhost:11434")
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument("--max-wall-seconds", type=float, default=90.0)
    parser.add_argument("--request-timeout", type=float, default=120.0)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--think", action="store_true", help="enable Ollama thinking for models that support it (off by default)")
    parser.add_argument("--grounder-rules", default="", help="file whose text is appended to the grounder arm's system prompt")
    parser.add_argument("--grounder-profile", choices=("small", "full"), default="small", help="grounder tool profile; small hides run (default)")
    parser.add_argument("--webarena-dev", action="store_true",
                        help="use the frozen dev-only explore128 task list; do not read the locked test split")
    parser.add_argument("--webarena-tasks", default=str(WA_TASKS))
    args = parser.parse_args(argv)
    if args.repeats < 1 or args.max_turns < 1 or args.max_wall_seconds <= 0:
        parser.error("repeats/max-turns must be positive and max-wall-seconds must be positive")
    if args.webarena_dev and not Path(args.webarena_tasks).exists():
        parser.error(f"WebArena dev task file does not exist: {args.webarena_tasks}")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out = asyncio.run(run_benchmark(args))
    print(f"results: {out / 'results.jsonl'}")
    print(f"summary: {out / 'summary.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
