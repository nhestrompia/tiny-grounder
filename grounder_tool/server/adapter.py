"""Adapter seams for the revisioned MCP core.

The core is deliberately transport-neutral. A `SurfaceAdapter` exposes a live surface as
`grounder.records.Page` snapshots and optional input; `DesktopAdapter` adds the small native-desktop
surface contract shared by macOS AX and Windows UI Automation implementations.
"""

from __future__ import annotations

import os
import tempfile
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Protocol

from grounder.records import Page

SCREENSHOT_RETENTION_LIMIT = 16


class AdapterError(Exception):
    """A live adapter operation failed. `code` is stable enough for the core to return to clients."""

    def __init__(self, code: str, detail: str, pre_dispatch: bool = False, recovery: dict[str, Any] | None = None) -> None:
        self.code = code
        self.detail = detail
        # Optional structured facts for the caller's recovery (for example the items of a menu whose
        # requested entry was missing), merged into the error envelope so no re-read is needed.
        self.recovery = dict(recovery) if isinstance(recovery, dict) else None
        # True only when the adapter proves the failure happened before any mutation: the action
        # deterministically never dispatched. Everything else keeps "dispatched unknown" semantics.
        self.pre_dispatch = pre_dispatch
        super().__init__(f"{code}: {detail}")


class SurfaceAdapter(Protocol):
    name: str
    capabilities: dict[str, bool]
    capability_notes: dict[str, str]

    def list_surfaces(self) -> list[dict[str, Any]]: ...
    def supported_operations(self) -> list[str]: ...
    def open(self, target: str, disposition: str = "current") -> str: ...
    def extract(self, surface: str) -> Page: ...
    def body_text(self, surface: str) -> str: ...
    def screenshot(self, surface: str) -> tuple[bytes, dict[str, Any]]: ...
    def resolve(self, surface: str, node_id: str) -> dict[str, Any] | None: ...
    def dispatch(self, surface: str, action: dict[str, Any], node_id: str | None = None) -> dict[str, Any]: ...
    def close(self) -> None: ...


class DesktopAdapter(ABC):
    """OS-neutral native desktop adapter contract.

    Implementations own a registry of application windows, turn one window snapshot into a records.Page,
    perform best-effort native input, open applications/documents/menu paths where the OS supports it, and
    expose screen-space crop bounds for visual fallback. Unsupported operations stay absent from
    `capabilities`; the core never needs OS-specific conditionals.
    """

    name = "desktop"
    capabilities: ClassVar[dict[str, bool]] = {}
    capability_notes: ClassVar[dict[str, str]] = {}

    @abstractmethod
    def surfaces(self) -> list[dict[str, Any]]:
        """Return the live native window registry."""

    @abstractmethod
    def snapshot(self, surface: str) -> Page:
        """Extract one native window as a platform-neutral Page."""

    @abstractmethod
    def act(self, surface: str, action: dict[str, Any], node_id: str | None = None) -> dict[str, Any]:
        """Dispatch one already-validated native action."""

    @abstractmethod
    def open_target(self, kind: str, target: str, disposition: str = "current") -> str:
        """Open an app, document, window or menu path and return its surface id."""

    @abstractmethod
    def crop_bounds(self, surface: str, node_id: str) -> list[float] | None:
        """Return screen-space `[x, y, w, h]` for one node, or None when unavailable."""

    # SurfaceAdapter bridge used by core.py.
    def list_surfaces(self) -> list[dict[str, Any]]:
        return self.surfaces()

    def supported_operations(self) -> list[str]:
        return sorted(k for k, enabled in self.capabilities.items() if enabled)

    def open(self, target: str, disposition: str = "current") -> str:
        kind = "app"
        value = target
        if ":" in target:
            prefix, rest = target.split(":", 1)
            if prefix in {"app", "document", "window", "menu"} and rest:
                kind, value = prefix, rest
        return self.open_target(kind, value, disposition)

    def extract(self, surface: str) -> Page:
        return self.snapshot(surface)

    def body_text(self, surface: str) -> str:
        page = self.snapshot(surface)
        parts = [element.text for element in page.elements if element.text]
        for collection in page.collections:
            for row in collection.rows:
                parts.extend(cell.text for cell in row.cells if cell.text)
        return "\n".join(parts)

    def resolve(self, surface: str, node_id: str) -> dict[str, Any] | None:
        return self.resolve_page(self.snapshot(surface), node_id)

    @staticmethod
    def resolve_page(page: Page, node_id: str) -> dict[str, Any] | None:
        element = next((e for e in page.elements if e.node_id == node_id), None)
        if element is None:
            return None
        return {
            "exists": True,
            "text": element.text,
            "enabled": element.enabled,
            "checked": element.checked,
            "selected": element.selected,
            "expanded": element.expanded,
            "value": element.value,
            "selected_option": element.selected_option,
            "box": element.abs_box,
            "modal_owner": True,
            "visible": element.in_viewport,
        }

    def dispatch(self, surface: str, action: dict[str, Any], node_id: str | None = None) -> dict[str, Any]:
        return self.act(surface, action, node_id)

    def screenshot(self, surface: str, node_id: str | None = None) -> tuple[bytes, dict[str, Any]]:
        raise AdapterError("unsupported", f"{self.name} does not implement screenshots")

    def ocr(self, surface: str, node_id: str | None = None) -> dict[str, Any]:
        raise AdapterError("unsupported", f"{self.name} does not implement OCR")

    def surface_image_digest(self, surface: str) -> str | None:
        """A cheap fingerprint of the surface's pixels, or None when it cannot be taken.

        The no-progress governor consults it before calling an action change-free: canvases and
        document views change pixels without changing the accessibility tree."""
        return None

    def store_screenshot(self, png: bytes) -> str:
        """Persist one verified capture in a private per-adapter directory, retaining at most 16 files."""
        store = self.__dict__.get("_screenshot_store")
        if store is None:
            store = {"dir": tempfile.TemporaryDirectory(prefix="grounder-shots-"), "files": []}
            self.__dict__["_screenshot_store"] = store
        files: list[str] = store["files"]
        while len(files) >= SCREENSHOT_RETENTION_LIMIT:
            oldest = files.pop(0)
            try:
                os.unlink(oldest)
            except OSError:
                pass
        handle = tempfile.NamedTemporaryFile(dir=store["dir"].name, suffix=".png", delete=False)
        try:
            handle.write(png)
        finally:
            handle.close()
        files.append(handle.name)
        return handle.name

    def close(self) -> None:
        store = self.__dict__.pop("_screenshot_store", None)
        if store is not None:
            store["dir"].cleanup()
