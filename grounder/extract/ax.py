"""macOS accessibility extractor: runs the `axdump` Swift binary and returns a validated records.Page.

    cd grounder/extract/macos && swift build -c release
    uv run python -m grounder.extract.ax --app Finder

For building a dataset by hand see docs/macos-collection.md (`tools/ax_collect.py`, which dumps `--frontmost`).

`box` is normalised by the window frame ([x/w, y/h, w/w, h/h]); `abs_box` is in screen points; `viewport`
and `doc_size` are the window size in points. The terminal needs the Accessibility permission.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from grounder.extract.web import format_table
from grounder.records import Collection, Page, validate_element

AXDUMP = Path(__file__).parent / "macos" / ".build" / "release" / "axdump"


class AxdumpError(RuntimeError):
    """axdump failed; the message is its own explanation (missing permission, unknown app, ...)."""

    def __init__(self, message: str, returncode: int | None = None, pre_dispatch: bool = False) -> None:
        super().__init__(message)
        self.returncode = returncode  # axdump's exit code: 2 = no Accessibility permission, 3 = no app or window
        # True only when axdump tagged the failure as raised before any mutation (resolution-phase
        # validation); mid-action failures never carry it.
        self.pre_dispatch = pre_dispatch


def page_from_dump(raw: dict[str, Any], page_id: str, site: str) -> Page:
    """Validate the JSON printed by axdump into a records.Page."""
    elements = [validate_element(e) for e in raw["elements"]]
    for element in elements:
        if not element.node_id:
            element.node_id = f"ax{element.id}"
    # Native outline rows often expose their human-readable label on the row action while the cell
    # projection stays empty. Preserve that real label in the cell so read_rows can verify row content.
    element_labels = {element.id: element.text for element in elements}
    for collection in raw.get("collections", []):
        for row in collection.get("rows", []):
            labels = [element_labels.get(action, "") for action in row.get("actions", [])]
            fallback = next((label for label in labels if label), "")
            if fallback:
                for cell in row.get("cells", []):
                    if not cell.get("text"):
                        cell["text"] = fallback
    page = Page(
        page_id=page_id, url=f"ax://{site}", site=site, title=raw.get("title", ""),
        viewport=[int(v) for v in raw["viewport"]], doc_size=[int(v) for v in raw["doc_size"]],
        elements=elements,
        collections=[Collection.from_dict(c) for c in raw.get("collections", [])],
        document=str(raw.get("document") or ""),
        document_edited=raw.get("document_edited") if isinstance(raw.get("document_edited"), bool) else None,
    )
    if raw.get("_grounder_partial_tree") is True:
        page._grounder_partial_tree = True
    return page


def run_axdump(target: list[str], binary: Path = AXDUMP, timeout: float = 30.0) -> dict[str, Any]:
    """Run axdump with `target` arguments (`--app X`, `--pid N` or `--frontmost`) and return its JSON.

    Besides the Page fields the JSON has `app` (the app's name) and `origin` (the window's top-left corner in screen points).
    """
    if not binary.exists():
        raise AxdumpError(f"{binary} not found: run `swift build -c release` in {binary.parents[2]}")
    try:
        proc = subprocess.run([str(binary), *target], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise AxdumpError(f"timeout: axdump did not finish within {timeout:g}s") from exc
    except OSError as exc:
        raise AxdumpError(f"transport_error: could not run {binary}: {exc}") from exc
    if proc.returncode != 0:
        stderr = proc.stderr.strip()
        pre_dispatch = False
        if stderr.startswith("pre_dispatch: true"):
            pre_dispatch = True
            stderr = stderr.split("\n", 1)[-1].strip()
        raise AxdumpError(stderr or f"axdump exited with {proc.returncode}", proc.returncode, pre_dispatch=pre_dispatch)
    return json.loads(proc.stdout)


def ax_action_arguments(
    app: str,
    action: dict[str, Any],
    node_id: str | None = None,
    expected: dict[str, Any] | None = None,
    window_title: str = "",
    pid: int | None = None,
    cache_walk: str = "",
    manual_accessibility: bool = True,
) -> list[str]:
    """Build the axdump action invocation for one already validated desktop action."""
    op = str(action.get("op", ""))
    cli_ops = {
        "click": "press",
        "context_menu": "show-menu",
        "adjust": "adjust",
        "type": "type",
        "select": "select",
        "select_option": "select-option",
        "set_checked": "set-checked",
        "expand": "expand",
        "menu": "menu",
        "focus": "focus",
        "scroll": "scroll",
        "key": "key",
        # Internal operations, never user-facing actions: window-info binds a capture target,
        # click-at is the gated coordinate input carrying its screenshot-time window identity.
        "window_info": "window-info",
        "click_at": "click-at",
        "drag": "drag",
    }
    if op not in cli_ops:
        raise ValueError(f"unsupported AX action {op!r}")
    args = (["--pid", str(pid)] if pid is not None else ["--app", app]) + ["--act", cli_ops[op]]
    if not manual_accessibility:
        args.append("--no-manual-accessibility")
    if window_title:
        args.extend(["--window-title", window_title])
    if node_id:
        args.extend(["--node", node_id])
    if cache_walk:
        args.extend(["--cache-walk", cache_walk])
    expected = expected or {}
    if expected.get("tag") is not None:
        args.extend(["--expected-tag", str(expected.get("tag") or "")])
    if expected.get("label") is not None:
        args.extend(["--expected-label", str(expected.get("label") or "")])
    bounds = expected.get("bounds")
    if isinstance(bounds, (list, tuple)) and len(bounds) == 4:
        args.extend(["--expected-bounds", ",".join(f"{float(v):.3f}" for v in bounds)])
    if op == "type":
        args.extend(["--text", str(action.get("text", ""))])
        if "replace" in action:
            args.extend(["--replace", "true" if action.get("replace") else "false"])
        args.extend(["--submit", "true" if action.get("submit") else "false"])
        if action.get("prefer_physical"):
            args.extend(["--prefer-physical", "true"])
    elif op == "adjust":
        if action.get("value") is not None:
            args.extend(["--set-value", repr(float(action["value"]))])
        else:
            args.extend(["--amount", str(int(action.get("amount", 0)))])
    elif op == "select" and action.get("additive"):
        args.extend(["--additive", "true"])
    elif op == "select_option":
        for value in action.get("values", []):
            args.extend(["--value", str(value)])
    elif op == "set_checked":
        args.extend(["--checked", "true" if action.get("checked") else "false"])
    elif op == "expand":
        args.extend(["--expanded", "true" if action.get("expanded") else "false"])
    elif op == "menu":
        path = action.get("path", "")
        if isinstance(path, (list, tuple)):
            path = ">".join(str(part) for part in path)
        args.extend(["--path", str(path)])
    elif op == "scroll":
        args.extend(["--direction", str(action.get("direction", "down")), "--pages", str(action.get("pages", 1))])
    elif op == "key":
        args.extend(["--text", str(action.get("chord", ""))])
        if "amount" in action:
            args.extend(["--amount", str(int(action.get("amount", 1)))])
    elif op in {"click_at", "drag"}:
        frame = action.get("_coordinate_frame") or {}
        args.extend(["--x", str(float(action.get("x", 0.0))), "--y", str(float(action.get("y", 0.0)))])
        if op == "drag":
            args.extend(["--to-x", str(float(action.get("to_x", 0.0))), "--to-y", str(float(action.get("to_y", 0.0)))])
        if frame.get("pid") is not None:
            args.extend(["--expected-pid", str(int(frame["pid"]))])
        if frame.get("window_id") is not None:
            args.extend(["--expected-window-id", str(int(frame["window_id"]))])
        bounds = frame.get("window_bounds")
        if isinstance(bounds, (list, tuple)) and len(bounds) == 4:
            args.extend(["--expected-window-bounds", ",".join(f"{float(v):.3f}" for v in bounds)])
    return args


def run_ax_action(
    app: str,
    action: dict[str, Any],
    node_id: str | None = None,
    expected: dict[str, Any] | None = None,
    binary: Path = AXDUMP,
    timeout: float = 10.0,
    window_title: str = "",
    pid: int | None = None,
    cache_walk: str = "",
    manual_accessibility: bool = True,
    *,
    runner: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Perform one AX action through the Swift binary and return its small JSON result."""
    target = ax_action_arguments(app, action, node_id, expected, window_title, pid, cache_walk, manual_accessibility)
    return (runner or run_axdump)(target, binary=binary, timeout=timeout)


def dump_page(
    app: str | None = None,
    pid: int | None = None,
    binary: Path = AXDUMP,
    timeout: float = 30.0,
    window_title: str = "",
    manual_accessibility: bool = True,
    *,
    runner: Callable[..., dict[str, Any]] | None = None,
) -> Page:
    """Dump one app window (by app/pid, optionally constrained to an exact window title)."""
    if (app is None) == (pid is None):
        raise ValueError("give exactly one of app or pid")
    target = ["--app", app] if app is not None else ["--pid", str(pid)]
    if window_title:
        target.extend(["--window-title", window_title])
    if not manual_accessibility:
        target.append("--no-manual-accessibility")
    site = app or f"pid-{pid}"
    return page_from_dump((runner or run_axdump)(target, binary=binary, timeout=timeout), f"ax-{site}", site.lower())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--app")
    group.add_argument("--pid", type=int)
    parser.add_argument("--out", help="write the Page JSON here")
    args = parser.parse_args(argv)
    try:
        page = dump_page(args.app, args.pid)
    except AxdumpError as e:
        print(f"axdump failed: {e}", file=sys.stderr)
        return 2
    if args.out:
        Path(args.out).write_text(json.dumps(page.to_dict(), indent=1), encoding="utf-8")
    print(format_table(page))
    return 0


if __name__ == "__main__":
    sys.exit(main())
