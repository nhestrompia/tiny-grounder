"""Terminal-result normalization and conservative JSON-Schema validation."""

from __future__ import annotations

import json
import math
import re
from typing import Any

from grounder_tool.server.errors import ServerError

DONE_KINDS = {"answered", "completed", "blocked", "not_found"}


def schema_type(schema: dict[str, Any]) -> str | None:
    raw = schema.get("type")
    if isinstance(raw, list):
        non_null = [str(item) for item in raw if item != "null"]
        return non_null[0] if len(non_null) == 1 else None
    return str(raw) if raw else None


def _omission_means_null(key: str, schema: Any) -> bool:
    """Whether leaving out a required field plainly means null, so the answer need not be rejected over it."""
    if not isinstance(schema, dict):
        return False
    kind = schema.get("type")
    if kind == "null" or (isinstance(kind, list) and "null" in kind):
        return True
    branches = [item for name in ("anyOf", "oneOf") for item in schema.get(name) or [] if isinstance(item, dict)]
    if any(item.get("type") == "null" for item in branches):
        return True
    unconstrained = not (set(schema) - {"title", "description", "default"})
    return unconstrained and bool(re.search(r"error|warning|note|comment|reason|message", key, re.I))


def validate_schema_value(value: Any, schema: dict[str, Any], path: str = "$") -> tuple[Any, list[dict[str, Any]], bool]:
    """Validate one JSON value against a conservative JSON-Schema subset.

    Corrections are in-place semantic coercions only: numeric strings to numbers, boolean strings to booleans,
    integral floats to integers and whitespace trimming. Missing required data or enum mismatches are never invented.
    """
    errors: list[dict[str, Any]] = []
    corrected = value
    changed = False

    def error(message: str, expected: Any = None) -> None:
        item = {"path": path, "message": message}
        if expected is not None:
            item["expected"] = expected
        item["actual"] = corrected
        errors.append(item)

    if "const" in schema and corrected != schema["const"]:
        error(f"must equal {schema['const']!r}", schema["const"])
    if "enum" in schema and corrected not in schema["enum"]:
        error(f"must be one of {schema['enum']!r}", schema["enum"])

    if corrected is None and isinstance(schema.get("type"), list) and "null" in schema["type"]:
        return corrected, errors, changed

    kind = schema_type(schema)
    if kind in {"integer", "number"} and isinstance(corrected, str):
        text = corrected.strip()
        try:
            number = float(text)
            if not math.isfinite(number):
                error("must be a finite number", kind)
            elif kind == "integer" and number.is_integer():
                corrected, changed = int(number), True
            elif kind == "number":
                corrected, changed = (int(number) if number.is_integer() else number), True
            elif kind == "integer":
                error("must be an integer", "integer")
        except ValueError:
            error("must be numeric", kind)
    elif kind == "boolean" and isinstance(corrected, str) and corrected.strip().casefold() in {"true", "false"}:
        corrected, changed = corrected.strip().casefold() == "true", True
    elif kind == "string":
        if isinstance(corrected, str) and corrected != corrected.strip():
            corrected, changed = corrected.strip(), True
        elif isinstance(corrected, (int, float)) and not isinstance(corrected, bool) and math.isfinite(corrected):
            corrected, changed = str(int(corrected) if isinstance(corrected, float) and corrected.is_integer() else corrected), True

    type_ok = True
    if kind == "object":
        type_ok = isinstance(corrected, dict)
    elif kind == "array":
        type_ok = isinstance(corrected, list)
    elif kind == "string":
        type_ok = isinstance(corrected, str)
    elif kind == "integer":
        if isinstance(corrected, float) and corrected.is_integer():
            corrected, changed = int(corrected), True
        type_ok = isinstance(corrected, int) and not isinstance(corrected, bool)
    elif kind == "number":
        type_ok = isinstance(corrected, (int, float)) and not isinstance(corrected, bool) and math.isfinite(corrected)
    elif kind == "boolean":
        type_ok = isinstance(corrected, bool)
    elif kind == "null":
        type_ok = corrected is None
    if kind and not type_ok:
        error(f"must be of type {kind}", kind)
        return corrected, errors, changed

    if isinstance(corrected, str):
        if "minLength" in schema and len(corrected) < int(schema["minLength"]):
            error(f"must have at least {schema['minLength']} characters")
        if "maxLength" in schema and len(corrected) > int(schema["maxLength"]):
            corrected, changed = corrected[: int(schema["maxLength"])], True
        if "pattern" in schema and not re.search(str(schema["pattern"]), corrected):
            error(f"must match pattern {schema['pattern']!r}")
    if isinstance(corrected, (int, float)) and not isinstance(corrected, bool):
        if "minimum" in schema and corrected < schema["minimum"]:
            error(f"must be >= {schema['minimum']}")
        if "maximum" in schema and corrected > schema["maximum"]:
            error(f"must be <= {schema['maximum']}")
    if isinstance(corrected, list):
        if "minItems" in schema and len(corrected) < int(schema["minItems"]):
            error(f"must have at least {schema['minItems']} items")
        if "maxItems" in schema and len(corrected) > int(schema["maxItems"]):
            corrected, changed = corrected[: int(schema["maxItems"])], True
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            fixed = []
            for index, item in enumerate(corrected):
                fixed_item, item_errors, item_changed = validate_schema_value(item, item_schema, f"{path}[{index}]")
                fixed.append(fixed_item)
                errors.extend(item_errors)
                changed = changed or item_changed
            corrected = fixed
    if isinstance(corrected, dict):
        properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        required = schema.get("required", []) if isinstance(schema.get("required"), list) else []
        missing = [key for key in required if key not in corrected]
        for key in missing:
            if len(missing) < len(required) and _omission_means_null(key, properties.get(key)):
                corrected, changed = {**corrected, key: None}, True
            else:
                errors.append({
                    "path": f"{path}.{key}",
                    "message": "required field is missing",
                    "expected": properties.get(key, {}).get("type", "value"),
                    "actual": None,
                })
        fixed = dict(corrected)
        for key, child_schema in properties.items():
            if key in fixed and isinstance(child_schema, dict):
                child, child_errors, child_changed = validate_schema_value(fixed[key], child_schema, f"{path}.{key}")
                fixed[key] = child
                errors.extend(child_errors)
                changed = changed or child_changed
        if schema.get("additionalProperties") is False:
            for key in sorted(set(fixed) - set(properties)):
                errors.append({"path": f"{path}.{key}", "message": "additional field is not allowed", "expected": None, "actual": fixed[key]})
        corrected = fixed
    return corrected, errors, changed


def _schema_note(field: str, given: Any, interpreted: Any, reason: str) -> dict[str, Any]:
    return {"field": field, "given": given, "interpreted_as": interpreted, "reason": reason}


def _parse_json_text(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text.startswith(("{", "[")):
        return value
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return value


def _enum_values(schema: dict[str, Any]) -> list[Any]:
    values = schema.get("enum")
    return list(values) if isinstance(values, list) else ([] if "const" not in schema else [schema["const"]])


def _status_consistent(value: Any, schema: dict[str, Any]) -> bool:
    if not isinstance(value, str):
        return value in (None, "")
    allowed = _enum_values(schema)
    return not allowed or value.upper() in {str(item).upper() for item in allowed}


def _data_shape_consistent(value: Any, schema: dict[str, Any]) -> bool:
    kind = schema_type(schema) if isinstance(schema, dict) else None
    if kind == "null":
        return True  # non-null data can be dropped; it never changes the meaning required by the schema
    if kind == "array":
        return isinstance(value, (list, str)) or value is None
    if kind == "object":
        return isinstance(value, (dict, str)) or value is None
    return True


def _coerce_task_type(out: dict[str, Any], properties: dict[str, Any], data: Any, notes: list[dict[str, Any]]) -> None:
    task_schema = properties.get("task_type") if isinstance(properties.get("task_type"), dict) else {}
    expected = _enum_values(task_schema)
    given = out.get("task_type")
    if len(expected) != 1 or not isinstance(given, str) or given == expected[0]:
        return
    status_schema = properties.get("status") if isinstance(properties.get("status"), dict) else {}
    data_schema = properties.get("retrieved_data") if isinstance(properties.get("retrieved_data"), dict) else {}
    if not _status_consistent(out.get("status"), status_schema) or not _data_shape_consistent(data, data_schema):
        return
    out["task_type"] = expected[0]
    notes.append(_schema_note("task_type", given, expected[0], "single host task_type enum is authoritative; status and retrieved_data were otherwise consistent"))


def _coerce_retrieved_data(data: Any, expected: str | None, task_type: str, notes: list[dict[str, Any]]) -> Any:
    if expected == "null":
        if data is not None:
            notes.append(_schema_note("retrieved_data", data, None, "this task schema requires no retrieved data; non-null data was dropped"))
            return None
        return data
    if task_type == "NAVIGATE" and data == []:
        notes.append(_schema_note("retrieved_data", data, None, "navigation tasks carry no retrieved data"))
        return None
    if task_type == "RETRIEVE" and data is None:
        notes.append(_schema_note("retrieved_data", data, [], "null means no retrieved rows for a retrieve task"))
        return []
    if expected == "array" and data == [None]:
        notes.append(_schema_note("retrieved_data", data, [], "a list containing only null means no retrieved items"))
        return []
    if expected == "array" and isinstance(data, str):
        notes.append(_schema_note("retrieved_data", data, [data], "a plain string is interpreted as one retrieved item"))
        return [data]
    return data


def lenient_answer_value(value: Any, schema: dict[str, Any]) -> tuple[Any, list[dict[str, Any]]]:
    """Interpret common WebArena terminal-answer spellings without inventing missing facts."""
    notes: list[dict[str, Any]] = []
    original = value
    parsed = _parse_json_text(value)
    if parsed != value:
        value = parsed
        notes.append(_schema_note("answer", original, value, "stringified JSON answer object"))
    if not isinstance(value, dict) or not isinstance(schema, dict):
        return value, notes
    properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    if "retrieved_data" not in properties:
        return value, notes
    out = dict(value)
    for key in ("task_type", "status"):
        if isinstance(out.get(key), str) and out[key] != out[key].upper():
            given = out[key]
            out[key] = given.upper()
            notes.append(_schema_note(key, given, out[key], "case-insensitive enum spelling"))
    data_schema = properties.get("retrieved_data") if isinstance(properties.get("retrieved_data"), dict) else {}
    expected = schema_type(data_schema)
    data = out.get("retrieved_data")
    parsed_data = _parse_json_text(data)
    if parsed_data != data:
        notes.append(_schema_note("retrieved_data", data, parsed_data, "stringified JSON retrieved_data"))
        data = parsed_data
    _coerce_task_type(out, properties, data, notes)
    task_type = str(out.get("task_type") or "").upper()
    data = _coerce_retrieved_data(data, expected, task_type, notes)
    out["retrieved_data"] = data
    return out, notes


def validate_answer_schema(value: Any, schema: dict[str, Any]) -> tuple[Any, list[dict[str, Any]], bool]:
    if not isinstance(schema, dict):
        raise ServerError("invalid_result", "answer schema must be a JSON object")
    return validate_schema_value(value, schema)


def interpret_common_done_shape(result: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Map ubiquitous agent answer envelopes to the tagged terminal contract.

    The interpretation never discards the agent's answer object: a WebArena-style
    task_type/status/retrieved_data object becomes the complete ``answered`` value.
    """
    if not isinstance(result, dict):
        return None, None
    # MCP compatibility wrappers turn legacy done(answer=X) into {'answered': X}; when X itself is
    # the WebArena host envelope, interpret that inner envelope rather than nesting it as the answer.
    if set(result) == {"answered"} and isinstance(result.get("answered"), dict):
        inner, inner_note = interpret_common_done_shape(result["answered"])
        if inner is not None and inner_note is not None:
            note = dict(inner_note)
            note["reason"] = f"{inner_note['reason']} inside legacy answered wrapper"
            return inner, note
    benchmark_keys = {"task_type", "status", "retrieved_data", "error_details"}
    if "task_type" in result or ({"status", "retrieved_data"} <= set(result)):
        return {"type": "answered", "value": dict(result)}, {
            "field": "result",
            "given": "untagged task_type/status/retrieved_data object",
            "interpreted_as": "answered(value=<that object>)",
            "reason": "the object is already the typed answer; no terminal tag is needed",
        }
    simple_keys = set(result) - benchmark_keys - {"answer", "value", "schema", "reason"}
    if "answer" in result and not simple_keys:
        return {"type": "answered", "value": result["answer"]}, {
            "field": "result.answer", "given": "answer", "interpreted_as": "answered(value=answer)", "reason": "common answer envelope",
        }
    if "value" in result and not simple_keys:
        return {"type": "answered", "value": result["value"]}, {
            "field": "result.value", "given": "value", "interpreted_as": "answered(value=value)", "reason": "common answer envelope",
        }
    return None, None


def _example_for_schema(schema: dict[str, Any], actual: Any = None) -> Any:
    if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    kind = schema_type(schema)
    if kind == "null":
        return None
    if kind == "string":
        if isinstance(actual, (int, float)) and not isinstance(actual, bool):
            return str(actual)
        return "<string>"
    if kind == "integer":
        return 0
    if kind == "number":
        return 0
    if kind == "boolean":
        return False
    if kind == "array":
        return []
    if kind == "object":
        return {}
    return None


def _path_parts(path: str) -> list[Any]:
    parts: list[Any] = []
    for piece in str(path).lstrip("$.").replace("]", "").split("["):
        for part in piece.split("."):
            if not part:
                continue
            parts.append(int(part) if part.isdigit() else part)
    return parts


def _assign_path(value: Any, parts: list[Any], replacement: Any) -> None:
    if not parts:
        return
    cursor = value
    for part in parts[:-1]:
        if isinstance(part, int):
            if not isinstance(cursor, list) or part >= len(cursor):
                return
            cursor = cursor[part]
        else:
            if not isinstance(cursor, dict):
                return
            cursor = cursor.setdefault(part, {})
    last = parts[-1]
    if isinstance(last, int):
        if isinstance(cursor, list) and last < len(cursor):
            cursor[last] = replacement
    elif isinstance(cursor, dict):
        cursor[last] = replacement


def corrected_answer_example(value: Any, schema: dict[str, Any], errors: list[dict[str, Any]]) -> Any:
    """Build a copyable corrected answer from the agent's own value, replacing only erroneous paths."""
    import copy

    example = copy.deepcopy(value)
    if not isinstance(example, (dict, list)):
        example = {}
    for error in errors[:12]:
        path = str(error.get("path") or "$")
        parts = _path_parts(path)
        if not parts:
            continue
        expected = error.get("expected")
        replacement = expected if expected in (None, True, False) or isinstance(expected, (str, int, float)) else None
        if str(error.get("message", "")).startswith("must be one of") and isinstance(expected, list):
            replacement = expected[0] if expected else None
        elif expected == "null" or error.get("expected") is None and "additional field" not in str(error.get("message")):
            replacement = None
        elif isinstance(expected, str) and expected in {"string", "integer", "number", "boolean", "array", "object"}:
            replacement = _example_for_schema({"type": expected}, error.get("actual"))
        _assign_path(example, parts, replacement)
    return example


def normalise_done(result: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(result, dict):
        raise ServerError("invalid_result", "done result must be a tagged object")
    interpreted, _note = interpret_common_done_shape(result)
    if interpreted is not None:
        return interpreted
    if "type" in result:
        kind = result.get("type")
        payload = dict(result)
        payload.pop("type", None)
    else:
        present = [key for key in DONE_KINDS if key in result]
        if len(present) != 1:
            raise ServerError("invalid_result", f"done must tag exactly one of {sorted(DONE_KINDS)}")
        kind = present[0]
        payload = {k: v for k, v in result.items() if k != kind}
        if kind == "answered":
            payload["value"] = result[kind]
        elif kind in {"blocked", "not_found"}:
            payload["reason"] = result[kind]
    if kind not in DONE_KINDS:
        raise ServerError("invalid_result", f"unknown done kind {kind!r}")
    if kind == "answered":
        if "value" not in payload:
            raise ServerError("invalid_result", "answered requires a JSON value")
        try:
            json.dumps(payload["value"])
        except (TypeError, ValueError) as exc:
            raise ServerError("invalid_result", "answered value must be JSON-serializable") from exc
        return {"type": "answered", "value": payload["value"]}
    if kind == "completed":
        return {"type": "completed"}
    reason = str(payload.get("reason", "")).strip()
    if not reason:
        raise ServerError("invalid_result", f"{kind} requires a non-empty reason")
    return {"type": kind, "reason": reason}
