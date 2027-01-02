"""Only the interactive AX consumer may accept a labelled, fast Vision result."""

import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from grounder_tool.server import ax
from grounder_tool.server.adapter import AdapterError


@pytest.mark.parametrize("mode", ["fast", "accurate", "timeout", "malformed"])
def test_interactive_ocr_uses_one_capture_and_child_only_opt_in(monkeypatch, tmp_path, mode):
    flag = "TINY_GROUNDER_INTERACTIVE_OCR"
    monkeypatch.delenv(flag, raising=False)
    monkeypatch.setattr(ax, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(ax, "AXDUMP", tmp_path / "axdump")
    binary = tmp_path / "ocrlines"
    binary.touch()
    captures, paths = [], []

    def capture(surface, node):
        captures.append((surface, node))
        return b"fixture", {"scope": "element", "backing_scale": [2, 2], "capture_offset": [5, 6]}

    def run(command, *, capture_output, text, timeout, env):
        assert command[0] == str(binary)
        assert capture_output and text and timeout == 10
        assert env[flag] == command[1] and flag not in os.environ
        paths.append(Path(command[1]))
        assert paths[-1].read_bytes() == b"fixture"
        if mode == "timeout":
            raise subprocess.TimeoutExpired(command, timeout)
        data = {"lines": [{"text": "Test", "box": [2, 4, 8, 12]}]}
        if mode == "fast":
            data["recognition"] = mode
        return SimpleNamespace(returncode=0, stdout="{" if mode == "malformed" else json.dumps(data))

    monkeypatch.setattr(ax.subprocess, "run", run)
    adapter = SimpleNamespace(screenshot=capture)
    if mode in {"fast", "accurate"}:
        out = ax.AXAdapter.ocr(adapter, "test", "node")
        assert out["lines"] == [{"text": "Test", "box": [6, 8, 4, 6], "center": [8, 11]}]
        assert out["coordinate_frame"]["scope"] == "element"
        assert ("warning" in out) == (mode == "fast")
        assert out.get("recognition") == ("fast" if mode == "fast" else None)
    else:
        with pytest.raises(AdapterError) as err:
            ax.AXAdapter.ocr(adapter, "test", "node")
        assert err.value.code == ("timeout" if mode == "timeout" else "action_failed")
    assert captures == [("test", "node")]
    assert len(paths) == 1 and not paths[0].exists()
    assert flag not in os.environ
