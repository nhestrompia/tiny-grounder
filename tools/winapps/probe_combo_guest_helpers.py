"""Small standard-library snapshot helpers shared by the host tests and embedded probe."""
import json
import re
from typing import Any

_CONTROL_LINE = re.compile(r'^([^ ]+) ([^ ]+) ("(?:\\.|[^"\\])*")(?: (\{.*\}))?$')


def envelope_data(envelope: Any) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        return {}
    data = envelope.get("data")
    return data if isinstance(data, dict) else {}


def surface_rows(envelope: Any) -> list[dict[str, Any]]:
    rows = envelope_data(envelope).get("surfaces")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _controls_from_text_block(text_block: str, section: str) -> list[dict[str, Any]]:
    selected = False
    rows: list[dict[str, Any]] = []
    for line in text_block.splitlines():
        if line.endswith(":") and not line.startswith(("- ", '"')):
            name = line[:-1]
            if name == section:
                selected = True
                continue
            if selected:
                break
        if selected and line.strip():
            match = _CONTROL_LINE.fullmatch(line.strip())
            if not match:
                continue
            ref, role, label_json, attrs_json = match.groups()
            row = {"ref": ref, "role": role, "label": json.loads(label_json)}
            if attrs_json:
                attrs = json.loads(attrs_json)
                if isinstance(attrs, dict):
                    row.update(attrs)
            rows.append(row)
    return rows


def snapshot_controls(envelope: Any, section: str, text_block: str = "") -> list[dict[str, Any]]:
    value = envelope_data(envelope).get(section)
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict)]
    if value == "text_block":
        return _controls_from_text_block(text_block, section)
    return []


def privacy_continue_ref(envelope: Any, text_block: str = "") -> str | None:
    controls = snapshot_controls(envelope, "other_controls", text_block)
    button = next((
        row for row in controls
        if row.get("role") == "button" and str(row.get("label") or "").strip().casefold().startswith("continue")
    ), None)
    if button is None:
        button = next((
            row for row in controls
            if row.get("role") == "button" and str(row.get("label") or "").strip().casefold() == "close"
        ), None)
    ref = button.get("ref") if isinstance(button, dict) else None
    return str(ref) if ref else None
