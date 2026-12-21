"""MCP-envelope parsing and host-testable VLC combo probe orchestration."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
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


def _snapshot_surface(envelope: Any) -> dict[str, Any]:
    surface = envelope_data(envelope).get("surface")
    return surface if isinstance(surface, dict) else {}


def _window_rows(envelope: Any) -> list[dict[str, Any]]:
    rows = envelope_data(envelope).get("windows")
    return [row if isinstance(row, dict) else {"title": str(row)} for row in rows if isinstance(row, (dict, str))] if isinstance(rows, list) else []


def _row_title(row: dict[str, Any]) -> str:
    return str(row.get("title") or row.get("name") or "")


def _row_surface(row: dict[str, Any]) -> str:
    return str(row.get("surface") or row.get("id") or "")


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


def _all_controls(envelope: dict[str, Any], block: str) -> list[dict[str, Any]]:
    out = []
    for section in ("navigation", "other_controls", "matches", "find"):
        out.extend(controls(envelope, block, section))
    matches = envelope_data(envelope).get("matches")
    if isinstance(matches, dict):
        out.extend(row for row in matches.get("matches", []) if isinstance(row, dict))
    return out


def _checked_value(row: dict[str, Any]) -> bool | None:
    value = row.get("checked")
    return value if isinstance(value, bool) else None


def _label(row: dict[str, Any]) -> str:
    return str(row.get("label") or row.get("name") or "")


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
    config_path = Path(os.environ.get("APPDATA", "")) / "vlc" / "vlcrc"
    config_existed = config_path.is_file()
    config_backup = config_path.read_bytes() if config_existed else b""
    advertised = {str(tool.name) for tool in (await session.list_tools()).tools}

    async def call(tool: str, arguments: dict[str, Any], tag: str, target_ref: str | None = None):
        if tool not in advertised:
            raise RuntimeError(f"probe requested unadvertised v2 tool: {tool}")
        facts = diagnose(tag, target_ref)
        observations.append({"step": tag, "facts": facts})
        emit(json.dumps({"step": tag, "uia_before": facts}, ensure_ascii=False))
        if tool == "act":
            arguments = {**arguments, "detail": "full"}
        result = await session.call_tool(tool, arguments)
        envelope, block = parse_mcp_result(result)
        emit(json.dumps({"step": tag, "receipt": envelope}, ensure_ascii=False))
        if block:
            emit(block)
        return envelope, block

    initial, initial_block = await call("snapshot", {}, "initial-snapshot")
    current = _snapshot_surface(initial)
    current_title = _row_title(current)
    main_id = ""
    main = None
    if "privacy and network access policy" in current_title.casefold():
        button_ref = privacy_continue_ref(initial, initial_block)
        if not button_ref:
            raise RuntimeError("VLC privacy dialog did not expose its Continue button")
        await call("act", {"action": {"op": "click", "ref": button_ref}}, "privacy-continue", button_ref)
        main = next((row for row in _window_rows(initial) if "vlc" in _row_title(row).casefold() and "privacy" not in _row_title(row).casefold()), None)
    elif "vlc" in current_title.casefold():
        main = current
    if main is None:
        refreshed, _ = await call("snapshot", {}, "vlc-main-discovery")
        refreshed_surface = _snapshot_surface(refreshed)
        if "vlc" in _row_title(refreshed_surface).casefold():
            main = refreshed_surface
    if main is None:
        main = next((row for row in _window_rows(initial) if "vlc" in _row_title(row).casefold() and "privacy" not in _row_title(row).casefold()), None)
    main_id = _row_surface(main or {})
    if not main_id:
        raise RuntimeError("VLC surface has no id")
    await call("snapshot", {"surface": main_id}, "vlc-main-snapshot")
    await call("act", {"action": {"op": "key", "chord": "CTRL+P"}}, "open-preferences")
    current_snapshot, _ = await call("snapshot", {}, "preferences-discovery")
    prefs = _snapshot_surface(current_snapshot)
    # VLC's Qt title may be just "Simple Preferences"; accept that only after the shortcut.
    if "preferences" not in _row_title(prefs).casefold():
        prefs = next((r for r in _window_rows(current_snapshot) if "preferences" in _row_title(r).casefold()), None)
    if prefs is None:
        raise RuntimeError("benchmark VLC shortcut did not expose Preferences")
    prefs_id = _row_surface(prefs)
    if not prefs_id:
        raise RuntimeError("VLC Preferences snapshot has no surface id")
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
    preferences_guard = {"enabled": True}
    ref_meta: dict[str, dict[str, str]] = {ref: {"label": _label(combo), "role": str(combo.get("role") or "")}}

    async def refresh_value(tag: str) -> str:
        nonlocal prefs_id
        prefs_id = await ensure_prefs()
        current, current_block = await call("snapshot", {"surface": prefs_id}, tag, ref)
        match = _find_combo(current, current_block)
        return (
            _current_value(current, current_block, ref)
            or (str(match.get("value") or match.get("selected") or "") if match else "")
            or str(observations[-1]["facts"].get("combo_value") or "")
        )

    async def act(action: dict[str, Any], tag: str):
        nonlocal prefs_id, ref
        action = dict(action)
        if preferences_guard["enabled"] and tag not in {"reopen-preferences", "open-preferences"}:
            prior_ref = str(action.get("ref") or "")
            meta = ref_meta.get(prior_ref)
            checked_surface = await ensure_prefs()
            if checked_surface != prefs_id:
                prefs_id = checked_surface
            if prior_ref and meta:
                refreshed = await find_one(
                    prefs_id, meta["label"],
                    lambda row: _label(row).strip().casefold() == meta["label"].strip().casefold()
                    and (not meta["role"] or str(row.get("role") or "").casefold() == meta["role"].casefold()),
                )
                if refreshed and refreshed.get("ref"):
                    action["ref"] = str(refreshed["ref"])
                    ref_meta[str(refreshed["ref"])] = meta
                    if meta["role"].casefold().replace(" ", "") in {"combobox", "combo"}:
                        ref = str(refreshed["ref"])
            elif action.get("op") == "select_option":
                refreshed = await find_one(prefs_id, "Continue playback", lambda row: "continue playback" in _label(row).casefold())
                if refreshed and refreshed.get("ref"):
                    action["ref"] = str(refreshed["ref"])
                    ref = str(refreshed["ref"])
        return await call("act", {"action": action}, tag, str(action.get("ref") or ref))

    async def find_one(surface_id: str, query: str, predicate: Callable[[dict[str, Any]], bool] | None = None):
        found, found_block = await call("find", {"text": query, "surface": surface_id, "k": 12}, "find-" + query.casefold().replace(" ", "-"))
        candidates = _all_controls(found, found_block)
        if predicate is not None:
            candidates = [row for row in candidates if predicate(row)]
        if candidates and candidates[0].get("ref"):
            row = candidates[0]
            ref_meta[str(row["ref"])] = {"label": _label(row), "role": str(row.get("role") or "")}
            return row
        data = envelope_data(found)
        next_call = data.get("next_call")
        if not isinstance(next_call, dict) and isinstance(found, dict):
            next_call = found.get("next_call")
        if isinstance(next_call, dict):
            tool = str(next_call.get("tool") or "")
            arguments = next_call.get("arguments") if isinstance(next_call.get("arguments"), dict) else {}
            action = arguments.get("action") if isinstance(arguments.get("action"), dict) else {}
            next_ref = action.get("ref") or arguments.get("ref")
            if tool == "act" and action.get("op") == "click" and next_ref:
                row = {"ref": str(next_ref), "role": "button", "label": query}
                if predicate is None or predicate(row):
                    ref_meta[str(next_ref)] = {"label": query, "role": "button"}
                    return row
        return candidates[0] if candidates else None

    async def snapshot_rows(surface_id: str, tag: str):
        env, block = await call("snapshot", {"surface": surface_id}, tag)
        return env, block, _all_controls(env, block)

    async def ensure_prefs():
        surface = None
        for attempt in range(3):
            facts = diagnose("preferences-foreground-check", ref)
            observations.append({"step": "preferences-foreground-check", "facts": facts})
            emit(json.dumps({"step": "preferences-foreground-check", "uia": facts}, ensure_ascii=False))
            if "preferences" in str(facts.get("foreground", {}).get("title") or "").casefold():
                env, _ = await call("snapshot", {}, "preferences-reopen-discovery")
                surface = _snapshot_surface(env)
                if "preferences" not in _row_title(surface).casefold():
                    surface = next((r for r in _window_rows(env) if "preferences" in _row_title(r).casefold()), None)
                if surface is not None:
                    break
            await call("act", {"action": {"op": "key", "chord": "CTRL+P", "surface": main_id}}, "reopen-preferences")
            env, _ = await call("snapshot", {}, "preferences-reopen-readback")
            surface = _snapshot_surface(env)
            if "preferences" not in _row_title(surface).casefold():
                surface = next((r for r in _window_rows(env) if "preferences" in _row_title(r).casefold()), None)
        if surface is None or not _row_surface(surface):
            raise RuntimeError("could not reopen VLC Preferences for restoration")
        return _row_surface(surface)

    async def advanced_playlist(prefs_surface: str, checked: bool | None = None):
        prefs_surface = await ensure_prefs()
        all_row = await find_one(prefs_surface, "All", lambda row: _label(row).strip().casefold() == "all")
        if all_row and all_row.get("ref"):
            await act({"op": "click", "ref": str(all_row["ref"])}, "show-settings-all")
        playlist = await find_one(prefs_surface, "Playlist", lambda row: _label(row).strip().casefold() == "playlist")
        if playlist and playlist.get("ref"):
            await act({"op": "click", "ref": str(playlist["ref"])}, "open-playlist-settings")
        env, block, rows = await snapshot_rows(prefs_surface, "playlist-settings-snapshot")
        box = next((row for row in rows if "playlist tree" in _label(row).casefold()), None)
        if box is None or not box.get("ref"):
            box = await find_one(prefs_surface, "playlist tree", lambda row: "playlist tree" in _label(row).casefold())
        if box is None or not box.get("ref"):
            return {"found": False, "controls": rows}
        before = _checked_value(box)
        if checked is not None and before is not checked:
            await act({"op": "set_checked", "ref": str(box["ref"]), "checked": checked}, "set-playlist-tree-" + str(checked).lower())
            _, _, after_rows = await snapshot_rows(prefs_surface, "playlist-settings-readback")
            match = next((row for row in after_rows if row.get("ref") == box.get("ref")), None)
            box = match or box
        return {"found": True, "ref": box.get("ref"), "label": _label(box), "before": before, "after": _checked_value(box)}

    async def save_preferences(prefs_surface: str, tag: str):
        prefs_surface = await ensure_prefs()
        save = await find_one(prefs_surface, "Save", lambda row: "button" in str(row.get("role") or "").casefold() and _label(row).strip().casefold() == "save")
        if save and save.get("ref"):
            await act({"op": "click", "ref": str(save["ref"])}, tag)
        else:
            emit(json.dumps({"step": tag, "warning": "Save button not found; not saving"}, ensure_ascii=False))
        return save

    def vlcrc_values():
        if not config_path.is_file():
            return {"exists": False, "qt-continue": [], "playlist-tree": []}
        lines = config_path.read_text(encoding="utf-8", errors="replace").splitlines()
        result = {"exists": True}
        for key in ("qt-continue", "playlist-tree"):
            result[key] = [line.split("=", 1)[1].strip() for line in lines if not line.startswith("#") and line.startswith(key + "=")]
        return result

    async def restore(tag: str) -> str:
        value = await refresh_value(tag + "-readback")
        if original and value.strip().casefold() != original.strip().casefold():
            await act({"op": "select_option", "ref": ref, "values": [original]}, tag + "-restore")
            value = await refresh_value(tag + "-restore-readback")
        return value

    # Exercise the production composite immediately after Preferences opens, before key experiments.
    before_select = diagnose("before-real-select-option", ref)
    observations.append({"step": "before-real-select-option", "facts": before_select})
    emit(json.dumps({"step": "before-real-select-option", "uia_before": before_select}, ensure_ascii=False))
    await act({"op": "select_option", "ref": ref, "values": ["Always"]}, "real-select-option-always")
    value = await refresh_value("real-select-option-readback")
    result["attempts"].append({"name": "act select_option Always", "value": value, "diagnostic": diagnose("after-real-select-option", ref)})
    await restore("reset-after-real-select-option")

    # 1. Focus and Down, reading the combo after each dispatched operation.
    await act({"op": "focus", "ref": ref}, "focus-combo")
    await act({"op": "key", "chord": "DOWN"}, "set-focus-down")
    value = await refresh_value("set-focus-down-readback")
    result["attempts"].append({"name": "set_focus+Down", "value": value})
    await restore("reset-after-down")

    # 2. Alt+Down, then Escape only if a visible owned popup contains the requested option.
    await act({"op": "focus", "ref": ref}, "focus-before-alt-down")
    await act({"op": "key", "chord": "ALT+DOWN"}, "alt-down")
    value = await refresh_value("alt-down-readback")
    alt_popup = diagnose("after-alt-down-popup-check", ref)
    observations.append({"step": "after-alt-down-popup-check", "facts": alt_popup})
    result["attempts"].append({"name": "Alt+Down", "value": value, "popup": alt_popup})
    if alt_popup.get("owned_popup_contains_wanted"):
        await act({"op": "key", "chord": "ESCAPE"}, "dismiss-owned-alt-popup")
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
    value = await refresh_value("click-sequence-readback")
    result["attempts"].append({"name": "click+Down+Enter", "value": value, "enter_sent": popup_owned})

    # Exercise the task's advanced settings route and Save, then measure the actual vlcrc bytes.
    playlist_original = await advanced_playlist(prefs_id)
    result["playlist_tree_before"] = playlist_original
    playlist_set = await advanced_playlist(prefs_id, True)
    result["playlist_tree_set_true"] = playlist_set
    await save_preferences(prefs_id, "save-diagnostic-settings")
    result["vlcrc_after_save"] = vlcrc_values()
    emit(json.dumps({"step": "vlcrc-after-save", "values": result["vlcrc_after_save"]}, ensure_ascii=False))

    # Re-open and restore via the UI. The byte-for-byte backup below is a final guard against
    # VLC normalizing or omitting default-valued settings while saving.
    try:
        prefs_id = await ensure_prefs()
        combo_now, combo_block = await call("snapshot", {"surface": prefs_id}, "restore-preferences-snapshot")
        combo_row = _find_combo(combo_now, combo_block)
        if combo_row and combo_row.get("ref") and original:
            ref = str(combo_row["ref"])
            await act({"op": "select_option", "ref": ref, "values": [original]}, "restore-combo-original")
        playlist_restored = await advanced_playlist(prefs_id, playlist_original.get("before") if playlist_original.get("found") else None)
        result["playlist_tree_restored"] = playlist_restored
        await save_preferences(prefs_id, "save-restored-settings")
    except Exception as exc:
        result["ui_restore_error"] = type(exc).__name__ + ": " + str(exc)
    finally:
        if config_existed:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_bytes(config_backup)
        else:
            config_path.unlink(missing_ok=True)
    result["vlcrc_restored"] = vlcrc_values()

    # Finish with Preferences dismissed, even if the UI restoration path could not find Save.
    result["final_before_restore"] = value
    try:
        prefs_id = await ensure_prefs()
        result["restored_value"] = await refresh_value("final-restore-readback")
        final_facts = diagnose("before-close-preferences", ref)
        if final_facts.get("foreground", {}).get("title", "").casefold().find("preferences") >= 0:
            cancel = await find_one(prefs_id, "Cancel", lambda row: "button" in str(row.get("role") or "").casefold() and _label(row).strip().casefold() == "cancel")
            if cancel and cancel.get("ref"):
                await act({"op": "click", "ref": str(cancel["ref"])}, "close-preferences-cancel")
            else:
                result["preferences_left_open"] = True
    except Exception as exc:
        result["final_close_error"] = type(exc).__name__ + ": " + str(exc)
    result["observations"] = observations
    return result
