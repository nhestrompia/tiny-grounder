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


def file_panel_next_call(page: Page, goal: str) -> dict[str, Any] | None:
    """Copyable Go-to-path batch for a native file panel, or None when it is not useful."""
    path = goal_file_path(goal)
    if not path or not is_native_file_panel(page) or file_panel_target_reached(page, path):
        return None
    return {
        "actions": [
            {"op": "key", "chord": "CMD+SHIFT+G"},
            {"op": "type", "text": path, "replace": True, "submit": True},
        ],
        "reason": "macOS file panel; the ref-less type targets the focused Go to field",
        "then": "click the panel's Open/Save button if it remains",
    }
