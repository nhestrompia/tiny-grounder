"""Tagged-action compatibility normalization and authoritative payload validation."""

from __future__ import annotations

import math
from typing import Any

from grounder_tool.server.errors import ServerError

# Canonical public operations. `fill` is the batch form operation; a single-field fill/input alias is
# rewritten to `type` before validation. `hover` is public only where the adapter declares it.
ACTION_KEYS = {
    "click", "context_menu", "adjust", "type", "fill", "select_option", "set_checked", "select", "expand", "menu", "focus",
    "key", "back", "scroll", "click_at", "hover", "drag", "replace_text", "read_text", "rename", "new_folder", "select_files", "move_files", "copy_files",
}
REF_ACTION_KEYS = {"click", "context_menu", "adjust", "type", "select_option", "set_checked", "select", "expand", "hover", "replace_text", "rename"}
ALIAS_OPERATION_KEYS = {"input", "press"}

# The public discriminated union. Host-only safety modifiers are explicit rather than invisible pass-throughs.
ACTION_SCHEMA: dict[str, dict[str, tuple[type, ...]]] = {
    "click": {"ref": (str,)},
    "adjust": {"ref": (str,)},
    "type": {"ref": (str,), "text": (str,)},
    "fill": {"fields": (list,)},
    "select_option": {"ref": (str,), "values": (list,)},
    "set_checked": {"ref": (str,), "checked": (bool,)},
    "select": {"ref": (str,)},
    "expand": {"ref": (str,), "expanded": (bool,)},
    "menu": {"path": (list,)},
    "context_menu": {"ref": (str,)},
    "focus": {},
    "key": {"chord": (str,)},
    "back": {},
    "scroll": {},
    "click_at": {"x": (int, float), "y": (int, float)},
    "drag": {},
    "hover": {"ref": (str,)},
    "replace_text": {"ref": (str,), "text": (str,)},
    "read_text": {},
    "rename": {"ref": (str,), "name": (str,)},
    "new_folder": {"name": (str,)},
    "select_files": {"names": (list,)},
    "move_files": {"names": (list,), "destination": (str,)},
    "copy_files": {"names": (list,), "destination": (str,)},
}

ACTION_OPTIONAL_SCHEMA: dict[str, dict[str, tuple[type, ...]]] = {
    "adjust": {"amount": (int,), "value": (int, float)},
    "type": {"replace": (bool,), "submit": (bool,), "row": (int,), "column": (int,)},
    "select": {"additive": (bool,)},
    "click": {"additive": (bool,), "clicks": (int,), "button": (str,)},
    "focus": {"ref": (str,)},
    "key": {"ref": (str,), "amount": (int,)},
    "scroll": {"ref": (str,), "direction": (str,), "pages": (int, float)},
    "click_at": {"clicks": (int,), "button": (str,)},
    "context_menu": {"path": (list,)},
    "drag": {"ref": (str,), "to_ref": (str,), "x": (int, float), "y": (int, float), "to_x": (int, float), "to_y": (int, float)},
    "read_text": {"ref": (str,)},
    "replace_text": {"find": (str,)},
}
HOST_SAFETY_KEYS: dict[str, tuple[type, ...]] = {
    "target_app": (str,),
    "app": (str,),
    "allow_cross_app": (bool,),
    "discard_created_document": (bool,),
}

ACTION_EXAMPLES = {
    "click": '{"type":"click","ref":"<ref>"} — add "clicks":2 for a double-click or "button":"right" for a right-click',
    "context_menu": '{"type":"context_menu","ref":"<ref>"}',
    "adjust": '{"type":"adjust","ref":"<ref>","amount":5} to step, or {"type":"adjust","ref":"<slider ref>","value":0.5} to set an absolute slider value within its min..max',
    "type": '{"type":"type","ref":"<ref>","text":"text","replace":true}',
    "fill": '{"type":"fill","fields":[{"name":"From","value":"01/01/2024"},{"ref":"<ref>","text":"text"}]}',
    "select_option": '{"type":"select_option","ref":"<ref>","values":["value"]}',
    "set_checked": '{"type":"set_checked","ref":"<ref>","checked":true}',
    "select": '{"type":"select","ref":"<ref>"} or with "additive":true to ctrl+click additional rows into a multi-selection',
    "expand": '{"type":"expand","ref":"<ref>","expanded":true}',
    "menu": '{"type":"menu","path":["File","Save"]}',
    "context_menu": '{"type":"context_menu","ref":"<ref>","path":["Rename"]}',
    "focus": '{"type":"focus","ref":"<ref>"} or {"type":"focus"}',
    "key": '{"type":"key","chord":"ENTER"} or {"type":"key","chord":"LEFT","amount":27}',
    "back": '{"type":"back"}',
    "scroll": '{"type":"scroll","direction":"down","pages":1} or {"type":"scroll","ref":"<ref>","direction":"down","pages":1}',
    "click_at": '{"type":"click_at","x":100,"y":200}',
    "drag": '{"type":"drag","x":100,"y":200,"to_x":180,"to_y":260}',
    "hover": '{"type":"hover","ref":"<ref>"}',
    "drag": '{"type":"drag","ref":"<source ref>","to_ref":"<target ref>"} or {"type":"drag","ref":"<source ref>","x":100,"y":200}',
    "replace_text": '{"type":"replace_text","ref":"<edit ref>","text":"replacement","find":"exact text to replace (omit for whole document)"}',
    "read_text": '{"type":"read_text"} for the main editor, or {"type":"read_text","ref":"<edit ref>"}',
    "rename": '{"type":"rename","ref":"<item ref>","name":"new name"}',
    "new_folder": '{"type":"new_folder","name":"folder name"} in a File Explorer window: composite of the standard new-folder chord, name typing and confirmation',
    "select_files": '{"type":"select_files","names":["a.txt","b.txt"]} in a File Explorer window: ctrl+clicks the named file rows into one multi-selection in a single step; rows outside the viewport report as missing so you can scroll and repeat',
    "move_files": '{"type":"move_files","names":["a.txt","b.txt"],"destination":"subfolder"} in a File Explorer window: selects the named files, cuts them, enters the named subfolder and pastes — the whole move in one op; the receipt reports what arrived',
    "copy_files": '{"type":"copy_files","names":["a.txt","b.txt"],"destination":"subfolder"} in a File Explorer window: like move_files but copies instead of cutting',
}


def _type_name(types: tuple[type, ...]) -> str:
    names = []
    for item in types:
        names.append({str: "string", bool: "boolean", list: "list", int: "number", float: "number"}.get(item, item.__name__))
    return " or ".join(dict.fromkeys(names))


def _invalid(detail: str, op: str | None = None) -> ServerError:
    if op in ACTION_EXAMPLES:
        detail = f"{detail}; expected shape: {ACTION_EXAMPLES[op]}"
    return ServerError("invalid_argument", detail)


def _operation_word(value: Any) -> str:
    return str(value or "").strip().casefold()


def _rewrite_operation_aliases(action: dict[str, Any]) -> dict[str, Any]:
    """Rewrite natural operation names before the tagged-union compatibility pass.

    `fill` is ambiguous in the wild: with a single ref it is a typing alias, while a `fields`
    payload is the canonical batch operation. `input` always means type and `press` always means key.
    """
    out = dict(action)
    for key in ("op", "type"):
        word = _operation_word(out.get(key))
        if word == "input":
            out[key] = "type"
        elif word == "press":
            out[key] = "key"
        elif word == "fill" and "fields" not in out:
            out[key] = "type"
    for word in ALIAS_OPERATION_KEYS | {"fill"}:
        if word not in out:
            continue
        payload = out.pop(word)
        batch = word == "fill" and isinstance(payload, dict) and "fields" in payload
        if batch:
            out["fill"] = payload
            continue
        canonical = "key" if word == "press" else "type"
        if isinstance(payload, dict):
            for key, value in payload.items():
                out.setdefault(key, value)
        elif payload not in (None, True):
            if canonical == "type":
                out.setdefault("ref", payload)
            else:
                out.setdefault("chord", payload)
        out["op"] = canonical
    return out


def _compatibility_normalise(action: dict[str, Any]) -> dict[str, Any]:
    """Translate historical shorthand into the typed union without guessing unknown operations."""
    action = _rewrite_operation_aliases(action)
    raw_type = action.get("type")
    if isinstance(raw_type, str) and "op" not in action and raw_type not in ACTION_KEYS:
        raise _invalid(f"action.type/op {raw_type!r} is not a supported operation; supported operations: {sorted(ACTION_KEYS)}")
    typed_form = isinstance(raw_type, str) and raw_type in ACTION_KEYS
    raw_op = action.get("op") or (raw_type if typed_form else None)
    if raw_op is not None:
        if not isinstance(raw_op, str) or raw_op not in ACTION_KEYS:
            raise _invalid(f"action.type/op {raw_op!r} is not a supported operation; supported operations: {sorted(ACTION_KEYS)}")
        out = {key: value for key, value in action.items() if key not in {"op", "type", raw_op}}
        marker = action.get(raw_op)
        if isinstance(marker, dict):
            out.update(marker)
        elif marker not in (None, True) and raw_op in REF_ACTION_KEYS and "ref" not in out:
            out["ref"] = marker
        elif marker not in (None, True) and raw_op == "key" and "chord" not in out:
            out["chord"] = marker
        elif marker not in (None, True) and raw_op == "menu" and "path" not in out:
            out["path"] = marker
        out["op"] = raw_op
        return out

    present = [key for key in ACTION_KEYS if key in action]
    if len(present) != 1:
        raise _invalid(f"action must tag exactly one of {sorted(ACTION_KEYS)}")
    op = present[0]
    payload = action[op]
    out = {key: value for key, value in action.items() if key != op}
    if isinstance(payload, dict):
        out.update(payload)
    elif op in REF_ACTION_KEYS:
        out["ref"] = payload
    elif op == "key":
        out["chord"] = payload
    elif op == "menu":
        out["path"] = payload
    elif payload not in (None, True):
        raise _invalid(f"action.{op} shorthand must be an object or the documented scalar", op)
    out["op"] = op
    return out


def _single_text_value(out: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in out:
            return out.pop(key)
    return None


def _coerce_string_list(value: Any) -> list[str] | None:
    """Parse a stringified JSON list of strings back into a list, else None.

    Agents serialize list parameters as JSON text often enough that every list-typed
    parameter needs the same forgiveness the menu path already has.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith("["):
        return None
    try:
        import json as _json
        decoded = _json.loads(text)
    except Exception:
        return None
    if isinstance(decoded, list) and all(isinstance(item, str) for item in decoded):
        return [item for item in decoded]
    return None


def _normalise_aliases(out: dict[str, Any]) -> dict[str, Any]:
    op = out["op"]
    for key in ("names", "values"):
        coerced = _coerce_string_list(out.get(key))
        if coerced is not None:
            out[key] = coerced
    if op == "type" and "text" not in out:
        value = _single_text_value(out, "value", "input")
        if value is not None:
            out["text"] = str(value)
    if op == "select" and ("value" in out or "option" in out):
        value = _single_text_value(out, "value", "option")
        out["op"] = op = "select_option"
        out["values"] = [str(value)]
    if op == "select_option" and "values" not in out:
        value = _single_text_value(out, "value", "option", "optionRefs")
        if isinstance(value, list):
            out["values"] = value
        elif value is not None:
            out["values"] = [str(value)]
    elif op == "select_option" and isinstance(out.get("values"), str):
        out["values"] = [out["values"]]
    if op == "adjust" and isinstance(out.get("value"), str):
        try:
            out["value"] = float(out["value"].strip().rstrip("%"))
        except ValueError:
            pass
    if op == "set_checked" and "checked" not in out and "value" in out:
        out["checked"] = out.pop("value")
    if op == "key":
        if "chord" not in out:
            for key in ("key", "button", "keys"):
                if key in out:
                    out["chord"] = out.pop(key)
                    break
        if isinstance(out.get("chord"), list):
            out["chord"] = "+".join(str(part) for part in out["chord"])
    if op == "expand" and "expanded" not in out:
        # The verb itself is explicit: bare expand(ref) means expand, not a schema error.
        out["expanded"] = True
    if op == "click_at" and "ref" in out and "x" not in out and "y" not in out:
        out["op"] = op = "click"
    if op == "scroll":
        # Historical clients sent page:true to distinguish a page scroll from a ref scroll.
        if out.pop("page", False) is True:
            out.pop("ref", None)
        out.setdefault("direction", "down")
        out.setdefault("pages", 1)
    if op in {"menu", "context_menu"}:
        path = out.get("path") or out.get("menu")
        if isinstance(path, str):
            # Agents serialize the list literal as JSON text ('["New","Key"]') often enough that the
            # ' > '-split fallback below would pass the whole blob through as one impossible item.
            parsed_items: list[str] | None = None
            text = path.strip()
            if text.startswith("["):
                try:
                    import json as _json
                    decoded = _json.loads(text)
                    if isinstance(decoded, list) and all(isinstance(item, str) for item in decoded):
                        parsed_items = [item.strip() for item in decoded if item.strip()]
                except Exception:
                    parsed_items = None
            if parsed_items is None:
                parsed_items = [part.strip() for part in text.replace("->", ">").split(">") if part.strip()]
            path = parsed_items
        if path is None:
            out.pop("path", None)
        else:
            out["path"] = path
    if op == "fill" and isinstance(out.get("fields"), dict):
        out["fields"] = [{"name": str(name), "value": value} for name, value in out["fields"].items()]
    return out


def _validate_typed_fields(out: dict[str, Any], allow_focused_type: bool = False) -> None:
    op = out["op"]
    required = ACTION_SCHEMA[op]
    optional = ACTION_OPTIONAL_SCHEMA.get(op, {})
    allowed = set(required) | set(optional) | set(HOST_SAFETY_KEYS) | {"op"}
    unexpected = sorted(key for key in out if key not in allowed)
    if unexpected:
        key = unexpected[0]
        raise _invalid(f"unexpected key action.{key} for operation {op!r}", op)
    for key, types in required.items():
        if key not in out:
            if allow_focused_type and op == "type" and key == "ref":
                continue
            raise _invalid(f"missing required field action.{key} ({_type_name(types)})", op)
    for key, types in {**required, **optional, **HOST_SAFETY_KEYS}.items():
        if key not in out:
            continue
        value = out[key]
        if types == (bool,):
            valid = isinstance(value, bool)
        elif int in types or float in types:
            valid = isinstance(value, types) and not isinstance(value, bool)
        else:
            valid = isinstance(value, types)
        if not valid:
            raise _invalid(f"field action.{key} must be {_type_name(types)}, got {type(value).__name__}", op)


def _validate_fill_fields(out: dict[str, Any]) -> None:
    fields = out.get("fields")
    if not isinstance(fields, list) or not fields:
        raise _invalid("field action.fields must be a non-empty list of named/ref field objects", "fill")
    for index, item in enumerate(fields):
        if not isinstance(item, dict):
            raise _invalid(f"field action.fields[{index}] must be an object", "fill")
        target_keys = [key for key in ("ref", "name", "label", "field") if item.get(key) not in (None, "")]
        if len(target_keys) != 1:
            raise _invalid(f"field action.fields[{index}] must name exactly one of ref, name, label or field", "fill")
        value_keys = [key for key in ("text", "value") if key in item]
        if len(value_keys) != 1:
            raise _invalid(f"field action.fields[{index}] must contain exactly one of text or value", "fill")
        unexpected = sorted(set(item) - {"ref", "name", "label", "field", "text", "value", "replace", "submit"})
        if unexpected:
            raise _invalid(f"unexpected key action.fields[{index}].{unexpected[0]}", "fill")


def _validate_semantics(out: dict[str, Any], allow_focused_type: bool = False) -> None:
    op = out["op"]
    if op in REF_ACTION_KEYS and not str(out.get("ref") or "").strip():
        if not (allow_focused_type and op == "type" and "ref" not in out):
            raise _invalid(f"field action.ref must be a non-empty reference for {op}", op)
    if op in {"focus", "key"} and "ref" in out and not str(out.get("ref") or "").strip():
        raise _invalid("field action.ref must be a non-empty reference", op)
    if op == "key" and "amount" in out and (not isinstance(out.get("amount"), int) or isinstance(out.get("amount"), bool) or not 1 <= out["amount"] <= 100):
        raise _invalid("field action.amount must be an integer between 1 and 100", op)
    if op == "adjust":
        has_amount, has_value = "amount" in out, "value" in out
        if has_amount == has_value:
            raise _invalid("adjust requires exactly one of action.amount (a step delta) or action.value (an absolute slider value)", op)
        if has_amount and out["amount"] == 0:
            raise _invalid("field action.amount must be a non-zero integer", op)
        if has_value and not math.isfinite(float(out["value"])):
            raise _invalid("field action.value must be a finite number", op)
    if op == "select_option":
        values = out.get("values")
        if not values or not all(isinstance(item, str) and item for item in values):
            raise _invalid("field action.values must be a non-empty list of option strings", op)
    if op == "fill":
        _validate_fill_fields(out)
    if op == "menu":
        path = out.get("path")
        if not isinstance(path, list) or not path or not all(isinstance(part, str) and part.strip() for part in path):
            raise _invalid("field action.path must be a non-empty list of menu labels", op)
        out["path"] = [part.strip() for part in path]
    if op == "key":
        chord = out.get("chord")
        if not isinstance(chord, str) or not chord or (not chord.strip() and chord != " "):
            raise _invalid("field action.chord must be a non-empty key chord such as ENTER", op)
    if op == "scroll":
        direction = str(out.get("direction", "down")).casefold()
        if direction not in {"up", "down", "left", "right"}:
            raise _invalid("field action.direction must be up, down, left or right", op)
        pages = out.get("pages", 1)
        if isinstance(pages, bool) or not isinstance(pages, (int, float)) or float(pages) <= 0:
            raise _invalid("field action.pages must be a positive number", op)
        out["direction"] = direction
    if op == "drag":
        has_ref_target = bool(str(out.get("to_ref") or "").strip())
        has_coordinate_target = "x" in out or "y" in out
        has_full_coordinate = all(key in out for key in ("x", "y", "to_x", "to_y"))
        if not str(out.get("ref") or "").strip():
            if not has_full_coordinate:
                raise _invalid("drag requires a source reference, or full x/y/to_x/to_y coordinates", op)
        elif has_ref_target == has_coordinate_target:
            raise _invalid("drag requires exactly one target: action.to_ref or action.x/action.y", op)
        if has_ref_target and str(out.get("to_ref")).strip() == str(out.get("ref")).strip():
            raise _invalid("drag target must differ from the source reference", op)
        for key in ("x", "y", "to_x", "to_y"):
            if key in out and (isinstance(out.get(key), bool) or not isinstance(out.get(key), (int, float))):
                raise _invalid(f"field action.{key} must be a number", op)
    if op == "click_at":
        for key in ("x", "y"):
            if isinstance(out.get(key), bool) or not isinstance(out.get(key), (int, float)):
                raise _invalid(f"field action.{key} must be a number", op)



def action_alternatives(op: str, state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    state = state or {}
    if op == "select" and (state.get("is_select") or state.get("tag") == "select"):
        return [{"op": "select_option", "ref": "<same ref>", "values": ["<visible option label>"]}]
    if op == "select":
        return [{"op": "click", "ref": "<same ref>", "when": "the control is a button/link rather than an option"}]
    if op == "type" and not state.get("is_text"):
        return [{"op": "click", "ref": "<same ref>", "then": "type into the focused editable control"}]
    return [{"op": "snapshot", "why": "inspect fresh target identity and non-default operation hints before choosing a different control"}]

def normalise_action(action: dict[str, Any], *, allow_focused_type: bool = False) -> dict[str, Any]:
    """Return the canonical typed action or reject it before any dispatch can occur.

    Validation is fail-closed: unknown operations, missing required fields and unexpected keys all produce a
    stable `invalid_argument` error naming the JSON field path and showing the correct shape. Compatibility
    aliases cover the shapes frontier agents naturally emit: single fill/input→type, select value/option→
    select_option values, press/key aliases→chord, key+ref (focus then press), and ref-only click_at→click.
    """
    if not isinstance(action, dict):
        raise ServerError("invalid_argument", "action must be a tagged object")
    # Explicit JSON nulls mean "absent" to every model that emits them; treating them as present-but-
    # mistyped values (path: null, x: null) manufactures schema errors out of pure serialization noise.
    cleaned = {key: value for key, value in action.items() if value is not None}
    out = _normalise_aliases(_compatibility_normalise(cleaned))
    # Numeric fields arrive as digit strings often enough that rejection is pure waste: the value is
    # unambiguous either way, so coerce before validation instead of costing a full retry roundtrip.
    for key in ("x", "y", "pages", "width", "height", "ms", "timeout_ms"):
        value = out.get(key)
        if isinstance(value, str):
            try:
                out[key] = int(value) if value.strip().lstrip("+-").isdigit() else float(value)
            except (TypeError, ValueError):
                pass
    # Boolean flags arrive as "true"/"false" strings for the same reason.
    for key in ("checked", "expanded", "replace", "submit", "selected"):
        value = out.get(key)
        if isinstance(value, str) and value.strip().casefold() in {"true", "false"}:
            out[key] = value.strip().casefold() == "true"
    # List fields arrive as one bare string when the agent means a single entry.
    for key in ("names", "values"):
        value = out.get(key)
        if isinstance(value, str) and value:
            out[key] = [value]
    # Agents routinely annotate actions with keys from other operations or free-text detail/targeting
    # noise. Refusing the whole action over a semantically inert key costs a full retry roundtrip, so
    # unknown keys drop out before validation and the step receipt discloses what was ignored. Missing
    # required fields still fail closed: a misspelled required key surfaces as the same error either way.
    dropped_keys: list[str] = []
    op_name = out.get("op")
    if isinstance(op_name, str) and op_name in ACTION_SCHEMA:
        allowed = set(ACTION_SCHEMA[op_name]) | set(ACTION_OPTIONAL_SCHEMA.get(op_name, {})) | set(HOST_SAFETY_KEYS) | {"op"}
        dropped_keys = sorted(key for key in out if key not in allowed)
        for key in dropped_keys:
            out.pop(key, None)
    # A single printable character that key chords cannot express (shift-punctuation like ':' or '+',
    # anything outside the literal key vocabulary) is a guaranteed invalid_argument as a chord — yet it
    # unambiguously means "type this character". Rewrite it to focused typing instead of failing closed:
    # any delivery is strictly better than the certain error. Alphanumerics and supported punctuation keep
    # the key path so typeahead and accelerator semantics are preserved.
    if allow_focused_type and out.get("op") == "key" and "ref" not in out:
        chord = out.get("chord")
        if isinstance(chord, str) and len(chord) == 1 and chord.isprintable() and not chord.isalnum() and chord not in ",./;'[]-`=\\ ":
            out = {key: value for key, value in out.items() if key != "chord"}
            out["op"] = "type"
            out["text"] = chord
    _validate_typed_fields(out, allow_focused_type=allow_focused_type)
    _validate_semantics(out, allow_focused_type=allow_focused_type)
    if dropped_keys:
        out["dropped_keys"] = dropped_keys
    return out
