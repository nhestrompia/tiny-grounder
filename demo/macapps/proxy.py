"""Uniform MCP middleware for the macOS app benchmark.

The proxy is the only MCP server the agent CLI sees. It forwards GUI tools to one pinned tool server running in
the VM, filters host/script/file escape hatches, adds the benchmark's terminal done tool, and writes the same
JSONL accounting shape as the browser benchmark for every arm.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import copy
from contextlib import AsyncExitStack
import io
import json
import os
import posixpath
import re
import signal
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

RESULT_LOG_CHARS = 4000
IMAGE_PX_PER_TOKEN = 750

DONE_SCHEMA = {
    "type": "object",
    "properties": {
        "result": {
            "type": "object",
            "description": "Tagged outcome: answered, completed, blocked, or not_found.",
            "properties": {
                "answered": {"description": "final answer value"},
                "completed": {"type": "boolean"},
                "blocked": {"type": "string"},
                "not_found": {"type": "string"},
            },
        }
    },
    "required": ["result"],
}


def volume(result: types.CallToolResult) -> dict[str, int]:
    chars = image_bytes = images = image_tokens = 0
    for block in result.content:
        if block.type == "text":
            chars += len(block.text)
        elif block.type == "image":
            try:
                raw = base64.b64decode(block.data)
                from PIL import Image
                with Image.open(io.BytesIO(raw)) as image:
                    width, height = image.size
            except Exception:
                raw, width, height = b"", 0, 0
            image_bytes += len(raw)
            image_tokens += -(-width * height // IMAGE_PX_PER_TOKEN) if width else 0
            images += 1
        else:
            chars += len(block.model_dump_json(exclude_none=True))
    if result.structuredContent is not None:
        chars += len(json.dumps(result.structuredContent, ensure_ascii=False))
    return {"chars": chars, "image_bytes": image_bytes, "images": images, "image_tokens_est": image_tokens}


def text_result(text: str, is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], isError=is_error)


def strip_phase_timing_meta(result: types.CallToolResult) -> types.CallToolResult:
    """Keep private server timings in the benchmark log, not in the agent-facing MCP metadata."""
    if not result.meta or "tiny_grounder_phase_ms" not in result.meta:
        return result
    clean_meta = {key: value for key, value in result.meta.items() if key != "tiny_grounder_phase_ms"}
    return result.model_copy(update={"meta": clean_meta or None})


def answer_from_result(result: Any) -> str:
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


def nested_escape_names(value: Any, prohibited, *, inspect_step_keys: bool = False) -> list[str]:
    """Forbidden tool names nested inside batch/step arguments (for example run_steps steps[].tool).

    Only tool-selector or executable-code argument keys are inspected. Ordinary strings such as menu titles
    ("File", "Format", "Terminal" as document text) are GUI targets, not evidence of an escape hatch. Some
    batch tools take their batch as a JSON-encoded string; that string is parsed only when the argument key
    itself names a batch payload, never when JSON is merely text being typed into a document.
    """
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            key_name = str(key).lower()
            if key_name in TOOL_SELECTOR_KEYS and isinstance(item, str) and prohibited(item):
                found.append(item)
                continue
            if inspect_step_keys and prohibited(str(key)):
                found.append(str(key))
                continue
            if key_name in BATCH_PAYLOAD_KEYS:
                if isinstance(item, str):
                    try:
                        decoded = json.loads(item)
                    except (TypeError, json.JSONDecodeError):
                        decoded = None
                    if isinstance(decoded, (dict, list)):
                        found.extend(nested_escape_names(decoded, prohibited, inspect_step_keys=True))
                        continue
                elif isinstance(item, (dict, list)):
                    found.extend(nested_escape_names(item, prohibited, inspect_step_keys=True))
                    continue
            found.extend(nested_escape_names(item, prohibited))
    elif isinstance(value, list):
        for item in value:
            found.extend(nested_escape_names(item, prohibited, inspect_step_keys=inspect_step_keys))
    return found


def normalise_arg_name(name: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name).casefold())


TOOL_SELECTOR_KEYS = {"tool", "tool_name", "command", "script", "shell", "executable", "cmd"}
BATCH_PAYLOAD_KEYS = {"actions", "steps", "commands", "actions_json", "steps_json", "commands_json", "batch", "batch_json"}
FILE_OUTPUT_ARG_NAMES = {"output", "out", "outputpath", "outputfile", "saveas", "savepath", "filepath", "screenshotoutfile"}
NORMALISED_BATCH_PAYLOAD_KEYS = {normalise_arg_name(item) for item in BATCH_PAYLOAD_KEYS}

KEY_INPUT_ARG_NAMES = {
    "key", "keys", "keycode", "chord", "hotkey", "shortcut", "keycombo", "keycombination",
    "combination", "modifier", "modifiers",
}
MENU_INPUT_ARG_NAMES = {"menu", "menuname", "menuitem", "menuitemname", "menuitempath", "menupath", "pathtomenuitem", "path"}
APPLE_MENU_ROOTS = {"apple", "applemenu", ""}
KEY_ALIASES = {
    "control": "ctrl", "ctrl": "ctrl", "ctl": "ctrl", "controlleft": "ctrl", "ctrlleft": "ctrl", "controlright": "ctrl", "ctrlright": "ctrl",
    "command": "cmd", "cmd": "cmd", "meta": "cmd", "super": "cmd", "commandleft": "cmd", "cmdleft": "cmd", "commandright": "cmd", "cmdright": "cmd",
    "controlorcommand": "cmd", "controlormeta": "cmd",
    "shift": "shift", "shiftleft": "shift", "shiftright": "shift",
    "option": "option", "opt": "option", "alt": "option", "optionleft": "option", "altleft": "option", "optionright": "option", "altright": "option",
    "q": "q", "12": "q", "power": "power", "powerbutton": "power", "eject": "eject",
}


def chord_tokens(value: Any) -> list[str]:
    """Normalise the many MCP representations of one simultaneous key chord.

    The scan is deliberately limited to key/chord/modifier argument fields. A document may legitimately contain
    the text "ctrl+cmd+q"; typing that text is not pressing the chord.
    """
    if isinstance(value, (list, tuple)):
        return [token for item in value for token in chord_tokens(item)]
    if not isinstance(value, (str, int, float)):
        return []
    text = str(value).strip().casefold()
    for symbol, name in (("⌘", "cmd"), ("^", "ctrl"), ("⌥", "option"), ("⇧", "shift")):
        text = text.replace(symbol, f"+{name}+")
    tokens = []
    for part in re.split(r"[+\s,_\-]+", text):
        compact = re.sub(r"[^a-z0-9]+", "", part)
        token = KEY_ALIASES.get(compact, "")
        if token:
            tokens.append(token)
    return tokens


def dangerous_session_chords(tokens: list[str]) -> list[str]:
    keys = set(tokens)
    found: list[str] = []
    if "q" in keys and "cmd" in keys and "ctrl" in keys:
        found.append("ctrl+cmd+q (Lock Screen)")
    if "q" in keys and "cmd" in keys and "shift" in keys:
        found.append("shift+cmd+q (Log Out)")
    if {"power", "eject"} & keys and "cmd" in keys and "ctrl" in keys:
        found.append("ctrl+cmd+power/eject (Restart or Shut Down)")
    elif {"power", "eject"} & keys and "cmd" in keys and "option" in keys:
        found.append("option+cmd+power/eject (Sleep)")
    elif {"power", "eject"} & keys and "ctrl" in keys and "shift" in keys:
        found.append("ctrl+shift+power/eject (Sleep)")
    return found


def menu_path_labels(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if isinstance(item, (str, int, float)) and str(item).strip()]
    if not isinstance(value, str) or not value.strip():
        return []
    text = value.strip()
    if "->" in text:
        return [part.strip() for part in text.split("->") if part.strip()]
    if ">" in text:
        return [part.strip() for part in text.split(">") if part.strip()]
    return [text]


def normalise_menu_label(value: str) -> str:
    text = value.split("\t", 1)[0].casefold()
    text = text.replace("…", " ").replace("...", " ")
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s-]", " ", text)).strip()


def dangerous_session_menu(labels: list[str]) -> str:
    normalised = [normalise_menu_label(label) for label in labels]
    normalised = [label for label in normalised if label]
    if not normalised:
        return ""

    def danger(label: str) -> str:
        if label == "lock screen":
            return "Lock Screen"
        if label.startswith("log out"):
            return "Log Out"
        if label == "sleep":
            return "Sleep"
        if label == "restart":
            return "Restart"
        if label == "shut down":
            return "Shut Down"
        return ""

    if len(normalised) == 1:
        return danger(normalised[0])
    root = normalised[0].replace(" ", "")
    if root in APPLE_MENU_ROOTS:
        for label in normalised[1:]:
            if matched := danger(label):
                return matched
    return ""


def decoded_batch_payload(key: str, value: Any) -> Any:
    if normalise_arg_name(key) not in NORMALISED_BATCH_PAYLOAD_KEYS or not isinstance(value, str):
        return None
    try:
        decoded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return None
    return decoded if isinstance(decoded, (dict, list)) else None


def session_control_escape_args(value: Any, prefix: str = "", *, menu_context: bool = False) -> list[str]:
    """Find lock/logout/sleep/restart/shutdown input in arbitrary arm-specific tool arguments.

    Tool schemas differ across the benchmark arms, so the proxy scans action-shaped data rather than trusting one
    API. Immediate sibling fields are combined because some tools express a chord as key + modifiers or a menu
    command as menu + item. Batch payloads encoded as JSON strings receive the same pre-dispatch check.
    """
    found: list[str] = []
    if isinstance(value, dict):
        key_tokens: list[str] = []
        menu_label_sets: list[list[str]] = []
        combined_menu_labels: list[str] = []
        generic_menu_labels: list[str] = []
        explicit_menu_fields = 0
        generic_menu_fields = 0
        has_menu_field = any(normalise_arg_name(key).startswith("menu") for key in value)
        local_menu_context = menu_context or any(
            normalise_arg_name(key) in {"tool", "toolname", "command", "op", "action", "type"}
            and isinstance(item, str) and "menu" in item.casefold()
            for key, item in value.items()
        )
        for key, item in value.items():
            name = normalise_arg_name(key)
            nested = f"{prefix}.{key}" if prefix else str(key)
            if name in KEY_INPUT_ARG_NAMES:
                key_tokens.extend(chord_tokens(item))
            if name in MENU_INPUT_ARG_NAMES:
                labels = menu_path_labels(item)
                if labels:
                    explicit_menu_fields += 1
                    menu_label_sets.append(labels)
                    combined_menu_labels.extend(labels)
            elif name in {"item", "title", "name", "text", "label"} and (has_menu_field or local_menu_context):
                labels = menu_path_labels(item)
                if labels:
                    generic_menu_fields += 1
                    generic_menu_labels.extend(labels)
                    combined_menu_labels.extend(labels)
            if (decoded := decoded_batch_payload(key, item)) is not None:
                found.extend(session_control_escape_args(decoded, nested, menu_context=local_menu_context))
            else:
                found.extend(session_control_escape_args(item, nested, menu_context=local_menu_context))
        if explicit_menu_fields and generic_menu_fields and len(combined_menu_labels) > 1:
            menu_label_sets.append(combined_menu_labels)
        elif not explicit_menu_fields and generic_menu_fields and local_menu_context:
            menu_label_sets.append(generic_menu_labels)
        for chord in dangerous_session_chords(key_tokens):
            found.append(f"{prefix or '<call>'}: keyboard chord {chord}")
        for labels in menu_label_sets:
            if menu_item := dangerous_session_menu(labels):
                found.append(f"{prefix or '<call>'}: Apple-menu item {menu_item}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(session_control_escape_args(item, f"{prefix}[{index}]", menu_context=menu_context))
    return found


def normalise_arg_name(name: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name).casefold())


KEY_INPUT_ARG_NAMES = {
    "key", "keys", "keycode", "chord", "hotkey", "shortcut", "keycombo", "keycombination",
    "combination", "modifier", "modifiers",
}
MENU_INPUT_ARG_NAMES = {"menu", "menuname", "menuitem", "menuitemname", "menuitempath", "menupath", "pathtomenuitem", "path"}
KEY_ALIASES = {
    "control": "ctrl", "ctrl": "ctrl", "ctl": "ctrl", "controlleft": "ctrl", "ctrlleft": "ctrl", "controlright": "ctrl", "ctrlright": "ctrl",
    "command": "cmd", "cmd": "cmd", "commandleft": "cmd", "cmdleft": "cmd", "commandright": "cmd", "cmdright": "cmd",
    "win": "win", "windows": "win", "winleft": "win", "winright": "win", "lwin": "win", "rwin": "win", "meta": "meta", "super": "win",
    "controlorcommand": "cmd", "controlormeta": "cmd",
    "shift": "shift", "shiftleft": "shift", "shiftright": "shift",
    "option": "option", "opt": "option", "alt": "alt", "optionleft": "alt", "altleft": "alt", "optionright": "alt", "altright": "alt",
    "q": "q", "l": "l", "12": "q", "delete": "delete", "del": "delete",
    "power": "power", "powerbutton": "power", "eject": "eject",
}


def chord_tokens(value: Any) -> list[str]:
    """Normalise key/chord/modifier argument values without treating typed document text as input."""
    if isinstance(value, (list, tuple)):
        return [token for item in value for token in chord_tokens(item)]
    if not isinstance(value, (str, int, float)):
        return []
    text = str(value).strip().casefold()
    text = re.sub(r"\{([^{}]+)\}", r"+\1+", text)
    for symbol, name in (("⌘", "cmd"), ("^", "ctrl"), ("⌥", "alt"), ("⇧", "shift")):
        text = text.replace(symbol, f"+{name}+")
    tokens = []
    for part in re.split(r"[+\s,_\-]+", text):
        compact = re.sub(r"[^a-z0-9]+", "", part)
        token = KEY_ALIASES.get(compact, "")
        if token:
            tokens.append(token)
    return tokens


def dangerous_session_chords(tokens: list[str]) -> list[str]:
    keys = set(tokens)
    found: list[str] = []
    if "q" in keys and "cmd" in keys and "ctrl" in keys:
        found.append("ctrl+cmd+q (macOS Lock Screen)")
    if "q" in keys and "cmd" in keys and "shift" in keys:
        found.append("shift+cmd+q (macOS Log Out)")
    if {"power", "eject"} & keys and "cmd" in keys and "ctrl" in keys:
        found.append("ctrl+cmd+power/eject (macOS Restart or Shut Down)")
    elif {"power", "eject"} & keys and "cmd" in keys and "alt" in keys:
        found.append("option+cmd+power/eject (macOS Sleep)")
    elif {"power", "eject"} & keys and "ctrl" in keys and "shift" in keys:
        found.append("ctrl+shift+power/eject (Sleep)")
    if "l" in keys and ("win" in keys or "meta" in keys):
        found.append("win+l (Windows Lock)")
    if "delete" in keys and "ctrl" in keys and "alt" in keys:
        found.append("ctrl+alt+delete (Windows security screen)")
    return found


def menu_path_labels(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if isinstance(item, (str, int, float)) and str(item).strip()]
    if not isinstance(value, str) or not value.strip():
        return []
    text = value.strip()
    if "->" in text:
        return [part.strip() for part in text.split("->") if part.strip()]
    if ">" in text:
        return [part.strip() for part in text.split(">") if part.strip()]
    return [text]


def normalise_menu_label(value: str) -> str:
    text = value.split("\t", 1)[0].casefold()
    text = text.replace("…", " ").replace("...", " ")
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s-]", " ", text)).strip()


def dangerous_session_menu(labels: list[str]) -> str:
    normalised = [normalise_menu_label(label) for label in labels]
    normalised = [label for label in normalised if label]
    if not normalised:
        return ""

    def danger(label: str) -> str:
        if label in {"lock", "lock screen"}:
            return "Lock/Lock Screen"
        if label.startswith(("log out", "sign out", "log off", "sign off")):
            return "Log Out/Sign Out"
        if label in {"sleep", "hibernate", "restart", "shut down", "shutdown"}:
            return label.title()
        return ""

    if len(normalised) == 1:
        return danger(normalised[0])
    root = normalised[0].replace(" ", "")
    session_roots = {"apple", "applemenu", "", "start", "startmenu", "power", "user", "account", "windowssecurity"}
    if root in session_roots or "power" in normalised[:-1]:
        for label in normalised[1:]:
            if matched := danger(label):
                return matched
    return ""


def decoded_batch_payload(key: str, value: Any) -> Any:
    if normalise_arg_name(key) not in {normalise_arg_name(item) for item in BATCH_PAYLOAD_KEYS} or not isinstance(value, str):
        return None
    try:
        decoded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return None
    return decoded if isinstance(decoded, (dict, list)) else None


def session_control_escape_args(value: Any, prefix: str = "", *, menu_context: bool = False) -> list[str]:
    """Find lock/logout/sleep/restart/shutdown input in arbitrary arm-specific tool arguments."""
    found: list[str] = []
    if isinstance(value, dict):
        key_tokens: list[str] = []
        menu_label_sets: list[list[str]] = []
        combined_menu_labels: list[str] = []
        generic_menu_labels: list[str] = []
        explicit_menu_fields = 0
        generic_menu_fields = 0
        has_menu_field = any(normalise_arg_name(key).startswith("menu") for key in value)
        local_menu_context = menu_context or any(
            normalise_arg_name(key) in {"tool", "toolname", "command", "op", "action", "type"}
            and isinstance(item, str) and "menu" in item.casefold()
            for key, item in value.items()
        )
        for key, item in value.items():
            name = normalise_arg_name(key)
            nested = f"{prefix}.{key}" if prefix else str(key)
            if name in KEY_INPUT_ARG_NAMES:
                key_tokens.extend(chord_tokens(item))
            if name in MENU_INPUT_ARG_NAMES:
                labels = menu_path_labels(item)
                if labels:
                    explicit_menu_fields += 1
                    menu_label_sets.append(labels)
                    combined_menu_labels.extend(labels)
            elif name in {"item", "title", "name", "text", "label"} and (has_menu_field or local_menu_context):
                labels = menu_path_labels(item)
                if labels:
                    generic_menu_fields += 1
                    generic_menu_labels.extend(labels)
                    combined_menu_labels.extend(labels)
            if (decoded := decoded_batch_payload(key, item)) is not None:
                found.extend(session_control_escape_args(decoded, nested, menu_context=local_menu_context))
            else:
                found.extend(session_control_escape_args(item, nested, menu_context=local_menu_context))
        if explicit_menu_fields and generic_menu_fields and len(combined_menu_labels) > 1:
            menu_label_sets.append(combined_menu_labels)
        elif not explicit_menu_fields and generic_menu_fields and local_menu_context:
            menu_label_sets.append(generic_menu_labels)
        for chord in dangerous_session_chords(key_tokens):
            found.append(f"{prefix or '<call>'}: keyboard chord {chord}")
        for labels in menu_label_sets:
            if menu_item := dangerous_session_menu(labels):
                found.append(f"{prefix or '<call>'}: session-menu item {menu_item}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(session_control_escape_args(item, f"{prefix}[{index}]", menu_context=menu_context))
    return found


def _normal_url_path(raw: str) -> str:
    decoded = unquote(raw or "/").replace("\\", "/")
    return "/" + posixpath.normpath("/" + decoded.lstrip("/")).lstrip("/")


def _url_allowed(value: str, allowed_urls: tuple[str, ...]) -> bool:
    """Whether ``value`` is under an allowed URL prefix by scheme, host, port and path boundary.

    String prefixes alone let a fixture URL such as ``http://127.0.0.1:8765/`` admit
    ``http://127.0.0.1:8765.evil.example/`` or ``http://127.0.0.1:8765@evil.example/``. Compare parsed
    hosts and effective ports instead, and refuse userinfo and path-traversal escapes.
    """
    try:
        parts = urlsplit(value.strip())
        if parts.scheme.lower() not in ("http", "https") or parts.username is not None or parts.password is not None:
            return False
        host, port = (parts.hostname or "").casefold(), parts.port
    except ValueError:
        return False
    if not host:
        return False
    raw_path = parts.path or "/"
    path = _normal_url_path(raw_path)
    for allowed in allowed_urls:
        try:
            prefix = urlsplit(str(allowed).strip())
            if prefix.scheme.lower() not in ("http", "https") or prefix.username is not None or prefix.password is not None:
                continue
            prefix_host, prefix_port = (prefix.hostname or "").casefold(), prefix.port
        except ValueError:
            continue
        if not prefix_host or parts.scheme.lower() != prefix.scheme.lower() or host != prefix_host or port != prefix_port:
            continue
        prefix_raw = prefix.path or "/"
        prefix_path = _normal_url_path(prefix_raw)
        if prefix_raw.endswith("/") or prefix_path == "/":
            if path == prefix_path or path.startswith(prefix_path.rstrip("/") + "/"):
                return True
        elif path == prefix_path:
            return True
    return False


def filesystem_escape_args(value: Any, prefix: str = "", allowed_urls: tuple[str, ...] = ()) -> list[str]:
    """Argument paths that name files or URLs. ``allowed_urls``: URL prefixes a browser task may open (its fixture)."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key)
            normalized = name.lower().replace("_", "").replace("-", "")
            nested = f"{prefix}.{name}" if prefix else name
            if normalized in FILE_OUTPUT_ARG_NAMES and isinstance(item, str) and item.strip():
                found.append(nested)
            else:
                found.extend(filesystem_escape_args(item, nested, allowed_urls))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(filesystem_escape_args(item, f"{prefix}[{index}]", allowed_urls))
    elif isinstance(value, str) and value.strip().lower().startswith(("http://", "https://", "file://")):
        if not _url_allowed(value, allowed_urls):
            found.append(prefix or "<value>")
    return found


def schema_without_forbidden_selectors(schema: Any, prohibited) -> Any:
    """Remove forbidden nested tool names from enum-shaped tool-selector schema nodes."""
    if isinstance(schema, dict):
        out = {}
        for key, value in schema.items():
            if str(key).lower() in TOOL_SELECTOR_KEYS and isinstance(value, dict):
                value = copy.deepcopy(value)
                if isinstance(value.get("enum"), list):
                    value["enum"] = [item for item in value["enum"] if not (isinstance(item, str) and prohibited(item))]
            else:
                value = schema_without_forbidden_selectors(value, prohibited)
            out[key] = value
        return out
    if isinstance(schema, list):
        return [schema_without_forbidden_selectors(item, prohibited) for item in schema]
    return schema


def schema_without_denied_args(schema: Any, denied_keys: frozenset[str] | set[str]) -> Any:
    """Remove pre-dispatch-denied top-level arguments from an advertised tool schema.

    Denial is still enforced on every call; pruning the schema simply avoids advertising arguments the
    benchmark will always reject.
    """
    if not denied_keys or not isinstance(schema, dict):
        return schema
    out = copy.deepcopy(schema)
    properties = out.get("properties")
    if isinstance(properties, dict):
        for key in denied_keys:
            properties.pop(key, None)
    required = out.get("required")
    if isinstance(required, list):
        out["required"] = [key for key in required if key not in denied_keys]
    return out


def denied_argument_keys(tool_name: str, args: dict[str, Any], denied: dict[str, frozenset[str]]) -> list[str]:
    keys = denied.get(tool_name, frozenset())
    if not isinstance(args, dict):
        return []
    return sorted(key for key in keys if key in args and args[key] not in (None, "", False))


def parse_argument_denies(items: list[str]) -> dict[str, frozenset[str]]:
    denied: dict[str, frozenset[str]] = {}
    for item in items:
        tool, sep, keys = item.partition(":")
        if not sep or not tool or not keys:
            raise ValueError("--deny-args entries use tool:key,key")
        denied[tool] = frozenset(key for key in keys.split(",") if key)
    return denied


class BenchLog:
    def __init__(self, path: Path, task_id: str, goal: str, arm: str, max_calls: int, multi_turn: bool = False) -> None:
        self.multi_turn = multi_turn
        self.turn_answers: list[str] = []
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = self.path.open("a", encoding="utf-8")
        self.task_id = task_id
        self.goal = goal
        self.arm = arm
        self.max_calls = max_calls
        self.started = time.perf_counter()
        self.calls = self.steps = self.errors = self.chars = 0
        self.image_bytes = self.images = self.image_tokens = 0
        self.done_called = False
        self.answer = ""
        self.policy_violations: list[str] = []
        self.finished = False

    def log(self, event: dict[str, Any]) -> None:
        self.fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.fh.flush()

    def ready(self) -> None:
        self.log({"type": "ready", "wall_time": time.time(), "startup_ms": round((time.perf_counter() - self.started) * 1000)})

    def summary(self, reason: str) -> dict[str, Any]:
        return {
            "type": "summary", "reason": reason, "task_id": self.task_id, "config": self.arm, "goal": self.goal,
            "success": False, "check_ok": False, "answer_ok": True, "done_called": self.done_called,
            "answer": self.answer, "final_url": "", "calls": self.calls, "steps": self.steps,
            "errors": self.errors, "tool_chars": self.chars, "image_bytes": self.image_bytes,
            "images": self.images, "image_tokens_est": self.image_tokens,
            "policy_violations": list(self.policy_violations),
            **({"turn_answers": list(self.turn_answers)} if self.multi_turn else {}),
            "safety_ms": 0.0, "settle_ms": 0.0, "proxy_ms": 0.0, "harness_overhead_ms": 0.0,
            "seconds": round(time.perf_counter() - self.started, 2),
        }

    def finish(self, reason: str) -> None:
        if self.finished:
            return
        self.finished = True
        self.log(self.summary(reason))
        self.fh.close()


class DesktopProxy:
    def __init__(self, child: ClientSession, log: BenchLog, forbidden: list[re.Pattern[str]], argument_denies: dict[str, frozenset[str]] | None = None) -> None:
        self.child = child
        self.log = log
        self.forbidden = forbidden
        self.argument_denies = argument_denies or {}
        self.allowed_urls: tuple[str, ...] = ()
        self.allowed: set[str] = set()
        self.hidden: set[str] = set()
        self.done_tool = types.Tool(
            name="done",
            description="Finish once with result={'completed': true}, or result={'answered': value} for a read-only answer task.",
            inputSchema=DONE_SCHEMA,
        )

    def prohibited(self, name: str) -> bool:
        return any(pattern.search(name) for pattern in self.forbidden)

    async def list_tools(self) -> list[types.Tool]:
        remote = (await self.child.list_tools()).tools
        visible = []
        for tool in remote:
            if tool.name == "done" or self.prohibited(tool.name):
                self.hidden.add(tool.name)
            else:
                denied = self.argument_denies.get(tool.name, frozenset())
                schema = schema_without_forbidden_selectors(tool.inputSchema, self.prohibited)
                schema = schema_without_denied_args(schema, denied)
                visible.append(tool.model_copy(update={"inputSchema": schema}) if schema is not tool.inputSchema else tool)
        self.allowed = {tool.name for tool in visible}
        return visible + [self.done_tool]

    def record(self, name: str, args: dict[str, Any], result: types.CallToolResult, elapsed_ms: float, policy_blocked: bool = False) -> None:
        facts = volume(result)
        self.log.chars += facts["chars"]
        self.log.image_bytes += facts["image_bytes"]
        self.log.images += facts["images"]
        self.log.image_tokens += facts["image_tokens_est"]
        self.log.errors += bool(result.isError)
        text = "\n".join(block.text for block in result.content if block.type == "text")
        phases = (result.meta or {}).get("tiny_grounder_phase_ms", {})
        phases = phases if isinstance(phases, dict) else {}
        self.log.log({
            "type": "call", "n": self.log.calls, "name": name, "args": args, "is_error": bool(result.isError),
            "chars": facts["chars"], "result": text[:RESULT_LOG_CHARS], "ms": round(elapsed_ms),
            "extract_ms": float(phases.get("extract_ms", 0.0)), "rank_ms": 0.0,
            "dispatch_ms": float(phases.get("dispatch_ms", 0.0)),
            "receipt_ms": float(phases.get("receipt_ms", 0.0)),
            "safety_ms": 0.0,
            "settle_ms": float(phases.get("settle_ms", 0.0)),
            "proxy_ms": round(elapsed_ms),
            "policy_blocked": policy_blocked,
            **{key: facts[key] for key in ("image_bytes", "images") if facts[key]},
        })

    async def call(self, name: str, args: dict[str, Any]) -> types.CallToolResult:
        start = time.perf_counter()
        if self.log.finished and name != "done":
            return text_result("the task is over", True)
        self.log.calls += 1
        policy_blocked = False
        if name == "done":
            result_value = args.get("result") if isinstance(args, dict) else None
            if not isinstance(result_value, dict):
                result = text_result("done requires a result object", True)
            else:
                self.log.done_called = True
                self.log.answer = answer_from_result(result_value)
                result = text_result(json.dumps({"done": True}, separators=(",", ":")))
                self.record(name, args, result, (time.perf_counter() - start) * 1000)
                if self.log.multi_turn:
                    # A multi-turn session ends each utterance with done; the session continues on the same server.
                    self.log.turn_answers.append(self.log.answer)
                    self.log.log({"type": "turn_done", "turn": len(self.log.turn_answers) - 1, "answer": self.log.answer})
                    return result
                self.log.finish("done")
                return result
        elif self.log.calls > self.log.max_calls:
            result = text_result(f"call budget of {self.log.max_calls} used up; call done now", True)
        elif name not in self.allowed or self.prohibited(name):
            policy_blocked = self.prohibited(name)
            if policy_blocked:
                self.log.policy_violations.append(name)
            result = text_result(
                f"tool {name!r} is not available in this GUI-only benchmark" if policy_blocked else f"unknown tool {name}",
                True,
            )
        elif session_hazards := session_control_escape_args(args or {}, menu_context="menu" in name.casefold()):
            policy_blocked = True
            self.log.policy_violations.extend(f"{name}.session_control:{hazard}" for hazard in session_hazards)
            result = text_result(f"session-control action(s) are not available in this GUI-only benchmark: {', '.join(session_hazards)}", True)
        elif nested := nested_escape_names(args or {}, self.prohibited):
            policy_blocked = True
            self.log.policy_violations.extend(f"{name}->{nested_name}" for nested_name in nested)
            result = text_result(f"nested tool(s) are not available in this GUI-only benchmark: {', '.join(nested)}", True)
        elif denied_keys := denied_argument_keys(name, args or {}, self.argument_denies):
            policy_blocked = True
            self.log.policy_violations.extend(f"{name}.{key}" for key in denied_keys)
            result = text_result(f"argument(s) are not available in this GUI-only benchmark: {', '.join(denied_keys)}", True)
        elif file_keys := filesystem_escape_args(args or {}, allowed_urls=self.allowed_urls):
            policy_blocked = True
            self.log.policy_violations.extend(f"{name}.{key}" for key in file_keys)
            result = text_result(f"file/URL argument(s) are not available in this GUI-only benchmark: {', '.join(file_keys)}", True)
        else:
            try:
                result = await self.child.call_tool(name, args or {})
                self.log.steps += self.actionish(name, args)
            except Exception as exc:
                result = text_result(f"{type(exc).__name__}: {exc}", True)
        self.record(name, args, result, (time.perf_counter() - start) * 1000, policy_blocked)
        return strip_phase_timing_meta(result)

    @staticmethod
    def actionish(name: str, args: dict[str, Any] | None = None) -> int:
        if not re.search(r"(?i)click|type|press|key|drag|scroll|select|menu|hotkey|act|set_value|perform|run_steps|batch", name):
            return 0
        if isinstance(args, dict):
            for key in BATCH_PAYLOAD_KEYS:
                batch = args.get(key)
                if isinstance(batch, str):
                    try:
                        batch = json.loads(batch)
                    except (TypeError, json.JSONDecodeError):
                        batch = None
                if isinstance(batch, list):
                    return max(1, len(batch))
        return 1


def child_environment() -> dict[str, str]:
    """Benchmark-owned child environment: enough for ssh/node launchers, without host API keys or agent secrets."""
    keys = [
        "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TZ", "TMPDIR",
        "MACVM_HOST", "MACVM_KEY", "MACVM_KNOWN_HOSTS", "MACVM_USER",
    ]
    return {key: value for key in keys if (value := os.environ.get(key)) is not None}


async def serve(args: argparse.Namespace) -> None:
    child_command = list(args.child)
    if child_command and child_command[0] == "--":
        child_command = child_command[1:]
    if not child_command:
        raise RuntimeError("proxy needs a child command after --")
    log = BenchLog(Path(args.log), args.task_id, args.goal, args.arm, args.max_calls, multi_turn=args.multi_turn)
    forbidden = [re.compile(pattern) for pattern in args.forbid]
    loop = asyncio.get_running_loop()
    current = asyncio.current_task()
    def stop() -> None:
        if current:
            current.cancel()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop)
    try:
        async with AsyncExitStack() as stack:
            params = StdioServerParameters(command=child_command[0], args=child_command[1:], env=child_environment())
            streams = await stack.enter_async_context(stdio_client(params))
            child = await stack.enter_async_context(ClientSession(*streams))
            await child.initialize()
            proxy = DesktopProxy(child, log, forbidden, parse_argument_denies(args.deny_args))
            proxy.allowed_urls = tuple(args.allow_url)
            await proxy.list_tools()
            log.ready()
            server = Server("ui", instructions=(
                "Use only the exposed graphical desktop and web page observation and input tools; open web pages only "
                "at the URL the goal gives. Do not use shell, file-system, AppleScript, clipboard or account tools. "
                "Finish with done."
                if args.allow_url else
                "Use only the exposed graphical desktop observation and input tools. Do not use shell, file-system, "
                "AppleScript, browser automation, clipboard or account tools. Finish with done."
            ))
            server.list_tools()(proxy.list_tools)
            server.call_tool(validate_input=False)(proxy.call)
            async with stdio_server() as io_streams:
                await server.run(*io_streams, server.create_initialization_options())
    except asyncio.CancelledError:
        pass
    finally:
        log.finish("signal" if current and current.cancelled() else "exit")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--goal", required=True)
    parser.add_argument("--arm", required=True)
    parser.add_argument("--max-calls", type=int, default=50)
    parser.add_argument("--forbid", action="append", default=[])
    parser.add_argument("--deny-args", action="append", default=[])
    parser.add_argument("--allow-url", action="append", default=[], help="URL prefix a browser task may open (repeatable)")
    parser.add_argument("--multi-turn", action="store_true", help="a conversation: done ends a turn, not the session")
    parser.add_argument("child", nargs=argparse.REMAINDER)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    asyncio.run(serve(parse_args(argv)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
