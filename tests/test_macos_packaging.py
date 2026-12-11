"""Packaging tests for the macOS helper binaries."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from grounder.extract import ax

ROOT = Path(__file__).resolve().parents[1]
HELPER_NAMES = ("axdump", "ocrlines", "mouseclick")


def copy_packaging_project(tmp_path: Path) -> Path:
    """Copy only the files hatch needs, so a wheel build in a test stays small and isolated."""
    project = tmp_path / "project"
    project.mkdir()
    ignore = shutil.ignore_patterns(".build", "__pycache__", "bin")
    for package in ("grounder", "grounder_tool"):
        shutil.copytree(ROOT / package, project / package, ignore=ignore)
    for filename in ("pyproject.toml", "README.md", "LICENSE", "hatch_build.py"):
        shutil.copy2(ROOT / filename, project / filename)
    return project


def fake_macos_toolchain(tmp_path: Path) -> Path:
    """Intercept the native build commands and emit executable placeholder helpers."""
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    (bindir / "swift").write_text(
        "#!/bin/sh\n"
        "mkdir -p .build/release\n"
        "for name in axdump ocrlines mouseclick; do\n"
        "  printf '#!/bin/sh\\nexit 0\\n' > \".build/release/$name\"\n"
        "  chmod 755 \".build/release/$name\"\n"
        "done\n"
    )
    (bindir / "lipo").write_text("#!/bin/sh\n[ \"$1\" = \"-archs\" ] && echo 'arm64 x86_64'\n")
    (bindir / "codesign").write_text("#!/bin/sh\nexit 0\n")
    for tool in ("swift", "lipo", "codesign"):
        path = bindir / tool
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return bindir


def build_wheel(project: Path, outdir: Path, extra_env: dict[str, str] | None = None, fakebin: Path | None = None) -> Path:
    outdir.mkdir()
    env = os.environ.copy()
    if fakebin is not None:
        env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
    env.update(extra_env or {})
    proc = subprocess.run(
        [sys.executable, "-m", "hatchling", "build", "--target", "wheel", "--directory", str(outdir)],
        cwd=project, env=env, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    wheels = list(outdir.glob("*.whl"))
    assert len(wheels) == 1
    return wheels[0]


def helper_entries(wheel: Path) -> list[zipfile.ZipInfo]:
    with zipfile.ZipFile(wheel) as archive:
        return [archive.getinfo(f"grounder/extract/macos/bin/{name}") for name in HELPER_NAMES if f"grounder/extract/macos/bin/{name}" in archive.namelist()]


def test_macos_helper_lookup_order(tmp_path, monkeypatch):
    packaged = tmp_path / "packaged"
    development = tmp_path / "development"
    packaged.mkdir()
    development.mkdir()
    monkeypatch.setattr(ax, "PACKAGED_HELPER_DIR", packaged)
    monkeypatch.setattr(ax, "DEV_HELPER_DIR", development)

    for directory in (packaged, development):
        (directory / "axdump").write_text("binary")
    assert ax.macos_helper() == packaged / "axdump"

    (packaged / "axdump").unlink()
    assert ax.macos_helper() == development / "axdump"

    (development / "axdump").unlink()
    with pytest.raises(ax.AxdumpError) as error:
        ax.macos_helper()
    message = str(error.value)
    assert "install the tiny-grounder macOS wheel" in message
    assert "`cd grounder/extract/macos && swift build -c release`" in message


@pytest.mark.parametrize("name", HELPER_NAMES)
def test_macos_helper_lookup_covers_every_helper(tmp_path, monkeypatch, name):
    packaged = tmp_path / "packaged"
    packaged.mkdir()
    (packaged / name).write_text("binary")
    monkeypatch.setattr(ax, "PACKAGED_HELPER_DIR", packaged)
    monkeypatch.setattr(ax, "DEV_HELPER_DIR", tmp_path / "development")
    assert ax.macos_helper(name) == packaged / name


@pytest.mark.skipif(sys.platform != "darwin", reason="the native macOS wheel is only built on macOS")
def test_built_macos_wheel_contains_executable_helpers(tmp_path):
    project = copy_packaging_project(tmp_path)
    wheel = build_wheel(project, tmp_path / "dist", fakebin=fake_macos_toolchain(tmp_path))
    assert wheel.name.endswith("-py3-none-macosx_12_0_universal2.whl")
    entries = helper_entries(wheel)
    assert [Path(entry.filename).name for entry in entries] == list(HELPER_NAMES)
    for entry in entries:
        mode = entry.external_attr >> 16
        assert mode & stat.S_IXUSR, entry.filename


def test_pure_wheel_contains_no_helpers(tmp_path):
    project = copy_packaging_project(tmp_path)
    wheel = build_wheel(
        project, tmp_path / "dist", extra_env={"TINY_GROUNDER_PURE_WHEEL": "1"}, fakebin=fake_macos_toolchain(tmp_path),
    )
    assert wheel.name.endswith("-py3-none-any.whl")
    assert helper_entries(wheel) == []
    with zipfile.ZipFile(wheel) as archive:
        assert not any("/.build/" in name for name in archive.namelist())


@pytest.mark.skipif(sys.platform != "linux", reason="checks that the default Linux wheel remains unchanged")
def test_linux_default_wheel_is_still_pure_and_helper_free(tmp_path):
    project = copy_packaging_project(tmp_path)
    wheel = build_wheel(project, tmp_path / "dist", fakebin=fake_macos_toolchain(tmp_path))
    assert wheel.name.endswith("-py3-none-any.whl")
    assert helper_entries(wheel) == []
    assert not (project / "grounder" / "extract" / "macos" / ".build").exists()
