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
