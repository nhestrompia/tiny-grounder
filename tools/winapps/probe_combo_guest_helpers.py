"""MCP-envelope parsing and host-testable VLC combo probe orchestration."""
from __future__ import annotations

import json
import re
from typing import Any, Callable

_CONTROL_LINE = re.compile(r'^([^ ]+) ([^ ]+) ("(?:\\.|[^"\\])*?")(?: (\{.*\}))?$')


def _text_blocks(result: Any) -> list[str]:
    blocks = getattr(result, "content", result if isinstance(result, list) else [])
    out = []
    for block in blocks:
        if isinstance(block, dict):
            if block.get("type") == "text":
                out.append(str(block.get("text", "")))
        elif getattr(block, "type", None) == "text":
            out.append(str(getattr(block, "text", "")))
        elif isinstance(block, str):
            out.append(block)
    return out


def parse_mcp_result(result: Any) -> tuple[dict[str, Any], str]:
    """Return the JSON envelope and any plain-text control-list block."""
    blocks = _text_blocks(result)
    for index, block in enumerate(blocks):
        try:
            envelope = json.loads(block)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(envelope, dict):
            return envelope, "\n".join(blocks[index + 1 :])
    return {}, "\n".join(blocks)


def envelope_data(envelope: Any) -> dict[str, Any]:
    data = envelope.get("data") if isinstance(envelope, dict) else None
    return data if isinstance(data, dict) else {}


def surface_rows(envelope: Any) -> list[dict[str, Any]]:
    rows = envelope_data(envelope).get("surfaces")
    # Current `surfaces` rows are objects; tolerate older string rows without treating
    # them as mappings (snapshot `windows` entries are also sometimes plain strings).
    return [row if isinstance(row, dict) else {"title": row} for row in rows if isinstance(row, (dict, str))] if isinstance(rows, list) else []


def _control_lines(block: str, section: str) -> list[dict[str, Any]]:
    active = False
    rows: list[dict[str, Any]] = []
    for line in block.splitlines():
        if line.endswith(":"):
            if active:
                break
            active = line[:-1] == section
            continue
        if not active or not line.strip():
            continue
        match = _CONTROL_LINE.fullmatch(line.strip())
        if not match:
            continue
        ref, role, label, attrs = match.groups()
        row = {"ref": ref, "role": role, "label": json.loads(label)}
        if attrs:
            parsed = json.loads(attrs)
            if isinstance(parsed, dict):
                row.update(parsed)
        rows.append(row)
    return rows


def controls(envelope: Any, text_block: str, section: str) -> list[dict[str, Any]]:
    value = envelope_data(envelope).get(section)
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict)]
    if value == "text_block":
        return _control_lines(text_block, section)
    return []


def privacy_continue_ref(envelope: Any, text_block: str = "") -> str | None:
    button = next((
        row for row in controls(envelope, text_block, "other_controls")
        if row.get("role") == "button" and str(row.get("label") or "").strip().casefold().startswith("continue")
    ), None)
    ref = button.get("ref") if isinstance(button, dict) else None
    return str(ref) if ref else None


def _surface_title(row: dict[str, Any]) -> str:
    # Surface rows have been emitted as strings by older envelopes and objects by current ones.
    if isinstance(row, str):
        return row
    return str(row.get("title") or row.get("name") or "")


def _find_combo(envelope: dict[str, Any], block: str) -> dict[str, Any] | None:
    data = envelope_data(envelope)
    candidates = []
    for section in ("navigation", "other_controls", "matches", "find"):
        value = data.get(section)
        if isinstance(value, dict):
            value = value.get("matches", [])
        if isinstance(value, list):
            candidates.extend(item for item in value if isinstance(item, dict))
        if value == "text_block":
            candidates.extend(_control_lines(block, section))
    for item in candidates:
        role = str(item.get("role") or "").casefold().replace(" ", "")
        label = str(item.get("label") or item.get("name") or "")
        if role in {"combobox", "combo"} and ("continue" in label.casefold() or item.get("value") in {"Ask", "Always", "Never"}):
            return item
    return None


def _current_value(envelope: dict[str, Any], block: str, ref: str) -> str:
    data = envelope_data(envelope)
    for section in ("navigation", "other_controls", "matches", "find"):
        for item in controls(envelope, block, section):
            if item.get("ref") == ref:
                value = item.get("value")
                if value is not None:
                    return str(value)
                selected = item.get("selected")
                if isinstance(selected, str):
                    return selected
                return ""
    readback = data.get("readback")
    return str(readback.get("value") or "") if isinstance(readback, dict) else ""


async def run_mcp_probe(
    session: Any,
    diagnose: Callable[[str, str | None], dict[str, Any]],
    emit: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Run the diagnostic using only the public v2 MCP surface.

    ``diagnose`` runs immediately before each MCP request and returns popup ownership facts.
    The sequence is intentionally fake-session-testable on the host.
    """
    observations: list[dict[str, Any]] = []

    async def call(tool: str, arguments: dict[str, Any], tag: str, target_ref: str | None = None):
        facts = diagnose(tag, target_ref)
        observations.append({"step": tag, "facts": facts})
        emit(json.dumps({"step": tag, "uia_before": facts}, ensure_ascii=False))
        result = await session.call_tool(tool, arguments)
        envelope, block = parse_mcp_result(result)
        emit(json.dumps({"step": tag, "receipt": envelope}, ensure_ascii=False))
        if block:
            emit(block)
        return envelope, block

    surfaces, _ = await call("surfaces", {}, "surfaces-initial")
    rows = surface_rows(surfaces)
    privacy = next((r for r in rows if "privacy and network access policy" in _surface_title(r).casefold()), None)
    main = next((r for r in rows if "vlc" in _surface_title(r).casefold() and "privacy" not in _surface_title(r).casefold()), None)
    if privacy:
        privacy_id = str(privacy.get("id") or privacy.get("surface") or "")
        if privacy_id:
            privacy_snapshot, privacy_block = await call("snapshot", {"surface": privacy_id}, "privacy-snapshot")
            button = next((x for x in controls(privacy_snapshot, privacy_block, "other_controls") if x.get("role") == "button" and str(x.get("label", "")).casefold().startswith("continue")), None)
            if button and button.get("ref"):
                await call("act", {"action": {"op": "click", "ref": button["ref"]}}, "privacy-continue", str(button["ref"]))

    if main is None:
        surfaces, _ = await call("surfaces", {}, "surfaces-vlc")
        rows = surface_rows(surfaces)
        main = next((r for r in rows if "vlc" in _surface_title(r).casefold()), None)
    if main is None:
        raise RuntimeError("benchmark setup did not expose a VLC surface")
    main_id = str(main.get("id") or main.get("surface") or "")
    if not main_id:
        raise RuntimeError("VLC surface has no id")
    await call("snapshot", {"surface": main_id}, "vlc-main-snapshot")
    await call("act", {"action": {"op": "key", "chord": "CTRL+P"}}, "open-preferences")
    surfaces, _ = await call("surfaces", {}, "surfaces-preferences")
    rows = surface_rows(surfaces)
    prefs = next((r for r in rows if "preferences" in _surface_title(r).casefold() and "vlc" in _surface_title(r).casefold()), None)
    # VLC's Qt title may be just "Simple Preferences"; accept that only after the shortcut.
    if prefs is None:
        prefs = next((r for r in rows if "preferences" in _surface_title(r).casefold()), None)
    if prefs is None:
        raise RuntimeError("benchmark VLC shortcut did not expose Preferences")
    prefs_id = str(prefs.get("id") or prefs.get("surface") or "")
    snapshot, block = await call("snapshot", {"surface": prefs_id}, "preferences-snapshot")
    combo = _find_combo(snapshot, block)
    if combo is None:
        found, found_block = await call("find", {"surface": prefs_id, "text": "Continue playback"}, "find-combo")
        combo = _find_combo(found, found_block)
    if combo is None or not combo.get("ref"):
        raise RuntimeError("tiny-grounder snapshot/find did not expose the Continue playback combo")
    ref = str(combo["ref"])
    original = (
        _current_value(snapshot, block, ref)
        or str(combo.get("value") or combo.get("selected") or "")
        or str(observations[-1]["facts"].get("combo_value") or "")
    )
    result: dict[str, Any] = {"preferences_title": _surface_title(prefs), "combo": combo, "initial_value": original, "observations": observations, "attempts": []}

    async def refresh_value(tag: str) -> str:
        current, current_block = await call("snapshot", {"surface": prefs_id}, tag, ref)
        match = _find_combo(current, current_block)
        return (
            _current_value(current, current_block, ref)
            or (str(match.get("value") or match.get("selected") or "") if match else "")
            or str(observations[-1]["facts"].get("combo_value") or "")
        )

    async def act(action: dict[str, Any], tag: str):
        return await call("act", {"action": action}, tag, ref)

    async def restore(tag: str) -> str:
        value = await refresh_value(tag + "-readback")
        if original and value.strip().casefold() != original.strip().casefold():
            await act({"op": "select_option", "ref": ref, "values": [original]}, tag + "-restore")
            value = await refresh_value(tag + "-restore-readback")
        return value

    # 1. Focus and Down, reading the combo after each dispatched operation.
    await act({"op": "focus", "ref": ref}, "focus-combo")
    await act({"op": "key", "chord": "DOWN"}, "set-focus-down")
    value = await refresh_value("set-focus-down-readback")
    result["attempts"].append({"name": "set_focus+Down", "value": value})
    await restore("reset-after-down")

    # 2. Alt+Down, then observe ownership before using Escape to close the popup.
    await act({"op": "focus", "ref": ref}, "focus-before-alt-down")
    await act({"op": "key", "chord": "ALT+DOWN"}, "alt-down")
    value = await refresh_value("alt-down-readback")
    result["attempts"].append({"name": "Alt+Down", "value": value, "popup": observations[-1]["facts"]})
    await act({"op": "key", "chord": "ESCAPE"}, "dismiss-alt-popup")
    await restore("reset-after-alt-down")

    # 3. Click, Down, then Enter only if the pre-Enter diagnostic proves an owned option popup.
    await act({"op": "click", "ref": ref}, "click-combo")
    await refresh_value("click-open-readback")
    await act({"op": "key", "chord": "DOWN"}, "click-down")
    await refresh_value("click-down-readback")
    before_enter = diagnose("before-enter-ownership-check", ref)
    observations.append({"step": "before-enter-ownership-check", "facts": before_enter})
    emit(json.dumps({"step": "before-enter-ownership-check", "uia_before": before_enter}, ensure_ascii=False))
    popup_owned = bool(before_enter.get("owned_popup_contains_wanted"))
    if popup_owned:
        await act({"op": "key", "chord": "ENTER"}, "click-down-enter")
    else:
        await act({"op": "key", "chord": "ESCAPE"}, "dismiss-unowned-popup")
    value = await refresh_value("click-sequence-readback")
    result["attempts"].append({"name": "click+Down+Enter", "value": value, "enter_sent": popup_owned})

    # Do not save. Restore the original selection, then dismiss the dialog with Escape.
    result["final_before_restore"] = value
    result["restored_value"] = await restore("final-restore")
    await act({"op": "key", "chord": "ESCAPE"}, "close-preferences-escape")
    result["observations"] = observations
    return result
