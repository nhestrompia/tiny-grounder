"""The tiny-grounder wheel ships the MCP tool only: no planner code and no model weights."""
from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
WEIGHT_SUFFIXES = (".gguf", ".onnx", ".safetensors", ".bin", ".pt", ".pth", ".ckpt", ".npz", ".mlpackage")


@pytest.fixture(scope="module")
def wheel(tmp_path_factory) -> Path:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is required to build the wheel")
    out = tmp_path_factory.mktemp("wheel")
    proc = subprocess.run([uv, "build", "--wheel", "--out-dir", str(out), str(REPO)], capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stderr[-2000:]
    wheels = list(out.glob("tiny_grounder-*.whl"))
    assert len(wheels) == 1
    return wheels[0]


def test_wheel_has_no_planner_or_weights(wheel: Path):
    names = zipfile.ZipFile(wheel).namelist()
    assert any(name.startswith("grounder_tool/") for name in names)
    assert not [n for n in names if n.startswith("planner/") or "grounder_planner" in n]
    assert not [n for n in names if n.lower().endswith(WEIGHT_SUFFIXES)]
    assert not [n for n in names if "/configs/" in n and n.endswith(".toml")]
