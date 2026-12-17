from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from grounder.extract import ax

RAW = {
    "viewport": [800, 600], "doc_size": [800, 600], "title": "Docs",
    "elements": [{"id": 0, "role": "button", "text": " Save ", "context": "Docs", "tag": "AXButton",
                  "box": [0.5, 0.5, 0.1, 0.05], "abs_box": [500, 350, 80, 30], "in_viewport": True,
                  "enabled": True, "conf": 1.0, "source": "ax", "href": ""}],
}


def fake_binary(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "axdump"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def test_page_from_dump_validates_elements():
    page = ax.page_from_dump(RAW, "ax-textedit", "textedit")
    assert page.viewport == [800, 600] and page.elements[0].text == "Save" and page.elements[0].source == "ax"


def test_dump_page_runs_the_binary_with_the_right_arguments(tmp_path):
    binary = fake_binary(tmp_path, f"[ \"$1 $2\" = \"--app Finder\" ] || exit 9\ncat <<'EOF'\n{json.dumps(RAW)}\nEOF\n")
    page = ax.dump_page(app="Finder", binary=binary)
    assert page.site == "finder" and len(page.elements) == 1


def test_dump_page_reports_the_binarys_message(tmp_path):
    binary = fake_binary(tmp_path, "echo 'axdump needs the Accessibility permission.' >&2\nexit 2\n")
    with pytest.raises(ax.AxdumpError, match="Accessibility permission"):
        ax.dump_page(pid=1, binary=binary)


def test_dump_page_missing_binary_and_bad_arguments(tmp_path):
    with pytest.raises(ax.AxdumpError, match="swift build"):
        ax.dump_page(app="Finder", binary=tmp_path / "nope" / "a" / "b" / "axdump")
    with pytest.raises(ValueError):
        ax.dump_page()


def test_action_arguments_include_persistent_walk_token_only_when_present():
    base = ax.ax_action_arguments(
        "Fixture", {"op": "click"}, node_id="ax2",
        expected={"tag": "AXButton", "label": "Open", "bounds": [1, 2, 3, 4]},
        window_title="Fixture", pid=42,
    )
    assert "--cache-walk" not in base
    cached = ax.ax_action_arguments(
        "Fixture", {"op": "click"}, node_id="ax2",
        expected={"tag": "AXButton", "label": "Open", "bounds": [1, 2, 3, 4]},
        window_title="Fixture", pid=42, cache_walk="walk-1",
    )
    assert cached[cached.index("--cache-walk") + 1] == "walk-1"
    assert cached[cached.index("--node") + 1] == "ax2"


def test_type_action_arguments_propagate_submit_and_preserve_replace_tri_state():
    args = ax.ax_action_arguments("Finder", {"op": "type", "text": "new", "submit": True}, node_id="ax1")
    assert args[args.index("--submit") + 1] == "true"
    assert "--replace" not in args
    args = ax.ax_action_arguments("Finder", {"op": "type", "text": "new", "replace": False}, node_id="ax1")
    assert args[args.index("--replace") + 1] == "false"
    args = ax.ax_action_arguments("Finder", {"op": "type", "text": "new", "replace": True}, node_id="ax1")
    assert args[args.index("--replace") + 1] == "true"


def test_manual_accessibility_false_adds_opt_out_flag_to_action_args():
    args = ax.ax_action_arguments(
        "Finder", {"op": "click"}, node_id="ax1", manual_accessibility=False,
    )
    assert "--no-manual-accessibility" in args


def test_manual_accessibility_default_omits_opt_out_flag():
    args = ax.ax_action_arguments("Finder", {"op": "click"}, node_id="ax1")
    assert "--no-manual-accessibility" not in args


def test_manual_accessibility_false_reaches_dump_and_action_runner():
    captured = []

    def runner(target, **kwargs):
        captured.append(target)
        return {"elements": [], "viewport": [0, 0], "doc_size": [0, 0], "title": "", "app": "x", "origin": [0, 0]}

    ax.dump_page(app="Finder", runner=runner, manual_accessibility=False)
    assert "--no-manual-accessibility" in captured[-1]
    try:
        ax.run_ax_action("Finder", {"op": "click"}, node_id="ax1", runner=runner, manual_accessibility=False)
    except Exception:
        pass
    assert "--no-manual-accessibility" in captured[-1]


def test_select_option_action_arguments_pass_every_requested_value():
    args = ax.ax_action_arguments(
        "TextEditor", {"op": "select_option", "values": ["Plain Text", "Rich Text Document"]}, node_id="ax7",
    )
    assert args[args.index("--act") + 1] == "select-option"
    values = [args[index + 1] for index, item in enumerate(args) if item == "--value"]
    assert values == ["Plain Text", "Rich Text Document"]


def test_context_menu_action_arguments():
    args = ax.ax_action_arguments("Finder", {"op": "context_menu"}, node_id="ax9")
    assert args[args.index("--act") + 1] == "show-menu"
    assert args[args.index("--node") + 1] == "ax9"


def test_adjust_action_arguments():
    args = ax.ax_action_arguments("Settings", {"op": "adjust", "amount": 8}, node_id="ax49")
    assert args[args.index("--act") + 1] == "adjust"
    assert args[args.index("--amount") + 1] == "8"

def test_drag_action_arguments_pass_endpoints_and_window_identity():
    frame = {"pid": 42, "window_id": 77, "window_bounds": [100.0, 100.0, 800.0, 600.0]}
    args = ax.ax_action_arguments(
        "Preview", {"op": "drag", "x": 12.5, "y": 20, "to_x": 300, "to_y": 250, "_coordinate_frame": frame},
        window_title="probe.pdf", pid=42,
    )
    assert args[args.index("--act") + 1] == "drag"
    for flag, value in {
        "--x": "12.5", "--y": "20.0", "--to-x": "300.0", "--to-y": "250.0",
        "--expected-pid": "42", "--expected-window-id": "77",
        "--expected-window-bounds": "100.000,100.000,800.000,600.000",
    }.items():
        assert args[args.index(flag) + 1] == value


def test_key_action_arguments_propagate_repeat_amount():
    args = ax.ax_action_arguments("Notes", {"op": "key", "chord": "LEFT", "amount": 27})
    assert args[args.index("--act") + 1] == "key"
    assert args[args.index("--amount") + 1] == "27"
