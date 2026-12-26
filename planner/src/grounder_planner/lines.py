"""The line-oriented receipt format (Windows UIA): a JSON header, then ``section:`` blocks of element lines.

Windows receipts keep the documented JSON envelope on the first line and move the long lists into text sections,
with ``"text_block"`` left as a placeholder in the header::

    {"surface":"uia-7995998","revision":1,"kind":"snapshot","data":{..., "navigation":"text_block", ...}}
    navigation:
    u01:000 tab "orbit-note.txt. Unmodified." {"selected":true}
    u01:001 menuitem "File" {"kind":"menu","operations":["expand"]}

    other_controls:
    u01:006 textbox "Text editor" {"example":{...}}

Element lines are ``<ref> <role> "<label>" [<json>]``; a ref of ``-`` marks an entry without a control ref (a
row seen through a collection, a page-level change). Other lines are ``key: value`` (``result: verified — …``)
or free text. ``fold`` turns all of it back into the JSON shape the compact state already understands: each
section becomes a list of element dicts under ``data``, ``then.<section>`` goes under ``data.then.data``, and
free lines are kept under ``data.lines``. Nothing here imports tiny-grounder; it follows the wire format only.
"""
from __future__ import annotations

import json
import re
from typing import Any

SECTION_RE = re.compile(r"^(?P<name>[A-Za-z_][\w.]*):\s*$")
KEYVAL_RE = re.compile(r"^(?P<key>[a-z_][\w]*):\s+(?P<value>.+)$")
# ref role "label" {json}: the label runs to the quote before " {" (or before the end of the line).
ELEMENT_JSON_RE = re.compile(r'^(?P<ref>\S+) (?P<role>[^"]*?) ?"(?P<label>.*?)" (?P<json>\{.*\})$')
ELEMENT_RE = re.compile(r'^(?P<ref>\S+) (?P<role>[^"]*?) ?"(?P<label>.*)"$')
PLACEHOLDER = "text_block"


def split_header(text: str) -> tuple[dict[str, Any] | None, str]:
    """(header object, the text after it) when the receipt starts with a JSON object followed by more text."""
    stripped = (text or "").lstrip()
    if not stripped.startswith("{"):
        return None, text or ""
    try:
        obj, end = json.JSONDecoder().raw_decode(stripped)
    except json.JSONDecodeError:
        return None, text or ""
    if not isinstance(obj, dict):
        return None, text or ""
    return obj, stripped[end:]


def parse_element(line: str) -> dict[str, Any] | None:
    m = ELEMENT_JSON_RE.match(line) or ELEMENT_RE.match(line)
    if not m:
        return None
    role = m.group("role").strip()
    if not role or len(role.split()) > 3:
        return None
    out: dict[str, Any] = {}
    extra = m.groupdict().get("json")
    if extra:
        try:
            parsed = json.loads(extra)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            out.update(parsed)
        else:
            return None
    ref = m.group("ref")
    if ref != "-":
        out["ref"] = ref
    out["role"] = role
    label = m.group("label")
    if label:
        out["label"] = label.replace('\\"', '"')
    return out


def parse_sections(body: str) -> tuple[dict[str, list[dict[str, Any]]], dict[str, str], list[str]]:
    """(sections of element dicts, key: value lines, free lines) from the text after the header."""
    sections: dict[str, list[dict[str, Any]]] = {}
    keyvals: dict[str, str] = {}
    free: list[str] = []
    current: str | None = None
    for raw in (body or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        sec = SECTION_RE.match(line)
        if sec:
            current = sec.group("name")
            sections.setdefault(current, [])
            continue
        if current is not None:
            el = parse_element(line)
            if el is not None:
                sections[current].append(el)
                continue
        kv = KEYVAL_RE.match(line)
        if kv and current is None:
            keyvals[kv.group("key")] = kv.group("value")
            continue
        free.append(line)
    return sections, keyvals, free


def fold(header: dict[str, Any], body: str) -> dict[str, Any]:
    """The header with its text sections folded into ``data``."""
    payload = dict(header)
    data = payload.get("data")
    if not isinstance(data, dict):
        data = {}
        if "error" not in payload:
            payload["data"] = data
    else:
        data = dict(data)
        payload["data"] = data
    sections, keyvals, free = parse_sections(body)
    for name, items in sections.items():
        if name.startswith("then."):
            then = data.get("then") if isinstance(data.get("then"), dict) else {}
            then = dict(then)
            then_data = dict(then.get("data") or {}) if isinstance(then.get("data"), dict) else {}
            then_data[name[len("then."):]] = items
            then["data"] = then_data
            data["then"] = then
        elif name == "state_changes":
            data["state_changes"] = items
        elif isinstance(data.get(name), list) and data.get(name) and all(isinstance(x, dict) for x in data[name]):
            data[name] = [*data[name], *items]
        else:
            data[name] = items
    for key, value in keyvals.items():
        data.setdefault(f"{key}_line", value)
    if free:
        data["lines"] = free[:200]
    # Placeholders the text never filled stay out of the state.
    for key in [k for k, v in data.items() if v == PLACEHOLDER]:
        data[key] = []
    return payload


def parse_line_receipt(text: str) -> dict[str, Any] | None:
    """The folded payload of a JSON-header-plus-lines receipt, or None when the text is not one."""
    header, body = split_header(text)
    if header is None or not body.strip():
        return None
    return fold(header, body)
