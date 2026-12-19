#!/usr/bin/env python3
"""Offline replay of a line-oriented UIA control-list serialization prototype.

This changes only captured tool-result JSON for measurement. It does not import the server or
modify run records. Token counts use cl100k_base as a tokenizer proxy.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
from typing import Any

import tiktoken

DEFAULT_ROOT = Path("/Users/nhestrompia/Projects/tiny-grounder/runs/windows")
SHORT_REF = re.compile(r"\bu[0-9a-z]{2}:[0-9a-z]{3}\b")
LONG_REF = re.compile(r"\buia-\d+:r\d+:[^\s\"'<>]+")
REF_ANY = re.compile(r"\b(?:u[0-9a-z]{2}:[0-9a-z]{3}|uia-\d+:r\d+:[^\s\"'<>]+)\b")
TOKENIZER = tiktoken.get_encoding("cl100k_base")


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def quoted(value: Any) -> str:
    return json.dumps(str(value or ""), ensure_ascii=False)


def control_line(item: dict[str, Any]) -> str:
    ref = str(item.get("ref") or item.get("target_ref") or "-")
    role = str(item.get("role") or item.get("kind") or item.get("type") or "unknown")
    label = item.get("label", item.get("text", item.get("name", "")))
    parts = [ref, role, quoted(label)]
    flags = []
    for key in ("checked", "selected", "expanded", "focused", "enabled"):
        value = item.get(key)
        if value is not None:
            flags.append(key if value is True else f"{key}={str(value).lower()}")
    changes = item.get("changes")
    if isinstance(changes, dict):
        for key in ("value", "checked", "selected", "expanded", "text"):
            change = changes.get(key)
            if isinstance(change, dict) and change.get("after") is not None:
                value = change["after"]
                flags.append(f"{key}={quoted(value)}" if key in {"value", "text"} else (key if value is True else f"{key}={str(value).lower()}"))
    operations = item.get("operations")
    if isinstance(operations, list) and operations:
        flags.append("ops=" + "|".join(str(op) for op in operations))
    call = item.get("call")
    if isinstance(call, dict):
        action = (call.get("arguments") or {}).get("action") or {}
        if isinstance(action, dict) and action.get("op"):
            flags.append("ops=" + str(action["op"]))
    if item.get("parent"):
        flags.append("in=" + quoted(item["parent"]))
    if flags:
        parts.append("[" + " ".join(flags) + "]")
    return " ".join(parts)


def row_lines(row: Any) -> list[str]:
    if not isinstance(row, dict):
        return []
    entries: list[dict[str, Any]] = []
    if row.get("ref"):
        entries.append({"ref": row["ref"], "role": row.get("role", "row"), "label": row.get("label", row.get("text", row.get("key", ""))), **{k: row[k] for k in ("checked", "selected", "expanded", "focused", "enabled", "operations") if k in row}})
    for cell in (row.get("cells") or {}).values() if isinstance(row.get("cells"), dict) else []:
        if isinstance(cell, dict) and cell.get("ref"):
            entries.append({"ref": cell["ref"], "role": cell.get("role", "cell"), "label": cell.get("text", cell.get("value", ""))})
    for action in row.get("actions", []) if isinstance(row.get("actions"), list) else []:
        if isinstance(action, dict) and action.get("ref"):
            entries.append(action)
    seen: set[str] = set()
    lines = []
    for entry in entries:
        ref = str(entry.get("ref") or "")
        if ref and ref in seen:
            continue
        if ref:
            seen.add(ref)
        lines.append(control_line(entry))
    if not lines:
        label = row.get("label", row.get("key", ""))
        if label:
            lines.append(control_line({"role": "row", "label": label}))
    return lines


def control_block(items: list[Any], *, find_matches: bool = False) -> str:
    lines: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if find_matches and not item.get("ref") and item.get("type") not in {"control", "view_control"}:
            lines.append("!" + compact_json(item))
            continue
        if item.get("ref") or item.get("target_ref") or find_matches:
            lines.append(control_line(item))
        elif item.get("cells") is not None or item.get("actions") is not None:
            lines.extend(row_lines(item))
        else:
            # Keep non-control diff markers visible in the same string block.
            lines.append("!" + compact_json(item))
    return "\n".join(lines)


def transform_collection(collection: Any) -> Any:
    if not isinstance(collection, dict):
        return collection
    out = dict(collection)
    sample = out.get("sample_row")
    if isinstance(sample, dict):
        out["sample_row"] = "\n".join(row_lines(sample))
    rows = out.get("rows")
    if isinstance(rows, list):
        out["rows"] = "\n".join(line for row in rows for line in row_lines(row))
    return out


def transform_post_state(post: Any) -> Any:
    if not isinstance(post, dict):
        return post
    out = dict(post)
    if isinstance(out.get("controls"), list):
        out["controls"] = control_block(out["controls"])
    if isinstance(out.get("collections"), list):
        out["collections"] = [transform_collection(collection) for collection in out["collections"]]
    return out


def transform_envelope(envelope: dict[str, Any]) -> dict[str, Any]:
    """Convert all known UIA control lists to the same ref/role/label line form."""
    out = dict(envelope)
    data = dict(out.get("data") or {})
    for key in ("navigation", "other_controls", "state_changes"):
        if isinstance(data.get(key), list):
            data[key] = control_block(data[key])
    if isinstance(data.get("collections"), list):
        data["collections"] = [transform_collection(collection) for collection in data["collections"]]
    if isinstance(data.get("matches"), list):
        data["matches"] = control_block(data["matches"], find_matches=True)
    if isinstance(data.get("find"), dict):
        find = dict(data["find"])
        if isinstance(find.get("matches"), list):
            find["matches"] = control_block(find["matches"], find_matches=True)
        data["find"] = find
    if isinstance(data.get("post_state"), dict):
        data["post_state"] = transform_post_state(data["post_state"])
    opened = data.get("window_open")
    if isinstance(opened, list):
        data["window_open"] = [
            {**item, "buttons": control_block(item["buttons"])} if isinstance(item, dict) and isinstance(item.get("buttons"), list) else item
            for item in opened
        ]
    out["data"] = data
    return out


def refs_in(value: Any) -> set[str]:
    refs: set[str] = set()
    if isinstance(value, str):
        refs.update(REF_ANY.findall(value))
    elif isinstance(value, dict):
        for key, nested in value.items():
            refs.update(refs_in(key))
            refs.update(refs_in(nested))
    elif isinstance(value, (list, tuple)):
        for nested in value:
            refs.update(refs_in(nested))
    return refs


def ref_occurrences(value: Any) -> list[str]:
    if isinstance(value, str):
        return REF_ANY.findall(value)
    if isinstance(value, dict):
        return [ref for key, nested in value.items() for ref in (ref_occurrences(key) + ref_occurrences(nested))]
    if isinstance(value, (list, tuple)):
        return [ref for nested in value for ref in ref_occurrences(nested)]
    return []


def field_chars(envelope: dict[str, Any]) -> dict[str, int]:
    data = envelope.get("data")
    if not isinstance(data, dict):
        return {}
    return {key: len(compact_json(value)) for key, value in data.items()}


def field_utf8_bytes(envelope: dict[str, Any]) -> dict[str, int]:
    data = envelope.get("data")
    if not isinstance(data, dict):
        return {}
    return {key: len(compact_json(value).encode("utf-8")) for key, value in data.items()}


def parse_trace(path: Path) -> list[tuple[str, str, Any]]:
    pending: dict[str, str] = {}
    events: list[tuple[str, str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = event.get("message") or {}
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        if event.get("type") == "assistant":
            for part in content:
                if part.get("type") == "tool_use":
                    tool = str(part.get("name", "unknown")).rsplit("__", 1)[-1]
                    pending[str(part.get("id"))] = tool
                    events.append(("use", tool, part.get("input") or {}))
        elif event.get("type") == "user":
            for part in content:
                if part.get("type") != "tool_result":
                    continue
                name = pending.get(str(part.get("tool_use_id")), "unknown")
                text = "".join(block.get("text", "") for block in part.get("content", []) if isinstance(block, dict) and block.get("type") == "text")
                try:
                    payload = json.loads(text)
                except json.JSONDecodeError:
                    events.append(("result", name, text))
                    continue
                events.append(("result", name, payload))
    return events


def run_arm(root: Path, arm: str, *, prototype: bool = False) -> dict[str, Any]:
    records_path = root / arm / "results.jsonl"
    records = [json.loads(line) for line in records_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    result: dict[str, Any] = {
        "calls": Counter(), "chars_before": Counter(), "chars_after": Counter(),
        "bytes_before": Counter(), "bytes_after": Counter(),
        "tokens_before": Counter(), "tokens_after": Counter(),
        "fields": defaultdict(Counter), "field_bytes": defaultdict(Counter),
        "tool_field_chars": defaultdict(Counter), "tool_field_bytes": defaultdict(Counter),
        "long_refs": Counter(), "short_refs": Counter(), "lost_refs": [], "invented_refs": [],
        "ref_chars": Counter(), "ref_tokens": Counter(),
        "result_records": len(records), "turns": sum(int(record.get("turns") or 0) for record in records),
    }
    for record in records:
        trace = root / arm / "logs" / str(record.get("agent_log") or "")
        if not trace.exists():
            continue
        prior_raw_refs: set[str] = set()
        prior_compact_refs: set[str] = set()
        for event_kind, tool, payload in parse_trace(trace):
            if event_kind == "use":
                for ref in refs_in(payload):
                    if ref in prior_raw_refs and ref not in prior_compact_refs:
                        result["lost_refs"].append({"trace": trace.name, "tool": tool, "ref": ref})
                    elif ref not in prior_raw_refs:
                        result["invented_refs"].append({"trace": trace.name, "tool": tool, "ref": ref})
                continue
            result["calls"][tool] += 1
            if not isinstance(payload, dict) or not {"kind", "data"}.issubset(payload):
                text = payload if isinstance(payload, str) else compact_json(payload)
                result["chars_before"][tool] += len(text)
                result["chars_after"][tool] += len(text)
                result["bytes_before"][tool] += len(text.encode("utf-8"))
                result["bytes_after"][tool] += len(text.encode("utf-8"))
                result["tokens_before"][tool] += len(TOKENIZER.encode(text))
                result["tokens_after"][tool] += len(TOKENIZER.encode(text))
                continue
            before_text = compact_json(payload)
            transformed = transform_envelope(payload) if prototype else payload
            after_text = compact_json(transformed)
            result["chars_before"][tool] += len(before_text)
            result["chars_after"][tool] += len(after_text)
            result["bytes_before"][tool] += len(before_text.encode("utf-8"))
            result["bytes_after"][tool] += len(after_text.encode("utf-8"))
            result["tokens_before"][tool] += len(TOKENIZER.encode(before_text))
            result["tokens_after"][tool] += len(TOKENIZER.encode(after_text))
            for field, chars in field_chars(payload).items():
                result["fields"][field][tool] += chars
            for field, size in field_utf8_bytes(payload).items():
                result["field_bytes"][field][tool] += size
            for field, chars in field_chars(transformed).items():
                result["tool_field_chars"][field][tool] += chars
            for field, size in field_utf8_bytes(transformed).items():
                result["tool_field_bytes"][field][tool] += size
            raw_refs = refs_in(payload)
            compact_refs = refs_in(transformed)
            result["long_refs"][tool] += len(LONG_REF.findall(before_text))
            result["short_refs"][tool] += len(SHORT_REF.findall(before_text))
            refs = ref_occurrences(payload)
            result["ref_chars"][tool] += sum(len(ref) for ref in refs)
            result["ref_tokens"][tool] += sum(len(TOKENIZER.encode(ref)) for ref in refs)
            prior_raw_refs.update(raw_refs)
            prior_compact_refs.update(compact_refs)
    return result


def summarise(result: dict[str, Any]) -> dict[str, Any]:
    tools = sorted(set(result["calls"]) | set(result["chars_before"]))
    table = {}
    for tool in tools:
        before, after = result["chars_before"][tool], result["chars_after"][tool]
        table[tool] = {
            "calls": result["calls"][tool],
            "chars_before": before,
            "chars_after": after,
            "utf8_bytes_before": result["bytes_before"][tool],
            "utf8_bytes_after": result["bytes_after"][tool],
            "char_delta_pct": round((after / before - 1) * 100, 2) if before else 0,
            "cl100k_before": result["tokens_before"][tool],
            "cl100k_after": result["tokens_after"][tool],
        }
    totals = {
        "calls": sum(result["calls"].values()),
        "chars_before": sum(result["chars_before"].values()),
        "chars_after": sum(result["chars_after"].values()),
        "utf8_bytes_before": sum(result["bytes_before"].values()),
        "utf8_bytes_after": sum(result["bytes_after"].values()),
        "cl100k_before": sum(result["tokens_before"].values()),
        "cl100k_after": sum(result["tokens_after"].values()),
    }
    fields = {
        field: {"before": sum(per_tool.values()), "by_tool": dict(per_tool)}
        for field, per_tool in sorted(result["fields"].items(), key=lambda pair: sum(pair[1].values()), reverse=True)
    }
    return {
        "records": result["result_records"], "turns": result["turns"], "totals": totals,
        "tools": table, "raw_field_chars": fields,
        "raw_field_utf8_bytes": {field: sum(per_tool.values()) for field, per_tool in result["field_bytes"].items()},
        "compact_field_chars": {field: sum(per_tool.values()) for field, per_tool in result["tool_field_chars"].items()},
        "compact_field_utf8_bytes": {field: sum(per_tool.values()) for field, per_tool in result["tool_field_bytes"].items()},
        "long_ref_occurrences": dict(result["long_refs"]),
        "short_ref_occurrences": dict(result["short_refs"]),
        "ref_chars": dict(result["ref_chars"]),
        "ref_cl100k_tokens": dict(result["ref_tokens"]),
        "lost_ref_uses": result["lost_refs"],
        "invented_ref_uses": result["invented_refs"],
    }


def token_density_examples() -> dict[str, Any]:
    examples = {
        "json_key_and_quotes": '"navigation":',
        "short_ref": "u00:004",
        "long_ref": "uia-80544808:r16:uia-h98780d50",
        "number_coordinate": "[-12.5,340.0,1024,768]",
        "unicode_label_json": compact_json("Ελληνικά — café\nline"),
        "escaped_unicode_json": json.dumps("Ελληνικά — café\nline", ensure_ascii=True),
    }
    return {name: {"text": text, "chars": len(text), "cl100k_tokens": len(TOKENIZER.encode(text)), "tokens_per_char": round(len(TOKENIZER.encode(text)) / max(1, len(text)), 3)} for name, text in examples.items()}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--r62-arm", default="ab-r62/N-42520f1")
    parser.add_argument("--r63-arm", default="ab-r63/N-27d193d")
    args = parser.parse_args()
    root = args.root
    r62 = run_arm(root, args.r62_arm)
    r63 = run_arm(root, args.r63_arm)
    r63_compact = run_arm(root, args.r63_arm, prototype=True)
    print(json.dumps({
        "tokenizer": "tiktoken cl100k_base (proxy, not Haiku tokenizer)",
        "r62": summarise(r62),
        "r63": summarise(r63),
        "r63_line_prototype": summarise(r63_compact),
        "token_density_examples": token_density_examples(),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
