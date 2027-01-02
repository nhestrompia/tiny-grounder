"""Goal-aware helpers for native macOS file open/save panels."""

from __future__ import annotations

import re
from typing import Any

from grounder.records import Page

_FILE_FROM_FOLDER_RE = re.compile(
    r"\b(?P<filename>[^\s,;]+\.[A-Za-z0-9]{1,8})\s+from\s+"
    r"(?:the\s+)?(?:nested\s+)?(?:folder\s+)?(?P<folder>~/[^\s,;]+)",
    re.IGNORECASE,
)
_HOME_PATH_RE = re.compile(r"~/[^\s,;]+")
_FILE_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")
_PANEL_COMMIT_LABELS = {"open", "save", "choose", "export"}


def _clean_goal_path(path: str) -> str:
    return str(path or "").rstrip("/").rstrip(".")


def goal_file_path(goal: str) -> str:
    """Best-effort complete file path explicitly described by a desktop goal.

    The benchmark-style native panel goals usually name a basename and a tilde folder separately
    ("open x.wav from ~/folder"). This parser deliberately stays conservative: it only joins a
    basename-with-extension to an explicit tilde path, or returns an explicit tilde path that already
    ends in an extension. It never invents missing path components.
    """
    text = str(goal or "")
    match = _FILE_FROM_FOLDER_RE.search(text)
    if match:
        folder = _clean_goal_path(match.group("folder"))
        filename = match.group("filename")
        if folder.endswith("/" + filename) or folder == "~/" + filename:
            return folder
        return folder + "/" + filename
    for path_match in _HOME_PATH_RE.finditer(text):
        path = _clean_goal_path(path_match.group(0))
        if _FILE_EXT_RE.search(path):
            return path
    return ""


def _canonical(text: str) -> str:
    return " ".join(str(text or "").strip().casefold().split())


def is_native_file_panel(page: Page) -> bool:
    """Whether the desktop page has the shape of a standard macOS file open/save panel.

    The detector is structural rather than app-specific: a sidebar collection, at least one other
    list column, and Open/Save-style plus Cancel buttons. Finder windows lack the Cancel/commit pair,
    so they are not treated as transient file panels.
    """
    if not str(page.url or "").startswith("ax://"):
        return False
    button_labels = {_canonical(element.text) for element in page.elements if element.role == "button"}
    enabled_labels = {_canonical(element.text) for element in page.elements if element.role == "button" and element.enabled}
    if "cancel" not in enabled_labels or not button_labels.intersection(_PANEL_COMMIT_LABELS):
        return False
    list_count = sum(1 for collection in page.collections if collection.kind == "list")
    has_sidebar = any(_canonical(collection.label) in {"sidebar", "favorites"} for collection in page.collections)
    return has_sidebar and list_count >= 2


def file_panel_target_reached(page: Page, path: str) -> bool:
    """Whether the goal file is already selected or exposed as the panel's current target."""
    basename = path.rstrip("/").rsplit("/", 1)[-1]
    if not basename:
        return False
    for element in page.elements:
        if element.selected is True and _canonical(element.text) == _canonical(basename):
            return True
        if element.value and _canonical(str(element.value)).endswith("/" + _canonical(basename)):
            return True
    for collection in page.collections:
        for row in collection.rows:
            if row.selected is True and any(_canonical(cell.text) == _canonical(basename) for cell in row.cells):
                return True
    return False


_SAME_FOLDER_RE = re.compile(r"\bsame\b[^.|;]*\b(folder|directory|scratch|location)\b", re.IGNORECASE)
_SAVE_COMMIT_LABELS = {"save", "export"}


def save_panel_document_folder(page: Page, goal: str) -> str:
    """Derive a save/export panel's destination folder from the backing document's own folder.

    Only fires when the goal asks for the same folder as the original document without spelling
    out a path ("export ... into the same scratch folder"), the panel commits with Save/Export,
    and the window exposes a file:// document URL. Open panels never use this: their target file
    is spelled out by the goal instead.
    """
    text = str(goal or "")
    if goal_file_path(text) or not _SAME_FOLDER_RE.search(text):
        return ""
    if not is_native_file_panel(page):
        return ""
    button_labels = {_canonical(element.text) for element in page.elements if element.role == "button" and element.enabled}
    if not button_labels.intersection(_SAVE_COMMIT_LABELS):
        return ""
    document = str(page.document or "")
    if not document.startswith("file://"):
        return ""
    from urllib.parse import unquote, urlparse

    path = unquote(urlparse(document).path)
    if "/" not in path.rstrip("/"):
        return ""
    folder = path.rstrip("/").rsplit("/", 1)[0]
    return folder if folder.startswith("/") else ""


def save_panel_rename_state(page: Page) -> tuple[Any, Any] | None:
    """(commit button, name field) once a save/export panel's name field holds a user-changed name.

    Conservative on purpose: the panel may display only the stem for the untouched document name,
    so a bare stem mismatch is not enough. Fires when the stem itself changed or when the field
    carries an explicit extension different from the backing document's own extension.
    """
    if not is_native_file_panel(page):
        return None
    commit = next(
        (
            element
            for element in page.elements
            if element.role == "button" and element.enabled and _canonical(element.text) in _SAVE_COMMIT_LABELS
        ),
        None,
    )
    if commit is None:
        return None
    document = str(page.document or "")
    if not document.startswith("file://"):
        return None
    from urllib.parse import unquote, urlparse

    doc_name = unquote(urlparse(document).path).rstrip("/").rsplit("/", 1)[-1]
    if not doc_name:
        return None
    doc_stem, _, doc_ext = doc_name.partition(".")
    name_field = next(
        (element for element in page.elements if element.role in {"textbox", "searchbox"} and element.value),
        None,
    )
    if name_field is None:
        return None
    typed = str(name_field.value).strip()
    if not typed:
        return None
    typed_stem, _, typed_ext = typed.partition(".")
    stem_changed = _canonical(typed_stem) != _canonical(doc_stem)
    ext_changed = bool(typed_ext) and _canonical(typed_ext) != _canonical(doc_ext)
    if not stem_changed and not ext_changed:
        return None
    return commit, name_field


def file_panel_next_call(page: Page, goal: str) -> dict[str, Any] | None:
    """Copyable Go-to-path batch for a native file panel, or None when it is not useful."""
    path = goal_file_path(goal)
    derived = ""
    if not path:
        derived = save_panel_document_folder(page, goal)
        path = derived
    if not path or not is_native_file_panel(page):
        return None
    if not derived and file_panel_target_reached(page, path):
        return None
    reason = "macOS file panel; the ref-less type targets the focused Go to field"
    if derived:
        reason = "save/export panel; the goal's same-folder destination is the open document's own folder, reached with Go to"
    return {
        "actions": [
            {"op": "key", "chord": "CMD+SHIFT+G"},
            {"op": "type", "text": path, "replace": True, "submit": True},
        ],
        "reason": reason,
        "then": "set the file name if the task renames it, then click the panel's Open/Save button if it remains",
    }


# ---- Windows common file dialogs -----------------------------------------------------------

_WIN_ABS_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\";<>|]+")
_WIN_QUOTED_PATH_RE = re.compile(r"[`'\"](?P<path>[A-Za-z]:\\[^`'\"<>|]+)[`'\"]")
_WIN_SAVE_COMMIT = {"save", "open"}
_CANCEL_LABELS = {"cancel"}


_WIN_SAVE_NAME_RE = re.compile(r"\b(?:as|named?)\s+(?P<name>[^\s,;\\/]+\.[A-Za-z0-9]{1,8})\b", re.IGNORECASE)
_WIN_SUBFOLDER_RE = re.compile(r"\bfolder\s+(?P<folder>[A-Za-z0-9_.\-]+(?:\\[A-Za-z0-9_.\-]+)+)", re.IGNORECASE)
_FILE_TYPE_EXTENSION_RE = re.compile(r"\.([A-Za-z0-9]{1,8})\b")


def windows_goal_file_path(goal: str) -> str:
    """Best-effort path a Windows file dialog accepts, extracted conservatively from a goal.

    Absolute paths win verbatim. Failing that, bench-style goals name a basename and a nested
    subfolder separately ("save a copy as waybill.txt inside the nested folder outgoing\\final"):
    the joined relative subpath is exactly what comdlg32 resolves against the shown folder, which
    for Save As is the document's own — the correct destination by construction. Never invents
    missing components.
    """
    text = str(goal or "")
    quoted = _WIN_QUOTED_PATH_RE.search(text)
    if quoted:
        return quoted.group("path").rstrip(".")
    match = _WIN_ABS_PATH_RE.search(text)
    if match:
        return match.group(0).rstrip(".")
    name_match = _WIN_SAVE_NAME_RE.search(text)
    if not name_match:
        return ""
    name = name_match.group("name")
    folder_match = _WIN_SUBFOLDER_RE.search(text)
    if folder_match:
        return folder_match.group("folder").rstrip("\\") + "\\" + name
    return name


def windows_file_dialog_field(page: Page) -> tuple[Any, Any] | None:
    """(name field, commit button) of a standard Windows common file dialog, or None.

    Structural, not app-specific: a File name field plus enabled Save/Open and Cancel buttons.
    A combo and its contained edit may alias the same field; prefer that edit only when both
    ancestor context and bounds establish the relationship. Independent candidates are ambiguous.
    Labels tolerate the trailing colon and access keys used by UIA.
    """
    if not str(page.url or "").startswith("uia://"):
        return None

    def filename_label(text: str) -> bool:
        label = _canonical(text.replace("&", "")).rstrip(": ")
        return label in {"file name", "filename"}

    def editable(element: Any) -> bool:
        return (
            element.role in {"textbox", "combobox"}
            and element.enabled
            and not element.readonly
            and _canonical(element.tag) not in {"search", "searchbox"}
        )

    def nested_edit(edit: Any, combo: Any) -> bool:
        # Context contains the nearest ancestor names. Geometry alone could also match an
        # unrelated overlay; a shared name alone could belong to an independent field.
        if not any(_canonical(part) == _canonical(combo.text) for part in edit.context.split(" · ")):
            return False
        x, y, width, height = combo.abs_box
        ex, ey, ew, eh = edit.abs_box
        return (
            width > 0 and height > 0 and ew > 0 and eh > 0
            and x <= ex and y <= ey
            and ex + ew <= x + width and ey + eh <= y + height
        )

    candidates = [
        element for element in page.elements
        if editable(element) and filename_label(element.text)
    ]
    # An edit may inherit its File name identity solely from its enclosing combo.
    combos = [element for element in candidates if element.role == "combobox"]
    candidates.extend(
        element for element in page.elements
        if editable(element) and element.role == "textbox"
        and not filename_label(element.text)
        and not re.search(r"\bsearch\b", _canonical(element.text))
        and any(nested_edit(element, combo) for combo in combos)
    )
    edits = [element for element in candidates if element.role == "textbox"]
    if len(edits) == 1 and all(nested_edit(edits[0], combo) for combo in combos):
        field = edits[0]
    elif len(candidates) == 1:
        field = candidates[0]
    else:
        return None
    buttons = {
        _canonical(element.text)
        for element in page.elements
        if element.role == "button" and element.enabled
    }
    if not buttons.intersection(_WIN_SAVE_COMMIT) or not buttons.intersection(_CANCEL_LABELS):
        return None
    commit = next(
        (
            element
            for element in page.elements
            if element.role == "button" and element.enabled and _canonical(element.text) in _WIN_SAVE_COMMIT
        ),
        None,
    )
    return (field, commit) if commit is not None else None


def windows_save_format_buttons(
    buttons: list[dict[str, Any]], requested_extension: str,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Rank a Save As format-confirmation button and return its copyable act call."""
    extension = str(requested_extension or "").casefold().lstrip(".")
    if not extension:
        return buttons, None
    requested = "odf" if extension in {"ods", "odt", "odp"} else extension
    matching = [
        button for button in buttons
        if requested in _canonical(button.get("label", ""))
        and _canonical(button.get("label", "")).startswith("use ")
    ]
    if not matching:
        matching = [
            button for button in buttons
            if _canonical(button.get("label", "")) == "keep current format"
        ]
    if not matching:
        return buttons, None
    chosen = matching[0]
    ranked = [chosen, *(button for button in buttons if button is not chosen)]
    ref = chosen.get("ref")
    next_call = None
    if isinstance(ref, str) and ref:
        next_call = {"tool": "act", "arguments": {"action": {"op": "click", "ref": ref}}}
    return ranked, next_call


def windows_file_dialog_next_call(state: Any, page: Page, goal: str) -> dict[str, Any] | None:
    """Copyable one-call path entry for a Windows common file dialog, or None when not applicable.

    Typing a full or relative path into the filename field and submitting is the comdlg32 contract:
    it navigates, creates missing subpaths relative to the shown folder, and never requires the
    folder-tree navigation agents otherwise pay one act per level for.
    """
    pair = windows_file_dialog_field(page)
    if pair is None:
        return None
    field, commit = pair
    from grounder_tool.server.refs import ref_for_element

    ref = ref_for_element(state, field)
    if not ref:
        return None
    path = windows_goal_file_path(goal)
    target_extension = _FILE_EXT_RE.search(path)
    target_extension = target_extension.group(0).casefold() if target_extension else ""
    type_field = next(
        (
            element for element in page.elements
            if element.role == "combobox" and _canonical(element.text).startswith(("save as type", "file type", "format"))
        ),
        None,
    )
    file_type: dict[str, Any] | None = None
    actions: list[dict[str, Any]] = []
    if path:
        if target_extension and type_field is not None:
            current_type = str(type_field.selected_option or type_field.value or "").strip()
            current_extensions = {"." + ext.casefold() for ext in _FILE_TYPE_EXTENSION_RE.findall(current_type)}
            if current_type and current_extensions and target_extension not in current_extensions:
                type_ref = ref_for_element(state, type_field)
                option_context = _canonical(type_field.text)
                matching_option = next(
                    (
                        option for option in page.elements
                        if option.role in {"option", "listitem"}
                        and target_extension in {"." + ext.casefold() for ext in _FILE_TYPE_EXTENSION_RE.findall(str(option.text or ""))}
                        and (not option.context or option_context in _canonical(option.context))
                    ),
                    None,
                )
                file_type = {
                    "ref": type_ref,
                    "selected": current_type[:100],
                    "requested_extension": target_extension,
                }
                if matching_option is not None and type_ref:
                    file_type["matching_option"] = str(matching_option.text or "")[:100]
                    actions.append({"op": "select_option", "ref": type_ref, "values": [str(matching_option.text or "")]})
                else:
                    return {
                        "tool": "find",
                        "arguments": {"text": target_extension[1:]},
                        "file_type": file_type,
                        "reason": f"Save As type {current_type!r} does not match {target_extension}; find the matching file type before saving",
                    }
        actions = [
            *actions,
            {"op": "replace_text", "ref": ref, "text": path, "replace": True},
            {"op": "key", "chord": "ENTER"},
        ]
        reason = "Windows file dialog: the filename field accepts full paths directly — no tree navigation"
    else:
        actions = [
            {"op": "replace_text", "ref": ref, "text": "<full path or subpath\\\\filename from the goal>", "replace": True},
            {"op": "key", "chord": "ENTER"},
        ]
        reason = "Windows file dialog: type the goal's path straight into the filename field — no tree navigation"
    result = {
        "tool": "act",
        "arguments": {"actions": actions},
        "reason": reason,
    }
    if file_type is not None:
        result["file_type"] = file_type
    return result
